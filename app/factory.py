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

    return fast_app(
        hdrs=hdrs,
        live=live,
        static_path=static_path,
        before=Beforeware(before_hook),
        secret_key=secret_key,
    )
