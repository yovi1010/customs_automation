"""Origin wording regressions independent of document layout or live providers."""

import pytest

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.conflicts import normalize_conflict_value
from customs_assistant.core.countries import normalize_country_code


@pytest.mark.parametrize("text,country,kind", [
    ("The exporter of the products covered by this document declares that these products are of\nMEXICAN preferential origin.\nSupplier Example", "MX", DocumentType.PACKING_LIST),
    ("The exporter of the products covered by this document declares that the products are of Canadian preferential origin.", "CA", DocumentType.PACKING_LIST),
    ("CERTIFICATE OF ORIGIN\nWe certify that all goods were produced in China.\nIssued in Belgium", "CN", DocumentType.CERTIFICATE_OF_ORIGIN),
    ("We certify the goods were manufactured in Japan.", "JP", DocumentType.CERTIFICATE_OF_ORIGIN),
    ("The undersigned declares that all the goods were produced in China and that they comply\nwith the Rules of Origin of the People's Republic of China.", "CN", DocumentType.CERTIFICATE_OF_ORIGIN),
])
def test_explicit_product_origin_sentence_survives_line_wrapping(text, country, kind):
    evidence = DocumentReconciler()._extract_origin_evidence(text, filename="source.pdf", source_type="synthetic", document_type=kind)
    assert evidence.claimed_origin is not None
    assert normalize_country_code(str(evidence.claimed_origin.value)) == country
    assert evidence.claimed_origin.requires_confirmation


@pytest.mark.parametrize("alias,code", [("EU (Germany)", "DE"), ("BELÇİKA", "BE"), ("Mexican", "MX")])
def test_country_aliases_compare_equal_without_changing_source(alias, code):
    assert normalize_conflict_value("origin.claimed_origin", alias) == normalize_conflict_value("origin.claimed_origin", code)


def test_eu_alone_is_not_a_country():
    assert normalize_country_code("EU") is None


def test_issuer_location_alone_is_not_product_origin():
    evidence = DocumentReconciler()._extract_origin_evidence("CERTIFICATE OF ORIGIN\nIssued in China", filename="source.pdf", source_type="synthetic", document_type=DocumentType.CERTIFICATE_OF_ORIGIN)
    assert evidence.claimed_origin is None


@pytest.mark.parametrize("filename", ["packing.pdf", "packing.pdf#pages=1"])
def test_packing_origin_statement_and_authorization_survive_packet_merge(filename):
    reconciler = DocumentReconciler()
    child = reconciler.reconcile_text(
        "PACKING LIST\nThe exporter of the products covered by this document "
        "(governmental authorization No. MX/0019-18) declares that these products "
        "are of MEXICAN preferential origin.", filename=filename,
        document_type_override=DocumentType.PACKING_LIST,
    )
    evidence = reconciler._merge_origin_evidence([child])
    assert {p.evidence_type for p in evidence.proofs} >= {"statement_on_origin", "exporter_authorization"}
    assert all(p.status == "needs_review" for p in evidence.proofs)


def test_origin_sentence_cites_its_actual_line():
    evidence = DocumentReconciler()._extract_origin_evidence(
        "CERTIFICATE OF ORIGIN\nCertificate No: SYN-1\nWe certify these goods were produced in China.",
        filename="origin.pdf", source_type="synthetic", document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
    )
    assert evidence.claimed_origin.provenance[0].line_number == 3
