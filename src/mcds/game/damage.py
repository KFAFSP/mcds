"""Models Minecraft entity damage."""

from importlib import resources
import re
from typing import Any, Final

from msgspec import Struct
from msgspec.json import Decoder

from .login import NO_PLAYERS, PlayerID, PlayerInfo
from mcds import data
from mcds.utils import make_pattern


class CauseOfDeath(Struct, frozen=True, omit_defaults=True):
    """Stores information about the cause of death of an entity."""

    message_id: str
    """Identifier of the death message pattern."""
    damage_type: str
    """Damage type inflicted on the entity."""
    attacker: PlayerID | str | None = None
    """Attacker that inflicted the damage (optional)."""
    weapon: str | None = None
    """Weapon that inflicted the damage (optional)."""


class DeathMessage(Struct, frozen=True, omit_defaults=True, array_like=True):
    """Describes a death message pattern."""

    pattern: re.Pattern
    """Regular expression matching this message."""
    damage_type: str
    """Damage type identifier."""


def _load_death_messages() -> dict[str, DeathMessage]:
    def dec_hook(as_type: type, value: Any) -> Any:
        if as_type is not re.Pattern:
            raise NotImplementedError(f"unsupported type {as_type!r}")

        if not isinstance(value, str):
            raise TypeError(f"expected str, but got {type(value)!r}")

        # FIXME: This seems like the most conservative way, but can we do better?
        return make_pattern(f"^{value}$", victim=".*?", attacker=".*?", weapon=".*?")

    decoder = Decoder(dict[str, DeathMessage], dec_hook=dec_hook)
    return decoder.decode(resources.read_binary(data, "death_messages.json"))


DEATH_MESSAGES: Final = _load_death_messages()
"""Lookup of known death messages."""


class Death(Struct, frozen=True, omit_defaults=True):
    """Announces the death of an entity."""

    victim: PlayerID | str
    """Identifier of the entity that has died."""
    cause: CauseOfDeath | None = None
    """Cause of death (optional)."""


def match_death_message(text: str, *, players: PlayerInfo = NO_PLAYERS) -> Death | None:
    """Tries to match a known death message.

    Args:
        text (str): Message text.
        players (PlayerInfo, optional): Database of players currently online.
            Defaults to `NO_PLAYERS`.

    Returns:
        Death | None: Parsed `Death`, or `None` if none matched.
    """

    for message_id, message in DEATH_MESSAGES.items():
        if (match := message.pattern.match(text)) is None:
            continue

        groups = match.groupdict()
        if (victim := groups.get("victim")) is None:
            continue
        if victim in players:
            victim = players.resolve(victim)

        if (attacker := groups.get("attacker")) is not None:
            if attacker in players:
                attacker = players.resolve(attacker)

        return Death(
            victim,
            CauseOfDeath(
                message_id, message.damage_type, attacker, groups.get("weapon")
            ),
        )

    return None
