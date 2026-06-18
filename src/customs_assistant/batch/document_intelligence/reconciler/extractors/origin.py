# ruff: noqa
"""Origin evidence extraction helpers."""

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


class OriginExtractorMixin:
    """Mixin for origin evidence extraction helpers."""

    _COUNTRY_VALUE_LABELS: tuple[str, ...] = (
        "country of origin",
        "declared origin",
        "claimed origin",
        "preferential origin",
        "origin country",
        "country",
        "origin",
        "ursprung",
        "ursprungsland",
        "from",
        "pays d'origine",
        "pays d origine",
        "pays origine",
        "origine",
        "държава на произход",
        "страна на произход",
    )

    def _extract_origin_evidence(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_codes: list[str] | None = None,
    ) -> DocumentOriginEvidence:
        """Extract origin proof, country, supplier, and BOM evidence."""

        evidence = DocumentOriginEvidence()
        applied_language_codes = normalize_language_codes(language_codes or ["en"])
        lines = normalized_text.splitlines()
        origin_country_labels = (
            "country of origin",
            "declared origin",
            "claimed origin",
            "preferential origin",
            "origin country",
            "pays d'origine",
            "pays d origine",
            "pays origine",
            "origin",
            "ursprung",
            "ursprungsland",
            "origine",
            "държава на произход",
            "страна на произход",
        )
        for line_index, line in enumerate(lines):
            line_number = line_index + 1
            stripped = line.strip()
            if not stripped:
                continue
            if evidence.proof_type is None:
                origin_match = match_any_signal(
                    stripped,
                    group_aliases(applied_language_codes, "proof_of_origin_signals"),
                )
                for proof_type, pattern in self._PROOF_PATTERNS:
                    if pattern.search(stripped):
                        evidence.proof_type = self._make_fact(
                            key="origin.proof_type",
                            value=proof_type,
                            label="Proof of origin",
                            filename=filename,
                            source_type=source_type,
                            line=stripped,
                            line_number=line_number,
                            confidence=reconciler_confidence("origin_proof_type"),
                            material=True,
                            requires_confirmation=True,
                            notes="Proof type detected from OCR text.",
                        )
                        break
                if evidence.proof_type is None and origin_match is not None:
                    evidence.proof_type = self._make_fact(
                        key="origin.proof_type",
                        value=origin_match.alias,
                        label="Proof of origin",
                        filename=filename,
                        source_type=source_type,
                        line=stripped,
                        line_number=line_number,
                        confidence=reconciler_confidence("origin_proof_alias"),
                        material=True,
                        requires_confirmation=True,
                        notes="Proof type detected from multilingual OCR text.",
                    )

            if evidence.supplier_declaration is None and self._line_has_any_label(
                stripped,
                group_aliases(applied_language_codes, "supplier_declaration_signals"),
            ):
                evidence.supplier_declaration = self._make_fact(
                    key="origin.supplier_declaration",
                    value=stripped[:240],
                    label="Supplier declaration",
                    filename=filename,
                    source_type=source_type,
                    line=stripped,
                    line_number=line_number,
                    confidence=reconciler_confidence("origin_supplier_declaration"),
                    material=True,
                    requires_confirmation=True,
                    notes="Supplier declaration wording found in supporting document.",
                )

            if evidence.claimed_origin is None:
                origin_value = self._extract_country_line_value(
                    stripped,
                    origin_country_labels,
                    context_values=self._nearby_country_context_values(
                        stripped,
                        lines=lines,
                        line_index=line_index,
                        labels=origin_country_labels,
                    ),
                )
                if origin_value:
                    evidence.claimed_origin = self._make_fact(
                        key="origin.claimed_origin",
                        value=origin_value,
                        label="Claimed origin",
                        filename=filename,
                        source_type=source_type,
                        line=stripped,
                        line_number=line_number,
                        confidence=reconciler_confidence("origin_claimed_country"),
                        material=True,
                        requires_confirmation=True,
                        notes="Claimed origin country found in OCR text.",
                    )

            if evidence.dispatch_country is None:
                dispatch_value = self._extract_country_line_value(
                    stripped,
                    (
                        "country of dispatch",
                        "dispatch country",
                        "dispatch from",
                        "shipped from",
                        "exported from",
                        "държава на изпращане",
                        "страна на изпращане",
                    ),
                )
                if dispatch_value:
                    evidence.dispatch_country = self._make_fact(
                        key="origin.dispatch_country",
                        value=dispatch_value,
                        label="Country of dispatch",
                        filename=filename,
                        source_type=source_type,
                        line=stripped,
                        line_number=line_number,
                        confidence=reconciler_confidence("origin_dispatch_country"),
                        material=True,
                        requires_confirmation=True,
                        notes="Dispatch country found in OCR text.",
                    )

            bom_match = self._BOM_LINE_RE.search(stripped)
            bom_tail = self._label_tail_from_line(
                stripped,
                group_aliases(applied_language_codes, "bom_signals"),
            )
            if bom_match or bom_tail:
                component_text = bom_match.group("text") if bom_match else bom_tail or ""
                component = self._parse_bom_component(component_text, stripped)
                if component:
                    evidence.bom_facts.append(
                        self._make_fact(
                            key="origin.bom_component",
                            value=component,
                            label="BOM component",
                            filename=filename,
                            source_type=source_type,
                            line=stripped,
                            line_number=line_number,
                            confidence=reconciler_confidence("origin_bom_component"),
                            material=True,
                            requires_confirmation=True,
                            notes="BOM or input material line found in OCR text.",
                        )
                    )

        return evidence

    def _extract_country_line_value(
        self,
        line: str,
        labels: Sequence[str],
        *,
        context_values: Sequence[str] = (),
    ) -> str | None:
        """Extract a country-like value following one of the labels."""

        for label in sorted(labels, key=len, reverse=True):
            pattern = re.compile(
                rf"\b{re.escape(label)}\b\s*(?:[:\-]|\s+-\s+)?\s*(?P<value>.*)$",
                re.IGNORECASE,
            )
            match = pattern.search(line)
            if not match:
                continue
            country_value = self._country_value_from_text(match.group("value"), labels)
            if country_value:
                return country_value
            for context_value in (
                *self._same_row_country_context_values(line, label),
                *context_values,
            ):
                country_value = self._country_value_from_text(context_value, labels)
                if country_value:
                    return country_value
        return None

    def _nearby_country_context_values(
        self,
        line: str,
        *,
        lines: Sequence[str],
        line_index: int,
        labels: Sequence[str],
    ) -> list[str]:
        """Return candidate country values from nearby OCR/table context."""

        context_values = list(self._same_row_country_context_values(line, None))
        for following_line in lines[line_index + 1 : line_index + 3]:
            stripped = following_line.strip()
            if not stripped:
                continue
            if self._line_has_any_label(stripped, labels) and not self._country_value_from_text(stripped, labels):
                continue
            context_values.append(stripped)
            context_values.extend(self._following_table_cells(stripped, 0))
            break
        return context_values

    def _same_row_country_context_values(
        self,
        line: str,
        label: str | None,
    ) -> list[str]:
        """Return table-cell values to the right of an origin label cell."""

        cells = self._table_cells(line)
        if len(cells) < 2:
            return []
        for index, cell in enumerate(cells[:-1]):
            if label is not None:
                if re.search(rf"\b{re.escape(label)}\b", cell, flags=re.IGNORECASE):
                    return self._following_table_cells(line, index + 1)
            elif self._line_has_any_label(cell, self._COUNTRY_VALUE_LABELS):
                return self._following_table_cells(line, index + 1)
        return []

    def _following_table_cells(self, line: str, start_index: int) -> list[str]:
        """Return non-empty cells from a delimited OCR row."""

        return [cell for cell in self._table_cells(line)[start_index:] if cell]

    @staticmethod
    def _table_cells(line: str) -> list[str]:
        """Split an OCR row into likely table cells."""

        if "|" in line:
            return [cell.strip(" ,.;:-") for cell in line.strip().strip("|").split("|")]
        if "\t" in line:
            return [cell.strip(" ,.;:-") for cell in line.split("\t")]
        return []

    def _country_value_from_text(
        self,
        value: str,
        labels: Sequence[str],
    ) -> str | None:
        """Return a country candidate from text after rejecting label fragments."""

        cleaned = self._strip_repeated_country_labels(value, labels)
        if cleaned and self._is_country_label_fragment(cleaned):
            logger.info('origin.country_label_fragment_rejected value="%s"', cleaned.strip())
            return None
        if not cleaned:
            if value.strip():
                logger.info('origin.country_label_fragment_rejected value="%s"', value.strip())
            return None
        cleaned = re.split(
            r"\b(?:invoice|certificate|statement|declaration|hs|cn|taric|date|no\.?)\b",
            cleaned,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        cleaned = cleaned.strip(" |,.;:-")
        if cleaned and self._is_country_label_fragment(cleaned):
            logger.info('origin.country_label_fragment_rejected value="%s"', cleaned.strip())
            return None
        if not cleaned:
            return None
        value_match = self._COUNTRY_VALUE_RE.search(cleaned)
        if not value_match:
            return None
        country_value = value_match.group(1).strip(" |,.;:-")
        if self._is_country_label_fragment(country_value):
            logger.info('origin.country_label_fragment_rejected value="%s"', country_value.strip())
            return None
        return country_value

    def _strip_repeated_country_labels(
        self,
        value: str,
        labels: Sequence[str],
    ) -> str:
        """Remove bilingual label tails before country-value detection."""

        text = re.sub(r"\s+", " ", value).strip(" |,.;:-")
        label_candidates = tuple(dict.fromkeys([*labels, *self._COUNTRY_VALUE_LABELS]))
        for _ in range(4):
            previous = text
            for label in sorted(label_candidates, key=len, reverse=True):
                text = re.sub(
                    rf"^(?:[-:/|]\s*)?{re.escape(label)}\s*[:#-]?\s*",
                    "",
                    text,
                    flags=re.IGNORECASE,
                ).strip(" |,.;:-")
            if text == previous:
                break
        return text

    def _is_country_label_fragment(self, value: str) -> bool:
        """Return whether a candidate value is only an origin label fragment."""

        normalized = " ".join(value.replace("’", "'").casefold().split()).strip(" ,.;:-")
        fragments = {
            "country",
            "origin",
            "country of origin",
            "origin country",
            "declared origin",
            "claimed origin",
            "preferential origin",
            "ursprung",
            "ursprungsland",
            "pays d",
            "pays d'origine",
            "pays d origine",
            "pays origine",
            "origine",
        }
        return normalized in fragments or any(
            normalized == fragment or normalized.startswith(f"{fragment} ")
            for fragment in fragments
        )

    def _parse_bom_component(
        self,
        component_text: str,
        full_line: str,
    ) -> dict[str, object] | None:
        """Parse a BOM/input line into a lightweight component record."""

        text = re.sub(r"\s+", " ", component_text).strip(" ,.;:-")
        if len(text) < 3:
            return None
        component: dict[str, object] = {"component": self._clean_component_name(text)}
        hs_match = self._HS_CODE_RE.search(full_line) or self._HS_CODE_RE.search(text)
        if hs_match:
            component["hs_code"] = re.sub(r"\D", "", hs_match.group(1))
        country = self._extract_country_line_value(
            full_line,
            ("country", "origin", "origin country", "from"),
        )
        if country:
            component["country"] = country
        value_match = self._CURRENCY_RE.search(full_line)
        if value_match:
            component["value"] = (
                f"{value_match.group('amount')} {self._normalize_currency_token(value_match.group('currency'))}"
            )
        else:
            percent_match = re.search(r"\b\d+(?:[.,]\d+)?\s*%", full_line)
            if percent_match:
                component["value"] = percent_match.group(0)
        return component

    def _clean_component_name(self, text: str) -> str:
        """Remove common HS/country/value tails from a component name."""

        name = self._HS_CODE_RE.sub("", text)
        name = re.sub(
            r"^(?:component|input|material|bom)\s*[:\-]?\s*",
            "",
            name,
            flags=re.IGNORECASE,
        )
        name = re.sub(
            r"\b(?:origin|country|from|value|exw)\b\s*[:\-]?.*$",
            "",
            name,
            flags=re.IGNORECASE,
        )
        name = re.sub(r"\b\d+(?:[.,]\d+)?\s*%.*$", "", name)
        name = self._CURRENCY_RE.sub("", name)
        name = name.strip(" ,.;:-")
        return name or text[:80]
