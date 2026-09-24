"""Bounded, evidence-cited origin recommendations for batch review."""

from __future__ import annotations

import json
import re
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.core.config import LLMProvider as ConfigLLMProvider, ModelConfig
from customs_assistant.core.llm_providers import BaseLLMProvider, get_llm_provider
from customs_assistant.core.countries import normalize_country_code


class OriginRecommendationEvidence(BaseModel):
    """One dossier fact or retrieved rule available to the recommendation step."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: str
    kind: Literal["observation", "rule"]
    label: str
    value: str
    origin_evidence_kind: Literal[
        "country_marking",
        "non_preferential",
        "preferential_statement",
        "origin_declaration",
        "movement_evidence",
        "rex_identity",
        "other",
    ] | None = None


class BatchOriginRecommendationRequest(BaseModel):
    """Snapshot and line scoped evidence for an advisory origin recommendation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    current_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    line_id: str
    group_id: str | None = None
    goods_description: str
    deterministic_status: str
    evidence: tuple[OriginRecommendationEvidence, ...] = ()


class BatchOriginRecommendation(BaseModel):
    """Advisory distinction between origin claims, movement and missing evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    line_id: str
    group_id: str | None = None
    status: Literal["recommended", "abstained", "not_checked"] = "not_checked"
    stated_country_of_origin: str | None = None
    supported_non_preferential_origin: str | None = None
    potential_preference_country: str | None = None
    movement_status: Literal["supported", "not_supported", "not_checked"] = "not_checked"
    missing_evidence: tuple[str, ...] = ()
    observation_citations: tuple[str, ...] = ()
    rule_citations: tuple[str, ...] = ()
    reason: str = "Origin recommendation was not checked."


class _RecommendationPayload(BaseModel):
    """Untrusted model payload before evidence validation."""

    status: Literal["recommended", "abstained"]
    stated_country_of_origin: str | None = None
    supported_non_preferential_origin: str | None = None
    potential_preference_country: str | None = None
    movement_status: Literal["supported", "not_supported", "not_checked"]
    missing_evidence: list[str] = Field(default_factory=list)
    observation_citations: list[str] = Field(default_factory=list)
    rule_citations: list[str] = Field(default_factory=list)
    reason: str


class OriginRecommendationProvider(Protocol):
    """Minimal provider interface used by offline tests."""

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        *,
        json_mode: bool = False,
    ) -> str:
        """Generate a recommendation payload."""


_SYSTEM = """You provide a bounded origin recommendation for human review.
Use only supplied evidence IDs. Never infer origin from seller or dispatch location.
REX identity alone is not proof of origin. A.TR proves movement/free circulation,
not preferential origin. Keep stated origin, supported non-preferential origin,
potential preference, movement, and missing evidence distinct. Do not decide
eligibility: the deterministic result shown is authoritative for eligibility.
Return JSON matching the requested fields. Cite observations for factual claims
and retrieved rules for any potential preference claim. Abstain when unsupported."""

_ORIGIN_VALUE_MARKERS = (
    re.compile(r"\bmade\s+in\s+(.+)", re.IGNORECASE),
    re.compile(r"\bproduced\s+in\s+(.+)", re.IGNORECASE),
    re.compile(r"\bgrown\s+in\s+(.+)", re.IGNORECASE),
    re.compile(r"\boriginating\s+in\s+(.+)", re.IGNORECASE),
    re.compile(r"\bcountry\s+of\s+origin\s*[:=]?\s*(.+)", re.IGNORECASE),
    re.compile(r"\borigin\s*[:=]\s*(.+)", re.IGNORECASE),
)
_COUNTRY_WORDS = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+")
_ORIGIN_CLAIM_KINDS = frozenset(
    {"country_marking", "non_preferential", "preferential_statement", "origin_declaration"}
)


async def recommend_batch_origin(
    request: BatchOriginRecommendationRequest,
    *,
    provider: OriginRecommendationProvider | None = None,
) -> BatchOriginRecommendation:
    """Return a bounded recommendation, rejecting stale or fabricated citations."""

    evidence_by_id = {item.evidence_id: item for item in request.evidence}
    if request.snapshot_sha256 != request.current_snapshot_sha256:
        return _unchecked(request, "Origin dossier belongs to a stale packet snapshot.")
    if not any(item.kind == "observation" for item in request.evidence):
        return _unchecked(request, "No in-packet origin observations were available.")
    if not any(item.kind == "rule" for item in request.evidence):
        return _unchecked(request, "No retrieved origin rule evidence was available.")
    prompt = json.dumps(
        {
            "snapshot_sha256": request.snapshot_sha256,
            "line_id": request.line_id,
            "group_id": request.group_id,
            "goods_description": request.goods_description,
            "deterministic_eligibility_status": request.deterministic_status,
            "evidence": [item.model_dump(mode="json") for item in request.evidence],
            "required_output_fields": list(_RecommendationPayload.model_fields),
        },
        ensure_ascii=False,
    )
    try:
        if provider is None:
            config = ModelConfig(
                provider=ConfigLLMProvider.OPENAI,
                model="gpt-6-luna",
                temperature=0.0,
                max_tokens=1200,
            )
            provider = get_llm_provider(config=config)
        raw = await provider.generate(prompt, system=_SYSTEM, json_mode=True)
        payload = _RecommendationPayload.model_validate_json(raw)
    except Exception:
        return _unchecked(request, "Origin recommendation provider was unavailable or returned invalid output.")

    observation_ids = tuple(dict.fromkeys(payload.observation_citations))
    rule_ids = tuple(dict.fromkeys(payload.rule_citations))
    if any(evidence_by_id.get(item) is None or evidence_by_id[item].kind != "observation" for item in observation_ids):
        return _unchecked(request, "Origin recommendation cited an unknown observation.")
    if any(evidence_by_id.get(item) is None or evidence_by_id[item].kind != "rule" for item in rule_ids):
        return _unchecked(request, "Origin recommendation cited an unknown rule.")
    substantive_claim = bool(
        payload.stated_country_of_origin
        or payload.supported_non_preferential_origin
        or payload.potential_preference_country
        or payload.movement_status == "supported"
    )
    if substantive_claim and not observation_ids:
        return _unchecked(request, "Origin recommendation made a claim without packet citations.")
    if substantive_claim and not rule_ids:
        return _unchecked(request, "Origin recommendation made a claim without retrieved-rule citations.")
    if payload.potential_preference_country and not rule_ids:
        return _unchecked(request, "Potential preference claim has no retrieved-rule citation.")
    cited_kinds = {evidence_by_id[item].origin_evidence_kind for item in observation_ids}
    if payload.potential_preference_country and not cited_kinds.intersection(
        {"country_marking", "non_preferential", "preferential_statement", "origin_declaration"}
    ):
        return _unchecked(request, "Potential preference claim relies only on movement or REX identity evidence.")
    if payload.supported_non_preferential_origin and not cited_kinds.intersection(
        {"country_marking", "non_preferential"}
    ):
        return _unchecked(request, "Non-preferential origin claim lacks origin evidence.")
    if payload.movement_status == "supported" and "movement_evidence" not in cited_kinds:
        return _unchecked(request, "Movement claim lacks movement evidence.")
    normalized_country_claims: dict[str, str | None] = {
        "stated_country_of_origin": _normalize_country_claim(payload.stated_country_of_origin),
        "supported_non_preferential_origin": _normalize_country_claim(
            payload.supported_non_preferential_origin
        ),
        "potential_preference_country": _normalize_country_claim(payload.potential_preference_country),
    }
    for claim_field, country_code in normalized_country_claims.items():
        if getattr(payload, claim_field) and country_code is None:
            return _unchecked(request, f"Origin recommendation returned an unsupported country value ({claim_field}).")
    eligible_kinds_by_claim = {
        "stated_country_of_origin": _ORIGIN_CLAIM_KINDS,
        "supported_non_preferential_origin": frozenset({"country_marking", "non_preferential"}),
        "potential_preference_country": _ORIGIN_CLAIM_KINDS,
    }
    for claim_field, country_code in normalized_country_claims.items():
        if country_code is None:
            continue
        claim_is_present = bool(getattr(payload, claim_field))
        if not claim_is_present:
            continue
        claim_is_supported = any(
            evidence_by_id[evidence_id].origin_evidence_kind in eligible_kinds_by_claim[claim_field]
            and country_code in _countries_supported_by_evidence(evidence_by_id[evidence_id].value)
            for evidence_id in observation_ids
        )
        if not claim_is_supported:
            return _unchecked(
                request,
                f"Origin country claim is not supported by its cited packet evidence ({claim_field}).",
            )
    return BatchOriginRecommendation(
        snapshot_sha256=request.current_snapshot_sha256,
        line_id=request.line_id,
        group_id=request.group_id,
        status=payload.status,
        stated_country_of_origin=normalized_country_claims["stated_country_of_origin"],
        supported_non_preferential_origin=normalized_country_claims[
            "supported_non_preferential_origin"
        ],
        potential_preference_country=normalized_country_claims["potential_preference_country"],
        movement_status=payload.movement_status,
        missing_evidence=tuple(dict.fromkeys(payload.missing_evidence)),
        observation_citations=observation_ids,
        rule_citations=rule_ids,
        reason=payload.reason,
    )


def _unchecked(request: BatchOriginRecommendationRequest, reason: str) -> BatchOriginRecommendation:
    """Construct an explicit no-result record for provider or citation failures."""

    return BatchOriginRecommendation(
        snapshot_sha256=request.current_snapshot_sha256,
        line_id=request.line_id,
        group_id=request.group_id,
        status="not_checked",
        missing_evidence=(reason,),
        reason=reason,
    )


def _normalize_country_claim(value: str | None) -> str | None:
    """Normalize a model country claim to ISO-2, rejecting unknown names."""

    if value is None:
        return None
    return normalize_country_code(value)


def _countries_supported_by_evidence(value: str) -> set[str]:
    """Extract only explicit country values or values following origin markers."""

    supported: set[str] = set()
    direct = normalize_country_code(value)
    if direct:
        supported.add(direct)
    for marker in _ORIGIN_VALUE_MARKERS:
        match = marker.search(value)
        if match:
            marked_value = re.split(r"[;,\n.]", match.group(1), maxsplit=1)[0].strip()
            marked_code = normalize_country_code(marked_value)
            if marked_code:
                supported.add(marked_code)
            for phrase in _country_phrases(marked_value):
                code = normalize_country_code(phrase)
                if code:
                    supported.add(code)
    return supported


def _country_phrases(value: str) -> tuple[str, ...]:
    """Return bounded one-to-four-word spans for country-name normalization."""

    words = _COUNTRY_WORDS.findall(value)
    return tuple(
        " ".join(words[start : start + width])
        for width in range(1, min(4, len(words)) + 1)
        for start in range(0, len(words) - width + 1)
    )
