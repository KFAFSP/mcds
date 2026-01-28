"""Rich console rendering theme."""

from typing import Final

from rich.theme import Theme

THEME: Final = Theme(
    {
        # Diagnostic severity labels.
        "severity.ERROR": "red bold",
        "severity.WARNING": "magenta bold",
        "severity.REMARK": "blue bold",
        "severity.NOTE": "cyan bold",
        # Diagnostic Location components.
        "location": "bold green",
        "location.file": "bold green",
        "location.line": "bold green",
        "location.column": "bold green",
        # Diagnostic messages.
        "diagnostic.ERROR": "bold",
        "diagnostic.WARNING": "bold",
        "diagnostic.REMARK": "bold",
        "diagnostic.NOTE": "bold",
        # Timestamps.
        "timestamp.date": "bold cyan",
        "timestamp.time": "bold cyan3",
        "timestamp.timezone": "bold cyan3",
        # LogLevels.
        "logs.level.UNDEFINED": "blue",
        "logs.level.FATAL": "red bold",
        "logs.level.ERROR": "red",
        "logs.level.WARN": "magenta",
        "logs.level.INFO": "blue",
        "logs.level.DEBUG": "cyan",
        "logs.level.TRACE": "grey70",
        # LogEntry.
        "logs.entry.UNDEFINED": "blue",
        "logs.entry.FATAL": "red bold",
        "logs.entry.ERROR": "red",
        "logs.entry.WARN": "magenta",
        "logs.entry.INFO": "blue",
        "logs.entry.DEBUG": "cyan",
        "logs.entry.TRACE": "grey70",
        "logs.system": "grey70 italic",
    }
)
"""Default rich theme for the application."""
