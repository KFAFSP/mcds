"""Utilities for implementing CLI entry points.

In this project, different sub-tools are defined within their own modules, and each
module should be executable on its own. The `run` helper is used to ensure that
diagnostics are handled appropriately.

The `wraps_entry_point` decorator can be used to create entry points for Typer that
derive parameters from others, in a form of dynamic partial binding.
"""

from collections.abc import Callable
from inspect import Parameter, signature
from typing import Annotated, Never, Protocol

from typer import Option, Typer

from .diagnostic import (
    DIAGNOSTIC_LEVEL,
    DIAGNOSTIC_LEVEL_QUIET,
    ERROR_COUNT,
    STDERR,
    Severity,
)


class EntryPointWrapper(Protocol):
    """Protocol for an entry point wrapper."""

    @staticmethod
    def __call__(*arguments, **options): ...


def wraps_entry_point(
    entry_point: Callable, *derived_params: str
) -> Callable[[EntryPointWrapper], EntryPointWrapper]:
    """Wraps a Typer entry point such that derived parameters can be provided.

    Args:
        entry_point (Callable): Entry point to wrap.
        *derived_params (str): Names of the keyword parameters to the `entry_point`
            that are derived by the wrapper and thus don't need to be parsed.

    Raises:
        TypeError: Invalid parameters found in the wrapper function.
    """

    def decorator(wrapper: EntryPointWrapper) -> EntryPointWrapper:
        wrapper_sig = signature(wrapper)
        wrapped_sig = signature(entry_point)

        parameters = []

        # Collect all POSITIONAL_OR_KEYWORD parameters of the wrapper.
        wrapper_param: Parameter | None = None
        wrapper_params = iter(wrapper_sig.parameters.values())
        for wrapper_param in wrapper_params:
            match wrapper_param.kind:
                case Parameter.POSITIONAL_ONLY:
                    # Typer seems to pass everything by name, so this won't work.
                    raise TypeError(
                        f"positional-only parameter {wrapper_param.name!r} is not typer-compatible"
                    )
                case Parameter.VAR_POSITIONAL:
                    # These don't do any harm, but they're also not useful.
                    continue
                case Parameter.VAR_KEYWORD:
                    # This means we're at the end.
                    wrapper_param = None
                    break
                case Parameter.KEYWORD_ONLY:
                    # These will be added later.
                    break

            if wrapper_param.name in wrapped_sig.parameters:
                # We don't allow reusing the same parameter name.
                raise TypeError(f"parameter {wrapper_param.name!r} can't be reassigned")

            parameters.append(wrapper_param)

        # Append all wrapped parameters.
        parameters.extend(
            param
            for param in wrapped_sig.parameters.values()
            if param.name not in derived_params
        )

        # Append the remaining KEYWORD_ONLY parameters of the wrapper.
        if wrapper_param is not None:
            parameters.append(wrapper_param)
            parameters.extend(
                param
                for param in wrapper_params
                if param.kind == Parameter.KEYWORD_ONLY
            )

        setattr(wrapper, "__signature__", wrapped_sig.replace(parameters=parameters))
        return wrapper

    return decorator


def run(app: Typer) -> Never:
    """Runs the app."""

    @app.callback()
    def callback(
        no_warnings: Annotated[
            bool,
            Option(
                "--no-warnings",
                "-w",
                help="Suppresses warnings and remarks in the console output.",
            ),
        ] = False,
        quiet: Annotated[
            bool,
            Option(
                "--quiet",
                "-q",
                help="Suppresses all optional console output.",
            ),
        ] = False,
        verbose: Annotated[
            bool, Option("--verbose", "-v", help="Enables additional console output.")
        ] = False,
    ):
        # Some combinations are meaningless, but result in no warnings anyways!
        if quiet:
            DIAGNOSTIC_LEVEL.set(DIAGNOSTIC_LEVEL_QUIET)
            STDERR.quiet = True
        elif no_warnings:
            DIAGNOSTIC_LEVEL.set(Severity.ERROR)
        elif verbose:
            DIAGNOSTIC_LEVEL.set(Severity.REMARK)

    try:
        app()
    except SystemExit as e:
        if e.code != 0:
            exit(e.code)

    # Check for non-zero ERROR_COUNT to indicate a run failure regardless.
    num_errors = ERROR_COUNT.get()
    exit(0 if num_errors == 0 else 1)
