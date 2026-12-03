"""The actions layer: every document change a front end can request (W1.3).

The desktop calls the action functions directly with typed arguments. The web looks them up by
name through :data:`REGISTRY`. Nothing here imports Qt, so ``tests/actions`` runs headless.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any, TypeVar

from pdfeditor.actions.base import ActionResult, ActionSpec, NotSupported
from pdfeditor.core.session import DocumentSession
from pdfeditor.model import platform

F = TypeVar("F", bound=Callable[..., Any])

REGISTRY: dict[str, ActionSpec] = {}


def action(
    name: str, args: type, *, requires: tuple[str, ...] = (), long: bool = False
) -> Callable[[F], F]:
    """Register the function under ``name``; ``requires`` lists capability flags it needs."""

    def register(fn: F) -> F:
        if name in REGISTRY:
            raise ValueError(f"action {name!r} is already registered")
        REGISTRY[name] = ActionSpec(name=name, args=args, fn=fn, requires=requires, long=long)
        return fn

    return register


_PLATFORM_FLAGS = frozenset(f.name for f in dataclasses.fields(platform.PlatformCapabilities))


def requirement_holds(requirement: str, capabilities: object, platform_caps: object) -> bool:
    """Whether one capability an action needs is on: a platform flag (W2.2, the web turns off some,
    such as OCR and signing) when the name is one of those, else an engine flag."""
    if requirement in _PLATFORM_FLAGS:
        return bool(getattr(platform_caps, requirement))
    return bool(getattr(capabilities, requirement))


def run(session: DocumentSession, name: str, args: object) -> ActionResult[Any]:
    spec = REGISTRY.get(name)
    if spec is None:
        raise KeyError(f"unknown action {name!r}")
    if not isinstance(args, spec.args):
        raise TypeError(f"{name} takes {spec.args.__name__}, not {type(args).__name__}")
    missing = [
        r
        for r in spec.requires
        if not requirement_holds(r, session.engine.capabilities, platform.current())
    ]
    if missing:
        raise NotSupported(f"{name} needs {', '.join(missing)}")
    return spec.fn(session, args)


def available_for(capabilities: object, platform_caps: object) -> list[str]:
    """Sorted names of the actions whose requirements hold for these capabilities (D8). The MCP
    list has no session, so it passes the default engine's flags and the platform's."""
    return sorted(
        name
        for name, spec in REGISTRY.items()
        if all(requirement_holds(r, capabilities, platform_caps) for r in spec.requires)
    )


def available(session: DocumentSession) -> list[str]:
    """Sorted names of the actions whose requirements hold for this session."""
    return available_for(session.engine.capabilities, platform.current())


# Registration happens on import. The group modules import ``action`` from this package, so
# they must come after it is defined.
from pdfeditor.actions import (  # noqa: E402,F401
    attachments,
    comment_tools,
    comments,
    content,
    document,
    marks,
    outline,
    pages,
    redaction,
    security,
)
