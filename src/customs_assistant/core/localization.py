"""Language helpers shared by UI-facing LLM workflows."""

# ruff: noqa: RUF001

from __future__ import annotations

LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "bg": "Bulgarian",
}

TARIC_WEB_LANGUAGE_CODES: dict[str, str] = {
    "en": "en",
    "bg": "bg",
}

LOCALIZED_MESSAGES: dict[str, dict[str, str]] = {
    "chat.missing_message": {
        "en": "Message not found",
        "bg": "Съобщението не е намерено",
    },
    "chat.missing_user_message": {
        "en": "Error: No user message found to process.",
        "bg": "Грешка: Не е намерено потребителско съобщение за обработка.",
    },
    "classification.parser_fallback_description": {
        "en": "Predicted TARIC code (description extraction failed)",
        "bg": "Предложен TARIC код (описанието не можа да бъде извлечено)",
    },
    "classification.parser_failure_description": {
        "en": "Classification could not be determined automatically",
        "bg": "Класификацията не можа да бъде определена автоматично",
    },
    "classification.parser_fallback_clarification": {
        "en": "Could you provide more details about the item?",
        "bg": "Моля, предоставете повече детайли за стоката.",
    },
    "classification.parser_failure_reasoning": {
        "en": (
            "The classifier was unable to parse a valid TARIC code from the available "
            "information. Please review this item manually and provide additional details."
        ),
        "bg": (
            "Класификаторът не успя да извлече валиден TARIC код от наличната "
            "информация. Моля, прегледайте стоката ръчно и добавете още детайли."
        ),
    },
    "classification.clarification_default": {
        "en": "Please provide more details.",
        "bg": "Моля, предоставете повече детайли.",
    },
    "classification.best_guess_description": {
        "en": "Best-guess classification - clarification needed",
        "bg": "Предварителна класификация - нужно е уточнение",
    },
    "classification.deterministic_followup_missing_result": {
        "en": "I need a classification result before I can explain or compare it.",
        "bg": "Нужен ми е резултат от класификация, преди да мога да го обясня или сравня.",
    },
    "classification.deterministic_followup_unsupported": {
        "en": "What product fact or classification question should I focus on?",
        "bg": "Върху кой факт за продукта или въпрос за класификацията да се фокусирам?",
    },
    "classification.deterministic_followup_comparison_with_evidence": {
        "en": (
            "The current result is {code}: {description}.\n\n"
            "Comparison evidence I found:\n{evidence}"
        ),
        "bg": (
            "Текущият резултат е {code}: {description}.\n\n"
            "Намерени доказателства за сравнение:\n{evidence}"
        ),
    },
    "classification.deterministic_followup_no_comparison_evidence": {
        "en": (
            "I do not have authoritative evidence for that comparison code in the "
            "current context. Share the code description or a product distinction "
            "and I can compare it safely."
        ),
        "bg": (
            "Нямам авторитетно доказателство за този код за сравнение в текущия "
            "контекст. Споделете описание на кода или разграничителна характеристика "
            "на продукта и ще го сравня безопасно."
        ),
    },
    "classification.deterministic_followup_current_result": {
        "en": (
            "The current result is {code}: {description}. "
            "The recorded reasoning is: {reasoning}"
        ),
        "bg": (
            "Текущият резултат е {code}: {description}. "
            "Записаната обосновка е: {reasoning}"
        ),
    },
    "classification.unsupported_claim_replacement": {
        "en": "I don't have authoritative data for that from the current evidence",
        "bg": "Нямам авторитетни данни за това в текущите доказателства",
    },
    "valuation.invoice_analysis_failed": {
        "en": "Failed to analyze invoice",
        "bg": "Анализът на фактурата е неуспешен",
    },
    "valuation.relationship_assessment_failed": {
        "en": "Assessment failed due to error. Assuming related as a precaution.",
        "bg": "Оценката е неуспешна поради грешка. Приема се свързаност като предпазна мярка.",
    },
    "valuation.missing_data_failed": {
        "en": "Failed to process missing data: {error}",
        "bg": "Неуспешна обработка на липсващите данни: {error}",
    },
    "valuation.base_price_blocked": {
        "en": (
            "BLOCKED: Invoice base price could not be determined from the document. "
            "Please provide the total invoice value manually."
        ),
        "bg": (
            "BLOCKED: Основната стойност по фактурата не можа да бъде определена от документа. "
            "Моля, въведете общата стойност по фактурата ръчно."
        ),
    },
    "valuation.invoice_date_blocked": {
        "en": (
            "BLOCKED: Invoice date is missing or ambiguous. Provide the "
            "document invoice date before valuation and duty-rate lookup."
        ),
        "bg": (
            "BLOCKED: Датата на фактурата липсва или е неясна. "
            "Посочете датата на фактурата от документа преди оценка и проверка на митническата ставка."
        ),
    },
    "valuation.currency_blocked": {
        "en": (
            "BLOCKED: Invoice currency is missing or ambiguous. Provide the "
            "document invoice currency before valuation and duty-rate lookup."
        ),
        "bg": (
            "BLOCKED: Валутата на фактурата липсва или е неясна. "
            "Посочете валутата от документа преди оценка и проверка на митническата ставка."
        ),
    },
    "origin.failure_fallback": {
        "en": "Non-preferential origin could not be determined due to a technical error.",
        "bg": "Непреференциалният произход не можа да бъде определен поради техническа грешка.",
    },
    "origin.llm_failed_rule": {
        "en": "Art. 60 - assessment failed",
        "bg": "Art. 60 - оценката е неуспешна",
    },
    "origin.llm_failed_processing": {
        "en": "LLM call failed",
        "bg": "LLM заявката е неуспешна",
    },
    "origin.no_hs_fallback": {
        "en": (
            "Origin could not be determined: HS code classification failed. "
            "Please provide more details and reclassify."
        ),
        "bg": (
            "Произходът не можа да бъде определен: класификацията по HS код е неуспешна. "
            "Моля, добавете повече детайли и прекласифицирайте."
        ),
    },
    "origin.batch_failure": {
        "en": "Origin determination failed: {error}",
        "bg": "Определянето на произхода е неуспешно: {error}",
    },
}


def normalize_language_code(language: str | None) -> str:
    """Return a supported language code for UI-facing model output.

    Args:
        language: Optional ISO-like language code from the session or batch job.

    Returns:
        Supported two-letter language code, defaulting to ``"en"``.

    Raises:
        None.
    """

    code = (language or "en").strip().lower()
    return code if code in LANGUAGE_NAMES else "en"


def language_name(language: str | None) -> str:
    """Return the English display name for a supported language code.

    Args:
        language: Optional ISO-like language code.

    Returns:
        Language name suitable for inclusion in cross-provider prompts.

    Raises:
        None.
    """

    return LANGUAGE_NAMES[normalize_language_code(language)]


def prompt_response_instruction(language: str | None) -> str:
    """Return a consistent language instruction for LLM prompts.

    Args:
        language: Optional ISO-like language code.

    Returns:
        Prompt instruction preserving machine-readable schema values while
        localizing user-facing text.

    Raises:
        None.
    """

    name = language_name(language)
    return (
        f"Respond in {name}. Keep JSON keys, enum values, codes, currency codes, "
        "country codes, and cited source excerpts exactly as requested. Translate "
        f"user-facing explanations, rationales, questions, and descriptions into {name}."
    )


def localized_message(key: str, language: str | None, **values: object) -> str:
    """Return a localized message for deterministic user-facing fallback copy.

    Args:
        key: Dot-separated message key.
        language: Optional ISO-like language code.
        **values: Optional format values for the message template.

    Returns:
        Localized message text. Unknown keys fall back to a humanized key suffix.

    Raises:
        None.
    """

    lang = normalize_language_code(language)
    by_language = LOCALIZED_MESSAGES.get(key)
    if by_language is None:
        return key.split(".")[-1].replace("_", " ").title()

    template = by_language.get(lang) or by_language.get("en") or ""
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return template


def taric_web_language(language: str | None) -> str:
    """Return a DDS2 TARIC web language parameter.

    Args:
        language: Optional workflow language code.

    Returns:
        TARIC-supported web language code, falling back to ``"en"``.

    Raises:
        None.
    """

    code = (language or "en").strip().lower()
    return TARIC_WEB_LANGUAGE_CODES.get(code, "en")
