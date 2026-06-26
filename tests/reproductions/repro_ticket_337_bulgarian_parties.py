"""Reproduce issue #337 Bulgarian customs declaration party extraction.

Run:
    python tests/reproductions/repro_ticket_337_bulgarian_parties.py
"""

# ruff: noqa: RUF001

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from customs_assistant.audit_pack.export import build_batch_audit_pack_export  # noqa: E402
from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType  # noqa: E402
from customs_assistant.batch.models import BatchJob, JobStatus, ProcessedLineItem  # noqa: E402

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
    """Return declaration bundle extracted from the Bulgarian party table."""

    return DocumentReconciler().reconcile_text(
        BG_DECLARATION_TABLE,
        filename="bg_customs_declaration.pdf",
        source_type="ocr_verified",
        document_type_override=DocumentType.CUSTOMS_DECLARATION,
    )


def test_bulgarian_customs_party_table_extracts_declaration_roles() -> None:
    """Customs declaration party rows should become party candidates."""

    bundle = _bundle()
    parties = bundle.declaration_facts.parties

    assert parties.exporter is not None
    assert "HUZUR PLASTIK" in str(parties.exporter.value)
    assert parties.importer is not None
    assert "BULTEM LTD" in str(parties.importer.value)
    assert parties.declarant is not None
    assert "БУЛТЕМ ООД" in str(parties.declarant.value)
    assert parties.representative is not None
    assert "КОНТАКТ ЕООД" in str(parties.representative.value)


def test_audit_pack_surfaces_unconfirmed_party_candidates() -> None:
    """Audit pack draft should show extracted parties without auto-confirming them."""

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
    assert parties["exporter"].name.startswith("HUZUR PLASTIK")
    assert parties["declarant"].name == "БУЛТЕМ ООД"
    assert parties["representative"].name == "КОНТАКТ ЕООД"
    assert all(not party.confirmed for party in parties.values())
    assert "BULTEM LTD" in export.markdown


if __name__ == "__main__":
    test_bulgarian_customs_party_table_extracts_declaration_roles()
    test_audit_pack_surfaces_unconfirmed_party_candidates()
