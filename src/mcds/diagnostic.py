from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import IntEnum
from pathlib import Path
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.style import Style
from typer import Exit
from typing import Final, Self

suppress_warnings = ContextVar("suppress_warnings", default=False)
error_counter = ContextVar("error_counter", default=0)

_LOCATION_STYLE: Final = Style(bold=True, color="green")
_UNKNOWN_LOCATION: Final = Segment("<unknown location>", _LOCATION_STYLE)


@dataclass(frozen=True)
class Location:
    file: Path | None = field(default=None)
    line: int | None = field(default=None)
    column: int | None = field(default=None)

    def replace(self: Self, **changes) -> Location:
        return replace(self, **changes)

    def __bool__(self: Self) -> bool:
        return self.file is not None or self.line is not None

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if self.file is not None:
            path = self.file.absolute().relative_to(Path.cwd(), walk_up=True)
            yield Segment(path.__str__(), _LOCATION_STYLE)

        if self.line is not None:
            yield Segment(f":{self.line}", _LOCATION_STYLE)
            if self.column is not None:
                yield Segment(f":{self.column}", _LOCATION_STYLE)
        elif self.file is None:
            yield _UNKNOWN_LOCATION


_ERROR: Final = Segment("error: ", Style(color="red", bold=True))
_WARNING: Final = Segment("warning: ", Style(color="magenta", bold=True))
_REMARK: Final = Segment("remark: ", Style(color="blue", bold=True))


class Severity(IntEnum):
    Error = 0
    Warning = 1
    Remark = 2

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        match self:
            case Severity.Error:
                yield _ERROR
            case Severity.Warning:
                yield _WARNING
            case Severity.Remark:
                yield _REMARK


_NOTE: Final = Segment("note: ", Style(color="cyan", bold=True))


def _render_context(context: str, location: Location | None) -> RenderResult:
    line = location is not None and location.line
    if line is not None:
        yield Segment(f"{line:>5} ", _LOCATION_STYLE)
        yield Segment("| ")
    else:
        yield Segment("      | ")

    yield Segment(context.replace("\n", ""))

    column = location is not None and location.column
    if column is not None:
        yield Segment("\n      | ")
        yield Segment(f"{" "*(column-1)}^", _LOCATION_STYLE)


_LINE_BREAK: Final = Segment("\n")


@dataclass(frozen=True)
class Note:
    message: str
    location: Location | None = field(default=None)
    context: str | None = field(default=None)

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if self.location:
            yield self.location
            yield Segment(": ", _LOCATION_STYLE)

        yield _NOTE
        yield Segment(self.message)

        if self.context is not None:
            yield _LINE_BREAK
            yield from _render_context(self.context, self.location)

        yield _LINE_BREAK


_MESSAGE_STYLE: Final = Style(bold=True)


@dataclass(frozen=True)
class Diagnostic:
    location: Location
    severity: Severity
    message: str
    context: str | None = field(default=None)
    notes: tuple[Note, ...] = field(default=())

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if self.location:
            yield self.location
            yield Segment(": ", _LOCATION_STYLE)

        yield self.severity
        yield Segment(self.message, _MESSAGE_STYLE)

        if self.context is not None:
            yield _LINE_BREAK
            yield from _render_context(self.context, self.location)

        yield _LINE_BREAK
        for note in self.notes:
            yield note


stdout = Console()
stderr = Console(stderr=True)


def report(diag: Diagnostic, exit: int | None = None):
    """Reports a diagnostic and conditionally aborts the program."""

    if diag.severity == Severity.Error or not suppress_warnings.get():
        stderr.print(diag)

    if exit is not None:
        raise Exit(exit)
    elif diag.severity == Severity.Error:
        error_counter.set(error_counter.get() + 1)


def error(*args, exit: int | None = None):
    """Reports an error and conditionally aborts the program."""

    stderr.print(Severity.Error, *args, style=_MESSAGE_STYLE)

    if exit is not None:
        raise Exit(exit)
    else:
        error_counter.set(error_counter.get() + 1)


def warn(*args):
    """Reports a warning."""

    if suppress_warnings.get():
        return

    stderr.print(Severity.Warning, *args, style=_MESSAGE_STYLE)


def remark(*args):
    """Reports a remark."""

    if suppress_warnings.get():
        return

    stderr.print(Severity.Remark, *args)
