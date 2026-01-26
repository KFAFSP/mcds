"""Diagnostic engine for the command line.

Implements a simple diagnostic engine for emitting errors, warnings and remarks,
optionally attached to file locations, to `sys.stderr`. In addition, manages the
`STDERR` rich console and global verbosity switches.

Diagnostics are modeled after LLVM / MLIR, but without a `SourceMgr`. Instead, a
diagnostic that wants to deliver some source context must be created with it.
This also allows diagnostics to show contexts that are not present in any memory
buffers, unlike LLVM.
"""

from contextvars import ContextVar
from enum import IntEnum
from pathlib import Path
from typing import Callable, Final, Iterable, Iterator, Literal, Self

from msgspec import Struct
from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.segment import Segment
from rich.text import Text
from typer import Exit

from .utils import relative_to_cwd
from .theme import THEME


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
        yield Segment(
            f"{self.name.lower()}: ", console.get_style(f"severity.{self.name}")
        )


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
            result = "<stdin>"

        if (line := self.line) is not None:
            result += f":{line}"
            if (column := self.column) is not None:
                result += f":{column}"

        return result

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> Iterator[Segment]:
        if (file := self.file) != Path("-"):
            relative = relative_to_cwd(file).__str__()
        else:
            relative = "<stdin>"

        yield Segment(relative.__str__(), console.get_style("location.file"))

        if (line := self.line) is not None:
            yield Segment(f":{line}", console.get_style("location.line"))
            if (column := self.column) is not None:
                yield Segment(f":{column}", console.get_style("location.column"))


def _render_context(context: RenderableType, location: Location | None) -> RenderResult:
    """Renders a diagnostic context for rich consoles.

    Args:
        context (RenderableType):  Context, which must be the line if `location` is valid.
        location (Location | None, optional): `Location` attached to the context.
            Defaults to `None`.
    """
    if location is not None and (line := location.line) is not None:
        prefix = f"{line:>5} "
        yield Text(prefix, style="location.line", end="")
        yield Segment(f"| {context}")
        if (column := location.column) is not None:
            yield Segment(f"\n{' ' * len(prefix)}|{' ' * column}")
            yield Text("^", style="location.column")
    elif isinstance(context, str):
        yield Segment(f"      | {context}\n")
    else:
        yield Segment("      | ")
        yield context


class Note(Struct, omit_defaults=True):
    """Holds supplementary information to a `Diagnostic`."""

    message: str
    """Message string."""
    location: Location | None = None
    """Attached location (optional)."""
    context: RenderableType | None = None
    """Attached context at the location (optional)."""

    @classmethod
    def of_cause(cls, e: Exception | None) -> Iterator[Note]:
        """Yields a `Note` for an `Exception`, if any."""

        if e is None:
            return
        yield Note(e.__str__())

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if (location := self.location) is not None:
            yield location
            yield Segment(": ", console.get_style("diagnostic.Note"))

        yield Segment("note: ", console.get_style("severity.Note"))
        yield Segment(self.message, console.get_style("diagnostic.Note"))

        if (context := self.context) is not None:
            yield Segment("\n")
            yield from _render_context(context, self.location)
        else:
            yield Segment("\n")


class Diagnostic(Struct, omit_defaults=True):
    """Represents a diagnostic message generated by the program."""

    severity: Severity
    """Severity of this diagnostic."""
    message: str
    """Message string."""
    location: Location | None = None
    """Attached `Location` (optional)."""
    context: RenderableType | None = None
    """Attached context at the location (optional)."""
    notes: tuple[Note, ...] = ()
    """Notes attached to this diagnostic (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if (location := self.location) is not None:
            yield location
            yield Segment(": ", console.get_style(f"diagnostic.{self.severity}"))

        yield self.severity
        yield Segment(self.message, console.get_style(f"diagnostic.{self.severity}"))
        yield Segment("\n")

        if (context := self.context) is not None:
            yield from _render_context(context, self.location)

        for note in self.notes:
            yield note


STDERR: Final[Console] = Console(stderr=True, theme=THEME)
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


def error(
    message: str,
    *,
    location: Location | None = None,
    context: RenderableType | None = None,
    notes: Iterable[Note] = (),
    exit: int = 0,
):
    """Emits an error, and optionally terminates the program.

    Args:
        message (str): Message string.
        location (Location | None, optional): Attached `Location`. Defaults to `None`.
        context (RenderableType | None, optional): Attached context at the location.
            Defaults to `None`.
        notes (Iterable[Note], optional): Notes attached to this diagnostic.
            Defaults to `()`.
        exit (int, optional): Terminates the program with the given code if non-zero.
            Defaults to 0.
    """

    emit(
        Diagnostic(
            Severity.Error,
            message,
            location=location,
            context=context,
            notes=tuple(notes),
        )
    )

    if exit != 0:
        raise Exit(exit)


def warn(
    message: str,
    *,
    location: Location | None = None,
    context: RenderableType | None = None,
    notes: Iterable[Note] = (),
):
    """Emits a warning.

    Args:
        message (str): Message string.
        location (Location | None, optional): Attached `Location`. Defaults to `None`.
        context (RenderableType | None, optional): Attached context at the location.
            Defaults to `None`.
        notes (Iterable[Note], optional): Notes attached to this diagnostic.
            Defaults to `()`.
    """

    emit(
        Diagnostic(
            Severity.Warning,
            message,
            location=location,
            context=context,
            notes=tuple(notes),
        )
    )


def remark(
    message: str,
    *,
    location: Location | None = None,
    context: RenderableType | None = None,
    notes: Iterable[Note] = (),
):
    """Emits a remark.

    Args:
        message (str): Message string.
        location (Location | None, optional): Attached `Location`. Defaults to `None`.
        context (RenderableType | None, optional): Attached context at the location.
            Defaults to `None`.
        notes (Iterable[Note], optional): Notes attached to this diagnostic.
            Defaults to `()`.
    """

    emit(
        Diagnostic(
            Severity.Remark,
            message,
            location=location,
            context=context,
            notes=tuple(notes),
        )
    )


def emit(diag: Diagnostic):
    """Emits a `Diagnostic` using the current handler."""

    if DIAGNOSTIC_HANDLER.get()(diag):
        return

    STDERR.print(Severity.Error, "unhandled diagnostic")
    raise Exit(1)
