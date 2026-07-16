"""Immutable document observations and exact customs number contracts."""

from __future__ import annotations

import hashlib
import json
import re
import warnings
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _ImmutableContract(BaseModel):
    """Strict immutable base for persisted evidence contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ObservationSource(_ImmutableContract):
    """Exact source span and geometry for one extracted observation."""

    artifact_id: str
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_id: str
    page_id: str
    page_number: int = Field(ge=1)
    table_id: str | None = None
    cell_id: str | None = None
    token_ids: tuple[str, ...] = ()
    character_span: tuple[int, int]
    source_text_length: int = Field(ge=0)
    polygon: tuple[tuple[float, float], ...] | None = None

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        """Reject reversed/out-of-bounds spans and non-normalized polygons."""

        start, end = self.character_span
        if start < 0 or end <= start or end > self.source_text_length:
            raise ValueError("character_span must be ordered and within source_text_length")
        if self.polygon is not None and (
            len(self.polygon) < 3
            or any(coordinate < 0.0 or coordinate > 1.0 for point in self.polygon for coordinate in point)
        ):
            raise ValueError("polygon must contain at least three normalized points")
        return self


class ObservationDerivation(_ImmutableContract):
    """Transformation lineage from immutable parent observations."""

    parent_observation_ids: tuple[str, ...] = Field(min_length=1)
    operation: str
    version: str
    parameters_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class Observation(_ImmutableContract):
    """Content-addressed machine observation that never stores review edits."""

    schema_version: str = "document_observation.v1"
    observation_id: str
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source: ObservationSource
    field_key: str
    raw_value: str
    normalized_value: str | None = None
    confidence: Decimal = Field(ge=0, le=1)
    extractor: str
    extractor_version: str
    config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime
    derivation: ObservationDerivation | None = None
    superseded_by: str | None = None

    @classmethod
    def create(
        cls,
        *,
        source: ObservationSource,
        field_key: str,
        raw_value: str,
        normalized_value: str | None,
        confidence: Decimal | str,
        extractor: str,
        extractor_version: str,
        config_sha256: str,
        created_at: datetime | None = None,
        derivation: ObservationDerivation | None = None,
        superseded_by: str | None = None,
    ) -> Self:
        """Build deterministic identity from source, value, and extractor inputs."""

        identity = {
            "schema_version": "document_observation.v1",
            "source": source.model_dump(mode="json"),
            "field_key": field_key,
            "raw_value": raw_value,
            "normalized_value": normalized_value,
            "extractor": extractor,
            "extractor_version": extractor_version,
            "config_sha256": config_sha256,
            "derivation": derivation.model_dump(mode="json") if derivation else None,
        }
        digest = _stable_sha256(identity)
        return cls(
            observation_id=f"obs-{digest[:24]}",
            content_sha256=digest,
            source=source,
            field_key=field_key,
            raw_value=raw_value,
            normalized_value=normalized_value,
            confidence=Decimal(str(confidence)),
            extractor=extractor,
            extractor_version=extractor_version,
            config_sha256=config_sha256,
            created_at=created_at or datetime.now(UTC),
            derivation=derivation,
            superseded_by=superseded_by,
        )


class ExactCustomsNumber(_ImmutableContract):
    """Exact parsed number retaining its token and locale decision."""

    schema_version: str = "exact_customs_number.v1"
    raw_token: str
    canonical: str | None
    value: Decimal | None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    scale: int | None = Field(default=None, ge=0)
    locale: str | None = None
    ambiguous: bool = False
    requires_review: bool = False
    currency_mismatch: bool = False
    rounding_applied: bool = False
    migrated_from_float: bool = False

    @classmethod
    def parse(
        cls,
        raw_token: str,
        *,
        locale: str | None,
        currency: str | None = None,
    ) -> Self:
        """Parse common EU/US numeric tokens without binary float conversion."""

        token = raw_token.strip()
        negative_parentheses = token.startswith("(") and token.endswith(")")
        if negative_parentheses:
            token = token[1:-1].strip()
        compact = token.replace("\u00a0", "").replace(" ", "").replace("'", "")
        locale_key = (locale or "").lower()
        decimal_separator: str | None
        ambiguous = False
        if "," in compact and "." in compact:
            decimal_separator = "," if compact.rfind(",") > compact.rfind(".") else "."
        elif "," in compact:
            if not locale:
                decimal_separator = None
                ambiguous = bool(re.fullmatch(r"[-+]?\d{1,3},\d{3}", compact))
                if not ambiguous:
                    decimal_separator = ","
            else:
                decimal_separator = "," if not locale_key.startswith("en") else None
        elif "." in compact:
            decimal_separator = "," if locale_key in {"de-de", "bg-bg", "tr-tr"} else "."
        else:
            decimal_separator = None
        if ambiguous:
            return cls(
                raw_token=raw_token,
                canonical=None,
                value=None,
                currency=currency,
                locale=locale,
                ambiguous=True,
                requires_review=True,
            )
        normalized = compact
        if decimal_separator == ",":
            normalized = normalized.replace(".", "").replace(",", ".")
        elif decimal_separator == ".":
            normalized = normalized.replace(",", "")
        else:
            normalized = normalized.replace(",", "").replace(".", "")
        if negative_parentheses and not normalized.startswith("-"):
            normalized = f"-{normalized}"
        try:
            value = Decimal(normalized)
        except InvalidOperation as exc:
            raise ValueError("raw_token is not a supported customs number") from exc
        canonical = format(value, "f")
        return cls(
            raw_token=raw_token,
            canonical=canonical,
            value=value,
            currency=currency,
            scale=_decimal_scale(value),
            locale=locale,
        )

    @classmethod
    def from_legacy_float(
        cls,
        value: float,
        *,
        currency: str | None = None,
        emit_warning: bool = True,
    ) -> Self:
        """Migrate a legacy float through its shortest decimal representation."""

        if emit_warning:
            warnings.warn(
                "Migrated legacy binary float into exact customs number contract; review source precision.",
                UserWarning,
                stacklevel=2,
            )
        decimal_value = Decimal(str(value))
        return cls(
            raw_token="[legacy-float]",
            canonical=format(decimal_value, "f"),
            value=decimal_value,
            currency=currency,
            scale=_decimal_scale(decimal_value),
            locale=None,
            requires_review=True,
            migrated_from_float=True,
        )

    def quantize(self, scale: Decimal, *, currency: str | None = None) -> Self:
        """Return an explicitly rounded copy, preserving mismatch state."""

        if self.value is None:
            return self
        rounded = self.value.quantize(scale, rounding=ROUND_HALF_UP)
        target_currency = currency or self.currency
        return self.model_copy(
            update={
                "canonical": format(rounded, "f"),
                "value": rounded,
                "currency": target_currency,
                "scale": _decimal_scale(rounded),
                "currency_mismatch": bool(currency and self.currency and currency != self.currency),
                "rounding_applied": rounded != self.value,
            }
        )


class ObservationCandidate(_ImmutableContract):
    """Machine proposal kept separate from immutable source evidence."""

    candidate_id: str
    field_key: str
    proposed_value: str
    observation_ids: tuple[str, ...] = Field(min_length=1)
    confidence: Decimal = Field(ge=0, le=1)


class ExtractionSourceRowIdentity(_ImmutableContract):
    """Stable source coordinates used to identify one extracted document row."""

    document_id: str = Field(min_length=1)
    segment_id: str | None = None
    page_id: str | None = None
    page_number: int | None = Field(default=None, ge=1)
    table_id: str | None = None
    row_number: int | None = Field(default=None, ge=1)
    line_number: int | None = Field(default=None, ge=1)
    cell_ids: tuple[str, ...] = ()
    token_ids: tuple[str, ...] = ()
    character_span: tuple[int, int] | None = None

    @model_validator(mode="after")
    def validate_source_position(self) -> Self:
        """Require a row-, line-, cell-, token-, or character-level anchor."""

        if not any(
            (
                self.row_number is not None,
                self.line_number is not None,
                bool(self.cell_ids),
                bool(self.token_ids),
                self.character_span is not None,
            )
        ):
            raise ValueError("source row identity requires a stable row position")
        if self.character_span is not None:
            start, end = self.character_span
            if start < 0 or end <= start:
                raise ValueError("character_span must be ordered and non-negative")
        return self


def build_extraction_source_row_id(identity: ExtractionSourceRowIdentity) -> str:
    """Return a stable ID derived only from source document row coordinates."""

    return f"source-row-{_source_row_digest(identity)[:24]}"


def build_extraction_observation_id(identity: ExtractionSourceRowIdentity) -> str:
    """Return a stable observation reference for a source row identity."""

    return f"obs-{_source_row_digest(identity)[:24]}"


def build_extraction_candidate_id(
    identity: ExtractionSourceRowIdentity,
    *,
    candidate_kind: str,
) -> str:
    """Return a stable candidate ID without hashing descriptions or values."""

    payload = {
        "candidate_kind": candidate_kind,
        "source_row": identity.model_dump(mode="json"),
    }
    return f"candidate-{_stable_sha256(payload)[:24]}"


def _source_row_digest(identity: ExtractionSourceRowIdentity) -> str:
    """Return the canonical digest for one source row identity."""

    return _stable_sha256(
        {
            "schema_version": "extraction_source_row.v1",
            "source_row": identity.model_dump(mode="json"),
        }
    )


class ReviewedObservationFact(_ImmutableContract):
    """Reviewed fact whose citations are validated at promotion time."""

    fact_id: str
    field_key: str
    value: str
    observation_ids: tuple[str, ...] = Field(min_length=1)
    reviewer_command_id: str
    known_observation_ids: frozenset[str] = Field(exclude=True, min_length=1)

    @model_validator(mode="after")
    def validate_citations(self) -> Self:
        """Reject facts that cite observations absent from the packet."""

        unknown = set(self.observation_ids) - self.known_observation_ids
        if unknown:
            raise ValueError(f"unknown observation citation: {sorted(unknown)[0]}")
        return self

    @classmethod
    def promote(
        cls,
        *,
        fact_id: str,
        field_key: str,
        value: str,
        observation_ids: list[str],
        observations: list[Observation],
        reviewer_command_id: str,
    ) -> Self:
        """Promote a reviewed value after validating packet observation IDs."""

        return cls(
            fact_id=fact_id,
            field_key=field_key,
            value=value,
            observation_ids=tuple(observation_ids),
            reviewer_command_id=reviewer_command_id,
            known_observation_ids=frozenset(item.observation_id for item in observations),
        )


def _stable_sha256(payload: dict[str, object]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _decimal_scale(value: Decimal) -> int:
    exponent = value.as_tuple().exponent
    return max(-exponent, 0) if isinstance(exponent, int) else 0
