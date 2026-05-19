"""Deterministic document reconciliation for batch ingestion.

This module is the first constrained "document investigator" layer. It does not
make customs decisions; it prepares typed, cited evidence for the existing
classification, origin, and valuation engines.
"""

import html
import re

from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
    TransportEvidence,
    ValuationEvidence,
)
from customs_assistant.core.models import (
    ConfirmationRequest,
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

        valuation_evidence = ValuationEvidence(freight_amounts=freight_facts)
        transport_evidence = TransportEvidence(freight_amounts=freight_facts)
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
            documents=[document_record],
            goods_candidates=goods_candidates,
            valuation_evidence=valuation_evidence,
            transport_evidence=transport_evidence,
            missing_information=missing_information,
            confirmation_requests=confirmations,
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
        elif any(signal in lower_text for signal in ("eur.1", "rex", "statement on origin")):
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
