"""Models Minecraft server logfiles."""

from datetime import datetime, time, tzinfo
from enum import IntEnum, StrEnum
from pathlib import Path
import re
from stat import S_ISDIR
from typing import Annotated, Callable, Final, Iterable, Iterator, Self

from dateutil.parser import parse as dateutil_parse
from msgspec import DecodeError, Meta, Struct
from msgspec.json import Decoder, Encoder, schema as msgspec_schema
from rich.console import Console, ConsoleOptions, RenderResult
from rich.progress import track
from rich.segment import Segment
from rich.style import Style
from typer import Argument, BadParameter, Option, Typer

from .diagnostic import check, error, Severity, STDERR, Stream, warn
from .io import BinaryOutput, PIPE_PATH, SourceText, TextInput
from .utils import (
    encoding_callback,
    find_instances,
    ISO8601_FORMATS,
    Parsed,
    ParseError,
    regex_parser,
    TZ_UTC,
    tzinfo_parser,
)


_V1_PATTERN: Final = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[([^\]]+)\] (.*)$",
    re.M,
)
_SYSTEM_PATTERN: Final = re.compile(r"\[([^\]]*)\]\s*")


class LogLevel(IntEnum):
    """Represents the ordered severity level of a log message.

    Levels of higher priority are assigned higher integer values, with the
    special `UNDEFINED` level being assigned 100 so that it will appear in all
    filters.
    """

    UNDEFINED = 100
    """Assigned to entries without a discernable level."""

    FATAL = 6
    ERROR = 5
    SEVERE = 4
    WARNING = 3
    WARN = 3
    INFO = 2
    TRACE = 1
    DEBUG = 0

    @property
    def severity(self: Self) -> Severity:
        """Converts the `LogLevel` to a diagnostic `Severity`."""

        if self >= LogLevel.SEVERE:
            return Severity.Error

        if self == LogLevel.WARNING:
            return Severity.Warning

        return Severity.Remark

    @classmethod
    def _missing_(cls, value) -> "LogLevel":
        if isinstance(value, str):
            return LogLevel[value.upper()]

        raise TypeError(f"cannot parse {value!r} as LogLevel")

    def __str__(self: Self) -> str:
        return self.name

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        style = {
            LogLevel.UNDEFINED: Style(color="cyan", bold=True),
            LogLevel.FATAL: Style(color="red", bold=True),
            LogLevel.ERROR: Style(color="red", bold=True),
            LogLevel.SEVERE: Style(color="red"),
            LogLevel.WARNING: Style(color="magenta"),
            LogLevel.INFO: Style(color="blue"),
            LogLevel.TRACE: Style(color="cyan"),
            LogLevel.DEBUG: Style(color="cyan"),
        }[self]
        yield Segment(self.name, style)


class LogFormat(StrEnum):
    """Distinguishes the formats of Minecraft server logfiles."""

    V1 = "v1"
    V2 = "v2"
    JSON = "json"

    @classmethod
    def detect(cls, line: str) -> LogFormat | None:
        """Detects the `LogFormat` from a line of text."""

        if line[0].isdecimal():
            return LogFormat.V1
        elif line.startswith("["):
            return LogFormat.V2
        elif line.startswith("{"):
            return LogFormat.JSON
        else:
            return None


class LogEntry(Struct, omit_defaults=True):
    """Represents an entry in a Minecraft server logfile."""

    timestamp: Annotated[datetime, Meta(tz=True)]
    """Timestamp of the entry, with UTC offset."""
    level: LogLevel
    """LogLevel indicating the severity."""
    message: str
    """Message text."""
    systems: tuple[str, ...] = ()
    """Hierarchy of logging systems involved (optional)."""

    def amend(
        self: Self,
        message: str | None = None,
        systems: str | Iterable[str] | None = None,
    ):
        """Amends the entry by appending message text and/or system(s).

        Args:
            message (str | None, optional): Message text to be appended.
                Defaults to `None`.
            systems (str | Iterable[str] | None, optional): System(s) to be appended.
                Defaults to `None`.
        """

        if message is not None:
            self.message += message

        if isinstance(systems, str):
            self.systems = (*self.systems, systems)
        elif systems is not None:
            self.systems = (*self.systems, *systems)

    @classmethod
    def parse_v1(cls, text: str, local_time: datetime) -> "LogEntry | None":
        """Parses a `LogEntry` in the V1 format.

        Args:
            text (str): Text to parse.
            local_time (datetime): Local reference timestamp.

        Returns:
            LogEntry | None: Parsed entry, or `None` if `text` does not appear to be a
                V1 entry.

        Raises:
            ParseError: Error parsing fields of the entry.
        """

        # Try to match the entry pattern.
        if (match := _V1_PATTERN.match(text)) is None:
            return None

        # Parse the timestamp.
        try:
            timestamp = datetime.fromisoformat(match.group(1))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=local_time.tzinfo)
        except ValueError:
            raise ParseError("expected timestamp", 0)

        # Parse the level.
        try:
            level = LogLevel[match.group(2).upper()]
        except KeyError:
            level = LogLevel.UNDEFINED

        return LogEntry(timestamp, level, match.group(3))

    @classmethod
    def parse_v2(cls, text: str, local_time: datetime) -> "LogEntry | None":
        """Parses a `LogEntry` in the V2 format.

        Args:
            text (str): Text to parse.
            local_time (datetime): Local reference timestamp.

        Returns:
            LogEntry | None: Parsed entry, or `None` if `text` does not appear to be a
                V2 entry.

        Raises:
            ParseError: Error parsing fields of the entry.
        """

        pos: int = 0

        # Try to match the first system, which contains the timestamp.
        if (match := _SYSTEM_PATTERN.match(text, pos)) is None:
            return None
        timespec = match.group(1)

        # Parse the timestamp, trying the fast, then the lenient parser.
        # Failure to parse a timestamp results in an Exception!
        timestamp: datetime
        try:
            timestamp = datetime.combine(
                local_time.date(), time.fromisoformat(timespec), local_time.tzinfo
            )
        except ValueError:
            try:
                timestamp = dateutil_parse(timespec, default=local_time)
            except ValueError:
                raise ParseError("expected timestamp", pos + 1)

        # Match the second system, which contains the level.
        pos = match.end()
        if (match := _SYSTEM_PATTERN.match(text, pos)) is None:
            raise ParseError("expected '[...]'", pos)
        if (sep := text.rfind("/", pos, match.end(1))) == -1:
            raise ParseError("expected '/'", match.end(1))

        # Accept the second system.
        systems = [text[pos + 1 : sep]]
        pos = match.end()

        # Parse the level.
        try:
            level = LogLevel[text[sep + 1 : match.end(1)].upper()]
        except KeyError:
            level = LogLevel.UNDEFINED

        # Consume the rest of the systems.
        while (match := _SYSTEM_PATTERN.match(text, pos)) is not None:
            systems.append(match.group(1))
            pos = match.end()

        if not text.startswith(": ", pos):
            raise ParseError("expected ': '", pos)

        return LogEntry(timestamp, level, text[pos + 2 :], tuple(systems))


LogDecoder: Final = Decoder(type=LogEntry)
"""Cached `msgspec` decoder for `LogEntry` instances."""
LogEncoder: Final = Encoder()
"""Cached `msgsüec` encoder for `LogEntry` instances."""


def parse_logfile(
    source: Iterator[SourceText],
    local_time: datetime = datetime.now().astimezone(),
    format: LogFormat | None = None,
) -> Stream[Parsed[LogEntry]]:
    """Parses a logfile.

    Args:
        source (Iterator[SourceText]): Source to parse.
        local_time (datetime, optional): Local reference timestamp. Defaults to now.
        format (LogFormat | None, optional): `LogFormat` to parse as, or `None` to
            auto-detect. Defaults to `None`.

    Returns:
        Stream[Parsed[LogEntry]]: Stream of `Parsed[LogEntry]`s and `Diagnostic`s.
    """

    parser: Callable[[str, datetime], LogEntry | None]
    last_entry: Parsed[LogEntry]

    # Parse the first entry.
    for line in source:
        # Handle format detection.
        match format := format or LogFormat.detect(line):
            case LogFormat.V1:
                parser = LogEntry.parse_v1
            case LogFormat.V2:
                parser = LogEntry.parse_v2
            case LogFormat.JSON:
                parser = lambda x, y: LogDecoder.decode(x.__str__())  # noqa: E731
            case _:
                yield line.warn("unable to detect format")
                continue

        try:
            if (entry := parser(line, local_time)) is not None:
                last_entry = Parsed(line.location, entry)
                break
        except ParseError as e:
            yield line.at(e.offset).warn(e)
            continue
        except DecodeError as e:
            yield line.at(None).warn(e)
            continue

        yield line.warn("unable to match entry pattern")
    else:
        # Input ran out before anything could be parsed.
        return

    # Parse all remaining lines.
    for line in source:
        try:
            if (entry := parser(line, local_time)) is None:
                # Line is a continuation of the previous entry.
                last_entry.value.amend(line)
                continue

            yield last_entry
            last_entry = Parsed(line.location, entry)
        except ParseError as e:
            yield line.at(e.offset).warn(e)
        except DecodeError as e:
            yield line.at(None).warn(e)
            continue

    yield last_entry


def level_parser(s: str | LogLevel) -> LogLevel:
    if isinstance(s, LogLevel):
        return s

    try:
        return LogLevel[s.upper()]
    except KeyError:
        raise BadParameter(
            f"'{s!r}' is not one of {', '.join(map(lambda x: x.name, LogLevel))}"
        )


DEFAULT_ENCODING = "iso8859-3"
"""Default input text encoding for the logfiles."""


def _collect(
    input: Path,
    encoding: str,
    timezone: tzinfo,
    format: LogFormat | None,
) -> Iterator[LogEntry]:
    if input != PIPE_PATH:
        try:
            stat = input.stat()
        except FileNotFoundError:
            error(f"file '{input}' does not exist")
            return

        # Handle directory (instance) inputs first.
        if S_ISDIR(stat.st_mode):
            if (logfile := input / "server.log").is_file():
                format = format or LogFormat.V1
                yield from _collect(
                    logfile, encoding=encoding, timezone=timezone, format=format
                )
                return
            elif (logdir := input / "logs").is_dir():
                format = format or LogFormat.V2
                for daily in sorted(logdir.glob("????-??-??-?.log.gz")):
                    yield from _collect(
                        daily, encoding=encoding, timezone=timezone, format=format
                    )

                if (latest := logdir / "latest.log").is_file():
                    yield from _collect(
                        latest, encoding=encoding, timezone=timezone, format=format
                    )
                return
            elif (input / "server.properties").is_file():
                warn(f"no logs found in instance '{input}'")
                return
            else:
                error(f"directory '{input}' is not a Minecraft server instance")
                return

        if stat.st_size == 0:
            # Avoid attempting to open empty files, which is a workaround for the mmap
            # bug on Windows platforms.
            return

        # Infer the local time the entries are relative to.
        local_time = datetime.fromtimestamp(stat.st_mtime).astimezone(timezone)
        try:
            local_time = datetime.fromisoformat(input.name[0:10]).astimezone(timezone)
        except ValueError:
            pass
    else:
        local_time = datetime.now().astimezone()

    with TextInput(input, encoding=encoding, errors="keep") as file:
        for entry in check(parse_logfile(file, local_time=local_time, format=format)):
            yield entry.value


_PATH: Final = Style(color="green")
_NUMBER: Final = Style(color="cyan", bold=True)


class _Stats(Struct):
    count: int = 0
    oldest: datetime = datetime.max.replace(tzinfo=TZ_UTC)
    newest: datetime = datetime.min.replace(tzinfo=TZ_UTC)
    instance: Path | None = None

    def accept(self: Self, entry: LogEntry):
        self.count += 1
        self.oldest = min(self.oldest, entry.timestamp)
        self.newest = max(self.newest, entry.timestamp)

    def print(self: Self, console: Console):
        if self.instance is not None:
            console.print(f"instance: '{self.instance}'")
        console.print(f"   count: {self.count}")
        if self.count > 0:
            span_days = (self.newest - self.oldest).days
            console.print(f"  oldest: {self.oldest.isoformat(' ')}")
            console.print(f"  newest: {self.newest.isoformat(' ')} ({span_days} days)")

    def __iadd__(self: Self, stats: _Stats) -> "_Stats":
        self.count += stats.count
        self.oldest = min(self.oldest, stats.oldest)
        self.newest = max(self.newest, stats.newest)
        return self


def _make_filter(
    level: LogLevel,
    after: datetime | None,
    before: datetime | None,
    matches: re.Pattern | None,
    systems: re.Pattern | None,
) -> Callable[[LogEntry], bool]:
    filters: list[Callable[[LogEntry], bool]] = []
    if level > LogLevel.DEBUG:
        filters.append(lambda x: x.level >= level)
    if after is not None:
        if after.tzinfo is None:
            after = after.astimezone()
        filters.append(lambda x: x.timestamp >= after)
    if before is not None:
        if before.tzinfo is None:
            before = before.astimezone()
        filters.append(lambda x: x.timestamp <= before)
    if matches is not None:
        filters.append(lambda x: any(matches.finditer(x.message)))
    if systems is not None:
        filters.append(
            lambda x: any(map(lambda y: any(systems.finditer(y)), x.systems))
        )
    return lambda x: all(map(lambda y: y(x), filters))


app = Typer()
"""`logs` subcommand."""


@app.command(
    "logs",
    short_help="Process Minecraft server logfiles.",
    help="""Process Minecraft server logfiles.

    Allows validating, collecting and filtering logfiles generated by Minecraft
    servers. MCDS defines its own format for structured logs, which is given by
    a JSON schema. This tool can collect logs in any format (including logs
    compressed with gzip) and produce JSON.""",
)
def _main(
    inputs: Annotated[
        list[Path],
        Argument(
            allow_dash=True,
            metavar="INPUT",
            help="Input file or directory, or '-' for stdin.",
            rich_help_panel="In- and Output",
        ),
    ] = [PIPE_PATH],
    output: Annotated[
        Path | None,
        Option(
            "--output",
            "-o",
            allow_dash=True,
            metavar="OUTPUT",
            help="Output file or directory, or '-' for stdout.",
            rich_help_panel="In- and Output",
        ),
    ] = None,
    encoding: Annotated[
        str,
        Option(
            "--encoding",
            metavar="ENCODING",
            callback=encoding_callback,
            help="Text encoding of the input logfiles.",
            rich_help_panel="In- and Output",
        ),
    ] = "iso8859-3",
    timezone: Annotated[
        tzinfo,
        Option(
            "--timezone",
            metavar="TZINFO",
            parser=tzinfo_parser,
            help="Timezone in which to interpret local timestamps.",
            rich_help_panel="In- and Output",
        ),
    ] = datetime.now().astimezone().tzname(),  # type: ignore
    exclude: Annotated[
        re.Pattern | None,
        Option(
            "--exclude",
            "-E",
            metavar="REGEX",
            parser=regex_parser,
            help="Excludes files with paths matching a regular expresion.",
            rich_help_panel="In- and Output",
        ),
    ] = None,
    recursive: Annotated[
        bool,
        Option(
            "--recursive",
            "-r",
            help="Recursively detect instances in the input directory.",
            rich_help_panel="In- and Output",
        ),
    ] = False,
    format: Annotated[
        LogFormat | None,
        Option(
            "--format",
            "-f",
            help="Format of the input logfiles, defaults to auto-detect.",
            rich_help_panel="In- and Output",
        ),
    ] = None,
    level: Annotated[
        int,
        Option(
            "--level",
            "-L",
            metavar="LEVEL",
            parser=level_parser,
            help="Filters for a minimum severity level.",
            rich_help_panel="Filtering",
        ),
    ] = LogLevel.DEBUG,
    after: Annotated[
        datetime,
        Option(
            "--after",
            "-A",
            help="Filters for timestamps after an inclusive instant.",
            formats=ISO8601_FORMATS,
            callback=lambda x: x.astimezone() if x.tzinfo is None else x,
            metavar="ISO-8601",
            rich_help_panel="Filtering",
        ),
    ] = datetime.min.replace(tzinfo=TZ_UTC),
    before: Annotated[
        datetime,
        Option(
            "--before",
            "-B",
            help="Filters for timestamps before an inclusive instant.",
            formats=ISO8601_FORMATS,
            callback=lambda x: x.astimezone() if x.tzinfo is None else x,
            metavar="ISO-8601",
            rich_help_panel="Filtering",
        ),
    ] = datetime.max.replace(tzinfo=TZ_UTC),
    matches: Annotated[
        re.Pattern | None,
        Option(
            "--matches",
            "-m",
            parser=regex_parser,
            metavar="REGEX",
            help="Filters for messages matching a given regular expression.",
            rich_help_panel="Filtering",
        ),
    ] = None,
    systems: Annotated[
        re.Pattern | None,
        Option(
            "--systems",
            "-s",
            parser=regex_parser,
            metavar="REGEX",
            help="Filters for systems matching a given regular expression.",
            rich_help_panel="Filtering",
        ),
    ] = None,
    gzip: Annotated[
        bool,
        Option(
            "--gzip",
            "-z",
            help="Compress the output using gzip.",
            rich_help_panel="In- and Output",
        ),
    ] = False,
    schema: Annotated[
        bool, Option("--schema", help="Print the JSON schema to stdout and exit.")
    ] = False,
):
    # Handle --schema option.
    if schema:
        stdout = Console()
        stdout.print_json(data=msgspec_schema(LogEntry))
        return

    # Construct the filter lambda.
    predicate = _make_filter(LogLevel(level), after, before, matches, systems)
    suffix = ".jsonl.gz" if gzip else ".jsonl"

    # Handle --recursive option.
    if recursive:
        if len(inputs) > 1:
            raise BadParameter("--recursive requires single input", param_hint="INPUT")

        if not inputs[0].is_dir():
            raise BadParameter(
                "--recursive requires an input directory", param_hint="INPUT"
            )

        # Find and process all instances.
        total = _Stats()
        for instance in find_instances(inputs[0]):
            relative = instance.relative_to(inputs[0], walk_up=True)
            stats = _Stats(instance=relative)
            entries = filter(
                predicate,
                track(
                    _collect(
                        instance,
                        encoding=encoding,
                        timezone=timezone,
                        format=format,
                    ),
                    f"instance '{relative}'",
                    console=STDERR,
                    transient=True,
                ),
            )

            if output:
                target = (output / relative).with_suffix(suffix)
                target.parent.mkdir(parents=True, exist_ok=True)
                with BinaryOutput(target, gzip=gzip) as file:
                    for entry in entries:
                        stats.accept(entry)
                        file.write(LogEncoder.encode(entry))
                        file.write(b"\n")
            else:
                for entry in entries:
                    stats.accept(entry)

            stats.print(STDERR)
            STDERR.print()
            total += stats

        STDERR.rule("Total")
        total.print(STDERR)
        return

    def _ingest() -> Iterable[LogEntry]:
        for input in inputs:
            if input == PIPE_PATH:
                yield from filter(
                    predicate,
                    _collect(
                        input,
                        encoding=encoding,
                        timezone=timezone,
                        format=format,
                    ),
                )
            else:
                yield from filter(
                    predicate,
                    track(
                        _collect(
                            input,
                            encoding=encoding,
                            timezone=timezone,
                            format=format,
                        ),
                        f"'{input}'",
                        console=STDERR,
                        transient=True,
                    ),
                )

    stats = _Stats()
    if output:
        with BinaryOutput(output, gzip=gzip) as file:
            for entry in _ingest():
                stats.accept(entry)
                file.write(LogEncoder.encode(entry))
                file.write(b"\n")
    else:
        for entry in _ingest():
            stats.accept(entry)

    STDERR.rule("Total")
    stats.print(STDERR)
