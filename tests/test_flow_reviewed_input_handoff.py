"""Regression coverage for reviewed Diffs inputs entering packet projection."""

from __future__ import annotations

import pytest

# Importing the route package first matches the application registration order
# and avoids exercising its known import-time cycle in isolation.
from app.pages.batch_flow.routes import _DRAFT_FREE_TEXT_KEYS
from app.routes.batch_flow_resolution import apply_diff_value_pick, matrix_selected_values
from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state
from customs_assistant.batch.models import BatchJob

from .batch_set1_helpers import hostalen_document_bundle

_ = _DRAFT_FREE_TEXT_KEYS


def _job_with_review_state(*, extra_goods_row: bool = False) -> BatchJob:
    """Return a synthetic job with one or two source-bound reviewed rows."""

    bundle = hostalen_document_bundle()
    if extra_goods_row:
        original = bundle.declaration_facts.goods.lines[0]
        bundle.declaration_facts.goods.lines.append(
            original.model_copy(update={"line_id": "second-source-row"}, deep=True)
        )
    ledger, log = initialize_packet_review_state(
        packet_id="reviewed-input-handoff",
        owner_id="owner-1",
        bundle=bundle,
    )
    return BatchJob(
        job_id="reviewed-input-handoff",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=log,
    )


def test_single_source_description_pick_uses_the_reviewed_row_command() -> None:
    """A scalar description pick must retain its unambiguous source-row scope."""

    job = _job_with_review_state()

    assert apply_diff_value_pick(
        job,
        field_key="goods.description",
        value="Corrected synthetic resin",
        actor_id="reviewer-1",
    )

    command = job.packet_review_command_log.commands[-1]
    assert command.command_type is ReviewCommandType.EDIT_GOODS_ROW
    assert command.goods_row is not None
    assert command.goods_row.description == "Corrected synthetic resin"
    assert matrix_selected_values(job)["goods.description"] == "Corrected synthetic resin"


def test_multi_source_description_pick_requires_an_explicit_row() -> None:
    """Ambiguous packet-level descriptions must not be reported as resolved."""

    job = _job_with_review_state(extra_goods_row=True)

    with pytest.raises(ValueError, match="specific source row"):
        apply_diff_value_pick(
            job,
            field_key="goods.description",
            value="Do not apply to every row",
            actor_id="reviewer-1",
        )

    assert job.packet_review_command_log.revision == 0


def test_unsupported_scalar_command_is_rejected_before_it_resolves_anything() -> None:
    """A command cannot acknowledge an unsupported projection as successful."""

    job = _job_with_review_state()

    with pytest.raises(ValueError, match="Unsupported review correction field key"):
        append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=0,
            command_type=ReviewCommandType.CORRECT_FACT,
            target_id="reference.shipment_reference",
            field_key="reference.shipment_reference",
            after_value="SYN-REF-1",
            reason="test_unsupported_scalar",
        )

    assert job.packet_review_command_log.revision == 0


def test_scalar_pick_is_idempotent_and_a_change_back_is_a_new_decision() -> None:
    """Repeated values are no-ops, but returning to a prior value is auditable."""

    job = _job_with_review_state()

    assert apply_diff_value_pick(
        job,
        field_key="country.origin_country",
        value="JP",
        actor_id="reviewer-1",
    )
    assert not apply_diff_value_pick(
        job,
        field_key="country.origin_country",
        value="JP",
        actor_id="reviewer-1",
    )
    assert apply_diff_value_pick(
        job,
        field_key="country.origin_country",
        value="DE",
        actor_id="reviewer-1",
    )
    assert job.packet_review_command_log.revision == 2
    assert matrix_selected_values(job)["country.origin_country"] == "DE"
