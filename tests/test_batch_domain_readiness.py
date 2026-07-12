from itertools import product

import pytest

from customs_assistant.batch.domain_readiness import (
    DomainReadinessState,
    ReadinessDimension,
    ReadinessIssue,
    ReadinessSeverity,
    ReadinessStatus,
    build_readiness_aggregate,
)

HASH = "a" * 64


def state(dimension, status, *, snapshot="snap", check_version="v1"):
    return DomainReadinessState(
        dimension=dimension,
        status=status,
        check_version=check_version,
        input_snapshot_id=snapshot,
        input_snapshot_sha256=HASH,
    )


@pytest.mark.parametrize("left,right", product(ReadinessStatus, repeat=2))
def test_aggregate_truth_table(left, right):
    aggregate = build_readiness_aggregate(
        packet_id="p",
        snapshot_id="snap",
        snapshot_sha256=HASH,
        states=[state(ReadinessDimension.EXTRACTION, left), state(ReadinessDimension.REVIEW, right)],
    )
    expected = next(
        value
        for value in (
            ReadinessStatus.BLOCKED,
            ReadinessStatus.NEEDS_REVIEW,
            ReadinessStatus.NOT_CHECKED,
            ReadinessStatus.READY,
        )
        if value in {left, right, ReadinessStatus.NOT_CHECKED}
    )
    assert aggregate.status is expected
    assert tuple(item.dimension for item in aggregate.dimensions) == tuple(ReadinessDimension)


def test_gate_requires_explicit_ready_and_stale_inputs_fail_closed():
    aggregate = build_readiness_aggregate(
        packet_id="p",
        snapshot_id="current",
        snapshot_sha256=HASH,
        states=[
            state(
                ReadinessDimension.EXTRACTION,
                ReadinessStatus.READY,
                snapshot="old",
                check_version="extraction-v1",
            ),
            state(ReadinessDimension.REVIEW, ReadinessStatus.READY, check_version="review-v9"),
        ],
    )
    extraction = aggregate.state_for(ReadinessDimension.EXTRACTION)
    assert extraction.status is ReadinessStatus.NOT_CHECKED
    assert extraction.check_version == "extraction-v1"
    assert extraction.issues[0].issue_id == "readiness.stale.extraction"
    assert not aggregate.permits([ReadinessDimension.EXTRACTION])


def test_later_stale_dimension_keeps_its_own_sorted_check_versions():
    aggregate = build_readiness_aggregate(
        packet_id="p",
        snapshot_id="current",
        snapshot_sha256=HASH,
        states=[
            state(ReadinessDimension.EXTRACTION, ReadinessStatus.READY, check_version="extraction-v9"),
            state(
                ReadinessDimension.REVIEW,
                ReadinessStatus.READY,
                snapshot="old-a",
                check_version="review-v2",
            ),
            state(
                ReadinessDimension.REVIEW,
                ReadinessStatus.READY,
                snapshot="old-b",
                check_version="review-v1",
            ),
        ],
    )

    review = aggregate.state_for(ReadinessDimension.REVIEW)
    assert review.status is ReadinessStatus.NOT_CHECKED
    assert review.check_version == "review-v1+review-v2"


def test_blocker_cannot_be_hidden_by_ready_status():
    issue = ReadinessIssue(
        issue_id="block", dimension=ReadinessDimension.REVIEW, severity=ReadinessSeverity.BLOCKING, reason="open"
    )
    with pytest.raises(ValueError, match="blocking issues"):
        DomainReadinessState(
            dimension=ReadinessDimension.REVIEW,
            status=ReadinessStatus.READY,
            check_version="v1",
            input_snapshot_id="snap",
            input_snapshot_sha256=HASH,
            issues=(issue,),
        )


def test_multiple_line_states_use_worst_status_and_deduplicate_issue():
    issue = ReadinessIssue(
        issue_id="classification.review.L2",
        dimension=ReadinessDimension.CLASSIFICATION,
        severity=ReadinessSeverity.REVIEW,
        reason="Confirm line classification.",
    )
    ready = state(ReadinessDimension.CLASSIFICATION, ReadinessStatus.READY)
    review = ready.model_copy(update={"status": ReadinessStatus.NEEDS_REVIEW, "issues": (issue,)})
    aggregate = build_readiness_aggregate(
        packet_id="p", snapshot_id="snap", snapshot_sha256=HASH, states=[ready, review, review]
    )
    result = aggregate.state_for(ReadinessDimension.CLASSIFICATION)
    assert result.status is ReadinessStatus.NEEDS_REVIEW
    assert result.issues == (issue,)
