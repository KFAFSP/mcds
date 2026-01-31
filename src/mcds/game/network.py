"""Provides abstractions for networking concerns."""

from ipaddress import IPv4Address
from typing import Annotated, Any, Final, NewType, Self

from msgspec import Meta, Struct
from msgspec.json import schema
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment

from mcds.cli.source import ParseError


PortNumber = NewType("PortNumber", int)
"""Represents a port number."""

ALL_INTERFACES: Final = IPv4Address(0)
"""IPv4 address that binds to any interface."""


class IPv4Endpoint(Struct, frozen=True, array_like=True):
    """Represents an IPv4 endpoint, comprised of an address and a port."""

    ip: IPv4Address
    """IPv4 address of the endpoint."""
    port: Annotated[PortNumber, Meta(ge=0, lt=2**16)]
    """Port number."""

    @classmethod
    def parse(cls, text: str) -> "IPv4Endpoint | None":
        """Parses an `IPv4Endpoint`.

        Args:
            text (str): Text to parse.

        Raises:
            ParseError: `text` contains invalid fields.

        Returns:
            AnyVersion | None: Parsed `IPv4Endpoint`, or `None` if not an endpoint.
        """

        if (sep := text.rfind(":")) == -1:
            return None

        ip: IPv4Address
        if sep == 1 and text[0] == "*":
            ip = ALL_INTERFACES
        else:
            try:
                ip = IPv4Address(text[:sep])
            except ValueError as e:
                raise ParseError("expected IPv4 address", length=sep, cause=e)

        port: PortNumber
        try:
            port = PortNumber(int(text[sep + 1 :]))
        except ValueError as e:
            raise ParseError("expected port", sep + 1, end=len(text), cause=e)
        if port < 1 or port >= 2**16:
            raise ParseError(
                "port number out of range 1..65535", sep + 1, end=len(text)
            )

        return IPv4Endpoint(ip, port)

    def __str__(self: Self) -> str:
        if (ip := self.ip) == ALL_INTERFACES:
            ip = "*"

        return f"{ip}:{self.port}"

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if (ip := self.ip) == ALL_INTERFACES:
            ip = "*"

        yield Segment(f"{ip}", console.get_style("network.ip"))
        yield Segment(f":{self.port}", console.get_style("network.port"))


def encode_hook(value: Any) -> Any:
    """Partial msgspec encode hook that enables `IPv4Address` support."""

    if isinstance(value, IPv4Address):
        return int(value)

    return NotImplemented


def decode_hook(as_type: type, value: Any) -> Any:
    """Partial msgspec decode hook that enables `IPv4Address` support."""

    if as_type is IPv4Address:
        if isinstance(value, int):
            return IPv4Address(value)

        raise TypeError(f"can't convert {value!r} to IPv4Address")

    return NotImplemented


def schema_hook(as_type: type) -> dict[str, Any]:
    """Patrial msgspec schema hook that enables `IPv4Address` support."""

    if as_type is IPv4Address:
        return schema(str)

    return NotImplemented
