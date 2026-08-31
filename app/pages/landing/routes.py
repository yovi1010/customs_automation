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
    cta_variant: str = "primary"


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
            cta_variant="outline",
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
            cta_variant="primary",
        ),
    )

    return Div(
        Style(_LANDING_CSS),
        Div(
            Div(
                _hero_section(),
                _trade_direction_toggle(),
                Div(*[_workflow_card(card) for card in workflow_cards], cls="start-work-grid"),
                cls="start-work-session",
                id="start-work-session",
            ),
            _trade_direction_script(),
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


def _trade_direction_toggle() -> object:
    """Render the import/export context toggle."""

    return Div(
        Input(
            type="radio",
            id="trade-import",
            name="trade_direction",
            value="import",
            checked=True,
            cls="start-work-toggle-input",
        ),
        Input(
            type="radio",
            id="trade-export",
            name="trade_direction",
            value="export",
            cls="start-work-toggle-input",
        ),
        Span(cls="start-work-toggle-thumb", aria_hidden="true"),
        Label(
            t("landing.trade_import"),
            fr="trade-import",
            cls="start-work-toggle-option start-work-toggle-import",
        ),
        Label(
            t("landing.trade_export"),
            fr="trade-export",
            cls="start-work-toggle-option start-work-toggle-export",
        ),
        role="radiogroup",
        aria_label=t("landing.trade_direction"),
        cls="start-work-toggle",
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
            Ul(
                *[
                    Li(
                        item,
                        cls="start-work-highlight-item",
                    )
                    for item in card.highlights
                ],
                cls="start-work-highlights",
            ),
            _capability_badges(),
            A(
                Span(card.action),
                _arrow_icon(),
                href=f"{card.href}?trade_direction=import",
                data_base_href=card.href,
                cls=(
                    "start-work-cta start-work-cta-outline"
                    if card.cta_variant == "outline"
                    else "start-work-cta"
                ),
            ),
            cls="start-work-card-body",
        ),
        cls="start-work-card",
    )


def _capability_badges() -> object:
    """Render direction-specific capability badges for one workflow card."""

    return Div(
        Span(t("landing.import_capability_badge"), cls="start-work-capability-badge start-work-import-badge"),
        Span(
            t("landing.export_coming_soon_badge"),
            cls="start-work-capability-badge start-work-export-badge",
        ),
        cls="start-work-capability-row",
    )


def _arrow_icon() -> object:
    """Return an inline right-arrow icon that inherits button text color."""

    return NotStr(
        """<svg aria-hidden="true" class="start-work-arrow-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"></path><path d="m12 5 7 7-7 7"></path></svg>"""
    )


def _trade_direction_script() -> object:
    """Return the client-side state sync for the context toggle."""

    return Script(
        """
(function () {
    function startWorkTradeDirection() {
        var session = document.getElementById('start-work-session');
        if (!session) return;

        var exportToggle = document.getElementById('trade-export');
        var isExport = Boolean(exportToggle && exportToggle.checked);
        var direction = isExport ? 'export' : 'import';
        session.classList.toggle('is-export', isExport);

        session.querySelectorAll('.start-work-cta').forEach(function (cta) {
            var baseHref = cta.getAttribute('data-base-href') || cta.getAttribute('href') || '#';
            try {
                var url = new URL(baseHref, window.location.origin);
                url.searchParams.set('trade_direction', direction);
                cta.setAttribute('href', url.pathname + url.search + url.hash);
            } catch (err) {
                var separator = baseHref.indexOf('?') === -1 ? '?' : '&';
                cta.setAttribute('href', baseHref + separator + 'trade_direction=' + direction);
            }
            if (isExport) {
                cta.setAttribute('aria-disabled', 'true');
                cta.setAttribute('tabindex', '-1');
            } else {
                cta.removeAttribute('aria-disabled');
                cta.removeAttribute('tabindex');
            }
        });
    }

    window.startWorkTradeDirection = startWorkTradeDirection;

    document.addEventListener('change', function (event) {
        if (event.target && event.target.name === 'trade_direction') {
            startWorkTradeDirection();
        }
    });

    document.addEventListener('click', function (event) {
        var session = document.getElementById('start-work-session');
        var target = event.target && event.target.closest ? event.target.closest('.start-work-cta') : null;
        if (session && target && session.classList.contains('is-export')) {
            event.preventDefault();
        }
    });

    document.addEventListener('DOMContentLoaded', startWorkTradeDirection);
    startWorkTradeDirection();
})();
"""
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
    margin: 0 auto 8px auto;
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
.start-work-toggle {
    align-items: center;
    background: #F1F5F9;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    display: grid;
    grid-template-columns: repeat(2, minmax(104px, 1fr));
    margin: 8px auto 32px auto;
    max-width: 280px;
    padding: 4px;
    position: relative;
}
.start-work-toggle-input {
    height: 1px;
    opacity: 0;
    pointer-events: none;
    position: absolute;
    width: 1px;
}
.start-work-toggle-thumb {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    bottom: 4px;
    box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
    left: 4px;
    position: absolute;
    top: 4px;
    transition: transform 0.18s ease;
    width: calc((100% - 8px) / 2);
}
#trade-export:checked ~ .start-work-toggle-thumb {
    transform: translateX(100%);
}
.start-work-toggle-input:focus-visible ~ .start-work-toggle-thumb {
    outline: 2px solid #2563EB;
    outline-offset: 2px;
}
.start-work-toggle-option {
    color: #64748B;
    cursor: pointer;
    font-size: 14px;
    font-weight: 600;
    line-height: 1.2;
    padding: 8px 16px;
    position: relative;
    text-align: center;
    transition: color 0.15s ease;
    z-index: 1;
}
#trade-import:checked ~ .start-work-toggle-import,
#trade-export:checked ~ .start-work-toggle-export {
    color: #0F172A;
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
    height: 100%;
    transition: border-color 0.15s ease, box-shadow 0.15s ease, transform 0.15s ease;
}
.start-work-session.is-export .start-work-card,
.start-work-session:has(#trade-export:checked) .start-work-card {
    opacity: 0.78;
}
.start-work-card:hover {
    border-color: #2563EB;
    box-shadow: 0 4px 8px rgba(15, 23, 42, 0.08);
    transform: translateY(-1px);
}
.start-work-session.is-export .start-work-card:hover,
.start-work-session:has(#trade-export:checked) .start-work-card:hover {
    border-color: #E2E8F0;
    box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
    transform: none;
}
.start-work-card-body {
    display: flex;
    flex-direction: column;
    gap: 0;
    height: 100%;
    min-height: 100%;
    padding: 24px;
}
.start-work-card-head {
    align-items: flex-start;
    display: flex;
    gap: 8px;
}
.start-work-icon {
    align-items: center;
    background: #EFF6FF;
    border-radius: 6px;
    color: #2563EB;
    display: inline-flex;
    flex-shrink: 0;
    font-size: 22px;
    height: 48px;
    justify-content: center;
    width: 48px;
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
    margin: 0 0 16px 0;
}
.start-work-card-description {
    color: #334155;
    font-size: 14px;
    line-height: 1.5;
    margin: 0 0 24px 0;
}
.start-work-highlights {
    color: #64748B;
    display: grid;
    gap: 16px;
    margin: 0 0 32px 0;
    padding: 0;
    list-style: none;
}
.start-work-highlight-item {
    align-items: flex-start;
    display: flex;
    font-size: 14px;
    gap: 8px;
    line-height: 1.5;
}
.start-work-highlight-item::before {
    border-top: 1px solid #CBD5E1;
    content: "";
    flex: 0 0 12px;
    margin-top: 10px;
}
.start-work-capability-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin: 0 0 24px 0;
}
.start-work-capability-badge {
    align-items: center;
    border-radius: 6px;
    display: inline-flex;
    font-size: 12px;
    font-weight: 600;
    line-height: 1.2;
    padding: 4px 8px;
}
.start-work-import-badge {
    background: #EFF6FF;
    border: 1px solid #BFDBFE;
    color: #2563EB;
}
.start-work-export-badge {
    background: #FEF9C3;
    border: 1px solid #FDE68A;
    color: #854D0E;
    display: none;
}
.start-work-session.is-export .start-work-import-badge,
.start-work-session:has(#trade-export:checked) .start-work-import-badge {
    display: none;
}
.start-work-session.is-export .start-work-export-badge,
.start-work-session:has(#trade-export:checked) .start-work-export-badge {
    display: inline-flex;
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
    min-height: 40px;
    padding: 8px 16px;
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
.start-work-cta-outline {
    background: #FFFFFF;
    border-color: #2563EB;
    color: #2563EB;
}
.start-work-cta-outline:hover {
    background: #EFF6FF;
    border-color: #1D4ED8;
    color: #1D4ED8;
}
.start-work-session.is-export .start-work-cta,
.start-work-session:has(#trade-export:checked) .start-work-cta {
    background: #94A3B8;
    border-color: #94A3B8;
    color: #FFFFFF;
    cursor: not-allowed;
    pointer-events: none;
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
    .start-work-hero {
        padding: 24px 0 0 0;
    }
    .start-work-card-body {
        padding: 24px 16px;
    }
    .start-work-card-head {
        gap: 8px;
    }
    .start-work-icon {
        font-size: 22px;
    }
}
"""
