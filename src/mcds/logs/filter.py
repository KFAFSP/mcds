"""Compiles filter predicates for `LogEntry`s from common constraint specifications."""

import ast
from functools import reduce
import re
from typing import Callable

from .model import LogEntry, LogLevelFilter
from mcds.utils import Instant


def _contradiction(entry: LogEntry) -> bool:
    return False


def _tautology(entry: LogEntry) -> bool:
    return True


def make_filter(
    level: LogLevelFilter = LogLevelFilter("ALL"),
    after: Instant | None = None,
    before: Instant | None = None,
    matches: re.Pattern | None = None,
    systems: re.Pattern | None = None,
) -> Callable[[LogEntry], bool]:
    """Compilres a conjunctive filter for `LogEntry`s.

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

    Returns:
        Callable[[LogEntry], bool]: Filter predicate.
    """

    if level.is_none or (before is not None and after is not None and after > before):
        return _contradiction

    entry = ast.Name("entry", ast.Load())
    terms: list[ast.expr] = []
    globals = {"__builtins__": {}, "any": any, "map": map}

    def make_constant(value):
        name = f"CONST_{len(globals)}"
        globals[name] = value
        return ast.Name(name, ast.Load())

    if not level.is_all:
        terms.append(
            ast.Compare(
                ast.Attribute(entry, "level", ast.Load()),
                [ast.LtE()],
                [make_constant(level.value)],
            )
        )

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
        finditer = ast.Attribute(make_constant(matches), "finditer", ast.Load())
        terms.append(
            ast.Call(
                ast.Name("any", ast.Load()),
                [ast.Call(finditer, [ast.Attribute(entry, "message", ast.Load())])],
            )
        )

    if systems is not None:
        finditer = ast.Attribute(make_constant(systems), "finditer", ast.Load())
        system_predicate = ast.Lambda(
            ast.arguments(args=[ast.arg("x")]),
            ast.Call(
                ast.Name("any", ast.Load()),
                [ast.Call(finditer, [ast.Name("x", ast.Load())])],
            ),
        )
        terms.append(
            ast.Call(
                ast.Name("any", ast.Load()),
                [
                    ast.Call(
                        ast.Name("map", ast.Load()),
                        [system_predicate, ast.Attribute(entry, "systems", ast.Load())],
                    )
                ],
            )
        )

    if len(terms) == 0:
        return _tautology

    expression = reduce(
        lambda lhs, rhs: ast.BoolOp(ast.And(), [lhs, rhs]), terms[1:], terms[0]
    )

    module = ast.fix_missing_locations(
        ast.Module(
            body=[
                ast.FunctionDef(
                    name="predicate",
                    args=ast.arguments(args=[ast.arg("entry")]),
                    body=[ast.Return(expression)],
                )
            ]
        )
    )
    code = compile(module, filename="<predicate>", mode="exec")

    namespace = {}
    exec(code, globals, namespace)

    return namespace["predicate"]
