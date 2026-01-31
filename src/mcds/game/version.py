"""Models Minecraft version identifiers."""

from functools import total_ordering
import re
from typing import Annotated, Any, Final, Literal, Self

from msgspec import Meta, Struct, StructMeta
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment

from mcds.cli.source import ParseError
from mcds.utils import make_pattern


_AZ_PATTERN: Final = re.compile(r"[a-z]")
_MILESTONE_PATTERN: Final = make_pattern(
    r"(?P<type>)?(?P<major>\d+)\.(?P<minor>\d+)(?:\.(?P<patch>\d+))?(?:[- ](?P<build>))?",
    type=r"alpha |beta |release ",
    build=r"(?:(?P<build_type>)[- ]?(?P<build_number>\d+))",
    build_type=r"rc|release candidate|pre|pre[- ]?release",
)
_SNAPSHOT_PATTERN: Final = make_pattern(
    r"(?P<year>\d\d)w(?P<week>\d\d)(?P<build>)",
    build=_AZ_PATTERN,
)


class VersionMeta(StructMeta):
    """Metaclass for version identifiers."""

    def __new__(mcls, name, bases, namespace, **struct_config):
        struct_config.setdefault("omit_defaults", True)
        struct_config.setdefault("array_like", True)
        struct_config.setdefault("tag", lambda x: x.lower())
        struct_config.setdefault("tag_field", "kind")
        return super().__new__(
            mcls,
            name,
            bases,
            namespace,
            frozen=True,
            **struct_config,
        )


class Version(Struct, metaclass=VersionMeta):
    """Base class for version identifiers.

    For (de-)serialization, use the `AnyVersion` union.
    """

    @classmethod
    def parse(cls, text: str) -> AnyVersion | None:
        """Parses a version identifier.

        Args:
            text (str): Text to parse.

        Raises:
            ParseError: `text` contains invalid fields.

        Returns:
            AnyVersion | None: Parsed version identifier, or `None` if not a version.
        """

        text = text.lower()

        if (match := _MILESTONE_PATTERN.match(text)) is not None:
            match type := (match.group("type") or "r")[0]:
                case "a":
                    type = "alpha"
                case "b":
                    type = "beta"
                case "r":
                    type = "release"
                case _:
                    raise ParseError(
                        f"unknown milestone type {type!r}",
                        match.start("type"),
                        end=match.end("type"),
                    )

            if (major := int(match.group("major"))) < 0:
                raise ParseError(
                    "major version is negative",
                    match.start("major"),
                    end=match.end("major"),
                )

            if (minor := int(match.group("minor"))) < 0:
                raise ParseError(
                    "minor version is negative",
                    match.start("minor"),
                    end=match.end("minor"),
                )

            if (patch := match.group("patch")) is not None:
                if (patch := int(match.group("patch"))) < 0:
                    raise ParseError(
                        "patch version is negative",
                        match.start("patch"),
                        end=match.end("patch"),
                    )
            else:
                patch = 0

            build: Build | None = None
            if (build_type := match.group("build_type")) is not None:
                if (build_number := int(match.group("build_number"))) < 0:
                    raise ParseError(
                        "build number is negative",
                        match.start("build_number"),
                        end=match.end("builder_number"),
                    )

                build = Build("pre" if build_type[0] == "p" else "rc", build_number)

            return Milestone(major, minor, patch, build, type)

        if (match := _SNAPSHOT_PATTERN.match(text)) is not None:
            return Snapshot(
                2000 + int(match.group("year")),
                int(match.group("week")),
                match.group("build"),
            )

        return None


@total_ordering
class Build(Struct, frozen=True, omit_defaults=True, array_like=True):
    """Represents a build identifier."""

    type: Literal["pre", "rc"]
    """Type of the build."""
    number: Annotated[int, Meta(ge=1)] = 1
    """Number of the build."""

    def __str__(self: Self) -> str:
        return f"{self.type}{self.number}"

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield Segment(self.__str__(), console.get_style("version.build"))

    def __lt__(self: Self, rhs: Any) -> bool:
        if not isinstance(rhs, Build):
            return NotImplemented

        if self.type != rhs.type:
            return NotImplemented

        return self.number < rhs.number


@total_ordering
class Milestone(Version):
    """Represents a milestone version."""

    major: Annotated[int, Meta(ge=0)]
    """Major version number."""
    minor: Annotated[int, Meta(ge=0)]
    """Minor version number."""
    patch: Annotated[int, Meta(ge=0)] = 0
    """Patch version number (defaults to 0)."""
    build: Build | None = None
    """Build identifier (optional)."""
    type: Literal["alpha", "beta", "release"] = "release"
    """Milestone type (defaults to "release")."""

    def __str__(self: Self) -> str:
        if (type := self.type) == "release":
            type = ""
        else:
            type += " "

        if (patch := self.patch) == 0:
            patch = ""
        else:
            patch = f".{patch}"

        if (build := self.build) is None:
            build = ""
        else:
            build = f"-{build}"

        return f"{type}{self.major}.{self.minor}{patch}{build}"

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        if (type := self.type) != "release":
            yield Segment(f"{type} ", console.get_style("version.major"))

        yield Segment(f"{self.major}", console.get_style("version.major"))
        yield Segment(f".{self.minor}", console.get_style("version.minor"))

        if (patch := self.patch) != 0:
            yield Segment(f".{patch}", console.get_style("version.patch"))

        if (build := self.build) is not None:
            yield Segment("-", console.get_style("version.build"))
            yield build

    def __lt__(self: Self, rhs: Any) -> bool:
        if not isinstance(rhs, Milestone):
            return NotImplemented

        return (
            self.type < rhs.type
            or self.major < rhs.major
            or self.minor < rhs.minor
            or self.patch < rhs.patch
            or (
                self.build is not None
                and rhs.build is not None
                and self.build < rhs.build
            )
        )


@total_ordering
class Snapshot(Version):
    """Represents a snapshot version."""

    year: Annotated[int, Meta(ge=2000, le=2099)]
    week: Annotated[int, Meta(ge=1, le=52)]
    build: Annotated[str, _AZ_PATTERN] = "a"

    def isocalendar(self: Self, day: int = 7) -> tuple[int, int, int]:
        """Converts to an ISO calendar date.

        Args:
            day (int, optional): Day of the week. Defaults to `7` (sunday).

        Raises:
            ValueError: `day` is out of range 1..7
        """

        return (self.year, self.week, day)

    @classmethod
    def fromisocalendar(cls, year: int, week: int, build: str = "a") -> "Snapshot":
        """Converts from an ISO calendar date.

        Args:
            year (int): Year.
            week (int): Week number.
            build (str, optional): Build identifier. Defaults to "a".

        Raises:
            ValueError: `year` is out of range 2000..2099
            ValueError: `week` is out of range 1..52
            ValueError: `build` is out of range a..z
        """

        if not 2000 <= year <= 2099:
            raise ValueError(f"year {year} is out of range 2000..2099")
        if not 1 <= week <= 52:
            raise ValueError(f"week {week} is out of range 1..52")
        if _AZ_PATTERN.match(build) is None:
            raise ValueError(f"build {build!r} is out of range a..z")

        return Snapshot(year, week, build)

    def __str__(self: Self) -> str:
        return f"{self.year - 2000:02d}w{self.week:02d}{self.build}"

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        yield Segment(f"{self.year - 2000:02d}", console.get_style("version.major"))
        yield Segment(f"w{self.week:02d}", console.get_style("version.minor"))
        yield Segment(f"{self.build}", console.get_style("version.build"))

    def __lt__(self: Self, rhs: Any) -> bool:
        if not isinstance(rhs, Snapshot):
            return NotImplemented

        return self.year < rhs.year or self.week < rhs.week or self.build < rhs.build


type AnyVersion = Milestone | Snapshot
"""Union of the possible `Version` identifier types."""
