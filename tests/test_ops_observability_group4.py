"""Regression coverage for Group 4 ops observability hardening."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.batch.document_intelligence import DocumentInput, DocumentReconciler
from customs_assistant.core.config import CustomsConfig
from customs_assistant.core.duty_service import (
    TaricDutyLookupOutcome,
    TaricDutyService,
    TaricFallbackReason,
    TaricLookupKind,
)
from customs_assistant.core.startup_diagnostics import (
    StartupComponent,
    StartupComponentStatus,
    StartupDiagnosticSeverity,
    build_startup_diagnostics,
)
from customs_assistant.observability import (
    DeclarationWorkflowStep,
    TelemetryStatus,
    build_declaration_step_event,
)
from customs_assistant.observability.demo_log_signatures import (
    KNOWN_DEMO_LOG_SIGNATURES,
    parse_demo_log_signatures,
)


class _FakeHttpResponse:
    """Minimal HTTP response fixture for TARIC SOAP fallback tests."""

    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


@pytest.mark.asyncio
async def test_startup_diagnostics_classify_missing_optional_assets_as_degraded(
    tmp_path: Path,
) -> None:
    """Missing optional datasets should be degraded, not hard failures."""

    content_dir = tmp_path / "regulatory_content"
    content_dir.mkdir()
    (content_dir / "manifest.json").write_text(
        json.dumps(
            {
                "corpus_version": "fixture-v1",
                "source_checksums": {},
                "taric_measure_count": 12,
            }
        ),
        encoding="utf-8",
    )
    config = CustomsConfig(data_path=str(tmp_path))

    report = await build_startup_diagnostics(config=config)
    items = {item.component: item for item in report.items}

    assert report.overall_status.value == "degraded"
    assert items[StartupComponent.PRODUCT_MASTER].status is StartupComponentStatus.MISSING
    assert items[StartupComponent.PRODUCT_MASTER].severity is StartupDiagnosticSeverity.DEGRADED
    assert items[StartupComponent.PRODUCT_MASTER].blocking is False
    assert items[StartupComponent.ORIGIN_VECTOR_INDEX].status is StartupComponentStatus.MISSING
    assert items[StartupComponent.ORIGIN_VECTOR_INDEX].severity is StartupDiagnosticSeverity.DEGRADED
    assert items[StartupComponent.ORIGIN_VECTOR_INDEX].blocking is False
    assert all("[degraded]" in message for message in report.messages() if "missing" in message)

    required_report = await build_startup_diagnostics(
        config=config,
        required_components={StartupComponent.PRODUCT_MASTER},
    )
    required_product_master = next(
        item for item in required_report.items if item.component is StartupComponent.PRODUCT_MASTER
    )

    assert required_report.overall_status.value == "failing"
    assert required_product_master.severity is StartupDiagnosticSeverity.BLOCKING
    assert required_product_master.blocking is True


@pytest.mark.asyncio
async def test_taric_warning_http_500_records_fallback_metadata_without_failing() -> None:
    """TARIC measure 500s preserve duty but mark aggregate lookup unavailable."""

    service = TaricDutyService()

    with patch.object(service, "get_duty_rate", new_callable=AsyncMock, return_value=5.0), patch.object(
        service,
        "_get_content_repository",
        return_value=None,
    ), patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeHttpResponse(500),
    ) as post_mock, patch("asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
        result = await service.get_duty_rate_with_warnings("8703809000", "CN")

    assert result.rate == 5.0
    assert result.warnings == []
    assert result.duty_expression is None
    assert result.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE
    assert result.lookup_error_code == "supplemental_lookup_failed"
    assert {fallback.lookup for fallback in result.fallbacks} == {
        TaricLookupKind.REGULATORY_WARNINGS,
        TaricLookupKind.DUTY_EXPRESSION,
    }
    assert all(fallback.reason is TaricFallbackReason.HTTP_5XX for fallback in result.fallbacks)
    assert all(fallback.status_code == 500 for fallback in result.fallbacks)
    assert all(fallback.attempts == 3 for fallback in result.fallbacks)
    assert post_mock.await_count == 6
    assert sleep_mock.await_count == 4


def test_demo_log_parser_confirms_known_failure_signatures_have_coverage() -> None:
    """Known demo-log failure signatures should remain mapped to regression coverage."""

    fixture_path = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "demo_logs"
        / "customs_assistant_20260611_125520.log.txt"
    )

    result = parse_demo_log_signatures(fixture_path)

    assert set(result.counts) == {signature.signature_id for signature in KNOWN_DEMO_LOG_SIGNATURES}
    assert result.counts["startup_missing_product_master"] == 1
    assert result.counts["startup_missing_origin_vector_index"] == 1
    assert result.counts["taric_measures_http_500"] == 2
    assert result.counts["ecj_zero_result_noise"] == 2
    assert result.counts["valuation_incoterm_named_place_blocker"] == 1
    assert result.uncovered_signature_ids == ()


def test_fact_routing_summary_feeds_safe_declaration_telemetry() -> None:
    """Document fact routing should expose safe extracted/applied/suppressed fields."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=(
                    "Commercial Invoice\n"
                    "Shipment Reference: SHIP-7788\n"
                    "Product Laptop computer HS code 847130 quantity 10 pcs goods value 18000 EUR\n"
                    "Country of origin: Vietnam"
                ),
                is_primary=True,
            ),
            DocumentInput(
                filename="certificate.pdf",
                text="Movement Certificate EUR.1\nCountry of origin: China",
            ),
        ]
    )

    summary = bundle.fact_routing_summary()
    event = build_declaration_step_event(
        DeclarationWorkflowStep.FACT_EXTRACTION,
        TelemetryStatus.SUCCESS,
        metadata=summary.telemetry_metadata(),
    )

    assert summary.extracted_count > 0
    assert summary.applied_count > 0
    assert summary.suppressed_count > 0
    assert summary.blocker_count > 0
    assert event.metadata["fact_routing_extracted_count"] == summary.extracted_count
    assert event.metadata["fact_routing_applied_count"] == summary.applied_count
    assert event.metadata["fact_routing_suppressed_count"] == summary.suppressed_count
    assert event.metadata["fact_routing_blocker_count"] == summary.blocker_count
