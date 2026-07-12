from datetime import UTC, datetime

import pytest

from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.snapshots import (
    DerivedArtifact,
    DerivedArtifactKind,
    ReviewedPacketSnapshot,
    compute_invalidation,
    invalidate_for_snapshot_change,
)

HASH = "a" * 64


def _artifact(kind: DerivedArtifactKind) -> DerivedArtifact:
    return DerivedArtifact(
        artifact_id=f"artifact-{kind.value}",
        kind=kind,
        input_snapshot_id="snapshot-1",
        input_snapshot_sha256=HASH,
        dependency_sha256=HASH,
        algorithm_version="v1",
    )


def test_description_change_invalidates_classification_mapping_and_xml() -> None:
    result = compute_invalidation({"goods.description"}, tuple(_artifact(kind) for kind in DerivedArtifactKind))
    assert {item.kind for item in result.stale_artifacts} >= {
        DerivedArtifactKind.DECLARATION_LINES,
        DerivedArtifactKind.CLASSIFICATION,
        DerivedArtifactKind.READINESS,
        DerivedArtifactKind.XML,
    }


def test_origin_evidence_change_invalidates_origin_preferences_duty_and_xml() -> None:
    result = compute_invalidation({"origin.evidence"}, tuple(_artifact(kind) for kind in DerivedArtifactKind))
    assert {item.kind for item in result.stale_artifacts} >= {
        DerivedArtifactKind.ORIGIN,
        DerivedArtifactKind.DUTY,
        DerivedArtifactKind.XML,
    }


def test_valuation_change_invalidates_valuation_duty_and_xml() -> None:
    result = compute_invalidation({"valuation.freight"}, tuple(_artifact(kind) for kind in DerivedArtifactKind))
    assert {item.kind for item in result.stale_artifacts} >= {
        DerivedArtifactKind.VALUATION,
        DerivedArtifactKind.DUTY,
        DerivedArtifactKind.XML,
    }


def test_reviewer_note_does_not_invalidate_domain_results() -> None:
    result = compute_invalidation({"review.note"}, tuple(_artifact(kind) for kind in DerivedArtifactKind))
    assert result.stale_artifacts == ()


@pytest.mark.parametrize(
    ("field_key", "expected"),
    [
        ("invoice.goods_value", {"valuation", "duty", "readiness", "xml"}),
        ("invoice.total_amount", {"valuation", "duty", "readiness", "xml"}),
        ("currency.transaction_currency", {"valuation", "duty", "readiness", "xml"}),
        ("incoterm.code", {"valuation", "duty", "readiness", "xml"}),
        ("country.origin_country", {"origin", "taric_ntm", "duty", "readiness", "xml"}),
    ],
)
def test_review_schema_keys_invalidate_all_dependent_artifacts(
    field_key: str, expected: set[str]
) -> None:
    result = compute_invalidation({field_key}, tuple(_artifact(kind) for kind in DerivedArtifactKind))

    assert {artifact.kind.value for artifact in result.stale_artifacts} == expected


def test_stale_artifacts_are_not_returned_as_current() -> None:
    stale = _artifact(DerivedArtifactKind.CLASSIFICATION).model_copy(update={"stale": True})
    assert stale.is_current(snapshot_id="snapshot-1", snapshot_sha256=HASH) is False


def test_vertical_description_correction_never_exposes_old_results_as_current() -> None:
    def snapshot(revision: int, description: str) -> ReviewedPacketSnapshot:
        return ReviewedPacketSnapshot.build(
            snapshot_id=f"snapshot-{revision}",
            packet_id="packet-1",
            owner_id="tenant-1",
            revision=revision,
            base_artifact_hashes={"ocr": HASH},
            command_log_position=revision,
            reviewed_values={},
            reviewed_rows=(ReviewedGoodsRow(line_id="line-1", description=description),),
            actor_id="reviewer",
            created_at=datetime(2026, 7, 11, tzinfo=UTC),
        )

    artifacts = tuple(_artifact(kind) for kind in DerivedArtifactKind)
    result = invalidate_for_snapshot_change(snapshot(0, "plastic sheet"), snapshot(1, "woven plastic sack"), artifacts)
    stale_kinds = {item.kind for item in result.stale_artifacts}
    assert DerivedArtifactKind.CLASSIFICATION in stale_kinds
    assert DerivedArtifactKind.XML in stale_kinds
    assert DerivedArtifactKind.ORIGIN not in stale_kinds
    assert DerivedArtifactKind.VALUATION not in stale_kinds


def test_vertical_origin_correction_makes_prior_taric_ntm_artifact_stale() -> None:
    def snapshot(revision: int, origin_country: str) -> ReviewedPacketSnapshot:
        return ReviewedPacketSnapshot.build(
            snapshot_id=f"snapshot-{revision}",
            packet_id="packet-1",
            owner_id="tenant-1",
            revision=revision,
            base_artifact_hashes={"ocr": HASH},
            command_log_position=revision,
            reviewed_values={"country.origin_country": origin_country},
            actor_id="reviewer",
            created_at=datetime(2026, 7, 12, tzinfo=UTC),
        )

    result = invalidate_for_snapshot_change(
        snapshot(0, "TR"),
        snapshot(1, "CN"),
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )

    stale = {item.kind: item for item in result.stale_artifacts}
    assert DerivedArtifactKind.TARIC_NTM in stale
    assert stale[DerivedArtifactKind.TARIC_NTM].is_current(
        snapshot_id="snapshot-1", snapshot_sha256=HASH
    ) is False


def test_reviewed_row_origin_correction_makes_prior_taric_ntm_artifact_stale() -> None:
    def snapshot(revision: int, origin_country: str) -> ReviewedPacketSnapshot:
        return ReviewedPacketSnapshot.build(
            snapshot_id=f"snapshot-row-{revision}",
            packet_id="packet-1",
            owner_id="tenant-1",
            revision=revision,
            base_artifact_hashes={"ocr": HASH},
            command_log_position=revision,
            reviewed_values={},
            reviewed_rows=(
                ReviewedGoodsRow(
                    line_id="source-line-1",
                    description="Polyethylene granules",
                    origin_country=origin_country,
                ),
            ),
            actor_id="reviewer",
            created_at=datetime(2026, 7, 12, tzinfo=UTC),
        )

    result = invalidate_for_snapshot_change(
        snapshot(0, "TR"),
        snapshot(1, "CN"),
        tuple(_artifact(kind) for kind in DerivedArtifactKind),
    )

    assert DerivedArtifactKind.TARIC_NTM in {
        artifact.kind for artifact in result.stale_artifacts
    }
