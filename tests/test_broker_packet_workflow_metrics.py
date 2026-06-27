"""Tests for packet-review pilot metrics in broker workflow analytics."""

from __future__ import annotations

import json

from customs_assistant.observability import REDACTED
from customs_assistant.observability.broker_workflow import (
    BrokerPacketStatus,
    BrokerWorkflowEvent,
    BrokerWorkflowEventName,
    build_broker_packet_summary_ready_event,
    build_broker_packet_uploaded_event,
    build_broker_review_correction_applied_event,
    build_broker_review_workbook_exported_event,
    build_broker_taric_override_applied_event,
    build_broker_workflow_event,
)


def _event_json(event: BrokerWorkflowEvent) -> str:
    return json.dumps(event.model_dump(mode="json"), sort_keys=True)


def test_packet_uploaded_event_records_safe_document_counts() -> None:
    """Packet upload metrics include counts and document types, not document names."""

    event = build_broker_packet_uploaded_event(
        job_id="job-packet-1",
        session_id="session-1",
        document_count=3,
        document_types=("Commercial Invoice", "Packing List"),
        metadata={"document_name": "Acme Imports Ltd invoice INV-001.pdf"},
    )

    assert event.event_name is BrokerWorkflowEventName.PACKET_UPLOADED
    assert event.document_count == 3
    assert event.upload_count == 3
    assert event.document_types == ("commercial_invoice", "packing_list")
    assert event.metadata["document_name"] == REDACTED
    assert "Acme" not in _event_json(event)
    assert "INV-001" not in _event_json(event)


def test_packet_summary_event_includes_status_and_issue_counts() -> None:
    """Packet summary metrics expose status, issue counts, line counts, and timing."""

    event = build_broker_packet_summary_ready_event(
        job_id="job-packet-1",
        session_id="session-1",
        packet_status="needs_review",
        document_count=3,
        issue_count=4,
        blocking_issue_count=1,
        review_issue_count=3,
        normalized_line_count=12,
        line_group_count=5,
        time_to_summary_seconds=42.5,
        metadata={"supplier_name": "Acme Imports Ltd", "pilot_fixture": "synthetic"},
    )

    assert event.event_name is BrokerWorkflowEventName.PACKET_SUMMARY_READY
    assert event.packet_status is BrokerPacketStatus.NEEDS_REVIEW
    assert event.document_count == 3
    assert event.issue_count == 4
    assert event.blocking_issue_count == 1
    assert event.review_issue_count == 3
    assert event.normalized_line_count == 12
    assert event.line_group_count == 5
    assert event.time_to_summary_seconds == 42.5
    assert event.metadata["supplier_name"] == REDACTED


def test_review_workbook_export_event_includes_time_to_export_and_group_counts() -> None:
    """Workbook export metrics preserve export timing and grouped-line counts."""

    event = build_broker_review_workbook_exported_event(
        job_id="job-packet-1",
        session_id="session-1",
        packet_status=BrokerPacketStatus.READY,
        document_count=4,
        issue_count=0,
        blocking_issue_count=0,
        review_issue_count=0,
        normalized_line_count=18,
        line_group_count=7,
        manual_correction_count=2,
        override_count=1,
        export_action="review workbook downloaded",
        time_to_export_seconds=185.25,
    )

    assert event.event_name is BrokerWorkflowEventName.REVIEW_WORKBOOK_EXPORTED
    assert event.packet_status is BrokerPacketStatus.READY
    assert event.line_group_count == 7
    assert event.normalized_line_count == 18
    assert event.manual_correction_count == 2
    assert event.override_count == 1
    assert event.export_action == "review_workbook_downloaded"
    assert event.time_to_export_seconds == 185.25


def test_review_correction_event_records_field_keys_only_not_raw_values() -> None:
    """Manual correction metrics keep corrected field keys and redact supplied metadata."""

    event = build_broker_review_correction_applied_event(
        job_id="job-packet-1",
        session_id="session-1",
        manual_correction_fields=(
            "invoice.total_amount",
            "party.seller",
            "goods.description",
        ),
        metadata={
            "old_value": "50000 EUR",
            "new_value": "Acme Imports Ltd",
            "review_note": "Corrected Acme Imports Ltd invoice value 50000 EUR.",
        },
    )

    assert event.event_name is BrokerWorkflowEventName.REVIEW_CORRECTION_APPLIED
    assert event.manual_correction_fields == (
        "invoice.total_amount",
        "party.seller",
        "goods.description",
    )
    assert event.manual_correction_count == 3
    assert event.metadata["old_value"] == REDACTED
    assert event.metadata["new_value"] == REDACTED
    payload = _event_json(event)
    assert "50000" not in payload
    assert "Acme" not in payload


def test_taric_override_event_is_pii_safe() -> None:
    """TARIC override metrics include override counts and field keys only."""

    event = build_broker_taric_override_applied_event(
        job_id="job-packet-1",
        session_id="session-1",
        packet_status="needs_review",
        taric_override_fields=(
            "classification.taric_code",
            "goods.description",
        ),
        normalized_line_count=6,
        line_group_count=2,
        metadata={
            "company_name": "Acme Imports Ltd",
            "document_text": "Raw invoice text for Sensitive router module",
            "override_reason": "Reviewer selected a narrower TARIC heading.",
        },
    )

    assert event.event_name is BrokerWorkflowEventName.TARIC_OVERRIDE_APPLIED
    assert event.packet_status is BrokerPacketStatus.NEEDS_REVIEW
    assert event.taric_override_fields == (
        "classification.taric_code",
        "goods.description",
    )
    assert event.override_count == 2
    assert event.normalized_line_count == 6
    assert event.line_group_count == 2
    assert event.metadata["company_name"] == REDACTED
    assert event.metadata["document_text"] == REDACTED
    payload = _event_json(event)
    assert "Acme" not in payload
    assert "Sensitive router module" not in payload
    assert "8517620000" not in payload


def test_existing_broker_workflow_builder_remains_backward_compatible() -> None:
    """Legacy broker workflow events still build and default new packet fields."""

    event = build_broker_workflow_event(
        event_name=BrokerWorkflowEventName.UPLOAD_COMPLETED,
        job_id="job-legacy",
        session_id="session-legacy",
        upload_count=2,
        document_types=("invoice", "packing list"),
        metadata={"field_count": 2},
    )

    assert event.event_name is BrokerWorkflowEventName.UPLOAD_COMPLETED
    assert event.upload_count == 2
    assert event.document_types == ("invoice", "packing_list")
    assert event.packet_status is None
    assert event.document_count is None
    assert event.issue_count is None
    assert event.time_to_export_seconds is None

    legacy_payload = {
        "event_name": "broker.upload_completed",
        "upload_count": 1,
        "document_types": ["commercial_invoice"],
    }
    restored = BrokerWorkflowEvent.model_validate(legacy_payload)

    assert restored.event_name is BrokerWorkflowEventName.UPLOAD_COMPLETED
    assert restored.upload_count == 1
    assert restored.packet_status is None


def test_document_type_labels_drop_filenames_invoice_numbers_and_addresses() -> None:
    """Document type labels never preserve filenames, invoice numbers, or addresses."""

    event = build_broker_packet_uploaded_event(
        job_id="job-packet-unsafe-doc-types",
        document_count=4,
        document_types=(
            "Commercial Invoice",
            "INV-2026-000123.pdf",
            "123 Main Street Sofia customs packet",
            "Acme Imports Ltd packing list",
        ),
    )

    payload = _event_json(event)

    assert "commercial_invoice" in event.document_types
    assert "INV-2026-000123" not in payload
    assert "000123" not in payload
    assert "Main" not in payload
    assert "Sofia" not in payload
    assert "Acme" not in payload
    assert "Ltd" not in payload
    assert "inv-2026-000123.pdf" not in event.document_types


def test_field_key_labels_drop_raw_values_without_separators() -> None:
    """Correction and override labels reject raw values when no separator is present."""

    correction = build_broker_review_correction_applied_event(
        job_id="job-packet-unsafe-correction",
        manual_correction_fields=(
            "invoice.total_amount",
            "invoice.total_amount=50000 EUR",
            "INV-2026-000123",
            "123 Main Street Sofia",
        ),
    )
    override = build_broker_taric_override_applied_event(
        job_id="job-packet-unsafe-override",
        taric_override_fields=(
            "classification.taric_code",
            "classification.taric_code=8517620000",
            "8517620000",
            "router module 8517620000",
        ),
    )

    payload = _event_json(correction) + _event_json(override)

    assert "invoice.total_amount" in correction.manual_correction_fields
    assert "classification.taric_code" in override.taric_override_fields
    assert "INV-2026-000123" not in payload
    assert "000123" not in payload
    assert "Main" not in payload
    assert "Sofia" not in payload
    assert "8517620000" not in payload


def test_field_key_labels_reject_field_prefix_plus_description_text() -> None:
    """Field-key metrics do not extend a valid prefix with raw product text."""

    correction = build_broker_review_correction_applied_event(
        job_id="job-packet-unsafe-prefix-correction",
        manual_correction_fields=(
            "goods.description Sensitive router module",
            "country.origin_country Supplier stated DE",
        ),
    )
    override = build_broker_taric_override_applied_event(
        job_id="job-packet-unsafe-prefix-override",
        taric_override_fields=(
            "goods.description Sensitive router module",
            "classification.taric_code reviewer override to router module",
        ),
    )

    payload = _event_json(correction) + _event_json(override)

    assert correction.manual_correction_fields == ("redacted_field",)
    assert override.taric_override_fields == ("redacted_field",)
    assert "goods.description_sensitive_router_module" not in payload
    assert "classification.taric_code_reviewer_override" not in payload
    assert "Sensitive" not in payload
    assert "router" not in payload
    assert "Supplier" not in payload


def test_export_action_is_allowlisted_not_arbitrary_text() -> None:
    """Export action labels collapse unsafe arbitrary text to a safe bucket."""

    event = build_broker_review_workbook_exported_event(
        job_id="job-packet-unsafe-export",
        packet_status=BrokerPacketStatus.READY,
        document_count=1,
        issue_count=0,
        blocking_issue_count=0,
        review_issue_count=0,
        normalized_line_count=1,
        line_group_count=1,
        time_to_export_seconds=10.0,
        export_action="Downloaded INV-2026-000123.pdf for 123 Main Street Sofia",
    )

    payload = _event_json(event)

    assert event.export_action == "other_export_action"
    assert "INV-2026-000123" not in payload
    assert "000123" not in payload
    assert "Main" not in payload
    assert "Sofia" not in payload
