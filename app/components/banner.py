"""Demo-mode UI components: beta banner and build footer."""

import os
import subprocess
from typing import Optional

from fasthtml.common import Div, P, Span, Strong

_CUSTOMS_ENV = os.getenv("CUSTOMS_ENV", "dev").lower()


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


def demo_banner() -> Optional[Div]:
    """Persistent header banner when CUSTOMS_ENV=demo.

    Returns a warning banner div, or None if not in demo mode.
    """
    if _CUSTOMS_ENV not in ("demo", "beta"):
        return None

    return Div(
        Strong("Beta"),
        " — outputs require human review before customs declaration.",
        cls="vibe-demo-banner",
        style="background:#FEF3C7;color:#92400E;text-align:center;padding:8px 16px;font-size:14px;font-weight:500;",
    )


def build_footer() -> Optional[Div]:
    """Small build-info footer when CUSTOMS_ENV=demo.

    Shows 'Demo build · {git_sha} · {taric_version}' or None in dev/prod.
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