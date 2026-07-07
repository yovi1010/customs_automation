"""Canonical fact builders for origin and valuation workflows."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, Field

from customs_assistant.core.models import (
    Additions,
    Deductions,
    EvidenceProvenance,
    InvoiceAnalysis,
    OriginEvidenceBundle,
    OriginRequest,
    ValuationInput,
)

FREIGHT_ADDITION_KEYS: set[str] = {
    "transport_to_border",
    "freight_to_eu_border",
    "freight_cost",
    "freight",
    "transport",
    "transport_cost",
}

MONTH_NAME_ALIASES: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
    "ян": 1,
    "януари": 1,
    "фев": 2,
    "февруари": 2,
    "март": 3,
    "апр": 4,
    "април": 4,
    "май": 5,
    "юни": 6,
    "юли": 7,
    "авг": 8,
    "август": 8,
    "сеп": 9,
    "септември": 9,
    "окт": 10,
    "октомври": 10,
    "ное": 11,
    "ноември": 11,
    "дек": 12,
    "декември": 12,
}


class OriginCanonicalFacts(BaseModel):
    """Canonical origin facts collected by Chat, Batch, or declarations.

    Args:
        trade_direction: Import/export direction.
        hs_code: Product HS/TARIC code.
        partner_country: FTA partner, source, or destination country.
        agreement_slug: Selected trade-agreement slug.
        proof_of_origin_available: Whether proof is available.
        proof_of_origin_type: Proof type, if available.
        manufacturing_description: Manufacturing or processing facts.
        bom_provided: Structured or text BOM facts.
        input_hs_codes: Non-originating input HS codes.
        exw_price: EXW value for origin thresholds.
        consult_if_no_proof: Whether to consult alternatives when no proof exists.
        direct_transport: Direct transport/non-alteration evidence state.
        evidence: Structured origin evidence bundle.
        language: Language code.

    Returns:
        Validated canonical origin fact set.

    Raises:
        pydantic.ValidationError: If fields are invalid.
    """

    trade_direction: Literal["import", "export"] = "import"
    hs_code: str
    partner_country: str = ""
    agreement_slug: str | None = None
    proof_of_origin_available: bool | None = None
    proof_of_origin_type: str | None = None
    manufacturing_description: str | None = None
    bom_provided: dict[str, object] | str | None = None
    input_hs_codes: list[str] | None = None
    exw_price: Decimal | None = None
    consult_if_no_proof: bool | None = None
    direct_transport: bool | None = None
    evidence: OriginEvidenceBundle = Field(default_factory=OriginEvidenceBundle)
    language: str = "en"

    def to_request(self) -> OriginRequest:
        """Build a canonical ``OriginRequest``.

        Args:
            None.

        Returns:
            Origin request for the shared origin service.

        Raises:
            pydantic.ValidationError: If request fields are invalid.
        """

        bom_provided = {"bom": self.bom_provided} if isinstance(self.bom_provided, str) else self.bom_provided
        return OriginRequest(
            trade_direction=self.trade_direction,
            hs_code=self.hs_code,
            partner_country=self.partner_country,
            agreement_slug=self.agreement_slug,
            proof_of_origin_available=self.proof_of_origin_available,
            proof_of_origin_type=self.proof_of_origin_type,
            manufacturing_description=self.manufacturing_description,
            bom_provided=bom_provided,
            input_hs_codes=self.input_hs_codes,
            exw_price=self.exw_price,
            consult_if_no_proof=self.consult_if_no_proof,
            direct_transport=self.direct_transport,
            evidence=self.evidence,
            language=self.language,
        )


class ValuationCanonicalFacts(BaseModel):
    """Canonical valuation facts collected by Chat or Batch.

    Args:
        base_price: Invoice price actually paid or payable.
        currency: Invoice currency.
        invoice_date: Invoice date for currency and duty lookup.
        incoterm: Incoterm code.
        incoterm_named_place: Named place for Incoterm treatment.
        quantity: Item quantity.
        unit: Item unit.
        freight_to_eu_border: Freight to EU border.
        freight_internal_eu: Freight after EU entry.
        freight_split_detected: Whether freight is split by route leg.
        insurance_cost: Insurance cost.
        allow_insurance_estimate: Whether advisory insurance fallback may run.
        additions: Article 71 additions.
        deductions: Article 72 deductions.
        buyer_seller_related: Whether buyer and seller are related.
        relationship_justified: Whether related-party price is justified.
        commercial_level: Commercial-level fact for Method B/C comparators.
        manual_customs_value: Reviewer-entered customs value.
        manual_method_details: Reviewer-entered method details.
        reverse_d_e: Whether Method E is applied before Method D.
        ddp_price_includes_import_vat: Whether a DDP price includes import VAT.
        import_vat_rate: Import VAT rate for DDP reverse calculation.
        ddp_duty_rate: Reviewer-supplied ad valorem duty rate for DDP reverse calculation.
        requires_human_review: Whether facts came from manual repair.
        source_provenance: Structured source provenance for facts.

    Returns:
        Validated canonical valuation fact set.

    Raises:
        pydantic.ValidationError: If fields are invalid.
    """

    base_price: Decimal
    currency: str
    invoice_date: date
    incoterm: str | None = None
    incoterm_named_place: str | None = None
    quantity: Decimal | None = None
    unit: str | None = None
    freight_to_eu_border: Decimal | None = None
    freight_internal_eu: Decimal | None = None
    freight_split_detected: bool = False
    insurance_cost: Decimal | None = None
    allow_insurance_estimate: bool = True
    additions: Additions = Field(default_factory=Additions)
    deductions: Deductions = Field(default_factory=Deductions)
    buyer_seller_related: bool = False
    relationship_justified: bool = False
    commercial_level: str | None = None
    manual_customs_value: Decimal | None = None
    manual_method_details: str | None = None
    reverse_d_e: bool = False
    ddp_price_includes_import_vat: bool | None = None
    import_vat_rate: Decimal | None = Field(default=None, ge=0, le=100)
    ddp_duty_rate: Decimal | None = Field(default=None, ge=0, le=100)
    requires_human_review: bool = False
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)

    @classmethod
    def from_invoice_analysis(cls, analysis: InvoiceAnalysis) -> "ValuationCanonicalFacts":
        """Build canonical facts from invoice analysis.

        Args:
            analysis: Invoice analysis from extraction or user correction.

        Returns:
            Canonical valuation facts.

        Raises:
            ValueError: If structural invoice facts are missing.
        """

        invoice_date = parse_valuation_date(analysis.invoice_date)
        if invoice_date is None:
            raise ValueError(
                "BLOCKED: Invoice date could not be determined. "
                "Please provide the invoice date (YYYY-MM-DD)."
            )
        base_amount = _positive_decimal(analysis.base_price)
        payable_amount = _positive_decimal(analysis.invoice_total_payable)
        if base_amount is None and payable_amount is not None:
            base_amount = payable_amount
        if base_amount is None:
            raise ValueError(
                "BLOCKED: Invoice base price could not be determined from the document. "
                "Please provide the total invoice value manually."
            )
        if not analysis.currency:
            raise ValueError(
                "BLOCKED: Invoice currency could not be determined from the document. "
                "Please provide the invoice currency."
            )

        additions_directly_stated = _invoice_total_equals_base_plus_additions(analysis)
        base_amount = _effective_invoice_base_price(
            analysis,
            base_amount,
            additions_directly_stated=additions_directly_stated,
        )
        additions, freight_to_eu_border, insurance_cost = _addition_facts(
            analysis.detected_additions,
            direct_to_additions=additions_directly_stated,
        )
        deductions, freight_internal_eu = _deduction_facts(analysis.detected_deductions)

        return cls(
            base_price=base_amount,
            currency=analysis.currency,
            invoice_date=invoice_date,
            incoterm=analysis.incoterm,
            incoterm_named_place=analysis.incoterm_named_place,
            freight_to_eu_border=freight_to_eu_border,
            freight_internal_eu=freight_internal_eu,
            quantity=Decimal(str(analysis.quantity)) if analysis.quantity else None,
            unit=analysis.unit,
            insurance_cost=insurance_cost,
            additions=additions,
            deductions=deductions,
            buyer_seller_related=analysis.is_related_party or False,
            commercial_level=analysis.commercial_level,
            manual_customs_value=analysis.manual_customs_value,
            manual_method_details=analysis.manual_method_details,
            source_provenance=list(analysis.source_provenance)
            or [
                EvidenceProvenance(
                    source_type="llm_extraction",
                    field_path="invoice_analysis",
                    excerpt="Invoice facts extracted from user-provided invoice text.",
                    confidence=0.75,
                )
            ],
        )

    def to_input(self) -> ValuationInput:
        """Build a canonical ``ValuationInput``.

        Args:
            None.

        Returns:
            Valuation input for the shared valuation service.

        Raises:
            pydantic.ValidationError: If input fields are invalid.
        """

        return ValuationInput(
            base_price=self.base_price,
            currency=self.currency,
            invoice_date=self.invoice_date,
            incoterm=self.incoterm,
            incoterm_named_place=self.incoterm_named_place,
            quantity=self.quantity,
            unit=self.unit,
            freight_to_eu_border=self.freight_to_eu_border,
            freight_internal_eu=self.freight_internal_eu,
            freight_split_detected=self.freight_split_detected,
            insurance_cost=self.insurance_cost,
            allow_insurance_estimate=self.allow_insurance_estimate,
            additions=self.additions,
            deductions=self.deductions,
            buyer_seller_related=self.buyer_seller_related,
            relationship_justified=self.relationship_justified,
            commercial_level=self.commercial_level,
            manual_customs_value=self.manual_customs_value,
            manual_method_details=self.manual_method_details,
            reverse_d_e=self.reverse_d_e,
            ddp_price_includes_import_vat=self.ddp_price_includes_import_vat,
            import_vat_rate=self.import_vat_rate,
            ddp_duty_rate=self.ddp_duty_rate,
            requires_human_review=self.requires_human_review,
            source_provenance=list(self.source_provenance),
        )


def _date_from_parts(year: object, month: object, day: object) -> date | None:
    """Build a date from loose regex groups."""

    try:
        return date(int(str(year)), int(str(month)), int(str(day)))
    except (TypeError, ValueError):
        return None


def _month_number(value: object) -> int | None:
    """Return a month number from English or Bulgarian month text."""

    key = str(value).strip(" \t\r\n.,").casefold()
    return MONTH_NAME_ALIASES.get(key)


def parse_valuation_date(value: object) -> date | None:
    """Parse common invoice-date text into a date.

    Args:
        value: Date object or date-like string.

    Returns:
        Parsed date, or None when parsing fails.

    Raises:
        None.
    """

    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    for pattern, order in (
        (r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b", "ymd"),
        (r"\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})\b", "dmy"),
    ):
        match = re.search(pattern, text)
        if match:
            first, second, third = match.groups()
            if order == "ymd":
                parsed = _date_from_parts(first, second, third)
            else:
                parsed = _date_from_parts(third, second, first)
            if parsed is not None:
                return parsed

    month_token = r"[A-Za-zА-Яа-я]+"
    natural_patterns = (
        rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?\s+(?P<month>{month_token})[,]?\s+(?P<year>20\d{{2}})\b",
        rf"\b(?P<month>{month_token})\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?[,]?\s+(?P<year>20\d{{2}})\b",
    )
    for pattern in natural_patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        month = _month_number(match.group("month"))
        if month is None:
            continue
        parsed = _date_from_parts(match.group("year"), month, match.group("day"))
        if parsed is not None:
            return parsed

    yearless_patterns = (
        rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?\s+(?P<month>{month_token})\b",
        rf"\b(?P<month>{month_token})\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\b",
    )
    for pattern in yearless_patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        month = _month_number(match.group("month"))
        if month is None:
            continue
        parsed = _date_from_parts(date.today().year, month, match.group("day"))
        if parsed is not None:
            return parsed

    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _positive_decimal(value: object) -> Decimal | None:
    """Return a positive Decimal for numeric invoice values."""

    if value is None:
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if amount <= 0:
        return None
    return amount


def _effective_invoice_base_price(
    analysis: InvoiceAnalysis,
    base_amount: Decimal,
    *,
    additions_directly_stated: bool,
) -> Decimal:
    """Choose the transaction value when LLM extraction splits unit and total prices."""

    payable_amount = _positive_decimal(analysis.invoice_total_payable)
    if (
        payable_amount is None
        or analysis.invoice_total_includes_tax is True
        or additions_directly_stated
        or payable_amount <= base_amount
    ):
        return base_amount

    quantity = _positive_decimal(analysis.quantity)
    if quantity is not None and abs(payable_amount - (base_amount * quantity)) <= Decimal("0.01"):
        return payable_amount

    if base_amount and payable_amount / base_amount >= Decimal("10"):
        return payable_amount

    if not analysis.detected_additions:
        return payable_amount

    return base_amount


def _addition_facts(
    values: dict[str, float],
    *,
    direct_to_additions: bool = False,
) -> tuple[Additions, Decimal | None, Decimal | None]:
    additions = Additions()
    freight_to_eu_border: Decimal | None = None
    insurance_cost: Decimal | None = None
    for key, value in values.items():
        if value is None:
            continue
        amount = Decimal(str(value))
        normalized = _normalize_key(key)
        if normalized in FREIGHT_ADDITION_KEYS:
            if direct_to_additions:
                additions.transport_to_border = amount
                if amount == 0:
                    freight_to_eu_border = amount
            else:
                freight_to_eu_border = amount
        elif normalized == "insurance":
            if direct_to_additions:
                additions.insurance = amount
                if amount == 0:
                    insurance_cost = amount
            else:
                insurance_cost = amount
        elif hasattr(additions, normalized):
            setattr(additions, normalized, amount)
    return additions, freight_to_eu_border, insurance_cost


def _invoice_total_equals_base_plus_additions(analysis: InvoiceAnalysis) -> bool:
    """Return whether invoice total confirms separately stated additions."""

    if (
        analysis.base_price is None
        or analysis.invoice_total_payable is None
        or analysis.invoice_total_includes_tax is True
        or not analysis.detected_additions
    ):
        return False
    base = Decimal(str(analysis.base_price))
    payable = Decimal(str(analysis.invoice_total_payable))
    additions_total = Decimal("0")
    for value in analysis.detected_additions.values():
        if value is None:
            continue
        amount = Decimal(str(value))
        if amount > 0:
            additions_total += amount
    if additions_total <= 0:
        return False
    return abs(payable - (base + additions_total)) <= Decimal("0.01")


def _deduction_facts(values: dict[str, float]) -> tuple[Deductions, Decimal | None]:
    deductions = Deductions()
    freight_internal_eu: Decimal | None = None
    for key, value in values.items():
        if value is None:
            continue
        normalized = _normalize_key(key)
        if normalized in {"transport_internal_eu", "freight_internal_eu", "internal_eu_freight"}:
            freight_internal_eu = Decimal(str(value))
        elif hasattr(deductions, normalized):
            setattr(deductions, normalized, Decimal(str(value)))
    return deductions, freight_internal_eu


def _normalize_key(value: str) -> str:
    return value.lower().replace(" ", "_").replace("-", "_")
