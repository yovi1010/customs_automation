"""Regression coverage for packet-authoritative confirmation resolution."""

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    FieldVerificationVerdict,
)
from customs_assistant.batch.document_intelligence.reconciler.confirmations import (
    resolve_effective_confirmation_requests,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
)
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceFact,
    EvidenceProvenance,
)


def _origin_fact(value: str, *, confirmed: bool = True) -> DeclarationFact:
    return DeclarationFact(
        key="country.origin_country",
        category=DeclarationFactCategory.COUNTRY,
        value=value,
        label="Origin country",
        verification_status=(
            FieldVerificationVerdict.CONFIRMED
            if confirmed
            else FieldVerificationVerdict.NOT_CHECKED
        ),
        anchors=[
            DeclarationSourceAnchor(
                source_document="certificate.pdf",
                source_document_id="doc-origin",
                field_path="country.origin_country",
                page_number=1,
                excerpt="Country of origin: Belgium",
            )
        ],
    )


def _request(value: str, *, request_id: str = "confirm-origin") -> ConfirmationRequest:
    return ConfirmationRequest(
        confirmation_id=request_id,
        field_key="origin_country",
        proposed_value=value,
        question="Confirm the origin country.",
        evidence=[
            EvidenceFact(
                key="country.origin_country",
                value=value,
                observation_ids=["obs-origin-1"],
                provenance=[
                    EvidenceProvenance(
                        source_document="certificate.pdf",
                        source_document_id="doc-origin",
                        field_path="country.origin_country",
                        page_number=1,
                        excerpt="Country of origin: Belgium",
                        observation_ids=["obs-origin-1"],
                    )
                ],
            )
        ],
    )


def test_confirmed_packet_fact_supersedes_matching_child_request_with_audit() -> None:
    facts = DeclarationFactBundle()
    facts.countries.origin_country = _origin_fact("Belgium")

    resolved = resolve_effective_confirmation_requests(facts, [_request("BELGIUM.")])

    assert resolved[0].status == "superseded"
    assert resolved[0].resolution_reason == "authoritative_packet_fact"
    assert resolved[0].authoritative_field_key == "country.origin_country"
    assert resolved[0].resolution_observation_ids == ["obs-origin-1"]


def test_unconfirmed_or_disagreeing_fact_does_not_supersede_request() -> None:
    facts = DeclarationFactBundle()
    facts.countries.origin_country = _origin_fact("Norway", confirmed=False)

    unresolved = resolve_effective_confirmation_requests(facts, [_request("Belgium")])

    assert unresolved[0].status == "pending"


def test_validation_uses_only_pending_requests_and_structured_evidence() -> None:
    facts = DeclarationFactBundle()
    facts.countries.origin_country = _origin_fact("Belgium")
    superseded = resolve_effective_confirmation_requests(facts, [_request("Belgium")])[0]
    pending = _request("Belgium", request_id="pending-origin").model_copy(
        update={"field_key": "country.dispatch_country"}
    )
    bundle = DocumentBundle(
        declaration_facts=facts,
        confirmation_requests=[superseded, pending],
    )

    report = DocumentValidationEngine().validate(bundle)
    confirmation_issues = [
        issue for issue in report.issues if issue.issue_id.startswith("confirmation_required:")
    ]

    assert len(confirmation_issues) == 1
    assert confirmation_issues[0].field_key == "country.dispatch_country"
    assert confirmation_issues[0].evidence_options[0].document == "certificate.pdf"
    assert confirmation_issues[0].evidence_options[0].page_range == [1]
    assert confirmation_issues[0].evidence_options[0].observation_ids == ["obs-origin-1"]


def test_free_form_missing_information_is_not_an_editable_review_issue() -> None:
    report = DocumentValidationEngine().validate(
        DocumentBundle(missing_information=["Missing or ambiguous information: invoice number."])
    )

    assert all(
        issue.issue_id != "missing_information:1"
        for issue in report.issues
    )
