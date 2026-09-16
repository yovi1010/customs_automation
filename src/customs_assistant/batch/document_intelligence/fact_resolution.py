"""One deterministic field-resolution policy shared by comparison and validation.

This module resolves evidence, not authorization. Snapshot identity, row coverage,
and domain prerequisites remain independent invariants, not competing fact truth.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from customs_assistant.batch.document_intelligence.packet_comparison import (
    _FIELD_SPECS,
    ComparisonFieldStatus,
    PacketComparisonMatrix,
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyReport,
    PacketConsistencyReviewer,
    _decimal_from_value,
    _normalized_text_value,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.core.money import MoneyReconciliationInput, MoneyReconciliationResult, parse_money_amount, reconcile_money_equations

if TYPE_CHECKING:
    from collections.abc import Mapping

    from customs_assistant.batch.document_intelligence.models import DeclarationFact, DocumentBundle
    from customs_assistant.batch.document_intelligence.review_commands import PacketReviewCommandLog
    from customs_assistant.batch.document_intelligence.snapshots import ReviewedPacketSnapshot

FactResolutionState = Literal["resolved", "resolved_with_warning", "needs_review", "missing_uncertain"]


def reviewed_fact_selections(
    log: PacketReviewCommandLog | None,
    snapshot: ReviewedPacketSnapshot | None = None,
) -> dict[str, str]:
    """Read explicit choices from the exact applied command-log position."""
    if log is None:
        return {}
    selected: dict[str, str] = {}
    keys = {spec.field_key for spec in _FIELD_SPECS}
    commands = log.commands[: snapshot.command_log_position] if snapshot else log.commands
    for command in commands:
        if command.command_type == ReviewCommandType.CORRECT_FACT and command.target_id in keys:
            if command.after_value is not None:
                selected[command.target_id] = command.after_value
        elif command.command_type == ReviewCommandType.EDIT_GOODS_ROW:
            if command.field_key and command.field_key.startswith("goods-line:") and command.after_value is not None:
                selected[command.field_key] = command.after_value
            if (
                snapshot
                and len(snapshot.reviewed_rows) == 1
                and command.goods_row is not None
                and command.target_id == snapshot.reviewed_rows[0].line_id
            ):
                selected["goods.description"] = command.goods_row.description
    if snapshot and snapshot.origin_unknown_decision is not None:
        selected.pop("country.origin_country", None)
    return selected


class CanonicalFactResolution(BaseModel):
    """Canonical value and disposition; evidence remains on the matrix field."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    field_key: str
    state: FactResolutionState
    canonical_value: str = ""
    reason_codes: tuple[str, ...] = ()
    independent_source_count: int = 0


class FactArithmeticCheck(BaseModel):
    """Exact check evidence, explicitly distinguishing unavailable inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    field_key: str
    status: Literal["passed", "failed", "not_checked"]
    expected: Decimal | None = None
    actual: Decimal | None = None


class PacketFactResolution(BaseModel):
    """Replayable resolution shared by draft comparison and approval reports."""

    model_config = ConfigDict(extra="forbid")
    policy_version: str = "canonical_facts.v1"
    evidence_sha256: str
    matrix: PacketComparisonMatrix
    facts: tuple[CanonicalFactResolution, ...]
    arithmetic_checks: tuple[FactArithmeticCheck, ...] = ()

    def fact(self, field_key: str) -> CanonicalFactResolution | None:
        """Find a resolved checklist field, including its existing source aliases."""
        canonical_key = canonical_resolution_key(field_key)
        return next((fact for fact in self.facts if fact.field_key == canonical_key), None)

    def covers_values(self, field_key: str, values: list[str]) -> bool:
        """Require proof that a legacy conflict uses the same evaluated evidence."""
        values = [value for value in values if value.strip()]
        canonical_key = canonical_resolution_key(field_key)
        field = next((f for f in self.matrix.fields if f.field_key == canonical_key), None)
        if field is None or not values:
            return False
        spec = next((s for s in _FIELD_SPECS if s.field_key == canonical_key), None)

        # Keep rejected text distinct: party normalizers intentionally return ""
        # for boilerplate, which must not match every other invalid string.
        def normalized(value: str) -> str:
            result = spec.normalizer(value) if spec else ""
            return result or " ".join(value.casefold().split())

        known = {normalized(s.value_text) for s in (*field.sources, *field.rejected_sources)}
        return all(normalized(value) in known for value in values if value.strip())


def canonical_resolution_key(field_key: str) -> str:
    """Use the same field alias groups as the existing comparison contract."""
    return next((spec.field_key for spec in _FIELD_SPECS if field_key in spec.source_keys), field_key)


def resolve_packet_facts(
    bundle: DocumentBundle,
    *,
    consistency_report: PacketConsistencyReport | None = None,
    selected_values: Mapping[str, str] | None = None,
) -> PacketFactResolution:
    """Resolve current evidence without mutating the bundle or calling providers."""
    report = consistency_report if consistency_report is not None else PacketConsistencyReviewer().review(bundle)
    matrix = build_packet_comparison_matrix(bundle, consistency_report=report, selected_values=selected_values)
    arithmetic_checks = _apply_arithmetic_review(bundle, matrix)
    facts = []
    for field in matrix.fields:
        value = field.selected_value or field.agreed_value
        if not value and len(field.options) <= 1:
            value = next((s.value_text for s in field.sources if s.suggested), "")
            if not value and len(field.sources) == 1:
                value = field.sources[0].value_text
        if field.requires_question:
            state: FactResolutionState = "needs_review"
            value = ""  # A ranked suggestion is not an established canonical fact.
        elif not value or field.action in {"enter_value", "confirm_source"}:
            state = "missing_uncertain"
        elif field.rejected_sources:
            state = "resolved_with_warning"
        else:
            state = "resolved"
        reasons = tuple(sorted({s.rejection_reason for s in field.rejected_sources if s.rejection_reason}))
        if field.review_reason:
            reasons = (*reasons, field.review_reason)
        facts.append(
            CanonicalFactResolution(
                field_key=field.field_key,
                state=state,
                canonical_value=value,
                reason_codes=reasons,
                independent_source_count=field.independent_source_count or 0,
            )
        )
    known_keys = {fact.field_key for fact in facts}
    for conflict in sorted(bundle.conflicts, key=lambda item: item.field_key):
        key = canonical_resolution_key(conflict.field_key)
        if key not in known_keys:
            facts.append(
                CanonicalFactResolution(
                    field_key=key,
                    state="missing_uncertain",
                    reason_codes=("source_scope_not_established",),
                )
            )
            known_keys.add(key)
    return PacketFactResolution(
        evidence_sha256=hashlib.sha256(matrix.model_dump_json().encode()).hexdigest(),
        matrix=matrix,
        facts=tuple(facts),
        arithmetic_checks=arithmetic_checks,
    )


def _number(value: object) -> Decimal | None:
    try:
        number = _decimal_from_value(value)
        return number if number is not None and number.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _apply_arithmetic_review(bundle: DocumentBundle, matrix: PacketComparisonMatrix) -> tuple[FactArithmeticCheck, ...]:
    """Challenge a printed row amount without making arithmetic a source choice."""
    from customs_assistant.core.quantity_basis import priced_quantity
    candidates = {c.candidate_id: c for c in bundle.invoice_line_extraction.candidates}
    fields = {f.field_key: f for f in matrix.fields}
    checks = []
    for line in bundle.declaration_facts.goods.lines:
        field = fields.get(f"goods-line:{line.line_id}:line_value")
        quantity = _number(line.quantity.value) if line.quantity else None
        amount = _number(line.value.value) if line.value else None
        price_fact = next((f for f in line.supporting_facts if f.key == "goods.unit_price"), None)
        price = _number(price_fact.value) if price_fact else None
        candidate = candidates.get(line.source_candidate_ids[0]) if len(line.source_candidate_ids) == 1 else None
        basis_fact = next((f for f in line.supporting_facts if f.key == "goods.unit_price_unit"), None)
        basis = str(basis_fact.value) if basis_fact else candidate.unit_price_unit if candidate else None
        if quantity is not None:
            quantity = priced_quantity(quantity, str(line.unit.value) if line.unit else None, basis)
        if price is None and len(line.source_candidate_ids) == 1:
            candidate = candidates.get(line.source_candidate_ids[0])
            currency = _normalized_text_value(line.currency.value).upper() if line.currency else ""
            if candidate and candidate.unit_price_origin == "printed" and candidate.currency == currency:
                price = _number(
                    candidate.exact_unit_price.value if candidate.exact_unit_price else candidate.unit_price
                )
        if quantity is None or amount is None or price is None:
            checks.append(FactArithmeticCheck(field_key=f"goods-line:{line.line_id}:line_value", status="not_checked"))
            continue
        failed = abs(quantity * price - amount) > Decimal("0.01")
        if failed and not basis:
            # Legacy rows did not persist a printed price denominator. When an
            # exact compatible mass conversion explains the printed line value,
            # the evidence is incomplete rather than contradictory.
            compatible_quantities = (
                priced_quantity(
                    quantity,
                    str(line.unit.value) if line.unit else None,
                    price_unit,
                )
                for price_unit in ("kg", "tonne", "g")
            )
            if any(
                converted is not None
                and abs(converted * price - amount) <= Decimal("0.01")
                for converted in compatible_quantities
            ):
                checks.append(
                    FactArithmeticCheck(
                        field_key=f"goods-line:{line.line_id}:line_value",
                        status="not_checked",
                    )
                )
                continue
        checks.append(
            FactArithmeticCheck(
                field_key=f"goods-line:{line.line_id}:line_value",
                status="failed" if failed else "passed",
                expected=quantity * price,
                actual=amount,
            )
        )
        if failed and field is not None and field.sources:
            field.status = ComparisonFieldStatus.MISMATCH
            field.review_reason = "invoice_arithmetic"
    if reconcile_fact_amounts(bundle).failures:
        total = fields.get("invoice.total_amount")
        if total and total.sources:
            total.status = ComparisonFieldStatus.MISMATCH
            total.review_reason = "invoice_arithmetic"
    matrix.mismatch_count = sum(f.status == ComparisonFieldStatus.MISMATCH for f in matrix.fields)
    matrix.match_count = sum(f.status == ComparisonFieldStatus.MATCH for f in matrix.fields)
    matrix.not_checked_count = sum(f.status == ComparisonFieldStatus.NOT_CHECKED for f in matrix.fields)
    return tuple(checks)


def _invoice_line_subtotal(bundle: DocumentBundle) -> Decimal | None:
    """Sum exact invoice amounts only when their complete source scope is known."""
    from customs_assistant.batch.document_intelligence.models import DocumentType, EvidenceProvenance

    primary_keys = bundle._primary_invoice_source_keys()
    scoped = bool(bundle.primary_goods_document or bundle.primary_goods_document_id)
    values: list[Decimal] = []
    for line in bundle.declaration_facts.goods.lines:
        if line.source_document_type not in {None, DocumentType.UNKNOWN, DocumentType.COMMERCIAL_INVOICE}:
            continue
        if scoped:
            fact = line.value or line.description
            anchors = fact.anchors if fact is not None else []
            records = [
                bundle._record_for_candidate_provenance(EvidenceProvenance(
                    source_document=anchor.source_document,
                    source_document_id=anchor.source_document_id,
                    source_segment_id=anchor.source_segment_id,
                ))
                for anchor in anchors
            ]
            # Historical fact anchors may predate stable IDs even when packet
            # records have since been migrated. Exact unique names are safe;
            # an explicit but unresolved ID must never fall back to a filename.
            for index, (anchor, record) in enumerate(zip(anchors, records)):
                if record is None and not (anchor.source_document_id or anchor.source_segment_id):
                    matches = [d for d in bundle.documents if d.filename == anchor.source_document]
                    if len(matches) == 1:
                        records[index] = matches[0]
            if not records or any(record is None for record in records):
                return None
            if not any(bundle._record_source_key(record) in primary_keys for record in records):
                continue
        value = _number(line.value.value) if line.value is not None else None
        if value is None:
            return None
        values.append(value)
    return sum(values, Decimal("0")) if values else None


def reconcile_fact_amounts(bundle: DocumentBundle) -> MoneyReconciliationResult:
    """Reuse exact monetary equations for both fact resolution and validation."""
    invoice = bundle.declaration_facts.invoice

    def amount(fact: DeclarationFact | None) -> Decimal | None:
        return _number(fact.value) if fact is not None else None

    subtotal = _invoice_line_subtotal(bundle)
    currency = bundle.declaration_facts.currencies.transaction_currency
    currency_code = _normalized_text_value(currency.value).upper() if currency else None
    total_documents = {a.source_document for a in invoice.total_amount.anchors} if invoice.total_amount else set()
    adjustments: dict[str, Decimal] = {}
    seen_records: set[str] = set()
    for record in invoice.amount_records:
        parsed = parse_money_amount(str(record.amount.value))
        source_documents = {a.source_document for a in record.amount.anchors}
        if (record.record_id in seen_records or not record.complete or parsed is None
                or parsed.amount < 0 or not currency_code or parsed.currency != currency_code
                or (total_documents and not total_documents.intersection(source_documents))):
            continue
        seen_records.add(record.record_id)
        adjustments[record.amount.key] = adjustments.get(record.amount.key, Decimal("0")) + parsed.amount
    return reconcile_money_equations(
        MoneyReconciliationInput(
            line_subtotal=subtotal,
            goods_subtotal=amount(invoice.goods_value),
            discount=adjustments.get("invoice.discount_amount", Decimal("0")),
            credit=adjustments.get("invoice.credit_amount", Decimal("0")),
            tax=amount(invoice.tax_amount) or Decimal("0"),
            freight=adjustments.get("valuation.freight_amount", Decimal("0")),
            insurance=adjustments.get("valuation.insurance_amount", Decimal("0")),
            document_total=amount(invoice.total_amount),
            currency=currency_code,
        )
    )
