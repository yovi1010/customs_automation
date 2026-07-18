"""Run a local SET_8 packet through the normal desktop HTTP workflow.

The runner keeps source documents in ``--packet-dir`` and writes local UI
screenshots plus a content-free report containing only their names to
``--output-dir``. Live mode is opt-in and rejects mock, replay, fixture, or
offline provider identities.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[1]
SUPPORTED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".csv", ".xlsx"}
REQUIRED_LIVE_PROVIDER_STAGES = ("ocr", "extraction", "classification", "valuation", "origin", "taric")
FORBIDDEN_LIVE_IDENTITIES = ("mock", "replay", "fixture", "offline", "fake", "not_checked")
TERMINAL_JOB_STATUSES = {"complete", "blocked_before_decision", "error"}
TerminalJobStatus = Literal["complete", "blocked_before_decision", "error"]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DesktopProviderIdentity(_StrictModel):
    """Content-free provider and version identity exposed by the batch job."""

    provider: str
    model: str
    prompt_versions: tuple[str, ...] = ()
    extractor_versions: tuple[str, ...] = ()
    terminal_status: str | None = None


class DesktopRegressionReport(_StrictModel):
    """Redacted local report; paths, filenames, text, and values are excluded."""

    schema_version: Literal["set8_desktop_regression.v1"] = "set8_desktop_regression.v1"
    run_id: str
    mode: Literal["protected_replay", "protected_live"]
    created_at: datetime
    retention_days: int = Field(ge=1)
    document_count: int = Field(ge=1)
    job_status: TerminalJobStatus
    stages: dict[str, Literal["complete"]]
    provider_identities: dict[str, DesktopProviderIdentity]
    evaluator_versions: tuple[str, ...] = ("set8_desktop_regression.v1",)
    screenshot_names: tuple[str, ...]
    redacted_failure_ids: tuple[str, ...] = ()


def _safe_directories(packet_dir: Path, output_dir: Path) -> tuple[Path, Path]:
    packet = packet_dir.expanduser().resolve()
    output = output_dir.expanduser().resolve()
    if not packet.is_dir():
        raise ValueError("--packet-dir must be an existing directory")
    if output == packet or packet in output.parents or output in packet.parents:
        raise ValueError("report directory must be separate from the raw packet directory")
    if output == ROOT or ROOT in output.parents:
        raise ValueError("desktop regression reports must remain outside the Git worktree")
    output.mkdir(parents=True, exist_ok=True)
    return packet, output


def _packet_files(packet_dir: Path) -> list[Path]:
    files = sorted(
        path for path in packet_dir.iterdir() if path.is_file() and path.suffix.casefold() in SUPPORTED_SUFFIXES
    )
    if not files:
        raise ValueError("packet directory contains no supported documents")
    return files


def _queue_rows(payload: str) -> list[tuple[int, str]]:
    return [
        (int(file_id), html.unescape(filename).strip())
        for file_id, filename in re.findall(
            r'id="file-item-(\d+)"[\s\S]*?class="file-name"[^>]*>([^<]+)<',
            payload,
        )
    ]


def _primary_invoice_id(rows: list[tuple[int, str]]) -> int:
    candidates = [
        file_id
        for file_id, filename in rows
        if "invoice" in filename.casefold()
        and not any(token in filename.casefold() for token in ("freight", "transport", "service"))
    ]
    if len(candidates) != 1:
        raise ValueError("normal UI selection requires exactly one identifiable primary invoice")
    return candidates[0]


def _extract_job_id(payload: str) -> str:
    match = re.search(r"/batch/(?:status|progress|review)/([A-Za-z0-9_.:-]+)", payload)
    if match is None:
        raise RuntimeError("normal application route did not return a batch job identifier")
    return match.group(1)


def _review_form(rows: list[tuple[int, str]], primary_id: int, ocr_payload: str) -> dict[str, str]:
    textarea = re.search(
        r'<textarea[^>]*name="ocr_text"[^>]*>([\s\S]*?)</textarea>',
        ocr_payload,
    )
    review_state = {
        str(file_id): {
            "field_document_review_confirmed": "true",
            "field_document_review_confirmation_mode": "desktop_regression",
        }
        for file_id, _filename in rows
    }
    return {
        "ocr_text": html.unescape(textarea.group(1)) if textarea else "",
        "active_document_id": str(primary_id),
        "field_active_document_id": str(primary_id),
        "field_document_review_confirmed": "true",
        "field_goods_candidates_reviewed": "true",
        "field_review_state_json": json.dumps(review_state, sort_keys=True),
    }


def _provider_identities(audit_payload: object) -> dict[str, DesktopProviderIdentity]:
    if not isinstance(audit_payload, dict):
        return {}
    candidates = audit_payload.get("provider_report")
    if not isinstance(candidates, list):
        return {}
    identities: dict[str, DesktopProviderIdentity] = {}
    for item in candidates:
        if not isinstance(item, dict):
            continue
        stage = str(item.get("stage") or "").strip()
        provider = str(item.get("provider") or "").strip()
        model = str(item.get("model") or "").strip()
        if stage:
            prompt_versions = item.get("prompt_versions")
            extractor_versions = item.get("extractor_versions")
            identities[stage] = DesktopProviderIdentity(
                provider=provider,
                model=model,
                prompt_versions=(
                    tuple(str(value) for value in prompt_versions) if isinstance(prompt_versions, list) else ()
                ),
                extractor_versions=(
                    tuple(str(value) for value in extractor_versions) if isinstance(extractor_versions, list) else ()
                ),
                terminal_status=(str(item["terminal_status"]) if item.get("terminal_status") is not None else None),
            )
    return dict(sorted(identities.items()))


def _assert_protected_live(identities: dict[str, DesktopProviderIdentity]) -> None:
    for stage in REQUIRED_LIVE_PROVIDER_STAGES:
        identity = identities.get(stage)
        if identity is None:
            raise RuntimeError(f"protected live stage was not reported: {stage}")
        normalized = f"{identity.provider} {identity.model}".casefold()
        if any(token in normalized for token in FORBIDDEN_LIVE_IDENTITIES):
            raise RuntimeError(f"protected live stage used replay or mock behavior: {stage}")


def _capture_ui_screenshot(
    client: httpx.Client,
    *,
    base_url: str,
    route: str,
    output_path: Path,
) -> None:
    """Capture one authenticated local UI checkpoint outside the worktree."""

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("desktop screenshots require the Playwright dev dependency") from exc

    cookie_values = [
        {"name": cookie.name, "value": cookie.value, "url": base_url.rstrip("/")} for cookie in client.cookies.jar
    ]
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except Exception as exc:
            raise RuntimeError("desktop screenshots require `python -m playwright install chromium`") from exc
        try:
            context = browser.new_context()
            if cookie_values:
                context.add_cookies(cookie_values)
            page = context.new_page()
            page.goto(f"{base_url.rstrip('/')}{route}", wait_until="networkidle")
            page.screenshot(path=str(output_path), full_page=True)
        finally:
            browser.close()


def _cleanup_retained_reports(output_dir: Path, retention_days: int) -> None:
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    for path in output_dir.iterdir():
        if not path.is_file() or not (
            path.name.endswith(".desktop-regression.json") or path.suffix.casefold() == ".png"
        ):
            continue
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        if modified < cutoff:
            path.unlink()


def run_desktop_regression(
    *,
    base_url: str,
    packet_dir: Path,
    output_dir: Path,
    live: bool,
    retention_days: int = 30,
    timeout_seconds: float = 180.0,
) -> DesktopRegressionReport:
    """Exercise upload, primary selection, OCR review, finalization, and job polling."""

    packet, output = _safe_directories(packet_dir, output_dir)
    if retention_days < 1:
        raise ValueError("--retention-days must be positive")
    _cleanup_retained_reports(output, retention_days)
    documents = _packet_files(packet)
    if live and (packet == ROOT or ROOT in packet.parents):
        raise ValueError("protected live packet files must remain outside the Git worktree")
    if live and not (os.getenv("CUSTOMS_PACKET_REGRESSION_LIVE") == "1" and os.getenv("LIVE_LLM_REGRESSION") == "1"):
        raise ValueError("--live requires CUSTOMS_PACKET_REGRESSION_LIVE=1 and LIVE_LLM_REGRESSION=1")
    run_id = uuid.uuid4().hex
    screenshot_names = (
        f"{run_id}-primary-selected.png",
        f"{run_id}-review-complete.png",
        f"{run_id}-job-terminal.png",
    )
    stages: dict[str, Literal["complete"]] = {}
    deadline = time.monotonic() + timeout_seconds
    with httpx.Client(base_url=base_url.rstrip("/"), follow_redirects=True, timeout=30.0) as client:
        client.get("/batch").raise_for_status()
        handles = [path.open("rb") for path in documents]
        try:
            response = client.post(
                "/batch/upload",
                files=[
                    ("files", (path.name, handle, "application/octet-stream"))
                    for path, handle in zip(documents, handles, strict=True)
                ],
            )
        finally:
            for handle in handles:
                handle.close()
        response.raise_for_status()
        stages["upload"] = "complete"
        rows = _queue_rows(response.text)
        if len(rows) != len(documents):
            raise RuntimeError("upload route did not return every queued document")
        primary_id = _primary_invoice_id(rows)
        client.post(f"/batch/file/{primary_id}/primary").raise_for_status()
        stages["primary_invoice_selection"] = "complete"
        _capture_ui_screenshot(
            client,
            base_url=base_url,
            route="/batch",
            output_path=output / screenshot_names[0],
        )
        client.post("/batch/process", data={}).raise_for_status()
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for OCR review stage")
            ocr_response = client.get("/batch/ocr/run")
            ocr_response.raise_for_status()
            if "/batch/process/confirmed" in ocr_response.text:
                break
            time.sleep(0.25)
        stages["ocr"] = "complete"
        stages["review"] = "complete"
        _capture_ui_screenshot(
            client,
            base_url=base_url,
            route="/batch/ocr/run",
            output_path=output / screenshot_names[1],
        )
        confirmed = client.post(
            "/batch/process/confirmed",
            data=_review_form(rows, primary_id, ocr_response.text),
        )
        confirmed.raise_for_status()
        job_id = _extract_job_id(confirmed.text)
        stages["packet_finalization"] = "complete"
        evaluation_payload: object = None
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for decision job")
            status = client.get(f"/batch/status/{job_id}")
            status.raise_for_status()
            evaluation = client.get(f"/batch/evaluation-metadata/{job_id}")
            evaluation.raise_for_status()
            evaluation_payload = evaluation.json()
            if isinstance(evaluation_payload, dict) and evaluation_payload.get("status") in TERMINAL_JOB_STATUSES:
                break
            time.sleep(0.25)
        stages["decision_job"] = "complete"
        _capture_ui_screenshot(
            client,
            base_url=base_url,
            route=f"/batch/status/{job_id}",
            output_path=output / screenshot_names[2],
        )

    if not isinstance(evaluation_payload, dict):
        raise RuntimeError("terminal evaluation metadata was not returned")
    raw_job_status = str(evaluation_payload.get("status") or "")
    if raw_job_status == "complete":
        job_status: TerminalJobStatus = "complete"
    elif raw_job_status == "blocked_before_decision":
        job_status = "blocked_before_decision"
    elif raw_job_status == "error":
        job_status = "error"
    else:
        raise RuntimeError("decision job did not reach a recognized terminal state")
    identities = _provider_identities(evaluation_payload)
    if live:
        _assert_protected_live(identities)
    report = DesktopRegressionReport(
        run_id=run_id,
        mode="protected_live" if live else "protected_replay",
        created_at=datetime.now(UTC),
        retention_days=retention_days,
        document_count=len(documents),
        job_status=job_status,
        stages=stages,
        provider_identities=identities,
        screenshot_names=screenshot_names,
        redacted_failure_ids=(run_id,) if job_status != "complete" else (),
    )
    (output / f"{run_id}.desktop-regression.json").write_text(
        report.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--packet-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--retention-days", type=int, default=30)
    args = parser.parse_args()
    try:
        report = run_desktop_regression(
            base_url=args.base_url,
            packet_dir=args.packet_dir,
            output_dir=args.output_dir,
            live=args.live,
            retention_days=args.retention_days,
        )
    except Exception as exc:
        print(
            json.dumps(
                {
                    "schema_version": "set8_desktop_regression_failure.v1",
                    "status": "failed",
                    "error_class": type(exc).__name__,
                },
                sort_keys=True,
            )
        )
        return 1
    print(report.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
