from pathlib import Path
from typing import Generic, Iterator, Self, TypeVar
from zoneinfo import ZoneInfo

from msgspec import Struct

from .diagnostic import Location


T = TypeVar("T")


class Parsed(Generic[T], Struct):
    location: Location
    value: T


class ParseError(ValueError):
    offset: int

    def __init__(self: Self, message: str, offset: int):
        super().__init__(message)
        self.offset = offset


TZ_UTC = ZoneInfo("UTC")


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
