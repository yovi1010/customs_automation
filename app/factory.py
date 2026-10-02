"""FastHTML application factory."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fasthtml.common import Beforeware, fast_app

if TYPE_CHECKING:
    from collections.abc import Callable


def create_app(
    *,
    hdrs: tuple[object, ...],
    before_hook: Callable[[object], object],
    secret_key: str,
    static_path: str = "app",
    live: bool = False,
) -> tuple[object, object]:
    """Create the FastHTML application and route decorator.

    Args:
        hdrs: Header tags attached to the app.
        before_hook: FastHTML beforeware hook.
        secret_key: Session secret key.
        static_path: Static asset path.
        live: Whether FastHTML live reload/websocket support is enabled.

    Returns:
        Tuple of app and route decorator.
    """

    from fasthtml.common import Script
    from starlette.middleware import Middleware
    from starlette.routing import Route

    from app.journey import JourneyCookieGuardMiddleware, JourneyMiddleware, capture_interactions, capture_labels
    from customs_assistant.core.config import get_config

    if get_config().journey_enabled:
        hdrs = (
            *hdrs,
            Script(src="/observability/labels?v=1", defer=True),
            Script(src="/assets/journey.js?v=1", defer=True),
        )
    app, rt = fast_app(
        hdrs=hdrs,
        live=live,
        static_path=static_path,
        # Health probes must not create or mutate a browser session.  FastHTML
        # evaluates these patterns with ``re.fullmatch``.
        before=Beforeware(before_hook, skip=[r"/health/.*"]),
        secret_key=secret_key,
    )
    # Append inside SessionMiddleware so capture uses the authenticated session.
    app.user_middleware.append(Middleware(JourneyMiddleware, router=app))
    app.user_middleware.insert(0, Middleware(JourneyCookieGuardMiddleware))
    app.add_route(Route("/observability/interaction", capture_interactions, methods=["POST"]))
    app.add_route(Route("/observability/labels", capture_labels, methods=["GET"]))
    return app, rt
