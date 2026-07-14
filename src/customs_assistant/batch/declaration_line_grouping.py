"""Deterministic declaration line grouping for reviewer workflows."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Sequence  # noqa: TC003
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, NamedTuple

from pydantic import BaseModel, Field

from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    classification_eligible_line_hs_code,
)
from customs_assistant.core.money import normalize_monetary_currency, parse_money_amount

if TYPE_CHECKING:
    from customs_assistant.batch.declaration_classification import DeclarationClassificationWorkbench


class DeclarationLineGroupingCodeSource(StrEnum):
    """Source of the tariff code used to group declaration lines."""

    SELECTED_TARIC = "selected_taric"
    PRINTED_DOCUMENT_CODE = "printed_document_code"
    NO_CODE = "no_code"


class DeclarationLineReviewGroup(BaseModel):
    """Reviewable deterministic group of normalized declaration lines.

    Args:
        group_id: Stable identifier derived from the deterministic grouping key.
        grouping_code_source: Source of the code used for grouping.
        grouping_code: Selected TARIC or printed document code used for grouping.
        normalized_description_family: Deterministic normalized description key.
        line_ids: Stable sorted normalized line IDs in the group.
        lines: Normalized declaration lines retained as separate review rows.
        line_count: Number of normalized lines in the group.
        total_value: Sum of parseable line values when safe and single-currency.
        currency: Single currency for ``total_value`` when available.
        review_required: Whether a reviewer must inspect the group before relying on it.
        review_reasons: Reviewer-facing reasons for uncertainty or missing data.
    """

    group_id: str
    grouping_code_source: DeclarationLineGroupingCodeSource
    grouping_code: str | None = None
    normalized_description_family: str
    line_ids: list[str]
    lines: list[NormalizedDeclarationLine]
    line_count: int = Field(ge=1)
    total_value: Decimal | None = None
    currency: str | None = None
    review_required: bool = False
    review_reasons: list[str] = Field(default_factory=list)


class DeclarationClassificationProductIdentity(BaseModel):
    """Deterministic product identity used before classification."""

    source_code: str | None = None
    normalized_description_family: str
    sku: str | None = None
    trade_name: str | None = None
    manufacturer: str | None = None
    supplier: str | None = None
    composition: str | None = None
    material_family: str | None = None
    polymer_type: str | None = None
    grade_or_application: str | None = None
    physical_form: str | None = None
    technical_standard: str | None = None
    melt_flow_rate: str | None = None
    density: str | None = None
    specific_gravity: str | None = None


class DeclarationClassificationCandidateGroup(BaseModel):
    """Product-candidate group that receives one classification request."""

    group_id: str
    product_identity: DeclarationClassificationProductIdentity
    representative_line_id: str
    line_ids: list[str]
    lines: list[NormalizedDeclarationLine]
    review_required: bool = False
    review_reasons: list[str] = Field(default_factory=list)


class DeclarationLineGroupingIntegrityError(RuntimeError):
    """Raised when classification grouping mutates or loses declaration rows."""


class _GroupingKey(NamedTuple):
    code_source: DeclarationLineGroupingCodeSource
    code: str | None
    description_family: str


class _ClassificationIdentityKey(NamedTuple):
    source_code: str
    description_family: str
    sku: str
    trade_name: str
    manufacturer: str
    supplier: str
    composition: str
    material_family: str
    polymer_type: str
    grade_or_application: str
    physical_form: str
    technical_standard: str
    melt_flow_rate: str
    density: str
    specific_gravity: str


@dataclass
class _CandidateGroupState:
    identity: _ClassificationIdentityKey
    lines: list[NormalizedDeclarationLine] = field(default_factory=list)
    review_reasons: list[str] = field(default_factory=list)


class _ParsedLineValue(NamedTuple):
    line_id: str
    amount: Decimal | None
    currency: str | None
    missing: bool
    unparseable: bool
    invalid_currency_text: str | None


_DESCRIPTION_STOPWORDS = {
    "a",
    "an",
    "and",
    "article",
    "batch",
    "code",
    "colour",
    "color",
    "for",
    "grade",
    "item",
    "lot",
    "model",
    "new",
    "no",
    "of",
    "or",
    "product",
    "sku",
    "size",
    "the",
    "type",
    "uncoded",
    "with",
    "without",
}
_DESCRIPTION_UNIT_TOKENS = {
    "bag",
    "bags",
    "box",
    "boxes",
    "bulk",
    "carton",
    "cartons",
    "cm",
    "ctn",
    "ctns",
    "container",
    "containers",
    "drum",
    "drums",
    "g",
    "kg",
    "kgs",
    "kgm",
    "ibc",
    "ibcs",
    "m",
    "mt",
    "pack",
    "package",
    "packages",
    "pallet",
    "pallets",
    "pc",
    "pcs",
    "piece",
    "pieces",
    "roll",
    "rolls",
    "set",
    "sets",
    "t",
    "ton",
    "tons",
    "unit",
    "units",
}
_CODE_SOURCE_ORDER = {
    DeclarationLineGroupingCodeSource.SELECTED_TARIC: 0,
    DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE: 1,
    DeclarationLineGroupingCodeSource.NO_CODE: 2,
}

_CLASSIFICATION_IDENTITY_FIELDS = _ClassificationIdentityKey._fields[2:]


def group_declaration_lines_for_classification(
    lines: Sequence[NormalizedDeclarationLine],
) -> list[DeclarationClassificationCandidateGroup]:
    """Group materially identical goods before any classifier is called.

    Quantity, packaging, mass, value, and currency are deliberately excluded
    from product identity. Explicit SKU, manufacturer, composition, or other
    technical conflicts split groups and remain visible as review reasons.
    """

    buckets: dict[tuple[str, str], list[tuple[_ClassificationIdentityKey, NormalizedDeclarationLine]]] = {}
    for line in lines:
        identity = _classification_identity_key(line)
        buckets.setdefault(identity[:2], []).append((identity, line))

    states: list[_CandidateGroupState] = []
    for base_key in sorted(buckets):
        bucket_states: list[_CandidateGroupState] = []
        ordered = sorted(
            buckets[base_key],
            key=lambda entry: (
                -_identity_specificity(entry[0]),
                entry[0],
                _line_sort_key(entry[1]),
            ),
        )
        for identity, line in ordered:
            compatible = [state for state in bucket_states if _identities_are_compatible(state.identity, identity)]
            if not compatible:
                bucket_states.append(_CandidateGroupState(identity=identity, lines=[line]))
                continue
            compatible.sort(key=lambda state: state.identity)
            selected_state = compatible[0]
            if len(compatible) > 1:
                selected_state.review_reasons.append(
                    f"Line {line.line_id} lacks enough product identity to choose uniquely among related groups."
                )
            selected_state.identity = _merge_compatible_identities(selected_state.identity, identity)
            selected_state.lines.append(line)

        if len(bucket_states) > 1:
            split_reason = _classification_split_reason(base_key, bucket_states)
            for state in bucket_states:
                state.review_reasons.append(split_reason)
        states.extend(bucket_states)

    groups = sorted(
        (_classification_candidate_group(state) for state in states),
        key=_classification_group_sort_key,
    )
    validate_non_destructive_classification_groups(lines, groups)
    return groups


def validate_non_destructive_classification_groups(
    lines: Sequence[NormalizedDeclarationLine],
    groups: Sequence[DeclarationClassificationCandidateGroup],
) -> None:
    """Require groups to be an exact, non-mutating partition of source lines."""

    source_by_id = {line.line_id: line for line in lines}
    if len(source_by_id) != len(lines):
        raise DeclarationLineGroupingIntegrityError("Declaration line IDs must be unique before grouping.")
    grouped_ids: list[str] = []
    for group in groups:
        member_ids = [line.line_id for line in group.lines]
        if member_ids != group.line_ids:
            raise DeclarationLineGroupingIntegrityError(
                f"Classification group {group.group_id} member identities are inconsistent."
            )
        for grouped_line in group.lines:
            source_line = source_by_id.get(grouped_line.line_id)
            if source_line is None:
                raise DeclarationLineGroupingIntegrityError(
                    f"Classification group {group.group_id} introduced line {grouped_line.line_id}."
                )
            if grouped_line.model_dump(mode="python") != source_line.model_dump(mode="python"):
                raise DeclarationLineGroupingIntegrityError(
                    f"Classification grouping mutated line {grouped_line.line_id}."
                )
        grouped_ids.extend(member_ids)
    if len(grouped_ids) != len(set(grouped_ids)):
        raise DeclarationLineGroupingIntegrityError(
            "A declaration line belongs to more than one classification group."
        )
    if set(grouped_ids) != set(source_by_id):
        missing = sorted(set(source_by_id) - set(grouped_ids))
        raise DeclarationLineGroupingIntegrityError(
            f"Classification grouping lost declaration lines: {', '.join(missing)}."
        )


def validate_classification_line_propagation(
    source_lines: Sequence[NormalizedDeclarationLine],
    classified_lines: Sequence[NormalizedDeclarationLine],
) -> None:
    """Allow classification propagation to change only the selected HS/TARIC code."""

    source_ids = [line.line_id for line in source_lines]
    classified_ids = [line.line_id for line in classified_lines]
    if classified_ids != source_ids:
        raise DeclarationLineGroupingIntegrityError(
            "Classification propagation changed declaration line identity or ordering."
        )
    for source, classified in zip(source_lines, classified_lines, strict=True):
        source_payload = source.model_dump(mode="python", exclude={"hs_code"})
        classified_payload = classified.model_dump(mode="python", exclude={"hs_code"})
        if classified_payload != source_payload:
            raise DeclarationLineGroupingIntegrityError(
                f"Classification propagation changed non-classification fields on {source.line_id}."
            )


def _classification_identity_key(line: NormalizedDeclarationLine) -> _ClassificationIdentityKey:
    evidence = line.classification_evidence
    product_master = line.product_master_match
    density = ""
    specific_gravity = ""
    if evidence is not None:
        if evidence.density_value is not None:
            density = _normalized_identity_value(
                f"{evidence.density_value} {evidence.density_unit or ''}"
            )
        if evidence.specific_gravity is not None:
            specific_gravity = _normalized_identity_value(evidence.specific_gravity)
    return _ClassificationIdentityKey(
        source_code=_digits(classification_eligible_line_hs_code(line) or ""),
        description_family=_normalized_description_family(line.description),
        sku=_normalized_identity_value(line.sku or (product_master.sku if product_master else None)),
        trade_name=_normalized_identity_value(evidence.trade_name if evidence else None),
        manufacturer=_normalized_identity_value(evidence.manufacturer if evidence else None),
        supplier=_normalized_identity_value(
            line.supplier or (product_master.supplier if product_master else None)
        ),
        composition=_normalized_identity_value(evidence.composition if evidence else None),
        material_family=_normalized_identity_value(evidence.material_family if evidence else None),
        polymer_type=_normalized_identity_value(evidence.polymer_type if evidence else None),
        grade_or_application=_normalized_identity_value(
            evidence.grade_or_application if evidence else None
        ),
        physical_form=_normalized_identity_value(evidence.physical_form if evidence else None),
        technical_standard=_normalized_identity_value(
            evidence.technical_standard if evidence else None
        ),
        melt_flow_rate=_normalized_identity_value(evidence.melt_flow_rate if evidence else None),
        density=density,
        specific_gravity=specific_gravity,
    )


def _identity_specificity(identity: _ClassificationIdentityKey) -> int:
    return sum(bool(getattr(identity, field_name)) for field_name in _CLASSIFICATION_IDENTITY_FIELDS)


def _identities_are_compatible(
    left: _ClassificationIdentityKey,
    right: _ClassificationIdentityKey,
) -> bool:
    return all(
        not left_value or not right_value or left_value == right_value
        for left_value, right_value in zip(left[2:], right[2:], strict=True)
    )


def _merge_compatible_identities(
    left: _ClassificationIdentityKey,
    right: _ClassificationIdentityKey,
) -> _ClassificationIdentityKey:
    return _ClassificationIdentityKey(
        *(left_value or right_value for left_value, right_value in zip(left, right, strict=True))
    )


def _classification_split_reason(
    base_key: tuple[str, str],
    states: Sequence[_CandidateGroupState],
) -> str:
    differing_fields: list[str] = []
    for field_name in _CLASSIFICATION_IDENTITY_FIELDS:
        values = {
            getattr(state.identity, field_name)
            for state in states
            if getattr(state.identity, field_name)
        }
        if len(values) > 1:
            differing_fields.append(field_name.replace("_", " "))
    difference = ", ".join(differing_fields) or "product identity evidence"
    code, description_family = base_key
    return (
        "Related lines were split into separate classification requests because "
        f"{difference} differs for source code {code or 'not supplied'} and "
        f"description family '{description_family}'."
    )


def _classification_candidate_group(
    state: _CandidateGroupState,
) -> DeclarationClassificationCandidateGroup:
    sorted_lines = sorted(state.lines, key=_line_sort_key)
    review_reasons = _dedupe_strings(state.review_reasons)
    return DeclarationClassificationCandidateGroup(
        group_id=_stable_classification_group_id(state.identity),
        product_identity=_product_identity(state.identity),
        representative_line_id=sorted_lines[0].line_id,
        line_ids=[line.line_id for line in sorted_lines],
        lines=sorted_lines,
        review_required=bool(review_reasons),
        review_reasons=review_reasons,
    )


def _product_identity(
    identity: _ClassificationIdentityKey,
) -> DeclarationClassificationProductIdentity:
    return DeclarationClassificationProductIdentity(
        source_code=identity.source_code or None,
        normalized_description_family=identity.description_family,
        sku=identity.sku or None,
        trade_name=identity.trade_name or None,
        manufacturer=identity.manufacturer or None,
        supplier=identity.supplier or None,
        composition=identity.composition or None,
        material_family=identity.material_family or None,
        polymer_type=identity.polymer_type or None,
        grade_or_application=identity.grade_or_application or None,
        physical_form=identity.physical_form or None,
        technical_standard=identity.technical_standard or None,
        melt_flow_rate=identity.melt_flow_rate or None,
        density=identity.density or None,
        specific_gravity=identity.specific_gravity or None,
    )


def _stable_classification_group_id(identity: _ClassificationIdentityKey) -> str:
    seed = "v1|" + "|".join(identity)
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    return f"dcg-{digest}"


def _classification_group_sort_key(
    group: DeclarationClassificationCandidateGroup,
) -> tuple[str, str, str, str]:
    identity = group.product_identity
    signature = "|".join(
        str(getattr(identity, field_name) or "")
        for field_name in DeclarationClassificationProductIdentity.model_fields
    )
    return (
        identity.source_code or "",
        identity.normalized_description_family,
        signature,
        group.group_id,
    )


def _normalized_identity_value(value: object) -> str:
    if value is None:
        return ""
    folded = (
        unicodedata.normalize("NFKD", str(value))
        .encode("ascii", "ignore")
        .decode("ascii")
        .casefold()
    )
    return " ".join(re.findall(r"[a-z0-9]+", folded))


def group_declaration_lines_for_review(
    lines: Sequence[NormalizedDeclarationLine],
    classification_workbenches: Sequence[DeclarationClassificationWorkbench] | None = None,
) -> list[DeclarationLineReviewGroup]:
    """Return deterministic tariff-review groups for declaration lines.

    Args:
        lines: Normalized declaration lines to group without mutation.
        classification_workbenches: Optional per-line classification workbenches.
            A selected 10-digit TARIC from these workbenches takes precedence
            over document-printed codes on the normalized line.

    Returns:
        Stable, deterministically ordered review groups. Lines remain present as
        individual rows; no invoice line is merged or discarded.
    """

    workbench_by_line = _workbench_by_line_id(classification_workbenches or [])
    grouped_lines: dict[_GroupingKey, list[NormalizedDeclarationLine]] = {}
    for line in lines:
        key = _grouping_key_for_line(line, workbench_by_line.get(line.line_id))
        grouped_lines.setdefault(key, []).append(line)

    groups = [
        _review_group_from_lines(key, grouped)
        for key, grouped in grouped_lines.items()
    ]
    return sorted(groups, key=_group_sort_key)


def _workbench_by_line_id(
    workbenches: Sequence[DeclarationClassificationWorkbench],
) -> dict[str, DeclarationClassificationWorkbench]:
    by_line: dict[str, DeclarationClassificationWorkbench] = {}
    for workbench in workbenches:
        by_line.setdefault(workbench.line_id, workbench)
    return by_line


def _grouping_key_for_line(
    line: NormalizedDeclarationLine,
    workbench: DeclarationClassificationWorkbench | None,
) -> _GroupingKey:
    selected_taric = _selected_taric_code(workbench)
    if selected_taric is not None:
        return _GroupingKey(
            DeclarationLineGroupingCodeSource.SELECTED_TARIC,
            selected_taric,
            _normalized_description_family(line.description),
        )

    printed_code = _printed_document_code(line)
    if printed_code is not None:
        return _GroupingKey(
            DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE,
            printed_code,
            _normalized_description_family(line.description),
        )

    return _GroupingKey(
        DeclarationLineGroupingCodeSource.NO_CODE,
        None,
        _normalized_description_family(line.description),
    )


def _selected_taric_code(workbench: DeclarationClassificationWorkbench | None) -> str | None:
    if workbench is None:
        return None

    decision_code = _digits(workbench.decision.selected_taric_code or "")
    if len(decision_code) == 10:
        return decision_code

    for candidate in workbench.candidates:
        candidate_code = _digits(candidate.taric_code)
        if candidate.selected and len(candidate_code) == 10:
            return candidate_code
    return None


def _printed_document_code(line: NormalizedDeclarationLine) -> str | None:
    code = _digits(line.hs_code or "")
    return code or None


def _review_group_from_lines(
    key: _GroupingKey,
    lines: list[NormalizedDeclarationLine],
) -> DeclarationLineReviewGroup:
    sorted_lines = sorted(lines, key=_line_sort_key)
    line_ids = [line.line_id for line in sorted_lines]
    currency, total_value, value_reasons = _value_summary(sorted_lines)
    review_reasons = _review_reasons_for_key(key)
    review_reasons.extend(value_reasons)
    review_reasons = _dedupe_strings(review_reasons)
    return DeclarationLineReviewGroup(
        group_id=_stable_group_id(key),
        grouping_code_source=key.code_source,
        grouping_code=key.code,
        normalized_description_family=key.description_family,
        line_ids=line_ids,
        lines=sorted_lines,
        line_count=len(sorted_lines),
        total_value=total_value,
        currency=currency,
        review_required=bool(review_reasons),
        review_reasons=review_reasons,
    )


def _review_reasons_for_key(key: _GroupingKey) -> list[str]:
    if key.code_source is not DeclarationLineGroupingCodeSource.NO_CODE:
        return []
    return [
        "No selected TARIC or printed document code is available; reviewer must assign or confirm a code.",
    ]


def _value_summary(
    lines: list[NormalizedDeclarationLine],
) -> tuple[str | None, Decimal | None, list[str]]:
    parsed_values = [_parse_line_value(line) for line in lines]
    reasons: list[str] = []
    missing_line_ids = [value.line_id for value in parsed_values if value.missing]
    unparseable_line_ids = [value.line_id for value in parsed_values if value.unparseable]
    invalid_currency_details = [
        f"{value.line_id} ({value.invalid_currency_text})"
        for value in parsed_values
        if value.invalid_currency_text
    ]
    parsed_amounts = [value for value in parsed_values if value.amount is not None]
    missing_currency_line_ids = [
        value.line_id
        for value in parsed_amounts
        if value.currency is None and value.invalid_currency_text is None
    ]

    if missing_line_ids:
        reasons.append(
            "Line values are missing for "
            f"{', '.join(missing_line_ids)}; group total is not calculated."
        )
    if unparseable_line_ids:
        reasons.append(
            "Line values could not be parsed for "
            f"{', '.join(unparseable_line_ids)}; group total is not calculated."
        )
    if invalid_currency_details:
        reasons.append(
            "Line currencies are invalid or ambiguous for "
            f"{', '.join(invalid_currency_details)}; group total is not calculated."
        )
    if missing_currency_line_ids:
        reasons.append(
            "Line currencies are missing or ambiguous for "
            f"{', '.join(missing_currency_line_ids)}; group total is not calculated."
        )
    if reasons or not parsed_amounts:
        return None, None, reasons

    currencies = sorted({value.currency for value in parsed_amounts if value.currency is not None})
    if len(currencies) != 1:
        if currencies:
            reason = f"Mixed line currencies ({', '.join(currencies)}); group total is not calculated."
        else:
            reason = "Line currencies are missing or ambiguous; group total is not calculated."
        return None, None, [*reasons, reason]

    total = sum((value.amount for value in parsed_amounts if value.amount is not None), Decimal("0"))
    return currencies[0], total, reasons


def _parse_line_value(line: NormalizedDeclarationLine) -> _ParsedLineValue:
    raw_value = (line.value or "").strip()
    raw_currency_text = (line.currency or "").strip().upper()
    line_currency = _line_currency(line)
    if not raw_value:
        return _ParsedLineValue(
            line_id=line.line_id,
            amount=None,
            currency=line_currency,
            missing=True,
            unparseable=False,
            invalid_currency_text=_invalid_currency_text(raw_currency_text, line_currency),
        )

    parsed = parse_money_amount(raw_value, default_currency=line_currency)
    if parsed is None:
        return _ParsedLineValue(
            line_id=line.line_id,
            amount=None,
            currency=line_currency,
            missing=False,
            unparseable=True,
            invalid_currency_text=_invalid_currency_text(raw_currency_text, line_currency),
        )

    parsed_currency = parsed.currency or line_currency
    return _ParsedLineValue(
        line_id=line.line_id,
        amount=parsed.amount,
        currency=parsed_currency,
        missing=False,
        unparseable=False,
        invalid_currency_text=_invalid_currency_text(raw_currency_text, parsed_currency),
    )


def _line_currency(line: NormalizedDeclarationLine) -> str | None:
    return normalize_monetary_currency(line.currency)


def _invalid_currency_text(raw_currency_text: str, resolved_currency: str | None) -> str | None:
    if raw_currency_text and resolved_currency is None:
        return raw_currency_text
    return None


def _normalized_description_family(description: str) -> str:
    folded = (
        unicodedata.normalize("NFKD", description)
        .encode("ascii", "ignore")
        .decode("ascii")
        .casefold()
    )
    tokens: list[str] = []
    for token in re.findall(r"[a-z0-9]+", folded):
        if len(token) < 2:
            continue
        if any(character.isdigit() for character in token):
            continue
        if token in _DESCRIPTION_STOPWORDS or token in _DESCRIPTION_UNIT_TOKENS:
            continue
        if token not in tokens:
            tokens.append(token)
    return " ".join(tokens) or "unknown-description"


def _stable_group_id(key: _GroupingKey) -> str:
    seed = f"v1|{key.code_source.value}|{key.code or ''}|{key.description_family}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    return f"dlrg-{digest}"


def _group_sort_key(group: DeclarationLineReviewGroup) -> tuple[int, str, str, str]:
    return (
        _CODE_SOURCE_ORDER[group.grouping_code_source],
        group.grouping_code or "",
        group.normalized_description_family,
        group.group_id,
    )


def _line_sort_key(line: NormalizedDeclarationLine) -> tuple[str, str]:
    return (line.line_id, line.source_line_id)


def _dedupe_strings(values: list[str]) -> list[str]:
    deduped: list[str] = []
    for value in values:
        if value and value not in deduped:
            deduped.append(value)
    return deduped


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())
