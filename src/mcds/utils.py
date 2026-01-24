"""Shared utilities."""

from pathlib import Path
from typing import Iterator, Self


class NotAnInstanceError(Exception):
    """Error indicating a directory does not contain a Minecraft server isntance."""

    def __init__(self: Self, path: Path):
        super().__init__(f"directory '{path}' is not a Minecraft server instance")


def find_instances(root: Path, *, recursive: bool = True) -> Iterator[Path]:
    """Detects all Minecraft server instances under the root."""

    if (root / "server.properties").is_file():
        yield root
        return

    if not recursive:
        return

    for subdir in root.iterdir():
        if not subdir.is_dir():
            continue

        yield from find_instances(subdir, recursive=True)
