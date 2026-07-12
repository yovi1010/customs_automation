from types import SimpleNamespace

from customs_assistant.batch.domain_readiness import (
    ReadinessDimension,
    ReadinessStatus,
    adapt_bg415a,
    adapt_declaration_completeness,
    adapt_document_validation,
    adapt_filing_domains,
    adapt_review_queue,
    adapt_taric_groups,
    build_readiness_aggregate,
)

HASH = "b" * 64


def test_validation_and_queue_preserve_ids_actions_and_evidence():
    issue = SimpleNamespace(
        issue_id="doc-1",
        severity="blocking",
        message="missing",
        suggested_action="upload",
        document="invoice.pdf",
        field_key="invoice.total",
        evidence_snippets=["safe-ref"],
    )
    state = adapt_document_validation(
        SimpleNamespace(status="blocked", issues=[issue]), snapshot_id="s", snapshot_sha256=HASH
    )
    assert state.status is ReadinessStatus.BLOCKED
    assert state.issues[0].issue_id == "doc-1"
    assert state.issues[0].reviewer_action == "upload"
    queue_item = SimpleNamespace(
        issue_id="q-1",
        severity="review_required",
        status="open",
        message="confirm",
        suggested_action="review",
        affected_documents=[],
        field_keys=["currency"],
        evidence_snippets=[],
        source_references=[SimpleNamespace(line_id="L1")],
    )
    queue = adapt_review_queue(SimpleNamespace(items=[queue_item]), snapshot_id="s", snapshot_sha256=HASH)
    assert queue.issues[0].affected_line_ids == ("L1",)


def test_filing_completeness_and_taric_adapters():
    domain = SimpleNamespace(
        domain="origin",
        finality="requires_input",
        blocking_reasons=["proof missing"],
        required_evidence=["proof"],
        decision_id="decision-1",
    )
    assert (
        adapt_filing_domains(
            SimpleNamespace(domains=[domain]), line_id="L1", snapshot_id="s", snapshot_sha256=HASH
        )[0].status
        is ReadinessStatus.BLOCKED
    )
    field = SimpleNamespace(
        status="not_checked",
        blocking=True,
        field_key="taric.enrichment",
        line_id="L1",
        reason="not run",
        follow_up_question="run it",
        evidence_refs=[],
    )
    completeness = adapt_declaration_completeness(
        SimpleNamespace(shipment_fields=[], lines=[SimpleNamespace(fields=[field])]),
        snapshot_id="s",
        snapshot_sha256=HASH,
    )
    assert completeness.status is ReadinessStatus.NOT_CHECKED
    group = SimpleNamespace(status="not_checked", review_actions=[], member_line_ids=["L1"], group_id="G1")
    assert adapt_taric_groups([group], snapshot_id="s", snapshot_sha256=HASH).status is ReadinessStatus.NOT_CHECKED


def test_filing_blockers_are_distinct_and_line_scoped_across_items():
    def filing_state(line_id: str, decision_id: str):
        domain = SimpleNamespace(
            domain="origin",
            finality="requires_input",
            blocking_reasons=["proof missing"],
            required_evidence=["proof"],
            decision_id=decision_id,
        )
        return adapt_filing_domains(
            SimpleNamespace(domains=[domain]),
            line_id=line_id,
            snapshot_id="s",
            snapshot_sha256=HASH,
        )[0]

    aggregate = build_readiness_aggregate(
        packet_id="p",
        snapshot_id="s",
        snapshot_sha256=HASH,
        states=[filing_state("L1", "decision-1"), filing_state("L2", "decision-2")],
    )

    issues = aggregate.state_for(ReadinessDimension.ORIGIN).issues
    assert tuple(issue.issue_id for issue in issues) == (
        "filing.origin.L1.0",
        "filing.origin.L2.0",
    )
    assert tuple(issue.affected_line_ids for issue in issues) == (("L1",), ("L2",))


def test_bg415a_ready_mapping_does_not_claim_xsd_or_business_rules():
    states = adapt_bg415a(
        SimpleNamespace(status="ready_for_draft_export", issues=[]), snapshot_id="s", snapshot_sha256=HASH
    )
    by_dimension = {item.dimension: item for item in states}
    assert by_dimension[ReadinessDimension.BG415A_MAPPING].status is ReadinessStatus.READY
    assert by_dimension[ReadinessDimension.XSD].status is ReadinessStatus.NOT_CHECKED
    assert by_dimension[ReadinessDimension.EXTERNAL_BUSINESS_RULES].status is ReadinessStatus.NOT_CHECKED
