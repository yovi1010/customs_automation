"""Shared source citation card contract and FastHTML renderer."""

from collections.abc import Mapping
from datetime import date, datetime
from typing import Literal

from fasthtml.common import A, Div, Span
from pydantic import BaseModel, ConfigDict, Field

from app.i18n import get_lang
from app.pages.shared.design_system import (
    render_evidence_card,
    render_evidence_excerpt,
    render_evidence_meta,
    render_risk_badge,
)

CitationLegalWeight = Literal[
    "binding_law",
    "binding_user_bti",
    "official_source",
    "persuasive_precedent",
    "document_evidence",
    "llm_inferred",
    "unknown",
]


class SourceCitationCard(BaseModel):
    """User-visible source citation card data.

    Args:
        source_family: Stable source family label, such as TARIC, origin treaty,
            UCC valuation, BTI, ECJ, or document evidence.
        title: Human-readable source title.
        citation_anchor: Article, row, measure, case, document, or page anchor.
        effective_date: Effective date or date range text.
        excerpt: Short supporting excerpt or source snippet.
        confidence: Source or retrieval confidence as a numeric score or label.
        official_url_or_path: Official URL or local source path.
        coverage_status: Corpus/source coverage status, such as complete,
            partial, missing, or review required.
        legal_weight: Citation legal authority band.
        legal_status: Legal/binding status for precedent sources.
        legal_disclaimer: User-facing limitation for persuasive or expired sources.
        corpus_version: Per-citation corpus or retrieval bundle version.
        retrieved_at: Retrieval timestamp.
        valid_from: First validity date, when known.
        valid_to: Final validity date, when known.
    """

    model_config = ConfigDict(frozen=True)

    source_family: str = Field(default="source", min_length=1)
    title: str = Field(default="Source", min_length=1)
    citation_anchor: str | None = None
    effective_date: str | None = None
    excerpt: str | None = None
    confidence: float | str | None = None
    official_url_or_path: str | None = None
    coverage_status: str | None = None
    legal_weight: CitationLegalWeight = "unknown"
    legal_status: str | None = None
    legal_disclaimer: str | None = None
    corpus_version: str | None = None
    retrieved_at: datetime | date | str | None = None
    valid_from: date | str | None = None
    valid_to: date | str | None = None


def coerce_source_citation(
    value: object,
    *,
    default_source_family: str = "source",
    default_title: str = "Source",
    official_url_or_path: str | None = None,
    coverage_status: str | None = None,
    confidence: float | str | None = None,
) -> SourceCitationCard | None:
    """Normalize a legacy citation value into a source citation card.

    Args:
        value: Serialized citation value from UI-facing data.
        default_source_family: Source family to use when the value omits one.
        default_title: Title to use when the value omits one.
        official_url_or_path: Optional source URL/path fallback.
        coverage_status: Optional coverage status fallback.
        confidence: Optional confidence fallback.

    Returns:
        A normalized citation card, or None when no displayable content exists.
    """

    if isinstance(value, SourceCitationCard):
        return value

    if isinstance(value, str):
        text = _present_text(value)
        if not text:
            return None
        return source_citation_from_text(
            text,
            source_family=default_source_family,
            title=default_title,
            official_url_or_path=official_url_or_path,
            coverage_status=coverage_status,
            confidence=confidence,
        )

    mapping = _mapping_from_value(value)
    if mapping is None or not _has_displayable_mapping_value(mapping):
        return None

    return source_citation_from_mapping(
        mapping,
        default_source_family=default_source_family,
        default_title=default_title,
        official_url_or_path=official_url_or_path,
        coverage_status=coverage_status,
        confidence=confidence,
    )


def source_citation_from_mapping(
    mapping: Mapping[str, object],
    *,
    default_source_family: str = "source",
    default_title: str = "Source",
    official_url_or_path: str | None = None,
    coverage_status: str | None = None,
    confidence: float | str | None = None,
) -> SourceCitationCard:
    """Build a source citation card from a serialized mapping.

    Args:
        mapping: Serialized citation mapping.
        default_source_family: Source family to use when omitted.
        default_title: Title to use when omitted.
        official_url_or_path: Optional source URL/path fallback.
        coverage_status: Optional coverage status fallback.
        confidence: Optional confidence fallback.

    Returns:
        A normalized source citation card.
    """

    source_family = _first_text(mapping, "source_family", "source_type", "family", "type") or default_source_family
    title = _first_text(mapping, "title", "label", "source", "document", "name") or default_title
    citation_anchor = _first_text(
        mapping,
        "citation_anchor",
        "anchor",
        "citation",
        "article_ref",
        "article_number",
        "document_ref",
        "reference",
        "bti_reference",
        "case_number",
        "source_ref",
    )
    source_path = (
        _first_text(
            mapping,
            "official_url_or_path",
            "url_or_path",
            "official_url",
            "source_url",
            "url",
            "path",
            "document_path",
        )
        or official_url_or_path
    )
    return SourceCitationCard(
        source_family=source_family,
        title=title,
        citation_anchor=citation_anchor,
        effective_date=_first_text(
            mapping,
            "effective_date",
            "effective_from",
            "valid_from",
            "validity",
            "date",
        ),
        excerpt=_first_text(
            mapping,
            "excerpt",
            "text",
            "rule_text",
            "summary",
            "detail",
            "description",
        ),
        confidence=_first_confidence(mapping, confidence),
        official_url_or_path=source_path,
        coverage_status=(_first_text(mapping, "coverage_status", "coverage", "status") or coverage_status),
        legal_weight=(
            _normalize_legal_weight(_first_text(mapping, "legal_weight")) or _legal_weight_for_source(source_family)
        ),
        legal_status=_first_text(
            mapping,
            "legal_status",
            "binding_status",
        ),
        legal_disclaimer=_first_text(
            mapping,
            "legal_disclaimer",
            "disclaimer",
        ),
        corpus_version=_first_text(mapping, "corpus_version", "taric_version", "content_manifest_version"),
        retrieved_at=_first_value(mapping, "retrieved_at", "fetched_at", "captured_at"),
        valid_from=_first_value(mapping, "valid_from", "effective_from"),
        valid_to=_first_value(mapping, "valid_to", "effective_to"),
    )


def source_citation_from_text(
    text: str,
    *,
    source_family: str = "source",
    title: str = "Source",
    official_url_or_path: str | None = None,
    coverage_status: str | None = None,
    confidence: float | str | None = None,
) -> SourceCitationCard:
    """Build a source citation card from a legacy text citation.

    Args:
        text: Legacy citation text. Pipe-delimited text is interpreted as
            title, anchor, and optional URL/path while preserving the full text
            as the excerpt.
        source_family: Source family to use for the card.
        title: Fallback title to use when the text has no title segment.
        official_url_or_path: Optional source URL/path fallback.
        coverage_status: Optional coverage status fallback.
        confidence: Optional confidence fallback.

    Returns:
        A normalized source citation card.
    """

    cleaned = _present_text(text)
    parts = [part.strip() for part in cleaned.split("|") if part.strip()]
    source_title = parts[0] if len(parts) > 1 else title
    citation_anchor = parts[1] if len(parts) > 1 else cleaned
    source_path = _first_url_or_path(parts[2:]) or official_url_or_path
    return SourceCitationCard(
        source_family=source_family,
        title=source_title,
        citation_anchor=citation_anchor,
        excerpt=cleaned,
        confidence=confidence,
        official_url_or_path=source_path,
        coverage_status=coverage_status,
    )


def render_source_citation_card(
    citation: SourceCitationCard,
    *,
    icon_cls: str = "bi-link-45deg",
) -> object:
    """Render a standardized FastHTML source citation card.

    Args:
        citation: Source citation card data.
        icon_cls: Bootstrap icon class used in the card header.

    Returns:
        FastHTML component for the citation card.
    """

    source_label = _source_family_label(citation.source_family)
    legal_weight = (
        citation.legal_weight
        if citation.legal_weight != "unknown"
        else _legal_weight_for_source(citation.source_family)
    )
    legal_weight_label = _legal_weight_label(legal_weight)
    confidence_text = _confidence_text(citation.confidence)
    title = _localized_title(_present_text(citation.title) or "Source")
    source_path = _present_text(citation.official_url_or_path)
    title_element = (
        A(
            title,
            href=source_path,
            target="_blank",
            rel="noopener",
            cls="ca-evidence-title ca-evidence-title-link",
        )
        if _is_linkable_source(source_path)
        else title
    )
    meta_rows = [
        _meta_row(_ui_label("Source family"), source_label),
        _meta_row(_ui_label("Legal weight"), legal_weight_label),
        _meta_row(_ui_label("Citation anchor"), citation.citation_anchor),
        _meta_row(_ui_label("Effective date"), citation.effective_date),
        _meta_row(_ui_label("Corpus version"), citation.corpus_version),
        _meta_row(_ui_label("Retrieved"), _date_text(citation.retrieved_at)),
        _meta_row(_ui_label("Valid from"), _date_text(citation.valid_from)),
        _meta_row(_ui_label("Valid to"), _date_text(citation.valid_to)),
        _meta_row(_ui_label("Coverage"), _status_label(citation.coverage_status)),
        _meta_row(_ui_label("Legal status"), _status_label(citation.legal_status)),
        _meta_row(_ui_label("Legal disclaimer"), citation.legal_disclaimer),
        _meta_row(_ui_label("Confidence"), confidence_text),
        _official_source_row(source_path),
    ]
    visible_meta_rows = [row for row in meta_rows if row is not None]

    return render_evidence_card(
        title_element,
        render_evidence_excerpt(_ui_label("Excerpt"), citation.excerpt or ""),
        badge=render_risk_badge(legal_weight_label, _legal_weight_tone(legal_weight)),
        icon_cls=icon_cls,
        meta_rows=visible_meta_rows,
        cls=f"source-citation-card source-citation-card--{legal_weight}".strip(),
        source_family=citation.source_family,
        data_coverage_status=citation.coverage_status or "",
        data_legal_weight=legal_weight,
    )


def _mapping_from_value(value: object) -> Mapping[str, object] | None:
    if isinstance(value, Mapping):
        return value

    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump()
        if isinstance(dumped, Mapping):
            return dumped

    return None


def _has_displayable_mapping_value(mapping: Mapping[str, object]) -> bool:
    return any(_present_text(value) for value in mapping.values())


def _present_text(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"none", "null", "n/a"}:
        return ""
    return text


def _first_text(mapping: Mapping[str, object], *keys: str) -> str | None:
    for key in keys:
        text = _present_text(mapping.get(key))
        if text:
            return text
    return None


def _first_confidence(
    mapping: Mapping[str, object],
    fallback: float | str | None,
) -> float | str | None:
    for key in ("confidence", "confidence_score", "source_confidence"):
        value = mapping.get(key)
        if isinstance(value, int | float):
            return float(value)
        text = _present_text(value)
        if text:
            return text
    return fallback


def _first_value(mapping: Mapping[str, object], *keys: str) -> object | None:
    for key in keys:
        value = mapping.get(key)
        if _present_text(value):
            return value
    return None


def _first_url_or_path(parts: list[str]) -> str | None:
    for part in parts:
        if _is_linkable_source(part) or "/" in part or "\\" in part:
            return part
    return None


def _is_linkable_source(value: str) -> bool:
    return value.startswith(("http://", "https://", "/"))


def _official_source_row(source_path: str) -> object | None:
    """Render the official source link without exposing a raw URL as text."""

    if not _is_linkable_source(source_path):
        return None
    return Div(
        Span(_ui_label("Official source"), cls="ca-meta-label"),
        A(
            _ui_label("Open official portal"),
            href=source_path,
            target="_blank",
            rel="noopener",
            cls="ca-meta-value ca-meta-link",
        ),
        cls="ca-meta-row",
    )


def _confidence_text(value: float | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, int | float):
        percent = float(value) * 100 if float(value) <= 1 else float(value)
        return f"{percent:.0f}%"
    text = _present_text(value)
    return _humanize_label(text) if text else None


def _humanize_label(value: str | None) -> str:
    text = _present_text(value)
    return text.replace("_", " ").replace("-", " ").title() if text else ""


def _is_bg() -> bool:
    """Return whether the active request language is Bulgarian."""

    return get_lang() == "bg"


def _ui_label(english: str) -> str:
    """Return localized source-card chrome labels."""

    if not _is_bg():
        return english
    labels = {
        "Citation anchor": "Цитат / препратка",
        "Confidence": "Увереност",
        "Corpus version": "Версия на корпуса",
        "Coverage": "Покритие",
        "Effective date": "Дата на действие",
        "Excerpt": "Оригинален текст",
        "Legal disclaimer": "Правна бележка",
        "Legal status": "Правен статус",
        "Legal weight": "Правна тежест",
        "Official source": "Официален източник",
        "Open official portal": "Отвори в официалния портал",
        "Retrieved": "Извлечено на",
        "Source family": "Тип източник",
        "Valid from": "Валидно от",
        "Valid to": "Валидно до",
    }
    return labels.get(english, english)


def _localized_title(title: str) -> str:
    """Localize generic source-card titles while preserving real source names."""

    if not _is_bg():
        return title
    titles = {
        "Citation": "Цитат",
        "Source": "Източник",
    }
    return titles.get(title, title)


def _source_family_label(value: str | None) -> str:
    """Return localized source-family labels for known source types."""

    text = _present_text(value)
    if not text:
        return ""
    if not _is_bg():
        return _humanize_label(text)
    normalized = text.lower().replace("-", "_").replace(" ", "_")
    labels = {
        "bti": "ОТИ",
        "bti_decision": "ОТИ решение",
        "cjeu": "СЕС",
        "ecj": "СЕС",
        "origin_corpus": "Корпус за произход",
        "origin_treaty": "Споразумение за произход",
        "taric_measure": "TARIC мярка",
        "taric_official_measures": "Официални TARIC мерки",
        "ucc": "МКС",
        "valuation": "Митническа стойност",
    }
    return labels.get(normalized, _humanize_label(text))


def _normalize_legal_weight(value: str | None) -> CitationLegalWeight | None:
    text = _present_text(value).lower().replace("-", "_").replace(" ", "_")
    if text in {
        "binding_law",
        "binding_user_bti",
        "official_source",
        "persuasive_precedent",
        "document_evidence",
        "llm_inferred",
        "unknown",
    }:
        return text  # type: ignore[return-value]
    if text in {"official", "official_source", "authoritative"}:
        return "official_source"
    if text in {"binding", "law", "case_law"}:
        return "binding_law"
    if text in {"persuasive", "third_party_bti"}:
        return "persuasive_precedent"
    if text in {"document", "source_document"}:
        return "document_evidence"
    if text in {"llm", "model_inferred"}:
        return "llm_inferred"
    return None


def _legal_weight_for_source(source_family: str | None) -> CitationLegalWeight:
    source = _present_text(source_family).lower().replace("-", "_")
    if any(token in source for token in ("ecb_reference_rate", "taric_official_measures", "official_measures")):
        return "official_source"
    if any(token in source for token in ("ucc", "regulation", "taric_measure", "origin_treaty", "origin_psr")):
        return "binding_law"
    if any(token in source for token in ("cjeu", "ecj", "court")):
        return "binding_law"
    if source in {"own_bti", "binding_user_bti", "user_bti"}:
        return "binding_user_bti"
    if "bti" in source or "precedent" in source:
        return "persuasive_precedent"
    if any(token in source for token in ("document", "invoice", "ocr", "extracted")):
        return "document_evidence"
    if any(token in source for token in ("llm", "model", "similarity", "inferred")):
        return "llm_inferred"
    return "unknown"


def _legal_weight_label(value: CitationLegalWeight) -> str:
    labels: dict[CitationLegalWeight, str] = {
        "binding_law": "Binding Law",
        "binding_user_bti": "Binding User BTI",
        "official_source": "Official Source",
        "persuasive_precedent": "Persuasive Precedent",
        "document_evidence": "Document Evidence",
        "llm_inferred": "LLM-Inferred",
        "unknown": "Unknown Weight",
    }
    if _is_bg():
        bg_labels: dict[CitationLegalWeight, str] = {
            "binding_law": "Обвързващо право",
            "binding_user_bti": "Обвързваща ОТИ за потребителя",
            "official_source": "Официален източник",
            "persuasive_precedent": "Ориентировъчен прецедент",
            "document_evidence": "Документално доказателство",
            "llm_inferred": "Изведено от LLM",
            "unknown": "Неизвестна тежест",
        }
        return bg_labels[value]
    return labels[value]


def _status_label(value: str | None) -> str | None:
    """Localize common citation status values."""

    text = _present_text(value)
    if not text or not _is_bg():
        return text or None
    labels = {
        "binding_on_user": "обвързва потребителя",
        "display_enrichment:case_law": "визуално обогатяване: съдебна практика",
        "display_enrichment:expired": "визуално обогатяване: изтекла ОТИ",
        "display_enrichment:persuasive_only": "визуално обогатяване: ориентировъчна ОТИ",
        "expired": "изтекло",
        "full": "пълно",
        "metadata-only": "само метаданни",
        "missing": "липсва",
        "partial": "частично",
        "persuasive_only": "само ориентировъчно",
        "present": "налично",
        "review_required": "нужен е преглед",
        "unknown": "неизвестно",
    }
    return labels.get(text.lower(), text)


def _legal_weight_tone(value: CitationLegalWeight) -> str:
    if value in {"binding_law", "binding_user_bti", "official_source"}:
        return "success"
    if value in {"persuasive_precedent", "document_evidence"}:
        return "info"
    if value == "llm_inferred":
        return "warning"
    return "neutral"


def _date_text(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return _present_text(value) or None


def _meta_row(label: str, value: object, *, link: bool = False) -> object | None:
    return render_evidence_meta(label, value, link=link)
