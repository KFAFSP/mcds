"""Implements I/O abstractions.

The `BinaryInput` class implements a memory mapped input (whenever possible) with
optional (automatic) gzip decompression.

The `TextInput` class implements a text reader ontop of an underlying `BinaryInput`
that yields `SourceText` instead of `str` - a derived class that also tracks the
corresponding `Location` of the text snippet.

The `BinaryOutput` class implements a context-managed output stream with optional
gzip compression. It follows the LLVM `ToolFile` approach, where an output file is
a transaction: it will be deleted when the transaction is aborted. When used in a
context manager, exceptions will abort the transaction, unless it was committed
before. It also supports automatically named temporary files in the system's
temporary file system, which are removed on closing by default.

The `TextOutput` class implements a text writer ontop of an underlying  `BinaryOutput`
that otherwise provides no special features.
"""

from collections.abc import Iterable, Iterator
from gzip import BadGzipFile, GzipFile
from io import IOBase, BufferedReader, FileIO, TextIOWrapper
from pathlib import Path
import mmap
from tempfile import mkstemp
from typing import BinaryIO, Final, Literal, overload, Self, TextIO
from sys import stdin, stdout

from .diagnostic import Location, remark
from .source import SourceText


PIPE_PATH: Final = Path("-")
"""Path that represents `sys.stdin` or `sys.stdout`."""


class _InputMemory(mmap.mmap):
    """Extends `mmap.mmap` with peek and readinto."""

    def __new__(cls, *args, **kwargs):
        """Forwards to the `mmap.mmap` constructor."""

        return super().__new__(cls, *args, **kwargs)

    def peek(self: Self, size: int = 0) -> bytes:
        pos = self.tell()
        return self[pos : pos + size]

    def readinto(self: Self, buffer: bytearray | memoryview) -> int:
        pos = self.tell()
        size = min(len(buffer), self.size() - pos)
        buffer[:] = self[pos : pos + size]
        return size


GZIP_MAGIC: Final = b"\x1f\x8b\x08"
"""Magic bytes at the beginning of a gzip-encoded stream."""


class BinaryInput(IOBase, BinaryIO):
    """Implements a peekable file descriptor based binary input."""

    _filename: Path
    _file: FileIO
    _raw: _InputMemory | BufferedReader | GzipFile

    def __init__(self: Self, filename: Path | str, *, gzip: bool | None = None):
        """Opens a `BinaryInput`.

        Args:
            filename (Path | str): Path to the input, or '-' for stdin.
            gzip (bool | None, optional): Whether to decompress as gzip, or `None` to
                detect automatically. Defaults to `None`.

        Raises:
            ValueError: `filename` is a `str`, but not a valid path.
            BadGzipFile: `gzip` is `True`, but the input is not gzip encoded.
            Exception: Whatever `io.open`, `io.BufferedReader`, `mmap.mmap` and
                `gzip.GzipFile` might raise.
        """

        if isinstance(filename, str):
            filename = Path(filename)

        # Open the file and get a buffered stream-like object.
        self._filename = filename
        if filename == PIPE_PATH:
            self._file = FileIO(stdin.fileno(), closefd=False)
            self._raw = BufferedReader(self._file)
        else:
            file = self._file = FileIO(filename)
            # FIXME: On Windows, this will throw when file is empty.
            self._raw = _InputMemory(file.fileno(), 0, access=mmap.ACCESS_READ)

        if gzip is False:
            return

        # Detect whether the input is using gzip compression.
        is_gzip = self.peek(len(GZIP_MAGIC)).startswith(GZIP_MAGIC)
        if is_gzip:
            if gzip is None and not filename.suffix.endswith(".gz"):
                # This is somewhat unexpected but allowed.
                remark(
                    f"detected gzip in '{filename if filename != PIPE_PATH else '<stdin>'}'"
                )

            decompressed = GzipFile(fileobj=self._raw)
            decompressed.myfileobj = self._raw  # type: ignore
            self._raw = decompressed
            return

        if gzip:
            raise BadGzipFile("Input is not gzipped")

    @property
    def filename(self: Self) -> Path:
        """Obtains the filename."""

        return self._filename

    def __enter__(self: Self) -> "BinaryInput":
        return self

    def __exit__(self: Self, ex_type, ex_value, ex_trace):
        self.close()

    def close(self: Self):
        if self._raw is not None:
            self._raw.close()

    def fileno(self: Self) -> int:
        return self._file.fileno()

    def isatty(self: Self) -> bool:
        return self._file.isatty()

    def readable(self: Self) -> bool:
        return True

    def tell(self: Self) -> int:
        return self._raw.tell()

    def peek(self: Self, size: int = 0) -> bytes:
        return self._raw.peek(size)

    def read(self: Self, size: int | None = -1) -> bytes:
        return self._raw.read(size)

    def readinto(self: Self, buffer: bytearray | memoryview) -> int:
        return self._raw.readinto(buffer)


class TextInput(TextIO):
    """Implements a location-tracking text input.

    Instead of returning raw `str` instances, this input returns `SourceText` wrappers
    that associate each piece of text with its position inside the input text file.
    Note that this convenience can not be provided for the `readlines` API.
    """

    _raw: BinaryInput
    _text: TextIOWrapper
    _line: int
    _column: int

    def __init__(
        self: Self, filename: Path | str, *, gzip: bool | None = None, **kwargs
    ) -> None:
        """Opens a `TextInput`.

        Args:
            filename (Path | str): Path to the input, or '-' for stdin.
            gzip (bool | None, optional): Whether to decompress as gzip, or `None` to
                detect automatically. Defaults to `None`.

        Raises:
            ValueError: `filename` is a `str`, but not a valid path.
            BadGzipFile: `gzip` is `True`, but the input is not gzip encoded.
            Exception: Whatever `io.open`, `io.BufferedReader`, `mmap.mmap` and
                `gzip.GzipFile` might raise.
        """

        self._raw = BinaryInput(filename, gzip=gzip)
        self._text = TextIOWrapper(self._raw, **kwargs)
        self._line = 1
        self._column = 1

    @property
    def filename(self: Self) -> Path:
        """Obtains the filename."""

        return self._raw._filename

    @property
    def line(self: Self) -> int:
        """Obtains the current line number."""

        return self._line

    @property
    def column(self: Self) -> int:
        """Obtains the column offset in the current line."""

        return self._column

    @property
    def location(self: Self) -> Location:
        """Obtains the current `Location`."""

        return Location(self._raw._filename, self._line, self._column)

    def __enter__(self: Self) -> "TextInput":
        return self

    def __exit__(self: Self, ex_type, ex_value, ex_trace):
        self.close()

    def close(self: Self):
        if self._text is not None:
            self._text.close()

    def readable(self: Self) -> bool:
        return True

    def tell(self: Self) -> int:
        return self._text.tell()

    def read(self: Self, n: int = -1) -> SourceText:
        text = self._text.read(n)
        line = self._line
        column = self._column

        pos: int = 0
        while (sep := text.find("\n", pos)) != -1:
            line += 1
            column = 1
            pos = sep + 1

        self._line = line
        self._column = column + len(text) - pos
        return SourceText(text, Location(self._raw._filename, line, column))

    def readline(self: Self, limit: int = -1) -> SourceText:
        text = self._text.readline(limit)
        line = self._line
        column = self._column

        if text.endswith("\n"):
            self._line = line + 1
            self._column = 1
        else:
            self._column = column + len(text)

        return SourceText(text, Location(self._raw._filename, line, column))

    def readlines(self: Self, hint: int = -1) -> list[str]:
        if len(lines := self._text.readlines(hint)) != 0:
            self._line += len(lines)
            self._column = 1
        return lines

    def __iter__(self: Self) -> Iterator[SourceText]:
        return self

    def __next__(self: Self) -> SourceText:
        text = next(self._text)
        self._line = (line := self._line) + 1
        column = self._column
        self._column = 1
        return SourceText(text, Location(self._raw._filename, line, column))

    # def __getattr__(self: Self, name: str):
    #    return getattr(self._text, name)


class BinaryOutput(IOBase, BinaryIO):
    """Implements a file descriptor based binary output."""

    _filename: Path
    _raw: FileIO | GzipFile
    _keep: bool | None

    @overload
    def __init__(
        self: Self, filename: Path | str, *, temporary: bool = False, gzip: bool = False
    ):
        """Opens a `BinaryOutput`.

        Args:
            filename (Path | str): Path to the output, or '-' for stdout.
            temporary (bool, optional): Whether to delete the file on close.
                Defaults to `False`.
            gzip (bool, optional): Whether to use gzip compression. Defaults to `False`.

        Raises:
            ValueError: `filename` is a `str`, but not a valid path.
            Exception: Whatever `io.open` and `io.GzipFile` might raise.
        """
        ...

    @overload
    def __init__(self: Self, *, temporary: Literal[True], gzip: bool = False):
        """Opens a temporary `BinaryOutput` in the temporary filesystem.

        On closing, this file will be deleted automatically.

        Args:
            gzip (bool, optional): Whether to use gzip compression. Defaults to `False`.

        Raises:
            ValueError: `filename` is `None` and `temporary` is `False`
            ValueError: `filename` is a `str`, but not a valid path.
            Exception: Whatever `tempfile.mkstemp`, `io.open` and `gzip.GzipFile` might
                raise.
        """
        ...

    def __init__(
        self: Self,
        filename: Path | str | None = None,
        *,
        temporary: bool = False,
        gzip: bool = False,
    ):
        # Open the file for outputting.
        if filename is None:
            if not temporary:
                raise ValueError("filename is required")

            fileno, name = mkstemp()
            self._filename = Path(name)
            self._raw = FileIO(fileno, "w")
            self._keep = False
        else:
            if isinstance(filename, str):
                filename = Path(filename)

            self._filename = filename
            if filename == PIPE_PATH:
                self._raw = FileIO(stdout.fileno(), "w", closefd=False)
            else:
                self._raw = FileIO(filename, "w")
            self._keep = False if temporary else None

        # Enable compression if requested.
        if gzip:
            if self._raw.isatty():
                # This is somewhat unexpected but allowed.
                remark("writing gzip to '<stdout>'")

            compressed = GzipFile(fileobj=self._raw, mode="wb")
            compressed.myfileobj = self._raw
            self._raw = compressed

    @property
    def filename(self: Self) -> Path:
        """Obtains the filename."""

        return self._filename

    @property
    def is_kept(self: Self) -> bool:
        """Indicates whether the file will be kept on closing."""

        return self._keep is not None

    def keep(self: Self):
        """Keep the file after closing."""

        self._keep = True

    def discard(self: Self):
        """Delete the file after closing."""

        self._keep = False

    def __enter__(self: Self) -> "BinaryOutput":
        return self

    def __exit__(self: Self, ex_type, ex_value, ex_trace):
        if self._keep is None and ex_type is not None:
            self._keep = False

        self.close()

    def close(self: Self):
        if self._raw is not None:
            self._raw.close()

        if self._keep is False and self._filename != PIPE_PATH:
            self._filename.unlink(missing_ok=True)

    def fileno(self: Self) -> int:
        return self._raw.fileno()

    def isatty(self: Self) -> bool:
        return self._raw.isatty()

    def writable(self: Self) -> bool:
        return True

    def tell(self: Self) -> int:
        return self._raw.tell()

    def write(self: Self, s: bytes | bytearray) -> int:  # type: ignore
        return self._raw.write(s)


class TextOutput(TextIO):
    """Implements a file descriptor based text output."""

    _raw: BinaryOutput
    _text: TextIOWrapper

    @overload
    def __init__(
        self: Self,
        filename: Path | str,
        *,
        temporary: bool = False,
        gzip: bool = False,
        **kwargs,
    ):
        """Opens a `TextOutput`.

        Args:
            filename (Path | str): Path to the output, or '-' for stdout.
            temporary (bool, optional): Whether to delete the file on close.
                Defaults to `False`.
            gzip (bool, optional): Whether to use gzip compression. Defaults to `False`.
            **kwargs: Forwarded to `io.TextIoWrapper`

        Raises:
            ValueError: `filename` is a `str`, but not a valid path.
            Exception: Whatever `io.open`, `io.GzipFile` and `io.TextIOWrapper` might
                raise.
        """

    @overload
    def __init__(
        self: Self, *, temporary: Literal[True] = True, gzip: bool = False, **kwargs
    ):
        """Opens a temporary `TextOutput` in the temporary filesystem.

        On closing, this file will be deleted automatically.

        Args:
            gzip (bool, optional): Whether to use gzip compression. Defaults to `False`.
            **kwargs: Forwarded to `io.TextIoWrapper`

        Raises:
            ValueError: `filename` is `None` and `temporary` is `False`
            ValueError: `filename` is a `str`, but not a valid path.
            Exception: Whatever `tempfile.mkstemp`, `io.open`, `gzip.GzipFile` and
                `io.TextIOWrapper` might raise.
        """

    def __init__(
        self: Self,
        filename: Path | str | None = None,
        *,
        temporary: bool = False,
        gzip: bool = False,
        **kwargs,
    ):
        """Opens a TextOutput.

        If no filename is specified, but temporary is set, a file inside the
        system-dependent temporary filesystem will be created.

        Arguments:
            filename    Path to the otuput, or '-' for stdout.
            temporary   Whether to discard the file after closing.
            gzip        Whether to compress as gzip.
            kwargs      Arguments forwarded to TextIOWrapper.
        """

        # FIXME: This is correct, but I can't get it to type-check...
        self._raw = BinaryOutput(filename, temporary=temporary, gzip=gzip)  # type: ignore
        self._text = TextIOWrapper(self._raw, **kwargs)

    @property
    def filename(self: Self) -> Path:
        """Obtains the filename."""

        return self._raw._filename

    @property
    def is_kept(self: Self) -> bool:
        """Indicates whether the file will be kept on closing."""

        return self._raw.is_kept

    def keep(self: Self):
        """Keep the file after closing."""

        self._raw.keep()

    def discard(self: Self):
        """Delete the file after closing."""

        self._raw.discard()

    def __enter__(self: Self) -> "TextOutput":
        return self

    def __exit__(self: Self, ex_type, ex_value, ex_trace):
        self.close()
        if self._raw is not None:
            self._raw.__exit__(ex_type, ex_value, ex_trace)

    def close(self: Self, success: bool = True):
        if self._text is not None:
            self._text.close()

    def writable(self: Self) -> bool:
        return True

    def tell(self: Self) -> int:
        return self._text.tell()

    def write(self: Self, s: str) -> int:
        return self._text.write(s)

    def writelines(self: Self, lines: Iterable[str]):
        self._text.writelines(lines)

    # def __getattr__(self: Self, name: str):
    #    return getattr(self._text, name)
