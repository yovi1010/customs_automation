"""Append-only packet review command tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommand,
    PacketReviewCommandLog,
    ReviewCommandSourceReference,
    ReviewCommandType,
    ReviewedGoodsRow,
)
from customs_assistant.core.observations import ExactCustomsNumber


def _command(
    command_id: str,
    command_type: ReviewCommandType,
    *,
    revision: int,
    target_id: str = "line-1",
    row: ReviewedGoodsRow | None = None,
    after_value: str | None = None,
) -> PacketReviewCommand:
    return PacketReviewCommand(
        command_id=command_id,
        idempotency_key=f"idem-{command_id}",
        command_type=command_type,
        actor_id="reviewer-1",
        occurred_at=datetime(2026, 7, 11, tzinfo=UTC),
        expected_revision=revision,
        reason="Reviewed against source evidence.",
        target_id=target_id,
        after_value=after_value,
        goods_row=row,
        observation_ids=["obs-1"],
    )


def _row(description: str = "Synthetic goods") -> ReviewedGoodsRow:
    return ReviewedGoodsRow(
        line_id="line-1",
        description=description,
        quantity=ExactCustomsNumber.parse("10.000", locale="en-US"),
        line_value=ExactCustomsNumber.parse("100.00", locale="en-US", currency="EUR"),
        observation_ids=["obs-1"],
    )


def test_add_edit_delete_and_reopen_replay_deterministically() -> None:
    source_ocr = b"immutable synthetic OCR artifact"
    log = PacketReviewCommandLog(base_artifact_sha256="a" * 64)
    log = log.append(_command("cmd-1", ReviewCommandType.ADD_GOODS_ROW, revision=0, row=_row()))
    log = log.append(
        _command(
            "cmd-2",
            ReviewCommandType.EDIT_GOODS_ROW,
            revision=1,
            row=_row("Corrected synthetic goods"),
        )
    )
    edited = log.materialize()
    log = log.append(_command("cmd-3", ReviewCommandType.DELETE_GOODS_ROW, revision=2))
    deleted = log.materialize()
    log = log.append(
        _command(
            "cmd-4",
            ReviewCommandType.REOPEN_GOODS_ROW,
            revision=3,
            row=_row("Corrected synthetic goods"),
        )
    )
    reopened = log.materialize()

    assert edited.goods_rows["line-1"].description == "Corrected synthetic goods"
    assert deleted.goods_rows == {}
    assert reopened.goods_rows["line-1"].line_value.canonical == "100.00"
    assert reopened.projection_sha256 == log.materialize().projection_sha256
    assert source_ocr == b"immutable synthetic OCR artifact"
    assert "Corrected synthetic goods" not in source_ocr.decode("utf-8")


def test_fact_correction_and_domain_reopen_keep_audit_payload() -> None:
    log = PacketReviewCommandLog(base_artifact_sha256="b" * 64)
    log = log.append(
        _command(
            "cmd-1",
            ReviewCommandType.CORRECT_FACT,
            revision=0,
            target_id="invoice.currency",
            after_value="EUR",
        )
    )
    log = log.append(
        _command(
            "cmd-2",
            ReviewCommandType.REOPEN_DOMAIN,
            revision=1,
            target_id="valuation",
            after_value="needs_review",
        )
    )

    projection = log.materialize()
    assert projection.values == {
        "invoice.currency": "EUR",
        "valuation": "needs_review",
    }
    assert projection.source_command_ids == ["cmd-1", "cmd-2"]


def test_source_link_command_requires_and_projects_exact_evidence() -> None:
    """A provenance repair is auditable and updates only the selected row link."""

    log = PacketReviewCommandLog(base_artifact_sha256="c" * 64)
    log = log.append(_command("cmd-1", ReviewCommandType.ADD_GOODS_ROW, revision=0, row=_row()))

    with pytest.raises(ValidationError, match="observations and exact source references"):
        _command("cmd-2", ReviewCommandType.LINK_GOODS_ROW_SOURCE, revision=1)

    link = PacketReviewCommand(
        command_id="cmd-2",
        idempotency_key="idem-cmd-2",
        command_type=ReviewCommandType.LINK_GOODS_ROW_SOURCE,
        actor_id="reviewer-1",
        occurred_at=datetime(2026, 7, 11, tzinfo=UTC),
        expected_revision=1,
        reason="Linked the reviewed row to the exact invoice source.",
        target_id="line-1",
        observation_ids=("obs-linked",),
        source_references=(
            ReviewCommandSourceReference(
                document_id="invoice-1",
                page_number=1,
                row_number=2,
                observation_ids=("obs-linked",),
            ),
        ),
    )
    projection = log.append(link).materialize()

    assert projection.goods_rows["line-1"].observation_ids == ("obs-linked",)


def test_field_scoped_mass_and_package_edits_preserve_each_other() -> None:
    """Separate optional physical fields remain on one reviewed source row."""

    log = PacketReviewCommandLog(base_artifact_sha256="d" * 64)
    base = _row()
    log = log.append(_command("cmd-1", ReviewCommandType.ADD_GOODS_ROW, revision=0, row=base))

    row = base.model_copy(
        update={
            "package_count": "4 cartons",
            "net_mass": "25 kg",
        }
    )
    log = log.append(_command("cmd-2", ReviewCommandType.EDIT_GOODS_ROW, revision=1, row=row))
    row = row.model_copy(update={"gross_mass": "27 kg"})
    log = log.append(_command("cmd-3", ReviewCommandType.EDIT_GOODS_ROW, revision=2, row=row))
    row = row.model_copy(update={"net_mass": None, "cleared_fields": ("net_mass",)})
    log = log.append(_command("cmd-4", ReviewCommandType.EDIT_GOODS_ROW, revision=3, row=row))

    restored = PacketReviewCommandLog.model_validate_json(log.model_dump_json())
    reviewed = restored.materialize().goods_rows["line-1"]
    assert reviewed.package_count == "4 cartons"
    assert reviewed.net_mass is None
    assert reviewed.gross_mass == "27 kg"
    assert reviewed.cleared_fields == ("net_mass",)
