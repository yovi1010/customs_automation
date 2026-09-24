"""PROVIDER-001 tests for optional OCR fallback routing."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from customs_assistant.batch import ocr
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.ocr import OcrResult
from customs_assistant.batch.ocr_quality import (
    OcrBoundingBox,
    OcrFormField,
    OcrLayoutArtifact,
    OcrLayoutBlock,
    OcrLayoutTable,
    OcrPageLayout,
    OcrPageQualityIssue,
    OcrPageResult,
    OcrRoutingSummary,
    OcrTableCell,
)
from customs_assistant.core.config import CustomsConfig, reset_config


class MockOcrProvider:
    """Async OCR provider fixture returning a fixed canonical result."""

    def __init__(self, provider_name: str, result: OcrResult) -> None:
        self.provider_name = provider_name
        self.result = result
        self.calls = 0

    async def extract(
        self,
        content: bytes,
        *,
        filename: str,
        file_type: str,
        mime_type: str | None = None,
    ) -> OcrResult:
        """Return the configured OCR result and record one call."""

        _ = content, filename, file_type, mime_type
        self.calls += 1
        return self.result

    async def ocr_document(
        self,
        content: bytes,
        *,
        filename: str,
        file_type: str,
        mime_type: str | None = None,
    ) -> OcrResult:
        """Alias used by possible future router implementations."""

        return await self.extract(
            content,
            filename=filename,
            file_type=file_type,
            mime_type=mime_type,
        )


def _require_router_class() -> type[object]:
    """Return the future OCR fallback router class."""

    for name in ("OcrFallbackRouter", "OcrProviderRouter", "OcrRouter"):
        candidate = getattr(ocr, name, None)
        if isinstance(candidate, type):
            return candidate
    pytest.fail("PROVIDER-001 requires an OCR fallback router class.")


def _build_router(
    *,
    primary_provider: MockOcrProvider,
    fallback_provider: MockOcrProvider | None = None,
    fallback_enabled: bool,
    confidence_threshold: float = 0.75,
) -> object:
    """Instantiate the future router with conservative keyword compatibility."""

    router_class = _require_router_class()
    signature = inspect.signature(router_class)
    kwargs: dict[str, object] = {}
    candidates = {
        "primary_provider": primary_provider,
        "current_provider": primary_provider,
        "default_provider": primary_provider,
        "fallback_provider": fallback_provider,
        "fallback_enabled": fallback_enabled,
        "confidence_threshold": confidence_threshold,
        "fallback_confidence_threshold": confidence_threshold,
    }
    for key, value in candidates.items():
        if key in signature.parameters:
            kwargs[key] = value
    return router_class(**kwargs)


async def _route_document(router: object) -> OcrResult:
    """Run the future router and return an OCR result."""

    for method_name in ("route_document", "extract", "ocr_document", "run"):
        method = getattr(router, method_name, None)
        if callable(method):
            result = await _call_with_supported_kwargs(
                method,
                b"%PDF-1.4 synthetic",
                filename="commercial_invoice.pdf",
                file_type="pdf",
                mime_type="application/pdf",
            )
            assert isinstance(result, OcrResult)
            return result
    pytest.fail("PROVIDER-001 router must expose route_document/extract/ocr_document/run.")


async def _call_with_supported_kwargs(
    method: Callable[..., object],
    content: bytes,
    *,
    filename: str,
    file_type: str,
    mime_type: str,
) -> object:
    """Call a future router method with only supported public kwargs."""

    signature = inspect.signature(method)
    kwargs: dict[str, object] = {}
    aliases = {
        "content": content,
        "document_bytes": content,
        "file_bytes": content,
        "filename": filename,
        "file_name": filename,
        "file_type": file_type,
        "mime_type": mime_type,
    }
    for key, value in aliases.items():
        if key in signature.parameters:
            kwargs[key] = value
    if "content" not in kwargs and "document_bytes" not in kwargs and "file_bytes" not in kwargs:
        maybe_result = method(content, **kwargs)
    else:
        maybe_result = method(**kwargs)
    if inspect.isawaitable(maybe_result):
        return await maybe_result
    return maybe_result


def _ocr_result(
    *,
    provider: str,
    confidence: float,
    issues: list[OcrPageQualityIssue] | None = None,
    table_cells: bool = True,
    form_fields: bool = False,
    raw_provider_payload: dict[str, object] | None = None,
) -> OcrResult:
    """Return a canonical synthetic OCR result for router tests."""

    text = (
        "Commercial Invoice\n"
        "Description Quantity Unit Price Amount\n"
        "PE-HDPE PIPE - HOSTALEN CRP100 BLACK 23.375 MT EUR 1,100.00/MT EUR 25,712.50"
    )
    table = OcrLayoutTable(
        table_id="table-1",
        confidence=confidence,
        columns=["description", "quantity", "unit_price", "amount"],
        cells=(
            [
                OcrTableCell(row_index=0, column_index=0, column_name="description", text="Description"),
                OcrTableCell(row_index=0, column_index=1, column_name="quantity", text="Quantity"),
                OcrTableCell(row_index=0, column_index=2, column_name="unit_price", text="Unit Price"),
                OcrTableCell(row_index=0, column_index=3, column_name="amount", text="Amount"),
                OcrTableCell(
                    row_index=1,
                    column_index=0,
                    column_name="description",
                    text="PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
                    confidence=confidence,
                    page_number=1,
                ),
                OcrTableCell(
                    row_index=1,
                    column_index=1,
                    column_name="quantity",
                    text="23.375 MT",
                    confidence=confidence,
                    page_number=1,
                ),
                OcrTableCell(
                    row_index=1,
                    column_index=2,
                    column_name="unit_price",
                    text="EUR 1,100.00/MT",
                    confidence=confidence,
                    page_number=1,
                ),
                OcrTableCell(
                    row_index=1,
                    column_index=3,
                    column_name="amount",
                    text="EUR 25,712.50",
                    confidence=confidence,
                    page_number=1,
                ),
            ]
            if table_cells
            else []
        ),
    )
    page = OcrPageLayout(
        page_number=1,
        width=1240,
        height=1754,
        source_provider=provider,
        confidence=confidence,
        blocks=[
            OcrLayoutBlock(
                block_id="line-1",
                kind="line",
                text="Commercial Invoice",
                confidence=confidence,
            )
        ],
        tables=[table],
        form_fields=(
            [
                OcrFormField(
                    field_key="atr.certificate_number",
                    label="Movement certificate No",
                    value="A.TR 123456",
                    page_number=1,
                    box_id="box-1",
                    bbox=OcrBoundingBox(x0=10, y0=10, x1=220, y1=45),
                    confidence=confidence,
                )
            ]
            if form_fields
            else []
        ),
        provider_metadata={
            "provider_page_id": f"{provider}-page-1",
            "vendor_confidence_model": f"{provider}-specific",
        },
    )
    layout_artifact = OcrLayoutArtifact(
        document_id="commercial_invoice.pdf",
        provider=provider,
        source=f"{provider}_ocr",
        normalized_text=text,
        pages=[page],
        provider_metadata={"provider_job_id": f"{provider}-job-1"},
        raw_provider_payload=raw_provider_payload or {"provider_specific": provider},
        confidence=confidence,
    )
    return OcrResult(
        text=text,
        source=f"{provider}_ocr",
        provider=provider,
        success=True,
        attempts=1,
        pages=1,
        page_texts=[text],
        page_results=[
            OcrPageResult(
                page_number=1,
                source=f"{provider}_ocr",
                text=text,
                quality_score=confidence,
                issues=issues or [],
            )
        ],
        routing_summary=OcrRoutingSummary(
            mistral_ocr_pages=1 if provider == "mistral" else 0,
            manual_review_pages=0,
            mixed_sources=False,
        ),
        layout_artifact=layout_artifact,
    )


def test_ocr_fallback_config_defaults_keep_current_provider() -> None:
    """Fallback OCR should be opt-in and keep the current provider by default."""

    config = CustomsConfig()

    assert config.ocr_primary_provider in {"mistral", "mistral_ocr"}
    assert config.ocr_fallback_enabled is False
    assert config.ocr_fallback_provider in {"", None}
    assert 0.0 < config.ocr_fallback_confidence_threshold <= 1.0


def test_ocr_fallback_config_env_flags_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    """OCR fallback flags and threshold should be configurable from env."""

    monkeypatch.setenv("CUSTOMS_OCR_FALLBACK_ENABLED", "true")
    monkeypatch.setenv("CUSTOMS_OCR_PRIMARY_PROVIDER", "mistral")
    monkeypatch.setenv("CUSTOMS_OCR_FALLBACK_PROVIDER", "azure_document_intelligence")
    monkeypatch.setenv("CUSTOMS_OCR_FALLBACK_CONFIDENCE_THRESHOLD", "0.72")
    reset_config()
    try:
        config = CustomsConfig()
    finally:
        reset_config()

    assert config.ocr_fallback_enabled is True
    assert config.ocr_primary_provider == "mistral"
    assert config.ocr_fallback_provider == "azure_document_intelligence"
    assert config.ocr_fallback_confidence_threshold == pytest.approx(0.72)


@pytest.mark.asyncio
async def test_default_router_uses_primary_provider_only_when_fallback_disabled() -> None:
    """Default routing should preserve current-provider behavior."""

    primary = MockOcrProvider("mistral", _ocr_result(provider="mistral", confidence=0.88))
    fallback = MockOcrProvider("fallback_ocr", _ocr_result(provider="fallback_ocr", confidence=0.95))
    router = _build_router(
        primary_provider=primary,
        fallback_provider=fallback,
        fallback_enabled=False,
    )

    result = await _route_document(router)

    assert result.provider == "mistral"
    assert primary.calls == 1
    assert fallback.calls == 0


@pytest.mark.asyncio
async def test_low_confidence_table_page_routes_to_fallback_when_enabled() -> None:
    """Low-confidence table pages should use the fallback provider when enabled."""

    primary = MockOcrProvider(
        "mistral",
        _ocr_result(
            provider="mistral",
            confidence=0.42,
            issues=[OcrPageQualityIssue.TABLE_FRAGMENTED],
            table_cells=False,
        ),
    )
    fallback = MockOcrProvider(
        "fallback_ocr",
        _ocr_result(provider="fallback_ocr", confidence=0.91, table_cells=True),
    )
    router = _build_router(
        primary_provider=primary,
        fallback_provider=fallback,
        fallback_enabled=True,
        confidence_threshold=0.75,
    )

    result = await _route_document(router)

    assert primary.calls == 1
    assert fallback.calls == 1
    assert result.provider == "fallback_ocr"
    assert result.layout_artifact is not None
    assert result.layout_artifact.provider == "fallback_ocr"
    assert result.layout_artifact.pages[0].tables[0].cells


@pytest.mark.asyncio
async def test_low_confidence_form_page_requires_review_when_fallback_disabled() -> None:
    """Low-confidence form pages should remain reviewable when fallback is disabled."""

    primary = MockOcrProvider(
        "mistral",
        _ocr_result(
            provider="mistral",
            confidence=0.44,
            issues=[OcrPageQualityIssue.LOW_CONTRAST],
            form_fields=True,
        ),
    )
    fallback = MockOcrProvider("fallback_ocr", _ocr_result(provider="fallback_ocr", confidence=0.93))
    router = _build_router(
        primary_provider=primary,
        fallback_provider=fallback,
        fallback_enabled=False,
        confidence_threshold=0.75,
    )

    result = await _route_document(router)

    assert primary.calls == 1
    assert fallback.calls == 0
    assert result.routing_summary is not None
    assert result.routing_summary.manual_review_pages == 1
    assert OcrPageQualityIssue.LOW_CONTRAST in result.page_results[0].issues


@pytest.mark.asyncio
async def test_provider_outputs_normalize_to_canonical_layout_model() -> None:
    """Primary and fallback outputs should normalize into OCR-001 layout models."""

    primary = MockOcrProvider(
        "mistral",
        _ocr_result(provider="mistral", confidence=0.45, issues=[OcrPageQualityIssue.TABLE_FRAGMENTED]),
    )
    fallback = MockOcrProvider(
        "fallback_ocr",
        _ocr_result(
            provider="fallback_ocr",
            confidence=0.92,
            raw_provider_payload={"azure_analyze_result": {"pages": 1}},
        ),
    )
    router = _build_router(
        primary_provider=primary,
        fallback_provider=fallback,
        fallback_enabled=True,
        confidence_threshold=0.75,
    )

    result = await _route_document(router)

    assert isinstance(result.layout_artifact, OcrLayoutArtifact)
    assert isinstance(result.layout_artifact.pages[0], OcrPageLayout)
    assert isinstance(result.layout_artifact.pages[0].tables[0], OcrLayoutTable)
    assert isinstance(result.layout_artifact.pages[0].tables[0].cells[0], OcrTableCell)
    assert result.text == result.layout_artifact.normalized_text


@pytest.mark.asyncio
async def test_provider_specific_fields_do_not_leak_to_downstream_extractors() -> None:
    """Downstream extraction should consume canonical layout/text only."""

    primary = MockOcrProvider(
        "mistral",
        _ocr_result(provider="mistral", confidence=0.41, issues=[OcrPageQualityIssue.TABLE_FRAGMENTED]),
    )
    fallback = MockOcrProvider(
        "fallback_ocr",
        _ocr_result(
            provider="fallback_ocr",
            confidence=0.94,
            raw_provider_payload={
                "azure_document_intelligence_result": {
                    "pages": [{"provider_specific_span": "must stay isolated"}]
                }
            },
        ),
    )
    router = _build_router(
        primary_provider=primary,
        fallback_provider=fallback,
        fallback_enabled=True,
        confidence_threshold=0.75,
    )

    result = await _route_document(router)

    assert result.layout_artifact is not None
    extraction = DocumentObjectExtractionAgent(enabled=False).extract_from_layout_artifact(
        result.layout_artifact,
        filename="commercial_invoice.pdf",
    )
    extraction_dump = extraction.model_dump(mode="json")

    assert extraction.line_items
    assert "HOSTALEN CRP100 BLACK" in extraction.line_items[0].description
    assert "azure_document_intelligence_result" not in str(extraction_dump)
    assert "provider_specific_span" not in str(extraction_dump)


@pytest.mark.asyncio
async def test_blank_mistral_page_remains_a_failed_page_with_usage_and_layout(monkeypatch) -> None:
    """A blank provider page stays visible as failure instead of vanishing."""

    import httpx

    from customs_assistant.batch import mistral_ocr_client

    payload = {
        "model": "mistral-ocr-latest",
        "pages": [
            {
                "index": 0,
                "markdown": "",
                "dimensions": {"width": 1000, "height": 1400},
                "blocks": [],
                "tables": [],
            }
        ],
        "usage_info": {"pages_processed": 1, "doc_size_bytes": 900},
    }
    original_init = mistral_ocr_client.MistralOcrClient.__init__

    def mocked_init(self, api_key, *, timeout_seconds=110.0, transport=None):
        return original_init(
            self,
            api_key,
            timeout_seconds=timeout_seconds,
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(200, json=payload)
            ),
        )

    monkeypatch.setattr(mistral_ocr_client.MistralOcrClient, "__init__", mocked_init)
    monkeypatch.setattr(ocr, "get_settings", lambda: SimpleNamespace(mistral_api_key="test-key"))

    result = await ocr.DocumentExtractor()._extract_with_mistral_ocr_result(
        b"synthetic-document", file_type="pdf"
    )

    assert result.success is False
    assert result.pages == 1
    assert result.page_texts == [""]
    assert result.page_results[0].issues
    assert result.layout_artifact is not None
    assert result.layout_artifact.pages[0].page_number == 1
    assert result.layout_artifact.layout_capability == "missing_geometry"
    assert "provider_geometry_missing" in result.layout_artifact.pages[0].extraction_warnings
    assert result.layout_artifact.provider_metadata["usage_info"] == {
        "pages_processed": 1,
        "doc_size_bytes": 900,
    }
