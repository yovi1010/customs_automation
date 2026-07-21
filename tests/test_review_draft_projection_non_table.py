"""Non-table provenance regressions for OCR review finalization."""

from __future__ import annotations

import pytest

from customs_assistant.batch.document_intelligence.extraction_evidence import (
    build_extraction_evidence_pack,
)
from customs_assistant.batch.document_intelligence.models import GoodsLineCandidate
from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.review_draft_projection import (
    build_reviewed_ocr_draft_projection,
)
from customs_assistant.batch.ocr_artifacts import (
    OcrReviewDraft,
    canonicalize_layout_artifact,
)
from customs_assistant.batch.ocr_quality import (
    OcrLayoutArtifact,
    OcrLayoutBlock,
    OcrPageLayout,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import (
    ExtractionSourceRowIdentity,
    build_extraction_observation_id,
)


def _plain_artifact(text: str = "Synthetic widget quantity 2 EA amount USD 20") -> OcrLayoutArtifact:
    return canonicalize_layout_artifact(
        OcrLayoutArtifact(
            document_id="plain-document",
            provider="synthetic",
            source="plain-text-ocr",
            normalized_text=text,
        ),
        source_content=b"plain-text-source",
        run_id="plain-run",
    )


def _draft(artifact: OcrLayoutArtifact) -> OcrReviewDraft:
    return OcrReviewDraft(
        draft_id="plain-review",
        document_id=artifact.document_id,
        base_artifact_id=artifact.artifact_id,
        base_artifact_sha256=artifact.artifact_id,
        source_sha256=artifact.source_sha256,
        revision=0,
        reviewed_rows=(
            ReviewedGoodsRow(
                line_id="field_goods_candidate_1",
                description="Synthetic widget",
                unit="EA",
                currency="USD",
            ),
        ),
        confirmed_field_keys=("field_goods_candidates_reviewed",),
    )


def _candidate(artifact: OcrLayoutArtifact, observation_id: str) -> GoodsLineCandidate:
    return GoodsLineCandidate(
        candidate_id="plain-candidate",
        description="Synthetic widget",
        unit="EA",
        currency="USD",
        observation_ids=[observation_id],
        provenance=[
            EvidenceProvenance(
                source_document_id=artifact.document_id,
                source_type="plain-text-ocr",
                excerpt="Synthetic widget quantity 2 EA amount USD 20",
                observation_ids=[observation_id],
            )
        ],
    )


def _block_artifact(*texts: str) -> OcrLayoutArtifact:
    return canonicalize_layout_artifact(
        OcrLayoutArtifact(
            document_id="block-document",
            provider="synthetic",
            source="layout-without-table",
            normalized_text="\n".join(texts),
            pages=[
                OcrPageLayout(
                    page_number=1,
                    blocks=[
                        OcrLayoutBlock(block_id=f"block-{index}", text=text)
                        for index, text in enumerate(texts, 1)
                    ],
                )
            ],
        ),
        source_content=b"block-source",
        run_id="block-run",
    )


def test_plain_text_candidate_preserves_valid_existing_observation_anchor() -> None:
    artifact = _plain_artifact()
    pack = build_extraction_evidence_pack(
        artifact,
        requested_schema_keys=("goods.line_items",),
    )
    observation_id = pack.regions[0].observation_ids[0]

    _projection, rows = build_reviewed_ocr_draft_projection(
        draft=_draft(artifact),
        artifact=artifact,
        candidates=(_candidate(artifact, observation_id),),
    )

    assert rows[0].observation_ids == (observation_id,)


def test_missing_table_geometry_uses_one_safe_text_region() -> None:
    artifact = _block_artifact("Synthetic widget quantity 2 EA amount USD 20")
    candidate = GoodsLineCandidate(
        candidate_id="block-candidate",
        description="Synthetic widget",
        unit="EA",
        currency="USD",
    )

    _projection, rows = build_reviewed_ocr_draft_projection(
        draft=_draft(artifact),
        artifact=artifact,
        candidates=(candidate,),
    )

    assert rows[0].observation_ids


def test_ambiguous_non_table_regions_are_rejected() -> None:
    text = "Synthetic widget quantity 2 EA amount USD 20"
    artifact = _block_artifact(text, text)
    candidate = GoodsLineCandidate(
        candidate_id="ambiguous-candidate",
        description="Synthetic widget",
        unit="EA",
        currency="USD",
    )

    with pytest.raises(ValueError, match="ambiguous OCR evidence anchors"):
        build_reviewed_ocr_draft_projection(
            draft=_draft(artifact),
            artifact=artifact,
            candidates=(candidate,),
        )


def test_foreign_document_candidate_observation_is_rejected() -> None:
    artifact = _plain_artifact()
    pack = build_extraction_evidence_pack(
        artifact,
        requested_schema_keys=("goods.line_items",),
    )
    observation_id = pack.regions[0].observation_ids[0]
    candidate = _candidate(artifact, observation_id)
    candidate.provenance[0].source_document_id = "foreign-document"

    with pytest.raises(ValueError, match="not bound to this document"):
        build_reviewed_ocr_draft_projection(
            draft=_draft(artifact),
            artifact=artifact,
            candidates=(candidate,),
        )


def test_unknown_candidate_observation_is_rejected() -> None:
    artifact = _plain_artifact()
    unknown = "obs-000000000000000000000000"
    candidate = _candidate(artifact, unknown)

    with pytest.raises(ValueError, match="unknown or stale"):
        build_reviewed_ocr_draft_projection(
            draft=_draft(artifact),
            artifact=artifact,
            candidates=(candidate,),
        )


def test_stale_positioned_candidate_observation_is_rejected() -> None:
    artifact = _plain_artifact()
    observation_id = build_extraction_observation_id(
        ExtractionSourceRowIdentity(
            document_id=artifact.document_id,
            line_number=1,
        )
    )
    candidate = GoodsLineCandidate(
        candidate_id="stale-candidate",
        description="Product absent from current OCR evidence",
        observation_ids=[observation_id],
        provenance=[
            EvidenceProvenance(
                source_document_id=artifact.document_id,
                line_number=1,
                observation_ids=[observation_id],
            )
        ],
    )

    with pytest.raises(ValueError, match="stale for current OCR evidence"):
        build_reviewed_ocr_draft_projection(
            draft=_draft(artifact),
            artifact=artifact,
            candidates=(candidate,),
        )
