from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = REPO_ROOT / "docs"
BG415A_DOCS = (
    DOCS_DIR / "misv_bg415a_draft_export.md",
    DOCS_DIR / "misv_bg415a_field_mapping.md",
    DOCS_DIR / "misv_bg415a_limitations.md",
)
REQUIRED_WARNING = (
    "This file is an unsigned draft generated for review. It has not been "
    "submitted to MISV and is not a customs acceptance or legal clearance "
    "decision."
)


def test_bg415a_docs_reference_validator_command() -> None:
    docs_text = _combined_docs_text()

    assert "python -m customs_assistant.misv.bg415a.xsd_validator --compile-only" in docs_text
    assert "python -m customs_assistant.misv.bg415a.xsd_validator <path-to-bg415a-draft.xml>" in docs_text
    assert "from customs_assistant.misv.bg415a.export_service import" in docs_text
    assert "check_bg415a_draft_export_readiness" in docs_text


def test_bg415a_docs_reference_operator_routes_and_feature_flag() -> None:
    docs_text = _combined_docs_text()
    readme_text = _read_doc(REPO_ROOT / "README.md")
    combined_text = f"{readme_text}\n\n{docs_text}"

    assert "CUSTOMS_FEATURE_XML_EXPORT=true" in combined_text or "CUSTOMS_FEATURE_XML_EXPORT='true'" in combined_text
    assert "/batch/export/<job_id>/xml/setup" in combined_text
    assert "/batch/export/<job_id>/xml/readiness" in combined_text
    assert "/batch/export/<job_id>/xml/snapshots" in combined_text
    assert "/batch/export/<job_id>/xml/snapshots/<snapshot_id>/approve" in combined_text
    assert "/batch/export/<job_id>/xml/acknowledgements" in combined_text
    assert "snapshot_id=<snapshot_id>&acknowledgement_id=<acknowledgement_id>" in combined_text
    assert "X-BG415A-Draft-Only: true" in combined_text


def test_bg415a_docs_include_unsigned_no_submission_warning() -> None:
    for doc_path in BG415A_DOCS:
        text = _read_doc(doc_path)

        assert REQUIRED_WARNING in text
        assert "unsigned" in text.casefold()
        assert "not been submitted" in text.casefold()


def test_bg415a_docs_explain_schema_vs_business_validation() -> None:
    docs_text = _combined_docs_text().casefold()

    assert "schema validation" in docs_text
    assert "business acceptance" in docs_text
    assert "bg906a" in docs_text
    assert "taric" in docs_text
    assert "ntm" in docs_text
    assert "xml signing" in docs_text
    assert "b2b submission" in docs_text
    assert "synthetic" in docs_text
    assert "customer data" in docs_text


def test_bg415a_field_mapping_matches_current_writer_limitations() -> None:
    field_mapping = _read_doc(DOCS_DIR / "misv_bg415a_field_mapping.md")

    assert "BG415A/CUSDEC/EXPORTER/TIN" in field_mapping
    assert "BG415A/CUSDEC/GOODSSHIPMENT/EXPORTER/TIN" not in field_mapping
    assert "BG415A/CUSDEC/GOODSSHIPMENT/DeliveryTerms" in field_mapping
    assert "BG415A/CUSDEC/GOODSSHIPMENT/DELIVERYTERMS" not in field_mapping
    assert "does not serialize item-level `INVOICELINE`" in field_mapping
    assert "deferred until `InvDest` semantics are implemented" in field_mapping
    assert "internal model/declaration-total input only" in field_mapping


def _combined_docs_text() -> str:
    return "\n\n".join(_read_doc(doc_path) for doc_path in BG415A_DOCS)


def _read_doc(doc_path: Path) -> str:
    assert doc_path.is_file(), f"Expected BG415A docs file: {doc_path}"
    return doc_path.read_text(encoding="utf-8")
