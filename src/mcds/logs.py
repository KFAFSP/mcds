import codecs
from datetime import datetime, date, time
from dateutil.parser import parse as dateutil_parse
from enum import IntEnum, StrEnum
import gzip
import io
from mcds.diagnostic import *
from mcds.utils import find_instances, LineSource, make_utc, TZ_UTC, with_loc
from pathlib import Path
from pydantic import BaseModel
import re
import sys
from typer import Argument, BadParameter, Exit, Option, Typer
from typing import Annotated, Callable, Final, Iterable, Iterator, Self, TextIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class LogLevel(IntEnum):
    """Represents the ordered severity level of a log message.

    Levels of higher priority are assigned smaller integer values, with the
    special UNDEFINED level being assigned -1 so that it will appear in all
    filters.
    """

    UNDEFINED = -1
    FATAL = 0
    ERROR = 1
    SEVERE = 2
    WARNING = 3
    WARN = 3
    INFO = 4
    TRACE = 5
    DEBUG = 6

    @classmethod
    def _missing_(cls, value) -> "LogLevel":
        if isinstance(value, str):
            return LogLevel[value.upper()]

        raise TypeError(f"cannot parse {value!r} as LogLevel")

    def __str__(self: Self) -> str:
        return self.name


class LogEntry(BaseModel):
    """Represents an entry in a Minecraft server logfile.

    Attributes:
        timestamp   Timestamp of the entry, in UTC+0.
        level       LogLevel indicating the severity for filtering.
        message     Raw message text without post-processing.
        systems     Hierarchy of logging systems involved (optional).
    """

    timestamp: datetime
    level: LogLevel
    message: str
    systems: tuple[str, ...] = ()


class LogFormat(StrEnum):
    """Distinguishes the formats of Minecraft server logfiles."""

    V1 = "v1"
    V2 = "v2"
    JSON = "json"

    @classmethod
    def detect(cls, line: str) -> LogFormat | None:
        """Detects the LogFormat from a line of text."""

        if line[0].isdecimal():
            return LogFormat.V1
        elif line.startswith("["):
            return LogFormat.V2
        elif line.startswith("{"):
            return LogFormat.JSON
        else:
            return None


_SYSTEM_PATTERN: Final = re.compile(r"\[(?P<system>[^\]§]+)\]\s*", re.M | re.U)


def parse_systems(line: str) -> tuple[list[str], str]:
    """Parses a logfile line into systems and a message.

    A logfile line usually consists of a sequence of systems in square brackets,
    followed by a message, optionally separated by a colon. This method recovers
    the systems using a best-effort strategy, consuming as many consecutive
    systems as possible, and then declaring the rest as the message.

    Args:
        line        Logfile line.

    Returns:
        .0          List of systems.
        .1          Trailing message.
    """

    # Collect all well-behaved system specifiers into a list.
    systems: list[str] = list()
    message_start: int = 0
    for system in _SYSTEM_PATTERN.finditer(line):
        if system.start() != message_start:
            break
        systems.append(system.group("system"))
        message_start = system.end()

    # Strip away the trailing colon, if any, and return the message remainder.
    line = line[message_start:]
    if line.startswith(": "):
        line = line[2:]
    return (systems, line)


def parse_v1_entry(line: str) -> LogEntry | None:
    """Parses a v1 logfile line into a LogEntry.

    V1 entries have the following fixed format:

        dddd-dd-dd dd:dd:dd [level] message

    This parser accepts all lines of this format, and attempts to recover some
    system information from the message. If this pattern is not matched, then
    the line is rejected and must be assumed to be a continuation of the
    previously parsed entry.

    Args:
        line        Logfile line.

    Returns:
        LogEntry    Parsed entry.
        None        line is a continuation of a previous entry.
    """

    PATTERN: Final = re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[(?P<level>[^\]]+)\] (?P<message>.*)$",
        re.M | re.U,
    )

    match = PATTERN.match(line)
    if match is None:
        return None

    # Timestamp must be parsable, otherwise the entry is discarded.
    timestamp = datetime.fromisoformat(match.group("timestamp"))

    # Attempt to parse level, fall back to UNDEFINED.
    level: LogLevel
    try:
        level = LogLevel(match.group("level"))
    except:
        level = LogLevel.UNDEFINED

    return LogEntry(timestamp=timestamp, level=level, message=match.group("message"))


def parse_v2_entry(line: str, today: date) -> LogEntry | None:
    """Parses a V2 logfile line into a LogEntry.

    V2 entries have the following format:

        [timespec] [system/level] [system]...: message

    This parser accepts all lines loosely matching this format, where timespec
    is allowed to be local time only (augmented by today). There can be an
    arbitrary number of systems, but everything after the colon will be
    interpreted as a message unambiguously. If this pattern is not matched, then
    the line is rejected and must be assumed to be a continuation of the
    previously parsed entry.

    Args:
        line        Logfile line.
        today       Current date to which the entries are relative.

    Returns:
        LogEntry    Parsed entry.
        None        line is a continuation of a previous entry.
    """

    # Instead of a regex, we are looking for a system with a date and level.
    systems, message = parse_systems(line)
    if len(systems) < 2:
        return None

    # Timestamp must be parsable, otherwise the entry is discarded.
    timestamp: datetime
    try:
        # We expect there to be a time relative to the current day.
        timestamp = datetime.combine(today, time.fromisoformat(systems[0]))
    except:
        # Newer formats / other logging configurations store absolute time.
        timestamp = dateutil_parse(systems[0], default=datetime.combine(today, time()))

    # Attempt to parse the level after the last slash of the first true system,
    # fall back to UNDEFINED.
    level = LogLevel.UNDEFINED
    if (sep := systems[1].rfind("/")) != -1:
        try:
            level = LogLevel(systems[1][sep + 1 :])
            systems[1] = systems[1][:sep]
        except:
            pass

    return LogEntry(
        timestamp=timestamp,
        level=level,
        message=message[:-1],
        systems=tuple(systems[1:]),
    )


def parse_json_entry(line: str) -> LogEntry:
    """Parses a JSON line into a LogEntry.

    Args:
        line        JSONL line.

    Returns:
        LogEntry    Parsed entry.
    """
    return LogEntry.model_validate_json(line)


def amend_entry(entry: LogEntry, continuation: str) -> LogEntry:
    """Amends a LogEntry by continuing its message."""

    return entry.model_copy(update={"message": entry.message + "\n" + continuation})


def entry_to_utc(entry: LogEntry, local_timezone: ZoneInfo) -> LogEntry:
    """Converts a LogEntry's timestamp to UTC."""

    return entry.model_copy(
        update={"timestamp": make_utc(entry.timestamp, local_timezone)}
    )


LogSource = Iterator[tuple[Location, LogEntry] | Diagnostic]


def parse_logfile(
    log: LineSource,
    format: LogFormat | None = None,
    today: date = date.today(),
) -> LogSource:
    """Parses a logfile.

    Args:
        log         Logfile text reader.
        format      LogFormat, or None to detect it automatically.
        today       Current date to which the entries are relative (optional).

    Yields:
        LogEntry    Parsed entry.
        Diagnostic  Diagnostic message generated during parsing.
    """

    parser: Callable[[str], LogEntry | None] | None = None
    last: tuple[Location, LogEntry] | None = None

    # Parse all lines in the logfile.
    for location, line in log:
        # Determine the appropriate parser, if not done already.
        if parser is None:
            match (format := format or LogFormat.detect(line)):
                case LogFormat.V1:
                    parser = parse_v1_entry
                case LogFormat.V2:
                    parser = lambda line: parse_v2_entry(line, today)
                case LogFormat.JSON:
                    parser = parse_json_entry
                case _:
                    yield Diagnostic(
                        location.replace(column=1),
                        Severity.Error,
                        "unable to detect format",
                        context=line,
                    )
                    continue

        try:
            # Parse the next entry and yield the last one.
            if (entry := parser(line)) is not None:
                if last is not None:
                    yield last
                last = (location, entry)
            elif last is None:
                # If no entry was parsed yet, we're losing data.
                yield Diagnostic(
                    location.replace(column=1),
                    Severity.Error,
                    "unable to match entry pattern",
                    context=line,
                )
            else:
                # Current line is a continuation of the last entry.
                last = (last[0], amend_entry(last[1], line))
        except Exception as e:
            yield Diagnostic(
                location,
                Severity.Error,
                f"failed to parse entry: {e}",
                context=line,
            )

    if last is not None:
        yield last


_GZIP_MAGIC: Final = b"\x1f\x8b\x08"
_PIPE_PATH: Final = Path("-")


def collect(
    input: Path,
    encoding: str = "iso8859-3",
    timezone: ZoneInfo | None = None,
    exclude: re.Pattern | None = None,
    recursive: bool = False,
    format: LogFormat | None = None,
) -> Iterator[Path | tuple[Location, LogEntry] | Diagnostic]:
    """Collects log entries.

    Args:
        input       Search path.
        encoding    Text encoding.
        timezone    Local timezone for normalization to UTC (optional).
        exclude     Regular expression matched against filenames to exclude.
        recursive   Whether to recursively search for server instances.
        format      Expected input format, defaults to autodetection.

    Yields:
        Path        Found an instance, given relative to input.
        LogEntry    Parsed entry.
        Diagnostic  Diagnostic message generated during parsing.
    """

    # Handle collecting from instance directories.
    if input.is_dir():
        found_instance = False
        for instance in find_instances(input, recursive):
            found_instance = True
            yield instance.relative_to(input)

            if (v1_log := instance / "server.log").is_file():
                yield from collect(
                    v1_log,
                    encoding=encoding,
                    timezone=timezone,
                    exclude=exclude,
                    format=LogFormat.V1,
                )
            elif (v2_logs := instance / "logs").is_dir():
                for daily_log in sorted(v2_logs.glob("????-??-??-*.log.gz")):
                    yield from collect(
                        daily_log,
                        encoding=encoding,
                        timezone=timezone,
                        exclude=exclude,
                        format=LogFormat.V2,
                    )

                if (latest := v2_logs / "latest.log").is_file():
                    yield from collect(
                        latest,
                        encoding=encoding,
                        timezone=timezone,
                        exclude=exclude,
                        format=LogFormat.V2,
                    )
            else:
                yield Diagnostic(
                    Location(),
                    Severity.Warning,
                    f"no logs found in instance '{instance}'",
                )

        if not found_instance and not recursive:
            if not recursive:
                yield Diagnostic(
                    Location(),
                    Severity.Error,
                    f"'{input}' is not a Minecraft server instance",
                )
        return

    # Open the input for peekable reading.
    today: date = date.today()
    peekable: io.BufferedReader
    if input == _PIPE_PATH:
        # Read from stdin.
        peekable = io.BufferedReader(sys.stdin.buffer)  # type: ignore
    elif input.is_file():
        # Read from file.
        if exclude and any(exclude.finditer(input.__str__())):
            remark(f"skipping excluded file '{input}'")
            return

        # Detect relative start date.
        today = date.fromtimestamp(input.stat().st_mtime)
        try:
            today = date.fromisoformat(input.name[:10])
        except:
            pass

        peekable = input.open("rb")
    else:
        yield Diagnostic(Location(), Severity.Error, f"file '{input}' does not exist")
        return

    with peekable:
        # Detect and decompress gzip encoded files.
        stream: io.BufferedIOBase
        if peekable.peek(len(_GZIP_MAGIC)).startswith(_GZIP_MAGIC):
            if not input.name.endswith(".gz"):
                location = Location(input)
                if input == _PIPE_PATH:
                    location = Location()
                yield Diagnostic(
                    location, Severity.Remark, f"detected gzip compression"
                )
            stream = gzip.GzipFile(fileobj=peekable, mode="rb")
        else:
            stream = peekable

        # Parse the stream.
        with stream:
            with io.TextIOWrapper(stream, encoding=encoding, errors="ignore") as log:
                for item in parse_logfile(
                    with_loc(log, file=input), format=format, today=today
                ):
                    if isinstance(item, Diagnostic):
                        yield item
                        continue

                    if timezone is None:
                        yield item
                        continue

                    # Convert from local time to UTC.
                    try:
                        yield (item[0], entry_to_utc(item[1], timezone))
                    except:
                        yield Diagnostic(
                            item[0],
                            Severity.Warning,
                            f"can't convert {item[1].timestamp} to UTC",
                        )


app = Typer()


def _is_encoding(s: str) -> str:
    try:
        codecs.lookup(s)
        return s
    except LookupError:
        raise BadParameter(f"unknown encoding '{s}'")


def _parse_tzinfo(s: str) -> ZoneInfo:
    try:
        return ZoneInfo(s)
    except ValueError:
        raise BadParameter(f"'{s}' is not a valid timezone key")
    except ZoneInfoNotFoundError:
        raise BadParameter(f"unknown timezone '{s}'")


def _parse_regex(s: str) -> re.Pattern:
    try:
        return re.compile(s, re.M | re.U)
    except Exception as e:
        raise BadParameter(f"'{s!r}' is not a valid regular expression: {e}")


_ISO_FORMATS = [
    "%Y-%m-%d",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S%Z",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S%Z",
    "%Y-%m-%d %H:%M:%S%z",
]


def _stat(
    input: Iterable[Path | LogEntry],
):
    num_instances = 0
    num_entries = 0

    # Begin a new stat block.
    instance: Path | None = None
    global count, oldest, newest
    count = 0
    oldest = datetime.max.replace(tzinfo=TZ_UTC)
    newest = datetime.min.replace(tzinfo=TZ_UTC)

    def emit_stats():
        global count, oldest, newest

        if count == 0 and instance is None:
            return
        if instance is not None:
            stdout.print(f"instance '{instance}':")

        stdout.print(f"   count: {count}")
        if count > 0:
            stdout.print(f"  oldest: {oldest.isoformat(" ")}")
            stdout.print(
                f"  newest: {newest.isoformat(" ")} ({(newest - oldest).days} days later)"
            )
        stdout.print("")

        count = 0
        oldest = datetime.max.replace(tzinfo=TZ_UTC)
        newest = datetime.min.replace(tzinfo=TZ_UTC)

    for item in input:
        if isinstance(item, Path):
            emit_stats()
            instance = item
            num_instances += 1
            continue

        num_entries += 1

        # Update the current stat block.
        count += 1
        oldest = min(oldest, item.timestamp)
        newest = max(newest, item.timestamp)

    emit_stats()

    # Print a total.
    if num_entries > 0:
        stdout.print(f"total:")
        stdout.print(f"  {num_entries} entry(s)", highlight=False)
        if num_instances > 0:
            stdout.print(f"  {num_instances} instance(s)", highlight=False)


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
    ] = [_PIPE_PATH],
    output: Annotated[
        Path,
        Option(
            "--output",
            "-o",
            allow_dash=True,
            metavar="OUTPUT",
            help="Output file or directory, or '-' for stdout.",
            rich_help_panel="In- and Output",
        ),
    ] = _PIPE_PATH,
    encoding: Annotated[
        str,
        Option(
            "--encoding",
            metavar="ENCODING",
            callback=_is_encoding,
            help="Text encoding of the input logfiles.",
            rich_help_panel="In- and Output",
        ),
    ] = "iso8859-3",
    timezone: Annotated[
        ZoneInfo,
        Option(
            "--timezone",
            metavar="TZINFO",
            parser=_parse_tzinfo,
            help="Timezone in which to interpret local timestamps.",
            rich_help_panel="In- and Output",
        ),
    ] = "Europe/Berlin",  # type: ignore
    exclude: Annotated[
        re.Pattern | None,
        Option(
            "--exclude",
            "-E",
            metavar="REGEX",
            parser=_parse_regex,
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
    severity: Annotated[
        LogLevel,
        Option(
            "--severity",
            "-S",
            metavar="-1..6",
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
            formats=_ISO_FORMATS,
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
            formats=_ISO_FORMATS,
            metavar="ISO-8601",
            rich_help_panel="Filtering",
        ),
    ] = datetime.max.replace(tzinfo=TZ_UTC),
    matches: Annotated[
        re.Pattern | None,
        Option(
            "--matches",
            "-m",
            parser=_parse_regex,
            metavar="REGEX",
            help="Filters for messages matching a given regular expression.",
            rich_help_panel="Filtering",
        ),
    ] = None,
    stat: Annotated[
        bool, Option("--stats", help="Print statistics without generating any JSON.")
    ] = False,
    schema: Annotated[
        bool, Option("--schema", help="Show the JSON schema and exit.")
    ] = False,
):
    # Handle --schema option.
    if schema:
        stdout.print_json(data=LogEntry.model_json_schema())
        return

    # Convert --after and --before to UTC.
    try:
        after = make_utc(after, timezone)
    except Exception as e:
        raise BadParameter(f"unable to convert to UTC: {e}", param_hint="--after")
    try:
        before = make_utc(before, timezone)
    except Exception as e:
        raise BadParameter(f"unable to convert to UTC: {e}", param_hint="--before")

    # Validate the input in recursive mode to prevent footguns.
    if recursive:
        if len(inputs) > 1:
            raise BadParameter(f"--recursive requires single input", param_hint="INPUT")

        if not inputs[0].is_dir():
            raise BadParameter(
                f"--recursive requires an input directory", param_hint="INPUT"
            )

    def filter(entry: LogEntry) -> bool:
        if entry.level > severity:
            return False
        if entry.timestamp < after:
            return False
        if entry.timestamp > before:
            return False
        if matches is None:
            return True
        if matches is not None:
            if not any(matches.finditer(entry.message)):
                return False
        return True

    def ingest() -> Iterator[Path | LogEntry]:
        for input in inputs:
            if input.is_dir() and format is not None:
                warn(f"--format is ignored in directory {input}")

            for item in collect(
                input,
                encoding=encoding,
                timezone=timezone,
                exclude=exclude,
                recursive=recursive,
                format=format,
            ):
                if isinstance(item, Diagnostic):
                    report(item)
                    continue

                if isinstance(item, Path):
                    yield item
                    continue

                if filter(item[1]):
                    yield item[1]

    if stat:
        _stat(ingest())
    elif output == _PIPE_PATH:
        for item in ingest():
            if isinstance(item, Path):
                continue

            stdout.out(item.model_dump_json())
    elif recursive:
        file: TextIO | None = None

        global num_instances
        num_instances = 0

        def open(instance: Path) -> TextIO:
            global num_instances
            num_instances += 1
            path = output / instance.with_name(f"{instance.name}.jsonl")
            path.parent.mkdir(parents=True, exist_ok=True)
            return path.open("wt", encoding="utf-8")

        try:
            for item in ingest():
                if isinstance(item, Path):
                    if file is not None:
                        file.close()
                    file = open(item)
                    continue

                if file is None:
                    continue

                file.write(item.model_dump_json())
                file.write("\n")
        except Exception as e:
            error(e, exit=1)
        finally:
            if file is not None:
                file.close()

        stdout.print(f"processed {num_instances} instance(s)", highlight=False)
    else:
        try:
            with output.open("wt", encoding="utf-8") as file:
                for item in ingest():
                    if isinstance(item, Path):
                        continue

                    file.write(item.model_dump_json())
                    file.write("\n")
        except Exception as e:
            error(e, exit=1)
