# ruff: noqa
"""Goods-line extraction helpers."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from customs_assistant.batch.document_intelligence.reconciler.calibration import reconciler_confidence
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


class GoodsExtractorMixin:
    """Mixin for goods-line extraction helpers."""

    def _extract_goods_candidates(
        self,
        normalized_text: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        language_codes: list[str] | None = None,
    ) -> list[GoodsLineCandidate]:
        """Extract candidate goods descriptions from product-labelled rows."""

        candidates: list[GoodsLineCandidate] = []
        seen: set[str] = set()
        currency = self._first_currency(normalized_text)
        applied_language_codes = normalize_language_codes(language_codes or ["en"])

        def append_candidate(
            *,
            description: str,
            excerpt: str,
            line_number: int,
            value: float | None = None,
            confidence: float | None = None,
        ) -> None:
            key = description.casefold()
            if key in seen:
                return
            seen.add(key)

            missing = []
            requires_confirmation = False
            if document_type != DocumentType.COMMERCIAL_INVOICE:
                missing = [
                    "Commercial invoice value missing; product detected from transport/freight document.",
                    "Review commercial invoice, quantity, and goods value before valuation.",
                ]
                requires_confirmation = True

            candidates.append(
                GoodsLineCandidate(
                    description=description,
                    value=value,
                    currency=currency,
                    source_document_type=document_type,
                    confidence=confidence
                    if confidence is not None
                    else 0.82
                    if document_type == DocumentType.COMMERCIAL_INVOICE
                    else 0.78
                    if document_type == DocumentType.FREIGHT_INVOICE
                    else 0.72,
                    provenance=[
                        EvidenceProvenance(
                            source_document=filename,
                            source_type=source_type,
                            field_path="goods.description",
                            excerpt=excerpt.strip(),
                            line_number=line_number,
                            confidence=confidence or 0.78,
                        )
                    ],
                    missing_information=missing,
                    requires_confirmation=requires_confirmation,
                )
            )

        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            product_tail = self._label_tail_from_line(
                line,
                line_item_aliases(applied_language_codes, "description"),
            )
            if product_tail is not None:
                description = self._clean_product_description(product_tail)
                if description is not None:
                    append_candidate(
                        description=description,
                        excerpt=line,
                        line_number=line_number,
                    )
                    continue

            vehicle = self._vehicle_goods_candidate_from_line(line)
            if vehicle is None:
                continue
            description, value = vehicle
            append_candidate(
                description=description,
                value=value,
                excerpt=line,
                line_number=line_number,
                confidence=(
                    reconciler_confidence("goods_candidate_commercial_invoice")
                    if document_type == DocumentType.COMMERCIAL_INVOICE
                    else reconciler_confidence("goods_candidate_supporting_document")
                ),
            )
        return candidates

    def _vehicle_goods_candidate_from_line(
        self,
        line: str,
    ) -> tuple[str, float | None] | None:
        """Extract a vehicle goods candidate from an invoice table row."""

        match = self._VEHICLE_LINE_RE.match(line.strip())
        if not match:
            return None

        details = re.sub(r"\s+", " ", match.group("details")).strip(" ,.;:-")
        description_parts = [
            match.group("make"),
            match.group("model"),
            match.group("year"),
        ]
        if details:
            description_parts.append(details)
        description = " ".join(description_parts)
        value = self._parse_decimal_amount(match.group("amount"))
        return description, value

    def _clean_product_description(self, raw_description: str) -> str | None:
        """Remove package/count/freight tails from a product row."""

        description = re.sub(r"\s+", " ", raw_description).strip(" :-")
        description = re.sub(
            r"\b(?:gewicht|weight|fracht|freight|betrag|amount|netto)\b.*$|"
            r"(?:тегло|транспорт|превоз|сума).*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"\b(?:HS|CN|TARIC)\s*(?:code)?\b.*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"\b(?:quantity|goods\s+value|invoice\s+value|line\s+value)\b.*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"\b\d{1,3}(?:[.,]\d{2})?\s*(?:EUR|USD|GBP|BGN|CHF|TRY)\b.*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"^\d+(?:[.,]\d+)?\s*(?:EWP|PAL|PK|CT|COLLI|KOLLI|PCS|PCE|STK|KRT|BOX|CARTONS?|PALETTEN?)?\s*",
            "",
            description,
            flags=re.IGNORECASE,
        ).strip(" :-")
        description = re.sub(
            r"^(?:EWP|PAL|PK|CT|COLLI|KOLLI|PCS|PCE|STK|KRT|BOX|CARTONS?|PALETTEN?)\s+",
            "",
            description,
            flags=re.IGNORECASE,
        ).strip(" :-")

        if len(description) < 3 or not any(char.isalpha() for char in description):
            return None
        if any(term in description.lower() for term in self._STOP_TERMS):
            return None
        return description

    def _quantity_from_candidate(
        self,
        candidate: GoodsLineCandidate,
    ) -> tuple[str | None, str | None]:
        """Extract quantity and unit from a goods candidate if present."""

        if candidate.quantity is not None:
            return str(candidate.quantity), candidate.unit
        excerpt = candidate.provenance[0].excerpt if candidate.provenance else ""
        match = re.search(
            r"\b(?:quantity\s*)?(?P<qty>\d+(?:[.,]\d+)?)\s*"
            r"(?P<unit>pcs|pieces|cartons?|cases?|kg|kgs|units?)\b",
            excerpt,
            re.IGNORECASE,
        )
        if not match:
            return None, None
        return match.group("qty").replace(",", "."), match.group("unit")

    def _amount_from_candidate(self, candidate: GoodsLineCandidate) -> str | None:
        """Extract a goods amount from candidate metadata or source excerpt."""

        if candidate.value is not None:
            return f"{candidate.value} {candidate.currency}"
        excerpt = candidate.provenance[0].excerpt if candidate.provenance else ""
        if any(marker in excerpt.lower() for marker in ("freight", "fracht", "transport", "превоз", "транспорт")):
            return None
        return self._amount_text_from_line(excerpt)

    def _hs_code_from_candidate(self, candidate: GoodsLineCandidate) -> str | None:
        """Extract HS/CN/TARIC code from a candidate source excerpt."""

        excerpt = candidate.provenance[0].excerpt if candidate.provenance else ""
        match = self._HS_CODE_RE.search(excerpt)
        return re.sub(r"\D", "", match.group(1)) if match else None
