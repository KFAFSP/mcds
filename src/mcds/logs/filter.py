"""Compiles filter predicates for `LogEntry`s from common constraint specifications."""

import ast
from functools import reduce
import re
from typing import Callable

from .model import LogEntry, LogLevelFilter
from mcds.utils import Instant


def contradiction(entry: LogEntry) -> bool:
    return False


def tautology(entry: LogEntry) -> bool:
    return True


def make_filter(
    level: LogLevelFilter = LogLevelFilter("ALL"),
    *,
    after: Instant | None = None,
    before: Instant | None = None,
    matches: re.Pattern | None = None,
    systems: re.Pattern | None = None,
    name: str = "<mcds.logs.filter>",
) -> Callable[[LogEntry], bool]:
    """Compiles a conjunctive filter for `LogEntry`s.

    Args:
        level (LogLevelFilter, optional): Minimum severity level.
            Defaults to `ALL`.
        after (datetime | None, optional): Oldest timestamp (inclusive).
            Defaults to `None`.
        before (datetime | None, optional): Newest timestamp (inclusive).
            Defaults to `None`.
        matches (re.Pattern | None, optional): Required message pattern.
            Defaults to `None`.
        systems (re.Pattern | None, optional): Required system(s) pattern.
            Defaults to `None`.
        name (str, optional): Name for the dynamically compiled module (for profiling).
            Defaults to `<mcds.logs.filter>`.

    Returns:
        Callable[[LogEntry], bool]: Filter predicate.
    """

    if level.is_none or (before is not None and after is not None and after > before):
        return contradiction

    if (
        level.is_all
        and after is None
        and before is None
        and matches is None
        and systems is None
    ):
        return tautology

    entry = ast.Name("entry", ast.Load())
    globals = {"__builtins__": {}, "any": any, "map": map}
    body: list[ast.stmt] = []

    def make_constant(value):
        name = f"CONST_{len(globals)}"
        globals[name] = value
        return ast.Name(name, ast.Load())

    terms: list[ast.expr] = [
        ast.Compare(
            ast.Attribute(entry, "level", ast.Load()),
            [ast.LtE()],
            [make_constant(level.value)],
        )
    ]

    if after is not None:
        terms.append(
            ast.Compare(
                ast.Attribute(entry, "timestamp", ast.Load()),
                [ast.GtE()],
                [make_constant(after)],
            )
        )

    if before is not None:
        terms.append(
            ast.Compare(
                ast.Attribute(entry, "timestamp", ast.Load()),
                [ast.LtE()],
                [make_constant(before)],
            )
        )

    if matches is not None:
        search = ast.Attribute(make_constant(matches), "search", ast.Load())
        terms.append(
            ast.Compare(
                ast.Call(search, [ast.Attribute(entry, "message", ast.Load())]),
                [ast.IsNot()],
                [ast.Constant(None)],
            )
        )

    conjunction: ast.expr = reduce(
        lambda lhs, rhs: ast.BoolOp(ast.And(), [lhs, rhs]), terms[1:], terms[0]
    )

    if systems is not None:
        body.append(
            ast.If(
                ast.UnaryOp(ast.Not(), conjunction), [ast.Return(ast.Constant(False))]
            )
        )
        search = ast.Attribute(make_constant(systems), "search", ast.Load())
        system_is_not_none = ast.Compare(
            ast.Call(search, [ast.Name("system", ast.Load())]),
            [ast.IsNot()],
            [ast.Constant(None)],
        )
        body.append(
            ast.For(
                ast.Name("system", ast.Store()),
                ast.Attribute(entry, "systems", ast.Load()),
                [ast.If(system_is_not_none, [ast.Return(ast.Constant(True))])],
            )
        )
        body.append(ast.Return(ast.Constant(False)))
    else:
        body.append(ast.Return(conjunction))

    module = ast.fix_missing_locations(
        ast.Module(
            body=[
                ast.FunctionDef(
                    name="predicate",
                    args=ast.arguments(args=[ast.arg("entry")]),
                    body=body,
                )
            ]
        )
    )
    code = compile(module, filename=name, mode="exec")

    namespace = {}
    exec(code, globals, namespace)

    return namespace["predicate"]
