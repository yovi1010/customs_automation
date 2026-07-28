"""Packet-authoritative confirmation request resolution."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    FieldVerificationVerdict,
)
from customs_assistant.core.countries import normalize_country_code

if TYPE_CHECKING:
    from customs_assistant.core.models import ConfirmationRequest, CustomsMetadataValue


def resolve_effective_confirmation_requests(
    declaration_facts: DeclarationFactBundle,
    requests: list[ConfirmationRequest],
) -> list[ConfirmationRequest]:
    """Resolve stale and duplicate requests against authoritative packet facts.

    Only a verifier-confirmed fact with a source-bound observation may supersede
    a request. The original request remains in the returned list as an auditable
    ``superseded`` record; downstream validation must consider only ``pending``
    requests active.
    """

    facts = declaration_facts.all_facts()
    related_by_target: dict[str, list[str]] = defaultdict(list)
    for request in requests:
        if request.status == "pending":
            related_by_target[_canonical_field_key(request.field_key)].append(
                request.confirmation_id
            )

    resolved: list[ConfirmationRequest] = []
    first_pending_by_identity: dict[tuple[str, str], str] = {}
    for request in requests:
        if request.status != "pending":
            resolved.append(request)
            continue
        target = _canonical_field_key(request.field_key)
        authoritative = next(
            (
                fact
                for fact in facts
                if _field_keys_match(request.field_key, fact.key)
                and fact.verification_status is FieldVerificationVerdict.CONFIRMED
                and _normalized_value(request.field_key, fact.value)
                == _normalized_value(request.field_key, request.proposed_value)
            ),
            None,
        )
        observation_ids = (
            _matching_observation_ids(request, authoritative)
            if authoritative is not None
            else []
        )
        if authoritative is not None and observation_ids:
            resolved.append(
                request.model_copy(
                    update={
                        "status": "superseded",
                        "resolution_reason": "authoritative_packet_fact",
                        "authoritative_field_key": authoritative.key,
                        "resolution_observation_ids": observation_ids,
                        "related_confirmation_ids": related_by_target[target],
                    }
                )
            )
            continue

        identity = (target, _normalized_value(request.field_key, request.proposed_value))
        first_id = first_pending_by_identity.get(identity)
        if first_id is not None and _request_observation_ids(request):
            resolved.append(
                request.model_copy(
                    update={
                        "status": "superseded",
                        "resolution_reason": "duplicate_request",
                        "resolution_observation_ids": _request_observation_ids(request),
                        "related_confirmation_ids": related_by_target[target],
                    }
                )
            )
            continue
        first_pending_by_identity[identity] = request.confirmation_id
        resolved.append(
            request.model_copy(
                update={"related_confirmation_ids": related_by_target[target]}
            )
        )
    return resolved


def _canonical_field_key(field_key: str) -> str:
    """Return a stable target identity for equivalent field-key spellings."""

    normalized = field_key.strip().casefold()
    return normalized.rsplit(".", 1)[-1]


def _field_keys_match(left: str, right: str) -> bool:
    """Return whether two field keys identify the same canonical leaf."""

    left_normalized = left.strip().casefold()
    right_normalized = right.strip().casefold()
    return left_normalized == right_normalized or _canonical_field_key(
        left_normalized
    ) == _canonical_field_key(right_normalized)


def _normalized_value(field_key: str, value: CustomsMetadataValue) -> str:
    """Normalize values only for deterministic equality, preserving originals."""

    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True, ensure_ascii=True, default=str)
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = " ".join(text.split()).strip().rstrip(".,;:/")
    if "country" in field_key.casefold() or "origin" in field_key.casefold():
        country = normalize_country_code(text)
        if country:
            return country
    amount_match = re.fullmatch(r"([+-]?[\d\s.,]+)\s*([A-Za-z]{3})?", text)
    if amount_match:
        raw_amount = amount_match.group(1).replace(" ", "")
        if raw_amount.count(",") == 1 and raw_amount.count(".") == 0:
            raw_amount = raw_amount.replace(",", ".")
        elif raw_amount.count(",") and raw_amount.count("."):
            raw_amount = raw_amount.replace(",", "")
        try:
            amount = Decimal(raw_amount).normalize()
            return f"{amount}:{(amount_match.group(2) or '').upper()}"
        except InvalidOperation:
            pass
    return text.casefold()


def _matching_observation_ids(
    request: ConfirmationRequest,
    fact: DeclarationFact,
) -> list[str]:
    """Return observations whose value and source agree with the selected fact."""

    fact_documents = {
        (anchor.source_document_id or anchor.source_document).casefold()
        for anchor in fact.anchors
        if anchor.source_document_id or anchor.source_document
    }
    if not fact_documents:
        return []
    observation_ids: set[str] = set()
    for evidence in request.evidence:
        if not _field_keys_match(evidence.key, fact.key):
            continue
        if _normalized_value(fact.key, evidence.value) != _normalized_value(
            fact.key, fact.value
        ):
            continue
        for provenance in evidence.provenance:
            source = (
                provenance.source_document_id or provenance.source_document
            ).casefold()
            if source not in fact_documents:
                continue
            observation_ids.update(evidence.observation_ids)
            observation_ids.update(provenance.observation_ids)
    return sorted(observation_ids)


def _request_observation_ids(request: ConfirmationRequest) -> list[str]:
    """Return immutable observations carried by a request's evidence."""

    return sorted(
        {
            observation_id
            for evidence in request.evidence
            for observation_id in (
                *evidence.observation_ids,
                *(
                    observation_id
                    for provenance in evidence.provenance
                    for observation_id in provenance.observation_ids
                ),
            )
        }
    )
