"""Deterministic document reconciliation for batch ingestion.

This module is the first constrained "document investigator" layer. It does not
make customs decisions; it prepares typed, cited evidence for the existing
classification, origin, and valuation engines.
"""

import html
import hashlib
import re

from customs_assistant.batch.document_intelligence.models import (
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
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)


class DocumentReconciler:
    """Reconcile OCR text into a typed document evidence bundle."""

    _CURRENCY_RE = re.compile(
        r"(?P<amount>\d{1,3}(?:[.\s]\d{3})*(?:,\d{2})?|\d+(?:[.,]\d{2})?)\s*"
        r"(?P<currency>EUR|USD|GBP|BGN|CHF|TRY)\b",
        re.IGNORECASE,
    )
    _PRODUCT_LABEL_RE = re.compile(r"\b(?:produkt|product)\b", re.IGNORECASE)
    _HS_CODE_RE = re.compile(r"\b(?:HS|CN|TARIC)\s*(?:code)?\s*[:#-]?\s*(\d{4}(?:[.\s]?\d{2}){0,3})\b", re.IGNORECASE)
    _BOM_LINE_RE = re.compile(
        r"\b(?:component|input|material|bom)\b\s*[:\-]?\s*(?P<text>.+)",
        re.IGNORECASE,
    )
    _PRODUCT_TAIL_RE = re.compile(
        r"\b(?:produkt|product)\b\s*[:\-]?\s*(?P<description>.+)",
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
    ) -> DocumentBundle:
        """Build a document bundle from OCR or user-verified text.

        Args:
            text_content: OCR or manually verified document text.
            filename: Source filename shown in provenance.
            source_type: Source label, such as ocr_verified or mistral_ocr.

        Returns:
            Reconciled document bundle with evidence and review requests.
        """

        normalized_text = self.normalize_text(text_content)
        document_record = self._classify_document(
            normalized_text,
            filename=filename,
            source_type=source_type,
        )
        freight_facts = self._extract_freight_amounts(
            normalized_text,
            filename=filename,
            source_type=source_type,
        )
        goods_candidates = self._extract_goods_candidates(
            normalized_text,
            document_type=document_record.document_type,
            filename=filename,
            source_type=source_type,
        )
        origin_evidence = self._extract_origin_evidence(
            normalized_text,
            filename=filename,
            source_type=source_type,
        )
        transport_evidence = self._extract_transport_evidence(
            normalized_text,
            filename=filename,
            source_type=source_type,
            freight_facts=freight_facts,
        )

        valuation_evidence = ValuationEvidence(freight_amounts=freight_facts)
        missing_information: list[str] = []
        confirmations: list[ConfirmationRequest] = []

        if (
            document_record.role != DocumentRole.PRIMARY_GOODS_INVOICE
            and goods_candidates
        ):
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
                        "The uploaded document appears to be a freight/transport "
                        "document, not the commercial invoice."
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
            )
            for document in documents
            if document.text.strip()
        ]
        if not child_bundles:
            return DocumentBundle(bundle_id=self._bundle_id([]))

        document_records = [
            record for bundle in child_bundles for record in bundle.documents
        ]
        primary_record = self._select_primary_document(document_records, documents)
        supporting_documents = [
            record.filename
            for record in document_records
            if primary_record is None or record.filename != primary_record.filename
        ]
        all_goods = [
            candidate for bundle in child_bundles for candidate in bundle.goods_candidates
        ]
        merged_goods = self._merge_goods_candidates(all_goods)
        valuation_evidence = self._merge_valuation_evidence(child_bundles)
        origin_evidence = self._merge_origin_evidence(child_bundles)
        transport_evidence = self._merge_transport_evidence(child_bundles)
        missing_information = self._merge_missing_information(child_bundles)
        conflicts = self._detect_document_conflicts(
            document_records,
            primary_record,
            all_goods,
            merged_goods,
        )
        document_links = self._build_document_links(document_records, primary_record)

        if primary_record is None and merged_goods and "commercial_invoice_value" not in missing_information:
            missing_information.append("commercial_invoice_value")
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
            missing_information=missing_information,
            conflicts=conflicts,
            confirmation_requests=[
                confirmation
                for bundle in child_bundles
                for confirmation in bundle.confirmation_requests
            ],
        )

    def normalize_text(self, text_content: str) -> str:
        """Normalize OCR HTML/markdown into line-oriented plain text.

        Args:
            text_content: OCR text, potentially including HTML table tags.

        Returns:
            Plain text with row/line boundaries preserved.
        """

        text = re.sub(r"(?i)<br\s*/?>", "\n", text_content)
        text = re.sub(r"(?i)</tr\s*>", "\n", text)
        text = re.sub(r"(?i)</td\s*>", " ", text)
        text = re.sub(r"(?i)<[^>]+>", " ", text)
        text = html.unescape(text).replace("\xa0", " ")
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n\s+", "\n", text)
        return text.strip()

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

        commercial = [
            record
            for record in records
            if record.role == DocumentRole.PRIMARY_GOODS_INVOICE
        ]
        if len(commercial) == 1:
            return commercial[0]
        if len(commercial) > 1:
            primary_names = {
                document.filename for document in inputs if document.is_primary
            }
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
                for missing in candidate.missing_information:
                    if missing not in merged[key].missing_information:
                        merged[key].missing_information.append(missing)
        return list(merged.values())

    def _merge_valuation_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> ValuationEvidence:
        """Merge valuation evidence from document-level bundles."""

        evidence = ValuationEvidence()
        for bundle in bundles:
            if evidence.goods_value is None and bundle.valuation_evidence.goods_value:
                evidence.goods_value = bundle.valuation_evidence.goods_value
            if evidence.incoterm is None and bundle.valuation_evidence.incoterm:
                evidence.incoterm = bundle.valuation_evidence.incoterm
            evidence.freight_amounts.extend(bundle.valuation_evidence.freight_amounts)
            evidence.insurance_amounts.extend(bundle.valuation_evidence.insurance_amounts)
            for missing in bundle.valuation_evidence.missing_fields:
                if missing not in evidence.missing_fields:
                    evidence.missing_fields.append(missing)
        return evidence

    def _merge_origin_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> DocumentOriginEvidence:
        """Merge origin evidence from document-level bundles."""

        evidence = DocumentOriginEvidence()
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
                if missing not in evidence.missing_fields:
                    evidence.missing_fields.append(missing)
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

    def _merge_missing_information(
        self,
        bundles: list[DocumentBundle],
    ) -> list[str]:
        """Merge missing-information keys preserving first-seen order."""

        missing: list[str] = []
        for bundle in bundles:
            for item in bundle.missing_information:
                if item not in missing:
                    missing.append(item)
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
        commercial_records = [
            record
            for record in records
            if record.role == DocumentRole.PRIMARY_GOODS_INVOICE
        ]
        if len(commercial_records) > 1:
            conflicts.append(
                EvidenceConflict(
                    field_key="document.primary_goods_document",
                    values=[record.filename for record in commercial_records],
                    explanation="Multiple commercial invoices were detected.",
                )
            )
        support_goods = [
            candidate
            for candidate in all_goods
            if candidate.source_document_type != DocumentType.COMMERCIAL_INVOICE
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
                    explanation=(
                        "Supporting documents mention goods not matched to the "
                        "commercial invoice."
                    ),
                )
            )
        if not primary_record and merged_goods:
            conflicts.append(
                EvidenceConflict(
                    field_key="document.primary_goods_document",
                    values=[candidate.description for candidate in merged_goods],
                    explanation=(
                        "Goods were detected, but no commercial goods invoice was identified."
                    ),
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

    def _classify_document(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
    ) -> DocumentRecord:
        """Classify document type and role with deterministic signals."""

        lower_text = normalized_text.lower()
        has_freight = any(
            signal in lower_text
            for signal in ("fracht", "freight", "transport invoice", "shipping invoice")
        )
        has_route = any(signal in lower_text for signal in ("von:", "nach:", "from:", "to:"))
        has_vehicle = any(signal in lower_text for signal in ("lkw", "truck", "cmr"))
        has_product = bool(self._PRODUCT_LABEL_RE.search(normalized_text))
        has_commercial_signals = any(
            signal in lower_text
            for signal in ("commercial invoice", "unit price", "quantity", "goods value")
        )

        if has_freight and (has_route or has_vehicle):
            document_type = DocumentType.FREIGHT_INVOICE
            role = DocumentRole.SUPPORTING_TRANSPORT
            confidence = 0.9 if has_product else 0.82
            title = "Freight invoice"
        elif has_commercial_signals and has_product:
            document_type = DocumentType.COMMERCIAL_INVOICE
            role = DocumentRole.PRIMARY_GOODS_INVOICE
            confidence = 0.78
            title = "Commercial invoice"
        elif "packing list" in lower_text:
            document_type = DocumentType.PACKING_LIST
            role = DocumentRole.SUPPORTING_PACKING
            confidence = 0.8
            title = "Packing list"
        elif any(
            signal in lower_text
            for signal in (
                "eur.1",
                "eur 1",
                "eur-med",
                "rex",
                "statement on origin",
                "supplier declaration",
                "supplier's declaration",
                "long-term supplier",
                "ltsd",
            )
        ):
            document_type = DocumentType.PROOF_OF_ORIGIN
            role = DocumentRole.SUPPORTING_ORIGIN
            confidence = 0.82
            title = "Proof of origin"
        else:
            document_type = DocumentType.UNKNOWN
            role = DocumentRole.UNKNOWN
            confidence = 0.45
            title = "Unknown document"

        excerpt = self._first_matching_line(
            normalized_text,
            ("rechnung", "invoice", "fracht", "freight", "packing", "eur.1"),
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

        return DocumentRecord(
            filename=filename,
            document_type=document_type,
            role=role,
            confidence=confidence,
            title=title,
            warnings=warnings,
            provenance=provenance,
        )

    def _extract_freight_amounts(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
    ) -> list[EvidenceFact]:
        """Extract currency amounts as freight facts from freight-like lines."""

        facts: list[EvidenceFact] = []
        seen: set[str] = set()
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            lower_line = line.lower()
            if not any(
                marker in lower_line
                for marker in ("fracht", "freight", "transport", "netto")
            ):
                continue
            for match in self._CURRENCY_RE.finditer(line):
                amount = f"{match.group('amount')} {match.group('currency').upper()}"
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
    ) -> list[GoodsLineCandidate]:
        """Extract candidate goods descriptions from product-labelled rows."""

        candidates: list[GoodsLineCandidate] = []
        seen: set[str] = set()
        currency = self._first_currency(normalized_text)
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            if not self._PRODUCT_LABEL_RE.search(line):
                continue
            match = self._PRODUCT_TAIL_RE.search(line)
            if not match:
                continue
            description = self._clean_product_description(match.group("description"))
            if description is None:
                continue
            key = description.casefold()
            if key in seen:
                continue
            seen.add(key)

            missing = []
            requires_confirmation = False
            value: float | None = None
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
                    confidence=0.78 if document_type == DocumentType.FREIGHT_INVOICE else 0.72,
                    provenance=[
                        EvidenceProvenance(
                            source_document=filename,
                            source_type=source_type,
                            field_path="goods.description",
                            excerpt=line.strip(),
                            line_number=line_number,
                            confidence=0.78,
                        )
                    ],
                    missing_information=missing,
                    requires_confirmation=requires_confirmation,
                )
            )
        return candidates

    def _extract_origin_evidence(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
    ) -> DocumentOriginEvidence:
        """Extract origin proof, country, supplier, and BOM evidence."""

        evidence = DocumentOriginEvidence()
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            stripped = line.strip()
            if not stripped:
                continue
            if evidence.proof_type is None:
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

            lowered = stripped.lower()
            if evidence.supplier_declaration is None and (
                "supplier declaration" in lowered
                or "supplier's declaration" in lowered
                or "long-term supplier" in lowered
                or "ltsd" in lowered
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
            if bom_match:
                component = self._parse_bom_component(bom_match.group("text"), stripped)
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
    ) -> TransportEvidence:
        """Extract route and direct-transport evidence from OCR text."""

        evidence = TransportEvidence(freight_amounts=list(freight_facts))
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            stripped = line.strip()
            if not stripped:
                continue
            route_from = self._route_line_value(stripped, ("von", "from"))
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
            route_to = self._route_line_value(stripped, ("nach", "to"))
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

    def _clean_product_description(self, raw_description: str) -> str | None:
        """Remove package/count/freight tails from a product row."""

        description = re.sub(r"\s+", " ", raw_description).strip(" :-")
        description = re.sub(
            r"\b(?:gewicht|weight|fracht|freight|betrag|amount|netto)\b.*$",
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

        if len(description) < 3 or not re.search(r"[A-Za-zÀ-ž]", description):
            return None
        if any(term in description.lower() for term in self._STOP_TERMS):
            return None
        return description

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
        labels: tuple[str, ...],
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
                rf"^\s*{re.escape(label)}\s*:\s*(?P<value>.+)$",
                re.IGNORECASE,
            )
            match = pattern.search(line)
            if match:
                value = re.sub(r"\s+", " ", match.group("value")).strip(" ,.;:-")
                return value[:160] if value else None
        return None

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
                f"{value_match.group('amount')} {value_match.group('currency').upper()}"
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

        match = self._CURRENCY_RE.search(normalized_text)
        return match.group("currency").upper() if match else "EUR"

    def _first_matching_line(self, normalized_text: str, needles: tuple[str, ...]) -> str:
        """Return the first line containing any needle."""

        for line in normalized_text.splitlines():
            if any(needle in line.lower() for needle in needles):
                return line.strip()[:240]
        return normalized_text[:240]
