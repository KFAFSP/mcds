"""Diagnostic engine.

Implements a simple diagnostic engine for emitting errors, warnings and remarks,
optionally attached to file locations, to `sys.stderr`. In addition, manages the
`STDERR` rich console and global verbosity switches.

Diagnostics are modeled after LLVM / MLIR, but without a `SourceMgr`.
"""

from contextvars import ContextVar
from enum import IntEnum
from pathlib import Path
from typing import Callable, Final, Iterator, Literal, Self, TypeAlias, TypeVar

from msgspec import Struct
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.style import Style
from typer import Exit


_ERROR: Final = Segment("error: ", Style(color="red", bold=True))
_WARNING: Final = Segment("warning: ", Style(color="magenta", bold=True))
_REMARK: Final = Segment("remark: ", Style(color="blue", bold=True))
_NOTE: Final = Segment("note: ", Style(color="cyan", bold=True))
_BOLD: Final = Style(bold=True)
_LOCATION: Final = Style(color="green", bold=True)
_STDIN: Final = Segment("<stdin>", _LOCATION)
_NEWLINE: Final = Segment("\n")
_CARET: Final = Segment("^", _LOCATION)


def relative_to_cwd(path: Path) -> Path:
    """Obtains a path relative to the current working directory."""

    return path.expanduser().absolute().relative_to(Path.cwd(), walk_up=True)


class Severity(IntEnum):
    """Indicates a diagnostic severity level."""

    Error = 1
    """An error that will eventually cause the program to exit with code 1."""
    Warning = 0
    """A warning that indicates potentially undesired behavior or data loss."""
    Remark = -1
    """An informative remark with no bearing on the program result."""

    def __str__(self: Self) -> str:
        return self.name

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> Iterator[Segment]:
        match self:
            case Severity.Error:
                yield _ERROR
            case Severity.Warning:
                yield _WARNING
            case Severity.Remark:
                yield _REMARK


class Location(Struct, omit_defaults=True):
    """Represents a location inside a file."""

    file: Path
    """Path to the file, or '-' for stdin."""
    line: int | None = None
    """Line number (optional)."""
    column: int | None = None
    """Character offset in the line (optional)."""

    def at(self: Self, column: int | None = 0, line: int | None = None) -> Location:
        """Obtains an updated copy of this `Location`.

        Args:
            column (int, optional): New character offset in the line, or `None` to
                remove it. Defaults to `0`.
            line (int | None, optional): New line number, or `None` to leave it
                unchanged. Defaults to `None`.
        """

        return Location(self.file, line or self.line, column)

    def __str__(self: Self) -> str:
        result: str
        if (file := self.file) != Path("-"):
            result = file.name
        else:
            result = _STDIN.text

        if (line := self.line) is not None:
            result += f":{line}"
            if (column := self.column) is not None:
                result += f":{column}"

        return result

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> Iterator[Segment]:
        if (file := self.file) != Path("-"):
            relative = relative_to_cwd(file)
            yield Segment(relative.__str__(), _LOCATION)
        else:
            yield _STDIN

        if (line := self.line) is not None:
            yield Segment(f":{line}", _LOCATION)
            if (column := self.column) is not None:
                yield Segment(f":{column}", _LOCATION)


def _render_context(context: str, location: Location | None) -> RenderResult:
    """Renders a diagnostic context for rich consoles.

    Args:
        context (str):  Context string, which must be the line if `location` is valid.
        location (Location | None, optional): `Location` attached to the context.
            Defaults to `None`.
    """
    if location is not None and (line := location.line) is not None:
        prefix = f"{line:>5} "
        yield Segment(prefix, _LOCATION)
        yield Segment(f"| {context}")
        if (column := location.column) is not None:
            yield _NEWLINE
            yield Segment(f"{' ' * len(prefix)}|{' ' * column}")
            yield _CARET
    else:
        yield Segment(f"      | {context}")


class Note(Struct, omit_defaults=True):
    """Holds supplementary information to a `Diagnostic`."""

    message: str
    """Message string."""
    location: Location | None = None
    """Attached location (optional)."""
    context: str | None = None
    """Attached context at the location (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if (location := self.location) is not None:
            yield location

        yield _NOTE
        yield Segment(self.message)

        if (context := self.context) is not None:
            yield _NEWLINE
            yield from _render_context(context, self.location)


class Diagnostic(Struct, omit_defaults=True):
    """Represents a diagnostic message generated by the program."""

    severity: Severity
    """Severity of this diagnostic."""
    message: str
    """Message string."""
    location: Location | None = None
    """Attached `Location` (optional)."""
    context: str | None = None
    """Attached context at the location (optional)."""
    notes: tuple[Note, ...] = ()
    """Notes attached to this diagnostic (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if (location := self.location) is not None:
            yield location
            yield Segment(": ", _LOCATION)

        yield self.severity
        yield Segment(self.message, _BOLD)
        yield _NEWLINE

        if (context := self.context) is not None:
            yield from _render_context(context, self.location)
            yield _NEWLINE

        for note in self.notes:
            yield note
            yield _NEWLINE


STDERR: Final[Console] = Console(stderr=True)
"""Rich console that writes to `sys.stderr`."""

ERROR_COUNT: Final[ContextVar[int]] = ContextVar("error_count", default=0)
"""Tracks the number of errors emitted by the default `diagnostic_handler`."""

DIAGNOSTIC_LEVEL_QUIET: Final = 100
"""Value for DIAGNOSTIC_LEVEL that suppresses all diagnostics."""

DIAGNOSTIC_LEVEL: Final[ContextVar[Severity | Literal[100]]] = ContextVar(
    "diagnostic_level", default=Severity.Warning
)
"""Configures a severity filter for the default `diagnostic_handler`."""

DiagnosticHandler = Callable[[Diagnostic], bool]
"""Type of a diagnostic handler function.

A `DiagnosticHandler` processes diagnostics emitted by the program. The handler
returns a `bool` that indicates if the diagnostic was handled. If it wasn't,
the diagnostic engine may invoke other handlers, or terminate the program.

Args:
    diag (Diagnostic): `Diagnostic` to handle.

Returns:
    bool: Whether `diag` was handled.
"""


def diagnostic_handler(diag: Diagnostic) -> bool:
    """Implements a default diagnostic handler.

    Increments the `ERROR_COUNT` when an error is handled, and prints the
    diagnostic to `STDERR` if it passes the `DIAGNOSTIC_LEVEL` filter. Always
    returns `True`.

    Args:
        diag (Diagnostic): `Diagnostic` to handle.

    Returns:
        `True`
    """

    if diag.severity == Severity.Error:
        ERROR_COUNT.set(ERROR_COUNT.get() + 1)

    if diag.severity >= DIAGNOSTIC_LEVEL.get():
        STDERR.print(diag)

    return True


DIAGNOSTIC_HANDLER: Final[ContextVar[DiagnosticHandler]] = ContextVar(
    "diagnostic_handler", default=diagnostic_handler
)
"""Installs a global diagnostic handler.

See `DiagnosticHandler` for more information on handlers.
"""


def error(*args, exit: int = 0):
    """Emits an error, and optionally terminates the program.

    Args:
        exit (int, optional): Terminates the program with the given code if non-zero.
            Defaults to 0.
    """

    if Severity.Error >= DIAGNOSTIC_LEVEL.get():
        STDERR.print(Severity.Error, *args, style=_BOLD)

    if exit != 0:
        raise Exit(exit)


def warn(*args):
    """Emits a warning."""

    if Severity.Warning >= DIAGNOSTIC_LEVEL.get():
        STDERR.print(Severity.Warning, *args, style=_BOLD)


def remark(*args):
    """Emits a remark."""

    if Severity.Remark >= DIAGNOSTIC_LEVEL.get():
        STDERR.print(Severity.Remark, *args, style=_BOLD)


def note(*args):
    """Emits a note."""

    if Severity.Remark >= DIAGNOSTIC_LEVEL.get():
        STDERR.print(_NOTE, *args)


def emit(diag: Diagnostic):
    """Emits a `Diagnostic` using the current handler."""

    if not DIAGNOSTIC_HANDLER.get()(diag):
        error("unhandled diagnostic", 1)


T: Final = TypeVar("T", contravariant=True)
Stream: TypeAlias = Iterator[T | Diagnostic]
"""Iterator that yields contravariant `T`s or `Diagnostic`s."""


def check(stream: Stream[T]) -> Iterator[T]:
    """Yields all `T`s in the stream, emitting contained `Diagnostic`s."""

    for item in stream:
        if isinstance(item, Diagnostic):
            emit(item)
            continue

        yield item
