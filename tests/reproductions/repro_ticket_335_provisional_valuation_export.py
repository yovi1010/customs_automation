"""Reproduce issue #335 incomplete valuation zero export.

Run:
    python tests/reproductions/repro_ticket_335_provisional_valuation_export.py
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from customs_assistant.audit_pack.export import build_batch_audit_pack_export  # noqa: E402
from customs_assistant.batch.declaration_export import (  # noqa: E402
    DeclarationFieldStatus,
    build_declaration_export_package,
)
from customs_assistant.batch.declaration_lines import (  # noqa: E402
    DeclarationDocumentReference,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem  # noqa: E402


def _line() -> NormalizedDeclarationLine:
    """Return a normalized declaration line with invoice value evidence."""

    return NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="src-line-1",
        description="Industrial parts",
        quantity=10,
        unit="pcs",
        value="20250.00",
        currency="EUR",
        origin_country="TR",
        hs_code="8708999790",
        document_references=[
            DeclarationDocumentReference(
                source_document="invoice.pdf",
                field_path="goods[1].value",
                excerpt="Industrial parts 20250 EUR",
                page_number=1,
            )
        ],
    )


def _incomplete_valuation() -> object:
    """Return a worksheet line where the customs value is only a placeholder."""

    return SimpleNamespace(
        lines=[
            SimpleNamespace(
                line_id="decl-line-001",
                valuation_result=SimpleNamespace(
                    decision_id="valuation-requires-input",
                    customs_value=Decimal("0.0"),
                    finality="requires_input",
                    missing_information=["freight_to_eu_border"],
                    calculation_blockers=["freight_to_eu_border"],
                    fallback_reason="Freight to the EU border must be confirmed.",
                    review_required=True,
                ),
                duty=SimpleNamespace(duty_rate=None, duty_amount=None),
                source_references=["invoice.pdf p.1"],
                can_approve=False,
                review_actions=[
                    SimpleNamespace(
                        action_id="decl-line-001:cascade_blocker:1",
                        label="Resolve valuation cascade blocker",
                        reason="Freight to the EU border must be confirmed.",
                        field_path="freight_to_eu_border",
                        blocking=True,
                    )
                ],
            )
        ],
        can_approve=False,
    )


def test_declaration_export_does_not_publish_incomplete_zero() -> None:
    """Broker handoff must not show an incomplete customs value as zero."""

    package = build_declaration_export_package(
        declaration_id="decl-335",
        lines=[_line()],
        valuation_worksheet=_incomplete_valuation(),
    )

    customs_value = next(entry for entry in package.field_map if entry.field_id.endswith(".customs_value"))

    assert customs_value.value is None
    assert customs_value.status is DeclarationFieldStatus.BLOCKED
    assert package.manifest.can_file is False
    assert any(
        assumption.field_key == "valuation.customs_value"
        and assumption.line_id == "decl-line-001"
        and "Freight to the EU border" in assumption.reason
        for assumption in package.evidence_dossier.unresolved_assumptions
    )


def test_audit_pack_does_not_describe_incomplete_customs_value_as_zero() -> None:
    """Audit pack summaries must say the valuation is not calculated."""

    batch = BatchJob(
        job_id="decl-335",
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Industrial parts",
                invoice_value=20250.0,
                currency="EUR",
                customs_value=0.0,
                valuation_method_used="Requires More Information",
                status=ItemStatus.REQUIRES_INPUT,
            )
        ],
    )

    export = build_batch_audit_pack_export(batch=batch)

    assert "Customs value: 0.0 EUR" not in export.markdown
    assert any(
        "Customs value: not calculated" in line
        for line in export.line_summaries[0].valuation_summary
    )


if __name__ == "__main__":
    test_declaration_export_does_not_publish_incomplete_zero()
    test_audit_pack_does_not_describe_incomplete_customs_value_as_zero()
