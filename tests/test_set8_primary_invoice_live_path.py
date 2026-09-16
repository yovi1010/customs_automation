"""SET8-001 coverage for the normal invoice preview and confirmation path."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

import app.main as app_main
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence.models import (
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationSeverity,
)
from tests.fixtures.multi_invoice_fixture_suite import MULTI_INVOICE_FIXTURES


class _FakeSchemaProvider:
    """Return one configured schema response without external calls."""

    model = "set8-fake-schema"

    def __init__(self, response: str) -> None:
        self.response = response
        self.calls = 0

    async def generate(self, **_kwargs: object) -> str:
        """Return the configured response."""

        self.calls += 1
        return self.response

    async def generate_with_image(self, **_kwargs: object) -> str:
        """Reject image calls in this text-only test."""

        raise AssertionError("unexpected image call")


def _set8_fixture_text() -> str:
    """Return the synthetic SET8 invoice text."""

    return next(
        fixture.ocr_text
        for fixture in MULTI_INVOICE_FIXTURES
        if fixture.fixture_id == "set8_phosphoric_acid_rowspan_packaging"
    )


def _schema_payload(*, line_items: list[dict[str, object]]) -> str:
    """Return a fake commercial-invoice schema payload."""

    return json.dumps(
        {
            "document_type": "commercial_invoice",
            "role": "primary_goods_invoice",
            "fields": [
                {
                    "key": "invoice.invoice_number",
                    "value": "INV-SET8",
                    "source_excerpt": "INVOICE NO.: INV-SET8",
                    "confidence": 0.9,
                },
                {
                    "key": "currency.transaction_currency",
                    "value": "USD",
                    "source_excerpt": "Currency USD",
                    "confidence": 0.9,
                },
            ],
            "totals": [
                {
                    "key": "invoice.total_amount",
                    "value": "41859 USD",
                    "source_excerpt": "USD 41,859.00",
                    "confidence": 0.9,
                }
            ],
            "line_items": line_items,
            "alternatives": [],
            "not_found_keys": [],
            "source_notes": [],
            "confidence": 0.9,
        }
    )


def _set8_schema_rows() -> list[dict[str, object]]:
    """Return the two fake-provider rows anchored in the synthetic invoice."""

    return [
        {
            "description": "PHOSPHORIC ACID 85% FOOD GRADE",
            "quantity": 13.3,
            "unit": "MT",
            "unit_price": 810,
            "line_value": 10773,
            "currency": "USD",
            "package_count": 380,
            "package_form": "drums",
            "source_excerpt": "13.3MT/380DRUMS",
            "confidence": 0.9,
        },
        {
            "description": "PHOSPHORIC ACID 85% FOOD GRADE",
            "quantity": 39.6,
            "unit": "MT",
            "unit_price": 785,
            "line_value": 31086,
            "currency": "USD",
            "package_count": 24,
            "package_form": "IBC",
            "source_excerpt": "39.6MT/24 IBC DRUMS",
            "confidence": 0.9,
        },
    ]


def _agent(response: str, *, enabled: bool = True) -> DocumentObjectExtractionAgent:
    """Return the network-free schema agent used by live-path tests."""

    return DocumentObjectExtractionAgent(
        llm_provider=_FakeSchemaProvider(response),
        enabled=enabled,
        repair_enabled=False,
        verify_material_fields=False,
    )


def _review_form(bundle: object, *, file_id: int, filename: str) -> dict[str, str]:
    """Build the same reviewed-goods fields posted by the confirmation UI."""

    candidates = bundle.goods_candidates
    form = {
        "document_file_id": str(file_id),
        "document_filename": filename,
        "field_document_review_confirmed": "true",
        "field_document_type": DocumentType.COMMERCIAL_INVOICE.value,
        "field_document_role": DocumentRole.PRIMARY_GOODS_INVOICE.value,
        "field_primary_goods_invoice": "true",
        "field_goods_candidates_reviewed": "true",
        "field_currency": "USD",
    }
    for index, candidate in enumerate(candidates, 1):
        key = f"field_goods_candidate_{index}"
        facts = {fact.key: str(fact.value) for fact in candidate.supporting_facts}
        form.update(
            {
                key: candidate.description,
                f"{key}_quantity": str(candidate.quantity),
                f"{key}_unit": str(candidate.unit),
                f"{key}_unit_price": f"USD {candidate.unit_price}/{candidate.unit}",
                f"{key}_package_count": facts["goods.package_count"],
                f"{key}_package_type": facts["goods.package_form"],
                f"{key}_value": f"{candidate.value:,.2f} USD",
                f"{key}_decision": "use",
            }
        )
    return form


def _zero_line_blocker(bundle: object) -> object:
    """Return the one stable pre-decision zero-line blocker."""

    report = DocumentValidationEngine().validate_pre_decision(bundle)
    matches = [issue for issue in report.issues if issue.issue_id == "pre_decision_no_normalized_goods_lines"]
    assert len(matches) == 1
    issue = matches[0]
    assert issue.severity == DocumentValidationSeverity.BLOCKING
    assert "re-run OCR" in issue.suggested_action
    assert "manual" in issue.suggested_action.casefold()
    return issue


def _confirm_zero_row_invoice(
    bundle: object,
    *,
    file_id: int,
    filename: str,
    text: str,
) -> object:
    """Confirm a readable invoice with no accepted rows through the UI path."""

    form = {
        "document_file_id": str(file_id),
        "document_filename": filename,
        "field_document_review_confirmed": "true",
        "field_document_type": DocumentType.COMMERCIAL_INVOICE.value,
        "field_document_role": DocumentRole.PRIMARY_GOODS_INVOICE.value,
        "field_primary_goods_invoice": "true",
        "field_goods_candidates_reviewed": "true",
        "field_currency": "USD",
    }
    _context, _active_file_id, confirmed = app_main._build_verified_documents_context(
        [{"id": file_id, "filename": filename, "is_primary": True}],
        form,
        text,
        {file_id: text},
        packet_id=f"synthetic-set8-zero-row:{file_id}",
        tenant_id="set8-test",
    )
    confirmed.extraction_run_traces = [trace.model_copy(deep=True) for trace in bundle.extraction_run_traces]
    confirmed.schema_extraction_results = [result.model_copy(deep=True) for result in bundle.schema_extraction_results]
    return confirmed


@pytest.mark.asyncio
async def test_set8_preview_and_confirmation_preserve_exactly_two_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The normal preview and confirmation path preserves both SET8 rows."""

    file_id = 88001
    filename = "SET_8_synthetic_invoice.pdf"
    text = _set8_fixture_text()
    monkeypatch.setattr(
        app_main,
        "DocumentObjectExtractionAgent",
        lambda: _agent(
            _schema_payload(line_items=_set8_schema_rows()),
            enabled=False,
        ),
    )
    preview = await app_main._build_review_document_bundle(
        file_id=file_id,
        filename=filename,
        text_data=text,
        source_type="synthetic_inv006",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
        cache=False,
    )

    assert len(preview.goods_candidates) == 2
    form = _review_form(preview, file_id=file_id, filename=filename)
    _context, active_file_id, confirmed = app_main._build_verified_documents_context(
        [{"id": file_id, "filename": filename, "is_primary": True}],
        form,
        text,
        {file_id: text},
        packet_id="synthetic-set8-confirmation",
        tenant_id="set8-test",
    )

    assert active_file_id == file_id
    assert len(confirmed.goods_candidates) == 2
    assert [row.description for row in confirmed.goods_candidates] == [
        "PHOSPHORIC ACID 85% FOOD GRADE",
        "PHOSPHORIC ACID 85% FOOD GRADE",
    ]
    assert [candidate.quantity for candidate in confirmed.goods_candidates] == [13.3, 39.6]
    assert [candidate.value for candidate in confirmed.goods_candidates] == [10773.0, 31086.0]
    assert sum(Decimal(str(candidate.value)) for candidate in confirmed.goods_candidates) == Decimal("41859")
    normalized = normalize_declaration_lines(
        confirmed.declaration_facts,
        source_document_types={filename: DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document=confirmed.primary_goods_document,
        document_links=confirmed.document_links,
    ).lines
    assert [
        (
            line.quantity,
            Decimal(str(line.exact_unit_price.value)),
            line.package_count,
            line.package_type,
        )
        for line in normalized
    ] == [
        (13.3, Decimal("810"), "380", "drums"),
        (39.6, Decimal("785"), "24", "IBC"),
    ]
    assert len({line.source_line_id for line in normalized}) == 2
    assert all(
        fact.anchors
        and fact.anchors[0].source_document == filename
        and (
            fact.anchors[0].row_number is not None
            or fact.anchors[0].line_number is not None
            or fact.anchors[0].page_number is not None
        )
        and fact.anchors[0].excerpt
        for line in confirmed.declaration_facts.goods.lines
        for fact in line.facts()
        if fact.material
    )


@pytest.mark.parametrize("segmented", [False, True])
@pytest.mark.parametrize("description", [
    "PHOSPHORIC ACID 85% FOOD GRADE",
    "WOVEN FABRIC 65% COTTON 35% POLYESTER",
    "INDUSTRIAL PUMP MODEL AX-85 240V",
    "EMPTY PLASTIC IBC CONTAINERS MODEL C-24",
])
def test_confirmation_without_row_overrides_preserves_shared_product(
    segmented: bool, description: str,
) -> None:
    """Confirmation must preserve OCR structure without relying on form row copies."""
    file_id = 88990
    filename = "synthetic-shared-cells.pdf"
    text = _set8_fixture_text().replace("PHOSPHORIC ACID 85% FOOD GRADE", description)
    form = {
        "document_file_id": str(file_id),
        "document_filename": filename,
        "field_document_review_confirmed": "true",
        "field_document_type": "commercial_invoice",
        "field_document_role": "primary_goods_invoice",
        "field_primary_goods_invoice": "true",
    }
    _, _, bundle = app_main._build_verified_documents_context(
        [{"id": file_id, "filename": filename, "is_primary": True}],
        form, text, {file_id: text},
        triage_cache={} if segmented else None,
        ocr_page_text_cache={} if segmented else None,
        packet_id=f"synthetic-confirmation-{segmented}",
        tenant_id="test",
    )
    assert [row.description for row in bundle.goods_candidates] == [description, description]
    assert [row.quantity for row in bundle.goods_candidates] == [13.3, 39.6]


@pytest.mark.asyncio
async def test_set8_parse_failure_is_a_stable_zero_line_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid model JSON cannot turn a readable zero-row invoice into success."""

    monkeypatch.setattr(app_main, "DocumentObjectExtractionAgent", lambda: _agent("not-json"))
    bundle = await app_main._build_review_document_bundle(
        file_id=88002,
        filename="SET_8_parse_failure.pdf",
        text_data="COMMERCIAL INVOICE\nINVOICE NO.: INV-SET8\nCurrency USD\nUSD 41,859.00",
        source_type="synthetic_set8",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
        cache=False,
    )

    assert bundle.goods_candidates == []
    assert bundle.extraction_run_traces[-1].terminal_status == ExtractionRunStatus.FAILED
    assert "parse_failed" in bundle.extraction_run_traces[-1].issue_codes
    confirmed = _confirm_zero_row_invoice(
        bundle,
        file_id=88002,
        filename="SET_8_parse_failure.pdf",
        text="COMMERCIAL INVOICE\nINVOICE NO.: INV-SET8\nCurrency USD\nUSD 41,859.00",
    )
    _zero_line_blocker(confirmed)


@pytest.mark.asyncio
async def test_set8_rejected_unanchored_candidate_is_a_zero_line_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row whose evidence is absent from the invoice remains non-authoritative."""

    rejected = _set8_schema_rows()[:1]
    rejected[0]["source_excerpt"] = "UNPRINTED PHOSPHORIC ACID ROW"
    monkeypatch.setattr(
        app_main,
        "DocumentObjectExtractionAgent",
        lambda: _agent(_schema_payload(line_items=rejected)),
    )
    bundle = await app_main._build_review_document_bundle(
        file_id=88003,
        filename="SET_8_rejected_candidate.pdf",
        text_data="COMMERCIAL INVOICE\nINVOICE NO.: INV-SET8\nCurrency USD\nUSD 41,859.00",
        source_type="synthetic_set8",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
        cache=False,
    )

    assert bundle.goods_candidates == []
    confirmed = _confirm_zero_row_invoice(
        bundle,
        file_id=88003,
        filename="SET_8_rejected_candidate.pdf",
        text="COMMERCIAL INVOICE\nINVOICE NO.: INV-SET8\nCurrency USD\nUSD 41,859.00",
    )
    _zero_line_blocker(confirmed)


@pytest.mark.asyncio
async def test_set8_empty_model_rows_are_a_stable_zero_line_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty model row output remains blocked with a reviewer recovery action."""

    monkeypatch.setattr(
        app_main,
        "DocumentObjectExtractionAgent",
        lambda: _agent(_schema_payload(line_items=[])),
    )
    bundle = await app_main._build_review_document_bundle(
        file_id=88004,
        filename="SET_8_zero_rows.pdf",
        text_data="COMMERCIAL INVOICE\nINVOICE NO.: INV-SET8\nCurrency USD\nUSD 41,859.00",
        source_type="synthetic_set8",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
        cache=False,
    )

    assert bundle.goods_candidates == []
    assert bundle.extraction_run_traces[-1].terminal_status != ExtractionRunStatus.COMPLETE
    confirmed = _confirm_zero_row_invoice(
        bundle,
        file_id=88004,
        filename="SET_8_zero_rows.pdf",
        text="COMMERCIAL INVOICE\nINVOICE NO.: INV-SET8\nCurrency USD\nUSD 41,859.00",
    )
    _zero_line_blocker(confirmed)
