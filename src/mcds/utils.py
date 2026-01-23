from datetime import datetime
from gzip import GzipFile
from io import BufferedReader, BufferedWriter, TextIOWrapper, UnsupportedOperation
from mcds.diagnostic import Location, remark, PIPE_PATH
from pathlib import Path
import sys
from typing import BinaryIO, Final, Iterable, Iterator, Self, TextIO
from zoneinfo import ZoneInfo


class ParseError(ValueError):
    offset: int

    def __init__(self: Self, message: str, offset: int):
        super().__init__(message)
        self.offset = offset


TZ_UTC = ZoneInfo("UTC")


def make_utc(dt: datetime, local_timezone: ZoneInfo) -> datetime:
    """Converts a datetime value to UTC given a local timezone."""

    if dt.tzinfo is not None:
        return dt.astimezone(TZ_UTC)

    return dt.replace(tzinfo=local_timezone).astimezone(TZ_UTC)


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
