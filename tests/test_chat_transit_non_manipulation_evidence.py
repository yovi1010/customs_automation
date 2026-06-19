"""Regression tests for chat transit and non-manipulation evidence handling."""

from tests.reproductions.repro_chat_transit_non_manipulation_evidence import (
    test_bare_no_at_evidence_prompt_offers_non_preferential_resolution,
    test_direct_route_with_bill_of_lading_stays_direct_transport,
    test_english_not_uploaded_claim_is_not_parsed_as_denial,
    test_generic_certificate_claim_after_prompt_is_evidence,
    test_importers_knowledge_after_proof_type_prompt_is_consumed,
    test_proof_type_prompt_after_transit_evidence_does_not_loop,
    test_transit_answer_asks_for_non_manipulation_evidence_first,
    test_unuploaded_non_manipulation_claim_is_review_required_evidence,
)
