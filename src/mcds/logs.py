import codecs
from dataclasses import dataclass, field, replace
from datetime import datetime, date, time
from dateutil.parser import parse as dateutil_parse
from enum import IntEnum, StrEnum
import gzip
import io
from mcds.console import *
from mcds.utils import find_instances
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


@dataclass(frozen=True)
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
    systems: tuple[str, ...] = field(default=())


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

    # Old entries do not have systems (officially), but they were used by some
    # mods. Conservatively attempt to recover some systems.
    systems, message = parse_systems(match.group("message"))

    return LogEntry(
        timestamp=timestamp, level=level, message=message, systems=tuple(systems)
    )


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

    return replace(entry, message=entry.message + "\n" + continuation)


class LogFormat(StrEnum):
    """Distinguishes the formats of Minecraft server logfiles."""

    V1 = "v1"
    V2 = "v2"
    JSON = "json"


def parse_logfile(
    log: TextIO,
    file: Path | None = None,
    format: LogFormat | None = None,
    today: date = date.today(),
) -> Iterator[LogEntry | Diagnostic]:
    """Parses a logfile.

    Args:
        log         Logfile text reader.
        file        File path for diagnostics (optional).
        format      LogFormat, or None to detect it automatically.
        today       Current date to which the entries are relative (optional).

    Yields:
        LogEntry    Parsed entry.
        Diagnostic  Diagnostic message generated during parsing.
    """

    # Always read the first line.
    line = log.readline()
    line_index: int = 1
    if len(line) == 0:
        yield Diagnostic(Location(file), Severity.Remark, "file is empty")
        return

    # Obtain the correct parser for the format.
    parser: Callable[[str], LogEntry | None]
    match format:
        case LogFormat.V1:
            parser = parse_v1_entry
        case LogFormat.V2:
            parser = lambda line: parse_v2_entry(line, today)
        case LogFormat.JSON:
            parser = parse_json_entry
        case _:
            # Detect the logfile format from the first line.
            if line[0].isdecimal():
                format = LogFormat.V1
                parser = parse_v1_entry
            elif line.startswith("["):
                format = LogFormat.V2
                parser = lambda line: parse_v2_entry(line, today)
            elif line.startswith("{"):
                format = LogFormat.JSON
                parser = parse_json_entry
            else:
                yield Diagnostic(
                    Location(file, line_index, 1),
                    Severity.Error,
                    "unable to detect format",
                    context=line,
                )
                return

    # Parse all lines in the logfile.
    last_entry: LogEntry | None = None
    while True:
        try:
            # Parse the next entry, and yield the old one if its done.
            if (entry := parser(line)) is not None:
                if last_entry is not None:
                    yield last_entry
                last_entry = entry
            elif last_entry is None:
                # Entry couldn't be parsed, so we assume its a continuation.
                # If no entry was parsed yet, we're losing data.
                yield Diagnostic(
                    Location(file, line_index, 1),
                    Severity.Error,
                    "unable to match entry pattern",
                    context=line,
                )
            else:
                last_entry = amend_entry(last_entry, line)
        except Exception as e:
            yield Diagnostic(
                Location(file, line_index),
                Severity.Warning,
                f"failed to parse entry: {e}",
                context=line,
            )

        line = log.readline()
        line_index += 1
        if len(line) == 0:
            break

    if last_entry is not None:
        yield last_entry


_GZIP_MAGIC = b"\x1f\x8b\x08"
_TZ_UTC = ZoneInfo("UTC")
_PIPE_PATH = Path("-")


def collect(
    input: Path,
    encoding: str = "iso8859-3",
    timezone: ZoneInfo | None = None,
    exclude: re.Pattern | None = None,
    recursive: bool = False,
    format: LogFormat | None = None,
) -> Iterator[Path | LogEntry | Diagnostic]:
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
            stderr.print(Severity.Remark, f"skipping excluded file '{input}'")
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
                for entry in parse_logfile(log, format=format, file=input, today=today):
                    if isinstance(entry, Diagnostic):
                        yield entry
                        continue

                    # Convert from local time to UTC.
                    yield replace(
                        entry,
                        timestamp=entry.timestamp.replace(tzinfo=timezone).astimezone(
                            _TZ_UTC
                        ),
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


def _make_utc(dt: datetime, local: ZoneInfo) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(_TZ_UTC)

    try:
        return dt.replace(tzinfo=local).astimezone(_TZ_UTC)
    except Exception as e:
        stderr.print(Severity.Error, f"unable to convert {dt} to UTC")
        raise Exit(1)


_Inputs = Annotated[
    list[Path],
    Argument(
        allow_dash=True,
        metavar="INPUT",
        help="Input file or directory, or - for stdin.",
        rich_help_panel="In- and Output",
    ),
]
_Output = Annotated[
    Path,
    Option(
        "--output",
        "-o",
        allow_dash=True,
        metavar="OUTPUT",
        help="Output file or directory, or - for stdout.",
        rich_help_panel="In- and Output",
    ),
]
_Encoding = Annotated[
    str,
    Option(
        "--encoding",
        metavar="ENCODING",
        callback=_is_encoding,
        help="Text encoding of the input logfiles.",
        rich_help_panel="In- and Output",
    ),
]
_TimeZone = Annotated[
    ZoneInfo,
    Option(
        "--timezone",
        metavar="TZINFO",
        parser=_parse_tzinfo,
        help="Timezone of the input logfiles.",
        rich_help_panel="In- and Output",
    ),
]
_Exclude = Annotated[
    re.Pattern | None,
    Option(
        "--exclude",
        "-E",
        metavar="REGEX",
        parser=_parse_regex,
        help="Regular expression matched against excluded logfile paths.",
        rich_help_panel="In- and Output",
    ),
]
_Recursive = Annotated[
    bool,
    Option(
        "--recursive",
        "-r",
        help="Whether to recursively visit subdirectories.",
        rich_help_panel="In- and Output",
    ),
]
_Format = Annotated[
    LogFormat | None,
    Option(
        "--format",
        "-f",
        help="Input format, or none to auto-detect.",
        rich_help_panel="In- and Output",
    ),
]
_Severity = Annotated[
    LogLevel,
    Option(
        "--severity",
        "-S",
        metavar="-1..6",
        help="Minimum severity.",
        rich_help_panel="Filtering",
    ),
]
ISO_FORMATS = [
    "%Y-%m-%d",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S%Z",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S%Z",
    "%Y-%m-%d %H:%M:%S%z",
]
_After = Annotated[
    datetime,
    Option(
        "--after",
        "-A",
        help="Lower bound on timestamp.",
        formats=ISO_FORMATS,
        metavar="ISO-8601",
        rich_help_panel="Filtering",
    ),
]
_Before = Annotated[
    datetime,
    Option(
        "--before",
        "-B",
        help="Upper bound on timestamp.",
        formats=ISO_FORMATS,
        metavar="ISO-8601",
        rich_help_panel="Filtering",
    ),
]
_Matches = Annotated[
    re.Pattern | None,
    Option(
        "--matches",
        "-m",
        parser=_parse_regex,
        metavar="REGEX",
        help="Regular expression matched against the message.",
        rich_help_panel="Filtering",
    ),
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
    oldest = datetime.max.replace(tzinfo=_TZ_UTC)
    newest = datetime.min.replace(tzinfo=_TZ_UTC)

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
        oldest = datetime.max.replace(tzinfo=_TZ_UTC)
        newest = datetime.min.replace(tzinfo=_TZ_UTC)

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
    inputs: _Inputs = [_PIPE_PATH],
    output: _Output = _PIPE_PATH,
    encoding: _Encoding = "iso8859-3",
    timezone: _TimeZone = "Europe/Berlin",  # type: ignore
    exclude: _Exclude = None,
    recursive: _Recursive = False,
    format: _Format = None,
    severity: _Severity = LogLevel.DEBUG,
    after: _After = datetime.min.replace(tzinfo=_TZ_UTC),
    before: _Before = datetime.max.replace(tzinfo=_TZ_UTC),
    matches: _Matches = None,
    stat: Annotated[
        bool, Option("--stat", help="Do not output JSON, only compute statistics.")
    ] = False,
    schema: Annotated[
        bool, Option("--schema", help="Show the JSON schema and exit.")
    ] = False,
):
    # Handle --schema option.
    if schema:
        stdout.print_json(data=LogEntry.model_json_schema())
        return

    after = _make_utc(after, timezone)
    before = _make_utc(before, timezone)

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
            for item in collect(
                input,
                encoding=encoding,
                timezone=timezone,
                exclude=exclude,
                recursive=recursive,
                format=format,
            ):
                if isinstance(item, Diagnostic):
                    # Handle diagnostic by printing it immediately.
                    stderr.print(item)
                    continue

                if isinstance(item, LogEntry):
                    if filter(item):
                        yield item
                    continue

                yield item

    # Handle --stat option.
    if stat:
        _stat(ingest())
        return

    if output.is_dir():
        # Write to files in directory.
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
            stderr.print(Severity.Error, f"{e}")
            raise Exit(1)
        finally:
            if file is not None:
                file.close()

        stdout.print(f"processed {num_instances} instance(s)", highlight=False)
    elif output == _PIPE_PATH:
        # Write to stdout.
        for item in ingest():
            if isinstance(item, Path):
                continue

            stdout.out(item.model_dump_json())
        return
    else:
        try:
            # Write to file.
            with output.open("wt", encoding="utf-8") as file:
                for item in ingest():
                    if isinstance(item, Path):
                        continue

                    file.write(item.model_dump_json())
                    file.write("\n")
        except Exception as e:
            stderr.print(Severity.Error, f"{e}")
            raise Exit(1)
