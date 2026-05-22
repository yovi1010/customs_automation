"""Shared source citation card contract and FastHTML renderer."""

from collections.abc import Mapping

from fasthtml.common import A, Div, I, P, Span
from pydantic import BaseModel, ConfigDict, Field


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

    source_family = (
        _first_text(mapping, "source_family", "source_type", "family", "type")
        or default_source_family
    )
    title = (
        _first_text(mapping, "title", "label", "source", "document", "name")
        or default_title
    )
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
        coverage_status=(
            _first_text(mapping, "coverage_status", "coverage", "status")
            or coverage_status
        ),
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

    source_label = _humanize_label(citation.source_family)
    confidence_text = _confidence_text(citation.confidence)
    title = _present_text(citation.title) or "Source"
    source_path = _present_text(citation.official_url_or_path)
    title_element = (
        A(
            title,
            href=source_path,
            target="_blank",
            rel="noopener",
            style="color:#0F172A; font-weight:600; text-decoration:none;",
        )
        if _is_linkable_source(source_path)
        else Span(title, style="color:#0F172A; font-weight:600;")
    )

    meta_rows = [
        _meta_row("Source family", source_label),
        _meta_row("Citation anchor", citation.citation_anchor),
        _meta_row("Effective date", citation.effective_date),
        _meta_row("Coverage", citation.coverage_status),
        _meta_row("Confidence", confidence_text),
        _meta_row("Official source", citation.official_url_or_path, link=True),
    ]
    visible_meta_rows = [row for row in meta_rows if row is not None]

    return Div(
        Div(
            Div(
                I(
                    cls=f"bi {icon_cls}",
                    style=(
                        "color:#64748B; font-size:14px; margin-top:2px; "
                        "flex-shrink:0;"
                    ),
                ),
                Div(
                    title_element,
                    Div(
                        Span(
                            source_label,
                            style=(
                                "font-size:11px; font-weight:700; color:#1E40AF; "
                                "background:#EFF6FF; border:1px solid #BFDBFE; "
                                "border-radius:999px; padding:2px 8px;"
                            ),
                        ),
                        style="margin-top:8px;",
                    ),
                    style="min-width:0;",
                ),
                style="display:flex; gap:8px; align-items:flex-start;",
            ),
            style="display:flex; justify-content:space-between; gap:16px;",
        ),
        Div(
            *visible_meta_rows,
            style=(
                "display:grid; grid-template-columns:repeat(auto-fit, "
                "minmax(144px, 1fr)); gap:8px 16px; margin-top:16px;"
            ),
        )
        if visible_meta_rows
        else None,
        Div(
            Div(
                "Excerpt",
                style=(
                    "font-size:11px; font-weight:700; color:#64748B; "
                    "text-transform:uppercase; letter-spacing:0.025em; "
                    "margin-bottom:4px;"
                ),
            ),
            P(
                citation.excerpt,
                style="font-size:13px; color:#334155; margin:0; line-height:1.5;",
            ),
            style=(
                "background:#F8FAFC; border:1px solid #E2E8F0; "
                "border-radius:6px; padding:8px; margin-top:16px;"
            ),
        )
        if _present_text(citation.excerpt)
        else None,
        cls="source-citation-card",
        data_source_family=citation.source_family,
        data_coverage_status=citation.coverage_status or "",
        style=(
            "background:#FFFFFF; border:1px solid #E2E8F0; border-radius:8px; "
            "padding:16px; box-shadow:0 1px 2px 0 rgba(0,0,0,0.05); "
            "margin-bottom:8px;"
        ),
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


def _first_url_or_path(parts: list[str]) -> str | None:
    for part in parts:
        if _is_linkable_source(part) or "/" in part or "\\" in part:
            return part
    return None


def _is_linkable_source(value: str) -> bool:
    return value.startswith(("http://", "https://", "/"))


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


def _meta_row(label: str, value: object, *, link: bool = False) -> object | None:
    text = _present_text(value)
    if not text:
        return None

    if link and _is_linkable_source(text):
        value_element = A(
            text,
            href=text,
            target="_blank",
            rel="noopener",
            style="font-size:12px; color:#2563EB; overflow-wrap:anywhere;",
        )
    else:
        value_element = Span(
            text,
            style="font-size:12px; color:#334155; overflow-wrap:anywhere;",
        )

    return Div(
        Div(
            label,
            style=(
                "font-size:11px; font-weight:700; color:#64748B; "
                "text-transform:uppercase; letter-spacing:0.025em;"
            ),
        ),
        value_element,
        style="min-width:0;",
    )
