"""Provides additional I/O abstractions."""

from gzip import BadGzipFile, GzipFile
from io import IOBase, BufferedReader, FileIO, TextIOWrapper
from pathlib import Path
import mmap
from tempfile import mkstemp
from typing import BinaryIO, Final, Literal, Iterable, Iterator, overload, Self, TextIO
from sys import stdin, stdout


from .diagnostic import Location, PIPE_PATH, remark


class _InputMemory(mmap.mmap):
    """Extends mmap.mmap with peek and readinto."""

    _mmap: mmap.mmap

    def __init__(self: Self, *args, **kwargs):
        """Forwards to the mmap.mmap constructor."""

        self._mmap = mmap.mmap(*args, **kwargs)

    def close(self: Self):
        self._mmap.close()

    def tell(self: Self) -> int:
        return self._mmap.tell()

    def peek(self: Self, size: int = 0) -> bytes:
        pos = self._mmap.tell()
        return self._mmap[pos : pos + size]

    def read(self: Self, n: int | None = -1) -> bytes:
        return self._mmap.read(n)

    def readinto(self: Self, buffer: bytearray | memoryview) -> int:
        pos = self._mmap.tell()
        size = min(len(buffer), self._mmap.size() - pos)
        buffer[:] = self._mmap[pos : pos + size]
        return size


GZIP_MAGIC: Final = b"\x1f\x8b\x08"
"""Magic bytes at the beginning of a gzip-encoded stream."""


class BinaryInput(IOBase, BinaryIO):
    """Implements a peekable file descriptor based binary input."""

    _filename: Path
    _file: FileIO
    _raw: _InputMemory | BufferedReader | GzipFile

    def __init__(self: Self, filename: Path | str, gzip: bool | None = None):
        """Opens a BinaryInput.

        Arguments:
            filename    Path to the input, or '-' for stdin.
            gzip        Whether to decompress as gzip, or None for auto-detect.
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
            self._raw = _InputMemory(file.fileno(), 0, access=mmap.ACCESS_READ)

        if gzip == False:
            return

        # Detect whether the input is using gzip compression.
        is_gzip = self.peek(len(GZIP_MAGIC)).startswith(GZIP_MAGIC)
        if is_gzip:
            if not gzip and not filename.suffix.endswith(".gz"):
                # This is somewhat unexpected but allowed.
                remark(
                    f"detected gzip in '{filename if filename != PIPE_PATH else "<stdin>"}'"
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
        self._raw.close()

    def fileno(self: Self) -> int:
        return self._file.fileno()

    def isatty(self: Self) -> bool:
        return self._file.isatty()

    def readable(self) -> bool:
        return True

    def tell(self: Self) -> int:
        return self._raw.tell()

    def peek(self: Self, size: int = 0) -> bytes:
        return self._raw.peek(size)

    def read(self: Self, size: int | None = -1) -> bytes:
        return self._raw.read(size)

    def readinto(self: Self, buffer: bytearray | memoryview) -> int:
        return self._raw.readinto(buffer)


class SourceText(str):
    """Represents a piece of text in a source file."""

    location: Location
    """Location of this text in the source file."""

    def __new__(cls, s: str, location: Location) -> "SourceText":
        result = super().__new__(cls, s)
        result.location = location
        return result

    @property
    def text(self: Self) -> str:
        """Obtains the text."""

        return super().__str__()


class TextInput(TextIO):
    """Implements a location-tracking text input."""

    _raw: BinaryInput
    _text: TextIOWrapper
    _line: int
    _column: int

    def __init__(
        self: Self, filename: Path | str, gzip: bool | None = None, **kwargs
    ) -> None:
        """Opens a TextInput.

        Arguments:
            filename    Path to the input, or '-' for stdin.
            gzip        Whether to decompress as gzip, or None for auto-detect.
            kwargs      Arguments forwarded to TextIOWrapper.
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
        """Obtains the current Location."""

        return Location(self._raw._filename, self._line, self._column)

    def __enter__(self: Self) -> "TextInput":
        return self

    def __exit__(self: Self, ex_type, ex_value, ex_trace):
        self.close()

    def close(self: Self):
        self._text.close()

    def readable(self) -> bool:
        return True

    def tell(self: Self) -> int:
        return self._text.tell()

    def read(self: Self, n: int = -1) -> SourceText:
        location = self.location
        text = self._text.read(n)

        pos: int = 0
        while (sep := text.find("\n", pos)) != -1:
            self._line += 1
            self._column = 1
            pos = sep + 1

        self._column += len(text) - pos
        return SourceText(text, location)

    def readline(self: Self, limit: int = -1) -> SourceText:
        location = self.location
        if (line := self._text.readline(limit)).endswith("\n"):
            self._line += 1
            self._column = 1
        else:
            self._column += len(line)
        return SourceText(line, location)

    def readlines(self: Self, hint: int = -1) -> list[str]:
        if len(lines := self._text.readlines(hint)) != 0:
            self._line += len(lines)
            self._column = 1
        return lines

    def __iter__(self: Self) -> Iterator[SourceText]:
        return self

    def __next__(self: Self) -> SourceText:
        location = self.location
        text = self._text.__next__()
        self._line += 1
        self._column = 1
        return SourceText(text, location)

    # def __getattr__(self: Self, name: str):
    #    return getattr(self._text, name)


class BinaryOutput(IOBase, BinaryIO):
    """Implements a file descriptor based binary output."""

    _filename: Path
    _raw: FileIO | GzipFile
    _keep: bool | None

    @overload
    def __init__(
        self: Self, filename: Path | str, temporary: bool = False, gzip: bool = False
    ): ...

    @overload
    def __init__(
        self: Self, *, temporary: Literal[True] = True, gzip: bool = False
    ): ...

    def __init__(
        self: Self,
        filename: Path | str | None = None,
        temporary: bool = False,
        gzip: bool = False,
    ):
        """Opens a BinaryOutput.

        If no filename is specified, but temporary is set, a file inside the
        system-dependent temporary filesystem will be created.

        Arguments:
            filename    Path to the otuput, or '-' for stdout.
            temporary   Whether to discard the file after closing.
            gzip        Whether to compress as gzip.
        """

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
                remark(f"writing gzip to '<stdout>'")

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
        self._raw.close()

        if self._keep is False and self._filename != PIPE_PATH:
            self._filename.unlink(missing_ok=True)

    def fileno(self: Self) -> int:
        return self._raw.fileno()

    def isatty(self: Self) -> bool:
        return self._raw.isatty()

    def writable(self) -> bool:
        return True

    def tell(self: Self) -> int:
        return self._raw.tell()

    def write(self, s: bytes | bytearray) -> int:
        return self._raw.write(s)


class TextOutput(TextIO):
    """Implements a file descriptor based text output."""

    _raw: BinaryOutput
    _text: TextIOWrapper

    @overload
    def __init__(
        self: Self,
        filename: Path | str,
        temporary: bool = False,
        gzip: bool = False,
        **kwargs,
    ): ...

    @overload
    def __init__(
        self: Self, *, temporary: Literal[True] = True, gzip: bool = False, **kwargs
    ): ...

    def __init__(
        self: Self,
        filename: Path | str | None = None,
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

        self._raw = BinaryOutput(filename, temporary, gzip)  # type: ignore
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
        self._raw.__exit__(ex_type, ex_value, ex_trace)

    def close(self: Self, success: bool = True):
        self._text.close()

    def writable(self) -> bool:
        return True

    def tell(self: Self) -> int:
        return self._text.tell()

    def write(self, s: str) -> int:
        return self._text.write(s)

    def writelines(self, lines: Iterable[str]):
        self._text.writelines(lines)

    # def __getattr__(self: Self, name: str):
    #    return getattr(self._text, name)
