"""Optional source comparison and actionable extraction repairs on the draft."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING
from urllib.parse import quote

from fasthtml.common import A, Button, Details, Div, Form, Input, P, Summary

from app.i18n import get_lang, t
from app.pages.batch_flow.diffs import _missing_note_key, _source_card

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.packet_comparison import PacketComparisonMatrix
    from customs_assistant.batch.models import BatchJob


def source_revision(job: BatchJob) -> str:
    """Return the packet snapshot and reviewer revision shown by a citation."""
    ledger = getattr(job, "packet_snapshot_ledger", None)
    snapshot = getattr(ledger, "current_snapshot", None)
    snapshot_revision = getattr(snapshot, "revision", 0)
    command_log = getattr(job, "packet_review_command_log", None)
    command_revision = getattr(command_log, "revision", 0)
    return f"s{snapshot_revision}-r{command_revision}"


def stable_source_id(job_id: str, revision: str, field_key: str, source: object) -> str:
    """Build a stable, revision-bound ID from the source anchor, never its list position."""
    parts = (
        job_id,
        revision,
        field_key,
        str(getattr(source, "source_file_id", "") or ""),
        str(getattr(source, "source_document_id", "") or ""),
        str(getattr(source, "source_document", "") or ""),
        str(getattr(source, "page_id", "") or ""),
        str(getattr(source, "page_number", "") or ""),
        ",".join(map(str, getattr(source, "page_range", ()) or ())),
        str(getattr(source, "table_id", "") or ""),
        str(getattr(source, "row_number", "") or ""),
        ",".join(getattr(source, "cell_ids", ()) or ()),
        str(getattr(source, "source_region", "") or ""),
        str(getattr(source, "excerpt", "") or ""),
    )
    return "src-" + hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:24]


def source_action(job_id: str, revision: str, field_key: str, source: object, *, compact: bool = False) -> object:
    """Render an accessible source link addressed by stable source identity."""
    return A(
        t("batch.source_details") if compact else t("flow.source_open"),
        href=(f"/batch/flow/{quote(job_id)}/draft/evidence?citation_id="
              f"{stable_source_id(job_id, revision, field_key, source)}&revision={quote(revision)}"),
        hx_get=(f"/batch/flow/{quote(job_id)}/draft/evidence?citation_id="
                f"{stable_source_id(job_id, revision, field_key, source)}&revision={quote(revision)}"),
        hx_target="#flow-modal",
        cls="flow-btn flow-btn-secondary flow-source-action",
        aria_label=t("flow.source_open"),
    )


def render_draft_source_review(
    job_id: str,
    matrix: PacketComparisonMatrix,
    job: BatchJob | None = None,
    reviewed_values: dict[str, str] | None = None,
) -> object:
    """Render inspectable sources and corrections without granting approval."""
    revision = source_revision(job) if job else "s0-r0"
    command_revision = (
        job.packet_review_command_log.revision
        if job and job.packet_review_command_log
        else 0
    )
    fields = []
    for field in matrix.fields:
        label = field.label_bg if get_lang() == "bg" else field.label_en
        corrected = bool((reviewed_values or {}).get(field.field_key))
        value = (
            (reviewed_values or {}).get(field.field_key)
            or field.selected_value
            or field.agreed_value
            or next((s.value_text for s in field.sources if s.suggested), "")
        )
        if not value and len(field.sources) == 1:
            value = field.sources[0].value_text
        fields.append(
            Details(
                Summary(
                    label,
                    " · ",
                    value or "—",
                    " · ",
                    t("flow.source_reviewer_corrected") if corrected else None,
                    " · " if corrected else None,
                    t(f"flow.evidence_{field.comparison_basis}"),
                ),
                P(t(f"flow.repair_{field.action}"), cls="flow-hint") if field.action != "none" else None,
                P(t(_missing_note_key(field)), cls="flow-hint") if field.action == "enter_value" else None,
                Div(
                    *(
                        Div(
                            source_action(job_id, revision, field.field_key, source),
                            _source_card(source),
                            cls="flow-source-citation",
                        )
                        for source in field.sources
                    ),
                    cls="flow-compare",
                ),
                Form(
                    Input(type="hidden", name="field_key", value=field.field_key),
                    Input(type="hidden", name="expected_revision", value=command_revision),
                    Input(name="value", value=value, aria_label=label, cls="flow-text", required=True),
                    Button(t("flow.source_save"), type="submit", cls="flow-btn flow-btn-secondary"),
                    hx_post=f"/batch/flow/{job_id}/draft/review-field",
                    hx_target="#flow-draft-body",
                    hx_swap="outerHTML",
                ),
                Details(
                    Summary(t("flow.rejected_evidence")), *(_source_card(source) for source in field.rejected_sources)
                )
                if field.rejected_sources
                else None,
                cls="flow-card flow-pad",
                open=False,
                id="source-field-" + hashlib.sha256(field.field_key.encode()).hexdigest()[:12],
            )
        )
    return Details(
        Summary(t("flow.source_compare")),
        P(t("flow.source_compare_hint"), cls="flow-hint"),
        *fields,
        A(
            t("flow.repair_edit_rows"),
            href=f"/batch/flow/{job_id}/declaration",
            cls="flow-btn flow-btn-secondary",
        ) if job and job.document_bundle else None,
        id="flow-source-review",
        cls="flow-card flow-pad",
        open=False,
    )
