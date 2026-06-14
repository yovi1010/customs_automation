from customs_assistant.batch.language_detection import detect_document_languages
from customs_assistant.core.config import get_config, reset_config, set_config


def test_portuguese_invoice_text_applies_portuguese_pack() -> None:
    """Portuguese OCR labels should activate Portuguese document signals."""

    context = detect_document_languages(
        """
        Fatura comercial
        Vendedor: Exportador A
        Comprador: Importador B
        Descrição Quantidade Preço unitário Preço total
        Total fatura: 1200.00 EUR
        """
    )

    assert "pt" in context.applied_language_packs
    assert "en" in context.applied_language_packs


def test_russian_invoice_text_applies_russian_pack() -> None:
    """Russian OCR labels should activate Russian document signals."""

    context = detect_document_languages(
        """
        Коммерческий инвойс
        Продавец: Экспортёр A
        Покупатель: Импортёр B
        Описание Количество Цена за единицу Общая цена
        Общая сумма: 1200.00 EUR
        """
    )

    assert "ru" in context.applied_language_packs
    assert "en" in context.applied_language_packs


def test_bulgarian_invoice_text_detected_above_threshold() -> None:
    """Bulgarian invoice labels should select the Bulgarian pack confidently."""

    context = detect_document_languages(
        """
        Фактура
        Продавач: София Експорт ООД
        Купувач: Дунав Импорт ЕООД
        Обща сума: 1200.00 EUR
        Описание: Пресни портокали
        """
    )

    assert context.detected_languages
    assert context.detected_languages[0].language == "bg"
    assert context.language_confidence >= 0.62
    assert context.applied_language_packs[:2] == ["bg", "en"]


def test_mixed_bulgarian_english_document_applies_bg_and_en() -> None:
    """Mixed international documents should keep English as an active pack."""

    context = detect_document_languages(
        """
        Фактура Commercial Invoice
        Продавач: Sofia Export Ltd
        Buyer: Danube Import Ltd
        Description: Fresh oranges
        Incoterms: CIF Varna
        Total: 1200.00 EUR
        """
    )

    assert "bg" in context.applied_language_packs
    assert "en" in context.applied_language_packs


def test_very_short_text_falls_back_to_english_and_default_locale() -> None:
    """Very short snippets should avoid brittle detection and use defaults."""

    config = get_config().model_copy(update={"document_default_locale": "bg"})
    set_config(config)

    context = detect_document_languages("Ref")

    assert context.detected_languages == []
    assert context.applied_language_packs == ["bg", "en"]
    reset_config()
