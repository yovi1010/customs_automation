"""Synthetic regressions for the September draft review findings."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.batch.document_intelligence import DocumentEvidenceUse, DocumentTriageClassifier, DocumentType
from customs_assistant.core.duty_service import (
    TaricDutyLookupOutcome,
    TaricDutyService,
    _is_successful_taric_soap_response,
)
from tests.test_classification_decision_engine import _candidate, _evaluate
from tests.test_taric_duty_by_origin_matrix import LEAF_CODE, _declarable

SOAP_CLIENT_FAULT = '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault><faultcode>s:Client</faultcode><faultstring>private request detail</faultstring></s:Fault></s:Body></s:Envelope>'


@pytest.mark.parametrize(
    "status,body,error",
    [
        (200, SOAP_CLIENT_FAULT, "taric_soap_client_fault"),
        (500, SOAP_CLIENT_FAULT, "taric_soap_client_fault"),
        (502, "<html>WebFilter: Access Denied</html>", "taric_access_denied"),
    ],
)
@pytest.mark.asyncio
async def test_duty_fault_is_not_empty_measure_or_retried(status: int, body: str, error: str) -> None:
    service = TaricDutyService()
    service.check_declarable_status = AsyncMock(return_value=_declarable(LEAF_CODE))
    response = SimpleNamespace(status_code=status, text=body)
    with patch("customs_assistant.core.duty_service._post_taric_soap", AsyncMock(return_value=response)) as post:
        result = await service.get_duty_measure_evaluation(LEAF_CODE, "TR")
    assert post.await_count == 1
    assert result.lookup_outcome == TaricDutyLookupOutcome.UPSTREAM_FAILURE
    assert result.effective_rate is None
    assert result.lookup_error_code == error
    assert "private request detail" not in str(result)


def test_http_200_soap_fault_is_never_success() -> None:
    assert not _is_successful_taric_soap_response(
        SimpleNamespace(
            status_code=200,
            text=SOAP_CLIENT_FAULT.replace("xmlns:s=", "xmlns:soapenv=")
            .replace("<s:", "<soapenv:")
            .replace("</s:", "</soapenv:"),
        )
    )


def test_analysis_certificate_totals_are_not_invoice_values() -> None:
    text = "SOAP NOODLES ANALYSIS CERTIFICATE\nPARAMETERS RESULTS LIMITS\nTotal Fatty Acids 78.36 Min. % 77.00\nMoisture 14.0 Max. 15.0"
    decision = DocumentTriageClassifier()._deterministic_decision(
        text, filename="analysis.pdf", source_type="pdf", page_number=1
    )
    assert decision.document_type == DocumentType.CERTIFICATE_OF_ANALYSIS
    assert DocumentEvidenceUse.CLASSIFICATION in decision.usable_for
    assert DocumentTriageClassifier._has_strong_analysis_certificate_authority(text)


def test_no_evidence_requires_clarification_instead_of_residual_selection() -> None:
    result = _evaluate(
        "Unspecified product",
        [_candidate("3401190000", "Other"), _candidate("3401209000", "Other forms")],
        selected_code="3401190000",
    )
    assert result.needs_clarification
    assert not result.high_confidence_allowed


def test_soap_noodles_cannot_skip_parent_form_requirement() -> None:
    result = _evaluate(
        "Soap noodles 80/20, TFM 78%, moisture 14%",
        [
            _candidate("3401190000", "Soap in bars, cakes or moulded pieces: Other"),
            _candidate("3401209000", "Soap in other forms: Other"),
        ],
        selected_code="3401190000",
    )
    assert result.needs_clarification
    assert result.blocking_rule_reasons
    assert "340120" in result.clarification_need.question
    assert not result.high_confidence_allowed


@pytest.mark.asyncio
async def test_draft_retains_safe_access_failure_code() -> None:
    from customs_assistant.batch.draft_duty import refresh_line_duty_from_taric
    from customs_assistant.core.duty_service import DutyResult
    from tests.test_flow_duty_refresh_context import _context, _item

    item = _item()
    service = SimpleNamespace(
        get_duty_rate_with_warnings=AsyncMock(
            return_value=DutyResult(
                lookup_outcome=TaricDutyLookupOutcome.UPSTREAM_FAILURE, lookup_error_code="taric_access_denied"
            )
        )
    )
    await refresh_line_duty_from_taric(item, duty_service=service, regulatory_context=_context())
    assert item.duty_lookup_error_code == "taric_access_denied"
    assert item.duty_rate is None


def test_strong_coa_heading_overrides_weak_invoice_reconciler_hint() -> None:
    from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentRole

    text = "SOAP NOODLES ANALYSIS CERTIFICATE\nPARAMETERS RESULTS LIMITS\nTotal Fatty Acids 78.36 Min. % 77.00\nMoisture 14.0 Max. 15.0"
    classifier = DocumentTriageClassifier()
    bundle = DocumentReconciler().reconcile_text(text, filename="analysis.pdf", source_type="pdf")
    record = bundle.documents[0]
    record.document_type = DocumentType.COMMERCIAL_INVOICE
    record.role = DocumentRole.PRIMARY_GOODS_INVOICE
    with patch.object(classifier.reconciler, "reconcile_text", return_value=bundle):
        result = classifier._deterministic_decision(text, filename="analysis.pdf", source_type="pdf", page_number=1)
    assert result.document_type == DocumentType.CERTIFICATE_OF_ANALYSIS
    assert result.role == DocumentRole.SUPPORTING_GOODS_DETAIL
    assert DocumentEvidenceUse.CLASSIFICATION in result.usable_for


@pytest.mark.parametrize("status", [200, 500])
@pytest.mark.asyncio
async def test_shared_taric_lookup_preserves_fault_category(status: int) -> None:
    from customs_assistant.core.duty_service import TaricFallbackReason, TaricLookupKind

    response = SimpleNamespace(status_code=status, text=SOAP_CLIENT_FAULT)
    service = TaricDutyService()
    with patch("customs_assistant.core.duty_service._post_taric_soap", AsyncMock(return_value=response)) as post:
        result, fallback = await service._post_taric_measures_with_retry(
            soap_body="<request/>", headers={}, lookup=TaricLookupKind.REGULATORY_WARNINGS
        )
    assert result is None
    assert fallback.reason == TaricFallbackReason.SOAP_CLIENT_FAULT
    assert fallback.attempts == post.await_count == 1
    assert "private request detail" not in fallback.message


def test_certificate_heading_alone_does_not_establish_technical_authority() -> None:
    assert not DocumentTriageClassifier._has_strong_analysis_certificate_authority(
        "Certificate of analysis\nTotal 150.00"
    )


def test_confirmed_soap_bars_do_not_trigger_noodles_parent_guard() -> None:
    result = _evaluate(
        "Soap bars for washing",
        [_candidate("3401190000", "Soap in bars, cakes or moulded pieces: Other")],
        selected_code="3401190000",
    )
    assert not result.blocking_rule_reasons


def test_duty_gateway_failure_message_is_not_timeout() -> None:
    from fasthtml.core import to_xml

    from app.i18n import set_lang, t
    from app.pages.batch_flow.draft import _duty_cell
    from tests.test_flow_duty_refresh_context import _item

    set_lang("en")
    item = _item(duty_rate=None, duty_lookup_failed=True, duty_lookup_error_code="taric_access_denied")
    html = to_xml(_duty_cell("synthetic", item))
    assert t("flow.draft_duty_access_denied") not in html
    assert "flow-duty-unavailable" in html
    assert "Enter duty rate manually" in html
    assert "timed out" not in html


@pytest.mark.asyncio
async def test_declarability_fault_redacts_response_and_stops_retrying() -> None:
    response = SimpleNamespace(status_code=500, text=SOAP_CLIENT_FAULT)
    service = TaricDutyService()
    with patch("customs_assistant.core.duty_service._post_taric_soap", AsyncMock(return_value=response)) as post:
        result = await service.check_declarable_status(LEAF_CODE)
    assert post.await_count == 1
    assert result.is_declarable is None
    assert result.error == "taric_soap_client_fault"
    assert "private request detail" not in str(result)
