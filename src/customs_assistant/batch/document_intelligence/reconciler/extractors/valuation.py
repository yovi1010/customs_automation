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
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
    InsuranceAmountSemanticLevel,
    InsuranceCoverageStatus,
    InsuranceEvidence,
    InsuranceMonetaryFact,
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

    _MEASUREMENT_UNIT_CURRENCY_TOKENS = {"KG", "KGS", "KGM"}
    _MEASUREMENT_CONTEXT_RE = re.compile(
        r"\b(?:gross|brutto|bruto|net|weight|gewicht|kilogram|kg|kgs|kgm|"
        r"packing|packages?|pallets?|big\s*bags?|bigbags?|bags?|cartons?|"
        r"cases?|boxes?|colli|kolli|quantity|qty|miktar|количество|тегло)\b",
        flags=re.IGNORECASE,
    )
    _PER_UNIT_DENOMINATOR_RE = re.compile(
        r"^\s*/\s*\d{1,6}(?:[.,]\d+)?\s*"
        r"(?:kg|kgs|kgm|g|grams?|lb|lbs|pounds?|mt|t|tons?|tonnes?|pcs?|pieces?|units?|"
        r"packages?|pallets?|big\s*bags?|bigbags?|bags?|cartons?|cases?|"
        r"boxes?|colli|kolli)\b",
        flags=re.IGNORECASE,
    )
    _MEASUREMENT_UNIT_AFTER_AMOUNT_RE = re.compile(
        r"^\s*(?:kg|kgs|kgm|g|grams?|lb|lbs|pounds?|mt|t|tons?|tonnes?|"
        r"pcs?|pieces?|units?|packages?|pallets?|big\s*bags?|bigbags?|"
        r"bags?|cartons?|cases?|boxes?|colli|kolli)\b",
        flags=re.IGNORECASE,
    )
    _SLASH_SEPARATOR_VALUE_CONTEXT_RE = re.compile(
        r"\b(?:goods\s+value|invoice\s+total|grand\s+total|line\s+total|"
        r"subtotal|total|value)\b",
        flags=re.IGNORECASE,
    )
    _MONETARY_AMOUNT_SHAPE_RE = re.compile(
        r"(?:\d{1,3}(?:[.,\s]\d{3})+|\d+)(?:[.,]\d{2})?$"
    )
    _STANDALONE_CURRENCY_CONTEXT_RE = re.compile(
        r"\b(?:currency|curr\.?|ccy|amount|total|invoice\s+total|grand\s+total|"
        r"goods\s+value|value|price|unit\s+price|line\s+total|subtotal|"
        r"валута|стойност|сума|общо)\b",
        flags=re.IGNORECASE,
    )
    _EXPLICIT_CURRENCY_LABEL_RE = re.compile(
        r"\b(?:currency|curr\.?|ccy|invoice\s+currency|transaction\s+currency|валута)\b",
        flags=re.IGNORECASE,
    )
    _CURRENCY_ARTIFACT_CONTEXT_RE = re.compile(
        r"\b(?:date|дата|tarih|datum|fecha|data|address|street|road|"
        r"mah\.?|mahallesi|caddesi|sok\.?|sokak|no\.?|nr\.?|"
        r"iban|swift|bic|bank|account|acct\.?|branch|beneficiary|"
        r"hesap|hesap\s+no|şube|sube)\b",
        flags=re.IGNORECASE,
    )
    _AMOUNT_WORDS_CURRENCY_ARTIFACT_RE = re.compile(
        r"\b(?:amount\s+only|amount\s+in\s+words|say(?:s)?|словом)\b"
        r".*[A-Za-zА-Яа-я]{3,}\s*(?:usdollars?|us\s*dollars?|eur|euros?|"
        r"euro|gbp|pounds?|bgn|leva?)\s*%?\s*20\b",
        flags=re.IGNORECASE,
    )

    _INSURED_VALUE_LABEL_RE = re.compile(
        r"\b(?:insured\s+(?:value|amount|sum)|sum\s+insured|amount\s+insured)\b",
        flags=re.IGNORECASE,
    )
    _INSURANCE_PREMIUM_LABEL_RE = re.compile(
        r"\b(?:insurance\s+(?:premium|cost)|premium|cost\s+of\s+insurance)\b",
        flags=re.IGNORECASE,
    )
    _NOT_INSURED_RE = re.compile(
        r"не\s+е\s+застрахована|"
        r"\b(?:is\s+)?not\s+insured\b|"
        r"\bno\s+insurance\b",
        flags=re.IGNORECASE,
    )
    _LIABILITY_LIMIT_RE = re.compile(
        r"\b(?:maximum\s+liability|liability\s+limit|policy\s+limit)\b",
        flags=re.IGNORECASE,
    )
    _INSURANCE_REFERENCE_PATTERNS = {
        "invoice_reference": re.compile(
            r"\b(?:invoice\s*(?:no\.?|number|reference|ref\.?)|inv\.?\s*no\.?)\s*[:#-]?\s*"
            r"(?P<value>[A-Z0-9][A-Z0-9./_-]{2,})",
            flags=re.IGNORECASE,
        ),
        "shipment_reference": re.compile(
            r"\b(?:shipment\s*(?:reference|ref\.?)|b/?l\s*(?:no\.?|number|reference|ref\.?)|"
            r"bill\s+of\s+lading\s*(?:no\.?|number|reference))\s*[:#-]?\s*"
            r"(?P<value>[A-Z0-9][A-Z0-9./_-]{2,})",
            flags=re.IGNORECASE,
        ),
    }

    def _extract_insurance_evidence(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        document_type: DocumentType,
    ) -> InsuranceEvidence | None:
        """Extract semantically separated facts from an insurance document."""

        if document_type is not DocumentType.INSURANCE_CERTIFICATE:
            return None
        evidence = InsuranceEvidence()
        if self._NOT_INSURED_RE.search(normalized_text):
            evidence.coverage_status = InsuranceCoverageStatus.NOT_INSURED
            return evidence
        for line_number, raw_line in enumerate(normalized_text.splitlines(), 1):
            line = raw_line.strip()
            if not line:
                continue
            if self._LIABILITY_LIMIT_RE.search(line):
                continue
            amount_text = self._amount_text_from_line(line)
            if amount_text and self._INSURED_VALUE_LABEL_RE.search(line):
                evidence.insured_value = self._insurance_monetary_fact(
                    key="insurance.insured_value",
                    label="Insured value",
                    amount_text=amount_text,
                    line=line,
                    line_number=line_number,
                    filename=filename,
                    source_type=source_type,
                    semantic_level=InsuranceAmountSemanticLevel.INSURED_VALUE,
                )
                continue
            if amount_text and self._INSURANCE_PREMIUM_LABEL_RE.search(line):
                evidence.premium_or_cost = self._insurance_monetary_fact(
                    key="insurance.premium_or_cost",
                    label="Insurance premium or cost",
                    amount_text=amount_text,
                    line=line,
                    line_number=line_number,
                    filename=filename,
                    source_type=source_type,
                    semantic_level=InsuranceAmountSemanticLevel.PREMIUM_OR_COST,
                )
                continue
            for field_name, pattern in self._INSURANCE_REFERENCE_PATTERNS.items():
                if match := pattern.search(line):
                    setattr(
                        evidence,
                        field_name,
                        self._insurance_evidence_fact(
                            key=f"insurance.{field_name}",
                            label=field_name.replace("_", " ").title(),
                            value=match.group("value").strip(" .,:;"),
                            line=line,
                            line_number=line_number,
                            filename=filename,
                            source_type=source_type,
                            confidence_key="insurance_reference",
                        ),
                    )
                    break
            else:
                if match := re.search(
                    r"\bcoverage\s+(?:start|from|effective\s+date)\s*[:#-]?\s*"
                    r"(?P<value>\d{4}-\d{2}-\d{2}|\d{1,2}[./]\d{1,2}[./]\d{4})",
                    line,
                    flags=re.IGNORECASE,
                ):
                    evidence.coverage_start = self._insurance_evidence_fact(
                        key="insurance.coverage_start",
                        label="Coverage start",
                        value=match.group("value"),
                        line=line,
                        line_number=line_number,
                        filename=filename,
                        source_type=source_type,
                        confidence_key="insurance_reference",
                    )
                elif match := re.search(
                    r"\binsured\s+party\s*[:#-]?\s*(?P<value>.+)$",
                    line,
                    flags=re.IGNORECASE,
                ):
                    evidence.insured_party = self._insurance_evidence_fact(
                        key="insurance.insured_party",
                        label="Insured party",
                        value=match.group("value").strip(),
                        line=line,
                        line_number=line_number,
                        filename=filename,
                        source_type=source_type,
                        confidence_key="insurance_context",
                    )
                elif match := re.search(
                    r"\bgoods(?:\s+description)?\s*[:#-]?\s*(?P<value>.+)$",
                    line,
                    flags=re.IGNORECASE,
                ):
                    evidence.goods_description = self._insurance_evidence_fact(
                        key="insurance.goods_description",
                        label="Insured goods",
                        value=match.group("value").strip(),
                        line=line,
                        line_number=line_number,
                        filename=filename,
                        source_type=source_type,
                        confidence_key="insurance_context",
                    )
                elif match := re.search(
                    r"\broute\s*[:#-]?\s*(?P<from>[^|;,]+?)\s+to\s+(?P<to>[^|;,]+)$",
                    line,
                    flags=re.IGNORECASE,
                ):
                    evidence.route_from = self._insurance_evidence_fact(
                        key="insurance.route_from",
                        label="Insurance route from",
                        value=match.group("from").strip(),
                        line=line,
                        line_number=line_number,
                        filename=filename,
                        source_type=source_type,
                        confidence_key="insurance_context",
                    )
                    evidence.route_to = self._insurance_evidence_fact(
                        key="insurance.route_to",
                        label="Insurance route to",
                        value=match.group("to").strip(),
                        line=line,
                        line_number=line_number,
                        filename=filename,
                        source_type=source_type,
                        confidence_key="insurance_context",
                    )
        if evidence.insured_value is not None:
            evidence.coverage_status = InsuranceCoverageStatus.COVERED
        return evidence if evidence.facts() or evidence.coverage_status is not InsuranceCoverageStatus.UNKNOWN else None

    def _insurance_monetary_fact(
        self,
        *,
        key: str,
        label: str,
        amount_text: str,
        line: str,
        line_number: int,
        filename: str,
        source_type: str,
        semantic_level: InsuranceAmountSemanticLevel,
    ) -> InsuranceMonetaryFact:
        """Build one typed insurance amount from a labeled source line."""

        currency = self._currency_from_text(amount_text) or ""
        fact = self._insurance_evidence_fact(
            key=key,
            label=label,
            value=amount_text,
            line=line,
            line_number=line_number,
            filename=filename,
            source_type=source_type,
            confidence_key="insurance_amount",
            material=True,
            requires_confirmation=True,
        )
        return InsuranceMonetaryFact(
            amount=fact,
            currency=currency,
            semantic_level=semantic_level,
        )

    @staticmethod
    def _insurance_evidence_fact(
        *,
        key: str,
        label: str,
        value: str,
        line: str,
        line_number: int,
        filename: str,
        source_type: str,
        confidence_key: str,
        material: bool = False,
        requires_confirmation: bool = False,
    ) -> EvidenceFact:
        """Build a source-anchored insurance evidence fact."""

        confidence = reconciler_confidence(confidence_key)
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
        )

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
            if re.search(r"\b(?:cancell?ation|cancelled|canceled|penalt(?:y|ies)|if\s+cancel)\b", line, re.IGNORECASE):
                continue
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

        if self._line_is_amount_words_currency_artifact(line):
            return None
        matches = list(self._CURRENCY_RE.finditer(line)) + list(
            self._CURRENCY_PREFIX_RE.finditer(line)
        )
        matches = [
            match
            for match in matches
            if not self._currency_match_is_measurement_unit(line, match)
            and not self._currency_match_is_artifact(line, match)
            and not self._currency_match_is_slash_ratio(line, match)
            and not self._currency_amount_match_is_quantity(line, match)
        ]
        if matches:
            match = sorted(matches, key=lambda item: item.start())[-1]
            return (
                f"{match.group('amount')} "
                f"{self._normalize_currency_token(match.group('currency'))}"
            )
        context_amount = self._amount_text_from_context_currency(line)
        if context_amount:
            return context_amount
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
            integer_part = normalized.split(",", 1)[0].lstrip("+-")
            is_decimal = len(decimal_part) != 3 or integer_part == "0"
            normalized = normalized.replace(",", ".") if is_decimal else normalized.replace(",", "")
        elif normalized.count(".") > 1:
            normalized = normalized.replace(".", "")
        elif "." in normalized:
            integer_part, decimal_part = normalized.rsplit(".", 1)
            if len(decimal_part) == 3 and integer_part.lstrip("+-") != "0" and 1 <= len(integer_part.lstrip("+-")) <= 3:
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

        for suffix_match in self._CURRENCY_RE.finditer(value):
            if not self._currency_match_is_measurement_unit(
                value,
                suffix_match,
            ) and not self._currency_match_is_slash_ratio(
                value,
                suffix_match,
            ) and not self._currency_amount_match_is_quantity(
                value,
                suffix_match,
            ) and not self._currency_match_is_artifact(value, suffix_match):
                return self._normalize_currency_token(suffix_match.group("currency"))
        for prefix_match in self._CURRENCY_PREFIX_RE.finditer(value):
            if not self._currency_match_is_measurement_unit(
                value,
                prefix_match,
            ) and not self._currency_match_is_slash_ratio(
                value,
                prefix_match,
            ) and not self._currency_amount_match_is_quantity(
                value,
                prefix_match,
            ) and not self._currency_match_is_artifact(value, prefix_match):
                return self._normalize_currency_token(prefix_match.group("currency"))
        for code_match in self._CURRENCY_CODE_RE.finditer(value):
            if self._currency_match_is_measurement_unit(value, code_match):
                continue
            if self._currency_match_is_artifact(value, code_match):
                continue
            normalized = self._normalize_unpaired_currency_token(
                code_match.group("currency"),
                context=value[
                    max(0, code_match.start() - 64) : min(
                        len(value),
                        code_match.end() + 64,
                    )
                ],
            )
            if normalized:
                return normalized
        return None

    def _amount_text_from_context_currency(self, line: str) -> str | None:
        """Return amount text when a nearby header/name supplies currency."""

        for amount_match in reversed(list(re.finditer(self._AMOUNT_PATTERN, line or ""))):
            if self._amount_span_is_slash_ratio(
                line,
                amount_match.start(),
                amount_match.end(),
            ):
                continue
            window = line[
                max(0, amount_match.start() - 64) : min(
                    len(line),
                    amount_match.end() + 64,
                )
            ]
            currency = self._currency_from_text(window)
            if currency:
                return f"{amount_match.group(0)} {currency}"
        return None

    def _currency_match_is_measurement_unit(self, line: str, match: re.Match[str]) -> bool:
        """Return whether a currency-looking token is actually a weight/package unit."""

        currency = self._normalize_currency_token(match.group("currency"))
        if currency not in self._MEASUREMENT_UNIT_CURRENCY_TOKENS:
            return False
        start = max(0, match.start() - 80)
        end = min(len(line), match.end() + 80)
        window = line[start:end]
        if self._MEASUREMENT_CONTEXT_RE.search(window):
            return True
        if self._EXPLICIT_CURRENCY_LABEL_RE.search(window):
            return False
        return currency in {"KG", "KGS", "KGM"}

    @classmethod
    def _amount_span_is_slash_ratio(cls, text: str, start: int, end: int) -> bool:
        """Return whether an amount span is one side of a product ratio."""

        start, end = cls._expand_numeric_token_span(text, start, end)
        if cls._amount_span_is_numbered_separator(text, start, end):
            return False
        before = text[max(0, start - 16) : start]
        after = text[end : min(len(text), end + 16)]
        return bool(
            re.search(r"\d\s*/\s*$", before)
            or re.search(r"^\s*/\s*\d", after)
        )

    @staticmethod
    def _expand_numeric_token_span(text: str, start: int, end: int) -> tuple[int, int]:
        """Expand a partial amount span to include decimal separators."""

        while start > 0:
            previous = text[start - 1]
            if previous.isdigit():
                start -= 1
                continue
            if (
                previous in ".,"
                and start > 1
                and text[start - 2].isdigit()
                and end > start
                and text[start : start + 1].isdigit()
            ):
                start -= 1
                continue
            break
        while end < len(text):
            current = text[end : end + 1]
            if current.isdigit():
                end += 1
                continue
            if (
                current in ".,"
                and end > start
                and text[end - 1].isdigit()
                and end + 1 < len(text)
                and text[end + 1].isdigit()
            ):
                end += 1
                continue
            break
        return start, end

    @classmethod
    def _amount_span_is_numbered_separator(cls, text: str, start: int, end: int) -> bool:
        """Return whether a slash before an amount is a row/field separator."""

        amount_text = text[start:end].strip()
        if not cls._MONETARY_AMOUNT_SHAPE_RE.search(amount_text):
            return False
        before = text[max(0, start - 64) : start]
        marker = re.search(r"(?P<marker>\d{1,3})(?P<separator_space>\s+)/\s*$", before)
        if marker is None:
            return False
        if cls._SLASH_SEPARATOR_VALUE_CONTEXT_RE.search(before):
            return True
        prefix_before_marker = before[: marker.start()]
        if re.search(r"[A-Za-zА-Яа-я]", prefix_before_marker):
            return False
        return cls._amount_text_is_strong_monetary_separator_value(amount_text)

    @staticmethod
    def _amount_text_is_strong_monetary_separator_value(amount_text: str) -> bool:
        """Return whether an unlabeled slash tail is likely a monetary value."""

        digits = re.sub(r"\D", "", amount_text)
        return bool(re.search(r"[,.]", amount_text)) or len(digits) >= 3

    def _currency_match_is_slash_ratio(self, line: str, match: re.Match[str]) -> bool:
        """Return whether a currency amount match is actually a product ratio."""

        if self._currency_match_has_per_unit_denominator(line, match):
            return False
        return self._amount_span_is_slash_ratio(
            line,
            match.start("amount"),
            match.end("amount"),
        )

    def _currency_match_has_per_unit_denominator(
        self,
        line: str,
        match: re.Match[str],
    ) -> bool:
        """Return whether a currency amount match is a per-unit price."""

        denominator_start = max(match.end("amount"), match.end("currency"))
        denominator_window = line[denominator_start : min(len(line), denominator_start + 32)]
        return bool(self._PER_UNIT_DENOMINATOR_RE.search(denominator_window))

    def _currency_amount_match_is_quantity(self, line: str, match: re.Match[str]) -> bool:
        """Return whether a currency amount match is followed by a quantity unit."""

        after_amount = line[match.end("amount") : min(len(line), match.end("amount") + 32)]
        return bool(self._MEASUREMENT_UNIT_AFTER_AMOUNT_RE.search(after_amount))

    def _line_is_amount_words_currency_artifact(self, line: str) -> bool:
        """Return whether a line is an amount-in-words OCR artifact."""

        return bool(self._AMOUNT_WORDS_CURRENCY_ARTIFACT_RE.search(line or ""))

    def _currency_match_is_artifact(self, line: str, match: re.Match[str]) -> bool:
        """Return whether a currency-looking token is date/address OCR noise."""

        start = max(0, match.start() - 64)
        end = min(len(line), match.end() + 64)
        window = line[start:end]
        return bool(
            self._CURRENCY_ARTIFACT_CONTEXT_RE.search(window)
            and not self._EXPLICIT_CURRENCY_LABEL_RE.search(window)
        )

    def _line_has_measurement_context(self, line: str) -> bool:
        """Return whether a line appears to describe quantity, package, or weight."""

        return bool(self._MEASUREMENT_CONTEXT_RE.search(line))

    def _normalize_currency_token(self, token: str) -> str:
        """Normalize a currency code, symbol, or name to an ISO-like code."""

        cleaned = token.strip().replace("%20", " ")
        for alias, code in self._CURRENCY_ALIAS_CODES.items():
            if cleaned.casefold() == alias.casefold():
                return code
        return cleaned.upper()

    def _normalize_unpaired_currency_token(
        self,
        token: str,
        *,
        context: str = "",
    ) -> str | None:
        """Normalize standalone currency text while avoiding word false positives."""

        normalized = self._normalize_currency_token(token)
        if normalized in self._AMBIGUOUS_UNPAIRED_CURRENCY_CODES:
            return None
        if context:
            compact_context = re.sub(r"\s+", " ", context).strip(" ,.;:()")
            compact_token = token.strip(" ,.;:()")
            if compact_context.casefold() != compact_token.casefold():
                if self._CURRENCY_ARTIFACT_CONTEXT_RE.search(
                    context,
                ) and not self._EXPLICIT_CURRENCY_LABEL_RE.search(context):
                    return None
                if self._context_has_slash_ratio_currency(
                    context,
                ) and not (
                    self._EXPLICIT_CURRENCY_LABEL_RE.search(context)
                    or self._context_has_monetary_amount_signal(context)
                ):
                    return None
                if not (
                    self._STANDALONE_CURRENCY_CONTEXT_RE.search(context)
                    or self._context_has_non_ratio_amount(context)
                ):
                    return None
        return normalized

    def _context_has_slash_ratio_currency(self, context: str) -> bool:
        """Return whether context has a currency match rejected as a ratio."""

        matches = list(self._CURRENCY_RE.finditer(context)) + list(
            self._CURRENCY_PREFIX_RE.finditer(context)
        )
        return any(self._currency_match_is_slash_ratio(context, match) for match in matches)

    def _context_has_monetary_amount_signal(self, context: str) -> bool:
        """Return whether context has a non-ratio amount that can support currency."""

        for amount_match in re.finditer(self._AMOUNT_PATTERN, context):
            if self._amount_span_is_slash_ratio(
                context,
                amount_match.start(),
                amount_match.end(),
            ):
                continue
            if self._bare_amount_match_is_quantity(context, amount_match):
                continue
            if self._amount_text_is_strong_monetary_separator_value(
                amount_match.group(0)
            ):
                return True
        return False

    def _bare_amount_match_is_quantity(self, line: str, match: re.Match[str]) -> bool:
        """Return whether a bare amount is followed by a quantity unit."""

        after_amount = line[match.end() : min(len(line), match.end() + 32)]
        return bool(self._MEASUREMENT_UNIT_AFTER_AMOUNT_RE.search(after_amount))

    def _context_has_non_ratio_amount(self, context: str) -> bool:
        """Return whether context has an amount-like token that is not a ratio."""

        for amount_match in re.finditer(self._AMOUNT_PATTERN, context):
            if not self._amount_span_is_slash_ratio(
                context,
                amount_match.start(),
                amount_match.end(),
            ):
                return True
        return False
