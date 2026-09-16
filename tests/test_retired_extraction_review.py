"""The retired extraction workspace cannot interrupt the current flow."""

from pathlib import Path

import pytest
from starlette.testclient import TestClient


@pytest.mark.parametrize("htmx", [False, True])
def test_old_review_bookmark_opens_current_flow(monkeypatch: pytest.MonkeyPatch, htmx: bool) -> None:
    import app.main as main
    from customs_assistant.batch.models import BatchJob

    job = BatchJob(job_id="retired-review")
    before = job.model_dump_json()
    monkeypatch.setattr(main, "_authorized_batch_job", lambda job_id, session: job if job_id == job.job_id else None)
    with TestClient(main.app) as client:
        response = client.get(
            f"/batch/packet-review/{job.job_id}/surface",
            follow_redirects=False,
            headers={"HX-Request": "true"} if htmx else {},
        )
        missing = client.get("/batch/packet-review/not-owned/surface", follow_redirects=False)
    assert response.status_code == (200 if htmx else 303)
    assert response.headers["location"] == f"/batch/flow/{job.job_id}/diffs"
    if htmx:
        assert response.headers["HX-Redirect"] == response.headers["location"]
    assert missing.status_code == 404
    assert job.model_dump_json() == before


@pytest.mark.parametrize("action", ["commands", "confirm-facts", "decision-action"])
def test_retired_form_handlers_are_removed(action: str) -> None:
    import app.main as main

    assert not any(route.path == f"/batch/packet-review/{{job_id}}/{action}" for route in main.app.routes)


def test_no_screen_renderer_or_navigation_remains() -> None:
    root = Path(__file__).resolve().parents[1]
    assert "def render_packet_review_surface" not in (root / "app/components/batch_review_surface.py").read_text(
        encoding="utf-8"
    )
    for path in [*(root / "app/pages").rglob("*.py"), *(root / "src").rglob("*.py")]:
        source = path.read_text(encoding="utf-8")
        assert "/surface" not in "\n".join(line for line in source.splitlines() if "/batch/packet-review/" in line), (
            path
        )


def test_current_source_review_links_to_editable_declaration() -> None:
    from types import SimpleNamespace

    from fasthtml.core import to_xml

    from app.pages.batch_flow.source_review import render_draft_source_review
    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.models import BatchJob

    job = BatchJob(job_id="current", document_bundle=DocumentBundle(bundle_id="current"))
    html = to_xml(render_draft_source_review(job.job_id, SimpleNamespace(fields=[]), job))
    assert 'href="/batch/flow/current/declaration"' in html
    assert "/batch/packet-review/" not in html


def test_old_summary_approval_continues_through_current_gate() -> None:
    from fasthtml.core import to_xml

    from app.pages.batch.fasthtml_routes import _packet_review_continue_action
    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.models import BatchJob

    job = BatchJob(job_id="current", document_bundle=DocumentBundle(bundle_id="current"))
    html = to_xml(_packet_review_continue_action(job))
    assert 'href="/batch/flow/current/diffs"' in html
    assert "hx-post" not in html
    assert job.packet_snapshot_ledger is None
