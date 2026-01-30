"""Parser for Minecraft server logfiles."""

from collections.abc import Callable, Iterator
from datetime import datetime, time
from enum import StrEnum
import re
from typing import Final

from dateutil.parser import parse as dateutil_parse
from msgspec import DecodeError
from msgspec.json import Decoder

from .model import LogEntry, LogLevel
from mcds.cli.diagnostic import Note
from mcds.cli.source import Parsed, ParseError, SourceText

_V1_PATTERN: Final = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[([^\]]+)\] (.*\n)"
)
_V2_PATTERN: Final = re.compile(r"\[([^\]]*)\]\s*")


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


def parse_v1_entry(text: str, local_time: datetime) -> LogEntry | None:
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
    except ValueError as e:
        raise ParseError("expected timestamp", end=match.end(1), cause=e)

    # Parse the level.
    try:
        level = LogLevel[match.group(2).upper()]
    except KeyError:
        level = LogLevel.UNDEFINED

    return LogEntry(timestamp, level, match.group(3))


def parse_v2_entry(text: str, local_time: datetime) -> LogEntry | None:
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
    if (match := _V2_PATTERN.match(text, pos)) is None:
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
        except ValueError as e:
            raise ParseError(
                "expected timestamp", pos + 1, length=len(timespec), cause=e
            )

    # Match the second system, which contains the level.
    pos = match.end()
    if (match := _V2_PATTERN.match(text, pos)) is None:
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
    while (match := _V2_PATTERN.match(text, pos)) is not None:
        systems.append(match.group(1))
        pos = match.end()

    if not text.startswith(": ", pos):
        raise ParseError("expected ': '", pos)

    return LogEntry(timestamp, level, text[pos + 2 :], tuple(systems))


LOG_DECODER: Final = Decoder(type=LogEntry)
"""Cached `msgspec` decoder for `LogEntry` instances."""


def parse_json_entry(text: str, local_time: datetime) -> LogEntry:
    """Parses a `LogEntry` in the JSON format.

    Args:
        text (str): Text to parse.
        local_time (datetime): Local reference timestamp.

    Returns:
        LogEntry | None: Parsed entry.

    Raises:
        ParseError: Error parsing JSON.
    """

    try:
        return LOG_DECODER.decode(text.__str__())
    except DecodeError as e:
        raise ParseError("invalid JSON", cause=e)


def parse_logfile(
    source: Iterator[SourceText],
    *,
    local_time: datetime = datetime.now().astimezone(),
    format: LogFormat | None = None,
) -> Iterator[Parsed[LogEntry]]:
    """Parses a Minecraft server logfile.

    Args:
        source (Iterator[SourceText]): Source to parse.
        local_time (datetime, optional): Local reference timestamp. Defaults to now.
        format (LogFormat | None, optional): `LogFormat` to parse as, or `None` to
            auto-detect. Defaults to `None`.

    Yields:
        Parsed[LogEntry]: Parsed `LogEntry` with `Location` information.
    """

    parser: Callable[[str, datetime], LogEntry | None]
    last_entry: Parsed[LogEntry]

    # Parse the first entry.
    for line in source:
        # Handle format detection.
        match format := format or LogFormat.detect(line):
            case LogFormat.V1:
                parser = parse_v1_entry
            case LogFormat.V2:
                parser = parse_v2_entry
            case LogFormat.JSON:
                parser = parse_json_entry
            case _:
                line.warn("unable to detect format")
                continue

        try:
            if (entry := parser(line, local_time)) is not None:
                last_entry = Parsed(line.location, entry)
                break
        except ParseError as e:
            line.at(e.offset).warn(e, notes=Note.of_cause(e.cause))
            continue

        line.warn("unable to match entry pattern")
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
            line.at(e.offset).warn(e, notes=Note.of_cause(e.cause))

    yield last_entry
