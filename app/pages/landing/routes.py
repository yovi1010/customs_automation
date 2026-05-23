"""Focused workflow landing page for Customs Assistant."""

from __future__ import annotations

from dataclasses import dataclass

from fasthtml.common import *

from app.i18n import t


@dataclass(frozen=True)
class WorkflowCard:
    """Configuration for one landing-page workflow card.

    Args:
        title: Primary workflow title.
        description: Supporting summary for the workflow.
        highlights: Short workflow bullets.
        action: Primary call-to-action label.
        href: Destination route.
        icon: Bootstrap icon class suffix.
        tone: Visual tone modifier for the icon badge.
    Returns:
        None.

    Raises:
        None.
    """

    title: str
    description: str
    highlights: tuple[str, ...]
    action: str
    href: str
    icon: str
    tone: str


def render_landing() -> object:
    """Render the focused workflow selection landing page.

    Returns:
        A FastHTML element tree for the landing experience.

    Raises:
        None.
    """

    workflow_cards = (
        WorkflowCard(
            title=t("landing.chat_title"),
            description=t("landing.chat_description"),
            highlights=(
                t("landing.chat_highlight_1"),
                t("landing.chat_highlight_2"),
                t("landing.chat_highlight_3"),
            ),
            action=t("landing.chat_action"),
            href="/chat",
            icon="chat-square-dots",
            tone="blue",
        ),
        WorkflowCard(
            title=t("landing.batch_title"),
            description=t("landing.batch_description"),
            highlights=(
                t("landing.batch_highlight_1"),
                t("landing.batch_highlight_2"),
                t("landing.batch_highlight_3"),
            ),
            action=t("landing.batch_action"),
            href="/batch",
            icon="file-earmark-spreadsheet",
            tone="success",
        ),
    )

    return Div(
        Style(_LANDING_CSS),
        Div(
            _hero_section(),
            Div(*[_workflow_card(card) for card in workflow_cards], cls="start-work-grid"),
            _limitations_notice(),
            cls="start-work-shell",
        ),
        cls="start-work-page",
        id="landing-page",
    )


def _hero_section() -> object:
    """Render the workflow chooser hero copy."""

    return Section(
        H1(t("landing.choose_title"), cls="start-work-title"),
        cls="start-work-hero",
    )


def _workflow_card(card: WorkflowCard) -> object:
    """Render one workflow entry card."""

    return Div(
        Div(
            Div(
                Div(I(cls=f"bi bi-{card.icon}"), cls=f"start-work-icon {card.tone}"),
                H2(card.title, cls="start-work-card-title"),
                cls="start-work-card-head",
            ),
            P(card.description, cls="start-work-card-description"),
            Div(
                *[
                    Div(
                        Span("", cls="start-work-bullet", aria_hidden="true"),
                        Span(item),
                        cls="start-work-highlight-item",
                    )
                    for item in card.highlights
                ],
                cls="start-work-highlights",
            ),
            A(
                Span(card.action),
                _arrow_icon(),
                href=card.href,
                cls="start-work-cta",
            ),
            cls="start-work-card-body",
        ),
        cls="start-work-card",
    )


def _limitations_notice() -> object:
    """Render the import-scope limitations notice."""

    return Div(
        Div(
            I(
                cls="bi bi-info-circle",
                style="color:#64748B;font-size:16px;margin-right:8px;flex-shrink:0;",
            ),
            Span(
                t("landing.system_limitations_note"),
                style="font-size:14px;color:#64748B;line-height:1.5;",
            ),
            cls="d-flex align-items-center justify-content-center",
        ),
        cls="start-work-limitations",
    )


def _arrow_icon() -> object:
    """Return an inline right-arrow icon that inherits button text color."""

    return NotStr(
        """<svg aria-hidden="true" class="start-work-arrow-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"></path><path d="m12 5 7 7-7 7"></path></svg>"""
    )


_LANDING_CSS = """
.start-work-page {
    background: #F8FAFC;
    color: #0F172A;
    font-family: Inter, Segoe UI, Roboto, sans-serif;
    min-height: calc(100vh - 56px);
    padding: 48px 24px 32px;
}
.start-work-shell {
    max-width: 1280px;
    margin: 0 auto;
}
.start-work-card {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
}
.start-work-hero {
    margin: 0 auto 40px auto;
    max-width: 880px;
    padding: 16px 0 0 0;
    text-align: center;
}
.start-work-title {
    color: #0F172A;
    font-size: 24px;
    font-weight: 700;
    letter-spacing: -0.01em;
    line-height: 1.2;
    margin: 0;
}
.start-work-grid {
    display: grid;
    gap: 32px;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    margin: 0 auto 32px auto;
    max-width: 960px;
}
.start-work-card {
    min-height: 100%;
    transition: border-color 0.15s ease, box-shadow 0.15s ease, transform 0.15s ease;
}
.start-work-card:hover {
    border-color: #2563EB;
    box-shadow: 0 4px 8px rgba(15, 23, 42, 0.08);
    transform: translateY(-1px);
}
.start-work-card-body {
    display: flex;
    flex-direction: column;
    gap: 24px;
    min-height: 100%;
    padding: 24px;
}
.start-work-card-head {
    align-items: center;
    display: flex;
    gap: 8px;
}
.start-work-icon {
    align-items: center;
    display: inline-flex;
    flex-shrink: 0;
    font-size: 24px;
    height: auto;
    justify-content: center;
    width: auto;
    color: #2563EB;
}
.start-work-icon.blue {
    color: #2563EB;
}
.start-work-icon.success {
    color: #2563EB;
}
.start-work-icon.operations {
    color: #2563EB;
}
.start-work-card-title {
    color: #0F172A;
    font-size: 16px;
    font-weight: 700;
    letter-spacing: -0.01em;
    line-height: 1.2;
    margin: 0;
}
.start-work-card-description {
    color: #334155;
    font-size: 14px;
    line-height: 1.5;
    margin: 0;
}
.start-work-highlights {
    color: #334155;
    display: grid;
    gap: 16px;
    margin: 0;
    padding: 0;
}
.start-work-highlight-item {
    align-items: center;
    display: flex;
    gap: 12px;
    font-size: 14px;
    line-height: 1.5;
    padding-left: 0;
    position: relative;
}
.start-work-bullet {
    background: #64748B;
    border-radius: 999px;
    display: inline-flex;
    flex-shrink: 0;
    height: 6px;
    margin-left: -18px;
    opacity: 0.75;
    width: 6px;
}
.start-work-cta {
    align-items: center;
    background: #2563EB;
    border: 1px solid #2563EB;
    border-radius: 6px;
    color: #FFFFFF;
    display: inline-flex;
    font-size: 14px;
    font-weight: 700;
    gap: 8px;
    min-height: 44px;
    padding: 10px 20px;
    text-decoration: none;
    transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}
.start-work-cta {
    width: fit-content;
}
.start-work-arrow-icon {
    display: inline-block;
    flex-shrink: 0;
    height: 16px;
    width: 16px;
}
.start-work-cta {
    margin-top: auto;
}
.start-work-cta:hover {
    background: #1D4ED8;
    border-color: #1D4ED8;
    color: #FFFFFF;
}
.start-work-limitations {
    background: transparent;
    border: none;
    box-shadow: none;
    margin-top: 16px;
    padding: 0;
    text-align: center;
}
@media (max-width: 992px) {
    .start-work-grid {
        grid-template-columns: 1fr;
        max-width: 560px;
    }
}
@media (max-width: 640px) {
    .start-work-page {
        padding: 24px 16px;
    }
    .start-work-hero,
    .start-work-card-body {
        padding: 24px 16px;
    }
    .start-work-card-head {
        gap: 8px;
    }
    .start-work-icon {
        font-size: 24px;
    }
}
"""
