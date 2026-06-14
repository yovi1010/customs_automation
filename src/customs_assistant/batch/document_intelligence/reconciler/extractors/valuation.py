# ruff: noqa
"""Valuation and amount extraction helpers."""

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


class ValuationExtractorMixin:
    """Mixin for valuation and amount extraction helpers."""

    def _extract_freight_amounts(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_codes: list[str] | None = None,
        document_type: DocumentType | None = None,
    ) -> list[EvidenceFact]:
        """Extract currency amounts as freight facts from freight-like lines."""

        facts: list[EvidenceFact] = []
        seen: set[str] = set()
        applied_language_codes = normalize_language_codes(language_codes or ["en"])
        freight_aliases = group_aliases(applied_language_codes, "freight_signals")
        total_aliases = group_aliases(applied_language_codes, "total_labels")
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            is_freight_line = self._line_has_any_label(line, freight_aliases)
            is_freight_total_line = (
                document_type == DocumentType.FREIGHT_INVOICE
                and self._line_has_any_label(line, total_aliases)
            )
            if not is_freight_line and not is_freight_total_line:
                continue
            for match in self._CURRENCY_RE.finditer(line):
                amount = f"{match.group('amount')} {self._normalize_currency_token(match.group('currency'))}"
                if amount in seen:
                    continue
                seen.add(amount)
                fact = EvidenceFact(
                    key="valuation.freight_amount",
                    value=amount,
                    label="Freight amount",
                    confidence=reconciler_confidence("freight_amount"),
                    provenance=[
                        EvidenceProvenance(
                            source_document=filename,
                            source_type=source_type,
                            field_path="valuation.freight_amount",
                            excerpt=line.strip(),
                            line_number=line_number,
                            confidence=reconciler_confidence("freight_amount"),
                        )
                    ],
                    material=True,
                    requires_confirmation=True,
                    notes=(
                        "Freight invoice total separated from commercial goods value."
                        if is_freight_total_line
                        else "Freight amount separated from commercial goods value."
                    ),
                )
                if is_freight_total_line:
                    facts.insert(0, fact)
                else:
                    facts.append(fact)
        return facts

    def _amount_text_from_line(self, line: str) -> str | None:
        """Return normalized amount text from currency/amount patterns."""

        suffix_match = self._CURRENCY_RE.search(line)
        if suffix_match:
            return f"{suffix_match.group('amount')} {self._normalize_currency_token(suffix_match.group('currency'))}"

        prefix_match = self._CURRENCY_PREFIX_RE.search(line)
        if prefix_match:
            return f"{prefix_match.group('amount')} {self._normalize_currency_token(prefix_match.group('currency'))}"
        return None

    def _parse_decimal_amount(self, value: str) -> float | None:
        """Parse common OCR decimal and thousands formats into a float."""

        normalized = value.strip().replace(" ", "").strip(".,")
        if "," in normalized and "." in normalized:
            if normalized.rfind(",") > normalized.rfind("."):
                normalized = normalized.replace(".", "").replace(",", ".")
            else:
                normalized = normalized.replace(",", "")
        elif "," in normalized:
            decimal_part = normalized.rsplit(",", 1)[-1]
            normalized = normalized.replace(",", ".") if len(decimal_part) == 2 else normalized.replace(",", "")
        elif normalized.count(".") > 1:
            normalized = normalized.replace(".", "")
        elif "." in normalized:
            integer_part, decimal_part = normalized.rsplit(".", 1)
            if len(decimal_part) == 3 and 1 <= len(integer_part.lstrip("+-")) <= 3:
                normalized = normalized.replace(".", "")

        try:
            return float(normalized)
        except ValueError:
            return None

    def _first_currency(self, normalized_text: str) -> str:
        """Return first detected currency, or empty when no source evidence exists."""

        return self._currency_from_text(normalized_text) or ""

    def _first_currency_line(self, normalized_text: str) -> str | None:
        """Return the first line with a safe currency signal."""

        for line in normalized_text.splitlines():
            if self._amount_text_from_line(line):
                return line.strip()[:240]
            match = self._CURRENCY_CODE_RE.search(line)
            if match and self._normalize_unpaired_currency_token(match.group("currency")):
                return line.strip()[:240]
        return None

    def _currency_from_text(self, value: str) -> str | None:
        """Return the first currency code found in text."""

        suffix_match = self._CURRENCY_RE.search(value)
        if suffix_match:
            return self._normalize_currency_token(suffix_match.group("currency"))
        prefix_match = self._CURRENCY_PREFIX_RE.search(value)
        if prefix_match:
            return self._normalize_currency_token(prefix_match.group("currency"))
        code_match = self._CURRENCY_CODE_RE.search(value)
        return self._normalize_unpaired_currency_token(code_match.group("currency")) if code_match else None

    def _normalize_currency_token(self, token: str) -> str:
        """Normalize a currency code, symbol, or name to an ISO-like code."""

        cleaned = token.strip()
        for alias, code in self._CURRENCY_ALIAS_CODES.items():
            if cleaned.casefold() == alias.casefold():
                return code
        return cleaned.upper()

    def _normalize_unpaired_currency_token(self, token: str) -> str | None:
        """Normalize standalone currency text while avoiding word false positives."""

        normalized = self._normalize_currency_token(token)
        if normalized in self._AMBIGUOUS_UNPAIRED_CURRENCY_CODES:
            return None
        return normalized
