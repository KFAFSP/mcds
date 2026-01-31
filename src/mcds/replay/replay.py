"""Implements Minecraft server event replay."""

from functools import wraps
from datetime import timedelta
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import (
    Annotated,
    Callable,
    Final,
    Iterable,
    Iterator,
    Literal,
    Protocol,
    Self,
    cast,
    overload,
)
from uuid import UUID

from typer import Option

from .events import (
    SERVER_CHAT,
    Achievement,
    Authenticated,
    ChatMessage,
    Crashed,
    Died,
    Disconnect,
    Discontinuity,
    Event,
    LocalTeleport,
    Overloaded,
    PlayerTeleport,
    Shutdown,
    Startup,
)
from .session import LoginInUseError, RunningStatus, ServerSession, ServerStatus
from mcds.cli.diagnostic import Location, error, Note, warn
from mcds.cli.main import wraps_entry_point
from mcds.cli.source import ParseError, Parsed
from mcds.game.coords import Coords
from mcds.game.damage import match_death_message
from mcds.game.login import LOGIN_NAME_PATTERN, UUID_PATTERN, LoginName, PlayerID
from mcds.game.network import IPv4Endpoint
from mcds.game.version import Version
from mcds.logs.collect import with_logs
from mcds.logs.model import LogEntry, LogLevel
from mcds.utils import Instant, make_pattern


_SUBST_PATTERN: Final = re.compile(r"\(\?P<([a-zA-Z_][a-zA-Z0-9_]*)>\)")
_DECIMAL_PATTERN: Final = re.compile(r"[+-]?\d+(?:[\.,]\d+)?")


class Handler(Protocol):
    """Protocol for a replay handler."""

    @staticmethod
    def __call__(
        self,  # pyright: ignore[reportSelfClsParameterName]
        entry: LogEntry,
        /,
    ) -> Event | Iterator[Event] | None: ...


class PatternHandler(Protocol):
    """Protocol for a replay handler that accepts match groups."""

    @staticmethod
    def __call__(
        self,  # pyright: ignore[reportSelfClsParameterName]
        entry: LogEntry,
        /,
        **groups: str | None,
    ) -> Event | Iterator[Event] | None: ...


@overload
def handler(method: Handler, /) -> Handler:
    """Makes this method a replay handler."""


@overload
def handler(
    *alternatives: str | re.Pattern, **substitutions: str | re.Pattern
) -> Callable[[PatternHandler], Handler]:
    """Makes this method a replay handler for messages matching a regular expression.

    See `_make_pattern` for more details on the arguments.

    Args:
        *alternatives (str | re.Pattern): List of alternatives.
        **substitutions (str | re.Pattern): Group substitutions to apply.
    """


def handler(
    *args: Handler | str | re.Pattern, **substitutions: str | re.Pattern
) -> Handler | Callable[[PatternHandler], Handler]:
    if len(args) == 1 and not isinstance(args[0], (str, re.Pattern)):
        setattr(args[0], "_handler", True)
        return args[0]

    pattern = make_pattern(*cast(Iterable[str | re.Pattern], args), **substitutions)

    def decorator(method: PatternHandler) -> Handler:
        @wraps(method)
        def wrapper(self, entry: LogEntry) -> Event | Iterator[Event] | None:
            if (match := pattern.match(entry.message)) is None:
                return None

            return method(self, entry, **match.groupdict())

        setattr(wrapper, "_handler", True)
        return wrapper

    return decorator


class DerivedHandler(Protocol):
    """Protocol for a replay handler with derived arguments."""

    @staticmethod
    def __call__(
        self,  # pyright: ignore[reportSelfClsParameterName]
        entry: LogEntry,
        /,
        **kwargs,
    ) -> Event | Iterator[Event] | None: ...


class SessionHandler(Protocol):
    """Protocol for a replay handler that needs a server session."""

    @staticmethod
    def __call__(
        self,  # pyright: ignore[reportSelfClsParameterName]
        entry: LogEntry,
        /,
        session: ServerSession,
    ) -> Event | Iterator[Event] | None: ...


@overload
def session(method: SessionHandler, /) -> DerivedHandler:
    """Makes this handler require a `ServerSession`."""


@overload
def session(status: RunningStatus) -> Callable[[SessionHandler], DerivedHandler]:
    """Makes this handler require a specific `RunningStatus`.

    Args:
        status (RunningStatus): Required server status.
    """


def session(
    *args, status: RunningStatus | None = None
) -> DerivedHandler | Callable[[SessionHandler], DerivedHandler]:
    if len(args) == 1 and isinstance(args[0], ServerStatus):
        assert args[0].is_running
        status = cast(RunningStatus, args[0])
        args = ()

    def decorator(method):
        @wraps(method)
        def wrapper(self, entry: LogEntry, /, **kwargs) -> Iterator[Event]:
            yield from self._ensure_server(status, now=entry.timestamp)
            session = self.server
            assert session is not None

            match result := method(self, entry, session=session, **kwargs):
                case None:
                    return
                case Event():
                    yield result
                case _:
                    yield from result

        return wrapper

    if len(args) == 1:
        return decorator(args[0])

    return decorator


class ReplayBase:
    """Base class for implementing log replay."""

    __handlers: tuple[Handler, ...] = ()
    """Stores the `Handler`s registered with this replay."""

    server: ServerSession | None = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)

        # Collect all methods decorated with the _handler attribute.
        handlers: list[Handler] = list(cls.__handlers)
        handlers.extend(
            cast(Handler, method)
            for method in filter(
                lambda x: getattr(x, "_handler", False), cls.__dict__.values()
            )
        )
        cls.__handlers = tuple(handlers)

    @overload
    def __call__(self: Self, entrys: Iterable[LogEntry], /) -> Iterator[Event]: ...

    @overload
    def __call__(self: Self, entry: LogEntry, /) -> Iterator[Event]: ...

    def __call__(self: Self, arg: LogEntry | Iterable[LogEntry], /) -> Iterator[Event]:
        if isinstance(arg, LogEntry):
            yield from self._handle(arg)
        else:
            for event in arg:
                yield from self._handle(event)

    def _handle(self: Self, entry: LogEntry) -> Iterator[Event]:
        """Handles the next `LogEntry`."""

        if (session := self.server) is not None:
            delta = entry.timestamp - session.heartbeat
            if delta < timedelta():
                warn(
                    f"time ran backwards by {delta}",
                    notes=(Note("while handling log entry", context=entry),),
                )
                yield Discontinuity(entry.timestamp, since=session.heartbeat)

        # Execute all handlers that match the message.
        for handler in self.__handlers:
            try:
                match result := handler(self, entry):
                    case None:
                        continue
                    case Event():
                        yield result
                    case _:
                        yield from result
            except Exception as e:
                error(
                    f"error in handler {handler.__qualname__!r}: {e}",
                    notes=(Note("while handling log entry", context=entry),),
                )

    def _flush(
        self: Self, session: ServerSession, *, discontinuity: Instant | None = None
    ) -> Iterator[Event]:
        if session.startup.done is None:
            # Startup event has not been emitted yet, do so now.
            yield session.startup

        if discontinuity is not None:
            yield Discontinuity(discontinuity, since=session.heartbeat)


class ProcessReplay(ReplayBase):
    """Implements the server process event replay."""

    def _ensure_server(
        self: Self, status: RunningStatus | None = None, *, now: Instant
    ) -> Iterator[Event]:
        # Ensure that there is a server session.
        if (session := self.server) is None:
            yield Discontinuity(now)

            # Create the minimum-viable server session.
            session = self.server = ServerSession(now)
            status = status or ServerStatus.Initialized
        elif status is None or session.status == status:
            # The server is in the expected state.
            session.heartbeat = now
            return
        elif session.status < status:
            # There is a discontinuity due to the state lagging behind.
            yield from self._flush(session, discontinuity=now)
        elif session.status > status:
            # There is a discontinuity due to the an unepxected reset.
            yield from self._flush(session, discontinuity=now)

            # Assume the server crashed after its last heartbeat.
            session.status = ServerStatus.Crashed
            yield Crashed(session.heartbeat, causes=session.take_exceptions())

        # Transition the server into the expected state.
        session.heartbeat = now
        session.status = status
        if status == ServerStatus.Playing:
            session.startup.done = now
            yield session.startup

    @handler(r"^Starting minecraft server version (?P<version>.+)$")
    def _initialize(self: Self, entry: LogEntry, /, **groups: str | None):
        if (session := self.server) is not None and session.status.is_running:
            # There is a discontinuity due to the server already running.
            yield from self._flush(session, discontinuity=entry.timestamp)

            # Assume the server crashed after its last heartbeat.
            session.status = ServerStatus.Crashed
            yield Crashed(session.heartbeat, causes=session.take_exceptions())

        session = self.server = ServerSession(entry.timestamp)
        session.startup.version = (
            Version.parse(groups["version"] or "") or groups["version"]
        )
        # Startup event is delayed until Playing state.

    @handler
    @session
    def _exception(self: Self, entry: LogEntry, /, session: ServerSession):
        if (entry.level <= LogLevel.FATAL) or (
            entry.level <= LogLevel.ERROR and "Exception" in entry.message
        ):
            session.exceptions.append(entry)

    @handler(r"^This crash report has been saved to: (?P<report>.+)$")
    @session
    def _crash(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if not session.status.is_running:
            # Server is already in a stopped/crashed state.
            return

        yield from self._flush(session)

        # Convert the relative report path to the native format.
        if (report := groups.get("report")) is None:
            pass
        elif (pos := report.find("/./")) != -1:
            report = Path(PurePosixPath(report[pos + 1 :]))
        elif pos := report.find("\\.\\") != -1:
            report = Path(PureWindowsPath(report[pos + 1 :]))
        else:
            report = None

        # Transition to the crashed state.
        session.status = ServerStatus.Crashed
        yield Crashed(entry.timestamp, causes=session.take_exceptions(), report=report)

    @handler(
        r"^Starting Minecraft server on (?P<interface>)",
        interface=r"(?:\*|\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}):\d+",
    )
    @session(ServerStatus.Initialized)
    def _listen(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ):
        if (interface := groups["interface"]) is not None:
            try:
                interface = IPv4Endpoint.parse(interface or "")
            except ParseError as e:
                warn(
                    f"invalid IP endpoint: {e}",
                    location=Location(Path("<log entry>"), 1, e.offset + 1),
                    context=interface,
                )
                interface = None

        session.startup.binding = interface
        session.status = ServerStatus.Listening
        # Startup event is delayed until Playing state.

    @handler(r"^Preparing level \"(?P<world>[^\"]+)\"")
    @session(ServerStatus.Listening)
    def _load(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ):
        session.startup.world = groups["world"]
        session.status = ServerStatus.Loading
        # Startup event is delayed until Playing state.

    @handler(r"^Done \((?P<delay_s>)s\)!", delay_s=_DECIMAL_PATTERN)
    @session(ServerStatus.Loading)
    def _done(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Startup:
        session.startup.done = entry.timestamp
        session.status = ServerStatus.Playing
        return session.startup

    @handler(r"^Can't keep up!(?:.*?(?P<skipped_ms>\d+)ms behind.*)?")
    @session(ServerStatus.Playing)
    def _overloaded(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Overloaded:
        if (skipped_ms := groups["skipped_ms"]) is not None:
            skipped_ms = timedelta(milliseconds=int(skipped_ms))
        return Overloaded(entry.timestamp, skipped_time=skipped_ms)

    @handler(
        r"^Stopping (?:the )?server",
        r"^\[(?P<player>): Stopping the server\]",
        player=LOGIN_NAME_PATTERN,
    )
    @session
    def _stop(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if not session.status.is_running:
            # Server is already in a stopped/crashed state.
            return

        yield from self._flush(session)

        by: PlayerID | None = None
        if (player := groups["player"]) is not None:
            by = session.resolve(player)

        session.status = ServerStatus.Stopped
        yield Shutdown(entry.timestamp, by=by)


class ConnectionReplay(ProcessReplay):
    def _ensure_player(
        self: Self, session: ServerSession, name: LoginName, *, now: Instant
    ) -> Iterator[Event]:
        if name in session:
            # The player is online.
            return

        # There is a discontinuity due to the player not being online.
        yield from self._flush(session, discontinuity=now)

        # Handle login name doubling.
        try:
            yield session.connect(now, name)
        except LoginInUseError:
            yield Discontinuity(now, since=session.heartbeat)
            yield Disconnect(now, session.resolve(name))
            session.disconnect(name)
            yield session.connect(now, name)

    @handler(
        r"^(?P<player>)\[/(?P<endpoint>)\] logged in with entity id (?P<entity_id>\d+) at \((?P<x>), (?P<y>), (?P<z>)\)",
        player=LOGIN_NAME_PATTERN,
        endpoint=r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+",
        x=_DECIMAL_PATTERN,
        y=_DECIMAL_PATTERN,
        z=_DECIMAL_PATTERN,
    )
    @session(ServerStatus.Playing)
    def _connected(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if (player := groups["player"]) is None:
            return

        if (player_session := session.get(player)) is not None:
            # The player must have disconnected and reconnected!
            yield Discontinuity(entry.timestamp, since=session.heartbeat)
            yield Disconnect(
                session.heartbeat,
                player=session.resolve(player),
            )
            session.disconnect(player)

        if (endpoint := groups["endpoint"]) is not None:
            try:
                endpoint = IPv4Endpoint.parse(endpoint)
            except ParseError as e:
                warn(
                    f"invalid IP endpoint: {e}",
                    location=Location(Path("<log entry>"), 1, e.offset + 1),
                    context=endpoint,
                )
                endpoint = None

        if (entity_id := groups["entity_id"]) is not None:
            entity_id = int(entity_id)

        location: Coords | None = None
        if (
            (x := groups["x"]) is not None
            and (y := groups["y"]) is not None
            and (z := groups["z"]) is not None
        ):
            location = Coords(
                float(x.replace(",", ".")),
                float(y.replace(",", ".")),
                float(z.replace(",", ".")),
            )

        player_session = session.connect(entry.timestamp, player)
        player_session.endpoint = endpoint
        player_session.entity_id = entity_id
        player_session.location = location
        yield player_session

    @handler(
        r"^(?:§.)?(?P<player>)(?:§.)? joined the game",
        player=LOGIN_NAME_PATTERN,
    )
    @session(ServerStatus.Playing)
    def _join(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if (player := groups["player"]) is None:
            return

        if (player_session := session.get(player)) is not None:
            if player_session.endpoint is not None:
                # We ignore the "weaker" join message.
                return

            # The player must have disconnected and reconnected!
            yield Discontinuity(entry.timestamp, since=session.heartbeat)
            yield Disconnect(
                session.heartbeat,
                player=session.resolve(player),
            )
            session.disconnect(player)

        yield session.connect(entry.timestamp, player)

    @handler(
        r"^UUID of player (?P<player>) is (?P<uuid>)",
        player=LOGIN_NAME_PATTERN,
        uuid=UUID_PATTERN,
    )
    @session(ServerStatus.Playing)
    def _authenticated(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if (player := groups["player"]) is None or (uuid := groups["uuid"]) is None:
            return
        uuid = UUID(uuid)

        if player in session:
            # The player must have disconnected and reconnected!
            yield Discontinuity(entry.timestamp, since=session.heartbeat)
            yield Disconnect(
                session.heartbeat,
                player=session.resolve(player),
            )
            session.disconnect(player)

        session._logins.forget(uuid)
        session._logins.remember(player, uuid)
        yield Authenticated(entry.timestamp, PlayerID(player, uuid))

    @handler(
        r"^(?P<player>) lost connection: (?P<reason>.+)$",
        player=LOGIN_NAME_PATTERN,
    )
    @session(ServerStatus.Playing)
    def _disconnect(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if (player := groups["player"]) is None:
            return

        yield from self._ensure_player(session, player, now=entry.timestamp)

        yield Disconnect(
            entry.timestamp,
            session.resolve(player),
            reason=groups["reason"],
        )
        session.disconnect(player)

    @handler(
        r"^(?:§.)?(?P<player>)(?:§.)? left the game",
        player=LOGIN_NAME_PATTERN,
    )
    @session
    def _left(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if (player := groups["player"]) is None:
            return

        if player not in session:
            return

        yield Disconnect(entry.timestamp, session.resolve(player))
        session.disconnect(player)


class GameReplay(ConnectionReplay):
    """Implements the full game replay."""

    @handler
    def _died(self: Self, entry: LogEntry):
        if (session := self.server) is None:
            return

        if (death := match_death_message(entry.message, players=session)) is None:
            return

        if not isinstance((victim := death.victim), PlayerID):
            return

        yield Died(entry.timestamp, victim, message=entry.message, cause=death.cause)

    @handler(
        r"^\[(?P<by>): Teleported (?P<player>) to (?:(?P<target>)|(?P<x>), (?P<y>), (?P<z>))\]",
        by=LOGIN_NAME_PATTERN,
        player=LOGIN_NAME_PATTERN,
        target=LOGIN_NAME_PATTERN,
        x=_DECIMAL_PATTERN,
        y=_DECIMAL_PATTERN,
        z=_DECIMAL_PATTERN,
    )
    @session(ServerStatus.Playing)
    def _teleported(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if (by := groups["by"]) is None or (player := groups["player"]) is None:
            return

        yield from self._ensure_player(session, by, now=entry.timestamp)
        yield from self._ensure_player(session, player, now=entry.timestamp)

        if (target := groups["target"]) is not None:
            yield from self._ensure_player(session, target, now=entry.timestamp)
            yield PlayerTeleport(
                entry.timestamp,
                session.resolve(player),
                by=session.resolve(by),
                target=session.resolve(target),
            )
            return

        if (
            (x := groups["x"]) is not None
            and (y := groups["y"]) is not None
            and (z := groups["z"]) is not None
        ):
            yield LocalTeleport(
                entry.timestamp,
                session.resolve(player),
                by=session.resolve(by),
                target=Coords(
                    float(x.replace(",", ".")),
                    float(y.replace(",", ".")),
                    float(z.replace(",", ".")),
                ),
            )
            return

    @handler(
        r"^(?P<player>) has just earned the achievement \[(?P<name>[^\]]+)\]",
        player=LOGIN_NAME_PATTERN,
    )
    @session(ServerStatus.Playing)
    def _achievement(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if (player := groups["player"]) is None or (name := groups["name"]) is None:
            return

        yield from self._ensure_player(session, player, now=entry.timestamp)

        yield Achievement(entry.timestamp, session.resolve(player), name=name)

    @handler(
        r"^(?:\[(?P<server>Server)\]|<(?P<player>)>) (?P<message>.+)$",
        player=LOGIN_NAME_PATTERN,
    )
    @session(ServerStatus.Playing)
    def _chat(
        self: Self, entry: LogEntry, /, session: ServerSession, **groups: str | None
    ) -> Iterator[Event]:
        if (player := groups["player"]) is not None:
            yield from self._ensure_player(session, player, now=entry.timestamp)
            sender = session.resolve(player)
        else:
            sender = SERVER_CHAT

        yield ChatMessage(
            entry.timestamp,
            sender=sender,
            message=groups["message"] or "",
        )


class _WithEventsEntryPoint(Protocol):
    @staticmethod
    def __call__(*, events: Iterable[Event]): ...


def with_events(entry_point: _WithEventsEntryPoint):
    """Wraps a CLI entry point to replay server events."""

    @with_logs
    @wraps_entry_point(entry_point, "events")
    def wrapper(
        *arguments,
        log_entries: Iterable[Parsed[LogEntry]],
        replay: Annotated[
            Literal["process", "connections", "game"],
            Option(
                "--replay",
                help="Replay handler to use.",
            ),
        ] = "game",
        **options,
    ):
        def replay_events() -> Iterator[Event]:
            handler = {
                "process": ProcessReplay,
                "connections": ConnectionReplay,
                "game": GameReplay,
            }[replay]()

            for entry in log_entries:
                yield from handler(entry.value)

        return entry_point(
            *arguments,
            events=replay_events(),
            **options,
        )

    return wrapper
