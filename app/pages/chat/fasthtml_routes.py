import ast
import html
import json
import re
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlencode

from fasthtml.common import *

from app.i18n import get_lang, t
from app.pages.shared.citations import (
    SourceCitationCard,
    coerce_source_citation,
    render_source_citation_card,
)
from app.pages.shared.design_system import render_flush_accordion, render_risk_badge
from customs_assistant.core.display import format_taric_display
from customs_assistant.core.localization import taric_web_language

ECJ_DISPLAY_MIN_SCORE = 0.8
BTI_INACTIVE_STATUSES = {
    "cancelled",
    "canceled",
    "expired",
    "invalid",
    "invalidated",
    "not valid",
    "outdated",
    "revoked",
}


def get_taric_url(taric_code, lang=None):
    """Build a link to the EU TARIC measures page for a given code."""
    clean = "".join(filter(str.isdigit, taric_code))
    lang = taric_web_language(lang or get_lang())
    return f"https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp?Taric={clean}&Lang={lang}&GoodsText=&Domain=TARIC&MeasType=&StartPub=&EndPub=&MeasExpr=&DatePicker="


def get_bti_url(bti_reference, lang=None):
    """Build a link to the EU EBTI consultation page for a BTI reference."""
    reference = str(bti_reference or "").strip()
    if not reference:
        return ""
    web_lang = taric_web_language(lang or get_lang())
    params = [
        ("Lang", web_lang),
        ("Lang", web_lang),
        ("refcountry", ""),
        ("reference", reference),
        ("valstartdate1", ""),
        ("valstartdate", ""),
        ("valstartdateto1", ""),
        ("valstartdateto", ""),
        ("valenddate1", ""),
        ("valenddate", ""),
        ("valenddateto1", ""),
        ("valenddateto", ""),
        ("suppldate1", ""),
        ("suppldate", ""),
        ("nomenc", ""),
        ("nomencto", ""),
        ("keywordsearch1", ""),
        ("keywordsearch", ""),
        ("specialkeyword", ""),
        ("keywordmatchrule", "OR"),
        ("excludekeywordsearch1", ""),
        ("excludekeywordsearch", ""),
        ("excludespecialkeyword", ""),
        ("descript", ""),
        ("orderby", "0"),
        ("Expand", "true"),
        ("offset", "1"),
        ("viewVal", ""),
        ("isVisitedRef", "true"),
        ("allRecords", "0"),
        ("showProgressBar", "false"),
    ]
    query = urlencode(params)
    return f"https://ec.europa.eu/taxation_customs/dds2/ebti/ebti_consultation.jsp?{query}"


def format_taric_code(value: object) -> str:
    """Format TARIC/CN codes with DESIGN.md dotted grouping.

    Args:
        value: Raw TARIC, CN, or masked BTI nomenclature code.

    Returns:
        Dotted TARIC/CN code when the value is code-like, otherwise the
        original display text.

    Raises:
        None.
    """

    return format_taric_display(value)


def _normalized_bti_code_digits(value: object) -> str:
    """Return visible BTI/TARIC digits capped at TARIC code length.

    Args:
        value: Raw TARIC, CN, or masked eBTI nomenclature code.

    Returns:
        Up to ten visible digits, preserving masked BTI specificity.

    Raises:
        None.
    """

    text = str(value or "").strip().replace(" ", "").replace(".", "")
    masked_match = re.match(r"^(\d{4,10})\*+", text)
    if masked_match:
        return masked_match.group(1)
    return "".join(character for character in text if character.isdigit())[:10]


def _bti_code_matches_selected(
    selected_code: object,
    candidate_code: object,
    *,
    min_match_digits: int = 8,
) -> bool:
    """Return whether a BTI code is display-compatible with the selected code.

    Args:
        selected_code: Final selected HS/CN/TARIC code.
        candidate_code: BTI nomenclature code being considered for display.
        min_match_digits: Minimum comparable specificity required.

    Returns:
        True when the codes match at the available CN/TARIC specificity.

    Raises:
        None.
    """

    target = _normalized_bti_code_digits(selected_code)
    candidate = _normalized_bti_code_digits(candidate_code)
    comparison_length = min(len(target), len(candidate), 10)
    if comparison_length < min_match_digits:
        return False
    return target[:comparison_length] == candidate[:comparison_length]


def _bti_code_related_to_selected(
    selected_code: object,
    candidate_code: object,
    *,
    min_match_digits: int = 8,
) -> bool:
    """Return whether a BTI code shares CN-level ancestry with the selected code.

    Args:
        selected_code: Final selected HS/CN/TARIC code.
        candidate_code: BTI nomenclature or affected warning code.
        min_match_digits: Prefix length used to define relatedness.

    Returns:
        True when both codes are specific enough and share the prefix.

    Raises:
        None.
    """

    target = _normalized_bti_code_digits(selected_code)
    candidate = _normalized_bti_code_digits(candidate_code)
    if len(target) < min_match_digits or len(candidate) < min_match_digits:
        return False
    return target[:min_match_digits] == candidate[:min_match_digits]


def _render_inline_markdown(text: str) -> str:
    """Render inline markdown while escaping raw HTML."""

    rendered = html.escape(text, quote=False)
    rendered = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", rendered)
    rendered = re.sub(r"\*(.+?)\*", r"<em>\1</em>", rendered)
    rendered = re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"<em>\1</em>", rendered)
    return rendered


def _render_markdown(text):
    """Convert supported markdown text to HTML for display in assistant bubbles."""
    if not text:
        return ""

    blocks: list[str] = []
    paragraph_lines: list[str] = []
    list_items: list[str] = []
    list_kind = "ul"

    def flush_paragraph() -> None:
        if paragraph_lines:
            blocks.append(f"<p>{'<br>'.join(paragraph_lines)}</p>")
            paragraph_lines.clear()

    def flush_list() -> None:
        nonlocal list_kind
        if list_items:
            blocks.append(f"<{list_kind}>{''.join(list_items)}</{list_kind}>")
            list_items.clear()
        list_kind = "ul"

    for raw_line in str(text).splitlines():
        line = raw_line.strip()
        if not line:
            flush_paragraph()
            flush_list()
            continue
        if line.startswith("### "):
            flush_paragraph()
            flush_list()
            blocks.append(f"<h3>{_render_inline_markdown(line[4:].strip())}</h3>")
            continue
        if line.startswith("## "):
            flush_paragraph()
            flush_list()
            blocks.append(f"<h2>{_render_inline_markdown(line[3:].strip())}</h2>")
            continue
        if line.startswith("- "):
            flush_paragraph()
            if list_items and list_kind != "ul":
                flush_list()
            list_kind = "ul"
            list_items.append(f"<li>{_render_inline_markdown(line[2:].strip())}</li>")
            continue
        ordered_match = re.match(r"^\d+\.\s+(.+)$", line)
        if ordered_match:
            flush_paragraph()
            if list_items and list_kind != "ol":
                flush_list()
            list_kind = "ol"
            list_items.append(
                f"<li>{_render_inline_markdown(ordered_match.group(1).strip())}</li>"
            )
            continue
        flush_list()
        paragraph_lines.append(_render_inline_markdown(line))

    flush_paragraph()
    flush_list()
    return "".join(blocks)


def _attachment_filenames_from_message(content: object) -> list[str]:
    """Extract filenames from upload notice messages shown in chat history."""

    text = str(content or "").strip()
    lowered = text.lower()
    prefixes = (
        "uploaded origin evidence:",
        "uploaded valuation documents:",
        "uploaded file:",
        "uploaded files:",
    )
    if not any(lowered.startswith(prefix) for prefix in prefixes):
        return []
    _, _, raw_filenames = text.partition(":")
    filenames = [
        part.strip()
        for part in re.split(r"[,;\n]+", raw_filenames)
        if part.strip()
    ]
    return filenames


def _attachment_filenames_from_data(data: dict | None) -> list[str]:
    """Extract attachment filenames from structured message data."""

    filenames: list[str] = []
    for attachment in _as_list((data or {}).get("attachments")):
        attachment_data = _as_dict(attachment) or {}
        filename = str(attachment_data.get("filename") or "").strip()
        if filename and filename not in filenames:
            filenames.append(filename)
    return filenames


def _visible_user_text(content: object) -> str:
    """Return user text without backend-only upload routing markers."""

    lines: list[str] = []
    for line in str(content or "").splitlines():
        lowered = line.strip().lower()
        if lowered.startswith(
            (
                "uploaded origin evidence:",
                "uploaded valuation documents:",
                "uploaded file:",
                "uploaded files:",
            )
        ):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _attachment_meta(filename: str) -> str:
    """Return compact file metadata available from a chat upload notice."""

    suffix = Path(filename).suffix.strip(".").upper()
    return suffix or "FILE"


def _AttachmentCard(filename: str):
    """Render a compact attachment chip inside a user chat bubble."""

    return Div(
        I(cls="bi bi-paperclip vibe-attachment-icon"),
        Span(filename, cls="vibe-attachment-name"),
        Span(_attachment_meta(filename), cls="vibe-attachment-meta"),
        cls="vibe-attachment-card",
    )


_DISPLAY_NAME_OVERRIDES: dict[str, str] = {
    "atr": "A.TR",
    "eur1": "EUR.1",
    "eur_1": "EUR.1",
    "eur-med": "EUR-MED",
    "eur_med": "EUR-MED",
    "form_a": "Form A",
    "invoice_declaration": "Invoice Declaration",
    "non_alteration": "Non-Alteration",
    "origin_declaration": "Origin Declaration",
    "rex": "REX",
    "statement_on_invoice": "Statement on Invoice",
    "statement_on_origin": "Statement on Origin",
    "supplier_declaration": "Supplier Declaration",
}

_BG_DISPLAY_NAME_OVERRIDES: dict[str, str] = {
    "atr": "A.TR",
    "eur1": "EUR.1",
    "eur_1": "EUR.1",
    "eur-med": "EUR-MED",
    "eur_med": "EUR-MED",
    "form_a": "Form A",
    "invoice_declaration": "Декларация върху фактура",
    "non_alteration": "Неманипулация",
    "origin_declaration": "Декларация за произход",
    "rex": "REX",
    "statement_on_invoice": "Декларация върху фактура",
    "statement_on_origin": "Изявление за произход",
    "supplier_declaration": "Декларация от доставчика",
}


def _display_name(value: object) -> str:
    """Return a human-readable label for enum-like backend values."""

    text = str(value or "").strip()
    if not text:
        return ""
    normalized = text.casefold().replace(" ", "_")
    if _is_bg() and normalized in _BG_DISPLAY_NAME_OVERRIDES:
        return _BG_DISPLAY_NAME_OVERRIDES[normalized]
    if normalized in _DISPLAY_NAME_OVERRIDES:
        return _DISPLAY_NAME_OVERRIDES[normalized]
    if "_" not in text and not re.fullmatch(r"[a-z0-9_-]+", text):
        return text

    words = re.split(r"[_\-\s]+", text)
    small_words = {"and", "or", "of", "on", "the", "to"}
    display_words = []
    for index, word in enumerate(words):
        if not word:
            continue
        lower_word = word.casefold()
        if index > 0 and lower_word in small_words:
            display_words.append(lower_word)
        elif lower_word in {"eu", "hs", "mfn", "taric", "bom"}:
            display_words.append(lower_word.upper())
        else:
            display_words.append(lower_word.capitalize())
    return " ".join(display_words) or text


def _is_bg() -> bool:
    """Return whether the active UI language is Bulgarian."""

    return get_lang() == "bg"


_BG_UI_TEXT: dict[str, str] = {
    "additional_origin_evidence": "Допълнителни доказателства за произход",
    "agreement": "Споразумение",
    "amount_eur": "Сума (EUR)",
    "awaiting_full_code": "Очаква се пълен код...",
    "bti_binding_on_user": "Тази ОТИ изглежда съответства на вносителя и срока на валидност, затова може да обвързва митническите органи за тези стоки.",
    "bti_decision": "ОТИ решение",
    "bti_expired": "Тази ОТИ е изтекла и не трябва да повишава увереността в класификацията без отделен правен преглед.",
    "bti_persuasive_only": "Тази ОТИ е издадена на друго лице и има само ориентировъчна стойност. Тя не обвързва митническите органи за вашите стоки.",
    "bti_status_unknown": "Обвързващият статус на ОТИ не може да бъде определен от наличните метаданни.",
    "chapter": "Глава",
    "classification_review_warning": "Предупреждение за преглед на класификацията",
    "cn_code": "КН код",
    "code": "Код",
    "country": "Държава",
    "currency": "Валута",
    "currency_conversion": "Валутно преобразуване",
    "developer_logs": "Разработчески дневник",
    "display_enrichment_citations": "Цитати за визуално обогатяване",
    "display_enrichment_detail": "{count} цитат(а), добавени след решението за класификация само за визуализация.",
    "duty_amount_pending": "Размер на митото: не е наличен без митническа ставка",
    "duty_expression": "Израз на митото",
    "duty_rate": "Митническа ставка",
    "duty_rate_pending": "Митническа ставка: В очакване на данни",
    "ecb_reference_rate_where_available": "Референтен курс на ЕЦБ, когато е наличен",
    "ecj_ruling": "Решение на СЕС",
    "ecj_rulings": "Решения на СЕС",
    "estimated_duty": "Прогнозно мито",
    "eu_taric_source_for": "Официален източник TARIC на ЕС за {value}.",
    "exchange_rate_used": "Използван обменен курс",
    "final_code_bti_decisions": "ОТИ решения за крайния код",
    "heading": "Позиция",
    "high_confidence": "Висока увереност",
    "justification": "Обосновка: ",
    "legal_notes_used": "Използвани правни бележки",
    "legal_citations": "Правни цитати",
    "low_confidence": "Ниска увереност",
    "manual_review_recommended": "Подобни ОТИ прецеденти сочат към различни кандидат-кодове. Препоръчва се ръчен преглед.",
    "medium_confidence": "Средна увереност",
    "missing": "Липсва",
    "missing_information": "Липсваща информация",
    "no_alternatives_recorded": "Няма записани алтернативи.",
    "no_calculation_steps": "Няма записани стъпки на изчисление.",
    "no_explanation": "Няма предоставено обяснение.",
    "non_preferential_duty_rate": "Непреференциална митническа ставка",
    "official": "официален",
    "origin_evidence_checklist": "Списък с доказателства за произход",
    "origin_diagnostics": "Диагностика на произхода",
    "pending": "Чака се",
    "post_classification_display_only": "само визуално обогатяване след класификация",
    "pre_classification_candidate_search": "Предварително търсене на кандидат-кодове",
    "pre_classification_bti_candidates": "ОТИ кандидати преди класификацията",
    "pre_classification_evidence": "Предварителни доказателства за класификация",
    "preferential_duty_rate": "Преференциална митническа ставка",
    "precedent_items_before_reasoning": "{count} кандидат-елемент(а), извлечени преди обосновката",
    "candidate_search_not_final_support": "Използва се като вход към обосновката, не като окончателна правна опора.",
    "precedent_items_across": " Кандидат-кодове: {codes}.",
    "references": "{count} източника",
    "relevance": "Релевантност",
    "regulatory_measures": "Регулаторни мерки",
    "source_citation": "Цитат",
    "source_excerpt_unavailable_bg": "Резюмето на източника не е налично на български.",
    "source_references": "Източници",
    "sources_checks": "Източници и решения",
    "status": "Статус",
    "document_coverage": "Покритие на документите",
    "subheading": "Подпозиция",
    "taric_duty_measures": "TARIC мита и мерки",
    "taric_measures_nomenclature": "TARIC мерки и номенклатура",
    "ucc_valuation_method": "Метод за митническа стойност по МКС",
    "valuation_citation": "Цитат за митническа стойност",
    "valuation_sources": "Източници за митническата стойност",
    "view_less": "Виж по-малко",
    "view_more": "Виж повече",
    "view_taric_database": "Отвори в базата данни TARIC на ЕС",
    "copy_taric_code": "Копирай TARIC кода",
    "warning_aria": "Предупреждение: {title}",
    "non_preferential_companion": "Непреференциална съпътстваща проверка",
    "non_preferential_companion_note": "Това е отделна проверка по чл. 60 и не отменя преференциалния статус по-горе.",
    "annex_22_01_review_required": "Нужен е преглед по списъчните правила на Приложение 22-01",
    "annex_22_02_certificate_may_be_required": "Може да е нужен сертификат по Приложение 22-02",
    "undetermined": "Неопределено",
}


def _ui_text(key: str, english: str, **values: object) -> str:
    """Return localized UI chrome text for chat result panels."""

    template = _BG_UI_TEXT.get(key, english) if _is_bg() else english
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return template


def _confidence_title(confidence_label: str) -> str:
    """Return localized confidence alert title for a normalized level."""

    normalized = confidence_label.upper()
    if normalized == "HIGH":
        return _ui_text("high_confidence", "High Confidence")
    if normalized == "MEDIUM":
        return _ui_text("medium_confidence", "Medium Confidence")
    if normalized == "LOW":
        return _ui_text("low_confidence", "Low Confidence")
    return confidence_label.title()


def _localized_status_text(status: object) -> str:
    """Return a compact localized status label."""

    status_text = _present_text(status) or "not_applicable"
    status_key = status_text.strip().lower()
    if not _is_bg():
        return status_key.replace("_", " ").title()
    labels = {
        "selected": "Избрано",
        "present": "Налично",
        "declared": "Декларирано",
        "confirmed": "Потвърдено",
        "attempted": "Проверено",
        "awaiting_data": "Очакват се данни",
        "needs_review": "Нужен е преглед",
        "missing": "Липсва",
        "blocked": "Блокирано",
        "not_applicable": "Неприложимо",
        "skipped": "Пропуснато",
        "official": "официален",
        "reviewed": "прегледано",
        "persuasive_precedent": "ориентировъчен прецедент",
        "binding_on_user": "обвързва потребителя",
        "persuasive_only": "само ориентировъчно",
        "expired": "изтекло",
        "status_pending": "В процес",
        "status_missing_info": "Изисква пояснение",
        "status_closed_non_pref": "Непреференциален",
        "status_completed_with_reservations": "Приключено с резерви",
        "closed_non_pref": "Непреференциален",
        "completed_with_reservations": "Приключено с резерви",
        "non_preferential": "Непреференциален",
    }
    return labels.get(status_key, status_key.replace("_", " "))


def _localized_relevance_text(value: object) -> str:
    """Localize deterministic ECJ relevance snippets where possible."""

    text = _present_text(value)
    if not text or not _is_bg():
        return text
    return re.sub(
        r"(?i)\bsimilarity score\s*:",
        "Оценка на сходство:",
        text,
    )


def _localized_origin_panel_text(value: object) -> str:
    """Return Bulgarian panel copy for known Origin fallback phrases."""

    text = _present_text(value)
    if not text or not _is_bg():
        return text
    lowered = text.casefold()
    if (
        "proof of origin is available under eu-japan economic partnership agreement" in lowered
        and "goods travelled directly from" in lowered
    ):
        return (
            "Налично е доказателство за произход по Споразумението за икономическо "
            "партньорство ЕС-Япония и стоките са транспортирани директно от Япония. "
            "Преференциалното тарифно третиране е приложимо, ако изявлението или "
            "декларацията за произход е валидна, идентификаторът на износителя е "
            "валиден, когато се изисква, и записите за произход са съхранени."
        )
    if "direct transport was confirmed by the user" in lowered:
        return "Директният транспорт е потвърден от потребителя."
    if lowered.startswith("authoritative origin corpus:"):
        return (
            "Авторитетният корпус за произход съдържа текстове на споразумението, "
            "продуктово-специфични правила и основни правила за произход."
        )
    mappings = (
        ("accepted:", "Прието:"),
        ("recommended:", "Препоръчано:"),
        ("approved exporter status may be required.", "Може да се изисква статус на одобрен износител."),
        (
            "bill of materials with component origin and value breakdown",
            "BOM/списък на материалите с произход и стойност на компонентите",
        ),
        (
            "hs codes of non-originating input materials",
            "HS кодове на непроизхождащите материали",
        ),
        (
            "direct transport or non-manipulation evidence",
            "доказателство за директен транспорт или неманипулация",
        ),
        ("valid proof of origin", "валидно доказателство за произход"),
        ("manufacturing operations", "описание на производствените операции"),
        (
            "preference claim is unsupported without the missing origin evidence",
            "Преференциална претенция не е подкрепена без липсващите доказателства за произход",
        ),
        (
            "use mfn/non-preferential treatment for valuation unless evidence is later supplied",
            "За митническата стойност използвайте MFN/непреференциално третиране, освен ако доказателството не бъде представено по-късно",
        ),
        (
            "this is a preliminary origin assessment until bom, production steps, and supplier evidence are complete",
            "Това е предварителна оценка на произхода, докато BOM, производствените стъпки и доказателствата от доставчика не бъдат комплектовани",
        ),
        (
            "preferential origin is not supportable without direct transport or non-manipulation evidence",
            "Преференциален произход не е подкрепен без доказателство за директен транспорт или неманипулация",
        ),
        (
            "use non-preferential origin unless valid evidence is later supplied and reviewed",
            "Използвайте непреференциален произход, освен ако по-късно не бъде представено и прегледано валидно доказателство",
        ),
    )
    translated = text
    for raw, friendly in mappings:
        translated = re.sub(re.escape(raw), friendly, translated, flags=re.IGNORECASE)
    if translated != text:
        return translated
    if any(
        marker in lowered
        for marker in (
            "authoritative origin corpus",
            "direct transport",
            "missing",
            "preference claim",
            "mfn",
            "supplier evidence",
        )
    ):
        return "Нужно е допълнително доказателство за произход преди преференциално третиране."
    return text


_INCOTERM_CODES = {
    "EXW",
    "FCA",
    "FAS",
    "FOB",
    "CFR",
    "CIF",
    "CPT",
    "CIP",
    "DAP",
    "DPU",
    "DDP",
    "DAT",
}


def _looks_conversational_panel_value(text: str) -> bool:
    """Return whether a supposed data value contains a prompt or question."""

    lowered = text.casefold()
    markers = (
        "?",
        "какви данни",
        "какво липсва",
        "липсват",
        "моля",
        "provide",
        "please",
        "missing",
        "what data",
        "do you",
    )
    return any(marker in lowered for marker in markers)


def _clean_panel_incoterm(value: object) -> str:
    """Return only an Incoterm code for draft valuation rows."""

    text = _present_text(value)
    if not text:
        return ""
    upper = text.upper()
    for code in _INCOTERM_CODES:
        if re.match(rf"^{code}\b", upper):
            return code
    return "" if _looks_conversational_panel_value(text) else text


def _clean_panel_place(value: object) -> str:
    """Return a named-place value only when it is not conversational text."""

    text = _present_text(value)
    if not text or _looks_conversational_panel_value(text):
        return ""
    if re.search(
        (
            r"\b(?:country of origin|origin country|държава на произход|"
            r"държавата на произход|страна на произход|страната на произход)\b"
        ),
        text,
        flags=re.IGNORECASE,
    ):
        return ""
    return text


_BG_HIERARCHY_DESCRIPTION_OVERRIDES: dict[str, str] = {
    "39": "Пластмаси и пластмасови изделия",
    "3901": "Полимери на етилена в първични форми",
    "3901.20": "Полиетилен с относителна плътност, равна или по-голяма от 0,94",
    "390120": "Полиетилен с относителна плътност, равна или по-голяма от 0,94",
    "3901.20.90": "Друг",
    "39012090": "Друг",
    "3904": "Полимери на винилхлорида или на други халогенирани олефини в първични форми",
    "3904.10": "Поли(винилхлорид), несмесен с други вещества",
    "390410": "Поли(винилхлорид), несмесен с други вещества",
    "61": "Облекла и допълнения за облекла, трикотажни или плетени",
    "6109": "Тениски, фланелки и други долни фланелки, трикотажни или плетени",
    "6109.10": "От памук",
    "610910": "От памук",
    "87": (
        "Автомобили, трактори, мотоциклети и други сухопътни превозни средства; "
        "техните части и принадлежности"
    ),
    "8703": (
        "Автомобили и други моторни превозни средства, предназначени главно за "
        "превоз на хора, включително автомобили тип break и състезателни автомобили"
    ),
    "8703.21": (
        "С бутален двигател с искрово запалване и работен обем на цилиндрите "
        "не повече от 1 000 cm3"
    ),
    "870321": (
        "С бутален двигател с искрово запалване и работен обем на цилиндрите "
        "не повече от 1 000 cm3"
    ),
    "8703.22": (
        "С бутален двигател с искрово запалване и работен обем на цилиндрите "
        "над 1 000 cm3, но не повече от 1 500 cm3"
    ),
    "870322": (
        "С бутален двигател с искрово запалване и работен обем на цилиндрите "
        "над 1 000 cm3, но не повече от 1 500 cm3"
    ),
    "8703.22.90": "Употребявани",
    "87032290": "Употребявани",
    "8703.23": (
        "С бутален двигател с искрово запалване и работен обем на цилиндрите "
        "над 1 500 cm3, но не повече от 3 000 cm3"
    ),
    "870323": (
        "С бутален двигател с искрово запалване и работен обем на цилиндрите "
        "над 1 500 cm3, но не повече от 3 000 cm3"
    ),
    "8703.23.90": "Употребявани",
    "87032390": "Употребявани",
    "85": (
        "Електрически машини и апарати, електроматериали и техните части; "
        "апарати за записване или възпроизвеждане на звук, апарати за записване "
        "или възпроизвеждане на телевизионно изображение и звук и части и "
        "принадлежности за тези апарати"
    ),
    "8507": "Електрически акумулатори, включително техните сепаратори, дори с квадратна или правоъгълна форма",
    "8507.60": "Литиево-йонни",
    "850760": "Литиево-йонни",
    "44": "Дървен материал и изделия от дървен материал; дървени въглища",
    "4415": (
        "Опаковъчни каси, кутии, щайги, барабани и подобни опаковки от дърво; "
        "макари за кабели от дърво; палети, бокс-палети и други товарни платформи "
        "от дърво; палетни надставки от дърво"
    ),
    "4415.20": "Палети, бокс-палети и други товарни платформи; палетни надставки",
    "441520": "Палети, бокс-палети и други товарни платформи; палетни надставки",
}

_BG_TARIC_LEAF_DESCRIPTION_OVERRIDES: dict[str, str] = {
    "3901209000": "Друг",
    "8703229000": "Употребявани",
    "8703239000": "Употребявани",
    "8506500000": "Литиеви първични елементи и батерии",
    "8507600010": "Предназначени за гражданската авиация",
    "8507600018": (
        "Блок от литиевойонни полимерни акумулатори, оборудван със система за "
        "управление на акумулаторната батерия и интерфейс от тип шина CAN, с: "
        "- с 6 модула с 90 клетки или повече, но не повече от 192 клетки, "
        "- номинално напрежение 280 V или повече, но не повече от 400 V, "
        "- номинален капацитет 9,7 Ah или повече, но не повече от 120 Ah, "
        "- напрежение на зареждане 110 V или повече, но не повече от 495 V, и "
        "метална обвивка с: "
        "- дължина не повече от 1 723 mm, "
        "- широчина не повече от 1 162,23 mm, "
        "- височина не по-голяма от 395 mm, "
        "- за използване в производството на превозни средства, които могат да "
        "бъдат зареждани чрез включване към външен източник на електроенергия "
        "от позиция 8703"
    ),
    "8507600090": "Други",
}


def _hide_unlocalized_hierarchy_description(value: object) -> str:
    """Return hierarchy descriptions without showing English-only text in Bulgarian UI."""

    text = _present_text(value)
    if not text or not _is_bg():
        return text
    if re.search(r"[\u0400-\u04FF]", text):
        return text
    return ""


def _localized_hierarchy_value(node: object, field: str) -> str:
    """Return a Bulgarian hierarchy field from common localized data shapes."""

    if not isinstance(node, dict):
        return ""

    direct_keys = (
        f"{field}_bg",
        f"bg_{field}",
        f"{field}_bulgarian",
        f"bulgarian_{field}",
    )
    for key in direct_keys:
        text = _present_text(node.get(key))
        if text:
            return text.rstrip(".")

    for key in (f"{field}_i18n", f"{field}_translations", "translations", "localized", "i18n"):
        localized = node.get(key)
        if not isinstance(localized, dict):
            continue
        bg_value = localized.get("bg") or localized.get("bg-BG") or localized.get("bulgarian")
        if isinstance(bg_value, dict):
            for bg_key in (field, "text", "description", "title", "label"):
                text = _present_text(bg_value.get(bg_key))
                if text:
                    return text.rstrip(".")
        else:
            text = _present_text(bg_value)
            if text:
                return text.rstrip(".")

    return ""


def _hierarchy_display_description(code: str, english_value: object, node: object, field: str) -> str:
    """Return hierarchy description text in the active UI language."""

    english = _present_text(english_value).rstrip(".")
    if not _is_bg():
        return english

    normalized_code = code.replace(".", "")
    bulgarian = (
        _localized_hierarchy_value(node, field)
        or _BG_HIERARCHY_DESCRIPTION_OVERRIDES.get(code)
        or _BG_HIERARCHY_DESCRIPTION_OVERRIDES.get(normalized_code)
    )
    if not bulgarian:
        return _hide_unlocalized_hierarchy_description(english)
    return bulgarian


def _bg_taric_leaf_description_override(code: object) -> str:
    """Return known Bulgarian final-code text for leaf TARIC codes."""

    digits = "".join(character for character in str(code or "") if character.isdigit())
    if not digits:
        return ""
    return _BG_TARIC_LEAF_DESCRIPTION_OVERRIDES.get(digits) or ""


def _bg_hierarchy_description_override(code: object) -> str:
    """Return known Bulgarian hierarchy text for a chapter, heading, or subheading."""

    text = str(code or "").strip()
    if not text:
        return ""
    digits = "".join(character for character in text if character.isdigit())
    return (
        _BG_HIERARCHY_DESCRIPTION_OVERRIDES.get(text)
        or _BG_HIERARCHY_DESCRIPTION_OVERRIDES.get(digits)
        or ""
    )


_taric_leaf_description_cache: dict[str, str] | None = None


def _find_taric_leaf_cache_json() -> Path | None:
    """Return the processed TARIC leaf cache path when present."""

    candidates = [
        Path.cwd() / "src/customs_assistant/data/taric_cache/processed_taric_level_10.json",
        Path(__file__).resolve().parents[3]
        / "src/customs_assistant/data/taric_cache/processed_taric_level_10.json",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _load_taric_leaf_descriptions() -> dict[str, str]:
    """Load leaf TARIC descriptions indexed by digit-only code."""

    global _taric_leaf_description_cache
    if _taric_leaf_description_cache is not None:
        return _taric_leaf_description_cache

    descriptions: dict[str, str] = {}
    cache_path = _find_taric_leaf_cache_json()
    if cache_path is None:
        _taric_leaf_description_cache = descriptions
        return descriptions

    try:
        with open(cache_path, encoding="utf-8") as handle:
            rows = json.load(handle)
    except (OSError, json.JSONDecodeError):
        _taric_leaf_description_cache = descriptions
        return descriptions

    if not isinstance(rows, list):
        _taric_leaf_description_cache = descriptions
        return descriptions

    for row in rows:
        if not isinstance(row, dict):
            continue
        description = _ui_multiline_text(row.get("description"))
        if not description:
            continue
        for key in ("short_code", "code"):
            code = "".join(character for character in str(row.get(key) or "") if character.isdigit())
            if code:
                descriptions.setdefault(code, description)

    _taric_leaf_description_cache = descriptions
    return descriptions


def _taric_leaf_description(code: object) -> str:
    """Return a leaf-code description from the processed TARIC cache."""

    digits = "".join(character for character in str(code or "") if character.isdigit())
    if not digits:
        return ""
    descriptions = _load_taric_leaf_descriptions()
    return descriptions.get(digits) or ""


def _leaf_code_description_text(value: object) -> str:
    """Return only the most specific trailing description from inherited text."""

    text = _ui_multiline_text(value)
    if not text:
        return ""
    for separator in (":", "—"):
        if separator in text:
            candidates = [part.strip(" \t\r\n.-") for part in text.split(separator)]
            leaf = next((part for part in reversed(candidates) if part), "")
            if leaf:
                return leaf
    return text


def _description_looks_like_parent(text: str) -> bool:
    """Return whether text is a broad inherited chapter or heading label."""

    normalized = text.casefold()
    broad_markers = (
        "електрически машини и апарати",
        "електроматериали и техните части",
        "electrical machinery and equipment",
        "parts thereof",
        "части за записване или възпроизвеждане",
    )
    return any(marker in normalized for marker in broad_markers)


def _display_description_for_code(code: object, provided: object) -> str:
    """Return the most specific display description available for a code."""

    if _is_bg():
        override = _bg_taric_leaf_description_override(code)
        if override:
            return override
    provided_leaf = _leaf_code_description_text(provided)
    if _is_bg() and provided_leaf and not re.search(r"[\u0400-\u04FF]", provided_leaf):
        provided_leaf = ""
    if provided_leaf and not _description_looks_like_parent(provided_leaf):
        return provided_leaf
    cached = _taric_leaf_description(code)
    if _is_bg() and cached and not re.search(r"[\u0400-\u04FF]", cached):
        cached = ""
    if cached:
        return cached
    return provided_leaf


def _localized_source_excerpt(value: object) -> str:
    """Return source excerpt text for display.

    Args:
        value: Source excerpt, summary, or legal note text.

    Returns:
        Original source text. In Bulgarian UI, official BTI/ECJ/legal excerpts
        remain in their source language while surrounding chrome is localized.

    Raises:
        None.
    """

    return _present_text(value)


def _display_name_list(values: object) -> list[str]:
    """Return display-ready labels from scalar/list values."""

    labels = [_display_name(item) for item in _as_list(values)]
    return [label for label in labels if label]


def SuggestedActionChips(data):
    """Render additive suggested chat actions as quick-reply chips.

    Args:
        data: Serialized AssistantResponse payload.

    Returns:
        FastHTML action chip row, or ``None`` when no actions are present.

    Raises:
        None.
    """

    actions = data.get("suggested_actions") if isinstance(data, dict) else None
    if not actions:
        return None
    chips = []
    for action in actions:
        if not isinstance(action, dict):
            continue
        if _is_suppressed_chat_action(action):
            continue
        label = action.get("label")
        message = action.get("message")
        target_tab = action.get("target_tab", "classification")
        if not label or not message:
            continue
        action_id = str(action.get("id") or "").strip().lower()
        opens_upload = action_id in {
            "try_another_upload",
            "valuation_upload_more",
            "valuation_upload_correct",
        } and str(target_tab) in {"origin", "valuation"}
        starts_new_session = action_id in {"start_new_session", "new_session"}
        if starts_new_session:
            onclick = "vibeStartNewSession()"
        elif opens_upload:
            onclick = f"vibeOpenUploadForTab({json.dumps(str(target_tab))})"
        else:
            onclick = (
                "vibeSendSuggestedAction("
                f"{json.dumps(str(message))}, {json.dumps(str(target_tab))}"
                ")"
            )
        chips.append(
            Button(
                label,
                type="button",
                cls="vibe-suggested-action",
                onclick=onclick,
            )
        )
        if len(chips) >= 5:
            break
    if not chips:
        return None
    return Div(*chips, cls="vibe-suggested-actions vibe-msg-actions")


def SuggestedActionDock(data, *, oob: bool = False):
    """Render an empty legacy quick-reply dock for HTMX OOB clearing.

    Suggested actions now render next to the owning assistant message. The dock
    remains as a stable OOB target so older markup is cleared during swaps.
    """

    attrs = {
        "id": "suggested-action-dock",
        "cls": "vibe-quick-reply-dock",
        "aria_live": "polite",
    }
    if oob:
        attrs["hx_swap_oob"] = "true"
    return Div(**attrs)


def _message_data(msg) -> dict | None:
    """Return decoded message data when present."""

    if not msg or not msg.get("data"):
        return None
    try:
        data = json.loads(msg["data"])
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _latest_suggested_action_msg_id(module_msgs) -> str | None:
    """Return the latest visible assistant message id with quick replies."""

    for msg in reversed(list(module_msgs or [])):
        if msg.get("content") == "welcome":
            continue
        if msg.get("role") != "assistant":
            return None
        data = _message_data(msg)
        if SuggestedActionChips(data) is not None:
            return str(msg.get("id") or "")
        return None
    return None


def SuggestedActionDockForMessages(module_msgs, *, oob: bool = False):
    """Render the legacy composer quick-reply dock for HTMX clearing."""

    return SuggestedActionDock(None, oob=oob)


def ChatMessages(module_msgs):
    """Render chat rows, anchoring actions to the latest assistant bubble."""

    action_msg_id = _latest_suggested_action_msg_id(module_msgs)
    return [
        ChatMessage(
            msg,
            show_suggested_actions=str(msg.get("id") or "") == action_msg_id,
        )
        for msg in module_msgs
    ]


def _is_suppressed_chat_action(action: dict) -> bool:
    """Return whether an action should be hidden from compact result cards."""

    action_id = str(action.get("id") or "").strip().lower()
    label = str(action.get("label") or "").strip().lower()
    message = str(action.get("message") or "").strip().lower()
    suppressed_ids = {"explain_classification", "view_sidebar", "view_in_sidebar"}
    suppressed_labels = {
        "explain this",
        "view in sidebar",
        "обясни класификацията",
        "фокус в панела",
    }
    return (
        action_id in suppressed_ids
        or label in suppressed_labels
        or message in suppressed_labels
    )


def _compact_classification_chat_summary(
    data: dict,
    classification: dict,
    fallback: object,
    *,
    code: object = None,
) -> str:
    """Return the short product summary shown in the left chat result card."""

    candidate_keys = (
        "product_summary",
        "product_name",
        "display_name",
        "short_description",
        "user_description",
        "input_description",
        "goods_description",
    )
    for source in (classification, data):
        for key in candidate_keys:
            text = _present_text(source.get(key)) if isinstance(source, dict) else ""
            if text:
                return _truncate_chat_summary(text)

    final_description = _display_description_for_code(code, fallback) if code else ""
    if final_description:
        return final_description

    text = _present_text(fallback)
    if not text:
        return "Classified goods"
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    first_segment = re.split(r"[\n.;]", text, maxsplit=1)[0].strip()
    return _truncate_chat_summary(first_segment or text)


def _truncate_chat_summary(text: str, limit: int = 72) -> str:
    """Keep chat result summaries short enough for the compact card."""

    normalized = re.sub(r"\s+", " ", text).strip()
    if len(normalized) <= limit:
        return normalized
    return f"{normalized[: limit - 3].rstrip()}..."


def _parse_reasoning(reasoning_data):
    """Parse classification reasoning into a user-facing narrative.

    Args:
        reasoning_data: Full classification payload or legacy text.

    Returns:
        FastHTML elements containing readable reasoning only.

    Raises:
        None.
    """
    if isinstance(reasoning_data, dict):
        data = reasoning_data
    elif isinstance(reasoning_data, str):
        if not reasoning_data:
            return None if _is_bg() else P("No reasoning provided.", cls="text-muted fst-italic")
        stripped = reasoning_data.strip()
        try:
            data = json.loads(stripped)
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
        except (json.JSONDecodeError, ValueError):
            if stripped.startswith(("{", "[")):
                return (
                    None
                    if _is_bg()
                    else P(
                        "Reasoning details are unavailable in a readable format.",
                        cls="text-muted fst-italic",
                    )
                )
            if _is_bg() and not re.search(r"[\u0400-\u04FF]", stripped):
                return None
            return Div(NotStr(_render_markdown(reasoning_data)), cls="vibe-reasoning-text")
    else:
        return None if _is_bg() else P("No reasoning provided.", cls="text-muted fst-italic")

    reasoning_body = (
        data.get("confidence_reasoning")
        or data.get("reasoning")
        or data.get("reasoning_text")
        or data.get("explanation")
    )
    if not reasoning_body:
        return None if _is_bg() else P(
            "No reasoning narrative provided.",
            cls="text-muted fst-italic",
        )

    reasoning_text = str(reasoning_body)
    if _is_bg() and not re.search(r"[\u0400-\u04FF]", reasoning_text):
        return None
    return Div(
        Div(
            NotStr(_render_markdown(reasoning_text)),
            cls="vibe-reasoning-body",
        ),
        cls="vibe-reasoning-structured",
    )


# --- Customs Hierarchy JSON Lookup ---
_hierarchy_data = None


def _find_hierarchy_json() -> Path | None:
    """
    Locate customs_hierarchy.json robustly across three scenarios:
      1. Normal project run   — file is under src/customs_assistant/data/
      2. Git worktree run     — worktree has a .git *file* pointing at the
                                common .git dir in the main project root
      3. Installed package    — data is bundled inside the installed package
    """
    _rel = Path("src") / "customs_assistant" / "data" / "hs_notes" / "customs_hierarchy.json"

    # Walk up the directory tree from this source file
    cursor = Path(__file__).resolve().parent
    for _ in range(10):
        candidate = cursor / _rel
        if candidate.exists():
            return candidate

        # If there's a .git FILE (not dir) here, this is a git worktree.
        # Parse the gitdir to reach the main project root.
        git_entry = cursor / ".git"
        if git_entry.is_file():
            try:
                content = git_entry.read_text(encoding="utf-8").strip()
                if content.startswith("gitdir:"):
                    gitdir_str = content[len("gitdir:") :].strip()
                    gitdir = Path(gitdir_str)
                    if not gitdir.is_absolute():
                        gitdir = (cursor / gitdir).resolve()
                    # gitdir is  <main>/.git/worktrees/<branch-name>
                    # parents[2] is the main project root
                    if len(gitdir.parents) >= 3:
                        main_root = gitdir.parents[2]
                        candidate = main_root / _rel
                        if candidate.exists():
                            return candidate
            except Exception:
                pass

        cursor = cursor.parent

    return None


def _load_hierarchy():
    global _hierarchy_data
    if _hierarchy_data is not None:
        return _hierarchy_data
    try:
        hier_path = _find_hierarchy_json()
        if hier_path:
            with open(hier_path, encoding="utf-8") as f:
                _hierarchy_data = json.load(f)
        else:
            _hierarchy_data = []
    except Exception:
        _hierarchy_data = []
    return _hierarchy_data


def _get_hierarchy_descriptions(clean_taric):
    """
    Look up human-readable descriptions for each level of a TARIC code.
    Returns dict with keys: 'chapter', 'heading', 'subheading'.

    The JSON contains duplicate chapter entries (one with notes, one without)
    and some entries have 0 headings.  We scan ALL matches and prefer the one
    that actually contains heading data.
    """
    descs = {}
    try:
        data = _load_hierarchy()
        chapter_int = str(int(clean_taric[:2]))  # "04" -> "4", "44" -> "44"
        chapter_padded = clean_taric[:2]  # "44"
        heading_code = clean_taric[:4]  # e.g. "4415"
        sub_code = f"{clean_taric[:4]}.{clean_taric[4:6]}"  # e.g. "4415.20"

        # Collect all chapter candidates (may be duplicated with different completeness)
        candidates = []
        for section in data:
            for chapter in section.get("chapters", []):
                ch_num = str(chapter.get("number", ""))
                if ch_num in (chapter_int, chapter_padded):
                    candidates.append(chapter)

        # Prefer the candidate that has the most headings (richest data)
        candidates.sort(key=lambda c: len(c.get("headings", [])), reverse=True)

        for chapter in candidates:
            raw_title = chapter.get("title", "").strip()
            # Strip appended legal notes: everything from " Notes." / " Note." onwards
            for _sep in (" Notes.", " Note.", "\n"):
                if _sep in raw_title:
                    raw_title = raw_title.split(_sep)[0].strip()
                    break
            if raw_title and "chapter" not in descs:
                descs["chapter"] = _hierarchy_display_description(
                    chapter_padded,
                    raw_title,
                    chapter,
                    "title",
                )

            for heading in chapter.get("headings", []):
                if heading.get("code", "") == heading_code:
                    heading_description = heading.get("description", "").rstrip(".")
                    descs["heading"] = _hierarchy_display_description(
                        heading_code,
                        heading_description,
                        heading,
                        "description",
                    )
                    for sub in heading.get("subheadings", []):
                        if sub.get("code", "") == sub_code:
                            subheading_description = (
                                sub.get("description", "").strip().lstrip("- ").rstrip(".")
                            )
                            descs["subheading"] = _hierarchy_display_description(
                                sub_code,
                                subheading_description,
                                sub,
                                "description",
                            )
                            break
                    break  # found the heading we need

            if "heading" in descs:
                break  # no need to check further candidates
    except Exception:
        pass
    if _is_bg():
        digits = "".join(character for character in str(clean_taric or "") if character.isdigit())
        if len(digits) >= 2:
            chapter_description = _bg_hierarchy_description_override(digits[:2])
            if chapter_description:
                descs.setdefault("chapter", chapter_description)
        if len(digits) >= 4:
            heading_description = _bg_hierarchy_description_override(digits[:4])
            if heading_description:
                descs.setdefault("heading", heading_description)
        if len(digits) >= 6:
            subheading_description = _bg_hierarchy_description_override(
                f"{digits[:4]}.{digits[4:6]}"
            )
            if subheading_description:
                descs.setdefault("subheading", subheading_description)
    return descs


# Phase 1: Simple Database for Session-based chat history
db = database("data/chat_history.db")
messages = db.t.messages

# Ensure table exists and has all columns
if messages not in db.t:
    messages.create(
        id=int,
        role=str,
        content=str,
        timestamp=str,
        data=str,
        image_base64=str,
        module=str,
        session_id=str,
        pk="id",
    )
else:
    cols = [c.name for c in messages.columns]
    if "data" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN data TEXT")
    if "image_base64" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN image_base64 TEXT")
    if "module" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN module TEXT DEFAULT 'classification'")
    if "session_id" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN session_id TEXT")
        db.execute("UPDATE messages SET session_id = 'legacy' WHERE session_id IS NULL")


def get_session_messages(session_id: str):
    """Return all messages for a given session, ordered by id."""
    return messages.rows_where("session_id = ?", [session_id], order_by="id")


def get_session_module_messages(session_id: str, module: str):
    """Return messages for a session filtered by module, ordered by id."""
    return messages.rows_where("session_id = ? AND module = ?", [session_id, module], order_by="id")


_TAB_WELCOME_KEYS = {
    "classification": (
        "chat.welcome_classification_title",
        "chat.welcome_classification_body",
        "chat.welcome_classification_prompt",
    ),
    "origin": (
        "chat.welcome_origin_title",
        "chat.welcome_origin_body",
        "chat.welcome_origin_prompt",
    ),
    "valuation": (
        "chat.welcome_valuation_title",
        "chat.welcome_valuation_body",
        "chat.welcome_valuation_prompt",
    ),
}


def _tab_welcome_copy(tab: str) -> tuple[str, str, str]:
    """Return localized welcome copy for a chat tab."""

    title_key, body_key, prompt_key = _TAB_WELCOME_KEYS.get(
        tab,
        _TAB_WELCOME_KEYS["classification"],
    )
    return t(title_key), t(body_key), t(prompt_key)


def _tab_label(tab: str) -> str:
    """Return the display label for a chat result tab."""

    labels = {
        "classification": t("tabs.classification"),
        "origin": t("tabs.origin"),
        "valuation": t("tabs.valuation"),
    }
    return labels.get(tab, t("tabs.classification"))


def PanelHeader(tab: str) -> object:
    """Render a consistent right-panel section header.

    Args:
        tab: Result tab key.

    Returns:
        FastHTML heading element for the tab.

    Raises:
        None.
    """

    return H2(_tab_label(tab), cls="vibe-section-header")


def ExportButton() -> object:
    """Render the right-panel audit export action."""

    return A(
        I(cls="bi bi-download me-1"),
        t("btn.export"),
        cls="vibe-export-btn",
        href="/chat/export",
        download="customs_audit_trail.json",
        title=t("results.export_audit_title"),
    )


def ResultsPanelHeader(tab: str) -> object:
    """Render the result panel title row with the absolute export action."""

    return Div(
        PanelHeader(tab),
        ExportButton(),
        cls="vibe-result-header",
    )


def FinalityCueRow(*, reviewed: bool = False, needs_reviewer: bool = True) -> object:
    """Render compact AI/reviewer finality cues for decision result panels.

    Args:
        reviewed: Whether a reviewer has explicitly reviewed the result.
        needs_reviewer: Whether reviewer confirmation is still required.

    Returns:
        FastHTML row with low-noise status chips.

    Raises:
        None.
    """

    if reviewed:
        chips = [render_risk_badge(t("banner.reviewed_badge"), "success")]
    else:
        chips = [render_risk_badge(t("banner.ai_draft_badge"), "info")]
        if needs_reviewer:
            chips.append(render_risk_badge(t("banner.needs_reviewer_confirmation"), "warning"))
    return Div(*chips, cls="vibe-finality-cues")


def EmptyState(tab: str) -> object:
    """Render the reusable right-panel empty state.

    Args:
        tab: Result tab key used to select the display label.

    Returns:
        FastHTML empty-state element for the panel body.

    Raises:
        None.
    """

    tab_name = _tab_label(tab)
    message = t("panel.awaiting_results").format(tab_name=tab_name)
    return Div(
        P(
            message,
            cls="vibe-empty-state-text",
        ),
        cls="vibe-empty-state animate-in fade-in",
    )


def EmptyPanelContent(tab: str, include_header: bool = True) -> object:
    """Render a headed right-panel empty content area.

    Args:
        tab: Result tab key.

    Returns:
        FastHTML result-content element with a standard header and empty state.

    Raises:
        None.
    """

    return Div(
        PanelHeader(tab) if include_header else None,
        EmptyState(tab),
        cls="vibe-panel-content vibe-panel-empty-content",
        id="result-content",
    )


def ExamplePrompts(tab: str = "classification") -> object | None:
    """Render example prompt pills in the chat bubble.

    Args:
        tab: Active chat tab key.

    Returns:
        FastHTML element with prompt buttons, or None for tabs without examples.

    Raises:
        None.
    """

    if tab != "classification":
        return None
    examples = (
        (
            t("chat.example_wooden_pallets_label"),
            t("chat.example_wooden_pallets_message"),
        ),
        (t("chat.example_tshirt_label"), t("chat.example_tshirt_message")),
        (t("chat.example_battery_label"), t("chat.example_battery_message")),
    )
    return Div(
        *[
            Button(
                label,
                I(cls="bi bi-arrow-up-right", style="font-size:0.7rem;"),
                cls="vibe-example-btn",
                type="button",
                onclick=f"vibeSubmitSuggestion({json.dumps(prompt)});",
            )
            for label, prompt in examples
        ],
        cls="vibe-example-list",
    )


def WelcomeCard(
    tab: str = "classification",
    oob: bool = False,
    compact: bool = False,
):
    """Tab-aware welcome message rendered in the left chat panel."""
    title, body, prompt = _tab_welcome_copy(tab)
    markdown_parts = [f"👋 **{title}**", body, f"**{prompt}**"]
    compact_classification = compact and tab == "classification"
    if not compact_classification:
        markdown_parts.append(t("chat.ask_describe"))
    markdown = "\n\n".join(markdown_parts)
    examples = None if compact_classification else ExamplePrompts(tab)

    card = Div(
        Div(
            Div(NotStr(_render_markdown(markdown)), cls="vibe-welcome-content"),
            examples,
            cls="vibe-welcome-card",
        ),
        cls="vibe-msg animate-in",
        id="welcome-card",
    )

    if oob:
        # Wrap in a container with OOB swap to prevent duplicate rendering
        return Div(card, hx_swap_oob="true", style="display:none;")
    return card


def ChatHistoryContent(module: str = "classification", session_id: str = ""):
    """Render full chat area content (welcome card + messages) for a given module and session."""
    if session_id:
        module_msgs = list(get_session_module_messages(session_id, module))
    else:
        module_msgs = [
            m for m in messages() if (m.get("module") or "classification") == module and m.get("content") != "welcome"
        ]
    module_msgs = [m for m in module_msgs if m.get("content") != "welcome"]
    has_user_turn = any(m.get("role") == "user" for m in module_msgs)
    return Div(
        WelcomeCard(module, compact=has_user_turn),
        *ChatMessages(module_msgs),
        id="chat-area",
        cls="vibe-chat-area",
    )


def _analysis_value(analysis: Mapping[str, object], *keys: str) -> str:
    """Return the first displayable invoice-analysis value for a form field."""

    for key in keys:
        value = _present_text(analysis.get(key))
        if value:
            return value
    return ""


def _analysis_addition_value(analysis: Mapping[str, object], *keys: str) -> str:
    """Return a detected addition amount from an invoice-analysis payload."""

    additions = _as_dict(analysis.get("detected_additions")) or {}
    for key in keys:
        value = _present_text(additions.get(key))
        if value:
            return value
    return ""


def _valuation_prefill_amount_pattern() -> str:
    """Return the amount regex used for invoice prefill only."""

    return r"\d{1,3}(?:[\s,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"


def _valuation_prefill_parse_amount(value: str) -> str:
    """Return a normalized decimal-like amount string for form prefill."""

    cleaned = re.sub(r"\s+", "", value.strip())
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        cleaned = "".join(parts) if len(parts[-1]) == 3 else cleaned.replace(",", ".")
    return cleaned


def _valuation_prefill_currency(text: str) -> str:
    """Return a currency code found in extracted document text."""

    aliases = {
        "€": "EUR",
        "euro": "EUR",
        "euros": "EUR",
        "евро": "EUR",
        "eur": "EUR",
        "usd": "USD",
        "dollar": "USD",
        "dollars": "USD",
        "cad": "CAD",
        "gbp": "GBP",
        "bgn": "BGN",
        "лв": "BGN",
    }
    for raw, code in aliases.items():
        if re.search(rf"(?<![A-Za-zА-Яа-я]){re.escape(raw)}(?![A-Za-zА-Яа-я])", text, flags=re.IGNORECASE):
            return code
    return ""


def _valuation_prefill_amount_for_terms(text: str, terms: tuple[str, ...]) -> str:
    """Return the first amount on a line or clause containing one of ``terms``."""

    amount_pattern = _valuation_prefill_amount_pattern()
    currency_pattern = r"(?:EUR|USD|CAD|GBP|BGN|CHF|JPY|CNY|€|евро|лв)"
    for clause in re.split(r"[;\n]+", text):
        normalized = clause.casefold()
        if not any(term in normalized for term in terms):
            continue
        patterns = (
            rf"(?:{currency_pattern})\s*(?P<amount>{amount_pattern})",
            rf"(?P<amount>{amount_pattern})\s*(?:{currency_pattern})?",
        )
        for pattern in patterns:
            match = re.search(pattern, clause, flags=re.IGNORECASE)
            if match:
                return _valuation_prefill_parse_amount(match.group("amount"))
    return ""


def _valuation_prefill_date(text: str) -> str:
    """Return an invoice date from extracted document text when it is explicit."""

    label = r"(?:invoice\s+date|date\s+of\s+invoice|дата\s+на\s+фактура|дата\s+на\s+фактурата)"
    labelled = re.search(
        rf"{label}\s*(?:is|е|=|:|-|–|—)?\s*(?P<date>20\d{{2}}-\d{{2}}-\d{{2}}|\d{{2}}/\d{{2}}/20\d{{2}})",
        text,
        flags=re.IGNORECASE,
    )
    if labelled:
        raw = labelled.group("date")
    else:
        generic = re.search(r"\b(20\d{2}-\d{2}-\d{2}|\d{2}/\d{2}/20\d{2})\b", text)
        raw = generic.group(1) if generic else ""
    if not raw or "-" in raw:
        return raw
    day, month, year = raw.split("/")
    return f"{year}-{month}-{day}"


def _valuation_prefill_incoterm(text: str) -> tuple[str, str]:
    """Return an Incoterm and named place from extracted document text."""

    incoterms = ("EXW", "FCA", "FAS", "FOB", "CFR", "CIF", "CPT", "CIP", "DAP", "DPU", "DDP")
    incoterm = ""
    place = ""
    for candidate in incoterms:
        match = re.search(
            rf"\b{candidate}\b\s*(?:-|–|—|:|,)?\s*(?P<place>[A-Za-zА-Яа-я][A-Za-zА-Яа-я .'/:-]+)?",
            text,
            flags=re.IGNORECASE,
        )
        if not match:
            continue
        incoterm = candidate
        raw_place = (match.group("place") or "").strip(" \t\r\n.,;:")
        raw_place = re.sub(
            r"\b(?:invoice|total|amount|value|currency|date|сума|стойност|валута|дата|количество)\b.*$",
            "",
            raw_place,
            flags=re.IGNORECASE,
        ).strip(" \t\r\n.,;:")
        if raw_place and len(raw_place) <= 80 and not re.search(r"\d", raw_place):
            place = raw_place
        break

    labelled_place = re.search(
        (
            r"\b(?:destination\s+port|port\s+of\s+destination|named\s+place|"
            r"пристанище|порт|местоназначение)\s*(?:is|е|=|:|-|–|—)?\s*"
            r"(?P<place>[A-Za-zА-Яа-я][A-Za-zА-Яа-я .'/:-]+)"
        ),
        text,
        flags=re.IGNORECASE,
    )
    if labelled_place:
        place = labelled_place.group("place").strip(" \t\r\n.,;:")
    return incoterm, place


def valuation_prefill_from_source_text(source_text: object) -> dict[str, object]:
    """Return light-form prefill facts from recognized valuation documents."""

    text = _present_text(source_text)
    if not text:
        return {}

    incoterm, named_place = _valuation_prefill_incoterm(text)
    analysis: dict[str, object] = {}
    additions: dict[str, float] = {}
    base_price = _valuation_prefill_amount_for_terms(
        text,
        (
            "invoice value",
            "total invoice",
            "total amount",
            "amount due",
            "commercial invoice",
            "goods value",
            "сума за плащане",
            "стойност по фактура",
            "фактурна стойност",
            "обща стойност",
        ),
    )
    if base_price:
        analysis["base_price"] = base_price
    currency = _valuation_prefill_currency(text)
    if currency:
        analysis["currency"] = currency
    invoice_date = _valuation_prefill_date(text)
    if invoice_date:
        analysis["invoice_date"] = invoice_date
    if incoterm:
        analysis["incoterm"] = incoterm
    if named_place:
        analysis["incoterm_named_place"] = named_place

    freight = _valuation_prefill_amount_for_terms(
        text,
        ("freight", "transport", "shipping", "транспорт", "навло", "превоз"),
    )
    if freight:
        additions["transport_to_border"] = float(freight)
    insurance = _valuation_prefill_amount_for_terms(text, ("insurance", "застраховка"))
    if insurance:
        additions["insurance"] = float(insurance)
    if additions:
        analysis["detected_additions"] = additions
    return analysis


def _merged_valuation_form_analysis(payload: Mapping[str, object]) -> dict[str, object]:
    """Return invoice analysis plus non-authoritative UI prefill facts."""

    prefill = _as_dict(payload.get("valuation_prefill")) or {}
    analysis = dict(prefill)
    existing = _as_dict(payload.get("invoice_analysis")) or {}
    additions = dict(_as_dict(prefill.get("detected_additions")) or {})
    additions.update(_as_dict(existing.get("detected_additions")) or {})
    analysis.update({key: value for key, value in existing.items() if value not in (None, "", [])})
    if additions:
        analysis["detected_additions"] = additions
    return analysis


def _ValuationStructuredInputCard(
    data: Mapping[str, object] | None,
    *,
    force_empty: bool = False,
) -> object | None:
    """Render a compact valuation form that submits normalized chat text."""

    payload = _as_dict(data) or {}
    analysis = _merged_valuation_form_analysis(payload)
    missing = {_present_text(field).casefold() for field in _as_list(analysis.get("missing_fields")) if field}
    if not missing and not force_empty:
        return None

    relevant_missing = {
        "incoterm",
        "incoterm_named_place",
        "total invoice value",
        "invoice value",
        "invoice_value",
        "base_price",
        "currency",
        "invoice date",
        "invoice_date",
        "freight",
        "freight cost",
        "transport",
        "insurance",
        "insurance cost",
        "quantity",
        "unit",
        "commercial level",
        "commercial_level",
    }
    if missing and not (missing & relevant_missing):
        return None

    is_bg = _is_bg()
    incoterm = _analysis_value(analysis, "incoterm")
    currency = _analysis_value(analysis, "currency") or "EUR"
    commercial_level = _analysis_value(analysis, "commercial_level")
    incoterms = ("", "EXW", "FCA", "FAS", "FOB", "CFR", "CIF", "CPT", "CIP", "DAP", "DPU", "DDP")
    currencies = ("EUR", "USD", "GBP", "JPY", "CNY", "CHF", "CAD", "BGN")

    def label_caption(label: str, help_text: str | None = None) -> object:
        content: list[object] = [Span(label, cls="vibe-rich-form-label")]
        if help_text:
            content.append(
                I(
                    cls="bi bi-info-circle vibe-rich-form-help-icon",
                    title=help_text,
                    aria_label=help_text,
                )
            )
        return Span(*content, cls="vibe-rich-form-label-row")

    def field(
        label: str,
        name: str,
        value: str = "",
        *,
        placeholder: str = "",
        input_type: str = "text",
        help_text: str | None = None,
    ) -> object:
        return Label(
            label_caption(label, help_text),
            Input(
                value=value,
                name=name,
                type=input_type,
                placeholder=placeholder,
                cls="vibe-rich-form-input",
            ),
            cls="vibe-rich-form-field",
        )

    def select_field(
        label: str,
        name: str,
        value: str,
        options: tuple[str, ...],
        *,
        help_text: str | None = None,
    ) -> object:
        return Label(
            label_caption(label, help_text),
            Select(
                *[
                    Option(
                        ("Изберете..." if is_bg else "Select...") if not option else option,
                        value=option,
                        selected=(option == value),
                    )
                    for option in options
                ],
                name=name,
                cls="vibe-rich-form-input",
            ),
            cls="vibe-rich-form-field",
        )

    return Div(
        Div(
            H6("Детайли за доставката" if is_bg else "Shipment details", cls="vibe-rich-form-title"),
            Div(
                select_field(
                    "Условие на доставка (Incoterm) *" if is_bg else "Incoterm *",
                    "incoterm",
                    incoterm,
                    incoterms,
                    help_text=(
                        "Определя кои разходи за транспорт и застраховка се включват в митническата стойност."
                        if is_bg
                        else "Determines which freight and insurance costs are included in the customs value."
                    ),
                ),
                field(
                    "Място/пристанище *" if is_bg else "Named place / port *",
                    "place",
                    _analysis_value(analysis, "incoterm_named_place"),
                    placeholder="Бургас" if is_bg else "Burgas",
                ),
                cls="vibe-rich-form-grid",
            ),
            H6("Разходи" if is_bg else "Costs", cls="vibe-rich-form-title vibe-rich-form-subtitle"),
            Div(
                field(
                    "Стойност по фактура *" if is_bg else "Invoice value *",
                    "invoice_value",
                    _analysis_value(analysis, "base_price", "invoice_total_payable"),
                    input_type="number",
                ),
                select_field("Валута *" if is_bg else "Currency *", "currency", currency, currencies),
                field(
                    "Транспорт до границата на ЕС" if is_bg else "Freight to EU border",
                    "transport",
                    _analysis_addition_value(analysis, "transport_to_border", "freight", "freight_cost", "shipping"),
                    input_type="number",
                ),
                field(
                    "Застраховка" if is_bg else "Insurance",
                    "insurance",
                    _analysis_addition_value(analysis, "insurance", "insurance_cost"),
                    input_type="number",
                ),
                cls="vibe-rich-form-grid",
            ),
            Div(
                field(
                    "Дата на фактура" if is_bg else "Invoice date",
                    "invoice_date",
                    _analysis_value(analysis, "invoice_date"),
                    placeholder="12/06/2026",
                ),
                field(
                    "Количество" if is_bg else "Quantity",
                    "quantity",
                    _analysis_value(analysis, "quantity"),
                    input_type="number",
                ),
                field(
                    "Мерна единица" if is_bg else "Unit",
                    "unit",
                    _analysis_value(analysis, "unit"),
                    placeholder="брой" if is_bg else "pieces",
                ),
                field(
                    "Търговско ниво" if is_bg else "Commercial level",
                    "commercial_level",
                    commercial_level,
                    placeholder="на едро" if is_bg else "wholesale",
                ),
                cls="vibe-rich-form-grid",
            ),
            Button(
                "Изчисли митническа стойност" if is_bg else "Calculate customs value",
                type="button",
                cls="vibe-rich-form-submit",
                onclick="vibeSubmitValuationForm(this)",
            ),
            cls="vibe-valuation-rich-form",
            data_lang=get_lang(),
        ),
        cls="vibe-rich-chat-component",
    )


def _valuation_message_invites_manual_input(content: object) -> bool:
    """Return whether a valuation prompt should expose the light input form."""

    text = _present_text(content).casefold()
    if not text:
        return False
    invite_markers = (
        "не виждам качени документи",
        "стойност по фактура",
        "митническата стойност",
        "invoice value",
        "customs value",
        "incoterm",
        "freight",
        "insurance",
        "транспорт",
        "застраховка",
    )
    return any(marker in text for marker in invite_markers)


def _valuation_response_allows_form(data: object) -> bool:
    """Return whether a valuation response should render the invoice form.

    Args:
        data: Serialized assistant response payload.

    Returns:
        ``True`` for initial or invoice-field missing-data prompts.

    Raises:
        None.
    """

    payload = _as_dict(data) or {}
    analysis = _as_dict(payload.get("invoice_analysis"))
    if not analysis:
        return True
    missing = {_present_text(field).casefold() for field in _as_list(analysis.get("missing_fields")) if field}
    if not missing:
        return False
    invoice_form_fields = {
        "incoterm",
        "incoterm_named_place",
        "total invoice value",
        "invoice value",
        "invoice_value",
        "base_price",
        "currency",
        "invoice date",
        "invoice_date",
        "freight",
        "freight cost",
        "transport",
        "insurance",
        "insurance cost",
        "quantity",
        "unit",
        "commercial level",
        "commercial_level",
    }
    return bool(missing & invoice_form_fields)


def _compact_valuation_form_prompt() -> str:
    """Return the short message shown above the valuation input form."""

    if _is_bg():
        return (
            "За да изчисля финалната митническа стойност, имам нужда от още няколко детайла. "
            "Моля, попълнете липсващата информация във формата по-долу."
        )
    return (
        "To calculate the final customs value, I need a few more details. "
        "Please fill in the missing information in the form below."
    )


def ChatMessage(msg, *, show_suggested_actions: bool = False):
    """Component to render a single message bubble following Vibe UI."""
    is_user = msg["role"] == "user"
    is_welcome = msg["content"] == "welcome"
    data = None
    if msg.get("data"):
        try:
            data = json.loads(msg["data"])
        except (json.JSONDecodeError, TypeError):
            data = None

    if is_welcome:
        return WelcomeCard()

    if is_user:
        attachment_filenames = _attachment_filenames_from_data(data) or _attachment_filenames_from_message(msg["content"])
        visible_text = _visible_user_text(msg["content"])
        attachment_cards = [_AttachmentCard(filename) for filename in attachment_filenames]
        content = (
            Div(
                Div(NotStr(_render_markdown(visible_text)), cls="vibe-user-caption") if visible_text else None,
                *attachment_cards,
                cls="vibe-attachment-list",
            )
            if attachment_filenames
            else msg["content"]
        )
        return Div(
            Div(content, cls="vibe-bubble vibe-user-bubble animate-in"),
            cls="vibe-msg vibe-msg-user animate-in slide-in-from-right-4",
            id=f"msg-{msg['id']}",
        )

    message_module = str(msg.get("module") or (data or {}).get("stage") or "").lower()

    # Bot Message - render a compact classification card only for actual
    # classification turns. Origin/valuation responses often carry the
    # classification as context and should remain conversational.
    if (
        data
        and data.get("classification")
        and message_module in {"", "classification"}
        and not data.get("origin")
        and not data.get("valuation")
        and data.get("has_new_result", True)
    ):
        c = data["classification"]
        raw_taric = c.get("taric_code_formatted") or c.get("taric_code")
        taric = format_taric_code(raw_taric)
        desc = _display_description_for_code(raw_taric, c.get("description")) or c.get("description")
        revision = data.get("revision_outcome") or {}
        card_label = (
            t("msg.classification_revised")
            if revision.get("label") == "Classification Revised"
            else t("msg.classification_complete")
        )
        chat_summary = _compact_classification_chat_summary(data, c, desc, code=raw_taric)
        prompt = data.get("input_prompt")

        # Classification Card - Ticket 5.1: Flattened structure
        action_chips = SuggestedActionChips(data) if show_suggested_actions else None
        card = Div(
            Div(
                Div(
                    I(cls="bi bi-check-circle-fill text-success me-2"),
                    Span(card_label, cls="font-medium text-slate-900"),
                    cls="flex items-center gap-2 mb-2",
                ),
                Div(
                    Span(taric, cls="vibe-taric-code-text"),
                    Div(chat_summary, cls="vibe-taric-chat-desc"),
                    cls="vibe-taric-chat-card",
                ),
                cls="vibe-chat-result-card vibe-classification-complete-surface",
            ),
            None if prompt else action_chips,
            cls="vibe-msg animate-in slide-in-from-left-4",
            id=f"msg-{msg['id']}",
        )

        # Follow-up prompt bubble if present
        if prompt:
            prompt_bubble = Div(
                Div(
                    NotStr(_render_markdown(prompt)),
                    cls="vibe-bubble vibe-assistant-bubble animate-in",
                ),
                action_chips,
                cls="vibe-msg animate-in slide-in-from-left-4",
            )
            return card, prompt_bubble

        return card

    # Default Bot Message — render markdown for rich formatting
    is_error_message = bool((data or {}).get("error")) or "error code:" in str(msg["content"]).casefold()
    bubble_cls = (
        "vibe-bubble vibe-assistant-bubble vibe-error-bubble animate-in"
        if is_error_message
        else "vibe-bubble vibe-assistant-bubble animate-in"
    )
    force_empty_valuation_form = (
        message_module == "valuation"
        and not is_error_message
        and not ((data or {}).get("valuation") if isinstance(data, dict) else None)
        and _valuation_message_invites_manual_input(msg.get("content"))
        and _valuation_response_allows_form(data)
    )
    structured_input = (
        _ValuationStructuredInputCard(data, force_empty=force_empty_valuation_form)
        if message_module == "valuation" and not is_error_message
        else None
    )
    display_content = _compact_valuation_form_prompt() if structured_input is not None else msg["content"]
    return Div(
        Div(
            NotStr(_render_markdown(display_content)),
            structured_input,
            cls=bubble_cls,
        ),
        SuggestedActionChips(data) if show_suggested_actions else None,
        cls="vibe-msg animate-in slide-in-from-left-4",
        id=f"msg-{msg['id']}",
    )


def ChatLoading(msg_id: int, active_tab: str = "classification") -> tuple[object, object]:
    """Component to render a loading state for the assistant."""
    # Return tuple: main bubble + OOB panel update (not nested!)
    bubble = Div(
        Div(
            Span(
                Span(cls="vibe-analyzing-dot"),
                Span(cls="vibe-analyzing-dot"),
                Span(cls="vibe-analyzing-dot"),
                cls="vibe-analyzing-dots",
            ),
            t("chat.analyzing"),
            cls="vibe-analyzing-bubble",
        ),
        cls="vibe-msg animate-in",
        id=f"msg-{msg_id}",
        hx_get=f"/chat/process/{msg_id}",
        hx_trigger="load",
        hx_swap="outerHTML",
    )

    loading_content = Div(
        LoadingState(),
        id="result-content",
        cls="vibe-panel-content",
        data_panel_tab=active_tab,
    )
    oob_panel = Div(
        ResultsPanelShell(loading_content, active_tab),
        id="results-panel",
        cls="vibe-panel vibe-results-panel",
        data_panel_tab=active_tab,
        hx_swap_oob="true",
    )

    return bubble, oob_panel


def ChatBusyNotice(tab: str = "classification") -> object:
    """Render a non-persistent notice for duplicate in-flight chat turns."""

    return Div(
        Div(
            t("chat.request_in_progress"),
            cls="vibe-bubble vibe-assistant-bubble animate-in",
        ),
        cls="vibe-msg animate-in slide-in-from-left-4",
        data_chat_busy="true",
        data_tab=tab,
    )


_TAB_PLACEHOLDER_KEYS = {
    "classification": "chat.placeholder",
    "origin": "chat.placeholder_origin",
    "valuation": "chat.placeholder_valuation",
}


def _tab_placeholder(tab: str) -> str:
    """Return localized input placeholder text for a chat tab."""

    return t(_TAB_PLACEHOLDER_KEYS.get(tab, "chat.placeholder"))


def _carryover_submit_prefixes() -> dict[str, str]:
    """Return localized command prefixes used by inline carryover buttons."""

    if get_lang() == "bg":
        return {
            "origin": "Провери преференциален произход за ТАРИК код ",
            "valuation": "Изчисли митническа стойност за ТАРИК код ",
        }
    return {
        "origin": "Check preferential origin for TARIC code ",
        "valuation": "Calculate customs value for TARIC code ",
    }


def TabButton(label, icon_cls, active=False, url=None, target=None, swap=None):
    """
    Tab button with onclick handler for carryover prompt logic.
    Note: url/target/swap are used by JS via onclick, NOT as HTMX attributes.
    Using non-hx_ parameter names to prevent FastHTML from adding them as hx-* attributes.
    """
    cls = "vibe-tab-btn"
    if active:
        cls += " active"
    # Derive tab key from url (e.g. "/chat/tabs/classification" → "classification")
    tab_key = url.split("/")[-1] if url else "classification"
    placeholder = json.dumps(_tab_placeholder(tab_key))
    return Button(
        I(cls=f"bi {icon_cls}"),
        label,
        cls=cls,
        data_tab_key=tab_key,
        onclick=f"vibeTabClick(event, this, '{tab_key}', '{url}', '{target}', '{swap}', {placeholder})",
    )


def ResultsTabsBar(active_tab: str = "classification") -> object:
    """Render the result module tabs without the export action."""

    return Div(
        Div(
            TabButton(
                t("tabs.classification"),
                "bi-box",
                active=(active_tab == "classification"),
                url="/chat/tabs/classification",
                target="#results-panel",
                swap="innerHTML",
            ),
            TabButton(
                t("tabs.origin"),
                "bi-globe",
                active=(active_tab == "origin"),
                url="/chat/tabs/origin",
                target="#results-panel",
                swap="innerHTML",
            ),
            TabButton(
                t("tabs.valuation"),
                "bi-currency-euro",
                active=(active_tab == "valuation"),
                url="/chat/tabs/valuation",
                target="#results-panel",
                swap="innerHTML",
            ),
            cls="vibe-tabs-list",
            id="tabs-container",
        ),
        cls="vibe-tabs-bar",
    )


def ResultsPanelShell(tab_content: object, active_tab: str = "classification") -> object:
    """Build the right-panel shell shared by initial render and HTMX swaps."""

    return Div(
        ResultsPanelHeader(active_tab),
        ResultsTabsBar(active_tab),
        tab_content,
        cls="vibe-panel-inner",
    )


def _carryover_document_rows(documents: list[dict[str, object]] | None) -> list[object]:
    """Return compact document rows for the Valuation carryover prompt."""

    rows: list[object] = []
    is_bg = get_lang() == "bg"
    label_map_bg = {
        "commercial_invoice": "Търговска фактура",
        "freight_invoice": "Фактура за транспорт",
        "transport_document": "Транспортен документ",
        "insurance_document": "Застрахователен документ",
        "packing_list": "Опаковъчен лист",
        "origin_certificate": "Сертификат за произход",
        "supplier_declaration": "Декларация от доставчик",
    }
    for document in (documents or [])[:4]:
        filename = str(document.get("filename") or "").strip()
        if not filename:
            continue
        doc_type = str(document.get("document_type") or "").strip().casefold()
        role = str(document.get("role") or "").strip().casefold()
        label = str(document.get("document_type_label") or "").strip()
        if is_bg:
            label = label_map_bg.get(doc_type, label)
        if doc_type in {"unknown", "other"} and role == "unknown":
            label = ""
        rows.append(
            Div(
                Span(filename, cls="vibe-carryover-doc-name"),
                Span(label, cls="vibe-carryover-doc-type") if label else None,
                cls="vibe-carryover-doc-row",
            )
        )
    return rows


def CarryoverInlinePrompt(
    tab: str,
    taric: str,
    desc: str = "",
    documents: list[dict[str, object]] | None = None,
):
    """Chat prompt shown when switching tabs with existing classification data.

    Args:
        tab: Destination workflow tab.
        taric: Active TARIC code to offer for reuse.
        desc: Optional product description paired with the TARIC code.
        documents: Optional shared shipment document summaries for Valuation.

    Returns:
        FastHTML assistant bubble with quick-reply actions.

    Raises:
        None.
    """
    tab_labels = {"origin": t("tabs.origin"), "valuation": t("tabs.valuation")}
    tab_label = tab_labels.get(tab, tab)

    formatted_taric = format_taric_code(taric)
    language = get_lang()
    if language == "bg":
        tab_phrase = "оценката на митническата стойност" if tab == "valuation" else "оценката на произхода"
        question = "Искате ли да използваме класификация "
        suffix = f" за {tab_phrase}?"
        doc_intro = "Мога да пренеса и тези качени документи:"
    else:
        question = "Do you want to use classification "
        suffix = f" for this {tab_label} assessment?"
        doc_intro = "I can also carry over these uploaded documents:"
    document_rows = _carryover_document_rows(documents) if tab == "valuation" else []

    return Div(
        Div(
            P(
                question,
                Span(formatted_taric, cls="vibe-carryover-taric"),
                suffix,
                cls="vibe-carryover-text",
            ),
            P(desc, cls="vibe-carryover-desc") if desc else None,
            Div(
                P(doc_intro, cls="vibe-carryover-doc-intro"),
                Div(*document_rows, cls="vibe-carryover-docs"),
                cls="vibe-carryover-doc-block",
            )
            if document_rows
            else None,
            Div(
                Button(
                    t("btn.use_taric"),
                    cls="vibe-carryover-btn vibe-carryover-btn-primary",
                    onclick="vibeInlineUseExisting()",
                    type="button",
                ),
                Button(
                    t("btn.start_fresh"),
                    cls="vibe-carryover-btn vibe-carryover-btn-secondary",
                    onclick="vibeInlineStartFresh()",
                    type="button",
                ),
                cls="vibe-carryover-actions",
            ),
            cls="vibe-bubble vibe-assistant-bubble vibe-carryover-bubble animate-in",
        ),
        id="carryover-prompt",
        cls="vibe-msg animate-in slide-in-from-left-4",
    )


def LoadingState():
    """Skeleton loader that mimics the shape of the final classification result card."""
    return Div(
        # Header line — mimics "Classification Complete"
        Div(
            cls="vibe-skeleton-bar vibe-skeleton-bar-sm",
            style="width: 55%; margin-bottom: 0.75rem;",
        ),
        # Intro text line
        Div(
            cls="vibe-skeleton-bar vibe-skeleton-bar-xs",
            style="width: 80%; margin-bottom: 1.25rem;",
        ),
        # TARIC code pill placeholder
        Div(
            Div(
                cls="vibe-skeleton-bar vibe-skeleton-bar-lg",
                style="width: 40%; margin-bottom: 0.5rem;",
            ),
            Div(cls="vibe-skeleton-bar vibe-skeleton-bar-xs", style="width: 65%;"),
            cls="vibe-skeleton-pill",
        ),
        cls="vibe-skeleton-container",
    )


def Accordion(title, content, id, icon=None):
    # Ticket 10: unified card style matching CollapsibleSection
    # Ticket 12: optional SVG icon replaces native emoji; outline/box-shadow reset removes blue focus border
    # Ticket 2: flush accordion — no outer border, 1px bottom divider between items, white background
    return render_flush_accordion(title, id, content, leading_icon=icon)


def HierarchyItem(label, description=None, is_last=False):
    """Component to render a level in the classification hierarchy."""
    line_color = "#2563EB" if is_last else "#E2E8F0"
    line_style = f"width: 24px; height: 1px; margin-top: 8px; flex-shrink: 0; background-color: {line_color};"

    # Ticket 6: Explicit inline styles — Tailwind classes aren't loaded, only Bootstrap 5
    if is_last:
        label_style = "font-size:0.875rem; font-weight:600; color:#2563EB;"
    else:
        label_style = "font-size:0.875rem; font-weight:600; color:#0F172A;"

    display_description = _ui_multiline_text(description)
    desc_el = (
        Span(
            f" — {display_description}",
            cls="vibe-hierarchy-description",
            style="color:#64748B; font-weight:400; font-size:0.875rem;",
        )
        if display_description
        else None
    )

    box_style = "padding:8px;"
    if is_last:
        box_style += " background:#EFF6FF; border-radius:4px;"

    return Div(
        Div(style=line_style),
        Div(Span(label, style=label_style), desc_el, style=box_style),
        style="display: flex; align-items: flex-start; gap: 16px;",
    )


def CollapsibleSection(title, content_id, content, initially_open=True):
    """A collapsible card section with a header toggle."""
    chevron = "bi-chevron-up" if initially_open else "bi-chevron-down"
    body_style = "" if initially_open else "display:none;"
    toggle_js = (
        f"var b=document.getElementById('{content_id}');"
        f"var i=this.querySelector('i');"
        "var item=this.closest('.vibe-collapsible-section');"
        f"if(b.style.display==='none'){{b.style.display='';i.classList.replace('bi-chevron-down','bi-chevron-up');this.setAttribute('aria-expanded','true');b.setAttribute('aria-hidden','false');if(item)item.classList.add('is-open');}}"
        f"else{{b.style.display='none';i.classList.replace('bi-chevron-up','bi-chevron-down');this.setAttribute('aria-expanded','false');b.setAttribute('aria-hidden','true');if(item)item.classList.remove('is-open');}}"
    )
    state_cls = " is-open" if initially_open else ""
    return Div(
        Button(
            Span(title, cls="vibe-collapsible-title"),
            I(cls=f"bi {chevron} vibe-collapsible-chevron"),
            type="button",
            onclick=toggle_js,
            cls="vibe-collapsible-header",
            aria_controls=content_id,
            aria_expanded="true" if initially_open else "false",
        ),
        Div(
            content,
            id=content_id,
            style=body_style,
            cls="vibe-collapsible-content",
            aria_hidden="false" if initially_open else "true",
        ),
        cls=f"vibe-collapsible-section{state_cls}",
    )


def ErrorState(
    error_message: str,
    correlation_id: str = "",
    *,
    module: str = "classification",
    retry_message: str = "Retry",
):
    """Component to show a friendly error state in the results panel.

    Args:
        error_message: Already-sanitized user-facing message.
        correlation_id: Short ID the user can quote when reporting the issue.
        module: Active chat module used by retry/start-fresh actions.
        retry_message: Message sent when the user chooses retry.
    """
    active_module = module if module in {"classification", "origin", "valuation"} else "classification"
    is_bg = get_lang() == "bg"
    retry_label = "Опитай отново" if is_bg else "Retry"
    start_fresh_label = "Започни отначало" if is_bg else "Start fresh"
    action_title = "Нужно е действие" if is_bg else "Action needed"
    error_code_label = "Код на грешка: " if is_bg else "Error code: "
    retry_payload = str(retry_message or "").strip()
    if not retry_payload or retry_payload == "Retry":
        retry_payload = retry_label
    start_fresh_message = {
        "classification": "Започни нова класификация" if is_bg else "Start fresh classification",
        "origin": "Започни нов произход" if is_bg else "Start fresh origin",
        "valuation": "Започни нова митническа стойност" if is_bg else "Start fresh valuation",
    }[active_module]
    correlation_block = None
    if correlation_id:
        correlation_block = Div(
            P(
                Span(error_code_label, cls="vibe-error-code-label"),
                Span(correlation_id, cls="vibe-error-code-value"),
                cls="vibe-error-code-row",
            ),
            cls="vibe-error-code",
        )

    return Div(
        Div(
            I(
                cls="bi bi-exclamation-triangle-fill vibe-critical-error-icon",
            ),
            H3(action_title, cls="vibe-critical-error-title"),
            P(
                error_message,
                cls="vibe-critical-error-text",
            ),
            correlation_block,
            Div(
                Button(
                    I(cls="bi bi-arrow-clockwise"),
                    Span(retry_label),
                    cls="vibe-error-action vibe-error-action-primary",
                    type="button",
                    title=retry_label,
                    onclick=(
                        "vibeSendSuggestedAction("
                        f"{json.dumps(retry_payload)}, {json.dumps(active_module)}"
                        ")"
                    ),
                ),
                Button(
                    I(cls="bi bi-arrow-counterclockwise"),
                    Span(start_fresh_label),
                    cls="vibe-error-action",
                    type="button",
                    title=start_fresh_label,
                    onclick=(
                        "vibeSendSuggestedAction("
                        f"{json.dumps(start_fresh_message)}, {json.dumps(active_module)}"
                        ")"
                    ),
                ),
                cls="vibe-critical-error-actions",
            ),
            cls="vibe-critical-error-card",
        ),
        id="result-content",
        cls="vibe-panel-content animate-in fade-in",
    )


def LineageDetails(lineage: dict, title: str, content_id: str):
    """Render decision lineage in a closed developer log.

    Args:
        lineage: Serialized result dictionary with lineage fields.
        title: Section title retained for compatibility.
        content_id: Unique DOM id for the collapsible body.

    Returns:
        FastHTML component containing hidden developer rows.
    """
    fields = [
        ("Decision ID", lineage.get("decision_id", "")),
        ("Model Provider", lineage.get("model_provider", "")),
        ("Model ID", lineage.get("model_id", "")),
        ("Prompt SHA", lineage.get("prompt_sha", "")),
        ("Context SHA", lineage.get("context_sha", "")),
        ("TARIC Version", lineage.get("taric_version", "")),
        ("Agreement Version", lineage.get("agreement_version", "")),
        ("Decided At", str(lineage.get("decided_at", ""))[:19]),
        ("Correlation ID", lineage.get("correlation_id", "")),
    ]
    rows = [
        Div(
            Span(label, cls="vibe-lineage-key"),
            Span(value, cls="vibe-lineage-value"),
            cls="vibe-lineage-row",
        )
        for label, value in fields
        if value
    ]
    if not rows:
        return None
    return Details(
        Summary(
            I(cls="bi bi-gear"),
            _ui_text("developer_logs", "Developer Logs"),
            cls="vibe-developer-logs-summary",
        ),
        Div(*rows, id=content_id, cls="vibe-lineage-grid"),
        cls="vibe-developer-logs",
    )


def MetadataFooter(model_id: str, taric_version: str, decided_at: str):
    """Render bottom-aligned model and timestamp metadata."""
    return None


def _parse_structured_string(value):
    """Parse a stringified JSON/Python list or dict without rendering it raw."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped.startswith(("{", "[")):
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        try:
            return ast.literal_eval(stripped)
        except (SyntaxError, ValueError):
            return None


def _as_list(value):
    """Return a list for optional scalar/list values."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    parsed = _parse_structured_string(value)
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, tuple):
        return list(parsed)
    return [value]


def _as_dict(value):
    """Return a dict for serialized models or mapping-like values."""
    if isinstance(value, dict):
        return value
    parsed = _parse_structured_string(value)
    if isinstance(parsed, dict):
        return parsed

    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump()
        if isinstance(dumped, dict):
            return dumped

    return None


_DEVELOPER_LOG_ROLES = frozenset({"admin", "developer"})


def _role_names_from_value(value: object) -> set[str]:
    """Return normalized role names from a scalar, iterable, enum, or mapping."""

    if value is None:
        return set()
    if isinstance(value, str):
        return {
            role.strip().casefold()
            for role in re.split(r"[,\s]+", value)
            if role.strip()
        }
    enum_value = getattr(value, "value", None)
    if isinstance(enum_value, str):
        return _role_names_from_value(enum_value)
    if isinstance(value, Mapping):
        roles: set[str] = set()
        for key in ("role", "roles", "user_role", "user_roles"):
            roles.update(_role_names_from_value(value.get(key)))
        return roles
    if isinstance(value, (list, tuple, set, frozenset)):
        roles = set()
        for item in value:
            roles.update(_role_names_from_value(item))
        return roles
    return set()


def _viewer_roles_from_payload(payload: object) -> set[str]:
    """Extract explicit viewer roles from chat render payloads."""

    data = _as_dict(payload) or {}
    roles: set[str] = set()
    for key in (
        "user_role",
        "user_roles",
        "viewer_role",
        "viewer_roles",
        "session_user_role",
        "session_user_roles",
    ):
        roles.update(_role_names_from_value(data.get(key)))
    for key in ("current_user", "user", "viewer"):
        roles.update(_role_names_from_value(data.get(key)))
    return roles


def _can_view_developer_logs(data: object, classification: object) -> bool:
    """Return whether the current render context may expose lineage details."""

    roles = _viewer_roles_from_payload(data) | _viewer_roles_from_payload(classification)
    return bool(roles & _DEVELOPER_LOG_ROLES)


def _present_text(value):
    """Format a non-empty scalar value for compact UI rows."""
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"none", "null", "n/a"}:
        return ""
    return text


_HTML_BREAK_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)


def _ui_multiline_text(value):
    """Return display-safe text with serialized HTML line breaks as newlines."""

    text = _present_text(value)
    if not text:
        return ""
    text = _HTML_BREAK_RE.sub("\n", text)
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return html.unescape(text).strip()


def _present_scalar_text(value):
    """Format scalar text and suppress nested structures."""
    if isinstance(value, (dict, list, tuple, set)):
        return ""
    parsed = _parse_structured_string(value)
    if isinstance(parsed, (dict, list, tuple)):
        return ""
    if isinstance(value, str) and value.strip().startswith(("{", "[")):
        return ""
    return _present_text(value)


def _unique_texts(values):
    """Return ordered, non-empty unique display strings."""
    items = []
    seen = set()
    for value in values:
        text = _present_text(value)
        if not text or text in seen:
            continue
        seen.add(text)
        items.append(text)
    return items


def _first_present(mapping, *keys):
    """Return the first present value from a dict-like object."""
    data = _as_dict(mapping)
    if not data:
        return None
    for key in keys:
        value = data.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _compact_source_row(
    title,
    detail=None,
    meta=None,
    url=None,
    badge=None,
    icon_cls="bi-link-45deg",
    source_family="source",
    citation_anchor=None,
    effective_date=None,
    confidence=None,
    coverage_status=None,
    legal_weight=None,
    legal_status=None,
    legal_disclaimer=None,
    corpus_version=None,
    retrieved_at=None,
    valid_from=None,
    valid_to=None,
):
    """Render a compact citation/source row for result panels."""
    title_text = _present_text(title)
    detail_text = _localized_source_excerpt(detail)
    meta_text = _present_text(meta)
    url_text = _present_text(url)

    if not title_text and not detail_text:
        return None

    card = SourceCitationCard(
        source_family=_present_text(source_family) or "source",
        title=title_text or "Source",
        citation_anchor=_present_text(citation_anchor) or meta_text or None,
        effective_date=_present_text(effective_date) or None,
        excerpt=detail_text or None,
        confidence=confidence,
        official_url_or_path=url_text or None,
        coverage_status=_present_text(coverage_status) or _present_text(badge) or None,
        legal_weight=_present_text(legal_weight) or "unknown",
        legal_status=_present_text(legal_status) or None,
        legal_disclaimer=_present_text(legal_disclaimer) or None,
        corpus_version=_present_text(corpus_version) or None,
        retrieved_at=retrieved_at,
        valid_from=valid_from,
        valid_to=valid_to,
    )
    return render_source_citation_card(card, icon_cls=icon_cls)


def _source_card_from_value(
    value,
    *,
    default_source_family,
    default_title,
    icon_cls="bi-link-45deg",
    official_url_or_path=None,
    coverage_status=None,
    confidence=None,
):
    """Render a source card from a serialized citation value."""
    card = coerce_source_citation(
        value,
        default_source_family=default_source_family,
        default_title=default_title,
        official_url_or_path=official_url_or_path,
        coverage_status=coverage_status,
        confidence=confidence,
    )
    if card is None:
        return None
    localized_excerpt = _localized_source_excerpt(card.excerpt)
    if localized_excerpt != card.excerpt:
        card = card.model_copy(update={"excerpt": localized_excerpt or None})
    return render_source_citation_card(card, icon_cls=icon_cls)


def _source_section(title, content_id, rows, initially_open=False):
    """Render a collapsible compact source panel if rows exist."""
    filtered_rows = [row for row in rows if row is not None]
    if not filtered_rows:
        return None

    return CollapsibleSection(
        title,
        content_id,
        Div(*filtered_rows, style="padding:1rem;"),
        initially_open=initially_open,
    )


def _bti_legal_status_label(status):
    status_text = _present_text(status) or "unknown"
    return _localized_status_text(status_text)


def _parse_iso_date(value):
    text = _present_text(value)
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def _active_bti_references(
    refs: object,
    selected_code: object | None = None,
) -> list[Mapping[str, object]]:
    """Return active BTIs compatible with the selected final TARIC code.

    Args:
        refs: Serialized BTI references attached to the classification result.
        selected_code: Final selected HS/CN/TARIC code.

    Returns:
        Active BTI references, optionally filtered to the selected code.

    Raises:
        None.
    """

    active_refs: list[Mapping[str, object]] = []
    today = date.today()
    for ref in _as_list(refs):
        ref_data = _as_dict(ref) or {}
        if selected_code and not _bti_code_matches_selected(
            selected_code,
            ref_data.get("nomenclature_code"),
        ):
            continue
        binding_status = (_present_text(ref_data.get("binding_status")) or "").strip().lower()
        source_status = (_present_text(ref_data.get("status")) or "").strip().lower()
        if binding_status == "expired" or source_status in BTI_INACTIVE_STATUSES:
            continue
        if source_status and source_status != "valid":
            continue
        valid_from = _parse_iso_date(ref_data.get("valid_from") or ref_data.get("start_date"))
        valid_to = _parse_iso_date(ref_data.get("valid_to") or ref_data.get("end_date"))
        if valid_from is not None and valid_from > today:
            continue
        if valid_to is not None and valid_to < today:
            continue
        has_status_metadata = bool(source_status or binding_status or valid_from or valid_to)
        if (
            source_status == "valid"
            or binding_status in {"binding_on_user", "persuasive_only"}
            or valid_from
            or valid_to
            or not has_status_metadata
        ):
            active_refs.append(ref_data)
    return active_refs


def _pre_classification_bti_candidates(evidence_items):
    """Return BTI candidate evidence retrieved before final code selection."""

    candidates = []
    seen = set()
    for evidence in _as_list(evidence_items):
        evidence_data = _as_dict(evidence) or {}
        source_type = (_present_text(evidence_data.get("source_type")) or "").lower()
        if source_type != "bti":
            continue
        reference = _present_text(evidence_data.get("source_reference"))
        code = _present_text(evidence_data.get("candidate_code"))
        key = (reference or "", code or "")
        if key in seen:
            continue
        seen.add(key)
        bti_data = _as_dict(evidence_data.get("bti_decision")) or {}
        candidate = {
            "bti_reference": reference or _present_text(bti_data.get("bti_reference")),
            "issuing_country": (
                _present_text(evidence_data.get("member_state"))
                or _present_text(bti_data.get("issuing_country"))
            ),
            "nomenclature_code": code or _present_text(bti_data.get("nomenclature_code")),
            "binding_status": (
                _present_text(bti_data.get("binding_status"))
                or _present_text(evidence_data.get("legal_status"))
                or "persuasive_only"
            ),
            "description_of_goods": (
                _present_text(evidence_data.get("product_similarity_summary"))
                or _present_text(bti_data.get("description_of_goods"))
            ),
            "classification_justification": (
                _present_text(evidence_data.get("reason_may_apply"))
                or _present_text(bti_data.get("classification_justification"))
            ),
            "distinguishing_note": _present_text(evidence_data.get("reason_may_not_apply")),
        }
        candidates.append(candidate)
    return candidates


def _displayable_ecj_rulings(rulings):
    display_rulings = []
    for ruling in _as_list(rulings):
        ruling_data = _as_dict(ruling) or {}
        raw_score = ruling_data.get("relevance_score")
        score = None
        if raw_score not in (None, ""):
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                score = None
        gates_pass = (
            ruling_data.get("heading_match") is True
            and ruling_data.get("classification_issue_match") is True
            and bool(ruling_data.get("official_source_verified"))
        )
        try:
            product_overlap = float(ruling_data.get("product_overlap_score") or 0.0)
        except (TypeError, ValueError):
            product_overlap = 0.0
        if not gates_pass or product_overlap <= 0.0:
            continue
        if score is None or score < ECJ_DISPLAY_MIN_SCORE:
            continue
        display_rulings.append(ruling_data)
    return display_rulings


def _bti_legal_disclaimer(ref_data):
    status = _present_text(ref_data.get("binding_status")) or "unknown"
    explicit = _present_text(ref_data.get("legal_disclaimer"))
    if explicit:
        return explicit
    if status == "persuasive_only":
        return _ui_text(
            "bti_persuasive_only",
            "This BTI is held by another party and is persuasive only. It does not bind customs authorities for your goods.",
        )
    if status == "expired":
        return _ui_text(
            "bti_expired",
            "This BTI is expired and should not increase classification confidence without separate legal review.",
        )
    if status == "binding_on_user":
        return _ui_text(
            "bti_binding_on_user",
            "This BTI appears to match the importer and validity period, so it may bind customs authorities for these goods.",
        )
    return _ui_text(
        "bti_status_unknown",
        "BTI binding status could not be determined from the available metadata.",
    )


def _bti_status_style(status):
    status_text = _present_text(status) or "unknown"
    if status_text == "binding_on_user":
        return "color:#166534; background:#DCFCE7; border:1px solid #BBF7D0;"
    if status_text == "expired":
        return "color:#991B1B; background:#FEE2E2; border:1px solid #FECACA;"
    if status_text == "persuasive_only":
        return "color:#854D0E; background:#FEF9C3; border:1px solid #FDE68A;"
    return "color:#64748B; background:#F8FAFC; border:1px solid #E2E8F0;"


def _render_classification_warning_panel(classification):
    warnings = _classification_warning_messages(classification)
    if not warnings:
        return None
    return Div(
        Div(
            I(cls="bi bi-exclamation-triangle-fill", style="color:#854D0E;"),
            Span(
                _ui_text("classification_review_warning", "Classification review warning"),
                style="font-size:13px; font-weight:700; color:#0F172A;",
            ),
            style="display:flex; align-items:center; gap:8px; margin-bottom:8px;",
        ),
        *[
            P(
                warning,
                style="font-size:13px; color:#334155; margin:0 0 8px 0;",
            )
            for warning in warnings
        ],
        cls="classification-warning-panel",
        style="background:#FEF9C3; border:1px solid #E2E8F0; border-radius:8px; padding:16px; margin-bottom:16px;",
    )


def _classification_warning_messages(classification: object) -> list[str]:
    """Return readable classification warning messages."""
    classification_data = _as_dict(classification) or {}
    selected_code = classification_data.get("taric_code") or classification_data.get("taric_code_formatted")
    warnings = [
        _as_dict(warning) or {} for warning in _as_list(classification_data.get("classification_warnings"))
    ]
    messages = []
    for warning in warnings:
        message = _present_text(warning.get("message"))
        if _is_out_of_scope_bti_conflict_warning(warning, selected_code, message):
            continue
        if message:
            source_refs = [
                ref
                for ref in (_present_text(ref) for ref in _as_list(warning.get("source_references")))
                if ref
            ]
            if source_refs:
                refs = ", ".join(dict.fromkeys(source_refs[:5]))
                if refs and refs not in message:
                    message = f"{message} {_ui_text('source_references', 'Source references')}: {refs}."
            messages.append(message)
    return messages


def _is_out_of_scope_bti_conflict_warning(
    warning: Mapping[str, object],
    selected_code: object,
    message: object,
) -> bool:
    """Return whether a BTI conflict warning should be hidden in chat.

    Args:
        warning: Serialized classification warning.
        selected_code: Final selected HS/CN/TARIC code.
        message: User-facing warning message.

    Returns:
        True when the warning only concerns BTI codes outside the final code.

    Raises:
        None.
    """

    warning_type = (_present_text(warning.get("warning_type")) or "").strip().lower()
    is_bti_conflict = warning_type == "conflicting_bti" or _warning_message_contains_default_bti_conflict(message)
    if not is_bti_conflict or not selected_code:
        return False

    affected_codes = [
        code
        for code in (_present_text(code) for code in _as_list(warning.get("affected_codes")))
        if code
    ]
    if not affected_codes:
        return False

    related_codes = [
        _normalized_bti_code_digits(code)
        for code in affected_codes
        if _bti_code_related_to_selected(selected_code, code)
    ]
    return len(set(related_codes)) < 2


def _warning_message_contains_default_bti_conflict(message):
    """Return whether a warning already contains the default BTI conflict wording."""

    text = (_present_text(message) or "").casefold()
    return "similar bti precedents point to different candidate codes" in text or (
        "подобни оти прецеденти" in text and "различни кандидат-кодове" in text
    )


def _render_confidence_alert(classification, confidence_label):
    """Render the single consolidated confidence alert for review states."""
    if confidence_label not in {"MEDIUM", "LOW"}:
        return None

    classification_data = _as_dict(classification) or {}
    raw_warnings = _as_list(classification_data.get("classification_warnings"))
    messages = _classification_warning_messages(classification)
    body_messages = list(messages)
    if not body_messages and raw_warnings:
        return None
    if not body_messages:
        body_messages = [
            _ui_text(
                "manual_review_recommended",
                "Similar BTI precedents point to different candidate codes. Manual review is recommended.",
            )
        ]
    if not body_messages:
        return None

    title = _confidence_title(confidence_label)
    extra_cls = "vibe-low-confidence-alert" if confidence_label == "LOW" else ""
    body_message = " ".join(dict.fromkeys(body_messages))
    body_id = f"vibe-confidence-alert-body-{confidence_label.lower()}"
    toggle_js = (
        f"var b=document.getElementById('{body_id}');"
        "var item=this.closest('.vibe-confidence-alert');"
        "if(!b||!item)return;"
        "var isOpen=!item.classList.contains('is-open');"
        "item.classList.toggle('is-open',isOpen);"
        "this.setAttribute('aria-expanded',isOpen?'true':'false');"
        "b.setAttribute('aria-hidden',isOpen?'false':'true');"
    )
    return Div(
        Button(
            Div(
                I(cls="bi bi-exclamation-triangle-fill"),
                Span(title, cls="vibe-confidence-alert-title"),
                cls="vibe-confidence-alert-heading",
            ),
            I(cls="bi bi-chevron-down vibe-confidence-alert-chevron"),
            type="button",
            cls="vibe-confidence-alert-toggle",
            onclick=toggle_js,
            aria_controls=body_id,
            aria_expanded="false",
        ),
        Div(
            P(body_message, cls="vibe-confidence-alert-text"),
            id=body_id,
            cls="vibe-confidence-alert-body",
            aria_hidden="true",
        ),
        cls=f"vibe-confidence-alert {extra_cls}".strip(),
        aria_label=_ui_text("warning_aria", "Warning: {title}", title=title),
    )


def _render_low_confidence_alert(classification):
    """Render the single critical alert for low-confidence classification results."""
    return _render_confidence_alert(classification, "LOW")


def _origin_get(data, origin, key, default=None):
    """Read origin panel fields from current or locally compatible contracts."""
    origin_data = _as_dict(origin) or {}
    page_data = _as_dict(data) or {}

    if key in origin_data:
        return origin_data.get(key, default)

    if key == "direct_transport":
        evidence = _as_dict(origin_data.get("evidence"))
        if evidence and evidence.get("direct_transport") is not None:
            return evidence.get("direct_transport")

    flow = page_data.get("origin_flow") or page_data.get("flow_result") or {}
    if isinstance(flow, dict) and key in flow:
        return flow.get(key, default)
    return page_data.get(key, default)


def _OriginBanner(title, body, icon_cls="bi-info-circle", tone="info"):
    """Render a compact origin status banner."""
    return Div(
        Div(
            I(cls=f"bi {icon_cls}", style="color:#64748B; font-size:1rem;"),
            Div(
                Div(title, style="font-weight:600; color:#0F172A; font-size:0.875rem;"),
                Div(body, style="color:#334155; font-size:0.875rem; line-height:1.5;"),
                style="min-width:0;",
            ),
            style="display:flex; gap:0.75rem; align-items:flex-start;",
        ),
        cls=f"vibe-origin-banner vibe-origin-banner-{tone}",
    )


def _render_origin_banners(data, origin):
    """Build optional proof, transport, missing-info, and coverage banners."""
    banners = []

    proof = _origin_get(data, origin, "proof_of_origin")
    accepted_proofs = _origin_get(data, origin, "accepted_proofs", [])
    if isinstance(proof, dict):
        accepted_proofs = proof.get("accepted_proofs") or accepted_proofs
        recommended = proof.get("recommended_proof")
        notes = proof.get("notes")
        proof_parts = []
        if accepted_proofs:
            proof_parts.append(
                (
                    f"Прието: {', '.join(_display_name_list(accepted_proofs))}."
                    if _is_bg()
                    else f"Accepted: {', '.join(_display_name_list(accepted_proofs))}."
                )
            )
        if recommended:
            proof_parts.append(
                (
                    f"Препоръчано: {_display_name(recommended)}."
                    if _is_bg()
                    else f"Recommended: {_display_name(recommended)}."
                )
            )
        if notes:
            proof_parts.append(_localized_origin_panel_text(notes))
        if proof_parts:
            banners.append(
                _OriginBanner(
                    "Доказателство за произход" if _is_bg() else "Proof of origin",
                    " ".join(proof_parts),
                    icon_cls="bi-file-earmark-check",
                    tone="info",
                )
            )
    elif accepted_proofs:
        banners.append(
            _OriginBanner(
                "Доказателство за произход" if _is_bg() else "Proof of origin",
                (
                    f"Прието: {', '.join(_display_name_list(accepted_proofs))}."
                    if _is_bg()
                    else f"Accepted: {', '.join(_display_name_list(accepted_proofs))}."
                ),
                icon_cls="bi-file-earmark-check",
                tone="info",
            )
        )

    direct_transport = _origin_get(data, origin, "direct_transport")
    transport_note = _origin_get(data, origin, "direct_transport_note")
    if direct_transport is not None or transport_note:
        if isinstance(direct_transport, dict):
            transport_value = direct_transport.get("status") or direct_transport.get("value")
            transport_note = (
                transport_note
                or direct_transport.get("notes")
                or direct_transport.get("note")
                or direct_transport.get("explanation")
            )
        else:
            transport_value = direct_transport
        normalized_transport_value = str(transport_value).strip().lower()
        transport_note_text = str(transport_note or "").casefold()
        user_claim_without_upload = (
            "user claims" in transport_note_text
            or "not uploaded" in transport_note_text
            or "not uploaded or scanned" in transport_note_text
        )
        if (
            transport_value is True
            or normalized_transport_value in {"present", "confirmed", "yes", "true"}
        ) and user_claim_without_upload:
            title, tone, icon = (
                (
                    "Доказателство за неманипулация е заявено"
                    if _is_bg()
                    else "Non-manipulation evidence claimed"
                ),
                "warning",
                "bi-file-earmark-text",
            )
            body = (
                "Потребителят заяви, че разполага с доказателство, но документът не е качен или прочетен от системата."
                if _is_bg()
                else "The user stated that evidence exists, but the document was not uploaded or read by the system."
            )
        elif transport_value is True or normalized_transport_value in {"present", "confirmed", "yes", "true"}:
            title, tone, icon = (
                ("Директният транспорт е потвърден" if _is_bg() else "Direct transport confirmed"),
                "success",
                "bi-truck",
            )
            body = transport_note or (
                "Стоките са посочени като транспортирани директно или под митнически контрол."
                if _is_bg()
                else "Goods are indicated as transported directly or under customs control."
            )
        elif transport_value is False or normalized_transport_value in {
            "missing",
            "needs_review",
            "not confirmed",
            "no",
            "false",
        }:
            title, tone, icon = (
                "Директният транспорт не е потвърден" if _is_bg() else "Direct transport not confirmed",
                "warning",
                "bi-exclamation-triangle",
            )
            body = (
                transport_note
                or (
                    "Преференциалното третиране може да изисква доказателство за неманипулация "
                    "или митнически контрол при транзит."
                    if _is_bg()
                    else "Preferential treatment may require evidence of non-manipulation or customs control during transit."
                )
            )
        else:
            title, tone, icon = "Директен транспорт" if _is_bg() else "Direct transport", "info", "bi-truck"
            body = str(transport_note or transport_value)
        banners.append(_OriginBanner(title, _localized_origin_panel_text(body), icon_cls=icon, tone=tone))

    missing = _origin_get(data, origin, "missing_information", [])
    missing_items = [_localized_origin_panel_text(item) for item in _as_list(missing) if item]
    if missing_items:
        banners.append(
            _OriginBanner(
                _ui_text("missing_information", "Missing information"),
                "; ".join(missing_items),
                icon_cls="bi-list-check",
                tone="warning",
            )
        )

    coverage = (
        _origin_get(data, origin, "coverage")
        or _origin_get(data, origin, "coverage_banner")
        or _origin_get(data, origin, "coverage_warning")
    )
    coverage_gaps = _origin_get(data, origin, "coverage_gaps", [])
    coverage_warnings = _origin_get(data, origin, "coverage_warnings", [])
    coverage_parts = [str(coverage)] if coverage else []
    coverage_parts.extend(str(item) for item in _as_list(coverage_gaps) if item)
    coverage_parts.extend(str(item) for item in _as_list(coverage_warnings) if item)
    if coverage_parts:
        banners.append(
            _OriginBanner(
                _ui_text("document_coverage", "Document coverage"),
                "; ".join(_localized_origin_panel_text(item) for item in coverage_parts),
                icon_cls="bi-shield-check",
                tone="warning",
            )
        )

    return banners


_STATUS_ONLY_CITATION_TEXT = {
    "accepted",
    "confirmed",
    "declared",
    "missing",
    "needs review",
    "needs_review",
    "not applicable",
    "not_applicable",
    "present",
    "supplied",
    "true",
    "false",
}


def _origin_citation_text_is_substantive(value: object) -> bool:
    """Return whether text is real legal/source support, not an internal status."""

    text = _present_text(value)
    if not text:
        return False
    lowered = text.casefold().strip(" .;:")
    if lowered in _STATUS_ONLY_CITATION_TEXT:
        return False
    if len(lowered) < 12:
        return False
    legal_markers = (
        "annex",
        "article",
        "art.",
        "chapter-specific rule",
        "change of",
        "originating products",
        "product-specific rule",
        "regulation",
        "rule of origin",
        "treaty",
        "union customs code",
        "ucc",
        "приложение",
        "правило",
        "регламент",
        "споразумение",
        "член",
    )
    return any(marker in lowered for marker in legal_markers)


def _origin_mapping_has_legal_citation(value: object) -> bool:
    """Return whether a citation-like mapping contains article/rule text."""

    item = _as_dict(value)
    if item is None:
        return _origin_citation_text_is_substantive(value)

    text_fields = (
        "excerpt",
        "rule_text",
        "text",
        "summary",
        "detail",
        "description",
        "original_text",
    )
    if any(_origin_citation_text_is_substantive(item.get(field)) for field in text_fields):
        return True

    anchor_fields = ("article_ref", "article_number", "legal_basis", "citation_anchor", "citation")
    return any(_origin_citation_text_is_substantive(item.get(field)) for field in anchor_fields)


def _render_origin_citations(data, origin):
    """Render citations from article, PSR, proof, and transport origin fields."""
    citation_rows = []
    origin_data = _as_dict(origin) or {}

    for article in _as_list(origin_data.get("relevant_articles")):
        if not isinstance(article, dict):
            continue
        article_number = _present_text(article.get("article_number"))
        title = article.get("title") or article_number or "Agreement article"
        agreement = article.get("agreement")
        excerpt = article.get("excerpt")
        if not _origin_citation_text_is_substantive(excerpt) and not _origin_citation_text_is_substantive(
            article_number
        ):
            continue
        citation_rows.append(
            _compact_source_row(
                f"Agreement article: {title}",
                detail=excerpt,
                meta=" · ".join(
                    item
                    for item in (
                        _present_text(agreement),
                        article_number,
                    )
                    if item
                ),
                source_family=article.get("source_family") or "origin_treaty",
                citation_anchor=article.get("citation_anchor") or article_number,
                effective_date=article.get("effective_date") or article.get("effective_from"),
                coverage_status=article.get("coverage_status"),
                confidence=article.get("confidence"),
                icon_cls="bi-journal-text",
            )
        )

    for rule in _as_list(origin_data.get("applicable_rules")):
        if not isinstance(rule, dict):
            continue
        label = rule.get("article_ref") or rule.get("hs_range") or "Rule of origin"
        agreement = rule.get("agreement")
        rule_text = rule.get("rule_text")
        if not _origin_citation_text_is_substantive(rule_text) and not _origin_citation_text_is_substantive(label):
            continue
        citation_rows.append(
            _compact_source_row(
                f"Product-specific rule (PSR): {label}",
                detail=rule_text,
                meta=agreement,
                source_family=rule.get("source_family") or "origin_treaty",
                citation_anchor=rule.get("citation_anchor") or label,
                effective_date=rule.get("effective_date") or rule.get("effective_from"),
                confidence=rule.get("confidence"),
                coverage_status=rule.get("coverage_status"),
                icon_cls="bi-diagram-3",
            )
        )

    proof = _origin_get(data, origin_data, "proof_of_origin")
    accepted_proofs = _origin_get(data, origin_data, "accepted_proofs", [])
    if isinstance(proof, dict):
        accepted_proofs = proof.get("accepted_proofs") or accepted_proofs
        legal_detail = (
            proof.get("excerpt")
            or proof.get("rule_text")
            or proof.get("legal_text")
            or proof.get("text")
            or proof.get("citation_text")
        )
        legal_anchor = proof.get("article_ref") or proof.get("legal_basis") or proof.get("citation_anchor")
        if _origin_citation_text_is_substantive(legal_detail) or _origin_citation_text_is_substantive(legal_anchor):
            citation_rows.append(
                _compact_source_row(
                    "Изисквания за доказателство за произход"
                    if _is_bg()
                    else "Proof of origin requirements",
                    detail=legal_detail,
                    meta=legal_anchor or proof.get("source"),
                    url=proof.get("url") or proof.get("source_url"),
                    source_family=proof.get("source_family") or "origin_treaty",
                    citation_anchor=(
                        proof.get("citation_anchor") or proof.get("article_ref") or proof.get("legal_basis")
                    ),
                    effective_date=proof.get("effective_date") or proof.get("effective_from"),
                    confidence=proof.get("confidence"),
                    coverage_status=proof.get("coverage_status"),
                    icon_cls="bi-file-earmark-check",
                )
            )

    direct_transport = _origin_get(data, origin_data, "direct_transport")
    transport_note = _origin_get(data, origin_data, "direct_transport_note")
    transport_meta = None
    transport_url = None
    if isinstance(direct_transport, dict):
        transport_meta = (
            direct_transport.get("article_ref") or direct_transport.get("legal_basis") or direct_transport.get("source")
        )
        transport_url = direct_transport.get("url") or direct_transport.get("source_url")
        transport_note = transport_note or direct_transport.get("note") or direct_transport.get("explanation")
        transport_value = direct_transport.get("status") or direct_transport.get("value")
    else:
        transport_value = direct_transport

    transport_legal_detail = None
    if isinstance(direct_transport, dict):
        transport_legal_detail = (
            direct_transport.get("excerpt")
            or direct_transport.get("rule_text")
            or direct_transport.get("legal_text")
            or direct_transport.get("text")
            or direct_transport.get("citation_text")
        )

    if _origin_citation_text_is_substantive(transport_legal_detail) or _origin_citation_text_is_substantive(
        transport_meta
    ):
        citation_rows.append(
            _compact_source_row(
                "Директен транспорт / неманипулация"
                if _is_bg()
                else "Direct transport / non-manipulation",
                detail=transport_legal_detail,
                meta=transport_meta,
                url=transport_url,
                source_family=(
                    direct_transport.get("source_family") if isinstance(direct_transport, dict) else "origin_treaty"
                )
                or "origin_treaty",
                citation_anchor=(
                    direct_transport.get("citation_anchor") if isinstance(direct_transport, dict) else transport_meta
                )
                or transport_meta,
                effective_date=(direct_transport.get("effective_date") if isinstance(direct_transport, dict) else None),
                confidence=(direct_transport.get("confidence") if isinstance(direct_transport, dict) else None),
                coverage_status=(
                    direct_transport.get("coverage_status") if isinstance(direct_transport, dict) else None
                ),
                icon_cls="bi-truck",
            )
        )

    for source_key in ("citations", "sources", "source_documents"):
        for citation in _as_list(origin_data.get(source_key)):
            if not _origin_mapping_has_legal_citation(citation):
                continue
            citation_rows.append(
                _source_card_from_value(
                    citation,
                    default_source_family="origin_treaty",
                    default_title="Citation",
                    icon_cls="bi-link-45deg",
                )
            )

    if not citation_rows:
        return None

    return _source_section(
        _ui_text("legal_citations", "Legal citations"),
        "sec-origin-citations",
        citation_rows,
        initially_open=False,
    )


def _collect_regulatory_warnings(data, result):
    """Collect regulatory warning objects from compatible serialized results."""
    page_data = _as_dict(data) or {}
    result_data = _as_dict(result) or {}
    sources = [
        result_data.get("regulatory_warnings"),
        page_data.get("regulatory_warnings"),
    ]

    for key in ("classification", "valuation"):
        section = _as_dict(page_data.get(key)) or {}
        if section is not result_data:
            sources.append(section.get("regulatory_warnings"))

    warnings = []
    seen = set()
    for source in sources:
        for warning in _as_list(source):
            warning_data = _as_dict(warning)
            if warning_data is not None:
                measure_id = _present_text(warning_data.get("measure_type_id"))
                label = _present_text(warning_data.get("label"))
                oj_ref = _present_text(warning_data.get("regulation_oj_ref"))
                dedupe_key = (measure_id, label, oj_ref)
            else:
                dedupe_key = ("", _present_text(warning), "")
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            warnings.append(warning)

    return warnings


def _warning_field(warning, key, default=None):
    """Read a field from a regulatory warning dict or model."""
    warning_data = _as_dict(warning)
    if warning_data is not None:
        return warning_data.get(key, default)
    return getattr(warning, key, default)


def _warning_measure_type(warning):
    """Return a regulatory warning measure type as an int when possible."""
    raw_measure = _warning_field(warning, "measure_type_id")
    try:
        return int(raw_measure)
    except (TypeError, ValueError):
        return None


def _regulatory_warning_label(warning):
    """Return a human-readable regulatory warning label."""
    label = _present_scalar_text(_warning_field(warning, "label"))
    if label:
        return label
    measure_id = _warning_measure_type(warning)
    if measure_id is not None:
        return f"Measure type {measure_id}"
    fallback = _present_scalar_text(warning)
    return fallback or "Regulatory measure"


def _regulatory_exposure_category(warning):
    """Map TARIC warning data to the exposure buckets shown in chat."""
    measure_id = _warning_measure_type(warning)
    label = _regulatory_warning_label(warning).lower()

    if measure_id in {552, 554} or any(
        term in label for term in ("anti-dumping", "anti dumping", "countervailing", "cvd")
    ):
        return "ADD/CVD exposure"
    if measure_id in {122, 123} or "quota" in label:
        return "Quota exposure"
    if measure_id in {277, 410, 430, 477} or any(
        term in label for term in ("prohibition", "restriction", "licence", "license", "permit")
    ):
        return "Restriction/licence exposure"
    return "Regulatory exposure"


def _warning_flag(warning, *keys):
    """Return True when any warning field is a truthy flag."""
    for key in keys:
        value = _warning_field(warning, key, False)
        if isinstance(value, str):
            if value.strip().lower() in {"true", "yes", "1", "required"}:
                return True
            continue
        if bool(value):
            return True
    return False


def _regulatory_action_text(exposure_labels):
    """Return the user action for grouped regulatory exposure labels."""
    exposures = set(exposure_labels)
    if "Restriction/licence exposure" in exposures:
        return (
            "Attention: This product is subject to import restrictions. "
            "Manual licence verification is required."
        )
    if "Quota exposure" in exposures:
        return "Attention: This product may be subject to quota controls. Verify quota availability before declaration."
    if "ADD/CVD exposure" in exposures:
        return "Attention: Trade defence measures may apply. Review additional duty exposure before declaration."
    return "Attention: Regulatory measures apply. Manual verification is required before declaration."


def _short_regulatory_label(category):
    """Return a compact row label for regulatory exposure details."""
    return category.replace(" exposure", "")


def _regulatory_warning_detail_row(category, label, detail, url=None):
    """Render one readable regulatory warning row.

    Args:
        category: Grouped exposure category.
        label: TARIC measure label.
        detail: Human-readable summary/action text.
        url: Optional official source URL.

    Returns:
        FastHTML row element.

    Raises:
        None.
    """
    source_link = (
        A(
            "Official source",
            href=url,
            target="_blank",
            cls="vibe-regulatory-link",
        )
        if url
        else None
    )
    return Div(
        Div(_short_regulatory_label(category), cls="vibe-regulatory-warning-label"),
        Div(
            Div(label, cls="vibe-regulatory-warning-title"),
            P(detail or "Manual regulatory review is required before declaration.", cls="vibe-regulatory-warning-detail"),
            source_link,
            cls="vibe-regulatory-warning-copy",
        ),
        cls="vibe-regulatory-warning-row",
    )


def _taric_code_from_data(data, result):
    """Find the best TARIC code available in serialized page data."""
    result_data = _as_dict(result) or {}
    page_data = _as_dict(data) or {}
    classification = _as_dict(page_data.get("classification")) or {}
    item = _as_dict(page_data.get("item")) or {}

    return (
        result_data.get("taric_code")
        or result_data.get("taric_code_formatted")
        or classification.get("taric_code")
        or classification.get("taric_code_formatted")
        or item.get("taric_code")
        or ""
    )


def _render_regulatory_warnings_surface(
    data,
    result,
    content_id,
    section_title="Regulatory measures",
):
    """Render regulatory exposure summary and source rows."""
    warnings = _collect_regulatory_warnings(data, result)
    if not warnings:
        return None, None

    taric_code = _taric_code_from_data(data, result)
    taric_url = get_taric_url(taric_code) if _present_text(taric_code) else ""
    warning_labels = []
    exposure_labels = []
    warning_rows = []

    for warning in warnings:
        label = _regulatory_warning_label(warning)
        category = _regulatory_exposure_category(warning)
        warning_labels.append(label)
        exposure_labels.append(category)

        detail_parts = []
        measure_id = _warning_measure_type(warning)
        if measure_id is not None:
            detail_parts.append(f"Measure type: {measure_id}.")
        oj_ref = _warning_field(warning, "regulation_oj_ref")
        if oj_ref:
            detail_parts.append(f"OJ reference: {oj_ref}")
        if _warning_flag(warning, "manufacturer_required"):
            detail_parts.append("Manufacturer-specific review is required before declaration.")
        additional_code_required = _warning_flag(warning, "additional_code_required")
        additional_code = _warning_field(warning, "additional_code")
        if additional_code_required:
            if additional_code:
                detail_parts.append(f"Additional TARIC code to verify: {additional_code}.")
            else:
                detail_parts.append("Additional TARIC/manufacturer code must be verified.")
        quota_order_number = _warning_field(warning, "quota_order_number")
        if quota_order_number:
            detail_parts.append(f"Quota order number: {quota_order_number}.")
        document_description = _warning_field(warning, "document_description")
        if _warning_flag(warning, "licence_required"):
            detail_parts.append(f"Check required {document_description or 'licence/proof document'}.")
        if _warning_flag(warning, "manual_signoff_required", "manual_signoff"):
            detail_parts.append("Manual signoff required.")
        document_code = _warning_field(warning, "document_code")
        if document_code:
            detail_parts.append(f"Document code: {document_code}.")
        severity = str(_warning_field(warning, "severity") or "warning")
        if severity == "blocked":
            detail_parts.append("Do not release without manual customs signoff.")
        note = (
            _present_scalar_text(_warning_field(warning, "summary"))
            or _present_scalar_text(_warning_field(warning, "manual_action"))
            or _present_scalar_text(_warning_field(warning, "action"))
            or _present_scalar_text(_warning_field(warning, "note"))
            or _present_scalar_text(_warning_field(warning, "notes"))
            or _present_scalar_text(_warning_field(warning, "description"))
        )
        if note:
            detail_parts.append(note)

        row_url = _warning_field(warning, "url") or _warning_field(warning, "source_url") or taric_url
        warning_rows.append(
            _regulatory_warning_detail_row(
                category=category,
                label=label,
                detail=" ".join(detail_parts),
                url=row_url,
            )
        )

    exposure_text = "; ".join(dict.fromkeys(exposure_labels))
    measure_text = "; ".join(dict.fromkeys(warning_labels))
    action_text = _regulatory_action_text(exposure_labels)
    summary = Div(
        Div(
            I(
                cls="bi bi-exclamation-triangle-fill",
                style="color:#854D0E; font-size:0.875rem;",
            ),
            Span(
                "Regulatory measures flagged",
                style="font-weight:600; color:#854D0E; font-size:0.875rem;",
            ),
            cls="d-flex align-items-center gap-2 mb-2",
        ),
        P(action_text, cls="small fw-semibold mb-1", style="color:#854D0E;"),
        P(exposure_text, cls="small mb-1", style="color:#854D0E;") if exposure_text else None,
        P(measure_text, cls="small mb-0", style="color:#854D0E;") if measure_text else None,
        cls="vibe-regulatory-summary",
    )

    return summary, _source_section(section_title, content_id, warning_rows)


def _render_classification_source_meta(data: object, classification: object):
    """Render compact source-count metadata for classification outputs."""

    page_data = _as_dict(data) or {}
    c = _as_dict(classification) or {}

    taric = c.get("taric_code_formatted") or c.get("taric_code")
    legal_notes = [str(note) for note in _as_list(c.get("legal_notes_used")) if note]
    bti_refs = _active_bti_references(c.get("bti_references"), taric)
    pre_evidence = _as_list(c.get("pre_classification_evidence"))
    ecj_rulings = _displayable_ecj_rulings(page_data.get("ecj_rulings") or c.get("ecj_rulings"))
    citation_count = sum(len(_as_list(c.get(source_key))) for source_key in ("citations", "sources"))
    taric_document_count = int(bool(_present_text(taric))) + int(bool(legal_notes))
    bti_count = len(bti_refs)
    precedent_count = len(ecj_rulings)
    retrieval_count = len(pre_evidence)

    if not any((taric_document_count, bti_count, precedent_count, retrieval_count, citation_count)):
        return None

    return Div(
        _classification_source_meta_text(
            bti_count=bti_count,
            taric_document_count=taric_document_count,
            precedent_count=precedent_count,
            retrieval_count=retrieval_count,
            citation_count=citation_count,
        ),
        cls="vibe-source-meta",
    )


def _source_meta_count_label(count: int, singular: str, plural: str | None = None) -> str:
    """Return a compact count label with a singular/plural noun."""

    label = singular if count == 1 else (plural or singular)
    return f"{count} {label}"


def _classification_source_meta_text(
    *,
    bti_count: int,
    taric_document_count: int,
    precedent_count: int,
    retrieval_count: int,
    citation_count: int,
) -> str:
    """Build muted source metadata copy for the Chat classification panel."""

    if get_lang() == "bg":
        parts = []
        if bti_count:
            parts.append(_source_meta_count_label(bti_count, "ОТИ"))
        if taric_document_count:
            parts.append(_source_meta_count_label(taric_document_count, "TARIC"))
        if precedent_count:
            parts.append(_source_meta_count_label(precedent_count, "СЕС"))
        if retrieval_count:
            parts.append(
                _source_meta_count_label(
                    retrieval_count,
                    "предварителна справка",
                    "предварителни справки",
                )
            )
        if citation_count:
            parts.append(
                _source_meta_count_label(
                    citation_count,
                    "доп. източник",
                    "доп. източника",
                )
            )
        return "Източници: " + ", ".join(parts)

    parts = []
    if bti_count:
        parts.append(_source_meta_count_label(bti_count, "BTI", "BTIs"))
    if taric_document_count:
        parts.append(_source_meta_count_label(taric_document_count, "TARIC"))
    if precedent_count:
        parts.append(_source_meta_count_label(precedent_count, "ECJ precedent", "ECJ precedents"))
    if retrieval_count:
        parts.append(_source_meta_count_label(retrieval_count, "preliminary lookup", "preliminary lookups"))
    if citation_count:
        parts.append(_source_meta_count_label(citation_count, "citation", "citations"))
    return "Sources: " + ", ".join(parts)


def _classification_source_summary_text(
    *,
    bti_count,
    taric_document_count,
    precedent_count,
    retrieval_count,
    citation_count,
):
    """Build concise legal-source copy for legacy tests or callers."""

    return _classification_source_meta_text(
        bti_count=bti_count,
        taric_document_count=taric_document_count,
        precedent_count=precedent_count,
        retrieval_count=retrieval_count,
        citation_count=citation_count,
    )


def _humanized_alternative_rejection(reason):
    """Return user-facing copy for rejected classification alternatives."""

    text = _ui_multiline_text(reason)
    if not text:
        return ""
    developer_markers = (
        "llm",
        "residual other",
        "specificity score",
        "more specific child",
        "selected a residual",
    )
    if get_lang() == "bg":
        lowered = text.casefold()
        if any(marker in lowered for marker in developer_markers):
            return "Отхвърлен: Този код е твърде общ. Намерена е по-специфична категория за този продукт."
        if "explicitly described as cotton" in lowered or "6109.10" in lowered:
            return (
                "Отхвърлен: Продуктът е описан като памучен, затова код 6109.10 "
                "е по-специфичен от остатъчната категория 6109.90."
            )
        if "more specific heading" in lowered or "more specific category" in lowered:
            return "Отхвърлен: Избран е по-специфичен код за този продукт."
        if not re.search(r"[\u0400-\u04FF]", text):
            return "Отхвърлен: Алтернативният код не е най-подходящият за описания продукт."
    if any(marker in text.lower() for marker in developer_markers):
        if get_lang() == "bg":
            return "Отхвърлен: Този код е твърде общ. Намерена е по-специфична категория за този продукт."
        return "Rejected: This code is too general. A more specific category was found for this product."
    return text


def _render_valuation_sources(data, valuation):
    """Render compact source rows for valuation outputs."""
    v = _as_dict(valuation) or {}
    rows = []
    method = _present_text(v.get("valuation_method"))
    if method:
        rows.append(
            _compact_source_row(
                _ui_text("ucc_valuation_method", "UCC valuation method"),
                detail=_localized_valuation_text(method),
                source_family="ucc_valuation",
                citation_anchor=_localized_valuation_text(v.get("valuation_article") or method),
                effective_date=v.get("effective_date") or v.get("ucc_effective_date"),
                coverage_status=v.get("coverage_status") or _ui_text("official", "official"),
                icon_cls="bi-journal-check",
            )
        )

    exchange_rate = _present_text(v.get("exchange_rate_used"))
    if exchange_rate:
        currency = _present_text(v.get("currency"))
        rows.append(
            _compact_source_row(
                _ui_text("currency_conversion", "Currency conversion"),
                detail=(
                    f"{_ui_text('exchange_rate_used', 'Exchange rate used')}: {exchange_rate}."
                    + (f" {_ui_text('currency', 'Currency')}: {currency}." if currency else "")
                ),
                meta=_ui_text("ecb_reference_rate_where_available", "ECB reference rate where available"),
                source_family="ecb_reference_rate",
                citation_anchor=v.get("exchange_rate_source") or "ECB reference rate",
                effective_date=v.get("exchange_rate_date"),
                confidence=v.get("exchange_rate_confidence"),
                coverage_status=v.get("exchange_rate_coverage_status"),
                icon_cls="bi-currency-exchange",
            )
        )

    taric_code = _taric_code_from_data(data, v)
    if _present_text(taric_code):
        landed_confidence = _as_dict(v.get("landed_cost_confidence")) or {}
        duty_source = _as_dict(landed_confidence.get("duty_rate_source")) or {}
        rate_choice = _as_dict(landed_confidence.get("rate_choice")) or {}
        duty_parts = []
        if v.get("duty_rate") is not None:
            duty_parts.append(f"{_ui_text('duty_rate', 'Duty rate')}: {v.get('duty_rate')}%.")
        origin_country = _present_text(duty_source.get("origin_country"))
        if origin_country:
            duty_parts.append(
                f"{'Произход' if get_lang() == 'bg' else 'Origin'}: {origin_country}."
            )
        source_name = _localized_valuation_duty_source_name(duty_source.get("source_name"))
        if source_name:
            duty_parts.append(
                f"{'Източник' if get_lang() == 'bg' else 'Source'}: {source_name}."
            )
        selected_basis = _localized_valuation_rate_basis(rate_choice.get("selected_basis"))
        if selected_basis:
            duty_parts.append(
                f"{'Основа' if get_lang() == 'bg' else 'Basis'}: {selected_basis}."
            )
        duty_expression = v.get("duty_expression")
        if duty_expression:
            duty_parts.append(f"{_ui_text('duty_expression', 'Duty expression')}: {duty_expression}.")
        rows.append(
            _compact_source_row(
                _ui_text("taric_duty_measures", "TARIC duty and measures"),
                detail=" ".join(duty_parts)
                or _ui_text("eu_taric_source_for", "EU TARIC source for {value}.", value=taric_code),
                url=duty_source.get("source_reference") or get_taric_url(taric_code),
                source_family=duty_source.get("source_type") or "taric_official_measures",
                citation_anchor=duty_source.get("taric_code") or taric_code,
                effective_date=v.get("taric_effective_date") or v.get("effective_date"),
                confidence=v.get("duty_rate_confidence") or landed_confidence.get("calculation_confidence"),
                coverage_status=duty_source.get("evidence_status")
                or v.get("taric_coverage_status")
                or _ui_text("official", "official"),
                icon_cls="bi-box-arrow-up-right",
            )
        )

    for source_key in ("citations", "sources", "valuation_sources"):
        for source in _as_list(v.get(source_key)):
            rows.append(
                _source_card_from_value(
                    source,
                    default_source_family="valuation_source",
                    default_title=_ui_text("valuation_citation", "Valuation citation"),
                    icon_cls="bi-link-45deg",
                )
            )

    return _source_section(_ui_text("valuation_sources", "Valuation sources"), "sec-valuation-sources", rows)


def _localized_valuation_duty_source_name(value: object) -> str:
    """Return a localized duty source label."""

    text = _present_text(value)
    if not text:
        return ""
    if get_lang() != "bg":
        return text
    lowered = text.casefold()
    if "not attempted" in lowered:
        return "справката за мито не е изпълнена"
    if "failed" in lowered:
        return "EU TARIC справката за мито е неуспешна"
    if "returned no rate" in lowered:
        return "EU TARIC не върна потвърдена ставка"
    if "taric duty lookup" in lowered:
        return "EU TARIC справка за мито"
    return text


def _localized_valuation_rate_basis(value: object) -> str:
    """Return a localized duty-rate basis label."""

    text = _present_text(value).casefold()
    if not text or text == "unknown":
        return ""
    if get_lang() != "bg":
        return text.upper() if text == "mfn" else text
    labels = {
        "mfn": "MFN/обща TARIC ставка",
        "preferential": "преференциална ставка",
        "quota": "тарифна квота",
    }
    return labels.get(text, text)


def _draft_valuation_duty_rate_label(valuation_data: object) -> str:
    """Return a draft-ledger duty rate label that reflects the selected rate basis."""

    data = _as_dict(valuation_data) or {}
    landed_confidence = _as_dict(data.get("landed_cost_confidence")) or {}
    rate_choice = _as_dict(landed_confidence.get("rate_choice")) or {}
    selected_basis = (
        _present_text(rate_choice.get("selected_basis"))
        .casefold()
        .replace("-", "_")
        .replace(" ", "_")
    )
    if selected_basis == "preferential":
        return _ui_text("preferential_duty_rate", "Preferential Duty Rate")
    if selected_basis in {"mfn", "non_preferential", "third_country", "erga_omnes"}:
        return _ui_text("non_preferential_duty_rate", "Non-preferential Duty Rate")
    return _ui_text("duty_rate", "Duty Rate")


def _render_valuation_regulatory_warnings(data, valuation):
    """Render surfaced TARIC regulatory warnings and source links."""
    return _render_regulatory_warnings_surface(
        data,
        valuation,
        "sec-valuation-regulatory",
        section_title=_ui_text("regulatory_measures", "Regulatory measures"),
    )


def _review_status_badge(status, *, muted: bool = False):
    """Render a compact review status badge."""
    status_text = (_present_text(status) or "not_applicable").strip().lower()
    if muted:
        color = ("#F1F5F9", "#64748B")
    else:
        color = {
            "selected": ("#DCFCE7", "#166534"),
            "present": ("#DCFCE7", "#166534"),
            "declared": ("#DCFCE7", "#166534"),
            "confirmed": ("#DCFCE7", "#166534"),
            "attempted": ("#EFF6FF", "#1D4ED8"),
            "awaiting_data": ("#FEF9C3", "#854D0E"),
            "needs_review": ("#FEF9C3", "#854D0E"),
            "missing": ("#FEE2E2", "#991B1B"),
            "blocked": ("#FEE2E2", "#991B1B"),
            "not_applicable": ("#F1F5F9", "#475569"),
            "skipped": ("#F1F5F9", "#475569"),
            "status_pending": ("#FEF9C3", "#854D0E"),
            "status_missing_info": ("#FEF9C3", "#854D0E"),
            "status_closed_non_pref": ("#F1F5F9", "#475569"),
            "status_completed_with_reservations": ("#FEF9C3", "#854D0E"),
        }.get(status_text, ("#F1F5F9", "#475569"))
    return Span(
        _localized_status_text(status_text),
        style=(
            f"background:{color[0]}; color:{color[1]}; border-radius:6px; "
            "padding:8px; font-size:12px; font-weight:600;"
        ),
    )


def _render_requirement_rows(requirements):
    """Render valuation review requirements as compact rows."""
    rows = []
    for requirement in _as_list(requirements):
        req = _as_dict(requirement) or {}
        if not req:
            continue
        rows.append(
            Div(
                Div(
                    Span(_present_text(req.get("label")) or req.get("key"), style="font-size:13px; color:#334155;"),
                    _review_status_badge(req.get("status")),
                    style="display:flex; justify-content:space-between; align-items:center; gap:8px;",
                ),
                Div(
                    _present_text(req.get("note")) or _present_text(req.get("article")),
                    style="font-size:12px; color:#64748B; margin-top:4px;",
                )
                if _present_text(req.get("note")) or _present_text(req.get("article"))
                else None,
                style="padding:8px 0; border-bottom:1px solid #F1F5F9;",
            )
        )
    return rows


def _render_valuation_cascade_review(valuation):
    """Render the UCC Article 70-74 valuation cascade review contract."""
    v = _as_dict(valuation) or {}
    review = _as_dict(v.get("cascade_review")) or {}
    if not review:
        return None

    methods = [_as_dict(method) or {} for method in _as_list(review.get("methods"))]
    additions = [_as_dict(item) or {} for item in _as_list(review.get("additions"))]
    deductions = [_as_dict(item) or {} for item in _as_list(review.get("deductions"))]
    manual_inputs = [_as_dict(item) or {} for item in _as_list(review.get("manual_inputs"))]
    currency_rate = _as_dict(review.get("currency_rate")) or {}
    incoterm = _as_dict(review.get("incoterm")) or {}
    related_party = _as_dict(review.get("related_party")) or {}
    active_manual_method = _active_manual_method_code(review)
    finality = _present_text(v.get("finality")).lower()
    method_text = _present_text(v.get("valuation_method")).casefold()
    is_pending = finality in {"requires_input", "blocked", "requires_review"} or method_text == "requires more information"
    visible_adjustments = [
        item for item in additions + deductions if item.get("status") in {"present", "missing", "needs_review"}
    ]

    return CollapsibleSection(
        "Преглед на каскадата за митническа стойност" if _is_bg() else "Valuation cascade review",
        "sec-valuation-cascade-review",
        Div(
            Div(
                H6(
                    "Каскада по членове 70-74 от МКС" if _is_bg() else "UCC Article 70-74 cascade",
                    style="font-size:16px; font-weight:600; color:#0F172A; margin:0;",
                ),
                P(
                    (
                        "Прегледайте избрания метод, резервните методи, нужните данни и ръчните входове за методи D/E/F преди подаване."
                        if _is_bg()
                        else "Review the selected valuation method, fallbacks, required data, and manual D/E/F inputs before filing."
                    ),
                    style="font-size:13px; color:#64748B; margin:8px 0 0;",
                ),
                style="padding:16px; border-bottom:1px solid #E2E8F0;",
            ),
            Div(
                *[
                    Div(
                        Div(
                            Span(
                                (
                                    f"Метод {method.get('method_code')} - {_localized_valuation_text(method.get('method_name'))}"
                                    if _is_bg()
                                    else f"Method {method.get('method_code')} - {method.get('method_name')}"
                                ),
                                style="font-size:13px; font-weight:600; color:#0F172A;",
                            ),
                            _review_status_badge(method.get("status")),
                            style="display:flex; justify-content:space-between; align-items:center; gap:8px;",
                        ),
                        Div(
                            _localized_valuation_text(method.get("article")),
                            style="font-size:12px; color:#64748B; margin-top:4px;",
                        ),
                        Div(
                            _localized_valuation_text(method.get("fallback_reason")),
                            style="font-size:12px; color:#854D0E; margin-top:4px;",
                        )
                        if _present_text(method.get("fallback_reason"))
                        else None,
                        style="padding:12px 0; border-bottom:1px solid #F1F5F9;",
                    )
                    for method in methods
                    if method
                ],
                style="padding:0 16px;",
            ),
            Div(
                Div(
                    Span(
                        "Валутен курс" if _is_bg() else "Currency rate",
                        style="font-size:12px; color:#64748B; text-transform:uppercase; font-weight:600;",
                    ),
                    _review_status_badge(currency_rate.get("status")),
                    P(
                        _localized_valuation_text(currency_rate.get("note"))
                        or ("Валутното преобразуване е прегледано." if _is_bg() else "Currency conversion reviewed."),
                        style="font-size:13px; color:#334155; margin:8px 0 0;",
                    ),
                    style="padding:12px; border:1px solid #E2E8F0; border-radius:8px;",
                ),
                Div(
                    Span(
                        "Логика по Incoterm" if _is_bg() else "Incoterm logic",
                        style="font-size:12px; color:#64748B; text-transform:uppercase; font-weight:600;",
                    ),
                    P(
                        _localized_valuation_text(incoterm.get("logic")),
                        style="font-size:13px; color:#334155; margin:8px 0 0;",
                    ),
                    style="padding:12px; border:1px solid #E2E8F0; border-radius:8px;",
                ),
                Div(
                    Span(
                        "Проверка за свързани лица" if _is_bg() else "Related-party check",
                        style="font-size:12px; color:#64748B; text-transform:uppercase; font-weight:600;",
                    ),
                    _review_status_badge(related_party.get("status")),
                    P(
                        _localized_valuation_text(related_party.get("note")),
                        style="font-size:13px; color:#334155; margin:8px 0 0;",
                    ),
                    style="padding:12px; border:1px solid #E2E8F0; border-radius:8px;",
                ),
                style="display:grid; grid-template-columns:repeat(auto-fit, minmax(180px, 1fr)); gap:8px; padding:16px;",
            ),
            Div(
                H6(
                    "Добавки и приспадания" if _is_bg() else "Additions and deductions",
                    style="font-size:14px; font-weight:600; color:#0F172A; margin:0 0 8px;",
                ),
                *[
                    Div(
                        Span(
                            _localized_valuation_text(item.get("label")),
                            style="font-size:13px; color:#334155;",
                        ),
                        _review_status_badge(item.get("status")),
                        Span(
                            f"{item.get('amount')} {item.get('currency')}",
                            style="font-size:12px; color:#64748B; font-family:'JetBrains Mono', monospace;",
                        ),
                        style="display:grid; grid-template-columns:1fr auto auto; gap:8px; align-items:center; padding:8px 0; border-bottom:1px solid #F1F5F9;",
                    )
                    for item in visible_adjustments
                    if item
                ],
                style="padding:0 16px 16px;",
            )
            if visible_adjustments
            else None,
            Div(
                H6(
                    "Ръчни входове за методи D/E/F" if _is_bg() else "Manual Method D/E/F inputs",
                    style="font-size:14px; font-weight:600; color:#0F172A; margin:0 0 8px;",
                ),
                *[
                    Div(
                        Div(
                            Span(
                                _localized_valuation_text(manual_input.get("label")),
                                style="font-size:13px; font-weight:600; color:#0F172A;",
                            ),
                            _review_status_badge(
                                "present" if manual_input.get("provided") else "needs_review",
                                muted=bool(
                                    not manual_input.get("provided")
                                    and _present_text(manual_input.get("method_code")).upper() != active_manual_method
                                ),
                            ),
                            style="display:flex; justify-content:space-between; align-items:center;",
                        ),
                        *(
                            _render_requirement_rows(manual_input.get("required_fields"))
                            if (
                                manual_input.get("provided")
                                or _present_text(manual_input.get("method_code")).upper() == active_manual_method
                            )
                            else []
                        ),
                        style="padding:12px 0; border-bottom:1px solid #F1F5F9;",
                    )
                    for manual_input in manual_inputs
                    if manual_input
                ],
                style="padding:0 16px 16px;",
            ),
            style="border:1px solid #E2E8F0; border-radius:8px; background:#FFFFFF;",
        ),
        initially_open=not is_pending,
    )


def _format_valuation_amount(value, fallback: str = "Pending") -> str:
    """Format an optional EUR amount for the valuation panel."""

    if value is None:
        return fallback
    try:
        return f"€{float(value):,.2f}"
    except (TypeError, ValueError):
        return fallback


def _format_valuation_rate(value) -> str | None:
    """Format an optional percentage rate for the valuation panel."""

    if value is None:
        return None
    try:
        return f"{float(value):.2f}%"
    except (TypeError, ValueError):
        return None


def _valuation_step_amount_text(step) -> str:
    """Return the audit-trail amount text without implying zero-value adjustments."""

    item = _as_dict(step) or {}
    label = _present_text(item.get("label")).casefold()
    category = _present_text(item.get("category")).casefold()
    is_informational = (
        category in {"info", "informational", "metadata", "conversion", "rate"}
        or "currency conversion" in label
        or "exchange rate" in label
    )
    eur_amount = item.get("eur_amount")
    if is_informational and _valuation_has_zero_value(eur_amount):
        running_total = item.get("running_total")
        if not _valuation_has_zero_value(running_total):
            return _format_valuation_amount(running_total, fallback="-")
        return "-"
    return _format_valuation_amount(eur_amount, fallback="-")


def _format_valuation_draft_amount(value, currency: str = "") -> str:
    """Format a draft valuation amount in its source currency."""

    if value is None:
        return "Pending"
    try:
        formatted = f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return "Pending"
    clean_currency = _present_text(currency)
    return f"{formatted} {clean_currency}".strip()


def _valuation_has_zero_value(value) -> bool:
    """Return whether a customs-value result is effectively zero."""

    if value is None:
        return True
    try:
        return float(value) == 0
    except (TypeError, ValueError):
        return False


def _valuation_pending_panel(valuation):
    """Render missing valuation facts when the method cascade needs more input."""

    v = _as_dict(valuation) or {}
    items = []
    seen = set()
    for raw_item in _as_list(v.get("missing_information")) + _as_list(v.get("calculation_blockers")):
        text = _humanize_valuation_panel_item(raw_item)
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        items.append(text)

    if not items:
        return None

    is_bg = get_lang() == "bg"
    has_advisory_customs_value = not _valuation_has_zero_value(v.get("customs_value"))
    title = "Необходима е още информация" if is_bg else "Information still needed"
    if has_advisory_customs_value:
        body = (
            "Митническата стойност е изчислена консултативно, но тези факти липсват за готови за подаване мито и landed cost."
            if is_bg
            else "The customs value is calculated for advisory use; these facts are still needed before duty and landed cost are filing-ready."
        )
    else:
        body = (
            "Попълнете тези факти, за да продължим с митническата стойност."
            if is_bg
            else "Provide these facts so the customs value can be completed."
        )
    return Div(
        Div(
            I(cls="bi bi-info-circle", style="color:#64748B; font-size:1rem;"),
            Div(
                Div(title, style="font-weight:600; color:#0F172A; font-size:0.875rem;"),
                Div(body, style="color:#334155; font-size:0.875rem; line-height:1.5;"),
                Ul(
                    *[Li(item, style="margin-bottom:4px;") for item in items],
                    style="margin:8px 0 0; padding-left:18px; color:#334155; font-size:0.875rem;",
                ),
                style="min-width:0;",
            ),
            style="display:flex; gap:0.75rem; align-items:flex-start;",
        ),
        cls="vibe-origin-banner vibe-origin-banner-info",
    )


def _humanize_valuation_panel_item(value) -> str:
    """Return a user-facing Valuation missing-fact label."""

    text = _present_text(value)
    if not text:
        return ""
    lowered = text.casefold()
    if get_lang() == "bg":
        bg_mappings = (
            ("duty_rate", "митническа ставка"),
            ("taric duty lookup", "потвърдена митническа ставка"),
            ("confirmed duty rate", "потвърдена митническа ставка"),
            ("manual_duty_calculation", "ръчно изчисление на специфично или комбинирано мито"),
            ("specific or compound duty", "ръчно изчисление на специфично или комбинирано мито"),
            ("incoterm_named_place", "място/пристанище по Incoterm"),
            ("total invoice value", "стойност по фактурата"),
            ("invoice value", "стойност по фактурата"),
            ("invoice date", "дата на фактурата"),
            ("commercial level", "търговско ниво"),
            ("commercial_level", "търговско ниво"),
            ("country_of_origin", "държава на произход"),
            ("invoice_date", "дата на фактурата"),
            ("invoice_value", "стойност по фактурата"),
            ("method_d_data", "данни за Метод D"),
            ("method_e_data", "данни за Метод E"),
            ("related_party_justification", "обосновка за свързани лица"),
            ("freight_to_eu_border", "транспорт до границата на ЕС"),
            ("incoterm", "условие на доставка (Incoterm)"),
            ("quantity", "количество"),
            ("unit", "мерна единица"),
            ("currency", "валута"),
        )
        for token, label in bg_mappings:
            if token in lowered:
                return label
        if "valuation flow still needs" in lowered:
            return "липсващи данни за митническата стойност"
        if _looks_conversational_panel_value(text):
            return ""

    replacements = {
        "requires_more_info:": "",
        "blocked:": "",
        "duty_rate": "duty rate",
        "manual_duty_calculation": "manual duty calculation",
        "incoterm_named_place": "destination port or place",
        "total invoice value": "invoice value",
        "commercial_level": "commercial level",
        "country_of_origin": "country of origin",
        "invoice_date": "invoice date",
        "invoice_value": "invoice value",
        "method_d_data": "Method D data",
        "method_e_data": "Method E data",
        "related_party_justification": "related-party justification",
        "freight_to_eu_border": "freight to the EU border",
        "incoterm": "Incoterm",
        "quantity": "quantity",
        "unit": "unit",
    }
    cleaned = text
    for raw, friendly in replacements.items():
        cleaned = re.sub(raw, friendly, cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace("_", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .;:")
    if "valuation flow still needs explicit" in lowered and "destination port or place" in cleaned:
        return "Destination port or place named in the Incoterm"
    return cleaned


def _localized_valuation_text(value: object) -> str:
    """Return localized text for common Valuation panel labels."""

    text = _present_text(value)
    if not text or get_lang() != "bg":
        return text
    lowered = text.casefold()
    if "country_of_origin" in lowered or "country of origin" in lowered:
        if "method b" in lowered or "identical" in lowered:
            return (
                "Необходима е държава на произход, преди да се търсят идентични "
                "стоки от същата държава по чл. 74(2) МКС."
            )
        if "method c" in lowered or "similar" in lowered:
            return (
                "Необходима е държава на произход, преди да се търсят сходни "
                "стоки от същата държава по чл. 74(2) МКС."
            )
        return "Необходима е държава на произход за изчисляване на митото."
    if "article 70 transaction value did not produce the selected result" in lowered:
        return "Стойността на сделката по чл. 70 не е избраният приложим резултат."
    if "article 70 transaction value blocked" in lowered:
        return "Стойността на сделката по чл. 70 е блокирана, защото цената между свързани лица не е обоснована."
    if "no suitable identical-goods value" in lowered:
        return "Не е избрана подходяща стойност за идентични стоки."
    if "no suitable similar-goods value" in lowered:
        return "Не е избрана подходяща стойност за сходни стоки."
    text = re.sub(r"\b(?:REQUIRES_MORE_INFO|BLOCKED)\s*:\s*", "", text, flags=re.IGNORECASE)
    replacements = {
        "Method A - Transaction Value": "Метод A - стойност на сделката",
        "Transaction Value": "стойност на сделката",
        "Method B - Identical Goods": "Метод B - идентични стоки",
        "Identical Goods": "идентични стоки",
        "Method C - Similar Goods": "Метод C - сходни стоки",
        "Similar Goods": "сходни стоки",
        "Method D - Deductive Value": "Метод D - дедуктивна стойност",
        "Deductive Value": "дедуктивна стойност",
        "Method E - Computed Value": "Метод E - изчислена стойност",
        "Computed Value": "изчислена стойност",
        "Method F - Fall-back": "Метод F - резервен метод",
        "Fall-back / Reasonable Means": "резервен метод / разумни средства",
        "Requires More Information": "Нужна е още информация",
        "Failed": "Неуспешно",
        "Invoice value (transaction price)": "Стойност по фактурата (стойност на сделката)",
        "Transport to EU border (Art. 71§1(e))": "Транспорт до границата на ЕС (чл. 71§1(e) МКС)",
        "Insurance (Art. 71§1(e))": "Застраховка (чл. 71§1(e) МКС)",
        "Currency conversion": "Валутно преобразуване",
        "Customs value (Art. 70 UCC)": "Митническа стойност (чл. 70 МКС)",
        "UCC Article 70": "МКС чл. 70",
        "UCC Article 74(2)(a)": "МКС чл. 74(2)(a)",
        "UCC Article 74(2)(b)": "МКС чл. 74(2)(b)",
        "UCC Article 74(2)(c)": "МКС чл. 74(2)(c)",
        "UCC Article 74(2)(d)": "МКС чл. 74(2)(d)",
        "UCC Article 74(3)": "МКС чл. 74(3)",
        "base": "основа",
        "conversion": "преобразуване",
        "subtotal": "междинна сума",
        "addition": "добавка",
        "deduction": "приспадане",
    }
    localized = text
    for raw, friendly in replacements.items():
        localized = re.sub(re.escape(raw), friendly, localized, flags=re.IGNORECASE)
    return localized


def _session_evidence_module_label(module: str) -> str:
    """Return a localized document-module label."""

    is_bg = get_lang() == "bg"
    labels = {
        "classification": "Документи за класификация" if is_bg else "Classification Docs",
        "origin": "Документи за произход" if is_bg else "Origin Docs",
        "valuation": "Документи за митническа стойност" if is_bg else "Valuation Docs",
        "batch": "Batch документи" if is_bg else "Batch Docs",
        "unknown": "Други документи" if is_bg else "Other Docs",
    }
    return labels.get(module, labels["unknown"])


def _session_evidence_status_label(source_type: object) -> str:
    """Map extraction implementation labels to user-facing document status."""

    raw = _present_text(source_type).casefold()
    if not raw:
        return ""
    if raw in {"mistral_ocr", "ocr", "ocr_verified", "ocr_cache", "docx", "image", "pdf"}:
        return "Извлечено" if get_lang() == "bg" else "Extracted"
    if raw in {"user", "user_upload", "manual"}:
        return "Добавено" if get_lang() == "bg" else "Added"
    return "Извлечено" if get_lang() == "bg" else "Extracted"


def _render_session_evidence_card(data):
    """Render uploaded session documents grouped by workflow module."""

    page_data = _as_dict(data) or {}
    documents = [
        document
        for document in (_as_dict(raw_document) for raw_document in _as_list(page_data.get("session_documents")))
        if document and _present_text(document.get("filename"))
    ]
    if not documents:
        return None

    is_bg = get_lang() == "bg"
    module_order = ["classification", "origin", "valuation", "batch", "unknown"]
    groups = []
    for module in module_order:
        module_documents = [
            document
            for document in documents
            if (_present_text(document.get("source_module")) or "unknown") == module
        ]
        if not module_documents:
            continue
        rows = []
        for document in module_documents:
            doc_label = (
                _present_text(document.get("document_type_label"))
                or _display_name(document.get("document_type"))
                or ("Документ" if is_bg else "Document")
            )
            meta = _session_evidence_status_label(document.get("source_type"))
            rows.append(
                Div(
                    I(cls="bi bi-paperclip vibe-session-evidence-icon"),
                    Div(
                        Div(_present_text(document.get("filename")), cls="vibe-session-evidence-file"),
                        Div(doc_label, cls="vibe-session-evidence-type"),
                        cls="vibe-session-evidence-main",
                    ),
                    Span(meta, cls="vibe-session-evidence-meta") if meta else None,
                    cls="vibe-session-evidence-row",
                )
            )
        groups.append(
            Div(
                Div(_session_evidence_module_label(module), cls="vibe-session-evidence-group-title"),
                *rows,
                cls="vibe-session-evidence-group",
            )
        )

    if not groups:
        return None

    return Div(
        Div(
            I(cls="bi bi-folder2-open vibe-session-evidence-title-icon"),
            H6("Доказателства в сесията" if is_bg else "Session Evidence", cls="vibe-session-card-title"),
            cls="vibe-session-card-heading",
        ),
        *groups,
        cls="vibe-session-evidence-card",
    )


def _draft_valuation_rows(invoice_analysis, valuation):
    """Return visible rows for the draft valuation ledger."""

    analysis = _as_dict(invoice_analysis) or {}
    valuation_data = _as_dict(valuation) or {}
    if not analysis:
        return []

    is_bg = get_lang() == "bg"
    currency = _present_text(analysis.get("currency"))
    rows: list[tuple[str, str, str]] = []

    def add_row(label_en: str, label_bg: str, value: object, state: str = "present") -> None:
        text = _present_text(value)
        if not text:
            return
        rows.append((label_bg if is_bg else label_en, text, state))

    total_includes_tax = analysis.get("invoice_total_includes_tax") is True
    add_row(
        "Net Commercial Value (excl. VAT/tax)" if total_includes_tax else "Commercial Value",
        "Нетна търговска стойност (без ДДС)" if total_includes_tax else "Търговска стойност",
        _format_valuation_draft_amount(analysis.get("base_price"), currency)
        if analysis.get("base_price") is not None
        else "",
    )
    if analysis.get("tax_vat_amount") is not None:
        add_row(
            "VAT / Tax",
            "ДДС / данък",
            _format_valuation_draft_amount(analysis.get("tax_vat_amount"), currency),
            "deduction",
        )
    if analysis.get("invoice_total_payable") is not None:
        add_row(
            "Invoice Total Payable",
            "Сума за плащане по фактура",
            _format_valuation_draft_amount(analysis.get("invoice_total_payable"), currency),
        )
    add_row("Currency", "Валута", currency)
    add_row("Invoice Date", "Дата на фактура", analysis.get("invoice_date"))

    incoterm = _clean_panel_incoterm(analysis.get("incoterm"))
    named_place = _clean_panel_place(analysis.get("incoterm_named_place"))
    add_row(
        "Incoterm",
        "Incoterm",
        f"{incoterm} - {named_place}" if incoterm and named_place else incoterm,
    )
    quantity = analysis.get("quantity")
    unit = _present_text(analysis.get("unit"))
    add_row(
        "Quantity",
        "Количество",
        f"{quantity:g} {unit}".strip() if isinstance(quantity, (int, float)) else "",
    )

    addition_labels = {
        "transport_to_border": ("Freight to EU Border", "Транспорт до границата на ЕС"),
        "insurance": ("Insurance", "Застраховка"),
        "commissions": ("Commissions", "Комисиони"),
        "royalties": ("Royalties", "Роялти"),
        "packaging": ("Packing", "Опаковка"),
        "assists": ("Assists", "Assists/инструменти"),
    }
    for key, (label_en, label_bg) in addition_labels.items():
        value = (_as_dict(analysis.get("detected_additions")) or {}).get(key)
        if value in (None, "", 0, 0.0):
            continue
        add_row(label_en, label_bg, _format_valuation_draft_amount(value, currency))

    deduction_labels = {
        "transport_internal_eu": ("Internal EU Transport", "Вътрешен транспорт в ЕС"),
        "installation_costs": ("Installation Costs", "Монтаж след внос"),
        "buying_commissions": ("Buying Commissions", "Комисиони за покупка"),
        "eu_duties_taxes": ("EU Duties/Taxes", "Мита/данъци в ЕС"),
    }
    for key, (label_en, label_bg) in deduction_labels.items():
        value = (_as_dict(analysis.get("detected_deductions")) or {}).get(key)
        if value in (None, "", 0, 0.0):
            continue
        add_row(label_en, label_bg, _format_valuation_draft_amount(value, currency), "deduction")

    related_party = analysis.get("is_related_party")
    if related_party is not None:
        add_row(
            "Related Party",
            "Свързани лица",
            ("Yes" if related_party else "No") if not is_bg else ("Да" if related_party else "Не"),
        )

    customs_value = valuation_data.get("customs_value")
    finality = _present_text(valuation_data.get("finality")).lower()
    pending_value = (
        not valuation_data
        or _valuation_has_zero_value(customs_value)
    )
    customs_value_label = "Митническа стойност" if is_bg else "Customs " + "Value"
    customs_value_state = "pending" if pending_value or finality in {"requires_input", "blocked", "requires_review"} else "present"
    rows.append(
        (
            customs_value_label,
            "Pending" if pending_value and not is_bg else ("Предстои" if pending_value else _format_valuation_amount(customs_value)),
            customs_value_state,
        )
    )
    duty_rate = _format_valuation_rate(valuation_data.get("duty_rate"))
    if duty_rate:
        rows.append((_draft_valuation_duty_rate_label(valuation_data), duty_rate, "pending"))

    duty_amount = _format_valuation_amount(valuation_data.get("duty_amount"), fallback="")
    if duty_amount:
        rows.append((_ui_text("estimated_duty", "Estimated Duty"), duty_amount, "pending"))

    return rows


def _active_manual_method_code(review: dict) -> str | None:
    """Return the currently active manual valuation method, if any."""

    next_method = _present_text(review.get("next_required_method")).upper()
    if next_method in {"D", "E", "F"}:
        return next_method
    selected_method = _present_text(review.get("selected_method_code")).upper()
    if selected_method in {"D", "E", "F"}:
        return selected_method
    for manual_input in _as_list(review.get("manual_inputs")):
        item = _as_dict(manual_input) or {}
        if _present_text(item.get("note")).casefold() == "active manual input step.":
            code = _present_text(item.get("method_code")).upper()
            return code if code in {"D", "E", "F"} else None
    return None


def _render_draft_valuation_card(data, valuation):
    """Render live extracted valuation facts before final calculation."""

    page_data = _as_dict(data) or {}
    analysis = _as_dict(page_data.get("invoice_analysis")) or {}
    rows = _draft_valuation_rows(analysis, valuation)
    if not rows:
        return None

    is_bg = get_lang() == "bg"
    missing_fields = [
        _humanize_valuation_panel_item(field)
        for field in _as_list(analysis.get("missing_fields"))
        if _humanize_valuation_panel_item(field)
    ]

    return Div(
        Div(
            I(cls="bi bi-calculator vibe-session-evidence-title-icon"),
            H6("Чернова митническа стойност" if is_bg else "Draft Valuation", cls="vibe-session-card-title"),
            cls="vibe-session-card-heading",
        ),
        Div(
            *[
                Div(
                    Span(label, cls="vibe-draft-ledger-label"),
                    Span(value, cls=f"vibe-draft-ledger-value vibe-draft-ledger-{state}"),
                    cls="vibe-draft-ledger-row",
                )
                for label, value, state in rows
            ],
            cls="vibe-draft-ledger",
        ),
        Div(
            Span("Липсващи данни:" if is_bg else "Missing data:", cls="vibe-draft-missing-title"),
            (
                Div(missing_fields[0], cls="vibe-draft-missing-single")
                if len(missing_fields) == 1
                else Ul(
                    *[Li(field) for field in missing_fields[:6]],
                    cls="vibe-draft-missing-list",
                )
            ),
            cls="vibe-draft-missing",
        )
        if missing_fields
        else None,
        cls="vibe-draft-valuation-card",
    )


def _render_non_preferential_result(result):
    """Render the Art. 60 non-preferential origin companion result."""
    if not isinstance(result, dict):
        return None

    raw_country_name = result.get("origin_country_name") or "Undetermined"
    country_name = (
        _ui_text("undetermined", "Undetermined")
        if str(raw_country_name).strip().casefold() == "undetermined"
        else _localized_origin_panel_text(raw_country_name)
    )
    country_code = result.get("origin_country")
    confidence = str(result.get("confidence") or "unknown").upper()
    rule = _localized_origin_panel_text(result.get("rule_applied") or "UCC Art. 60")
    explanation = _localized_origin_panel_text(
        result.get("explanation") or result.get("processing_assessment")
    )
    assessment = _localized_origin_panel_text(result.get("confidence_reasoning"))
    annex_warning = result.get("annex_22_01_warning")
    manual_review_required = bool(result.get("manual_review_required"))
    certificate_warning = result.get("certificate_warning")
    certificate_may_be_required = bool(
        result.get("non_preferential_certificate_may_be_required")
    )
    warning_text = _localized_origin_panel_text(
        annex_warning
        or "Manual review is required before finalising this non-preferential origin result."
    )
    conf_cls = "vibe-conf-low"
    if confidence == "HIGH":
        conf_cls = "vibe-conf-high"
    elif confidence == "MEDIUM":
        conf_cls = "vibe-conf-medium"
    warning_panel = (
        Div(
            I(cls="bi bi-exclamation-triangle-fill", style="font-size:0.875rem; margin-top:2px;"),
            Div(
                Strong(
                    _ui_text(
                        "annex_22_01_review_required",
                        "Annex 22-01 list-rule review required",
                    ),
                    style="display:block; font-size:0.875rem; color:#854D0E; margin-bottom:4px;",
                ),
                P(
                    warning_text,
                    style="font-size:0.8125rem; color:#854D0E; margin:0;",
                ),
            ),
            style="display:flex; gap:8px; background:#FEF9C3; color:#854D0E; border:1px solid #FDE68A; border-radius:8px; padding:12px; margin-bottom:16px;",
        )
        if annex_warning or manual_review_required
        else None
    )
    certificate_panel = (
        Div(
            I(cls="bi bi-file-earmark-text-fill", style="font-size:0.875rem; margin-top:2px;"),
            Div(
                Strong(
                    _ui_text(
                        "annex_22_02_certificate_may_be_required",
                        "Annex 22-02 certificate may be required",
                    ),
                    style="display:block; font-size:0.875rem; color:#854D0E; margin-bottom:4px;",
                ),
                P(
                    _localized_origin_panel_text(certificate_warning),
                    style="font-size:0.8125rem; color:#854D0E; margin:0;",
                ),
            ),
            style="display:flex; gap:8px; background:#FEF9C3; color:#854D0E; border:1px solid #FDE68A; border-radius:8px; padding:12px; margin-bottom:16px;",
        )
        if certificate_may_be_required and certificate_warning
        else None
    )
    is_undetermined = str(raw_country_name).strip().casefold() == "undetermined"

    if is_undetermined and (warning_panel or certificate_panel):
        return Div(
            H6(
                _ui_text("non_preferential_companion", "Non-preferential companion check"),
                cls="font-semibold text-sm mb-2",
            ),
            P(
                _ui_text(
                    "non_preferential_companion_note",
                    "This is a separate Art. 60 check and does not override the preferential-origin status above.",
                ),
                cls="small text-muted mb-3",
            ),
            warning_panel,
            certificate_panel,
            style="background:#FFFFFF; border:1px solid #E2E8F0; border-radius:8px; padding:1rem; margin-bottom:1rem;",
        )

    return Div(
        H6(
            _ui_text("non_preferential_companion", "Non-preferential companion check"),
            cls="font-semibold text-sm mb-2",
        ),
        P(
            _ui_text(
                "non_preferential_companion_note",
                "This is a separate Art. 60 check and does not override the preferential-origin status above.",
            ),
            cls="small text-muted mb-3",
        ),
        warning_panel,
        certificate_panel,
        Div(
            Div(
                Span(country_name, style="font-weight:600; color:#0F172A;"),
                Span(f" ({country_code})" if country_code else "", cls="text-muted"),
                style="font-size:0.9375rem;",
            ),
            Span(_confidence_title(confidence), cls=f"vibe-reasoning-badge {conf_cls}"),
            style="display:flex; justify-content:space-between; align-items:center; gap:1rem;",
        ),
        P(rule, cls="small text-muted mb-2"),
        P(explanation, cls="text-slate-700 mb-2") if explanation else None,
        P(assessment, cls="small text-muted mb-0") if assessment else None,
        style="background:#FFFFFF; border:1px solid #E2E8F0; border-radius:8px; padding:1rem; margin-bottom:1rem;",
    )


def _origin_checklist_status(item):
    """Return UI status for an origin evidence checklist item."""
    item_data = _as_dict(item) or {}
    if _origin_checklist_user_declared(item_data):
        return "declared"
    explicit_status = _present_text(item_data.get("evidence_status"))
    if explicit_status:
        return explicit_status
    status = _present_text(item_data.get("status"))
    status_map = {
        "satisfied": "present",
        "missing": "missing",
        "review_required": "needs_review",
        "failed": "needs_review",
        "not_applicable": "not_applicable",
    }
    return status_map.get(status, "needs_review")


def _origin_checklist_user_declared(item: dict) -> bool:
    """Return whether a checklist row is satisfied by user-supplied evidence."""

    values = " ".join(
        _present_text(item.get(field))
        for field in ("evidence_summary", "supplied_value", "prompt", "label")
        if _present_text(item.get(field))
    ).casefold()
    if not values:
        return False
    negative_markers = (
        "not supplied",
        "no ",
        "missing",
        "needs ",
        "липс",
        "няма",
        "не са предоставени",
    )
    if any(marker in values for marker in negative_markers):
        return False
    positive_markers = (
        "accepted",
        "confirmed",
        "declared",
        "origin declaration",
        "proof of origin supplied",
        "rex",
        "statement on invoice",
        "statement on origin",
        "supplied",
        "деклар",
        "изявление",
        "потвърден",
        "предостав",
    )
    return any(marker in values for marker in positive_markers)


def _origin_evidence_value_present(value: object) -> bool:
    """Return whether an origin evidence value is explicitly satisfied."""

    if value is True:
        return True
    data = _as_dict(value)
    if data:
        for key in ("status", "value", "evidence_status"):
            raw = data.get(key)
            if raw is True:
                return True
            normalized = _present_text(raw).strip().casefold()
            if normalized in {"present", "confirmed", "accepted", "declared", "yes", "true", "satisfied"}:
                return True
    normalized = _present_text(value).strip().casefold()
    return normalized in {"present", "confirmed", "accepted", "declared", "yes", "true", "satisfied"}


def _origin_has_declared_proof(data: object, origin: object) -> bool:
    """Return whether the origin result has a user-declared proof of origin."""

    page_data = _as_dict(data) or {}
    origin_data = _as_dict(origin) or {}
    proof = _origin_get(page_data, origin_data, "proof_of_origin")
    proof_data = _as_dict(proof)
    if proof_data and (
        proof_data.get("accepted_proofs")
        or proof_data.get("recommended_proof")
        or _origin_evidence_value_present(proof_data.get("status"))
    ):
        return True
    if _as_list(_origin_get(page_data, origin_data, "accepted_proofs")):
        return True
    evidence = _as_dict(origin_data.get("evidence")) or {}
    return _origin_evidence_value_present(evidence.get("proof_of_origin"))


def _localized_origin_checklist_label(value: object) -> str:
    """Return localized labels for common origin checklist rows."""

    text = _present_text(value)
    if not text or not _is_bg():
        return text
    lowered = text.casefold()
    mappings = (
        ("wholly obtained", "Критерий за изцяло получени стоки"),
        ("insufficient operations", "Проверка за недостатъчни операции"),
        ("supplier declarations", "Декларации от доставчици за материали с произход"),
        ("proof of origin", "Доказателство за произход"),
        ("direct transport", "Директен транспорт / неманипулация"),
    )
    for token, label in mappings:
        if token in lowered:
            return label
    return text


def _localized_origin_checklist_summary(value: object) -> str:
    """Return localized checklist subtext without backend status phrasing."""

    text = _present_text(value)
    if not text or not _is_bg():
        return text
    lowered = text.casefold().strip()
    mappings = (
        ("wholly obtained status: true", "Изцяло получени: Да."),
        ("wholly obtained status: false", "Изцяло получени: Не."),
        ("no manufacturing notes supplied", "Не са предоставени бележки за производство."),
        (
            "no originating or cumulated input materials supplied",
            "Не са предоставени материали с произход или кумулирани материали.",
        ),
        (
            "proof of origin supplied: origin_declaration",
            "Доказателство за произход е декларирано: декларация за произход.",
        ),
        (
            "proof of origin supplied: statement_on_origin",
            "Доказателство за произход е декларирано: изявление за произход.",
        ),
        (
            "direct transport/non-alteration confirmed",
            "Директният транспорт/неманипулацията са потвърдени.",
        ),
    )
    for token, label in mappings:
        if token in lowered:
            return label
    if "proof of origin supplied" in lowered:
        return "Доказателство за произход е декларирано."
    if "direct transport" in lowered and "confirmed" in lowered:
        return "Директният транспорт/неманипулацията са потвърдени."
    return _localized_origin_panel_text(text)


def _render_origin_evidence_checklist(checklist, *, origin: object | None = None, data: object | None = None):
    """Render origin checklist item statuses."""
    checklist_data = _as_dict(checklist) or {}
    raw_items = checklist_data.get("checklist_items") if checklist_data else checklist
    page_data = _as_dict(data) or {}
    origin_data = _as_dict(origin) or {}
    proof_declared = _origin_has_declared_proof(page_data, origin_data)
    direct_transport_declared = _origin_evidence_value_present(
        _origin_get(page_data, origin_data, "direct_transport")
    )
    rows = []
    for raw_item in _as_list(raw_items):
        item = _as_dict(raw_item) or {}
        if not item:
            continue
        status = _origin_checklist_status(item)
        label = _localized_origin_checklist_label(
            _present_text(item.get("label")) or _present_text(item.get("requirement_id"))
        )
        summary = _localized_origin_checklist_summary(
            _present_text(item.get("evidence_summary")) or _present_text(item.get("prompt"))
        )
        row_text = f"{label} {summary}".casefold()
        if "proof of origin" in row_text or "доказателство за произход" in row_text:
            if proof_declared or _origin_checklist_user_declared(item):
                status = "declared"
        elif "direct transport" in row_text or "директен транспорт" in row_text or "неманипулация" in row_text:
            if direct_transport_declared or _origin_checklist_user_declared(item):
                status = "declared"
        elif "wholly obtained" in row_text or "изцяло получени" in row_text:
            if "true" in row_text or "да" in row_text or status in {"present", "satisfied"}:
                status = "declared"
        if status in {"not_applicable", "skipped"}:
            continue
        rows.append(
            Div(
                Div(
                    Span(label, style="font-size:13px; font-weight:600; color:#0F172A;"),
                    _review_status_badge(status),
                    style="display:flex; justify-content:space-between; align-items:center; gap:8px;",
                ),
                P(summary, style="font-size:12px; color:#64748B; margin:4px 0 0;")
                if summary
                else None,
                style="padding:8px 0; border-bottom:1px solid #F1F5F9;",
            )
        )

    if not rows:
        return None

    return Div(
        H6(_ui_text("origin_evidence_checklist", "Origin evidence checklist"), cls="font-semibold text-sm mb-2"),
        Div(*rows, style="padding:0 16px 8px;"),
        style="background:#FFFFFF; border:1px solid #E2E8F0; border-radius:8px; padding:16px; margin-bottom:16px;",
    )


def FeedbackWidget(decision_id: str, decision_type: str):
    """Render a thumbs-up/down feedback widget with optional comment field.

    Args:
        decision_id: Stable decision identifier produced by the decision lineage layer.
        decision_type: One of 'classification', 'origin', 'valuation'.
    """
    if not decision_id:
        return None

    widget_id = f"fb-{decision_id.replace('.', '-')}-{decision_type}"
    return Div(
        Div(
            Span(t("feedback.was_useful"), style="font-size:0.8125rem; font-weight:600; color:#334155; margin-right:0.5rem;"),
            Button(
                I(cls="bi bi-hand-thumbs-up-fill"),
                type="button",
                cls="vibe-feedback-btn vibe-feedback-up",
                style="background:none; border:1px solid #E2E8F0; border-radius:6px; padding:4px 10px; cursor:pointer; color:#64748B; margin-right:4px; transition:all 0.15s;",
                onclick=(f"vibeFeedback('{decision_id}','{decision_type}','up','{widget_id}')"),
                title=t("feedback.up_title"),
            ),
            Button(
                I(cls="bi bi-hand-thumbs-down-fill"),
                type="button",
                cls="vibe-feedback-btn vibe-feedback-down",
                style="background:none; border:1px solid #E2E8F0; border-radius:6px; padding:4px 10px; cursor:pointer; color:#64748B; margin-right:8px; transition:all 0.15s;",
                onclick=(f"vibeFeedback('{decision_id}','{decision_type}','down','{widget_id}')"),
                title=t("feedback.down_title"),
            ),
            id=f"{widget_id}-buttons",
            style="display:flex; align-items:center;",
        ),
        Div(
            Input(
                type="text",
                name="comment",
                placeholder=t("feedback.optional_comment"),
                id=f"{widget_id}-comment",
                style="flex:1; min-width:0; border:1px solid #E2E8F0; border-radius:6px; padding:6px 10px; font-size:0.8125rem; color:#334155;",
            ),
            Button(
                t("feedback.submit"),
                type="button",
                cls="btn btn-sm btn-outline-secondary",
                style="margin-left:8px; font-size:0.75rem;",
                onclick=(
                    f"vibeFeedback('{decision_id}','{decision_type}',"
                    f"document.getElementById('{widget_id}-sentiment').value,"
                    f"'{widget_id}')"
                ),
            ),
            id=f"{widget_id}-comment-area",
            style="display:none; margin-top:8px;",
        ),
        Input(type="hidden", id=f"{widget_id}-sentiment", value=""),
        Div(
            id=f"{widget_id}-thanks",
            style="display:none; font-size:0.8125rem; color:#166534; font-weight:500;",
        ),
        id=widget_id,
        style="border-top:1px solid #E2E8F0; padding:12px 0 0 0; margin-top:12px;",
    )


def ClassificationState(data, include_header: bool = True):
    c = data.get("classification", {})
    ecj_rulings = _displayable_ecj_rulings(data.get("ecj_rulings", []))

    raw_taric = c.get("taric_code_formatted") or c.get("taric_code", "N/A")
    bti_refs = _active_bti_references(c.get("bti_references", []), raw_taric)
    taric = format_taric_code(raw_taric) or "N/A"
    desc = _display_description_for_code(raw_taric, c.get("description")) or "N/A"
    reasoning = c.get("reasoning", "")
    confidence = c.get("confidence", "low")

    model_id = c.get("model_id", "") or ""
    taric_version = c.get("taric_version", "") or ""
    decision_id = c.get("decision_id", "")
    decided_at_raw = c.get("decided_at", "") or ""
    decided_at = str(decided_at_raw)[:19] if decided_at_raw else ""

    # Standardize confidence label (handle Enum or string)
    conf_val = getattr(confidence, "value", str(confidence)).lower()
    confidence_label = conf_val.upper()
    conf_cls = "vibe-conf-high"
    conf_icon = "bi-check-circle-fill"
    if confidence_label == "MEDIUM":
        conf_cls = "vibe-conf-medium"
        conf_icon = "bi-exclamation-circle-fill"
    elif confidence_label == "LOW":
        conf_cls = "vibe-conf-low"
        conf_icon = "bi-x-circle-fill"

    alternatives = c.get("alternatives", [])

    # Build hierarchy with descriptions from JSON
    clean_taric = "".join(filter(str.isdigit, str(raw_taric)))
    if len(clean_taric) >= 8:
        hier_descs = _get_hierarchy_descriptions(clean_taric)
        cn_desc = _display_description_for_code(
            clean_taric[:8],
            _taric_leaf_description(clean_taric[:8]),
        )
        hierarchy_items = [
            HierarchyItem(
                f"{_ui_text('chapter', 'Chapter')} {clean_taric[:2]}",
                description=hier_descs.get("chapter"),
                is_last=False,
            ),
            HierarchyItem(
                f"{_ui_text('heading', 'Heading')} {clean_taric[:2]}.{clean_taric[2:4]}",
                description=hier_descs.get("heading"),
                is_last=False,
            ),
            HierarchyItem(
                f"{_ui_text('subheading', 'Subheading')} {clean_taric[:4]}.{clean_taric[4:6]}",
                description=hier_descs.get("subheading"),
                is_last=False,
            ),
            HierarchyItem(
                f"{_ui_text('cn_code', 'CN Code')} {clean_taric[:4]}.{clean_taric[4:6]}.{clean_taric[6:8]}",
                description=cn_desc,
                is_last=len(clean_taric) < 10,
            ),
        ]
        if len(clean_taric) >= 10:
            hierarchy_items.append(HierarchyItem(f"TARIC {taric}", description=desc, is_last=True))
    else:
        hierarchy_items = [HierarchyItem(_ui_text("awaiting_full_code", "Awaiting full code..."), is_last=True)]

    taric_url = get_taric_url(taric)
    regulatory_summary, regulatory_section = _render_regulatory_warnings_surface(
        data,
        c,
        "sec-classification-regulatory",
        section_title="Regulatory exposure details",
    )
    confidence_alert = _render_confidence_alert(c, confidence_label)
    classification_warning_panel = (
        None
        if confidence_label in {"MEDIUM", "LOW"}
        else _render_classification_warning_panel(c)
    )
    # Accordions (BTI + ECJ)
    bti_accordions = []
    ecj_accordions = []
    if ecj_rulings:
        ecj_content = Div(
            *[
                Div(
                    A(
                        f"{r.get('case_number')} — {r.get('title')}",
                        href=r.get("url", "#"),
                        target="_blank",
                        rel="noopener",
                        cls="vibe-legal-link",
                    ),
                    Div(
                        Span(_ui_text("relevance", "Relevance"), cls="vibe-evidence-meta-label"),
                        Span(
                            _localized_relevance_text(
                                r.get("relevance_reason") or r.get("relevance")
                            ),
                            cls="vibe-evidence-meta-value",
                        ),
                        cls="vibe-evidence-meta-row",
                    ),
                    Div(
                        Span(_ui_text("heading_match", "Heading match"), cls="vibe-evidence-meta-label"),
                        Span(
                            ", ".join(
                                _present_text(value) or ""
                                for value in _as_list(
                                    r.get("taric_codes_discussed") or r.get("detected_headings")
                                )
                            ),
                            cls="vibe-evidence-meta-value",
                        ),
                        cls="vibe-evidence-meta-row",
                    ),
                    P(_localized_source_excerpt(r.get("summary")), cls="vibe-evidence-body"),
                    cls="vibe-evidence-card-lite vibe-precedent-card",
                )
                for r in ecj_rulings[:5]
            ],
            cls="vibe-evidence-list",
        )
        ecj_accordions.append(
            Accordion(
                f"{_ui_text('ecj_classification_precedents', 'ECJ classification precedent(s)')} — {len(ecj_rulings)}",
                ecj_content,
                "acc-ecj",
                icon=NotStr(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#64748B" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0;"><path d="m16 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z"/><path d="m2 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z"/><path d="M7 21H17"/><path d="M12 3v18"/><path d="M3 7h2c2 0 4-1 4-1s2 1 4 1h2"/></svg>'
                ),
            )
        )

    if bti_refs:
        bti_content = Div(
            *[
                Div(
                    A(
                        r.get("bti_reference"),
                        href=get_bti_url(r.get("bti_reference")) or "#",
                        target="_blank",
                        rel="noopener",
                        cls="vibe-bti-link",
                    ),
                    Div(
                        Div(
                            Span(_ui_text("country", "Country"), cls="vibe-evidence-meta-label"),
                            Span(
                                f"{r.get('issuing_country', 'N/A')}",
                                cls="vibe-evidence-meta-value",
                            ),
                            cls="vibe-evidence-meta-row",
                        )
                        if r.get("issuing_country")
                        else None,
                        Div(
                            Span(_ui_text("code", "Code"), cls="vibe-evidence-meta-label"),
                            Span(
                                format_taric_code(r.get("nomenclature_code", "")),
                                cls="vibe-evidence-meta-value vibe-taric-inline-code",
                            ),
                            cls="vibe-evidence-meta-row",
                        ),
                        cls="vibe-evidence-meta-strip",
                    ),
                    Span(
                        _bti_legal_status_label(r.get("binding_status")),
                        style=(
                            f"{_bti_status_style(r.get('binding_status'))}"
                        ),
                        cls="vibe-bti-status-badge",
                    ),
                    P(
                        _localized_source_excerpt(r.get("description_of_goods", "")[:200]),
                        cls="vibe-evidence-body",
                    ),
                    P(
                        _bti_legal_disclaimer(r),
                        cls="vibe-bti-disclaimer",
                    ),
                    P(
                        Strong(_ui_text("justification", "Justification: ")),
                        _localized_source_excerpt(r.get("classification_justification", "N/A")[:300]),
                        cls="vibe-bti-justification",
                    )
                    if r.get("classification_justification")
                    else None,
                    cls="vibe-evidence-card-lite vibe-bti-card",
                )
                for r in bti_refs
            ],
            cls="vibe-evidence-list",
        )
        bti_accordions.append(
            Accordion(
                f"{t('results.bti_decisions')} — {len(bti_refs)}",
                bti_content,
                "acc-bti",
                icon=NotStr(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#64748B" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0;"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/><line x1="10" y1="9" x2="8" y2="9"/></svg>'
                ),
            )
        )

    # Reasoning body — uses structured parser for JSON, styled body text otherwise
    # Pass full classification dict so parser can extract confidence_reasoning (Ticket 3)
    parsed_reasoning = _parse_reasoning(c)
    reasoning_body = Div(parsed_reasoning, cls="vibe-accordion-body") if parsed_reasoning else None

    # Hierarchy body
    hierarchy_body = Div(
        *hierarchy_items,
        style="padding: 16px; border-left: 2px solid #E2E8F0; margin-left: 16px; display: flex; flex-direction: column; gap: 16px;",
    )

    # Alternatives body
    def _alt_description_block(description: str):
        if not description:
            return None
        preview_limit = 160
        needs_details = len(description) > preview_limit
        if not needs_details:
            return P(
                description,
                cls="vibe-alt-description-text",
            )
        return Div(
            P(description, cls="vibe-alt-description-text vibe-read-more-text is-clamped"),
            Button(
                Span(_ui_text("view_more", "View more"), cls="vibe-read-more-label"),
                I(cls="bi bi-chevron-down vibe-read-more-chevron"),
                type="button",
                cls="vibe-read-more-toggle",
                onclick="vibeToggleReadMore(this)",
                aria_expanded="false",
                data_more=_ui_text("view_more", "View more"),
                data_less=_ui_text("view_less", "View less"),
            ),
            cls="vibe-read-more",
        )

    def _alt_item(alt, is_last):
        border = "" if is_last else "border-bottom:1px solid #E2E8F0;"
        reason_rejected = _humanized_alternative_rejection(alt.get("reason_rejected"))
        alt_description = _display_description_for_code(alt.get("code"), alt.get("description"))
        return Div(
            Span(
                format_taric_code(alt.get("code")),
                cls="vibe-taric-inline-code",
                style="font-weight:700; display:block; margin-bottom:8px; color:#0F172A;",
            ),
            _alt_description_block(alt_description),
            Div(
                I(cls="bi bi-x-circle-fill"),
                Span(reason_rejected),
                cls="vibe-alt-rejection",
            )
            if reason_rejected
            else None,
            style=f"padding:16px; {border}",
        )

    alternatives_body = Div(
        *[_alt_item(alt, i == len(alternatives) - 1) for i, alt in enumerate(alternatives)]
        if alternatives
        else [
            P(
                _ui_text("no_alternatives_recorded", "No alternatives recorded."),
                style="padding:16px; font-size:14px; color:#64748B; font-style:italic;",
            )
        ]
    )

    confidence_pill = None
    if confidence_label == "HIGH":
        confidence_pill = Div(
            I(cls=f"bi {conf_icon}"),
            _confidence_title(confidence_label),
            cls=f"vibe-conf-pill {conf_cls}",
        )

    return Div(
        PanelHeader("classification") if include_header else None,
        Div(
            FinalityCueRow(),
            # TARIC code card
            Div(
                Div(
                    Span(taric, cls="vibe-taric-code-text"),
                    Div(
                        A(
                            I(cls="bi bi-box-arrow-up-right vibe-taric-action-icon"),
                            href=taric_url,
                            target="_blank",
                            cls="vibe-taric-ext-link",
                            title=_ui_text("view_taric_database", "View on EU TARIC database"),
                        ),
                        Button(
                            I(cls="bi bi-clipboard vibe-taric-action-icon"),
                            type="button",
                            cls="vibe-taric-copy-btn",
                            title=_ui_text("copy_taric_code", "Copy TARIC code"),
                            onclick=f"vibeCopyTaric(this, '{taric}')",
                        ),
                        cls="vibe-taric-actions",
                    ),
                    cls="vibe-taric-code-header",
                ),
                cls="vibe-taric-card",
            ),
            confidence_alert,
            regulatory_summary,
            # Confidence badge — placed before the description so the result status is visible immediately.
            confidence_pill,
            # Description text — Ticket 9: own block, aligns to container left edge
            P(desc, cls="vibe-taric-description"),
            classification_warning_panel,
            # Collapsible: Classification Reasoning
            CollapsibleSection(t("results.classification_reasoning"), "sec-reasoning", reasoning_body)
            if reasoning_body
            else None,
            # Collapsible: Classification Hierarchy
            CollapsibleSection(t("panel.classification_hierarchy"), "sec-hierarchy", hierarchy_body),
            # Collapsible: Alternatives Considered
            CollapsibleSection(t("results.alternatives"), "sec-alternatives", alternatives_body)
            if alternatives
            else None,
            # ECJ / BTI accordions
            Div(
                *(bti_accordions + ecj_accordions),
                cls="vibe-accordion",
            )
            if bti_accordions or ecj_accordions
            else None,
            regulatory_section,
            FeedbackWidget(decision_id=decision_id, decision_type="classification"),
            LineageDetails(c, "Developer Logs", "sec-classification-lineage")
            if _can_view_developer_logs(data, c)
            else None,
            MetadataFooter(model_id, taric_version, decided_at),
            cls="vibe-result-inner animate-in",
        ),
        cls="vibe-panel-content",
        id="result-content",
        data_taric_code=taric,
        data_taric_desc=desc,
    )


def _PendingOriginState(data, include_header: bool = True):
    """Render an in-progress Origin panel from pending prompts or evidence drafts."""

    draft = _as_dict(data.get("origin_evidence_draft"))
    assumptions = [
        str(item).strip()
        for item in _as_list(data.get("origin_assumptions"))
        if str(item).strip()
    ]
    prompt = str(data.get("input_prompt") or "").strip()
    pending_summary = _localized_origin_panel_text(
        str(data.get("pending_question_summary") or prompt).strip()
    )
    summary_lines = [
        _localized_origin_panel_text(item)
        for item in _as_list((draft or {}).get("summary_lines"))
        if str(item).strip()
    ]
    warnings = [
        _localized_origin_panel_text(item)
        for item in _as_list((draft or {}).get("warnings"))
        if str(item).strip()
    ]
    filenames = [
        str(item).strip()
        for item in _as_list((draft or {}).get("filenames"))
        if str(item).strip()
    ]

    if not (draft or assumptions or pending_summary):
        return EmptyPanelContent("origin", include_header=include_header)

    return Div(
        PanelHeader("origin") if include_header else None,
        Div(
            Div(
                Div(
                    t("panel.origin_in_progress"),
                    cls="vibe-origin-badge vibe-origin-progress-badge",
                ),
                cls="mb-4",
            ),
            Div(
                H6(t("panel.current_assumptions"), cls="font-semibold text-sm mb-2"),
                Ul(
                    *[Li(NotStr(_render_inline_markdown(line))) for line in assumptions],
                    cls="vibe-origin-pending-list",
                )
                if assumptions
                else P(t("panel.no_origin_assumptions"), cls="small text-muted mb-0"),
                cls="vibe-origin-pending-card",
            ),
            Div(
                H6(t("panel.pending_question"), cls="font-semibold text-sm mb-2"),
                Div(
                    NotStr(
                        _render_markdown(
                            pending_summary or t("panel.origin_continue_chat")
                        )
                    ),
                    cls="small text-slate-700 mb-0 vibe-origin-pending-markdown",
                ),
                cls="vibe-origin-pending-card",
            )
            if pending_summary
            else None,
            Div(
                H6(t("panel.uploaded_evidence_draft"), cls="font-semibold text-sm mb-2"),
                P(", ".join(filenames), cls="small text-muted mb-2") if filenames else None,
                Ul(
                    *[Li(NotStr(_render_inline_markdown(line))) for line in summary_lines],
                    cls="vibe-origin-pending-list",
                )
                if summary_lines
                else P(t("panel.no_origin_facts_extracted"), cls="small text-muted mb-0"),
                Div(
                    H6(t("panel.review_notes"), cls="font-semibold text-sm mt-3 mb-2"),
                    Ul(
                        *[Li(NotStr(_render_inline_markdown(warning))) for warning in warnings],
                        cls="vibe-origin-pending-list",
                    ),
                )
                if warnings
                else None,
                cls="vibe-origin-pending-card",
            )
            if draft
            else None,
            cls="vibe-result-inner animate-in",
        ),
        id="result-content",
        cls="vibe-panel-content",
    )


def _origin_missing_summary(o: dict) -> str:
    """Return concise missing-evidence text for Origin panel summaries."""

    missing = [
        _localized_origin_panel_text(item).strip()
        for item in _as_list(o.get("missing_information") or o.get("required_evidence"))
        if _localized_origin_panel_text(item).strip()
    ]
    if not missing:
        evidence = _as_dict(o.get("evidence")) or {}
        missing = [
            _localized_origin_panel_text(item).strip()
            for item in _as_list(evidence.get("missing_evidence"))
            if _localized_origin_panel_text(item).strip()
        ]
    return "; ".join(missing) if missing else _ui_text(
        "additional_origin_evidence",
        "Additional origin evidence",
    )


def _OriginPanelSummary(o: dict, status: str | None, qual_text: str):
    """Render concise right-panel Origin summary without conversational filler."""

    if status == "requires_more_info":
        return Div(
            P(f"{_ui_text('status', 'Status')}: {qual_text}", cls="text-slate-700 mb-2"),
            P(
                f"{_ui_text('missing', 'Missing')}: {_origin_missing_summary(o)}",
                cls="text-slate-700 mb-0",
            ),
            cls="vibe-origin-panel-summary mb-4",
        )

    return P(
        _localized_origin_panel_text(
            o.get("explanation", _ui_text("no_explanation", "No explanation provided."))
        ),
        cls="text-slate-700 mb-4",
    )


def OriginState(data, include_header: bool = True):
    o = data.get("origin")
    if not o:
        return _PendingOriginState(data, include_header=include_header)

    model_id = o.get("model_id", "") or ""
    taric_version = o.get("taric_version", "") or ""
    decision_id = o.get("decision_id", "")
    decided_at_raw = o.get("decided_at", "") or ""
    decided_at = str(decided_at_raw)[:19] if decided_at_raw else ""
    banners = _render_origin_banners(data, o)
    citations = _render_origin_citations(data, o)
    non_preferential_result = _origin_get(data, o, "non_preferential_result") or _origin_get(
        data, o, "non_preferential"
    )
    non_pref_panel = _render_non_preferential_result(non_preferential_result)
    evidence_checklist = _render_origin_evidence_checklist(
        _origin_get(data, o, "evidence_checklist"),
        origin=o,
        data=data,
    )
    applicable_rules = [
        rule for rule in (_as_dict(raw_rule) for raw_rule in _as_list(o.get("applicable_rules"))) if rule
    ]

    # ORIG-002: Render tri-state status badge.
    # "status" is the canonical field; fall back to legacy qualifies_preferential for
    # any serialized results that predate the schema change.
    status = o.get("status")
    if status == "likely_qualifies":
        qual_text, qual_cls = t("status.likely_qualifies"), "vibe-origin-qualifies"
    elif status == "likely_does_not_qualify":
        qual_text, qual_cls = t("status.likely_not_qualifies"), "vibe-origin-not-qualifies"
    elif status == "requires_more_info":
        qual_text, qual_cls = t("status.requires_info"), "vibe-origin-unknown"
    else:
        # Legacy fallback for pre-ORIG-002 serialised results
        qual = o.get("qualifies_preferential")
        if qual is True:
            qual_text, qual_cls = t("status.qualifies_preference"), "vibe-origin-qualifies"
        elif qual is False:
            qual_text, qual_cls = t("status.does_not_qualify"), "vibe-origin-not-qualifies"
        else:
            qual_text, qual_cls = t("status.unknown_insufficient"), "vibe-origin-unknown"

    return Div(
        PanelHeader("origin") if include_header else None,
        Div(
            FinalityCueRow(),
            Div(Div(qual_text, cls=f"vibe-origin-badge {qual_cls}"), cls="mb-4"),
            _OriginPanelSummary(o, status, qual_text),
            *banners,
            Div(
                H6(t("results.applicable_rules"), cls="font-semibold text-sm mb-2"),
                *[
                    Div(
                        P(
                            f"{_ui_text('agreement', 'Agreement')}: {r.get('agreement')}",
                            cls="small fw-bold mb-1",
                        ),
                        P(r.get("rule_text"), cls="small text-muted"),
                        cls="vibe-origin-agreement-card",
                    )
                    for r in applicable_rules
                ],
                cls="mb-4",
            )
            if applicable_rules
            else None,
            non_pref_panel,
            evidence_checklist,
            citations,
            FeedbackWidget(
                decision_id=decision_id,
                decision_type="origin",
            ),
            LineageDetails(o, "Developer Logs", "sec-origin-lineage")
            if _can_view_developer_logs(data, o)
            else None,
            MetadataFooter(model_id, taric_version, decided_at),
            cls="vibe-result-inner animate-in",
        ),
        id="result-content",
        cls="vibe-panel-content",
    )


def ValuationState(data, include_header: bool = True):
    page_data = _as_dict(data) or {}
    v = _as_dict(page_data.get("valuation")) or {}
    evidence_card = _render_session_evidence_card(page_data)
    draft_card = _render_draft_valuation_card(page_data, v)
    if not v:
        if not evidence_card and not draft_card:
            return EmptyPanelContent("valuation", include_header=include_header)
        return Div(
            PanelHeader("valuation") if include_header else None,
            Div(
                evidence_card,
                draft_card,
                EmptyState("valuation") if not draft_card else None,
                cls="vibe-result-inner animate-in",
            ),
            id="result-content",
            cls="vibe-panel-content",
        )

    model_id = v.get("model_id", "") or ""
    taric_version = v.get("taric_version", "") or ""
    decision_id = v.get("decision_id", "")
    decided_at_raw = v.get("decided_at", "") or ""
    decided_at = str(decided_at_raw)[:19] if decided_at_raw else ""

    valuation_method = _localized_valuation_text(v.get("valuation_method")) or "N/A"
    finality = _present_text(v.get("finality")).lower()
    requires_input = finality in {"requires_input", "blocked"} or valuation_method.casefold() == "requires more information"
    customs_value_is_pending = requires_input and _valuation_has_zero_value(v.get("customs_value"))
    customs_value_label = (
        ("Изчислена митническа стойност (EUR)" if get_lang() == "bg" else "Calculated Customs Value (EUR)")
        if requires_input and not customs_value_is_pending
        else t("panel.final_customs_value")
    )
    customs_value_text = (
        _ui_text("pending", "Pending")
        if customs_value_is_pending
        else _format_valuation_amount(v.get("customs_value"), fallback="N/A")
    )
    customs_value_cls = (
        "vibe-valuation-value text-amber-700"
        if requires_input
        else "vibe-valuation-value text-slate-900"
    )
    breakdown = _as_dict(v.get("breakdown")) or {}
    steps = [_as_dict(step) or {} for step in _as_list(breakdown.get("steps")) if _as_dict(step)]
    pending_panel = _valuation_pending_panel(v) if requires_input else None
    regulatory_summary, regulatory_section = _render_valuation_regulatory_warnings(page_data, v)
    source_panel = _render_valuation_sources(page_data, v)
    cascade_review = _render_valuation_cascade_review(v)
    duty_rate = _format_valuation_rate(v.get("duty_rate"))
    duty_amount = _format_valuation_amount(v.get("duty_amount"), fallback="")
    show_method_card = valuation_method.casefold() not in {
        "n/a",
        "requires more information",
        "нужна е още информация",
    }
    valuation_cards = []
    if show_method_card:
        valuation_cards.append(
            Div(
                Div(t("panel.valuation_method_label"), cls="vibe-valuation-label"),
                Div(valuation_method, cls="vibe-valuation-value"),
                cls="vibe-valuation-card",
            )
        )
    valuation_cards.append(
        Div(
            Div(customs_value_label, cls="vibe-valuation-label"),
            Div(
                customs_value_text,
                cls=customs_value_cls,
            ),
            cls="vibe-valuation-card",
        )
    )
    show_audit_trail = (
        bool(steps)
        and not requires_input
        and not _valuation_has_zero_value(v.get("customs_value"))
    )
    audit_trail = (
        Div(
            H6(
                t("panel.audit_trail"),
                cls="font-semibold text-slate-800 mb-3",
            ),
            Div(
                Table(
                    Thead(
                        Tr(
                            Th(t("lbl.description")),
                            Th(t("table.status")),
                            Th(_ui_text("amount_eur", "Amount (EUR)"), cls="text-end"),
                            cls="text-slate-500 small uppercase",
                        )
                    ),
                    Tbody(
                        *[
                            Tr(
                                Td(_localized_valuation_text(s.get("label")), cls="small"),
                                Td(
                                    Span(
                                        _localized_valuation_text(s.get("category")),
                                        cls=f"badge bg-{'blue-100 text-blue-700' if s.get('category') == 'addition' else 'slate-100 text-slate-700'}",
                                    )
                                ),
                                Td(
                                    _valuation_step_amount_text(s),
                                    cls="text-end font-monospace",
                                ),
                            )
                            for s in steps
                        ]
                    ),
                    cls="table table-sm vibe-valuation-table",
                ),
                cls="vibe-audit-trail-table-wrap",
            ),
        )
        if show_audit_trail
        else None
    )
    duty_summary = (
        Div(
            Div(
                Div(_ui_text("duty_rate", "Duty Rate"), cls="vibe-duty-summary-label"),
                Div(duty_rate, cls="vibe-duty-summary-value"),
                cls="vibe-duty-summary-metric",
            ),
            Div(
                Div(_ui_text("estimated_duty", "Estimated Duty"), cls="vibe-duty-summary-label"),
                Div(
                    duty_amount
                    if duty_amount
                    else _ui_text("duty_amount_pending", "Duty Amount: Pending - Duty Rate Unavailable"),
                    cls="vibe-duty-summary-value" if duty_amount else "vibe-duty-summary-value-muted",
                ),
                cls="vibe-duty-summary-metric vibe-duty-summary-metric-right",
            ),
            cls="vibe-duty-summary-box",
        )
        if duty_rate
        else Div(
            _ui_text(
                "duty_rate_pending",
                "Duty Rate: Awaiting data",
            ),
            cls="vibe-duty-summary-muted",
        )
    )

    return Div(
        PanelHeader("valuation") if include_header else None,
        Div(
            FinalityCueRow(),
            evidence_card,
            draft_card,
            Div(*valuation_cards, cls="vibe-valuation-grid"),
            pending_panel,
            Hr(),
            cascade_review,
            audit_trail,
            source_panel,
            regulatory_summary,
            duty_summary,
            regulatory_section,
            FeedbackWidget(
                decision_id=decision_id,
                decision_type="valuation",
            ),
            LineageDetails(v, "Developer Logs", "sec-valuation-lineage")
            if _can_view_developer_logs(data, v)
            else None,
            MetadataFooter(model_id, taric_version, decided_at),
            cls="vibe-result-inner animate-in",
        ),
        id="result-content",
        cls="vibe-panel-content",
    )


def ClassificationContent(include_header: bool = True):
    """Default content for Classification tab."""
    return EmptyPanelContent("classification", include_header=include_header)


def render_chat_page(session_id: str = ""):
    """Complete Chat View Layout using Vibe UI."""
    if session_id:
        history = list(get_session_module_messages(session_id, "classification"))
    else:
        history = [
            m
            for m in messages()
            if (m.get("module") or "classification") == "classification" and m.get("content") != "welcome"
        ]
    history = [m for m in history if m.get("content") != "welcome"]
    has_user_turn = any(m.get("role") == "user" for m in history)

    return Div(
        # Split View
        Div(
            # Left: Chat Panel
            Div(
                # Chat Header
                Div(
                    Div(
                        H3(t("landing.investigate"), cls="vibe-panel-title"),
                        Div(
                            Span(cls="vibe-status-dot"),
                            t("status.session_active"),
                            cls="vibe-session-status",
                        ),
                        cls="vibe-panel-title-row",
                    ),
                    cls="vibe-panel-header",
                ),
                # Messages Area
                Div(
                    WelcomeCard("classification", compact=has_user_turn),
                    *ChatMessages(history),
                    id="chat-area",
                    cls="vibe-chat-area",
                ),
                # Input Area
                Div(
                    SuggestedActionDock(None),
                    # Attachment preview bar (hidden when empty)
                    Div(
                        id="attachment-preview",
                        cls="vibe-attachment-preview",
                        style="display:none;",
                    ),
                    # Max-attachment error toast (hidden by default)
                    Div(
                        id="attachment-error",
                        cls="vibe-attachment-error",
                        style="display:none;",
                    ),
                    Div(
                        # Hidden File Input
                        Input(
                            type="file",
                            id="chat-file-input",
                            name="files",
                            accept="image/*,.pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            multiple=True,
                            style="display: none;",
                            onchange="vibeAddFiles(this.files)",
                        ),
                        Button(
                            I(cls="bi bi-paperclip"),
                            cls="vibe-input-action",
                            onclick="document.getElementById('chat-file-input').click()",
                            type="button",
                            title=t("chat.attach_evidence"),
                        ),
                        # Active tab tracker (hidden — submitted with each message)
                        Input(
                            type="hidden",
                            id="active-tab",
                            name="active_tab",
                            value="classification",
                        ),
                        # Text Input
                        Textarea(
                            "",
                            id="user-input",
                            name="content",
                            placeholder=_tab_placeholder("classification"),
                            cls="vibe-input",
                            rows=1,
                            data_awaiting_msg=t("chat.awaiting_selection"),
                            hx_on_keydown="if(event.key=='Enter' && !event.shiftKey){ document.getElementById('send-trigger').click(); event.preventDefault(); }",
                        ),
                        # Send Button — JS handles multipart submission
                        Button(
                            I(cls="bi bi-send-fill"),
                            id="send-trigger",
                            cls="vibe-send-btn",
                            type="button",
                            onclick="vibeSendMessage()",
                        ),
                        cls="vibe-input-wrapper",
                        id="chat-input-wrapper",
                        # Drag & Drop Events — attach instead of auto-upload
                        hx_on_dragover="event.preventDefault(); this.classList.add('dragover')",
                        hx_on_dragleave="this.classList.remove('dragover')",
                        hx_on_drop="""
                            event.preventDefault();
                            this.classList.remove('dragover');
                            vibeAddFiles(event.dataTransfer.files);
                        """,
                    ),
                    cls="vibe-input-container",
                ),
                cls="vibe-panel vibe-chat-panel",
            ),
            # Right: Results Panel
            Div(
                ResultsPanelShell(ClassificationContent(include_header=False), "classification"),
                id="results-panel",
                cls="vibe-panel vibe-results-panel",
            ),
            cls="vibe-split-view",
        ),
        Button(
            I(cls="bi bi-file-earmark-text"),
            Span(t("chat.view_results")),
            id="mobile-results-trigger",
            cls="vibe-mobile-results-trigger",
            type="button",
            onclick="vibeOpenResultsSheet()",
            aria_label=t("chat.view_results"),
            hidden=True,
        ),
        Div(
            Button(
                I(cls="bi bi-x-lg"),
                cls="vibe-mobile-results-close",
                type="button",
                onclick="vibeCloseResultsSheet()",
                aria_label="Close results",
            ),
            cls="vibe-mobile-results-backdrop",
            id="mobile-results-backdrop",
            onclick="if(event.target === this) vibeCloseResultsSheet();",
        ),
        # Inject translated strings for JS components
        Script(
            NotStr(
                f"window._vibeTabPlaceholders = {{"
                f"classification: {_tab_placeholder('classification')!r},"
                f"origin: {_tab_placeholder('origin')!r},"
                f"valuation: {_tab_placeholder('valuation')!r}"
                f"}};"
                f"window._vibeTabLabels = {json.dumps({key: _tab_label(key) for key in ('classification', 'origin', 'valuation')}, ensure_ascii=False)};"
                f"window._vibeCarryoverMessages = {json.dumps(_carryover_submit_prefixes(), ensure_ascii=False)};"
            )
        ),
        # Auto-scroll + attachment management + inline prompt JS
        Script(
            NotStr("""
            // ---- Attachment State ----
            window._vibeAttachments = [];
            window._vibeMessageInFlight = false;

            function vibeSetMessageBusy(isBusy) {
                window._vibeMessageInFlight = !!isBusy;
                var input = document.getElementById('user-input');
                var sendBtn = document.getElementById('send-trigger');
                var fileBtn = document.querySelector('.vibe-input-action');
                var activeTab = document.getElementById('active-tab');
                var placeholders = window._vibeTabPlaceholders || {};
                if (input) {
                    input.disabled = !!isBusy;
                    if (isBusy) {
                        input.dataset.previousPlaceholder = input.placeholder || '';
                        input.placeholder = input.dataset.awaitingMsg || input.placeholder || '';
                    } else {
                        var tabKey = activeTab ? activeTab.value : 'classification';
                        input.placeholder = placeholders[tabKey] || placeholders.classification || input.dataset.previousPlaceholder || '';
                    }
                }
                if (sendBtn) sendBtn.disabled = !!isBusy;
                if (fileBtn) fileBtn.disabled = !!isBusy;
                Array.prototype.forEach.call(
                    document.querySelectorAll('.vibe-example-btn, .vibe-suggested-action'),
                    function(btn) { btn.disabled = !!isBusy; }
                );
            }

            function vibeClearInlineSuggestedActions() {
                Array.prototype.forEach.call(
                    document.querySelectorAll('#chat-area .vibe-msg-actions'),
                    function(row) { row.remove(); }
                );
            }

            function vibeRequestPath(evt) {
                var detail = evt.detail || {};
                if (detail.pathInfo && detail.pathInfo.requestPath) return detail.pathInfo.requestPath;
                if (detail.xhr && detail.xhr.responseURL) return detail.xhr.responseURL;
                return '';
            }

            function vibeAddFiles(fileList) {
                var maxCount = 5;
                var errEl = document.getElementById('attachment-error');
                var activeTabEl = document.getElementById('active-tab');
                var activeTab = activeTabEl ? activeTabEl.value : 'classification';
                for (var i = 0; i < fileList.length; i++) {
                    if (!vibeAttachmentAllowed(fileList[i], activeTab)) {
                        if (errEl) {
                            errEl.textContent = activeTab === 'classification'
                                ? 'Classification chat accepts image uploads only.'
                                : (activeTab === 'valuation'
                                    ? 'Valuation evidence accepts PDF, DOCX, PNG, JPG, or JPEG files.'
                                    : 'Origin evidence accepts PDF, DOCX, PNG, JPG, or JPEG files.');
                            errEl.style.display = '';
                        }
                        continue;
                    }
                    if (window._vibeAttachments.length >= maxCount) {
                        if (errEl) {
                            errEl.textContent = 'Maximum number of attachments is ' + maxCount + '.';
                            errEl.style.display = '';
                        }
                        break;
                    }
                    window._vibeAttachments.push(fileList[i]);
                }
                var fileInput = document.getElementById('chat-file-input');
                if (fileInput) fileInput.value = '';
                vibeRenderAttachments();
            }

            function vibeAttachmentAllowed(file, activeTab) {
                var name = (file.name || '').toLowerCase();
                var type = file.type || '';
                var isImage = type.indexOf('image/') === 0;
                if (activeTab === 'classification') return isImage;
                if (activeTab === 'origin' || activeTab === 'valuation') {
                    var supportedEvidenceImage = name.endsWith('.png')
                        || name.endsWith('.jpg')
                        || name.endsWith('.jpeg');
                    return isImage
                        && supportedEvidenceImage
                        || type === 'application/pdf'
                        || type === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
                        || name.endsWith('.pdf')
                        || name.endsWith('.docx');
                }
                return false;
            }

            function vibeRefreshAttachmentMode(tabKey) {
                var fileInput = document.getElementById('chat-file-input');
                if (fileInput) {
                    fileInput.accept = tabKey === 'origin' || tabKey === 'valuation'
                        ? 'image/*,.pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document'
                        : 'image/*';
                }
                if (window._vibeAttachments && window._vibeAttachments.length) {
                    window._vibeAttachments = window._vibeAttachments.filter(function(file) {
                        return vibeAttachmentAllowed(file, tabKey);
                    });
                    vibeRenderAttachments();
                }
            }

            function vibeRemoveFile(index) {
                window._vibeAttachments.splice(index, 1);
                var errEl = document.getElementById('attachment-error');
                if (errEl && window._vibeAttachments.length <= 5) errEl.style.display = 'none';
                vibeRenderAttachments();
            }

            function vibeRenderAttachments() {
                var container = document.getElementById('attachment-preview');
                if (!container) return;
                container.innerHTML = '';
                if (window._vibeAttachments.length === 0) {
                    container.style.display = 'none';
                    return;
                }
                container.style.display = '';
                window._vibeAttachments.forEach(function(file, idx) {
                    var thumb = document.createElement('div');
                    thumb.className = 'vibe-attachment-thumb';
                    var isImage = (file.type || '').indexOf('image/') === 0;
                    var preview;
                    if (isImage) {
                        preview = document.createElement('img');
                        preview.src = URL.createObjectURL(file);
                        preview.className = 'vibe-attachment-img';
                        preview.onload = function() { URL.revokeObjectURL(preview.src); };
                    } else {
                        preview = document.createElement('div');
                        preview.className = 'vibe-attachment-file';
                        preview.innerHTML = '<i class="bi bi-file-earmark-text"></i>';
                    }
                    var close = document.createElement('button');
                    close.className = 'vibe-attachment-remove';
                    close.innerHTML = '&times;';
                    close.type = 'button';
                    close.onclick = (function(i) { return function() { vibeRemoveFile(i); }; })(idx);
                    var label = document.createElement('span');
                    label.className = 'vibe-attachment-name';
                    label.textContent = file.name.length > 18 ? file.name.substring(0, 15) + '...' : file.name;
                    thumb.appendChild(preview);
                    thumb.appendChild(close);
                    thumb.appendChild(label);
                    container.appendChild(thumb);
                });
            }

            function vibeAutosizeInput() {
                var input = document.getElementById('user-input');
                if (!input) return;
                input.style.height = 'auto';
                input.style.height = Math.min(input.scrollHeight, 120) + 'px';
            }

            function vibeScrollChatToLatest(smooth) {
                var chatArea = document.getElementById('chat-area');
                if (!chatArea) return;
                var target = chatArea.lastElementChild;
                if (target && chatArea.contains(target)) {
                    var areaRect = chatArea.getBoundingClientRect();
                    var targetRect = target.getBoundingClientRect();
                    var nextTop = Math.max(0, chatArea.scrollTop + targetRect.bottom - areaRect.bottom + 16);
                    if (typeof chatArea.scrollTo === 'function') {
                        chatArea.scrollTo({
                            top: nextTop,
                            behavior: smooth ? 'smooth' : 'auto'
                        });
                    } else {
                        chatArea.scrollTop = nextTop;
                    }
                } else if (target && typeof target.scrollIntoView === 'function') {
                    target.scrollIntoView({
                        behavior: smooth ? 'smooth' : 'auto',
                        block: 'end'
                    });
                } else {
                    chatArea.scrollTop = chatArea.scrollHeight;
                }
            }

            document.addEventListener('input', function(evt) {
                if (evt.target && evt.target.id === 'user-input') vibeAutosizeInput();
            });

            function vibeSendMessage() {
                if (window._vibeMessageInFlight) return;
                var input = document.getElementById('user-input');
                var activeTab = document.getElementById('active-tab');
                var content = (input ? input.value : '').trim();
                var hasFiles = window._vibeAttachments && window._vibeAttachments.length > 0;
                if (!content && !hasFiles) return;

                var tab = activeTab ? activeTab.value : 'classification';
                var formData = new FormData();
                formData.append('content', content || ' ');
                formData.append('active_tab', tab);
                window._vibeAttachments.forEach(function(file) {
                    formData.append('images', file, file.name);
                });
                vibeClearInlineSuggestedActions();
                vibeSetMessageBusy(true);

                // Clear input and attachments immediately
                if (input) input.value = '';
                vibeAutosizeInput();
                window._vibeAttachments = [];
                vibeRenderAttachments();

                // Immediately show skeleton loader in the right panel
                vibeShowSkeleton(tab);

                fetch('/chat/message', { method: 'POST', body: formData })
                    .then(function(r) { return r.text(); })
                    .then(function(html) {
                        var chatArea = document.getElementById('chat-area');
                        var tmp = document.createElement('div');
                        tmp.innerHTML = html;
                        var hasProcessingBubble = !!tmp.querySelector('[hx-get^="/chat/process/"]');

                        // Separate OOB elements (hx-swap-oob is the HTML attr FastHTML emits)
                        var inlineContent = [];
                        for (var i = 0; i < tmp.childNodes.length; i++) {
                            var node = tmp.childNodes[i];
                            if (node.nodeType === 1 && node.hasAttribute && node.hasAttribute('hx-swap-oob')) {
                                // OOB element — swap directly into its target
                                var targetId = node.getAttribute('id');
                                if (targetId) {
                                    var target = document.getElementById(targetId);
                                    if (target) {
                                        target.outerHTML = node.outerHTML;
                                    }
                                }
                            } else {
                                inlineContent.push(node);
                            }
                        }

                        // Append inline content (chat bubbles) to chat area
                        inlineContent.forEach(function(node) {
                            chatArea.appendChild(node);
                        });
                        htmx.process(chatArea);
                        vibeScrollChatToLatest(true);
                        vibeUpdateMobileResultsTrigger();
                        if (!hasProcessingBubble) vibeSetMessageBusy(false);
                    })
                    .catch(function() {
                        vibeSetMessageBusy(false);
                    });
            }

            // Keep tabs, placeholders, and attachment mode in sync.
            function vibeSwitchResultTab(tabKey, placeholder) {
                if (!tabKey) tabKey = 'classification';
                document.querySelectorAll('.vibe-tab-btn').forEach(function(btn) {
                    btn.classList.toggle('active', btn.getAttribute('data-tab-key') === tabKey);
                });
                var active = document.getElementById('active-tab');
                if (active) active.value = tabKey;
                var resultsPanel = document.getElementById('results-panel');
                if (resultsPanel) resultsPanel.setAttribute('data-panel-tab', tabKey);
                var labels = window._vibeTabLabels || {};
                var title = document.querySelector('#results-panel .vibe-result-header .vibe-section-header');
                if (title && labels[tabKey]) title.textContent = labels[tabKey];
                var input = document.getElementById('user-input');
                var placeholders = window._vibeTabPlaceholders || {};
                if (input) input.placeholder = placeholder || placeholders[tabKey] || placeholders.classification || '';
                vibeRefreshAttachmentMode(tabKey);
                vibeUpdateMobileResultsTrigger();
            }

            function vibeShowSkeleton(tabKey) {
                if (tabKey) vibeSwitchResultTab(tabKey);
                var panel = document.getElementById('result-content');
                if (!panel) return;
                if (tabKey) panel.setAttribute('data-panel-tab', tabKey);
                panel.innerHTML = '<div class="vibe-skeleton-container">'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-sm" style="width: 55%; margin-bottom: 0.75rem;"></div>'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-xs" style="width: 80%; margin-bottom: 1.25rem;"></div>'
                    + '<div class="vibe-skeleton-pill">'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-lg" style="width: 40%; margin-bottom: 0.5rem;"></div>'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-xs" style="width: 65%;"></div>'
                    + '</div>'
                    + '</div>';
                vibeUpdateMobileResultsTrigger();
            }

            // Submit a suggestion pill exactly as if the user typed it and hit send.
            function vibeSubmitSuggestion(content) {
                if (window._vibeMessageInFlight) return;
                var input = document.getElementById('user-input');
                if (input) input.value = content;
                vibeSendMessage();
            }

            function vibeSubmitValuationForm(btn) {
                if (window._vibeMessageInFlight || !btn) return;
                var form = btn.closest('.vibe-valuation-rich-form');
                if (!form) return;
                var isBg = (form.getAttribute('data-lang') || '').toLowerCase() === 'bg';
                var value = function(name) {
                    var el = form.querySelector('[name="' + name + '"]');
                    return el && el.value ? el.value.trim() : '';
                };
                var currency = value('currency') || 'EUR';
                var parts = [];
                if (value('invoice_value')) {
                    parts.push((isBg ? 'Стойност по фактура: ' : 'Invoice value: ') + value('invoice_value') + ' ' + currency + '.');
                }
                if (value('transport')) {
                    parts.push((isBg ? 'Транспорт: ' : 'Freight: ') + value('transport') + ' ' + currency + '.');
                }
                if (value('insurance')) {
                    parts.push((isBg ? 'Застраховка: ' : 'Insurance: ') + value('insurance') + ' ' + currency + '.');
                }
                if (value('incoterm') || value('place')) {
                    var incotermPart = value('incoterm') ? 'Incoterm: ' + value('incoterm') : '';
                    var placePart = value('place') ? (isBg ? 'Пристанище: ' : 'destination port: ') + value('place') : '';
                    parts.push([incotermPart, placePart].filter(Boolean).join(', ') + '.');
                }
                if (value('invoice_date')) {
                    parts.push((isBg ? 'Дата на фактура: ' : 'Invoice date: ') + value('invoice_date') + '.');
                }
                if (value('quantity')) {
                    parts.push((isBg ? 'Количество: ' : 'Quantity: ') + value('quantity') + '.');
                }
                if (value('unit')) {
                    parts.push((isBg ? 'Мерна единица: ' : 'Unit: ') + value('unit') + '.');
                }
                if (value('commercial_level')) {
                    parts.push((isBg ? 'Продажба: ' : 'Sale level: ') + value('commercial_level') + '.');
                }
                var content = parts.join(' ').trim();
                if (!content) return;
                btn.disabled = true;
                btn.textContent = isBg ? 'Подадени данни' : 'Submitted';
                vibeSwitchResultTab('valuation');
                vibeSubmitSuggestion(content);
            }

            function vibeSendSuggestedAction(message, tab) {
                if (window._vibeMessageInFlight) return;
                var input = document.getElementById('user-input');
                var activeTab = document.getElementById('active-tab');
                if (tab) {
                    vibeSwitchResultTab(tab);
                } else if (activeTab) {
                    tab = activeTab.value || 'classification';
                }
                if (input) {
                    input.value = message || '';
                    vibeAutosizeInput();
                }
                vibeSendMessage();
            }

            function vibeOpenUploadForTab(tab) {
                if (window._vibeMessageInFlight) return;
                var targetTab = tab || 'valuation';
                vibeSwitchResultTab(targetTab);
                var fileInput = document.getElementById('chat-file-input');
                if (fileInput) {
                    window.setTimeout(function() { fileInput.click(); }, 0);
                }
            }

            function vibeStartNewSession() {
                if (window._vibeMessageInFlight) return;
                window._vibeMessageInFlight = true;
                fetch('/session/clear', { method: 'POST' })
                    .then(function() { window.location.href = '/'; })
                    .catch(function() {
                        window._vibeMessageInFlight = false;
                    });
            }

            // ---- Auto-scroll ----
            document.addEventListener('htmx:afterSwap', function(evt) {
                if (evt.detail.target.id === 'chat-area' || evt.detail.target.closest && evt.detail.target.closest('#chat-area')) {
                    vibeScrollChatToLatest(true);
                }
                var path = vibeRequestPath(evt);
                if (path.indexOf('/chat/process/') !== -1) {
                    vibeSetMessageBusy(false);
                    setTimeout(function() { vibeScrollChatToLatest(true); }, 50);
                } else if (path.indexOf('/chat/message') !== -1) {
                    var target = evt.detail && evt.detail.target;
                    var hasProcessingBubble = !!(
                        target && target.querySelector && target.querySelector('[hx-get^="/chat/process/"]')
                    );
                    if (!hasProcessingBubble) vibeSetMessageBusy(false);
                    setTimeout(function() { vibeScrollChatToLatest(true); }, 50);
                }
                vibeRememberClassificationFromPanel();
                vibeUpdateMobileResultsTrigger();
            });

            document.body.addEventListener('htmx:responseError', function(evt) {
                var path = vibeRequestPath(evt);
                if (path.indexOf('/chat/process/') !== -1 || path.indexOf('/chat/message') !== -1) {
                    vibeSetMessageBusy(false);
                }
            });

            (function() {
                vibeScrollChatToLatest(false);
                vibeRememberClassificationFromPanel();
                vibeUpdateMobileResultsTrigger();
                vibeAutosizeInput();
                vibeRefreshAttachmentMode('classification');
            })();

            document.body.addEventListener('htmx:oobBeforeSwap', function(evt) {
                var detail = evt.detail || {};
                var target = detail.target;
                var incoming = detail.elt;
                if (!target || target.id !== 'results-panel' || !incoming || !incoming.getAttribute) return;
                var panelTab = incoming.getAttribute('data-panel-tab');
                var forcePanel = incoming.getAttribute('data-force-panel') === 'true';
                var activeInput = document.getElementById('active-tab');
                var activeTab = activeInput ? activeInput.value : '';
                if (panelTab && activeTab && panelTab !== activeTab && !forcePanel) {
                    evt.preventDefault();
                }
            });

            document.body.addEventListener('htmx:oobAfterSwap', function(evt) {
                var detail = evt.detail || {};
                var target = detail.target;
                if (target && target.id === 'results-panel') {
                    vibeRememberClassificationFromPanel();
                }
            });

            function vibeRememberClassificationFromPanel() {
                var result = document.getElementById('result-content');
                if (!result) return;
                var taricCode = result.dataset.taricCode || result.getAttribute('data-taric-code');
                if (!taricCode) return;
                window._vibeLatestClassification = {
                    taricCode: taricCode,
                    taricDesc: result.dataset.taricDesc || result.getAttribute('data-taric-desc') || ''
                };
            }

            function vibeHasGeneratedResults() {
                var result = document.getElementById('result-content');
                if (!result) return false;
                if (result.querySelector('.vibe-empty-state')) return false;
                if (result.querySelector('.vibe-skeleton-container')) return false;
                return !!(result.dataset.taricCode
                    || result.querySelector('.vibe-result-inner')
                    || result.querySelector('.vibe-taric-code-text')
                    || result.querySelector('.vibe-valuation-grid'));
            }

            function vibeUpdateMobileResultsTrigger() {
                var trigger = document.getElementById('mobile-results-trigger');
                if (!trigger) return;
                trigger.hidden = !vibeHasGeneratedResults();
            }

            function vibeOpenResultsSheet() {
                var panel = document.getElementById('results-panel');
                var backdrop = document.getElementById('mobile-results-backdrop');
                if (panel) panel.classList.add('is-open');
                if (backdrop) backdrop.classList.add('is-open');
                document.body.classList.add('vibe-results-sheet-open');
            }

            function vibeCloseResultsSheet() {
                var panel = document.getElementById('results-panel');
                var backdrop = document.getElementById('mobile-results-backdrop');
                if (panel) panel.classList.remove('is-open');
                if (backdrop) backdrop.classList.remove('is-open');
                document.body.classList.remove('vibe-results-sheet-open');
            }

            function vibeRunPanelFocus(sectionId) {
                var panel = document.getElementById('results-panel');
                var content = document.getElementById('result-content');
                var target = sectionId ? document.getElementById(sectionId) : content;
                if (!panel) return;
                if (window.matchMedia && window.matchMedia('(max-width: 767.98px)').matches) {
                    vibeOpenResultsSheet();
                }
                panel.classList.remove('vibe-panel-highlight');
                void panel.offsetWidth;
                panel.classList.add('vibe-panel-highlight');
                setTimeout(function() { panel.classList.remove('vibe-panel-highlight'); }, 1200);
                if (target === content && content) {
                    content.scrollTo({ top: 0, behavior: 'smooth' });
                } else if (target && content && content.contains(target) && typeof target.scrollIntoView === 'function') {
                    target.scrollIntoView({ behavior: 'smooth', block: 'start' });
                } else if (content) {
                    content.scrollTo({ top: 0, behavior: 'smooth' });
                }
            }

            function vibeFocusResult(tabKey, sectionId) {
                var active = document.getElementById('active-tab');
                var currentTab = active ? active.value : 'classification';
                if (tabKey && tabKey !== currentTab && window.htmx) {
                    var afterSwap = function(evt) {
                        if (evt.detail && evt.detail.target && evt.detail.target.id === 'results-panel') {
                            document.body.removeEventListener('htmx:afterSwap', afterSwap);
                            setTimeout(function() { vibeRunPanelFocus(sectionId); }, 50);
                        }
                    };
                    document.body.addEventListener('htmx:afterSwap', afterSwap);
                    htmx.ajax('GET', '/chat/tabs/' + tabKey, { target: '#results-panel', swap: 'innerHTML' });
                    vibeSwitchResultTab(tabKey);
                    return;
                }
                vibeRunPanelFocus(sectionId);
            }

            function vibeRevealResultsPanel(tabKey) {
                if (tabKey) vibeSwitchResultTab(tabKey);
                setTimeout(function() { vibeRunPanelFocus('result-content'); }, 50);
            }

            // ---- Chat Carryover Prompt ----
            function vibeReplaceChatHistory(tabKey, afterLoad) {
                var afterSwap = null;
                if (afterLoad) {
                    afterSwap = function(evt) {
                        if (evt.detail && evt.detail.target && evt.detail.target.id === 'chat-area') {
                            document.body.removeEventListener('htmx:afterSwap', afterSwap);
                            var chatArea = document.getElementById('chat-area');
                            if (chatArea) {
                                vibeScrollChatToLatest(false);
                                afterLoad(chatArea);
                            }
                        }
                    };
                    document.body.addEventListener('htmx:afterSwap', afterSwap);
                }
                htmx.ajax('GET', '/chat/history?module=' + encodeURIComponent(tabKey), {
                    target: '#chat-area',
                    swap: 'outerHTML'
                });
            }

            function vibeAppendCarryoverPrompt(tabKey, taricCode, taricDesc) {
                var existing = document.getElementById('carryover-prompt');
                if (existing) existing.remove();
                htmx.ajax('GET', '/chat/carryover-prompt?tab=' + encodeURIComponent(tabKey)
                    + '&taric=' + encodeURIComponent(taricCode)
                    + '&desc=' + encodeURIComponent(taricDesc || ''), {
                    target: '#chat-area',
                    swap: 'beforeend'
                });
                setTimeout(function() {
                    vibeScrollChatToLatest(true);
                }, 100);
            }

            function vibePreparePanelForTab(tabKey) {
                vibeSwitchResultTab(tabKey);
                var content = document.getElementById('result-content');
                if (!content) return;
                content.removeAttribute('data-taric-code');
                content.removeAttribute('data-taric-desc');
                content.setAttribute('data-panel-tab', tabKey);
                content.innerHTML = '<div class="vibe-skeleton-container">'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-sm" style="width: 45%; margin-bottom: 0.75rem;"></div>'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-xs" style="width: 72%; margin-bottom: 1.25rem;"></div>'
                    + '<div class="vibe-skeleton-pill">'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-lg" style="width: 38%; margin-bottom: 0.5rem;"></div>'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-xs" style="width: 58%;"></div>'
                    + '</div>'
                    + '</div>';
                vibeUpdateMobileResultsTrigger();
            }

            function vibeTabClick(event, btn, tabKey, hxGet, hxTarget, hxSwap, placeholder) {
                event.preventDefault();
                event.stopPropagation();

                // Update active state immediately
                vibeSwitchResultTab(tabKey, placeholder);

                // Read classification data from the result panel's data attributes
                var taricCode = null, taricDesc = '';
                var rc = document.getElementById('result-content');
                if (rc) {
                    taricCode = rc.dataset.taricCode || rc.getAttribute('data-taric-code');
                    taricDesc = rc.dataset.taricDesc || rc.getAttribute('data-taric-desc') || '';
                }
                if (!taricCode && window._vibeLatestClassification) {
                    taricCode = window._vibeLatestClassification.taricCode;
                    taricDesc = window._vibeLatestClassification.taricDesc || '';
                }

                // Prompt whenever the current panel carries a reusable TARIC code.
                var needsPrompt = taricCode && tabKey !== 'classification';
                vibePreparePanelForTab(tabKey);
                if (needsPrompt) {
                    window._vibeCarryoverData = {
                        destinationTab: tabKey,
                        hxGet: hxGet,
                        hxTarget: hxTarget,
                        hxSwap: hxSwap || 'innerHTML',
                        taricCode: taricCode,
                        taricDesc: taricDesc
                    };

                    htmx.ajax('GET', hxGet, { target: hxTarget, swap: hxSwap || 'innerHTML' });
                    vibeReplaceChatHistory(tabKey, function() {
                        vibeAppendCarryoverPrompt(tabKey, taricCode, taricDesc);
                    });
                } else {
                    htmx.ajax('GET', hxGet, { target: hxTarget, swap: hxSwap || 'innerHTML' });
                    vibeReplaceChatHistory(tabKey);
                }
            }

            function vibeInlineUseExisting() {
                if (window._vibeMessageInFlight) return;
                var data = window._vibeCarryoverData;
                if (!data) return;
                var tabKey = data.destinationTab;
                var taricCode = data.taricCode;

                // Update hidden input so the AI is scoped to the destination tab
                var inp = document.getElementById('active-tab');
                if (inp) inp.value = tabKey;

                var carryoverMessages = window._vibeCarryoverMessages || {};
                var contentMap = {
                    origin: (carryoverMessages.origin || 'Check preferential origin for TARIC code ') + taricCode,
                    valuation: (carryoverMessages.valuation || 'Calculate customs value for TARIC code ') + taricCode
                };
                var content = contentMap[tabKey];
                if (content) {
                    // Show skeleton loader in right panel immediately
                    vibeClearInlineSuggestedActions();
                    vibeSetMessageBusy(true);
                    vibeShowSkeleton(tabKey);
                    vibeInlinePromptClose();

                    // Post the carry-over message
                    htmx.ajax('POST', '/chat/message?content=' + encodeURIComponent(content) + '&active_tab=' + tabKey, {
                        target: '#chat-area',
                        swap: 'beforeend'
                    });
                }
                // Load the destination tab content into the right panel
                htmx.ajax('GET', data.hxGet, { target: data.hxTarget, swap: data.hxSwap || 'innerHTML' });
            }

            function vibeInlineStartFresh() {
                var data = window._vibeCarryoverData;
                if (!data) return;
                var tabKey = data.destinationTab;
                // Clear this module's history in DB and refresh left chat area with welcome card
                htmx.ajax('POST', '/chat/start-fresh?module=' + tabKey, { target: '#chat-area', swap: 'outerHTML' });
                // Load fresh tab content in right panel
                htmx.ajax('GET', data.hxGet, { target: data.hxTarget, swap: data.hxSwap || 'innerHTML' });
                vibeInlinePromptClose();
            }

            function vibeInlinePromptClose() {
                var prompt = document.getElementById('carryover-prompt');
                if (prompt) prompt.remove();
                var chatInput = document.getElementById('user-input');
                var sendBtn = document.getElementById('send-trigger');
                if (chatInput && !window._vibeMessageInFlight) {
                    chatInput.disabled = false;
                    var tabKey = document.getElementById('active-tab').value || 'classification';
                    var placeholders = window._vibeTabPlaceholders || {};
                    chatInput.placeholder = placeholders[tabKey] || placeholders.classification || '';
                }
                if (sendBtn && !window._vibeMessageInFlight) sendBtn.disabled = false;
            }

            function vibeCopyTaric(btn, text) {
                navigator.clipboard.writeText(text).then(function() {
                    var icon = btn.querySelector('i');
                    icon.className = 'bi bi-check2';
                    btn.classList.add('copied');
                    setTimeout(function() {
                        icon.className = 'bi bi-clipboard';
                        btn.classList.remove('copied');
                    }, 1500);
                });
            }

            function vibeToggleReadMore(btn) {
                var wrap = btn.closest('.vibe-read-more');
                if (!wrap) return;
                var expanded = wrap.classList.toggle('is-expanded');
                btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
                var label = btn.querySelector('.vibe-read-more-label');
                if (label) {
                    label.textContent = expanded
                        ? (btn.dataset.less || 'View less')
                        : (btn.dataset.more || 'View more');
                }
                var icon = btn.querySelector('.vibe-read-more-chevron');
                if (icon) {
                    icon.classList.toggle('bi-chevron-down', !expanded);
                    icon.classList.toggle('bi-chevron-up', expanded);
                }
            }

            function vibeFeedback(decisionId, decisionType, sentiment, widgetId) {
                var commentEl = document.getElementById(widgetId + '-comment');
                var comment = commentEl ? commentEl.value : '';
                var sentimentInput = document.getElementById(widgetId + '-sentiment');
                if (sentimentInput) sentimentInput.value = sentiment;

                var body = 'decision_id=' + encodeURIComponent(decisionId)
                    + '&decision_type=' + encodeURIComponent(decisionType)
                    + '&sentiment=' + encodeURIComponent(sentiment)
                    + '&comment=' + encodeURIComponent(comment);

                fetch('/feedback', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                    body: body
                }).then(function(r) {
                    if (r.ok) {
                        var btns = document.getElementById(widgetId + '-buttons');
                        var thanks = document.getElementById(widgetId + '-thanks');
                        var cArea = document.getElementById(widgetId + '-comment-area');
                        if (btns) btns.style.display = 'none';
                        if (cArea) cArea.style.display = 'none';
                        if (thanks) {
                            thanks.textContent = sentiment === 'up'
                                ? 'Thanks for the feedback!'
                                : 'Thanks — we will improve this.';
                            thanks.style.display = 'block';
                        }
                    }
                });

                /* Highlight the clicked button */
                var upBtn = btns ? btns.querySelector('.vibe-feedback-up') : null;
                var downBtn = btns ? btns.querySelector('.vibe-feedback-down') : null;
                if (sentiment === 'up' && upBtn) {
                    upBtn.style.color = '#166534';
                    upBtn.style.borderColor = '#166534';
                    upBtn.style.background = '#DCFCE7';
                } else if (sentiment === 'down') {
                    if (downBtn) {
                        downBtn.style.color = '#991B1B';
                        downBtn.style.borderColor = '#991B1B';
                        downBtn.style.background = '#FEE2E2';
                    }
                    /* Expand comment area when thumbs-down */
                    var ca = document.getElementById(widgetId + '-comment-area');
                    if (ca) ca.style.display = 'flex';
                }
            }
        """)
        ),
        cls="vibe-container",
        id="chat-view",
    )
