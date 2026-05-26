"""Named route groups for incremental FastHTML route registration refactors."""

from __future__ import annotations

from enum import StrEnum


class RouteGroup(StrEnum):
    """Top-level route groups registered by the FastHTML app."""

    CORE = "core"
    CHAT = "chat"
    BATCH = "batch"
    OPERATIONS = "operations"
    ADMIN = "admin"
    EXPORT = "export"


def registered_route_groups() -> tuple[RouteGroup, ...]:
    """Return the route groups currently owned by ``app.main``.

    Returns:
        Stable route group identifiers used by smoke tests and future
        route-module extraction PRs.
    """

    return (
        RouteGroup.CORE,
        RouteGroup.CHAT,
        RouteGroup.BATCH,
        RouteGroup.OPERATIONS,
        RouteGroup.ADMIN,
        RouteGroup.EXPORT,
    )
