"""Deterministic product-origin precedence for persisted draft line items."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from customs_assistant.batch.models import BatchReviewerOverrideRecord, ProcessedLineItem
from customs_assistant.core.countries import normalize_country_code

OriginCountrySource = Literal["source", "packet_default", "explicit"]


@dataclass(frozen=True)
class EffectiveOrigin:
    """Resolved product-origin value and the persisted precedence source."""

    country: str | None
    source: OriginCountrySource
    is_explicit: bool


def latest_explicit_origin_override(
    item: ProcessedLineItem,
) -> BatchReviewerOverrideRecord | None:
    """Return the latest line-level origin decision retained in item history."""

    for record in reversed(item.origin_override_records):
        if record.field_path == "origin_country" and record.scope == "item":
            return record
    return None


def effective_origin(
    item: ProcessedLineItem,
    *,
    packet_default: str | None = None,
) -> EffectiveOrigin:
    """Apply line decision, line source, packet default, then unknown precedence.

    ``new_value=None`` in the append-only override history is an explicit
    unknown; it deliberately does not fall through to either source or packet
    values.  Legacy items without the source marker keep their existing value
    as a conservative line-specific source.
    """

    explicit = latest_explicit_origin_override(item)
    if explicit is not None:
        return EffectiveOrigin(
            country=_normalized_country(explicit.new_value),
            source="explicit",
            is_explicit=True,
        )

    source = _origin_source(item)
    if source == "explicit":
        return EffectiveOrigin(
            country=_normalized_country(item.origin_country),
            source="explicit",
            is_explicit=True,
        )
    if source == "packet_default":
        return EffectiveOrigin(
            country=_normalized_country(packet_default),
            source="packet_default",
            is_explicit=False,
        )

    line_origin = _normalized_country(item.origin_country)
    # Historical persisted rows did not retain a source-row identity or an
    # inheritance marker.  When a packet default is available, preserve their
    # established Diffs behavior rather than falsely treating the opaque value
    # as line evidence.  New rows carry ``source_line_id`` and stay source-led.
    inherited = _normalized_country(packet_default)
    if line_origin is not None and not item.source_line_id and inherited is not None:
        return EffectiveOrigin(
            country=inherited,
            source="packet_default",
            is_explicit=False,
        )
    if line_origin is not None:
        return EffectiveOrigin(
            country=line_origin,
            source="source",
            is_explicit=False,
        )
    if inherited is not None:
        return EffectiveOrigin(
            country=inherited,
            source="packet_default",
            is_explicit=False,
        )
    return EffectiveOrigin(country=None, source="source", is_explicit=False)


def apply_effective_origin(
    item: ProcessedLineItem,
    *,
    packet_default: str | None = None,
) -> bool:
    """Write the effective origin and source marker to one persisted item.

    Returns:
        Whether the effective country changed.  Callers use this to avoid
        repeating duty lookups during navigation or duplicate Continue actions.
    """

    previous = _normalized_country(item.origin_country)
    resolved = effective_origin(item, packet_default=packet_default)
    item.origin_country = resolved.country
    item.origin_country_source = resolved.source
    return previous != resolved.country


def _origin_source(item: ProcessedLineItem) -> OriginCountrySource:
    value = str(getattr(item, "origin_country_source", "source") or "source")
    if value in {"source", "packet_default", "explicit"}:
        return value  # type: ignore[return-value]
    return "source"


def _normalized_country(value: object) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    normalized = normalize_country_code(text)
    if normalized is not None:
        return normalized
    return text.upper() if len(text) == 2 and text.isalpha() else None
