"""Tests for packet-workbench pilot feedback analytics."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from customs_assistant.observability import REDACTED
from customs_assistant.observability.broker_workflow import (
    BrokerFeedbackUsefulness,
    BrokerReviewFeedback,
    BrokerSaveTimeAnswer,
    BrokerWorkflowEvent,
    BrokerWorkflowEventName,
    BrokerWorkbenchExtractionQuality,
    build_batch_review_feedback_event,
)


def _event_json(event: BrokerWorkflowEvent) -> str:
    return json.dumps(event.model_dump(mode="json"), sort_keys=True)


def test_packet_workbench_feedback_captures_structured_quality_fields() -> None:
    """Pilot feedback captures extraction quality and packet-workbench usefulness."""

    feedback = BrokerReviewFeedback(
        extraction_quality=BrokerWorkbenchExtractionQuality.GOOD,
        missing_document_checks_useful=BrokerFeedbackUsefulness.USEFUL,
        tariff_grouping_useful=BrokerFeedbackUsefulness.PARTIALLY_USEFUL,
        excel_export_useful=BrokerFeedbackUsefulness.USEFUL,
        would_process_another_packet=BrokerSaveTimeAnswer.YES,
        correction_topics=("classification", "missing documents", "excel export"),
        correction_note="Synthetic note only.",
        would_save_time=BrokerSaveTimeAnswer.YES,
    )

    event = feedback.to_event(job_id="job-packet-feedback", session_id="session-1")

    assert event.event_name is BrokerWorkflowEventName.BATCH_REVIEW_FEEDBACK
    assert event.feedback_extraction_quality is BrokerWorkbenchExtractionQuality.GOOD
    assert event.feedback_missing_document_checks_useful is BrokerFeedbackUsefulness.USEFUL
    assert event.feedback_tariff_grouping_useful is BrokerFeedbackUsefulness.PARTIALLY_USEFUL
    assert event.feedback_excel_export_useful is BrokerFeedbackUsefulness.USEFUL
    assert event.feedback_would_process_another_packet is BrokerSaveTimeAnswer.YES
    assert event.would_save_time is BrokerSaveTimeAnswer.YES


def test_packet_workbench_feedback_rejects_invalid_enum_values() -> None:
    """Structured packet-workbench feedback accepts only declared enum values."""

    with pytest.raises(ValidationError):
        BrokerReviewFeedback(extraction_quality="perfect")

    with pytest.raises(ValidationError):
        BrokerReviewFeedback(missing_document_checks_useful="sometimes")

    with pytest.raises(ValidationError):
        BrokerReviewFeedback(would_process_another_packet="maybe")


def test_packet_workbench_feedback_builder_populates_event_fields() -> None:
    """The existing batch feedback event builder carries new pilot fields."""

    event = build_batch_review_feedback_event(
        job_id="job-packet-feedback",
        session_id="session-1",
        correction_note="Extraction helpful after workbook export.",
        would_save_time="yes",
        extraction_quality="good",
        missing_document_checks_useful="useful",
        tariff_grouping_useful="useful",
        excel_export_useful="useful",
        would_process_another_packet="yes",
        correction_topics=("classification", "tariff grouping", "missing_documents"),
    )

    assert event.context.job_id == "job-packet-feedback"
    assert event.context.session_id == "session-1"
    assert event.feedback_extraction_quality is BrokerWorkbenchExtractionQuality.GOOD
    assert event.feedback_missing_document_checks_useful is BrokerFeedbackUsefulness.USEFUL
    assert event.feedback_tariff_grouping_useful is BrokerFeedbackUsefulness.USEFUL
    assert event.feedback_excel_export_useful is BrokerFeedbackUsefulness.USEFUL
    assert event.feedback_would_process_another_packet is BrokerSaveTimeAnswer.YES
    assert event.feedback_correction_topics == (
        "classification",
        "tariff_grouping",
        "missing_documents",
    )


def test_packet_workbench_feedback_redacts_free_text_note() -> None:
    """Feedback notes remove document names, commercial values, companies, and contact data."""

    event = build_batch_review_feedback_event(
        job_id="job-packet-feedback",
        correction_note=(
            "Reviewed Acme Imports Ltd file invoice_INV-2026-000123.pdf with "
            "invoice value EUR 12,000 and broker@example.com."
        ),
        would_save_time=BrokerSaveTimeAnswer.UNSURE,
        extraction_quality=BrokerWorkbenchExtractionQuality.PARTIAL,
    )
    payload = _event_json(event)

    assert event.feedback_note_redacted is not None
    assert REDACTED in event.feedback_note_redacted
    assert "Acme" not in payload
    assert "INV-2026-000123" not in payload
    assert "000123" not in payload
    assert "EUR 12,000" not in payload
    assert "broker@example.com" not in payload


def test_packet_workbench_feedback_redacts_address_like_free_text_note() -> None:
    """Feedback notes remove address-like phrases before analytics serialization."""

    event = build_batch_review_feedback_event(
        job_id="job-packet-feedback",
        correction_note=(
            "Missing-document check helped, but delivery evidence listed "
            "123 Main Street Sofia and needed broker review."
        ),
        would_save_time=BrokerSaveTimeAnswer.YES,
        missing_document_checks_useful=BrokerFeedbackUsefulness.USEFUL,
    )
    note = event.feedback_note_redacted or ""
    payload = _event_json(event)

    assert REDACTED in note
    assert "123 Main Street Sofia" not in note
    assert "123 Main Street Sofia" not in payload
    assert "Main Street" not in payload
    assert "Sofia" not in payload


def test_packet_workbench_feedback_redacts_assignment_amount_fragments() -> None:
    """Feedback note redaction does not leave partial invoice amounts behind."""

    event = build_batch_review_feedback_event(
        job_id="job-packet-feedback",
        correction_note=(
            "Delivery evidence showed address: 123 Main Street Sofia and "
            "invoice value EUR 12,000 for Acme Imports Ltd."
        ),
        would_save_time=BrokerSaveTimeAnswer.YES,
        missing_document_checks_useful=BrokerFeedbackUsefulness.USEFUL,
    )
    payload = _event_json(event)

    assert event.feedback_note_redacted is not None
    assert REDACTED in event.feedback_note_redacted
    assert "123 Main Street Sofia" not in payload
    assert "Main Street" not in payload
    assert "EUR 12,000" not in payload
    assert "12,000" not in payload
    assert ",000" not in payload
    assert "Acme Imports" not in payload


def test_packet_workbench_feedback_correction_topics_are_normalized() -> None:
    """Correction topics are structured safe labels with deterministic de-duplication."""

    event = build_batch_review_feedback_event(
        job_id="job-packet-feedback",
        correction_note="",
        would_save_time=BrokerSaveTimeAnswer.NO,
        correction_topics=(
            "Missing Documents",
            "missing documents",
            "Tariff Grouping",
            "Invoice INV-2026-000123.pdf",
        ),
    )
    payload = _event_json(event)

    assert event.feedback_correction_topics == (
        "missing_documents",
        "tariff_grouping",
        "redacted",
    )
    assert "INV-2026-000123" not in payload
    assert "000123" not in payload


def test_packet_workbench_feedback_is_backward_compatible() -> None:
    """Legacy feedback callers and payloads default the new packet-workbench fields."""

    legacy_event = build_batch_review_feedback_event(
        job_id="job-legacy",
        session_id="session-legacy",
        correction_note="Corrected Acme Imports Ltd invoice value 10,000 EUR.",
        would_save_time="yes",
        correction_topics=("classification", "box 44"),
    )

    assert legacy_event.feedback_correction_topics == ("classification", "box_44")
    assert legacy_event.would_save_time is BrokerSaveTimeAnswer.YES
    assert legacy_event.feedback_extraction_quality is None
    assert legacy_event.feedback_missing_document_checks_useful is None
    assert legacy_event.feedback_tariff_grouping_useful is None
    assert legacy_event.feedback_excel_export_useful is None
    assert legacy_event.feedback_would_process_another_packet is None

    restored = BrokerWorkflowEvent.model_validate(
        {
            "event_name": "broker.batch_review_feedback",
            "feedback_correction_topics": ["classification"],
            "feedback_note_redacted": REDACTED,
            "would_save_time": "yes",
        }
    )

    assert restored.event_name is BrokerWorkflowEventName.BATCH_REVIEW_FEEDBACK
    assert restored.feedback_correction_topics == ("classification",)
    assert restored.feedback_extraction_quality is None
    assert restored.feedback_would_process_another_packet is None
