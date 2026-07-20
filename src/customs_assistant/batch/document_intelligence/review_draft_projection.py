"""Deterministic handoff from durable OCR review drafts to packet snapshots."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.extraction_evidence import (
    EvidenceRegionKind,
    build_extraction_evidence_pack,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    ReviewedOcrDraftProjection,
    ReviewedOcrExcludedRow,
)
from customs_assistant.batch.line_set_integrity import (
    line_set_snapshot_from_goods_candidates,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from customs_assistant.batch.document_intelligence.models import (
        DeclarationGoodsLine,
        GoodsLineCandidate,
    )
    from customs_assistant.batch.document_intelligence.review_commands import (
        ReviewedGoodsRow,
    )
    from customs_assistant.batch.ocr_artifacts import OcrReviewDraft
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact


_DRAFT_LINE_ID_RE = re.compile(r"^field_goods_candidate_(\d+)$")
_TOKEN_RE = re.compile(r"[A-Z0-9]+")


def build_reviewed_ocr_draft_projection(
    *,
    draft: OcrReviewDraft,
    artifact: OcrLayoutArtifact,
    candidates: Sequence[GoodsLineCandidate],
    declaration_lines: Sequence[DeclarationGoodsLine] = (),
) -> tuple[ReviewedOcrDraftProjection, tuple[ReviewedGoodsRow, ...]]:
    """Bind every reviewer disposition to exact candidate and OCR identities.

    Returns the immutable projection and source-bound reviewed rows. The rows
    intentionally use declaration source-line identities so the later approved
    snapshot handoff can replace raw normalization without positional guessing.
    """

    if draft.base_artifact_id != artifact.artifact_id:
        raise ValueError("OCR review draft is not bound to the supplied artifact")
    if draft.document_id != artifact.document_id:
        raise ValueError("OCR review draft document does not match its artifact")
    if "field_goods_candidates_reviewed" not in draft.confirmed_field_keys:
        raise ValueError("OCR goods candidates require explicit reviewer confirmation")
    if not candidates:
        raise ValueError("OCR review projection requires extracted goods candidates")

    dispositions: dict[int, tuple[str, ReviewedGoodsRow | None]] = {}
    for row in draft.reviewed_rows:
        index = _draft_index(row.line_id)
        if index in dispositions:
            raise ValueError("OCR review draft contains duplicate candidate dispositions")
        dispositions[index] = ("included", row)
    for line_id in draft.excluded_line_ids:
        index = _draft_index(line_id)
        if index in dispositions:
            raise ValueError("OCR review candidate is both included and excluded")
        dispositions[index] = ("excluded", None)
    expected_indexes = set(range(1, len(candidates) + 1))
    if set(dispositions) != expected_indexes:
        raise ValueError("OCR review must explicitly dispose every extracted candidate")

    line_snapshot = line_set_snapshot_from_goods_candidates(
        candidates,
        declaration_lines=declaration_lines,
    )
    source_line_ids = tuple(entry.source_line_id for entry in line_snapshot.entries)
    observation_ids = _candidate_observations_from_artifact(artifact, candidates)
    included_rows: list[ReviewedGoodsRow] = []
    included_candidate_ids: list[str] = []
    excluded_rows: list[ReviewedOcrExcludedRow] = []
    for index, candidate in enumerate(candidates, 1):
        candidate_id = candidate.candidate_id or f"candidate:{index}"
        disposition, reviewed = dispositions[index]
        if disposition == "included":
            if reviewed is None:
                raise ValueError("included OCR review disposition has no row")
            included_rows.append(
                reviewed.model_copy(
                    update={
                        "line_id": source_line_ids[index - 1],
                        "observation_ids": observation_ids[index - 1],
                    }
                )
            )
            included_candidate_ids.append(candidate_id)
        else:
            excluded_rows.append(
                ReviewedOcrExcludedRow(
                    line_id=source_line_ids[index - 1],
                    source_candidate_id=candidate_id,
                    observation_ids=observation_ids[index - 1],
                )
            )

    projection = ReviewedOcrDraftProjection.build(
        draft_id=draft.draft_id,
        draft_revision=draft.revision,
        document_id=draft.document_id,
        base_artifact_id=draft.base_artifact_id,
        included_source_candidate_ids=tuple(included_candidate_ids),
        excluded_rows=tuple(excluded_rows),
        reviewed_values=_routed_scalar_corrections(draft.scalar_corrections),
        confirmed_field_keys=tuple(sorted(draft.confirmed_field_keys)),
    )
    return projection, tuple(included_rows)


def _draft_index(line_id: str) -> int:
    match = _DRAFT_LINE_ID_RE.fullmatch(line_id)
    if match is None:
        raise ValueError("OCR review row identity is not a canonical UI candidate ID")
    return int(match.group(1))


def _candidate_observations_from_artifact(
    artifact: OcrLayoutArtifact,
    candidates: Sequence[GoodsLineCandidate],
) -> tuple[tuple[str, ...], ...]:
    pack = build_extraction_evidence_pack(
        artifact,
        requested_schema_keys=("goods.line_items",),
    )
    regions = [
        region
        for region in pack.regions
        if region.kind is EvidenceRegionKind.TABLE_ROW
    ]
    remaining = set(range(len(regions)))
    resolved: list[tuple[str, ...]] = []
    for candidate in candidates:
        scored = sorted(
            (
                (_candidate_region_score(candidate, regions[index].text), index)
                for index in remaining
            ),
            reverse=True,
        )
        if not scored or scored[0][0] <= 0:
            raise ValueError("reviewed candidate could not be anchored to an OCR table row")
        best_score, best_index = scored[0]
        if len(scored) > 1 and scored[1][0] == best_score:
            raise ValueError("reviewed candidate has ambiguous OCR row anchors")
        remaining.remove(best_index)
        resolved.append(regions[best_index].observation_ids)
    return tuple(resolved)


def _candidate_region_score(candidate: GoodsLineCandidate, text: str) -> int:
    haystack = "".join(_TOKEN_RE.findall(text.upper()))
    values = [candidate.description, candidate.unit or "", candidate.currency]
    for exact, legacy in (
        (candidate.exact_quantity, candidate.quantity),
        (candidate.exact_unit_price, candidate.unit_price),
        (candidate.exact_value, candidate.value),
    ):
        if exact is not None:
            values.extend((exact.raw_token, exact.canonical or ""))
        elif legacy is not None:
            values.append(str(legacy))
    score = 0
    for value in values:
        token = "".join(_TOKEN_RE.findall(str(value or "").upper()))
        if token and token in haystack:
            score += 1
    return score


def _routed_scalar_corrections(values: dict[str, str]) -> dict[str, str]:
    """Route reviewer-owned document fields into every downstream dossier."""

    controls = {
        "field_document_review_confirmed",
        "field_goods_candidates_reviewed",
    }
    routed: dict[str, str] = {}
    for key, value in sorted(values.items()):
        if key.startswith("field_goods_candidate_") or key in controls:
            continue
        canonical = key.removeprefix("field_")
        if not canonical or not value:
            continue
        for domain in ("classification", "origin", "valuation"):
            routed[f"{domain}.packet.ocr_review.{canonical}"] = value
    return routed


__all__ = ["build_reviewed_ocr_draft_projection"]
