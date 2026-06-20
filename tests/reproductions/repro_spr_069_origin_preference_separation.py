"""Reproduce SPR-069 country-origin visibility without agreement selection."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"

for path in (str(ROOT_DIR), str(SRC_DIR)):
    if path in sys.path:
        sys.path.remove(path)

sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))


async def main() -> None:
    """Run the SPR-069 origin/preference separation reproduction."""

    from customs_assistant.batch.decision_pipeline import _apply_declaration_origin_to_item
    from customs_assistant.batch.declaration_origin import (
        DeclarationOriginLineContext,
        determine_declaration_origin_preference,
    )
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.core.models import OriginEvidence

    certificate = OriginEvidence(
        evidence_type="other",
        status="needs_review",
        value="certificate_of_origin",
        country="DE",
        document_reference="certificat_origin.pdf#pages=1 field=origin.proof_type",
        notes="Certificate of origin document attached; reviewer validation required before filing.",
    )
    context = DeclarationOriginLineContext(
        line_id="spr-069-repro",
        taric_code="3901209000",
        description="HDPE resin",
        source_country="Germany",
        destination_market="EU",
        proof_available=True,
        proof_type="certificate_of_origin",
        proof_evidence=[certificate],
    )
    result = await determine_declaration_origin_preference(context)

    assert result.country_of_origin_result is not None
    assert result.country_of_origin_result.country_code == "DE"
    assert result.preference_origin_result is not None
    assert result.preference_origin_result.required_evidence == ["agreement_selection"]
    assert result.duty_treatment_result is not None
    assert result.duty_treatment_result.status == "not_selected"

    item = ProcessedLineItem(line_number=1, description="HDPE resin", origin_country="DE")
    _apply_declaration_origin_to_item(item, result)
    assert item.origin_country == "DE"
    assert item.origin_review_required is False

    print("SPR-069 reproduction passed")


if __name__ == "__main__":
    asyncio.run(main())
