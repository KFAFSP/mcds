"""Utilities for the command line interface."""

import codecs
from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path
import re
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from click import BadParameter
from rich.console import RenderResult
from rich.segment import Segment
from rich.text import Text

from mcds.utils import Instant

TZ_LOCAL: Final = datetime.now().astimezone().tzinfo
"""Local timezone."""
TZ_UTC: Final = ZoneInfo("UTC")
"""UTC timezone."""


ISO8601_FORMATS: Final = [
    "%Y",
    "%Y-%m",
    "%Y-%m-%d",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S%Z",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S%Z",
    "%Y-%m-%d %H:%M:%S%z",
]
"""List of acceptable datetime formats."""


def relative_to_cwd(path: Path) -> Path:
    """Obtains a path relative to the current working directory."""

    return path.absolute().relative_to(Path.cwd(), walk_up=True)


def encoding_callback(s: str) -> str:
    """Verifies that the input is a known codec."""

    try:
        codecs.lookup(s)
        return s
    except LookupError:
        raise BadParameter(f"unknown encoding {s!r}")


def instant_callback(dt: datetime | None) -> Instant | None:
    """Ensures that the input has a fixed timezone."""

    if dt is not None and dt.tzinfo is None:
        return dt.astimezone()

    return dt


def tzinfo_parser(s: str | tzinfo) -> tzinfo:
    """Parses a `tzinfo`."""

    if isinstance(s, tzinfo):
        return s

    try:
        return ZoneInfo(s)
    except ValueError:
        raise BadParameter(f"{s!r} is not a valid timezone key")
    except ZoneInfoNotFoundError:
        raise BadParameter(f"unknown timezone {s!r}")


def regex_parser(s: str | re.Pattern) -> re.Pattern:
    """Parses and compiles `re.Pattern`."""

    if isinstance(s, re.Pattern):
        return s

    try:
        return re.compile(s, re.M | re.U)
    except Exception as e:
        raise BadParameter(f"{s!r} is not a valid regular expression: {e}")


def render_timestamp(ts: datetime | date | time) -> RenderResult:
    """Renders an ISO8601 timestamp to the console."""

    if isinstance(ts, (datetime, date)):
        yield Text(
            f"{ts.year:04d}-{ts.month:02d}-{ts.day:02d}", style="timestamp.date", end=""
        )

    if isinstance(ts, datetime):
        yield Segment(" ")

    if isinstance(ts, (datetime, time)):
        yield Text(
            f"{ts.hour:02d}:{ts.minute:02d}:{ts.second:02d}",
            style="timestamp.time",
            end="",
        )

    if isinstance(ts, datetime):
        if (offset := ts.utcoffset()) is not None:
            if offset == timedelta():
                offset_spec = "Z"
            else:
                hours, remainder = divmod(offset.seconds, 3600)
                minutes = remainder // 60
                offset_spec = f"{hours:+03d}:{minutes:02d}"

            yield Text(offset_spec, style="timestamp.timezone", end="")
