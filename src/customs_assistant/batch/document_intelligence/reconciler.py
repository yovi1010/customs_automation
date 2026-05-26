# ruff: noqa: RUF001
"""Deterministic document reconciliation for batch ingestion.

This module is the first constrained "document investigator" layer. It does not
make customs decisions; it prepares typed, cited evidence for the existing
classification, origin, and valuation engines.
"""

import hashlib
import re
from collections.abc import Sequence

from customs_assistant.batch.document_intelligence.conflicts import (
    is_missing_value,
    normalize_conflict_value,
)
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
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)


def _currency_alias_pattern(alias: str) -> str:
    """Return a regex-safe currency alias pattern."""

    escaped = re.escape(alias)
    if alias[0].isalnum() and alias[-1].isalnum():
        return rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])"
    return escaped


class DocumentReconciler:
    """Reconcile OCR text into a typed document evidence bundle."""

    _AMOUNT_PATTERN = r"\d{1,3}(?:[,\.\s]\d{3})*(?:[.,]\d{2})?|\d+(?:[.,]\d{2})?"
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
        "R": "ZAR",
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
        "yuan": "CNY",
        "renminbi": "CNY",
        "yen": "JPY",
        "indian rupee": "INR",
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
    _CURRENCY_RE = re.compile(rf"(?P<amount>{_AMOUNT_PATTERN})\s*(?P<currency>{_CURRENCY_TOKEN_PATTERN})")
    _CURRENCY_PREFIX_RE = re.compile(rf"(?P<currency>{_CURRENCY_TOKEN_PATTERN})\s*(?P<amount>{_AMOUNT_PATTERN})")
    _CURRENCY_CODE_RE = re.compile(rf"(?P<currency>{_CURRENCY_TOKEN_PATTERN})")
    _PRODUCT_LABEL_RE = re.compile(
        r"\b(?:produkt|product|goods\s+description|description|item)\b",
        re.IGNORECASE,
    )
    _HS_CODE_RE = re.compile(r"\b(?:HS|CN|TARIC)\s*(?:code)?\s*[:#-]?\s*(\d{4}(?:[.\s]?\d{2}){0,3})\b", re.IGNORECASE)
    _INVOICE_NUMBER_RE = re.compile(
        r"\b(?:(?:pro\s*forma|proforma)\s*(?:invoice)?|invoice|rechnung)\s*"
        r"(?:no\.?|number|nr\.?|#)?\s*[:#-]\s*"
        r"(?P<value>[A-Z0-9][A-Z0-9./-]{2,})",
        re.IGNORECASE,
    )
    _INCOTERM_RE = re.compile(
        r"\b(?P<term>EXW|FCA|FAS|FOB|CFR|CIF|CPT|CIP|DAP|DPU|DDP)\b"
        r"(?:\s+(?P<place>[A-Za-z][A-Za-z0-9 .,'/-]{1,80}))?",
        re.IGNORECASE,
    )
    _CONTAINER_RE = re.compile(
        r"\b(?:container|cont\.?)\b\s*(?:n|no\.?|number|#)?\s*[:#-]?\s*"
        r"(?P<value>[A-Z]{4}\d{7}|[A-Z0-9][A-Z0-9/-]{3,})\b",
        re.IGNORECASE,
    )
    _PACKAGE_RE = re.compile(
        r"\b(?P<count>\d+(?:[.,]\d+)?)\s*"
        r"(?P<type>cartons?|cases?|packages?|boxes?|pallets?|pcs|pieces|colli|kolli)\b",
        re.IGNORECASE,
    )
    _WEIGHT_RE = re.compile(
        r"\b(?P<label>gross\s+weight|net\s+weight|gewicht)\s*[:#-]?\s*"
        r"(?P<amount>\d+(?:[.,]\d+)?)\s*(?P<unit>kg|kgs|kilograms?|t|tonnes?)\b",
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
        "cont",
        "container",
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
        ("EUR.1", re.compile(r"\bEUR\.?\s*1\b|movement certificate", re.IGNORECASE)),
        ("EUR-MED", re.compile(r"\bEUR[-\s]?MED\b", re.IGNORECASE)),
        ("REX", re.compile(r"\bREX\b|registered exporter", re.IGNORECASE)),
        ("Statement on origin", re.compile(r"statement on origin|origin declaration", re.IGNORECASE)),
        ("LTSD", re.compile(r"long[-\s]?term supplier declaration|\bLTSD\b", re.IGNORECASE)),
        ("Supplier Declaration", re.compile(r"supplier'?s?\s+declaration", re.IGNORECASE)),
    )
    _DIRECT_TRANSPORT_RE = re.compile(
        r"direct transport|transported directly|shipped directly|"
        r"no transhipment|no transshipment|single transport document|"
        r"through bill of lading|under customs control|non[-\s]?alteration",
        re.IGNORECASE,
    )
    _COUNTRY_VALUE_RE = re.compile(r"([A-Z]{2}|[A-Za-z][A-Za-z .()/-]{1,48})")

    def reconcile_text(
        self,
        text_content: str,
        *,
        filename: str = "",
        source_type: str = "ocr",
        attach_missing_source_warnings: bool = True,
    ) -> DocumentBundle:
        """Build a document bundle from OCR or user-verified text.

        Args:
            text_content: OCR or manually verified document text.
            filename: Source filename shown in provenance.
            source_type: Source label, such as ocr_verified or mistral_ocr.
            attach_missing_source_warnings: Whether to evaluate completeness for
                this single-document bundle.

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
        freight_facts = self._extract_freight_amounts(
            normalized_text,
            filename=filename,
            source_type=source_type,
            language_codes=language_codes,
        )
        goods_candidates = self._extract_goods_candidates(
            normalized_text,
            document_type=document_record.document_type,
            filename=filename,
            source_type=source_type,
            language_codes=language_codes,
        )
        origin_evidence = self._extract_origin_evidence(
            normalized_text,
            filename=filename,
            source_type=source_type,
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
        if attach_missing_source_warnings:
            self._attach_missing_source_warnings(
                declaration_facts,
                document_records=[document_record],
                primary_record=document_record if document_record.role == DocumentRole.PRIMARY_GOODS_INVOICE else None,
            )
        missing_information: list[str] = []
        confirmations: list[ConfirmationRequest] = []

        if document_record.role != DocumentRole.PRIMARY_GOODS_INVOICE and goods_candidates:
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

        return DocumentBundle(
            bundle_id=self._bundle_id([filename or "document"]),
            documents=[document_record],
            goods_candidates=goods_candidates,
            merged_goods_candidates=goods_candidates,
            valuation_evidence=valuation_evidence,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
            declaration_facts=declaration_facts,
            missing_information=missing_information,
            confirmation_requests=confirmations,
        )

    def reconcile_documents(self, documents: list[DocumentInput]) -> DocumentBundle:
        """Reconcile multiple uploaded OCR documents into one shipment bundle.

        Args:
            documents: OCR text records for one shipment.

        Returns:
            Shipment-level bundle with merged goods, evidence, and conflicts.
        """

        child_bundles = [
            self.reconcile_text(
                document.text,
                filename=document.filename,
                source_type=document.source_type,
                attach_missing_source_warnings=False,
            )
            for document in documents
            if document.text.strip()
        ]
        if not child_bundles:
            return DocumentBundle(bundle_id=self._bundle_id([]))

        document_records = [record for bundle in child_bundles for record in bundle.documents]
        primary_record = self._select_primary_document(document_records, documents)
        supporting_documents = [
            record.filename
            for record in document_records
            if primary_record is None or record.filename != primary_record.filename
        ]
        all_goods = [candidate for bundle in child_bundles for candidate in bundle.goods_candidates]
        merged_goods = self._merge_goods_candidates(all_goods)
        valuation_evidence = self._merge_valuation_evidence(child_bundles)
        origin_evidence = self._merge_origin_evidence(child_bundles)
        transport_evidence = self._merge_transport_evidence(child_bundles)
        declaration_facts = self._merge_declaration_facts(child_bundles)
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
        document_links = self._build_document_links(document_records, primary_record)

        if primary_record is None and merged_goods and "commercial_invoice_value" not in missing_information:
            missing_information.append("commercial_invoice_value")
        if (
            "commercial_invoice_value" in missing_information
            and "commercial_invoice_value" not in valuation_evidence.missing_fields
        ):
            valuation_evidence.missing_fields.append("commercial_invoice_value")

        return DocumentBundle(
            bundle_id=self._bundle_id([document.filename for document in documents]),
            documents=document_records,
            document_links=document_links,
            primary_goods_document=primary_record.filename if primary_record else None,
            supporting_documents=supporting_documents,
            goods_candidates=all_goods,
            merged_goods_candidates=merged_goods,
            valuation_evidence=valuation_evidence,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
            declaration_facts=declaration_facts,
            missing_information=missing_information,
            conflicts=conflicts,
            confirmation_requests=[
                confirmation for bundle in child_bundles for confirmation in bundle.confirmation_requests
            ],
        )

    def normalize_text(self, text_content: str) -> str:
        """Normalize OCR HTML/markdown into line-oriented plain text.

        Args:
            text_content: OCR text, potentially including HTML table tags.

        Returns:
            Plain text with row/line boundaries preserved.
        """

        return normalize_ocr_text(text_content).normalized_text

    def _bundle_id(self, filenames: list[str]) -> str:
        """Return stable short bundle id from source filenames."""

        seed = "|".join(sorted(name for name in filenames if name))
        digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]
        return f"docbundle-{digest}"

    def _select_primary_document(
        self,
        records: list[DocumentRecord],
        inputs: list[DocumentInput],
    ) -> DocumentRecord | None:
        """Select the best primary commercial goods document."""

        commercial = [record for record in records if record.role == DocumentRole.PRIMARY_GOODS_INVOICE]
        if len(commercial) == 1:
            return commercial[0]
        if len(commercial) > 1:
            primary_names = {document.filename for document in inputs if document.is_primary}
            for record in commercial:
                if record.filename in primary_names:
                    return record
            return sorted(commercial, key=lambda record: record.confidence, reverse=True)[0]
        primary_names = {document.filename for document in inputs if document.is_primary}
        for record in records:
            if record.filename in primary_names and record.role != DocumentRole.IGNORE:
                if record.role == DocumentRole.SUPPORTING_TRANSPORT:
                    return None
                return record
        return None

    def _merge_goods_candidates(
        self,
        candidates: list[GoodsLineCandidate],
    ) -> list[GoodsLineCandidate]:
        """Deduplicate goods candidates, preferring commercial invoice evidence."""

        merged: dict[str, GoodsLineCandidate] = {}
        for candidate in candidates:
            key = candidate.description.casefold()
            existing = merged.get(key)
            if existing is None:
                merged[key] = candidate.model_copy(deep=True)
                continue
            if (
                existing.source_document_type != DocumentType.COMMERCIAL_INVOICE
                and candidate.source_document_type == DocumentType.COMMERCIAL_INVOICE
            ):
                merged[key] = candidate.model_copy(deep=True)
            else:
                merged[key].provenance.extend(candidate.provenance)
                missing_seen = set(merged[key].missing_information)
                for missing in candidate.missing_information:
                    if missing not in missing_seen:
                        merged[key].missing_information.append(missing)
                        missing_seen.add(missing)
        return list(merged.values())

    def _merge_valuation_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> ValuationEvidence:
        """Merge valuation evidence from document-level bundles."""

        evidence = ValuationEvidence()
        missing_seen: set[str] = set()
        for bundle in bundles:
            if evidence.goods_value is None and bundle.valuation_evidence.goods_value:
                evidence.goods_value = bundle.valuation_evidence.goods_value
            if evidence.incoterm is None and bundle.valuation_evidence.incoterm:
                evidence.incoterm = bundle.valuation_evidence.incoterm
            evidence.freight_amounts.extend(bundle.valuation_evidence.freight_amounts)
            evidence.insurance_amounts.extend(bundle.valuation_evidence.insurance_amounts)
            for missing in bundle.valuation_evidence.missing_fields:
                if missing not in missing_seen:
                    evidence.missing_fields.append(missing)
                    missing_seen.add(missing)
        return evidence

    def _merge_origin_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> DocumentOriginEvidence:
        """Merge origin evidence from document-level bundles."""

        evidence = DocumentOriginEvidence()
        missing_seen: set[str] = set()
        for bundle in bundles:
            origin = bundle.origin_evidence
            if evidence.claimed_origin is None and origin.claimed_origin:
                evidence.claimed_origin = origin.claimed_origin
            if evidence.dispatch_country is None and origin.dispatch_country:
                evidence.dispatch_country = origin.dispatch_country
            if evidence.proof_type is None and origin.proof_type:
                evidence.proof_type = origin.proof_type
            if evidence.supplier_declaration is None and origin.supplier_declaration:
                evidence.supplier_declaration = origin.supplier_declaration
            evidence.bom_facts.extend(origin.bom_facts)
            for missing in origin.missing_fields:
                if missing not in missing_seen:
                    evidence.missing_fields.append(missing)
                    missing_seen.add(missing)
        return evidence

    def _merge_transport_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> TransportEvidence:
        """Merge transport evidence from document-level bundles."""

        evidence = TransportEvidence()
        for bundle in bundles:
            transport = bundle.transport_evidence
            if evidence.route_from is None and transport.route_from:
                evidence.route_from = transport.route_from
            if evidence.route_to is None and transport.route_to:
                evidence.route_to = transport.route_to
            evidence.freight_amounts.extend(transport.freight_amounts)
            evidence.direct_transport_hints.extend(transport.direct_transport_hints)
        return evidence

    def _sync_evidence_from_declaration_facts(
        self,
        declaration_facts: DeclarationFactBundle,
        *,
        valuation_evidence: ValuationEvidence,
        origin_evidence: DocumentOriginEvidence,
        transport_evidence: TransportEvidence,
    ) -> None:
        """Align legacy evidence containers with merged declaration facts.

        Args:
            declaration_facts: Source-prioritized declaration facts.
            valuation_evidence: Valuation evidence to update in place.
            origin_evidence: Origin evidence to update in place.
            transport_evidence: Transport evidence to update in place.

        Returns:
            None.
        """

        if declaration_facts.invoice.goods_value is not None:
            valuation_evidence.goods_value = declaration_facts.invoice.goods_value.to_evidence_fact()
        if declaration_facts.incoterms.incoterm is not None:
            valuation_evidence.incoterm = declaration_facts.incoterms.incoterm.to_evidence_fact()
        if declaration_facts.countries.origin_country is not None:
            origin_evidence.claimed_origin = declaration_facts.countries.origin_country.to_evidence_fact()
        if declaration_facts.countries.dispatch_country is not None:
            origin_evidence.dispatch_country = declaration_facts.countries.dispatch_country.to_evidence_fact()
        if declaration_facts.transport.route_from is not None:
            transport_evidence.route_from = declaration_facts.transport.route_from.to_evidence_fact()
        if declaration_facts.transport.route_to is not None:
            transport_evidence.route_to = declaration_facts.transport.route_to.to_evidence_fact()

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

        Returns:
            Grouped declaration facts with source anchors and warnings.
        """

        bundle = DeclarationFactBundle()
        applied_language_codes = normalize_language_codes(language_codes or ["en"])
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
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
            )

        self._add_evidence_backed_declaration_facts(
            bundle,
            origin_evidence=origin_evidence,
            transport_evidence=transport_evidence,
            valuation_evidence=valuation_evidence,
        )
        bundle.goods.lines.extend(self._goods_declaration_lines_from_candidates(goods_candidates))
        return bundle

    def _extract_line_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
    ) -> None:
        """Populate declaration facts from one OCR line."""

        lowered = line.lower()
        invoice_number_value = self._invoice_number_from_line(line, language_codes)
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
                confidence=0.86,
                material=True,
            )
            if bundle.invoice.invoice_number is None:
                bundle.invoice.invoice_number = invoice_number_fact
            else:
                self._retain_invoice_number_alternative(
                    bundle,
                    invoice_number_fact,
                )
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
        self._extract_invoice_amount_facts(
            bundle,
            line,
            filename=filename,
            source_type=source_type,
            line_number=line_number,
            language_codes=language_codes,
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

    def _retain_invoice_number_alternative(
        self,
        bundle: DeclarationFactBundle,
        invoice_number_fact: DeclarationFact,
    ) -> None:
        """Retain additional invoice or proforma numbers for review.

        Args:
            bundle: Declaration fact bundle being populated.
            invoice_number_fact: Additional invoice-number fact from the source.

        Returns:
            None.
        """

        selected = bundle.invoice.invoice_number
        if selected is None:
            bundle.invoice.invoice_number = invoice_number_fact
            return

        selected_value = normalize_conflict_value(selected.key, selected.value)
        incoming_value = normalize_conflict_value(
            invoice_number_fact.key,
            invoice_number_fact.value,
        )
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

    def _extract_party_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
    ) -> None:
        """Extract party facts from labelled lines."""

        party_labels: tuple[tuple[PartyRoleName, str], ...] = (
            ("seller", "Seller"),
            ("buyer", "Buyer"),
            ("exporter", "Exporter"),
            ("importer", "Importer"),
            ("consignee", "Consignee"),
            ("shipper", "Shipper"),
            ("carrier", "Carrier"),
        )
        for attr, display_label in party_labels:
            if getattr(bundle.parties, attr) is not None:
                continue
            labels = party_aliases(language_codes, attr)
            value = self._extract_label_value(line, labels)
            if not value:
                continue
            setattr(
                bundle.parties,
                attr,
                self._make_declaration_fact(
                    key=f"party.{attr}",
                    category=DeclarationFactCategory.PARTY,
                    value=value,
                    label=display_label,
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                    confidence=0.74,
                    material=attr in {"seller", "buyer", "exporter", "importer"},
                    requires_confirmation=True,
                ),
            )

    def _extract_country_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
    ) -> None:
        """Extract country facts from labelled lines."""

        country_labels: tuple[tuple[str, tuple[str, ...], str], ...] = (
            (
                "origin_country",
                (
                    "country of origin",
                    "declared origin",
                    "claimed origin",
                    "preferential origin",
                    "origin country",
                    "държава на произход",
                    "страна на произход",
                ),
                "Origin country",
            ),
            (
                "dispatch_country",
                (
                    "country of dispatch",
                    "dispatch country",
                    "dispatch from",
                    "shipped from",
                    "exported from",
                    "държава на изпращане",
                    "страна на изпращане",
                ),
                "Dispatch country",
            ),
            (
                "destination_country",
                (
                    "destination country",
                    "destination",
                    "ship to country",
                    "държава на местоназначение",
                    "дестинация",
                ),
                "Destination country",
            ),
            ("seller_country", ("seller country",), "Seller country"),
            ("buyer_country", ("buyer country",), "Buyer country"),
        )
        for attr, labels, display_label in country_labels:
            if getattr(bundle.countries, attr) is not None:
                continue
            value = self._extract_country_line_value(line, labels)
            if not value:
                continue
            setattr(
                bundle.countries,
                attr,
                self._make_declaration_fact(
                    key=f"country.{attr}",
                    category=DeclarationFactCategory.COUNTRY,
                    value=value,
                    label=display_label,
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                    confidence=0.78,
                    material=attr in {"origin_country", "dispatch_country"},
                    requires_confirmation=True,
                ),
            )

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

        package_match = self._PACKAGE_RE.search(line)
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
                confidence=0.76,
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
                confidence=0.76,
                material=True,
                requires_confirmation=True,
            )

        weight_value = self._weight_value_from_line(line, language_codes)
        if weight_value is None:
            return
        key, amount, unit = weight_value
        if getattr(bundle.packages, key) is not None:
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
                confidence=0.78,
                material=True,
                requires_confirmation=True,
            ),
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

        route_from = self._route_line_value(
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
                confidence=0.76,
                material=True,
            )
        route_to = self._route_line_value(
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
                confidence=0.76,
                material=True,
            )
        carrier = self._extract_label_value(line, party_aliases(language_codes, "carrier"))
        if carrier and bundle.transport.carrier is None:
            bundle.transport.carrier = self._make_declaration_fact(
                key="transport.carrier",
                category=DeclarationFactCategory.TRANSPORT,
                value=carrier,
                label="Carrier",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=0.72,
                material=False,
            )
        container = self._CONTAINER_RE.search(line)
        if container and bundle.transport.container_number is None:
            bundle.transport.container_number = self._make_declaration_fact(
                key="transport.container_number",
                category=DeclarationFactCategory.TRANSPORT,
                value=container.group("value"),
                label="Container number",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=0.78,
                material=True,
                requires_confirmation=True,
            )
        mode = self._TRANSPORT_MODE_RE.search(line)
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
                confidence=0.64,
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
                confidence=0.74,
                material=True,
                requires_confirmation=True,
            )

    def _extract_invoice_amount_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
    ) -> None:
        """Extract invoice amount and currency facts."""

        if self._line_has_any_label(line, group_aliases(language_codes, "freight_signals")):
            return
        amount_text = self._amount_text_from_line(line)
        if not amount_text:
            return
        currency = self._currency_from_text(amount_text)
        if currency is None:
            return
        is_goods_value = self._line_has_any_label(
            line,
            [
                *group_aliases(language_codes, "goods_value_labels"),
                *line_item_aliases(language_codes, "unit_price"),
                *line_item_aliases(language_codes, "total_price"),
            ],
        )
        is_total = self._line_has_any_label(
            line,
            group_aliases(language_codes, "total_labels"),
        )
        if is_goods_value and bundle.invoice.goods_value is None:
            bundle.invoice.goods_value = self._make_declaration_fact(
                key="invoice.goods_value",
                category=DeclarationFactCategory.INVOICE,
                value=amount_text,
                label="Goods value",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=0.78,
                material=True,
                requires_confirmation=True,
            )
        if is_total and bundle.invoice.total_amount is None:
            bundle.invoice.total_amount = self._make_declaration_fact(
                key="invoice.total_amount",
                category=DeclarationFactCategory.INVOICE,
                value=amount_text,
                label="Invoice total amount",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=0.78,
                material=True,
                requires_confirmation=True,
            )
        if bundle.currencies.transaction_currency is None:
            bundle.currencies.transaction_currency = self._make_declaration_fact(
                key="currency.transaction_currency",
                category=DeclarationFactCategory.CURRENCY,
                value=currency,
                label="Transaction currency",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=0.84,
                material=True,
            )

    def _extract_incoterm_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
    ) -> None:
        """Extract incoterm and named place facts."""

        match = self._INCOTERM_RE.search(line)
        if not match or bundle.incoterms.incoterm is not None:
            return
        bundle.incoterms.incoterm = self._make_declaration_fact(
            key="incoterm.code",
            category=DeclarationFactCategory.INCOTERM,
            value=match.group("term").upper(),
            label="Incoterm",
            filename=filename,
            source_type=source_type,
            line=line,
            line_number=line_number,
            confidence=0.82,
            material=True,
            requires_confirmation=True,
        )
        place = (match.group("place") or "").strip(" ,.;:-")
        if place:
            bundle.incoterms.named_place = self._make_declaration_fact(
                key="incoterm.named_place",
                category=DeclarationFactCategory.INCOTERM,
                value=place,
                label="Incoterm named place",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=0.68,
                material=True,
                requires_confirmation=True,
            )

    def _extract_reference_number_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
    ) -> None:
        """Extract shipment, order, transport, and container references."""

        reference_labels: tuple[tuple[str, tuple[str, ...], str], ...] = (
            ("order_number", ("order number", "order no", "auftragsnr"), "Order number"),
            (
                "shipment_reference",
                ("shipment reference", "shipping reference", "consignment"),
                "Shipment reference",
            ),
            (
                "transport_reference",
                ("bill of lading", "bl no", "awb", "cmr", "transport reference"),
                "Transport reference",
            ),
        )
        for attr, labels, display_label in reference_labels:
            if getattr(bundle.reference_numbers, attr) is not None:
                continue
            value = self._extract_label_value(line, labels)
            if not value:
                continue
            fact = self._make_declaration_fact(
                key=f"reference.{attr}",
                category=DeclarationFactCategory.REFERENCE_NUMBER,
                value=value,
                label=display_label,
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=0.76,
                material=True,
                requires_confirmation=True,
            )
            setattr(bundle.reference_numbers, attr, fact)
            if attr == "shipment_reference" and bundle.shipment.shipment_reference is None:
                bundle.shipment.shipment_reference = self._copy_fact_for_group(
                    fact,
                    key="shipment.shipment_reference",
                    category=DeclarationFactCategory.SHIPMENT,
                )
        if bundle.transport.container_number and bundle.reference_numbers.container_number is None:
            bundle.reference_numbers.container_number = self._copy_fact_for_group(
                bundle.transport.container_number,
                key="reference.container_number",
                category=DeclarationFactCategory.REFERENCE_NUMBER,
            )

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
            currency = self._currency_from_text(str(freight_fact.value)) or "EUR"
            bundle.currencies.freight_currency = self._fact_to_declaration_fact(
                freight_fact,
                key="currency.freight_currency",
                category=DeclarationFactCategory.CURRENCY,
                label="Freight currency",
                value=currency,
            )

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
                    confidence=0.68,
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
                    confidence=0.68,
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
                    confidence=0.68,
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
                    confidence=0.66,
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
                    confidence=0.7,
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
                confidence=0.7,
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
                    source_document_type=candidate.source_document_type,
                    confidence=candidate.confidence,
                )
            )
        return lines

    def _merge_declaration_facts(
        self,
        bundles: list[DocumentBundle],
    ) -> DeclarationFactBundle:
        """Merge declaration facts from document-level bundles."""

        merged = DeclarationFactBundle()
        source_types_by_document = {
            record.filename: record.document_type for bundle in bundles for record in bundle.documents
        }
        declarations = [bundle.declaration_facts for bundle in bundles]
        for target_name in (
            "shipment",
            "parties",
            "packages",
            "transport",
            "invoice",
            "currencies",
            "incoterms",
            "countries",
            "reference_numbers",
        ):
            self._merge_fact_group_with_policy(
                merged,
                getattr(merged, target_name),
                [getattr(declaration, target_name) for declaration in declarations],
                source_types_by_document,
            )

        for bundle in bundles:
            declaration = bundle.declaration_facts
            merged.goods.lines.extend(line.model_copy(deep=True) for line in declaration.goods.lines)
            existing_alternative_keys = {self._declaration_fact_dedup_key(fact) for fact in merged.alternatives}
            for fact in declaration.alternatives:
                key = self._declaration_fact_dedup_key(fact)
                if key in existing_alternative_keys:
                    continue
                merged.alternatives.append(fact.model_copy(deep=True))
                existing_alternative_keys.add(key)
            merged.conflicts.extend(conflict.model_copy(deep=True) for conflict in declaration.conflicts)

        self._attach_declaration_conflicts(merged, merged.conflicts)
        return merged

    @staticmethod
    def _declaration_fact_dedup_key(fact: DeclarationFact) -> tuple[str, str, str]:
        """Return a set-backed deduplication key for declaration alternatives."""

        normalized = normalize_conflict_value(fact.key, fact.value)
        source = fact.anchors[0].source_document if fact.anchors else ""
        return fact.key, f"{normalized.kind}:{normalized.key}", source

    def _merge_fact_group_with_policy(
        self,
        declaration_bundle: DeclarationFactBundle,
        target: object,
        sources: Sequence[object],
        source_types_by_document: dict[str, DocumentType],
    ) -> None:
        """Merge one declaration fact group with source-priority policy."""

        for field_name in type(target).model_fields:
            candidates = [incoming for source in sources if (incoming := getattr(source, field_name)) is not None]
            if not candidates:
                continue
            field_key = candidates[0].key
            result = merge_declaration_fact_candidates(
                field_key,
                candidates,
                source_types_by_document,
            )
            if result.selected_fact is not None:
                setattr(target, field_name, result.selected_fact)
            declaration_bundle.alternatives.extend(fact.model_copy(deep=True) for fact in result.rejected_alternatives)
            if result.conflict is not None:
                declaration_bundle.conflicts.append(result.conflict)

    def _merge_fact_group(self, target: object, source: object) -> None:
        """Copy first available facts from source group into target group."""

        for field_name in type(target).model_fields:
            current = getattr(target, field_name)
            incoming = getattr(source, field_name)
            if current is None and incoming is not None:
                setattr(target, field_name, incoming.model_copy(deep=True))

    def _detect_declaration_fact_conflicts(
        self,
        facts: list[DeclarationFact],
    ) -> list[EvidenceConflict]:
        """Find conflicting values for the same declaration fact key."""

        by_key: dict[str, list[DeclarationFact]] = {}
        for fact in facts:
            by_key.setdefault(fact.key, []).append(fact)

        conflicts: list[EvidenceConflict] = []
        for key, key_facts in by_key.items():
            values: dict[str, list[DeclarationFact]] = {}
            missing_facts: list[DeclarationFact] = []
            for fact in key_facts:
                normalized = normalize_conflict_value(key, fact.value)
                if normalized.is_missing:
                    missing_facts.append(fact)
                    continue
                values.setdefault(f"{normalized.kind}:{normalized.key}", []).append(fact)
            has_missing_disagreement = bool(missing_facts) and bool(values) and any(fact.material for fact in key_facts)
            if len(values) <= 1 and not has_missing_disagreement:
                continue
            display_values = []
            seen_display_values: set[str] = set()
            if has_missing_disagreement:
                display_values.append("<missing>")
                seen_display_values.add("<missing>")
            for group in values.values():
                value = str(group[0].value)
                if value in seen_display_values:
                    continue
                display_values.append(value)
                seen_display_values.add(value)
            provenance = [anchor.to_provenance() for fact in key_facts for anchor in fact.anchors]
            source_values = self._source_value_summary_for_facts(key_facts)
            conflict_kind = "missing_data_disagreement" if has_missing_disagreement else "value_disagreement"
            conflicts.append(
                EvidenceConflict(
                    field_key=key,
                    values=display_values,
                    explanation=(
                        f"{conflict_kind}: conflicting declaration values were extracted for {key}: {source_values}."
                    ),
                    provenance=provenance,
                )
            )
        return conflicts

    @staticmethod
    def _source_value_summary_for_facts(facts: list[DeclarationFact]) -> str:
        """Return source filenames paired with declaration fact values."""

        parts: list[str] = []
        seen: set[tuple[str, str]] = set()
        for fact in facts:
            source = fact.anchors[0].source_document if fact.anchors else "unknown source"
            value = "<missing>" if is_missing_value(fact.value) else str(fact.value)
            key = (source, value)
            if key in seen:
                continue
            seen.add(key)
            parts.append(f"{source}: {value}")
        return "; ".join(parts)

    def _attach_declaration_conflicts(
        self,
        bundle: DeclarationFactBundle,
        conflicts: list[EvidenceConflict],
    ) -> None:
        """Attach conflict explanations to retained declaration facts."""

        if not conflicts:
            return
        by_key = {conflict.field_key: conflict for conflict in conflicts}
        for fact in bundle.all_facts():
            conflict = by_key.get(fact.key)
            if conflict and conflict.explanation not in fact.contradictions:
                fact.contradictions.append(conflict.explanation)

    def _attach_missing_source_warnings(
        self,
        bundle: DeclarationFactBundle,
        *,
        document_record: DocumentRecord | None = None,
        document_records: list[DocumentRecord] | None = None,
        primary_record: DocumentRecord | None = None,
    ) -> None:
        """Attach post-merge missing-source warnings to material goods facts."""

        if not bundle.goods.lines:
            return
        warnings: list[DeclarationMissingSourceWarning] = []
        has_goods_value = bundle.invoice.goods_value is not None or any(
            line.value is not None for line in bundle.goods.lines
        )
        if not has_goods_value:
            warnings.append(
                DeclarationMissingSourceWarning(
                    field_key="invoice.goods_value",
                    message="Commercial invoice goods value has not been sourced.",
                    expected_sources=[DocumentType.COMMERCIAL_INVOICE],
                    related_fact_keys=["goods.description"],
                )
            )
        has_origin = bundle.countries.origin_country is not None or any(
            line.origin_country is not None for line in bundle.goods.lines
        )
        if not has_origin:
            warnings.append(
                DeclarationMissingSourceWarning(
                    field_key="country.origin_country",
                    message="Country of origin has not been sourced for the goods.",
                    expected_sources=[
                        DocumentType.COMMERCIAL_INVOICE,
                        DocumentType.PROOF_OF_ORIGIN,
                    ],
                    related_fact_keys=["goods.description"],
                )
            )
        if bundle.packages.package_count is None:
            warnings.append(
                DeclarationMissingSourceWarning(
                    field_key="package.package_count",
                    message="Package count or packing evidence has not been sourced.",
                    expected_sources=[DocumentType.PACKING_LIST],
                    related_fact_keys=["goods.description"],
                )
            )
        records = document_records or ([document_record] if document_record else [])
        effective_primary = primary_record or next(
            (record for record in records if record.role == DocumentRole.PRIMARY_GOODS_INVOICE),
            None,
        )
        if effective_primary is None:
            warnings.append(
                DeclarationMissingSourceWarning(
                    field_key="document.primary_goods_document",
                    message="Goods were extracted from a supporting document rather than the primary commercial invoice.",
                    expected_sources=[DocumentType.COMMERCIAL_INVOICE],
                    severity="review_required",
                    related_fact_keys=["goods.description"],
                )
            )
        if not warnings:
            return
        bundle.missing_source_warnings.extend(warnings)
        for line in bundle.goods.lines:
            for fact in line.facts():
                if fact.material:
                    fact.missing_source_warnings.extend(warning.model_copy(deep=True) for warning in warnings)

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
        """Append a reviewer note if it is not already present.

        Args:
            existing: Existing notes text.
            note: Note to append.

        Returns:
            Combined notes text.
        """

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

        provenance = candidate.provenance[0] if candidate.provenance else EvidenceProvenance()
        return DeclarationFact(
            key=key,
            category=category,
            value=value,
            label=label,
            confidence=confidence if confidence is not None else candidate.confidence,
            anchors=[self._anchor_from_provenance(provenance)],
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
        return match.group(0).strip(" ,.;:-") if match else value[:80]

    def _weight_value_from_line(
        self,
        line: str,
        language_codes: list[str],
    ) -> tuple[str, str, str] | None:
        """Extract package weight key, amount, and unit from one line."""

        weight_match = self._WEIGHT_RE.search(line)
        if weight_match:
            label = weight_match.group("label").casefold()
            key = "gross_weight" if any(term in label for term in ("gross", "brutto", "bruto")) else "net_weight"
            return key, weight_match.group("amount"), weight_match.group("unit")

        if not self._line_has_any_label(
            line,
            group_aliases(language_codes, "weight_labels"),
        ):
            return None
        amount_match = re.search(
            r"(?P<amount>\d+(?:[.,]\d+)?)\s*"
            r"(?P<unit>kg|kgs|kilograms?|t|tonnes?)\b",
            line,
            re.IGNORECASE,
        )
        if not amount_match:
            return None
        lower = line.casefold()
        gross_aliases = line_item_aliases(language_codes, "gross_weight")
        net_aliases = line_item_aliases(language_codes, "net_weight")
        if any(alias.casefold() in lower for alias in gross_aliases):
            key = "gross_weight"
        elif any(alias.casefold() in lower for alias in net_aliases):
            key = "net_weight"
        else:
            key = "gross_weight"
        return key, amount_match.group("amount"), amount_match.group("unit")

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

    def _post_merge_missing_information(
        self,
        bundle: DeclarationFactBundle,
        *,
        merged_goods: list[GoodsLineCandidate],
        primary_record: DocumentRecord | None,
    ) -> list[str]:
        """Evaluate bundle-level missing information after source merging.

        Args:
            bundle: Merged declaration facts.
            merged_goods: Merged goods candidates.
            primary_record: Selected primary commercial invoice, if any.

        Returns:
            Missing-information keys for the whole document bundle.
        """

        missing: list[str] = []
        has_goods_value = bundle.invoice.goods_value is not None or any(
            line.value is not None for line in bundle.goods.lines
        )
        if merged_goods and (primary_record is None or not has_goods_value):
            missing.append("commercial_invoice_value")
        return missing

    def _merge_missing_information(
        self,
        bundles: list[DocumentBundle],
    ) -> list[str]:
        """Merge missing-information keys preserving first-seen order."""

        missing: list[str] = []
        seen: set[str] = set()
        for bundle in bundles:
            for item in bundle.missing_information:
                if item not in seen:
                    missing.append(item)
                    seen.add(item)
        return missing

    def _detect_document_conflicts(
        self,
        records: list[DocumentRecord],
        primary_record: DocumentRecord | None,
        all_goods: list[GoodsLineCandidate],
        merged_goods: list[GoodsLineCandidate],
    ) -> list[EvidenceConflict]:
        """Detect shipment-level document contradictions or review risks."""

        conflicts: list[EvidenceConflict] = []
        commercial_records = [record for record in records if record.role == DocumentRole.PRIMARY_GOODS_INVOICE]
        if len(commercial_records) > 1:
            conflicts.append(
                EvidenceConflict(
                    field_key="document.primary_goods_document",
                    values=[record.filename for record in commercial_records],
                    explanation="Multiple commercial invoices were detected.",
                )
            )
        support_goods = [
            candidate for candidate in all_goods if candidate.source_document_type != DocumentType.COMMERCIAL_INVOICE
        ]
        commercial_goods = {
            candidate.description.casefold()
            for candidate in all_goods
            if candidate.source_document_type == DocumentType.COMMERCIAL_INVOICE
        }
        unmatched_support_goods = [
            candidate.description
            for candidate in support_goods
            if candidate.description.casefold() not in commercial_goods
        ]
        if primary_record and unmatched_support_goods:
            conflicts.append(
                EvidenceConflict(
                    field_key="goods.description",
                    values=unmatched_support_goods,
                    explanation=("Supporting documents mention goods not matched to the commercial invoice."),
                )
            )
        if not primary_record and merged_goods:
            conflicts.append(
                EvidenceConflict(
                    field_key="document.primary_goods_document",
                    values=[candidate.description for candidate in merged_goods],
                    explanation=("Goods were detected, but no commercial goods invoice was identified."),
                )
            )
        return conflicts

    def _build_document_links(
        self,
        records: list[DocumentRecord],
        primary_record: DocumentRecord | None,
    ) -> list[DocumentLink]:
        """Build simple supporting-document links to the primary document."""

        if primary_record is None:
            return []
        links: list[DocumentLink] = []
        for record in records:
            if record.filename == primary_record.filename:
                continue
            links.append(
                DocumentLink(
                    source_filename=record.filename,
                    target_filename=primary_record.filename,
                    relation="supports_primary_goods_document",
                    confidence=min(record.confidence, primary_record.confidence),
                    evidence=record.provenance,
                )
            )
        return links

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
        packing_match = match_any_signal(
            "\n".join(normalized_text.splitlines()[:6]),
            group_aliases(language_codes, "packing_list_signals"),
        )
        has_product = self._line_has_any_label(
            normalized_text,
            line_item_aliases(language_codes, "description"),
        ) or (self._has_line_item_table_signal(normalized_text, language_codes))
        has_commercial_invoice = commercial_score >= 5 or (commercial_score >= 4 and has_product)
        bill_match = match_trade_token(
            normalized_text,
            group_aliases(language_codes, "bill_of_lading_signals"),
        )
        has_bill_of_lading = bill_match is not None
        cmr_match = match_trade_token(
            normalized_text,
            group_aliases(language_codes, "cmr_signals"),
        )
        has_cmr = cmr_match is not None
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
        origin_match = match_any_signal(
            normalized_text,
            group_aliases(language_codes, "proof_of_origin_signals"),
        )
        has_origin_proof = origin_match is not None
        has_technical_sheet = any(
            signal in lower_text
            for signal in (
                "technical data sheet",
                "technical sheet",
                "material specification",
                "product specification",
            )
        )

        if has_supplier_declaration:
            document_type = DocumentType.SUPPLIER_DECLARATION
            role = DocumentRole.SUPPORTING_ORIGIN
            confidence = 0.82
            title = "Supplier declaration"
            matched_alias = supplier_match.alias if supplier_match else None
            matched_span = (supplier_match.start, supplier_match.end) if supplier_match else None
        elif has_origin_proof:
            document_type = DocumentType.PROOF_OF_ORIGIN
            role = DocumentRole.SUPPORTING_ORIGIN
            confidence = 0.82
            title = "Proof of origin"
            matched_alias = origin_match.alias if origin_match else None
            matched_span = (origin_match.start, origin_match.end) if origin_match else None
        elif has_bill_of_lading:
            document_type = DocumentType.BILL_OF_LADING
            role = DocumentRole.SUPPORTING_TRANSPORT
            confidence = 0.86
            title = "Bill of lading"
            matched_alias = bill_match.alias if bill_match else None
            matched_span = (bill_match.start, bill_match.end) if bill_match else None
        elif has_cmr:
            document_type = DocumentType.CMR
            role = DocumentRole.SUPPORTING_TRANSPORT
            confidence = 0.86
            title = "CMR"
            matched_alias = cmr_match.alias if cmr_match else None
            matched_span = (cmr_match.start, cmr_match.end) if cmr_match else None
        elif has_air_waybill:
            document_type = DocumentType.AIR_WAYBILL
            role = DocumentRole.SUPPORTING_TRANSPORT
            confidence = 0.84
            title = "Air waybill"
            matched_alias = awb_match.alias if awb_match else None
            matched_span = (awb_match.start, awb_match.end) if awb_match else None
        elif packing_match and (invoice_heading_match is None or packing_match.start < invoice_heading_match.start):
            document_type = DocumentType.PACKING_LIST
            role = DocumentRole.SUPPORTING_PACKING
            confidence = 0.82
            title = "Packing list"
            matched_alias = packing_match.alias
            matched_span = (packing_match.start, packing_match.end)
        elif has_freight and (
            has_route or has_vehicle or "transport invoice" in lower_text or "freight invoice" in lower_text
        ):
            document_type = DocumentType.FREIGHT_INVOICE
            role = DocumentRole.SUPPORTING_TRANSPORT
            confidence = 0.9 if has_product else 0.82
            title = "Freight invoice"
            matched_alias = freight_match.alias if freight_match else None
            matched_span = (freight_match.start, freight_match.end) if freight_match else None
        elif has_commercial_invoice:
            document_type = DocumentType.COMMERCIAL_INVOICE
            role = DocumentRole.PRIMARY_GOODS_INVOICE
            confidence = min(0.92, 0.68 + (commercial_score * 0.03))
            title = "Commercial invoice"
            matched_alias = "commercial invoice signals"
            matched_span = None
        elif packing_match:
            document_type = DocumentType.PACKING_LIST
            role = DocumentRole.SUPPORTING_PACKING
            confidence = 0.8
            title = "Packing list"
            matched_alias = packing_match.alias
            matched_span = (packing_match.start, packing_match.end)
        elif has_bom:
            document_type = DocumentType.BILL_OF_MATERIALS
            role = DocumentRole.SUPPORTING_GOODS_DETAIL
            confidence = 0.8
            title = "Bill of materials"
            matched_alias = bom_match.alias if bom_match else None
            matched_span = (bom_match.start, bom_match.end) if bom_match else None
        elif has_technical_sheet:
            document_type = DocumentType.TECHNICAL_SHEET
            role = DocumentRole.SUPPORTING_GOODS_DETAIL
            confidence = 0.74
            title = "Technical sheet"
            matched_alias = "technical sheet"
            matched_span = None
        elif "certificate" in lower_text:
            document_type = DocumentType.CERTIFICATE
            role = DocumentRole.UNKNOWN
            confidence = 0.64
            title = "Certificate"
            matched_alias = "certificate"
            matched_span = None
        else:
            document_type = DocumentType.UNKNOWN
            role = DocumentRole.UNKNOWN
            confidence = 0.45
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
        if document_type in {
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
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
            detected_languages=[language.language for language in language_context.detected_languages],
            language_confidence=language_context.language_confidence,
            applied_language_packs=list(language_codes),
            matched_alias=matched_alias,
            matched_alias_span=matched_span,
        )

    def _extract_freight_amounts(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_codes: list[str] | None = None,
    ) -> list[EvidenceFact]:
        """Extract currency amounts as freight facts from freight-like lines."""

        facts: list[EvidenceFact] = []
        seen: set[str] = set()
        applied_language_codes = normalize_language_codes(language_codes or ["en"])
        freight_aliases = group_aliases(applied_language_codes, "freight_signals")
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            if not self._line_has_any_label(line, freight_aliases):
                continue
            for match in self._CURRENCY_RE.finditer(line):
                amount = f"{match.group('amount')} {self._normalize_currency_token(match.group('currency'))}"
                if amount in seen:
                    continue
                seen.add(amount)
                facts.append(
                    EvidenceFact(
                        key="valuation.freight_amount",
                        value=amount,
                        label="Freight amount",
                        confidence=0.82,
                        provenance=[
                            EvidenceProvenance(
                                source_document=filename,
                                source_type=source_type,
                                field_path="valuation.freight_amount",
                                excerpt=line.strip(),
                                line_number=line_number,
                                confidence=0.82,
                            )
                        ],
                        material=True,
                        requires_confirmation=True,
                        notes="Freight amount separated from commercial goods value.",
                    )
                )
        return facts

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
                if self._is_line_item_header_tail(product_tail, applied_language_codes):
                    continue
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
                confidence=0.84 if document_type == DocumentType.COMMERCIAL_INVOICE else 0.72,
            )
        return candidates

    def _is_line_item_header_tail(
        self,
        text: str,
        language_codes: list[str],
    ) -> bool:
        """Return whether a product-label tail is only table header text."""

        lowered = text.casefold()
        header_terms = {
            "vin",
            "vehicle identification number",
            "year",
            "make",
            "model",
            "amount",
            "година",
            "марка",
            "модел",
            "сума",
            "рама",
            "шаси",
        }
        for header_name in ("quantity", "unit_price", "total_price"):
            header_terms.update(alias.casefold() for alias in line_item_aliases(language_codes, header_name))
        matches = sum(1 for term in header_terms if term and term in lowered)
        has_value = self._amount_text_from_line(text) is not None
        return matches >= 2 and not has_value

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
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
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
                            confidence=0.84,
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
                        confidence=0.78,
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
                    confidence=0.8,
                    material=True,
                    requires_confirmation=True,
                    notes="Supplier declaration wording found in supporting document.",
                )

            if evidence.claimed_origin is None:
                origin_value = self._extract_country_line_value(
                    stripped,
                    (
                        "country of origin",
                        "declared origin",
                        "claimed origin",
                        "preferential origin",
                        "origin country",
                        "държава на произход",
                        "страна на произход",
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
                        confidence=0.78,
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
                        confidence=0.76,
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
                            confidence=0.74,
                            material=True,
                            requires_confirmation=True,
                            notes="BOM or input material line found in OCR text.",
                        )
                    )

        return evidence

    def _extract_transport_evidence(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        freight_facts: list[EvidenceFact],
        language_codes: list[str] | None = None,
    ) -> TransportEvidence:
        """Extract route and direct-transport evidence from OCR text."""

        evidence = TransportEvidence(freight_amounts=list(freight_facts))
        applied_language_codes = normalize_language_codes(language_codes or ["en"])
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            stripped = line.strip()
            if not stripped:
                continue
            route_from = self._route_line_value(
                stripped,
                tuple(self._route_aliases_for_direction(applied_language_codes, "from")),
            )
            if route_from and evidence.route_from is None:
                evidence.route_from = self._make_fact(
                    key="transport.route_from",
                    value=route_from,
                    label="Route from",
                    filename=filename,
                    source_type=source_type,
                    line=stripped,
                    line_number=line_number,
                    confidence=0.76,
                    material=False,
                    notes="Route origin found in OCR text.",
                )
            route_to = self._route_line_value(
                stripped,
                tuple(self._route_aliases_for_direction(applied_language_codes, "to")),
            )
            if route_to and evidence.route_to is None:
                evidence.route_to = self._make_fact(
                    key="transport.route_to",
                    value=route_to,
                    label="Route to",
                    filename=filename,
                    source_type=source_type,
                    line=stripped,
                    line_number=line_number,
                    confidence=0.76,
                    material=False,
                    notes="Route destination found in OCR text.",
                )
            if self._DIRECT_TRANSPORT_RE.search(stripped):
                evidence.direct_transport_hints.append(
                    self._make_fact(
                        key="origin.direct_transport",
                        value=stripped[:240],
                        label="Direct transport evidence",
                        filename=filename,
                        source_type=source_type,
                        line=stripped,
                        line_number=line_number,
                        confidence=0.74,
                        material=True,
                        requires_confirmation=True,
                        notes="Direct transport or non-alteration wording found.",
                    )
                )
        return evidence

    def _vehicle_goods_candidate_from_line(
        self,
        line: str,
    ) -> tuple[str, float | None] | None:
        """Extract a vehicle goods candidate from an invoice table row."""

        stripped = re.sub(r"\s+", " ", line).strip()
        vin_match = self._VIN_RE.search(stripped)
        if not vin_match:
            return None

        year_match = self._vehicle_year_match(stripped, vin_match.span())
        amount_match = self._vehicle_amount_match(
            stripped,
            ignored_spans=[
                vin_match.span(),
                year_match.span() if year_match else None,
            ],
        )
        working = stripped
        removal_spans = [vin_match.span()]
        if year_match is not None:
            removal_spans.append(year_match.span())
        if amount_match is not None:
            removal_spans.append(amount_match.span())
        for start, end in sorted(removal_spans, reverse=True):
            working = f"{working[:start]} {working[end:]}"
        working = re.sub(r"^\s*\d+\s+", " ", working)
        working = self._CURRENCY_CODE_RE.sub(" ", working)
        working = re.sub(
            r"\b(?:vin|vehicle\s+identification\s+number|year|make|model|"
            r"details?|amount|сума|година|марка|модел|вин|рама|шаси)\b",
            " ",
            working,
            flags=re.IGNORECASE,
        )
        description_tail = re.sub(r"\s+", " ", working).strip(" ,.;:-")
        description_tail = self._clean_product_description(description_tail)
        if description_tail is None:
            return None

        year = year_match.group(0) if year_match else None
        if year:
            tokens = description_tail.split()
            if year not in tokens:
                if len(tokens) >= 2:
                    description = " ".join([tokens[0], tokens[1], year, *tokens[2:]])
                else:
                    description = f"{description_tail} {year}"
            else:
                description = description_tail
        else:
            description = description_tail
        value = self._parse_decimal_amount(amount_match.group(0)) if amount_match is not None else None
        return description, value

    def _vehicle_year_match(
        self,
        line: str,
        vin_span: tuple[int, int],
    ) -> re.Match[str] | None:
        """Return a model year match that is outside the VIN span."""

        for match in re.finditer(r"\b(?:19|20)\d{2}\b", line):
            if self._spans_overlap(match.span(), vin_span):
                continue
            return match
        return None

    def _vehicle_amount_match(
        self,
        line: str,
        *,
        ignored_spans: list[tuple[int, int] | None],
    ) -> re.Match[str] | None:
        """Return the rightmost vehicle amount outside VIN/year spans."""

        ignored = [span for span in ignored_spans if span is not None]
        candidates: list[re.Match[str]] = []
        for match in re.finditer(self._AMOUNT_PATTERN, line):
            span = match.span()
            if span[0] == 0 and re.fullmatch(r"\d+", match.group(0)):
                continue
            if any(self._spans_overlap(span, ignored_span) for ignored_span in ignored):
                continue
            parsed = self._parse_decimal_amount(match.group(0))
            if parsed is None:
                continue
            candidates.append(match)
        return candidates[-1] if candidates else None

    @staticmethod
    def _spans_overlap(left: tuple[int, int], right: tuple[int, int]) -> bool:
        """Return whether two string spans overlap."""

        return left[0] < right[1] and right[0] < left[1]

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

        normalized = value.strip().replace(" ", "")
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

        try:
            return float(normalized)
        except ValueError:
            return None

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

    def _extract_country_line_value(
        self,
        line: str,
        labels: Sequence[str],
    ) -> str | None:
        """Extract a country-like value following one of the labels."""

        for label in labels:
            pattern = re.compile(
                rf"\b{re.escape(label)}\b\s*[:\-]?\s*(?P<value>.+)$",
                re.IGNORECASE,
            )
            match = pattern.search(line)
            if not match:
                continue
            value = match.group("value")
            value = re.split(
                r"\b(?:invoice|certificate|statement|declaration|hs|cn|taric|date|no\.?)\b",
                value,
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0]
            value = self._COUNTRY_VALUE_RE.search(value)
            if value:
                return value.group(1).strip(" ,.;:-")
        return None

    def _route_line_value(self, line: str, labels: tuple[str, ...]) -> str | None:
        """Extract route endpoint from a route-labelled line."""

        for label in labels:
            pattern = re.compile(
                rf"^\s*{re.escape(label)}\s*[:#-]\s*(?P<value>.+)$",
                re.IGNORECASE,
            )
            match = pattern.search(line)
            if match:
                value = re.sub(r"\s+", " ", match.group("value")).strip(" ,.;:-")
                return value[:160] if value else None
        return None

    def _route_aliases_for_direction(
        self,
        language_codes: list[str],
        direction: str,
    ) -> list[str]:
        """Return dictionary-backed route labels for origin or destination."""

        from_aliases = (
            "from",
            "von",
            "от",
            "de",
            "da",
            "desde",
            "de la",
            "od",
            "tól",
            "από",
        )
        to_aliases = (
            "to",
            "nach",
            "до",
            "à",
            "a",
            "către",
            "do",
            "ig",
            "προς",
        )
        wanted = from_aliases if direction == "from" else to_aliases
        wanted_keys = {value.casefold() for value in wanted}
        aliases = [alias for alias in group_aliases(language_codes, "route_signals") if alias.casefold() in wanted_keys]
        aliases.extend(wanted)
        return list(dict.fromkeys(aliases))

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

    def _first_currency(self, normalized_text: str) -> str:
        """Return first detected currency, defaulting to EUR."""

        return self._currency_from_text(normalized_text) or "EUR"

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

    def _first_currency_line(self, normalized_text: str) -> str | None:
        """Return the first line with a safe currency signal."""

        for line in normalized_text.splitlines():
            if self._amount_text_from_line(line):
                return line.strip()[:240]
            match = self._CURRENCY_CODE_RE.search(line)
            if match and self._normalize_unpaired_currency_token(match.group("currency")):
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
