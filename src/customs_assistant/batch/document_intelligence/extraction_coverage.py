"""Pure deterministic coverage and arithmetic evaluation for invoice rows."""

from __future__ import annotations

from customs_assistant.core.quantity_basis import priced_quantity

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from math import gcd
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION,
    ExtractionCoverageFieldDecision,
    ExtractionCoverageIssue,
    ExtractionCoverageLegacyShadow,
    ExtractionCoverageReport,
    ExtractionRowInventoryItem,
    ExtractionRunStatus,
    FieldValueOrigin,
    FieldVerificationVerdict,
    GoodsLineCandidate,
    InvoiceCoverageAmountField,
    InvoiceCoverageEvaluationInput,
    InvoiceCoverageEvaluationResult,
    InvoiceLineExtractionState,
    stamp_goods_candidate_source_identity,
)
from customs_assistant.core.money import normalize_iso_currency_code
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_candidate_id,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from customs_assistant.core.models import EvidenceProvenance


INVOICE_COVERAGE_EVALUATOR_VERSION = "invoice_coverage.v1"

_BLOCKING_CODES = frozenset(
    {
        "candidate_source_anchor_missing",
        "invoice_rows_missing",
        "invoice_total_unreconciled",
        "negative_invoice_row_not_allowed",
        "quantity_price_reconciliation_failed",
    }
)
_PARTIAL_CODES = frozenset(
    {
        "invoice_line_material_field_missing",
        "invoice_total_missing_for_reconciliation",
        "source_row_exclusion_candidate_present",
        "source_row_exclusion_unproven",
        "source_row_candidate_missing",
        "source_row_unresolved",
    }
)
_AMBIGUOUS_CODES = frozenset(
    {
        "candidate_material_conflict",
        "currency_reconciliation_failed",
        "candidate_confirmation_required",
        "candidate_inventory_ownership_conflict",
        "duplicate_identity_unproven",
        "invoice_line_number_source_precision_unverified",
        "invoice_total_source_precision_unverified",
        "candidate_verification_ambiguous",
        "candidate_verification_disputed",
        "candidate_verification_missing",
        "unit_price_calculated_requires_confirmation",
        "unit_price_inferred_requires_confirmation",
    }
)

_PROVEN_EXCLUSION_CODES = frozenset(
    {
        "blank_row",
        "column_header",
        "duplicate_parser_representation",
        "non_goods_packaging_note",
        "repeated_table_header",
        "separator_row",
        "subtotal_row",
        "table_header",
        "table_separator",
        "total_row",
    }
)

_INFERRED_ANCHOR_SOURCE_TYPES = frozenset(
    {
        "deterministic_row_sequence",
        "fusion_row_sequence",
    }
)
_INFERRED_ANCHOR_SOURCE_REGIONS = frozenset(
    {
        "extracted-row-sequence",
        "fusion-inferred-row-sequence",
    }
)


def evaluate_invoice_line_coverage(
    evaluation_input: InvoiceCoverageEvaluationInput,
) -> InvoiceCoverageEvaluationResult:
    """Return one exact, source-row-aware invoice coverage decision.

    The evaluator never mutates its input. It derives state only from versioned
    evidence inventory, fused candidates, exact arithmetic, and explicit policy
    flags. Cross-document package or weight warnings are retained for review but
    never participate in invoice monetary equations.
    """

    candidates = [candidate.model_copy(deep=True) for candidate in evaluation_input.candidates]
    inventory_items = [item.model_copy(deep=True) for item in evaluation_input.row_inventory]
    referenced_candidate_ids = {candidate_id for item in inventory_items for candidate_id in item.candidate_ids}
    next_source_sequence = max(
        (item.source_sequence for item in inventory_items),
        default=0,
    )
    orphan_candidates = sorted(
        candidates,
        key=lambda candidate: _candidate_source_sort_key(
            candidate,
            fallback_sequence=2**31 - 1,
        ),
    )
    for candidate in orphan_candidates:
        if not candidate.candidate_id or candidate.candidate_id in referenced_candidate_ids:
            continue
        stamped_candidate = candidate.model_copy(deep=True)
        try:
            stamped = stamp_goods_candidate_source_identity(
                stamped_candidate,
                document_id=evaluation_input.document_id,
                segment_id=evaluation_input.segment_id,
                source_sequence=next_source_sequence + 1,
            )
        except (TypeError, ValueError):
            stamped = None
        next_source_sequence += 1
        unresolved_item = (
            stamped.model_copy(
                update={
                    "candidate_ids": (candidate.candidate_id,),
                    "disposition": "unresolved",
                    "reason_codes": ("source_row_candidate_missing",),
                },
                deep=True,
            )
            if stamped is not None
            else _unanchored_orphan_inventory_item(
                candidate,
                evaluation_input=evaluation_input,
                source_sequence=next_source_sequence,
            )
        )
        if unresolved_item is None:
            next_source_sequence -= 1
            continue
        inventory_items.append(unresolved_item)
        referenced_candidate_ids.add(candidate.candidate_id)
    source_inventory = tuple(sorted(inventory_items, key=_inventory_sort_key))
    issues: list[ExtractionCoverageIssue] = []
    field_decisions: list[ExtractionCoverageFieldDecision] = []

    inventory_owners: dict[str, list[ExtractionRowInventoryItem]] = {}
    for item in source_inventory:
        for candidate_id in item.candidate_ids:
            inventory_owners.setdefault(candidate_id, []).append(item)
    owner_priority = {
        "accepted": 0,
        "duplicate": 1,
        "unresolved": 2,
        "excluded": 3,
    }
    selected_owner_by_candidate = {
        candidate_id: min(
            owners,
            key=lambda item: (
                owner_priority[item.disposition],
                *_inventory_sort_key(item),
            ),
        )
        for candidate_id, owners in inventory_owners.items()
    }
    normalized_inventory: list[ExtractionRowInventoryItem] = []
    for item in source_inventory:
        repeated_candidate_ids = tuple(
            candidate_id
            for candidate_id in item.candidate_ids
            if selected_owner_by_candidate.get(candidate_id) is not item
        )
        retained_candidate_ids = tuple(
            candidate_id for candidate_id in item.candidate_ids if selected_owner_by_candidate.get(candidate_id) is item
        )
        conflicting_candidate_ids = tuple(
            dict.fromkeys(
                (
                    *item.conflicting_candidate_ids,
                    *repeated_candidate_ids,
                )
            )
        )
        if not conflicting_candidate_ids:
            normalized_inventory.append(item)
            continue
        normalized_inventory.append(
            item.model_copy(
                update={
                    "candidate_ids": retained_candidate_ids,
                    "conflicting_candidate_ids": conflicting_candidate_ids,
                    "disposition": "unresolved",
                    "disposition_proof_origin": None,
                    "disposition_proof_version": "",
                    "reason_codes": tuple(
                        dict.fromkeys(
                            (
                                *item.reason_codes,
                                "candidate_inventory_ownership_conflict",
                            )
                        )
                    ),
                },
                deep=True,
            )
        )
    inventory = tuple(normalized_inventory)
    inventory_by_candidate = selected_owner_by_candidate
    candidates.sort(
        key=lambda candidate: _candidate_source_sort_key(
            candidate,
            fallback_sequence=(
                inventory_by_candidate[candidate.candidate_id].source_sequence
                if candidate.candidate_id in inventory_by_candidate
                else 2**31 - 1
            ),
        )
    )

    candidate_ids = tuple(dict.fromkeys(candidate.candidate_id for candidate in candidates))
    candidate_id_set = set(candidate_ids)
    accepted_ids = tuple(
        dict.fromkeys(
            candidate_id
            for item in sorted(inventory, key=_inventory_sort_key)
            if item.disposition == "accepted"
            for candidate_id in item.candidate_ids
            if candidate_id in candidate_id_set
        )
    )
    accepted_id_set = set(accepted_ids)
    duplicate_ids = tuple(
        dict.fromkeys(
            candidate_id
            for item in sorted(inventory, key=_inventory_sort_key)
            if item.disposition == "duplicate"
            for candidate_id in item.candidate_ids
            if candidate_id in candidate_id_set and candidate_id not in accepted_id_set
        )
    )
    accepted_candidates = [candidate for candidate in candidates if candidate.candidate_id in accepted_id_set]
    candidates_by_id = {candidate.candidate_id: candidate for candidate in candidates}
    proofed_inventory: list[ExtractionRowInventoryItem] = []
    for item in inventory:
        if item.disposition != "duplicate":
            proofed_inventory.append(item)
            continue
        duplicate_is_proven = _duplicate_is_proven(
            item,
            candidates_by_id=candidates_by_id,
            accepted_candidates=accepted_candidates,
            document_id=evaluation_input.document_id,
            segment_id=evaluation_input.segment_id,
        )
        proofed_inventory.append(
            item.model_copy(
                update={
                    "disposition_proof_origin": ("canonical_parser_representation" if duplicate_is_proven else None),
                    "disposition_proof_version": (
                        DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION if duplicate_is_proven else ""
                    ),
                },
                deep=True,
            )
        )
    inventory = tuple(proofed_inventory)

    normalized_conflict_rows: dict[str, list[ExtractionRowInventoryItem]] = {}
    for item in inventory:
        for candidate_id in item.conflicting_candidate_ids:
            normalized_conflict_rows.setdefault(candidate_id, []).append(item)
    for candidate_id in sorted(candidate_id_set):
        conflict_rows = normalized_conflict_rows.get(candidate_id, [])
        if not conflict_rows:
            continue
        owner = selected_owner_by_candidate.get(candidate_id)
        affected_rows = [*((owner,) if owner is not None else ()), *conflict_rows]
        issues.append(
            _coverage_issue(
                code="candidate_inventory_ownership_conflict",
                severity="review_required",
                message="More than one source row owns the same fused candidate identity.",
                candidate_ids=(candidate_id,),
                field_keys=(f"line_items[{candidate_id}]",),
                source_row_ids=tuple(item.source_row_id for item in affected_rows),
                observation_ids=tuple(
                    observation_id for item in affected_rows for observation_id in item.source_observation_ids
                ),
                suggested_action=(
                    "Assign each source row a distinct candidate identity or record a "
                    "separate, source-proven duplicate candidate."
                ),
            )
        )

    referenced_candidate_ids = {candidate_id for item in inventory for candidate_id in item.candidate_ids}
    for candidate_id in sorted(candidate_id_set - referenced_candidate_ids):
        issues.append(
            _coverage_issue(
                code="source_row_candidate_missing",
                severity="review_required",
                message="A fused invoice candidate is absent from the source-row inventory.",
                candidate_ids=(candidate_id,),
                field_keys=(f"line_items[{candidate_id}]",),
                suggested_action=("Rebuild the evidence-pack row inventory and rerun candidate fusion."),
            )
        )

    for item in sorted(inventory, key=_inventory_sort_key):
        if item.disposition == "unresolved":
            issue_code = (
                "source_row_candidate_missing"
                if "source_row_candidate_missing" in item.reason_codes
                else "source_row_unresolved"
            )
            issues.append(
                _coverage_issue(
                    code=issue_code,
                    severity="review_required",
                    message="A source invoice row has no deterministic disposition.",
                    candidate_ids=tuple(
                        dict.fromkeys(
                            (
                                *item.candidate_ids,
                                *item.conflicting_candidate_ids,
                            )
                        )
                    ),
                    source_row_ids=(item.source_row_id,),
                    observation_ids=item.source_observation_ids,
                    suggested_action=("Recover or review this source row before approving invoice coverage."),
                )
            )
        elif item.disposition == "duplicate" and not _duplicate_is_proven(
            item,
            candidates_by_id=candidates_by_id,
            accepted_candidates=accepted_candidates,
            document_id=evaluation_input.document_id,
            segment_id=evaluation_input.segment_id,
        ):
            issues.append(
                _coverage_issue(
                    code="duplicate_identity_unproven",
                    severity="review_required",
                    message="A duplicate source-row disposition has no deterministic identity proof.",
                    candidate_ids=item.candidate_ids,
                    source_row_ids=(item.source_row_id,),
                    observation_ids=item.source_observation_ids,
                    suggested_action=("Confirm the duplicate source identity or restore the row as a separate item."),
                )
            )
        elif item.disposition == "excluded" and not _exclusion_is_proven(item):
            issues.append(
                _coverage_issue(
                    code="source_row_exclusion_unproven",
                    severity="review_required",
                    message="A source invoice row was excluded without deterministic proof.",
                    candidate_ids=item.candidate_ids,
                    source_row_ids=(item.source_row_id,),
                    observation_ids=item.source_observation_ids,
                    suggested_action=("Classify the source row from evidence or restore it as an invoice candidate."),
                )
            )
        if item.disposition == "excluded" and item.candidate_ids:
            issues.append(
                _coverage_issue(
                    code="source_row_exclusion_candidate_present",
                    severity="review_required",
                    message="An excluded source row still owns a fused goods candidate.",
                    candidate_ids=item.candidate_ids,
                    source_row_ids=(item.source_row_id,),
                    observation_ids=item.source_observation_ids,
                    suggested_action=("Remove the non-goods candidate during fusion or restore the row for review."),
                )
            )

    if not accepted_candidates:
        issues.append(
            _coverage_issue(
                code="invoice_rows_missing",
                severity="blocked",
                message="No accepted goods row was recovered for invoice coverage.",
                candidate_ids=candidate_ids,
                source_row_ids=tuple(item.source_row_id for item in inventory),
                observation_ids=tuple(
                    dict.fromkeys(
                        observation_id for item in inventory for observation_id in item.source_observation_ids
                    )
                ),
                suggested_action=("Recover every primary-invoice goods row or correct the document role."),
            )
        )

    requested_keys: list[str] = []
    not_found_keys: list[str] = []
    unresolved_keys: list[str] = []
    explicit_not_found_keys = set(evaluation_input.explicit_not_found_keys)
    transaction_currency = _normalize_coverage_currency(evaluation_input.transaction_currency)
    if _raw_currency_invalid(evaluation_input.transaction_currency):
        issues.append(
            _coverage_issue(
                code="currency_reconciliation_failed",
                severity="review_required",
                message="The transaction currency is not a supported ISO 4217 code.",
                field_keys=("currency.transaction_currency",),
                suggested_action="Confirm and correct the printed transaction currency.",
            )
        )
    confirmation_candidate_ids: set[str] = set()
    currency_unusable_candidate_ids: set[str] = set()
    quantity_price_applicable = False
    quantity_price_failed = False
    quantity_price_unusable = False

    for candidate in accepted_candidates:
        candidate_id = candidate.candidate_id
        derived_unit_price_confirmation = (
            candidate.requires_confirmation
            and candidate.unit_price_origin in {FieldValueOrigin.CALCULATED, FieldValueOrigin.INFERRED}
            and candidate.exact_unit_price is not None
        )
        explicit_confirmation_required = candidate.requires_confirmation and not derived_unit_price_confirmation
        verification_issue_code = {
            FieldVerificationVerdict.AMBIGUOUS: "candidate_verification_ambiguous",
            FieldVerificationVerdict.DISPUTED: "candidate_verification_disputed",
            FieldVerificationVerdict.MISSING: "candidate_verification_missing",
        }.get(candidate.verification_status)
        verification_confirmation_required = verification_issue_code is not None
        if explicit_confirmation_required:
            issues.append(
                _coverage_issue(
                    code="candidate_confirmation_required",
                    severity="review_required",
                    message="The fused invoice row explicitly requires reviewer confirmation.",
                    candidate_ids=(candidate_id,),
                    field_keys=tuple(
                        f"line_items[{candidate_id}].{field_name}"
                        for field_name in _ordered_line_fields(evaluation_input)
                    )
                    or (f"line_items[{candidate_id}]",),
                    observation_ids=tuple(candidate.observation_ids),
                    suggested_action=("Confirm the source-backed row values before approving invoice coverage."),
                )
            )
        if verification_issue_code is not None:
            issues.append(
                _coverage_issue(
                    code=verification_issue_code,
                    severity="review_required",
                    message="The invoice row has a non-accepting verification verdict.",
                    candidate_ids=(candidate_id,),
                    field_keys=(f"line_items[{candidate_id}]",),
                    observation_ids=tuple(candidate.observation_ids),
                    suggested_action=("Resolve the row verification result against the cited source evidence."),
                )
            )
        quantity = _candidate_number(candidate.exact_quantity, candidate.quantity)
        unit_price = _candidate_number(
            candidate.exact_unit_price,
            candidate.unit_price,
        )
        line_value = _candidate_number(candidate.exact_value, candidate.value)
        arithmetic_quantity = _candidate_arithmetic_number(
            candidate.exact_quantity,
            candidate.quantity,
        )
        if arithmetic_quantity is not None:
            arithmetic_quantity = priced_quantity(arithmetic_quantity, candidate.unit, candidate.unit_price_unit)
        arithmetic_unit_price = _candidate_arithmetic_number(
            candidate.exact_unit_price,
            candidate.unit_price,
        )
        arithmetic_line_value = _candidate_arithmetic_number(
            candidate.exact_value,
            candidate.value,
        )
        candidate_currency = _candidate_currency(candidate)

        for field_name, exact_number in (
            ("quantity", candidate.exact_quantity),
            ("unit_price", candidate.exact_unit_price),
            ("line_value", candidate.exact_value),
        ):
            if not _exact_number_requires_source_review(exact_number):
                continue
            if field_name == "unit_price":
                candidate.unit_price_origin = FieldValueOrigin.INFERRED
                candidate.requires_confirmation = True
            issues.append(
                _coverage_issue(
                    code="invoice_line_number_source_precision_unverified",
                    severity="review_required",
                    message="A row number is not verified exact source evidence.",
                    candidate_ids=(candidate_id,),
                    field_keys=(f"line_items[{candidate_id}].{field_name}",),
                    observation_ids=tuple(candidate.observation_ids),
                    suggested_action=("Confirm the printed numeric token and scale before using it in arithmetic."),
                )
            )

        invalid_currency_fields = _candidate_invalid_currency_field_keys(candidate)
        if invalid_currency_fields:
            currency_unusable_candidate_ids.add(candidate_id)
            issues.append(
                _coverage_issue(
                    code="currency_reconciliation_failed",
                    severity="review_required",
                    message="An invoice row carries an invalid raw currency code.",
                    candidate_ids=(candidate_id,),
                    field_keys=tuple(
                        f"line_items[{candidate_id}].{field_name}" for field_name in invalid_currency_fields
                    ),
                    observation_ids=tuple(candidate.observation_ids),
                    suggested_action="Confirm and correct the printed row currency evidence.",
                )
            )
        elif _candidate_currency_conflicted(candidate):
            currency_unusable_candidate_ids.add(candidate_id)
            issues.append(
                _coverage_issue(
                    code="currency_reconciliation_failed",
                    severity="review_required",
                    message="A row carries conflicting explicit and exact-number currencies.",
                    candidate_ids=(candidate_id,),
                    field_keys=(f"line_items[{candidate_id}].currency",),
                    observation_ids=tuple(candidate.observation_ids),
                    suggested_action=("Confirm the printed row currency and correct the conflicting monetary field."),
                )
            )

        if unit_price is not None and candidate.unit_price_origin in {
            FieldValueOrigin.CALCULATED,
            FieldValueOrigin.INFERRED,
        }:
            candidate.requires_confirmation = True
            confirmation_candidate_ids.add(candidate_id)
            field_decisions.append(
                _field_decision(
                    candidate_id=candidate_id,
                    field_key=f"line_items[{candidate_id}].unit_price",
                    value_origin=candidate.unit_price_origin,
                    exact_value=candidate.exact_unit_price,
                    requires_confirmation=True,
                    observation_ids=tuple(candidate.observation_ids),
                )
            )
            issue_code = (
                "unit_price_inferred_requires_confirmation"
                if candidate.unit_price_origin is FieldValueOrigin.INFERRED
                else "unit_price_calculated_requires_confirmation"
            )
            issues.append(
                _coverage_issue(
                    code=issue_code,
                    severity="review_required",
                    message="A non-printed unit price still requires reviewer confirmation.",
                    candidate_ids=(candidate_id,),
                    field_keys=(f"line_items[{candidate_id}].unit_price",),
                    observation_ids=tuple(candidate.observation_ids),
                    suggested_action=("Confirm the non-printed unit price against the source invoice."),
                )
            )

        if (
            unit_price is None
            and quantity not in {None, Decimal("0")}
            and line_value is not None
            and _is_printed_exact(candidate.exact_quantity)
            and _is_printed_exact(candidate.exact_value)
        ):
            calculated = _exact_quotient(line_value, quantity)
            if calculated is not None:
                candidate.exact_unit_price = ExactCustomsNumber.parse(
                    format(calculated, "f"),
                    locale="en",
                    currency=candidate_currency or transaction_currency,
                )
                candidate.unit_price = float(calculated)
                candidate.unit_price_origin = FieldValueOrigin.CALCULATED
                candidate.requires_confirmation = True
                unit_price = calculated
                arithmetic_unit_price = calculated
                confirmation_candidate_ids.add(candidate_id)
                field_decisions.append(
                    _field_decision(
                        candidate_id=candidate_id,
                        field_key=f"line_items[{candidate_id}].unit_price",
                        value_origin=FieldValueOrigin.CALCULATED,
                        exact_value=candidate.exact_unit_price,
                        requires_confirmation=True,
                        observation_ids=tuple(candidate.observation_ids),
                    )
                )
                issues.append(
                    _coverage_issue(
                        code="unit_price_calculated_requires_confirmation",
                        severity="review_required",
                        message=("Unit price was calculated exactly from the printed quantity and line value."),
                        candidate_ids=(candidate_id,),
                        field_keys=(f"line_items[{candidate_id}].unit_price",),
                        observation_ids=tuple(candidate.observation_ids),
                        suggested_action=("Confirm the non-printed unit price against the source invoice."),
                    )
                )

        for field_name in _ordered_line_fields(evaluation_input):
            scoped_key = f"line_items[{candidate_id}].{field_name}"
            requested_keys.append(scoped_key)
            if _candidate_field_present(
                candidate,
                field_name,
                quantity=quantity,
                unit_price=unit_price,
                line_value=line_value,
            ):
                if not (field_name == "unit_price" and candidate_id in confirmation_candidate_ids):
                    field_origin = _candidate_field_origin(candidate, field_name)
                    field_decisions.append(
                        _field_decision(
                            candidate_id=candidate_id,
                            field_key=scoped_key,
                            value_origin=field_origin,
                            exact_value=_candidate_exact_field(candidate, field_name),
                            requires_confirmation=(
                                field_origin
                                in {
                                    FieldValueOrigin.CALCULATED,
                                    FieldValueOrigin.INFERRED,
                                }
                                or explicit_confirmation_required
                                or verification_confirmation_required
                            ),
                            observation_ids=tuple(candidate.observation_ids),
                        )
                    )
                continue
            if scoped_key in explicit_not_found_keys:
                not_found_keys.append(scoped_key)
            else:
                unresolved_keys.append(scoped_key)
            issues.append(
                _coverage_issue(
                    code="invoice_line_material_field_missing",
                    severity="review_required",
                    message=f"Required or material invoice row field {field_name} is missing.",
                    candidate_ids=(candidate_id,),
                    field_keys=(scoped_key,),
                    observation_ids=tuple(candidate.observation_ids),
                    suggested_action=("Recover the printed value or explicitly review the source row."),
                )
            )
            field_decisions.append(
                _field_decision(
                    candidate_id=candidate_id,
                    field_key=scoped_key,
                    value_origin=_missing_value_origin(),
                    exact_value=None,
                    requires_confirmation=True,
                    observation_ids=tuple(candidate.observation_ids),
                )
            )

        candidate_owner_items = tuple(
            item for item in inventory if item.disposition == "accepted" and candidate_id in item.candidate_ids
        )
        if not _candidate_source_anchor_complete(
            candidate,
            owner_items=candidate_owner_items,
            document_id=evaluation_input.document_id,
            segment_id=evaluation_input.segment_id,
        ):
            issues.append(
                _coverage_issue(
                    code="candidate_source_anchor_missing",
                    severity="blocked",
                    message=("An invoice row does not have a consistently linked positioned source anchor."),
                    candidate_ids=(candidate_id,),
                    field_keys=(f"line_items[{candidate_id}].source_anchor",),
                    observation_ids=_candidate_anchor_observation_ids(
                        candidate,
                        owner_items=candidate_owner_items,
                    ),
                    suggested_action=(
                        "Link the candidate, positioned provenance, and owning source row to the same "
                        "observation or re-enter the row manually."
                    ),
                )
            )

        if quantity is not None and unit_price is not None and line_value is not None:
            if None in {
                arithmetic_quantity,
                arithmetic_unit_price,
                arithmetic_line_value,
            }:
                quantity_price_unusable = True
            else:
                quantity_price_applicable = True
                expected = _exact_decimal_product(
                    arithmetic_quantity,
                    arithmetic_unit_price,
                )
                if expected is not None and evaluation_input.allow_negative_rows and arithmetic_line_value < 0:
                    expected = expected.copy_abs().copy_negate()
                if expected is None:
                    quantity_price_unusable = True
                elif expected != arithmetic_line_value:
                    quantity_price_failed = True
                    issues.append(
                        _coverage_issue(
                            code="quantity_price_reconciliation_failed",
                            severity="blocked",
                            message=("Printed line value does not equal exact quantity multiplied by unit price."),
                            candidate_ids=(candidate_id,),
                            field_keys=(f"line_items[{candidate_id}].line_value",),
                            observation_ids=tuple(candidate.observation_ids),
                            suggested_action=(
                                "Correct the affected quantity, unit price, or line value and rerun coverage."
                            ),
                        )
                    )

        negative_field_keys = [
            f"line_items[{candidate_id}].{field_name}"
            for field_name, value in (
                ("quantity", quantity),
                ("unit_price", unit_price),
            )
            if value is not None and value < 0
        ]
        if line_value is not None and line_value < 0 and not evaluation_input.allow_negative_rows:
            negative_field_keys.append(f"line_items[{candidate_id}].line_value")
        if negative_field_keys:
            issues.append(
                _coverage_issue(
                    code="negative_invoice_row_not_allowed",
                    severity="blocked",
                    message="A negative invoice row is not authorized by the active coverage policy.",
                    candidate_ids=(candidate_id,),
                    field_keys=tuple(negative_field_keys),
                    observation_ids=tuple(candidate.observation_ids),
                    suggested_action=(
                        "Correct negative quantity or unit price values; only a reviewed "
                        "credit line value may use the negative-row policy."
                    ),
                )
            )

    row_currencies = {currency for candidate in accepted_candidates if (currency := _candidate_currency(candidate))}
    mixed_row_currencies = len(row_currencies) > 1 or bool(
        transaction_currency and row_currencies and row_currencies != {transaction_currency}
    )
    if mixed_row_currencies:
        issues.append(
            _coverage_issue(
                code="currency_reconciliation_failed",
                severity="review_required",
                message=(
                    "Invoice rows contain more than one raw currency; a conversion flag alone "
                    "does not provide converted monetary amounts."
                ),
                candidate_ids=tuple(candidate.candidate_id for candidate in accepted_candidates),
                field_keys=("currency.transaction_currency",),
                observation_ids=_candidate_observation_ids(accepted_candidates),
                suggested_action=(
                    "Confirm one transaction currency and supply source-backed converted monetary amounts "
                    "before monetary reconciliation."
                ),
            )
        )

    line_currency_compatible = not (
        mixed_row_currencies
        or currency_unusable_candidate_ids
        or _raw_currency_invalid(evaluation_input.transaction_currency)
    )

    line_values: list[Decimal] = []
    for candidate in accepted_candidates:
        line_value = _candidate_arithmetic_number(
            candidate.exact_value,
            candidate.value,
        )
        if line_value is not None:
            line_values.append(line_value)
    comparable_declared_totals: list[tuple[str, Decimal]] = []
    unusable_declared_total = False
    row_currency = next(iter(row_currencies)) if len(row_currencies) == 1 else None
    expected_total_currency = transaction_currency or row_currency
    for field_key, amount_field, exact_total in (
        (
            "invoice.goods_value",
            "declared_subtotal",
            evaluation_input.declared_subtotal,
        ),
        (
            "invoice.total_amount",
            "declared_total",
            evaluation_input.declared_total,
        ),
    ):
        if exact_total is None:
            continue
        total_source_row_ids, total_observation_ids = _coverage_amount_source_anchors(
            evaluation_input,
            amount_field=amount_field,
        )
        raw_total_currency = (exact_total.currency or "").strip()
        total_currency = _normalize_coverage_currency(raw_total_currency)
        invalid_total_currency = bool(exact_total.currency_mismatch or (raw_total_currency and total_currency is None))
        if invalid_total_currency:
            unusable_declared_total = True
            issues.append(
                _coverage_issue(
                    code="currency_reconciliation_failed",
                    severity="review_required",
                    message="A declared invoice total has invalid or mismatched currency evidence.",
                    field_keys=(field_key,),
                    source_row_ids=total_source_row_ids,
                    observation_ids=total_observation_ids,
                    suggested_action="Confirm the printed currency for the declared total.",
                )
            )
        total_value = _usable_exact_number_value(exact_total)
        if total_value is None:
            unusable_declared_total = True
            issues.append(
                _coverage_issue(
                    code="invoice_total_source_precision_unverified",
                    severity="review_required",
                    message="A declared invoice total is not usable as exact source evidence.",
                    field_keys=(field_key,),
                    source_row_ids=total_source_row_ids,
                    observation_ids=total_observation_ids,
                    suggested_action=(
                        "Recover the printed total with its exact token and scale before reconciliation."
                    ),
                )
            )
            continue
        if total_currency and expected_total_currency and total_currency != expected_total_currency:
            unusable_declared_total = True
            issues.append(
                _coverage_issue(
                    code="currency_reconciliation_failed",
                    severity="review_required",
                    message="A declared invoice total currency conflicts with the transaction currency.",
                    candidate_ids=tuple(candidate.candidate_id for candidate in accepted_candidates),
                    field_keys=(field_key,),
                    source_row_ids=total_source_row_ids,
                    observation_ids=(
                        *_candidate_observation_ids(accepted_candidates),
                        *total_observation_ids,
                    ),
                    suggested_action=(
                        "Correct the declared total currency or provide source-backed converted amounts."
                    ),
                )
            )
            continue
        if line_currency_compatible:
            comparable_declared_totals.append((field_key, total_value))

    line_total_applicable = bool(comparable_declared_totals) and (
        bool(accepted_candidates)
        and len(line_values) == len(accepted_candidates)
        and candidate_id_set == accepted_id_set | set(duplicate_ids)
        and line_currency_compatible
    )
    line_total_failed = False
    if line_total_applicable:
        line_sum = _exact_decimal_sum(line_values)
        for field_key, expected_total in comparable_declared_totals:
            if line_sum == expected_total:
                continue
            amount_field: InvoiceCoverageAmountField = (
                "declared_subtotal" if field_key == "invoice.goods_value" else "declared_total"
            )
            total_source_row_ids, total_observation_ids = _coverage_amount_source_anchors(
                evaluation_input,
                amount_field=amount_field,
            )
            line_total_failed = True
            issues.append(
                _coverage_issue(
                    code="invoice_total_unreconciled",
                    severity="blocked",
                    message=("The exact sum of invoice rows does not equal the declared invoice total."),
                    candidate_ids=tuple(candidate.candidate_id for candidate in accepted_candidates),
                    field_keys=(field_key,),
                    source_row_ids=total_source_row_ids,
                    observation_ids=(
                        *_candidate_observation_ids(accepted_candidates),
                        *total_observation_ids,
                    ),
                    suggested_action=("Recover missing rows or correct the affected row/declared total values."),
                )
            )
    line_total_check = (
        False if line_total_failed else None if not line_total_applicable or unusable_declared_total else True
    )
    if evaluation_input.require_balanced and line_total_check is not True and not line_total_failed:
        balanced_source_row_ids, balanced_observation_ids = _coverage_amount_source_anchors(
            evaluation_input,
            amount_field="declared_subtotal",
        )
        total_source_row_ids, total_observation_ids = _coverage_amount_source_anchors(
            evaluation_input,
            amount_field="declared_total",
        )
        issues.append(
            _coverage_issue(
                code="invoice_total_missing_for_reconciliation",
                severity="review_required",
                message=("Balanced invoice coverage requires an applicable and passed exact line-sum check."),
                field_keys=("invoice.goods_value", "invoice.total_amount"),
                source_row_ids=(
                    *balanced_source_row_ids,
                    *total_source_row_ids,
                ),
                observation_ids=(
                    *balanced_observation_ids,
                    *total_observation_ids,
                ),
                suggested_action=(
                    "Recover compatible exact line values and an authoritative printed total, "
                    "then rerun until the exact line-sum check is applicable and passed."
                ),
            )
        )

    for alternative in sorted(
        evaluation_input.candidate_alternatives,
        key=lambda item: item.alternative_id,
    ):
        if not alternative.conflicting_fields:
            continue
        issues.append(
            _coverage_issue(
                code=alternative.reason_code or "candidate_material_conflict",
                severity="review_required",
                message="A material alternative remains unresolved for an invoice row.",
                candidate_ids=(alternative.selected_candidate_id,),
                field_keys=tuple(
                    f"line_items[{alternative.selected_candidate_id}].{field_name}"
                    for field_name in alternative.conflicting_fields
                ),
                observation_ids=tuple(alternative.candidate.observation_ids),
                suggested_action=("Select or correct the source-backed value before approving coverage."),
            )
        )

    for code in sorted(set(evaluation_input.prior_gap_codes)):
        if code in {"coverage_recompute_required", "legacy_invoice_coverage_not_recomputed"}:
            continue
        field_keys, source_row_ids, observation_ids = _prior_gap_amount_source_scope(
            evaluation_input,
            code=code,
        )
        issues.append(
            _coverage_issue(
                code=code,
                severity=_severity_for_prior_gap(code),
                message="A prior extraction or fusion gap remains unresolved.",
                field_keys=field_keys,
                source_row_ids=source_row_ids,
                observation_ids=observation_ids,
                suggested_action="Resolve the recorded extraction gap and rerun coverage.",
            )
        )
    for code in sorted(set(evaluation_input.cross_document_warning_codes)):
        issues.append(
            _coverage_issue(
                code=code,
                severity="warning",
                message="A cross-document package or weight signal needs review.",
                suggested_action=("Review the supporting document comparison; do not change invoice arithmetic."),
            )
        )

    if evaluation_input.status_override is not None:
        override_code, override_action = {
            ExtractionRunStatus.NOT_CHECKED: (
                "coverage_evaluation_not_checked",
                "Run the invoice coverage evaluator before approving the extracted rows.",
            ),
            ExtractionRunStatus.FAILED: (
                "coverage_evaluation_failed",
                "Resolve the evaluator failure and rerun invoice coverage before approval.",
            ),
        }[evaluation_input.status_override]
        issues.append(
            _coverage_issue(
                code=override_code,
                severity="blocked",
                message="Invoice coverage was overridden by an explicit evaluator status.",
                candidate_ids=tuple(candidate.candidate_id for candidate in accepted_candidates),
                observation_ids=_candidate_observation_ids(accepted_candidates),
                suggested_action=override_action,
            )
        )

    issues = _stable_unique_issues(issues)
    field_decisions = _stable_unique_field_decisions(field_decisions)
    state = _state_from_issues(issues, has_candidates=bool(accepted_candidates))
    status = {
        InvoiceLineExtractionState.COMPLETE: ExtractionRunStatus.COMPLETE,
        InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY: ExtractionRunStatus.NEEDS_REVIEW,
        InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW: ExtractionRunStatus.NEEDS_REVIEW,
        InvoiceLineExtractionState.BLOCKED: ExtractionRunStatus.BLOCKED,
    }[state]
    if evaluation_input.status_override is not None:
        state = InvoiceLineExtractionState.BLOCKED
        status = evaluation_input.status_override
    coverage_passed = state is InvoiceLineExtractionState.COMPLETE
    observation_ids = tuple(
        dict.fromkeys(
            [
                *(
                    observation_id
                    for item in sorted(inventory, key=_inventory_sort_key)
                    for observation_id in item.source_observation_ids
                ),
                *_candidate_observation_ids(candidates),
                *(
                    observation_id
                    for alternative in sorted(
                        evaluation_input.candidate_alternatives,
                        key=lambda item: item.alternative_id,
                    )
                    for observation_id in alternative.candidate.observation_ids
                ),
                *(
                    observation_id
                    for source in sorted(
                        evaluation_input.amount_sources,
                        key=lambda item: item.amount_field,
                    )
                    for observation_id in source.observation_ids
                ),
            ]
        )
    )
    material_missing = tuple(
        sorted(
            {
                field_key
                for issue in issues
                if issue.code == "invoice_line_material_field_missing"
                for field_key in issue.field_keys
            }
        )
    )
    canonical_evaluation_input = evaluation_input.model_copy(
        update={
            "candidates": tuple(candidates),
            "row_inventory": inventory,
        },
        deep=True,
    )
    coverage = _coverage_report(
        evaluation_input=canonical_evaluation_input,
        status=status,
        state=state,
        candidates=candidates,
        inventory=inventory,
        accepted_ids=accepted_ids,
        duplicate_ids=duplicate_ids,
        observation_ids=observation_ids,
        material_missing=material_missing,
        issues=issues,
        field_decisions=field_decisions,
        quantity_price_check=(
            False
            if quantity_price_failed
            else None
            if quantity_price_unusable or not quantity_price_applicable
            else True
        ),
        line_total_check=line_total_check,
    )
    result_payload = {
        "candidates": tuple(candidates),
        "row_inventory": inventory,
        "amount_sources": evaluation_input.amount_sources,
        "coverage": coverage,
        "requested_keys": tuple(dict.fromkeys(requested_keys)),
        "not_found_keys": tuple(dict.fromkeys(not_found_keys)),
        "unresolved_keys": tuple(dict.fromkeys(unresolved_keys)),
        "coverage_invariants_passed": coverage_passed,
    }
    return InvoiceCoverageEvaluationResult.model_validate(result_payload)


def canonicalize_invoice_coverage_evaluation_input(
    evaluation_input: InvoiceCoverageEvaluationInput,
    evaluation_result: InvoiceCoverageEvaluationResult,
) -> InvoiceCoverageEvaluationInput:
    """Return the immutable, idempotent input represented by an evaluation.

    The evaluator may deterministically calculate a unit price or stamp a
    duplicate proof. Persisting those canonical outputs makes later replay
    stable and binds the stored result to the exact coverage digest.
    Legacy shadow inputs are audit-only and deliberately excluded from the
    active digest, so they stay on the coverage report rather than the replay
    input.
    """

    canonical = evaluation_input.model_copy(
        update={
            "candidates": evaluation_result.candidates,
            "row_inventory": evaluation_result.row_inventory,
            "legacy_coverage": None,
            "legacy_coverage_invariants_passed": False,
        },
        deep=True,
    )
    if canonical.content_sha256 != evaluation_result.coverage.input_sha256:
        raise ValueError("canonical coverage input does not match evaluator digest")
    return canonical


def _coverage_report(
    *,
    evaluation_input: InvoiceCoverageEvaluationInput,
    status: ExtractionRunStatus,
    state: InvoiceLineExtractionState,
    candidates: Sequence[GoodsLineCandidate],
    inventory: Sequence[ExtractionRowInventoryItem],
    accepted_ids: tuple[str, ...],
    duplicate_ids: tuple[str, ...],
    observation_ids: tuple[str, ...],
    material_missing: tuple[str, ...],
    issues: Sequence[ExtractionCoverageIssue],
    field_decisions: Sequence[ExtractionCoverageFieldDecision],
    quantity_price_check: bool | None,
    line_total_check: bool | None,
) -> ExtractionCoverageReport:
    """Build the shared coverage contract without relying on legacy state."""

    issue_codes = tuple(
        dict.fromkeys(issue.code for issue in issues if issue.severity in {"review_required", "blocked"})
    )
    if any(issue.code == "prior_line_total_check_failed" for issue in issues):
        line_total_check = False
    accepted_id_set = set(accepted_ids)
    accepted_candidates = [candidate for candidate in candidates if candidate.candidate_id in accepted_id_set]
    candidate_ids = tuple(dict.fromkeys(candidate.candidate_id for candidate in candidates))
    currency_applicable = bool(
        evaluation_input.transaction_currency
        or any(_candidate_currency(candidate) for candidate in accepted_candidates)
        or any(issue.code == "currency_reconciliation_failed" for issue in issues)
    )
    currency_check: bool | None = (
        not any(issue.code == "currency_reconciliation_failed" for issue in issues) if currency_applicable else None
    )
    payload: dict[str, object] = {
        "schema_version": "extraction_coverage.v2",
        "evaluator_version": evaluation_input.evaluator_version,
        "input_sha256": evaluation_input.content_sha256,
        "status": status,
        "line_state": state,
        "invoice_signal_count": evaluation_input.invoice_signal_count,
        "source_table_count": evaluation_input.source_table_count,
        "source_row_signal_count": len(inventory),
        "candidate_row_count": len(candidate_ids),
        "accepted_row_count": len(accepted_ids),
        "duplicate_candidate_count": len(duplicate_ids),
        "material_field_missing": material_missing,
        "unresolved_gap_codes": issue_codes,
        "quantity_price_checks_passed": quantity_price_check,
        "line_total_check_passed": line_total_check,
        "currency_check_passed": currency_check,
        "source_anchor_check_passed": bool(accepted_candidates)
        and not any(issue.code == "candidate_source_anchor_missing" for issue in issues),
        "candidate_row_ids": candidate_ids,
        "accepted_candidate_ids": accepted_ids,
        "duplicate_candidate_ids": duplicate_ids,
        "input_observation_ids": observation_ids,
        "issues": tuple(issues),
        "field_decisions": tuple(field_decisions),
        "legacy_shadow": _legacy_shadow(evaluation_input),
    }
    return ExtractionCoverageReport.model_validate(
        {key: value for key, value in payload.items() if key in ExtractionCoverageReport.model_fields}
    )


def _coverage_issue(
    *,
    code: str,
    severity: str,
    message: str,
    candidate_ids: tuple[str, ...] = (),
    field_keys: tuple[str, ...] = (),
    source_row_ids: tuple[str, ...] = (),
    observation_ids: tuple[str, ...] = (),
    suggested_action: str,
) -> ExtractionCoverageIssue:
    del message  # Reviewer text belongs in the stable suggested action.
    payload: dict[str, object] = {
        "issue_id": _coverage_issue_id(
            code=code,
            candidate_ids=candidate_ids,
            field_keys=field_keys,
            source_row_ids=source_row_ids,
            observation_ids=observation_ids,
        ),
        "code": code,
        "severity": severity,
        "affected_candidate_ids": tuple(sorted(set(candidate_ids))),
        "field_keys": tuple(sorted(set(field_keys))),
        "source_row_ids": tuple(sorted(set(source_row_ids))),
        "source_observation_ids": tuple(sorted(set(observation_ids))),
        "suggested_action": suggested_action,
    }
    return ExtractionCoverageIssue.model_validate(
        {key: value for key, value in payload.items() if key in ExtractionCoverageIssue.model_fields}
    )


def _field_decision(
    *,
    candidate_id: str,
    field_key: str,
    value_origin: FieldValueOrigin,
    exact_value: ExactCustomsNumber | None,
    requires_confirmation: bool,
    observation_ids: tuple[str, ...],
) -> ExtractionCoverageFieldDecision:
    payload: dict[str, object] = {
        "candidate_id": candidate_id,
        "field_key": field_key,
        "origin": value_origin,
        "value_present": exact_value is not None or value_origin is not FieldValueOrigin.MISSING,
        "requires_confirmation": requires_confirmation,
        "observation_ids": tuple(sorted(set(observation_ids))),
    }
    return ExtractionCoverageFieldDecision.model_validate(
        {key: value for key, value in payload.items() if key in ExtractionCoverageFieldDecision.model_fields}
    )


def _state_from_issues(
    issues: Sequence[ExtractionCoverageIssue],
    *,
    has_candidates: bool,
) -> InvoiceLineExtractionState:
    codes = {issue.code for issue in issues if issue.severity in {"review_required", "blocked"}}
    if codes & _BLOCKING_CODES or not has_candidates:
        return InvoiceLineExtractionState.BLOCKED
    if codes & _PARTIAL_CODES:
        return InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    if codes & _AMBIGUOUS_CODES or any(issue.severity == "review_required" for issue in issues):
        return InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
    return InvoiceLineExtractionState.COMPLETE


def _ordered_line_fields(
    evaluation_input: InvoiceCoverageEvaluationInput,
) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                *evaluation_input.required_line_fields,
                *evaluation_input.material_line_fields,
            }
        )
    )


def _candidate_field_present(
    candidate: GoodsLineCandidate,
    field_name: str,
    *,
    quantity: Decimal | None,
    unit_price: Decimal | None,
    line_value: Decimal | None,
) -> bool:
    match field_name:
        case "description":
            return bool(candidate.description.strip())
        case "quantity":
            return quantity is not None
        case "unit":
            return bool((candidate.unit or "").strip())
        case "unit_price":
            return unit_price is not None
        case "line_value" | "value":
            return line_value is not None
        case "currency":
            return _candidate_has_currency_evidence(candidate)
        case "origin_country":
            return bool((candidate.origin_country or "").strip())
        case _:
            value = getattr(candidate, field_name, None)
            return value is not None and value != "" and value != []


def _candidate_field_origin(
    candidate: GoodsLineCandidate,
    field_name: str,
) -> FieldValueOrigin:
    exact_value = _candidate_exact_field(candidate, field_name)
    if _exact_number_requires_source_review(exact_value):
        return FieldValueOrigin.INFERRED
    if field_name == "unit_price":
        return candidate.unit_price_origin
    return FieldValueOrigin.PRINTED


def _candidate_exact_field(
    candidate: GoodsLineCandidate,
    field_name: str,
) -> ExactCustomsNumber | None:
    return {
        "quantity": candidate.exact_quantity,
        "unit_price": candidate.exact_unit_price,
        "line_value": candidate.exact_value,
        "value": candidate.exact_value,
    }.get(field_name)


def _missing_value_origin() -> FieldValueOrigin:
    """Return the typed missing origin when available, else a safe fallback."""

    return FieldValueOrigin.MISSING


def _candidate_number(
    exact: ExactCustomsNumber | None,
    legacy: float | None,
) -> Decimal | None:
    if exact is not None:
        if exact.value is None or exact.ambiguous:
            return None
        return exact.value
    if legacy is None:
        return None
    try:
        return Decimal(str(legacy))
    except (InvalidOperation, ValueError):
        return None


def _candidate_arithmetic_number(
    exact: ExactCustomsNumber | None,
    legacy: float | None,
) -> Decimal | None:
    """Return a row number only when it can establish an exact equation."""

    if exact is not None and _exact_number_requires_source_review(exact):
        return None
    return _candidate_number(exact, legacy)


def _exact_number_requires_source_review(
    value: ExactCustomsNumber | None,
) -> bool:
    """Return whether a parsed row number lacks verified source precision."""

    return bool(
        value is not None
        and (
            value.value is None
            or value.ambiguous
            or value.requires_review
            or value.migrated_from_float
            or value.rounding_applied
            or value.currency_mismatch
            or _raw_currency_invalid(value.currency)
        )
    )


def _usable_exact_number_value(value: ExactCustomsNumber | None) -> Decimal | None:
    """Return a declared total only when its exact source token is usable."""

    if value is None or _exact_number_requires_source_review(value):
        return None
    return value.value


def _is_printed_exact(value: ExactCustomsNumber | None) -> bool:
    """Return whether a number is safe source-printed derivation evidence."""

    return bool(value is not None and value.value is not None and not _exact_number_requires_source_review(value))


def _exact_quotient(value: Decimal, quantity: Decimal) -> Decimal | None:
    """Return a terminating decimal quotient without using ambient context."""

    value_parts = _decimal_components(value)
    quantity_parts = _decimal_components(quantity)
    if value_parts is None or quantity_parts is None or quantity_parts[0] == 0:
        return None
    numerator, value_exponent = value_parts
    denominator, quantity_exponent = quantity_parts
    if denominator < 0:
        numerator = -numerator
        denominator = -denominator
    exponent_delta = value_exponent - quantity_exponent
    if exponent_delta >= 0:
        numerator *= 10**exponent_delta
    else:
        denominator *= 10 ** (-exponent_delta)
    common_divisor = gcd(abs(numerator), denominator)
    numerator //= common_divisor
    denominator //= common_divisor
    factor_two = 0
    factor_five = 0
    while denominator % 2 == 0:
        denominator //= 2
        factor_two += 1
    while denominator % 5 == 0:
        denominator //= 5
        factor_five += 1
    if denominator != 1:
        return None
    scale = max(factor_two, factor_five)
    numerator *= 2 ** (scale - factor_two)
    numerator *= 5 ** (scale - factor_five)
    return _decimal_from_components(numerator, -scale)


def _exact_decimal_product(left: Decimal, right: Decimal) -> Decimal | None:
    """Multiply finite decimals exactly without using ambient context."""

    left_parts = _decimal_components(left)
    right_parts = _decimal_components(right)
    if left_parts is None or right_parts is None:
        return None
    return _decimal_from_components(
        left_parts[0] * right_parts[0],
        left_parts[1] + right_parts[1],
    )


def _exact_decimal_sum(values: Sequence[Decimal]) -> Decimal | None:
    """Sum finite decimals exactly without using ambient context."""

    components = [_decimal_components(value) for value in values]
    if any(component is None for component in components):
        return None
    finite_components = [component for component in components if component is not None]
    if not finite_components:
        return Decimal("0")
    common_exponent = min(exponent for _, exponent in finite_components)
    coefficient = sum(
        value_coefficient * 10 ** (exponent - common_exponent) for value_coefficient, exponent in finite_components
    )
    return _decimal_from_components(coefficient, common_exponent)


def _decimal_components(value: Decimal) -> tuple[int, int] | None:
    """Return signed coefficient and exponent for one finite decimal."""

    if not value.is_finite():
        return None
    decimal_tuple = value.as_tuple()
    coefficient = 0
    for digit in decimal_tuple.digits:
        coefficient = coefficient * 10 + digit
    if decimal_tuple.sign:
        coefficient = -coefficient
    return coefficient, int(decimal_tuple.exponent)


def _decimal_from_components(coefficient: int, exponent: int) -> Decimal:
    """Build a decimal exactly from integer components."""

    sign = int(coefficient < 0)
    digits = tuple(int(digit) for digit in str(abs(coefficient))) or (0,)
    return Decimal((sign, digits, exponent))


def _candidate_currency(candidate: GoodsLineCandidate) -> str | None:
    explicit = _normalize_coverage_currency(candidate.currency)
    exact_currencies = {
        _normalize_coverage_currency(number.currency)
        for number in (candidate.exact_unit_price, candidate.exact_value)
        if number is not None and number.currency
    }
    exact_currencies.discard(None)
    if explicit and exact_currencies and exact_currencies != {explicit}:
        return None
    if explicit:
        return explicit
    if len(exact_currencies) == 1:
        return next(iter(exact_currencies))
    return None


def _candidate_currency_conflicted(candidate: GoodsLineCandidate) -> bool:
    """Return whether monetary fields carry contradictory currency evidence."""

    explicit = _normalize_coverage_currency(candidate.currency)
    exact_numbers = tuple(
        number for number in (candidate.exact_unit_price, candidate.exact_value) if number is not None
    )
    exact_currencies = {
        currency for number in exact_numbers if (currency := _normalize_coverage_currency(number.currency))
    }
    if any(number.currency_mismatch for number in exact_numbers):
        return True
    if len(exact_currencies) > 1:
        return True
    return bool(explicit and exact_currencies and exact_currencies != {explicit})


def _candidate_invalid_currency_field_keys(
    candidate: GoodsLineCandidate,
) -> tuple[str, ...]:
    """Return candidate fields carrying unsupported raw currency codes."""

    invalid_fields: list[str] = []
    if _raw_currency_invalid(candidate.currency):
        invalid_fields.append("currency")
    for field_name, number in (
        ("quantity", candidate.exact_quantity),
        ("unit_price", candidate.exact_unit_price),
        ("line_value", candidate.exact_value),
    ):
        if number is not None and _raw_currency_invalid(number.currency):
            invalid_fields.append(field_name)
    return tuple(dict.fromkeys(invalid_fields))


def _candidate_has_currency_evidence(candidate: GoodsLineCandidate) -> bool:
    """Return whether a row carries currency evidence, even if it conflicts."""

    if _normalize_coverage_currency(candidate.currency):
        return True
    return _candidate_currency(candidate) is not None


def _normalize_coverage_currency(value: str | None) -> str | None:
    """Normalize only shared ISO 4217 currency evidence."""

    return normalize_iso_currency_code(value)


def _raw_currency_invalid(value: str | None) -> bool:
    """Return whether non-empty raw currency evidence is unsupported."""

    return bool((value or "").strip() and _normalize_coverage_currency(value) is None)


def _candidate_source_anchor_complete(
    candidate: GoodsLineCandidate,
    *,
    owner_items: Sequence[ExtractionRowInventoryItem],
    document_id: str,
    segment_id: str | None,
) -> bool:
    """Return whether candidate identity, provenance, and owner are canonical."""

    if len(owner_items) != 1:
        return False
    positioned = _candidate_positioned_source_identities(
        candidate,
        document_id=document_id,
        segment_id=segment_id,
    )
    if not positioned:
        return False
    primary_identity, primary_provenance = positioned[0]
    if (
        primary_provenance.source_type.casefold() in _INFERRED_ANCHOR_SOURCE_TYPES
        or primary_provenance.source_region.casefold() in _INFERRED_ANCHOR_SOURCE_REGIONS
    ):
        return False
    valid_candidate_ids = {
        build_extraction_candidate_id(
            primary_identity,
            candidate_kind=candidate_kind,
        )
        for candidate_kind in ("source_row", "schema_line", "goods_line")
    }
    if candidate.candidate_id not in valid_candidate_ids:
        return False
    canonical_observations = {build_extraction_observation_id(identity) for identity, _provenance in positioned}
    primary_observation = build_extraction_observation_id(primary_identity)
    candidate_observations = {item for item in candidate.observation_ids if item}
    provenance_observations = {
        observation_id
        for provenance in candidate.provenance
        for observation_id in provenance.observation_ids
        if observation_id
    }
    owner = owner_items[0]
    return bool(
        primary_observation in candidate_observations
        and candidate_observations <= canonical_observations
        and provenance_observations == candidate_observations
        and owner.source_row_id == build_extraction_source_row_id(primary_identity)
        and set(owner.source_observation_ids) == candidate_observations
    )


def _candidate_positioned_source_identities(
    candidate: GoodsLineCandidate,
    *,
    document_id: str,
    segment_id: str | None,
) -> tuple[tuple[ExtractionSourceRowIdentity, EvidenceProvenance], ...]:
    """Return unique positioned identities with their provenance objects."""

    positioned: list[tuple[ExtractionSourceRowIdentity, EvidenceProvenance]] = []
    seen: set[str] = set()
    for provenance in candidate.provenance:
        row_number = provenance.row_number if provenance.row_number is not None and provenance.row_number > 0 else None
        line_number = (
            provenance.line_number if provenance.line_number is not None and provenance.line_number > 0 else None
        )
        if row_number is None and line_number is None and not provenance.cell_ids:
            continue
        applied_document_id = provenance.source_document_id or document_id
        if not applied_document_id:
            continue
        page_number = (
            provenance.page_number if provenance.page_number is not None and provenance.page_number > 0 else None
        )
        identity = ExtractionSourceRowIdentity(
            document_id=applied_document_id,
            segment_id=provenance.source_segment_id or segment_id,
            page_id=(provenance.page_id or (f"page-{page_number}" if page_number is not None else None)),
            page_number=page_number,
            table_id=provenance.table_id,
            row_number=row_number,
            line_number=line_number,
            cell_ids=tuple(sorted(set(provenance.cell_ids))),
        )
        identity_key = json.dumps(
            identity.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        if identity_key in seen:
            continue
        seen.add(identity_key)
        positioned.append((identity, provenance))
    return tuple(positioned)


def _candidate_anchor_observation_ids(
    candidate: GoodsLineCandidate,
    *,
    owner_items: Sequence[ExtractionRowInventoryItem],
) -> tuple[str, ...]:
    """Return stable observations involved in a candidate anchor decision."""

    return tuple(
        sorted(
            {
                *candidate.observation_ids,
                *(observation_id for item in owner_items for observation_id in item.source_observation_ids),
                *(
                    observation_id
                    for provenance in candidate.provenance
                    for observation_id in provenance.observation_ids
                ),
            }
            - {""}
        )
    )


def _candidate_observation_ids(
    candidates: Sequence[GoodsLineCandidate],
) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            observation_id
            for candidate in candidates
            for observation_id in (
                *candidate.observation_ids,
                *(item for provenance in candidate.provenance for item in provenance.observation_ids),
            )
            if observation_id
        )
    )


def _coverage_amount_source_anchors(
    evaluation_input: InvoiceCoverageEvaluationInput,
    *,
    amount_field: InvoiceCoverageAmountField,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return canonical row and observation anchors for one invoice amount."""

    source = next(
        (item for item in evaluation_input.amount_sources if item.amount_field == amount_field),
        None,
    )
    if source is None:
        return (), ()
    return (
        tuple(dict.fromkeys(build_extraction_source_row_id(identity) for identity in source.source_identities)),
        tuple(dict.fromkeys(source.observation_ids)),
    )


def _prior_gap_amount_source_scope(
    evaluation_input: InvoiceCoverageEvaluationInput,
    *,
    code: str,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Return reviewer-facing amount evidence for one replay-derived gap."""

    amount_field_keys: tuple[
        tuple[InvoiceCoverageAmountField, str],
        ...,
    ]
    if code.startswith("invoice_declared_subtotal_"):
        amount_field_keys = (("declared_subtotal", "invoice.goods_value"),)
    elif code.startswith("invoice_declared_total_"):
        amount_field_keys = (("declared_total", "invoice.total_amount"),)
    elif code == "invoice_total_tax_adjustment_not_permitted":
        amount_field_keys = (("tax_amount", "invoice.tax_amount"),)
    elif code == "invoice_total_freight_adjustment_not_permitted":
        amount_field_keys = (("freight_amount", "valuation.freight_amount"),)
    elif code == "invoice_total_insurance_adjustment_not_permitted":
        amount_field_keys = (("insurance_amount", "valuation.insurance_amount"),)
    elif code.startswith("invoice_total_adjustment_"):
        amount_field_keys = (
            ("discount_amount", "invoice.discount_amount"),
            ("credit_amount", "invoice.credit_amount"),
            ("tax_amount", "invoice.tax_amount"),
            ("freight_amount", "valuation.freight_amount"),
            ("insurance_amount", "valuation.insurance_amount"),
        )
    elif code == "invoice_transaction_currency_unsupported":
        return (("currency.transaction_currency",), (), ())
    else:
        return (), (), ()

    source_row_ids: list[str] = []
    observation_ids: list[str] = []
    for amount_field, _field_key in amount_field_keys:
        amount_source_rows, amount_observations = _coverage_amount_source_anchors(
            evaluation_input,
            amount_field=amount_field,
        )
        source_row_ids.extend(amount_source_rows)
        observation_ids.extend(amount_observations)
    return (
        tuple(field_key for _amount_field, field_key in amount_field_keys),
        tuple(dict.fromkeys(source_row_ids)),
        tuple(dict.fromkeys(observation_ids)),
    )


def _duplicate_is_proven(
    item: ExtractionRowInventoryItem,
    *,
    candidates_by_id: dict[str, GoodsLineCandidate],
    accepted_candidates: Sequence[GoodsLineCandidate],
    document_id: str,
    segment_id: str | None,
) -> bool:
    """Return whether a duplicate is structurally tied to an accepted row.

    Reason codes express intent only. Automatic proof additionally requires an
    equivalent candidate representation that shares a canonical positioned
    source identity and its derived observation with an accepted row. A future
    reviewer-confirmation path must supply an audit event; the legacy
    ``reviewer_confirmed_duplicate`` string is deliberately insufficient.
    """

    if not {
        "duplicate_source_identity_confirmed",
        "exact_source_duplicate",
    } & set(item.reason_codes):
        return False
    duplicate_candidates = [
        candidates_by_id[candidate_id] for candidate_id in item.candidate_ids if candidate_id in candidates_by_id
    ]
    if len(duplicate_candidates) != len(item.candidate_ids):
        return False
    return all(
        any(
            _candidate_parser_representation_equivalent(
                duplicate,
                accepted,
                document_id=document_id,
                segment_id=segment_id,
            )
            for accepted in accepted_candidates
            if accepted.candidate_id != duplicate.candidate_id
        )
        for duplicate in duplicate_candidates
    )


def _candidate_parser_representation_equivalent(
    duplicate: GoodsLineCandidate,
    accepted: GoodsLineCandidate,
    *,
    document_id: str,
    segment_id: str | None,
) -> bool:
    """Return whether two value-equivalent rows cite one canonical source."""

    if _candidate_material_signature(duplicate) != _candidate_material_signature(accepted):
        return False
    duplicate_identities = _candidate_canonical_identity_observations(
        duplicate,
        document_id=document_id,
        segment_id=segment_id,
    )
    accepted_identities = _candidate_canonical_identity_observations(
        accepted,
        document_id=document_id,
        segment_id=segment_id,
    )
    return bool(set(duplicate_identities) & set(accepted_identities))


def _candidate_material_signature(
    candidate: GoodsLineCandidate,
) -> tuple[object, ...] | None:
    """Return strict material values required for parser equivalence."""

    description = " ".join(candidate.description.casefold().split())
    line_value = _candidate_number(candidate.exact_value, candidate.value)
    if not description or line_value is None:
        return None
    return (
        description,
        _candidate_number(candidate.exact_quantity, candidate.quantity),
        (candidate.unit or "").strip().upper(),
        _candidate_number(candidate.exact_unit_price, candidate.unit_price),
        line_value,
        _candidate_currency(candidate),
        (candidate.origin_country or "").strip().upper(),
    )


def _candidate_canonical_identity_observations(
    candidate: GoodsLineCandidate,
    *,
    document_id: str,
    segment_id: str | None,
) -> dict[str, str]:
    """Return positioned identities backed by their canonical observations."""

    candidate_observations = set(candidate.observation_ids)
    identities: dict[str, str] = {}
    for identity, provenance in _candidate_positioned_source_identities(
        candidate,
        document_id=document_id,
        segment_id=segment_id,
    ):
        observation_id = build_extraction_observation_id(identity)
        if observation_id not in candidate_observations or observation_id not in provenance.observation_ids:
            continue
        identity_key = json.dumps(
            identity.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        identities[identity_key] = observation_id
    return identities


def _exclusion_is_proven(item: ExtractionRowInventoryItem) -> bool:
    """Return whether deterministic row semantics justify non-goods exclusion."""

    return bool(
        not item.candidate_ids
        and item.disposition_proof_origin == "deterministic_source_semantics"
        and item.disposition_proof_version == DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
        and bool(_PROVEN_EXCLUSION_CODES & set(item.reason_codes))
    )


def _severity_for_prior_gap(code: str) -> str:
    if code in _BLOCKING_CODES:
        return "blocked"
    if code in _AMBIGUOUS_CODES or "conflict" in code or "ambiguous" in code:
        return "review_required"
    return "review_required"


def _coverage_issue_id(
    *,
    code: str,
    candidate_ids: Sequence[str],
    field_keys: Sequence[str],
    source_row_ids: Sequence[str],
    observation_ids: Sequence[str],
) -> str:
    """Return a stable issue identity from code and affected source scope."""

    payload = {
        "code": code,
        "candidate_ids": sorted(set(candidate_ids)),
        "field_keys": sorted(set(field_keys)),
        "source_row_ids": sorted(set(source_row_ids)),
        "observation_ids": sorted(set(observation_ids)),
    }
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
    return f"invoice_coverage.{code[:24]}.{digest}"


def _legacy_shadow(
    evaluation_input: InvoiceCoverageEvaluationInput,
) -> ExtractionCoverageLegacyShadow | None:
    """Retain the inactive legacy decision without influencing active state."""

    legacy = evaluation_input.legacy_coverage
    if legacy is None:
        return None
    if legacy.evaluator_version == evaluation_input.evaluator_version and legacy.legacy_shadow is not None:
        return legacy.legacy_shadow
    return ExtractionCoverageLegacyShadow(
        evaluator_version=legacy.evaluator_version or "legacy",
        input_sha256=legacy.input_sha256,
        status=legacy.status,
        line_state=legacy.line_state,
        coverage_invariants_passed=(evaluation_input.legacy_coverage_invariants_passed),
        unresolved_gap_codes=tuple(
            dict.fromkeys(
                normalized
                for code in legacy.unresolved_gap_codes
                if (
                    normalized := re.sub(
                        r"[^a-z0-9]+",
                        "_",
                        code.casefold(),
                    ).strip("_")
                )
            )
        ),
    )


def _inventory_sort_key(item: ExtractionRowInventoryItem) -> tuple[int, str]:
    return item.source_sequence, item.source_row_id


def _unanchored_orphan_inventory_item(
    candidate: GoodsLineCandidate,
    *,
    evaluation_input: InvoiceCoverageEvaluationInput,
    source_sequence: int,
) -> ExtractionRowInventoryItem | None:
    """Preserve an evidenced orphan as unresolved without inventing an anchor."""

    observation_ids = _candidate_anchor_observation_ids(candidate, owner_items=())
    if not candidate.candidate_id or not observation_ids:
        return None
    stable_payload = json.dumps(
        {
            "candidate_id": candidate.candidate_id,
            "document_id": evaluation_input.document_id,
            "observation_ids": observation_ids,
            "segment_id": evaluation_input.segment_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    source_row_id = f"unanchored:{hashlib.sha256(stable_payload.encode('utf-8')).hexdigest()[:40]}"
    return ExtractionRowInventoryItem(
        source_row_id=source_row_id,
        source_sequence=source_sequence,
        candidate_ids=(candidate.candidate_id,),
        source_observation_ids=observation_ids,
        disposition="unresolved",
        reason_codes=("source_row_candidate_missing",),
    )


def _candidate_source_sort_key(
    candidate: GoodsLineCandidate,
    *,
    fallback_sequence: int,
) -> tuple[object, ...]:
    """Order rows by visible source position before opaque content IDs."""

    positioned = [
        (
            provenance.source_document.casefold(),
            provenance.page_number or 2**31 - 1,
            provenance.table_id or "",
            provenance.row_number or 2**31 - 1,
            provenance.line_number or 2**31 - 1,
            provenance.source_segment_id or "",
        )
        for provenance in candidate.provenance
        if provenance.source_document
        or provenance.page_number is not None
        or provenance.row_number is not None
        or provenance.line_number is not None
    ]
    if positioned:
        return (0, *min(positioned), candidate.candidate_id)
    return (1, "", fallback_sequence, candidate.candidate_id)


def _stable_unique_issues(
    issues: Iterable[ExtractionCoverageIssue],
) -> list[ExtractionCoverageIssue]:
    severity_rank = {
        "info": 0,
        "warning": 1,
        "review_required": 2,
        "blocked": 3,
    }
    by_id: dict[str, ExtractionCoverageIssue] = {}
    for issue in issues:
        existing = by_id.get(issue.issue_id)
        if existing is None or severity_rank[issue.severity] > severity_rank[existing.severity]:
            by_id[issue.issue_id] = issue
    return [by_id[key] for key in sorted(by_id)]


def _stable_unique_field_decisions(
    decisions: Iterable[ExtractionCoverageFieldDecision],
) -> list[ExtractionCoverageFieldDecision]:
    by_payload = {_stable_model_payload(decision): decision for decision in decisions}
    return [by_payload[key] for key in sorted(by_payload)]


def _stable_model_payload(value: object) -> str:
    payload = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
