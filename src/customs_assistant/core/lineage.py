"""Decision lineage helpers for stable audit identifiers."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel


def _stable_value(value: object) -> object:
    """Convert supported values into deterministic JSON-serialisable data.

    Args:
        value: Value to normalise before hashing.

    Returns:
        A deterministic representation suitable for ``json.dumps``.

    Raises:
        TypeError: If a value cannot be represented deterministically.
    """
    if isinstance(value, BaseModel):
        return _stable_value(value.model_dump(mode="json"))
    if isinstance(value, datetime):
        normalised = value.astimezone(UTC) if value.tzinfo else value
        return normalised.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(k): _stable_value(v) for k, v in sorted(value.items())}
    if isinstance(value, list | tuple):
        return [_stable_value(v) for v in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    raise TypeError(f"Unsupported decision lineage value: {type(value).__name__}")


def compute_decision_id(
    *,
    domain: str,
    input_fields: Mapping[str, object],
    result_fields: Mapping[str, object],
    model_id: str,
    prompt_sha: str,
    content_version: str,
    decided_at: datetime,
) -> str:
    """Compute a stable audit identifier for a model-backed decision.

    Args:
        domain: Decision domain, such as ``classification`` or ``valuation``.
        input_fields: Stable input facts used to reach the decision.
        result_fields: Stable result facts produced by the decision.
        model_id: Model identifier used for the decision.
        prompt_sha: Prompt fingerprint used for the decision.
        content_version: TARIC, agreement, or other content version used.
        decided_at: Timestamp recorded for the decision.

    Returns:
        A prefixed SHA-256 based identifier.

    Raises:
        TypeError: If inputs contain unsupported values.
    """
    payload = {
        "domain": domain,
        "inputs": input_fields,
        "result": result_fields,
        "model_id": model_id,
        "prompt_sha": prompt_sha,
        "content_version": content_version,
        "decided_at": decided_at,
    }
    canonical = json.dumps(
        _stable_value(payload),
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
    return f"{domain}-{digest}"
