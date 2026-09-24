"""Regressions from the nine-document local Scan run; no provider calls."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.pages.batch_flow.routes import _seed_scan_file_types
from customs_assistant.core.extraction_profiles import (
    LEGACY_EXTRACTION_PROFILE,
    MISTRAL_LUNA_V1_EXTRACTION_PROFILE,
)


def test_fresh_triage_replaces_stale_automatic_cookie_labels() -> None:
    session = {"flow_scan_file_types": {"1": "bill_of_lading", "2": "service_invoice"}}
    rows = ((2, "packing.pdf", "completed", False), (1, "invoice.pdf", "completed", True))
    assert _seed_scan_file_types(
        session, rows, triage_types={1: "commercial_invoice", 2: "packing_list"},
    ) == {1: "commercial_invoice", 2: "packing_list"}


def test_durable_manual_choice_wins_over_fresh_triage() -> None:
    assert _seed_scan_file_types(
        {}, ((1, "invoice.pdf", "completed", False),),
        triage_types={1: "commercial_invoice"}, review_state_types={1: "other"},
    ) == {1: "other"}


def test_secondary_commercial_invoice_keeps_type_and_supporting_role() -> None:
    import app.main as app_main

    fields = app_main._flow_scan_review_state_fields(
        SimpleNamespace(is_primary=False), "commercial_invoice",
    )
    assert fields["field_document_type"] == "commercial_invoice"
    assert fields["field_document_role"] == "supporting_valuation"


def test_retry_identity_changes_with_extraction_profile(monkeypatch) -> None:
    import app.main as app_main

    config = SimpleNamespace(active_extraction_profile=LEGACY_EXTRACTION_PROFILE)
    monkeypatch.setattr(app_main, "get_config", lambda: config)
    kwargs = dict(packet_input_hash="a" * 64, origin_config={},
                  regulatory_context=app_main.TaricRegulatoryContext())
    legacy_key = app_main._confirmed_intake_idempotency_key(**kwargs)
    assert app_main._confirmed_intake_idempotency_key(**kwargs) == legacy_key
    config.active_extraction_profile = MISTRAL_LUNA_V1_EXTRACTION_PROFILE
    luna_key = app_main._confirmed_intake_idempotency_key(**kwargs)
    assert luna_key != legacy_key
    assert app_main._confirmed_intake_idempotency_key(**kwargs) == luna_key


@pytest.mark.parametrize("goods_confirmed", [False, True])
def test_type_only_review_draft_is_not_goods_row_approval(monkeypatch, goods_confirmed) -> None:
    import app.main as app_main
    from customs_assistant.batch.document_intelligence.models import DocumentBundle

    row = {"id": 1, "filename": "synthetic.pdf", "content": b"synthetic"}
    reference = SimpleNamespace(draft_id="draft", artifact_id="artifact", base_artifact_id="artifact")
    fields = ("field_goods_candidates_reviewed",) if goods_confirmed else ("field_document_type",)
    draft = SimpleNamespace(confirmed_field_keys=fields)
    monkeypatch.setattr(app_main, "_resolved_primary_batch_file", lambda *_: row)
    monkeypatch.setattr(app_main, "_review_state_from_form", lambda *_: {})
    monkeypatch.setattr(app_main, "_primary_verified_invoice_text", lambda *a, **k: "synthetic")
    monkeypatch.setattr(app_main, "_linked_supporting_verified_text", lambda *a, **k: "")
    monkeypatch.setattr(app_main, "_declaration_lineage_for_files", lambda *_: ())
    monkeypatch.setattr(app_main, "_ocr_review_draft_reference_from_row", lambda *_: reference)
    monkeypatch.setattr(app_main, "_ocr_artifact_reference_from_row", lambda *_: reference)
    monkeypatch.setattr(app_main, "_ocr_review_draft_store", SimpleNamespace(load=lambda *_: draft))
    monkeypatch.setattr(app_main, "_ocr_layout_artifact_store", SimpleNamespace(load=lambda *_: object()))
    projection = Mock(side_effect=ValueError("invalid explicit row review"))
    monkeypatch.setattr(app_main, "build_reviewed_ocr_draft_projection", projection)
    request = SimpleNamespace(files=(row,), form={}, ocr_text="synthetic")
    args = dict(active_file_id=1, shipment_bundle=DocumentBundle(),
                validation_report=app_main.DocumentValidationReport())
    if goods_confirmed:
        with pytest.raises(ValueError, match="invalid explicit row review"):
            app_main._build_finalized_uploaded_invoice(request, **args)
        projection.assert_called_once()
    else:
        invoice = app_main._build_finalized_uploaded_invoice(request, **args)
        assert invoice.reviewed_ocr_draft is None
        assert invoice.reviewed_ocr_rows is None
        projection.assert_not_called()
