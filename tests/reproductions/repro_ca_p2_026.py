"""Reproduce CA-P2-026 origin evidence completeness gaps."""

from customs_assistant.core.models import NonPreferentialResult
from customs_assistant.origin.deterministic_evaluator import (
    CumulationClaim,
    DeterministicOriginEvaluationRequest,
    DeterministicOriginStatus,
    MaterialOriginStatus,
    OriginMaterial,
    evaluate_origin_deterministically,
)
from customs_assistant.origin.evidence_matcher import (
    OriginEvidenceChecklistRequest,
    build_origin_evidence_checklist,
)
from customs_assistant.origin.rules_data import CumulationType


def main() -> None:
    """Fail until CA-P2-026 checklist and certificate fields are modeled.

    Raises:
        AssertionError: If the current code still allows incomplete evidence.
    """

    non_pref = NonPreferentialResult()
    if not hasattr(non_pref, "non_preferential_certificate_may_be_required"):
        raise AssertionError("Non-preferential result lacks Annex 22-02 certificate acknowledgement")
    if not hasattr(non_pref, "certificate_warning"):
        raise AssertionError("Non-preferential result lacks certificate warning text")

    request = DeterministicOriginEvaluationRequest(
        hs_code="850110",
        rule_text="CTH.",
        agreement_slug="pem_2023",
        materials=[
            OriginMaterial(
                hs_code="850120",
                description="PEM partner motor component",
                origin_country="Switzerland",
                origin_status=MaterialOriginStatus.CUMULATED,
            )
        ],
        manufacturing_operations=["substantial production"],
        cumulation=CumulationClaim(
            applied=True,
            cumulation_type=CumulationType.DIAGONAL,
            supplier_declarations_available=True,
            partner_origin_proof_available=False,
            pem_rule_compatibility_confirmed=True,
        ),
    )

    evaluation = evaluate_origin_deterministically(request)
    if evaluation.status != DeterministicOriginStatus.REQUIRES_MORE_INFO:
        raise AssertionError("Missing diagonal cumulation proof should prevent a confident claim")

    checklist = build_origin_evidence_checklist(
        OriginEvidenceChecklistRequest(evaluation_request=request)
    )
    partner_proof = [
        item
        for item in checklist.checklist_items
        if item.requirement_id == "support:cumulation:diagonal_partner_proof"
    ]
    if not partner_proof:
        raise AssertionError("Checklist lacks a diagonal partner proof requirement")
    if partner_proof[0].evidence_status != "missing":
        raise AssertionError("Missing diagonal partner proof should render as missing")
    if checklist.can_claim_preference is not None:
        raise AssertionError("Incomplete cumulation proof should block confident preference claim")


if __name__ == "__main__":
    main()
