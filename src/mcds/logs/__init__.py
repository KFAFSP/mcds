"""Main entry point for the Minecraft server logfile utility."""

from datetime import datetime, tzinfo
from pathlib import Path
import re
from stat import S_ISDIR
import sys
from typing import Annotated, Callable, Final, Iterable, Iterator, Self

from msgspec import Struct
from msgspec.json import Encoder, schema as msgspec_schema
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
from typer import Argument, BadParameter, Option, Typer

from mcds.cli.diagnostic import error, ERROR_COUNT, remark, STDERR, warn
from mcds.cli.io import BinaryOutput, PIPE_PATH, TextInput
from mcds.cli.utils import (
    instant_callback,
    encoding_callback,
    ISO8601_FORMATS,
    regex_parser,
    TZ_LOCAL,
    TZ_UTC,
    render_timestamp,
    tzinfo_parser,
)
from mcds.utils import find_instances, NotAnInstanceError
from .model import LogEntry, LogLevel, LogLevelFilter
from .parser import LogFormat, parse_logfile

_INPUT_PROGRESS: Final = Progress(
    BarColumn(),
    TaskProgressColumn(show_speed=True),
    TextColumn("in '{task.description}'"),
)
_TOTAL_PROGRESS: Final = Progress(
    BarColumn(), TimeElapsedColumn(), TextColumn("processing {task.total} inputs")
)
_PROGRESS_GROUP: Final = Group(_INPUT_PROGRESS, _TOTAL_PROGRESS)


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


def _level_parser(s: str | LogLevelFilter) -> LogLevelFilter:
    if isinstance(s, LogLevelFilter):
        return s

    try:
        return LogLevelFilter(s.upper())
    except KeyError:
        ALLOWED = [x.name for x in LogLevel] + ["ALL", "NONE"]
        raise BadParameter(f"{s!r} is not one of {', '.join(ALLOWED)}")


class _Stats(Struct):
    count: int = 0
    oldest: datetime = datetime.max.replace(tzinfo=TZ_UTC)
    newest: datetime = datetime.min.replace(tzinfo=TZ_UTC)
    instance: Path | None = None

    def accept(self: Self, entry: LogEntry):
        self.count += 1
        self.oldest = min(self.oldest, entry.timestamp)
        self.newest = max(self.newest, entry.timestamp)

    def __iadd__(self: Self, stats: _Stats) -> "_Stats":
        self.count += stats.count
        self.oldest = min(self.oldest, stats.oldest)
        self.newest = max(self.newest, stats.newest)
        return self

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if (instance := self.instance) is not None:
            yield Segment("instance: ")
            yield Segment(f"'{instance}'\n", console.get_style("location.file"))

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


def _make_filter(
    level: LogLevelFilter,
    after: datetime | None,
    before: datetime | None,
    matches: re.Pattern | None,
    systems: re.Pattern | None,
) -> Callable[[LogEntry], bool]:
    filters: list[Callable[[LogEntry], bool]] = []
    if level.is_none:
        return lambda x: False
    elif not level.is_all:
        filters.append(lambda x: level.matches(x.level))
    if after is not None:
        if after.tzinfo is None:
            after = after.astimezone()
        filters.append(lambda x: x.timestamp >= after)
    if before is not None:
        if before.tzinfo is None:
            before = before.astimezone()
        filters.append(lambda x: x.timestamp <= before)
    if matches is not None:
        filters.append(lambda x: any(matches.finditer(x.message)))
    if systems is not None:
        filters.append(
            lambda x: any(map(lambda y: any(systems.finditer(y)), x.systems))
        )
    return lambda x: all(map(lambda y: y(x), filters))


app = Typer()
"""`logs` subcommand."""


@app.command(
    "logs",
    short_help="Process Minecraft server logfiles.",
    help="""Process Minecraft server logfiles.

    Allows validating, collecting and filtering logfiles generated by Minecraft
    servers. MCDS defines its own format for structured logs, which is given by
    a JSON schema. This tool can collect logs in any format (including logs
    compressed with gzip) and produce JSON.""",
)
def _main(
    inputs: Annotated[
        list[Path],
        Argument(
            allow_dash=True,
            metavar="INPUT",
            help="Input file or directory, or '-' for stdin.",
            rich_help_panel="In- and Output",
        ),
    ] = [PIPE_PATH],
    output: Annotated[
        Path | None,
        Option(
            "--output",
            "-o",
            allow_dash=True,
            metavar="OUTPUT",
            help="Output file or directory, or '-' for stdout.",
            rich_help_panel="In- and Output",
        ),
    ] = None,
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
    exclude: Annotated[
        re.Pattern | None,
        Option(
            "--exclude",
            "-E",
            metavar="REGEX",
            parser=regex_parser,
            help="Excludes files with paths matching a regular expresion.",
            rich_help_panel="In- and Output",
        ),
    ] = None,
    recursive: Annotated[
        bool,
        Option(
            "--recursive",
            "-r",
            help="Recursively detect instances in the input directory.",
            rich_help_panel="In- and Output",
        ),
    ] = False,
    format: Annotated[
        LogFormat | None,
        Option(
            "--format",
            "-f",
            help="Format of the input logfiles, defaults to auto-detect.",
            rich_help_panel="In- and Output",
        ),
    ] = None,
    level: Annotated[
        LogLevelFilter,
        Option(
            "--level",
            "-L",
            metavar="LEVEL",
            parser=_level_parser,
            help="Filters for a minimum severity level.",
            rich_help_panel="Filtering",
        ),
    ] = LogLevelFilter("ALL"),
    after: Annotated[
        datetime,
        Option(
            "--after",
            "-A",
            help="Filters for timestamps after an inclusive instant.",
            formats=ISO8601_FORMATS,
            callback=instant_callback,
            metavar="ISO-8601",
            rich_help_panel="Filtering",
        ),
    ] = datetime.min.replace(tzinfo=TZ_UTC),
    before: Annotated[
        datetime,
        Option(
            "--before",
            "-B",
            help="Filters for timestamps before an inclusive instant.",
            formats=ISO8601_FORMATS,
            callback=instant_callback,
            metavar="ISO-8601",
            rich_help_panel="Filtering",
        ),
    ] = datetime.max.replace(tzinfo=TZ_UTC),
    matches: Annotated[
        re.Pattern | None,
        Option(
            "--matches",
            "-m",
            parser=regex_parser,
            metavar="REGEX",
            help="Filters for messages matching a given regular expression.",
            rich_help_panel="Filtering",
        ),
    ] = None,
    systems: Annotated[
        re.Pattern | None,
        Option(
            "--systems",
            "-s",
            parser=regex_parser,
            metavar="REGEX",
            help="Filters for systems matching a given regular expression.",
            rich_help_panel="Filtering",
        ),
    ] = None,
    gzip: Annotated[
        bool,
        Option(
            "--gzip",
            "-z",
            help="Compress the output using gzip.",
            rich_help_panel="In- and Output",
        ),
    ] = False,
    schema: Annotated[
        bool, Option("--schema", help="Print the JSON schema to stdout and exit.")
    ] = False,
):
    # Handle --schema option.
    if schema:
        stdout = Console()
        stdout.print_json(data=msgspec_schema(LogEntry))
        return

    # Cache some things we're going to need.
    encoder = Encoder()
    predicate = _make_filter(level, after, before, matches, systems)
    total = _Stats()
    live = Live(_PROGRESS_GROUP, console=STDERR, transient=True)
    input_task = _INPUT_PROGRESS.add_task("", start=False, total=None)
    total_task = _TOTAL_PROGRESS.add_task("", start=False, total=len(inputs))

    def _collect(source: Path, display_as: str | None = None) -> Iterable[LogEntry]:
        entries = collect(
            source,
            encoding=encoding,
            timezone=timezone,
            format=format,
            exclude=exclude,
        )

        _INPUT_PROGRESS.reset(input_task, description=display_as or source.__str__())
        try:
            for entry in filter(predicate, entries):
                yield entry
                _INPUT_PROGRESS.advance(input_task)
        finally:
            _INPUT_PROGRESS.stop_task(input_task)

    def _collect_all() -> Iterable[LogEntry]:
        _TOTAL_PROGRESS.start_task(total_task)
        for input in inputs:
            try:
                yield from _collect(input)
            except FileNotFoundError:
                error(f"file '{input}' does not exist")
            except NotAnInstanceError as e:
                error(e)
            except Exception as e:
                error(f"in '{input}': {e.__str__()}")
            _TOTAL_PROGRESS.advance(total_task)
        _TOTAL_PROGRESS.stop_task(total_task)

    # Handle --recursive option.
    if recursive:
        if len(inputs) > 1:
            raise BadParameter("--recursive requires single input", param_hint="INPUT")

        if not inputs[0].is_dir():
            raise BadParameter(
                "--recursive requires an input directory", param_hint="INPUT"
            )

        if output == PIPE_PATH:
            raise BadParameter(
                "--recursive must output to a directory", param_hint="OUTPUT"
            )

        # Cache the output filename suffix.
        suffix = ".jsonl.gz" if gzip else ".jsonl"

        # Find and process all instances.
        # FIXME: This could run in parallel, but msgspec does not support being loaded
        #        in subinterpreters yet, so its pointless for now.
        live.start()
        _TOTAL_PROGRESS.reset(total_task, description="processing instances...")
        for instance in find_instances(inputs[0]):
            relative = instance.relative_to(inputs[0], walk_up=True)
            stats = _Stats(instance=relative)

            try:
                if output:
                    target = (output / relative).with_suffix(relative.suffix + suffix)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with BinaryOutput(target, gzip=gzip) as file:
                        for entry in _collect(instance, relative.__str__()):
                            stats.accept(entry)
                            file.write(encoder.encode(entry))
                            file.write(b"\n")
                else:
                    for entry in _collect(instance, relative.__str__()):
                        stats.accept(entry)
            except Exception as e:
                error(f"in '{relative}': {e.__str__()}")

            STDERR.print(stats)
            STDERR.print()
            total += stats
    else:
        if output == PIPE_PATH and sys.stdout.isatty():
            remark("rendering pretty results to STDERR")
            live.start()
            for entry in _collect_all():
                total.accept(entry)
                STDERR.print(entry)
        elif output:
            with BinaryOutput(output, gzip=gzip) as file:
                live.start()
                for entry in _collect_all():
                    total.accept(entry)
                    file.write(encoder.encode(entry))
                    file.write(b"\n")
        else:
            live.start()
            for entry in _collect_all():
                total.accept(entry)

    live.stop()
    STDERR.rule("Total")
    STDERR.print(total)


if __name__ == "__main__":
    try:
        app()
    except SystemExit as e:
        if e.code != 0:
            exit(e.code)

    # Check for non-zero ERROR_COUNT to indicate a run failure regardless.
    num_errors = ERROR_COUNT.get()
    exit(0 if num_errors == 0 else 1)
