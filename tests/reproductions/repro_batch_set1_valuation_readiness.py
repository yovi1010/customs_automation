# ruff: noqa: E402
"""Reproduce SET_1-like batch valuation blocking on sale-for-export prompt."""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (ROOT, SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from customs_assistant.batch.document_intelligence.models import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentLink,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    IncotermDeclarationFacts,
    InvoiceDeclarationFacts,
    PartyDeclarationFacts,
    TransportDeclarationFacts,
)
from customs_assistant.batch.models import BatchJob, ProcessedLineItem, SupportingDocContext
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


class FixedCurrencyService:
    """Deterministic currency service for the reproduction."""

    async def get_rate(self, currency: str, invoice_date: date) -> Decimal:
        """Return an ECB-style rate without network access."""

        _ = invoice_date
        return Decimal("1") if currency == "EUR" else Decimal("1.1")

    async def to_eur(self, amount: Decimal, currency: str, invoice_date: date) -> Decimal:
        """Convert to EUR using the fixed test rate."""

        rate = await self.get_rate(currency, invoice_date)
        return amount / rate


class EmptyHistoricalRepository:
    """Historical repository fake that never supplies fallback values."""

    async def find_identical(self, criteria: object) -> object | None:
        """Return no identical-goods record."""

        _ = criteria
        return None

    async def find_similar(self, criteria: object) -> object | None:
        """Return no similar-goods record."""

        _ = criteria
        return None


class FixedDutyService:
    """Duty service fake that avoids live TARIC calls."""

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
    ) -> DutyResult:
        """Return a deterministic duty rate."""

        _ = (taric_code, origin_country)
        return DutyResult(rate=0.0)


def _orchestrator() -> ValuationOrchestrator:
    return ValuationOrchestrator(
        calculator=ValuationCalculator(currency_service=FixedCurrencyService()),
        historical_repo=EmptyHistoricalRepository(),
        duty_service=FixedDutyService(),
        llm_provider=object(),
    )


async def _run_reproduction() -> None:
    item = ProcessedLineItem(
        line_number=1,
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        invoice_value=25712.50,
        currency="EUR",
        taric_code="3901209000",
        origin_country="DE",
        quantity=23.375,
        unit="MT",
        incoterm="DAP",
    )
    job = BatchJob(
        job_id="set-1-hostalen-repro",
        trade_direction="import",
        invoice_date=date(2026, 5, 20),
        supporting_context=SupportingDocContext(
            incoterm_mentioned="DAP",
            incoterm_named_place="Sofia",
            shipping_route="Turkey to Sofia, Bulgaria",
            direct_transport_hint=True,
            direct_transport_evidence=["Bill of lading and CMR link the shipment to Sofia."],
        ),
        document_bundle=_set1_bundle(),
    )

    result = await BatchValuator(_orchestrator()).valuate_item(item, job=job)
    if result.customs_value is not None and not any("sale_for_export" in value for value in result.missing_information):
        print("PASS: SET_1-like batch valuation produces customs value without sale-for-export blocker.")
        return
    raise AssertionError(
        "Expected customs value without sale-for-export blocker, got "
        f"customs_value={result.customs_value!r}, missing={result.missing_information!r}"
    )


def _set1_bundle() -> DocumentBundle:
    return DocumentBundle(
        bundle_id="set-1-repro",
        primary_goods_document="commercial_invoice.pdf",
        documents=[
            DocumentRecord(
                filename="commercial_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
                title="Commercial invoice",
            ),
            DocumentRecord(
                filename="Bill_of_Landing.pdf",
                document_type=DocumentType.BILL_OF_LADING,
                role=DocumentRole.SUPPORTING_TRANSPORT,
                confidence=0.9,
                title="Bill of lading",
            ),
            DocumentRecord(
                filename="custom_import_inv.pdf",
                document_type=DocumentType.SERVICE_INVOICE,
                role=DocumentRole.IGNORE,
                confidence=0.9,
                title="Customs brokerage/service invoice",
            ),
        ],
        document_links=[
            DocumentLink(
                source_filename="Bill_of_Landing.pdf",
                target_filename="commercial_invoice.pdf",
                relation="same shipment reference and destination",
                confidence=0.9,
                usable_for=[DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.VALUATION],
            )
        ],
        declaration_facts=DeclarationFactBundle(
            parties=PartyDeclarationFacts(
                seller=_fact("party.seller", DeclarationFactCategory.PARTY, "Seller GmbH"),
                buyer=_fact("party.buyer", DeclarationFactCategory.PARTY, "Buyer Sofia Ltd"),
                consignee=_fact("party.consignee", DeclarationFactCategory.PARTY, "Buyer Sofia Ltd"),
            ),
            invoice=InvoiceDeclarationFacts(
                invoice_number=_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-SET1"),
                invoice_date=_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2026-05-20"),
                goods_value=_fact("invoice.goods_value", DeclarationFactCategory.INVOICE, "25712.50 EUR"),
            ),
            incoterms=IncotermDeclarationFacts(
                incoterm=_fact("incoterm.incoterm", DeclarationFactCategory.INCOTERM, "DAP Sofia")
            ),
            countries=CountryDeclarationFacts(
                destination_country=_fact("country.destination_country", DeclarationFactCategory.COUNTRY, "BG")
            ),
            transport=TransportDeclarationFacts(
                route_to=_fact("transport.route_to", DeclarationFactCategory.TRANSPORT, "Sofia, Bulgaria")
            ),
        ),
    )


def _fact(key: str, category: DeclarationFactCategory, value: str) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document="commercial_invoice.pdf",
                source_type="commercial_invoice",
                field_path=key,
                excerpt=value,
                page_number=1,
                confidence=0.9,
            )
        ],
    )


if __name__ == "__main__":
    asyncio.run(_run_reproduction())
