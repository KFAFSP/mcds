from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.style import Style
from typing import Final, Self

_LOCATION_STYLE: Final = Style(bold=True, color="green")
_UNKNOWN_LOCATION: Final = Segment("<unknown location>", _LOCATION_STYLE)


@dataclass(frozen=True)
class Location:
    file: Path | None = field(default=None)
    line: int | None = field(default=None)
    column: int | None = field(default=None)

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
        else:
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


_IN_FILE: Final = Segment("in file ", Style(bold=True))
_NOTE: Final = Segment("note: ", Style(color="cyan", bold=True))


def _render_context(context: str, location: Location | None) -> RenderResult:
    line = location and location.line
    if line is not None:
        yield Segment(f"{line:>5} ", _LOCATION_STYLE)
        yield Segment("| ")
    else:
        yield Segment("      | ")

    yield Segment(context.replace("\n", ""))

    column = location and location.column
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
        yield _NOTE
        yield Segment(self.message)

        if self.location and self.location.file is not None:
            yield _LINE_BREAK
            yield _IN_FILE
            yield self.location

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
        yield self.severity
        yield Segment(self.message, _MESSAGE_STYLE)

        if self.location.file is not None:
            yield _LINE_BREAK
            yield _IN_FILE
            yield self.location

        if self.context is not None:
            yield _LINE_BREAK
            yield from _render_context(self.context, self.location)

        yield _LINE_BREAK
        for note in self.notes:
            yield note


stdout = Console()
stderr = Console(stderr=True)
