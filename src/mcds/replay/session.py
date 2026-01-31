"""Models Minecraft server process invocations (sessions)."""

from collections.abc import Iterator
from datetime import timedelta
from enum import IntEnum
from typing import Literal, Self, TypeAlias, overload

from .events import Connected, Startup
from mcds.game.login import (
    AccountID,
    AnyPlayerID,
    LoginDatabase,
    LoginName,
    PlayerID,
    PlayerInfo,
)
from mcds.logs.model import LogEntry
from mcds.utils import Instant


class ServerStatus(IntEnum):
    """Tracks the status of a Minecraft server process."""

    Crashed = -2
    """Server has crashed, process is dead."""
    Stopped = -1
    """Server has stopped normally, process is dead."""
    Initialized = 0
    """Server process gave its first life sign."""
    Listening = 1
    """Server was bound to a network interface."""
    Loading = 2
    """Server is loading the world."""
    Playing = 3
    """Server is playing normally."""

    @property
    def is_running(self: Self) -> bool:
        """Determines whether the process is running."""

        return self >= ServerStatus.Initialized

    def __str__(self: Self) -> str:
        return self.name


RunningStatus = Literal[
    ServerStatus.Initialized,
    ServerStatus.Listening,
    ServerStatus.Loading,
    ServerStatus.Playing,
]
"""Constraint on `ServerStatus` that expects a running server."""


# FIXME: We can't use `type`, because that wouldn't support isinstance() or __init__.
#        While typing.NewType would fix __init__, it also doesn't allow isinstance().
ClientSession: TypeAlias = Connected
"""Tracks a Minecraft client session."""


class LoginInUseError(ValueError):
    """Indicates that a login name is already in use."""

    __slots__ = ("id",)

    login_name: LoginName
    """Login name that is already in use."""

    def __init__(self: Self, login_name: LoginName):
        super().__init__(f"login name {login_name} is already in use")
        self.login_name = login_name


class NotLoggedInError(KeyError):
    """Indicates that a specified player is not logged in."""

    __slots__ = ("id",)

    id: PlayerID
    """Identifier of the player that is not logged in."""

    @overload
    def __init__(self: Self, id: LoginName, /): ...
    @overload
    def __init__(self: Self, id: PlayerID, /): ...
    @overload
    def __init__(self: Self, id: AccountID, /): ...
    def __init__(self: Self, id: AnyPlayerID, /):
        if isinstance(id, AccountID):
            id = PlayerID("<unknown>", id)

        if isinstance(id, str):
            id = PlayerID(id)

        super().__init__(f"player {id} is not logged in")
        self.id = id


class ClientManager(PlayerInfo[ClientSession]):
    """Manages logins and `ClientSessions` connected to a server."""

    __slots__ = ("_logins", "_sessions")

    _logins: LoginDatabase
    """Login names and accounts seen by the server."""
    _sessions: dict[str, ClientSession]
    """Clients currently connected to the server."""

    def __init__(self: Self):
        super().__init__()
        self._logins = LoginDatabase()
        self._sessions = dict()

    @overload
    def resolve(self: Self, login_name: LoginName, /) -> PlayerID: ...
    @overload
    def resolve(self: Self, id: PlayerID, /) -> PlayerID: ...
    @overload
    def resolve(self: Self, account_id: AccountID, /) -> PlayerID | None: ...
    def resolve(self: Self, id: AnyPlayerID, /) -> PlayerID | None:
        return self._logins.resolve(id)

    def connect(self: Self, now: Instant, id: LoginName | PlayerID) -> ClientSession:
        """Connects a new player.

        Args:
            now (Instant): Current timestamp.
            id (LoginName | PlayerID): Player identifier.

        Returns:
            ClientSession: Created session with the resolved `PlayerID`.

        Raises:
            LoginInUseError: Login name is already in use!
        """

        # Resolve the player ID fully, which will add authenticated information.
        id = self._logins.resolve(id)

        # Check that the login name is not in use.
        if (login_name := id.login_name) in self._sessions:
            raise LoginInUseError(login_name)

        session = self._sessions[login_name] = Connected(now, id)
        return session

    def disconnect(self: Self, id: AnyPlayerID, /):
        """Disconnects a player.

        Args:
            id (PlayerID): Player identifier.

        Raises:
            NotLoggedInError: Player is not connected.
        """

        # Check that the player is connected.
        if (login_name := self._logins.login_name(id)) not in self._sessions:
            raise NotLoggedInError(id)

        # Delete the player's session and their stored logins. They must be
        # re-authenticated before the next connection to ensure their name is
        # still the same, for example.
        del self._sessions[login_name]
        del self._logins[login_name]

    def get(self: Self, id: AnyPlayerID, /) -> ClientSession | None:
        if (login_name := self._logins.login_name(id)) not in self._sessions:
            return None

        return self._sessions[login_name]

    def __contains__(self: Self, id: AnyPlayerID, /) -> bool:
        return self._logins.login_name(id) in self._sessions

    def __getitem__(self: Self, id: AnyPlayerID, /) -> ClientSession:
        # Check that the player is connected.
        if (login_name := self._logins.login_name(id)) not in self._sessions:
            raise NotLoggedInError(id)

        return self._sessions[login_name]

    def __delitem__(self: Self, id: AnyPlayerID, /):
        self.disconnect(id)

    def __iter__(self: Self) -> Iterator[ClientSession]:
        return iter(self._sessions.values())

    def __len__(self: Self) -> int:
        return len(self._sessions)


class ServerSession(ClientManager):
    """Tracks a Minecraft server process invocation."""

    __slots__ = ("status", "startup", "heartbeat", "exceptions")

    status: ServerStatus
    """Status of the server process."""
    startup: Startup
    """Startup event and information."""
    heartbeat: Instant
    """Last heartbeat received from the server."""
    exceptions: list[LogEntry]
    """Stores a list of exceptions detected in this session."""

    def __init__(self: Self, startup: Instant):
        super().__init__()
        self.status = ServerStatus.Initialized
        self.startup = Startup(startup)
        self.heartbeat = startup
        self.exceptions = list()

    def take_exceptions(self: Self) -> tuple[LogEntry, ...]:
        """Obtains and resets the accumulated exceptions."""

        result = tuple(self.exceptions)
        self.exceptions.clear()
        return result

    @overload
    def uptime(self: Self, /) -> timedelta:
        """Calculates the current server uptime."""
        ...

    @overload
    def uptime(self: Self, *, player: AnyPlayerID) -> timedelta | None:
        """Calculates the uptime of the specified player.

        Args:
            player (AnyPlayerID): Player identifier.

        Returns:
            timedelta | None: Uptime of the player, or `None` if not connected.
        """
        ...

    def uptime(self: Self, *, player: AnyPlayerID | None = None) -> timedelta | None:
        if player is None:
            start = self.startup.timestamp
        else:
            if (session := self.get(player)) is None:
                return None
            start = session.timestamp

        return self.heartbeat - start
