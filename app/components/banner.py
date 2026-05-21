"""Shared user-facing banner and notice UI components."""

from __future__ import annotations

import os
import subprocess

from fasthtml.common import Div, I, P, Span, Strong

_CUSTOMS_ENV = os.getenv("CUSTOMS_ENV", "dev").lower()

RESPONSIBILITY_NOTICE_TITLE = "AI draft only"
RESPONSIBILITY_NOTICE_BODY = (
    "Customs Assistant outputs are advisory drafts for human review. "
    "The declarant or customs broker remains responsible for verifying "
    "classifications, origin determinations, valuations, duties, evidence, "
    "and filing decisions before any customs submission."
)


def _get_git_sha() -> str:
    """Return the short git SHA, or 'unknown' if unavailable."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        sha = result.stdout.strip() if result.returncode == 0 else ""
        return sha or "unknown"
    except Exception:
        return "unknown"


def demo_banner() -> object | None:
    """Persistent header banner when CUSTOMS_ENV=demo.

    Returns:
        A warning banner div, or ``None`` if not in demo mode.

    Raises:
        None.
    """
    if _CUSTOMS_ENV not in ("demo", "beta"):
        return None

    return Div(
        Strong("Beta"),
        " — outputs are advisory drafts and require human review before customs declaration.",
        cls="vibe-demo-banner",
        style="background:#FEF3C7;color:#92400E;text-align:center;padding:8px 16px;font-size:14px;font-weight:500;",
    )


def responsibility_notice() -> object:
    """Render the reusable compliance responsibility notice.

    Returns:
        A FastHTML ``Div`` explaining that AI outputs are drafts and that a
        human declarant or customs broker owns the final customs submission.

    Raises:
        None.
    """
    return Div(
        Div(
            I(
                cls="bi bi-shield-check",
                style=(
                    "color:#854D0E;font-size:1rem;margin-right:8px;"
                    "flex-shrink:0;margin-top:0;"
                ),
                aria_hidden="true",
            ),
            Div(
                Strong(
                    RESPONSIBILITY_NOTICE_TITLE,
                    style="display:block;color:#0F172A;font-size:0.875rem;margin-bottom:8px;",
                ),
                Span(
                    RESPONSIBILITY_NOTICE_BODY,
                    style="font-size:0.875rem;color:#334155;line-height:1.5;",
                ),
            ),
            cls="d-flex align-items-start",
            style="max-width:960px;margin:0 auto;",
        ),
        cls="vibe-responsibility-notice w-100",
        role="note",
        style=(
            "background-color:#FEF9C3;border:1px solid #FDE68A;"
            "border-radius:8px;padding:16px;margin:0 auto 24px auto;"
        ),
    )


def build_footer() -> object | None:
    """Small build-info footer when CUSTOMS_ENV=demo.

    Returns:
        A small build-info footer, or ``None`` in dev/prod.

    Raises:
        None.
    """
    if _CUSTOMS_ENV not in ("demo", "beta"):
        return None

    from customs_assistant.core.config import get_config

    sha = _get_git_sha()
    taric_version = get_config().taric_version

    return Div(
        P(
            f"Demo build \u00b7 {sha} \u00b7 TARIC {taric_version}",
            style="text-align:center;font-size:12px;color:#94A3B8;margin:8px 0;padding:8px;",
        ),
        cls="vibe-build-footer",
    )
