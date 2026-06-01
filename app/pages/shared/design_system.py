"""Reusable FastHTML components backed by the Customs design system."""

from collections.abc import Sequence
from typing import Literal

from fasthtml.common import A, Button, Div, I, Li, P, Span, Ul

ToneName = Literal["neutral", "info", "success", "warning", "danger"]
ControlTone = Literal["primary", "secondary", "danger"]


def render_risk_badge(
    label: str,
    tone: ToneName = "neutral",
    *,
    cls: str = "",
) -> object:
    """Render a compact semantic badge using DESIGN.md colors.

    Args:
        label: User-visible badge text.
        tone: Semantic tone mapped to the consolidated CSS token classes.
        cls: Optional additional classes.

    Returns:
        FastHTML span element for the risk/status badge.
    """

    classes = f"ca-risk-badge ca-risk-badge--{tone} {cls}".strip()
    return Span(label, cls=classes)


def render_design_panel(
    *children: object,
    title: str | None = None,
    subtitle: str | None = None,
    actions: Sequence[object] | None = None,
    cls: str = "",
    body_cls: str = "",
) -> object:
    """Render a standard white panel/card shell.

    Args:
        children: Body content for the panel.
        title: Optional section title.
        subtitle: Optional supporting copy below the title.
        actions: Optional header actions rendered on the right.
        cls: Optional classes added to the outer panel.
        body_cls: Optional classes added to the panel body.

    Returns:
        FastHTML div element for the panel.
    """

    header = None
    if title or subtitle or actions:
        header = Div(
            Div(
                Span(title, cls="ca-panel-title") if title else None,
                P(subtitle, cls="ca-panel-subtitle") if subtitle else None,
                cls="ca-panel-heading",
            ),
            Div(*(actions or ()), cls="ca-panel-actions") if actions else None,
            cls="ca-panel-header",
        )

    return Div(
        header,
        Div(*children, cls=f"ca-panel-body {body_cls}".strip()),
        cls=f"ca-panel {cls}".strip(),
    )


def render_evidence_card(
    title: str | object,
    *children: object,
    badge: object | None = None,
    icon_cls: str | None = None,
    meta_rows: Sequence[object] | None = None,
    source_family: str | None = None,
    cls: str = "",
    **attrs: object,
) -> object:
    """Render a reusable evidence card for legal, source, or risk details.

    Args:
        title: Primary card title or a pre-rendered title element.
        children: Body content for the evidence card.
        badge: Optional status/source badge rendered in the header.
        icon_cls: Optional Bootstrap icon class for the header.
        meta_rows: Optional metadata rows or grid cells.
        source_family: Optional stable source family stored as a data attribute.
        cls: Optional additional classes.
        **attrs: Additional FastHTML attributes for the outer card.

    Returns:
        FastHTML div element for the evidence card.
    """

    icon = I(cls=f"bi {icon_cls} ca-evidence-icon") if icon_cls else None
    title_element = (
        Span(title, cls="ca-evidence-title") if isinstance(title, str) else title
    )
    return Div(
        Div(
            Div(
                icon,
                title_element,
                cls="ca-evidence-heading",
            ),
            badge,
            cls="ca-evidence-header",
        ),
        Div(*(meta_rows or ()), cls="ca-evidence-meta-grid") if meta_rows else None,
        *children,
        cls=f"ca-evidence-card {cls}".strip(),
        data_source_family=source_family or "",
        **attrs,
    )


def render_evidence_meta(
    label: str,
    value: object,
    *,
    link: bool = False,
) -> object | None:
    """Render one label/value pair for an evidence card metadata grid.

    Args:
        label: Short metadata label.
        value: Metadata value to display.
        link: Whether link-like values should render as anchors.

    Returns:
        FastHTML metadata row, or None when the value is empty.
    """

    text = _present_text(value)
    if not text:
        return None

    if link and text.startswith(("http://", "https://", "/")):
        value_element = A(
            text,
            href=text,
            target="_blank",
            rel="noopener",
            cls="ca-meta-value ca-meta-link",
        )
    else:
        value_element = Span(text, cls="ca-meta-value")

    return Div(
        Span(label, cls="ca-meta-label"),
        value_element,
        cls="ca-meta-row",
    )


def render_evidence_excerpt(label: str, text: str) -> object | None:
    """Render a bordered excerpt block for an evidence card.

    Args:
        label: Uppercase-style label for the excerpt.
        text: Excerpt text to display.

    Returns:
        FastHTML excerpt block, or None when text is empty.
    """

    cleaned = _present_text(text)
    if not cleaned:
        return None

    return Div(
        Span(label, cls="ca-evidence-excerpt-label"),
        P(cleaned, cls="ca-evidence-excerpt-text"),
        cls="ca-evidence-excerpt",
    )


def render_review_control(
    label: str,
    *,
    tone: ControlTone = "secondary",
    icon_cls: str | None = None,
    cls: str = "",
    **attrs: object,
) -> object:
    """Render a reusable review action button.

    Args:
        label: Button text.
        tone: Visual tone for the review action.
        icon_cls: Optional Bootstrap icon class.
        cls: Optional additional classes.
        **attrs: Additional FastHTML button attributes such as ``hx_post``.

    Returns:
        FastHTML button element.
    """

    icon = I(cls=f"bi {icon_cls}") if icon_cls else None
    return Button(
        icon,
        Span(label),
        type=attrs.pop("type", "button"),
        cls=f"ca-review-control ca-review-control--{tone} {cls}".strip(),
        **attrs,
    )


def render_flush_accordion(
    title: str,
    content_id: str,
    content: object,
    *,
    initially_open: bool = False,
    leading_icon: object | None = None,
    header_padding: Literal["normal", "flush"] = "normal",
) -> object:
    """Render the shared flush accordion used by review/detail panels.

    Args:
        title: Accordion heading text.
        content_id: Stable DOM id for the collapsible content.
        content: FastHTML content for the body.
        initially_open: Whether the accordion starts expanded.
        leading_icon: Optional icon rendered before the title.
        header_padding: Normal panel padding or flush panel padding.

    Returns:
        FastHTML accordion item.
    """

    chevron = "bi-chevron-up" if initially_open else "bi-chevron-down"
    body_style = "" if initially_open else "display:none;"
    toggle_js = (
        f"var b=document.getElementById('{content_id}');"
        f"var i=this.querySelector('i.ca-accordion-chevron');"
        "var item=this.closest('.ca-accordion-item');"
        "if(b.style.display==='none'){"
        "b.style.display='';"
        "i.classList.replace('bi-chevron-down','bi-chevron-up');"
        "if(item)item.classList.add('is-open');"
        "}else{"
        "b.style.display='none';"
        "i.classList.replace('bi-chevron-up','bi-chevron-down');"
        "if(item)item.classList.remove('is-open');"
        "}"
    )
    title_content = Div(
        leading_icon,
        Span(title, cls="ca-accordion-title"),
        cls="ca-accordion-title-wrap",
    )

    return Div(
        Button(
            title_content,
            I(cls=f"bi {chevron} ca-accordion-chevron"),
            type="button",
            onclick=toggle_js,
            cls=(
                "ca-accordion-header "
                f"ca-accordion-header--{header_padding} vibe-accordion-header"
            ),
        ),
        Div(
            content,
            id=content_id,
            cls="ca-accordion-content vibe-accordion-content",
            style=body_style,
        ),
        cls=f"ca-accordion-item vibe-accordion-item{' is-open' if initially_open else ''}",
    )


def render_detail_list(items: Sequence[str]) -> object | None:
    """Render compact supporting details for review and evidence cards.

    Args:
        items: Detail lines to render.

    Returns:
        FastHTML unordered list, or None when no detail lines are present.
    """

    details = [item for item in items if _present_text(item)]
    if not details:
        return None
    return Ul(
        *[Li(detail, cls="ca-detail-list-item") for detail in details],
        cls="ca-detail-list",
    )


def _present_text(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.lower() in {"none", "null", "n/a"} else text
