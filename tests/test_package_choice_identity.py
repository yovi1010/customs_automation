"""Package source selection must not join goods rows by numeric coincidence."""

import pytest

from app.pages.batch_flow.packet_issues import apply_package_source_choice, dispute_issues
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact, DeclarationFactCategory, DeclarationGoodsLine, DeclarationSourceAnchor,
)
from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state
from customs_assistant.batch.models import BatchJob
from tests.test_packet_discrepancy_regressions import packet_rows


def _job(*, linked: bool, shared_summary: bool = False) -> BatchJob:
    bundle = packet_rows()
    anchor = DeclarationSourceAnchor(source_document="bl.pdf", source_document_id="bill-upload",
                                     page_number=1, table_id="packages", row_number=1)
    bundle.declaration_facts.packages.rows[0].package_count.anchors = [anchor]
    goods_anchor = anchor.model_copy(deep=True) if linked else anchor.model_copy(update={"row_number":2})
    count = DeclarationFact(key="goods.package_count", category=DeclarationFactCategory.GOODS,
                            value="388", anchors=[goods_anchor])
    description = DeclarationFact(key="goods.description", category=DeclarationFactCategory.GOODS,
                                  value="Synthetic resin", anchors=[goods_anchor])
    bundle.declaration_facts.goods.lines = [DeclarationGoodsLine(
        line_id="goods-a", description=description, package_count=count)]
    if shared_summary:
        bundle.declaration_facts.goods.lines.append(bundle.declaration_facts.goods.lines[0].model_copy(
            update={"line_id":"goods-b"}, deep=True))
    job = BatchJob(job_id="package-choice-identity", document_bundle=bundle)
    job.packet_snapshot_ledger, job.packet_review_command_log = initialize_packet_review_state(
        packet_id=job.job_id, owner_id=job.owner_id, bundle=bundle)
    return job


@pytest.mark.parametrize("linked,expected", [(False, "388"), (True, "380")])
def test_package_choice_only_updates_explicitly_linked_goods_row(linked, expected):
    job = _job(linked=linked)
    apply_package_source_choice(job, dispute_issues(job)[0], "packing.pdf", actor_id="broker")
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0].package_count == expected
    assert job.document_bundle.declaration_facts.goods.lines[0].package_count.value == "388"


def test_shared_package_summary_is_not_copied_into_multiple_goods_rows():
    job = _job(linked=True, shared_summary=True)
    revision = job.packet_review_command_log.revision
    with pytest.raises(ValueError, match="ambiguous_package_row"):
        apply_package_source_choice(job, dispute_issues(job)[0], "packing.pdf", actor_id="broker")
    assert job.packet_review_command_log.revision == revision
    assert {row.package_count for row in job.packet_snapshot_ledger.current_snapshot.reviewed_rows} == {"388"}


def test_matching_page_without_row_identity_does_not_link_goods():
    job = _job(linked=True)
    job.document_bundle.declaration_facts.goods.lines[0].package_count.anchors[0].row_number = None
    apply_package_source_choice(job, dispute_issues(job)[0], "packing.pdf", actor_id="broker")
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0].package_count == "388"


def test_exact_observation_link_works_without_table_geometry():
    job = _job(linked=False)
    for fact in (job.document_bundle.declaration_facts.packages.rows[0].package_count,
                 job.document_bundle.declaration_facts.goods.lines[0].package_count):
        fact.anchors = [DeclarationSourceAnchor(source_document="bl.pdf", observation_ids=["obs-package-a"])]
    apply_package_source_choice(job, dispute_issues(job)[0], "packing.pdf", actor_id="broker")
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0].package_count == "380"
