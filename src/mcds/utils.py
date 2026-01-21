from datetime import datetime
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo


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
