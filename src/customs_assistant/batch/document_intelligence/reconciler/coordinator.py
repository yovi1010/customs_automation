# ruff: noqa
"""Public coordinator for document reconciliation."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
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
    FieldValueOrigin,
    GoodsLineCandidate,
    InvoiceCoverageAmountSource,
    InvoiceCoverageReplayInputs,
    InvoiceLineCandidateBatch,
    InvoiceLineCandidateFusionResult,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
    InvoiceLineStrategyAttempt,
    InsuranceCoverageStatus,
    PrimaryInvoiceScope,
    ReviewTotalsMode,
    SchemaExtractionResult,
    SegmentEvidenceAuthority,
    TransportEvidence,
    ValuationEvidence,
    document_evidence_uses,
    document_legal_function,
    stamp_goods_candidate_source_identity,
)
from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
    FUSION_POLICY_VERSION,
    canonicalize_invoice_coverage_replay_candidates,
    filter_recomputable_invoice_coverage_gaps,
    fuse_invoice_line_candidates,
    invoice_line_candidate_replay_key,
)
from customs_assistant.batch.document_intelligence.legal_evidence_policy import (
    legal_evidence_hard_negative_reason,
)
from customs_assistant.batch.document_intelligence.prior_customs_outputs import (
    extract_prior_customs_output,
    is_prior_customs_output_type,
)
from customs_assistant.batch.document_intelligence.primary_pinning import (
    pin_user_primary_records,
    upload_filename,
    user_primary_filename,
)
from customs_assistant.batch.document_intelligence.segment_authority import (
    segment_evidence_authority,
)
from customs_assistant.batch.document_intelligence.entity_graph import PacketEntityGraph
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.reconciler.classification import (
    ReconcilerClassificationMixin,
)
from customs_assistant.batch.document_intelligence.reconciler.confirmations import (
    resolve_effective_confirmation_requests,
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
from customs_assistant.batch.document_intelligence.measurement_promotion import (
    promote_measurement_families,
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
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    build_extraction_observation_id,
)
from customs_assistant.observability.document_ai import (
    emit_effective_confirmations_resolved,
)

if TYPE_CHECKING:
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact

logger = logging.getLogger(__name__)


def _other_label_for_reviewer_document(
    document: DocumentInput,
    record: DocumentRecord,
) -> str:
    """Return a short Other label from triage or the filename stem."""

    for audit in getattr(document, "triage_audits", ()) or ():
        final = getattr(audit, "final", None)
        guessed = str(getattr(getattr(final, "document_type", None), "value", "") or "").strip()
        if guessed and guessed not in {"unknown", "other"}:
            return guessed.replace("_", " ")[:120]
    raw_name = str(
        document.parent_filename or document.filename or record.filename or ""
    ).strip()
    stem = upload_filename(raw_name).rsplit(".", 1)[0].replace("_", " ").strip()
    return stem[:120]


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
        "\u20ac": "EUR",
        "\u00a3": "GBP",
        "\u00a5": "JPY",
        "\uffe5": "JPY",
        "CN\u00a5": "CNY",
        "JP\u00a5": "JPY",
        "\u20bd": "RUB",
        "\u0440\u0443\u0431": "RUB",
        "ruble": "RUB",
        "rouble": "RUB",
        "\u20b9": "INR",
        "Rs": "INR",
        "Rs.": "INR",
        "\u20b4": "UAH",
        "hryvnia": "UAH",
        "R$": "BRL",
        "S/": "PEN",
        "Bs": "BOB",
        "Bs.": "BOB",
        "\u20a6": "NGN",
        "\u20b5": "GHS",
        "\u062f.\u0625": "AED",
        "\ufdfc": "SAR",
        "\u20a9": "KRW",
        "\u0e3f": "THB",
        "\u20ab": "VND",
        "\u20ba": "TRY",
        "\u20be": "GEL",
        "\u20aa": "ILS",
        "\u20b1": "PHP",
        "\u20b2": "PYG",
        "\u20a1": "CRC",
        "\u20ad": "LAK",
        "\u20ae": "MNT",
        "\u20b8": "KZT",
        "\u09f3": "BDT",
        "\u0dbb\u0dd4": "LKR",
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
        "\u0435\u0432\u0440\u043e": "EUR",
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
        "\u043b\u0432": "BGN",
        "\u043b\u0432.": "BGN",
        "\u043b\u0435\u0432": "BGN",
        "\u043b\u0435\u0432\u0430": "BGN",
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
        r"H\.?\s*S\.?\s*(?:[-/]?\s*(?:no\.?|n�|number|code))?"
        r"|CN\s*(?:[-/]?\s*(?:no\.?|n�|number|code))?"
        r"|TARIC\s*(?:[-/]?\s*(?:no\.?|n�|number|code))?"
        r"|taric\s+code"
        r"|commodity\s+code"
        r"|customs\s+tariff\s+(?:no\.?|number|code)"
        r"|tariff\s+(?:no\.?|number|code)"
        r"|G\.?\s*T\.?\s*[I?]\.?\s*P\.?"
        r"|g[u�]mr[u�]k\s+tarife(?:\s+istatistik\s+pozisyonu)?"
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
        r"\b(?:container|cont\.?)\b\s*(?:number|no\.?|id|n|#)?\s*[:#-]?\s*"
        r"(?P<value>[A-Z]{4}\d{7}|[A-Z0-9][A-Z0-9/-]{3,})\b",
        re.IGNORECASE,
    )
    _PACKAGE_RE = re.compile(
        r"(?<![\w.,])(?P<count>\d+(?:[.,]\d+)?)\s*"
        r"(?P<type>cartons?|cases?|packages?|boxes?|pallets?|drums?|barrels?|"
        r"crates?|bundles?|rolls?|tins?|cans?|big\s*bags?|bigbags?|bags?|"
        r"ibcs?|pcs|pieces|colli|kolli)\b",
        re.IGNORECASE,
    )
    _WEIGHT_RE = re.compile(
        r"\b(?P<label>gross[\s-]+weight|net[\s-]+weight|brutto(?:[\s-]+(?:weight|gewicht))?|gewicht)\s*[:#-]?\s*"
        rf"(?P<amount>{_AMOUNT_PATTERN})\s*(?P<unit>kg|kgs|kgm|kilograms?|mt|mts|t|tonnes?)\b",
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
        "?????????",
        "??????",
        "?????",
        "????",
        "??:",
        "??:",
    )
    _PROOF_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
        (
            "A.TR",
            re.compile(
                r"\bA\.?\s*T\.?\s*R\.?\b|dola[?s][i?]m\s+belgesi",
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
        insurance_evidence = self._extract_insurance_evidence(
            normalized_text,
            filename=filename,
            source_type=source_type,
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

        valuation_evidence = ValuationEvidence(
            freight_amounts=freight_facts,
            insurance_amounts=(
                [insurance_evidence.premium_or_cost.amount]
                if insurance_evidence is not None and insurance_evidence.premium_or_cost is not None
                else []
            ),
            insurance_documents=[insurance_evidence] if insurance_evidence is not None else [],
        )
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
            raw_text=text_content,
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

        if (
            insurance_evidence is not None
            and insurance_evidence.insured_value is not None
            and insurance_evidence.coverage_status is not InsuranceCoverageStatus.NOT_INSURED
        ):
            if insurance_evidence.premium_or_cost is None:
                missing_information.append("insurance.premium_or_cost")
                confirmations.append(
                    ConfirmationRequest(
                        confirmation_id=self._insurance_confirmation_id(
                            "premium_or_cost_missing",
                            filename,
                        ),
                        field_key="insurance.premium_or_cost",
                        proposed_value="",
                        question=(
                            "Provide the insurance premium or cost, or explicitly confirm that no separate "
                            "insurance amount should enter customs valuation."
                        ),
                        reason=(
                            "The source states an insured value, which is a coverage limit and not the "
                            "insurance premium or includable valuation adjustment."
                        ),
                        evidence=[insurance_evidence.insured_value.amount],
                        required=True,
                    )
                )
        if insurance_evidence is not None and insurance_evidence.premium_or_cost is not None:
            confirmations.append(
                ConfirmationRequest(
                    confirmation_id=self._insurance_confirmation_id(
                        "premium_inclusion",
                        filename,
                    ),
                    field_key="insurance.inclusion_decision",
                    proposed_value=insurance_evidence.premium_or_cost.amount.value,
                    question=(
                        "Confirm whether this source-backed insurance premium or cost should be included, "
                        "excluded, or treated as already included in the transaction price."
                    ),
                    reason=(
                        "Insurance amounts require reviewed transaction scope and price-inclusion treatment "
                        "before valuation arithmetic."
                    ),
                    evidence=[insurance_evidence.premium_or_cost.amount],
                    required=True,
                )
            )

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

    @staticmethod
    def _insurance_confirmation_id(kind: str, filename: str) -> str:
        """Return a stable, source-specific insurance review request ID."""

        digest = hashlib.sha256(f"{kind}\x1f{filename}".encode()).hexdigest()[:12]
        return f"confirm_insurance_{kind}_{digest}"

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
        layout_identity_aliases = self._align_layout_candidate_source_aliases(
            layout_candidates,
            existing_candidates=existing_candidates,
        )
        prior_layout_key_counts = Counter(
            invoice_line_candidate_replay_key(item.candidate)
            for item in bundle.invoice_line_extraction.fusion_inputs
            if item.source_kind == "layout" and item.strategy_name == "layout_schema_line_items"
        )
        novel_layout_candidates: list[GoodsLineCandidate] = []
        novel_layout_aliases: list[str] = []
        for candidate, alias in zip(
            layout_candidates,
            layout_identity_aliases,
            strict=True,
        ):
            replay_key = invoice_line_candidate_replay_key(candidate)
            if prior_layout_key_counts[replay_key] > 0:
                prior_layout_key_counts[replay_key] -= 1
                continue
            novel_layout_candidates.append(candidate)
            novel_layout_aliases.append(alias)
        strategy_batches = self._invoice_fusion_batches_from_extraction(
            bundle.invoice_line_extraction,
            fallback_candidates=existing_candidates,
        )
        if novel_layout_candidates:
            strategy_batches.append(
                InvoiceLineCandidateBatch(
                    source_kind="layout",
                    strategy_name="layout_schema_line_items",
                    candidates=novel_layout_candidates,
                    candidate_identity_aliases=novel_layout_aliases,
                    reason="Accepted source-positioned rows from layout schema extraction.",
                )
            )
        authoritative_document_id = (
            extraction.document_id
            or bundle.invoice_line_extraction.document_id
            or self._invoice_extraction_document_id(normalized_text, filename=filename)
        )
        candidate_layer_fusion = fuse_invoice_line_candidates(
            strategy_batches,
            document_id=authoritative_document_id,
            segment_id=extraction.segment_id or bundle.invoice_line_extraction.segment_id,
        )
        candidate_layer_candidates = [
            candidate.model_copy(deep=True) for candidate in candidate_layer_fusion.candidates
        ]
        operational_fusion = fuse_invoice_line_candidates(
            [batch for batch in strategy_batches if batch.source_kind in {"deterministic", "layout", "reviewer"}],
            document_id=authoritative_document_id,
            segment_id=extraction.segment_id or bundle.invoice_line_extraction.segment_id,
        )
        operational_candidates = [candidate.model_copy(deep=True) for candidate in operational_fusion.candidates]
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

        bundle.goods_candidates = operational_candidates
        bundle.merged_goods_candidates = self._merge_goods_candidates(operational_candidates)
        self._refresh_layout_invoice_line_extraction(
            bundle,
            merged_candidates=candidate_layer_candidates,
            layout_count=layout_count,
            existing_count=existing_count,
            normalized_text=normalized_text,
            input_artifact_ids=extraction.input_artifact_ids,
            fusion=candidate_layer_fusion,
        )
        bundle.declaration_facts.goods.lines = self._goods_declaration_lines_from_candidates(bundle.goods_candidates)
        promote_measurement_families(bundle.declaration_facts)

    def _align_layout_candidate_source_aliases(
        self,
        layout_candidates: Sequence[GoodsLineCandidate],
        *,
        existing_candidates: Sequence[GoodsLineCandidate],
    ) -> list[str]:
        """Return unique, coordinate-compatible text/layout row aliases."""

        matched_existing_indexes: set[int] = set()
        aliases: list[str] = []
        for layout_candidate in layout_candidates:
            strict_key = self._layout_line_match_key(layout_candidate)
            loose_key = self._layout_line_loose_match_key(layout_candidate)
            strict_matches = [
                index
                for index, existing in enumerate(existing_candidates)
                if index not in matched_existing_indexes
                and self._layout_line_match_key(existing) == strict_key
                and self._layout_representation_coordinates_compatible(
                    layout_candidate,
                    existing,
                    exact_material_match=True,
                )
            ]
            compatible_matches = strict_matches or [
                index
                for index, existing in enumerate(existing_candidates)
                if index not in matched_existing_indexes
                and self._layout_line_loose_match_key(existing) == loose_key
                and self._layout_representation_coordinates_compatible(
                    layout_candidate,
                    existing,
                    exact_material_match=False,
                )
            ]
            if len(compatible_matches) != 1:
                aliases.append("")
                continue
            match_index = compatible_matches[0]
            existing_candidate = existing_candidates[match_index]
            if not existing_candidate.candidate_id:
                aliases.append("")
                continue
            aliases.append(existing_candidate.candidate_id)
            matched_existing_indexes.add(match_index)
        return aliases

    @staticmethod
    def _layout_representation_coordinates_compatible(
        layout_candidate: GoodsLineCandidate,
        existing_candidate: GoodsLineCandidate,
        *,
        exact_material_match: bool,
    ) -> bool:
        """Reject aliases whose available source coordinates contradict."""

        if not layout_candidate.provenance or not existing_candidate.provenance:
            return False
        layout = layout_candidate.provenance[0]
        existing = existing_candidate.provenance[0]
        if layout.source_document and existing.source_document and layout.source_document != existing.source_document:
            return False
        if (
            layout.source_document_id
            and existing.source_document_id
            and layout.source_document_id != existing.source_document_id
        ):
            return False
        if (
            layout.source_segment_id
            and existing.source_segment_id
            and layout.source_segment_id != existing.source_segment_id
        ):
            return False
        if (
            layout.page_number is not None
            and existing.page_number is not None
            and layout.page_number != existing.page_number
        ):
            return False
        if layout.page_id and existing.page_id and layout.page_id != existing.page_id:
            return False
        if (
            layout.row_number is not None
            and existing.row_number is not None
            and layout.row_number != existing.row_number
        ):
            return False
        parser_prefixes = (
            "markdown-table-",
            "html-table-",
            "plain-table-",
            "flattened-invoice-lines",
            "split-form-invoice-lines",
        )
        table_ids_differ = bool(layout.table_id and existing.table_id and layout.table_id != existing.table_id)
        parser_representation_pair = bool(
            table_ids_differ
            and (layout.table_id.startswith(parser_prefixes) or existing.table_id.startswith(parser_prefixes))
        )
        if table_ids_differ and not parser_representation_pair:
            return False
        positioned_row_match = (
            layout.row_number is not None
            and existing.row_number is not None
            and layout.row_number == existing.row_number
        )
        layout_has_page_scope = bool(layout.page_number is not None or layout.page_id)
        existing_has_page_scope = bool(existing.page_number is not None or existing.page_id)
        comparable_page_scope = (
            (
                layout.page_number is not None
                and existing.page_number is not None
                and layout.page_number == existing.page_number
            )
            or (bool(layout.page_id) and bool(existing.page_id) and layout.page_id == existing.page_id)
            or (not layout_has_page_scope and not existing_has_page_scope)
        )
        if (
            layout.line_number is not None
            and existing.line_number is not None
            and layout.line_number != existing.line_number
            and comparable_page_scope
        ):
            return False
        layout_cells = set(layout.cell_ids)
        existing_cells = set(existing.cell_ids)
        comparable_cell_scope = layout.table_id == existing.table_id and (
            bool(layout.table_id) or (not layout.table_id and not existing.table_id)
        )
        if layout_cells and existing_cells and layout_cells.isdisjoint(existing_cells) and comparable_cell_scope:
            return False
        if positioned_row_match:
            return True
        return exact_material_match

    @staticmethod
    def _invoice_fusion_batches_from_extraction(
        extraction: InvoiceLineExtractionResult,
        *,
        fallback_candidates: Sequence[GoodsLineCandidate],
    ) -> list[InvoiceLineCandidateBatch]:
        """Rebuild source batches from persisted raw fusion inputs."""

        if extraction.fusion_inputs:
            batches: list[InvoiceLineCandidateBatch] = []
            for item in extraction.fusion_inputs:
                candidate = item.candidate.model_copy(deep=True)
                resolved_alias = item.source_identity_alias_id
                if not resolved_alias and len(item.output_candidate_ids) == 1:
                    resolved_alias = item.output_candidate_ids[0]
                batches.append(
                    InvoiceLineCandidateBatch(
                        source_kind=item.source_kind,
                        strategy_name=item.strategy_name,
                        candidates=[candidate],
                        candidate_identity_aliases=[resolved_alias],
                    )
                )
            batches.extend(
                InvoiceLineCandidateBatch(
                    source_kind="deterministic",
                    strategy_name=attempt.strategy_name,
                    status="failed",
                    reason=attempt.reason,
                )
                for attempt in extraction.strategy_attempts
                if attempt.status == "error"
            )
            return batches
        batches: list[InvoiceLineCandidateBatch] = []
        by_strategy: dict[str, list[GoodsLineCandidate]] = {}
        for candidate in fallback_candidates:
            by_strategy.setdefault(
                candidate.strategy_name or "deterministic_goods_extractor",
                [],
            ).append(candidate.model_copy(deep=True))
        for strategy_name in sorted(by_strategy):
            batches.append(
                InvoiceLineCandidateBatch(
                    source_kind="deterministic",
                    strategy_name=strategy_name,
                    candidates=by_strategy[strategy_name],
                )
            )
        batches.extend(
            InvoiceLineCandidateBatch(
                source_kind="deterministic",
                strategy_name=attempt.strategy_name,
                status="failed",
                reason=attempt.reason,
            )
            for attempt in extraction.strategy_attempts
            if attempt.status == "error"
        )
        return batches

    @classmethod
    def _normalized_child_invoice_fusion_for_packet(
        cls,
        extraction: InvoiceLineExtractionResult,
    ) -> InvoiceLineCandidateFusionResult | None:
        """Replay persisted child proposals with authoritative child identities.

        Packet aggregation keeps raw proposals for rollback and audit. Older or
        synthetic document inputs may not put a document/segment identity on
        each proposal provenance item, even though the child extraction owns an
        authoritative identity. Filling only missing identity fields before a
        deterministic replay makes the copied packet inputs self-contained and
        prevents a later replay from accidentally adopting the packet ID.
        """

        failed_attempts = [attempt for attempt in extraction.strategy_attempts if attempt.status == "error"]
        if not extraction.fusion_inputs and not extraction.candidates and not failed_attempts:
            return None

        batches = cls._invoice_fusion_batches_from_extraction(
            extraction,
            fallback_candidates=extraction.candidates,
        )
        selected_by_id = {
            candidate.candidate_id: candidate for candidate in extraction.candidates if candidate.candidate_id
        }
        available_batches = [batch for batch in batches if batch.candidates]
        paired_inputs = (
            zip(
                extraction.fusion_inputs,
                available_batches,
                strict=True,
            )
            if extraction.fusion_inputs
            else ()
        )
        for item, batch in paired_inputs:
            candidate = batch.candidates[0]
            if any(
                provenance.row_number is not None or provenance.line_number is not None or bool(provenance.cell_ids)
                for provenance in candidate.provenance
            ):
                continue
            selected = next(
                (selected_by_id[output_id] for output_id in item.output_candidate_ids if output_id in selected_by_id),
                None,
            )
            if selected is not None and selected.provenance:
                anchor = selected.provenance[0]
                if not candidate.provenance:
                    candidate.provenance = [anchor.model_copy(deep=True)]
                else:
                    raw = candidate.provenance[0]
                    raw.source_document_id = (
                        raw.source_document_id or anchor.source_document_id or extraction.document_id
                    )
                    raw.source_segment_id = (
                        raw.source_segment_id or anchor.source_segment_id or extraction.segment_id or ""
                    )
                    raw.page_id = raw.page_id or anchor.page_id
                    raw.page_number = raw.page_number or anchor.page_number
                    raw.table_id = raw.table_id or anchor.table_id
                    raw.row_number = raw.row_number or anchor.row_number
                    raw.line_number = raw.line_number or anchor.line_number
                    raw.cell_ids = raw.cell_ids or list(anchor.cell_ids)
                    raw.source_region = raw.source_region or anchor.source_region or "fusion-inferred-row-sequence"
        if not extraction.fusion_inputs:
            for batch in batches:
                if batch.status == "available":
                    batch.source_kind = "unknown"
        for batch in batches:
            for candidate in batch.candidates:
                for provenance in candidate.provenance:
                    if not provenance.source_document_id:
                        provenance.source_document_id = extraction.document_id
                    if extraction.segment_id and not provenance.source_segment_id:
                        provenance.source_segment_id = extraction.segment_id

        return fuse_invoice_line_candidates(
            batches,
            document_id=extraction.document_id,
            segment_id=extraction.segment_id,
        )

    def _refresh_layout_invoice_line_extraction(
        self,
        bundle: DocumentBundle,
        *,
        merged_candidates: Sequence[GoodsLineCandidate],
        layout_count: int,
        existing_count: int,
        normalized_text: str,
        input_artifact_ids: Sequence[str],
        fusion: InvoiceLineCandidateFusionResult,
    ) -> None:
        """Refresh invoice-line diagnostics after layout rows replace candidates."""

        extraction = bundle.invoice_line_extraction
        candidate_copies = canonicalize_invoice_coverage_replay_candidates(
            merged_candidates,
            prior_coverages=(extraction.coverage,),
        )
        warnings = list(extraction.warnings)
        if candidate_copies:
            warnings = [warning for warning in warnings if warning != "no_invoice_lines_extracted"]
        strategy_name = "layout_schema_line_items"
        strategy_attempts = [
            attempt for attempt in extraction.strategy_attempts if attempt.strategy_name != strategy_name
        ]
        layout_inputs = [item for item in fusion.fusion_inputs if item.strategy_name == strategy_name]
        layout_count = len(layout_inputs)
        layout_rejected_count = sum(item.disposition == "duplicate" for item in layout_inputs)
        strategy_attempts.append(
            InvoiceLineStrategyAttempt(
                strategy_name=strategy_name,
                status=("accepted" if layout_count > layout_rejected_count else "rejected"),
                candidate_count=layout_count,
                accepted_count=layout_count - layout_rejected_count,
                rejected_count=layout_rejected_count,
                reason="Accepted line-item rows from layout schema extraction.",
            )
        )
        merge_diagnostics = [diagnostic.model_copy(deep=True) for diagnostic in fusion.merge_diagnostics]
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
        document_id = next(
            (
                provenance.source_document_id
                for candidate in candidate_copies
                for provenance in candidate.provenance
                if provenance.source_document_id
            ),
            extraction.document_id
            or self._invoice_extraction_document_id(
                source_text,
                filename=source_filename,
            ),
        )
        segment_id = next(
            (
                provenance.source_segment_id
                for candidate in candidate_copies
                for provenance in candidate.provenance
                if provenance.source_segment_id
            ),
            extraction.segment_id,
        )
        coverage_neutral_required = any(item.source_kind == "schema_agent" for item in fusion.fusion_inputs)
        prior_gaps = filter_recomputable_invoice_coverage_gaps(
            [
                *extraction.unresolved_gaps,
                *extraction.coverage.unresolved_gap_codes,
                *fusion.unresolved_gap_codes,
            ]
        )
        applied_input_artifact_ids = list(
            dict.fromkeys(
                [
                    *extraction.input_artifact_ids,
                    *input_artifact_ids,
                ]
            )
        )
        replay_inputs = extraction.coverage_inputs
        if replay_inputs.total_reconciliation_gap_code is not None:
            prior_gaps.append(replay_inputs.total_reconciliation_gap_code)
        bundle.invoice_line_extraction = self._build_current_invoice_line_extraction_result(
            normalized_text=source_text,
            document_id=document_id,
            segment_id=segment_id,
            candidates=candidate_copies,
            tables=[table.model_copy(deep=True) for table in extraction.tables],
            warnings=warnings,
            strategy_attempts=strategy_attempts,
            merge_diagnostics=merge_diagnostics,
            fusion_policy_version=fusion.fusion_policy_version,
            fusion_inputs=fusion.fusion_inputs,
            candidate_alternatives=fusion.candidate_alternatives,
            state=(
                InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
                if candidate_copies
                else InvoiceLineExtractionState.BLOCKED
            ),
            coverage_invariants_passed=False,
            unresolved_gaps=prior_gaps,
            input_artifact_ids=applied_input_artifact_ids,
            recompute_coverage_after_fusion=not coverage_neutral_required,
            row_inventory_override=extraction.row_inventory,
            declared_total=replay_inputs.evaluation_declared_total,
            declared_subtotal=replay_inputs.evaluation_declared_subtotal,
            transaction_currency=(replay_inputs.evaluation_transaction_currency),
            explicit_currency_conversion=(replay_inputs.explicit_currency_conversion),
            allow_negative_rows=replay_inputs.allow_negative_rows,
            coverage_inputs=replay_inputs,
            prior_coverage=extraction.coverage,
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
            r"[^0-9A-Za-z?-??-?]+",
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
    def _document_input_ids(documents: Sequence[DocumentInput]) -> list[str]:
        """Return deterministic packet-local identities for document inputs.

        Intake-provided upload and segment identifiers remain authoritative. When
        no such identifier exists, content identity is retained for a unique
        document and gains an occurrence suffix only when identical content was
        uploaded more than once in the same packet.
        """

        base_ids: list[str] = []
        content_fallbacks: list[bool] = []
        for document in documents:
            authoritative_id = (
                document.segment_id
                or (
                    f"upload:{document.source_file_id}:pages:{'-'.join(str(page) for page in document.page_range)}"
                    if document.source_file_id is not None and document.page_range
                    else ""
                )
                or (f"upload:{document.source_file_id}" if document.source_file_id is not None else "")
                or (f"upload:{document.file_id}" if document.file_id is not None else "")
            )
            if authoritative_id:
                base_ids.append(authoritative_id)
                content_fallbacks.append(False)
                continue
            content_digest = hashlib.sha256(normalize_ocr_text(document.text).normalized_text.encode()).hexdigest()[:24]
            base_ids.append(f"content:{content_digest}")
            content_fallbacks.append(True)

        fallback_counts = Counter(
            document_id
            for document_id, is_content_fallback in zip(base_ids, content_fallbacks, strict=True)
            if is_content_fallback
        )
        fallback_occurrences: Counter[str] = Counter()
        resolved_ids: list[str] = []
        for document_id, is_content_fallback in zip(base_ids, content_fallbacks, strict=True):
            if not is_content_fallback or fallback_counts[document_id] == 1:
                resolved_ids.append(document_id)
                continue
            fallback_occurrences[document_id] += 1
            resolved_ids.append(f"{document_id}:instance:{fallback_occurrences[document_id]}")
        return resolved_ids

    @classmethod
    def _attach_layout_lineage(
        cls,
        records: list[DocumentRecord],
        documents: list[DocumentInput],
    ) -> None:
        """Carry artifact/page/table identities onto reconciled records."""

        by_stable_id: dict[str, list[DocumentInput]] = {}
        by_filename: dict[str, list[DocumentInput]] = {}
        document_ids = cls._document_input_ids(documents)
        for document, document_id in zip(documents, document_ids, strict=True):
            by_stable_id.setdefault(document_id, []).append(document)
            by_filename.setdefault(document.filename, []).append(document)
        for record in records:
            stable_ids = tuple(sorted({identity for identity in (record.document_id, record.segment_id) if identity}))
            if stable_ids:
                stable_matches = [by_stable_id.get(identity, []) for identity in stable_ids]
                if any(len(matches) != 1 for matches in stable_matches):
                    continue
                matching_documents = {id(matches[0]): matches[0] for matches in stable_matches}
                if len(matching_documents) != 1:
                    continue
                document = next(iter(matching_documents.values()))
            else:
                legacy_matches = by_filename.get(record.filename, [])
                if len(legacy_matches) != 1:
                    continue
                document = legacy_matches[0]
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
        extracted_bundles: list[DocumentBundle] | None = None,
        include_empty_documents: bool = False,
    ) -> DocumentBundle:
        """Reconcile multiple uploaded OCR documents into one shipment bundle.

        Args:
            documents: OCR text records for one shipment.
            include_empty_documents: Retain explicitly selected image-only inputs
                while constructing or merging visual recovery evidence.

        Returns:
            Shipment-level bundle with merged goods, evidence, and conflicts.

        Raises:
            None.
        """

        processable_documents = [document for document in documents if document.text.strip() or include_empty_documents]
        if extracted_bundles is None:
            child_bundles = self._reconcile_child_documents(processable_documents)
        else:
            if len(extracted_bundles) != len(processable_documents):
                raise ValueError("extracted document count does not match packet inputs")
            child_bundles = [bundle.model_copy(deep=True) for bundle in extracted_bundles]
            for document, child in zip(processable_documents, child_bundles, strict=True):
                if not child.documents or any(record.filename != document.filename for record in child.documents):
                    raise ValueError("extracted document identity does not match packet input")
        if not child_bundles:
            return DocumentBundle(bundle_id=self._bundle_id([]))

        document_records = [record for bundle in child_bundles for record in bundle.documents]
        self._attach_layout_lineage(document_records, processable_documents)
        primary_record = self._select_primary_document(
            document_records,
            processable_documents,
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
            processable_documents,
        )
        user_primary = user_primary_filename(processable_documents)
        if user_primary:
            pinned_primary = pin_user_primary_records(
                document_records,
                user_primary,
            )
            if pinned_primary is not None:
                primary_record = pinned_primary
        primary_invoice_scope = self._build_primary_invoice_scope(
            document_records,
            primary_record,
        )
        primary_record_id = (
            primary_record.document_id or primary_record.segment_id if primary_record is not None else ""
        )
        supporting_documents = [
            record.filename
            for record in document_records
            if primary_record is None
            or not (
                record is primary_record
                or (primary_record_id and primary_record_id == (record.document_id or record.segment_id))
            )
        ]
        source_types_by_document, source_roles_by_document = self._source_policy_maps(document_records)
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
        bundle_id = packet_id or self._bundle_id([document.filename for document in documents])
        graph_entities, structural_entity_links = self._build_transaction_graph_scaffold(
            document_records,
            primary_record,
            declaration_facts,
            primary_invoice_scope=primary_invoice_scope,
        )
        entity_links = self._build_document_links(
            document_records,
            primary_record,
            child_bundles,
            graph_entities=graph_entities,
            declaration_facts=declaration_facts,
        )
        self._scrub_non_current_shipment_declaration_facts(
            declaration_facts,
            document_records,
            primary_record,
            entity_links,
        )
        self._sync_evidence_from_declaration_facts(
            declaration_facts,
            valuation_evidence=valuation_evidence,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
            overwrite_missing=True,
        )
        charge_entities, charge_links, charge_allocations = self._build_charge_graph(
            document_records,
            child_bundles,
            graph_entities,
            entity_links,
        )
        graph_entities.extend(charge_entities)
        entity_graph = PacketEntityGraph(
            packet_id=bundle_id,
            tenant_id=tenant_id,
            entities=tuple(graph_entities),
            links=tuple([*entity_links, *structural_entity_links, *charge_links]),
            charge_allocations=tuple(charge_allocations),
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
        entity_graph = PacketEntityGraph(
            **entity_graph.model_dump(exclude={"conflicts"}),
            conflicts=self._build_entity_conflicts(
                conflicts,
                declaration_facts,
                document_records,
                graph_entities,
            ),
        )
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
        confirmation_requests = resolve_effective_confirmation_requests(
            declaration_facts,
            [
                confirmation
                for bundle in child_bundles
                for confirmation in bundle.confirmation_requests
            ],
        )
        emit_effective_confirmations_resolved(confirmation_requests)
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
            confirmation_requests=confirmation_requests,
            extraction_run_traces=[
                trace for child_bundle in child_bundles for trace in child_bundle.extraction_run_traces
            ],
            technical_recovery_attempts=list({a.identity: a for child in child_bundles for a in child.technical_recovery_attempts}.values()),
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

    @classmethod
    def _merge_invoice_coverage_inputs(
        cls,
        inputs: Sequence[InvoiceCoverageReplayInputs],
    ) -> tuple[InvoiceCoverageReplayInputs, list[str]]:
        """Merge primary-invoice replay inputs without guessing conflicts."""

        relevant = [item for item in inputs if cls._coverage_inputs_are_present(item)]
        if not relevant:
            return InvoiceCoverageReplayInputs(), []
        gaps: list[str] = []
        policy_by_payload = {
            json.dumps(
                item.totals_policy.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
            ): item.totals_policy.model_copy(deep=True)
            for item in relevant
        }
        if len(policy_by_payload) == 1:
            totals_policy = next(iter(policy_by_payload.values()))
        else:
            totals_policy = InvoiceCoverageReplayInputs().totals_policy
            gaps.append("invoice_coverage_totals_policy_conflict")

        exact_fields = (
            ("declared_total", "invoice_coverage_declared_total_conflict"),
            ("declared_subtotal", "invoice_coverage_declared_subtotal_conflict"),
            ("discount_amount", "invoice_coverage_discount_conflict"),
            ("credit_amount", "invoice_coverage_credit_conflict"),
            ("tax_amount", "invoice_coverage_tax_conflict"),
            ("freight_amount", "invoice_coverage_freight_conflict"),
            ("insurance_amount", "invoice_coverage_insurance_conflict"),
        )
        merged_exact: dict[
            str,
            tuple[ExactCustomsNumber | None, FieldValueOrigin],
        ] = {}
        for field_name, conflict_code in exact_fields:
            value, origin, conflicted = cls._merge_exact_coverage_values(
                [
                    (
                        getattr(item, field_name),
                        getattr(item, f"{field_name}_origin"),
                    )
                    for item in relevant
                ]
            )
            merged_exact[field_name] = (value, origin)
            if conflicted:
                gaps.append(conflict_code)

        currency, currency_origin, currency_conflict = cls._merge_currency_coverage_values(
            [(item.transaction_currency, item.transaction_currency_origin) for item in relevant]
        )
        if currency_conflict:
            gaps.append("invoice_coverage_transaction_currency_conflict")
        conversion_values = {item.explicit_currency_conversion for item in relevant}
        negative_values = {item.allow_negative_rows for item in relevant}
        if len(conversion_values) > 1:
            gaps.append("invoice_coverage_conversion_policy_conflict")
        if len(negative_values) > 1:
            gaps.append("invoice_coverage_negative_row_policy_conflict")
        amount_sources = tuple(
            source
            for field_name, _conflict_code in exact_fields
            if (
                source := cls._merge_coverage_amount_sources(
                    relevant,
                    field_name=field_name,
                    selected_value=merged_exact[field_name][0],
                )
            )
            is not None
        )
        merged = InvoiceCoverageReplayInputs(
            declared_total=merged_exact["declared_total"][0],
            declared_total_origin=merged_exact["declared_total"][1],
            declared_subtotal=merged_exact["declared_subtotal"][0],
            declared_subtotal_origin=merged_exact["declared_subtotal"][1],
            discount_amount=merged_exact["discount_amount"][0],
            discount_amount_origin=merged_exact["discount_amount"][1],
            credit_amount=merged_exact["credit_amount"][0],
            credit_amount_origin=merged_exact["credit_amount"][1],
            tax_amount=merged_exact["tax_amount"][0],
            tax_amount_origin=merged_exact["tax_amount"][1],
            freight_amount=merged_exact["freight_amount"][0],
            freight_amount_origin=merged_exact["freight_amount"][1],
            insurance_amount=merged_exact["insurance_amount"][0],
            insurance_amount_origin=merged_exact["insurance_amount"][1],
            transaction_currency=currency,
            transaction_currency_origin=currency_origin,
            totals_policy=totals_policy,
            amount_sources=amount_sources,
            explicit_currency_conversion=(next(iter(conversion_values)) if len(conversion_values) == 1 else False),
            allow_negative_rows=(next(iter(negative_values)) if len(negative_values) == 1 else False),
        )
        if merged.total_reconciliation_gap_code is not None:
            gaps.append(merged.total_reconciliation_gap_code)
        return merged, list(dict.fromkeys(gaps))

    @staticmethod
    def _coverage_inputs_are_present(inputs: InvoiceCoverageReplayInputs) -> bool:
        """Return whether a replay contract contains evidence or active policy."""

        return bool(
            inputs.declared_total is not None
            or inputs.declared_subtotal is not None
            or inputs.discount_amount is not None
            or inputs.credit_amount is not None
            or inputs.tax_amount is not None
            or inputs.freight_amount is not None
            or inputs.insurance_amount is not None
            or inputs.transaction_currency is not None
            or inputs.totals_policy.mode is not ReviewTotalsMode.NONE
            or inputs.explicit_currency_conversion
            or inputs.allow_negative_rows
        )

    @classmethod
    def _merge_exact_coverage_values(
        cls,
        values: Sequence[tuple[ExactCustomsNumber | None, FieldValueOrigin]],
    ) -> tuple[ExactCustomsNumber | None, FieldValueOrigin, bool]:
        """Merge equivalent exact values and reject contradictory evidence."""

        present = [(value, origin) for value, origin in values if value is not None]
        if not present:
            return None, FieldValueOrigin.MISSING, False
        by_value: dict[tuple[object, ...], list[tuple[ExactCustomsNumber, FieldValueOrigin]]] = {}
        for value, origin in present:
            assert value is not None
            key = (value.model_dump_json(),)
            by_value.setdefault(key, []).append((value, origin))
        if len(by_value) > 1:
            return None, FieldValueOrigin.MISSING, True
        candidates = next(iter(by_value.values()))
        candidates.sort(
            key=lambda item: (
                -cls._coverage_origin_rank(item[1]),
                item[0].model_dump_json(),
            )
        )
        selected, origin = candidates[0]
        return selected.model_copy(deep=True), origin, False

    @staticmethod
    def _merge_coverage_amount_sources(
        inputs: Sequence[InvoiceCoverageReplayInputs],
        *,
        field_name: str,
        selected_value: ExactCustomsNumber | None,
    ) -> InvoiceCoverageAmountSource | None:
        """Combine canonical lineage that supports one merged replay amount."""

        if selected_value is None:
            return None
        selected_payload = selected_value.model_dump_json()
        identities_by_payload = {}
        for inputs_item in inputs:
            input_value = getattr(inputs_item, field_name)
            if input_value is None or input_value.model_dump_json() != selected_payload:
                continue
            source = next(
                (item for item in inputs_item.amount_sources if item.amount_field == field_name),
                None,
            )
            if source is None:
                continue
            for identity in source.source_identities:
                identities_by_payload[identity.model_dump_json()] = identity
        if not identities_by_payload:
            return None
        identities = tuple(identities_by_payload[key] for key in sorted(identities_by_payload))
        return InvoiceCoverageAmountSource(
            amount_field=field_name,
            source_identities=identities,
            observation_ids=tuple(build_extraction_observation_id(identity) for identity in identities),
        )

    @classmethod
    def _merge_currency_coverage_values(
        cls,
        values: Sequence[tuple[str | None, FieldValueOrigin]],
    ) -> tuple[str | None, FieldValueOrigin, bool]:
        """Merge one transaction currency and retain its strongest origin."""

        present = [(value, origin) for value, origin in values if value is not None]
        currencies = {value for value, _origin in present}
        if not currencies:
            return None, FieldValueOrigin.MISSING, False
        if len(currencies) > 1:
            return None, FieldValueOrigin.MISSING, True
        currency = next(iter(currencies))
        origin = max(
            (item_origin for _value, item_origin in present),
            key=cls._coverage_origin_rank,
        )
        return currency, origin, False

    @staticmethod
    def _coverage_origin_rank(origin: FieldValueOrigin) -> int:
        return {
            FieldValueOrigin.MISSING: 0,
            FieldValueOrigin.INFERRED: 1,
            FieldValueOrigin.CALCULATED: 2,
            FieldValueOrigin.PRINTED: 3,
            FieldValueOrigin.REVIEWER: 4,
        }[origin]

    def _merge_invoice_line_extraction_results(
        self,
        child_bundles: Sequence[DocumentBundle],
        *,
        candidates: Sequence[GoodsLineCandidate],
        primary_invoice_scope: PrimaryInvoiceScope | None,
    ) -> InvoiceLineExtractionResult:
        """Return diagnostics scoped to the reviewed primary-invoice segments."""

        included_segments = primary_invoice_scope.included_segments if primary_invoice_scope is not None else []
        all_records = [document for bundle in child_bundles for document in bundle.documents]
        records_by_filename: dict[str, list[DocumentRecord]] = {}
        for record in all_records:
            records_by_filename.setdefault(record.filename, []).append(record)

        source_identity_scope_order: dict[str, int] = {}
        legacy_filename_scope_order: dict[str, int] = {}
        for index, segment in enumerate(included_segments):
            if segment.document_id:
                source_identity_scope_order[segment.document_id] = min(
                    index,
                    source_identity_scope_order.get(segment.document_id, index),
                )
                continue
            legacy_matches = records_by_filename.get(segment.filename, [])
            if len(legacy_matches) != 1:
                continue
            legacy_record = legacy_matches[0]
            legacy_record_ids = {
                identity for identity in (legacy_record.document_id, legacy_record.segment_id) if identity
            }
            if legacy_record_ids:
                for identity in legacy_record_ids:
                    source_identity_scope_order[identity] = min(
                        index,
                        source_identity_scope_order.get(identity, index),
                    )
            else:
                legacy_filename_scope_order[segment.filename] = index

        def record_scope_order(record: DocumentRecord) -> int | None:
            stable_orders = {
                source_identity_scope_order[identity]
                for identity in (record.document_id, record.segment_id)
                if identity in source_identity_scope_order
            }
            if stable_orders:
                return min(stable_orders) if len(stable_orders) == 1 else None
            if record.document_id or record.segment_id:
                return None
            return legacy_filename_scope_order.get(record.filename)

        scoped_records = [record for record in all_records if record_scope_order(record) is not None]
        filename_counts = {
            filename: len(matching_records) for filename, matching_records in records_by_filename.items()
        }
        for record in scoped_records:
            order = record_scope_order(record)
            if order is None:
                continue
            for identity in (record.document_id, record.segment_id):
                if identity:
                    source_identity_scope_order[identity] = min(
                        order,
                        source_identity_scope_order.get(identity, order),
                    )
            if filename_counts.get(record.filename) == 1 and not (record.document_id or record.segment_id):
                legacy_filename_scope_order[record.filename] = order

        def bundle_scope_order(bundle: DocumentBundle) -> int | None:
            orders = {order for document in bundle.documents if (order := record_scope_order(document)) is not None}
            return min(orders) if orders else None

        routed_bundles = [bundle for bundle in child_bundles if bundle_scope_order(bundle) is not None]
        routed_bundles.sort(
            key=lambda bundle: (
                bundle_scope_order(bundle) or 0,
                min(
                    (page for document in bundle.documents for page in document.page_range),
                    default=10_000,
                ),
                min(
                    (document.filename for document in bundle.documents),
                    default="",
                ),
            )
        )
        normalized_child_fusions = [
            (
                bundle,
                self._normalized_child_invoice_fusion_for_packet(
                    bundle.invoice_line_extraction,
                ),
            )
            for bundle in routed_bundles
        ]
        for bundle in routed_bundles:
            for document in bundle.documents:
                document_scope_order = record_scope_order(document)
                if document_scope_order is None:
                    continue
                for identity in (document.document_id, document.segment_id):
                    if identity:
                        source_identity_scope_order[identity] = min(
                            document_scope_order,
                            source_identity_scope_order.get(identity, 10_000),
                        )

        record_stable_ids = {
            identity for record in all_records for identity in (record.document_id, record.segment_id) if identity
        }
        provenance_ids_by_filename: dict[str, set[str]] = {}
        provenance_filenames_by_id: dict[str, set[str]] = {}
        provenance_candidates = [
            *candidates,
            *(
                candidate
                for bundle in child_bundles
                for candidate in (
                    *bundle.goods_candidates,
                    *bundle.merged_goods_candidates,
                    *bundle.invoice_line_extraction.candidates,
                    *(item.candidate for item in bundle.invoice_line_extraction.fusion_inputs),
                    *(item.candidate for item in bundle.invoice_line_extraction.candidate_alternatives),
                )
            ),
        ]
        for candidate in provenance_candidates:
            for provenance in candidate.provenance:
                if not provenance.source_document:
                    continue
                stable_ids = {
                    identity
                    for identity in (
                        provenance.source_document_id,
                        provenance.source_segment_id,
                    )
                    if identity
                }
                if not stable_ids:
                    continue
                provenance_ids_by_filename.setdefault(provenance.source_document, set()).update(stable_ids)
                for identity in stable_ids:
                    provenance_filenames_by_id.setdefault(identity, set()).add(provenance.source_document)

        for filename, scope_order in legacy_filename_scope_order.items():
            provenance_ids = provenance_ids_by_filename.get(filename, set())
            if len(provenance_ids) != 1:
                continue
            provenance_id = next(iter(provenance_ids))
            if provenance_id in record_stable_ids:
                continue
            if len(provenance_filenames_by_id.get(provenance_id, set())) != 1:
                continue
            source_identity_scope_order[provenance_id] = scope_order

        def provenance_scope_order(provenance: EvidenceProvenance) -> int | None:
            stable_ids = tuple(
                sorted(
                    {
                        identity
                        for identity in (
                            provenance.source_document_id,
                            provenance.source_segment_id,
                        )
                        if identity
                    }
                )
            )
            if stable_ids:
                orders = [source_identity_scope_order.get(identity) for identity in stable_ids]
                if any(order is None for order in orders):
                    return None
                resolved_orders = {order for order in orders if order is not None}
                return next(iter(resolved_orders)) if len(resolved_orders) == 1 else None
            return legacy_filename_scope_order.get(provenance.source_document)

        def candidate_is_in_scope(candidate: GoodsLineCandidate) -> bool:
            """Return whether any provenance identity belongs to this scope."""

            return any(provenance_scope_order(provenance) is not None for provenance in candidate.provenance)

        def candidate_scope_key(
            candidate: GoodsLineCandidate,
        ) -> tuple[object, ...]:
            scoped_provenance = [
                (order, provenance)
                for provenance in candidate.provenance
                if (order := provenance_scope_order(provenance)) is not None
            ]
            scoped_provenance.sort(
                key=lambda item: (
                    item[0],
                    item[1].page_number or 0,
                    item[1].table_id or "",
                    item[1].row_number or 0,
                    item[1].line_number or 0,
                )
            )
            scope_index, provenance = scoped_provenance[0] if scoped_provenance else (10_000, None)
            return (
                scope_index,
                provenance.page_number or 0 if provenance is not None else 0,
                provenance.table_id or "" if provenance is not None else "",
                provenance.row_number or 0 if provenance is not None else 0,
                provenance.line_number or 0 if provenance is not None else 0,
                candidate.candidate_id,
            )

        scoped_candidates = [candidate for candidate in candidates if candidate_is_in_scope(candidate)]
        scoped_candidates.sort(key=candidate_scope_key)
        candidate_layer_candidates = [
            candidate
            for bundle, normalized_fusion in normalized_child_fusions
            for candidate in (
                normalized_fusion.candidates
                if normalized_fusion is not None
                else (bundle.invoice_line_extraction.candidates or bundle.goods_candidates)
            )
            if candidate_is_in_scope(candidate)
        ]
        candidate_layer_candidates.sort(key=candidate_scope_key)
        if not candidate_layer_candidates:
            candidate_layer_candidates = scoped_candidates
        selected_candidate_ids = {
            candidate.candidate_id for candidate in candidate_layer_candidates if candidate.candidate_id
        }
        child_states = [bundle.invoice_line_extraction.state for bundle in routed_bundles]
        unresolved_gaps = [gap for bundle in routed_bundles for gap in bundle.invoice_line_extraction.unresolved_gaps]
        for bundle, normalized_fusion in normalized_child_fusions:
            if normalized_fusion is None:
                continue
            unresolved_gaps.extend(normalized_fusion.unresolved_gap_codes)
            if bundle.invoice_line_extraction.candidates and not bundle.invoice_line_extraction.fusion_inputs:
                unresolved_gaps.append("fusion_lineage_synthesized")
        unresolved_gaps = filter_recomputable_invoice_coverage_gaps(unresolved_gaps)
        state = (
            InvoiceLineExtractionState.BLOCKED
            if not candidate_layer_candidates or not routed_bundles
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
        candidate_copies = canonicalize_invoice_coverage_replay_candidates(
            candidate_layer_candidates,
            prior_coverages=tuple(bundle.invoice_line_extraction.coverage for bundle in routed_bundles),
        )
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
        fusion_inputs_by_id = {}
        for bundle, normalized_fusion in normalized_child_fusions:
            fusion_inputs = (
                normalized_fusion.fusion_inputs
                if normalized_fusion is not None
                else bundle.invoice_line_extraction.fusion_inputs
            )
            for item in fusion_inputs:
                if not candidate_is_in_scope(item.candidate):
                    continue
                output_candidate_ids = tuple(
                    candidate_id for candidate_id in item.output_candidate_ids if candidate_id in selected_candidate_ids
                )
                if not output_candidate_ids:
                    continue
                fusion_inputs_by_id[item.input_candidate_id] = item.model_copy(
                    deep=True,
                    update={"output_candidate_ids": output_candidate_ids},
                )

        selected_fusion_input_ids = set(fusion_inputs_by_id)
        alternatives_by_id = {}
        for bundle, normalized_fusion in normalized_child_fusions:
            alternatives = (
                normalized_fusion.candidate_alternatives
                if normalized_fusion is not None
                else bundle.invoice_line_extraction.candidate_alternatives
            )
            for item in alternatives:
                if item.selected_candidate_id not in selected_candidate_ids:
                    continue
                if item.input_candidate_id not in selected_fusion_input_ids:
                    continue
                if not candidate_is_in_scope(item.candidate):
                    continue
                alternatives_by_id[item.alternative_id] = item.model_copy(deep=True)

        merge_diagnostics_by_payload = {}
        for bundle, normalized_fusion in normalized_child_fusions:
            diagnostics = (
                normalized_fusion.merge_diagnostics
                if normalized_fusion is not None
                else bundle.invoice_line_extraction.merge_diagnostics
            )
            for diagnostic in diagnostics:
                input_candidate_ids = tuple(
                    candidate_id
                    for candidate_id in diagnostic.input_candidate_ids
                    if candidate_id in selected_fusion_input_ids
                )
                output_candidate_ids = tuple(
                    candidate_id
                    for candidate_id in diagnostic.output_candidate_ids
                    if candidate_id in selected_candidate_ids
                )
                if (
                    (diagnostic.input_candidate_ids or diagnostic.output_candidate_ids)
                    and not input_candidate_ids
                    and not output_candidate_ids
                ):
                    continue
                scoped_diagnostic = diagnostic.model_copy(
                    deep=True,
                    update={
                        "input_candidate_ids": input_candidate_ids,
                        "output_candidate_ids": output_candidate_ids,
                    },
                )
                payload = json.dumps(
                    scoped_diagnostic.model_dump(mode="json"),
                    sort_keys=True,
                    separators=(",", ":"),
                )
                merge_diagnostics_by_payload[payload] = scoped_diagnostic
        fusion_policy_versions = sorted(
            {
                (
                    normalized_fusion.fusion_policy_version
                    if normalized_fusion is not None
                    else bundle.invoice_line_extraction.fusion_policy_version
                )
                for bundle, normalized_fusion in normalized_child_fusions
                if (normalized_fusion is not None or bundle.invoice_line_extraction.fusion_policy_version)
            }
        )
        if len(fusion_policy_versions) > 1:
            unresolved_gaps.append("fusion_policy_version_mismatch")
        if fusion_inputs_by_id and not fusion_policy_versions:
            unresolved_gaps.append("fusion_policy_version_missing")
        fusion_policy_version = (
            fusion_policy_versions[0]
            if len(fusion_policy_versions) == 1
            else FUSION_POLICY_VERSION
            if fusion_inputs_by_id
            else ""
        )
        scoped_row_inventory = []
        if selected_candidate_ids:
            for bundle in routed_bundles:
                for item in bundle.invoice_line_extraction.row_inventory:
                    candidate_ids = tuple(
                        candidate_id for candidate_id in item.candidate_ids if candidate_id in selected_candidate_ids
                    )
                    conflicting_candidate_ids = tuple(
                        candidate_id
                        for candidate_id in item.conflicting_candidate_ids
                        if candidate_id in selected_candidate_ids
                    )
                    if item.disposition in {"accepted", "duplicate"} and not candidate_ids:
                        continue
                    if (item.candidate_ids or item.conflicting_candidate_ids) and not (
                        candidate_ids or conflicting_candidate_ids
                    ):
                        continue
                    scoped_row_inventory.append(
                        item.model_copy(
                            deep=True,
                            update={
                                "candidate_ids": candidate_ids,
                                "conflicting_candidate_ids": conflicting_candidate_ids,
                            },
                        )
                    )
        replay_inputs, replay_gap_codes = self._merge_invoice_coverage_inputs(
            [bundle.invoice_line_extraction.coverage_inputs for bundle in routed_bundles]
        )
        unresolved_gaps.extend(replay_gap_codes)
        merged_extraction = self._build_current_invoice_line_extraction_result(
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
            merge_diagnostics=[merge_diagnostics_by_payload[key] for key in sorted(merge_diagnostics_by_payload)],
            fusion_policy_version=fusion_policy_version,
            fusion_inputs=[fusion_inputs_by_id[key] for key in sorted(fusion_inputs_by_id)],
            candidate_alternatives=[alternatives_by_id[key] for key in sorted(alternatives_by_id)],
            state=state,
            coverage_invariants_passed=(state == InvoiceLineExtractionState.COMPLETE),
            unresolved_gaps=unresolved_gaps,
            input_artifact_ids=input_artifact_ids,
            row_inventory_override=scoped_row_inventory,
            declared_total=replay_inputs.evaluation_declared_total,
            declared_subtotal=replay_inputs.evaluation_declared_subtotal,
            transaction_currency=(replay_inputs.evaluation_transaction_currency),
            explicit_currency_conversion=(replay_inputs.explicit_currency_conversion),
            allow_negative_rows=replay_inputs.allow_negative_rows,
            coverage_inputs=replay_inputs,
        )
        return merged_extraction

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
        primary_record_id = primary_record.document_id or primary_record.segment_id
        for record in records:
            if record is primary_record or (
                primary_record_id and primary_record_id == (record.document_id or record.segment_id)
            ):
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
        document_ids = self._document_input_ids(documents)
        config = get_config()
        should_parallelize = self.parallel_enabled and len(documents) >= config.reconciler_parallel_min_documents
        if not should_parallelize:
            return [
                self._reconcile_child_document_with_metadata(document, document_id)
                for document, document_id in zip(documents, document_ids, strict=True)
            ]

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
            return list(executor.map(self._reconcile_child_document_with_metadata, documents, document_ids))

    def _reconcile_child_document_with_metadata(
        self,
        document: DocumentInput,
        document_id: str,
    ) -> DocumentBundle:
        """Apply packet identity around the replaceable child extraction hook."""

        bundle = self._reconcile_child_document(document)
        self._apply_document_input_metadata(bundle, document, document_id=document_id)
        return bundle

    def _reconcile_child_document(self, document: DocumentInput) -> DocumentBundle:
        """Extract one child document without mutating shared state.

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
        return bundle

    def _apply_document_input_metadata(
        self,
        bundle: DocumentBundle,
        document: DocumentInput,
        *,
        document_id: str | None = None,
    ) -> None:
        """Apply reviewer and page-segment metadata to one child bundle.

        Args:
            bundle: Reconciled child bundle.
            document: Source document input with optional segment metadata.
            document_id: Packet-local identity when intake has no external ID.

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
        if (
            document.reviewer_confirmed
            and record.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
            and record.role != DocumentRole.IGNORE
        ):
            record.role = DocumentRole.SUPPORTING_ORIGIN
        if (
            document.reviewer_confirmed
            and record.document_type == DocumentType.OTHER
            and record.role != DocumentRole.IGNORE
        ):
            record.role = DocumentRole.SUPPORTING_GOODS_DETAIL
            if not str(record.other_label or "").strip():
                record.other_label = _other_label_for_reviewer_document(document, record)
        if is_prior_customs_output_type(record.document_type):
            record.role = DocumentRole.IGNORE
        legal_hard_negative_reason = legal_evidence_hard_negative_reason(document.text)
        hard_negative_reason = legal_hard_negative_reason
        if document.segment_id:
            computed_authority, computed_reason = segment_evidence_authority(
                document.text,
                document_type=record.document_type,
                role=record.role,
                reviewer_confirmed=bool(document.reviewer_confirmed),
            )
            stale_hard_negative_was_overridden = (
                document.reviewer_confirmed
                and computed_authority != SegmentEvidenceAuthority.HARD_NEGATIVE
            )
            if (
                document.segment_authority == SegmentEvidenceAuthority.HARD_NEGATIVE
                and not stale_hard_negative_was_overridden
            ):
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
            or document_id
            or record.document_id
            or (
                "content:" + hashlib.sha256(normalize_ocr_text(document.text).normalized_text.encode()).hexdigest()[:24]
            )
        )
        if record.document_id:
            for fact in (*bundle.declaration_facts.all_facts(), *bundle.declaration_facts.alternatives):
                for anchor in fact.anchors:
                    anchor.source_document_id = record.document_id
            for rejection in bundle.declaration_facts.logistics_rejections:
                rejection.anchor.source_document_id = record.document_id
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
            for item in bundle.supporting_evidence_store.all_items():
                if item.source_document not in {"", record.filename}:
                    continue
                item.source_document = record.filename
                item.source_document_id = record.document_id
                for provenance in item.provenance:
                    provenance.source_document = record.filename
                    provenance.source_document_id = record.document_id
                    if document.segment_id:
                        provenance.source_segment_id = document.segment_id
        record.page_range = list(document.page_range)
        record.page_source_summary = document.page_source_summary
        record.quality_warnings = list(document.quality_warnings)
        record.quality_score = document.quality_score
        record.reviewer_confirmed = document.reviewer_confirmed
        record.triage_disagreement_scope = list(document.triage_disagreement_scope)
        record.triage_audits = list(document.triage_audits)
        record.source_content_sha256 = document.source_content_sha256
        record.source_revision = document.source_revision
        record.triage_confidence = document.triage_confidence
        record.triage_candidate_margin = document.triage_candidate_margin
        record.triage_needs_human_review = document.triage_needs_human_review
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
                    *(artifact.artifact_id for artifact in document.layout_artifacts if artifact.artifact_id),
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

        page_coordinate_out_of_range = any(
            self._source_page_coordinate_out_of_range(
                provenance,
                page_range=document.page_range,
            )
            for candidate in (
                [item.candidate for item in extraction.fusion_inputs]
                if extraction.fusion_inputs
                else extraction.candidates
            )
            for provenance in candidate.provenance
        )

        rebuilt_fusions = self._rebuild_invoice_candidate_fusion_after_input_metadata(
            extraction,
            document=document,
            record=record,
        )
        if rebuilt_fusions is not None:
            rebuilt_fusion, rebuilt_operational_fusion = rebuilt_fusions
            candidate_copies = [candidate.model_copy(deep=True) for candidate in rebuilt_fusion.candidates]
            fusion_policy_version = rebuilt_fusion.fusion_policy_version
            fusion_inputs = rebuilt_fusion.fusion_inputs
            candidate_alternatives = rebuilt_fusion.candidate_alternatives
            merge_diagnostics = rebuilt_fusion.merge_diagnostics
            rebuilt_fusion_gaps = list(rebuilt_fusion.unresolved_gap_codes)
        else:
            candidate_copies = [candidate.model_copy(deep=True) for candidate in extraction.candidates]
            for candidate in candidate_copies:
                self._apply_authoritative_extraction_provenance(
                    candidate.provenance,
                    document=document,
                    record=record,
                )
            fusion_policy_version = extraction.fusion_policy_version
            fusion_inputs = [item.model_copy(deep=True) for item in extraction.fusion_inputs]
            candidate_alternatives = [item.model_copy(deep=True) for item in extraction.candidate_alternatives]
            merge_diagnostics = [diagnostic.model_copy(deep=True) for diagnostic in extraction.merge_diagnostics]
            rebuilt_operational_fusion = None
            rebuilt_fusion_gaps = []
        candidate_copies = canonicalize_invoice_coverage_replay_candidates(
            candidate_copies,
            prior_coverages=(extraction.coverage,),
        )
        prior_gaps = filter_recomputable_invoice_coverage_gaps(
            [
                *extraction.unresolved_gaps,
                *extraction.coverage.unresolved_gap_codes,
                *rebuilt_fusion_gaps,
                *(["source_page_coordinate_out_of_range"] if page_coordinate_out_of_range else []),
            ]
        )
        replay_inputs = extraction.coverage_inputs
        if replay_inputs.total_reconciliation_gap_code is not None:
            prior_gaps.append(replay_inputs.total_reconciliation_gap_code)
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
            strategy_attempts=[attempt.model_copy(deep=True) for attempt in extraction.strategy_attempts],
            merge_diagnostics=merge_diagnostics,
            fusion_policy_version=fusion_policy_version,
            fusion_inputs=fusion_inputs,
            candidate_alternatives=candidate_alternatives,
            state=extraction.state,
            coverage_invariants_passed=extraction.coverage_invariants_passed,
            unresolved_gaps=prior_gaps,
            input_artifact_ids=artifact_ids,
            force_recompute_identity=True,
            status_override=status_override,
            row_inventory_override=extraction.row_inventory,
            declared_total=replay_inputs.evaluation_declared_total,
            declared_subtotal=replay_inputs.evaluation_declared_subtotal,
            transaction_currency=(replay_inputs.evaluation_transaction_currency),
            explicit_currency_conversion=(replay_inputs.explicit_currency_conversion),
            allow_negative_rows=replay_inputs.allow_negative_rows,
            coverage_inputs=replay_inputs,
            prior_coverage=extraction.coverage,
        )
        operational_source = (
            rebuilt_operational_fusion.candidates if rebuilt_operational_fusion is not None else bundle.goods_candidates
        )
        synchronized_candidates: list[GoodsLineCandidate] = []
        for source_sequence, candidate in enumerate(operational_source, 1):
            synchronized = candidate.model_copy(deep=True)
            self._apply_authoritative_extraction_provenance(
                synchronized.provenance,
                document=document,
                record=record,
            )
            synchronized.candidate_id = ""
            synchronized.observation_ids = []
            for provenance in synchronized.provenance:
                provenance.observation_ids = []
            if (
                stamp_goods_candidate_source_identity(
                    synchronized,
                    document_id=record.document_id,
                    segment_id=document.segment_id or None,
                    source_sequence=source_sequence,
                    force_recompute=True,
                )
                is not None
            ):
                synchronized_candidates.append(synchronized)
        bundle.schema_extraction_results = rebuilt_schema_results
        bundle.invoice_line_extraction = rebuilt_invoice_extraction
        bundle.goods_candidates = [candidate.model_copy(deep=True) for candidate in synchronized_candidates]
        bundle.merged_goods_candidates = [candidate.model_copy(deep=True) for candidate in synchronized_candidates]

    def _rebuild_invoice_candidate_fusion_after_input_metadata(
        self,
        extraction: InvoiceLineExtractionResult,
        *,
        document: DocumentInput,
        record: DocumentRecord,
    ) -> (
        tuple[
            InvoiceLineCandidateFusionResult,
            InvoiceLineCandidateFusionResult,
        ]
        | None
    ):
        """Re-fuse raw proposals after authoritative source coordinates change."""

        if not extraction.fusion_inputs:
            return None
        batches: list[InvoiceLineCandidateBatch] = []
        for item in extraction.fusion_inputs:
            candidate = item.candidate.model_copy(deep=True)
            self._apply_authoritative_extraction_provenance(
                candidate.provenance,
                document=document,
                record=record,
            )
            candidate.candidate_id = ""
            candidate.observation_ids = []
            for provenance in candidate.provenance:
                provenance.observation_ids = []
            resolved_alias = item.source_identity_alias_id
            if len(item.output_candidate_ids) == 1:
                resolved_alias = item.output_candidate_ids[0]
            batches.append(
                InvoiceLineCandidateBatch(
                    source_kind=item.source_kind,
                    strategy_name=item.strategy_name,
                    candidates=[candidate],
                    candidate_identity_aliases=[resolved_alias],
                )
            )
        batches.extend(
            InvoiceLineCandidateBatch(
                source_kind="deterministic",
                strategy_name=attempt.strategy_name,
                status="failed",
                reason=attempt.reason,
            )
            for attempt in extraction.strategy_attempts
            if attempt.status == "error"
        )
        candidate_layer_fusion = fuse_invoice_line_candidates(
            batches,
            document_id=record.document_id,
            segment_id=document.segment_id or None,
            source_text=document.text,
        )
        operational_fusion = fuse_invoice_line_candidates(
            [batch for batch in batches if batch.source_kind in {"deterministic", "layout", "reviewer"}],
            document_id=record.document_id,
            segment_id=document.segment_id or None,
            source_text=document.text,
        )
        return candidate_layer_fusion, operational_fusion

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
                    source_row_signal_count=(result_copy.coverage.source_row_signal_count),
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

        for provenance in provenance_items:
            provenance.source_document_id = record.document_id
            provenance.source_segment_id = document.segment_id
            if document.page_range:
                if provenance.page_number not in document.page_range:
                    local_page = provenance.page_number if provenance.page_number is not None else 1
                    if 1 <= local_page <= len(document.page_range):
                        provenance.page_number = document.page_range[local_page - 1]
            if not provenance.source_region:
                provenance.source_region = self._source_region(
                    page_number=provenance.page_number,
                    table_id=provenance.table_id,
                    row_number=provenance.row_number,
                    line_number=provenance.line_number,
                )

    @staticmethod
    def _source_page_coordinate_out_of_range(
        provenance: EvidenceProvenance,
        *,
        page_range: Sequence[int],
    ) -> bool:
        """Return whether a page is neither absolute nor a valid local page."""

        page_number = provenance.page_number
        if not page_range or page_number is None or page_number in page_range:
            return False
        return page_number < 1 or page_number > len(page_range)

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
            existing_candidate_ids = {
                str(item.value)
                for item in bundle.supporting_evidence_store.all_items()
                if item.kind == "goods_candidate"
            }
            for candidate in bundle.goods_candidates:
                item = self._supporting_candidate_evidence_item(
                    candidate,
                    record,
                    None,
                )
                if str(item.value) not in existing_candidate_ids:
                    bundle.supporting_evidence_store.add_item(item)
                    existing_candidate_ids.add(str(item.value))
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
        for rejection in bundle.declaration_facts.logistics_rejections:
            anchor = rejection.anchor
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
        for insurance in bundle.valuation_evidence.insurance_documents:
            facts.extend(insurance.facts())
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
