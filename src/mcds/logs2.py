"""Models Minecraft server logfiles."""

from datetime import datetime, time
from enum import IntEnum, StrEnum
import re
from typing import Annotated, Callable, Final, Iterable, Iterator, Self

from dateutil.parser import parse as dateutil_parse
from msgspec import DecodeError, Meta, Struct
from msgspec.json import Decoder
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.style import Style
from typer import Typer

from .diagnostic import Severity, Stream
from .io import SourceText
from .utils import Parsed, ParseError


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


app = Typer()
