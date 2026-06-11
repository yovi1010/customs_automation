"""Reproduce Group 4 ops observability gaps before the fix.

Run from the repository root with:
    python tests/reproductions/repro_group4_ops_observability.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.config import CustomsConfig
from customs_assistant.core.duty_service import TaricDutyService
from customs_assistant.core.startup_diagnostics import (
    StartupComponent,
    StartupDiagnosticSeverity,
    build_startup_diagnostics,
)
from customs_assistant.observability.demo_log_signatures import parse_demo_log_signatures


class _FakeHttpResponse:
    """Minimal HTTP response fixture for TARIC SOAP fallback tests."""

    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


async def _assert_startup_optional_assets_are_degraded() -> None:
    with TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        content_dir = root / "regulatory_content"
        content_dir.mkdir()
        (content_dir / "manifest.json").write_text(
            json.dumps({"corpus_version": "fixture-v1", "source_checksums": {}}),
            encoding="utf-8",
        )
        report = await build_startup_diagnostics(config=CustomsConfig(data_path=str(root)))
        items = {item.component: item for item in report.items}
        assert items[StartupComponent.PRODUCT_MASTER].severity is StartupDiagnosticSeverity.DEGRADED
        assert items[StartupComponent.ORIGIN_VECTOR_INDEX].severity is StartupDiagnosticSeverity.DEGRADED


async def _assert_taric_500_records_fallbacks() -> None:
    service = TaricDutyService()
    with patch.object(service, "get_duty_rate", new_callable=AsyncMock, return_value=5.0), patch.object(
        service,
        "_get_content_repository",
        return_value=None,
    ), patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeHttpResponse(500),
    ), patch("asyncio.sleep", new_callable=AsyncMock):
        result = await service.get_duty_rate_with_warnings("8703809000", "CN")
    assert result.rate == 5.0
    assert result.fallbacks


def _assert_demo_log_signatures_are_covered() -> None:
    fixture_path = (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "demo_logs"
        / "customs_assistant_20260611_125520.log.txt"
    )
    result = parse_demo_log_signatures(fixture_path)
    assert result.uncovered_signature_ids == ()


async def main() -> None:
    """Run the reproduction assertions."""

    await _assert_startup_optional_assets_are_degraded()
    await _assert_taric_500_records_fallbacks()
    _assert_demo_log_signatures_are_covered()


if __name__ == "__main__":
    asyncio.run(main())
