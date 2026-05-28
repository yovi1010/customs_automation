"""Constrained LLM extraction for sparse OCR verification objects."""

from __future__ import annotations

import json
import logging
import re
from decimal import Decimal, InvalidOperation

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
    StructuredDocumentExtraction,
    StructuredDocumentLineItem,
)
from customs_assistant.core.config import get_config
from customs_assistant.core.llm_providers import BaseLLMProvider, get_llm_provider
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance

logger = logging.getLogger(__name__)

DOCUMENT_OBJECT_EXTRACTION_SYSTEM = """
You extract structured customs-document review fields from OCR markdown.
Return only JSON. Do not classify goods into tariff codes.
Use only values visible in the OCR text. If a field is absent or ambiguous, use null.
Prefer net goods/transaction values for line_items[].line_value when both tax-exclusive
and tax-inclusive amounts are present. Preserve short source excerpts from the OCR.
"""


class DocumentObjectExtractionAgent:
    """Fill sparse document review objects from OCR markdown using a constrained LLM.

    Args:
        llm_provider: Optional provider override for tests.
        enabled: Optional feature override. Defaults to configuration.
    """

    def __init__(
        self,
        *,
        llm_provider: BaseLLMProvider | None = None,
        enabled: bool | None = None,
    ) -> None:
        """Initialize the extraction agent.

        Args:
            llm_provider: Optional provider override for tests.
            enabled: Optional feature override. Defaults to configuration.

        Returns:
            None.

        Raises:
            None.
        """

        config = get_config()
        self.enabled = config.document_object_agent_enabled if enabled is None else enabled
        self.max_chars = config.document_object_agent_max_chars
        self._llm_provider = llm_provider

    async def enrich_bundle(
        self,
        *,
        ocr_text: str,
        base_bundle: DocumentBundle,
        filename: str,
        source_type: str = "llm_inferred",
    ) -> DocumentBundle:
        """Return a bundle enriched with LLM-normalized fields when sparse.

        Args:
            ocr_text: OCR markdown/plain text for one document.
            base_bundle: Deterministic reconciliation output.
            filename: Source filename for provenance.
            source_type: Provenance source type for inferred fields.

        Returns:
            Original or enriched document bundle.

        Raises:
            None. LLM failures are swallowed by callers through safe fallback.
        """

        if not self.enabled or not ocr_text.strip():
            return base_bundle
        if not self._bundle_needs_agent(base_bundle):
            return base_bundle

        extraction = await self.extract(ocr_text=ocr_text, filename=filename)
        if extraction is None:
            return base_bundle
        return self.apply_extraction(
            base_bundle=base_bundle,
            extraction=extraction,
            filename=filename,
            source_type=source_type,
        )

    async def extract(
        self,
        *,
        ocr_text: str,
        filename: str,
    ) -> StructuredDocumentExtraction | None:
        """Extract canonical document fields from OCR text.

        Args:
            ocr_text: OCR markdown/plain text.
            filename: Source filename, used only as context for the model.

        Returns:
            Structured extraction, or None when parsing fails.

        Raises:
            Exception: Provider failures are not hidden here so the caller can
                decide whether to fall back.
        """

        provider = self._llm_provider or get_llm_provider()
        prompt = self._prompt(filename=filename, ocr_text=ocr_text[: self.max_chars])
        raw = await provider.generate(
            prompt=prompt,
            system=DOCUMENT_OBJECT_EXTRACTION_SYSTEM,
            temperature=0.0,
            max_tokens=2500,
            json_mode=True,
        )
        return self._parse_response(raw)

    def apply_extraction(
        self,
        *,
        base_bundle: DocumentBundle,
        extraction: StructuredDocumentExtraction,
        filename: str,
        source_type: str,
    ) -> DocumentBundle:
        """Merge agent fields into a deterministic bundle without overwriting facts.

        Args:
            base_bundle: Deterministic reconciliation output.
            extraction: Agent extraction payload.
            filename: Source filename for provenance.
            source_type: Provenance source type for inferred fields.

        Returns:
            Enriched document bundle.

        Raises:
            None.
        """

        bundle = base_bundle.model_copy(deep=True)
        self._apply_document_record(bundle, extraction)
        self._apply_fact_fields(bundle.declaration_facts, extraction, filename, source_type)
        self._apply_line_items(bundle, extraction, filename, source_type)
        return bundle

    def _prompt(self, *, filename: str, ocr_text: str) -> str:
        """Build the JSON-only extraction prompt."""

        return f"""
Extract the canonical review object for this customs document.

Allowed document_type values:
commercial_invoice, freight_invoice, transport_document, bill_of_lading, cmr,
air_waybill, packing_list, proof_of_origin, supplier_declaration, other, unknown

Allowed role values:
primary_goods_invoice, supporting_transport, supporting_origin, supporting_packing,
supporting_valuation, supporting_goods_detail, ignore, unknown

Return JSON with exactly these keys:
{{
  "document_type": "commercial_invoice|freight_invoice|unknown",
  "role": "primary_goods_invoice|supporting_transport|unknown",
  "invoice_number": "string or null",
  "invoice_date": "string or null",
  "seller": "string or null",
  "buyer": "string or null",
  "currency": "ISO 4217 code or null",
  "incoterm": "EXW/FCA/FOB/CIF/etc or null",
  "origin_country": "string or null",
  "goods_value": "amount plus currency or null",
  "invoice_total": "amount plus currency or null",
  "freight_total": "amount plus currency or null",
  "line_items": [
    {{
      "description": "string",
      "quantity": 1.0,
      "unit": "string or null",
      "unit_price": 1.0,
      "line_value": 1.0,
      "currency": "ISO code or null",
      "origin_country": "string or null",
      "source_excerpt": "short exact OCR row",
      "confidence": 0.0
    }}
  ],
  "source_notes": ["short ambiguity notes"],
  "confidence": 0.0
}}

File: {filename}

OCR text:
{ocr_text}
"""

    def _parse_response(self, raw: str) -> StructuredDocumentExtraction | None:
        """Parse model JSON with a small regex fallback."""

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            if not match:
                logger.warning("document_object_agent.invalid_json")
                return None
            try:
                payload = json.loads(match.group(0))
            except json.JSONDecodeError:
                logger.warning("document_object_agent.invalid_json_fallback")
                return None
        if isinstance(payload, dict) and isinstance(payload.get("extraction"), dict):
            payload = payload["extraction"]
        if not isinstance(payload, dict):
            return None
        try:
            return StructuredDocumentExtraction.model_validate(payload)
        except ValueError:
            logger.warning("document_object_agent.schema_validation_failed")
            return None

    def _bundle_needs_agent(self, bundle: DocumentBundle) -> bool:
        """Return whether deterministic extraction is sparse enough to enrich."""

        document = bundle.documents[0] if bundle.documents else None
        if document is not None and document.document_type not in {
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.FREIGHT_INVOICE,
            DocumentType.OTHER,
            DocumentType.UNKNOWN,
        }:
            return False
        facts = bundle.declaration_facts
        missing_summary = sum(
            1
            for fact in (
                facts.invoice.invoice_number,
                facts.invoice.total_amount,
                facts.parties.seller,
                facts.parties.buyer,
            )
            if fact is None
        )
        return missing_summary >= 2 or not bundle.goods_candidates

    def _apply_document_record(
        self,
        bundle: DocumentBundle,
        extraction: StructuredDocumentExtraction,
    ) -> None:
        """Use agent type/role only when deterministic classification is missing."""

        if not bundle.documents:
            bundle.documents.append(
                DocumentRecord(
                    document_type=extraction.document_type,
                    role=extraction.role,
                    confidence=extraction.confidence,
                    title=extraction.document_type.value.replace("_", " ").title(),
                )
            )
            return
        document = bundle.documents[0]
        if document.document_type in {DocumentType.UNKNOWN, DocumentType.OTHER}:
            document.document_type = extraction.document_type
            document.role = extraction.role
            document.confidence = min(extraction.confidence, 0.72)
            document.title = extraction.document_type.value.replace("_", " ").title()

    def _apply_fact_fields(
        self,
        facts: DeclarationFactBundle,
        extraction: StructuredDocumentExtraction,
        filename: str,
        source_type: str,
    ) -> None:
        """Populate missing summary facts from the agent extraction."""

        confidence = min(extraction.confidence, 0.72)
        if facts.invoice.invoice_number is None and extraction.invoice_number:
            facts.invoice.invoice_number = self._fact(
                key="invoice.invoice_number",
                category=DeclarationFactCategory.INVOICE,
                value=extraction.invoice_number,
                label="Invoice number",
                filename=filename,
                source_type=source_type,
                excerpt=extraction.invoice_number,
                confidence=confidence,
                material=True,
            )
        if facts.invoice.invoice_date is None and extraction.invoice_date:
            facts.invoice.invoice_date = self._fact(
                key="invoice.invoice_date",
                category=DeclarationFactCategory.INVOICE,
                value=extraction.invoice_date,
                label="Invoice date",
                filename=filename,
                source_type=source_type,
                excerpt=extraction.invoice_date,
                confidence=confidence,
                material=True,
            )
        if facts.parties.seller is None and extraction.seller:
            facts.parties.seller = self._fact(
                key="party.seller",
                category=DeclarationFactCategory.PARTY,
                value=extraction.seller,
                label="Seller",
                filename=filename,
                source_type=source_type,
                excerpt=extraction.seller,
                confidence=confidence,
                material=True,
                requires_confirmation=True,
            )
        if facts.parties.buyer is None and extraction.buyer:
            facts.parties.buyer = self._fact(
                key="party.buyer",
                category=DeclarationFactCategory.PARTY,
                value=extraction.buyer,
                label="Buyer",
                filename=filename,
                source_type=source_type,
                excerpt=extraction.buyer,
                confidence=confidence,
                material=True,
                requires_confirmation=True,
            )
        if facts.currencies.transaction_currency is None and extraction.currency:
            facts.currencies.transaction_currency = self._fact(
                key="currency.transaction_currency",
                category=DeclarationFactCategory.CURRENCY,
                value=extraction.currency,
                label="Transaction currency",
                filename=filename,
                source_type=source_type,
                excerpt=extraction.currency,
                confidence=confidence,
                material=True,
            )
        if facts.incoterms.incoterm is None and extraction.incoterm:
            facts.incoterms.incoterm = self._fact(
                key="incoterm.code",
                category=DeclarationFactCategory.INCOTERM,
                value=extraction.incoterm,
                label="Incoterm",
                filename=filename,
                source_type=source_type,
                excerpt=extraction.incoterm,
                confidence=confidence,
                material=True,
                requires_confirmation=True,
            )
        if facts.countries.origin_country is None and extraction.origin_country:
            facts.countries.origin_country = self._fact(
                key="country.origin_country",
                category=DeclarationFactCategory.COUNTRY,
                value=extraction.origin_country,
                label="Origin country",
                filename=filename,
                source_type=source_type,
                excerpt=extraction.origin_country,
                confidence=confidence,
                material=True,
                requires_confirmation=True,
            )
        if facts.invoice.goods_value is None and extraction.goods_value:
            facts.invoice.goods_value = self._fact(
                key="invoice.goods_value",
                category=DeclarationFactCategory.INVOICE,
                value=self._ensure_amount_currency(extraction.goods_value, extraction.currency),
                label="Goods value",
                filename=filename,
                source_type=source_type,
                excerpt=extraction.goods_value,
                confidence=confidence,
                material=True,
                requires_confirmation=True,
            )
        if facts.invoice.total_amount is None and extraction.invoice_total:
            facts.invoice.total_amount = self._fact(
                key="invoice.total_amount",
                category=DeclarationFactCategory.INVOICE,
                value=self._ensure_amount_currency(extraction.invoice_total, extraction.currency),
                label="Invoice total amount",
                filename=filename,
                source_type=source_type,
                excerpt=extraction.invoice_total,
                confidence=confidence,
                material=True,
                requires_confirmation=True,
            )

    def _apply_line_items(
        self,
        bundle: DocumentBundle,
        extraction: StructuredDocumentExtraction,
        filename: str,
        source_type: str,
    ) -> None:
        """Add agent line items only when deterministic line extraction is empty."""

        if bundle.goods_candidates:
            return
        document = bundle.documents[0] if bundle.documents else None
        document_type = document.document_type if document else extraction.document_type
        currency = extraction.currency or "EUR"
        for item in extraction.line_items:
            candidate = self._candidate_from_item(
                item,
                document_type=document_type,
                currency=currency,
                filename=filename,
                source_type=source_type,
            )
            if candidate is not None:
                bundle.goods_candidates.append(candidate)
                bundle.merged_goods_candidates.append(candidate)
        if extraction.freight_total and not bundle.valuation_evidence.freight_amounts:
            value = self._ensure_amount_currency(extraction.freight_total, extraction.currency)
            bundle.valuation_evidence.freight_amounts.append(
                EvidenceFact(
                    key="valuation.freight_amount",
                    value=value,
                    label="Freight amount",
                    confidence=min(extraction.confidence, 0.72),
                    provenance=[
                        EvidenceProvenance(
                            source_document=filename,
                            source_type=source_type,
                            field_path="valuation.freight_amount",
                            excerpt=value,
                            confidence=min(extraction.confidence, 0.72),
                        )
                    ],
                    material=True,
                    requires_confirmation=True,
                )
            )

    def _candidate_from_item(
        self,
        item: StructuredDocumentLineItem,
        *,
        document_type: DocumentType,
        currency: str,
        filename: str,
        source_type: str,
    ) -> GoodsLineCandidate | None:
        """Convert an agent line item into a review candidate."""

        description = " ".join(item.description.split()).strip()
        if not description:
            return None
        calibrated_confidence = min(item.confidence, 0.72)
        return GoodsLineCandidate(
            description=description,
            value=item.line_value,
            currency=item.currency or currency,
            quantity=item.quantity,
            unit=item.unit,
            origin_country=item.origin_country,
            source_document_type=document_type,
            confidence=calibrated_confidence,
            provenance=[
                EvidenceProvenance(
                    source_document=filename,
                    source_type=source_type,
                    field_path="goods.description",
                    excerpt=(item.source_excerpt or description)[:240],
                    confidence=calibrated_confidence,
                )
            ],
            requires_confirmation=True,
        )

    def _fact(
        self,
        *,
        key: str,
        category: DeclarationFactCategory,
        value: object,
        label: str,
        filename: str,
        source_type: str,
        excerpt: str,
        confidence: float,
        material: bool,
        requires_confirmation: bool = False,
    ) -> DeclarationFact:
        """Build one agent-backed declaration fact."""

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
                    excerpt=excerpt[:240],
                    confidence=confidence,
                )
            ],
            material=material,
            requires_confirmation=requires_confirmation,
            notes="Extracted by constrained OCR review normalizer.",
        )

    def _ensure_amount_currency(self, value: str, currency: str | None) -> str:
        """Append currency to amount-only values when the agent supplied a hint."""

        text = " ".join(str(value).split()).strip()
        if not text or not currency:
            return text
        if re.search(r"\b[A-Z]{3}\b", text):
            return text
        if self._parse_decimal(text) is None:
            return text
        return f"{text} {currency}"

    @staticmethod
    def _parse_decimal(value: str) -> Decimal | None:
        """Parse a localized decimal token."""

        match = re.search(r"-?\d[\d\s.,]*", value)
        if not match:
            return None
        normalized = re.sub(r"\s+", "", match.group(0))
        if "," in normalized and "." in normalized:
            if normalized.rfind(",") > normalized.rfind("."):
                normalized = normalized.replace(".", "").replace(",", ".")
            else:
                normalized = normalized.replace(",", "")
        elif "," in normalized:
            fraction = normalized.rsplit(",", 1)[-1]
            normalized = normalized.replace(",", ".") if len(fraction) == 2 else normalized.replace(",", "")
        try:
            return Decimal(normalized)
        except InvalidOperation:
            return None
