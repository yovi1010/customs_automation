"""Regression coverage for ticket #337 Bulgarian declaration parties."""

# ruff: noqa: RUF001

from __future__ import annotations

from customs_assistant.audit_pack.export import build_batch_audit_pack_export
from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.models import BatchJob, JobStatus, ProcessedLineItem

BG_DECLARATION_TABLE = """
МИТНИЧЕСКА ДЕКЛАРАЦИЯ MRN 24BG005807265632R0
<table>
<tr><th>Роля</th><th>Име</th><th>Адрес</th><th>ТИН</th><th>Лице за контакт</th></tr>
<tr><td>13 06 Представител</td><td>КОНТАКТ ЕООД</td><td>BG, СТ. КАРАДЖА № 25, ХАСКОВО</td><td>BGC123456789</td><td>Иван Иванов</td></tr>
<tr><td>13 01 Износител</td><td>HUZUR PLASTIK KIMYEVI MADDELER ITH IHR SAN VE TIC LTD STI</td><td>TR, ISTANBUL</td><td></td><td></td></tr>
<tr><td>13 05 Декларатор</td><td>БУЛТЕМ ООД</td><td>BG, БУЛ. БЪЛГАРИЯ 150 ЕТ5 ОФИС 507, ХАСКОВО</td><td>BGA126705405</td><td></td></tr>
<tr><td>Вносител</td><td>BULTEM LTD</td><td>BG, HASKOVO</td><td>BGA126705405</td><td></td></tr>
</table>
16 03 - Държава на получаване: BG
"""


def _bundle():
    return DocumentReconciler().reconcile_text(
        BG_DECLARATION_TABLE,
        filename="bg_customs_declaration.pdf",
        source_type="ocr_verified",
        document_type_override=DocumentType.CUSTOMS_DECLARATION,
    )


def test_bulgarian_customs_declaration_extracts_party_candidates() -> None:
    """Bulgarian customs declaration trader table maps roles correctly."""

    parties = _bundle().declaration_facts.parties

    assert parties.exporter is not None
    assert parties.exporter.key == "party.exporter"
    assert parties.exporter.value["name"].startswith("HUZUR PLASTIK")
    assert parties.exporter.value["country"] == "TR"
    assert parties.importer is not None
    assert parties.importer.key == "party.importer"
    assert parties.importer.value["name"] == "BULTEM LTD"
    assert parties.importer.value["identifier"] == "BGA126705405"
    assert parties.declarant is not None
    assert parties.declarant.key == "party.declarant"
    assert parties.declarant.value["name"] == "БУЛТЕМ ООД"
    assert parties.representative is not None
    assert parties.representative.key == "party.representative"
    assert parties.representative.value["name"] == "КОНТАКТ ЕООД"
    assert parties.representative.value["identifier"] == "BGC123456789"
    assert all(fact.requires_confirmation for fact in parties.facts())
    assert not any(
        fact.value.get("country") == "16 03 - Държава на получаване"
        for fact in parties.facts()
        if isinstance(fact.value, dict)
    )


def test_audit_pack_surfaces_parties_as_unconfirmed_blockers() -> None:
    """Audit pack exports extracted parties but keeps confirmation blockers."""

    batch = BatchJob(
        job_id="ticket-337",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        document_bundle=_bundle(),
        items=[
            ProcessedLineItem(
                line_number=1,
                description="PVC INOVYN 267RD",
                invoice_value=20250.0,
                currency="EUR",
            )
        ],
    )

    export = build_batch_audit_pack_export(batch=batch)
    parties = {party.role.value: party for party in export.declaration_draft.parties}

    assert parties["importer"].name == "BULTEM LTD"
    assert parties["importer"].tin == "BGA126705405"
    assert parties["exporter"].name.startswith("HUZUR PLASTIK")
    assert parties["exporter"].country == "TR"
    assert parties["declarant"].name == "БУЛТЕМ ООД"
    assert parties["representative"].name == "КОНТАКТ ЕООД"
    assert all(not party.confirmed for party in parties.values())
    assert any(finding.field_path == "parties.importer.confirmed" for finding in export.declaration_draft.readiness_findings)
    assert "BULTEM LTD" in export.markdown
    assert "КОНТАКТ ЕООД" in export.markdown
