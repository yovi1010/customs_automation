# ruff: noqa
"""Common reconciler evidence helpers."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationMissingSourceWarning,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentInput,
    DocumentLink,
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
    TransportEvidence,
    ValuationEvidence,
)
from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    PartyRoleName,
    combined_aliases,
    group_aliases,
    line_item_aliases,
    match_any_signal,
    match_trade_token,
    normalize_language_codes,
    party_aliases,
)
from customs_assistant.batch.language_detection import (
    DocumentLanguageContext,
    detect_document_languages,
)
from customs_assistant.batch.text_normalization import normalize_ocr_text
from customs_assistant.batch.trade_dates import (
    TradeDocumentDateParseResult,
    TradeDocumentDateStatus,
    parse_trade_document_date,
)
from customs_assistant.core.config import get_config
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)

logger = logging.getLogger(__name__)


class ReconcilerUtilityMixin:
    """Mixin for common reconciler evidence helpers."""

    def _make_fact(
        self,
        *,
        key: str,
        value: object,
        label: str,
        filename: str,
        source_type: str,
        line: str,
        line_number: int,
        confidence: float,
        material: bool,
        requires_confirmation: bool = False,
        notes: str = "",
    ) -> EvidenceFact:
        """Build a cited evidence fact from one OCR line."""

        return EvidenceFact(
            key=key,
            value=value,
            label=label,
            confidence=confidence,
            provenance=[
                EvidenceProvenance(
                    source_document=filename,
                    source_type=source_type,
                    field_path=key,
                    excerpt=line[:240],
                    line_number=line_number,
                    confidence=confidence,
                )
            ],
            material=material,
            requires_confirmation=requires_confirmation,
            notes=notes,
        )
