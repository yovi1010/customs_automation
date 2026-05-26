"""Route registration package for app-level FastHTML routes."""

from app.routes.registry import RouteGroup, registered_route_groups

__all__ = ["RouteGroup", "registered_route_groups"]
