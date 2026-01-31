"""Main entry point for the Minecraft server logfile utility."""

from collections.abc import Iterable
from pathlib import Path
import sys
from typing import Annotated

from msgspec.json import schema as msgspec_schema
from rich.console import Console
from typer import Option, Typer

from mcds.utils import make_schema_hook

from .replay import with_events
from .events import AnyEvent, Event, EVENT_ENCODER, schema_hook as event_schema_hook
from mcds.cli.diagnostic import remark, STDERR
from mcds.cli.io import BinaryOutput, PIPE_PATH
from mcds.cli.main import run


app = Typer()
"""`replay` subcommand."""


@app.command(
    "replay",
    short_help="Replay Minecraft server logfiles.",
    help="""Replay Minecraft server logfiles.

    Allows replaying Minecraft server logfiles to reproduce a sequence of events
    that describes the server session. Varying levels of replays exist, which provide
    different kinds of information.""",
)
@with_events
def _main(
    events: Iterable[Event],
    *,
    output: Annotated[
        Path | None,
        Option(
            "--output",
            "-o",
            allow_dash=True,
            metavar="OUTPUT",
            help="Output file, or '-' for stdout.",
            rich_help_panel="In- and Output",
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
        stdout.print_json(
            data=msgspec_schema(
                AnyEvent, schema_hook=make_schema_hook(event_schema_hook)
            )
        )
        return

    if output == PIPE_PATH and sys.stdout.isatty():
        remark("rendering pretty results to STDERR")
        for event in events:
            STDERR.print(event)
    elif output:
        with BinaryOutput(output, gzip=gzip) as file:
            for event in events:
                file.write(EVENT_ENCODER.encode(event))
                file.write(b"\n")
    else:
        for event in events:
            pass


if __name__ == "__main__":
    run(app)
