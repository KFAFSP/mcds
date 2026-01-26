"""Collector for Minecraft server log entries."""

from datetime import datetime, tzinfo
from pathlib import Path
import re
from stat import S_ISDIR
from typing import Callable, Iterator, Self

from msgspec import Struct
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment

from .model import LogEntry, LogLevelFilter
from .parser import LogFormat, parse_logfile
from mcds.cli.diagnostic import remark, warn
from mcds.cli.io import PIPE_PATH, TextInput
from mcds.cli.utils import TZ_LOCAL, TZ_UTC, render_timestamp
from mcds.utils import NotAnInstanceError


def _contradiction(entry: LogEntry) -> bool:
    return False


def _tautology(entry: LogEntry) -> bool:
    return True


def make_filter(
    *conjunction: Callable[[LogEntry], bool],
    level: LogLevelFilter = LogLevelFilter("ALL"),
    after: datetime | None = None,
    before: datetime | None = None,
    matches: re.Pattern | None = None,
    systems: re.Pattern | None = None,
) -> Callable[[LogEntry], bool]:
    """Creates a conjunctive filter for `LogEntry`s.

    Args:
        level (LogLevelFilter, optional): Minimum severity level.
            Defaults to `ALL`.
        after (datetime | None, optional): Oldest timestamp (inclusive).
            Defaults to `None`.
        before (datetime | None, optional): Newest timestamp (inclusive).
            Defaults to `None`.
        matches (re.Pattern | None, optional): Required message pattern.
            Defaults to `None`.
        systems (re.Pattern | None, optional): Required system(s) pattern.
            Defaults to `None`.

    Returns:
        Callable[[LogEntry], bool]: Filter predicate.
    """

    terms = [*conjunction]

    if level.is_none or _contradiction in terms:
        return _contradiction

    if not level.is_all:
        terms.append(lambda x: level.matches(x.level))

    if after is not None:
        if after.tzinfo is None:
            after = after.astimezone()
        terms.append(lambda x: x.timestamp >= after)

    if before is not None:
        if before.tzinfo is None:
            before = before.astimezone()
        terms.append(lambda x: x.timestamp <= before)

    if matches is not None:
        terms.append(lambda x: any(matches.finditer(x.message)))

    if systems is not None:
        terms.append(lambda x: any(map(lambda y: any(systems.finditer(y)), x.systems)))

    if len(terms) == 0:
        return _tautology

    return lambda x: any(map(lambda term: term(x), terms))


class Stats(Struct):
    """Collects statistics about `LogEntry`s."""

    count: int = 0
    """Number of entries visited."""
    oldest: datetime = datetime.max.replace(tzinfo=TZ_UTC)
    """Timestamp of the oldest visited entry."""
    newest: datetime = datetime.min.replace(tzinfo=TZ_UTC)
    """Timestamp of the newest visited entry."""

    def __iadd__(self: Self, rhs: Stats | LogEntry) -> "Stats":
        if isinstance(rhs, LogEntry):
            self.count += 1
            self.oldest = min(self.oldest, rhs.timestamp)
            self.newest = max(self.newest, rhs.timestamp)
            return self

        self.count += rhs.count
        self.oldest = min(self.oldest, rhs.oldest)
        self.newest = max(self.newest, rhs.newest)
        return self

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield Segment("   count: ")
        yield Segment(f"{(count := self.count)}\n", console.get_style("repr.number"))

        if count == 0:
            return

        yield Segment("  oldest: ")
        yield from render_timestamp(self.oldest)
        yield Segment("\n  newest: ")
        yield from render_timestamp(self.newest)
        yield Segment(" (")
        yield Segment(
            f"{(self.newest - self.oldest).days}", console.get_style("repr.number")
        )
        yield Segment(" days later)\n")


def collect(
    source: Path,
    *,
    encoding: str | None = None,
    timezone: tzinfo | None = TZ_LOCAL,
    format: LogFormat | None = None,
    exclude: re.Pattern | None = None,
) -> Iterator[LogEntry]:
    """Collects `LogEntry`s from the specified source.

    Args:
        source (Path): Source file or instance directory.
        encoding (str | None, optional): Source text encoding. Defaults to `None`.
        timezone (tzinfo | None, optional): Local timezone. Defaults to `TZ_LOCAL`.
        format (LogFormat | None, optional): Expected input format. Defaults to `None`.
        exclude (re.Pattern | None, optional): Pattern of filenames to exclude.
            Defaults to `None`.

    Raises:
        FileNotFoundError: File `source` does not exist.
        NotAnInstanceError: Directory `source` is not a Minecraft server instance.

    Yields:
        LogEntry: Collected `LogEntry` in pseudo-chronological order.
    """

    # Handle sources expected on the file system.
    if source != PIPE_PATH:
        # This will raise a FileNotFoundError if the input doesn't exist.
        stat = source.stat()

        # Handle directory (instance) inputs first.
        if S_ISDIR(stat.st_mode):
            files = []

            if (logfile := source / "server.log").is_file():
                format = format or LogFormat.V1
                files.append(logfile)
            elif (logdir := source / "logs").is_dir():
                format = format or LogFormat.V2
                files.extend(sorted(logdir.glob("????-??-??*.log.gz")))
                if (latest := logdir / "latest.log").is_file():
                    files.append(latest)
            elif (source / "server.properties").is_file():
                warn(f"no logs found in instance '{source}'")
                return
            else:
                raise NotAnInstanceError(source)

            for file in files:
                yield from collect(
                    file,
                    encoding=encoding,
                    timezone=timezone,
                    format=format,
                    exclude=exclude,
                )
            return

        if stat.st_size == 0:
            # Avoid attempting to open empty files, which is a workaround for the mmap
            # bug on Windows platforms.
            return

        # Infer the local time the entries are relative to.
        local_time = datetime.fromtimestamp(stat.st_mtime).astimezone(timezone)
        try:
            local_time = datetime.fromisoformat(source.name[0:10]).astimezone(timezone)
        except ValueError:
            pass
    else:
        # Use the current instant.
        local_time = datetime.now().astimezone()

    if exclude and any(exclude.finditer(source.__str__())):
        remark(f"skipping excluded file '{source}'")
        return

    with TextInput(source, encoding=encoding, errors="backslashreplace") as file:
        for entry in parse_logfile(file, local_time=local_time, format=format):
            # We're throwing away the locations here.
            yield entry.value
