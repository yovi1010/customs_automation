"""
Admin feedback review page.

Protected by a simple password gate (CUSTOMS_ADMIN_PASSWORD env var).
Shows aggregated feedback stats and individual entries.
"""

import os
from starlette.responses import RedirectResponse

from fasthtml.common import *

from app.db.feedback import get_feedback, get_feedback_stats

ADMIN_PASSWORD = os.getenv("CUSTOMS_ADMIN_PASSWORD", "")


def _check_auth(session) -> bool:
    """Return True if the session has admin auth."""
    return bool(session.get("admin_auth"))


def render_feedback_login():
    """Render the password gate form."""
    return Div(
        H2("Admin — Feedback Review", cls="h4 fw-bold text-slate-900 mb-4"),
        P("Enter the admin password to view feedback data.", cls="text-slate-600 mb-3"),
        Form(
            Input(
                type="password",
                name="password",
                placeholder="Admin password",
                cls="form-control mb-3",
            ),
            Button("Sign in", type="submit", cls="btn btn-primary"),
            hx_post="/admin/feedback/login",
            hx_target="#admin-content",
        ),
        id="admin-content",
        cls="container mt-4",
        style="max-width: 480px;",
    )


def render_feedback_dashboard():
    """Render the aggregated feedback dashboard + recent entries."""
    stats = get_feedback_stats()
    recent = get_feedback(limit=200)

    total_up = sum(s["count"] for s in stats if s["sentiment"] == "up")
    total_down = sum(s["count"] for s in stats if s["sentiment"] == "down")

    stat_rows = []
    for s in stats:
        icon = "👍" if s["sentiment"] == "up" else "👎"
        stat_rows.append(
            Tr(
                Td(f"{icon} {s['sentiment']}", cls="text-sm"),
                Td(s["decision_type"], cls="text-sm font-monospace"),
                Td(str(s["count"]), cls="text-sm text-end"),
            )
        )

    recent_rows = []
    for r in recent:
        icon = "👍" if r["sentiment"] == "up" else "👎"
        recent_rows.append(
            Tr(
                Td(str(r["id"]), cls="text-sm text-muted"),
                Td(r["session_id"][:8] + "…" if len(r.get("session_id", "")) > 8 else r.get("session_id", ""), cls="text-sm font-monospace"),
                Td(r["decision_id"][:12] + "…" if len(r.get("decision_id", "")) > 12 else r.get("decision_id", ""), cls="text-sm font-monospace"),
                Td(r["decision_type"], cls="text-sm"),
                Td(f"{icon} {r['sentiment']}", cls="text-sm"),
                Td(r.get("comment", "")[:60] or "—", cls="text-sm text-muted"),
                Td(r["created_at"][:19] if r.get("created_at") else "", cls="text-sm text-muted"),
            )
        )

    return Div(
        Div(
            H2("Feedback Dashboard", cls="h4 fw-bold text-slate-900 mb-2"),
            Div(
                Span(f"👍 {total_up} up", cls="badge bg-success me-2 fs-6"),
                Span(f"👎 {total_down} down", cls="badge bg-danger fs-6"),
                cls="mb-4",
            ),
            H5("By Type & Sentiment", cls="fw-semibold text-slate-800 mb-2"),
            Table(
                Thead(
                    Tr(Th("Sentiment"), Th("Type"), Th("Count", cls="text-end"))
                ),
                Tbody(*stat_rows) if stat_rows else Tbody(Tr(Td("No feedback yet", colspan=3, cls="text-center text-muted"))),
                cls="table table-sm table-hover mb-4",
            ),
            H5("Recent Entries", cls="fw-semibold text-slate-800 mb-2"),
            Div(
                Table(
                    Thead(
                        Tr(
                            Th("ID"),
                            Th("Session"),
                            Th("Decision"),
                            Th("Type"),
                            Th("Sentiment"),
                            Th("Comment"),
                            Th("Created"),
                        )
                    ),
                    Tbody(*recent_rows) if recent_rows else Tbody(Tr(Td("No feedback yet", colspan=7, cls="text-center text-muted"))),
                    cls="table table-sm table-hover",
                ),
                style="max-height: 400px; overflow-y: auto;",
            ),
            cls="container mt-4",
            style="max-width: 960px;",
        ),
        id="admin-content",
    )