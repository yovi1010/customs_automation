"""SPR-075 logging hygiene regressions."""

from __future__ import annotations

import asyncio
import logging
from decimal import Decimal
from types import SimpleNamespace

from customs_assistant.batch.declaration_lines import (
    _log_origin_candidate_rejected,
    _log_origin_label_fragment_rejected as _log_line_origin_label_fragment_rejected,
)
from customs_assistant.batch.document_intelligence.models import DocumentType
from customs_assistant.batch.document_intelligence.reconciler.extractors.origin import (
    _log_origin_label_fragment_rejected,
)
from customs_assistant.batch.document_intelligence.reconciler.extractors.declaration_facts.party import (
    _log_invalid_country_code_rejected,
)
from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis, Item
from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from tests.reproductions.repro_spr_075_logging_audit_hygiene import (
    RAW_OCR_SNIPPET,
    SENSITIVE_AMOUNT,
    SENSITIVE_COMPANY,
    SENSITIVE_SOURCE_DOCUMENT,
    _bundle_with_clean_origin_candidate,
    _bundle_with_sensitive_origin_candidate,
    _capture_origin_logs,
)


def test_origin_info_logs_redact_raw_candidate_values() -> None:
    """INFO origin logs keep audit metadata without raw OCR values."""

    info_logs = _capture_origin_logs(logging.INFO, _bundle_with_sensitive_origin_candidate())

    assert SENSITIVE_COMPANY not in info_logs
    assert SENSITIVE_AMOUNT not in info_logs
    assert SENSITIVE_SOURCE_DOCUMENT not in info_logs
    assert RAW_OCR_SNIPPET not in info_logs
    assert "origin.candidates_found" in info_logs
    assert "candidate_count=1" in info_logs


def test_origin_selection_info_logs_field_path_and_reason() -> None:
    """Selected origin logs include structured source path and decision reason."""

    info_logs = _capture_origin_logs(logging.INFO, _bundle_with_clean_origin_candidate())

    assert SENSITIVE_SOURCE_DOCUMENT not in info_logs
    assert "origin.product_origin_selected" in info_logs
    assert "field_path=origin.claimed_origin" in info_logs
    assert "reason=accepted_certificate_origin_field" in info_logs


def test_origin_rejection_info_logs_redact_sensitive_source_filename(caplog) -> None:
    """Rejected origin logs keep filenames out of INFO records."""

    caplog.set_level(logging.INFO, logger="customs_assistant.batch.declaration_lines")

    _log_origin_candidate_rejected(
        "atr_movement_not_product_origin_proof",
        raw_value="Germany",
        source_document=SENSITIVE_SOURCE_DOCUMENT,
        document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
        field_path="origin.claimed_origin",
        confidence=0.91,
    )

    log_text = caplog.text
    assert "origin.candidate_rejected" in log_text
    assert SENSITIVE_SOURCE_DOCUMENT not in log_text
    assert SENSITIVE_COMPANY not in log_text
    assert "source_type=atr_movement_certificate" in log_text


def test_party_country_rejection_info_logs_redact_sensitive_source_filename(caplog) -> None:
    """Rejected country declaration logs keep uploaded filenames out of INFO."""

    caplog.set_level(
        logging.INFO,
        logger="customs_assistant.batch.document_intelligence.reconciler.extractors.declaration_facts.party",
    )

    _log_invalid_country_code_rejected("Al", source=SENSITIVE_SOURCE_DOCUMENT)

    log_text = caplog.text
    assert "origin.invalid_country_code_rejected" in log_text
    assert SENSITIVE_SOURCE_DOCUMENT not in log_text
    assert SENSITIVE_COMPANY not in log_text


def test_origin_label_fragment_rejections_are_debug_only(caplog) -> None:
    """Label-only country candidates should not create noisy INFO audit events."""

    extractor_logger = "customs_assistant.batch.document_intelligence.reconciler.extractors.origin"
    line_logger = "customs_assistant.batch.declaration_lines"
    caplog.set_level(logging.INFO, logger=extractor_logger)
    caplog.set_level(logging.INFO, logger=line_logger)

    _log_origin_label_fragment_rejected("Country of Origin")
    _log_line_origin_label_fragment_rejected("Country of Origin")

    assert "origin.country_label_fragment_rejected" not in caplog.text

    caplog.clear()
    caplog.set_level(logging.DEBUG, logger=extractor_logger)
    caplog.set_level(logging.DEBUG, logger=line_logger)

    _log_origin_label_fragment_rejected("Country of Origin")
    _log_line_origin_label_fragment_rejected("Country of Origin")

    assert "origin.country_label_fragment_rejected" in caplog.text
    assert "Country of Origin" in caplog.text


def test_debug_origin_logging_includes_raw_candidate_when_enabled() -> None:
    """DEBUG audit mode can include raw snippets for local troubleshooting."""

    debug_logs = _capture_origin_logs(logging.DEBUG, _bundle_with_sensitive_origin_candidate())

    assert RAW_OCR_SNIPPET in debug_logs


def test_valuation_transport_info_log_redacts_monetary_values(caplog) -> None:
    """Valuation INFO logs report presence flags rather than commercial amounts."""

    orchestrator = ValuationOrchestrator()
    reconciliation_result = SimpleNamespace(
        transport_data={
            "total_amount": Decimal("25712.50"),
            "freight_to_eu_border": Decimal("25712.50"),
            "freight_internal_eu": Decimal("1234.56"),
            "freight_split_detected": True,
        }
    )
    analysis = InvoiceAnalysis(
        base_price=25712.50,
        currency="EUR",
        invoice_date="2025-01-15",
        confidence=ConfidenceLevel.HIGH,
    )
    item = Item(description="HDPE granules", taric_code="3901209000")

    async def fake_calculate(*args, **kwargs):
        return SimpleNamespace()

    orchestrator.calculate = fake_calculate

    caplog.set_level(logging.INFO, logger="customs_assistant.valuation.orchestrator")
    asyncio.run(orchestrator.calculate_from_reconciliation(reconciliation_result, analysis, item))

    log_text = caplog.text
    assert "Transport data merged" in log_text
    assert "freight_to_eu_border_present=True" in log_text
    assert "25712.50" not in log_text
    assert "1234.56" not in log_text


def test_malformed_transport_warning_redacts_parser_input_values(caplog) -> None:
    """Transport parser failures do not leak raw monetary input at WARNING+."""

    orchestrator = ValuationOrchestrator()
    reconciliation_result = SimpleNamespace(
        transport_data={
            "total_amount": "25712.50 EUR",
            "freight_to_eu_border": "25712.50 EUR",
            "freight_split_detected": True,
        }
    )
    analysis = InvoiceAnalysis(
        base_price=25712.50,
        currency="EUR",
        invoice_date="2025-01-15",
        confidence=ConfidenceLevel.HIGH,
    )
    item = Item(description="HDPE granules", taric_code="3901209000")
    captured = {}

    async def fake_calculate(val_input, *args, **kwargs):
        captured["warnings"] = list(val_input.warnings)
        return SimpleNamespace()

    orchestrator.calculate = fake_calculate

    caplog.set_level(logging.INFO, logger="customs_assistant.valuation.orchestrator")
    asyncio.run(orchestrator.calculate_from_reconciliation(reconciliation_result, analysis, item))

    log_text = caplog.text
    assert "Failed to merge transport data" in log_text
    assert "ValidationError" in log_text
    assert "25712.50" not in log_text
    assert "input_value" not in log_text
    assert captured["warnings"] == ["Transport invoice data could not be applied: ValidationError"]
