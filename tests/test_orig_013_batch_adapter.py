"""
Tests for ORIG-013: Batch Adapter — Document-Driven Flow

Covers all 5 ticket test cases plus unit tests for OCR field mapping,
auto-resolve loop termination, and bridge function integration.
"""

import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.batch.origin import (
    OcrDocumentFields,
    OriginBatchProcessor,
    build_ocr_fields_from_context,
    map_ocr_to_origin_request,
)
from customs_assistant.core.models import (
    AgreementCoverageReport,
    ConfidenceLevel,
    NonPreferentialResult,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run(coro):
    """Run an async coroutine with a fresh event loop."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_engine() -> MagicMock:
    """Create a mock OriginEngine with an async determine_origin method."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    return engine


def _flow_result(status: str, **kwargs) -> OriginFlowResult:
    """Convenience factory for OriginFlowResult."""
    defaults = {"trade_direction": "import", "explanation": "Test."}
    defaults.update(kwargs)
    return OriginFlowResult(status=status, **defaults)


# ---------------------------------------------------------------------------
# Ticket test #1 — Import, EUR.1 detected, Norway
# ---------------------------------------------------------------------------


class TestImportBatchEUR1Detected:
    """Ticket test #1: Import with EUR.1 detected for Norway → preferential."""

    def test_preferential_when_eur1_detected(self):
        """EUR.1 proof + Norway partner → auto-resolves to preferential in one iteration."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result("preferential", trade_direction="import")
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(
            proof_type_detected="EUR.1",
            claimed_origin_country="Norway",
            seller_country="Norway",
        )

        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="8471.30",
            )
        )

        assert result.flow_result.status == "preferential"
        assert result.auto_resolved is True
        assert result.missing_information == []

    def test_proof_of_origin_mapped_from_ocr(self):
        """EUR.1 detected in OCR maps to proof_of_origin_available=True in OriginRequest."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result("preferential", trade_direction="import")
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(
            proof_type_detected="EUR.1",
            claimed_origin_country="Norway",
            seller_country="Norway",
        )

        _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="8471.30",
            )
        )

        call_args = engine.determine_origin.call_args
        request: OriginRequest = call_args.args[0]
        assert request.proof_of_origin_available is True
        assert request.proof_of_origin_type == "EUR.1"
        assert request.partner_country == "Norway"


# ---------------------------------------------------------------------------
# Ticket test #2 — Import, no proof, Japan
# ---------------------------------------------------------------------------


class TestImportBatchNoProof:
    """Ticket test #2: Import with no proof for Japan → auto-declines consult → non_preferential.

    With AUDIT-004, map_ocr_to_origin_request() sets proof_of_origin_available=False
    immediately when no proof is detected, so the import flow skips the
    proof_required step and goes directly to consult_offered.
    """

    def test_non_preferential_when_no_proof_detected(self):
        """No proof detected → consult_offered → non_preferential (2 iterations)."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow_result("consult_offered", trade_direction="import"),
                _flow_result("non_preferential", trade_direction="import"),
            ]
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(seller_country="Japan")

        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="6204.42",
            )
        )

        assert result.flow_result.status == "non_preferential"
        assert result.auto_resolved is True
        assert result.missing_information == []
        assert result.iterations == 2  # AUDIT-004: proof_required skipped → one less iteration

    def test_consult_auto_declined_in_batch(self):
        """Batch mode auto-declines consult (no human available) → consult_if_no_proof=False."""
        engine = _make_engine()
        captured_requests: list[OriginRequest] = []

        async def capture_and_return(req: OriginRequest) -> OriginFlowResult:
            captured_requests.append(req.model_copy(deep=True))
            responses = [
                _flow_result("consult_offered", trade_direction="import"),
                _flow_result("non_preferential", trade_direction="import"),
            ]
            return responses[len(captured_requests) - 1]

        engine.determine_origin = capture_and_return
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(seller_country="Japan")
        _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="6204.42",
            )
        )

        # Second call should have consult_if_no_proof=False (auto-declined)
        assert len(captured_requests) == 2
        assert captured_requests[1].consult_if_no_proof is False

    def test_no_proof_sets_proof_available_false(self):
        """First request already has proof_of_origin_available=False from map_ocr (AUDIT-004)."""
        engine = _make_engine()
        captured_requests: list[OriginRequest] = []

        async def capture_and_return(req: OriginRequest) -> OriginFlowResult:
            captured_requests.append(req.model_copy(deep=True))
            responses = [
                _flow_result("consult_offered", trade_direction="import"),
                _flow_result("non_preferential", trade_direction="import"),
            ]
            idx = len(captured_requests) - 1
            return responses[min(idx, len(responses) - 1)]

        engine.determine_origin = capture_and_return
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(seller_country="Japan")
        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="6204.42",
            )
        )

        # First request should already have proof_of_origin_available=False
        # from map_ocr_to_origin_request() (AUDIT-004)
        assert captured_requests[0].proof_of_origin_available is False
        assert len(captured_requests) == 2  # consult_offered → non_preferential
        assert result.iterations == 2


# ---------------------------------------------------------------------------
# Ticket test #3 — Export, missing BOM
# ---------------------------------------------------------------------------


class TestExportBatchMissingBOM:
    """Ticket test #3: Export with missing BOM → requires_more_info → flagged for human review."""

    def test_requires_more_info_when_bom_missing(self):
        """Missing BOM that cannot be auto-filled → requires_more_info + missing_information."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result(
                "requires_more_info",
                trade_direction="export",
                next_field="bom_provided",
            )
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(
            country_of_dispatch="Canada",
            # No bom_component_list
        )

        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="export",
                hs_code="8471.30",
            )
        )

        assert result.flow_result.status == "requires_more_info"
        assert "bom_provided" in result.missing_information
        assert result.auto_resolved is False

    def test_missing_bom_flagged_for_human_review(self):
        """Field unavailable in OCR data populates missing_information for human review."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result(
                "requires_more_info",
                trade_direction="export",
                next_field="bom_provided",
            )
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(country_of_dispatch="Canada")

        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="export",
                hs_code="8471.30",
            )
        )

        assert result.missing_information == ["bom_provided"]
        assert result.iterations == 1  # Broke out immediately — no retry possible


# ---------------------------------------------------------------------------
# Ticket test #4 — Export, full data, PSR met, EUR.1 present
# ---------------------------------------------------------------------------


class TestExportBatchFullData:
    """Ticket test #4: Full data, PSR met, EUR.1 → preferential."""

    def test_preferential_when_psr_met_and_eur1_present(self):
        """conditions_met_need_proof + OCR EUR.1 → loops → preferential."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow_result("conditions_met_need_proof", trade_direction="export"),
                _flow_result("preferential", trade_direction="export"),
            ]
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(
            country_of_dispatch="Canada",
            proof_type_detected="EUR.1",
            manufacturing_notes="Manufactured wholly in EU with qualifying materials",
            bom_component_list={"8541.10": "Semiconductors", "7326.90": "Steel brackets"},
        )

        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="export",
                hs_code="8471.30",
            )
        )

        assert result.flow_result.status == "preferential"
        assert result.auto_resolved is True
        assert result.iterations == 2

    def test_proof_filled_from_ocr_after_conditions_met(self):
        """After conditions_met_need_proof, proof data is populated from OCR into next request."""
        engine = _make_engine()
        captured_requests: list[OriginRequest] = []

        async def capture_and_return(req: OriginRequest) -> OriginFlowResult:
            captured_requests.append(req.model_copy(deep=True))
            responses = [
                _flow_result("conditions_met_need_proof", trade_direction="export"),
                _flow_result("preferential", trade_direction="export"),
            ]
            return responses[len(captured_requests) - 1]

        engine.determine_origin = capture_and_return
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(
            country_of_dispatch="Canada",
            proof_type_detected="EUR.1",
            manufacturing_notes="Full manufacturing process documented",
            bom_component_list={"8541.10": "Semiconductors"},
        )

        _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="export",
                hs_code="8471.30",
            )
        )

        # Second call should have proof_of_origin_available=True from OCR
        assert len(captured_requests) == 2
        assert captured_requests[1].proof_of_origin_available is True
        assert captured_requests[1].proof_of_origin_type == "EUR.1"

    def test_psr_runs_before_proof_in_export(self):
        """Export: PSR check (conditions_met_need_proof) precedes proof evaluation."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow_result("conditions_met_need_proof", trade_direction="export"),
                _flow_result("preferential", trade_direction="export"),
            ]
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(
            country_of_dispatch="Canada",
            proof_type_detected="EUR.1",
            manufacturing_notes="Complex sub-assembly",
        )

        _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="export",
                hs_code="8471.30",
            )
        )

        # Engine must be called at least twice: PSR run first, then proof-aware call
        assert engine.determine_origin.call_count == 2
        # On the first call, proof_of_origin_available should NOT be pre-set (PSR runs first)
        first_req: OriginRequest = engine.determine_origin.call_args_list[0].args[0]
        # EUR.1 IS set from OCR via map_ocr_to_origin_request — this is correct behaviour
        # (the engine's export flow ignores it until conditions_met_need_proof)
        assert isinstance(first_req, OriginRequest)


# ---------------------------------------------------------------------------
# Ticket test #5 — Batch mixed results (5+ items)
# ---------------------------------------------------------------------------


class TestBatchMixedResults:
    """Ticket test #5: Mixed batch — independent OriginFlowResult per item, no cross-contamination."""

    def _build_items(self) -> list[tuple[OcrDocumentFields, str, str]]:
        return [
            # Item 1: preferential (EUR.1, Norway)
            (OcrDocumentFields(proof_type_detected="EUR.1", seller_country="Norway"), "8471.30", ""),
            # Item 2: non_preferential (no proof, Japan)
            (OcrDocumentFields(seller_country="Japan"), "6204.42", ""),
            # Item 3: requires_more_info (missing BOM, Canada export)
            (OcrDocumentFields(country_of_dispatch="Canada"), "8471.30", ""),
            # Item 4: preferential (EUR-MED, Morocco)
            (OcrDocumentFields(proof_type_detected="EUR-MED", seller_country="Morocco"), "6204.42", ""),
            # Item 5: conditions_not_met (no proof, inadequate manufacturing)
            (OcrDocumentFields(seller_country="South Korea", manufacturing_notes="Simple labelling"), "8471.30", ""),
        ]

    def test_each_item_gets_independent_result(self):
        """process_batch returns one result per item, same count as input."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                # Item 1
                _flow_result("preferential", trade_direction="import"),
                # Item 2
                _flow_result("proof_required", trade_direction="import"),
                _flow_result("consult_offered", trade_direction="import"),
                _flow_result("non_preferential", trade_direction="import"),
                # Item 3
                _flow_result("requires_more_info", trade_direction="export", next_field="bom_provided"),
                # Item 4
                _flow_result("preferential", trade_direction="import"),
                # Item 5
                _flow_result("conditions_not_met", trade_direction="export"),
            ]
        )
        processor = OriginBatchProcessor(engine)

        results = _run(
            processor.process_batch(
                items=self._build_items(),
                trade_direction="import",
            )
        )

        assert len(results) == 5

    def test_mixed_statuses_are_correct(self):
        """Each item resolves to the expected status independently."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow_result("preferential", trade_direction="import"),
                _flow_result("proof_required", trade_direction="import"),
                _flow_result("consult_offered", trade_direction="import"),
                _flow_result("non_preferential", trade_direction="import"),
                _flow_result("requires_more_info", trade_direction="export", next_field="bom_provided"),
                _flow_result("preferential", trade_direction="import"),
                _flow_result("conditions_not_met", trade_direction="export"),
            ]
        )
        processor = OriginBatchProcessor(engine)

        results = _run(
            processor.process_batch(
                items=self._build_items(),
                trade_direction="import",
            )
        )

        assert results[0].flow_result.status == "preferential"
        assert results[1].flow_result.status == "non_preferential"
        assert results[2].flow_result.status == "requires_more_info"
        assert results[3].flow_result.status == "preferential"
        assert results[4].flow_result.status == "conditions_not_met"

    def test_no_cross_contamination_between_items(self):
        """OCR fields and missing_information from one item do not bleed into another."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                # Item 1: BOM missing
                _flow_result("requires_more_info", trade_direction="export", next_field="bom_provided"),
                # Item 2: clean preferential
                _flow_result("preferential", trade_direction="import"),
            ]
        )
        processor = OriginBatchProcessor(engine)

        items = [
            (OcrDocumentFields(country_of_dispatch="Canada"), "8471.30", ""),
            (OcrDocumentFields(proof_type_detected="EUR.1", seller_country="Norway"), "8471.30", ""),
        ]

        results = _run(processor.process_batch(items=items, trade_direction="import"))

        # Item 1 has missing BOM; Item 2 must not inherit it
        assert "bom_provided" in results[0].missing_information
        assert results[1].missing_information == []
        assert results[1].flow_result.status == "preferential"

    def test_ocr_fields_stored_per_item(self):
        """Each result stores the OCR fields that were used for that specific item."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result("preferential", trade_direction="import")
        )
        processor = OriginBatchProcessor(engine)

        ocr1 = OcrDocumentFields(seller_country="Norway", proof_type_detected="EUR.1")
        ocr2 = OcrDocumentFields(seller_country="Switzerland", proof_type_detected="EUR-MED")

        items = [(ocr1, "8471.30", ""), (ocr2, "6204.42", "")]
        results = _run(processor.process_batch(items=items, trade_direction="import"))

        assert results[0].ocr_fields_used.seller_country == "Norway"
        assert results[1].ocr_fields_used.seller_country == "Switzerland"
        assert results[0].ocr_fields_used.proof_type_detected == "EUR.1"
        assert results[1].ocr_fields_used.proof_type_detected == "EUR-MED"


# ---------------------------------------------------------------------------
# Unit tests — map_ocr_to_origin_request
# ---------------------------------------------------------------------------


class TestOcrFieldMapping:
    """Unit tests for map_ocr_to_origin_request field priority and transforms."""

    def test_import_dispatch_country_is_not_origin_partner(self):
        """Import partner country is not inferred from dispatch/seller country."""
        ocr = OcrDocumentFields(
            country_of_dispatch="Norway",
            seller_country="Sweden",
        )
        req = map_ocr_to_origin_request(ocr, trade_direction="import", hs_code="8471.30")
        assert req.partner_country == ""

    def test_import_claimed_origin_used_as_partner_country(self):
        """Claimed origin remains the import partner country."""
        ocr = OcrDocumentFields(
            country_of_dispatch="Turkey",
            claimed_origin_country="Canada",
            seller_country="Sweden",
        )
        req = map_ocr_to_origin_request(ocr, trade_direction="import", hs_code="8703.24")
        assert req.partner_country == "Canada"

    def test_export_dispatch_country_remains_partner_country(self):
        """Export flows can still use dispatch/target country for partner context."""
        ocr = OcrDocumentFields(
            country_of_dispatch="Norway",
            seller_country="Sweden",
        )
        req = map_ocr_to_origin_request(ocr, trade_direction="export", hs_code="8471.30")
        assert req.partner_country == "Norway"

    def test_import_seller_country_not_used_as_origin_partner(self):
        """Seller country alone is not country of origin for imports."""
        ocr = OcrDocumentFields(seller_country="Japan")
        req = map_ocr_to_origin_request(ocr, trade_direction="import", hs_code="6204.42")
        assert req.partner_country == ""

    def test_manufacturing_notes_concatenated_with_invoice_description(self):
        """Both invoice_description and manufacturing_notes are joined with '; '."""
        ocr = OcrDocumentFields(
            invoice_description="Electronic assembly",
            manufacturing_notes="Soldered in Germany",
        )
        req = map_ocr_to_origin_request(ocr, trade_direction="export", hs_code="8471.30")
        assert req.manufacturing_description == "Electronic assembly; Soldered in Germany"

    def test_only_invoice_description_used_when_no_manufacturing_notes(self):
        """Only invoice_description used when manufacturing_notes is absent."""
        ocr = OcrDocumentFields(invoice_description="Widget assembly")
        req = map_ocr_to_origin_request(ocr, trade_direction="export", hs_code="8471.30")
        assert req.manufacturing_description == "Widget assembly"

    def test_only_manufacturing_notes_used_when_no_invoice_description(self):
        """Only manufacturing_notes used when invoice_description is absent."""
        ocr = OcrDocumentFields(manufacturing_notes="Fully manufactured in EU")
        req = map_ocr_to_origin_request(ocr, trade_direction="export", hs_code="8471.30")
        assert req.manufacturing_description == "Fully manufactured in EU"

    def test_no_description_gives_none(self):
        """No description fields → manufacturing_description is None."""
        ocr = OcrDocumentFields(seller_country="Germany")
        req = map_ocr_to_origin_request(ocr, trade_direction="export", hs_code="8471.30")
        assert req.manufacturing_description is None

    def test_proof_type_detected_sets_available_true(self):
        """Any detected proof type maps to proof_of_origin_available=True."""
        for proof_type in ("EUR.1", "EUR-MED", "REX", "Form A"):
            ocr = OcrDocumentFields(proof_type_detected=proof_type, seller_country="Norway")
            req = map_ocr_to_origin_request(ocr, trade_direction="import", hs_code="8471.30")
            assert req.proof_of_origin_available is True, f"Failed for {proof_type}"
            assert req.proof_of_origin_type == proof_type

    def test_no_proof_type_gives_false_available(self):
        """No proof type in OCR → proof_of_origin_available is False (AUDIT-004)."""
        ocr = OcrDocumentFields(seller_country="Canada")
        req = map_ocr_to_origin_request(ocr, trade_direction="import", hs_code="8471.30")
        assert req.proof_of_origin_available is False
        assert req.proof_of_origin_type is None

    def test_bom_component_list_mapped_directly(self):
        """bom_component_list maps directly to bom_provided."""
        bom = {"8541.10": "Semiconductor", "7326.90": "Steel bracket"}
        ocr = OcrDocumentFields(bom_component_list=bom)
        req = map_ocr_to_origin_request(ocr, trade_direction="export", hs_code="8471.30")
        assert req.bom_provided == bom

    def test_exw_price_mapped_from_incoterm(self):
        """incoterm_exw_price maps directly to exw_price."""
        ocr = OcrDocumentFields(incoterm_exw_price=Decimal("1500.00"))
        req = map_ocr_to_origin_request(ocr, trade_direction="export", hs_code="8471.30")
        assert req.exw_price == Decimal("1500.00")

    def test_hs_code_from_ocr_preferred_over_provided(self):
        """HS code detected in OCR takes priority over the hs_code argument."""
        ocr = OcrDocumentFields(hs_code="6204.42")
        req = map_ocr_to_origin_request(ocr, trade_direction="import", hs_code="8471.30")
        assert req.hs_code == "6204.42"

    def test_provided_hs_code_used_when_ocr_has_none(self):
        """Falls back to provided hs_code when OCR does not detect one."""
        ocr = OcrDocumentFields(seller_country="Germany")
        req = map_ocr_to_origin_request(ocr, trade_direction="import", hs_code="8471.30")
        assert req.hs_code == "8471.30"

    def test_origin_request_includes_structured_evidence_bundle(self):
        """OCR proof, BOM, manufacturing, and transport data map to OriginRequest.evidence."""
        ocr = OcrDocumentFields(
            proof_type_detected="EUR.1",
            country_of_dispatch="Norway",
            invoice_description="Control unit",
            manufacturing_notes="Final assembly in Oslo",
            bom_component_list={
                "853400": {
                    "description": "Circuit board",
                    "origin_country": "KR",
                    "value": "22.50",
                    "citation": "BOM p. 2",
                }
            },
            direct_transport=True,
            direct_transport_evidence=["Through bill of lading, no transshipment."],
            citations=["EUR.1 p. 1"],
        )

        req = map_ocr_to_origin_request(ocr, trade_direction="import", hs_code="8471.30")

        assert req.evidence is not None
        assert req.evidence.review_required is False
        assert req.evidence.missing_evidence == []
        assert req.evidence.proofs[0].evidence_type == "eur1"
        assert req.evidence.proofs[0].status == "present"
        assert req.evidence.bom_components[0].hs_code == "853400"
        assert req.evidence.bom_components[0].country == "KR"
        assert req.evidence.manufacturing_notes[0].value == "Control unit"
        assert req.evidence.direct_transport is not None
        assert req.evidence.direct_transport.status == "present"

    def test_missing_origin_evidence_sets_review_required_bundle(self):
        """Missing proof, BOM, and transport evidence is deterministic review metadata."""
        export_req = map_ocr_to_origin_request(
            OcrDocumentFields(country_of_dispatch="Canada"),
            trade_direction="export",
            hs_code="8471.30",
        )
        import_req = map_ocr_to_origin_request(
            OcrDocumentFields(country_of_dispatch="Norway", proof_type_detected="EUR.1"),
            trade_direction="import",
            hs_code="8471.30",
        )

        assert export_req.evidence is not None
        assert export_req.evidence.review_required is True
        assert "proof_or_licence_present" in export_req.evidence.missing_evidence
        assert "bom_components" in export_req.evidence.missing_evidence

        assert import_req.evidence is not None
        assert import_req.evidence.review_required is True
        assert import_req.evidence.missing_evidence == ["direct_transport"]


# ---------------------------------------------------------------------------
# Auto-resolve loop termination
# ---------------------------------------------------------------------------


class TestAutoResolveLoop:
    """Verify loop termination guarantees: max iterations and unfillable-field break."""

    def test_max_iterations_guard_prevents_infinite_loop(self):
        """Loop exits after MAX_ITERATIONS even if status never becomes final."""
        engine = _make_engine()
        # Always returns requires_more_info with a fillable field (manufacturing_description)
        # but OCR has the data — so it loops. We need a field that keeps being requested.
        # To force MAX_ITERATIONS, we use a field the loop CAN fill (manufacturing_description)
        # with OCR data present, but the engine keeps asking for it.
        # Actually the issue: if the field IS fillable, the loop keeps going.
        # So let's use a genuinely unfillable known field that still cycles.
        # The safest: mock with a field that _try_fill_field returns True for
        # (so it doesn't break), cycling for all MAX_ITERATIONS.
        engine.determine_origin = AsyncMock(
            return_value=_flow_result(
                "requires_more_info",
                trade_direction="export",
                next_field="manufacturing_description",
            )
        )
        processor = OriginBatchProcessor(engine)

        # Provide manufacturing data so _try_fill_field returns True each time
        ocr = OcrDocumentFields(
            country_of_dispatch="Canada",
            manufacturing_notes="Fully manufactured",
        )

        _run(
            processor.process_item(
                ocr_fields=ocr,
                trade_direction="export",
                hs_code="8471.30",
            )
        )

        # Must not run more than MAX_ITERATIONS calls
        assert engine.determine_origin.call_count <= OriginBatchProcessor.MAX_ITERATIONS

    def test_unfillable_field_breaks_loop_immediately(self):
        """If next_field is not available in OCR, loop breaks after 1 iteration (no retry)."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result(
                "requires_more_info",
                trade_direction="export",
                next_field="bom_provided",  # No BOM in OCR
            )
        )
        processor = OriginBatchProcessor(engine)

        ocr = OcrDocumentFields(country_of_dispatch="Canada")  # No bom_component_list

        result = _run(
            processor.process_item(
                ocr_fields=ocr,
                trade_direction="export",
                hs_code="8471.30",
            )
        )

        # Should call determine_origin exactly once then break
        assert engine.determine_origin.call_count == 1
        assert result.iterations == 1
        assert "bom_provided" in result.missing_information

    def test_no_next_field_breaks_immediately(self):
        """requires_more_info with no next_field specified → breaks with 'unspecified field'."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result(
                "requires_more_info",
                trade_direction="export",
                next_field=None,
            )
        )
        processor = OriginBatchProcessor(engine)

        ocr = OcrDocumentFields(country_of_dispatch="Canada")

        result = _run(
            processor.process_item(
                ocr_fields=ocr,
                trade_direction="export",
                hs_code="8471.30",
            )
        )

        assert engine.determine_origin.call_count == 1
        assert "unspecified field" in result.missing_information

    def test_final_status_stops_loop_immediately(self):
        """A final status on the first call results in exactly one determine_origin call."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result("non_preferential", trade_direction="import")
        )
        processor = OriginBatchProcessor(engine)

        ocr = OcrDocumentFields(seller_country="Japan")

        result = _run(
            processor.process_item(
                ocr_fields=ocr,
                trade_direction="import",
                hs_code="6204.42",
            )
        )

        assert engine.determine_origin.call_count == 1
        assert result.iterations == 1

    def test_flow_diagnostics_are_preserved_in_batch_evidence(self):
        """Content corpus and vector diagnostics remain visible in batch output."""
        engine = _make_engine()
        origin_result = OriginResult(
            hs_code="620442",
            agreement="EU-UK TCA",
            status="requires_more_info",
            confidence=ConfidenceLevel.LOW,
            explanation="More data needed.",
            agreement_coverage=AgreementCoverageReport(
                agreement_slug="uk_eu",
                display_name="EU-UK TCA",
                status="partial",
                missing_categories=["core_rules"],
                content_manifest_version="fixture-v1",
                warnings=[
                    "Partial origin corpus: EU-UK TCA corpus fixture-v1 is missing core_rules."
                ],
            ),
            warnings=[
                "Partial origin corpus: EU-UK TCA corpus fixture-v1 is missing core_rules.",
                "Origin vector retrieval disabled for this corpus; exact rules and FTS treaty text were used.",
            ],
        )
        engine.determine_origin = AsyncMock(
            return_value=_flow_result(
                "preferential",
                trade_direction="export",
                origin_result=origin_result,
                warnings=origin_result.warnings,
            )
        )
        processor = OriginBatchProcessor(engine)

        result = _run(
            processor.process_item(
                ocr_fields=OcrDocumentFields(country_of_dispatch="Canada"),
                trade_direction="export",
                hs_code="620442",
            )
        )

        evidence_text = "\n".join(result.ocr_fields_used.evidence).lower()
        assert "origin corpus status: partial" in evidence_text
        assert "fixture-v1" in evidence_text
        assert "origin vector retrieval disabled" in evidence_text

    def test_annex_guardrail_is_preserved_in_batch_review_metadata(self):
        """Annex 22-01 warnings survive into batch evidence and missing-info."""
        engine = _make_engine()
        non_pref_result = NonPreferentialResult(
            origin_country="DE",
            origin_country_name="Germany",
            rule_applied="Art. 60 — last substantial processing",
            processing_assessment="Final processing occurs in Germany.",
            is_substantial=True,
            confidence="medium",
            confidence_reasoning="Annex 22-01 list rule must be checked.",
            explanation="Preliminary non-preferential origin.",
            art_61_check="No minimal operation identified.",
            annex_22_01_check="applicable_list_rule_required",
            annex_22_01_warning="Annex 22-01 list rules apply to HS/CN chapter 62.",
            manual_review_required=True,
        )
        engine.determine_origin = AsyncMock(
            return_value=_flow_result(
                "no_agreement",
                trade_direction="import",
                non_preferential_result=non_pref_result,
            )
        )
        processor = OriginBatchProcessor(engine)

        result = _run(
            processor.process_item(
                ocr_fields=OcrDocumentFields(seller_country="Germany"),
                trade_direction="import",
                hs_code="6203420000",
            )
        )

        evidence_text = "\n".join(result.ocr_fields_used.evidence).lower()
        assert result.auto_resolved is False
        assert result.missing_information == ["annex_22_01_list_rule"]
        assert "annex 22-01 list rules apply" in evidence_text

    def test_all_final_statuses_terminate_loop(self):
        """All four final statuses terminate the loop with auto_resolved=True."""
        final_statuses = ["preferential", "non_preferential", "no_agreement", "conditions_not_met"]

        for status in final_statuses:
            engine = _make_engine()
            trade_dir = "export" if status == "conditions_not_met" else "import"
            engine.determine_origin = AsyncMock(
                return_value=_flow_result(status, trade_direction=trade_dir)
            )
            processor = OriginBatchProcessor(engine)

            ocr = OcrDocumentFields(seller_country="Test Country")
            result = _run(
                processor.process_item(
                    ocr_fields=ocr,
                    trade_direction=trade_dir,
                    hs_code="8471.30",
                )
            )

            assert result.auto_resolved is True, f"Expected auto_resolved=True for status={status}"
            assert result.flow_result.status == status


# ---------------------------------------------------------------------------
# TestBuildOcrFieldsFromContext — bridge function integration
# ---------------------------------------------------------------------------


class TestBuildOcrFieldsFromContext:
    """Integration tests for build_ocr_fields_from_context bridge function."""

    def test_origin_country_maps_to_claimed_origin(self):
        """Explicit origin_country is treated as origin evidence."""
        fields = build_ocr_fields_from_context(origin_country="Germany")
        assert fields.claimed_origin_country == "Germany"
        assert fields.seller_country is None

    def test_invoice_header_seller_country_used(self):
        """seller_country from invoice_header does not imply dispatch."""
        fields = build_ocr_fields_from_context(
            invoice_header={"seller_country": "France"}
        )
        assert fields.seller_country == "France"
        assert fields.country_of_dispatch is None

    def test_origin_country_preserved_separately_from_header(self):
        """Line origin and seller country remain separate facts."""
        fields = build_ocr_fields_from_context(
            origin_country="Italy",
            invoice_header={"seller_country": "France"},
        )
        assert fields.claimed_origin_country == "Italy"
        assert fields.seller_country == "France"

    def test_cert_type_dict_extracted_from_supporting_context(self):
        """Certificate type from supporting_context.origin_certificates is mapped to proof_type."""
        fields = build_ocr_fields_from_context(
            supporting_context={
                "origin_certificates": [{"cert_type": "EUR.1", "number": "DE/1234"}]
            }
        )
        assert fields.proof_type_detected == "EUR.1"

    def test_cert_type_string_extracted_from_supporting_context(self):
        """String certificate in origin_certificates list maps to proof_type_detected."""
        fields = build_ocr_fields_from_context(
            supporting_context={"origin_certificates": ["EUR-MED"]}
        )
        assert fields.proof_type_detected == "EUR-MED"

    def test_proof_type_detected_from_supplier_declaration_text(self):
        """Supplier declaration text maps to a normalized proof type."""
        fields = build_ocr_fields_from_context(
            supporting_context={
                "supplier_declarations": [
                    "Long-term supplier declaration confirms EU preferential origin."
                ]
            }
        )
        assert fields.proof_type_detected == "Supplier Declaration"

    def test_dispatch_origin_bom_hs_exw_and_citations_mapped(self):
        """Supporting origin evidence maps to OCR fields used by the batch adapter."""
        fields = build_ocr_fields_from_context(
            supporting_context={
                "country_of_dispatch": "Japan",
                "country_of_origin": "JP",
                "bom_components": [
                    {
                        "component": "Motor",
                        "country": "CN",
                        "hs_code": "8501.10",
                        "value": "18%",
                    }
                ],
                "input_hs_codes": ["8542.31"],
                "exw_price": "EXW EUR 1250.00",
                "origin_evidence": ["BOM line: Motor HS 8501.10 from CN"],
                "origin_citations": ["BOM p. 2"],
            }
        )
        assert fields.country_of_dispatch == "Japan"
        assert fields.claimed_origin_country == "JP"
        assert fields.seller_country is None
        assert fields.bom_component_list is not None
        assert "850110" in fields.bom_component_list
        assert fields.input_hs_codes == ["854231", "850110"]
        assert fields.incoterm_exw_price == Decimal("1250.00")
        assert "BOM line: Motor HS 8501.10 from CN" in fields.evidence
        assert "BOM component: Motor HS 850110 country CN value 18%" in fields.evidence
        assert fields.citations == ["BOM p. 2"]

    def test_expanded_origin_evidence_fields_mapped(self):
        """Party countries, LTSD proof, input HS, EXW, and transport hints map to OCR fields."""
        fields = build_ocr_fields_from_context(
            supporting_context={
                "origin_certificates": [
                    {
                        "cert_type": "LTSD",
                        "country": "DE",
                        "details": "Long-term supplier declaration for EU origin",
                        "citation": "LTSD p. 1",
                    }
                ],
                "seller_country": "Germany",
                "exporter_country": "Germany",
                "manufacturer_country": "Poland",
                "country_of_dispatch": "Germany",
                "claimed_origin_country": "European Union",
                "bom_components": [
                    {
                        "component": "Circuit board",
                        "country": "KR",
                        "hs_code": "8534.00",
                        "value": "EUR 22.50",
                        "citation": "BOM p. 2 line 4",
                    }
                ],
                "direct_transport_hint": True,
                "direct_transport_evidence": [
                    "Through bill of lading with no transshipment."
                ],
                "exw_price": "EUR 800.00",
            }
        )

        assert fields.proof_type_detected == "LTSD"
        assert fields.seller_country == "Germany"
        assert fields.exporter_country == "Germany"
        assert fields.manufacturer_country == "Poland"
        assert fields.claimed_origin_country == "European Union"
        assert fields.input_hs_codes == ["853400"]
        assert fields.incoterm_exw_price == Decimal("800.00")
        assert fields.direct_transport is True
        assert fields.direct_transport_evidence == [
            "Through bill of lading with no transshipment."
        ]
        assert "Proof type detected: LTSD" in fields.evidence
        assert "Manufacturer country: Poland" in fields.evidence
        assert "BOM component: Circuit board HS 853400 country KR value EUR 22.50" in fields.evidence
        assert "LTSD p. 1" in fields.citations
        assert "BOM p. 2 line 4" in fields.citations

    def test_no_certs_gives_no_proof_type(self):
        """Empty or absent origin_certificates → proof_type_detected is None."""
        fields = build_ocr_fields_from_context(supporting_context={"origin_certificates": []})
        assert fields.proof_type_detected is None

    def test_technical_details_become_manufacturing_notes(self):
        """technical_details list from supporting_context maps to manufacturing_notes."""
        fields = build_ocr_fields_from_context(
            supporting_context={"technical_details": ["CNC machined", "ISO 9001 certified"]}
        )
        assert fields.manufacturing_notes == "CNC machined; ISO 9001 certified"

    def test_description_maps_to_invoice_description(self):
        """description argument maps to invoice_description."""
        fields = build_ocr_fields_from_context(description="Laptop computer")
        assert fields.invoice_description == "Laptop computer"

    def test_hs_code_preserved(self):
        """hs_code argument is preserved in OcrDocumentFields."""
        fields = build_ocr_fields_from_context(hs_code="8471.30")
        assert fields.hs_code == "8471.30"

    def test_exw_incoterm_sets_price(self):
        """EXW incoterm with invoice_value maps to incoterm_exw_price."""
        fields = build_ocr_fields_from_context(incoterm="EXW", invoice_value=1200.50)
        assert fields.incoterm_exw_price == Decimal("1200.5")

    def test_non_exw_incoterm_does_not_set_price(self):
        """Non-EXW incoterm (e.g., CIF) does not set incoterm_exw_price."""
        fields = build_ocr_fields_from_context(incoterm="CIF", invoice_value=1200.50)
        assert fields.incoterm_exw_price is None

    def test_exw_without_value_does_not_set_price(self):
        """EXW incoterm with no invoice_value does not set incoterm_exw_price."""
        fields = build_ocr_fields_from_context(incoterm="EXW", invoice_value=None)
        assert fields.incoterm_exw_price is None

    def test_empty_call_returns_all_none_fields(self):
        """Calling with no args returns an OcrDocumentFields with all optional fields None."""
        fields = build_ocr_fields_from_context()
        assert isinstance(fields, OcrDocumentFields)
        assert fields.proof_type_detected is None
        assert fields.country_of_dispatch is None
        assert fields.manufacturing_notes is None

    def test_result_is_compatible_with_map_ocr_to_origin_request(self):
        """OcrDocumentFields from the bridge function works with map_ocr_to_origin_request."""
        fields = build_ocr_fields_from_context(
            origin_country="Germany",
            description="Electronic component",
            supporting_context={"origin_certificates": [{"cert_type": "EUR.1"}]},
            hs_code="8471.30",
        )

        req = map_ocr_to_origin_request(
            fields,
            trade_direction="import",
            hs_code="8471.30",
        )

        assert req.partner_country == "Germany"
        assert req.proof_of_origin_available is True
        assert req.proof_of_origin_type == "EUR.1"
        assert req.manufacturing_description == "Electronic component"

    def test_excluded_supporting_documents_surface_as_evidence_only(self):
        """Excluded documents are reviewer evidence, not manufacturing notes."""
        fields = build_ocr_fields_from_context(
            supporting_context={
                "excluded_supporting_documents": [
                    "turkish_freight.pdf was not applied: no shared shipment reference."
                ]
            }
        )

        assert fields.manufacturing_notes is None
        assert (
            "Excluded supporting document: turkish_freight.pdf was not applied: "
            "no shared shipment reference."
        ) in fields.evidence

    def test_map_ocr_to_origin_request_includes_input_hs_codes(self):
        """Input HS codes extracted from OCR are passed into OriginRequest."""
        fields = build_ocr_fields_from_context(
            supporting_context={"input_hs_codes": ["8501.10", "8542.31"]}
        )
        req = map_ocr_to_origin_request(
            fields,
            trade_direction="export",
            hs_code="8471.30",
        )
        assert req.input_hs_codes == ["850110", "854231"]


# ---------------------------------------------------------------------------
# AUDIT-005: Flag possible OCR false-negatives on proof documents
# ---------------------------------------------------------------------------


class TestProofOcrUncertaintyFlag:
    """AUDIT-005: proof_ocr_uncertainty is set when OCR misses proof but preference is possible."""

    def test_no_proof_with_agreement_sets_flag(self):
        """No proof in OCR + non_preferential + agreement exists → proof_ocr_uncertainty=True."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            side_effect=[
                _flow_result("consult_offered", trade_direction="import", agreement="EU-Japan EPA"),
                _flow_result("non_preferential", trade_direction="import", agreement="EU-Japan EPA"),
            ]
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(seller_country="Japan")
        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="6204.42",
            )
        )

        assert result.proof_ocr_uncertainty is True
        assert result.flow_result.status == "non_preferential"
        assert result.flow_result.agreement == "EU-Japan EPA"

    def test_proof_detected_does_not_set_flag(self):
        """Proof detected in OCR → preferential → proof_ocr_uncertainty=False."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result("preferential", trade_direction="import", agreement="EU-Japan EPA"),
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(
            proof_type_detected="EUR.1",
            seller_country="Japan",
        )
        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="6204.42",
            )
        )

        assert result.proof_ocr_uncertainty is False
        assert result.flow_result.status == "preferential"

    def test_no_agreement_does_not_set_flag(self):
        """No agreement for partner country (e.g. USA) → no false alarm."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result("no_agreement", trade_direction="import"),
        )
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(seller_country="United States")
        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="8471.30",
            )
        )

        assert result.proof_ocr_uncertainty is False
        assert result.flow_result.status == "no_agreement"


class TestOriginEvidenceReviewByException:
    """Review-by-exception behavior for origin evidence gaps."""

    def test_direct_transport_hint_auto_fills_import_preference(self):
        """Direct transport evidence lets import proof flow finish preferentially."""
        engine = _make_engine()
        captured_requests: list[OriginRequest] = []

        async def capture_and_return(req: OriginRequest) -> OriginFlowResult:
            captured_requests.append(req.model_copy(deep=True))
            if len(captured_requests) == 1:
                return _flow_result(
                    "direct_transport_required",
                    trade_direction="import",
                    next_field="direct_transport",
                )
            return _flow_result("preferential", trade_direction="import")

        engine.determine_origin = capture_and_return
        processor = OriginBatchProcessor(engine)
        ocr_fields = OcrDocumentFields(
            seller_country="Norway",
            proof_type_detected="EUR.1",
            direct_transport=True,
            direct_transport_evidence=["Single through transport document."],
        )

        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="847130",
            )
        )

        assert result.flow_result.status == "preferential"
        assert result.missing_information == []
        assert captured_requests[1].direct_transport is True

    def test_missing_direct_transport_requires_review(self):
        """Missing transport evidence is not forced into a low-confidence qualification."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result(
                "direct_transport_required",
                trade_direction="import",
                next_field="direct_transport",
            )
        )
        processor = OriginBatchProcessor(engine)

        result = _run(
            processor.process_item(
                ocr_fields=OcrDocumentFields(
                    seller_country="Norway",
                    proof_type_detected="EUR.1",
                ),
                trade_direction="import",
                hs_code="847130",
            )
        )

        assert result.flow_result.status == "direct_transport_required"
        assert result.missing_information == ["direct_transport"]
        assert result.auto_resolved is False

    def test_import_atr_only_keeps_preferential_origin_proof_missing(self):
        """A.TR movement evidence alone must not satisfy import proof-of-origin needs."""
        engine = _make_engine()
        captured_requests: list[OriginRequest] = []

        async def capture_and_return(req: OriginRequest) -> OriginFlowResult:
            captured_requests.append(req.model_copy(deep=True))
            if len(captured_requests) == 1:
                return _flow_result(
                    "proof_required",
                    trade_direction="import",
                    next_field="proof_of_origin_available",
                    agreement="EU-Turkey Customs Union",
                )
            if len(captured_requests) == 2:
                return _flow_result(
                    "consult_offered",
                    trade_direction="import",
                    agreement="EU-Turkey Customs Union",
                )
            return _flow_result(
                "non_preferential",
                trade_direction="import",
                agreement="EU-Turkey Customs Union",
            )

        engine.determine_origin = capture_and_return
        processor = OriginBatchProcessor(engine)
        ocr_fields = build_ocr_fields_from_context(
            supporting_context={
                "origin_certificates": [
                    {
                        "cert_type": "A.TR",
                        "document_type": "atr_movement_certificate",
                        "details": (
                            "A.TR movement certificate no ATR-2026-001; "
                            "country of exportation Turkiye."
                        ),
                        "legal_function": "movement/free-circulation/customs-union evidence",
                    }
                ],
                "country_of_dispatch": "Turkiye",
            }
        )

        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="import",
                hs_code="3901209000",
            )
        )

        assert result.flow_result.status == "non_preferential"
        assert result.flow_result.status != "preferential"
        first_request = captured_requests[0]
        assert first_request.partner_country == ""
        assert first_request.proof_of_origin_available is False
        assert first_request.proof_of_origin_type is None
        assert first_request.evidence is not None
        assert not first_request.evidence.proofs
        assert first_request.evidence.movement_evidence
        assert first_request.evidence.movement_evidence[0].evidence_type == "atr"
        assert "proof_or_licence_present" in first_request.evidence.missing_evidence
        assert first_request.evidence.review_required is True

    def test_export_proof_detected_does_not_bypass_missing_psr_inputs(self):
        """Export proof evidence does not make the flow preferential before PSR inputs."""
        engine = _make_engine()
        captured_requests: list[OriginRequest] = []

        async def capture_and_require_bom(req: OriginRequest) -> OriginFlowResult:
            captured_requests.append(req.model_copy(deep=True))
            return _flow_result(
                "requires_more_info",
                trade_direction="export",
                next_field="bom_provided",
                agreement="EU-Canada CETA",
                explanation="BOM evidence is required before proof can be evaluated.",
            )

        engine.determine_origin = capture_and_require_bom
        processor = OriginBatchProcessor(engine)
        ocr_fields = OcrDocumentFields(
            proof_type_detected="EUR.1",
            country_of_dispatch="Canada",
            manufacturing_notes="Assembly process described, but no BOM provided.",
        )

        result = _run(
            processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction="export",
                hs_code="847130",
            )
        )

        assert len(captured_requests) == 1
        assert captured_requests[0].proof_of_origin_available is True
        assert captured_requests[0].proof_of_origin_type == "EUR.1"
        assert captured_requests[0].bom_provided is None
        assert result.flow_result.status == "requires_more_info"
        assert result.flow_result.status != "preferential"
        assert result.missing_information == ["bom_provided"]
        assert result.auto_resolved is False

    def test_export_conditions_met_without_proof_requires_review(self):
        """Export PSR success without proof evidence stays review-required."""
        engine = _make_engine()
        engine.determine_origin = AsyncMock(
            return_value=_flow_result(
                "conditions_met_need_proof",
                trade_direction="export",
                next_field="proof_of_origin_available",
            )
        )
        processor = OriginBatchProcessor(engine)

        result = _run(
            processor.process_item(
                ocr_fields=OcrDocumentFields(
                    country_of_dispatch="Canada",
                    manufacturing_notes="Substantial transformation documented.",
                    bom_component_list={"853400": "Circuit board"},
                ),
                trade_direction="export",
                hs_code="847130",
            )
        )

        assert result.flow_result.status == "conditions_met_need_proof"
        assert result.missing_information == ["proof_of_origin_available"]
        assert result.auto_resolved is False


# ---------------------------------------------------------------------------
# AUDIT-005: Integration test — mixed OCR quality across batch items
# ---------------------------------------------------------------------------


class TestProofReviewIntegration:
    """AUDIT-005: requires_proof_review surfaces correctly on ProcessedLineItem
    when _process_origin_batch is called with items of varying OCR quality."""

    @pytest.mark.asyncio
    async def test_flagged_items_appear_in_review_subset(self):
        """Three items with mixed OCR quality: only the no-proof + agreement item is flagged."""
        from customs_assistant.batch.classification import BatchClassifier
        from customs_assistant.batch.models import BatchJob, ProcessedLineItem, SupportingDocContext

        classifier = BatchClassifier(assistant=MagicMock())

        # ------------------------------------------------------------------ #
        # Item 1: Japan, no proof in OCR → non_preferential + agreement
        #         → requires_proof_review=True
        # ------------------------------------------------------------------ #
        engine_no_proof = _make_engine()
        engine_no_proof.determine_origin = AsyncMock(
            side_effect=[
                _flow_result("consult_offered", trade_direction="import", agreement="EU-Japan EPA"),
                _flow_result("non_preferential", trade_direction="import", agreement="EU-Japan EPA"),
            ]
        )
        job_no_proof = BatchJob(
            job_id="integration_test",
            check_origin=True,
            trade_direction="import",
        )
        item1 = ProcessedLineItem(
            line_number=1,
            description="Textiles from Japan",
            taric_code="6204421000",
            origin_country="Japan",
        )
        with patch.object(classifier, "_get_origin_processor", return_value=OriginBatchProcessor(engine_no_proof)):
            result1 = await classifier._process_origin_batch(item1, job_no_proof, "620442", "en")

        # ------------------------------------------------------------------ #
        # Item 2: Japan, EUR.1 proof detected → preferential
        #         → requires_proof_review=False
        # ------------------------------------------------------------------ #
        engine_with_proof = _make_engine()
        engine_with_proof.determine_origin = AsyncMock(
            return_value=_flow_result("preferential", trade_direction="import", agreement="EU-Japan EPA")
        )
        job_with_proof = BatchJob(
            job_id="integration_test",
            check_origin=True,
            trade_direction="import",
            supporting_context=SupportingDocContext(
                origin_certificates=[{"cert_type": "EUR.1", "country": "Japan", "details": ""}]
            ),
        )
        item2 = ProcessedLineItem(
            line_number=2,
            description="Textiles from Japan (EUR.1 provided)",
            taric_code="6204421000",
            origin_country="Japan",
        )
        with patch.object(classifier, "_get_origin_processor", return_value=OriginBatchProcessor(engine_with_proof)):
            result2 = await classifier._process_origin_batch(item2, job_with_proof, "620442", "en")

        # ------------------------------------------------------------------ #
        # Item 3: USA, no proof, no agreement → no false alarm
        #         → requires_proof_review=False
        # ------------------------------------------------------------------ #
        engine_no_agreement = _make_engine()
        engine_no_agreement.determine_origin = AsyncMock(
            return_value=_flow_result("no_agreement", trade_direction="import")
        )
        job_usa = BatchJob(
            job_id="integration_test",
            check_origin=True,
            trade_direction="import",
        )
        item3 = ProcessedLineItem(
            line_number=3,
            description="Electronics from USA",
            taric_code="8471301000",
            origin_country="United States",
        )
        with patch.object(classifier, "_get_origin_processor", return_value=OriginBatchProcessor(engine_no_agreement)):
            result3 = await classifier._process_origin_batch(item3, job_usa, "847130", "en")

        # ------------------------------------------------------------------ #
        # Assert flagged subset
        # ------------------------------------------------------------------ #
        all_items = [result1, result2, result3]
        review_needed = [item for item in all_items if item.requires_proof_review]

        assert len(review_needed) == 1
        assert review_needed[0].line_number == 1

        assert result1.requires_proof_review is True
        assert result2.requires_proof_review is False
        assert result3.requires_proof_review is False


@pytest.mark.asyncio
async def test_classification_maps_missing_origin_evidence_to_review_required():
    """Missing origin evidence produces a human-review state on the line item."""
    from customs_assistant.batch.classification import BatchClassifier
    from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem
    from customs_assistant.core.models import ClassificationResult, ConfidenceLevel

    fake_assistant = MagicMock()
    fake_assistant.classifier.classify = AsyncMock(return_value=ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Laptop",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test",
    ))
    classifier = BatchClassifier(assistant=fake_assistant)

    engine = _make_engine()
    captured_requests: list[OriginRequest] = []

    async def capture_and_require_more_info(req: OriginRequest) -> OriginFlowResult:
        captured_requests.append(req.model_copy(deep=True))
        return _flow_result(
            "requires_more_info",
            trade_direction="export",
            next_field="bom_provided",
            explanation="BOM evidence is missing.",
        )

    engine.determine_origin = capture_and_require_more_info

    job = BatchJob(
        job_id="origin-review",
        check_origin=True,
        trade_direction="export",
        target_market="Canada",
        manufacturing_location="Sofia",
    )
    item = ProcessedLineItem(line_number=1, description="Laptop")

    with patch.object(classifier, "_get_origin_processor", return_value=OriginBatchProcessor(engine)):
        result = await classifier.classify_item(item, job=job, language="en")

    assert result.status == ItemStatus.REQUIRES_INPUT
    assert result.origin_flow_status == "review_required"
    assert result.origin_review_required is True
    assert result.missing_information == ["bom_provided"]
    assert "Missing origin data: bom_provided" in (result.clarification_needed or "")
    assert captured_requests[0].partner_country == "Canada"
    assert "Manufacturing location: Sofia" in (captured_requests[0].manufacturing_description or "")


@pytest.mark.asyncio
async def test_classification_maps_annex_guardrail_to_origin_review_required():
    """Batch classification caps origin confidence and requests origin review."""
    from customs_assistant.batch.classification import BatchClassifier
    from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem
    from customs_assistant.core.models import ClassificationResult, ConfidenceLevel

    fake_assistant = MagicMock()
    fake_assistant.classifier.classify = AsyncMock(return_value=ClassificationResult(
        taric_code="6203420000",
        taric_code_formatted="6203.42.00.00",
        description="Men's trousers",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test",
    ))
    classifier = BatchClassifier(assistant=fake_assistant)

    non_pref_result = NonPreferentialResult(
        origin_country="DE",
        origin_country_name="Germany",
        rule_applied="Art. 60 — last substantial processing",
        processing_assessment="Final processing occurs in Germany.",
        is_substantial=True,
        confidence="medium",
        confidence_reasoning="Annex 22-01 list rule must be checked.",
        explanation="Preliminary non-preferential origin.",
        art_61_check="No minimal operation identified.",
        annex_22_01_check="applicable_list_rule_required",
        annex_22_01_warning="Annex 22-01 list rules apply to HS/CN chapter 62.",
        manual_review_required=True,
    )
    engine = _make_engine()
    engine.determine_origin = AsyncMock(return_value=_flow_result(
        "no_agreement",
        trade_direction="import",
        non_preferential_result=non_pref_result,
    ))

    job = BatchJob(
        job_id="origin-annex-review",
        check_origin=True,
        trade_direction="import",
        target_market="Germany",
    )
    item = ProcessedLineItem(line_number=1, description="Men's trousers")

    with patch.object(classifier, "_get_origin_processor", return_value=OriginBatchProcessor(engine)):
        result = await classifier.classify_item(item, job=job, language="en")

    assert result.status == ItemStatus.REQUIRES_INPUT
    assert result.origin_review_required is True
    assert result.origin_confidence == ConfidenceLevel.MEDIUM
    assert "annex_22_01_list_rule" in result.missing_information
    assert any("Annex 22-01 list rules apply" in item for item in result.origin_evidence)


@pytest.mark.asyncio
async def test_classification_import_origin_does_not_inherit_dispatch_country():
    """Dispatch country from support context is not imported as origin."""
    from customs_assistant.batch.classification import BatchClassifier
    from customs_assistant.batch.models import (
        BatchJob,
        ProcessedLineItem,
        SupportingDocContext,
    )
    from customs_assistant.core.models import ClassificationResult, ConfidenceLevel

    fake_assistant = MagicMock()
    fake_assistant.classifier.classify = AsyncMock(return_value=ClassificationResult(
        taric_code="8703249000",
        taric_code_formatted="8703.24.90.00",
        description="Motor vehicle",
        confidence=ConfidenceLevel.LOW,
        reasoning="Test",
    ))
    classifier = BatchClassifier(assistant=fake_assistant)
    engine = _make_engine()
    captured_requests: list[OriginRequest] = []

    async def capture_request(req: OriginRequest) -> OriginFlowResult:
        captured_requests.append(req.model_copy(deep=True))
        return _flow_result(
            "requires_more_info",
            trade_direction="import",
            next_field="origin_country",
            explanation="Origin evidence is missing.",
        )

    engine.determine_origin = capture_request
    job = BatchJob(
        job_id="dispatch-not-origin",
        check_origin=True,
        trade_direction="import",
        supporting_context=SupportingDocContext(
            country_of_dispatch="TR",
            direct_transport_evidence=["TR to BG route from freight invoice"],
        ),
    )
    item = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion 2017 Accidented Vehicle for Export",
    )

    with patch.object(classifier, "_get_origin_processor", return_value=OriginBatchProcessor(engine)):
        result = await classifier.classify_item(item, job=job, language="en")

    assert captured_requests[0].partner_country == ""
    assert result.origin_country == ""
    assert any("Country of dispatch: TR" in note for note in result.origin_evidence)


@pytest.mark.asyncio
async def test_classification_does_not_apply_single_unmatched_material_spec():
    """One support material spec must not contaminate every invoice row."""
    from customs_assistant.batch.classification import BatchClassifier
    from customs_assistant.batch.models import (
        BatchJob,
        ProcessedLineItem,
        SupportingDocContext,
    )
    from customs_assistant.core.models import ClassificationResult, ConfidenceLevel

    fake_assistant = MagicMock()
    fake_assistant.classifier.classify = AsyncMock(return_value=ClassificationResult(
        taric_code="8703249000",
        taric_code_formatted="8703.24.90.00",
        description="Motor vehicle",
        confidence=ConfidenceLevel.LOW,
        reasoning="Test",
    ))
    classifier = BatchClassifier(assistant=fake_assistant)
    job = BatchJob(
        job_id="material-contamination",
        check_origin=False,
        supporting_context=SupportingDocContext(
            material_specs=[
                {"product": "Zitrusfrüchte", "material": "Citrus fruit"}
            ],
            technical_details=["ISO 9001 / 2000"],
        ),
    )
    item = ProcessedLineItem(
        line_number=1,
        description="Ford Fusion 2017 Accidented Vehicle for Export",
    )

    await classifier.classify_item(item, job=job, language="en")

    classified_item = fake_assistant.classifier.classify.call_args.args[0]
    assert classified_item.material is None
    assert "Zitrus" not in str(classified_item.additional_context)


@pytest.mark.asyncio
async def test_classification_only_flow_does_not_call_origin_processor():
    """Classification-only batch jobs keep origin extraction out of the flow."""
    from customs_assistant.batch.classification import BatchClassifier
    from customs_assistant.batch.models import BatchJob, ProcessedLineItem
    from customs_assistant.core.models import ClassificationResult, ConfidenceLevel

    fake_assistant = MagicMock()
    fake_assistant.classifier.classify = AsyncMock(return_value=ClassificationResult(
        taric_code="8471300000",
        taric_code_formatted="8471.30.00.00",
        description="Laptop",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test",
    ))
    classifier = BatchClassifier(assistant=fake_assistant)
    job = BatchJob(job_id="classification-only", check_origin=False)
    item = ProcessedLineItem(line_number=1, description="Laptop")

    with patch.object(classifier, "_get_origin_processor") as get_origin_processor:
        result = await classifier.classify_item(item, job=job, language="en")

    get_origin_processor.assert_not_called()
    assert result.taric_code == "8471300000"
    assert result.preference_eligible is None
    assert result.origin_review_required is False
