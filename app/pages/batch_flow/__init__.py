"""Agentic 4-screen batch flow: Upload → Scan → Diffs → Draft (+ BG415A)."""

from app.pages.batch_flow.routes import (
    register_batch_flow_routes,
    render_flow_entry_page,
)

__all__ = ["register_batch_flow_routes", "render_flow_entry_page"]
