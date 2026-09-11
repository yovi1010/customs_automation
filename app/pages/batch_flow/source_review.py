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


def render_draft_source_review(
    job_id: str,
    matrix: PacketComparisonMatrix,
    job: BatchJob | None = None,
    reviewed_values: dict[str, str] | None = None,
) -> object:
    """Render inspectable sources and corrections without granting approval."""
    revision = job.packet_review_command_log.revision if job and job.packet_review_command_log else 0
    fields = []
    for field in matrix.fields:
        label = field.label_bg if get_lang() == "bg" else field.label_en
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
                Summary(label, " · ", value or "—", " · ", t(f"flow.evidence_{field.comparison_basis}")),
                P(t(f"flow.repair_{field.action}"), cls="flow-hint") if field.action != "none" else None,
                P(t(_missing_note_key(field)), cls="flow-hint") if field.action == "enter_value" else None,
                Div(
                    *(
                        _source_card(
                            source,
                            preview_url=f"/batch/flow/{job_id}/draft/evidence?field_key={quote(field.field_key)}&source_index={index}",
                        )
                        for index, source in enumerate(field.sources)
                    ),
                    cls="flow-compare",
                ),
                Form(
                    Input(type="hidden", name="field_key", value=field.field_key),
                    Input(type="hidden", name="expected_revision", value=revision),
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
            href=f"/batch/packet-review/{job_id}/surface",
            cls="flow-btn flow-btn-secondary",
        ) if job and job.document_bundle else None,
        id="flow-source-review",
        cls="flow-card flow-pad",
        open=False,
    )
