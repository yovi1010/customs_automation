"""Reproduce ticket #334 document-family arbitration regressions."""

# ruff: noqa: E402, RUF001

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.batch.document_intelligence.models import (
    DocumentEvidenceUse,
    DocumentRole,
    DocumentTriageDecision,
    DocumentType,
    ExtractionProfile,
)
from customs_assistant.batch.document_intelligence.triage import DocumentTriageClassifier


async def main() -> None:
    """Assert clear family evidence survives role/legal-use disagreements."""

    _assert_same_family_role_dispute_requires_review()
    _assert_non_english_cmr_family_evidence_beats_unknown()
    _assert_atr_template_identity_keeps_family_but_requires_review()


def _assert_same_family_role_dispute_requires_review() -> None:
    decision = DocumentTriageClassifier()._resolve_material_disagreement(
        "МИТНИЧЕСКА ДЕКЛАРАЦИЯ\n"
        "MRN 26BG005807H000001\n"
        "Единен административен документ\n"
        "Customs Office Sofia\n"
        "Commodity code 39012090\n",
        deterministic=DocumentTriageDecision(
            filename="bulgarian_customs_declaration.pdf",
            document_type=DocumentType.CUSTOMS_DECLARATION,
            role=DocumentRole.IGNORE,
            confidence=0.84,
            evidence_snippets=["МИТНИЧЕСКА ДЕКЛАРАЦИЯ"],
            recommended_extraction_profile=ExtractionProfile.IGNORE,
            needs_human_review=False,
            applied_language_packs=["bg"],
        ),
        llm_decision=DocumentTriageDecision(
            filename="bulgarian_customs_declaration.pdf",
            document_type=DocumentType.CUSTOMS_DECLARATION,
            role=DocumentRole.SUPPORTING_VALUATION,
            confidence=0.90,
            evidence_snippets=["MRN 26BG005807H000001", "митническа декларация"],
            recommended_extraction_profile=ExtractionProfile.GENERIC,
            needs_human_review=False,
            applied_language_packs=["bg"],
        ),
    )

    assert decision is not None
    assert decision.document_type == DocumentType.CUSTOMS_DECLARATION
    assert decision.needs_human_review is True
    assert "role" in decision.triage_disagreement_scope
    assert "legal_material_triage_disagreement" in decision.missing_signals


def _assert_non_english_cmr_family_evidence_beats_unknown() -> None:
    classifier = DocumentTriageClassifier()
    decision = classifier._resolve_material_disagreement(
        "СЕРТИФИКАТ ПРОИСХОЖДЕНИЯ\n"
        "МЕЖДУНАРОДНАЯ ТОВАРНО-ТРАНСПОРТНАЯ НАКЛАДНАЯ\n"
        "1 Отправитель: Exporter GmbH\n"
        "2 Получатель: Importer EOOD\n"
        "3 Место разгрузки: Sofia\n",
        deterministic=DocumentTriageDecision(
            filename="ru_cmr.pdf",
            document_type=DocumentType.PROOF_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            confidence=0.79,
            evidence_snippets=["СЕРТИФИКАТ ПРОИСХОЖДЕНИЯ"],
            recommended_extraction_profile=ExtractionProfile.ORIGIN,
            needs_human_review=False,
        ),
        llm_decision=DocumentTriageDecision(
            filename="ru_cmr.pdf",
            document_type=DocumentType.CMR,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            confidence=0.81,
            evidence_snippets=["МЕЖДУНАРОДНАЯ ТОВАРНО-ТРАНСПОРТНАЯ НАКЛАДНАЯ"],
            recommended_extraction_profile=ExtractionProfile.TRANSPORT,
            needs_human_review=False,
        ),
    )

    assert decision is not None
    assert decision.document_type == DocumentType.CMR
    assert decision.role == DocumentRole.SUPPORTING_TRANSPORT
    assert DocumentEvidenceUse.TRANSPORT in decision.usable_for
    assert decision.needs_human_review is True
    assert "family" in decision.triage_disagreement_scope


def _assert_atr_template_identity_keeps_family_but_requires_review() -> None:
    classifier = DocumentTriageClassifier()
    decision = classifier._resolve_material_disagreement(
        "A.TR\n"
        "A.TR Movement Certificate\n"
        "A.TR Dolaşım Belgesi\n"
        "REQUEST FOR VERIFICATION\n",
        deterministic=DocumentTriageDecision(
            filename="a_tr.pdf",
            document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
            role=DocumentRole.SUPPORTING_ORIGIN,
            confidence=0.88,
            evidence_snippets=["A.TR Movement Certificate"],
            recommended_extraction_profile=ExtractionProfile.ORIGIN,
            needs_human_review=False,
        ),
        llm_decision=DocumentTriageDecision(
            filename="a_tr.pdf",
            document_type=DocumentType.FREIGHT_INVOICE,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            confidence=0.84,
            evidence_snippets=["REQUEST FOR VERIFICATION"],
            recommended_extraction_profile=ExtractionProfile.TRANSPORT,
            needs_human_review=False,
        ),
    )

    assert decision is not None
    assert decision.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
    assert decision.legal_function == "movement_free_circulation"
    assert decision.needs_human_review is True
    assert "family" in decision.triage_disagreement_scope


if __name__ == "__main__":
    asyncio.run(main())
