import codecs
from datetime import tzinfo
from pathlib import Path
import re
from typing import Generic, Iterator, Self, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from msgspec import Struct
from typer import BadParameter

from .diagnostic import Location

TZ_UTC = ZoneInfo("UTC")
ISO8601_FORMATS = [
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

T = TypeVar("T")


class Parsed(Generic[T], Struct):
    location: Location
    value: T


class ParseError(ValueError):
    offset: int

    def __init__(self: Self, message: str, offset: int):
        super().__init__(message)
        self.offset = offset


def find_instances(root: Path, recursive: bool = True) -> Iterator[Path]:
    """Detects all Minecraft server instances under the root."""

    if (root / "server.properties").is_file():
        yield root
        return

    if not recursive:
        return

    for subdir in root.iterdir():
        if not subdir.is_dir():
            continue

        yield from find_instances(subdir, True)


def encoding_callback(s: str) -> str:
    try:
        codecs.lookup(s)
        return s
    except LookupError:
        raise BadParameter(f"unknown encoding '{s}'")


def tzinfo_parser(s: str) -> tzinfo:
    try:
        return ZoneInfo(s)
    except ValueError:
        raise BadParameter(f"'{s}' is not a valid timezone key")
    except ZoneInfoNotFoundError:
        raise BadParameter(f"unknown timezone '{s}'")


def regex_parser(s: str) -> re.Pattern:
    try:
        return re.compile(s, re.M | re.U)
    except Exception as e:
        raise BadParameter(f"'{s!r}' is not a valid regular expression: {e}")
