"""Invoice identity and purpose do not depend on bank footers or file order."""

import pytest

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentTriageClassifier, DocumentType, DocumentRole


@pytest.mark.parametrize("footer", ["Method of payment: bank transfer", "BANK TRANSFER\nIBAN: SYNTHETIC"])
def test_service_invoice_bank_footer_is_not_payment_order(footer):
    text = f"Invoice No: S-1\nServices billed to: Example Buyer\nDescription of freight forwarding services\nTerminal handling charge 100 EUR\nTotal 100 EUR\n{footer}"
    record = DocumentReconciler().reconcile_text(text, filename="a.pdf").documents[0]
    assert record.document_type == DocumentType.SERVICE_INVOICE
    assert record.role == DocumentRole.SUPPORTING_VALUATION


def test_goods_invoice_bank_transfer_instruction_does_not_change_type():
    text = "COMMERCIAL INVOICE\nInvoice No: G-1\nDescription Quantity Unit price Amount\nWidget 10 KG 2 EUR 20 EUR\nTotal 20 EUR\nMethod of payment: bank transfer"
    assert DocumentReconciler().reconcile_text(text, filename="b.pdf").documents[0].document_type == DocumentType.COMMERCIAL_INVOICE


@pytest.mark.asyncio
async def test_service_invoice_conditions_page_does_not_become_primary():
    pages = ["SERVICE INVOICE\nInvoice No: S-1\nTerminal handling charge 100 EUR\nTotal 100 EUR",
             "REMARKS\nAll bank charges must be paid in full. The whole amount stated in this invoice must be remitted without deductions. If any discrepancy, contact our accounts department."]
    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages(pages, filename="a.pdf")
    assert all(page.role != DocumentRole.PRIMARY_GOODS_INVOICE for page in result.page_decisions)
@pytest.mark.parametrize("fees", [
    "Documentation fee 100 EUR\nContainer cleaning fee 50 EUR",
    "Такса документация 100 EUR\nТакса почистване 50 EUR",
    "Транспортни услуги HAU 150 EUR",
    "Transport services 150 EUR",
])
def test_port_service_charges_with_generic_invoice_title_are_not_goods(fees):
    bundle = DocumentReconciler().reconcile_text(
        f"INVOICE\nVessel: Example\n{fees}\nTotal 150 EUR\nBank transfer details", filename="invoice.pdf",
    )
    assert bundle.documents[0].document_type == DocumentType.SERVICE_INVOICE


@pytest.mark.parametrize("title", ["Certificate (Policy) of Marine Cargo Insurance", "Certificate of Cargo Insurance"])
def test_insurance_title_variants_keep_specific_document_type(title):
    record = DocumentReconciler().reconcile_text(f"# {title}\nInsured: Synthetic Buyer\nPolicy No: SYN-1", filename="policy.pdf").documents[0]
    assert record.document_type == DocumentType.INSURANCE_CERTIFICATE


@pytest.mark.parametrize("title", ["e- FATURA", "e- FAТURA", "e-FАTURА"])
@pytest.mark.asyncio
async def test_einvoice_heading_with_ocr_homoglyphs_keeps_invoice_identity(title):
    text = f"ETTN: SYNTHETIC-ID\nMiktar Birim iskonto Orarн Fiyat\n9:S00 0,4000\ni<G USD\ni$ktinto\nTцtan\n{title}\n0,00 3.800,00\nUSD USD"
    record = DocumentReconciler().reconcile_text(text, filename="scan.pdf").documents[0]
    assert record.document_type == DocumentType.COMMERCIAL_INVOICE
    result = await DocumentTriageClassifier(llm_fallback_enabled=False).classify_pages([text], filename="scan.pdf")
    assert result.page_decisions[0].document_type == DocumentType.COMMERCIAL_INVOICE


def test_einvoice_mentioned_in_correspondence_does_not_create_invoice():
    text = "Email\nPlease send the e- FAТURA and check the ETTN and Fiyat fields."
    record = DocumentReconciler().reconcile_text(text, filename="mail.pdf").documents[0]
    assert record.document_type != DocumentType.COMMERCIAL_INVOICE
