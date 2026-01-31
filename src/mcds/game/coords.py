"""Models Minecraft's coordinate system.

Minecraft uses the 3 basis vectors `SOUTH`, `EAST` and `UP` to form a _left-handed_
coordinate system. This means that rotation is clockwise around the y-axis, with
`SOUTH` being defined as heading `0`.
"""

from math import atan2, cos, floor, sin, sqrt
import re
from typing import Final, Literal, Self, overload

from msgspec import Struct
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment

from mcds.utils import make_pattern


_DECIMAL: Final = re.compile(r"[+-]\d+(?:[\.,]\d+)?")
_PATTERN: Final = make_pattern(
    r"(?P<x>)[, ]\s*(?P<y>)[, ]\s*(?P<z>)", x=_DECIMAL, y=_DECIMAL, z=_DECIMAL
)


class Coords(Struct, frozen=True, array_like=True):
    """Stores coordinates in the Minecraft world coordinate system."""

    x: float = 0.0
    """Component in the `EAST` basis vector."""
    y: float = 0.0
    """Component in the `UP` basis vector."""
    z: float = 0.0
    """Component in the `SOUTH` basis vector."""

    @property
    def l1_norm(self: Self) -> float:
        """Computes the L1 norm."""

        return abs(self).sum()

    @property
    def l2_norm_sq(self: Self) -> float:
        """Computes the square of the L2 norm."""

        return self @ self

    @property
    def l2_norm(self: Self) -> float:
        """Computes the L2 norm."""

        return sqrt(self.l2_norm_sq)

    @property
    def horz(self: Self) -> "Coords":
        """Gets the horizontal components."""

        return Coords(self.x, 0, self.z)

    @property
    def vert(self: Self) -> "Coords":
        """Gets the vertical component."""

        return Coords(0, self.y, 0)

    def replace(
        self: Self,
        x: float | None = None,
        y: float | None = None,
        z: float | None = None,
    ) -> Coords:
        """Creates a copy with modified components."""

        return Coords(x or self.x, y or self.y, z or self.z)

    @classmethod
    def parse(cls, text: str) -> "Coords | None":
        """Parses a set of coordinates.

        Args:
            text (str): Text to parse.

        Returns:
            Coords | None: Parsed `Coords`, or `None` if not detected.
        """

        if (match := _PATTERN.match(text)) is None:
            return None

        return Coords(
            float(match.group("x").replace(",", ".")),
            float(match.group("y").replace(",", ".")),
            float(match.group("z").replace(",", ".")),
        )

    def sum(self: Self) -> float:
        return self.x + self.y + self.z

    def normalize(self: Self) -> "Coords":
        return self / self.l2_norm

    def block(self: Self) -> "Coords":
        return floor(self)

    def __abs__(self: Self) -> "Coords":
        return Coords(abs(self.x), abs(self.y), abs(self.z))

    def __neg__(self: Self) -> "Coords":
        return Coords(-self.x, -self.y, -self.z)

    def __floor__(self: Self) -> "Coords":
        return Coords(floor(self.x), floor(self.y), floor(self.z))

    def __round__(self: Self, ndigits=None) -> "Coords":
        return Coords(
            round(self.x, ndigits), round(self.y, ndigits), round(self.z, ndigits)
        )

    def __add__(self: Self, rhs: "Coords") -> "Coords":
        return Coords(self.x + rhs.x, self.y + rhs.y, self.z + rhs.z)

    def __sub__(self: Self, rhs: "Coords") -> "Coords":
        return Coords(self.x - rhs.x, self.y - rhs.y, self.z - rhs.z)

    def __mul__(self: Self, rhs: float) -> "Coords":
        return Coords(self.x * rhs, self.y * rhs, self.z * rhs)

    def __truediv__(self: Self, rhs: float) -> "Coords":
        return Coords(self.x / rhs, self.y / rhs, self.z / rhs)

    def __matmul__(self: Self, rhs: "Coords") -> float:
        return self.x * rhs.x + self.y * rhs.y + self.z * rhs.z

    def __str__(self: Self) -> str:
        return f"({self.x}, {self.y}, {self.z})"

    def __rich_console__(
        self: Self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield Segment("(", console.get_style("world.coords"))
        yield Segment(f"{self.x:.2f}", console.get_style("world.coords.x"))
        yield Segment(", ")
        yield Segment(f"{self.y:.2f}", console.get_style("world.coords.y"))
        yield Segment(", ")
        yield Segment(f"{self.z:.2f}", console.get_style("world.coords.z"))
        yield Segment(")", console.get_style("world.coords"))

    @overload
    def __getitem__(self: Self, index: int | Literal["x", "y", "z"], /) -> float: ...
    @overload
    def __getitem__(self: Self, slice: slice, /) -> tuple[float, ...]: ...
    def __getitem__(self: Self, index: int | slice | Literal["x", "y", "z"], /):
        if isinstance(index, (int, slice)):
            return (self.x, self.y, self.z)[index]

        return getattr(self, index)


NORTH: Final = Coords(z=-1.0)
"""Normalized direction vector poining north."""
EAST: Final = Coords(x=1.0)
"""Normalized direction vector poining east."""
SOUTH: Final = Coords(z=1.0)
"""Normalized direction vector poining south."""
WEST: Final = Coords(x=-1.0)
"""Normalized direction vector poining west."""
UP: Final = Coords(y=1.0)
"""Normalized direction vector poining up."""
DOWN: Final = Coords(y=-1.0)
"""Normalized direction vector poining down."""


def direction(heading: float, reference: Coords = SOUTH) -> Coords:
    """Obtains the direction vector for the specified heading.

    Args:
        heading (float): Heading in radians, relative to `reference`.
        reference (Coords, optional): Reference vector. Defaults to `SOUTH`.

    Returns:
        Coords: Normalized direction vector.
    """

    s = sin(heading)
    c = cos(heading)
    return Coords(
        round(reference.x * c - reference.z * s, 5),
        reference.y,
        round(reference.x * s + reference.z * c, 5),
    )


def heading(direction: Coords, reference: Coords = SOUTH) -> float:
    """Obtains the heading for the specified direction vector.

    Args:
        direction (Coords): Direction vector, does not need to be normalized.
        reference (Coords, optional): Reference vector. Defaults to `SOUTH`.

    Returns:
        float: Heading in radians, relative to `reference`.
    """

    a = direction.z * reference.x - direction.x * reference.z
    b = direction.x * reference.x + direction.z * reference.z
    return atan2(a, b)
