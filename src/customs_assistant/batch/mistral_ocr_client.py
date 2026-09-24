"""Typed asynchronous HTTP client for the Mistral OCR endpoint."""

from __future__ import annotations

import json
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


MISTRAL_OCR_MODEL = "mistral-ocr-latest"
MISTRAL_OCR_PROFILE_VERSION = "mistral-ocr-v2-block-geometry"


class MistralOcrRequest(BaseModel):
    """Request options for the versioned Mistral OCR processing profile."""

    model: str = MISTRAL_OCR_MODEL
    document: dict[str, object]
    table_format: Literal["html"] = "html"
    include_blocks: bool = True
    confidence_scores_granularity: Literal["block"] = "block"
    include_image_base64: bool = False
    extract_header: bool = True
    extract_footer: bool = True


class MistralOcrBlock(BaseModel):
    """One structurally validated provider block, retaining extra API fields."""

    model_config = ConfigDict(extra="allow")
    type: str | None = None
    content: str | None = None
    text: str | None = None
    bbox: dict[str, object] | None = None
    confidence: float | None = None


class MistralOcrTableCell(BaseModel):
    """One provider table cell, retaining endpoint-specific metadata."""

    model_config = ConfigDict(extra="allow")
    row_index: int | None = None
    column_index: int | None = None
    text: str | None = None
    content: str | None = None
    bbox: dict[str, object] | None = None
    confidence: float | None = None
    row_span: int | None = None
    column_span: int | None = None


class MistralOcrTable(BaseModel):
    """One structurally validated HTML table from the OCR response."""

    model_config = ConfigDict(extra="allow")
    id: str | None = None
    content: str | None = None
    bbox: dict[str, object] | None = None
    confidence: float | None = None
    cells: list[MistralOcrTableCell] = Field(default_factory=list)


class MistralOcrDimensions(BaseModel):
    """Provider page dimensions and optional resolution metadata."""

    model_config = ConfigDict(extra="allow")
    width: float | None = None
    height: float | None = None
    dpi: float | None = None


class MistralOcrPage(BaseModel):
    """One OCR page with typed layout collections and retained extra fields."""

    model_config = ConfigDict(extra="allow")
    index: int | None = None
    markdown: str | None = None
    header: str | None = None
    footer: str | None = None
    rotation_angle: int | None = None
    dimensions: MistralOcrDimensions | None = None
    blocks: list[MistralOcrBlock] = Field(default_factory=list)
    tables: list[MistralOcrTable] = Field(default_factory=list)


class MistralOcrResponse(BaseModel):
    """Validated Mistral OCR response with typed page and layout shapes."""

    model_config = ConfigDict(extra="allow")
    model: str | None = None
    pages: list[MistralOcrPage]
    usage_info: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def pages_are_objects(self) -> MistralOcrResponse:
        """Reject empty or structurally invalid OCR responses."""

        if not self.pages:
            raise ValueError("Mistral OCR response must contain page objects")
        return self


class MistralOcrPayloadError(ValueError):
    """Raised when a successful HTTP response is not a usable OCR payload."""


class MistralOcrClient:
    """Issue one cancellable OCR request; retry policy belongs to the upload queue."""

    def __init__(
        self,
        api_key: str,
        *,
        timeout_seconds: float = 110.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create a client with a bounded request timeout."""

        self._client = httpx.AsyncClient(
            base_url="https://api.mistral.ai",
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    async def process(self, *, document: dict[str, object]) -> MistralOcrResponse:
        """Submit one OCR request and validate its structural response."""

        request = MistralOcrRequest(document=document)
        response = await self._client.post(
            "/v1/ocr",
            json=request.model_dump(mode="json"),
        )
        response.raise_for_status()
        try:
            payload = response.json()
            return MistralOcrResponse.model_validate(payload)
        except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
            raise MistralOcrPayloadError("Mistral OCR returned a malformed payload") from exc

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""

        await self._client.aclose()
