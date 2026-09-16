"""Agentic 4-screen batch flow: Upload → Scan → Diffs → Draft (+ BG415A)."""

__all__ = ["register_batch_flow_routes", "render_flow_entry_page"]


def register_batch_flow_routes(*args, **kwargs):
    from app.pages.batch_flow.routes import register_batch_flow_routes as _impl

    return _impl(*args, **kwargs)


def render_flow_entry_page(*args, **kwargs):
    from app.pages.batch_flow.routes import render_flow_entry_page as _impl

    return _impl(*args, **kwargs)
