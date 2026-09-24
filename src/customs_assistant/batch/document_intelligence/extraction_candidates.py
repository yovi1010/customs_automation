"""Strict candidate response contracts for layout-aware invoice extraction."""

from __future__ import annotations

import json
from decimal import Decimal
from enum import StrEnum
from typing import Literal, TypeAlias

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, model_validator, create_model

from customs_assistant.batch.document_intelligence.extraction_evidence import (
    EvidenceRegionKind,
    ExtractionEvidenceChunk,
    ExtractionEvidencePack,
    ExtractionEvidenceRegion,
)

CANDIDATE_RESPONSE_VERSION = "primary-invoice-candidates.v1"
CANDIDATE_EXTRACTOR_PROFILE = "candidate_r4.layout_agent.v2"
CANDIDATE_EXTRACTOR_PROFILES = frozenset({"candidate_r4.layout_agent.v1", CANDIDATE_EXTRACTOR_PROFILE})

CandidateScalar: TypeAlias = str | int | float | bool | None


class CandidateRowDispositionKind(StrEnum):
    """Closed row dispositions returned by the candidate-generation agent."""

    CANDIDATE = "candidate"
    NON_GOODS = "non_goods"
    DUPLICATE = "duplicate"
    UNRESOLVED = "unresolved"
    NOT_FOUND = "not_found"


class CandidateFieldValue(BaseModel):
    """One source-cited header, total, or alternative field candidate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str = Field(min_length=1)
    value: CandidateScalar
    source_excerpt: str = Field(default="", max_length=500)
    observation_ids: tuple[str, ...] = ()
    confidence: Decimal = Field(default=Decimal("0.65"), ge=0, le=1)
    reason_code: str = Field(
        default="source_candidate",
        pattern=r"^[a-z][a-z0-9_]{0,95}$",
    )

    @model_validator(mode="after")
    def _validate_citations(self) -> CandidateFieldValue:
        if len(self.observation_ids) != len(set(self.observation_ids)):
            raise ValueError("candidate field observation IDs must be unique")
        return self


class CandidateInvoiceRow(BaseModel):
    """One non-authoritative invoice row proposal using schema-owned columns."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    description: str = ""
    quantity: CandidateScalar = Field(
        default=None,
        description="Prefer a string containing the exact printed quantity token; keep its unit separate.",
    )
    unit: str | None = None
    package_count: CandidateScalar = Field(
        default=None,
        description="Prefer a string containing the exact printed package-count token.",
    )
    package_form: str | None = None
    unit_price: CandidateScalar = Field(
        default=None,
        description="Prefer a string containing the exact printed numeric token; keep currency and price basis separate.",
    )
    unit_price_unit: str | None = Field(
        default=None,
        description="Explicit printed price denominator, e.g. ton in Unit Price (Ton). Never infer from arithmetic.",
    )
    line_value: CandidateScalar = Field(
        default=None,
        description="Prefer a string containing the exact printed line-value token.",
    )
    currency: str | None = None
    origin_country: str | None = None
    document_hs_code: str | None = None
    trade_name: str | None = None
    material_family: str | None = None
    polymer_type: str | None = None
    product_form: str | None = None
    grade_or_application: str | None = None
    article_dimensions_present: bool | None = None
    finished_article_indicators: tuple[str, ...] = ()
    primary_form_indicators: tuple[str, ...] = ()
    not_found_keys: tuple[str, ...] = ()
    source_excerpt: str = Field(default="", max_length=500)
    confidence: Decimal = Field(default=Decimal("0.65"), ge=0, le=1)


class CandidateRowDisposition(BaseModel):
    """One exhaustive disposition for a source row in a prompt chunk."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_region_id: str = Field(pattern=r"^region-[0-9a-f]{24}$")
    disposition: CandidateRowDispositionKind
    observation_ids: tuple[str, ...] = Field(
        min_length=1,
        validation_alias=AliasChoices("source_observation_ids", "observation_ids"),
    )
    candidate: CandidateInvoiceRow | None = None
    duplicate_of_source_region_id: str | None = Field(
        default=None,
        pattern=r"^region-[0-9a-f]{24}$",
        validation_alias=AliasChoices(
            "duplicate_of_source_region_id",
            "duplicate_of_inventory_row_id",
        ),
    )
    reason_code: str = Field(
        default="source_row_candidate",
        pattern=r"^[a-z][a-z0-9_]{0,95}$",
    )

    @model_validator(mode="after")
    def _validate_disposition(self) -> CandidateRowDisposition:
        if len(self.observation_ids) != len(set(self.observation_ids)):
            raise ValueError("row observation IDs must be unique")
        has_candidate = self.candidate is not None
        if self.disposition in {
            CandidateRowDispositionKind.CANDIDATE,
            CandidateRowDispositionKind.DUPLICATE,
        } and not has_candidate:
            raise ValueError("candidate and duplicate dispositions require a row candidate")
        if self.disposition not in {
            CandidateRowDispositionKind.CANDIDATE,
            CandidateRowDispositionKind.DUPLICATE,
            CandidateRowDispositionKind.NON_GOODS,
        } and has_candidate:
            raise ValueError("unresolved and not-found dispositions cannot carry a row candidate")
        if self.disposition == CandidateRowDispositionKind.DUPLICATE:
            if not self.duplicate_of_source_region_id:
                raise ValueError("duplicate disposition requires its source-row reference")
            if self.duplicate_of_source_region_id == self.source_region_id:
                raise ValueError("a source row cannot duplicate itself")
        elif self.duplicate_of_source_region_id is not None:
            raise ValueError("only duplicate dispositions may reference another row")
        return self


class CandidateChunkResponse(BaseModel):
    """Versioned, strict JSON response for one bounded evidence chunk."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["primary-invoice-candidates.v1"] = CANDIDATE_RESPONSE_VERSION
    chunk_id: str | None = Field(
        default=None,
        pattern=r"^evidence-chunk-[0-9a-f]{24}$",
    )
    document_type: Literal["commercial_invoice"] = "commercial_invoice"
    role: Literal["primary_goods_invoice"] = "primary_goods_invoice"
    fields: tuple[CandidateFieldValue, ...] = ()
    totals: tuple[CandidateFieldValue, ...] = ()
    alternatives: tuple[CandidateFieldValue, ...] = ()
    row_dispositions: tuple[CandidateRowDisposition, ...] = Field(
        default=(),
        validation_alias=AliasChoices("row_responses", "row_dispositions"),
    )
    not_found_keys: tuple[str, ...] = ()
    source_notes: tuple[str, ...] = ()
    confidence: Decimal = Field(default=Decimal("0.65"), ge=0, le=1)
    output_complete: bool = True
    omitted_source_region_ids: tuple[str, ...] = Field(
        default=(),
        validation_alias=AliasChoices(
            "omitted_source_region_ids",
            "omitted_source_row_ids",
        ),
    )

    @model_validator(mode="after")
    def _validate_unique_entries(self) -> CandidateChunkResponse:
        row_ids = [item.source_region_id for item in self.row_dispositions]
        if len(row_ids) != len(set(row_ids)):
            raise ValueError("a chunk may disposition a source row only once")
        selected_keys = [item.key for item in [*self.fields, *self.totals]]
        if len(selected_keys) != len(set(selected_keys)):
            raise ValueError("selected candidate keys must be unique within a chunk")
        if len(self.omitted_source_region_ids) != len(set(self.omitted_source_region_ids)):
            raise ValueError("omitted source row IDs must be unique")
        if self.output_complete and self.omitted_source_region_ids:
            raise ValueError("complete output cannot declare omitted source rows")
        return self


def candidate_response_model(
    pack: ExtractionEvidencePack, chunk: ExtractionEvidenceChunk,
    allowed_field_keys: set[str],
) -> type[CandidateChunkResponse]:
    """Constrain wire IDs and keys to this chunk before provider generation.

    The ordinary response contract still validates persisted/legacy responses.
    Numeric wire fields require printed strings so JSON floats cannot erase scale.
    """
    regions = [pack.region_by_id(key) for key in (*chunk.overlap_region_ids, *chunk.region_ids)]
    observations = tuple(sorted({key for region in regions for key in region.observation_ids}))
    row_ids = tuple(sorted(region.region_id for region in regions
        if region.kind in {EvidenceRegionKind.TABLE_HEADER, EvidenceRegionKind.TABLE_ROW}))
    key_type = Literal[tuple(sorted(allowed_field_keys))] if allowed_field_keys else str
    observation_type = Literal[observations] if observations else str
    row_type = Literal[row_ids] if row_ids else str
    field_model = create_model("ChunkCandidateField", __base__=CandidateFieldValue,
        key=(key_type, ...), observation_ids=(tuple[observation_type, ...], ()))
    excerpts = tuple(dict.fromkeys(region.text[:500] for region in regions if region.region_id in row_ids))
    excerpt_type = Literal[excerpts] if excerpts else str
    row_values = create_model("ChunkInvoiceRow", __base__=CandidateInvoiceRow,
        source_excerpt=(excerpt_type, ...),
        **{name: (str | None, Field(default=None, description="Exact printed numeric token as a string; null if absent."))
           for name in ("quantity", "unit_price", "line_value", "package_count")})
    row_model = create_model("ChunkRowDisposition", __base__=CandidateRowDisposition,
        source_region_id=(row_type, ...),
        observation_ids=(tuple[observation_type, ...], Field(min_length=1,
            validation_alias=AliasChoices("source_observation_ids", "observation_ids"))),
        candidate=(row_values | None, None),
        duplicate_of_source_region_id=(row_type | None, None))
    return create_model("InventoryBoundCandidateResponse", __base__=CandidateChunkResponse,
        chunk_id=(Literal[chunk.chunk_id], chunk.chunk_id),
        fields=(tuple[field_model, ...], ()), totals=(tuple[field_model, ...], ()),
        alternatives=(tuple[field_model, ...], ()), not_found_keys=(tuple[key_type, ...], ()),
        row_dispositions=(tuple[row_model, ...], Field(default=(),
            validation_alias=AliasChoices("row_responses", "row_dispositions"))),
        omitted_source_region_ids=(tuple[row_type, ...], ()))


class CandidateChunkValidation(BaseModel):
    """Validated response plus stable review issues at the provider boundary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    response: CandidateChunkResponse | None = None
    issue_codes: tuple[str, ...] = ()
    validation_error_paths: tuple[str, ...] = ()


def _safe_validation_location(item: dict[str, object]) -> tuple[str | int, ...]:
    """Return a bounded schema location without leaking untrusted property names."""

    raw_location = item.get("loc", ())
    if not isinstance(raw_location, (list, tuple)):
        return ()
    location = [part if isinstance(part, (str, int)) else "$invalid" for part in raw_location]
    if item.get("type") == "extra_forbidden" and location:
        location[-1] = "$unknown_field"
    return tuple(location)


def parse_and_validate_candidate_chunk(
    raw: str,
    *,
    pack: ExtractionEvidencePack,
    chunk: ExtractionEvidenceChunk,
    allowed_field_keys: set[str],
) -> CandidateChunkValidation:
    """Parse one strict response and reject unknown schema or source citations."""

    if not raw.strip():
        return CandidateChunkValidation(issue_codes=("candidate_response_empty",))
    try:
        payload = json.loads(raw, parse_float=Decimal)
        if not isinstance(payload, dict):
            raise ValueError("candidate response must be an object")
        unknown_candidate_key = _unknown_candidate_key(payload)
        if unknown_candidate_key is not None:
            return CandidateChunkValidation(
                issue_codes=("unknown_schema_field",),
                validation_error_paths=("row_responses.*.$unknown_field",),
            )
        response = CandidateChunkResponse.model_validate(payload)
    except json.JSONDecodeError:
        return CandidateChunkValidation(
            issue_codes=("candidate_response_invalid",),
            validation_error_paths=("response_json",),
        )
    except ValidationError as exc:
        paths = tuple(
            dict.fromkeys(
                ".".join(
                    f"[{part}]" if isinstance(part, int) else str(part)
                    for part in _safe_validation_location(item)
                )[:160]
                for item in exc.errors(
                    include_url=False,
                    include_context=False,
                    include_input=False,
                )
                if item.get("loc")
            )
        )[:32]
        return CandidateChunkValidation(
            issue_codes=("candidate_response_invalid",),
            validation_error_paths=paths or ("response_schema",),
        )
    except ValueError:
        return CandidateChunkValidation(
            issue_codes=("candidate_response_invalid",),
            validation_error_paths=("response_root",),
        )
    issues: list[str] = []
    if response.chunk_id is not None and response.chunk_id != chunk.chunk_id:
        issues.append("candidate_chunk_id_unknown")

    cited_regions = [
        pack.region_by_id(region_id)
        for region_id in (*chunk.overlap_region_ids, *chunk.region_ids)
    ]
    known_observations = {
        observation_id
        for region in cited_regions
        for observation_id in region.observation_ids
    }
    known_regions = {
        region.region_id: region
        for region in cited_regions
        if region.kind in {EvidenceRegionKind.TABLE_HEADER, EvidenceRegionKind.TABLE_ROW}
    }
    primary_required_rows = {
        region.region_id
        for region_id in chunk.region_ids
        for region in (pack.region_by_id(region_id),)
        if region.kind in {EvidenceRegionKind.TABLE_HEADER, EvidenceRegionKind.TABLE_ROW}
        and region.fragment_index == 1
    }

    candidate_keys = {
        item.key
        for item in [*response.fields, *response.totals, *response.alternatives]
    }
    if candidate_keys - allowed_field_keys or set(response.not_found_keys) - allowed_field_keys:
        issues.append("candidate_schema_key_unknown")
    all_citations = {
        observation_id
        for item in [*response.fields, *response.totals, *response.alternatives]
        for observation_id in item.observation_ids
    }
    all_citations.update(
        observation_id
        for item in response.row_dispositions
        for observation_id in item.observation_ids
    )
    if all_citations - known_observations:
        issues.append("candidate_observation_unknown")
    response_row_ids = {item.source_region_id for item in response.row_dispositions}
    if response_row_ids - set(known_regions):
        issues.append("candidate_source_row_unknown")
    if set(response.omitted_source_region_ids) - set(known_regions):
        issues.append("candidate_omitted_source_row_unknown")
    if primary_required_rows - response_row_ids - set(response.omitted_source_region_ids):
        issues.append("candidate_row_disposition_missing")
    if not response.output_complete or response.omitted_source_region_ids:
        issues.append("candidate_output_partial")
    for item in response.row_dispositions:
        region = known_regions.get(item.source_region_id)
        if region is None:
            continue
        canonical_observation = region.observation_ids[0]
        if canonical_observation not in item.observation_ids:
            issues.append("candidate_row_anchor_missing")
        if (
            item.duplicate_of_source_region_id is not None
            and item.duplicate_of_source_region_id not in known_regions
        ):
            issues.append("candidate_duplicate_source_unknown")
    fatal = {
        "candidate_chunk_id_unknown",
        "candidate_schema_key_unknown",
        "candidate_observation_unknown",
        "candidate_source_row_unknown",
        "candidate_omitted_source_row_unknown",
        "candidate_duplicate_source_unknown",
        "candidate_row_anchor_missing",
    }
    normalized_issues = tuple(dict.fromkeys(issues))
    if fatal & set(normalized_issues):
        translated = tuple(
            "unknown_source_observation_id"
            if issue == "candidate_observation_unknown"
            else "unknown_schema_field"
            if issue == "candidate_schema_key_unknown"
            else issue
            for issue in normalized_issues
        )
        return CandidateChunkValidation(issue_codes=translated)
    return CandidateChunkValidation(
        response=response,
        issue_codes=normalized_issues,
    )


def candidate_row_regions(pack: ExtractionEvidencePack) -> tuple[ExtractionEvidenceRegion, ...]:
    """Return unique table-row inventory regions in deterministic source order."""

    rows: list[ExtractionEvidenceRegion] = []
    seen: set[str] = set()
    for region in pack.regions:
        if (
            region.source_row_id
            and region.kind in {EvidenceRegionKind.TABLE_HEADER, EvidenceRegionKind.TABLE_ROW}
            and region.fragment_index == 1
            and region.source_row_id not in seen
        ):
            seen.add(region.source_row_id)
            rows.append(region)
    return tuple(rows)


def _unknown_candidate_key(payload: dict[str, object]) -> str | None:
    """Return the first row-candidate key outside the strict review contract."""

    allowed = set(CandidateInvoiceRow.model_fields)
    raw_rows = payload.get("row_responses", payload.get("row_dispositions", ()))
    if not isinstance(raw_rows, list):
        return None
    for raw_row in raw_rows:
        if not isinstance(raw_row, dict):
            continue
        candidate = raw_row.get("candidate")
        if not isinstance(candidate, dict):
            continue
        unknown = set(candidate) - allowed
        if unknown:
            return sorted(unknown)[0]
    return None
