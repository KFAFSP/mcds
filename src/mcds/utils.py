"""Shared utilities."""

from collections.abc import Callable, Iterator
from datetime import datetime
from enum import EnumMeta
from functools import wraps
from pathlib import Path
import re
from typing import Annotated, Any, Final, Self

from msgspec import Meta

type Instant = Annotated[datetime, Meta(tz=True)]
"""Represents an instant in time."""


_SNAKE_CASE_PATTERN: Final = re.compile(r"([a-z0-9])([A-Z])")
_SUBST_PATTERN: Final = re.compile(r"\(\?P<([a-zA-Z_][a-zA-Z0-9_]*)>\)")


class NotAnInstanceError(Exception):
    """Error indicating a directory does not contain a Minecraft server isntance."""

    def __init__(self: Self, path: Path):
        super().__init__(f"directory '{path}' is not a Minecraft server instance")


def find_instances(root: Path, *, recursive: bool = True) -> Iterator[Path]:
    """Detects all Minecraft server instances under the root."""

    if (root / "server.properties").is_file():
        yield root
    elif recursive:
        for subdir in root.iterdir():
            if not subdir.is_dir():
                continue

            yield from find_instances(subdir, recursive=True)


def camel_case(id: str) -> str:
    """Converts an identifier into camelCase."""

    return f"{id[0].lower()}{id[1:]}"


def snake_case(id: str) -> str:
    """Converts an identifier into snake_case."""

    def _replace(m: re.Match) -> str:
        return f"{m[0]}_{m[1]}"

    return _SNAKE_CASE_PATTERN.sub(_replace, id).lower()


class ExtendEnumMeta(EnumMeta):
    """Allows extending an enum with new members."""

    def __new__(mcls, cls, bases, classdict, *, base_enum):
        members = {member.name: member.value for member in base_enum}
        classdict.update(members)
        return super().__new__(mcls, cls, bases, classdict)


def make_pattern(
    *alternatives: str | re.Pattern, **substitutions: str | re.Pattern
) -> re.Pattern:
    """Compiles a regular expression pattern.

    Concatenates the input alternatives using `|` into a regular expression. When an
    alternative is provided as a string, applies group substitution.

    Every occurrence of an empty capture group `(?P<name>)` is substituted with a
    capture group of the same name, but containing the pattern provided in the
    list of substitutions.

    Args:
        *alternatives (str | re.Pattern): List of alternatives.
        **substitutions (str | re.Pattern): Group substitutions to apply.

    Returns:
        re.Pattern: Compiled pattern.

    Raises:
        ValueError: Unknown group substitution in the input.
    """

    def stringify(x: str | re.Pattern) -> str:
        if isinstance(x, str):
            return _SUBST_PATTERN.sub(substitute, x)

        return x.pattern

    def substitute(m: re.Match) -> str:
        if m[1] not in substitutions:
            raise ValueError(f"unknown substitution {m[1]!r}")

        return f"(?P<{m[1]}>{stringify(substitutions[m[1]])})"

    return re.compile("|".join(map(stringify, alternatives)))


def make_enc_hook(partial_enc_hook: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Makes a `msgspec` encoder hook from a partial implementation."""

    @wraps(partial_enc_hook)
    def wrapper(value: Any) -> Any:
        if (result := partial_enc_hook(value)) is not NotImplemented:
            return result

        raise NotImplementedError(f"unsupported type {type(value)!r}")

    return wrapper


def make_dec_hook(
    partial_dec_hook: Callable[[type, Any], Any],
) -> Callable[[type, Any], Any]:
    """Makes a `msgspec` decoder hook from a partial implementation."""

    @wraps(partial_dec_hook)
    def wrapper(as_type: type, value: Any) -> Any:
        if (result := partial_dec_hook(as_type, value)) is not NotImplemented:
            return result

        raise NotImplementedError(f"unsupported type {as_type!r}")

    return wrapper


def make_schema_hook(
    partial_schema_hook: Callable[[type], dict[str, Any]],
) -> Callable[[type], dict[str, Any]]:
    """Makes a `msgspec` JSON schema hook from a partial implementation."""

    @wraps(partial_schema_hook)
    def wrapper(as_type: type) -> dict[str, Any]:
        if (result := partial_schema_hook(as_type)) is not NotImplemented:
            return result

        raise NotImplementedError(f"unsupported type {as_type!r}")

    return wrapper
