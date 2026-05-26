# ruff: noqa: RUF001

import pytest

from customs_assistant.batch.document_intelligence import DocumentTriageClassifier, DocumentType

MULTILINGUAL_CORPUS: dict[str, tuple[str, str]] = {
    "bg": (
        "Фактура\nПродавач: A\nКупувач: B\nОписание Количество Единична цена Обща цена\nСтоки 1 10.00 10.00 EUR\nОбща сума: 10.00 EUR",
        "CMR товарителница\nПревозвач: A\nОт: София\nДо: Виена\nКамион: CB1234AB",
    ),
    "en": (
        "Commercial Invoice\nSeller: A\nBuyer: B\nDescription Quantity Unit Price Total Price\nGoods 1 10.00 10.00 EUR\nInvoice Total: 10.00 EUR",
        "CMR Road Consignment Note\nCarrier: A\nFrom: Sofia\nTo: Vienna\nTruck: CB1234AB",
    ),
    "de": (
        "Handelsrechnung\nVerkäufer: A\nKäufer: B\nBeschreibung Menge Einzelpreis Gesamtpreis\nWare 1 10.00 10.00 EUR\nGesamtbetrag: 10.00 EUR",
        "CMR Internationaler Frachtbrief\nFrachtführer: A\nVon: Sofia\nNach: Wien\nLKW: CB1234AB",
    ),
    "fr": (
        "Facture commerciale\nVendeur: A\nAcheteur: B\nDescription Quantité Prix unitaire Prix total\nMarchandise 1 10.00 10.00 EUR\nTotal facture: 10.00 EUR",
        "CMR Lettre de voiture\nTransporteur: A\nDe: Sofia\nÀ: Vienne\nCamion: CB1234AB",
    ),
    "it": (
        "Fattura commerciale\nVenditore: A\nAcquirente: B\nDescrizione Quantità Prezzo unitario Prezzo totale\nMerce 1 10.00 10.00 EUR\nTotale fattura: 10.00 EUR",
        "CMR Lettera di vettura\nVettore: A\nDa: Sofia\nA: Vienna\nCamion: CB1234AB",
    ),
    "es": (
        "Factura comercial\nVendedor: A\nComprador: B\nDescripción Cantidad Precio unitario Precio total\nMercancía 1 10.00 10.00 EUR\nTotal factura: 10.00 EUR",
        "CMR Carta de porte\nTransportista: A\nDesde: Sofia\nA: Viena\nCamión: CB1234AB",
    ),
    "ro": (
        "Factură comercială\nVânzător: A\nCumpărător: B\nDescriere Cantitate Preț unitar Preț total\nMarfă 1 10.00 10.00 EUR\nTotal factură: 10.00 EUR",
        "CMR Scrisoare de trăsură\nTransportator: A\nDe la: Sofia\nCătre: Viena\nCamion: CB1234AB",
    ),
    "pl": (
        "Faktura handlowa\nSprzedawca: A\nKupujący: B\nOpis Ilość Cena jednostkowa Cena całkowita\nTowar 1 10.00 10.00 EUR\nSuma faktury: 10.00 EUR",
        "CMR List przewozowy\nPrzewoźnik: A\nOd: Sofia\nDo: Wiedeń\nCiężarówka: CB1234AB",
    ),
    "hr": (
        "Komercijalna faktura\nProdavatelj: A\nKupac: B\nOpis Količina Jedinična cijena Ukupna cijena\nRoba 1 10.00 10.00 EUR\nUkupno: 10.00 EUR",
        "CMR Teretni list\nPrijevoznik: A\nOd: Sofia\nDo: Beč\nKamion: CB1234AB",
    ),
    "cs": (
        "Obchodní faktura\nProdávající: A\nKupující: B\nPopis Množství Jednotková cena Celková cena\nZboží 1 10.00 10.00 EUR\nCelkem: 10.00 EUR",
        "CMR Nákladní list\nDopravce: A\nOd: Sofia\nDo: Vídeň\nKamion: CB1234AB",
    ),
    "hu": (
        "Kereskedelmi számla\nEladó: A\nVevő: B\nLeírás Mennyiség Egységár Teljes ár\nÁru 1 10.00 10.00 EUR\nÖsszesen: 10.00 EUR",
        "CMR Fuvarlevél\nFuvarozó: A\nTól: Sofia\nIg: Bécs\nTeherautó: CB1234AB",
    ),
    "el": (
        "Εμπορικό τιμολόγιο\nΠωλητής: A\nΑγοραστής: B\nΠεριγραφή Ποσότητα Τιμή μονάδας Συνολική τιμή\nΕμπόρευμα 1 10.00 10.00 EUR\nΣύνολο: 10.00 EUR",
        "CMR Φορτωτική\nΜεταφορέας: A\nΑπό: Sofia\nΠρος: Vienna\nΦορτηγό: CB1234AB",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("language_code", sorted(MULTILINGUAL_CORPUS))
async def test_multilingual_invoice_and_transport_corpus_avoids_unknown(
    language_code: str,
) -> None:
    """Two-document corpus per supported language should avoid false UNKNOWN."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    invoice_text, transport_text = MULTILINGUAL_CORPUS[language_code]

    invoice = await classifier.classify_document(
        invoice_text,
        filename=f"{language_code}_invoice.txt",
    )
    transport = await classifier.classify_document(
        transport_text,
        filename=f"{language_code}_transport.txt",
    )

    assert invoice.document_type == DocumentType.COMMERCIAL_INVOICE
    assert transport.document_type in {
        DocumentType.CMR,
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.FREIGHT_INVOICE,
    }
    assert invoice.missing_signals == []
