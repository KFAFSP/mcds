"""Model for Minecraft server logfiles.

The `LogLevel` is modeled after the Log4j API used by minecraft, with lower values
indicating a higher priority.

The `LogEntry` is the common supertype of the logging formats used by Minecraft, which
have evolved over the years.
"""

from datetime import datetime
from enum import IntEnum
from typing import Annotated, Final, Iterable, Self

from msgspec import Meta, Struct
from rich.color import Color, ColorType
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.style import Style

from mcds.cli.diagnostic import Severity


class LogLevel(IntEnum):
    """Represents the ordered severity level of a log message.

    Levels are mapped to their integer priorities, with lower numbers indicating
    _higher_ priorities. The special `UNDEFINED` level exists to indicate that no
    level could be determined, and has the highest priority so that it will appear
    in all filters.
    """

    UNDEFINED = 1
    """Special value that indicates an undefined level with highest priority."""

    FATAL = 100
    ERROR = 200
    WARN = 300
    WARNING = WARN
    INFO = 400
    DEBUG = 500
    TRACE = 600

    @property
    def severity(self: Self) -> Severity:
        """Converts the `LogLevel` to a diagnostic `Severity`.

        Raises:
            ValueError: Level is `UNDEFINED`
        """

        if self == LogLevel.UNDEFINED:
            raise ValueError("Level is undefined.")

        if self <= LogLevel.ERROR:
            return Severity.Error

        if self == LogLevel.WARN:
            return Severity.Warning

        return Severity.Remark

    @property
    def color(self: Self) -> Color:
        """Color to use for rendering this level."""

        LOOKUP: Final = {
            LogLevel.UNDEFINED: Color("gray", ColorType.STANDARD),
            LogLevel.FATAL: Color("red", ColorType.STANDARD),
            LogLevel.ERROR: Color("red", ColorType.STANDARD),
            LogLevel.WARN: Color("magenta", ColorType.STANDARD),
            LogLevel.INFO: Color("blue", ColorType.STANDARD),
            LogLevel.TRACE: Color("cyan", ColorType.STANDARD),
            LogLevel.DEBUG: Color("gray", ColorType.STANDARD),
        }
        return LOOKUP[self]

    @classmethod
    def _missing_(cls, value) -> "LogLevel":
        if isinstance(value, str):
            value = value.upper()
            if value in LogLevel:
                return LogLevel[value]
            else:
                raise ValueError(f"{value!r} is not a valid LogLevel")

        raise TypeError(f"cannot parse {value!r} as LogLevel")

    def __str__(self: Self) -> str:
        return self.name

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield Segment(self.name, Style(color=self.color, bold=(self == LogLevel.FATAL)))


class LogLevelFilter:
    """Implements a filter predicate for `LogLevel`s."""

    value: int

    def __init__(self: Self, value: LogLevel | str):
        if isinstance(value, str):
            value = value.upper()
            if value == "NONE":
                self.value = 0
            elif value == "ALL":
                self.value = 0xFFFFFFFF
            else:
                self.value = LogLevel[value]
            return

        self.value = value

    @property
    def is_none(self: Self) -> bool:
        return self.value <= LogLevel.UNDEFINED

    @property
    def is_all(self: Self) -> bool:
        return self.value >= LogLevel.TRACE

    def matches(self: Self, value: LogLevel) -> bool:
        return value <= self.value

    def __str__(self: Self) -> str:
        if self.is_all:
            return "ALL"
        elif self.is_none:
            return "NONE"

        return LogLevel(self.value).__str__()


class LogEntry(Struct, omit_defaults=True):
    """Represents an entry in a Minecraft server logfile."""

    timestamp: Annotated[datetime, Meta(tz=True)]
    """Timestamp of the entry, with UTC offset."""
    level: LogLevel
    """LogLevel indicating the severity."""
    message: str
    """Message text."""
    systems: tuple[str, ...] = ()
    """Hierarchy of logging systems involved (optional)."""

    def amend(
        self: Self,
        message: str | None = None,
        systems: str | Iterable[str] | None = None,
    ):
        """Amends the entry by appending message text and/or system(s).

        Args:
            message (str | None, optional): Message text to be appended.
                Defaults to `None`.
            systems (str | Iterable[str] | None, optional): System(s) to be appended.
                Defaults to `None`.
        """

        if message is not None:
            self.message += message

        if isinstance(systems, str):
            self.systems = (*self.systems, systems)
        elif systems is not None:
            self.systems = (*self.systems, *systems)
