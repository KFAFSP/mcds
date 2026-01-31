"""Models Minecraft server events."""

from datetime import timedelta
from pathlib import Path
from typing import Any, Final, get_args, Literal, Self, TypeAlias

from msgspec import Struct, StructMeta
from msgspec.json import Encoder, Decoder, schema
from rich.console import Console, ConsoleOptions, RenderResult
from rich.rule import Rule
from rich.segment import Segment
from rich.text import Text

from mcds.cli.utils import render_timestamp
from mcds.game.coords import Coords
from mcds.game.damage import CauseOfDeath
from mcds.game.network import (
    decode_hook as network_decode_hook,
    encode_hook as network_encode_hook,
    IPv4Endpoint,
    schema_hook as network_schema_hook,
)
from mcds.game.login import PlayerID
from mcds.game.version import AnyVersion, Version
from mcds.logs.model import LogEntry
from mcds.utils import camel_case, Instant, make_dec_hook, make_enc_hook


_EVENT_TYPES: Final = set[type]()


class _EventMeta(StructMeta):
    def __new__(mcls, name, bases, namespace, abstract: bool = False, **struct_config):
        struct_config.setdefault("tag_field", "kind")
        struct_config.setdefault("tag", camel_case)
        struct_config.setdefault("omit_defaults", True)
        struct_config.setdefault("rename", "camel")
        cls = super().__new__(mcls, name, bases, namespace, **struct_config)
        if not abstract:
            _EVENT_TYPES.add(cls)
        return cls


class Event(Struct, metaclass=_EventMeta, abstract=True):
    """Base class for events in the server replay."""

    timestamp: Instant
    """Instant at which the event occured."""

    def __lt__(self: Self, rhs: Event) -> bool:
        """Compares the timestamps of the `Event`s."""

        return self.timestamp < rhs.timestamp


class Discontinuity(Event, kw_only=True):
    """Indicates that the server state has changed unexpectedly.

    Raised when the discontinuity is discovered, and immediately before corrective
    action is performed by the `Replay`.
    """

    since: Instant | None = None
    """Last instant the server emitted a log entry."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        style = console.get_style("event.discontinuity")
        text = Text("DISCONTINUITY", style)

        if (since := self.since) is not None:
            text.append(f" (since {since})")

        yield Rule(text, style=style)


class Startup(Event, kw_only=True):
    """Indicates that the server has started up.

    Raised at the timestamp the startup process began, but generated only when it is
    completed (no later than world loading done). In case of a discontinuity, the
    startup event is flushed incomplete to ensure it is always emitted before any
    event generated during the server session.
    """

    version: AnyVersion | str | None = None
    """Minecraft version (optional)."""
    binding: IPv4Endpoint | None = None
    """IP interface binding (optional)."""
    world: str | None = None
    """World name (optional)."""
    done: Instant | None = None
    """Instant at which the startup was completed (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" Startup", console.get_style("event.startup"))

        if (version := self.version) is not None:
            yield Segment(" ")
            match version:
                case str():
                    yield Segment(version, console.get_style("version"))
                case Version():
                    yield from version.__rich_console__(console, options)

        if (binding := self.binding) is not None:
            yield Segment(" on ")
            yield from binding.__rich_console__(console, options)

        if (world := self.world) is not None:
            yield Segment(" serving ")
            yield Segment(world, console.get_style("world"))

        yield Segment("\n")


class Shutdown(Event, kw_only=True):
    """Indicates that the server is shutting down.

    Raised at the timestamp the shutdown message is received, but generated after the
    session has been marked as shutdown.
    """

    by: PlayerID | None = None
    """Player initiating the shutdown (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" Shutdown", console.get_style("event.shutdown"))

        if (by := self.by) is not None:
            yield Segment(" by ")
            yield from by.__rich_console__(console, options)

        yield Segment("\n")


class Crashed(Event, kw_only=True):
    """Indicates that the server has crashed.

    Raised at the timestamp the crash message was received or inferred, but generated
    after the session has been marked as crashed.
    """

    causes: tuple[LogEntry, ...] = ()
    """Tuple of `LogEntry`s that explain the cause (defaults to empty)."""
    report: Path | None = None
    """Path to the crash report, relative to the instance (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" Crashed!\n", console.get_style("event.crahsed"))


class Overloaded(Event, kw_only=True):
    """Indicates that the server experienced lag."""

    skipped_time: timedelta | None = None
    """Time interval that was skipped (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" Overloaded!", console.get_style("event.overloaded"))

        if (skipped := self.skipped_time) is not None:
            yield Segment(
                f" ({skipped.total_seconds()}s)", console.get_style("event.overloaded")
            )

        yield Segment("\n")


# FIXME: We can't use `type`, because then get_args won't work. It requires unwrapping
#        __value__, but won't do so recursively...
AnyServerEvent: TypeAlias = Discontinuity | Startup | Shutdown | Crashed | Overloaded
"""Union of possible `ServerEvent` types."""


class PlayerEvent(Event, metaclass=_EventMeta, abstract=True):
    """Base class for events concerning player state."""

    player: PlayerID
    """Player that this event affects."""


class Authenticated(PlayerEvent):
    """Indicates that a player was authenticated.

    Raising this event implies that the `player` field contains a `PlayerID` with a
    valid UUID.
    """

    def __post_init__(self: Self):
        if self.player.account_id is None:
            raise ValueError("authentication event provides no UUID")

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" ")
        yield from self.player.__rich_console__(console, options)
        yield Segment(" authenticated\n", console.get_style("event.authenticated"))


class Connected(PlayerEvent, kw_only=True):
    """Indicates that a player joined the game.

    Raised immediately after the player has joined the game.
    """

    endpoint: IPv4Endpoint | None = None
    """IP endpoint from which the player connected (optional)."""
    entity_id: int | None = None
    """Entity ID that the player entity was created with (optional)."""
    location: Coords | None = None
    """World coordinates at which the player entity was created (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" ")
        yield from self.player.__rich_console__(console, options)
        yield Segment(" connected", console.get_style("event.connected"))

        if (endpoint := self.endpoint) is not None:
            yield Segment(" from ")
            yield from endpoint.__rich_console__(console, options)

        yield Segment("\n")


class Disconnect(PlayerEvent, kw_only=True):
    """Indicates that a player is leaving the game.

    Raised immediately before the player leaves the game.
    """

    reason: str | None = None
    """Reason for disconnected (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" ")
        yield from self.player.__rich_console__(console, options)
        yield Segment(" disconnecting", console.get_style("event.disconnect"))

        if (reason := self.reason) is not None:
            yield Segment(" due to ")
            yield Segment(repr(reason), console.get_style("event.disconnect.reason"))

        yield Segment("\n")


class Died(PlayerEvent, kw_only=True):
    """Indicates that a player has died."""

    message: str
    """Death message."""
    cause: CauseOfDeath | None = None
    """Cause of death (optional)."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" ")
        yield from self.player.__rich_console__(console, options)
        yield Segment(" died", console.get_style("damage"))

        if (cause := self.cause) is not None:
            yield Segment(" from ")
            yield Segment(cause.damage_type, console.get_style("damage.type"))
            match cause.attacker:
                case str():
                    yield Segment(", killed by ")
                    yield Segment(cause.attacker)
                case PlayerID() as id:
                    yield Segment(", killed by ")
                    yield from id.__rich_console__(console, options)
            if (weapon := cause.weapon) is not None:
                yield Segment(" with ")
                yield Segment(weapon, console.get_style("damage.weapon"))

        yield Segment("\n")


class TeleportEvent(PlayerEvent, metaclass=_EventMeta, kw_only=True, abstract=True):
    """Indicates that a player was teleported."""

    by: PlayerID
    """Player that initiated the teleport."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" ")
        yield from self.player.__rich_console__(console, options)
        yield Segment(" was teleported by ")
        yield from self.by.__rich_console__(console, options)
        yield Segment(" to ")
        yield from self.target.__rich_console__(console, options)  # type: ignore
        yield Segment("\n")


class PlayerTeleport(TeleportEvent, kw_only=True):
    """Indicates that a player was teleported to another player."""

    target: PlayerID
    """Target player."""


class LocalTeleport(TeleportEvent, kw_only=True):
    """Indicates that a player was teleported to local coordinates."""

    target: Coords
    """Local target coordinates."""


class Achievement(PlayerEvent, kw_only=True):
    """Indicates that a player has earned an achievement."""

    name: str
    """Achievement identifier or name."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" ")
        yield from self.player.__rich_console__(console, options)

        yield Segment(" got achievement ")
        yield Segment(f"{self.name!r}\n", console.get_style("event.achievement"))


# FIXME: We can't use `type`, because then get_args won't work. It requires unwrapping
#        __value__, but won't do so recursively...
AnyPlayerEvent: TypeAlias = (
    Authenticated
    | Connected
    | Disconnect
    | Died
    | PlayerTeleport
    | LocalTeleport
    | Achievement
)
"""Union of possible `ServerEvent` types."""

SERVER_CHAT: Final = "Server"
"""Indicates that a chat message was sent from the server."""

ServerChat = Literal["Server"]
"""Type of the `SERVER_CHAT` literal."""


class ChatMessage(Event, kw_only=True):
    """Indicates that a chat message was sent."""

    sender: PlayerID | ServerChat
    """Sender of the message."""
    message: str
    """Content of the message."""

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield from render_timestamp(self.timestamp)
        yield Segment(" ")

        if self.sender == SERVER_CHAT:
            yield Segment(SERVER_CHAT, console.get_style("player.name"))
        else:
            yield from self.sender.__rich_console__(console, options)

        yield Segment(": ")
        yield Segment(f"{self.message}\n", console.get_style("event.chat"))


# FIXME: We can't use `type`, because then get_args won't work. It requires unwrapping
#        __value__, but won't do so recursively...
AnyEvent: TypeAlias = AnyServerEvent | AnyPlayerEvent | ChatMessage
"""Union of possible `Event` types."""

# Quick sanity check of the AnyEvent definition.
for missing in _EVENT_TYPES - set(get_args(AnyEvent)):
    raise TypeError(f"AnyEvent type is missing {missing!r}")


def encode_hook(value: Any) -> Any:
    """Partial msgspec encode hook that enables `Event` support."""

    if isinstance(value, Path):
        return value.__str__()

    if (result := network_encode_hook(value)) is not NotImplemented:
        return result

    return NotImplemented


def decode_hook(as_type: type, value: Any) -> Any:
    """Partial msgspec decode hook that enables `Event` support."""

    if as_type is Path:
        if isinstance(value, str):
            return Path(value)

        raise TypeError(f"can't convert {value!r} to Path")

    if (result := network_decode_hook(as_type, value)) is not NotImplemented:
        return result

    return NotImplemented


def schema_hook(as_type: type) -> dict[str, Any]:
    """Partial msgspec JSON schema hook that enables `Event` support."""

    if as_type is Path:
        return schema(str)

    if (result := network_schema_hook(as_type)) is not NotImplemented:
        return result

    return NotImplemented


EVENT_ENCODER: Final = Encoder(enc_hook=make_enc_hook(encode_hook))
"""Cached `msgspec` encoder for `Event` instances."""
EVENT_DECODER: Final = Decoder(AnyEvent, dec_hook=make_dec_hook(decode_hook))
"""Cached `msgspec` decoder for `Event` instances."""
