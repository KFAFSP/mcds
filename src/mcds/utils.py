"""Shared utilities."""

from collections.abc import Iterator
from datetime import datetime
from enum import EnumMeta
from pathlib import Path
import re
from typing import Annotated, Final, Self

from msgspec import Meta

type Instant = Annotated[datetime, Meta(tz=True)]
"""Represents an instant in time."""


_SNAKE_CASE_PATTERN: Final = re.compile(r"([a-z0-9])([A-Z])")


class NotAnInstanceError(Exception):
    """Error indicating a directory does not contain a Minecraft server isntance."""

    def __init__(self: Self, path: Path):
        super().__init__(f"directory '{path}' is not a Minecraft server instance")


def find_instances(root: Path, *, recursive: bool = True) -> Iterator[Path]:
    """Detects all Minecraft server instances under the root."""

    if (root / "server.properties").is_file():
        yield root
    elif recursive:
        for subdir in root.iterdir():
            if not subdir.is_dir():
                continue

            yield from find_instances(subdir, recursive=True)


def camel_case(id: str) -> str:
    """Converts an identifier into camelCase."""

    return f"{id[0].lower()}{id[1:]}"


def snake_case(id: str) -> str:
    """Converts an identifier into snake_case."""

    def _replace(m: re.Match) -> str:
        return f"{m[0]}_{m[1]}"

    return _SNAKE_CASE_PATTERN.sub(_replace, id).lower()


class ExtendEnumMeta(EnumMeta):
    """Allows extending an enum with new members."""

    def __new__(mcls, cls, bases, classdict, *, base_enum):
        members = {member.name: member.value for member in base_enum}
        classdict.update(members)
        return super().__new__(mcls, cls, bases, classdict)
