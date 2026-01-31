"""Models Minecraft client logins.

Every minecraft client has a session-unique login name, which can be used to uniquely
identify it in the context of a server session. In addition, clients that are
logged in via the Minecraft web services have a certifiable unique Minecraft account
that is reported to the server. This allows players to be identified across sessions.
"""

from collections.abc import Iterator
from functools import total_ordering
import re
from typing import Annotated, Any, Final, Protocol, Self, TypeAlias, overload
from uuid import UUID

from msgspec import Struct
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment

LOGIN_NAME_PATTERN: Final = re.compile(r"[a-zA-Z0-9_]{1,16}")
"""Pattern that matches (Java edition) login names."""

# FIXME: We can't use `type`, because that wouldn't support isinstance() or __init__.
#        While typing.NewType would fix __init__, it also doesn't allow isinstance().
#        Also, typing.NewType can't refer to an Annotated type anyways.
LoginName: TypeAlias = Annotated[str, LOGIN_NAME_PATTERN]
"""Constrained string that holds a (Java edition) login name."""

UUID_PATTERN: Final = re.compile(
    r"[0-9a-zA-Z]{8}-(?:[0-9a-zA-Z]{4}-){3}[0-9a-zA-Z]{12}|[0-9a-zA-Z]{32}"
)
"""Pattern that matches a standard hexadecimal UUID."""

# FIXME: We can't use `type`, because that wouldn't support isinstance() or __init__.
#        While typing.NewType would fix __init__, it also doesn't allow isinstance().
AccountID: TypeAlias = UUID
"""Uniquely identifies a Minecraft account."""


def shorten_account_id(account_id: AccountID) -> str:
    """Obtains a shorter version of an AccountID (for displaying)."""

    # Use the last 12 hexadecimal digits.
    return account_id.hex[20:]


@total_ordering
class PlayerID(Struct, frozen=True, omit_defaults=True):
    """Identifies a player using their login name or account.

    A `PlayerID` must have a login name, which uniquely identifies a client during
    a session on a server. However, the login name is not necessarily unique across
    different sessions. Such IDs have to be resolved in the context of a server
    session, i.e., they are session-local.

    To obtain a (globally) unique `PlayerID`, the login name can be associated with
    an optional `AccountID` that uniquely identifies a Minecraft account. When this
    ID is known, the login name no longer participates in equality comparison. This
    means that two `PlayerID`s with different login names can refer to the same
    unique player.
    """

    login_name: LoginName
    """Login name of the player."""
    account_id: AccountID | None = None
    """Minecraft account ID of the player (optional)."""

    def __str__(self: Self) -> str:
        if (account_id := self.account_id) is not None:
            account_id = f" ({shorten_account_id(account_id)})"

        return f"{self.login_name}{account_id}"

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield Segment(self.login_name, console.get_style("player.name"))

        if (account_id := self.account_id) is not None:
            yield Segment(
                f" ({shorten_account_id(account_id)})",
                console.get_style("player.uuid"),
            )

    def __hash__(self: Self) -> int:
        if self.account_id is not None:
            # Unique identifiers are compared using their account IDs.
            return hash(self.account_id)

        # Session-local identifiers are compared using their login names.
        return hash(self.login_name)

    def __eq__(self: Self, rhs: Any) -> bool:
        """Determines whether two `PlayerID`s refer to the same player.

        Args:
            rhs (PlayerID | AccountID | str): Other player ID.

        Returns:
            bool: Whether both instances refer to the same player in all contexts.
        """

        match rhs:
            case PlayerID(login_name, account_id):
                if self.account_id != account_id:
                    # Account identifiers must match (may both be None).
                    return False

                return self.login_name == login_name
            case AccountID() as account_id:
                return self.account_id == account_id
            case str() as login_name:
                return self.login_name == login_name
            case _:
                return NotImplemented

    def __lt__(self: Self, rhs: Any) -> bool:
        """Establishes a total odering of `PlayerID`s.

        Args:
            rhs (PlayerID | AccountID | str): Other player ID.

        Returns:
            bool: Whether this instance must sort before `rhs`.
        """

        match rhs:
            case PlayerID(login_name, account_id):
                # Compare account identifiers, if any is given.
                if (our_account_id := self.account_id) is not None:
                    return account_id is not None and our_account_id < account_id
                elif account_id is not None:
                    return False

                return self.login_name < login_name
            case AccountID() as account_id:
                return (
                    our_account_id := self.account_id
                ) is not None and our_account_id < account_id
            case str() as login_name:
                return self.login_name < login_name
            case _:
                return NotImplemented


AnyPlayerID = PlayerID | AccountID | LoginName
"""Union of types that can be used to identify a player.

In addition to the `PlayerID` type, an `AccountID` or the player's login name as a
string can also be used to identify a player in resolvable contexts. However, when
storing an ID for later use, the `PlayerID` type should always be used.
"""


class LoginResolver(Protocol):
    """Provides a method to resolve login names and Minecraft account IDs."""

    @overload
    def resolve(self: Self, login_name: LoginName, /) -> PlayerID:
        """Resolves the specified login name.

        If the database has an associated `AccountID` for the give login name,
        returns a unique `PlayerID`. Otherwise, returns a session-local
        `PlayerID`.

        Args:
            login_name (LoginName): Player login name.

        Returns:
            PlayerID: Resolved `PlayerID`.
        """
        ...

    @overload
    def resolve(self: Self, id: PlayerID, /) -> PlayerID:
        """Resolves the specified `PlayerID`.

        If the ID is session-local, performs regular name resolution. Otherwise,
        resolves the stored account ID to an associated login name. If that fails,
        returns the original `id`.

        Args:
            id (PlayerID): `PlayerID` to resolve.

        Returns:
            PlayerID: Resolved `PlayerID`.
        """
        ...

    @overload
    def resolve(self: Self, account_id: AccountID, /) -> PlayerID | None:
        """Resolves the specified `AccountID`.

        Args:
            account_id (AccountID): `AccountID` to resolve.

        Returns:
            PlayerID | None: Resolved `PlayerID`, or `None` if not found.
        """
        ...


class LoginConflict(ValueError):
    """Indicates that an account is associated with more than one login name."""

    __slots__ = ("account_id", "old_login", "new_login")

    account_id: AccountID
    """Account identifier of the player."""
    old_login: LoginName
    """Current `LoginName` associated with the account."""
    new_login: LoginName
    """Incoming `LoginName` associated with the account."""

    def __init__(
        self: Self, *, account_id: AccountID, old_login: LoginName, new_login: LoginName
    ):
        super().__init__(
            f"login name {new_login} conflicts with {old_login} ({shorten_account_id(account_id)})"
        )
        self.account_id = account_id
        self.old_login = old_login
        self.new_login = new_login


class AccountConflict(ValueError):
    """Indicates that a login name is associated with more than one account."""

    __slots__ = ("login_name", "old_account", "new_account")

    login_name: LoginName
    """Login name of the player."""
    old_account: AccountID
    """Current `AcountID` associated with the login name."""
    new_account: AccountID
    """Incoming `AcountID` to be associated with the login name."""

    def __init__(
        self: Self,
        *,
        login_name: LoginName,
        old_account: AccountID,
        new_account: AccountID,
    ):
        super().__init__(
            f"login name {login_name} ({shorten_account_id(old_account)}) conflicts with ({shorten_account_id(new_account)})"
        )
        self.login_name = login_name
        self.old_account = old_account
        self.new_account = new_account


class LoginDatabase(LoginResolver):
    """Implements a `LoginResolver` based on two dictionaries."""

    __slots__ = ("_login_to_account", "_account_to_login")

    _login_to_account: dict[LoginName, AccountID]
    _account_to_login: dict[AccountID, LoginName]

    def __init__(self: Self):
        self._login_to_account = dict()
        self._account_to_login = dict()

    @overload
    def resolve(self: Self, login_name: LoginName, /) -> PlayerID: ...
    @overload
    def resolve(self: Self, id: PlayerID, /) -> PlayerID: ...
    @overload
    def resolve(self: Self, account_id: AccountID, /) -> PlayerID | None: ...
    def resolve(self: Self, id: AnyPlayerID, /) -> PlayerID | None:
        if isinstance(id, AccountID):
            # Perform reverse lookup.
            if (login_name := self._account_to_login.get(id)) is not None:
                return PlayerID(login_name, id)

            return None

        if isinstance(id, PlayerID):
            if (account_id := id.account_id) is not None:
                return PlayerID(id.login_name, account_id)

            # Fall through to login name resolution.
            id = id.login_name

        # Perform forward lookup.
        return PlayerID(id, self._login_to_account.get(id))

    @overload
    def login_name(self: Self, id: LoginName | PlayerID, /) -> LoginName:
        """Resolves the login name of the specified player.

        Args:
            id (LoginName | PlayerID): Player identifier.

        Returns:
            LoginName: Resolved login name.
        """
        ...

    @overload
    def login_name(self: Self, id: AccountID, /) -> LoginName | None:
        """Resolves the login name of the specified account.

        Args:
            id (AccountID): Account identifier.

        Returns:
            LoginName: Resolved login name, or `None` if unknown.
        """
        ...

    def login_name(self: Self, id: AnyPlayerID, /) -> LoginName | None:
        match id:
            case AccountID():
                return self._account_to_login.get(id)
            case PlayerID(login_name, account_id):
                return (
                    account_id and self._account_to_login.get(account_id) or login_name
                )
            case _:
                return id

    def remember(self: Self, login_name: LoginName, account_id: AccountID) -> PlayerID:
        """Associates a login name with an account ID.

        Args:
            login_name (LoginName): Player login name.
            account_id (AccountID): Player account identifier.

        Raises:
            AccountConflict: `login_name` is associated with a different account.
            LoginConflict: `account_id` is associated with a different login.

        Returns:
            PlayerID: Unique `PlayerID`.
        """

        if (old_account := self._login_to_account.get(login_name)) is not None:
            if account_id != old_account:
                raise AccountConflict(
                    login_name=login_name,
                    old_account=old_account,
                    new_account=account_id,
                )
        elif (old_login := self._account_to_login.get(account_id)) is not None:
            if login_name != old_login:
                raise LoginConflict(
                    account_id=account_id, old_login=old_login, new_login=login_name
                )

        self._login_to_account[login_name] = account_id
        self._account_to_login[account_id] = login_name
        return PlayerID(login_name, account_id)

    @overload
    def forget(self: Self, /):
        """Removes all stored account information."""
        ...

    @overload
    def forget(self: Self, id: AnyPlayerID, /) -> bool:
        """Removes the account information associated with the given player.

        Args:
            id (AnyPlayerId): Player identifier.

        Returns:
            bool: Whether any information was removed.
        """
        ...

    def forget(self: Self, id: AnyPlayerID | None = None) -> bool | None:
        if id is None:
            self._login_to_account.clear()
            self._account_to_login.clear()
            return None

        if isinstance(id, PlayerID):
            id = id.account_id or id.login_name

        if isinstance(id, AccountID):
            if (login_name := self._account_to_login.get(id)) is None:
                return False

            del self._login_to_account[login_name]
            del self._account_to_login[id]
            return True

        if (account_id := self._login_to_account.get(id)) is None:
            return False

        del self._login_to_account[id]
        del self._account_to_login[account_id]
        return True

    def __contains__(self: Self, id: AnyPlayerID, /) -> bool:
        if isinstance(id, PlayerID):
            id = id.account_id or id.login_name

        if isinstance(id, AccountID):
            return id in self._account_to_login

        return id in self._login_to_account

    def __getitem__(self: Self, login_name: LoginName, /) -> PlayerID:
        return self.resolve(login_name)

    def __setitem__(self: Self, login_name: LoginName, account_id: AccountID, /):
        self.remember(login_name, account_id)

    def __delitem__(self: Self, id: AnyPlayerID, /):
        self.forget(id)

    def __iter__(self: Self) -> Iterator[PlayerID]:
        for login_name, account_id in self._login_to_account.items():
            yield PlayerID(login_name, account_id)

    def __len__(self: Self) -> int:
        return len(self._login_to_account)


class PlayerInfo[T](LoginResolver):
    """Provides access to a mapping from `PlayerID`s to generic data `T`."""

    def get(self: Self, id: AnyPlayerID, /) -> T | None:
        """Tries to obtain the information associated with the given player.

        Args:
            id (AnyPlayerID): Player identifier.

        Returns:
            T | None: Information associated with the player, or `None` if none found.
        """
        ...

    def __contains__(self: Self, id: AnyPlayerID, /) -> bool:
        """Determines whether the given player has associated information.

        Args:
            id (AnyPlayerID): Player identifier.

        Returns:
            bool: Whether the specified player has associated information.
        """
        ...

    def __getitem__(self: Self, id: AnyPlayerID, /) -> T:
        """Obtains the information associated with the given player.

        Args:
            id (AnyPlayerID): Player identifier.

        Returns:
            T: Information associated with the player.

        Raises:
            KeyError: Player is not in the database.
        """
        ...


class NoPlayerInfo(PlayerInfo):
    """Implements `PlayerInfo` that is always empty."""

    @overload
    def resolve(self: Self, login_name: LoginName, /) -> PlayerID: ...
    @overload
    def resolve(self: Self, id: PlayerID, /) -> PlayerID: ...
    @overload
    def resolve(self: Self, account_id: AccountID, /) -> PlayerID | None: ...
    def resolve(self: Self, id: AnyPlayerID, /) -> PlayerID | None:
        match id:
            case PlayerID():
                return id
            case AccountID():
                return None
            case _:
                return PlayerID(id)

    def get(self: Self, id: AnyPlayerID, /) -> None:
        return None

    def __contains__(self: Self, id: AnyPlayerID, /) -> bool:
        return False

    def __getitem__(self: Self, id: AnyPlayerID, /) -> None:
        raise KeyError(f"player {id} not found")

    def __iter__(self: Self) -> Iterator:
        return iter(())


NO_PLAYERS: Final = NoPlayerInfo()
"""The `NoPlayerInfo` singleton."""
