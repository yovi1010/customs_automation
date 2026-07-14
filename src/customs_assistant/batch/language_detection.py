# ruff: noqa: RUF001
"""Language detection helpers for batch document intake."""

from __future__ import annotations

import logging
import re
from functools import lru_cache

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    REQUIRED_LANGUAGE_CODES,
    SupportedLanguageCode,
    get_language_pack,
    normalize_language_codes,
)
from customs_assistant.core.config import get_config
from customs_assistant.core.log_safety import log_safe_event

logger = logging.getLogger(__name__)

try:
    from lingua import Language, LanguageDetectorBuilder

    HAS_LINGUA = True
except ImportError:  # pragma: no cover - exercised only when dependency is absent
    Language = object  # type: ignore[assignment]
    LanguageDetectorBuilder = None  # type: ignore[assignment]
    HAS_LINGUA = False


_LINGUA_TO_CODE: dict[object, SupportedLanguageCode] = {}
if HAS_LINGUA:
    _LINGUA_TO_CODE = {
        Language.BULGARIAN: "bg",
        Language.ENGLISH: "en",
        Language.GERMAN: "de",
        Language.FRENCH: "fr",
        Language.ITALIAN: "it",
        Language.SPANISH: "es",
        Language.PORTUGUESE: "pt",
        Language.RUSSIAN: "ru",
        Language.ROMANIAN: "ro",
        Language.POLISH: "pl",
        Language.CROATIAN: "hr",
        Language.CZECH: "cs",
        Language.HUNGARIAN: "hu",
        Language.GREEK: "el",
    }
    turkish_language = getattr(Language, "TURKISH", None)
    if turkish_language is not None:
        _LINGUA_TO_CODE[turkish_language] = "tr"


class LanguageScore(BaseModel):
    """Detected language and confidence score."""

    language: SupportedLanguageCode
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class DocumentLanguageContext(BaseModel):
    """Language metadata stored with deterministic document decisions."""

    detected_languages: list[LanguageScore] = Field(default_factory=list)
    language_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    applied_language_packs: list[SupportedLanguageCode] = Field(default_factory=lambda: ["en"])


def detect_document_languages(text: str) -> DocumentLanguageContext:
    """Detect languages and choose dictionary packs for one OCR document.

    Args:
        text: Normalized OCR text.

    Returns:
        Language metadata with detected languages, top confidence, and applied
        language packs. English is always included for bilingual trade docs.
    """

    cleaned = re.sub(r"\s+", " ", text).strip()
    config = get_config()
    default_locale = (
        config.document_default_locale
        if config.document_default_locale in REQUIRED_LANGUAGE_CODES
        else "en"
    )
    threshold = config.document_language_confidence_threshold
    if len(cleaned) < 24:
        packs = normalize_language_codes([default_locale, "en"])
        return DocumentLanguageContext(
            detected_languages=[],
            language_confidence=0.0,
            applied_language_packs=packs,
        )

    scores = _lingua_scores(cleaned) if HAS_LINGUA else []
    if not scores:
        scores = _heuristic_scores(cleaned)

    hint_scores = _heuristic_scores(cleaned)
    hinted_codes = [
        score.language
        for score in hint_scores[:2]
        if score.confidence >= 0.12
        and _should_apply_language_hint(
            cleaned.casefold(),
            score.language,
            primary_language=scores[0].language if scores else None,
            primary_confidence=scores[0].confidence if scores else 0.0,
            threshold=threshold,
        )
    ]
    top_confidence = scores[0].confidence if scores else 0.0
    packs: list[str] = []
    if scores and top_confidence >= threshold:
        packs.append(scores[0].language)
        mixed_second = len(scores) > 1 and (
            scores[1].confidence >= threshold * 0.72
            or top_confidence - scores[1].confidence <= 0.2
        )
        if mixed_second:
            packs.append(scores[1].language)
        for code in hinted_codes:
            if code not in packs:
                packs.append(code)
    else:
        packs.extend(score.language for score in scores[:2])
        packs.append(default_locale)
        for code in hinted_codes:
            if code not in packs:
                packs.append(code)

    packs.append("en")
    applied = normalize_language_codes(packs)
    logger.debug(
        "Document language detection applied packs=%s top_confidence=%.3f",
        applied,
        top_confidence,
    )
    return DocumentLanguageContext(
        detected_languages=scores[:3],
        language_confidence=top_confidence,
        applied_language_packs=applied,
    )


def _should_apply_language_hint(
    lowered_text: str,
    language_code: SupportedLanguageCode,
    *,
    primary_language: SupportedLanguageCode | None,
    primary_confidence: float,
    threshold: float,
) -> bool:
    """Return whether a heuristic language pack should supplement detection.

    Args:
        lowered_text: Case-folded OCR text.
        language_code: Candidate dictionary pack from deterministic hints.
        primary_language: Highest-confidence language from the main detector.
        primary_confidence: Main detector confidence for the primary language.
        threshold: Configured confidence threshold for direct pack selection.

    Returns:
        True when the hint has enough language-specific evidence to apply.
    """

    if (
        primary_language in {"bg", "ru"}
        and language_code in {"bg", "ru"}
        and language_code != primary_language
        and primary_confidence >= threshold
    ):
        return _has_distinct_cyrillic_language_marker(lowered_text, language_code)
    return True


def _has_distinct_cyrillic_language_marker(
    lowered_text: str,
    language_code: SupportedLanguageCode,
) -> bool:
    """Return whether text contains Bulgarian/Russian-specific labels.

    Args:
        lowered_text: Case-folded OCR text.
        language_code: Candidate Cyrillic language pack.

    Returns:
        True when the text has markers beyond shared Cyrillic script evidence.
    """

    markers: dict[SupportedLanguageCode, tuple[str, ...]] = {
        "bg": (
            "фактура",
            "купувач",
            "продавач",
            "обща сума",
            "товарителница",
            "транспортна фактура",
        ),
        "ru": (
            "счет-фактура",
            "счёт-фактура",
            "коммерческий инвойс",
            "покупатель",
            "продавец",
            "перевозчик",
            "транспортные расходы",
        ),
    }
    return any(marker in lowered_text for marker in markers.get(language_code, ()))


@lru_cache(maxsize=1)
def _lingua_detector() -> object:
    """Build and cache the Lingua detector."""

    if not HAS_LINGUA or LanguageDetectorBuilder is None:
        raise RuntimeError("Lingua language detector is not available.")
    return LanguageDetectorBuilder.from_languages(*_LINGUA_TO_CODE.keys()).build()


def _lingua_scores(text: str) -> list[LanguageScore]:
    """Return Lingua confidence values normalized to supported codes."""

    try:
        detector = _lingua_detector()
        values = detector.compute_language_confidence_values(text)
    except Exception as exc:  # pragma: no cover - defensive fallback
        log_safe_event(logger, logging.WARNING, "ocr.language_detection_failed", error=exc)
        return []

    scores: list[LanguageScore] = []
    for value in values:
        code = _LINGUA_TO_CODE.get(value.language)
        if code is None:
            continue
        scores.append(LanguageScore(language=code, confidence=float(value.value)))
    return sorted(scores, key=lambda score: score.confidence, reverse=True)


def _heuristic_scores(text: str) -> list[LanguageScore]:
    """Return deterministic fallback language scores from unique labels/scripts."""

    lowered = text.casefold()
    raw_counts: dict[SupportedLanguageCode, float] = {
        code: 0.0 for code in REQUIRED_LANGUAGE_CODES
    }
    cyrillic = len(re.findall(r"[\u0400-\u04FF]", text))
    greek = len(re.findall(r"[\u0370-\u03FF]", text))
    turkish_specific = len(re.findall(r"[ğĞıİşŞ]", text))
    if cyrillic:
        raw_counts["bg"] += min(4.0, cyrillic / 24.0)
        raw_counts["ru"] += min(4.0, cyrillic / 24.0)
    if greek:
        raw_counts["el"] += min(8.0, greek / 12.0)
    if turkish_specific:
        raw_counts["tr"] += min(5.0, turkish_specific / 3.0)

    unique_markers: dict[SupportedLanguageCode, tuple[str, ...]] = {
        "bg": ("фактура", "купувач", "продавач", "получател", "обща сума", "товарителница"),
        "en": ("commercial invoice", "invoice", "seller", "buyer", "air waybill", "bill of lading"),
        "de": ("rechnung", "käufer", "verkäufer", "fracht", "packliste"),
        "fr": ("facture", "acheteur", "vendeur", "transporteur", "liste de colisage"),
        "it": ("fattura", "acquirente", "venditore", "vettore", "lista imballaggio"),
        "es": ("factura", "comprador", "vendedor", "transportista", "lista de empaque"),
        "pt": ("fatura", "comprador", "vendedor", "transportador", "lista de embalagem"),
        "ru": ("счет-фактура", "счёт-фактура", "покупатель", "продавец", "перевозчик"),
        "ro": ("factură", "cumpărător", "vânzător", "transportator"),
        "pl": ("faktura", "kupujący", "sprzedawca", "przewoźnik"),
        "hr": ("račun", "kupac", "prodavatelj", "prijevoznik"),
        "cs": ("faktura", "kupující", "prodávající", "dopravce"),
        "hu": ("számla", "vevő", "eladó", "fuvarozó"),
        "el": ("τιμολόγιο", "αγοραστής", "πωλητής", "μεταφορέας"),
        "tr": (
            "e-fatura",
            "fatura tarihi",
            "malzeme",
            "hizmet",
            "tutarı",
            "tutari",
            "miktar",
            "birim fiyat",
            "gtip",
            "menşe",
            "mense",
            "teslim şartı",
            "teslim sarti",
        ),
    }
    for code, markers in unique_markers.items():
        raw_counts[code] += sum(1.0 for marker in markers if marker in lowered)

    # Add a tiny dictionary-overlap signal so non-English EU samples still get
    # their pack even without script-specific characters.
    for code in REQUIRED_LANGUAGE_CODES:
        pack = get_language_pack(code)
        labels = [
            *pack.invoice_heading,
            *pack.total_labels,
            *pack.freight_signals,
            *pack.cmr_signals,
            *pack.packing_list_signals,
        ]
        raw_counts[code] += min(
            3.0,
            sum(0.25 for label in labels if label.casefold() in lowered),
        )

    total = sum(raw_counts.values())
    if total <= 0:
        return [LanguageScore(language="en", confidence=0.35)]
    scores = [
        LanguageScore(language=code, confidence=min(1.0, score / total))
        for code, score in raw_counts.items()
        if score > 0
    ]
    return sorted(scores, key=lambda score: score.confidence, reverse=True)
