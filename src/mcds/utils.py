from datetime import datetime
from gzip import GzipFile
from io import BufferedReader, BufferedWriter, TextIOWrapper, UnsupportedOperation
from mcds.diagnostic import Location, remark, PIPE_PATH
from pathlib import Path
import sys
from typing import BinaryIO, Final, Iterable, Iterator, Self, TextIO
from zoneinfo import ZoneInfo


class ParseError(ValueError):
    offset: int

    def __init__(self: Self, message: str, offset: int):
        super().__init__(message)
        self.offset = offset


TZ_UTC = ZoneInfo("UTC")
GZIP_MAGIC: Final = b"\x1f\x8b\x08"


LineSource = Iterator[tuple[Location, str]]


def with_loc(text: TextIO, file: Path) -> LineSource:
    """Iterates over location-line pairs in a text reader."""

    line_number = 0

    for line in text:
        line_number += 1
        yield (Location(file, line_number), line)


class InputFile:
    """Implements a tool input file wrapper."""

    _path: Path
    _line_number: int = 0
    _column_offset: int | None = None
    _raw: BufferedReader | None = None
    _decompressed: GzipFile | None = None
    _text: TextIOWrapper | None = None

    def __init__(
        self: Self,
        path: Path,
        encoding: str,
        errors: str | None = None,
        detect_gzip: bool = True,
    ):
        """Opens an InputFile.

        Args:
            path        Path to the file, or '-' for stdin.
            encoding    Input encoding.
            errors      Error handling mode.
            detect_gzip Whether to detect and decompress gzip compressed input.
        """

        self._path = path

        # Open the input stream in a peekable, buffered reader.
        if path == PIPE_PATH:
            self._raw = BufferedReader(sys.stdin.buffer)  # type: ignore
        else:
            self._raw = path.open("rb")

        # Create the text reader.
        try:
            decompressed = self._raw
            if detect_gzip and self._raw.peek(len(GZIP_MAGIC)).startswith(GZIP_MAGIC):
                self._decompressed = decompressed = GzipFile(
                    fileobj=self._raw, mode="rb"
                )

                if not path.suffix.endswith(".gz"):
                    remark(f"detected gzip compression on '{path}'")

            self._text = TextIOWrapper(decompressed, encoding=encoding, errors=errors)
        except:
            # Something went wrong, ensure the buffered reader is closed.
            self._raw.close()

    @property
    def path(self: Self) -> Path:
        return self._path

    def __enter__(self: Self) -> "InputFile":
        return self

    def __exit__(self: Self, exc_type, exc_val, exc_tb):
        self.close()

    def close(self: Self):
        if self._text:
            self._text.close()
            self._text = None
        if self._decompressed:
            self._decompressed.close()
            self._decompressed = None
        if self._raw:
            self._raw.close()
            self._raw = None

    def __iter__(self: Self) -> LineSource:
        return self

    def __next__(self) -> tuple[Location, str]:
        line = self.readline()
        if line[1] == "":
            raise StopIteration
        return line

    def readline(self, limit: int = -1) -> tuple[Location, str]:
        if not self._text:
            raise ValueError("stream is closed")

        location = Location(self._path, self._line_number, self._column_offset)
        line = self._text.readline(limit)

        if line.endswith("\n"):
            self._line_number += 1
            self._column_offset = None
        else:
            self._column_offset = (self._column_offset or 0) + len(line)

        return (location, line)


class OutputFile(TextIO):
    """Implements a tool output file wrapper."""

    _path: Path
    _raw: BinaryIO | None = None
    _compressed: GzipFile | None = None
    _text: TextIOWrapper | None = None

    def __init__(self: Self, path: Path, encoding: str = "utf-8", gzip: bool = False):
        """Opens an OutputFile.

        Args:
            path        Path to the file, or '_' for stdout.
            encoding    Output encoding.
            gzip        Whether to use gzip compression.
        """
        self._path = path

        # Open the output stream.
        if path == PIPE_PATH:
            if sys.stdout.isatty() and gzip:
                remark("gzip output to the terminal")

            self._raw = BufferedWriter(sys.stdout.buffer)  # type: ignore
        else:
            self._raw = path.open("wb")

        # Create the text writer.
        try:
            compressed = self._raw
            if gzip:
                self._compressed = compressed = GzipFile(fileobj=self._raw, mode="wb")

            self._text = TextIOWrapper(compressed, encoding=encoding)
        except:
            # Something went wrong, ensure the buffered writer is closed.
            self._raw.close()

    @property
    def path(self: Self) -> Path:
        return self._path

    def __enter__(self: Self) -> "OutputFile":
        return self

    def __exit__(self: Self, exc_type, exc_val, exc_tb):
        self.close()

    def close(self) -> None:
        if self._text:
            self._text.close()
            self._text = None
        if self._compressed:
            self._compressed.close()
            self._compressed = None
        if self._raw:
            self._raw.close()
            self._raw = None
        pass

    @property
    def mode(self) -> str:
        if not self._text:
            raise ValueError("stream is closed")

        return self._text.mode

    @property
    def name(self) -> str:
        if not self._text:
            raise ValueError("stream is closed")

        return self._text.name

    @property
    def closed(self) -> bool:
        return self._text is None

    def fileno(self) -> int:
        if not self._raw:
            raise ValueError("stream is closed")

        return self._raw.fileno()

    def flush(self: Self) -> None:
        if not self._text:
            raise ValueError("stream is closed")

        self._text.flush()

    def isatty(self: Self) -> bool:
        if not self._raw:
            raise ValueError("stream is closed")

        return self._raw.isatty()

    def readable(self: Self) -> bool:
        return False

    def read(self: Self, n: int = -1) -> str:
        raise UnsupportedOperation()

    def readline(self: Self, limit: int = -1) -> str:
        raise UnsupportedOperation()

    def readlines(self: Self, hint: int = -1) -> list[str]:
        raise UnsupportedOperation()

    def writable(self: Self) -> bool:
        return True

    def write(self: Self, s: str) -> int:
        if not self._text:
            raise ValueError("stream is closed")

        return self._text.write(s)

    def writelines(self: Self, lines: Iterable[str]) -> None:
        if not self._text:
            raise ValueError("stream is closed")

        return self._text.writelines(lines)

    def seekable(self: Self) -> bool:
        return False

    def seek(self: Self, offset: int, whence: int = 0) -> int:
        raise UnsupportedOperation()

    def tell(self: Self) -> int:
        raise UnsupportedOperation()

    def truncate(self: Self, size: int | None = None) -> int:
        raise UnsupportedOperation()

    @property
    def buffer(self: Self) -> BinaryIO:
        return self._compressed or self._raw  # type: ignore

    @property
    def encoding(self: Self) -> str:
        if not self._text:
            raise ValueError("stream is closed")

        return self._text.encoding

    @property
    def errors(self: Self) -> str | None:
        if not self._text:
            raise ValueError("stream is closed")

        return self._text.errors

    @property
    def line_buffering(self: Self) -> bool:
        if not self._text:
            raise ValueError("stream is closed")

        return self._text.line_buffering

    @property
    def newlines(self: Self):
        if not self._text:
            raise ValueError("stream is closed")

        return self._text.newlines


def make_utc(dt: datetime, local_timezone: ZoneInfo) -> datetime:
    """Converts a datetime value to UTC given a local timezone."""

    if dt.tzinfo is not None:
        return dt.astimezone(TZ_UTC)

    return dt.replace(tzinfo=local_timezone).astimezone(TZ_UTC)


def find_instances(root: Path, recursive: bool = True) -> Iterator[Path]:
    """Detects all Minecraft server instances under the root."""

    if (root / "server.properties").is_file():
        yield root
        return

    if not recursive:
        return

    for subdir in root.iterdir():
        if not subdir.is_dir():
            continue

        yield from find_instances(subdir, True)
