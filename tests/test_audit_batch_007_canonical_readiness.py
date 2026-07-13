"""AUDIT-BATCH-007 regressions for canonical declaration readiness."""

from __future__ import annotations

from types import SimpleNamespace

from fasthtml.core import to_xml

from app.main import _bg415a_domain_readiness_panel
from customs_assistant.batch.domain_readiness import (
    DeclarationDownloadMode,
    DomainReadinessState,
    ReadinessDimension,
    ReadinessIssue,
    ReadinessSeverity,
    ReadinessStatus,
    adapt_bg415a,
    adapt_document_bundle,
    adapt_duty,
    build_readiness_aggregate,
    replace_readiness_states,
)

HASH = "7" * 64


def _state(
    dimension: ReadinessDimension,
    status: ReadinessStatus,
    *issues: ReadinessIssue,
) -> DomainReadinessState:
    return DomainReadinessState(
        dimension=dimension,
        status=status,
        check_version="audit-batch-007.v1",
        input_snapshot_id="set8-reviewed",
        input_snapshot_sha256=HASH,
        issues=issues,
    )


def _set8_style_readiness():
    states = [_state(dimension, ReadinessStatus.READY) for dimension in ReadinessDimension]
    replacements = {
        ReadinessDimension.CLASSIFICATION: _state(
            ReadinessDimension.CLASSIFICATION,
            ReadinessStatus.NOT_CHECKED,
            ReadinessIssue(
                issue_id="set8.classification.not_checked",
                dimension=ReadinessDimension.CLASSIFICATION,
                severity=ReadinessSeverity.REVIEW,
                reason="Classification has not been approved for the declaration line.",
                reviewer_action="Review the TARIC candidate and legal basis.",
            ),
        ),
        ReadinessDimension.ORIGIN: _state(
            ReadinessDimension.ORIGIN,
            ReadinessStatus.BLOCKED,
            ReadinessIssue(
                issue_id="set8.origin.blocked",
                dimension=ReadinessDimension.ORIGIN,
                severity=ReadinessSeverity.BLOCKING,
                reason="Origin proof is not linked to the declared goods.",
                reviewer_action="Link and validate the origin certificate.",
            ),
        ),
        ReadinessDimension.VALUATION: _state(
            ReadinessDimension.VALUATION,
            ReadinessStatus.NEEDS_REVIEW,
            ReadinessIssue(
                issue_id="set8.valuation.review",
                dimension=ReadinessDimension.VALUATION,
                severity=ReadinessSeverity.REVIEW,
                reason="Freight allocation requires review.",
            ),
        ),
        ReadinessDimension.DUTY: _state(ReadinessDimension.DUTY, ReadinessStatus.NOT_CHECKED),
        ReadinessDimension.TARIC_NTM: _state(ReadinessDimension.TARIC_NTM, ReadinessStatus.NOT_CHECKED),
        ReadinessDimension.BG415A_MAPPING: _state(
            ReadinessDimension.BG415A_MAPPING,
            ReadinessStatus.NEEDS_REVIEW,
        ),
        ReadinessDimension.XSD: _state(ReadinessDimension.XSD, ReadinessStatus.READY),
        ReadinessDimension.EXTERNAL_BUSINESS_RULES: _state(
            ReadinessDimension.EXTERNAL_BUSINESS_RULES,
            ReadinessStatus.NOT_CHECKED,
        ),
    }
    return build_readiness_aggregate(
        packet_id="set8",
        snapshot_id="set8-reviewed",
        snapshot_sha256=HASH,
        states=[replacements.get(state.dimension, state) for state in states],
    )


def test_review_draft_acknowledgement_preserves_incomplete_domain_states() -> None:
    """Acknowledgement permits a review draft but never turns checks into ready."""

    readiness = _set8_style_readiness()

    unacknowledged = readiness.download_readiness(DeclarationDownloadMode.REVIEW_DRAFT)
    acknowledged = readiness.download_readiness(
        DeclarationDownloadMode.REVIEW_DRAFT,
        acknowledged=True,
    )

    assert unacknowledged.can_download is False
    assert unacknowledged.requires_acknowledgement is True
    assert acknowledged.can_download is True
    assert ReadinessDimension.CLASSIFICATION in acknowledged.incomplete_dimensions
    assert ReadinessDimension.ORIGIN in acknowledged.incomplete_dimensions
    assert ReadinessDimension.DUTY in acknowledged.incomplete_dimensions
    assert ReadinessDimension.TARIC_NTM in acknowledged.incomplete_dimensions
    assert readiness.state_for(ReadinessDimension.CLASSIFICATION).status is ReadinessStatus.NOT_CHECKED
    assert readiness.state_for(ReadinessDimension.ORIGIN).status is ReadinessStatus.BLOCKED


def test_declaration_ready_mode_requires_every_domain_to_be_ready() -> None:
    """A review-draft acknowledgement cannot satisfy the declaration-ready gate."""

    decision = _set8_style_readiness().download_readiness(
        DeclarationDownloadMode.DECLARATION_READY,
        acknowledged=True,
    )

    assert decision.can_download is False
    assert decision.requires_acknowledgement is False
    assert ReadinessDimension.EXTERNAL_BUSINESS_RULES in decision.blocking_dimensions
    assert ReadinessDimension.CLASSIFICATION in decision.blocking_dimensions


def test_bg415a_replacement_cannot_hide_existing_domain_blockers() -> None:
    """Mapper/XSD results replace only their dimensions in the canonical response."""

    readiness = _set8_style_readiness()
    bg_states = adapt_bg415a(
        SimpleNamespace(status="ready_for_draft_export", issues=[]),
        xsd_validation=SimpleNamespace(valid=True, errors=[], message="valid"),
        snapshot_id="set8-reviewed",
        snapshot_sha256=HASH,
    )

    merged = replace_readiness_states(readiness, bg_states)

    assert merged.state_for(ReadinessDimension.BG415A_MAPPING).status is ReadinessStatus.READY
    assert merged.state_for(ReadinessDimension.XSD).status is ReadinessStatus.READY
    assert merged.state_for(ReadinessDimension.EXTERNAL_BUSINESS_RULES).status is ReadinessStatus.NOT_CHECKED
    assert merged.state_for(ReadinessDimension.ORIGIN).status is ReadinessStatus.BLOCKED
    assert merged.state_for(ReadinessDimension.CLASSIFICATION).status is ReadinessStatus.NOT_CHECKED


def test_document_bundle_emits_independent_extraction_and_triage_states() -> None:
    """OCR warnings and an unknown legal role remain separately reviewable."""

    extraction, triage = adapt_document_bundle(
        SimpleNamespace(
            documents=[
                SimpleNamespace(
                    document_id="set8-origin-proof",
                    filename="certificate.pdf",
                    quality_warnings=["Low-confidence seal text."],
                    document_type=SimpleNamespace(value="certificate"),
                    role=SimpleNamespace(value="unknown"),
                    triage_disagreement_scope=[],
                )
            ]
        ),
        snapshot_id="set8-reviewed",
        snapshot_sha256=HASH,
    )

    assert extraction.status is ReadinessStatus.NEEDS_REVIEW
    assert extraction.issues[0].issue_id == "extraction.quality.set8-origin-proof"
    assert triage.status is ReadinessStatus.NEEDS_REVIEW
    assert triage.issues[0].issue_id == "triage.review.set8-origin-proof"


def test_duty_state_is_not_inferred_from_valuation_or_acknowledgement() -> None:
    """Duty is ready only when both its rate and amount were actually resolved."""

    pending = adapt_duty(
        [SimpleNamespace(line_id="set8-line-1", duty_rate=None, duty_amount=None)],
        valuation_worksheet=None,
        snapshot_id="set8-reviewed",
        snapshot_sha256=HASH,
    )
    calculated = adapt_duty(
        [SimpleNamespace(line_id="set8-line-1", duty_rate=0.0, duty_amount=0.0)],
        valuation_worksheet=None,
        snapshot_id="set8-reviewed",
        snapshot_sha256=HASH,
    )

    assert pending.status is ReadinessStatus.NOT_CHECKED
    assert pending.issues[0].affected_line_ids == ("set8-line-1",)
    assert calculated.status is ReadinessStatus.READY


def test_set8_xml_panel_lists_actual_declaration_domain_blockers() -> None:
    """The XML screen exposes classification, origin, valuation, duty, and TARIC state."""

    html = to_xml(_bg415a_domain_readiness_panel(_set8_style_readiness()))

    assert "Classification" in html
    assert "Classification has not been approved" in html
    assert "Origin" in html
    assert "Origin proof is not linked" in html
    assert "Valuation" in html
    assert "Freight allocation requires review" in html
    assert "Duty" in html
    assert "TARIC / NTM" in html
    assert "Not checked" in html
    assert "Acknowledgement does not mark an unchecked domain ready" in html
