from customs_assistant.batch.ocr import DocumentExtractor


def test_ocr_transport_goods_fallback_extracts_bulgarian_product_label() -> None:
    """Bulgarian transport docs should recover product labels in OCR fallback."""

    extractor = DocumentExtractor()

    items = extractor._extract_transport_goods_items(
        """
        Международна товарителница CMR
        Превозвач: Балкан Транс
        От: София
        До: Виена
        Описание: Машинни части Тегло 120 kg
        """
    )

    assert len(items) == 1
    assert items[0]["description"] == "Машинни части"
    assert items[0]["value"] is None
    assert items[0]["manual_signoff_required"] is True


def test_ocr_transport_goods_fallback_preserves_german_and_english_behavior() -> None:
    """Existing German/English product labels should continue to work."""

    extractor = DocumentExtractor()

    german_items = extractor._extract_transport_goods_items(
        "Produkt 33 EWP Zitrusfrüchte Gewicht 0 / 0 750,00 EUR"
    )
    english_items = extractor._extract_transport_goods_items(
        "Product: Fresh oranges Weight 980 kg"
    )

    assert german_items[0]["description"] == "Zitrusfrüchte"
    assert english_items[0]["description"] == "Fresh oranges"
