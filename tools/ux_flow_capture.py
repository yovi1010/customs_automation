#!/usr/bin/env python
"""Automate end-to-end UX flow screenshots for the Customs Assistant UI.

This tool drives the local FastHTML app with Playwright, walks through the
primary chat and batch/OCR workflows, and captures both full-page screenshots
and scroll-segment screenshots for overflowing panels.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, Field, ValidationError, field_validator

try:
    from playwright.async_api import (
        Browser,
        Error as PlaywrightError,
        Locator,
        Page,
        TimeoutError as PlaywrightTimeoutError,
        async_playwright,
    )
except ImportError as exc:  # pragma: no cover - exercised manually
    raise SystemExit(
        "Playwright is not installed. Run `pip install -e .[dev]` and "
        "`python -m playwright install chromium` first."
    ) from exc


LOGGER = logging.getLogger("ux_flow_capture")
ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST_PATH = ROOT_DIR / "verification" / "ux_flow_manifest.json"
DEFAULT_OUTPUT_ROOT = ROOT_DIR / "verification" / "ux_captures"


def slugify(value: str) -> str:
    """Return a filesystem-safe slug.

    Args:
        value: Raw label.

    Returns:
        Lower-case slug with dashes.
    """

    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "capture"


def build_scroll_offsets(
    scroll_height: int,
    client_height: int,
    overlap_ratio: float = 0.18,
) -> list[int]:
    """Return stable scroll offsets for segmented screenshots.

    Args:
        scroll_height: Total scrollable height.
        client_height: Visible viewport height of the container.
        overlap_ratio: Intentional overlap ratio between segments.

    Returns:
        Ordered list of top offsets to capture.
    """

    if scroll_height <= 0 or client_height <= 0:
        return [0]
    if scroll_height <= client_height:
        return [0]

    overlap = max(int(client_height * overlap_ratio), 1)
    step = max(client_height - overlap, 1)
    offsets: list[int] = []
    current = 0
    max_top = max(scroll_height - client_height, 0)
    while current < max_top:
        offsets.append(current)
        current += step
    if not offsets or offsets[-1] != max_top:
        offsets.append(max_top)
    return offsets


class ViewportSpec(BaseModel):
    """Viewport preset used for a capture run."""

    name: str
    width: int
    height: int
    is_mobile: bool = False


class ServerConfig(BaseModel):
    """Configuration for optionally starting the local app server."""

    auto_start: bool = True
    host: str = "127.0.0.1"
    port: int = 5001
    mock_llm: bool = True
    startup_timeout_seconds: int = 90


class ScrollTarget(BaseModel):
    """Scrollable selector that should be captured in segments."""

    selector: str
    label: str


class ChatScenario(BaseModel):
    """Definition of a multi-step chat workflow capture."""

    name: str
    route: str = "/chat"
    classification_prompt: str
    origin_prompt: str
    valuation_prompt: str
    wait_for_taric_selector: str = "[data-taric-code]"
    scroll_targets: list[ScrollTarget] = Field(default_factory=list)


class BatchScenario(BaseModel):
    """Definition of a batch/OCR workflow capture."""

    name: str
    route: str = "/batch"
    upload_files: list[str]
    scroll_targets: list[ScrollTarget] = Field(default_factory=list)

    @field_validator("upload_files")
    @classmethod
    def validate_upload_files(cls, value: list[str]) -> list[str]:
        """Require at least one upload fixture.

        Args:
            value: Candidate upload file paths.

        Returns:
            Validated file path list.

        Raises:
            ValueError: If no files are provided.
        """

        if not value:
            raise ValueError("batch scenario requires at least one upload file")
        return value


class FlowManifest(BaseModel):
    """Typed manifest for repeatable UX flow capture."""

    base_url: str
    server: ServerConfig = Field(default_factory=ServerConfig)
    output_root: str = str(DEFAULT_OUTPUT_ROOT)
    viewports: list[ViewportSpec]
    chat_scenarios: list[ChatScenario]
    batch_scenarios: list[BatchScenario]

    @classmethod
    def load(cls, path: Path) -> Self:
        """Load a manifest from JSON.

        Args:
            path: Manifest file path.

        Returns:
            Parsed manifest model.
        """

        return cls.model_validate_json(path.read_text(encoding="utf-8"))


def default_manifest() -> FlowManifest:
    """Return the repo-default capture manifest.

    Returns:
        Default manifest tailored to this app.
    """

    return FlowManifest(
        base_url="http://127.0.0.1:5001",
        viewports=[
            ViewportSpec(name="desktop", width=1600, height=1400, is_mobile=False),
            ViewportSpec(name="mobile", width=430, height=932, is_mobile=True),
        ],
        chat_scenarios=[
            ChatScenario(
                name="chat-classification-origin-valuation",
                classification_prompt=(
                    "Classify a portable laptop computer with CPU, display, keyboard, "
                    "SSD, Wi-Fi, and lithium battery installed."
                ),
                origin_prompt=(
                    "Import into Bulgaria from Vietnam. Final assembly and testing in "
                    "Vietnam, memory modules from South Korea, EU-origin firmware licence. "
                    "Check preferential origin and show any evidence gaps."
                ),
                valuation_prompt=(
                    "Invoice value 18000 EUR, Incoterm FCA. Explain the customs value, "
                    "the duty logic, and whether freight or insurance still need to be added."
                ),
                scroll_targets=[
                    ScrollTarget(selector="#chat-area", label="chat-area"),
                    ScrollTarget(selector="#results-panel", label="results-panel"),
                ],
            )
        ],
        batch_scenarios=[
            BatchScenario(
                name="batch-ocr-review",
                upload_files=[
                    str(ROOT_DIR / "data" / "demo" / "wine_chile_red.pdf"),
                    str(ROOT_DIR / "data" / "demo" / "beef_brazil_frozen.pdf"),
                ],
                scroll_targets=[
                    ScrollTarget(selector="#verification-left", label="verification-left"),
                    ScrollTarget(selector="#structured-view", label="ocr-structured-view"),
                    ScrollTarget(selector="#review-ag-grid", label="review-grid"),
                    ScrollTarget(selector="#detail-panel-container", label="detail-panel"),
                ],
            )
        ],
    )


@dataclass(frozen=True)
class CaptureArtifact:
    """Recorded screenshot artifact metadata."""

    flow: str
    viewport: str
    step: str
    path: str
    kind: Literal["page", "scroll"]
    selector: str | None = None


class ServerProcess:
    """Manage the optional local FastHTML server subprocess."""

    def __init__(self, manifest: FlowManifest) -> None:
        self._manifest = manifest
        self._process: asyncio.subprocess.Process | None = None

    async def __aenter__(self) -> "ServerProcess":
        if not self._manifest.server.auto_start:
            return self

        if await is_server_reachable(self._manifest.base_url):
            LOGGER.info("Using existing server at %s", self._manifest.base_url)
            return self

        env = os.environ.copy()
        env["PORT"] = str(self._manifest.server.port)
        if self._manifest.server.mock_llm:
            env["CUSTOMS_USE_MOCK_LLM"] = "true"
        LOGGER.info("Starting local app server on %s", self._manifest.base_url)
        self._process = await asyncio.create_subprocess_exec(
            sys.executable,
            "app/main.py",
            cwd=str(ROOT_DIR),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await wait_for_server(
            self._manifest.base_url,
            timeout_seconds=self._manifest.server.startup_timeout_seconds,
        )
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._process is None:
            return
        if self._process.returncode is None:
            self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), timeout=10)
            except asyncio.TimeoutError:
                self._process.kill()
                await self._process.wait()


async def is_server_reachable(base_url: str) -> bool:
    """Return whether the target server responds.

    Args:
        base_url: App base URL.

    Returns:
        True when the server responds successfully.
    """

    try:
        await asyncio.to_thread(fetch_status_code, base_url)
    except (OSError, urllib.error.URLError):
        return False
    return True


def fetch_status_code(url: str) -> int:
    """Fetch an HTTP status code using stdlib urllib.

    Args:
        url: Target URL.

    Returns:
        HTTP status code.
    """

    with urllib.request.urlopen(url, timeout=3) as response:
        return int(response.status)


async def wait_for_server(base_url: str, timeout_seconds: int) -> None:
    """Wait for the app server to accept requests.

    Args:
        base_url: Server base URL.
        timeout_seconds: Maximum wait time.

    Raises:
        TimeoutError: If the server never becomes reachable.
    """

    deadline = asyncio.get_event_loop().time() + timeout_seconds
    while asyncio.get_event_loop().time() < deadline:
        if await is_server_reachable(base_url):
            return
        await asyncio.sleep(1)
    raise TimeoutError(f"Timed out waiting for server at {base_url}")


class FlowCaptureRunner:
    """Drive the app and record workflow screenshots."""

    def __init__(
        self,
        manifest: FlowManifest,
        output_dir: Path,
        headless: bool,
        selected_flows: set[str] | None = None,
    ) -> None:
        self._manifest = manifest
        self._output_dir = output_dir
        self._headless = headless
        self._selected_flows = selected_flows or set()
        self._artifacts: list[CaptureArtifact] = []

    async def run(self) -> None:
        """Execute every configured capture flow."""

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=self._headless)
            try:
                for viewport in self._manifest.viewports:
                    await self._run_viewport(browser, viewport)
            finally:
                await browser.close()
        self._write_summary()

    async def _run_viewport(self, browser: Browser, viewport: ViewportSpec) -> None:
        """Run all flows in one viewport.

        Args:
            browser: Active Playwright browser.
            viewport: Viewport preset.
        """

        LOGGER.info("Running flows in %s viewport (%sx%s)", viewport.name, viewport.width, viewport.height)
        context = await browser.new_context(
            viewport={"width": viewport.width, "height": viewport.height},
            is_mobile=viewport.is_mobile,
        )
        try:
            page = await context.new_page()
            for scenario in self._manifest.chat_scenarios:
                if self._should_run(scenario.name):
                    await self._run_chat_scenario(page, viewport, scenario)
            for scenario in self._manifest.batch_scenarios:
                if self._should_run(scenario.name):
                    await self._run_batch_scenario(page, viewport, scenario)
        finally:
            await context.close()

    def _should_run(self, flow_name: str) -> bool:
        """Return whether a named flow should run."""

        return not self._selected_flows or flow_name in self._selected_flows

    async def _reset_session(self, page: Page) -> None:
        """Reset the app session for a clean flow run.

        Args:
            page: Current browser page.
        """

        await page.request.post(f"{self._manifest.base_url}/session/clear")
        await page.wait_for_timeout(300)

    async def _run_chat_scenario(
        self,
        page: Page,
        viewport: ViewportSpec,
        scenario: ChatScenario,
    ) -> None:
        """Capture the full chat journey.

        Args:
            page: Current browser page.
            viewport: Viewport preset.
            scenario: Chat scenario definition.
        """

        flow_slug = slugify(scenario.name)
        await self._reset_session(page)
        await page.goto(f"{self._manifest.base_url}{scenario.route}", wait_until="networkidle")
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "chat-landing",
            scenario.scroll_targets,
        )

        await self._send_chat_message(page, scenario.classification_prompt)
        await page.wait_for_selector(scenario.wait_for_taric_selector, timeout=120000)
        await page.wait_for_timeout(1200)
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "chat-classification-result",
            scenario.scroll_targets,
        )

        await self._safe_click(page.locator("#tabs-container .vibe-tab-btn").nth(1))
        await page.wait_for_function(
            "() => document.querySelectorAll('#inline-prompt-container button').length >= 1",
            timeout=30000,
        )
        await self._safe_click(page.locator("#inline-prompt-container button").first)
        await page.wait_for_selector(".vibe-origin-badge", timeout=120000)
        await page.wait_for_timeout(1200)
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "chat-origin-result",
            scenario.scroll_targets,
        )

        await self._safe_click(page.locator("#tabs-container .vibe-tab-btn").nth(2))
        await page.wait_for_timeout(1200)
        await self._wait_for_input_enabled(page)
        await self._send_chat_message(page, scenario.valuation_prompt)
        await page.wait_for_selector(".vibe-valuation-grid", timeout=120000)
        await page.wait_for_timeout(1200)
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "chat-valuation-result",
            scenario.scroll_targets,
        )

    async def _send_chat_message(self, page: Page, message: str) -> None:
        """Send one chat message through the real UI.

        Args:
            page: Current browser page.
            message: Prompt text to submit.
        """

        await self._wait_for_input_enabled(page)
        input_box = page.locator("#user-input")
        try:
            await input_box.scroll_into_view_if_needed()
            await input_box.fill(message)
        except PlaywrightTimeoutError:
            await input_box.evaluate(
                """
                (element, value) => {
                    element.value = value;
                    element.dispatchEvent(new Event('input', { bubbles: true }));
                    element.dispatchEvent(new Event('change', { bubbles: true }));
                }
                """,
                message,
            )

        send_button = page.locator("#send-trigger")
        await self._safe_click(send_button)

    async def _safe_click(self, locator: Locator) -> None:
        """Click a locator with a JavaScript fallback.

        Args:
            locator: Playwright locator.
        """

        try:
            await locator.scroll_into_view_if_needed()
            await locator.click()
        except PlaywrightTimeoutError:
            await locator.evaluate("(element) => element.click()")

    async def _wait_for_input_enabled(self, page: Page) -> None:
        """Wait until the shared chat input becomes editable.

        Args:
            page: Current browser page.
        """

        await page.wait_for_function(
            """
            () => {
                const input = document.querySelector('#user-input');
                return !!input && !input.disabled;
            }
            """,
            timeout=30000,
        )

    async def _click_named_control(self, page: Page, label: str) -> None:
        """Click a tab or button by visible label.

        Args:
            page: Current browser page.
            label: Case-insensitive label fragment.

        Raises:
            PlaywrightTimeoutError: If no matching control is found.
        """

        pattern = re.compile(label, re.I)
        candidates = (
            page.get_by_role("button", name=pattern),
            page.get_by_role("link", name=pattern),
            page.get_by_text(pattern),
        )
        for candidate in candidates:
            if await candidate.count():
                await candidate.first.click()
                return
        raise PlaywrightTimeoutError(f"Could not find control matching {label!r}")

    async def _run_batch_scenario(
        self,
        page: Page,
        viewport: ViewportSpec,
        scenario: BatchScenario,
    ) -> None:
        """Capture the batch upload, OCR, and review workflow.

        Args:
            page: Current browser page.
            viewport: Viewport preset.
            scenario: Batch scenario definition.
        """

        flow_slug = slugify(scenario.name)
        await self._reset_session(page)
        await page.goto(f"{self._manifest.base_url}{scenario.route}", wait_until="networkidle")
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "batch-landing",
            scenario.scroll_targets,
        )

        await page.locator("#file-input").set_input_files(
            [str((ROOT_DIR / path).resolve()) if not Path(path).is_absolute() else path for path in scenario.upload_files]
        )
        await page.wait_for_selector("#batch-submit-btn", timeout=30000)
        await page.wait_for_timeout(600)
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "batch-upload-queue",
            scenario.scroll_targets,
        )

        await self._safe_click(page.locator("#batch-submit-btn"))
        await page.wait_for_selector("#verification-container", timeout=180000)
        await page.wait_for_selector("#ocr-markdown-preview", timeout=180000)
        await page.wait_for_timeout(1200)
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "batch-ocr-side-by-side",
            scenario.scroll_targets,
        )

        if len(scenario.upload_files) > 1:
            supporting_label = Path(scenario.upload_files[1]).name
            tab = page.get_by_text(supporting_label, exact=False)
            if await tab.count():
                await tab.first.click()
                await page.wait_for_timeout(1000)
                await self._capture_step(
                    page,
                    flow_slug,
                    viewport.name,
                    "batch-ocr-supporting-doc",
                    scenario.scroll_targets,
                )
                first_label = Path(scenario.upload_files[0]).name
                first_tab = page.get_by_text(first_label, exact=False)
                if await first_tab.count():
                    await first_tab.first.click()
                    await page.wait_for_timeout(600)

        await self._safe_click(page.locator(".verification-toolbar .seg-btn").nth(1))
        await page.wait_for_timeout(500)
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "batch-ocr-doc-only",
            scenario.scroll_targets,
        )

        await self._safe_click(page.locator(".verification-toolbar .seg-btn").nth(2))
        await page.wait_for_timeout(500)
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "batch-ocr-text-only",
            scenario.scroll_targets,
        )

        await self._safe_click(
            page.get_by_role("button", name=re.compile(r"formatted|форматиран", re.I))
        )
        await page.wait_for_timeout(500)
        await self._safe_click(page.locator("button[hx-post='/batch/process/confirmed']"))
        await self._wait_for_batch_review(page)
        await page.wait_for_timeout(1500)
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "batch-review-table",
            scenario.scroll_targets,
        )

        await self._open_first_review_row(page)
        await page.wait_for_timeout(1200)
        await self._capture_step(
            page,
            flow_slug,
            viewport.name,
            "batch-review-detail-panel",
            scenario.scroll_targets,
        )

    async def _open_first_review_row(self, page: Page) -> None:
        """Open the first review row detail panel when available.

        Args:
            page: Current browser page.
        """

        row = page.locator(".ag-center-cols-container .ag-row").first
        try:
            await row.wait_for(timeout=30000)
            await self._safe_click(row)
            await self._wait_for_detail_panel(page, timeout=15000)
        except PlaywrightTimeoutError:
            try:
                await page.evaluate(
                    """
                    () => {
                        const rowElement = document.querySelector('.ag-center-cols-container .ag-row');
                        if (rowElement) {
                            rowElement.dispatchEvent(new MouseEvent('click', { bubbles: true }));
                        }
                    }
                    """
                )
                await self._wait_for_detail_panel(page, timeout=10000)
            except PlaywrightTimeoutError:
                LOGGER.warning("AG Grid detail panel did not open in time.")

    async def _wait_for_batch_review(self, page: Page) -> None:
        """Wait for the batch review surface, following progress redirects if needed.

        Args:
            page: Current browser page.

        Raises:
            PlaywrightTimeoutError: If the review surface does not become available.
        """

        review_selector = "#review-table-container"
        progress_selector = "#upload-progress-container"

        try:
            await page.wait_for_selector(review_selector, timeout=180000)
            return
        except PlaywrightTimeoutError:
            pass

        progress = page.locator(progress_selector)
        if not await progress.count():
            raise PlaywrightTimeoutError("Batch review did not render and no progress container was found.")

        status_target = await progress.get_attribute("hx-get")
        if not status_target:
            raise PlaywrightTimeoutError("Batch progress container is missing hx-get job polling metadata.")

        job_match = re.search(r"/batch/(?:status|review)/([^/?#]+)", status_target)
        if not job_match:
            raise PlaywrightTimeoutError(f"Could not extract job id from polling target {status_target!r}.")

        job_id = job_match.group(1)
        review_url = f"{self._manifest.base_url}/batch/review/{job_id}"

        for _ in range(24):
            await page.goto(review_url, wait_until="networkidle")
            review = page.locator(review_selector)
            if await review.count():
                return
            await page.wait_for_timeout(5000)

        raise PlaywrightTimeoutError(f"Batch review did not become available for job {job_id}.")

    async def _wait_for_detail_panel(self, page: Page, timeout: int) -> None:
        """Wait for the review detail panel to render meaningful content.

        Args:
            page: Current browser page.
            timeout: Wait timeout in milliseconds.
        """

        await page.wait_for_function(
            """
            () => {
                const panel = document.querySelector('#detail-panel-container');
                return !!panel && panel.innerText.trim().length > 0;
            }
            """,
            timeout=timeout,
        )

    async def _capture_step(
        self,
        page: Page,
        flow_slug: str,
        viewport_name: str,
        step_name: str,
        scroll_targets: list[ScrollTarget],
    ) -> None:
        """Capture one page state and any configured scroll regions.

        Args:
            page: Current browser page.
            flow_slug: Flow output slug.
            viewport_name: Viewport label.
            step_name: Screenshot step label.
            scroll_targets: Scrollable containers to capture.
        """

        flow_dir = self._output_dir / viewport_name / flow_slug
        flow_dir.mkdir(parents=True, exist_ok=True)
        file_base = slugify(step_name)
        page_path = flow_dir / f"{file_base}.png"
        await page.screenshot(path=str(page_path), full_page=True)
        self._artifacts.append(
            CaptureArtifact(
                flow=flow_slug,
                viewport=viewport_name,
                step=step_name,
                path=str(page_path.relative_to(self._output_dir)),
                kind="page",
            )
        )
        for target in scroll_targets:
            await self._capture_scroll_target(
                page=page,
                flow_slug=flow_slug,
                viewport_name=viewport_name,
                step_name=step_name,
                target=target,
            )

    async def _capture_scroll_target(
        self,
        page: Page,
        flow_slug: str,
        viewport_name: str,
        step_name: str,
        target: ScrollTarget,
    ) -> None:
        """Capture a scrollable target in segments.

        Args:
            page: Current browser page.
            flow_slug: Flow slug.
            viewport_name: Viewport label.
            step_name: Step label.
            target: Scroll target definition.
        """

        locator = page.locator(target.selector).first
        if not await locator.count():
            return
        try:
            await locator.scroll_into_view_if_needed(timeout=5000)
            dimensions = await locator.evaluate(
                """
                (element) => ({
                    scrollHeight: element.scrollHeight || 0,
                    clientHeight: element.clientHeight || 0,
                    scrollTop: element.scrollTop || 0
                })
                """
            )
        except PlaywrightError:
            return

        offsets = build_scroll_offsets(
            int(dimensions["scrollHeight"]),
            int(dimensions["clientHeight"]),
        )
        flow_dir = self._output_dir / viewport_name / flow_slug
        step_slug = slugify(step_name)
        label_slug = slugify(target.label)
        original_top = int(dimensions["scrollTop"])
        for index, offset in enumerate(offsets):
            try:
                await locator.evaluate("(element, top) => { element.scrollTop = top; }", offset)
                await page.wait_for_timeout(180)
                segment_path = flow_dir / f"{step_slug}__{label_slug}__segment-{index + 1:02d}.png"
                await locator.screenshot(path=str(segment_path))
                self._artifacts.append(
                    CaptureArtifact(
                        flow=flow_slug,
                        viewport=viewport_name,
                        step=f"{step_name}:{target.label}:segment-{index + 1}",
                        path=str(segment_path.relative_to(self._output_dir)),
                        kind="scroll",
                        selector=target.selector,
                    )
                )
            except PlaywrightError:
                LOGGER.debug("Skipping scroll capture for selector %s", target.selector)
                break
        try:
            await locator.evaluate("(element, top) => { element.scrollTop = top; }", original_top)
        except PlaywrightError:
            LOGGER.debug("Could not restore scroll position for %s", target.selector)

    def _write_summary(self) -> None:
        """Write JSON and Markdown capture indexes."""

        payload = {
            "base_url": self._manifest.base_url,
            "artifact_count": len(self._artifacts),
            "artifacts": [artifact.__dict__ for artifact in self._artifacts],
        }
        (self._output_dir / "summary.json").write_text(
            json.dumps(payload, indent=2),
            encoding="utf-8",
        )

        lines = [
            "# UX Flow Capture",
            "",
            f"- Base URL: `{self._manifest.base_url}`",
            f"- Artifact count: `{len(self._artifacts)}`",
            "",
            "| Viewport | Flow | Step | Kind | File |",
            "| --- | --- | --- | --- | --- |",
        ]
        for artifact in self._artifacts:
            lines.append(
                f"| {artifact.viewport} | {artifact.flow} | {artifact.step} | "
                f"{artifact.kind} | `{artifact.path}` |"
            )
        (self._output_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments.

    Returns:
        Parsed namespace.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help="Path to the JSON flow manifest.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for screenshots and summaries. Defaults to a timestamped folder.",
    )
    parser.add_argument(
        "--flow",
        action="append",
        default=[],
        help="Optional specific flow name to run. Can be provided multiple times.",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run with a visible browser window.",
    )
    parser.add_argument(
        "--no-start-server",
        action="store_true",
        help="Do not auto-start the app server if the base URL is unavailable.",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=None,
        help="Override the manifest base URL.",
    )
    return parser.parse_args()


def resolve_manifest(manifest_path: Path) -> FlowManifest:
    """Load the requested manifest, creating the repo default if needed.

    Args:
        manifest_path: Manifest path.

    Returns:
        Flow manifest.
    """

    if manifest_path.exists():
        return FlowManifest.load(manifest_path)

    manifest = default_manifest()
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    return manifest


async def async_main() -> int:
    """Run the CLI entrypoint.

    Returns:
        Process exit code.
    """

    args = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        manifest = resolve_manifest(args.manifest)
    except ValidationError as exc:
        LOGGER.error("Manifest validation failed: %s", exc)
        return 2

    if args.base_url:
        manifest = manifest.model_copy(update={"base_url": args.base_url})
    if args.no_start_server:
        manifest = manifest.model_copy(
            update={"server": manifest.server.model_copy(update={"auto_start": False})}
        )

    timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (Path(manifest.output_root) / timestamp)
    output_dir.mkdir(parents=True, exist_ok=True)

    selected_flows = set(args.flow) if args.flow else None
    runner = FlowCaptureRunner(
        manifest=manifest,
        output_dir=output_dir,
        headless=not args.headed,
        selected_flows=selected_flows,
    )

    try:
        async with ServerProcess(manifest):
            await runner.run()
    except (TimeoutError, PlaywrightTimeoutError) as exc:
        LOGGER.error("Capture run timed out: %s", exc)
        return 1
    except PlaywrightError as exc:
        LOGGER.error("Playwright failed: %s", exc)
        return 1

    LOGGER.info("Capture artifacts written to %s", output_dir)
    return 0


def main() -> None:
    """CLI wrapper."""

    raise SystemExit(asyncio.run(async_main()))


if __name__ == "__main__":
    main()
