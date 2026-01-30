"""Collector for Minecraft server log entries.

The `Collector` abstract the task of parsing a set of inputs (files or instances) into
`LogEntry`s. The `with_logs` decorator can be used to declare a CLI entry point that
expects to work on parsed `LogEntry`s.
"""

from collections.abc import Iterable, Iterator
from datetime import datetime, tzinfo
from pathlib import Path
from stat import S_ISDIR
from typing import Annotated, Final, Protocol, Self

from msgspec import Struct
from rich.console import Console, ConsoleOptions, Group, RenderResult
from rich.live import Live
from rich.progress import (
    BarColumn,
    Progress,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.segment import Segment
from typer import Argument, Option


from .model import LogEntry
from .parser import LogFormat, parse_logfile
from mcds.cli.diagnostic import STDERR, error, warn
from mcds.cli.io import PIPE_PATH, TextInput
from mcds.cli.main import wraps_entry_point
from mcds.cli.source import Parsed
from mcds.cli.utils import (
    TZ_LOCAL,
    TZ_UTC,
    encoding_callback,
    render_timestamp,
    tzinfo_parser,
)
from mcds.utils import NotAnInstanceError


class Stats(Struct):
    """Collects statistics about `LogEntry`s."""

    count: int = 0
    """Number of entries visited."""
    oldest: datetime = datetime.max.replace(tzinfo=TZ_UTC)
    """Timestamp of the oldest visited entry."""
    newest: datetime = datetime.min.replace(tzinfo=TZ_UTC)
    """Timestamp of the newest visited entry."""

    def __iadd__(self: Self, rhs: Stats | LogEntry) -> "Stats":
        """Updates the cumulative statistics.

        Args:
            rhs (Stats | LogEntry): Source of the statistics.

        Returns:
            Stats: `self`
        """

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
) -> Iterator[Parsed[LogEntry]]:
    """Collects `LogEntry`s from the specified source.

    Args:
        source (Path): Source file or instance directory.
        encoding (str | None, optional): Source text encoding. Defaults to `None`.
        timezone (tzinfo | None, optional): Local timezone. Defaults to `TZ_LOCAL`.
        format (LogFormat | None, optional): Expected input format. Defaults to `None`.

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

    with TextInput(source, encoding=encoding, errors="backslashreplace") as file:
        yield from parse_logfile(file, local_time=local_time, format=format)


class Collector:
    """CLI-aware collector for Minecraft server log entries."""

    __slots__ = ("inputs", "encoding", "timezone", "format")

    inputs: tuple[Path, ...]
    encoding: str | None
    timezone: tzinfo | None
    format: LogFormat | None

    def __init__(
        self: Self,
        inputs: list[Path],
        *,
        encoding: str | None = None,
        timezone: tzinfo | None = TZ_LOCAL,
        format: LogFormat | None = None,
    ):
        """Creates a `Collector`.

        Args:
            source (Path): Source file or instance directory.
            encoding (str | None, optional): Source text encoding. Defaults to `None`.
            timezone (tzinfo | None, optional): Local timezone. Defaults to `TZ_LOCAL`.
            format (LogFormat | None, optional): Expected input format.
                Defaults to `None`.
        """
        self.inputs = tuple(inputs)
        self.encoding = encoding
        self.timezone = timezone
        self.format = format

    def _quiet_iter(self: Self) -> Iterator[Parsed[LogEntry]]:
        for input in self.inputs:
            yield from collect(
                input,
                encoding=self.encoding,
                timezone=self.timezone,
                format=self.format,
            )

    def _rich_iter(self: Self) -> Iterator[Parsed[LogEntry]]:
        INPUT_PROGRESS: Final = Progress(
            BarColumn(),
            TaskProgressColumn(show_speed=True),
            TextColumn("in '{task.description}'"),
        )
        INPUT_TASK: Final = INPUT_PROGRESS.add_task("", start=False, total=None)
        TOTAL_PROGRESS: Final = Progress(
            BarColumn(),
            TimeElapsedColumn(),
            TextColumn("processing {task.total} inputs"),
        )
        PROGRESS_GROUP: Final = Group(INPUT_PROGRESS, TOTAL_PROGRESS)

        with Live(PROGRESS_GROUP, console=STDERR, transient=True):
            TOTAL_TASK: Final = TOTAL_PROGRESS.add_task("", total=len(self.inputs))
            for input in self.inputs:
                INPUT_PROGRESS.reset(INPUT_TASK, description=input.__str__())
                try:
                    for entry in collect(input):
                        yield entry
                        INPUT_PROGRESS.advance(INPUT_TASK)
                except FileNotFoundError:
                    error(f"file '{input}' does not exist")
                except NotAnInstanceError as e:
                    error(f"{e}")
                except Exception as e:
                    error(f"in '{input}': {e.__str__()}")
                INPUT_PROGRESS.stop_task(INPUT_TASK)
            TOTAL_PROGRESS.stop_task(TOTAL_TASK)

    def __iter__(self: Self) -> Iterator[Parsed[LogEntry]]:
        if STDERR.quiet:
            return self._quiet_iter()
        else:
            return self._rich_iter()


class _WithLogsEntryPoint(Protocol):
    @staticmethod
    def __call__(*, log_entries: Iterable[Parsed[LogEntry]]): ...


def with_logs(entry_point: _WithLogsEntryPoint):
    """Wraps a CLI entry point to collect log entries."""

    @wraps_entry_point(entry_point, "log_entries")
    def wrapper(
        inputs: Annotated[
            list[Path],
            Argument(
                allow_dash=True,
                metavar="INPUT",
                help="Input file or directory, or '-' for stdin.",
                rich_help_panel="In- and Output",
            ),
        ] = [PIPE_PATH],
        *arguments,
        encoding: Annotated[
            str,
            Option(
                "--encoding",
                metavar="ENCODING",
                callback=encoding_callback,
                help="Text encoding of the input logfiles.",
                rich_help_panel="In- and Output",
            ),
        ] = "utf-8",
        timezone: Annotated[
            tzinfo,
            Option(
                "--timezone",
                metavar="TZINFO",
                parser=tzinfo_parser,
                help="Timezone in which to interpret local timestamps.",
                rich_help_panel="In- and Output",
            ),
        ] = TZ_LOCAL or TZ_UTC,
        format: Annotated[
            LogFormat | None,
            Option(
                "--format",
                "-f",
                help="Format of the input logfiles, defaults to auto-detect.",
                rich_help_panel="In- and Output",
            ),
        ] = None,
        **options,
    ):
        return entry_point(
            *arguments,
            log_entries=Collector(
                inputs, encoding=encoding, timezone=timezone, format=format
            ),
            **options,
        )

    return wrapper
