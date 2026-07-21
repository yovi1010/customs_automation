"""Desktop browser regressions for invoice source-row disclosures."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fasthtml.core import to_xml
from playwright.sync_api import Browser, Error, sync_playwright

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import OcrTextPanel
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
)

ROOT_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def chromium_browser() -> Iterator[Browser]:
    """Yield the installed Chromium runtime without accessing the network."""

    original_policy = asyncio.get_event_loop_policy()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    try:
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(headless=True)
            except Error as exc:
                pytest.skip(f"Playwright Chromium is unavailable: {exc}")
            yield browser
            browser.close()
    finally:
        asyncio.set_event_loop_policy(original_policy)


def _review_fragment(role: DocumentRole) -> str:
    """Render two synthetic goods rows for a primary or supporting document."""

    is_primary = role is DocumentRole.PRIMARY_GOODS_INVOICE
    document_type = DocumentType.COMMERCIAL_INVOICE
    filename = "invoice.pdf" if is_primary else "supporting-invoice.pdf"
    set_lang("en")
    bundle = DocumentBundle(
        bundle_id=f"source-disclosure-{role.value}",
        primary_goods_document=filename if is_primary else None,
        documents=[
            DocumentRecord(
                filename=filename,
                document_type=document_type,
                role=role,
                confidence=0.95,
            )
        ],
        goods_candidates=[
            GoodsLineCandidate(
                description="Synthetic goods row one",
                quantity=1,
                unit="kg",
                value=10,
                currency="EUR",
                source_document_type=document_type,
            ),
            GoodsLineCandidate(
                description="Synthetic goods row two",
                quantity=2,
                unit="kg",
                value=20,
                currency="EUR",
                source_document_type=document_type,
            ),
        ],
    )
    return to_xml(
        OcrTextPanel(
            "GOODS ROW ONE\nGOODS ROW TWO",
            filename=filename,
            file_id=1,
            evidence_bundle=bundle,
            file_is_primary=is_primary,
        )
    )


@pytest.mark.parametrize(
    "role",
    [
        DocumentRole.PRIMARY_GOODS_INVOICE,
        DocumentRole.SUPPORTING_GOODS_DETAIL,
    ],
)
def test_source_disclosure_owns_pointer_and_keyboard_hit_area(
    chromium_browser: Browser,
    role: DocumentRole,
) -> None:
    """Pointer, Enter, and Space toggle only the selected source row."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    page = chromium_browser.new_page(viewport={"width": 1280, "height": 720})
    try:
        page.set_content(f"<style>{css}</style>{_review_fragment(role)}")
        toggles = page.locator("[data-toggle-goods-source]")
        assert toggles.count() == 2
        first = toggles.nth(0)
        second = toggles.nth(1)

        hit_target_is_control = first.evaluate(
            """button => {
                const rect = button.getBoundingClientRect();
                const target = document.elementFromPoint(
                    rect.left + rect.width / 2,
                    rect.top + rect.height / 2
                );
                return Boolean(target && target.closest('[data-toggle-goods-source]') === button);
            }"""
        )
        assert hit_target_is_control is True
        assert first.evaluate("button => getComputedStyle(button).pointerEvents") == "auto"
        assert int(first.evaluate("button => getComputedStyle(button).zIndex")) >= 1

        first.click()
        assert first.get_attribute("aria-expanded") == "true"
        assert second.get_attribute("aria-expanded") == "false"
        assert page.locator(".vibe-doc-line-source-detail").nth(0).is_visible()

        first.click()
        assert first.get_attribute("aria-expanded") == "false"
        first.focus()
        assert first.evaluate("button => document.activeElement === button") is True
        assert first.evaluate("button => getComputedStyle(button).outlineStyle") != "none"

        first.press("Enter")
        assert first.get_attribute("aria-expanded") == "true"
        assert second.get_attribute("aria-expanded") == "false"
        first.press("Space")
        assert first.get_attribute("aria-expanded") == "false"
        assert second.get_attribute("aria-expanded") == "false"
    finally:
        page.close()
