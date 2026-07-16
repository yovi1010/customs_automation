# ruff: noqa
"""Public coordinator for document reconciliation."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentInput,
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentReviewSchema,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    GoodsLineCandidate,
    InvoiceLineMergeDiagnostic,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
    InvoiceLineStrategyAttempt,
    PrimaryInvoiceScope,
    SchemaExtractionResult,
    SegmentEvidenceAuthority,
    TransportEvidence,
    ValuationEvidence,
    document_evidence_uses,
    document_legal_function,
)
from customs_assistant.batch.document_intelligence.legal_evidence_policy import (
    legal_evidence_hard_negative_reason,
)
from customs_assistant.batch.document_intelligence.prior_customs_outputs import (
    extract_prior_customs_output,
    is_prior_customs_output_type,
)
from customs_assistant.batch.document_intelligence.segment_authority import (
    segment_evidence_authority,
)
from customs_assistant.batch.document_intelligence.entity_graph import GraphEntity, PacketEntityGraph
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.reconciler.classification import (
    ReconcilerClassificationMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.conflicts import (
    ReconcilerConflictMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.extractors.declaration_facts.invoice import (
    InvoiceFactExtractorMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.extractors.declaration_facts.party import (
    PartyFactExtractorMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.extractors.declaration_facts.shipment import (
    ShipmentFactExtractorMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.extractors.goods import (
    GoodsExtractorMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.extractors.origin import (
    OriginExtractorMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.extractors.transport import (
    TransportExtractorMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.extractors.valuation import (
    ValuationExtractorMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.merging import (
    ReconcilerMergingMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.utils import (
    ReconcilerUtilityMixin,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.language_detection import detect_document_languages
from customs_assistant.batch.text_normalization import normalize_ocr_text
from customs_assistant.core.config import get_config
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)

if TYPE_CHECKING:
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact

logger = logging.getLogger(__name__)


def _currency_alias_pattern(alias: str) -> str:
    """Return a regex-safe currency alias pattern."""

    escaped = re.escape(alias)
    if alias[0].isalnum() and alias[-1].isalnum():
        return rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])"
    return escaped


class DocumentReconciler(
    ReconcilerClassificationMixin,
    GoodsExtractorMixin,
    TransportExtractorMixin,
    OriginExtractorMixin,
    ValuationExtractorMixin,
    InvoiceFactExtractorMixin,
    PartyFactExtractorMixin,
    ShipmentFactExtractorMixin,
    ReconcilerMergingMixin,
    ReconcilerConflictMixin,
    ReconcilerUtilityMixin,
):
    """Reconcile OCR text into a typed document evidence bundle."""

    _AMOUNT_PATTERN = r"\d{1,3}(?:[,\.\s]\d{3})+(?:[.,]\d{2})?|\d+(?:[.,]\d{2})?"
    _ISO_CURRENCY_CODES = (
        "AED",
        "AFN",
        "ALL",
        "AMD",
        "ANG",
        "AOA",
        "ARS",
        "AUD",
        "AWG",
        "AZN",
        "BAM",
        "BBD",
        "BDT",
        "BGN",
        "BHD",
        "BIF",
        "BMD",
        "BND",
        "BOB",
        "BOV",
        "BRL",
        "BSD",
        "BTN",
        "BWP",
        "BYN",
        "BZD",
        "CAD",
        "CDF",
        "CHE",
        "CHF",
        "CHW",
        "CLF",
        "CLP",
        "CNY",
        "COP",
        "COU",
        "CRC",
        "CUC",
        "CUP",
        "CVE",
        "CZK",
        "DJF",
        "DKK",
        "DOP",
        "DZD",
        "EGP",
        "ERN",
        "ETB",
        "EUR",
        "FJD",
        "FKP",
        "GBP",
        "GEL",
        "GHS",
        "GIP",
        "GMD",
        "GNF",
        "GTQ",
        "GYD",
        "HKD",
        "HNL",
        "HTG",
        "HUF",
        "IDR",
        "ILS",
        "INR",
        "IQD",
        "IRR",
        "ISK",
        "JMD",
        "JOD",
        "JPY",
        "KES",
        "KGS",
        "KHR",
        "KMF",
        "KPW",
        "KRW",
        "KWD",
        "KYD",
        "KZT",
        "LAK",
        "LBP",
        "LKR",
        "LRD",
        "LSL",
        "LYD",
        "MAD",
        "MDL",
        "MGA",
        "MKD",
        "MMK",
        "MNT",
        "MOP",
        "MRU",
        "MUR",
        "MVR",
        "MWK",
        "MXN",
        "MXV",
        "MYR",
        "MZN",
        "NAD",
        "NGN",
        "NIO",
        "NOK",
        "NPR",
        "NZD",
        "OMR",
        "PAB",
        "PEN",
        "PGK",
        "PHP",
        "PKR",
        "PLN",
        "PYG",
        "QAR",
        "RON",
        "RSD",
        "RUB",
        "RWF",
        "SAR",
        "SBD",
        "SCR",
        "SDG",
        "SEK",
        "SGD",
        "SHP",
        "SLE",
        "SLL",
        "SOS",
        "SRD",
        "SSP",
        "STN",
        "SVC",
        "SYP",
        "SZL",
        "THB",
        "TJS",
        "TMT",
        "TND",
        "TOP",
        "TRY",
        "TTD",
        "TWD",
        "TZS",
        "UAH",
        "UGX",
        "USD",
        "USN",
        "UYI",
        "UYU",
        "UYW",
        "UZS",
        "VED",
        "VES",
        "VND",
        "VUV",
        "WST",
        "XAF",
        "XCD",
        "XOF",
        "XPF",
        "YER",
        "ZAR",
        "ZMW",
        "ZWL",
        # Common non-current or market aliases still found on older invoices.
        "BYR",
        "MRO",
        "RMB",
        "RUR",
        "STD",
        "VEF",
    )
    _CURRENCY_ALIAS_CODES = {
        "€": "EUR",
        "£": "GBP",
        "¥": "JPY",
        "￥": "JPY",
        "CN¥": "CNY",
        "JP¥": "JPY",
        "₽": "RUB",
        "руб": "RUB",
        "ruble": "RUB",
        "rouble": "RUB",
        "₹": "INR",
        "Rs": "INR",
        "Rs.": "INR",
        "₴": "UAH",
        "hryvnia": "UAH",
        "R$": "BRL",
        "S/": "PEN",
        "Bs": "BOB",
        "Bs.": "BOB",
        "₦": "NGN",
        "₵": "GHS",
        "د.إ": "AED",
        "﷼": "SAR",
        "₩": "KRW",
        "฿": "THB",
        "₫": "VND",
        "₺": "TRY",
        "₾": "GEL",
        "₪": "ILS",
        "₱": "PHP",
        "₲": "PYG",
        "₡": "CRC",
        "₭": "LAK",
        "₮": "MNT",
        "₸": "KZT",
        "৳": "BDT",
        "රු": "LKR",
        "KSh": "KES",
        "USh": "UGX",
        "TSh": "TZS",
        "FCFA": "XAF",
        "CFA": "XOF",
        "EC$": "XCD",
        "TT$": "TTD",
        "J$": "JMD",
        "Bds$": "BBD",
        "A$": "AUD",
        "AU$": "AUD",
        "C$": "CAD",
        "CA$": "CAD",
        "NZ$": "NZD",
        "HK$": "HKD",
        "S$": "SGD",
        "US$": "USD",
        "$": "USD",
        "euro": "EUR",
        "euros": "EUR",
        "евро": "EUR",
        "usdollar": "USD",
        "usdollars": "USD",
        "us dollar": "USD",
        "us dollars": "USD",
        "u.s. dollar": "USD",
        "u.s. dollars": "USD",
        "yuan": "CNY",
        "renminbi": "CNY",
        "yen": "JPY",
        "indian rupee": "INR",
        "лв": "BGN",
        "лв.": "BGN",
        "лев": "BGN",
        "лева": "BGN",
    }
    _AMBIGUOUS_UNPAIRED_CURRENCY_CODES = {
        "ALL",
        "BAM",
        "MAD",
        "MOP",
        "SLE",
        "TOP",
        "TRY",
    }
    _CURRENCY_CODE_PATTERN = r"(?<![A-Za-z])(?:" + "|".join(map(re.escape, _ISO_CURRENCY_CODES)) + r")(?![A-Za-z])"
    _CURRENCY_ALIAS_PATTERN = (
        r"(?:"
        + "|".join(
            map(
                _currency_alias_pattern,
                sorted(_CURRENCY_ALIAS_CODES, key=len, reverse=True),
            )
        )
        + r")"
    )
    _CURRENCY_TOKEN_PATTERN = rf"(?:{_CURRENCY_CODE_PATTERN}|(?i:{_CURRENCY_ALIAS_PATTERN}))"
    _CURRENCY_RE = re.compile(rf"(?P<amount>{_AMOUNT_PATTERN})[\s.]*(?P<currency>{_CURRENCY_TOKEN_PATTERN})")
    _CURRENCY_PREFIX_RE = re.compile(rf"(?P<currency>{_CURRENCY_TOKEN_PATTERN})\s*(?P<amount>{_AMOUNT_PATTERN})")
    _CURRENCY_CODE_RE = re.compile(rf"(?P<currency>{_CURRENCY_TOKEN_PATTERN})")
    _PRODUCT_LABEL_RE = re.compile(
        r"\b(?:produkt|product|goods\s+description|description|item)\b",
        re.IGNORECASE,
    )
    _HS_CODE_RE = re.compile(
        r"\b(?:"
        r"H\.?\s*S\.?\s*(?:[-/]?\s*(?:no\.?|n°|number|code))?"
        r"|CN\s*(?:[-/]?\s*(?:no\.?|n°|number|code))?"
        r"|TARIC\s*(?:[-/]?\s*(?:no\.?|n°|number|code))?"
        r"|taric\s+code"
        r"|commodity\s+code"
        r"|customs\s+tariff\s+(?:no\.?|number|code)"
        r"|tariff\s+(?:no\.?|number|code)"
        r"|G\.?\s*T\.?\s*[Iİ]\.?\s*P\.?"
        r"|g[uü]mr[uü]k\s+tarife(?:\s+istatistik\s+pozisyonu)?"
        r")\s*[:#-]?\s*(\d{4}(?:[.\s]?\d{2}){0,3})\b",
        re.IGNORECASE,
    )
    _INVOICE_NUMBER_RE = re.compile(
        r"\b(?:(?:pro\s*forma|proforma)\s*(?:invoice)?|invoice|rechnung)\s*"
        r"(?:no\.?|number|nr\.?|#)?\s*[:#-]\s*"
        r"(?P<value>[A-Z0-9][A-Z0-9./-]{2,})",
        re.IGNORECASE,
    )
    _INCOTERM_PLACE_ALPHA_CLASS = "A-Za-z\u00c7\u011e\u0130\u00d6\u015e\u00dc\u00e7\u011f\u0131\u00f6\u015f\u00fc"
    _INCOTERM_RE = re.compile(
        r"\b(?P<term>EXW|FCA|FAS|FOB|CFR|CIF|CPT|CIP|DAP|DPU|DDP)\b"
        rf"(?:[\s,;:-]+(?P<place>[{_INCOTERM_PLACE_ALPHA_CLASS}]"
        rf"[{_INCOTERM_PLACE_ALPHA_CLASS}0-9 .,'/-]{{1,80}}))?",
        re.IGNORECASE,
    )
    _CONTAINER_RE = re.compile(
        r"\b(?:container|cont\.?)\b\s*(?:n|no\.?|number|#)?\s*[:#-]?\s*"
        r"(?P<value>[A-Z]{4}\d{7}|[A-Z0-9][A-Z0-9/-]{3,})\b",
        re.IGNORECASE,
    )
    _PACKAGE_RE = re.compile(
        r"\b(?P<count>\d+(?:[.,]\d+)?)\s*"
        r"(?P<type>cartons?|cases?|packages?|boxes?|pallets?|drums?|barrels?|"
        r"crates?|bundles?|rolls?|tins?|cans?|big\s*bags?|bigbags?|bags?|"
        r"pcs|pieces|colli|kolli)\b",
        re.IGNORECASE,
    )
    _WEIGHT_RE = re.compile(
        r"\b(?P<label>gross\s+weight|net\s+weight|gewicht)\s*[:#-]?\s*"
        rf"(?P<amount>{_AMOUNT_PATTERN})\s*(?P<unit>kg|kgs|kilograms?|t|tonnes?)\b",
        re.IGNORECASE,
    )
    _TRANSPORT_MODE_RE = re.compile(
        r"\b(?P<mode>air|sea|ocean|road|rail|truck|lkw|vessel)\b",
        re.IGNORECASE,
    )
    _BOM_LINE_RE = re.compile(
        r"\b(?:component|input|material|bom)\b\s*[:\-]?\s*(?P<text>.+)",
        re.IGNORECASE,
    )
    _PRODUCT_TAIL_RE = re.compile(
        r"\b(?:produkt|product|goods\s+description|description|item)\b\s*[:\-]?\s*(?P<description>.+)",
        re.IGNORECASE,
    )
    _INVOICE_HEADING_RE = re.compile(
        r"\b(?:commercial|original|tax|sales|export|customs)?\s*invoice\b|\brechnung\b",
        re.IGNORECASE,
    )
    _INVOICE_PARTY_RE = re.compile(
        r"\b(?:bill\s+to|ship\s+to|seller|buyer|vendor|customer|consignee|sold\s+to|invoice\s+to)\b",
        re.IGNORECASE,
    )
    _INVOICE_TOTAL_RE = re.compile(
        r"\b(?:invoice\s+total|grand\s+total|amount\s+due|subtotal|goods\s+value|invoice\s+value)\b",
        re.IGNORECASE,
    )
    _LINE_ITEM_HEADER_RE = re.compile(
        r"\b(?:description|goods|product|item|make)\b.*\b(?:amount|value|unit\s+price|vin|quantity|qty)\b",
        re.IGNORECASE,
    )
    _VIN_RE = re.compile(
        r"\b(?=[A-HJ-NPR-Z0-9]{17}\b)(?=[A-HJ-NPR-Z0-9]*\d)"
        r"[A-HJ-NPR-Z0-9]{17}\b",
        re.IGNORECASE,
    )
    _OCR_VIN_RE = re.compile(
        r"\b(?=[A-Z0-9]{17}\b)(?=[A-Z0-9]*\d)[A-Z0-9]{17}\b",
        re.IGNORECASE,
    )
    _VEHICLE_LINE_RE = re.compile(
        rf"^\s*\d+\s+"
        r"(?P<make>[A-Za-z][A-Za-z0-9-]*)\s+"
        r"(?P<model>[A-Za-z][A-Za-z0-9 ./-]*?)\s+"
        r"(?P<year>(?:19|20)\d{2})\s+"
        r"(?P<vin>[A-HJ-NPR-Z0-9]{11,17})\s+"
        rf"(?P<details>.+?)\s+(?P<amount>{_AMOUNT_PATTERN})\s*$",
        re.IGNORECASE,
    )
    _STOP_TERMS = (
        "fracht",
        "freight",
        "transport",
        "lkw",
        "truck",
        "aufl",
        "gewicht",
        "weight",
        "betrag",
        "amount",
        "netto",
        "brutto",
        "umsatzsteuer",
        "lade-nr",
        "ref.nr",
        "auftragsnr",
        "von:",
        "nach:",
        "транспорт",
        "превоз",
        "тегло",
        "сума",
        "от:",
        "до:",
    )
    _PROOF_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
        (
            "A.TR",
            re.compile(
                r"\bA\.?\s*T\.?\s*R\.?\b|dola[şs][iı]m\s+belgesi",
                re.IGNORECASE,
            ),
        ),
        (
            "EUR.1",
            re.compile(
                r"\bEUR(?:\.|-)\s*1\b|"
                r"\b(?:movement\s+certificate|certificate)\s+EUR\s*1\b",
                re.IGNORECASE,
            ),
        ),
        ("EUR-MED", re.compile(r"\bEUR[-\s]?MED\b", re.IGNORECASE)),
        ("REX", re.compile(r"\bREX\b|registered exporter", re.IGNORECASE)),
        ("Statement on origin", re.compile(r"statement on origin|origin declaration", re.IGNORECASE)),
        ("LTSD", re.compile(r"long[-\s]?term supplier declaration|\bLTSD\b", re.IGNORECASE)),
        ("Supplier Declaration", re.compile(r"supplier'?s?\s+declaration", re.IGNORECASE)),
    )
    _DIRECT_TRANSPORT_RE = re.compile(
        r"direct transport|transported directly|shipped directly|"
        r"no transhipment|no transshipment|single transport document|"
        r"through bill of lading|under customs control|non[-\s]?alteration|"
        r"non[-\s]?manipulation|not manipulated|not released for free circulation|"
        r"bonded warehouse|temporary storage|t1 transit|ncts transit",
        re.IGNORECASE,
    )
    _COUNTRY_VALUE_RE = re.compile(r"([^\W\d_][^\d_,;|]{1,80}|[A-Z]{2})", re.UNICODE)

    def __init__(self, *, parallel_enabled: bool | None = None) -> None:
        """Initialize the stateless reconciler coordinator.

        Args:
            parallel_enabled: Optional override for multi-document parallelism.

        Returns:
            None.

        Raises:
            None.
        """

        self.parallel_enabled = (
            parallel_enabled if parallel_enabled is not None else get_config().reconciler_parallel_enabled
        )

    def reconcile_text(
        self,
        text_content: str,
        *,
        filename: str = "",
        source_type: str = "ocr",
        attach_missing_source_warnings: bool = True,
        document_type_override: DocumentType | None = None,
    ) -> DocumentBundle:
        """Build a document bundle from OCR or user-verified text.

        Args:
            text_content: OCR or manually verified document text.
            filename: Source filename shown in provenance.
            source_type: Source label, such as ocr_verified or mistral_ocr.
            attach_missing_source_warnings: Whether to evaluate completeness for
                this single-document bundle.
            document_type_override: Reviewer-confirmed document type to apply
                before document-specific evidence extraction.

        Returns:
            Reconciled document bundle with evidence and review requests.
        """

        normalized_text = self.normalize_text(text_content)
        language_context = detect_document_languages(normalized_text)
        language_codes = language_context.applied_language_packs
        document_record = self._classify_document(
            normalized_text,
            filename=filename,
            source_type=source_type,
            language_context=language_context,
        )
        if document_type_override is not None:
            document_record.document_type = document_type_override
        if is_prior_customs_output_type(document_record.document_type):
            document_record.role = DocumentRole.IGNORE
        prior_customs_output = extract_prior_customs_output(
            normalized_text,
            filename=filename,
            document_type=document_record.document_type,
            source_type=source_type,
        )
        freight_facts = self._extract_freight_amounts(
            normalized_text,
            filename=filename,
            source_type=source_type,
            language_codes=language_codes,
            document_type=document_record.document_type,
        )
        if self._is_instruction_only_certificate_page(document_record, normalized_text):
            invoice_line_extraction = InvoiceLineExtractionResult(
                warnings=["invoice_line_extraction_skipped_instruction_page"]
            )
            goods_candidates = []
        else:
            invoice_line_extraction = self._extract_invoice_line_candidates(
                normalized_text,
                document_type=document_record.document_type,
                filename=filename,
                source_type=source_type,
                language_codes=language_codes,
                raw_text=text_content,
            )
            goods_candidates = invoice_line_extraction.candidates
        origin_evidence = self._extract_origin_evidence(
            normalized_text,
            filename=filename,
            source_type=source_type,
            document_type=document_record.document_type,
            language_codes=language_codes,
        )
        transport_evidence = self._extract_transport_evidence(
            normalized_text,
            filename=filename,
            source_type=source_type,
            freight_facts=freight_facts,
            language_codes=language_codes,
        )

        valuation_evidence = ValuationEvidence(freight_amounts=freight_facts)
        declaration_facts = self._extract_declaration_facts(
            normalized_text,
            filename=filename,
            source_type=source_type,
            document_record=document_record,
            goods_candidates=goods_candidates,
            valuation_evidence=valuation_evidence,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
            language_codes=language_codes,
        )
        excluded_tax = self._exclude_unusable_invoice_tax(declaration_facts)
        self._sync_evidence_from_declaration_facts(
            declaration_facts,
            valuation_evidence=valuation_evidence,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
        )
        if attach_missing_source_warnings:
            self._attach_missing_source_warnings(
                declaration_facts,
                document_records=[document_record],
                primary_record=document_record if document_record.role == DocumentRole.PRIMARY_GOODS_INVOICE else None,
            )
        missing_information: list[str] = []
        confirmations: list[ConfirmationRequest] = []

        if excluded_tax is not None:
            retained_tax, exclusion_reason = excluded_tax
            missing_information.append("invoice.tax_amount_review")
            confirmations.append(
                ConfirmationRequest(
                    confirmation_id="confirm_excluded_invoice_tax",
                    field_key="invoice.tax_amount",
                    proposed_value=retained_tax.value,
                    question="Confirm or correct the tax amount from the commercial invoice.",
                    reason=exclusion_reason,
                    evidence=[retained_tax.to_evidence_fact()],
                    required=True,
                )
            )

        if self._should_prompt_for_supporting_goods_confirmation(document_record) and goods_candidates:
            missing_information.append("commercial_invoice_value")
            valuation_evidence.missing_fields.append("commercial_invoice_value")
            goods_fact = EvidenceFact(
                key="goods.description",
                value=goods_candidates[0].description,
                label="Goods description",
                confidence=goods_candidates[0].confidence,
                provenance=goods_candidates[0].provenance,
                material=True,
                requires_confirmation=True,
                notes="Goods descriptor was found in a supporting transport/freight document.",
            )
            confirmations.append(
                ConfirmationRequest(
                    confirmation_id="confirm_goods_from_supporting_document",
                    field_key="goods.description",
                    proposed_value=goods_candidates[0].description,
                    question=(
                        "Confirm that the product description found in the "
                        "supporting transport document is classifiable goods."
                    ),
                    reason=(
                        "The uploaded document appears to be a freight/transport document, not the commercial invoice."
                    ),
                    evidence=[goods_fact],
                    required=False,
                )
            )

        bundle = DocumentBundle(
            bundle_id=self._bundle_id([filename or "document"]),
            documents=[document_record],
            goods_candidates=goods_candidates,
            merged_goods_candidates=goods_candidates,
            invoice_line_extraction=invoice_line_extraction,
            valuation_evidence=valuation_evidence,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
            prior_customs_outputs=[prior_customs_output] if prior_customs_output is not None else [],
            declaration_facts=declaration_facts,
            missing_information=missing_information,
            confirmation_requests=confirmations,
        )
        if is_prior_customs_output_type(document_record.document_type):
            self._suppress_prior_customs_output_bundle(bundle, document_record)
        bundle.supporting_evidence_store = self._build_supporting_evidence_store(
            [bundle],
            [document_record],
            document_record if document_record.role == DocumentRole.PRIMARY_GOODS_INVOICE else None,
            [],
        )
        return bundle

    @staticmethod
    def _should_prompt_for_supporting_goods_confirmation(
        document_record: DocumentRecord,
    ) -> bool:
        """Return whether a support document needs goods-use confirmation."""

        if document_record.role in {
            DocumentRole.PRIMARY_GOODS_INVOICE,
            DocumentRole.IGNORE,
        }:
            return False
        return document_record.document_type in {
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.FREIGHT_INVOICE,
            DocumentType.TRANSIT_DECLARATION,
            DocumentType.TRANSIT_ITEM_LIST,
        }

    def reconcile_layout_artifact(
        self,
        artifact: OcrLayoutArtifact,
        *,
        filename: str = "",
        source_type: str = "ocr_layout",
        attach_missing_source_warnings: bool = True,
        document_type_override: DocumentType | None = None,
    ) -> DocumentBundle:
        """Build a document bundle from canonical layout-aware OCR artifacts.

        Args:
            artifact: Canonical OCR layout artifact.
            filename: Source filename shown in provenance.
            source_type: Source label for layout-derived evidence.
            attach_missing_source_warnings: Whether to evaluate completeness.
            document_type_override: Reviewer-confirmed document type.

        Returns:
            Reconciled bundle with deterministic layout table extraction applied.
        """

        bundle = self.reconcile_text(
            artifact.normalized_text,
            filename=filename,
            source_type=source_type,
            attach_missing_source_warnings=attach_missing_source_warnings,
            document_type_override=document_type_override,
        )
        document_type = document_type_override or (
            bundle.documents[0].document_type if bundle.documents else DocumentType.UNKNOWN
        )
        if document_type != DocumentType.COMMERCIAL_INVOICE:
            return bundle

        schema = get_review_schema(DocumentType.COMMERCIAL_INVOICE)
        extraction_agent = DocumentObjectExtractionAgent(
            enabled=False,
            repair_enabled=False,
        )
        extraction = extraction_agent.extract_from_layout_artifact(
            artifact,
            filename=filename,
            schema=schema,
            source_type=source_type,
        )
        if not extraction.line_items and not extraction.fields and not extraction.totals:
            return bundle

        if extraction.line_items:
            self._merge_layout_line_items(
                bundle,
                extraction=extraction,
                schema=schema,
                filename=filename,
                source_type=source_type,
                normalized_text=artifact.normalized_text,
                extraction_agent=extraction_agent,
            )
        self._clear_layout_replaced_invoice_facts(bundle, extraction)
        enriched = DocumentObjectExtractionAgent(
            enabled=False,
            repair_enabled=False,
        ).apply_extraction(
            base_bundle=bundle,
            extraction=extraction,
            filename=filename,
            source_type=source_type,
            schema=schema,
            ocr_text=artifact.normalized_text,
        )
        self._sync_evidence_from_declaration_facts(
            enriched.declaration_facts,
            valuation_evidence=enriched.valuation_evidence,
            origin_evidence=enriched.origin_evidence,
            transport_evidence=enriched.transport_evidence,
        )
        return enriched

    def _merge_layout_line_items(
        self,
        bundle: DocumentBundle,
        *,
        extraction: SchemaExtractionResult,
        schema: DocumentReviewSchema,
        filename: str,
        source_type: str,
        normalized_text: str,
        extraction_agent: DocumentObjectExtractionAgent,
    ) -> None:
        """Safely merge layout-derived goods lines with text-derived lines.

        Args:
            bundle: Text-derived bundle to enrich in place.
            extraction: Layout schema extraction result.
            schema: Review schema used for extraction.
            filename: Source filename for generated provenance.
            source_type: Layout extraction source type.
            extraction_agent: Agent helper used for item-to-candidate conversion.

        Returns:
            None.

        Raises:
            None.
        """

        if not getattr(schema, "line_item_columns", None):
            return
        existing_candidates = [candidate.model_copy(deep=True) for candidate in bundle.goods_candidates]
        currency = extraction_agent._schema_currency(extraction, bundle)
        layout_candidates: list[GoodsLineCandidate] = []
        for item in extraction.line_items:
            candidate = extraction_agent._candidate_from_item(
                item,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                currency=currency,
                filename=filename,
                source_type=source_type,
            )
            if candidate is not None:
                layout_candidates.append(candidate)
        if not layout_candidates:
            return

        existing_count = len(existing_candidates)
        layout_count = len(layout_candidates)
        matched_existing_indexes: set[int] = set()
        if existing_count and layout_count < existing_count:
            merged_candidates = existing_candidates
            for layout_candidate in layout_candidates:
                match_index = self._match_layout_candidate_index(
                    layout_candidate,
                    merged_candidates,
                    excluded_indexes=set(),
                )
                if match_index is None:
                    match_index = self._match_layout_candidate_index(
                        layout_candidate,
                        merged_candidates,
                        excluded_indexes=set(),
                        allow_loose=True,
                    )
                    if match_index is None:
                        layout_candidate.requires_confirmation = True
                        merged_candidates.append(layout_candidate)
                        continue
                self._merge_candidate_source_history(
                    merged_candidates[match_index],
                    layout_candidate,
                    prefer_target_values=True,
                )
                matched_existing_indexes.add(match_index)
            unmatched_existing = [
                candidate
                for index, candidate in enumerate(merged_candidates[:existing_count])
                if index not in matched_existing_indexes
            ]
            material_unmatched = [
                candidate
                for candidate in unmatched_existing
                if self._layout_text_candidate_requires_preservation(candidate)
            ]
            if material_unmatched:
                self._add_layout_line_merge_conflict(
                    bundle,
                    text_count=existing_count,
                    layout_count=layout_count,
                    existing_candidates=existing_candidates,
                    layout_candidates=layout_candidates,
                    filename=filename,
                    source_type=source_type,
                )
            else:
                merged_candidates = [
                    candidate
                    for index, candidate in enumerate(merged_candidates)
                    if index >= existing_count or index in matched_existing_indexes
                ]
        else:
            merged_candidates = [candidate.model_copy(deep=True) for candidate in layout_candidates]
            for layout_index, layout_candidate in enumerate(merged_candidates):
                match_index = self._match_layout_candidate_index(
                    layout_candidate,
                    existing_candidates,
                    excluded_indexes=matched_existing_indexes,
                )
                if match_index is None:
                    match_index = self._match_layout_candidate_index(
                        layout_candidate,
                        existing_candidates,
                        excluded_indexes=matched_existing_indexes,
                        allow_loose=True,
                    )
                if match_index is None:
                    continue
                matched_existing_indexes.add(match_index)
                self._merge_candidate_source_history(
                    layout_candidate,
                    existing_candidates[match_index],
                    prefer_target_values=False,
                )
                merged_candidates[layout_index] = layout_candidate
            if existing_count and layout_count != existing_count:
                self._add_layout_line_merge_conflict(
                    bundle,
                    text_count=existing_count,
                    layout_count=layout_count,
                    existing_candidates=existing_candidates,
                    layout_candidates=layout_candidates,
                    filename=filename,
                    source_type=source_type,
                )

        bundle.goods_candidates = merged_candidates
        bundle.merged_goods_candidates = self._merge_goods_candidates(merged_candidates)
        self._refresh_layout_invoice_line_extraction(
            bundle,
            merged_candidates=merged_candidates,
            layout_count=layout_count,
            existing_count=existing_count,
            normalized_text=normalized_text,
            input_artifact_ids=extraction.input_artifact_ids,
        )
        bundle.declaration_facts.goods.lines = self._goods_declaration_lines_from_candidates(bundle.goods_candidates)

    def _refresh_layout_invoice_line_extraction(
        self,
        bundle: DocumentBundle,
        *,
        merged_candidates: Sequence[GoodsLineCandidate],
        layout_count: int,
        existing_count: int,
        normalized_text: str,
        input_artifact_ids: Sequence[str],
    ) -> None:
        """Refresh invoice-line diagnostics after layout rows replace candidates."""

        extraction = bundle.invoice_line_extraction
        candidate_copies = [candidate.model_copy(deep=True) for candidate in merged_candidates]
        warnings = list(extraction.warnings)
        if candidate_copies:
            warnings = [warning for warning in warnings if warning != "no_invoice_lines_extracted"]
        strategy_name = "layout_schema_line_items"
        strategy_attempts = [
            attempt for attempt in extraction.strategy_attempts if attempt.strategy_name != strategy_name
        ]
        strategy_attempts.append(
            InvoiceLineStrategyAttempt(
                strategy_name=strategy_name,
                status="accepted",
                candidate_count=layout_count,
                accepted_count=layout_count,
                rejected_count=0,
                reason="Accepted line-item rows from layout schema extraction.",
            )
        )
        merge_diagnostics = [diagnostic.model_copy(deep=True) for diagnostic in extraction.merge_diagnostics]
        merge_diagnostics.append(
            InvoiceLineMergeDiagnostic(
                action="replaced",
                strategy_name=strategy_name,
                description="Layout schema line items replaced invoice-line candidates.",
                candidate_key=(
                    f"text_count={existing_count};layout_count={layout_count};result_count={len(merged_candidates)}"
                ),
                reason=("Layout artifact line items superseded or enriched the text-derived invoice-line candidates."),
            )
        )
        candidate_source_text = "\n".join(
            provenance.excerpt
            for candidate in candidate_copies
            for provenance in candidate.provenance
            if provenance.excerpt
        )
        source_text = normalized_text or candidate_source_text
        source_filename = next(
            (
                provenance.source_document
                for candidate in candidate_copies
                for provenance in candidate.provenance
                if provenance.source_document
            ),
            "layout-artifact",
        )
        document_id = extraction.document_id or self._invoice_extraction_document_id(
            source_text,
            filename=source_filename,
        )
        prior_gaps = list(
            dict.fromkeys(
                [
                    *extraction.unresolved_gaps,
                    *extraction.coverage.unresolved_gap_codes,
                ]
            )
        )
        applied_input_artifact_ids = list(
            dict.fromkeys(
                [
                    *extraction.input_artifact_ids,
                    *input_artifact_ids,
                ]
            )
        )
        bundle.invoice_line_extraction = self._build_current_invoice_line_extraction_result(
            normalized_text=source_text,
            document_id=document_id,
            segment_id=extraction.segment_id,
            candidates=candidate_copies,
            tables=[table.model_copy(deep=True) for table in extraction.tables],
            warnings=warnings,
            strategy_attempts=strategy_attempts,
            merge_diagnostics=merge_diagnostics,
            state=(InvoiceLineExtractionState.COMPLETE if candidate_copies else InvoiceLineExtractionState.BLOCKED),
            coverage_invariants_passed=bool(candidate_copies),
            unresolved_gaps=prior_gaps,
            input_artifact_ids=applied_input_artifact_ids,
            prior_quantity_price_checks_passed=extraction.coverage.quantity_price_checks_passed,
            prior_line_total_check_passed=extraction.coverage.line_total_check_passed,
            prior_currency_check_passed=extraction.coverage.currency_check_passed,
        )

    @staticmethod
    def _layout_text_candidate_requires_preservation(candidate: GoodsLineCandidate) -> bool:
        """Return whether an unmatched text candidate is material enough to keep."""

        if candidate.value is not None or candidate.quantity is not None or candidate.unit:
            return True
        if candidate.origin_country:
            return True
        normalized = re.sub(r"[^a-z0-9]+", " ", candidate.description.casefold()).strip()
        return normalized not in {
            "invoice no",
            "invoice number",
            "invoice date",
            "commercial invoice",
            "currency",
        }

    def _match_layout_candidate_index(
        self,
        candidate: GoodsLineCandidate,
        candidates: Sequence[GoodsLineCandidate],
        *,
        excluded_indexes: set[int],
        allow_loose: bool = False,
    ) -> int | None:
        """Return the index of a matching goods line candidate, if any."""

        target_key = self._layout_line_match_key(candidate)
        loose_key = self._layout_line_loose_match_key(candidate)
        for index, existing in enumerate(candidates):
            if index in excluded_indexes:
                continue
            if self._layout_line_match_key(existing) == target_key:
                return index
            if allow_loose and self._layout_line_loose_match_key(existing) == loose_key:
                return index
        return None

    def _layout_line_match_key(self, candidate: GoodsLineCandidate) -> tuple[str, str, str]:
        """Return the strict matching key for a goods line."""

        return (
            self._normalized_layout_line_description(candidate.description),
            self._normalized_layout_line_number(candidate.quantity),
            self._normalized_layout_line_number(candidate.value),
        )

    def _layout_line_loose_match_key(self, candidate: GoodsLineCandidate) -> tuple[str, str]:
        """Return a looser key for source-history matching when values changed."""

        return (
            self._normalized_layout_line_description(candidate.description),
            self._normalized_layout_line_number(candidate.quantity),
        )

    @staticmethod
    def _normalized_layout_line_description(description: str) -> str:
        """Normalize a goods description for deterministic line matching."""

        normalized = re.sub(
            r"[^0-9A-Za-zА-Яа-я]+",
            " ",
            description.casefold(),
        )
        return re.sub(r"\s+", " ", normalized).strip()

    @staticmethod
    def _normalized_layout_line_number(value: float | None) -> str:
        """Normalize a numeric line field for deterministic matching."""

        if value is None:
            return ""
        try:
            return str(Decimal(str(value)).quantize(Decimal("0.000001")).normalize())
        except (InvalidOperation, ValueError):
            return str(value)

    @staticmethod
    def _merge_candidate_source_history(
        target: GoodsLineCandidate,
        source: GoodsLineCandidate,
        *,
        prefer_target_values: bool,
    ) -> None:
        """Merge provenance and missing-info history from one candidate to another."""

        seen_provenance = {
            (
                provenance.source_document,
                provenance.source_type,
                provenance.field_path,
                provenance.excerpt,
                provenance.page_number,
                provenance.table_id,
                provenance.line_number,
            )
            for provenance in target.provenance
        }
        new_provenance: list[EvidenceProvenance] = []
        for provenance in source.provenance:
            key = (
                provenance.source_document,
                provenance.source_type,
                provenance.field_path,
                provenance.excerpt,
                provenance.page_number,
                provenance.table_id,
                provenance.line_number,
            )
            if key not in seen_provenance:
                new_provenance.append(provenance.model_copy(deep=True))
                seen_provenance.add(key)
        if prefer_target_values:
            target.provenance = [*new_provenance, *target.provenance]
        else:
            target.provenance.extend(new_provenance)
        missing_seen = set(target.missing_information)
        for missing in source.missing_information:
            if missing not in missing_seen:
                target.missing_information.append(missing)
                missing_seen.add(missing)
        target.confidence = max(target.confidence, source.confidence)
        target.requires_confirmation = target.requires_confirmation or source.requires_confirmation
        if not prefer_target_values:
            return
        if target.value is None:
            target.value = source.value
        if target.quantity is None:
            target.quantity = source.quantity
        if not target.unit:
            target.unit = source.unit
        if not target.currency:
            target.currency = source.currency
        if not target.origin_country:
            target.origin_country = source.origin_country

    def _add_layout_line_merge_conflict(
        self,
        bundle: DocumentBundle,
        *,
        text_count: int,
        layout_count: int,
        existing_candidates: Sequence[GoodsLineCandidate],
        layout_candidates: Sequence[GoodsLineCandidate],
        filename: str,
        source_type: str,
    ) -> None:
        """Attach a review-required signal for layout/text line-count mismatch."""

        explanation = (
            "Layout goods line count does not match text extraction count; "
            "goods lines require human review before declaration."
        )
        values = [f"text_count={text_count}", f"layout_count={layout_count}"]
        if any(
            conflict.field_key == "goods.line_items"
            and conflict.values == values
            and conflict.explanation == explanation
            for conflict in [*bundle.conflicts, *bundle.declaration_facts.conflicts]
        ):
            return
        provenance = self._layout_line_merge_provenance(
            existing_candidates,
            layout_candidates,
            filename=filename,
            source_type=source_type,
        )
        conflict = EvidenceConflict(
            field_key="goods.line_items",
            values=values,
            severity="review_required",
            explanation=explanation,
            provenance=provenance,
        )
        bundle.conflicts.append(conflict)
        bundle.declaration_facts.conflicts.append(conflict.model_copy(deep=True))

    @staticmethod
    def _layout_line_merge_provenance(
        existing_candidates: Sequence[GoodsLineCandidate],
        layout_candidates: Sequence[GoodsLineCandidate],
        *,
        filename: str,
        source_type: str,
    ) -> list[EvidenceProvenance]:
        """Return bounded provenance for a line-count merge conflict."""

        provenance: list[EvidenceProvenance] = []
        for candidate in [*existing_candidates[:2], *layout_candidates[:2]]:
            provenance.extend(candidate.provenance[:1])
        if provenance:
            return [item.model_copy(deep=True) for item in provenance[:4]]
        return [
            EvidenceProvenance(
                source_document=filename,
                source_type=source_type,
                field_path="goods.line_items",
                excerpt="layout/text goods line count mismatch",
                confidence=0.7,
            )
        ]

    def _clear_layout_replaced_invoice_facts(
        self,
        bundle: DocumentBundle,
        extraction: object,
    ) -> None:
        """Clear text-derived facts that layout extraction is replacing."""

        keys = {value.key for value in [*getattr(extraction, "fields", []), *getattr(extraction, "totals", [])]}
        facts = bundle.declaration_facts
        if "invoice.invoice_number" in keys:
            self._retain_layout_superseded_fact(bundle, facts.invoice.invoice_number)
            facts.invoice.invoice_number = None
            facts.reference_numbers.invoice_number = None
        if "invoice.invoice_date" in keys:
            self._retain_layout_superseded_fact(bundle, facts.invoice.invoice_date)
            facts.invoice.invoice_date = None
        if "party.seller" in keys:
            self._retain_layout_superseded_fact(bundle, facts.parties.seller)
            facts.parties.seller = None
        if "party.buyer" in keys:
            self._retain_layout_superseded_fact(bundle, facts.parties.buyer)
            facts.parties.buyer = None
        if "currency.transaction_currency" in keys:
            self._retain_layout_superseded_fact(bundle, facts.currencies.transaction_currency)
            facts.currencies.transaction_currency = None
        if "incoterm.code" in keys:
            self._retain_layout_superseded_fact(bundle, facts.incoterms.incoterm)
            facts.incoterms.incoterm = None
            bundle.valuation_evidence.incoterm = None
        if "incoterm.named_place" in keys:
            self._retain_layout_superseded_fact(bundle, facts.incoterms.named_place)
            facts.incoterms.named_place = None
            bundle.valuation_evidence.named_place = None
        if "invoice.goods_value" in keys:
            self._retain_layout_superseded_fact(bundle, facts.invoice.goods_value)
            facts.invoice.goods_value = None
            bundle.valuation_evidence.goods_value = None
        if "invoice.total_amount" in keys:
            self._retain_layout_superseded_fact(bundle, facts.invoice.total_amount)
            facts.invoice.total_amount = None

    def _retain_layout_superseded_fact(
        self,
        bundle: DocumentBundle,
        fact: DeclarationFact | None,
    ) -> None:
        """Retain a scalar fact that layout extraction is superseding."""

        if fact is None:
            return
        retained = fact.model_copy(deep=True)
        retained.notes = self._append_fact_note(
            retained.notes,
            "Superseded by layout-derived OCR evidence.",
        )
        retained.requires_confirmation = False
        retained.material = fact.material
        retained_key = self._layout_superseded_fact_key(retained)
        if any(
            self._layout_superseded_fact_key(existing) == retained_key
            for existing in bundle.declaration_facts.alternatives
        ):
            return
        bundle.declaration_facts.alternatives.append(retained)

    @staticmethod
    def _layout_superseded_fact_key(
        fact: DeclarationFact,
    ) -> tuple[str, str, tuple[tuple[str, str, str], ...]]:
        """Return a stable dedupe key for retained superseded facts."""

        anchors = tuple(
            (
                anchor.source_document,
                anchor.source_type,
                anchor.excerpt,
            )
            for anchor in fact.anchors
        )
        return fact.key, str(fact.value), anchors

    def reconcile_layout_documents(
        self,
        documents: list[DocumentInput],
        *,
        packet_id: str | None = None,
        tenant_id: str = "unscoped",
    ) -> DocumentBundle:
        """Reconcile documents while requiring canonical layout provenance."""

        missing = [document.filename for document in documents if not document.layout_artifacts]
        if missing:
            raise ValueError("layout artifact required for layout-aware reconciliation: " + ", ".join(missing))
        return self.reconcile_documents(documents, packet_id=packet_id, tenant_id=tenant_id)

    @staticmethod
    def _attach_layout_lineage(
        records: list[DocumentRecord],
        documents: list[DocumentInput],
    ) -> None:
        """Carry artifact/page/table identities onto reconciled records."""

        by_filename = {document.filename: document for document in documents}
        for record in records:
            document = by_filename.get(record.filename)
            if document is None:
                continue
            record.source_artifact_ids = list(
                dict.fromkeys(artifact.artifact_id for artifact in document.layout_artifacts if artifact.artifact_id)
            )
            record.source_page_ids = list(
                dict.fromkeys(
                    page.page_id
                    for artifact in document.layout_artifacts
                    for page in artifact.pages
                    if not document.page_range or page.page_number in document.page_range
                )
            )
            record.source_table_ids = list(
                dict.fromkeys(
                    table.table_id
                    for artifact in document.layout_artifacts
                    for page in artifact.pages
                    if not document.page_range or page.page_number in document.page_range
                    for table in page.tables
                )
            )

    def reconcile_documents(
        self,
        documents: list[DocumentInput],
        *,
        packet_id: str | None = None,
        tenant_id: str = "unscoped",
    ) -> DocumentBundle:
        """Reconcile multiple uploaded OCR documents into one shipment bundle.

        Args:
            documents: OCR text records for one shipment.

        Returns:
            Shipment-level bundle with merged goods, evidence, and conflicts.

        Raises:
            None.
        """

        processable_documents = [document for document in documents if document.text.strip()]
        child_bundles = self._reconcile_child_documents(processable_documents)
        if not child_bundles:
            return DocumentBundle(bundle_id=self._bundle_id([]))

        document_records = [record for bundle in child_bundles for record in bundle.documents]
        self._attach_layout_lineage(document_records, documents)
        primary_record = self._select_primary_document(
            document_records,
            documents,
            child_bundles,
        )
        if primary_record is not None and primary_record.role != DocumentRole.PRIMARY_GOODS_INVOICE:
            primary_record.role = DocumentRole.PRIMARY_GOODS_INVOICE
            primary_record.usable_for = document_evidence_uses(
                primary_record.document_type,
                primary_record.role,
            )
        self._demote_auto_primary_documents_after_explicit_selection(
            document_records,
            primary_record,
            documents,
        )
        primary_invoice_scope = self._build_primary_invoice_scope(
            document_records,
            primary_record,
        )
        supporting_documents = [
            record.filename
            for record in document_records
            if primary_record is None or record.filename != primary_record.filename
        ]
        source_types_by_document = {record.filename: record.document_type for record in document_records}
        source_roles_by_document = {record.filename: record.role for record in document_records}
        all_goods = [
            candidate
            for bundle in child_bundles
            for candidate in bundle.goods_candidates
            if self._goods_candidate_has_authoritative_source(
                candidate,
                source_types_by_document,
                source_roles_by_document,
            )
        ]
        merged_goods = self._merge_goods_candidates(all_goods)
        valuation_evidence = self._merge_valuation_evidence(child_bundles)
        origin_evidence = self._merge_origin_evidence(child_bundles)
        transport_evidence = self._merge_transport_evidence(child_bundles)
        declaration_facts = self._merge_declaration_facts(
            child_bundles,
            primary_invoice_scope=primary_invoice_scope,
        )
        self._sync_evidence_from_declaration_facts(
            declaration_facts,
            valuation_evidence=valuation_evidence,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
        )
        self._attach_missing_source_warnings(
            declaration_facts,
            document_records=document_records,
            primary_record=primary_record,
        )
        missing_information = self._post_merge_missing_information(
            declaration_facts,
            merged_goods=merged_goods,
            primary_record=primary_record,
        )
        valuation_evidence.missing_fields = [
            field for field in valuation_evidence.missing_fields if field in missing_information
        ]
        conflicts = self._detect_document_conflicts(
            document_records,
            primary_record,
            all_goods,
            merged_goods,
        )
        for conflict in declaration_facts.conflicts:
            if conflict not in conflicts:
                conflicts.append(conflict)
        entity_links = self._build_document_links(
            document_records,
            primary_record,
            child_bundles,
        )
        bundle_id = packet_id or self._bundle_id([document.filename for document in documents])
        entity_graph = PacketEntityGraph(
            packet_id=bundle_id,
            tenant_id=tenant_id,
            entities=tuple(
                GraphEntity(
                    entity_id=record.document_id or record.segment_id,
                    entity_type="document",
                    source_document_id=record.document_id or record.segment_id,
                )
                for record in document_records
                if record.document_id or record.segment_id
            ),
            links=tuple(entity_links),
        )
        for conflict in self._detect_classification_code_conflicts(
            declaration_facts,
            document_records=document_records,
            entity_links=entity_graph.links,
        ):
            if conflict not in conflicts:
                conflicts.append(conflict)
            if conflict not in declaration_facts.conflicts:
                declaration_facts.conflicts.append(conflict.model_copy(deep=True))
        self._attach_declaration_conflicts(declaration_facts, declaration_facts.conflicts)
        invoice_line_extraction = self._merge_invoice_line_extraction_results(
            child_bundles,
            candidates=all_goods,
            primary_invoice_scope=primary_invoice_scope,
        )

        if primary_record is None and merged_goods and "commercial_invoice_value" not in missing_information:
            missing_information.append("commercial_invoice_value")
        if (
            "commercial_invoice_value" in missing_information
            and "commercial_invoice_value" not in valuation_evidence.missing_fields
        ):
            valuation_evidence.missing_fields.append("commercial_invoice_value")
        supporting_evidence_store = self._build_supporting_evidence_store(
            child_bundles,
            document_records,
            primary_record,
            entity_graph.links,
        )
        return DocumentBundle(
            bundle_id=bundle_id,
            documents=document_records,
            document_links=[],
            entity_graph=entity_graph,
            primary_goods_document=primary_record.filename if primary_record else None,
            primary_goods_document_id=(primary_record.document_id or primary_record.segment_id)
            if primary_record
            else None,
            primary_invoice_scope=primary_invoice_scope,
            supporting_documents=supporting_documents,
            goods_candidates=all_goods,
            merged_goods_candidates=merged_goods,
            invoice_line_extraction=invoice_line_extraction,
            valuation_evidence=valuation_evidence,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
            supporting_evidence_store=supporting_evidence_store,
            prior_customs_outputs=[
                comparison for child_bundle in child_bundles for comparison in child_bundle.prior_customs_outputs
            ],
            declaration_facts=declaration_facts,
            missing_information=missing_information,
            conflicts=conflicts,
            confirmation_requests=[
                confirmation for bundle in child_bundles for confirmation in bundle.confirmation_requests
            ],
            extraction_run_traces=[
                trace for child_bundle in child_bundles for trace in child_bundle.extraction_run_traces
            ],
            schema_extraction_results=self._merge_schema_extraction_results(
                child_bundles,
            ),
        )

    @staticmethod
    def _merge_schema_extraction_results(
        child_bundles: Sequence[DocumentBundle],
    ) -> list[SchemaExtractionResult]:
        """Return child value-plus-coverage artifacts once, in source order."""

        merged: list[SchemaExtractionResult] = []
        seen: set[tuple[str, str | None, str | None, str]] = set()
        for child_bundle in child_bundles:
            for result in child_bundle.schema_extraction_results:
                identity = (
                    result.run_id or result.content_sha256,
                    result.document_id,
                    result.segment_id,
                    result.extractor_profile_version,
                )
                if identity in seen:
                    continue
                seen.add(identity)
                merged.append(result.model_copy(deep=True))
        return merged

    def _merge_invoice_line_extraction_results(
        self,
        child_bundles: Sequence[DocumentBundle],
        *,
        candidates: Sequence[GoodsLineCandidate],
        primary_invoice_scope: PrimaryInvoiceScope | None,
    ) -> InvoiceLineExtractionResult:
        """Return diagnostics scoped to the reviewed primary-invoice segments."""

        included_documents = (
            {segment.filename for segment in primary_invoice_scope.included_segments}
            if primary_invoice_scope is not None
            else set()
        )
        routed_bundles = [
            bundle
            for bundle in child_bundles
            if any(document.filename in included_documents for document in bundle.documents)
        ]
        scoped_candidates = [
            candidate
            for candidate in candidates
            if any(provenance.source_document in included_documents for provenance in candidate.provenance)
        ]
        child_states = [bundle.invoice_line_extraction.state for bundle in routed_bundles]
        unresolved_gaps = [gap for bundle in routed_bundles for gap in bundle.invoice_line_extraction.unresolved_gaps]
        state = (
            InvoiceLineExtractionState.BLOCKED
            if not scoped_candidates or not routed_bundles
            else InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
            if any(
                item
                in {
                    InvoiceLineExtractionState.BLOCKED,
                    InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
                }
                for item in child_states
            )
            else InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
            if InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW in child_states
            else InvoiceLineExtractionState.COMPLETE
        )
        candidate_copies = [candidate.model_copy(deep=True) for candidate in scoped_candidates]
        for candidate in candidate_copies:
            for provenance in candidate.provenance:
                if provenance.source_document_id:
                    continue
                source_identity = provenance.source_document or "primary-invoice-scope"
                provenance.source_document_id = "doc-" + hashlib.sha256(source_identity.encode()).hexdigest()[:24]
        source_text = "\n".join(
            provenance.excerpt
            for candidate in candidate_copies
            for provenance in candidate.provenance
            if provenance.excerpt
        )
        child_document_ids = sorted(
            {
                bundle.invoice_line_extraction.document_id
                for bundle in routed_bundles
                if bundle.invoice_line_extraction.document_id
            }
        )
        document_id = (
            "packet-" + hashlib.sha256("\x1f".join(child_document_ids).encode()).hexdigest()[:24]
            if child_document_ids
            else self._invoice_extraction_document_id(
                source_text,
                filename="primary-invoice-scope",
            )
        )
        input_artifact_ids = list(
            dict.fromkeys(
                artifact_id
                for bundle in routed_bundles
                for artifact_id in [
                    *bundle.invoice_line_extraction.input_artifact_ids,
                    *(
                        artifact_id
                        for result in bundle.schema_extraction_results
                        for artifact_id in result.input_artifact_ids
                    ),
                ]
            )
        )
        return self._build_current_invoice_line_extraction_result(
            normalized_text=source_text,
            document_id=document_id,
            segment_id=None,
            candidates=candidate_copies,
            tables=[
                table.model_copy(deep=True)
                for bundle in routed_bundles
                for table in bundle.invoice_line_extraction.tables
            ],
            warnings=[warning for bundle in routed_bundles for warning in bundle.invoice_line_extraction.warnings],
            strategy_attempts=[
                attempt.model_copy(deep=True)
                for bundle in routed_bundles
                for attempt in bundle.invoice_line_extraction.strategy_attempts
            ],
            merge_diagnostics=[
                diagnostic.model_copy(deep=True)
                for bundle in routed_bundles
                for diagnostic in bundle.invoice_line_extraction.merge_diagnostics
            ],
            state=state,
            coverage_invariants_passed=(state == InvoiceLineExtractionState.COMPLETE),
            unresolved_gaps=unresolved_gaps,
            input_artifact_ids=input_artifact_ids,
        )

    def _demote_auto_primary_documents_after_explicit_selection(
        self,
        records: list[DocumentRecord],
        primary_record: DocumentRecord | None,
        inputs: list[DocumentInput],
    ) -> None:
        """Keep exactly one selected primary invoice in bundle records.

        Automatic triage treats commercial invoices as primary candidates. Once
        evidence-based selection chooses one record, other commercial invoices
        remain reviewable support evidence instead of competing primaries.
        """

        if primary_record is None:
            return

        demoted_count = 0
        for record in records:
            if record.filename == primary_record.filename:
                continue
            if (
                record.document_type == DocumentType.COMMERCIAL_INVOICE
                and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
            ):
                record.role = DocumentRole.SUPPORTING_GOODS_DETAIL
                record.usable_for = document_evidence_uses(
                    record.document_type,
                    record.role,
                )
                demoted_count += 1

        if demoted_count:
            logger.info(
                "document_reconciler.auto_primary_roles_demoted_by_primary_selection",
                extra={
                    "event": "auto_primary_roles_demoted_by_primary_selection",
                    "demoted_count": demoted_count,
                },
            )

    def _reconcile_child_documents(
        self,
        documents: list[DocumentInput],
    ) -> list[DocumentBundle]:
        """Reconcile independent documents sequentially or in parallel.

        Args:
            documents: Non-empty document inputs to reconcile.

        Returns:
            Child bundles in the same order as the input documents.

        Raises:
            None.
        """

        if not documents:
            return []
        config = get_config()
        should_parallelize = self.parallel_enabled and len(documents) >= config.reconciler_parallel_min_documents
        if not should_parallelize:
            return [self._reconcile_child_document(document) for document in documents]

        max_workers = min(config.reconciler_max_workers, len(documents))
        logger.info(
            "document_reconciler.parallel_processing_started",
            extra={
                "event": "document_reconciler_parallel_processing_started",
                "document_count": len(documents),
                "max_workers": max_workers,
            },
        )
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            return list(executor.map(self._reconcile_child_document, documents))

    def _reconcile_child_document(self, document: DocumentInput) -> DocumentBundle:
        """Reconcile one child document without mutating shared state.

        Args:
            document: Document input with OCR text and source metadata.

        Returns:
            Document-level evidence bundle.

        Raises:
            None.
        """

        bundle = self.reconcile_text(
            document.text,
            filename=document.filename,
            source_type=document.source_type,
            attach_missing_source_warnings=False,
            document_type_override=document.confirmed_document_type,
        )
        self._apply_document_input_metadata(bundle, document)
        return bundle

    def _apply_document_input_metadata(
        self,
        bundle: DocumentBundle,
        document: DocumentInput,
    ) -> None:
        """Apply reviewer and page-segment metadata to one child bundle.

        Args:
            bundle: Reconciled child bundle.
            document: Source document input with optional segment metadata.

        Returns:
            None.

        Raises:
            None.
        """

        if not bundle.documents:
            return
        record = bundle.documents[0]
        if document.confirmed_document_type is not None:
            record.document_type = document.confirmed_document_type
        if document.confirmed_role is not None:
            record.role = document.confirmed_role
        if is_prior_customs_output_type(record.document_type):
            record.role = DocumentRole.IGNORE
        legal_hard_negative_reason = legal_evidence_hard_negative_reason(document.text)
        hard_negative_reason = legal_hard_negative_reason
        if document.segment_id:
            computed_authority, computed_reason = segment_evidence_authority(
                document.text,
                document_type=record.document_type,
                role=record.role,
            )
            if document.segment_authority == SegmentEvidenceAuthority.HARD_NEGATIVE:
                computed_authority = SegmentEvidenceAuthority.HARD_NEGATIVE
                computed_reason = document.segment_hard_negative_reason or computed_reason
            record.segment_authority = computed_authority
            record.segment_hard_negative_reason = computed_reason
            if computed_authority == SegmentEvidenceAuthority.HARD_NEGATIVE:
                hard_negative_reason = computed_reason or "segment_hard_negative"
        else:
            record.segment_authority = SegmentEvidenceAuthority.NOT_SEGMENTED
        if hard_negative_reason is not None:
            if legal_hard_negative_reason is not None:
                record.document_type = DocumentType.RULES_OR_GUIDANCE
            record.role = DocumentRole.IGNORE
        record.legal_function = document_legal_function(record.document_type)
        record.usable_for = document_evidence_uses(record.document_type, record.role)
        self._sanitize_origin_evidence_for_document_type(
            bundle.origin_evidence,
            document_type=record.document_type,
        )
        record.source_file_id = document.source_file_id
        record.parent_filename = document.parent_filename
        record.segment_id = document.segment_id
        record.document_id = (
            document.segment_id
            or (
                f"upload:{document.source_file_id}:pages:{'-'.join(str(page) for page in document.page_range)}"
                if document.source_file_id is not None and document.page_range
                else ""
            )
            or (f"upload:{document.source_file_id}" if document.source_file_id is not None else "")
            or (f"upload:{document.file_id}" if document.file_id is not None else "")
        )
        if record.document_id:
            for fact in (*bundle.declaration_facts.all_facts(), *bundle.declaration_facts.alternatives):
                for anchor in fact.anchors:
                    anchor.source_document_id = record.document_id
            provenance_groups = [record.provenance]
            provenance_groups.extend(
                candidate.provenance
                for candidate in [
                    *bundle.goods_candidates,
                    *bundle.merged_goods_candidates,
                    *bundle.invoice_line_extraction.candidates,
                ]
            )
            provenance_groups.extend(fact.provenance for fact in self._bundle_evidence_facts(bundle))
            provenance_groups.extend(
                row.source_provenance
                for row in [
                    *bundle.declaration_facts.certificate_goods_rows,
                    *bundle.declaration_facts.technical_analysis_rows,
                ]
            )
            for provenance_group in provenance_groups:
                for provenance in provenance_group:
                    if provenance.source_document in {"", record.filename}:
                        provenance.source_document_id = record.document_id
        record.page_range = list(document.page_range)
        record.page_source_summary = document.page_source_summary
        record.quality_warnings = list(document.quality_warnings)
        record.quality_score = document.quality_score
        record.reviewer_confirmed = document.reviewer_confirmed
        record.triage_disagreement_scope = list(document.triage_disagreement_scope)
        record.triage_audits = list(document.triage_audits)
        for warning in document.quality_warnings:
            if warning not in record.warnings:
                record.warnings.append(warning)
        for provenance in record.provenance:
            if document.page_range:
                provenance.page_number = document.page_range[0]
        if document.page_range:
            self._apply_page_number_to_bundle_facts(
                bundle,
                document.page_range[0],
                segment_id=document.segment_id,
            )
        if record.document_id:
            self._rebuild_current_extraction_after_input_metadata(
                bundle,
                document=document,
                record=record,
            )
        self._apply_prior_output_source_metadata(bundle, document)
        if hard_negative_reason is not None:
            self._downgrade_legal_evidence_hard_negative_bundle(
                bundle,
                record,
                reason=hard_negative_reason,
            )
        elif record.segment_authority in {
            SegmentEvidenceAuthority.REVIEW_ONLY,
            SegmentEvidenceAuthority.UNKNOWN,
        }:
            self._suppress_non_authoritative_segment_bundle(
                bundle,
                record,
                reason=record.segment_authority.value,
            )
        elif is_prior_customs_output_type(record.document_type):
            self._suppress_prior_customs_output_bundle(bundle, record)
        elif self._has_unconfirmed_material_triage_disagreement(document):
            self._downgrade_unconfirmed_material_triage_bundle(bundle, record)

    def _rebuild_current_extraction_after_input_metadata(
        self,
        bundle: DocumentBundle,
        *,
        document: DocumentInput,
        record: DocumentRecord,
    ) -> None:
        """Atomically restamp current extraction rows from authoritative metadata."""

        artifact_ids = list(
            dict.fromkeys(
                [
                    *record.source_artifact_ids,
                    *(
                        artifact.artifact_id
                        for artifact in document.layout_artifacts
                        if artifact.artifact_id
                    ),
                    *bundle.invoice_line_extraction.input_artifact_ids,
                    *(
                        artifact_id
                        for result in bundle.schema_extraction_results
                        for artifact_id in result.input_artifact_ids
                    ),
                ]
            )
        )
        rebuilt_schema_results = self._rebuild_schema_extraction_results_after_input_metadata(
            bundle.schema_extraction_results,
            document=document,
            record=record,
            input_artifact_ids=artifact_ids,
        )
        extraction = bundle.invoice_line_extraction
        if extraction.schema_version != "invoice_line_extraction_result.v2":
            bundle.schema_extraction_results = rebuilt_schema_results
            return

        candidate_source = bundle.goods_candidates or extraction.candidates
        candidate_copies = [candidate.model_copy(deep=True) for candidate in candidate_source]
        for candidate in candidate_copies:
            self._apply_authoritative_extraction_provenance(
                candidate.provenance,
                document=document,
                record=record,
            )
        prior_gaps = list(
            dict.fromkeys(
                [
                    *extraction.unresolved_gaps,
                    *extraction.coverage.unresolved_gap_codes,
                ]
            )
        )
        status_override = (
            extraction.status
            if extraction.status
            in {
                ExtractionRunStatus.FAILED,
                ExtractionRunStatus.NOT_CHECKED,
            }
            else None
        )
        rebuilt_invoice_extraction = self._build_current_invoice_line_extraction_result(
            normalized_text=document.text,
            document_id=record.document_id,
            segment_id=document.segment_id or None,
            candidates=candidate_copies,
            tables=[table.model_copy(deep=True) for table in extraction.tables],
            warnings=list(extraction.warnings),
            strategy_attempts=[
                attempt.model_copy(deep=True)
                for attempt in extraction.strategy_attempts
            ],
            merge_diagnostics=[
                diagnostic.model_copy(deep=True)
                for diagnostic in extraction.merge_diagnostics
            ],
            state=extraction.state,
            coverage_invariants_passed=extraction.coverage_invariants_passed,
            unresolved_gaps=prior_gaps,
            input_artifact_ids=artifact_ids,
            force_recompute_identity=True,
            status_override=status_override,
            prior_quantity_price_checks_passed=(
                extraction.coverage.quantity_price_checks_passed
            ),
            prior_line_total_check_passed=(
                extraction.coverage.line_total_check_passed
            ),
            prior_currency_check_passed=extraction.coverage.currency_check_passed,
        )
        synchronized_candidates = [
            candidate.model_copy(deep=True)
            for candidate in rebuilt_invoice_extraction.candidates
        ]
        bundle.schema_extraction_results = rebuilt_schema_results
        bundle.invoice_line_extraction = rebuilt_invoice_extraction
        bundle.goods_candidates = [
            candidate.model_copy(deep=True)
            for candidate in synchronized_candidates
        ]
        bundle.merged_goods_candidates = [
            candidate.model_copy(deep=True)
            for candidate in synchronized_candidates
        ]

    def _rebuild_schema_extraction_results_after_input_metadata(
        self,
        results: Sequence[SchemaExtractionResult],
        *,
        document: DocumentInput,
        record: DocumentRecord,
        input_artifact_ids: Sequence[str],
    ) -> list[SchemaExtractionResult]:
        """Return current schema results restamped to authoritative coordinates."""

        extraction_agent = DocumentObjectExtractionAgent(
            enabled=False,
            repair_enabled=False,
        )
        rebuilt: list[SchemaExtractionResult] = []
        for result in results:
            if result.schema_version != "schema_extraction_result.v2":
                rebuilt.append(result.model_copy(deep=True))
                continue
            result_copy = result.model_copy(deep=True)
            provenance_groups = [
                result_copy.source_provenance,
                *(
                    value.source_provenance
                    for value in [
                        *result_copy.fields,
                        *result_copy.totals,
                        *result_copy.alternatives,
                    ]
                ),
                *(item.source_provenance for item in result_copy.line_items),
            ]
            for provenance_group in provenance_groups:
                self._apply_authoritative_extraction_provenance(
                    provenance_group,
                    document=document,
                    record=record,
                )
            for item in result_copy.line_items:
                item.candidate_id = ""
                item.observation_ids = []
                for provenance in item.source_provenance:
                    provenance.observation_ids = []
            rebuilt.append(
                extraction_agent._finalize_schema_extraction_contract(
                    result_copy,
                    schema=get_review_schema(result_copy.document_type),
                    filename=record.filename,
                    ocr_text=document.text,
                    document_id=record.document_id,
                    segment_id=document.segment_id or None,
                    input_artifact_ids=list(input_artifact_ids),
                    source_table_count=result_copy.coverage.source_table_count,
                    source_row_signal_count=(
                        result_copy.coverage.source_row_signal_count
                    ),
                )
            )
        return rebuilt

    def _apply_authoritative_extraction_provenance(
        self,
        provenance_items: Sequence[EvidenceProvenance],
        *,
        document: DocumentInput,
        record: DocumentRecord,
    ) -> None:
        """Apply one document input's immutable document, segment, and page IDs."""

        page_number = document.page_range[0] if document.page_range else None
        for provenance in provenance_items:
            provenance.source_document_id = record.document_id
            provenance.source_segment_id = document.segment_id
            if page_number is not None:
                provenance.page_number = page_number
            if not provenance.source_region:
                provenance.source_region = self._source_region(
                    page_number=provenance.page_number,
                    table_id=provenance.table_id,
                    row_number=provenance.row_number,
                    line_number=provenance.line_number,
                )

    @staticmethod
    def _has_unconfirmed_material_triage_disagreement(document: DocumentInput) -> bool:
        """Return whether unconfirmed triage disagreement blocks decisive use."""

        if document.reviewer_confirmed:
            return False
        material_scopes = {"family", "role", "legal_use"}
        if any(scope in material_scopes for scope in document.triage_disagreement_scope):
            return True
        return any(
            any(scope in material_scopes for scope in audit.disagreement_scope) for audit in document.triage_audits
        )

    def _downgrade_unconfirmed_material_triage_bundle(
        self,
        bundle: DocumentBundle,
        record: DocumentRecord,
    ) -> None:
        """Keep facts from materially disputed documents review-only."""

        record.usable_for = [DocumentEvidenceUse.REVIEW_ONLY]
        warning = "Unconfirmed material triage disagreement; extracted facts are review-only."
        if warning not in record.warnings:
            record.warnings.append(warning)
        self._move_origin_evidence_to_review(
            bundle,
            record,
            notes=("Document triage disagrees on legal use; retained for reviewer confirmation before origin use."),
        )
        if record.document_type != DocumentType.COMMERCIAL_INVOICE:
            bundle.goods_candidates = []
            bundle.merged_goods_candidates = []
            bundle.declaration_facts.goods.lines = []
        if record.document_type in {
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.RULES_OR_GUIDANCE,
            DocumentType.INSTRUCTION_PAGE,
            DocumentType.CUSTOMS_DECLARATION,
            DocumentType.TEMPORARY_STORAGE_DECLARATION,
            DocumentType.TRANSIT_DECLARATION,
            DocumentType.TRANSIT_ITEM_LIST,
        }:
            countries = bundle.declaration_facts.countries
            if self._declaration_fact_from_record(countries.origin_country, record):
                countries.origin_country = None

    def _downgrade_legal_evidence_hard_negative_bundle(
        self,
        bundle: DocumentBundle,
        record: DocumentRecord,
        *,
        reason: str,
    ) -> None:
        """Bar a hard-negative segment or document from positive evidence use."""

        warning = f"Segment hard negative ({reason}); extracted facts are review-only and not routed."
        if warning not in record.warnings:
            record.warnings.append(warning)
        self._move_origin_evidence_to_review(
            bundle,
            record,
            notes=(
                "The source disclaims evidentiary use or is guidance, a sample, "
                "a specimen, or a template; retained for review only."
            ),
        )
        self._suppress_non_authoritative_segment_bundle(bundle, record, reason=reason)

    @staticmethod
    def _apply_prior_output_source_metadata(
        bundle: DocumentBundle,
        document: DocumentInput,
    ) -> None:
        """Replace provisional prior-output anchors with segment page metadata."""

        for comparison in bundle.prior_customs_outputs:
            for value in comparison.fields:
                for provenance in value.provenance:
                    local_page = provenance.page_number or 1
                    if document.page_range:
                        page_index = min(max(local_page - 1, 0), len(document.page_range) - 1)
                        provenance.page_number = document.page_range[page_index]
                    provenance.source_segment_id = document.segment_id

    @staticmethod
    def _clear_declaration_domain_evidence(
        bundle: DocumentBundle,
        *,
        preserve_review_parties: bool = False,
    ) -> None:
        """Clear current-declaration candidates, optionally retaining party review."""

        parties = bundle.declaration_facts.parties.model_copy(deep=True)
        bundle.goods_candidates = []
        bundle.merged_goods_candidates = []
        bundle.invoice_line_extraction = InvoiceLineExtractionResult()
        bundle.declaration_facts = (
            DeclarationFactBundle(
                parties=parties,
            )
            if preserve_review_parties
            else DeclarationFactBundle()
        )
        bundle.valuation_evidence = ValuationEvidence()
        bundle.origin_evidence = DocumentOriginEvidence()
        bundle.transport_evidence = TransportEvidence()
        bundle.confirmation_requests = []

    @classmethod
    def _suppress_prior_customs_output_bundle(
        cls,
        bundle: DocumentBundle,
        record: DocumentRecord,
    ) -> None:
        """Keep prepared-result values advisory and bar current-fact routing."""

        record.role = DocumentRole.IGNORE
        record.usable_for = [DocumentEvidenceUse.REVIEW_ONLY]
        warning = "Prepared customs output is comparison-only; declaration-domain facts were suppressed."
        if warning not in record.warnings:
            record.warnings.append(warning)
        cls._clear_declaration_domain_evidence(bundle, preserve_review_parties=True)

    @staticmethod
    def _suppress_non_authoritative_segment_bundle(
        bundle: DocumentBundle,
        record: DocumentRecord,
        *,
        reason: str,
    ) -> None:
        """Keep the record visible while preventing all extracted fact routing."""

        record.usable_for = [DocumentEvidenceUse.REVIEW_ONLY]
        warning = f"Segment authority is {reason}; declaration-domain facts were suppressed."
        if warning not in record.warnings:
            record.warnings.append(warning)
        DocumentReconciler._clear_declaration_domain_evidence(bundle)

    @staticmethod
    def _move_origin_evidence_to_review(
        bundle: DocumentBundle,
        record: DocumentRecord,
        *,
        notes: str,
    ) -> None:
        """Downgrade origin facts from a disputed source to review-only facts."""

        for attr_name in ("claimed_origin", "proof_type", "supplier_declaration"):
            fact = getattr(bundle.origin_evidence, attr_name)
            if fact is None:
                continue
            if not any(provenance.source_document == record.filename for provenance in fact.provenance):
                continue
            bundle.origin_evidence.origin_needs_review.append(
                fact.model_copy(
                    update={
                        "key": "origin.origin_needs_review",
                        "label": "Origin evidence needs review",
                        "material": False,
                        "requires_confirmation": True,
                        "notes": notes,
                    }
                )
            )
            setattr(bundle.origin_evidence, attr_name, None)

    @staticmethod
    def _declaration_fact_from_record(
        fact: DeclarationFact | None,
        record: DocumentRecord,
    ) -> bool:
        """Return whether a declaration fact is sourced from one record."""

        if fact is None:
            return False
        return any(anchor.source_document == record.filename for anchor in fact.anchors)

    def _apply_page_number_to_bundle_facts(
        self,
        bundle: DocumentBundle,
        page_number: int,
        *,
        segment_id: str = "",
    ) -> None:
        """Attach segment, page, and region metadata to extracted facts."""

        for fact in self._bundle_evidence_facts(bundle):
            for provenance in fact.provenance:
                if provenance.page_number is None:
                    provenance.page_number = page_number
                self._apply_segment_provenance(provenance, segment_id=segment_id)
        for candidate in bundle.goods_candidates:
            for provenance in candidate.provenance:
                if provenance.page_number is None:
                    provenance.page_number = page_number
                self._apply_segment_provenance(provenance, segment_id=segment_id)
        for fact in [*bundle.declaration_facts.all_facts(), *bundle.declaration_facts.alternatives]:
            for anchor in fact.anchors:
                if anchor.page_number is None:
                    anchor.page_number = page_number
                anchor.source_segment_id = segment_id
                if not anchor.source_region:
                    anchor.source_region = self._source_region(
                        page_number=anchor.page_number,
                        table_id=anchor.table_id,
                        row_number=anchor.row_number,
                        line_number=anchor.line_number,
                    )
        for row in [
            *bundle.declaration_facts.certificate_goods_rows,
            *bundle.declaration_facts.technical_analysis_rows,
        ]:
            for provenance in row.source_provenance:
                if provenance.page_number is None:
                    provenance.page_number = page_number
                self._apply_segment_provenance(provenance, segment_id=segment_id)

    @classmethod
    def _apply_segment_provenance(
        cls,
        provenance: EvidenceProvenance,
        *,
        segment_id: str,
    ) -> None:
        """Populate stable segment and page-local region lineage."""

        provenance.source_segment_id = segment_id
        if not provenance.source_region:
            provenance.source_region = cls._source_region(
                page_number=provenance.page_number,
                table_id=provenance.table_id,
                row_number=provenance.row_number,
                line_number=provenance.line_number,
            )

    @staticmethod
    def _source_region(
        *,
        page_number: int | None,
        table_id: str | None,
        row_number: int | None,
        line_number: int | None,
    ) -> str:
        """Return a deterministic page-local region label."""

        if table_id:
            suffix = f":row:{row_number}" if row_number is not None else ""
            return f"table:{table_id}{suffix}"
        if row_number is not None:
            return f"row:{row_number}"
        if line_number is not None:
            return f"line:{line_number}"
        return f"page:{page_number}" if page_number is not None else "page:unknown"

    def _bundle_evidence_facts(
        self,
        bundle: DocumentBundle,
    ) -> list[EvidenceFact]:
        """Return evidence facts carried by legacy evidence containers."""

        facts: list[EvidenceFact] = []
        for fact in (
            bundle.valuation_evidence.goods_value,
            bundle.valuation_evidence.incoterm,
            bundle.valuation_evidence.named_place,
            bundle.origin_evidence.claimed_origin,
            bundle.origin_evidence.dispatch_country,
            bundle.origin_evidence.proof_type,
            bundle.origin_evidence.supplier_declaration,
            bundle.transport_evidence.route_from,
            bundle.transport_evidence.route_to,
        ):
            if fact is not None:
                facts.append(fact)
        facts.extend(bundle.valuation_evidence.freight_amounts)
        facts.extend(bundle.valuation_evidence.insurance_amounts)
        facts.extend(bundle.origin_evidence.origin_needs_review)
        facts.extend(bundle.origin_evidence.invalid_country_codes)
        facts.extend(bundle.origin_evidence.bom_facts)
        facts.extend(bundle.transport_evidence.freight_amounts)
        facts.extend(bundle.transport_evidence.direct_transport_hints)
        return facts

    def normalize_text(self, text_content: str) -> str:
        """Normalize OCR HTML/markdown into line-oriented plain text.

        Args:
            text_content: OCR text, potentially including HTML table tags.

        Returns:
            Plain text with row/line boundaries preserved.
        """

        return normalize_ocr_text(text_content).normalized_text
