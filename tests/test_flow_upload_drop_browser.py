"""Offline upload acceptance using the locally cached, pinned HTMX asset."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
from fasthtml.core import to_xml

from app.pages.batch_flow.upload import render_flow_upload_page


@pytest.mark.skipif(not os.environ.get("CUSTOMS_TEST_HTMX_PATH"), reason="Requires local HTMX 2.0.7 and Edge")
@pytest.mark.parametrize("mode", ["drop", "picker", "native_drop"])
@pytest.mark.parametrize("swapped", [False, True])
def test_drop_uploads_multiple_files_and_updates_list(
    mode: str,
    swapped: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Both inputs send real multipart files without relying on native submission."""
    from playwright.sync_api import Request, Route, expect, sync_playwright

    if sys.platform == "win32":
        monkeypatch.setattr(asyncio, "new_event_loop", asyncio.ProactorEventLoop)
    htmx = Path(os.environ["CUSTOMS_TEST_HTMX_PATH"]).read_text(encoding="utf-8")
    fragment = to_xml(render_flow_upload_page([]))
    drop_guard = Path("app/assets/prevent_drop.js").read_text()
    requests: list[Request] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()

        def serve(route: Route) -> None:
            request = route.request
            if request.method == "POST":
                requests.append(request)
                route.fulfill(content_type="text/html", body='<div id="flow-file-list">Uploaded two files</div>')
            elif request.url.endswith("/fragment"):
                route.fulfill(content_type="text/html", body=fragment)
            elif request.url.endswith("/htmx.js"):
                route.fulfill(content_type="application/javascript", body=htmx)
            else:
                body = (
                    '<button hx-get="/fragment" hx-target="#mount">Open upload</button><div id="mount"></div>'
                    if swapped
                    else fragment
                )
                route.fulfill(
                    content_type="text/html",
                    body='<html><head><meta charset="utf-8"><script src="/htmx.js"></script><script>'
                    + drop_guard
                    + "</script></head><body>"
                    + body
                    + "</body></html>",
                )

        page.route("**/*", serve)
        page.goto("http://upload.test/")
        if swapped:
            page.get_by_role("button", name="Open upload").click()
        expect(page.locator(".flow-drop")).to_be_visible()
        page.evaluate("document.querySelector('#flow-file-input').form.requestSubmit = () => {}")
        if mode == "native_drop":
            files = []
            for name, content in (("invoice.pdf", b"synthetic invoice"), ("packing.pdf", b"synthetic packing")):
                path = tmp_path / name
                path.write_bytes(content)
                files.append(str(path))
            box = page.locator(".flow-drop").bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            assert page.evaluate("([x,y]) => document.elementFromPoint(x,y).id", [x, y]) == "flow-file-input"
            cdp = page.context.new_cdp_session(page)
            for event_type in ("dragEnter", "dragOver", "drop"):
                cdp.send(
                    "Input.dispatchDragEvent",
                    {
                        "type": event_type,
                        "x": x,
                        "y": y,
                        "data": {"items": [], "files": files, "dragOperationsMask": 1},
                    },
                )
        elif mode == "drop":
            page.locator(".flow-drop").evaluate("""zone => {
                const data = new DataTransfer();
                data.items.add(new File(['synthetic invoice'], 'invoice.pdf', {type:'application/pdf'}));
                data.items.add(new File(['synthetic packing'], 'packing.pdf', {type:'application/pdf'}));
                zone.dispatchEvent(new DragEvent('drop', {bubbles:true, cancelable:true, dataTransfer:data}));
            }""")
        else:
            page.locator("#flow-file-input").set_input_files(
                [
                    {"name": "invoice.pdf", "mimeType": "application/pdf", "buffer": b"synthetic invoice"},
                    {"name": "packing.pdf", "mimeType": "application/pdf", "buffer": b"synthetic packing"},
                ]
            )
        expect(page.locator("#flow-file-list")).to_have_text("Uploaded two files")
        assert len(requests) == 1
        payload = requests[0].post_data_buffer
        assert b"invoice.pdf" in payload and b"packing.pdf" in payload
        if mode == "native_drop":
            # CDP request.postData omits file-backed parts; read the accepted
            # native File objects to verify their content, not empty placeholders.
            assert page.locator("#flow-file-input").evaluate(
                "async input => Promise.all([...input.files].map(f => f.text()))"
            ) == ["synthetic invoice", "synthetic packing"]
        else:
            assert b"synthetic invoice" in payload and b"synthetic packing" in payload
        assert "multipart/form-data" in requests[0].headers["content-type"]
        browser.close()


@pytest.mark.skipif(not os.environ.get("CUSTOMS_TEST_HTMX_PATH"), reason="Requires local HTMX 2.0.7 and Edge")
@pytest.mark.parametrize("dismiss", ["Escape", "backdrop"])
def test_preview_dismisses_during_polling_without_blocking_page(dismiss: str, monkeypatch) -> None:
    from types import SimpleNamespace

    from fasthtml.common import Div
    from playwright.sync_api import expect, sync_playwright

    from app.pages.batch_flow.draft import render_closed_sheet, render_taric_sheet
    from app.pages.batch_flow.scan import render_document_preview
    from app.pages.batch_flow.ui import flow_styles

    if sys.platform == "win32":
        monkeypatch.setattr(asyncio, "new_event_loop", asyncio.ProactorEventLoop)
    htmx = Path(os.environ["CUSTOMS_TEST_HTMX_PATH"]).read_text(encoding="utf-8")
    style = to_xml(Div(flow_styles()))
    preview = to_xml(render_document_preview(1, "synthetic.pdf", "application/pdf"))
    polls = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()

        def serve(route):
            url = route.request.url
            if url.endswith("htmx.js"):
                route.fulfill(content_type="application/javascript", body=htmx)
            elif url.endswith("/preview"):
                route.fulfill(content_type="text/html", body=preview)
            elif url.endswith("/poll"):
                polls.append(url)
                route.fulfill(content_type="text/html", body=f'<div id="flow-scan-panel">Processing {len(polls)}</div>')
            elif url.endswith("/sheet"):
                route.fulfill(
                    content_type="text/html",
                    body=to_xml(render_taric_sheet("job", SimpleNamespace(line_number=1, taric_code="3901200000"))),
                )
            elif url.endswith("/sheet/close"):
                route.fulfill(content_type="text/html", body=to_xml(render_closed_sheet()))
            elif "/stream" in url:
                route.fulfill(content_type="text/html", body="Synthetic document viewer")
            else:
                route.fulfill(
                    content_type="text/html",
                    body='<html><head><script src="/htmx.js"></script></head><body>'
                    + style
                    + '<div hx-get="/poll" hx-trigger="every 0.1s" hx-target="#flow-scan-panel" hx-swap="outerHTML"></div><div id="flow-scan-panel">Processing</div>'
                    + '<button hx-get="/preview" hx-target="#flow-modal">Preview</button><button id="continue" onclick="this.textContent=\'Continued\'">Continue</button>'
                    + '<button hx-get="/sheet" hx-target="#flow-sheet" hx-swap="outerHTML">Tariff</button><div id="flow-modal"></div><div id="flow-sheet"></div></body></html>',
                )

        page.route("**/*", serve)
        page.goto("http://preview.test/")
        page.get_by_role("button", name="Preview", exact=True).click()
        expect(page.locator(".flow-preview-back")).to_be_visible()
        page.wait_for_function("Number(document.querySelector('#flow-scan-panel').textContent.split(' ')[1]) >= 2")
        if dismiss == "Escape":
            page.keyboard.press("Escape")
        else:
            page.locator(".flow-preview-back").click(position={"x": 2, "y": 2})
        expect(page.locator(".flow-preview-back")).to_have_count(0)
        page.locator("#continue").click()
        expect(page.locator("#continue")).to_have_text("Continued")
        page.get_by_role("button", name="Tariff", exact=True).click()
        expect(page.locator("#flow-sheet.is-open")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#flow-sheet.is-open")).to_have_count(0)
        assert len(polls) >= 2
        browser.close()
