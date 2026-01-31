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
        # Version.
        "version": "italic",
        "version.major": "bold italic",
        "version.minor": "bold italic",
        "version.patch": "italic grey70",
        "version.build": "italic grey70",
        # Networking.
        "network.ip": "italic",
        "network.port": "italic",
        # Players.
        "player.name": "bold white",
        "player.uuid": "grey70 italic",
        # World.
        "world": "green italic",
        # Damage.
        "damage": "red",
        "damage.type": "italic red",
        "damage.weapon": "italic white",
        # Events.
        "event.discontinuity": "bold red",
        "event.startup": "bold",
        "event.shutdown": "bold",
        "event.crahsed": "bold red",
        "event.overloaded": "bold magenta",
        "event.authenticated": "bold",
        "event.connected": "bold",
        "event.disconnect": "bold",
        "event.disconnect.reason": "grey70",
        "event.achievement": "italic blue",
        "event.chat": "italic white",
    }
)
"""Default rich theme for the application."""
