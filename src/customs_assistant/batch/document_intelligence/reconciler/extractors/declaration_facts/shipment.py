# ruff: noqa
"""Shipment declaration fact extraction helpers."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence.field_evidence import count_follows_product_ratio

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from customs_assistant.batch.document_intelligence.reconciler.calibration import reconciler_confidence
from customs_assistant.batch.document_intelligence.conflicts import normalize_conflict_value
from customs_assistant.batch.document_intelligence.measurement_promotion import (
    promote_measurement_families,
)
from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationAmountSemanticLevel,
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
    FieldValueOrigin,
    LogisticsFactRejection,
    PackageContainerRow,
    TransportEvidence,
    ValuationEvidence,
)
from customs_assistant.batch.document_intelligence.reconciler.hs_cn_taric import (
    extract_labeled_tariff_code_facts,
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
from customs_assistant.batch.document_intelligence.table_columns import (
    resolve_table_column_role,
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


class ShipmentFactExtractorMixin:
    """Mixin for shipment declaration fact extraction helpers."""

    _INSTRUCTION_ONLY_DOCUMENT_TYPES = {
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.PROOF_OF_ORIGIN,
    }
    _INSTRUCTION_ONLY_TEXT_RE = re.compile(
        r"\b(?:notes?|instructions?|shall\s+be\s+completed|"
        r"belge\s+türkçe|belge\s+turkce|doldurulduğunda|dolduruldugunda|"
        r"ülkenin\s+iç\s+hukuk|ulkenin\s+ic\s+hukuk|"
        r"topluluğun\s+resmi|toplulugun\s+resmi|"
        r"menşe\s+şahadetnamesinin|mense\s+sahadetnamesinin|"
        r"başvuru\s+formunun|basvuru\s+formunun|"
        r"certificate\s+and\s+the\s+application|must\s+not\s+contain\s+erasures)\b",
        re.IGNORECASE,
    )
    _WEIGHT_UNIT_TOKEN = r"kg|kgs|kgm|kilograms?|mt|mts|t|tonnes?"
    _WEIGHT_AMOUNT_TOKEN = (
        r"(?<![\d])(?:\d{1,3}(?:[ \u00a0.,']\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
    )
    _PACKING_LIST_WEIGHT_HEADER_RE = re.compile(
        r"\b(?:net(?:to)?(?:\s+weight|\s+wt\.?)?|n\.?\s*w\.?|nw|neto|нето)\b"
        r".+\b(?:(?:total\s+)?gross(?:\s+weight|\s+wt\.?)?|g\.?\s*w\.?|gw|brutto|bruto|brüt|бруто)\b|"
        r"\b(?:(?:total\s+)?gross(?:\s+weight|\s+wt\.?)?|g\.?\s*w\.?|gw|brutto|bruto|brüt|бруто)\b"
        r".+\b(?:net(?:to)?(?:\s+weight|\s+wt\.?)?|n\.?\s*w\.?|nw|neto|нето)\b",
        re.IGNORECASE,
    )
    _PACKAGE_WEIGHT_RE = re.compile(
        r"\b(?P<label>"
        r"gross\s+weight|net\s+weight|netto\s*weight|nettogewicht|"
        r"brutto\s*weight|bruttogewicht|net\s+wt\.?|gross\s+wt\.?|"
        r"n\.?\s*w\.?|g\.?\s*w\.?|"
        r"бруто\s+тегло|нето\s+тегло|poids\s+brut|poids\s+net|"
        r"peso\s+(?:bruto|neto|netto|lordo)"
        r")\s*[:#-]?\s*"
        rf"(?P<amount>{_WEIGHT_AMOUNT_TOKEN})\s*(?P<unit>{_WEIGHT_UNIT_TOKEN})\b",
        re.IGNORECASE,
    )
    _FORM_CAPTION_WEIGHT_RE = re.compile(
        r"(?:"
        r"istatistik\s+numaras|"
        r"statistical\s+(?:ident(?:ification)?\s+)?(?:no|number|num)|"
        r"statistische[rsn]?\s+nummer|"
        r"статистическ|"
        r"num[eé]ro\s+statistique|"
        r"gross\s+weight\s+in\s+kgs?|"
        r"net\s+weight\s+in\s+kgs?|"
        r"rohgewicht(?:\s+in\s+kgs?)?|"
        r"nettogewicht(?:\s+in\s+kgs?)?|"
        r"poids\s+brut(?:\s+en\s+kgs?)?|"
        r"poids\s+net(?:\s+en\s+kgs?)?|"
        r"бруто\s+тегло\s+в|"
        r"нето\s+тегло\s+в"
        r")",
        re.IGNORECASE,
    )
    _INSTRUCTIONAL_IN_KG_RE = re.compile(
        r"\b(?:in|en|в|im)\s+kgs?\b",
        re.IGNORECASE,
    )
    _CONTACT_CONTEXT_RE = re.compile(
        r"\b(?:tel|fax|gsm|telefon(?:e)?|telephone|phone|mob(?:ile)?|e-?mail)\b",
        re.IGNORECASE,
    )
    _WEIGHT_TOTAL_LINE_RE = re.compile(
        r"\b(?:grand\s+)?total|sum|genel\s+toplam|общо|toplam\b",
        re.IGNORECASE,
    )
    _PER_UNIT_WEIGHT_RE = re.compile(
        r"\bper\s+(?:bag|bags|pc|pcs|piece|package|pallet)|/bag\b",
        re.IGNORECASE,
    )
    _HEADER_UNIT_RE = re.compile(
        r"\(\s*(?P<unit>kg|kgs|kgm|mt|t)\s*\)|\b(?P<bare>kg|kgs|kgm)\b\s*$",
        re.IGNORECASE,
    )
    _SLASH_NW_GW_RE = re.compile(
        rf"(?:n\.?\s*w\.?|nw|net(?:to)?(?:\s+weight)?)\s*/\s*"
        rf"(?:g\.?\s*w\.?|gw|gross(?:\s+weight)?)\s*[:#=]?\s*"
        rf"(?P<net>{_WEIGHT_AMOUNT_TOKEN})\s*/\s*(?P<gross>{_WEIGHT_AMOUNT_TOKEN})"
        rf"(?:\s*(?P<unit>{_WEIGHT_UNIT_TOKEN}))?\b",
        re.IGNORECASE,
    )
    _CARGO_MASS_RE = re.compile(
        rf"(?P<amount>{_WEIGHT_AMOUNT_TOKEN})\s*(?P<unit>{_WEIGHT_UNIT_TOKEN})\b",
        re.IGNORECASE,
    )
    _CERTIFICATE_FACE_TEXT_RE = re.compile(
        r"\b(?:exporter|consignee|description\s+of\s+goods|country\s+of\s+exportation|"
        r"country\s+of\s+destination|invoice\s+number)\b",
        re.IGNORECASE,
    )

    def _extract_declaration_facts(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        document_record: DocumentRecord,
        goods_candidates: list[GoodsLineCandidate],
        valuation_evidence: ValuationEvidence,
        origin_evidence: DocumentOriginEvidence,
        transport_evidence: TransportEvidence,
        language_codes: list[str] | None = None,
        raw_text: str = "",
    ) -> DeclarationFactBundle:
        """Extract typed declaration facts from one normalized document.

        Args:
            normalized_text: Line-oriented OCR or reviewer text.
            filename: Source file name.
            source_type: Source label, such as ocr_verified or mistral_ocr.
            document_record: Classified document metadata.
            goods_candidates: Goods candidates extracted from the document.
            valuation_evidence: Valuation facts already extracted.
            origin_evidence: Origin facts already extracted.
            transport_evidence: Transport facts already extracted.
            language_codes: Language packs applied to this document.
            raw_text: Original OCR text, used for HTML and space-aligned party tables.

        Returns:
            Grouped declaration facts with source anchors and warnings.
        """

        bundle = DeclarationFactBundle()
        if self._is_instruction_only_certificate_page(document_record, normalized_text):
            return bundle
        applied_language_codes = normalize_language_codes(language_codes or ["en"])
        certificate_like = document_record.document_type in self._INSTRUCTION_ONLY_DOCUMENT_TYPES
        currency_hint = None if certificate_like else self._currency_from_text(normalized_text)
        if currency_hint in {"KG", "KGS", "KGM"}:
            currency_hint = None
        lines = normalized_text.splitlines()
        allow_bare_invoice_date_label = document_record.document_type == DocumentType.COMMERCIAL_INVOICE
        country_labels = (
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
            "country of dispatch",
            "dispatch country",
            "dispatch from",
            "shipped from",
            "exported from",
            "country of exportation",
            "export country",
            "country of export",
            "ihrac ülkesi",
            "ihraç ülkesi",
            "ihrac ulkesi",
            "destination country",
            "country of destination",
            "destination",
            "ship to country",
            "varış ülkesi",
            "varis ulkesi",
            "seller country",
            "buyer country",
        )
        for line_index, line in enumerate(lines):
            line_number = line_index + 1
            stripped = line.strip()
            if not stripped:
                continue
            self._extract_line_declaration_facts(
                bundle,
                stripped,
                filename=filename,
                source_type=source_type,
                line_number=line_number,
                language_codes=applied_language_codes,
                currency_hint=currency_hint,
                following_line=lines[line_index + 1].strip() if line_index + 1 < len(lines) else "",
                country_context_values=self._nearby_country_context_values(
                    stripped,
                    lines=lines,
                    line_index=line_index,
                    labels=country_labels,
                ),
                allow_invoice_amount_facts=not certificate_like,
                allow_bare_invoice_date_label=allow_bare_invoice_date_label,
                allow_reference_invoice_number_label=(
                    document_record.document_type == DocumentType.COMMERCIAL_INVOICE
                ),
            )

        self._extract_package_container_rows(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
            document_type=document_record.document_type,
        )
        self._extract_numbered_box_band_facts(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
            language_codes=applied_language_codes,
        )
        self._extract_packing_list_column_weights(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
            document_type=document_record.document_type,
        )
        self._extract_document_weight_layouts(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
            document_type=document_record.document_type,
            language_codes=applied_language_codes,
        )
        if document_record.document_type == DocumentType.PACKING_LIST:
            self._attach_structured_package_rows(bundle, goods_candidates)
            self._retain_container_weight_total(bundle, normalized_text, filename=filename, source_type=source_type)
        self._resolve_package_totals(bundle)

        self._extract_invoice_header_table_facts(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
            language_codes=applied_language_codes,
        )
        self._extract_bulgarian_customs_party_table_facts(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
        )
        if document_record.document_type in self._INSTRUCTION_ONLY_DOCUMENT_TYPES:
            self._extract_certificate_party_table_facts(
                bundle,
                normalized_text,
                filename=filename,
                source_type=source_type,
            )
        self._extract_turkish_efatura_party_facts(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
        )
        self._extract_two_column_party_header_facts(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
            language_codes=applied_language_codes,
            raw_text=raw_text,
        )
        self._extract_multiline_party_declaration_facts(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
            language_codes=applied_language_codes,
        )
        self._extract_unlabelled_header_party_facts(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
            language_codes=applied_language_codes,
        )
        self._sync_invoice_party_aliases(
            bundle,
            normalized_text,
            language_codes=applied_language_codes,
        )
        if document_record.document_type == DocumentType.CMR:
            self._extract_cmr_party_boxes(bundle, normalized_text, filename=filename, source_type=source_type)
        self._add_evidence_backed_declaration_facts(
            bundle,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
            valuation_evidence=valuation_evidence,
        )
        bundle.goods.lines.extend(self._goods_declaration_lines_from_candidates(goods_candidates))
        self._attach_labeled_tariff_code_facts(
            bundle,
            extract_labeled_tariff_code_facts(
                normalized_text,
                filename=filename,
                source_type=source_type,
                page_number=(
                    document_record.page_range[0]
                    if len(document_record.page_range) == 1
                    else None
                ),
            ),
        )
        self._backfill_goods_value_from_invoice_lines(
            bundle,
            document_record=document_record,
            goods_candidates=goods_candidates,
            normalized_text=normalized_text,
        )
        self._sanitize_certificate_counterparty_facts(bundle, document_record)
        promote_measurement_families(bundle)
        return bundle

    def _is_instruction_only_certificate_page(
        self,
        document_record: DocumentRecord,
        normalized_text: str,
    ) -> bool:
        """Return whether a certificate segment is only form instructions."""

        if document_record.document_type not in self._INSTRUCTION_ONLY_DOCUMENT_TYPES:
            return False
        if not self._INSTRUCTION_ONLY_TEXT_RE.search(normalized_text):
            return False
        return len(self._CERTIFICATE_FACE_TEXT_RE.findall(normalized_text)) < 2

    def _sanitize_certificate_counterparty_facts(
        self,
        bundle: DeclarationFactBundle,
        document_record: DocumentRecord,
    ) -> None:
        """Keep certificate party evidence out of invoice seller/buyer roles."""

        if document_record.document_type not in self._INSTRUCTION_ONLY_DOCUMENT_TYPES:
            return
        bundle.parties.seller = None
        bundle.parties.buyer = None

    def _attach_labeled_tariff_code_facts(
        self,
        bundle: DeclarationFactBundle,
        facts: list[DeclarationFact],
    ) -> None:
        """Attach deterministic labeled tariff-code facts to goods context."""

        if not facts:
            return
        for fact in facts:
            line = self._matching_tariff_fact_goods_line(bundle.goods.lines, fact)
            self._append_declaration_alternative(bundle, fact)
            if line is not None:
                self._append_goods_line_supporting_fact(line, fact)

    def _matching_tariff_fact_goods_line(
        self,
        goods_lines: list[DeclarationGoodsLine],
        fact: DeclarationFact,
    ) -> DeclarationGoodsLine | None:
        """Return the goods line best supported by a tariff-code fact."""

        if len(goods_lines) == 1:
            return goods_lines[0]
        excerpt = " ".join(anchor.excerpt for anchor in fact.anchors if anchor.excerpt)
        excerpt_tokens = self._tariff_fact_match_tokens(excerpt)
        if not excerpt_tokens:
            return None
        best_line: DeclarationGoodsLine | None = None
        best_score = 0
        for line in goods_lines:
            if line.description is None:
                continue
            description_tokens = self._tariff_fact_match_tokens(str(line.description.value or ""))
            if not description_tokens:
                continue
            score = len(excerpt_tokens & description_tokens)
            if score > best_score:
                best_line = line
                best_score = score
        return best_line if best_score >= 2 else None

    @staticmethod
    def _tariff_fact_match_tokens(value: str) -> set[str]:
        """Return significant tokens for matching code facts to goods rows."""

        normalized = re.sub(r"([A-Za-z])(\d)", r"\1 \2", value)
        normalized = re.sub(r"(\d)([A-Za-z])", r"\1 \2", normalized)
        return {
            token
            for token in re.split(r"\W+", normalized.casefold())
            if len(token) >= 3 or token.isdigit()
        }

    def _append_goods_line_supporting_fact(
        self,
        line: DeclarationGoodsLine,
        fact: DeclarationFact,
    ) -> None:
        """Append a supporting fact to a goods line once."""

        key = self._fact_dedup_key(fact)
        existing = {
            self._fact_dedup_key(existing_fact)
            for existing_fact in line.supporting_facts
        }
        if key not in existing:
            line.supporting_facts.append(fact.model_copy(deep=True))

    def _append_declaration_alternative(
        self,
        bundle: DeclarationFactBundle,
        fact: DeclarationFact,
    ) -> None:
        """Retain an unmatched deterministic fact without duplicates."""

        key = self._fact_dedup_key(fact)
        existing = {
            self._fact_dedup_key(existing_fact)
            for existing_fact in bundle.alternatives
        }
        if key not in existing:
            bundle.alternatives.append(fact.model_copy(deep=True))

    @staticmethod
    def _fact_dedup_key(fact: DeclarationFact) -> tuple[str, str, str, int | None, int | None]:
        """Return a stable key for deterministic fact de-duplication."""

        anchor = fact.anchors[0] if fact.anchors else None
        return (
            fact.key,
            str(fact.value),
            anchor.source_document if anchor is not None else "",
            anchor.line_number if anchor is not None else None,
            anchor.row_number if anchor is not None else None,
        )

    def _backfill_goods_value_from_invoice_lines(
        self,
        bundle: DeclarationFactBundle,
        *,
        document_record: DocumentRecord,
        goods_candidates: list[GoodsLineCandidate],
        normalized_text: str = "",
    ) -> None:
        """Backfill goods value from reviewed commercial invoice line totals."""

        if document_record.document_type != DocumentType.COMMERCIAL_INVOICE:
            return
        if bundle.invoice.goods_value is None:
            valued_candidates = [candidate for candidate in goods_candidates if candidate.value is not None]
            if len(valued_candidates) != 1:
                return
            candidate = valued_candidates[0]
            excerpt = candidate.provenance[0].excerpt if candidate.provenance else ""
            amount = self._amount_text_from_line(excerpt) or f"{candidate.value} {candidate.currency}"
            bundle.invoice.goods_value = self._candidate_fact(
                candidate,
                key="invoice.goods_value",
                category=DeclarationFactCategory.INVOICE,
                value=amount,
                label="Goods value",
                material=True,
                requires_confirmation=True,
                confidence=min(candidate.confidence, reconciler_confidence("invoice_goods_value")),
            )
            bundle.invoice.goods_value.value_origin = FieldValueOrigin.CALCULATED
            bundle.invoice.goods_value.notes = "Derived from the invoice line value."
        if (
            bundle.invoice.total_amount is None
            and bundle.invoice.goods_value is not None
            and re.search(r"\btotal\b", normalized_text, re.IGNORECASE)
        ):
            total = bundle.invoice.goods_value.model_copy(deep=True)
            total.key = "invoice.total_amount"
            total.label = "Invoice total amount"
            bundle.invoice.total_amount = total

    def _extract_line_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
        currency_hint: str | None,
        following_line: str = "",
        country_context_values: Sequence[str] = (),
        allow_invoice_amount_facts: bool = True,
        allow_bare_invoice_date_label: bool = False,
        allow_reference_invoice_number_label: bool = False,
    ) -> None:
        """Populate declaration facts from one OCR line."""

        lowered = line.lower()
        invoice_number_value = self._invoice_number_from_line(line, language_codes)
        reference_invoice_number = False
        if not invoice_number_value and allow_reference_invoice_number_label:
            invoice_number_value = self._reference_invoice_number_from_line(line)
            reference_invoice_number = invoice_number_value is not None
        if invoice_number_value:
            invoice_number_fact = self._make_declaration_fact(
                key="invoice.invoice_number",
                category=DeclarationFactCategory.INVOICE,
                value=invoice_number_value,
                label="Invoice number",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_line_description"),
                material=True,
                requires_confirmation=reference_invoice_number,
                notes=(
                    "Extracted from a commercial invoice reference-number label."
                    if reference_invoice_number
                    else ""
                ),
            )
            if bundle.invoice.invoice_number is None:
                bundle.invoice.invoice_number = invoice_number_fact
            else:
                self._retain_invoice_number_alternative(bundle, invoice_number_fact)
            if bundle.reference_numbers.invoice_number is None and bundle.invoice.invoice_number is invoice_number_fact:
                bundle.reference_numbers.invoice_number = self._copy_fact_for_group(
                    bundle.invoice.invoice_number,
                    key="reference.invoice_number",
                    category=DeclarationFactCategory.REFERENCE_NUMBER,
                )

        date_parse = parse_trade_document_date(line)
        has_trade_date = date_parse.status in {
            TradeDocumentDateStatus.PARSED,
            TradeDocumentDateStatus.AMBIGUOUS,
        }
        has_invoice_date_label = self._line_has_any_label(
            line,
            group_aliases(language_codes, "invoice_date_label"),
        ) or ("invoice" in lowered and "date" in lowered)
        if (
            not has_invoice_date_label
            and allow_bare_invoice_date_label
            and re.match(r"^\s*(?:date|tarih|datum|data)\s*[:.\-]?\s*", line, re.IGNORECASE)
        ):
            has_invoice_date_label = True
        if has_trade_date and bundle.invoice.invoice_date is None and has_invoice_date_label:
            bundle.invoice.invoice_date = self._make_declaration_fact(
                key="invoice.invoice_date",
                category=DeclarationFactCategory.INVOICE,
                value=self._date_fact_value(date_parse),
                label="Invoice date",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=date_parse.confidence,
                material=True,
                requires_confirmation=date_parse.requires_confirmation,
                notes=date_parse.ambiguity_reason or "",
            )
        if (
            has_trade_date
            and bundle.shipment.shipment_date is None
            and any(
                marker in lowered
                for marker in (
                    "shipment date",
                    "shipping date",
                    "export date",
                    "departure date",
                )
            )
        ):
            bundle.shipment.shipment_date = self._make_declaration_fact(
                key="shipment.shipment_date",
                category=DeclarationFactCategory.SHIPMENT,
                value=self._date_fact_value(date_parse),
                label="Shipment date",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=min(date_parse.confidence, 0.76),
                material=True,
                requires_confirmation=date_parse.requires_confirmation,
                notes=date_parse.ambiguity_reason or "",
            )

        self._extract_party_declaration_facts(
            bundle,
            line,
            filename=filename,
            source_type=source_type,
            line_number=line_number,
            language_codes=language_codes,
        )
        self._extract_country_declaration_facts(
            bundle,
            line,
            filename=filename,
            source_type=source_type,
            line_number=line_number,
            language_codes=language_codes,
            context_values=country_context_values,
        )
        self._extract_package_declaration_facts(
            bundle,
            line,
            filename=filename,
            source_type=source_type,
            line_number=line_number,
            language_codes=language_codes,
        )
        self._extract_transport_declaration_facts(
            bundle,
            line,
            filename=filename,
            source_type=source_type,
            line_number=line_number,
            language_codes=language_codes,
        )
        if allow_invoice_amount_facts:
            self._extract_invoice_amount_facts(
                bundle,
                line,
                filename=filename,
                source_type=source_type,
                line_number=line_number,
                language_codes=language_codes,
                currency_hint=currency_hint,
                following_line=following_line if re.match(r"^\s*(?:credit\s+note|discount)\b", line, re.IGNORECASE) else "",
            )
        self._extract_incoterm_facts(
            bundle,
            line,
            filename=filename,
            source_type=source_type,
            line_number=line_number,
        )
        self._extract_reference_number_facts(
            bundle,
            line,
            filename=filename,
            source_type=source_type,
            line_number=line_number,
        )

    def _extract_invoice_header_table_facts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_codes: list[str],
    ) -> None:
        """Extract invoice facts from OCR header tables split across two rows."""

        lines = [line.strip() for line in normalized_text.splitlines()]
        for index, line in enumerate(lines[:-1]):
            lowered = line.casefold()
            if (
                bundle.invoice.invoice_number is not None
                and bundle.invoice.invoice_date is not None
            ):
                return
            has_number_header = self._line_has_any_label(
                line,
                group_aliases(language_codes, "invoice_number_label"),
            )
            has_date_header = self._line_has_any_label(
                line,
                group_aliases(language_codes, "invoice_date_label"),
            )
            has_compact_number_date_header = (
                "no" in lowered and "date" in lowered
            ) or ("number" in lowered and "date" in lowered)
            if not (
                (has_number_header and has_date_header)
                or has_compact_number_date_header
            ):
                continue
            if not (
                any(token in lowered for token in ("beleg", "invoice", "rechnung", "фактура"))
                or has_compact_number_date_header
            ):
                continue
            value_line = next(
                (
                    candidate.strip()
                    for candidate in lines[index + 1 : index + 4]
                    if candidate.strip()
                ),
                "",
            )
            if not value_line:
                continue
            invoice_number = self._invoice_number_from_header_value_lines(
                line,
                lines[index + 1 : index + 4],
                language_codes,
            )
            if invoice_number and bundle.invoice.invoice_number is None:
                if invoice_number:
                    fact = self._make_declaration_fact(
                        key="invoice.invoice_number",
                        category=DeclarationFactCategory.INVOICE,
                        value=invoice_number,
                        label="Invoice number",
                        filename=filename,
                        source_type=source_type,
                        line=f"{line} {value_line}",
                        line_number=index + 2,
                        confidence=reconciler_confidence("shipment_line_description"),
                        material=True,
                    )
                    bundle.invoice.invoice_number = fact
                    if bundle.reference_numbers.invoice_number is None:
                        bundle.reference_numbers.invoice_number = self._copy_fact_for_group(
                            fact,
                            key="reference.invoice_number",
                            category=DeclarationFactCategory.REFERENCE_NUMBER,
                        )
            date_parse = parse_trade_document_date(value_line)
            if (
                bundle.invoice.invoice_date is None
                and date_parse.status
                in {TradeDocumentDateStatus.PARSED, TradeDocumentDateStatus.AMBIGUOUS}
            ):
                bundle.invoice.invoice_date = self._make_declaration_fact(
                    key="invoice.invoice_date",
                    category=DeclarationFactCategory.INVOICE,
                    value=self._date_fact_value(date_parse),
                    label="Invoice date",
                    filename=filename,
                    source_type=source_type,
                    line=f"{line} {value_line}",
                    line_number=index + 2,
                    confidence=date_parse.confidence,
                    material=True,
                    requires_confirmation=date_parse.requires_confirmation,
                    notes=date_parse.ambiguity_reason or "",
                )
        self._extract_invoice_header_key_value_facts(
            bundle,
            normalized_text,
            filename=filename,
            source_type=source_type,
            language_codes=language_codes,
        )

    def _extract_invoice_header_key_value_facts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_codes: list[str],
    ) -> None:
        """Extract invoice number/date from stacked invoice header mini-tables."""

        if bundle.invoice.invoice_number is not None and bundle.invoice.invoice_date is not None:
            return

        lines = [line.strip() for line in normalized_text.splitlines()]
        heading_aliases = group_aliases(language_codes, "invoice_heading")
        heading_index = next(
            (
                index
                for index, line in enumerate(lines)
                if line and self._line_has_any_label(line, heading_aliases)
            ),
            None,
        )
        if heading_index is None:
            return

        window_end = min(len(lines), heading_index + 12)
        for index in range(heading_index + 1, window_end):
            line = lines[index].strip()
            if not line:
                continue
            if self._invoice_header_window_stop_line(line):
                break

            if bundle.invoice.invoice_date is None:
                date_value = self._invoice_header_date_value(lines, index, window_end)
                if date_value is not None:
                    value_line, value_index = date_value
                    date_parse = parse_trade_document_date(value_line)
                    if date_parse.status in {
                        TradeDocumentDateStatus.PARSED,
                        TradeDocumentDateStatus.AMBIGUOUS,
                    }:
                        bundle.invoice.invoice_date = self._make_declaration_fact(
                            key="invoice.invoice_date",
                            category=DeclarationFactCategory.INVOICE,
                            value=self._date_fact_value(date_parse),
                            label="Invoice date",
                            filename=filename,
                            source_type=source_type,
                            line=f"{line} {value_line}",
                            line_number=value_index + 1,
                            confidence=date_parse.confidence,
                            material=True,
                            requires_confirmation=date_parse.requires_confirmation,
                            notes=date_parse.ambiguity_reason or "",
                        )

            if bundle.invoice.invoice_number is None:
                number_value = self._invoice_header_number_value(
                    lines,
                    index,
                    window_end,
                    language_codes,
                )
                if number_value is not None:
                    value_line, value_index = number_value
                    invoice_number = self._clean_invoice_header_number(
                        value_line,
                        context=" ".join(lines[heading_index:window_end]),
                        language_codes=language_codes,
                    )
                    if invoice_number:
                        fact = self._make_declaration_fact(
                            key="invoice.invoice_number",
                            category=DeclarationFactCategory.INVOICE,
                            value=invoice_number,
                            label="Invoice number",
                            filename=filename,
                            source_type=source_type,
                            line=f"{line} {value_line}",
                            line_number=value_index + 1,
                            confidence=reconciler_confidence("shipment_line_description"),
                            material=True,
                        )
                        bundle.invoice.invoice_number = fact
                        if bundle.reference_numbers.invoice_number is None:
                            bundle.reference_numbers.invoice_number = self._copy_fact_for_group(
                                fact,
                                key="reference.invoice_number",
                                category=DeclarationFactCategory.REFERENCE_NUMBER,
                            )

            if bundle.invoice.invoice_number is not None and bundle.invoice.invoice_date is not None:
                return

    @staticmethod
    def _invoice_header_window_stop_line(line: str) -> bool:
        """Return whether a stacked invoice header has reached body content."""

        lowered = line.casefold().strip()
        if re.search(r"\bdescription\b", lowered) and re.search(
            r"\b(?:quantity|qty|unit\s+price|total)\b",
            lowered,
        ):
            return True
        return bool(
            re.match(
                r"^(?:payment|shipment|delivery|terms|subtotal|total|net\s+weight|gross\s+weight)\b",
                lowered,
            )
        )

    def _invoice_header_date_value(
        self,
        lines: Sequence[str],
        index: int,
        window_end: int,
    ) -> tuple[str, int] | None:
        """Return a date value from a header label row or same-line label."""

        line = lines[index].strip()
        match = re.match(
            r"^(?:date|datum|tarih(?:i)?|дата)\s*[:#№.-]?\s*(?P<value>.*)$",
            line,
            re.IGNORECASE,
        )
        if match is None:
            return None
        value = match.group("value").strip(" ,.;:-")
        if value:
            return value, index
        return self._next_invoice_header_value_line(lines, index, window_end)

    def _invoice_header_number_value(
        self,
        lines: Sequence[str],
        index: int,
        window_end: int,
        language_codes: list[str],
    ) -> tuple[str, int] | None:
        """Return an invoice number value from a header label row."""

        line = lines[index].strip()
        labelled_value = self._label_tail_from_line(
            line,
            group_aliases(language_codes, "invoice_number_label"),
        )
        if labelled_value:
            return labelled_value, index
        match = re.match(
            r"^(?:nr\.?|no\.?|number|invoice\s*(?:no\.?|number|#)|fatura\s*no|"
            r"belegnummer|reference\s*(?:no\.?|number|num|#)|ref\.?\s*(?:no\.?|num|#)|"
            r"refrence\s*(?:no\.?|number|num|#)|номер)\s*[:#№.-]?\s*(?P<value>.*)$",
            line,
            re.IGNORECASE,
        )
        if match is None:
            return None
        value = match.group("value").strip(" ,.;:-")
        if value:
            return value, index
        return self._next_invoice_header_value_line(lines, index, window_end)

    def _next_invoice_header_value_line(
        self,
        lines: Sequence[str],
        index: int,
        window_end: int,
    ) -> tuple[str, int] | None:
        """Return the next non-label value line inside a small invoice header."""

        label_re = re.compile(
            r"^(?:date|datum|tarih(?:i)?|дата|nr\.?|no\.?|number|"
            r"invoice\s*(?:no\.?|number|#)|fatura\s*no|belegnummer|номер)\b",
            re.IGNORECASE,
        )
        for next_index in range(index + 1, min(index + 4, window_end)):
            candidate = lines[next_index].strip()
            if not candidate:
                continue
            if self._invoice_header_window_stop_line(candidate) or label_re.match(candidate):
                return None
            return candidate, next_index
        return None

    def _clean_invoice_header_number(
        self,
        value: str,
        *,
        context: str,
        language_codes: list[str],
    ) -> str | None:
        """Return a clean invoice identifier from a header value."""

        labelled_value = self._invoice_number_from_line(value, language_codes)
        candidate_text = labelled_value or value
        match = re.search(
            r"[A-Z\u0410-\u042F0-9][A-Z\u0410-\u042F0-9./-]{1,}",
            candidate_text,
            re.IGNORECASE,
        )
        candidate = (match.group(0) if match else candidate_text).strip(" ,.;:-")
        if not candidate or not any(char.isdigit() for char in candidate):
            return None
        if self._looks_like_date_cell(candidate, context):
            return None
        return candidate[:80]

    def _retain_invoice_number_alternative(
        self,
        bundle: DeclarationFactBundle,
        invoice_number_fact: DeclarationFact,
    ) -> None:
        """Retain additional invoice or proforma numbers for review."""

        selected = bundle.invoice.invoice_number
        if selected is None:
            bundle.invoice.invoice_number = invoice_number_fact
            return

        if self._fact_is_proforma_reference(selected) and not self._fact_is_proforma_reference(invoice_number_fact):
            selected.requires_confirmation = True
            selected.notes = self._append_fact_note(
                selected.notes,
                "Pro-forma or reference invoice number retained as an alternative.",
            )
            bundle.alternatives.append(selected)
            bundle.invoice.invoice_number = invoice_number_fact
            if bundle.reference_numbers.invoice_number is not None:
                bundle.reference_numbers.invoice_number = self._copy_fact_for_group(
                    invoice_number_fact,
                    key="reference.invoice_number",
                    category=DeclarationFactCategory.REFERENCE_NUMBER,
                )
            return

        selected_value = normalize_conflict_value(selected.key, selected.value)
        incoming_value = normalize_conflict_value(invoice_number_fact.key, invoice_number_fact.value)
        if selected_value == incoming_value:
            existing_anchors = {
                (
                    anchor.source_document,
                    anchor.source_type,
                    anchor.field_path,
                    anchor.line_number,
                    anchor.row_number,
                    anchor.excerpt,
                )
                for anchor in selected.anchors
            }
            for anchor in invoice_number_fact.anchors:
                key = (
                    anchor.source_document,
                    anchor.source_type,
                    anchor.field_path,
                    anchor.line_number,
                    anchor.row_number,
                    anchor.excerpt,
                )
                if key not in existing_anchors:
                    selected.anchors.append(anchor.model_copy(deep=True))
                    existing_anchors.add(key)
            return

        invoice_number_fact.requires_confirmation = True
        selected.requires_confirmation = True
        selected.notes = self._append_fact_note(
            selected.notes,
            "Multiple invoice or proforma numbers were detected in the source document.",
        )
        alternative_keys = {
            normalize_conflict_value(fact.key, fact.value).key
            for fact in bundle.alternatives
            if fact.key == invoice_number_fact.key
        }
        if incoming_value.key not in alternative_keys:
            bundle.alternatives.append(invoice_number_fact)

    @staticmethod
    def _line_has_proforma_reference_label(line: str) -> bool:
        """Return whether a line labels a pro-forma/reference invoice number."""

        return bool(
            re.search(
                r"\b(?:pro[\s-]*forma|proforma|pi\s+details|proforma\s+details)\b",
                line,
                flags=re.IGNORECASE,
            )
        )

    def _fact_is_proforma_reference(self, fact: DeclarationFact) -> bool:
        """Return whether an invoice-number fact came from a pro-forma label."""

        return any(
            self._line_has_proforma_reference_label(anchor.excerpt or "")
            for anchor in fact.anchors
        ) or self._line_has_proforma_reference_label(fact.notes or "")

    def _extract_package_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
    ) -> None:
        """Extract package and weight facts from one line."""

        package_match = next((match for match in self._PACKAGE_RE.finditer(line)
                              if not count_follows_product_ratio(line, match.start())), None)
        if (
            package_match
            and package_match.group("type").lower()
            in {
                "pcs",
                "pieces",
            }
            and any(marker in line.lower() for marker in ("product", "quantity"))
        ):
            package_match = None
        if package_match and bundle.packages.package_count is None:
            bundle.packages.package_count = self._make_declaration_fact(
                key="package.package_count",
                category=DeclarationFactCategory.PACKAGE,
                value=package_match.group("count").replace(",", "."),
                label="Package count",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_package_fact"),
                material=True,
                requires_confirmation=True,
            )
            bundle.packages.package_type = self._make_declaration_fact(
                key="package.package_type",
                category=DeclarationFactCategory.PACKAGE,
                value=package_match.group("type"),
                label="Package type",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_package_fact"),
                material=True,
                requires_confirmation=True,
            )

        assigned = False
        for match in self._PACKAGE_WEIGHT_RE.finditer(line):
            if self._amount_looks_like_form_box(match.group("amount"), line):
                continue
            key = self._weight_key_from_label(match.group("label"))
            self._assign_package_weight(
                bundle,
                key,
                amount=match.group("amount"),
                unit=match.group("unit"),
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
            )
            assigned = True
        if assigned:
            return
        weight_value = self._weight_value_from_line(line, language_codes)
        if weight_value is None:
            weight_value = self._gross_weight_value_from_logistics_line(line)
        if weight_value is None:
            self._record_unsupported_weight_candidate(
                bundle,
                line,
                filename=filename,
                source_type=source_type,
                line_number=line_number,
            )
            return
        key, amount, unit = weight_value
        self._assign_package_weight(
            bundle,
            key,
            amount=amount,
            unit=unit,
            filename=filename,
            source_type=source_type,
            line=line,
            line_number=line_number,
        )

    def _extract_package_container_rows(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        document_type: DocumentType,
    ) -> None:
        """Preserve container/package/mass/marks facts at source-row scope."""

        source_lines = normalized_text.splitlines()
        container_context_by_value: dict[str, tuple[str, int]] = {}
        for context_line_number, context_line in enumerate(source_lines, 1):
            for context_match in self._CONTAINER_RE.finditer(context_line):
                container_context_by_value.setdefault(
                    context_match.group("value").upper(),
                    (context_line.strip(), context_line_number),
                )

        for line_index, source_line in enumerate(source_lines):
            line_number = line_index + 1
            line = source_line.strip()
            if not line:
                continue
            packet_total = bool(
                re.search(
                    r"^\s*(?:packet|shipment|consignment)\s+(?:grand\s+)?total\b",
                    line,
                    re.IGNORECASE,
                )
            )
            document_total = bool(
                re.search(r"^\s*(?:grand\s+)?total\b", line, re.IGNORECASE)
            )
            row_excerpt = line
            if packet_total or document_total:
                continuation_lines: list[str] = []
                for continuation in source_lines[line_index + 1 : line_index + 5]:
                    candidate = continuation.strip()
                    if not candidate:
                        continue
                    if self._CONTAINER_RE.search(candidate) or re.search(
                        r"^\s*(?:grand\s+)?total\b",
                        candidate,
                        re.IGNORECASE,
                    ):
                        break
                    if (
                        self._package_row_weight_match(candidate, gross=False)
                        or self._package_row_weight_match(candidate, gross=True)
                        or re.search(r"\bshipping\s+marks?\b", candidate, re.IGNORECASE)
                    ):
                        continuation_lines.append(candidate)
                if continuation_lines:
                    row_excerpt = " | ".join([line, *continuation_lines])

            container_match = self._CONTAINER_RE.search(row_excerpt)
            if container_match is None and document_type in {
                DocumentType.BILL_OF_LADING, DocumentType.SEA_WAYBILL,
                DocumentType.PACKING_LIST, DocumentType.TRANSPORT_DOCUMENT,
            }:
                # Transport tables often print ISO container IDs without a label.
                container_match = re.search(r"^\s*(?P<value>[A-Z]{3}[UJZ]\d{7})\b", row_excerpt, re.IGNORECASE)
            package_match = next((match for match in self._PACKAGE_RE.finditer(row_excerpt)
                                  if not count_follows_product_ratio(row_excerpt, match.start())
                                  or (container_match and re.search(r"\s/\s*$", row_excerpt[:match.start()]))), None)
            net_match = self._package_row_weight_match(row_excerpt, gross=False)
            gross_match = self._package_row_weight_match(row_excerpt, gross=True)
            marks_match = re.search(
                r"\b(?:shipping\s+marks?|marks?(?:\s*(?:and|&)\s*numbers?)?)\b"
                r"\s*[:#-]?\s*(?P<value>[^|;]{1,100})",
                row_excerpt,
                re.IGNORECASE,
            )
            context_container: tuple[str, str, int] | None = None
            if (
                container_match is None
                and (packet_total or document_total)
                and len(container_context_by_value) == 1
            ):
                context_value, (context_line, context_line_number) = next(
                    iter(container_context_by_value.items())
                )
                context_container = (
                    context_value,
                    context_line,
                    context_line_number,
                )
            if not (container_match or packet_total or document_total):
                continue
            if not any((package_match, net_match, gross_match, marks_match)):
                continue

            if packet_total or (
                document_total
                and document_type
                in {
                    DocumentType.BILL_OF_LADING,
                    DocumentType.SEA_WAYBILL,
                    DocumentType.CMR,
                    DocumentType.AIR_WAYBILL,
                    DocumentType.TRANSPORT_DOCUMENT,
                }
                and context_container is None
            ):
                semantic_level = DeclarationAmountSemanticLevel.PACKET_TOTAL
            elif document_total:
                semantic_level = DeclarationAmountSemanticLevel.DOCUMENT_TOTAL
            else:
                semantic_level = DeclarationAmountSemanticLevel.LINE
            digest = hashlib.sha256(
                f"{filename}|{line_number}|{row_excerpt}".encode()
            ).hexdigest()[:16]
            row_id = f"package-row-{digest}"
            if any(row.row_id == row_id for row in bundle.packages.rows):
                continue

            def fact(
                field_name: str,
                value: str,
                label: str,
                *,
                anchor_line: str = row_excerpt,
                anchor_line_number: int = line_number,
            ) -> DeclarationFact:
                return self._make_declaration_fact(
                    key=f"package.row.{digest}.{field_name}",
                    category=DeclarationFactCategory.PACKAGE,
                    value=value,
                    label=label,
                    filename=filename,
                    source_type=source_type,
                    line=anchor_line,
                    line_number=anchor_line_number,
                    confidence=reconciler_confidence("shipment_package_fact"),
                    material=True,
                    requires_confirmation=True,
                )

            package_count = (
                fact(
                    "package_count",
                    self._normalized_package_number(package_match.group("count")),
                    "Row package count",
                )
                if package_match
                else None
            )
            package_type = (
                fact("package_type", package_match.group("type"), "Row package type")
                if package_match
                else None
            )
            net_weight = (
                fact(
                    "net_weight",
                    self._normalized_package_mass(net_match.group("amount"), net_match.group("unit")),
                    "Row net weight",
                )
                if net_match
                else None
            )
            gross_weight = (
                fact(
                    "gross_weight",
                    self._normalized_package_mass(
                        gross_match.group("amount"), gross_match.group("unit")
                    ),
                    "Row gross weight",
                )
                if gross_match
                else None
            )
            weight_units = {
                self._canonical_weight_unit(match.group("unit"))
                for match in (net_match, gross_match)
                if match is not None
            }
            weight_unit = (
                fact(
                    "weight_unit",
                    next(iter(weight_units)),
                    "Row weight unit",
                )
                if len(weight_units) == 1
                else None
            )
            complete = all(
                value is not None
                for value in (
                    package_count,
                    package_type,
                    net_weight,
                    gross_weight,
                    weight_unit,
                )
            )
            bundle.packages.rows.append(
                PackageContainerRow(
                    row_id=row_id,
                    semantic_level=semantic_level,
                    container_number=(
                        fact(
                            "container_number",
                            (
                                container_match.group("value").upper()
                                if container_match is not None
                                else context_container[0]
                            ),
                            "Row container number",
                            anchor_line=(
                                line
                                if container_match is not None
                                else context_container[1]
                            ),
                            anchor_line_number=(
                                line_number
                                if container_match is not None
                                else context_container[2]
                            ),
                        )
                        if container_match is not None or context_container is not None
                        else None
                    ),
                    package_count=package_count,
                    package_type=package_type,
                    net_weight=net_weight,
                    gross_weight=gross_weight,
                    weight_unit=weight_unit,
                    shipping_marks=(
                        fact(
                            "shipping_marks",
                            marks_match.group("value").strip(" .,:#-"),
                            "Row shipping marks",
                        )
                        if marks_match
                        else None
                    ),
                    complete=complete,
                    notes=(
                        "One or more package count, type, net mass, or gross mass fields are missing."
                        if not complete
                        else ""
                    ),
                )
            )

    def _attach_structured_package_rows(
        self, bundle: DeclarationFactBundle, candidates: list[GoodsLineCandidate],
    ) -> None:
        """Preserve semantic packing-table detail rows with their original anchors."""
        for candidate in candidates:
            facts = {fact.key: fact for fact in candidate.supporting_facts}
            net = facts.get("goods.net_weight")
            gross = facts.get("goods.gross_weight")
            count = facts.get("goods.package_count")
            if net is None or gross is None or count is None:
                continue
            if any(
                row.net_weight and row.net_weight.value == net.value
                and row.gross_weight and row.gross_weight.value == gross.value
                and row.package_count and row.package_count.value == count.value
                and row.net_weight.anchors == net.anchors
                for row in bundle.packages.rows
            ):
                continue
            bundle.packages.rows.append(PackageContainerRow(
                row_id=f"packing:{candidate.candidate_id}",
                net_weight=net.model_copy(deep=True), gross_weight=gross.model_copy(deep=True),
                package_count=count.model_copy(deep=True),
                package_type=facts.get("goods.package_form") or facts.get("goods.package_type"),
                complete=True,
                notes="Detail row from the structured packing table; no packet-total allocation.",
            ))

    def _package_row_weight_match(
        self,
        line: str,
        *,
        gross: bool,
    ) -> re.Match[str] | None:
        """Return a labelled gross or net mass match from one packing row."""

        label = (
            r"gross(?:\s+weight)?|brutto|bruto|brüt|бруто"
            if gross
            else r"net(?:\s+weight)?|netto|нето|нетно"
        )
        return re.search(
            rf"\b(?:{label})\b\s*[:#-]?\s*"
            rf"(?P<amount>{self._AMOUNT_PATTERN})\s*"
            rf"(?P<unit>{self._WEIGHT_UNIT_TOKEN})\b",
            line,
            re.IGNORECASE,
        )

    def _extract_packing_list_column_weights(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        document_type: DocumentType,
    ) -> None:
        """Read packing-list net/gross columns when labels and amounts are split."""

        if document_type != DocumentType.PACKING_LIST:
            return
        pair_re = re.compile(
            rf"(?P<first>{self._WEIGHT_AMOUNT_TOKEN})\s*(?:(?P<first_unit>{self._WEIGHT_UNIT_TOKEN})\b)?"
            r"(?:(?!\d).)+?"
            rf"(?P<second>{self._WEIGHT_AMOUNT_TOKEN})\s*(?:(?P<second_unit>{self._WEIGHT_UNIT_TOKEN})\b)?",
            re.IGNORECASE,
        )
        lines = normalized_text.splitlines()
        for index, header in enumerate(lines):
            if not self._PACKING_LIST_WEIGHT_HEADER_RE.search(header):
                continue
            header_unit = self._header_declared_weight_unit(header)
            net_first = self._header_net_column_first(header)
            weight_columns = [match.group(0).lower() for match in re.finditer(
                r"\b(?:net|gross|tare)\b", header, re.IGNORECASE
            )]
            search_window = lines[index + 1 : index + 30]
            best: tuple[int, int, str, str, str, str, str, int] | None = None
            for data_index, data_line in enumerate(search_window, start=index + 2):
                candidates = self._weight_amount_unit_pairs(data_line, default_unit=header_unit)
                if "tare" in weight_columns:
                    if len(candidates) < len(weight_columns) or not {"net", "gross"}.issubset(weight_columns):
                        continue
                    mass_cells = candidates[-len(weight_columns):]
                    first_amount, first_unit = mass_cells[weight_columns.index("net" if net_first else "gross")]
                    second_amount, second_unit = mass_cells[weight_columns.index("gross" if net_first else "net")]
                elif len(candidates) < 2:
                    match = pair_re.search(data_line)
                    if match is None:
                        continue
                    first_amount = match.group("first")
                    second_amount = match.group("second")
                    first_unit = match.group("first_unit") or header_unit
                    second_unit = match.group("second_unit") or header_unit
                else:
                    # Prefer the last two mass cells (totals / rightmost columns).
                    first_amount, first_unit = candidates[-2]
                    second_amount, second_unit = candidates[-1]
                if not first_unit or not second_unit:
                    continue
                if self._looks_like_date_cell(first_amount, data_line) or self._looks_like_date_cell(
                    second_amount, data_line
                ):
                    continue
                if self._looks_like_contact_mass(first_amount, data_line) or self._looks_like_contact_mass(
                    second_amount, data_line
                ):
                    continue
                score = self._weight_line_score(data_line, data_index)
                if best is None or score > best[0]:
                    best = (
                        score,
                        data_index,
                        first_amount,
                        first_unit,
                        second_amount,
                        second_unit,
                        data_line,
                        data_index,
                    )
            if best is None:
                continue
            _, _, first_amount, first_unit, second_amount, second_unit, data_line, data_index = best
            if net_first:
                net_amount, net_unit, gross_amount, gross_unit = (
                    first_amount,
                    first_unit,
                    second_amount,
                    second_unit,
                )
            else:
                net_amount, net_unit, gross_amount, gross_unit = (
                    second_amount,
                    second_unit,
                    first_amount,
                    first_unit,
                )
            self._assign_package_weight(
                bundle,
                "net_weight",
                amount=net_amount,
                unit=net_unit,
                filename=filename,
                source_type=source_type,
                line=data_line,
                line_number=data_index,
                score=best[0],
            )
            self._assign_package_weight(
                bundle,
                "gross_weight",
                amount=gross_amount,
                unit=gross_unit,
                filename=filename,
                source_type=source_type,
                line=data_line,
                line_number=data_index,
                score=best[0],
            )
            return

    def _weight_amount_unit_pairs(
        self,
        line: str,
        *,
        default_unit: str | None,
    ) -> list[tuple[str, str]]:
        """Return amount/unit cells from one packing-list data row."""

        pairs: list[tuple[str, str]] = []
        for match in re.finditer(
            rf"(?P<amount>{self._WEIGHT_AMOUNT_TOKEN})\s*(?:(?P<unit>{self._WEIGHT_UNIT_TOKEN})\b)?",
            line,
            re.IGNORECASE,
        ):
            amount = match.group("amount")
            unit = match.group("unit") or default_unit
            if unit is None:
                continue
            if self._amount_looks_like_form_box(amount, line):
                continue
            if self._looks_like_contact_mass(amount, line):
                continue
            pairs.append((amount, unit))
        return pairs

    def _extract_document_weight_layouts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        document_type: DocumentType,
        language_codes: list[str],
    ) -> None:
        """Extract masses from split labels, totals, and filled CMR boxes."""

        if document_type not in {
            DocumentType.PACKING_LIST,
            DocumentType.CMR,
            DocumentType.COMMERCIAL_INVOICE,
        }:
            return
        lines = normalized_text.splitlines()
        for line_number, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            if (
                self._PACKING_LIST_WEIGHT_HEADER_RE.search(stripped)
                and self._first_cargo_mass(stripped) is None
            ):
                # Dual net/gross headers without amounts are handled by column extraction.
                continue
            slash = self._SLASH_NW_GW_RE.search(stripped)
            if slash is not None:
                unit = slash.group("unit") or "KG"
                self._assign_package_weight(
                    bundle,
                    "net_weight",
                    amount=slash.group("net"),
                    unit=unit,
                    filename=filename,
                    source_type=source_type,
                    line=stripped,
                    line_number=line_number,
                    score=self._weight_line_score(stripped, line_number) + 200,
                )
                self._assign_package_weight(
                    bundle,
                    "gross_weight",
                    amount=slash.group("gross"),
                    unit=unit,
                    filename=filename,
                    source_type=source_type,
                    line=stripped,
                    line_number=line_number,
                    score=self._weight_line_score(stripped, line_number) + 200,
                )
            if self._is_weight_label_without_mass(stripped, language_codes):
                window_lines = [
                    candidate.strip()
                    for candidate in lines[line_number : line_number + 4]
                    if candidate.strip()
                ]
                window = " ".join(window_lines)
                cargo = self._first_cargo_mass(window)
                if cargo is not None:
                    amount, unit = cargo
                    # Use only the caption line for net vs gross. The following
                    # window often includes the next field's header (GROSS WEIGHT).
                    key = (
                        "gross_weight"
                        if self._line_looks_like_gross_label(stripped, language_codes)
                        else "net_weight"
                    )
                    # Gross captions are followed by net then gross masses on
                    # numbered packing lists; take the last cargo mass.
                    if key == "gross_weight":
                        last_cargo = self._last_cargo_mass(window)
                        if last_cargo is not None:
                            amount, unit = last_cargo
                    self._assign_package_weight(
                        bundle,
                        key,
                        amount=amount,
                        unit=unit,
                        filename=filename,
                        source_type=source_type,
                        line=f"{stripped} {window}",
                        line_number=line_number,
                        score=self._weight_line_score(f"{stripped} {window}", line_number),
                    )
            if (
                document_type == DocumentType.CMR
                and self._is_form_caption_weight_line(stripped)
                and self._is_mass_caption_line(stripped, language_codes)
            ):
                for follow in lines[line_number : line_number + 6]:
                    candidate = follow.strip()
                    if not candidate or self._is_form_caption_weight_line(candidate):
                        continue
                    cargo = self._first_cargo_mass(candidate)
                    if cargo is None:
                        logistics = self._gross_weight_value_from_logistics_line(candidate)
                        if logistics is None:
                            continue
                        key, amount, unit = logistics
                    else:
                        amount, unit = cargo
                        key = (
                            "gross_weight"
                            if self._line_looks_like_gross_label(stripped, language_codes)
                            or self._line_looks_like_gross_label(candidate, language_codes)
                            else "net_weight"
                        )
                    self._assign_package_weight(
                        bundle,
                        key,
                        amount=amount,
                        unit=unit,
                        filename=filename,
                        source_type=source_type,
                        line=candidate,
                        line_number=line_number + 1,
                        score=self._weight_line_score(candidate, line_number + 1) + 300,
                    )
                    break
        self._drop_net_copied_from_gross(bundle)

    def _drop_net_copied_from_gross(self, bundle: DeclarationFactBundle) -> None:
        """Drop a net mass that is only a copy of the same-document gross caption."""

        net = bundle.packages.net_weight
        gross = bundle.packages.gross_weight
        if net is None or gross is None:
            return
        net_kg = self._weight_kg_value(net.value)
        gross_kg = self._weight_kg_value(gross.value)
        if net_kg is None or gross_kg is None or abs(net_kg - gross_kg) > Decimal("0.50"):
            return
        excerpt = " ".join(anchor.excerpt or "" for anchor in net.anchors)
        languages = ["en", "tr", "de", "bg", "fr"]
        copied_from_gross = self._line_looks_like_gross_label(excerpt, languages)
        has_net_caption = self._is_mass_caption_line(excerpt, languages) and not copied_from_gross
        if not copied_from_gross and has_net_caption:
            return
        self._append_declaration_alternative(bundle, net)
        bundle.packages.net_weight = None

    def _assign_package_weight(
        self,
        bundle: DeclarationFactBundle,
        key: str,
        *,
        amount: str,
        unit: str,
        filename: str,
        source_type: str,
        line: str,
        line_number: int,
        score: int | None = None,
    ) -> None:
        """Select the strongest mass for a package field and keep losers."""

        if key not in {"net_weight", "gross_weight"}:
            return
        if self._is_form_caption_weight_line(line) and not self._line_has_cargo_mass(line):
            return
        if self._amount_looks_like_form_box(amount, line):
            return
        if self._looks_like_contact_mass(amount, line):
            return
        resolved_score = score if score is not None else self._weight_line_score(line, line_number)
        fact = self._make_declaration_fact(
            key=f"package.{key}",
            category=DeclarationFactCategory.PACKAGE,
            value=f"{amount} {unit.upper()}",
            label="Gross weight" if key == "gross_weight" else "Net weight",
            filename=filename,
            source_type=source_type,
            line=line,
            line_number=line_number,
            confidence=reconciler_confidence("shipment_transport_mode"),
            material=True,
            requires_confirmation=True,
            notes=f"weight_candidate_score={resolved_score}",
        )
        current = getattr(bundle.packages, key)
        if current is None:
            setattr(bundle.packages, key, fact)
            return
        current_kg = self._weight_kg_value(current.value)
        incoming_kg = self._weight_kg_value(fact.value)
        if (
            current_kg is not None
            and incoming_kg is not None
            and abs(current_kg - incoming_kg) <= Decimal("0.50")
        ):
            return
        if resolved_score > self._weight_fact_score(current):
            self._append_declaration_alternative(bundle, current)
            setattr(bundle.packages, key, fact)
            return
        self._append_declaration_alternative(bundle, fact)

    def _weight_fact_score(self, fact: DeclarationFact) -> int:
        excerpt = " ".join(anchor.excerpt or "" for anchor in fact.anchors)
        line_number = fact.anchors[0].line_number if fact.anchors else 0
        note_match = re.search(r"weight_candidate_score=(-?\d+)", fact.notes or "")
        if note_match:
            return int(note_match.group(1))
        return self._weight_line_score(excerpt, line_number or 0)

    def _weight_line_score(self, line: str, line_number: int) -> int:
        score = line_number
        if self._WEIGHT_TOTAL_LINE_RE.search(line):
            score += 1000
        if self._PER_UNIT_WEIGHT_RE.search(line):
            score -= 500
        return score

    def _header_net_column_first(self, header: str) -> bool:
        lowered = header.casefold()
        net_tokens = ("net", "n.w", "n. w", "nw", "neto", "нето")
        gross_tokens = ("gross", "g.w", "g. w", "gw", "brutto", "bruto", "brüt", "бруто")
        net_at = min((lowered.find(token) for token in net_tokens if lowered.find(token) >= 0), default=10**9)
        gross_at = min(
            (lowered.find(token) for token in gross_tokens if lowered.find(token) >= 0),
            default=10**9,
        )
        return net_at <= gross_at

    def _header_declared_weight_unit(self, header: str) -> str | None:
        match = self._HEADER_UNIT_RE.search(header)
        if match is None:
            return None
        return (match.group("unit") or match.group("bare") or "").upper() or None

    def _weight_key_from_label(self, label: str) -> str:
        lowered = label.casefold()
        if any(token in lowered for token in ("gross", "brutto", "bruto", "brüt", "бруто", "lordo", "brut")):
            return "gross_weight"
        return "net_weight"

    def _is_form_caption_weight_line(self, line: str) -> bool:
        if not line.strip():
            return False
        if self._line_has_cargo_mass(line):
            return False
        if self._FORM_CAPTION_WEIGHT_RE.search(line):
            return True
        if self._INSTRUCTIONAL_IN_KG_RE.search(line) and re.search(
            r"^\s*\d{1,2}[\s.:)\-]+.+\b(?:gross|net|rohgewicht|poids|бруто|нето)\b",
            line,
            re.IGNORECASE,
        ):
            return True
        return False

    def _line_has_cargo_mass(self, line: str) -> bool:
        return self._first_cargo_mass(line) is not None

    def _first_cargo_mass(self, line: str) -> tuple[str, str] | None:
        for match in self._CARGO_MASS_RE.finditer(line):
            amount = match.group("amount")
            if self._amount_looks_like_form_box(amount, line):
                continue
            if self._looks_like_contact_mass(amount, line):
                continue
            return amount, match.group("unit")
        return None

    def _last_cargo_mass(self, line: str) -> tuple[str, str] | None:
        last: tuple[str, str] | None = None
        for match in self._CARGO_MASS_RE.finditer(line):
            amount = match.group("amount")
            if self._amount_looks_like_form_box(amount, line):
                continue
            if self._looks_like_contact_mass(amount, line):
                continue
            last = (amount, match.group("unit"))
        return last

    def _looks_like_contact_mass(self, amount: str, line: str) -> bool:
        """Return whether a candidate mass is a telephone or contact fragment."""

        if self._CONTACT_CONTEXT_RE.search(line):
            return True
        compact = amount.replace(" ", "")
        if compact.startswith("0") and compact.isdigit() and 3 <= len(compact) <= 5:
            return True
        return bool(
            re.search(
                rf"\b0?{re.escape(compact)}\s+\d{{2,4}}(?:\s+\d{{2,4}})+",
                line,
            )
        )

    def _amount_looks_like_form_box(self, amount: str, line: str) -> bool:
        compact = amount.replace(" ", "")
        if not re.fullmatch(r"\d{1,2}", compact):
            return False
        if int(compact) > 24:
            return False
        if self._INSTRUCTIONAL_IN_KG_RE.search(line) or self._FORM_CAPTION_WEIGHT_RE.search(line):
            return True
        return bool(
            re.search(
                rf"^\s*{re.escape(compact)}[\s.:)\-]+.+\b(?:gross\s+weight|net\s+weight|rohgewicht)\b",
                line,
                re.IGNORECASE,
            )
        )

    def _is_weight_label_without_mass(
        self,
        line: str,
        language_codes: list[str],
    ) -> bool:
        if self._first_cargo_mass(line) is not None:
            return False
        if self._PACKING_LIST_WEIGHT_HEADER_RE.search(line):
            return False
        if self._is_form_caption_weight_line(line):
            return self._is_mass_caption_line(line, language_codes)
        aliases = (
            *group_aliases(language_codes, "weight_labels"),
            "net weight",
            "gross weight",
            "n.w.",
            "g.w.",
            "netto",
            "brutto",
        )
        return self._line_has_any_label(line, aliases) or bool(
            re.search(r"\b(?:n\.?\s*w\.?|g\.?\s*w\.?|nw|gw)\b", line, re.IGNORECASE)
        )

    def _is_mass_caption_line(self, line: str, language_codes: list[str]) -> bool:
        """Return whether a form caption is a net/gross mass box, not a number box."""

        if self._line_looks_like_gross_label(line, language_codes):
            return True
        return bool(
            re.search(
                r"\b(?:net(?:to)?(?:\s+weight)?|nettogewicht|poids\s+net|нето|нетно)\b",
                line,
                re.IGNORECASE,
            )
        )

    def _line_looks_like_gross_label(self, line: str, language_codes: list[str]) -> bool:
        lowered = line.casefold()
        if any(alias.casefold() in lowered for alias in line_item_aliases(language_codes, "gross_weight")):
            return True
        return bool(re.search(r"\b(?:gross|brutto|bruto|brüt|бруто|g\.?\s*w\.?)\b", lowered))

    def _retain_container_weight_total(
        self, bundle: DeclarationFactBundle, text: str, *, filename: str, source_type: str,
    ) -> None:
        """Keep a printed single-container mass total scoped to its container."""
        if any(row.net_weight is not None or row.gross_weight is not None for row in bundle.packages.rows):
            return
        net, gross = bundle.packages.net_weight, bundle.packages.gross_weight
        if net is None or gross is None:
            return
        total_label = re.compile(r"^\s*(?:grand\s+)?(?:totals?|totales|toplam|gesamt|общо)\b", re.IGNORECASE)
        if not all(any(total_label.search(anchor.excerpt) for anchor in fact.anchors) for fact in (net, gross)):
            return
        containers = {match.group("value").upper(): match.group(0) for match in self._CONTAINER_RE.finditer(text)}
        if len(containers) != 1:
            return
        identity, excerpt = next(iter(containers.items()))
        container_fact = self._make_declaration_fact(
            key="transport.container_number", category=DeclarationFactCategory.TRANSPORT,
            value=identity, label="Container number", filename=filename, source_type=source_type,
            line=excerpt, line_number=next((index for index, line in enumerate(text.splitlines(), 1) if identity in line.upper()), 1),
            confidence=reconciler_confidence("shipment_container"), material=True, requires_confirmation=True,
        )
        digest = hashlib.sha256(f"{filename}|{identity}|weight-total".encode()).hexdigest()[:16]
        bundle.packages.rows.append(PackageContainerRow(
            row_id=f"package-row-{digest}", semantic_level=DeclarationAmountSemanticLevel.DOCUMENT_TOTAL,
            container_number=container_fact, net_weight=net.model_copy(deep=True), gross_weight=gross.model_copy(deep=True),
            complete=True, notes="Printed container mass total; package count and type are not inferred from weights.",
        ))

    def _resolve_package_totals(self, bundle: DeclarationFactBundle) -> None:
        """Populate shipment scalars only from reconciled package-row totals."""

        rows = bundle.packages.rows
        if not rows:
            return
        prior_net = bundle.packages.net_weight
        prior_gross = bundle.packages.gross_weight
        prior_unit = bundle.packages.weight_unit
        bundle.packages.package_count = None
        bundle.packages.package_type = None
        bundle.packages.net_weight = None
        bundle.packages.gross_weight = None
        bundle.packages.weight_unit = None

        details = [
            row
            for row in rows
            if row.semantic_level == DeclarationAmountSemanticLevel.LINE
            or (
                row.semantic_level
                == DeclarationAmountSemanticLevel.DOCUMENT_TOTAL
                and row.container_number is not None
            )
        ]
        totals = [
            row
            for row in rows
            if row.semantic_level == DeclarationAmountSemanticLevel.PACKET_TOTAL
            or (
                row.semantic_level
                == DeclarationAmountSemanticLevel.DOCUMENT_TOTAL
                and row.container_number is None
            )
        ]
        detail_groups = self._distinct_package_detail_groups(details)
        for field_name in ("package_count", "net_weight", "gross_weight"):
            resolved = self._resolved_package_numeric_fact(
                field_name,
                detail_groups=detail_groups,
                totals=totals,
            )
            if resolved is not None:
                setattr(bundle.packages, field_name, resolved)

        package_type = self._resolved_package_type_fact(
            detail_groups=detail_groups,
            totals=totals,
        )
        if package_type is not None:
            bundle.packages.package_type = package_type
        if bundle.packages.net_weight is None and not any(
            row.net_weight is not None for row in rows
        ):
            bundle.packages.net_weight = prior_net
        if bundle.packages.gross_weight is None and not any(
            row.gross_weight is not None for row in rows
        ):
            bundle.packages.gross_weight = prior_gross

        resolved_weight_facts: list[DeclarationFact] = []
        for fact in (
            bundle.packages.net_weight,
            bundle.packages.gross_weight,
        ):
            if fact is not None:
                resolved_weight_facts.append(fact)
        resolved_weight_units = {
            unit
            for fact in resolved_weight_facts
            if (unit := self._weight_unit_from_value(fact.value)) is not None
        }
        if resolved_weight_facts and len(resolved_weight_units) == 1:
            bundle.packages.weight_unit = resolved_weight_facts[0].model_copy(
                update={
                    "key": "package.weight_unit",
                    "label": "Weight unit",
                    "value": next(iter(resolved_weight_units)),
                    "notes": "Resolved from the reconciled shipment weights.",
                },
                deep=True,
            )
        elif bundle.packages.weight_unit is None:
            bundle.packages.weight_unit = prior_unit

        distinct_containers = {
            str(row.container_number.value).strip().upper()
            for row in details
            if row.container_number is not None
        }
        if len(distinct_containers) > 1:
            bundle.transport.container_number = None

    @staticmethod
    def _distinct_package_detail_groups(
        details: list[PackageContainerRow],
    ) -> list[list[PackageContainerRow]]:
        """Group repeated representations of the same physical container."""

        grouped: dict[str, list[PackageContainerRow]] = {}
        for row in details:
            identity = (
                str(row.container_number.value).strip().upper()
                if row.container_number is not None
                else row.row_id
            )
            grouped.setdefault(identity, []).append(row)
        return list(grouped.values())

    def _resolved_package_numeric_fact(
        self,
        field_name: str,
        *,
        detail_groups: list[list[PackageContainerRow]],
        totals: list[PackageContainerRow],
    ) -> DeclarationFact | None:
        """Resolve one numeric package total when all representations agree."""

        detail_facts: list[DeclarationFact] = []
        for group in detail_groups:
            facts = [
                fact
                for row in group
                if (fact := getattr(row, field_name)) is not None
            ]
            if not facts:
                detail_facts = []
                break
            values = [self._package_numeric_value(fact, field_name) for fact in facts]
            if any(value is None for value in values) or len(set(values)) != 1:
                return None
            detail_facts.append(facts[0])

        total_facts = [
            fact
            for row in totals
            if (fact := getattr(row, field_name)) is not None
        ]
        total_values = [self._package_numeric_value(fact, field_name) for fact in total_facts]
        if any(value is None for value in total_values) or len(set(total_values)) > 1:
            return None
        detail_sum = (
            sum(
                (
                    self._package_numeric_value(fact, field_name)
                    for fact in detail_facts
                ),
                start=0,
            )
            if detail_facts
            else None
        )
        explicit_total = total_values[0] if total_values else None
        if explicit_total is not None:
            if detail_sum is not None and detail_sum != explicit_total:
                return None
            return self._package_scalar_fact(
                total_facts[0],
                field_name=field_name,
            )
        if len(detail_facts) == 1 and all(
            row.semantic_level == DeclarationAmountSemanticLevel.DOCUMENT_TOTAL
            for group in detail_groups for row in group
        ):
            # A container document can show its own printed total. Retain the
            # container row so packet merging still sums distinct containers.
            return self._package_scalar_fact(detail_facts[0], field_name=field_name)
        if len(detail_facts) < 2 or detail_sum is None:
            return None
        return self._derived_package_scalar_fact(
            detail_facts,
            field_name=field_name,
            value=detail_sum,
        )

    def _resolved_package_type_fact(
        self,
        *,
        detail_groups: list[list[PackageContainerRow]],
        totals: list[PackageContainerRow],
    ) -> DeclarationFact | None:
        """Resolve package type only when detail and aggregate rows agree."""

        detail_facts: list[DeclarationFact] = []
        for group in detail_groups:
            group_facts = [
                row.package_type
                for row in group
                if row.package_type is not None
            ]
            if not group_facts:
                continue
            if len(
                {
                    str(fact.value).strip().casefold()
                    for fact in group_facts
                }
            ) != 1:
                return None
            detail_facts.append(group_facts[0])
        total_facts = [row.package_type for row in totals if row.package_type is not None]
        normalized = {
            str(fact.value).strip().casefold()
            for fact in [*detail_facts, *total_facts]
        }
        if not normalized or len(normalized) != 1:
            return None
        selected = total_facts[0] if total_facts else (
            detail_facts[0] if len(detail_facts) >= 2 else None
        )
        if selected is None:
            return None
        return selected.model_copy(
            update={
                "key": "package.package_type",
                "label": "Package type",
                "notes": "Resolved from linked package/container rows.",
            },
            deep=True,
        )

    def _package_numeric_value(
        self,
        fact: DeclarationFact,
        field_name: str,
    ) -> float | None:
        """Return a package count or mass normalized for reconciliation."""

        amount_match = re.search(self._AMOUNT_PATTERN, str(fact.value))
        parsed = (
            self._parse_decimal_amount(amount_match.group(0))
            if amount_match is not None
            else None
        )
        if parsed is None:
            return None
        if field_name in {"net_weight", "gross_weight"} and re.search(
            r"\b(?:t|tonne|tonnes)\b",
            str(fact.value),
            re.IGNORECASE,
        ):
            return parsed * 1000
        return parsed

    def _package_scalar_fact(
        self,
        fact: DeclarationFact,
        *,
        field_name: str,
    ) -> DeclarationFact:
        """Copy an explicit aggregate row fact into the shipment scalar."""

        return fact.model_copy(
            update={
                "key": f"package.{field_name}",
                "label": self._package_scalar_label(field_name),
                "value": fact.value,
                "notes": "Resolved from an explicit aggregate package row.",
            },
            deep=True,
        )

    def _derived_package_scalar_fact(
        self,
        facts: list[DeclarationFact],
        *,
        field_name: str,
        value: float,
    ) -> DeclarationFact:
        """Build a shipment scalar from all distinct complete container rows."""

        anchors = [
            anchor.model_copy(deep=True)
            for fact in facts
            for anchor in fact.anchors
        ]
        return DeclarationFact(
            key=f"package.{field_name}",
            category=DeclarationFactCategory.PACKAGE,
            value=self._package_scalar_value(field_name, value),
            label=self._package_scalar_label(field_name),
            confidence=min(fact.confidence for fact in facts),
            anchors=anchors,
            material=True,
            requires_confirmation=True,
            notes="Derived by summing all distinct linked container rows.",
            value_origin=FieldValueOrigin.CALCULATED,
        )

    @staticmethod
    def _package_scalar_label(field_name: str) -> str:
        """Return the declaration label for one package scalar."""

        return {
            "package_count": "Package count",
            "net_weight": "Net weight",
            "gross_weight": "Gross weight",
        }[field_name]

    @staticmethod
    def _package_scalar_value(field_name: str, value: float) -> str:
        """Return a stable declaration value for one package scalar."""

        normalized = f"{value:.6f}".rstrip("0").rstrip(".")
        return normalized if field_name == "package_count" else f"{normalized} KG"

    def _normalized_package_number(self, value: str) -> str:
        """Normalize a package count without losing decimal precision."""

        parsed = self._parse_decimal_amount(value)
        return self._package_scalar_value("package_count", parsed) if parsed is not None else value

    def _normalized_package_mass(self, amount: str, unit: str) -> str:
        """Preserve one source mass while reconciliation normalizes internally."""

        return f"{amount} {unit.upper()}"

    @staticmethod
    def _canonical_weight_unit(unit: str) -> str:
        """Return the stable unit token used by logistics facts."""

        return "KG" if unit.casefold() in {"kg", "kgs", "kgm", "kilogram", "kilograms"} else "T"

    @staticmethod
    def _weight_unit_from_value(value: object) -> str | None:
        """Return the supported unit printed on a weight fact."""

        match = re.search(
            r"\b(?P<unit>kg|kgs|kgm|kilograms?|mt|mts|t|tonnes?)\b",
            str(value),
            re.IGNORECASE,
        )
        if match is None:
            return None
        return ShipmentFactExtractorMixin._canonical_weight_unit(match.group("unit"))

    def _record_unsupported_weight_candidate(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
    ) -> None:
        """Retain a labelled weight rejected because its unit is unsupported."""

        match = re.search(
            rf"\b(?P<label>gross\s+weight|net\s+weight)\b\s*[:#-]?\s*"
            rf"(?P<amount>{self._AMOUNT_PATTERN})\s*(?P<unit>[A-Za-z][A-Za-z0-9^³]*)\b",
            line,
            re.IGNORECASE,
        )
        if match is None or match.group("unit").casefold() in {
            "kg",
            "kgs",
            "kilogram",
            "kilograms",
            "t",
            "tonne",
            "tonnes",
        }:
            return
        field_name = "gross_weight" if "gross" in match.group("label").casefold() else "net_weight"
        self._append_logistics_rejection(
            bundle,
            field_key=f"package.{field_name}",
            candidate_value=f"{match.group('amount')} {match.group('unit')}",
            reason_code="unsupported_weight_unit",
            filename=filename,
            source_type=source_type,
            line=line,
            line_number=line_number,
        )

    def _extract_transport_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
    ) -> None:
        """Extract transport facts from one line."""

        route_from = self._extract_label_value(
            line,
            ("port of loading", "place of receipt", "load port", "pol"),
        ) or self._route_line_value(
            line,
            tuple(self._route_aliases_for_direction(language_codes, "from")),
        )
        if route_from and bundle.transport.route_from is None:
            bundle.transport.route_from = self._make_declaration_fact(
                key="transport.route_from",
                category=DeclarationFactCategory.TRANSPORT,
                value=route_from,
                label="Route from",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_package_fact"),
                material=True,
            )
        route_to = self._extract_label_value(
            line,
            ("port of discharge", "place of delivery", "discharge port", "pod"),
        ) or self._route_line_value(
            line,
            tuple(self._route_aliases_for_direction(language_codes, "to")),
        )
        if route_to and bundle.transport.route_to is None:
            bundle.transport.route_to = self._make_declaration_fact(
                key="transport.route_to",
                category=DeclarationFactCategory.TRANSPORT,
                value=route_to,
                label="Route to",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_package_fact"),
                material=True,
            )
        carrier = self._extract_label_value(line, party_aliases(language_codes, "carrier"))
        if (
            carrier
            and bundle.transport.carrier is None
            and not self._is_party_label_fragment(carrier, language_codes)
            and not self._PARTY_VALUE_REJECT_RE.search(carrier)
        ):
            bundle.transport.carrier = self._make_declaration_fact(
                key="transport.carrier",
                category=DeclarationFactCategory.TRANSPORT,
                value=carrier,
                label="Carrier",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_container"),
                material=False,
            )
        raw_container = re.search(
            r"\b(?:container|cont\.?)\b\s*(?:number|no\.?|n|#)?\s*[:#-]?\s*"
            r"(?P<value>\S+)",
            line,
            re.IGNORECASE,
        )
        container = self._CONTAINER_RE.search(line)
        if raw_container is not None:
            rejection_reason = self._logistics_identifier_rejection_reason(raw_container.group("value"))
            if rejection_reason is not None:
                self._append_logistics_rejection(
                    bundle,
                    field_key="transport.container_number",
                    candidate_value=raw_container.group("value"),
                    reason_code=rejection_reason,
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                )
                container = None
        if container:
            container_fact = self._make_declaration_fact(
                key="transport.container_number",
                category=DeclarationFactCategory.TRANSPORT,
                value=container.group("value"),
                label="Container number",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_transport_mode"),
                material=True,
                requires_confirmation=True,
            )
            normalized_container = str(container_fact.value).upper()
            if not any(
                str(existing.value).upper() == normalized_container for existing in bundle.transport.container_numbers
            ):
                bundle.transport.container_numbers.append(container_fact.model_copy(deep=True))
            if len(bundle.transport.container_numbers) == 1:
                bundle.transport.container_number = container_fact
            else:
                bundle.transport.container_number = None
                bundle.reference_numbers.container_number = None
        vessel = self._extract_label_value(
            line,
            ("vessel / voyage", "vessel/voyage", "vessel name", "ocean vessel", "vessel"),
        )
        if vessel and bundle.transport.vessel_or_vehicle is None:
            rejection_reason = self._logistics_identifier_rejection_reason(vessel)
            if rejection_reason is not None:
                self._append_logistics_rejection(
                    bundle,
                    field_key="transport.vessel_or_vehicle",
                    candidate_value=vessel,
                    reason_code=rejection_reason,
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                )
            else:
                bundle.transport.vessel_or_vehicle = self._make_declaration_fact(
                    key="transport.vessel_or_vehicle",
                    category=DeclarationFactCategory.TRANSPORT,
                    value=vessel,
                    label="Vessel / vehicle",
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                    confidence=reconciler_confidence("shipment_container"),
                    material=True,
                    requires_confirmation=True,
                )
        mode = self._TRANSPORT_MODE_RE.search(line)
        if mode and not (
            self._TRANSPORT_MODE_RE.fullmatch(line.strip(" |:.-"))
            or re.search(r"\b(?:transport|mode|shipment|shipped|shipping|carriage|freight|by|via|vessel|voyage|waybill)\b", line, re.IGNORECASE)
        ):
            mode = None
        if mode and bundle.transport.mode is None:
            bundle.transport.mode = self._make_declaration_fact(
                key="transport.mode",
                category=DeclarationFactCategory.TRANSPORT,
                value=mode.group("mode").upper(),
                label="Transport mode",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_reference_number"),
                material=False,
            )
        if self._DIRECT_TRANSPORT_RE.search(line) and bundle.transport.direct_transport is None:
            bundle.transport.direct_transport = self._make_declaration_fact(
                key="transport.direct_transport",
                category=DeclarationFactCategory.TRANSPORT,
                value=True,
                label="Direct transport evidence",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_direct_transport"),
                material=True,
                requires_confirmation=True,
            )
        self._extract_bill_of_lading_declaration_facts(
            bundle,
            line,
            filename=filename,
            source_type=source_type,
            line_number=line_number,
        )

    def _extract_bill_of_lading_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
    ) -> None:
        """Capture B/L identity and port fields without replacing generic route facts."""

        labeled_fields: tuple[tuple[str, tuple[str, ...], str], ...] = (
            (
                "bl_number",
                (
                    "bill of lading number",
                    "bill of landing number",
                    "bill of lading no",
                    "bill of landing no",
                    "b/l number",
                    "b/l no",
                    "bl number",
                    "bl no",
                ),
                "B/L number",
            ),
            ("voyage", ("voyage number", "voyage no"), "Voyage"),
            (
                "port_of_loading",
                ("port of loading", "load port"),
                "Port of loading",
            ),
            (
                "port_of_discharge",
                ("port of discharge", "discharge port"),
                "Port of discharge",
            ),
            ("place_of_receipt", ("place of receipt",), "Place of receipt"),
            ("place_of_delivery", ("place of delivery",), "Place of delivery"),
        )
        for attr, labels, display_label in labeled_fields:
            if getattr(bundle.transport, attr) is not None:
                continue
            value = self._extract_label_value(line, labels)
            if not value:
                continue
            fact = self._make_declaration_fact(
                key=f"transport.{attr}",
                category=DeclarationFactCategory.TRANSPORT,
                value=value,
                label=display_label,
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_package_fact"),
                material=True,
            )
            setattr(bundle.transport, attr, fact)

    @staticmethod
    def _logistics_identifier_rejection_reason(value: str) -> str | None:
        """Return a stable reason for a date or ordinal logistics identifier."""

        candidate = value.strip(" ,.;:#")
        if re.fullmatch(r"\d{1,4}(?:[-/.]\d{1,2}){1,2}", candidate):
            return "date_like_logistics_identifier"
        if re.fullmatch(r"\d+(?:st|nd|rd|th)", candidate, re.IGNORECASE):
            return "ordinal_like_logistics_identifier"
        return None

    def _append_logistics_rejection(
        self,
        bundle: DeclarationFactBundle,
        *,
        field_key: str,
        candidate_value: str,
        reason_code: str,
        filename: str,
        source_type: str,
        line: str,
        line_number: int,
    ) -> None:
        """Append one source-anchored logistics rejection without duplicates."""

        rejection = LogisticsFactRejection(
            field_key=field_key,
            candidate_value=candidate_value,
            reason_code=reason_code,
            anchor=DeclarationSourceAnchor(
                source_document=filename,
                source_type=source_type,
                field_path=field_key,
                excerpt=line[:240],
                row_number=line_number,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_package_fact"),
            ),
        )
        identity = (field_key, candidate_value, reason_code, filename, line_number)
        if any(
            (
                existing.field_key,
                existing.candidate_value,
                existing.reason_code,
                existing.anchor.source_document,
                existing.anchor.line_number,
            )
            == identity
            for existing in bundle.logistics_rejections
        ):
            return
        bundle.logistics_rejections.append(rejection)

    def _add_evidence_backed_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        *,
        origin_evidence: DocumentOriginEvidence,
        transport_evidence: TransportEvidence,
        valuation_evidence: ValuationEvidence,
    ) -> None:
        """Promote existing evidence facts into the declaration fact bundle."""

        if bundle.countries.origin_country is None and origin_evidence.claimed_origin:
            bundle.countries.origin_country = self._fact_to_declaration_fact(
                origin_evidence.claimed_origin,
                key="country.origin_country",
                category=DeclarationFactCategory.COUNTRY,
                label="Origin country",
            )
        for review_fact in (
            *origin_evidence.origin_needs_review,
            *origin_evidence.invalid_country_codes,
        ):
            self._retain_origin_review_fact(bundle, review_fact)
        if bundle.countries.dispatch_country is None and origin_evidence.dispatch_country:
            bundle.countries.dispatch_country = self._fact_to_declaration_fact(
                origin_evidence.dispatch_country,
                key="country.dispatch_country",
                category=DeclarationFactCategory.COUNTRY,
                label="Dispatch country",
            )
        if bundle.transport.route_from is None and transport_evidence.route_from:
            bundle.transport.route_from = self._fact_to_declaration_fact(
                transport_evidence.route_from,
                key="transport.route_from",
                category=DeclarationFactCategory.TRANSPORT,
                label="Route from",
            )
        if bundle.transport.route_to is None and transport_evidence.route_to:
            bundle.transport.route_to = self._fact_to_declaration_fact(
                transport_evidence.route_to,
                key="transport.route_to",
                category=DeclarationFactCategory.TRANSPORT,
                label="Route to",
            )
        if bundle.transport.direct_transport is None and transport_evidence.direct_transport_hints:
            bundle.transport.direct_transport = self._fact_to_declaration_fact(
                transport_evidence.direct_transport_hints[0],
                key="transport.direct_transport",
                category=DeclarationFactCategory.TRANSPORT,
                label="Direct transport evidence",
                value=True,
            )
        if bundle.currencies.freight_currency is None and valuation_evidence.freight_amounts:
            freight_fact = valuation_evidence.freight_amounts[0]
            currency = self._currency_from_text(str(freight_fact.value))
            if currency:
                bundle.currencies.freight_currency = self._fact_to_declaration_fact(
                    freight_fact,
                    key="currency.freight_currency",
                    category=DeclarationFactCategory.CURRENCY,
                    label="Freight currency",
                    value=currency,
                )

    def _retain_origin_review_fact(
        self,
        bundle: DeclarationFactBundle,
        fact: EvidenceFact,
    ) -> None:
        """Retain invalid or review-only origin evidence as an alternative fact."""

        retained = self._fact_to_declaration_fact(
            fact,
            key=fact.key,
            category=DeclarationFactCategory.COUNTRY,
            label=fact.label or "Origin review evidence",
        )
        retained.material = True
        retained.requires_confirmation = True
        retained_key = (
            retained.key,
            str(retained.value).casefold(),
            retained.anchors[0].source_document if retained.anchors else "",
        )
        for existing in bundle.alternatives:
            existing_key = (
                existing.key,
                str(existing.value).casefold(),
                existing.anchors[0].source_document if existing.anchors else "",
            )
            if existing_key == retained_key:
                return
        bundle.alternatives.append(retained)

    def _goods_declaration_lines_from_candidates(
        self,
        candidates: list[GoodsLineCandidate],
    ) -> list[DeclarationGoodsLine]:
        """Convert goods candidates into anchored declaration goods lines."""

        lines: list[DeclarationGoodsLine] = []
        for index, candidate in enumerate(candidates, 1):
            line_id = f"goods-{index:03d}"
            description = self._candidate_fact(
                candidate,
                key=f"goods.{line_id}.description",
                category=DeclarationFactCategory.GOODS,
                value=candidate.description,
                label="Goods description",
                material=True,
                requires_confirmation=candidate.requires_confirmation,
            )
            quantity_value, unit_value = self._quantity_from_candidate(candidate)
            quantity = (
                self._candidate_fact(
                    candidate,
                    key=f"goods.{line_id}.quantity",
                    category=DeclarationFactCategory.GOODS,
                    value=quantity_value,
                    label="Goods quantity",
                    material=True,
                    requires_confirmation=True,
                    confidence=reconciler_confidence("shipment_goods_quantity"),
                )
                if quantity_value is not None
                else None
            )
            unit = (
                self._candidate_fact(
                    candidate,
                    key=f"goods.{line_id}.unit",
                    category=DeclarationFactCategory.GOODS,
                    value=unit_value,
                    label="Goods unit",
                    material=True,
                    requires_confirmation=True,
                    confidence=reconciler_confidence("shipment_goods_quantity"),
                )
                if unit_value
                else None
            )
            line_value = self._amount_from_candidate(candidate)
            value = (
                self._candidate_fact(
                    candidate,
                    key=f"goods.{line_id}.value",
                    category=DeclarationFactCategory.GOODS,
                    value=line_value,
                    label="Goods line value",
                    material=True,
                    requires_confirmation=True,
                    confidence=reconciler_confidence("shipment_goods_value"),
                )
                if line_value
                else None
            )
            hs_code = self._hs_code_from_candidate(candidate)
            hs_fact = (
                self._candidate_fact(
                    candidate,
                    key=f"goods.{line_id}.hs_code",
                    category=DeclarationFactCategory.GOODS,
                    value=hs_code,
                    label="HS/CN/TARIC code",
                    material=True,
                    requires_confirmation=True,
                    confidence=reconciler_confidence("shipment_goods_hs_code"),
                )
                if hs_code
                else None
            )
            origin_country = (
                self._candidate_fact(
                    candidate,
                    key=f"goods.{line_id}.origin_country",
                    category=DeclarationFactCategory.GOODS,
                    value=candidate.origin_country,
                    label="Goods origin country",
                    material=True,
                    requires_confirmation=True,
                    confidence=reconciler_confidence("shipment_goods_country"),
                )
                if candidate.origin_country
                else None
            )
            currency = self._candidate_fact(
                candidate,
                key=f"goods.{line_id}.currency",
                category=DeclarationFactCategory.GOODS,
                value=candidate.currency,
                label="Goods currency",
                material=True,
                confidence=reconciler_confidence("shipment_goods_currency"),
            )
            package_count = next(
                (
                    fact.model_copy(deep=True)
                    for fact in candidate.supporting_facts
                    if fact.key in {"goods.package_count", "package.package_count"}
                ),
                None,
            )
            lines.append(
                DeclarationGoodsLine(
                    line_id=line_id,
                    description=description,
                    quantity=quantity,
                    unit=unit,
                    value=value,
                    currency=currency,
                    origin_country=origin_country,
                    hs_code=hs_fact,
                    package_count=package_count,
                    supporting_facts=[
                        fact.model_copy(deep=True)
                        for fact in candidate.supporting_facts
                        if fact.key not in {"goods.package_count", "package.package_count"}
                    ],
                    source_candidate_ids=(
                        [candidate.candidate_id] if candidate.candidate_id else []
                    ),
                    observation_ids=list(
                        dict.fromkeys(
                            [
                                *candidate.observation_ids,
                                *(
                                    observation_id
                                    for provenance in candidate.provenance
                                    for observation_id in provenance.observation_ids
                                ),
                            ]
                        )
                    ),
                    source_document_type=candidate.source_document_type,
                    confidence=candidate.confidence,
                )
            )
        return lines

    def _make_declaration_fact(
        self,
        *,
        key: str,
        category: DeclarationFactCategory,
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
    ) -> DeclarationFact:
        """Build a declaration fact from one OCR line."""

        return DeclarationFact(
            key=key,
            category=category,
            value=value,
            label=label,
            confidence=confidence,
            anchors=[
                DeclarationSourceAnchor(
                    source_document=filename,
                    source_type=source_type,
                    field_path=key,
                    excerpt=line[:240],
                    row_number=line_number,
                    line_number=line_number,
                    confidence=confidence,
                )
            ],
            material=material,
            requires_confirmation=requires_confirmation,
            notes=notes,
        )

    def _date_fact_value(
        self,
        parse_result: TradeDocumentDateParseResult,
    ) -> dict[str, object]:
        """Return structured date metadata for a declaration fact.

        Args:
            parse_result: Parsed trade document date result.

        Returns:
            JSON-compatible date metadata preserving raw and parsed values.
        """

        return {
            "raw_date": parse_result.raw_text,
            "parsed_date": (parse_result.parsed_date.isoformat() if parse_result.parsed_date is not None else None),
            "status": parse_result.status.value,
            "requires_confirmation": parse_result.requires_confirmation,
        }

    def _fact_to_declaration_fact(
        self,
        fact: EvidenceFact,
        *,
        key: str,
        category: DeclarationFactCategory,
        label: str,
        value: object | None = None,
    ) -> DeclarationFact:
        """Convert a shared evidence fact into a declaration fact."""

        return DeclarationFact(
            key=key,
            category=category,
            value=fact.value if value is None else value,
            label=label,
            confidence=fact.confidence,
            anchors=[self._anchor_from_provenance(item) for item in fact.provenance],
            material=fact.material,
            requires_confirmation=fact.requires_confirmation,
            notes=fact.notes,
        )

    def _copy_fact_for_group(
        self,
        fact: DeclarationFact,
        *,
        key: str,
        category: DeclarationFactCategory,
    ) -> DeclarationFact:
        """Copy a fact into another declaration group while preserving anchors."""

        return DeclarationFact(
            key=key,
            category=category,
            value=fact.value,
            label=fact.label,
            confidence=fact.confidence,
            anchors=[anchor.model_copy(deep=True) for anchor in fact.anchors],
            material=fact.material,
            requires_confirmation=fact.requires_confirmation,
            notes=fact.notes,
        )

    @staticmethod
    def _append_fact_note(existing: str, note: str) -> str:
        """Append a reviewer note if it is not already present."""

        if not existing:
            return note
        if note in existing:
            return existing
        return f"{existing} {note}"

    def _candidate_fact(
        self,
        candidate: GoodsLineCandidate,
        *,
        key: str,
        category: DeclarationFactCategory,
        value: object,
        label: str,
        material: bool,
        requires_confirmation: bool = False,
        confidence: float | None = None,
    ) -> DeclarationFact:
        """Build a declaration fact from a goods candidate."""

        provenance = candidate.provenance or [EvidenceProvenance()]
        return DeclarationFact(
            key=key,
            category=category,
            value=value,
            label=label,
            confidence=confidence if confidence is not None else candidate.confidence,
            anchors=[
                self._anchor_from_provenance(item)
                for item in provenance
            ],
            material=material,
            requires_confirmation=requires_confirmation,
        )

    def _anchor_from_provenance(
        self,
        provenance: EvidenceProvenance,
    ) -> DeclarationSourceAnchor:
        """Convert shared evidence provenance into a declaration source anchor."""

        return DeclarationSourceAnchor(
            source_document=provenance.source_document,
            source_document_id=provenance.source_document_id,
            source_type=provenance.source_type,
            field_path=provenance.field_path,
            excerpt=provenance.excerpt,
            page_number=provenance.page_number,
            table_id=provenance.table_id,
            row_number=provenance.line_number,
            line_number=provenance.line_number,
            confidence=provenance.confidence,
        )

    def _extract_label_value(self, line: str, labels: Sequence[str]) -> str | None:
        """Extract a value after one of several textual labels."""

        value = self._label_tail_from_line(line, labels)
        return value[:160] if value else None

    def _label_tail_from_line(self, line: str, labels: Sequence[str]) -> str | None:
        """Extract text after a dictionary-backed label.

        Args:
            line: Source OCR line.
            labels: Candidate labels.

        Returns:
            Cleaned text after the matched label, or None.
        """

        for label in sorted(labels, key=len, reverse=True):
            pattern = re.compile(
                rf"(?<![\w-]){re.escape(label)}(?![\w-])"
                rf"\s*(?:no\.?|number|nr\.?|№|#)?\s*[:#№-]?\s*(?P<value>.+)$",
                re.IGNORECASE,
            )
            match = pattern.search(line)
            if not match:
                continue
            value = re.sub(r"\s+", " ", match.group("value")).strip(" ,.;:-")
            return value or None
        return None

    def _line_has_any_label(self, line: str, labels: Sequence[str]) -> bool:
        """Return whether a line contains any dictionary-backed label."""

        return match_any_signal(line, labels) is not None

    def _invoice_number_from_line(
        self,
        line: str,
        language_codes: list[str],
    ) -> str | None:
        """Extract invoice number from multilingual invoice labels."""

        invoice_number = self._INVOICE_NUMBER_RE.search(line)
        if invoice_number:
            return invoice_number.group("value")
        value = self._label_tail_from_line(
            line,
            group_aliases(language_codes, "invoice_number_label"),
        )
        if not value:
            return None
        value = re.split(
            r"(?<![\w-])"
            r"(?:invoice|date|дата|datum|facture|fattura|factura|faktura)"
            r"(?![\w-])",
            value,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        match = re.search(
            r"[A-Z\u0410-\u042F0-9][A-Z\u0410-\u042F0-9./-]{1,}",
            value,
            re.IGNORECASE,
        )
        if not match:
            return value[:80] if any(char.isdigit() for char in value) else None
        candidate = match.group(0).strip(" ,.;:-")
        return candidate if any(char.isdigit() for char in candidate) else None

    @staticmethod
    def _reference_invoice_number_from_line(line: str) -> str | None:
        """Extract a commercial invoice reference number when no invoice label exists."""

        match = re.match(
            r"^\s*(?:reference\s*(?:no\.?|number|num|#)|ref\.?\s*(?:no\.?|num|#)|"
            r"refrence\s*(?:no\.?|number|num|#))\s*[:#№.-]?\s*"
            r"(?P<value>[A-Z0-9][A-Z0-9./-]{2,})\b",
            line,
            re.IGNORECASE,
        )
        if match is None:
            return None
        value = match.group("value").strip(" ,.;:-")
        return value if any(char.isdigit() for char in value) else None

    def _invoice_number_from_header_value_lines(
        self,
        header_line: str,
        value_lines: Sequence[str],
        language_codes: list[str],
    ) -> str | None:
        """Return the best invoice-number candidate from split OCR header values."""

        candidates: list[tuple[int, str]] = []
        context = f"{header_line} {' '.join(value_lines)}"
        for index, value_line in enumerate(value_lines):
            cleaned_line = value_line.strip()
            if not cleaned_line:
                continue
            labelled_value = self._invoice_number_from_line(cleaned_line, language_codes)
            if labelled_value:
                candidates.append((100 - index, labelled_value))
                continue
            for match in re.finditer(
                r"[A-Z\u0410-\u042F0-9][A-Z\u0410-\u042F0-9./-]{1,}",
                cleaned_line,
                flags=re.IGNORECASE,
            ):
                candidate = match.group(0).strip(" ,.;:-")
                if not candidate or not any(char.isdigit() for char in candidate):
                    continue
                if self._looks_like_date_cell(candidate, context):
                    continue
                score = 10 - index
                if any(char.isalpha() for char in candidate) and any(char.isdigit() for char in candidate):
                    score += 20
                if len(candidate) >= 4:
                    score += 8
                if candidate.isdigit() and len(candidate) <= 2:
                    score -= 20
                if self._line_has_proforma_reference_label(header_line):
                    score -= 10
                candidates.append((score, candidate))
        if not candidates:
            return None
        return sorted(candidates, key=lambda item: item[0], reverse=True)[0][1]

    @staticmethod
    def _looks_like_date_cell(candidate: str, context: str) -> bool:
        """Return whether a header-table token is more likely a date fragment."""

        cleaned = candidate.strip(" ,.;:-")
        if not cleaned:
            return False
        lowered_context = context.casefold()
        has_date_context = any(
            token in lowered_context
            for token in (
                "date",
                "datum",
                "дата",
                "fatura tarihi",
                "invoice date",
                "belegdatum",
            )
        )
        if not has_date_context:
            return False
        if cleaned.isdigit() and len(cleaned) <= 2:
            return True
        return bool(
            re.fullmatch(
                r"\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?",
                cleaned,
            )
        )

    @staticmethod
    def _weight_kg_value(value: object) -> Decimal | None:
        text = str(value or "")
        match = re.search(
            r"(?P<amount>\d{1,3}(?:[ \u00a0.,']\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)\s*"
            r"(?P<unit>kg|kgs|kgm|kilograms?|mt|mts|t|tonnes?)?\b",
            text,
            re.IGNORECASE,
        )
        if match is None:
            return None
        raw = match.group("amount").replace("\u00a0", " ").replace(" ", "").replace("'", "")
        if "," in raw and "." in raw:
            if raw.rfind(",") > raw.rfind("."):
                raw = raw.replace(".", "").replace(",", ".")
            else:
                raw = raw.replace(",", "")
        elif "," in raw:
            parts = raw.split(",")
            raw = (
                "".join(parts[:-1]) + "." + parts[-1]
                if len(parts[-1]) <= 3 and len(parts) > 1
                else raw.replace(",", "")
            )
        try:
            amount = Decimal(raw)
        except Exception:
            return None
        unit = (match.group("unit") or "kg").casefold()
        if unit in {"t", "ton", "tons", "tonne", "tonnes", "mt", "mts"}:
            return amount * Decimal("1000")
        return amount

    def _weight_value_from_line(
        self,
        line: str,
        language_codes: list[str],
    ) -> tuple[str, str, str] | None:
        """Extract package weight key, amount, and unit from one line."""

        if self._is_form_caption_weight_line(line) and not self._line_has_cargo_mass(line):
            return None
        labelled = self._PACKAGE_WEIGHT_RE.search(line)
        if labelled and not self._amount_looks_like_form_box(labelled.group("amount"), line):
            return (
                self._weight_key_from_label(labelled.group("label")),
                labelled.group("amount"),
                labelled.group("unit"),
            )

        if not self._line_has_any_label(
            line,
            group_aliases(language_codes, "weight_labels"),
        ) and not re.search(r"\b(?:n\.?\s*w\.?|g\.?\s*w\.?|nw|gw)\b", line, re.IGNORECASE):
            return None
        cargo = self._first_cargo_mass(line)
        if cargo is None:
            amount_match = re.search(
                rf"(?P<amount>{self._WEIGHT_AMOUNT_TOKEN})\s*"
                rf"(?P<unit>{self._WEIGHT_UNIT_TOKEN})\b",
                line,
                re.IGNORECASE,
            )
            if not amount_match or self._amount_looks_like_form_box(amount_match.group("amount"), line):
                return None
            amount, unit = amount_match.group("amount"), amount_match.group("unit")
        else:
            amount, unit = cargo
        lower = line.casefold()
        gross_aliases = line_item_aliases(language_codes, "gross_weight")
        net_aliases = line_item_aliases(language_codes, "net_weight")
        if any(alias.casefold() in lower for alias in gross_aliases) or self._line_looks_like_gross_label(
            line, language_codes
        ):
            key = "gross_weight"
        elif any(alias.casefold() in lower for alias in net_aliases):
            key = "net_weight"
        else:
            key = "gross_weight"
        return key, amount, unit

    def _gross_weight_value_from_logistics_line(
        self,
        line: str,
    ) -> tuple[str, str, str] | None:
        """Extract unlabeled CMR gross weight rows ending with GROSS."""

        if self._is_form_caption_weight_line(line) and not self._line_has_cargo_mass(line):
            return None
        match = re.search(
            rf"(?P<amount>{self._WEIGHT_AMOUNT_TOKEN})\s*(?P<unit>{self._WEIGHT_UNIT_TOKEN})?\s+gross\b",
            line,
            re.IGNORECASE,
        )
        if match is None:
            return None
        amount = match.group("amount")
        if self._amount_looks_like_form_box(amount, line):
            return None
        return "gross_weight", amount, match.group("unit") or "KG"

    def _first_matching_line(self, normalized_text: str, needles: Sequence[str]) -> str:
        """Return the first line containing any needle."""

        for line in normalized_text.splitlines():
            lowered = line.casefold()
            if any(needle.casefold() in lowered for needle in needles):
                return line.strip()[:240]
        return normalized_text[:240]

    def _first_matching_alias_line(
        self,
        normalized_text: str,
        aliases: Sequence[str],
    ) -> str | None:
        """Return the first line matching dictionary-backed aliases."""

        for line in normalized_text.splitlines():
            if self._line_has_any_label(line, aliases):
                return line.strip()[:240]
        return None

    def _first_matching_invoice_number_line(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> str | None:
        """Return the first line containing a multilingual invoice number."""

        for line in normalized_text.splitlines():
            if self._invoice_number_from_line(line, language_codes):
                return line.strip()[:240]
        return None

    def _first_matching_party_line(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> str | None:
        """Return the first line containing a core party label."""

        for line in normalized_text.splitlines():
            if any(
                self._line_has_any_label(line, party_aliases(language_codes, role))
                for role in ("seller", "buyer", "exporter", "importer", "consignee")
            ):
                return line.strip()[:240]
        return None

    def _first_matching_pattern_line(
        self,
        normalized_text: str,
        pattern: re.Pattern[str],
    ) -> str | None:
        """Return the first line matching a compiled pattern."""

        for line in normalized_text.splitlines():
            if pattern.search(line):
                return line.strip()[:240]
        return None

    def _first_line_containing(
        self,
        normalized_text: str,
        needles: tuple[str, ...],
    ) -> str | None:
        """Return the first line containing any case-insensitive text needle."""

        for line in normalized_text.splitlines():
            lowered = line.lower()
            if any(needle in lowered for needle in needles):
                return line.strip()[:240]
        return None

    def _extract_numbered_box_band_facts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_codes: list[str],
    ) -> None:
        """Bind numbered form-box headers to the following value or TOTAL band."""

        lines = [
            (line_number, re.sub(r"\s+", " ", line).strip())
            for line_number, line in enumerate(normalized_text.splitlines(), 1)
            if line.strip()
        ]
        if not lines:
            return
        header_roles: list[str] = []
        header_end_index = 0
        box_pattern = re.compile(
            r"(?P<box>\d{1,2})\)\s*(?P<label>[^0-9]+?)(?=(?:\d{1,2}\)|$))"
        )
        for index, (_line_number, line) in enumerate(lines):
            for match in box_pattern.finditer(line):
                role = resolve_table_column_role(match.group("label"))
                if role in {"net_weight", "gross_weight", "description", "quantity", "line_value"}:
                    header_roles.append(role)
                    header_end_index = index + 1
        if "net_weight" not in header_roles and "gross_weight" not in header_roles:
            return
        total_index: int | None = None
        for index in range(header_end_index, len(lines)):
            if re.match(r"^total\b", lines[index][1].casefold()):
                total_index = index
                break
        value_lines = lines[header_end_index:total_index] if total_index is not None else lines[header_end_index:]
        total_lines = lines[total_index + 1 : total_index + 8] if total_index is not None else []
        amount_source = total_lines or value_lines
        amounts = self._mass_amounts_from_numbered_band(
            amount_source,
            language_codes=language_codes,
            allow_unitless="net_weight" in header_roles or "gross_weight" in header_roles,
        )
        if "net_weight" in header_roles and "gross_weight" in header_roles and len(amounts) >= 2:
            net_amount, net_unit, net_line, net_number = amounts[0]
            gross_amount, gross_unit, gross_line, gross_number = amounts[-1]
            self._assign_package_weight_fact(
                bundle,
                "net_weight",
                net_amount,
                net_unit,
                filename=filename,
                source_type=source_type,
                line=net_line,
                line_number=net_number,
                replace=True,
            )
            self._assign_package_weight_fact(
                bundle,
                "gross_weight",
                gross_amount,
                gross_unit,
                filename=filename,
                source_type=source_type,
                line=gross_line,
                line_number=gross_number,
                replace=True,
            )
            return
        if "net_weight" in header_roles and amounts:
            amount, unit, line, line_number = amounts[0]
            self._assign_package_weight_fact(
                bundle,
                "net_weight",
                amount,
                unit,
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                replace=bundle.packages.net_weight is None,
            )
        if "gross_weight" in header_roles and len(amounts) >= (2 if "net_weight" in header_roles else 1):
            amount, unit, line, line_number = amounts[-1]
            self._assign_package_weight_fact(
                bundle,
                "gross_weight",
                amount,
                unit,
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                replace=bundle.packages.gross_weight is None,
            )


    def _mass_amounts_from_numbered_band(
        self,
        lines: Sequence[tuple[int, str]],
        *,
        language_codes: list[str],
        allow_unitless: bool,
    ) -> list[tuple[str, str, str, int]]:
        """Return mass amounts from a numbered-form value or TOTAL band."""

        amounts: list[tuple[str, str, str, int]] = []
        for line_number, line in lines:
            if re.search(r"\b(?:bags?|pallets?|packages?|pkgs?|drums?)\b", line, re.IGNORECASE):
                continue
            matches = self._weight_amount_unit_matches(line, allow_unitless=allow_unitless)
            for match in matches:
                amount = match.group("amount")
                if self._looks_like_contact_mass(amount, line):
                    continue
                amounts.append(
                    (amount, match.group("unit") or "KG", line, line_number)
                )
        return amounts


    def _assign_package_weight_fact(
        self,
        bundle: DeclarationFactBundle,
        key: str,
        amount: str,
        unit: str,
        *,
        filename: str,
        source_type: str,
        line: str,
        line_number: int,
        replace: bool,
    ) -> None:
        """Write or replace one package mass fact."""

        if getattr(bundle.packages, key) is not None and not replace:
            return
        if self._looks_like_contact_mass(amount, line):
            return
        setattr(
            bundle.packages,
            key,
            self._make_declaration_fact(
                key=f"package.{key}",
                category=DeclarationFactCategory.PACKAGE,
                value=f"{amount} {unit.upper()}",
                label="Gross weight" if key == "gross_weight" else "Net weight",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("shipment_transport_mode"),
                material=True,
                requires_confirmation=True,
                notes="Resolved from numbered packing-list headers.",
            ),
        )


    def _weight_amount_unit_matches(
        self,
        line: str,
        *,
        allow_unitless: bool = False,
    ) -> list[re.Match[str]]:
        """Return mass amount/unit matches that are not form-box numbers."""

        matches = list(
            re.finditer(
                rf"(?P<amount>{self._AMOUNT_PATTERN})\s*(?P<unit>kg|kgs|kilograms?|t|tonnes?)\b",
                line,
                re.IGNORECASE,
            )
        )
        filtered = [
            match
            for match in matches
            if not self._amount_match_is_form_box(line, match)
        ]
        if filtered or not allow_unitless:
            return filtered
        unitless = list(
            re.finditer(
                rf"(?P<amount>{self._AMOUNT_PATTERN})(?P<unit>)(?!\s*(?:EUR|USD|GBP|BGN)\b)",
                line,
                re.IGNORECASE,
            )
        )
        return [
            match
            for match in unitless
            if not self._amount_match_is_form_box(line, match)
            and not self._amount_followed_by_explicit_non_mass_unit(line, match)
            and (
                "," in match.group("amount")
                or "." in match.group("amount")
                or len(re.sub(r"\D", "", match.group("amount"))) >= 4
            )
        ]

    @staticmethod
    def _amount_followed_by_explicit_non_mass_unit(line: str, match: re.Match[str]) -> bool:
        """Return whether a unit token after the amount is not a mass unit.

        Unitless mass parsing must not swallow values such as ``54,838 M3``.
        """

        after = line[match.end("amount") :]
        unit_match = re.match(r"\s*([A-Za-z][A-Za-z0-9^³]*)\b", after)
        if unit_match is None:
            return False
        return unit_match.group(1).casefold() not in {
            "kg",
            "kgs",
            "kilogram",
            "kilograms",
            "t",
            "tonne",
            "tonnes",
        }

    @staticmethod


    @staticmethod
    def _amount_match_is_form_box(line: str, match: re.Match[str]) -> bool:
        """Return whether an amount token is a numbered form box such as ``11)``."""

        amount = match.group("amount")
        if not re.fullmatch(r"\d{1,2}", amount):
            return False
        after = line[match.end("amount") : match.end("amount") + 1]
        return after == ")"


    def _weight_header_flags(self, line: str) -> tuple[bool, bool]:
        """Return whether a line names net weight and/or gross weight."""

        lowered = line.casefold()
        has_net = bool(
            re.search(r"net[\s-]*weight|\bnetto\b|\bнето\b|\bнетно\b", lowered)
        )
        has_gross = bool(
            re.search(r"gross[\s-]*weight|\bbrutto\b|\bbruto\b|\bбруто\b", lowered)
        )
        return has_net, has_gross


    def _joined_weight_line(self, line: str, following_line: str) -> str:
        """Join a weight header line with the next row of KGS amounts."""

        if not following_line:
            return line
        has_net, has_gross = self._weight_header_flags(line)
        if not (has_net or has_gross):
            return line
        if self._weight_amount_unit_matches(line):
            return line
        if not self._weight_amount_unit_matches(
            following_line,
            allow_unitless=has_net or has_gross,
        ):
            return line
        return f"{line} {following_line}"


    def _weight_values_from_line(
        self,
        line: str,
        language_codes: list[str],
        *,
        following_line: str = "",
    ) -> list[tuple[str, str, str]]:
        """Extract net/gross weight tuples from one packing-list line."""

        combined = self._joined_weight_line(line, following_line)
        has_net, has_gross = self._weight_header_flags(combined)
        amount_matches = self._weight_amount_unit_matches(
            combined,
            allow_unitless=has_net or has_gross,
        )
        if has_net and has_gross and len(amount_matches) >= 2:
            first, last = amount_matches[0], amount_matches[-1]
            return [
                ("net_weight", first.group("amount"), first.group("unit") or "KG"),
                ("gross_weight", last.group("amount"), last.group("unit") or "KG"),
            ]

        values: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        for weight_match in self._WEIGHT_RE.finditer(combined):
            if self._amount_match_is_form_box(combined, weight_match):
                continue
            label = weight_match.group("label").casefold()
            key = (
                "gross_weight"
                if any(term in label for term in ("gross", "brutto", "bruto"))
                else "net_weight"
            )
            if key in seen:
                continue
            seen.add(key)
            values.append(
                (key, weight_match.group("amount"), weight_match.group("unit"))
            )
        if values:
            return values

        if not amount_matches:
            return []
        if not self._line_has_any_label(
            combined,
            group_aliases(language_codes, "weight_labels"),
        ) and not (has_net or has_gross):
            return []
        lower = combined.casefold()
        gross_aliases = line_item_aliases(language_codes, "gross_weight")
        net_aliases = line_item_aliases(language_codes, "net_weight")
        if has_net and not has_gross:
            key = "net_weight"
        elif has_gross and not has_net:
            key = "gross_weight"
        elif any(alias.casefold() in lower for alias in gross_aliases):
            key = "gross_weight"
        elif any(alias.casefold() in lower for alias in net_aliases):
            key = "net_weight"
        else:
            key = "gross_weight"
        match = amount_matches[0]
        return [(key, match.group("amount"), match.group("unit") or "KG")]

