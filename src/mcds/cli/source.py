"""Implements source file parsing abstractions.

The `SourceText` subclass of `str` stores the `Location` of the contained snippet
and thus allows easy emission of `Diagnostic`s. It is used by the `TextInput`
abstraction of the `mcds.cli.io` package, which tracks the location as the file is
being read. For convenience, the `as_source` function can be used to obtain an
`Iterable[SourceText]` from sources that aren't files.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from inspect import getframeinfo, stack
from pathlib import Path
from typing import cast, overload, Self

from msgspec import Struct

from .diagnostic import Diagnostic, emit, Location, Note, Severity


@dataclass(init=False, repr=False, eq=False, frozen=True, slots=True)
class SourceText(str):
    """Represents a piece of text in a source file."""

    location: Location
    """Location of this text in the source file."""

    @overload
    def __new__(cls, text: str, location: Location) -> SourceText:
        """Obtains `SourceText` from a string and a `Location`.

        Args:
            text (str): Text in the source file.
            location (Location): Location in the source file.
        """
        ...

    @overload
    def __new__(
        cls,
        text: bytes | bytearray,
        location: Location,
        *,
        encoding: str,
        errors: str = "strict",
    ) -> SourceText:
        """Obtains `SourceText` by decoding bytes and a `Location`.

        Args:
            text (bytes | bytesarray): Bytes in the source file.
            location (Location): Location in the source file.
            encoding (str): String encoding to use.
            errors (str, optional): Error handling behavior. Defaults to `"strict"`.
        """
        ...

    def __new__(
        cls,
        text: str | bytes | bytearray,
        location: Location,
        *,
        encoding: str | None = None,
        errors: str = "strict",
    ) -> SourceText:
        if encoding is None:
            result = super().__new__(cls, text)
        else:
            result = super().__new__(
                cls, cast(bytes | bytearray, text), encoding=encoding, errors=errors
            )
        object.__setattr__(result, "location", location)
        return result

    @property
    def text(self: Self) -> str:
        """Obtains the text."""

        return super().__str__()

    def at(self: Self, offset: int | None) -> SourceText:
        """Obtains an copy of this `SourceText` at a different offset.

        Args:
            offset (int): Column offset to add, or `None` to remove it.
        """

        if offset is not None:
            offset += self.location.column or 1

        return SourceText(self, self.location.at(offset))

    def diag(
        self: Self,
        severity: Severity,
        message: object,
        *,
        notes: Iterable[Note] = (),
    ) -> Diagnostic:
        """Creates a `Diagnostic` for this `SourceText`."""

        return Diagnostic(
            severity,
            str(message),
            location=self.location,
            context=self[:-1] if self.endswith("\n") else self,
            notes=tuple(notes),
        )

    def note(self: Self, message: object) -> Note:
        """Creates a `Note` for this `SourceText`."""

        return Note(
            str(message),
            location=self.location,
            context=self[:-1] if self.endswith("\n") else self,
        )

    def error(self: Self, message: object, *, notes: Iterable[Note] = ()):
        """Emits an error `Diagnostic` for this `SourceText`."""

        emit(self.diag(Severity.ERROR, message, notes=notes))

    def warn(self: Self, message: object, *, notes: Iterable[Note] = ()):
        """Emits a warning `Diagnostic` for this `SourceText`."""

        emit(self.diag(Severity.WARNING, message, notes=notes))

    def remark(self: Self, message: object, *, notes: Iterable[Note] = ()):
        """Emits a remark `Diagnostic` for this `SourceText`."""

        emit(self.diag(Severity.REMARK, message, notes=notes))


def _split_chunks(input: Iterator[str]) -> Iterator[str]:
    """Splits the input into chunks at newline boundaries."""

    for text in input:
        pos: int = 0
        while (sep := text.find("\n", pos) + 1) != 0:
            yield text[pos:sep]
            pos = sep

        yield text[pos:]


def as_source(
    input: str | Iterator[str],
    *,
    start: str | Path | Location | None = None,
    split_lines: bool = False,
) -> Iterator[SourceText]:
    """Iterates over the input as if it was a `TextInput`.

    The input is an implicit concatenation of strings. If `split_lines` is false, then
    each element in the `input` must be a line, ending in '\\n', and having no other
    such character within it. Otherwise, the input is split into lines by this function,
    ensuring that each returned item spans a complete line terminated by '\\n'.

    Args:
        input (str | Iterator[str]): Input text.
        start (str | Path | Location | None, optional): Starting location of the text.
            If `None`, a unique location is derived from the caller. Defaults to `None`.
        split_lines (bool, optional): Whether to split `input` into lines.
            Defaults to `False`.

    Raises:
        ValueError: `filename` is a `str`, but not a valid path.
        ValueError: `start` is a `str`, but not a valid path.
    """

    if isinstance(input, str):
        input = (input,).__iter__()

    file: Path
    line: int
    column: int
    if start is None:
        caller = getframeinfo(stack()[1][0])
        file = Path(caller.filename)
        file = file.parent / f"{file.name}:{caller.function}:{caller.lineno}"
        line = 1
        column = 1
    elif isinstance(start, str):
        file = Path(start)
        line = 1
        column = 1
    elif isinstance(start, Path):
        file = start
        line = 1
        column = 1
    else:
        file = start.file
        line = start.line or 1
        column = 1

    if not split_lines:
        # Simple case: each item is a line.
        for text in input:
            yield SourceText(text, Location(file, line, column))
            line += 1
            column = 1
        return

    # Split case: iterate over chunks and accumulate them into lines.
    buffer: str = ""
    for chunk in _split_chunks(input):
        if chunk.endswith("\n"):
            yield SourceText(buffer + chunk, Location(file, line, column))
            line += 1
            column = 1
        else:
            buffer = buffer + chunk
            column += len(chunk)

    # If the last chunk did not end on a newline, pretend it did.
    if len(buffer) > 0:
        yield SourceText(buffer + "\n", Location(file, line, column - len(buffer)))


class Parsed[T](Struct, frozen=True):
    """Stores a parsed object together with the `Location` it was obtained from."""

    location: Location
    """`Location` at which `value` was parsed."""
    value: T
    """Parsed object."""


class ParseError(ValueError):
    """Raised by a string parsing method."""

    offset: int
    """Character offset at which the error has occurred."""
    length: int = 1
    """Number of erroneous characters (optional)."""
    cause: Exception | None = None
    """Underlying cause of the error (optional)."""

    @overload
    def __init__(
        self: Self,
        message: str,
        offset: int = 0,
        *,
        length: int = 1,
        cause: Exception | None = None,
    ):
        """Creates a ParseError.

        Args:
            message (str): Message.
            offset (int, optional): Offset in the parsed string. Defaults to `0`.
            length (int, optional): Length in the parsed string. Defaults to `1`.
            cause (Exception | None, optional): Underlying cause of the error.
                Defaults to `None`.
        """
        ...

    @overload
    def __init__(
        self: Self,
        message: str,
        offset: int = 0,
        *,
        end: int,
        cause: Exception | None = None,
    ):
        """Creates a ParseError.

        Args:
            message (str): Message.
            offset (int, optional): Offset in the parsed string. Defaults to `0`.
            end (int): Exclusive end offset in the parsed string.
            cause (Exception | None, optional): Underlying cause of the error.
                Defaults to `None`.
        """
        ...

    def __init__(
        self: Self,
        message: str,
        offset: int = 0,
        *,
        length: int = 1,
        end: int | None = None,
        cause: Exception | None = None,
    ):
        super().__init__(message)

        self.offset = offset
        self.length = end - offset if end is not None else length
        self.cause = cause
