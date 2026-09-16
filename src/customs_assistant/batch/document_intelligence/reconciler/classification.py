# ruff: noqa
"""Deterministic document classification and signal scoring."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.reconciler.calibration import (
    commercial_invoice_confidence,
    fixed_document_confidence,
    freight_invoice_confidence,
    PACKING_LIST_FALLBACK_CONFIDENCE,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationMissingSourceWarning,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentInput,
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
    TransportEvidence,
    ValuationEvidence,
    document_evidence_uses,
    document_legal_function,
)
from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    PartyRoleName,
    TradeTokenMatch,
    combined_aliases,
    group_aliases,
    is_atr_reference_noise_line,
    is_atr_signal_alias,
    line_item_aliases,
    match_atr_form_identity,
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

_ATR_FILENAME_STEMS = {"atr", "atrmovementcertificate", "atrcertificate"}
_BILL_OF_LADING_FILENAME_STEMS = {
    "billoflading",
    "billoflanding",
    "oceanbilloflading",
    "conosament",
    "konosament",
    "konosement",
}
_SEA_WAYBILL_FILENAME_STEMS = {
    "seawaybill",
    "nonnegotiableseawaybill",
}

_CUSTOMS_MARKER_TRANSLATION = str.maketrans(
    {
        "İ": "I",
        "ı": "i",
        "Ü": "U",
        "ü": "u",
        "Ö": "O",
        "ö": "o",
        "Ş": "S",
        "ş": "s",
        "Ğ": "G",
        "ğ": "g",
        "Ç": "C",
        "ç": "c",
        "А": "A",
        "а": "a",
        "В": "B",
        "в": "b",
        "Е": "E",
        "е": "e",
        "К": "K",
        "к": "k",
        "М": "M",
        "м": "m",
        "Н": "H",
        "н": "h",
        "О": "O",
        "о": "o",
        "Р": "P",
        "р": "p",
        "С": "C",
        "с": "c",
        "Т": "T",
        "т": "t",
        "Х": "X",
        "х": "x",
    }
)

_CUSTOMS_DOCUMENT_MARKERS: tuple[
    tuple[DocumentType, DocumentRole, str, tuple[str, ...]],
    ...,
] = (
    (
        DocumentType.NOTICE_OF_ARRIVAL,
        DocumentRole.SUPPORTING_TRANSPORT,
        "Notice of arrival",
        (
            "notice of arrival",
            "arrival notice",
            "cargo arrival notice",
            "уведомление за пристигане",
            "известие за пристигане",
        ),
    ),
    (
        DocumentType.DISPATCH_INSTRUCTION,
        DocumentRole.SUPPORTING_TRANSPORT,
        "Dispatch instruction",
        (
            "dispatch instruction",
            "dispatch instructions",
            "shipping instruction",
            "заявка за автомобилен транспорт",
            "нареждане за експедиция",
            "нареждане за операции с контейнери",
        ),
    ),
    (
        DocumentType.SEA_WAYBILL,
        DocumentRole.SUPPORTING_TRANSPORT,
        "Sea waybill",
        (
            "sea waybill",
            "non-negotiable sea waybill",
            "non negotiable sea waybill",
        ),
    ),
    (
        DocumentType.HEALTH_CERTIFICATE,
        DocumentRole.SUPPORTING_GOODS_DETAIL,
        "Health certificate",
        ("health certificate", "sanitary certificate", "veterinary health certificate"),
    ),
    (
        DocumentType.TARIFF_NOTICE,
        DocumentRole.IGNORE,
        "Tariff notice",
        (
            "tariff notice",
            "tariff notification",
            "taric notification",
            "customs tariff notice",
        ),
    ),
    (
        DocumentType.PRIOR_CUSTOMS_CALCULATION,
        DocumentRole.IGNORE,
        "Prior customs calculation",
        (
            "prior customs calculation",
            "prior customs duty calculation",
            "customs duty calculation",
            "customs tax calculation",
        ),
    ),
    (
        DocumentType.CREDIT_NOTE,
        DocumentRole.SUPPORTING_VALUATION,
        "Credit note",
        (
            "credit note",
            "credit memo",
            "credit memorandum",
            "commercial credit note",
        ),
    ),
    (
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentRole.SUPPORTING_ORIGIN,
        "A.TR movement certificate",
        (
            "a.tr movement certificate",
            "a.tr. movement certificate",
            "a.tr",
            "a.tr.",
            "atr movement certificate",
            "dolaşım belgesi",
            "dolasim belgesi",
            "warenverkehrsbescheinigung",
        ),
    ),
    (
        DocumentType.RULES_OR_GUIDANCE,
        DocumentRole.IGNORE,
        "Rules or guidance",
        (
            "rules of origin guidance",
            "rules of origin instructions",
            "guidance notes",
            "completion guidance",
            "instructions for completion",
            "how to complete",
            "explanatory notes",
        ),
    ),
    (
        DocumentType.INSTRUCTION_PAGE,
        DocumentRole.IGNORE,
        "Instruction page",
        (
            "instruction page",
            "form instructions",
            "instructions for filling",
            "completion instructions",
        ),
    ),
    (
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        DocumentRole.SUPPORTING_GOODS_DETAIL,
        "Certificate of analysis",
        (
            "certificate of analysis",
            "analysis certificate",
            "laboratory analysis",
            "test certificate",
            "certificado de análisis",
            "certificado de analisis",
        ),
    ),
    (
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentRole.SUPPORTING_GOODS_DETAIL,
        "Inspection certificate",
        (
            "inspection certificate",
            "certificate of inspection",
            "material certificate",
            "certificate 3.1",
            "en 10204",
        ),
    ),
    (
        DocumentType.CERTIFICATE_OF_QUALITY,
        DocumentRole.SUPPORTING_GOODS_DETAIL,
        "Certificate of quality",
        (
            "certificate of quality",
            "quality certificate",
            "quality control certificate",
            "certificate of conformity",
            "conformity certificate",
        ),
    ),
    (
        DocumentType.SAFETY_DATA_SHEET,
        DocumentRole.SUPPORTING_GOODS_DETAIL,
        "Safety data sheet",
        (
            "material safety data sheet",
            "safety data sheet",
            "msds",
        ),
    ),
    (
        DocumentType.TIR_CARNET,
        DocumentRole.SUPPORTING_TRANSPORT,
        "TIR carnet",
        (
            "tir carnet",
            "тир карнет",
            "carnet tir",
        ),
    ),
    (
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentRole.SUPPORTING_ORIGIN,
        "Certificate of origin",
        (
            "certificate of origin",
            "certificat d'origine",
            "ursprungszeugnis",
            "сертификат за произход",
            "origin certificate",
        ),
    ),
    (
        DocumentType.NON_MANIPULATION_STATEMENT,
        DocumentRole.SUPPORTING_ORIGIN,
        "Non-manipulation statement",
        (
            "non manipulation",
            "non-manipulation",
            "not manipulated",
            "not undergone any manipulation",
            "bonded warehouse",
            "direct transport",
            "not released for free circulation",
        ),
    ),
    (
        DocumentType.CUSTOMS_DECLARATION,
        DocumentRole.IGNORE,
        "Customs declaration",
        (
            "customs declaration",
            "import declaration",
            "export declaration",
            "single administrative document",
            "gumruk beyannamesi",
            "митническа декларация",
            "декларация за внос",
        ),
    ),
    (
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentRole.IGNORE,
        "Temporary storage declaration",
        (
            "temporary storage declaration",
            "temporary storage",
            "cession declaration",
            "warehouse declaration",
            "временно складиране",
            "складова декларация",
        ),
    ),
    (
        DocumentType.TRANSIT_ITEM_LIST,
        DocumentRole.SUPPORTING_TRANSPORT,
        "Transit item list",
        (
            "transit item list",
            "list of items",
            "kalem listesi",
            "item list for transit",
        ),
    ),
    (
        DocumentType.TRANSIT_DECLARATION,
        DocumentRole.SUPPORTING_TRANSPORT,
        "Transit declaration",
        (
            "transit accompanying document",
            "transit declaration",
            "ncts",
            "transit refakat belgesi",
            "транзитна декларация",
        ),
    ),
    (
        DocumentType.INSURANCE_CERTIFICATE,
        DocumentRole.SUPPORTING_VALUATION,
        "Insurance certificate",
        (
            "insurance certificate",
            "certificate of insurance",
            "marine insurance certificate",
            "cargo insurance certificate",
            "insurance policy",
            "застрахователна полица",
            "сертификат за застраховка",
            "не е застрахована",
        ),
    ),
    (
        DocumentType.PAYMENT_ORDER,
        DocumentRole.IGNORE,
        "Payment order",
        (
            "payment order",
            "payment confirmation",
            "bank transfer",
            "allianz bank",
            "платежно нареждане",
            "преводно нареждане",
        ),
    ),
    (
        DocumentType.SERVICE_INVOICE,
        DocumentRole.SUPPORTING_VALUATION,
        "Service invoice",
        (
            "customs representation",
            "customs broker service",
            "brokerage service",
            "service invoice",
            "terminal invoice",
            "terminal handling invoice",
            "terminal handling charges",
            "terminal handling charge",
            "delivery order fee",
            "услуга митническо представителство",
            "митническо представителство",
        ),
    ),
)

_CUSTOMS_HELPER_CONTEXT_RE = re.compile(
    r"\b("
    r"customs\s+(?:office|authority|broker|agent|representative)|"
    r"declaration\s+(?:no|number|reference)|"
    r"mrn|"
    r"single\s+administrative\s+document|"
    r"procedure\s+40\s+00|"
    r"release\s+for\s+free\s+circulation|"
    r"митническо\s+(?:учреждение|представителство)|"
    r"митнически\s+(?:агент|представител)"
    r")\b",
    re.IGNORECASE,
)
_ORIGIN_CERTIFICATE_STRUCTURE_RE = re.compile(
    r"\b("
    r"certificate\s+of\s+origin|"
    r"certificat\s+d['’]?origine|"
    r"ursprungszeugnis|"
    r"сертификат\s+за\s+произход|"
    r"chamber\s+of\s+commerce|"
    r"issuing\s+authority\s+certif(?:y|ies)"
    r")\b",
    re.IGNORECASE,
)
_BILL_OF_LADING_TITLE_RE = re.compile(
    r"\b(?:ocean\s+|sea\s+)?bill\s+of\s+la[dn]ding\b|\bnon[-\s]?negotiable\s+(?:sea\s+)?waybill\b",
    re.IGNORECASE,
)
_BILL_OF_LADING_STRUCTURAL_RE = re.compile(
    r"\b(vessel|voyage|port\s+of\s+loading|port\s+of\s+discharge|place\s+of\s+receipt|"
    r"place\s+of\s+delivery|carrier|shipper|consignee|container\s+no)\b",
    re.IGNORECASE,
)


class ReconcilerClassificationMixin:
    """Mixin for deterministic document classification and signal scoring."""

    @staticmethod
    def _filename_is_atr_movement_certificate(filename: str) -> bool:
        """Return whether the filename itself identifies a standalone A.TR form."""

        basename = re.split(r"[\\/]", filename or "")[-1]
        stem = re.sub(r"\.[^.]+$", "", basename)
        compact = re.sub(r"[^a-z0-9]+", "", stem.casefold())
        return compact in _ATR_FILENAME_STEMS

    @staticmethod
    def _filename_is_bill_of_lading(filename: str) -> bool:
        """Return whether the filename itself identifies a bill of lading.

        Accepts the common ``Bill_of_Landing`` spelling.
        """

        basename = re.split(r"[\\/]", filename or "")[-1]
        stem = re.sub(r"\.[^.]+$", "", basename)
        compact = re.sub(r"[^a-z0-9]+", "", stem.casefold())
        return compact in _BILL_OF_LADING_FILENAME_STEMS

    @staticmethod
    def _filename_is_sea_waybill(filename: str) -> bool:
        """Return whether the filename itself identifies a sea waybill."""

        basename = re.split(r"[\\/]", filename or "")[-1]
        stem = re.sub(r"\.[^.]+$", "", basename)
        compact = re.sub(r"[^a-z0-9]+", "", stem.casefold())
        return compact in _SEA_WAYBILL_FILENAME_STEMS

    def _commercial_invoice_signal_summary(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> tuple[int, list[str]]:
        """Score commercial invoice signals without relying on one exact phrase."""

        score = 0
        evidence: list[str] = []

        def add(weight: int, line: str | None) -> None:
            nonlocal score
            score += weight
            excerpt = (line or "").strip()
            if excerpt and excerpt not in evidence:
                evidence.append(excerpt[:240])

        heading = self._first_matching_alias_line(
            normalized_text,
            group_aliases(language_codes, "invoice_heading"),
        )
        if heading:
            add(2, heading)

        invoice_reference = self._first_matching_invoice_number_line(
            normalized_text,
            language_codes,
        )
        if invoice_reference:
            add(1, invoice_reference)

        invoice_date = self._first_matching_alias_line(
            normalized_text,
            group_aliases(language_codes, "invoice_date_label"),
        )
        if invoice_date:
            add(1, invoice_date)

        party_line_count = sum(
            1
            for line in normalized_text.splitlines()
            if any(
                self._line_has_any_label(line, party_aliases(language_codes, role))
                for role in ("seller", "buyer", "exporter", "importer", "consignee")
            )
        )
        if party_line_count:
            add(
                1 if party_line_count < 2 else 2,
                self._first_matching_party_line(normalized_text, language_codes),
            )

        total_line = self._first_matching_alias_line(
            normalized_text,
            [
                *group_aliases(language_codes, "total_labels"),
                *group_aliases(language_codes, "goods_value_labels"),
            ],
        )
        if total_line:
            add(2, total_line)

        item_line = self._first_line_item_signal(normalized_text, language_codes)
        if item_line:
            add(2, item_line)

        currency_line = self._first_currency_line(normalized_text)
        if currency_line:
            add(1, currency_line)

        return score, evidence

    def _has_line_item_table_signal(
        self,
        normalized_text: str,
        language_codes: list[str] | None = None,
    ) -> bool:
        """Return whether OCR text contains goods/item table structure."""

        return (
            self._first_line_item_signal(
                normalized_text,
                normalize_language_codes(language_codes or ["en"]),
            )
            is not None
        )

    def _first_line_item_signal(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> str | None:
        """Return the first line that looks like a goods table or row."""

        header_aliases = [
            *line_item_aliases(language_codes, "description"),
            *line_item_aliases(language_codes, "quantity"),
            *line_item_aliases(language_codes, "unit_price"),
            *line_item_aliases(language_codes, "total_price"),
        ]
        for line in normalized_text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if self._LINE_ITEM_HEADER_RE.search(stripped) or self._line_has_any_label(
                stripped,
                header_aliases,
            ):
                return stripped[:240]
            if self._vehicle_goods_candidate_from_line(stripped) is not None:
                return stripped[:240]
            if self._VIN_RE.search(stripped) and self._amount_text_from_line(stripped):
                return stripped[:240]
        return None

    def _classify_document(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_context: DocumentLanguageContext,
    ) -> DocumentRecord:
        """Classify document type and role with deterministic signals."""

        lower_text = normalized_text.lower()
        language_codes = language_context.applied_language_packs
        customs_marker = self._customs_document_marker(normalized_text)
        if customs_marker is None and self._filename_is_atr_movement_certificate(filename):
            customs_marker = (
                DocumentType.ATR_MOVEMENT_CERTIFICATE,
                DocumentRole.SUPPORTING_ORIGIN,
                "A.TR movement certificate",
                TradeTokenMatch(alias=filename, start=0, end=len(filename)),
            )
        if customs_marker is None and self._filename_is_sea_waybill(filename):
            customs_marker = (
                DocumentType.SEA_WAYBILL,
                DocumentRole.SUPPORTING_TRANSPORT,
                "Sea waybill",
                TradeTokenMatch(alias=filename, start=0, end=len(filename)),
            )
        if customs_marker is None and self._filename_is_bill_of_lading(filename):
            customs_marker = (
                DocumentType.BILL_OF_LADING,
                DocumentRole.SUPPORTING_TRANSPORT,
                "Bill of lading",
                TradeTokenMatch(alias=filename, start=0, end=len(filename)),
            )
        freight_match = match_any_signal(
            normalized_text,
            group_aliases(language_codes, "freight_signals"),
        )
        has_freight = freight_match is not None
        has_route = match_any_signal(normalized_text, group_aliases(language_codes, "route_signals")) is not None
        has_vehicle = (
            match_any_signal(
                normalized_text,
                group_aliases(language_codes, "vehicle_signals"),
            )
            is not None
        )
        commercial_score, commercial_evidence = self._commercial_invoice_signal_summary(normalized_text, language_codes)
        invoice_heading_match = match_any_signal(
            normalized_text,
            group_aliases(language_codes, "invoice_heading"),
        )
        heading_lines = [line for line in normalized_text.splitlines() if line.strip()][:20]
        packing_match = match_any_signal(
            "\n".join(heading_lines),
            group_aliases(language_codes, "packing_list_signals"),
        )
        has_product = self._line_has_any_label(
            normalized_text,
            line_item_aliases(language_codes, "description"),
        ) or (self._has_line_item_table_signal(normalized_text, language_codes))
        has_commercial_invoice = commercial_score >= 5 or (commercial_score >= 4 and has_product)
        has_explicit_freight_invoice_title = bool(
            re.search(r"\b(?:transport|freight)\s+invoice\b|\bfrachtrechnung\b", lower_text)
        )
        commercial_heading_should_override_generic_freight = (
            has_commercial_invoice
            and not has_explicit_freight_invoice_title
            and bool(
                re.search(
                    r"\bcommercial\s+invoice\b|\bhandelsrechnung\b",
                    lower_text,
                    flags=re.IGNORECASE,
                )
            )
        )
        if (
            customs_marker is not None
            and customs_marker[0] == DocumentType.CREDIT_NOTE
            and has_commercial_invoice
            and self._credit_note_marker_is_embedded_invoice_adjustment(
                normalized_text,
                language_codes,
            )
        ):
            customs_marker = None
        marker_text = normalized_text.translate(_CUSTOMS_MARKER_TRANSLATION)
        atr_form_match = match_atr_form_identity(normalized_text)
        if atr_form_match is None:
            atr_form_match = match_atr_form_identity(marker_text)
        if (
            customs_marker is not None
            and customs_marker[0] == DocumentType.TRANSIT_DECLARATION
            and atr_form_match is not None
        ):
            customs_marker = (
                DocumentType.ATR_MOVEMENT_CERTIFICATE,
                DocumentRole.SUPPORTING_ORIGIN,
                "A.TR movement certificate",
                atr_form_match,
            )
        bill_match = match_trade_token(
            normalized_text,
            group_aliases(language_codes, "bill_of_lading_signals"),
        )
        has_bill_of_lading = bill_match is not None
        has_clear_bill_of_lading = self._has_clear_bill_of_lading_structure(normalized_text)
        cmr_aliases = group_aliases(language_codes, "cmr_signals")
        heading_text = "\n".join(normalized_text.splitlines()[:8])
        cmr_heading_match = match_trade_token(
            heading_text,
            cmr_aliases,
        )
        cmr_match = cmr_heading_match or match_trade_token(
            normalized_text,
            cmr_aliases,
        )
        has_cmr = cmr_match is not None
        has_cmr_heading = cmr_heading_match is not None
        awb_match = match_trade_token(
            normalized_text,
            group_aliases(language_codes, "awb_signals"),
        )
        has_air_waybill = awb_match is not None
        bom_match = match_trade_token(
            normalized_text,
            group_aliases(language_codes, "bom_signals"),
        )
        has_bom = bom_match is not None
        supplier_match = match_any_signal(
            normalized_text,
            group_aliases(language_codes, "supplier_declaration_signals"),
        )
        has_supplier_declaration = supplier_match is not None
        origin_match = self._proof_of_origin_match(
            normalized_text,
            language_codes,
        )
        has_origin_proof = origin_match is not None
        origin_match_is_atr_reference = bool(
            origin_match is not None and self._origin_match_is_atr_reference(origin_match.alias)
        )
        has_technical_sheet = any(
            signal in lower_text
            for signal in (
                "technical data sheet",
                "technical sheet",
                "material specification",
                "product specification",
            )
        )

        if customs_marker is not None:
            document_type, role, title, marker_match = customs_marker
            confidence = (commercial_invoice_confidence(commercial_score)
                          if document_type == DocumentType.COMMERCIAL_INVOICE
                          else fixed_document_confidence(document_type))
            matched_alias = marker_match.alias
            matched_span = (marker_match.start, marker_match.end)
        elif has_supplier_declaration:
            document_type = DocumentType.SUPPLIER_DECLARATION
            role = DocumentRole.SUPPORTING_ORIGIN
            confidence = fixed_document_confidence(document_type)
            title = "Supplier declaration"
            matched_alias = supplier_match.alias if supplier_match else None
            matched_span = (supplier_match.start, supplier_match.end) if supplier_match else None
        elif has_origin_proof and not origin_match_is_atr_reference:
            document_type = DocumentType.PROOF_OF_ORIGIN
            role = DocumentRole.SUPPORTING_ORIGIN
            confidence = fixed_document_confidence(document_type)
            title = "Proof of origin"
            matched_alias = origin_match.alias if origin_match else None
            matched_span = (origin_match.start, origin_match.end) if origin_match else None
        elif has_bill_of_lading and (not has_commercial_invoice or has_clear_bill_of_lading):
            document_type = DocumentType.BILL_OF_LADING
            role = DocumentRole.SUPPORTING_TRANSPORT
            confidence = fixed_document_confidence(document_type)
            title = "Bill of lading"
            matched_alias = bill_match.alias if bill_match else None
            matched_span = (bill_match.start, bill_match.end) if bill_match else None
        elif has_air_waybill:
            document_type = DocumentType.AIR_WAYBILL
            role = DocumentRole.SUPPORTING_TRANSPORT
            confidence = fixed_document_confidence(document_type)
            title = "Air waybill"
            matched_alias = awb_match.alias if awb_match else None
            matched_span = (awb_match.start, awb_match.end) if awb_match else None
        elif packing_match and (invoice_heading_match is None or packing_match.start < invoice_heading_match.start):
            document_type = DocumentType.PACKING_LIST
            role = DocumentRole.SUPPORTING_PACKING
            confidence = fixed_document_confidence(document_type)
            title = "Packing list"
            matched_alias = packing_match.alias
            matched_span = (packing_match.start, packing_match.end)
        elif has_cmr_heading:
            document_type = DocumentType.CMR
            role = DocumentRole.SUPPORTING_TRANSPORT
            confidence = fixed_document_confidence(document_type)
            title = "CMR"
            matched_alias = cmr_heading_match.alias if cmr_heading_match else None
            matched_span = (
                (cmr_heading_match.start, cmr_heading_match.end)
                if cmr_heading_match
                else None
            )
        elif (
            has_freight
            and not commercial_heading_should_override_generic_freight
            and (has_route or has_vehicle or has_explicit_freight_invoice_title)
        ):
            document_type = DocumentType.FREIGHT_INVOICE
            role = DocumentRole.SUPPORTING_TRANSPORT
            confidence = freight_invoice_confidence(has_product=has_product)
            title = "Freight invoice"
            matched_alias = freight_match.alias if freight_match else None
            matched_span = (freight_match.start, freight_match.end) if freight_match else None
        elif has_commercial_invoice:
            document_type = DocumentType.COMMERCIAL_INVOICE
            role = DocumentRole.PRIMARY_GOODS_INVOICE
            confidence = commercial_invoice_confidence(commercial_score)
            title = "Commercial invoice"
            matched_alias = "commercial invoice signals"
            matched_span = None
        elif packing_match:
            document_type = DocumentType.PACKING_LIST
            role = DocumentRole.SUPPORTING_PACKING
            confidence = PACKING_LIST_FALLBACK_CONFIDENCE
            title = "Packing list"
            matched_alias = packing_match.alias
            matched_span = (packing_match.start, packing_match.end)
        elif has_origin_proof:
            document_type = DocumentType.PROOF_OF_ORIGIN
            role = DocumentRole.SUPPORTING_ORIGIN
            confidence = fixed_document_confidence(document_type)
            title = "Proof of origin"
            matched_alias = origin_match.alias if origin_match else None
            matched_span = (origin_match.start, origin_match.end) if origin_match else None
        elif has_bom:
            document_type = DocumentType.BILL_OF_MATERIALS
            role = DocumentRole.SUPPORTING_GOODS_DETAIL
            confidence = fixed_document_confidence(document_type)
            title = "Bill of materials"
            matched_alias = bom_match.alias if bom_match else None
            matched_span = (bom_match.start, bom_match.end) if bom_match else None
        elif has_technical_sheet:
            document_type = DocumentType.TECHNICAL_SHEET
            role = DocumentRole.SUPPORTING_GOODS_DETAIL
            confidence = fixed_document_confidence(document_type)
            title = "Technical sheet"
            matched_alias = "technical sheet"
            matched_span = None
        elif "certificate" in lower_text:
            document_type = DocumentType.CERTIFICATE
            role = DocumentRole.UNKNOWN
            confidence = fixed_document_confidence(document_type)
            title = "Certificate"
            matched_alias = "certificate"
            matched_span = None
        else:
            document_type = DocumentType.UNKNOWN
            role = DocumentRole.UNKNOWN
            confidence = fixed_document_confidence(document_type)
            title = "Unknown document"
            matched_alias = None
            matched_span = None

        if document_type == DocumentType.COMMERCIAL_INVOICE and commercial_evidence:
            excerpt = commercial_evidence[0]
        else:
            excerpt = self._first_matching_line(
                normalized_text,
                (
                    *combined_aliases(
                        language_codes,
                        "invoice_heading",
                        "freight_signals",
                        "packing_list_signals",
                        "bill_of_lading_signals",
                        "cmr_signals",
                        "awb_signals",
                        "bom_signals",
                        "supplier_declaration_signals",
                        "proof_of_origin_signals",
                    ),
                    *self._customs_document_aliases(),
                    "certificate",
                    "technical",
                ),
            )
        provenance = [
            EvidenceProvenance(
                source_document=filename,
                source_type=source_type,
                field_path="document.type",
                excerpt=excerpt,
                confidence=confidence,
            )
        ]
        warnings = []
        if document_type == DocumentType.FREIGHT_INVOICE:
            warnings.append(
                "Document appears to be a freight invoice; freight charges must not be used as commercial goods value."
            )
        if document_type == DocumentType.SERVICE_INVOICE:
            warnings.append(
                "Document appears to be a service invoice; service charges must not be used as commercial goods value."
            )
        if document_type in {
            DocumentType.BILL_OF_LADING,
            DocumentType.SEA_WAYBILL,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.TIR_CARNET,
            DocumentType.TRANSIT_DECLARATION,
            DocumentType.TRANSIT_ITEM_LIST,
        }:
            warnings.append(
                "Document appears to evidence transport route; it should not be used as commercial goods value."
            )

        return DocumentRecord(
            filename=filename,
            document_type=document_type,
            role=role,
            confidence=confidence,
            title=title,
            warnings=warnings,
            provenance=provenance,
            legal_function=self._legal_function_for_document_type(document_type),
            usable_for=self._evidence_uses_for_document_type(document_type, role),
            detected_languages=[language.language for language in language_context.detected_languages],
            language_confidence=round(language_context.language_confidence, 12),
            applied_language_packs=list(language_codes),
            matched_alias=matched_alias,
            matched_alias_span=matched_span,
        )

    def _credit_note_marker_is_embedded_invoice_adjustment(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> bool:
        """Return whether credit-note wording is an adjustment inside an invoice."""

        lowered = normalized_text.casefold()
        invoice_heading_pos = lowered.find("commercial invoice")
        credit_note_pos = lowered.find("credit note")
        if invoice_heading_pos < 0 or credit_note_pos < 0:
            return False
        if credit_note_pos < invoice_heading_pos:
            return False
        if not self._has_line_item_table_signal(normalized_text, language_codes):
            return False
        return bool(
            re.search(
                r"\b(?:seller|buyer|commercial\s+invoice\s+no|invoice\s+no)\b",
                normalized_text,
                re.IGNORECASE,
            )
            and re.search(
                r"\b(?:total\s+cif|total\s+amount|unit\s+price|price\s*\()",
                normalized_text,
                re.IGNORECASE,
            )
        )

    def _has_clear_bill_of_lading_structure(self, normalized_text: str) -> bool:
        """Return whether text has a B/L title plus transport form fields."""

        heading_text = "\n".join(normalized_text.splitlines()[:8])
        if _BILL_OF_LADING_TITLE_RE.search(heading_text) is None:
            return False
        structural_tokens = {
            match.group(0).casefold()
            for match in _BILL_OF_LADING_STRUCTURAL_RE.finditer(normalized_text)
            if match.group(0).strip()
        }
        return len(structural_tokens) >= 2

    def _customs_document_marker(
        self,
        normalized_text: str,
    ) -> tuple[DocumentType, DocumentRole, str, TradeTokenMatch] | None:
        """Return the first customs-specific document marker match.

        Args:
            normalized_text: OCR text to scan.

        Returns:
            Document type, role, title, and match metadata when a specific
            customs document marker is found.

        Raises:
            None.
        """

        marker_text = normalized_text.translate(_CUSTOMS_MARKER_TRANSLATION)
        from customs_assistant.batch.document_intelligence.segment_authority import has_positive_bill_of_lading_structure

        bill_title = re.search(r"(?im)^\s*#*\s*(?:ocean\s+)?bill\s+of\s+lading\s*$", "\n".join(normalized_text.splitlines()[:60]))
        if bill_title and has_positive_bill_of_lading_structure(normalized_text):
            return (DocumentType.BILL_OF_LADING, DocumentRole.SUPPORTING_TRANSPORT, "Bill of lading",
                    TradeTokenMatch(alias=bill_title.group(0).strip(), start=bill_title.start(), end=bill_title.end()))
        einvoice_title = re.search(r"(?im)^\s*#*\s*e\s*[- ]\s*f[aа][tт]ur[aа]\s*$", normalized_text)
        invoice_form_labels = re.findall(r"\b(?:ETTN|VKN|Miktar|Fiyat)\b", normalized_text, re.IGNORECASE)
        if einvoice_title and len({label.casefold() for label in invoice_form_labels}) >= 2:
            # Match OCR-confusable letters only in the heading, preserving all
            # source text and keeping uncertain invoice fields reviewable.
            return (DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE, "Electronic invoice",
                    TradeTokenMatch(alias=einvoice_title.group(0).strip(), start=einvoice_title.start(), end=einvoice_title.end()))
        insurance_title = re.search(
            r"(?im)^\s*#*\s*certificate\s*(?:\(policy\)\s*)?of\s+(?:marine\s+)?(?:cargo\s+)?insurance\b",
            normalized_text,
        )
        if insurance_title:
            return (DocumentType.INSURANCE_CERTIFICATE, DocumentRole.SUPPORTING_VALUATION, "Insurance certificate",
                    TradeTokenMatch(alias=insurance_title.group(0).strip(), start=insurance_title.start(), end=insurance_title.end()))
        service_charges = list(re.finditer(
            r"\b(?:documentation\s+fee|(?:container\s+)?cleaning\s+fee|handling\s+fee|"
            r"такса\s+документация|такса\s+почистване|транспортни\s+услуги|transport\s+services)\b", normalized_text, re.IGNORECASE,
        ))
        if (
            (len({match.group(0).casefold() for match in service_charges}) >= 2
             or any(re.search(r"услуги|services", match.group(0), re.IGNORECASE) for match in service_charges))
            and re.search(r"\b(?:invoice|фактура|fatura)\b", normalized_text, re.IGNORECASE)
            and not re.search(r"(?im)^[ \t]*#*[ \t]*(?:(?:freight|transport)[ \t]+invoice|frachtrechnung)[ \t]*$", normalized_text)
            and not re.search(r"\b\d[\d.,]*\s*(?:kg|kgs|mt|tonnes?|pcs|pieces)\b", normalized_text, re.IGNORECASE)
        ):
            first_charge = service_charges[0]
            return (DocumentType.SERVICE_INVOICE, DocumentRole.SUPPORTING_VALUATION, "Service invoice",
                    TradeTokenMatch(alias=first_charge.group(0), start=first_charge.start(), end=first_charge.end()))
        atr_form_match = match_atr_form_identity(normalized_text)
        if atr_form_match is None:
            atr_form_match = match_atr_form_identity(marker_text)
        for document_type, role, title, aliases in _CUSTOMS_DOCUMENT_MARKERS:
            if document_type == DocumentType.NOTICE_OF_ARRIVAL:
                from customs_assistant.batch.document_intelligence.segment_authority import has_positive_bill_of_lading_structure

                if has_positive_bill_of_lading_structure(normalized_text):
                    continue
            if document_type == DocumentType.PAYMENT_ORDER and re.search(
                r"(?im)^\s*(?:(?:commercial|service|freight)\s+)?(?:invoice|фактура|e[- ]?fatura)\b", normalized_text
            ):
                # A remittance instruction on an invoice is not a payment order.
                aliases = tuple(alias for alias in aliases if alias not in {"bank transfer", "allianz bank"})
            if document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE:
                match = atr_form_match
            elif document_type == DocumentType.TRANSIT_DECLARATION and atr_form_match is not None:
                continue
            else:
                match = match_any_signal(normalized_text, aliases)
                if match is None:
                    match = match_any_signal(marker_text, aliases)
            if match is not None:
                return document_type, role, title, match
        return None

    def _proof_of_origin_match(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> TradeTokenMatch | None:
        """Return a proof-of-origin match without A.TR reference noise.

        Args:
            normalized_text: OCR text to scan.
            language_codes: Applied signal language packs.

        Returns:
            Generic origin-proof match, or None when the only signal is an A.TR
            attachment/reference that should not drive document identity.
        """

        match = match_any_signal(
            normalized_text,
            group_aliases(language_codes, "proof_of_origin_signals"),
        )
        if (
            match is not None
            and self._has_customs_helper_context(normalized_text)
            and not self._has_origin_certificate_structure(normalized_text)
        ):
            logger.info(
                "document_triage.origin_proof_suppressed_customs_helper_context",
                extra={"matched_alias": match.alias},
            )
            return None
        if match is None or not is_atr_signal_alias(match.alias):
            return match
        if match_atr_form_identity(normalized_text) is not None:
            return match
        line = self._line_for_span(normalized_text, match.start, match.end)
        if is_atr_reference_noise_line(line):
            return None
        return match

    def _has_customs_helper_context(self, text: str) -> bool:
        """Return whether OCR text looks like a customs helper/declaration page."""

        return _CUSTOMS_HELPER_CONTEXT_RE.search(text) is not None

    def _has_origin_certificate_structure(self, text: str) -> bool:
        """Return whether OCR text has actual origin-certificate structure."""

        return _ORIGIN_CERTIFICATE_STRUCTURE_RE.search(text) is not None

    @staticmethod
    def _origin_match_is_atr_reference(alias: str) -> bool:
        """Return whether an origin proof alias is specifically A.TR-like."""

        normalized = " ".join(alias.casefold().replace(".", " ").split())
        ascii_normalized = normalized.replace("\u015f", "s").replace("\u0131", "i")
        return bool(
            re.search(r"\ba\s*t\s*r\b", normalized)
            or "dolasim belgesi" in ascii_normalized
        )

    @staticmethod
    def _legal_function_for_document_type(document_type: DocumentType) -> str:
        """Return the legal function attached to a detected document type."""

        return document_legal_function(document_type)

    @staticmethod
    def _evidence_uses_for_document_type(
        document_type: DocumentType,
        role: DocumentRole,
    ) -> list[DocumentEvidenceUse]:
        """Return allowed evidence uses for a detected document type."""

        return document_evidence_uses(document_type, role)

    @staticmethod
    def _line_for_span(text: str, start: int, end: int) -> str:
        """Return the OCR line containing a matched span.

        Args:
            text: OCR text.
            start: Match start offset.
            end: Match end offset.

        Returns:
            Line containing the match, trimmed for reviewer evidence.
        """

        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        if line_end == -1:
            line_end = len(text)
        return text[line_start:line_end].strip()

    @staticmethod
    def _customs_document_aliases() -> list[str]:
        """Return all customs-specific aliases for evidence line lookup."""

        aliases: list[str] = []
        for _document_type, _role, _title, marker_aliases in _CUSTOMS_DOCUMENT_MARKERS:
            aliases.extend(marker_aliases)
        return aliases
