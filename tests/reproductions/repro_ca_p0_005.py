"""Reproduce CA-P0-005: BTI legal status and conflict warning contracts."""

from __future__ import annotations

from datetime import date

from customs_assistant.core.models import BTIDecision, ClassificationResult, ConfidenceLevel


def main() -> None:
    persuasive = BTIDecision(
        bti_reference="DE-OTHER",
        issuing_country="DE",
        nomenclature_code="9503007001",
        description_of_goods="Toy figure",
        classification_justification="Toy heading.",
        valid_from=date(2026, 1, 1),
        valid_to=date(2026, 12, 31),
        holder_match=False,
        status="VALID",
    )
    expired = BTIDecision(
        bti_reference="FR-OLD",
        issuing_country="FR",
        nomenclature_code="3926909790",
        description_of_goods="Plastic figure",
        classification_justification="Plastic article.",
        valid_from=date(2024, 1, 1),
        valid_to=date(2025, 1, 1),
        holder_match=False,
        status="VALID",
    )
    if persuasive.binding_status != "persuasive_only":
        raise SystemExit("Third-party BTI was not marked persuasive only.")
    if expired.binding_status != "expired":
        raise SystemExit("Expired BTI was not marked expired.")

    result = ClassificationResult(
        taric_code="9503007001",
        taric_code_formatted="9503.00.70.01",
        description="Toy figure",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="Compared conflicting BTIs.",
        bti_references=[persuasive, expired],
    )
    if result.bti_references[0].legal_disclaimer() != (
        "This BTI is held by another party and is persuasive only. "
        "It does not bind customs authorities for your goods."
    ):
        raise SystemExit("Persuasive-only disclaimer is missing.")
    print("CA-P0-005 reproduction passed.")


if __name__ == "__main__":
    main()
