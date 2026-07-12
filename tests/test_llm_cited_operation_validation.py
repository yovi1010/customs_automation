from customs_assistant.batch.domain_dossiers import DossierValidationContext, validate_cited_llm_operation


def test_operation_rejects_unknown_evidence_code_hash_value_and_malformed_json() -> None:
    context = DossierValidationContext(
        snapshot_sha256="a" * 64,
        observation_ids={"obs-1"},
        allowed_codes={"3901209000"},
        allowed_values={"polyethylene"},
    )
    valid = (
        '{"operation":"candidate_selection","snapshot_sha256":"%s","observation_ids":["obs-1"],"candidate_code":"3901209000","confidence":"medium"}'
        % ("a" * 64)
    )
    assert validate_cited_llm_operation(valid, context=context).accepted
    for raw in (
        "{",
        valid.replace("obs-1", "unknown"),
        valid.replace("a" * 64, "b" * 64),
        valid.replace("3901209000", "9999999999"),
        valid.replace('"candidate_code":"3901209000"', '"inferred_value":"invented"'),
        valid.replace('"medium"', '"certain"'),
        valid.replace('"medium"', '"low"'),
    ):
        result = validate_cited_llm_operation(raw, context=context)
        assert not result.accepted
        assert result.fallback.status == "not_checked"
        assert result.fallback.operation == "question"
