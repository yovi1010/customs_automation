"""Packet-level consistency review contracts for document intelligence."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.conflicts import (
    PartyIdentityRelation,
    normalize_country_code,
    normalize_party_identity,
    party_identity_relation,
)
from customs_assistant.core.money import parse_money_amount
from customs_assistant.batch.document_intelligence.models import (
    CURRENT_SHIPMENT_LINKAGES,
    DocumentRole,
    DocumentShipmentLinkage,
    DocumentType,
    FieldValueOrigin,
)
from customs_assistant.core.config import get_config, extraction_stage_model_config
from customs_assistant.core.extraction_profiles import ExtractionDeploymentProfile
from customs_assistant.core.llm_providers import BaseLLMProvider, get_llm_provider
from customs_assistant.core.models import EvidenceFact
from customs_assistant.observability.document_ai import (
    emit_packet_consistency_review_completed,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from customs_assistant.batch.document_intelligence.models import (
        DeclarationFact,
        DeclarationGoodsLine,
        DeclarationSourceAnchor,
        DocumentBundle,
        DocumentRecord,
        GoodsLineCandidate,
        PackageContainerRow,
    )
    from customs_assistant.core.models import EvidenceProvenance


logger = logging.getLogger(__name__)

_SEMANTIC_PACKET_REVIEW_SYSTEM = (
    "You review a customs document packet using only structured extracted facts.\n"
    "Do not infer facts from raw document text.\n"
    "Do not classify tariff codes.\n"
    "Find contradictions, missing evidence, and suspicious mismatches.\n"
    "Return JSON issues only."
)


class PacketConsistencySeverity(StrEnum):
    """Severity vocabulary for packet consistency review issues.

    Values intentionally mirror document validation severities while keeping
    this foundation module independent from validation integration.
    """

    INFO = "info"
    REVIEW_REQUIRED = "review_required"
    BLOCKING = "blocking"


class PacketConsistencyStatus(StrEnum):
    """Overall packet consistency check status."""

    NOT_CHECKED = "not_checked"
    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"


class PacketConsistencyIssueStatus(StrEnum):
    """Reviewer workflow status for one consistency issue."""

    OPEN = "open"
    ACCEPTED = "accepted"
    CORRECTED = "corrected"
    IGNORED = "ignored"
    RESOLVED = "resolved"


class PacketIssueMateriality(StrEnum):
    """Whether an issue should interrupt review or remain in the audit trail."""

    MATERIAL = "material"
    INFORMATIONAL = "informational"
    SUPPRESSED = "suppressed"


class PacketCheckStatus(StrEnum):
    """Execution outcome for an independent packet review component."""

    COMPLETED = "completed"
    NOT_CHECKED = "not_checked"


class PacketCheckReason(StrEnum):
    """Why a component was left in the not-checked state."""

    NONE = "none"
    DISABLED = "disabled"
    FAILED = "failed"
    INVALIDATED = "invalidated"


class PacketCheckOutcome(BaseModel):
    """Persisted outcome for one deterministic or semantic check."""

    status: PacketCheckStatus = PacketCheckStatus.NOT_CHECKED
    reason: PacketCheckReason = PacketCheckReason.NONE
    issue_count: int = Field(default=0, ge=0)
    explanation: str = ""


class PacketConsistencyIssueType(StrEnum):
    """Stable packet consistency issue categories."""

    MISSING_DOCUMENT = "missing_document"
    FIELD_MISMATCH = "field_mismatch"
    LINE_ITEM_MISMATCH = "line_item_mismatch"
    ORIGIN_MISMATCH = "origin_mismatch"
    VALUE_MISMATCH = "value_mismatch"
    WEIGHT_MISMATCH = "weight_mismatch"
    WEIGHT_SCOPE_MISMATCH = "weight_scope_mismatch"
    WEIGHT_SOURCE_GAP = "weight_source_gap"
    TOTAL_SCOPE_MISMATCH = "total_scope_mismatch"
    PACKAGE_ROW_INCOMPLETE = "package_row_incomplete"
    PACKAGE_TOTAL_SCOPE_GAP = "package_total_scope_gap"
    PACKAGE_TOTAL_MISMATCH = "package_total_mismatch"
    PACKAGE_WEIGHT_CONFIRMATION = "package_weight_confirmation"
    PARTY_MISMATCH = "party_mismatch"
    INCOTERM_MISMATCH = "incoterm_mismatch"
    TRANSPORT_MISMATCH = "transport_mismatch"
    SINGLE_SOURCE = "single_source"
    SEMANTIC_GOODS_CONFLICT = "semantic_goods_conflict"
    CLASSIFICATION_EVIDENCE_GAP = "classification_evidence_gap"
    ORIGIN_PROOF_LIMITATION = "origin_proof_limitation"


class PacketConsistencySourceReference(BaseModel):
    """Source document location supporting a packet consistency issue.

    Args:
        source_document: Source document filename or stable document label.
        page_range: One-based page range where evidence was found.
        field_key: Stable field key associated with the source evidence.
        line_id: Declaration or extraction line identifier when applicable.
    """

    source_document: str = Field(min_length=1)
    page_range: list[int] = Field(default_factory=list)
    field_key: str = ""
    line_id: str = ""


class PacketConsistencyIssue(BaseModel):
    """One reviewable packet-level consistency issue.

    Args:
        issue_id: Stable issue identifier for audit and review workflows.
        severity: Whether the issue blocks processing or requires review.
        issue_type: Stable packet consistency issue category.
        status: Reviewer workflow status for this issue.
        materiality: Whether the issue becomes a reviewer question or stays audit-only.
        question_key: Stable affected-fact/decision key used to deduplicate questions.
        supporting_issue_ids: Duplicate issue identifiers merged into this record.
        audit_explanations: Explanations retained when duplicate questions are merged.
        field_keys: Affected declaration or document field keys.
        affected_documents: Source documents involved in the issue.
        affected_lines: Declaration or extracted line identifiers involved.
        source_references: Structured source provenance for audit review.
        evidence_snippets: Short safe excerpts or normalized facts.
        explanation: Reviewer-facing explanation of the inconsistency.
        suggested_action: Suggested human reviewer action.
    """

    issue_id: str = Field(min_length=1)
    severity: PacketConsistencySeverity
    issue_type: PacketConsistencyIssueType
    status: PacketConsistencyIssueStatus = PacketConsistencyIssueStatus.OPEN
    materiality: PacketIssueMateriality = PacketIssueMateriality.MATERIAL
    question_key: str = ""
    supporting_issue_ids: list[str] = Field(default_factory=list)
    audit_explanations: list[str] = Field(default_factory=list)
    field_keys: list[str] = Field(default_factory=list)
    affected_documents: list[str] = Field(default_factory=list)
    affected_lines: list[str] = Field(default_factory=list)
    source_references: list[PacketConsistencySourceReference] = Field(
        default_factory=list
    )
    evidence_snippets: list[str] = Field(default_factory=list)
    explanation: str = Field(min_length=1)
    suggested_action: str = ""


class PacketConsistencyReport(BaseModel):
    """Serializable report of packet consistency review issues.

    Args:
        status: Overall consistency status. Defaults to ``not_checked`` until a
            deterministic or semantic check produces a result.
        issues: Reviewable packet consistency issues with provenance.
        check_outcomes: Per-component completion state independent of issue severity.
    """

    status: PacketConsistencyStatus = PacketConsistencyStatus.NOT_CHECKED
    issues: list[PacketConsistencyIssue] = Field(default_factory=list)
    check_outcomes: dict[str, PacketCheckOutcome] = Field(default_factory=dict)


class PacketConsistencyReviewer:
    """Run deterministic packet-level consistency checks over a document bundle."""

    _VALUE_ABSOLUTE_TOLERANCE = Decimal("1.00")
    _VALUE_RELATIVE_TOLERANCE = Decimal("0.02")
    _WEIGHT_ABSOLUTE_TOLERANCE_KG = Decimal("0.50")
    _WEIGHT_RELATIVE_TOLERANCE = Decimal("0.01")
    _PARTY_CONFIDENCE_THRESHOLD = 0.75

    def review(self, bundle: DocumentBundle) -> PacketConsistencyReport:
        """Return packet consistency issues without calling external services.

        Args:
            bundle: Reconciled shipment document bundle.

        Returns:
            Deterministic packet consistency report with reviewable provenance.
        """

        observations = sorted(
            _collect_observations(bundle),
            key=lambda item: (
                item.source_document, item.page_range, item.field_key, repr(item.value), item.line_id
            ),
        )
        from customs_assistant.batch.document_intelligence.checklist_field_sources import (
            source_shipment_linkages,
        )

        source_linkages = source_shipment_linkages(bundle)
        primary_documents = {
            record.filename
            for record in bundle.documents
            if record.role == DocumentRole.PRIMARY_GOODS_INVOICE and record.filename
        }
        compared_fields: set[str] = set()
        issues: list[PacketConsistencyIssue] = []
        issues.extend(self._amount_scope_issues(bundle))
        issues.extend(self._value_issues(bundle))
        issues.extend(self._package_row_issues(bundle))
        issues.extend(self._package_composition_issues(bundle))
        issues.extend(
            self._weight_issues(
                observations,
                bundle=bundle,
                primary_documents=primary_documents,
                source_linkages=source_linkages,
                compared_fields=compared_fields,
            )
        )
        issues.extend(self._net_exceeds_gross_issues(bundle, observations))
        issues.extend(self._net_gross_order_issues(bundle))
        issues.extend(self._weight_scope_issues(bundle, observations))
        issues.extend(self._weight_source_gap_issues(bundle, observations))
        issues.extend(self._origin_issues(bundle, observations))
        issues.extend(self._party_issues(observations, bundle=bundle))
        issues.extend(self._incoterm_issues(observations, bundle=bundle))
        issues.extend(self._transport_issues(observations))
        report = _report_from_issues(issues, compared_fields=bool(compared_fields))
        report.check_outcomes = {
            "deterministic": PacketCheckOutcome(
                status=PacketCheckStatus.COMPLETED,
                issue_count=len(issues),
            ),
            "semantic": PacketCheckOutcome(),
        }
        emit_packet_consistency_review_completed(report)
        return report

    def _amount_scope_issues(
        self,
        bundle: DocumentBundle,
    ) -> list[PacketConsistencyIssue]:
        """Return blockers for partial amounts presented as declaration totals."""

        issues: list[PacketConsistencyIssue] = []
        for record in bundle.declaration_facts.invoice.amount_records:
            if record.complete:
                continue
            observations = _observations_from_declaration_fact(record.amount)
            issues.append(
                _build_issue(
                    issue_id=f"total_scope_mismatch:{record.record_id}",
                    severity=PacketConsistencySeverity.BLOCKING,
                    issue_type=PacketConsistencyIssueType.TOTAL_SCOPE_MISMATCH,
                    field_keys=["invoice.total_amount"],
                    observations=observations,
                    explanation=(
                        "An extracted amount is explicitly limited to part of the "
                        "invoice or shipment and cannot be used as a declaration total."
                    ),
                    suggested_action=(
                        "Confirm the complete invoice or packet total and identify which "
                        "lines, packages, or containers the partial amount covers."
                    ),
                    evidence_snippets=[
                        _text_snippet(observation) for observation in observations
                    ],
                )
            )

        selected_facts = (
            bundle.declaration_facts.invoice.goods_value,
            bundle.declaration_facts.invoice.total_amount,
        )
        existing_documents = {
            reference.source_document
            for issue in issues
            for reference in issue.source_references
        }
        for fact in selected_facts:
            if fact is None or not _fact_has_partial_total_scope(fact):
                continue
            observations = _observations_from_declaration_fact(fact)
            source_documents = {
                observation.source_document for observation in observations
            }
            if source_documents and source_documents <= existing_documents:
                continue
            issues.append(
                _build_issue(
                    issue_id=f"total_scope_mismatch:selected:{fact.key}",
                    severity=PacketConsistencySeverity.BLOCKING,
                    issue_type=PacketConsistencyIssueType.TOTAL_SCOPE_MISMATCH,
                    field_keys=[fact.key],
                    observations=observations,
                    explanation=(
                        "A selected declaration amount is labelled as a subtotal, "
                        "per-container value, or other partial amount."
                    ),
                    suggested_action=(
                        "Remove the partial selection and confirm the complete invoice "
                        "or packet total before customs valuation."
                    ),
                    evidence_snippets=[
                        _text_snippet(observation) for observation in observations
                    ],
                )
            )
        return issues

    def _package_composition_issues(self, bundle: DocumentBundle) -> list[PacketConsistencyIssue]:
        """Compare source package breakdowns even when their grand totals agree."""
        by_document: dict[str, dict[str, Decimal]] = {}
        source_observations: dict[str, list[_FactObservation]] = {}
        containers: dict[str, set[str]] = {}
        seen: set[tuple[str, str]] = set()
        source_fields: dict[str, list[str]] = {}
        for row in _current_package_rows(bundle):
            if row.package_count is None or row.package_type is None or row.semantic_level.value not in {"line", "document_total"}:
                continue
            if row.semantic_level.value == "document_total" and row.container_number is None:
                continue
            kind = str(row.package_type.value).strip().casefold().rstrip("s")
            if kind in {"package", "pack", "piece", "unit", "mixed", ""}:
                continue
            count = _package_numeric_value(row.package_count, "package_count")
            if count is None:
                continue
            observations = _observations_from_declaration_fact(row.package_count, line_id=row.row_id)
            for document in {o.source_document for o in observations if o.source_document}:
                if (document, row.row_id) in seen:
                    continue
                seen.add((document, row.row_id))
                composition = by_document.setdefault(document, {})
                composition[kind] = composition.get(kind, Decimal("0")) + count
                source_observations.setdefault(document, []).extend(observations)
                source_fields.setdefault(document, []).extend([
                    f"package.rows[{row.row_id}].package_count",
                    f"package.rows[{row.row_id}].package_type",
                ])
                if row.container_number is not None:
                    containers.setdefault(document, set()).add(str(row.container_number.value).upper())
                    source_fields[document].append(f"package.rows[{row.row_id}].container_number")
        documents = sorted(by_document)
        affected: set[str] = set()
        unmatched: set[str] = set()
        for index, first in enumerate(documents):
            for second in documents[index + 1:]:
                if containers.get(first) and containers.get(second) and containers[first] != containers[second]:
                    unmatched.update((first, second))
                    continue
                if (sum(by_document[first].values()) == sum(by_document[second].values())
                        and by_document[first] != by_document[second]):
                    affected.update((first, second))
        scope_uncertain = not affected and bool(unmatched)
        affected = affected or unmatched
        if not affected:
            return []
        return [_build_issue(
            issue_id="package_composition_scope_gap" if scope_uncertain else "package_composition_mismatch",
            severity=PacketConsistencySeverity.REVIEW_REQUIRED,
            issue_type=(PacketConsistencyIssueType.PACKAGE_TOTAL_SCOPE_GAP if scope_uncertain
                        else PacketConsistencyIssueType.PACKAGE_TOTAL_MISMATCH),
            field_keys=[key for document in sorted(affected) for key in source_fields[document]],
            observations=[o for document in sorted(affected) for o in source_observations[document]],
            explanation=("The package breakdowns refer to different container scopes and cannot be matched confidently."
                         if scope_uncertain else "Documents have equal package totals but disagree on the count by package type."),
            suggested_action="Confirm the shipment links and reconcile the package breakdown against the packing list and transport document.",
            evidence_snippets=[f"{document}: " + ", ".join(f"{count} {kind}" for kind, count in sorted(by_document[document].items()))
                               for document in sorted(affected)],
            materiality=PacketIssueMateriality.MATERIAL,
            question_key="package_composition",
        )]

    def _package_row_issues(
        self,
        bundle: DocumentBundle,
    ) -> list[PacketConsistencyIssue]:
        """Return targeted issues for package rows and aggregate reconciliation."""

        rows = _current_package_rows(bundle)
        if not rows:
            return []
        issues: list[PacketConsistencyIssue] = []
        detail_rows = [
            row
            for row in rows
            if row.semantic_level.value == "line"
            or (
                row.semantic_level.value == "document_total"
                and row.container_number is not None
            )
        ]
        total_rows = [
            row
            for row in rows
            if row.semantic_level.value == "packet_total"
            or (
                row.semantic_level.value == "document_total"
                and row.container_number is None
            )
        ]

        covered = {
            attribute for attribute in ("net_weight", "gross_weight")
            if len({value for row in total_rows
                    if (fact := getattr(row, attribute)) is not None
                    and (value := _package_numeric_value(fact, attribute)) is not None}) == 1
        }
        for attribute in ("net_weight", "gross_weight"):
            fact = getattr(bundle.declaration_facts.packages, attribute)
            if fact is not None and fact.value_origin == FieldValueOrigin.REVIEWER and _package_numeric_value(fact, attribute) is not None:
                covered.add(attribute)
        # A full packing-list breakdown can establish shipment weights even
        # when a second document omits those weights on its container rows.
        counts = {_package_numeric_value(row.package_count, "package_count")
                  for row in total_rows if row.package_count is not None}
        source_rows: dict[str, dict[str, object]] = {}
        for row in detail_rows:
            source = _package_row_source(row)
            if source:
                source_rows.setdefault(source, {}).setdefault(row.row_id, row)
        for grouped in source_rows.values():
            candidates = list(grouped.values())
            kinds = {_package_kind(row) for row in candidates}
            if "container" in kinds or ("pallet" in kinds and len(kinds) > 1):
                continue
            row_counts = [_package_numeric_value(row.package_count, "package_count") if row.package_count else None for row in candidates]
            if not row_counts or any(v is None for v in row_counts) or sum(row_counts) not in counts:
                continue
            for attribute in ("net_weight", "gross_weight"):
                if all((fact := getattr(row, attribute)) is not None
                       and _package_numeric_value(fact, attribute) is not None
                       for row in candidates):
                    covered.add(attribute)
                    if any(getattr(row, attribute).requires_confirmation for row in candidates) and not (
                        (selected := getattr(bundle.declaration_facts.packages, attribute)) is not None and selected.value_origin == FieldValueOrigin.REVIEWER):
                        observations = [o for row in candidates for o in _observations_from_declaration_fact(getattr(row, attribute), line_id=row.row_id)]
                        issues.append(_build_issue(
                            issue_id=f"package_weight_confirmation:{attribute}",
                            issue_type=PacketConsistencyIssueType.PACKAGE_WEIGHT_CONFIRMATION,
                            severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                            field_keys=[f"package.{attribute}"], observations=observations,
                            explanation="A complete source breakdown supplies this weight, but its interpretation requires confirmation.",
                            suggested_action="Confirm the total from this source breakdown before using it in the declaration.",
                            evidence_snippets=[f"{observations[0].source_document if observations else 'Source unavailable'}: {sum(_package_numeric_value(getattr(row, attribute), attribute) for row in candidates)} kg"],
                        ))
        missing_shipment_weights = {
            attribute for attribute in ("net_weight", "gross_weight")
            if len(rows) > 1 and attribute not in covered
            and any(getattr(row, attribute) is None for row in rows)
        }
        if missing_shipment_weights:
            observations = [o for row in total_rows for fact in row.facts()
                            for o in _observations_from_declaration_fact(fact, line_id=row.row_id)]
            issues.append(_build_issue(
                issue_id="package_row_incomplete:shipment_weights",
                issue_type=PacketConsistencyIssueType.PACKAGE_ROW_INCOMPLETE,
                severity=PacketConsistencySeverity.BLOCKING,
                field_keys=[f"package.{attribute}" for attribute in sorted(missing_shipment_weights)],
                observations=observations,
                explanation="Complete shipment weights are not established by the available sources.",
                suggested_action="Enter the shipment weights from a complete source; other documents need not repeat them.",
                evidence_snippets=[],
            ))
        for row in rows:
            if row.complete:
                continue
            missing_attributes = [
                attribute
                for attribute in (
                    "package_count",
                    "package_type",
                    "net_weight",
                    "gross_weight",
                )
                if getattr(row, attribute) is None and attribute not in covered and attribute not in missing_shipment_weights
            ]
            if not missing_attributes:
                continue
            field_keys = [
                f"package.rows[{row.row_id}].{attribute}"
                for attribute in missing_attributes
            ] or [f"package.rows[{row.row_id}].complete"]
            observations = [
                observation
                for fact in row.facts()
                for observation in _observations_from_declaration_fact(
                    fact,
                    line_id=row.row_id,
                )
            ]
            issues.append(
                _build_issue(
                    issue_id=f"package_row_incomplete:{row.row_id}",
                    severity=PacketConsistencySeverity.BLOCKING,
                    issue_type=PacketConsistencyIssueType.PACKAGE_ROW_INCOMPLETE,
                    field_keys=field_keys,
                    observations=observations,
                    explanation=(
                        "A package/container row lacks count, type, net mass, or gross mass "
                        "needed for safe shipment-total reconciliation."
                    ),
                    suggested_action=(
                        "Complete the missing package-row fields or confirm an explicit "
                        "B/L or packing-list total before declaration preparation."
                    ),
                    evidence_snippets=[
                        _text_snippet(observation) for observation in observations
                    ],
                )
            )

        detail_groups: dict[str, list[object]] = {}
        for row in detail_rows:
            identity = (
                str(row.container_number.value).strip().upper()
                if row.container_number is not None
                else row.row_id
            )
            detail_groups.setdefault(identity, []).append(row)

        if len(detail_groups) == 1 and not total_rows:
            only_rows = next(iter(detail_groups.values()))
            observations = [
                observation
                for row in only_rows
                for fact in row.facts()
                for observation in _observations_from_declaration_fact(
                    fact,
                    line_id=row.row_id,
                )
            ]
            issues.append(
                _build_issue(
                    issue_id="package_total_scope_gap:single_container_row",
                    severity=PacketConsistencySeverity.BLOCKING,
                    issue_type=PacketConsistencyIssueType.PACKAGE_TOTAL_SCOPE_GAP,
                    field_keys=[
                        "package.package_count",
                        "package.net_weight",
                        "package.gross_weight",
                    ],
                    observations=observations,
                    explanation=(
                        "Only one container-scoped package row is available and the "
                        "source does not establish that it is the shipment total."
                    ),
                    suggested_action=(
                        "Confirm that the container row covers the complete shipment "
                        "or provide an explicit B/L or packing-list total."
                    ),
                    evidence_snippets=[
                        _text_snippet(observation) for observation in observations
                    ],
                )
            )

        # Each document describes the shipment again; its rows are not additions
        # to another document's rows. Unknown source scope is never aggregated.
        by_source: dict[str, dict[str, list[object]]] = {}
        container_totals: dict[str, list[object]] = {}
        for row in detail_rows:
            source = _package_row_source(row)
            if not source:
                continue
            if row.semantic_level.value == "document_total" and row.container_number is not None:
                # Separate packing documents can each cover one explicitly
                # identified container. Compare their distinct-container sum
                # with the shipment total, never each partial document alone.
                container = str(row.container_number.value).strip().upper()
                container_totals.setdefault(container, []).append(row)
                continue
            by_source.setdefault(source, {}).setdefault(row.row_id, []).append(row)
        if len(container_totals) > 1:
            by_source["explicit_container_totals"] = container_totals
        for field_name in ("package_count", "net_weight", "gross_weight"):
            for groups in by_source.values():
                issue = self._package_numeric_reconciliation_issue(
                    field_name, detail_groups=list(groups.values()), total_rows=total_rows,
                )
                if issue is not None:
                    issues.append(issue)
                    break
        return issues

    def _package_numeric_reconciliation_issue(
        self,
        field_name: str,
        *,
        detail_groups: list[list[object]],
        total_rows: list[object],
    ) -> PacketConsistencyIssue | None:
        """Return one issue when an aggregate package value conflicts with rows."""

        detail_facts: list[tuple[object, DeclarationFact]] = []
        for group in detail_groups:
            facts = [
                (row, fact)
                for row in group
                if (fact := getattr(row, field_name)) is not None
            ]
            if not facts:
                return None
            values = {
                value
                for _, fact in facts
                if (value := _package_numeric_value(fact, field_name)) is not None
            }
            if len(values) != 1:
                return _package_reconciliation_issue(
                    field_name,
                    [*facts],
                    explanation=(
                        "Repeated evidence for the same container has conflicting "
                        f"{field_name.replace('_', ' ')} values."
                    ),
                )
            detail_facts.append(facts[0])

        if field_name == "package_count":
            kinds = {_package_kind(row) for row, _ in detail_facts}
            if "container" in kinds or ("pallet" in kinds and len(kinds) > 1):
                return None

        total_facts = [
            (row, fact)
            for row in total_rows
            if (fact := getattr(row, field_name)) is not None
        ]
        if field_name == "package_count" and "pallet" in kinds:
            total_facts = [(row, fact) for row, fact in total_facts if _package_kind(row) == "pallet"]
        if not detail_facts or not total_facts:
            return None
        detail_sum = sum(
            _package_numeric_value(fact, field_name) or Decimal("0")
            for _, fact in detail_facts
        )
        total_values = {
            value
            for _, fact in total_facts
            if (value := _package_numeric_value(fact, field_name)) is not None
        }
        if len(total_values) == 1 and detail_sum in total_values:
            return None
        return _package_reconciliation_issue(
            field_name,
            [*detail_facts, *total_facts],
            explanation=(
                f"The stated {field_name.replace('_', ' ')} total does not "
                "reconcile with all distinct container rows."
            ),
        )


    def _value_issues(self, bundle: DocumentBundle) -> list[PacketConsistencyIssue]:
        """Return invoice amount reconciliation issues."""

        line_total = _line_value_total(bundle)
        if line_total is None:
            return []

        issues: list[PacketConsistencyIssue] = []
        total_fact = bundle.declaration_facts.invoice.total_amount
        if total_fact is not None:
            total_amount = _decimal_from_value(total_fact.value)
            if total_amount is not None and not _amounts_match(
                total_amount,
                line_total.amount,
                self._VALUE_ABSOLUTE_TOLERANCE,
                self._VALUE_RELATIVE_TOLERANCE,
            ):
                credit_records = _source_linked_credit_adjustments(bundle, total_fact)
                credit_total = sum(
                    (amount for _, amount, _ in credit_records), Decimal("0")
                )
                adjusted_total = line_total.amount - credit_total
                if credit_total > 0 and total_amount == adjusted_total:
                    credit_observations = [
                        observation
                        for _, _, fact in credit_records
                        for observation in _observations_from_declaration_fact(fact)
                    ]
                    observations = [
                        *_observations_from_declaration_fact(total_fact),
                        *line_total.observations,
                        *credit_observations,
                    ]
                    currency = _amount_currency(total_fact, bundle)
                    issue = _build_issue(
                        issue_id="value_reconciled:invoice_total_after_credit",
                        severity=PacketConsistencySeverity.INFO,
                        issue_type=PacketConsistencyIssueType.VALUE_MISMATCH,
                        field_keys=["invoice.total_amount", "invoice.credit_amount", "goods.line.value"],
                        observations=observations,
                        explanation=(
                            f"Invoice goods subtotal {format(line_total.amount, 'f')} {currency} "
                            f"minus source-linked credit {format(credit_total, 'f')} {currency} "
                            f"equals invoice total {format(total_amount, 'f')} {currency}."
                        ),
                        suggested_action=(
                            "Retain the credit-note evidence with the invoice total reconciliation."
                        ),
                        evidence_snippets=[
                            _amount_snippet("goods.line_values_sum", line_total.amount, unit=currency),
                            _amount_snippet("invoice.credit_amount", credit_total, unit=currency),
                            _amount_snippet("invoice.total_amount", total_amount, unit=currency),
                        ],
                        materiality=PacketIssueMateriality.INFORMATIONAL,
                    )
                    issue.supporting_issue_ids = [record_id for record_id, _, _ in credit_records]
                    issue.audit_explanations = [issue.explanation]
                    issues.append(issue)
                else:
                    total_observations = _observations_from_declaration_fact(total_fact)
                    observations = [*total_observations, *line_total.observations]
                    issues.append(
                        _build_issue(
                            issue_id="value_mismatch:invoice_total_vs_line_sum",
                            severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                            issue_type=PacketConsistencyIssueType.VALUE_MISMATCH,
                            field_keys=["invoice.total_amount", "goods.line.value"],
                            observations=observations,
                            explanation=(
                                "Invoice total does not reconcile with extracted goods line values."
                            ),
                            suggested_action=(
                                "Review the commercial invoice total, taxable additions, "
                                "and extracted goods line values before declaration preparation."
                            ),
                            evidence_snippets=[
                                _amount_snippet("invoice.total_amount", total_amount),
                                _amount_snippet("goods.line_values_sum", line_total.amount),
                            ],
                        )
                    )

        goods_value_fact = bundle.declaration_facts.invoice.goods_value
        if goods_value_fact is not None:
            goods_value = _decimal_from_value(goods_value_fact.value)
            if goods_value is not None and not _amounts_match(
                goods_value,
                line_total.amount,
                self._VALUE_ABSOLUTE_TOLERANCE,
                self._VALUE_RELATIVE_TOLERANCE,
            ):
                value_observations = _observations_from_declaration_fact(goods_value_fact)
                observations = [*value_observations, *line_total.observations]
                issues.append(
                    _build_issue(
                        issue_id="value_mismatch:invoice_goods_value_vs_line_sum",
                        severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                        issue_type=PacketConsistencyIssueType.VALUE_MISMATCH,
                        field_keys=["invoice.goods_value", "goods.line.value"],
                        observations=observations,
                        explanation=(
                            "Invoice goods value does not reconcile with extracted goods line values."
                        ),
                        suggested_action=(
                            "Confirm whether the goods value or individual line values "
                            "need correction before customs valuation review."
                        ),
                        evidence_snippets=[
                            _amount_snippet("invoice.goods_value", goods_value),
                            _amount_snippet("goods.line_values_sum", line_total.amount),
                        ],
                    )
                )
        return issues

    def _weight_issues(
        self,
        observations: list[_FactObservation],
        *,
        bundle: DocumentBundle,
        primary_documents: set[str] | None = None,
        source_linkages: Mapping[str, DocumentShipmentLinkage] | None = None,
        compared_fields: set[str] | None = None,
    ) -> list[PacketConsistencyIssue]:
        """Return cross-document package mass mismatch issues."""

        from customs_assistant.batch.document_intelligence.checklist_field_sources import (
            source_is_user_primary,
        )

        issues: list[PacketConsistencyIssue] = []
        primary_documents = primary_documents or set()
        source_linkages = source_linkages or {}
        compared_fields = compared_fields if compared_fields is not None else set()
        detail_keys = _container_detail_weight_keys(bundle)
        for field_key, issue_id, label in [
            ("package.gross_weight", "weight_mismatch:gross_weight", "Gross weight"),
            ("package.net_weight", "weight_mismatch:net_weight", "Net weight"),
        ]:
            field_observations = [
                observation
                for observation in observations
                if _canonical_field_key(observation.field_key) == field_key
                and self._observation_is_current_shipment(
                    observation,
                    primary_documents=primary_documents,
                    source_linkages=source_linkages,
                    source_is_user_primary=source_is_user_primary,
                )
                and not _is_container_detail_weight_observation(
                    observation,
                    field_key=field_key,
                    detail_keys=detail_keys,
                )
            ]
            by_document = _numeric_observations_by_document(field_observations)
            if len(by_document) == 1:
                issues.append(
                    _single_source_issue(
                        field_key=field_key,
                        observations=[by_document[0].observation],
                        label=label,
                    )
                )
                continue
            if len(by_document) < 2:
                continue
            compared_fields.add(field_key)
            weights = [item.amount for item in by_document]
            if _all_amounts_match(
                weights,
                self._WEIGHT_ABSOLUTE_TOLERANCE_KG,
                self._WEIGHT_RELATIVE_TOLERANCE,
            ):
                continue
            issue_observations = [item.observation for item in by_document]
            issues.append(
                _build_issue(
                    issue_id=issue_id,
                    severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                    issue_type=PacketConsistencyIssueType.WEIGHT_MISMATCH,
                    field_keys=[field_key],
                    observations=issue_observations,
                    explanation=f"{label} evidence differs across packet documents.",
                    suggested_action=(
                        "Review invoice, packing, and transport weight evidence "
                        "and confirm the value to use for declaration lines."
                    ),
                    evidence_snippets=[
                        _amount_snippet(
                            f"{item.observation.field_key} from {item.observation.source_document}",
                            item.amount,
                            unit="kg",
                        )
                        for item in by_document
                    ],
                )
            )
        return issues

    @staticmethod
    def _observation_is_current_shipment(
        observation: _FactObservation,
        *,
        primary_documents: set[str],
        source_linkages: Mapping[str, DocumentShipmentLinkage],
        source_is_user_primary,
    ) -> bool:
        """Return whether a weight observation belongs to the current shipment."""

        if not source_linkages:
            return True
        if source_is_user_primary(observation.source_document, primary_documents):
            return True
        if observation.source_document in {"", "bundle"}:
            return True
        linkage = source_linkages.get(observation.source_document)
        if linkage is None:
            return True
        return linkage in CURRENT_SHIPMENT_LINKAGES

    def _net_gross_order_issues(
        self,
        bundle: DocumentBundle,
    ) -> list[PacketConsistencyIssue]:
        """Return a review issue when selected net weight is not below gross."""

        packages = bundle.declaration_facts.packages
        if packages.net_weight is None or packages.gross_weight is None:
            return []
        net_obs = _numeric_observations_by_document(
            _observations_from_declaration_fact(packages.net_weight)
        )
        gross_obs = _numeric_observations_by_document(
            _observations_from_declaration_fact(packages.gross_weight)
        )
        if not net_obs or not gross_obs:
            return []
        net_amount = net_obs[0].amount
        gross_amount = gross_obs[0].amount
        if net_amount < gross_amount:
            return []
        observations = [
            *[item.observation for item in net_obs],
            *[item.observation for item in gross_obs],
        ]
        return [
            _build_issue(
                issue_id="weight_mismatch:net_not_less_than_gross",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.WEIGHT_MISMATCH,
                field_keys=["package.net_weight", "package.gross_weight"],
                observations=observations,
                explanation="Selected net weight is not less than selected gross weight.",
                suggested_action=(
                    "Confirm net and gross mass on the current-shipment packing "
                    "or transport documents before using them on the declaration."
                ),
                evidence_snippets=[
                    _amount_snippet("package.net_weight", net_amount, unit="kg"),
                    _amount_snippet("package.gross_weight", gross_amount, unit="kg"),
                ],
            )
        ]

    def _net_exceeds_gross_issues(
        self,
        bundle: DocumentBundle,
        observations: list[_FactObservation],
    ) -> list[PacketConsistencyIssue]:
        """Return a review issue when net mass is physically larger than gross."""

        net_fact = bundle.declaration_facts.packages.net_weight
        gross_fact = bundle.declaration_facts.packages.gross_weight
        net_kg = _weight_kg_from_value(net_fact.value) if net_fact is not None else None
        gross_kg = _weight_kg_from_value(gross_fact.value) if gross_fact is not None else None
        if net_kg is None or gross_kg is None:
            return []
        if net_kg <= gross_kg or _amounts_match(
            net_kg,
            gross_kg,
            self._WEIGHT_ABSOLUTE_TOLERANCE_KG,
            self._WEIGHT_RELATIVE_TOLERANCE,
        ):
            return []
        issue_observations = [
            observation
            for observation in observations
            if _canonical_field_key(observation.field_key)
            in {"package.net_weight", "package.gross_weight"}
        ]
        if net_fact is not None:
            issue_observations.extend(_observations_from_declaration_fact(net_fact))
        if gross_fact is not None:
            issue_observations.extend(_observations_from_declaration_fact(gross_fact))
        return [
            _build_issue(
                issue_id="weight_mismatch:net_exceeds_gross",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.WEIGHT_MISMATCH,
                field_keys=["package.net_weight", "package.gross_weight"],
                observations=issue_observations,
                explanation=(
                    "Selected net weight is greater than selected gross weight, which is "
                    "physically impossible for the same cargo."
                ),
                suggested_action=(
                    "Compare packing-list and CMR cargo masses with any bill-of-lading "
                    "consignment total and pick the order-level net and gross weights."
                ),
            )
        ]

    def _weight_scope_issues(
        self,
        bundle: DocumentBundle,
        observations: list[_FactObservation],
    ) -> list[PacketConsistencyIssue]:
        """Return issues when a B/L or AWB mass disagrees with packing-list or CMR."""

        order_types = {
            DocumentType.PACKING_LIST,
            DocumentType.CMR,
            DocumentType.COMMERCIAL_INVOICE,
        }
        consignment_types = {
            DocumentType.BILL_OF_LADING,
            DocumentType.AIR_WAYBILL,
            DocumentType.TRANSPORT_DOCUMENT,
        }
        issues: list[PacketConsistencyIssue] = []
        detail_keys = _container_detail_weight_keys(bundle)
        for field_key, issue_id, label in [
            ("package.gross_weight", "weight_scope_mismatch:gross_weight", "Gross weight"),
            ("package.net_weight", "weight_scope_mismatch:net_weight", "Net weight"),
        ]:
            field_observations = [
                observation
                for observation in observations
                if _canonical_field_key(observation.field_key) == field_key
                and not _is_container_detail_weight_observation(
                    observation, field_key=field_key, detail_keys=detail_keys,
                )
            ]
            order_level = [
                observation
                for observation in field_observations
                if observation.source_document_type in order_types
            ]
            consignment = [
                observation
                for observation in field_observations
                if observation.source_document_type in consignment_types
            ]
            if not order_level or not consignment:
                continue
            order_amounts = [
                amount
                for observation in order_level
                if (amount := _weight_kg_from_value(observation.value)) is not None
            ]
            consignment_amounts = [
                amount
                for observation in consignment
                if (amount := _weight_kg_from_value(observation.value)) is not None
            ]
            if not order_amounts or not consignment_amounts:
                continue
            if all(
                any(
                    _amounts_match(
                        consignment_amount,
                        order_amount,
                        self._WEIGHT_ABSOLUTE_TOLERANCE_KG,
                        self._WEIGHT_RELATIVE_TOLERANCE,
                    )
                    for order_amount in order_amounts
                )
                for consignment_amount in consignment_amounts
            ):
                continue
            issues.append(
                _build_issue(
                    issue_id=issue_id,
                    severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                    issue_type=PacketConsistencyIssueType.WEIGHT_SCOPE_MISMATCH,
                    field_keys=[field_key],
                    observations=[*order_level, *consignment],
                    explanation=(
                        f"{label} on the bill of lading or other consignment document "
                        "differs from packing-list or CMR cargo mass and may cover a "
                        "larger shipment than this order."
                    ),
                    suggested_action=(
                        "Pick the packing-list or CMR mass for this order unless the "
                        "bill of lading is confirmed to cover only these goods."
                    ),
                )
            )
        return issues

    def _weight_source_gap_issues(
        self,
        bundle: DocumentBundle,
        observations: list[_FactObservation],
    ) -> list[PacketConsistencyIssue]:
        """Ask for review when a packing list exists but only a consignment mass was found."""

        if not any(record.document_type == DocumentType.PACKING_LIST for record in bundle.documents):
            return []
        consignment_types = {
            DocumentType.BILL_OF_LADING,
            DocumentType.AIR_WAYBILL,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.CMR,
        }
        issues: list[PacketConsistencyIssue] = []
        for field_key, issue_id, label in [
            ("package.gross_weight", "weight_source_gap:gross_weight", "Gross weight"),
            ("package.net_weight", "weight_source_gap:net_weight", "Net weight"),
        ]:
            field_observations = [
                observation
                for observation in observations
                if _canonical_field_key(observation.field_key) == field_key
            ]
            if not field_observations:
                continue
            types_with_value = {
                observation.source_document_type for observation in field_observations
            }
            if DocumentType.PACKING_LIST in types_with_value:
                continue
            if not (types_with_value & consignment_types):
                continue
            issues.append(
                _build_issue(
                    issue_id=issue_id,
                    severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                    issue_type=PacketConsistencyIssueType.WEIGHT_SOURCE_GAP,
                    field_keys=[field_key],
                    observations=field_observations,
                    explanation=(
                        f"A packing list is in the packet but {label.lower()} was only "
                        "read from a transport document. The transport total may cover "
                        "more cargo than this order."
                    ),
                    suggested_action=(
                        "Confirm the packing-list mass or pick the transport-document "
                        "value if it is the order-level weight."
                    ),
                )
            )
        return issues

    def _origin_issues(
        self,
        bundle: DocumentBundle,
        observations: list[_FactObservation],
    ) -> list[PacketConsistencyIssue]:
        """Return origin-country mismatch and proof-limitation issues."""

        atr_document_names = _atr_document_names(bundle, observations)
        issues = self._origin_country_mismatch_issues(
            observations,
            excluded_documents=atr_document_names,
        )
        issues.extend(
            self._atr_origin_proof_issues(
                bundle,
                observations,
                atr_document_names=atr_document_names,
            )
        )
        return issues

    def _origin_country_mismatch_issues(
        self,
        observations: list[_FactObservation],
        *,
        excluded_documents: set[str] | None = None,
    ) -> list[PacketConsistencyIssue]:
        """Return origin-country mismatch issues from product-origin sources."""

        excluded_documents = excluded_documents or set()
        origin_observations = [
            observation
            for observation in observations
            if _canonical_field_key(observation.field_key) == "country.origin_country"
            and _normalized_text_value(observation.value)
            and observation.source_document not in excluded_documents
        ]
        grouped = _text_observations_by_value(origin_observations, normalizer=_normalize_country)
        if len(grouped) <= 1:
            return []

        issue_observations = _first_observation_per_value(grouped)
        return [
            _build_issue(
                issue_id="origin_mismatch:country_origin",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.ORIGIN_MISMATCH,
                field_keys=sorted({observation.field_key for observation in issue_observations}),
                observations=issue_observations,
                explanation="Origin country evidence differs across packet facts.",
                suggested_action=(
                    "Review invoice, origin proof, declaration, and line-level origin "
                    "evidence before applying origin-sensitive duty treatment."
                ),
                evidence_snippets=[
                    _text_snippet(observation) for observation in issue_observations
                ],
            )
        ]

    def _atr_origin_proof_issues(
        self,
        bundle: DocumentBundle,
        observations: list[_FactObservation],
        *,
        atr_document_names: set[str],
    ) -> list[PacketConsistencyIssue]:
        """Return A.TR origin-proof limitation issues."""

        atr_observations = _atr_observations(bundle, observations, atr_document_names)
        if not atr_observations:
            return []

        product_origin_observations = _product_origin_observations(observations)
        if not product_origin_observations:
            return []

        independent_origin_proofs = _independent_origin_proof_observations(
            bundle,
            observations,
            atr_document_names=atr_document_names,
        )
        issues: list[PacketConsistencyIssue] = []
        if not independent_origin_proofs:
            issue_observations = [
                *_representative_observations(atr_observations, limit=2),
                *_representative_observations(product_origin_observations, limit=2),
            ]
            issues.append(
                _build_issue(
                    issue_id="origin_proof_limitation:atr_without_origin_proof",
                    severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                    issue_type=PacketConsistencyIssueType.ORIGIN_PROOF_LIMITATION,
                    field_keys=["origin.proof_type", "country.origin_country"],
                    observations=issue_observations,
                    explanation=(
                        "Packet contains A.TR movement/free-circulation evidence but no "
                        "independent product-origin proof. A.TR evidence can support "
                        "movement/free-circulation review, but has limitations for "
                        "product-origin proof."
                    ),
                    suggested_action=(
                        "Confirm product origin separately with a certificate of origin, "
                        "valid origin declaration or statement, supplier declaration, "
                        "or other reviewable origin proof before relying on preferential "
                        "or non-preferential origin claims."
                    ),
                    evidence_snippets=[
                        *[
                            _text_snippet(observation)
                            for observation in issue_observations
                        ],
                        (
                            "A.TR evidence is movement/free-circulation evidence; "
                            "independent product-origin proof was not found."
                        ),
                    ],
                )
            )

        return issues

    def _party_issues(
        self,
        observations: list[_FactObservation],
        *,
        bundle: DocumentBundle,
    ) -> list[PacketConsistencyIssue]:
        """Compare evidence for the same party role in the current transaction."""

        party_observations = [
            observation
            for observation in observations
            if _canonical_field_key(observation.field_key).startswith("party.")
            and observation.confidence >= self._PARTY_CONFIDENCE_THRESHOLD
            and _normalized_text_value(observation.value)
            and not _party_observation_is_non_comparable_support(observation)
        ]
        by_key: dict[str, list[_FactObservation]] = {}
        for observation in party_observations:
            by_key.setdefault(_canonical_field_key(observation.field_key), []).append(observation)

        from customs_assistant.batch.document_intelligence.checklist_field_sources import (
            source_shipment_linkages,
        )
        linkages = source_shipment_linkages(bundle)
        issues: list[PacketConsistencyIssue] = []
        for role_key, role_observations in sorted(by_key.items()):
            comparable = role_observations if not linkages else [
                item for item in role_observations
                if not item.source_document
                or item.source_document not in linkages
                or linkages[item.source_document] in CURRENT_SHIPMENT_LINKAGES
            ]
            # Selected facts and alternatives can both come from one PDF. Keep
            # each distinct observation: a contradictory identifier in the
            # same source document is still a material conflict.
            role_observations = _dedupe_observations(comparable)
            if len(role_observations) < 2:
                continue
            relations = [
                party_identity_relation(left.value, right.value)
                for index, left in enumerate(role_observations)
                for right in role_observations[index + 1 :]
            ]
            if not any(relation == PartyIdentityRelation.CONFLICT for relation in relations):
                if any(relation == PartyIdentityRelation.POSSIBLE_ALIAS for relation in relations):
                    issues.append(_build_issue(
                        issue_id=f"party_alias:{role_key.removeprefix('party.')}",
                        severity=PacketConsistencySeverity.INFO,
                        issue_type=PacketConsistencyIssueType.PARTY_MISMATCH,
                        field_keys=[role_key],
                        observations=role_observations,
                        explanation="Party names may be aliases; available evidence does not establish a material identity conflict.",
                        suggested_action="Retain both source names for audit; request identifier evidence only if identity affects the declaration.",
                        evidence_snippets=[_text_snippet(item) for item in role_observations],
                        materiality=PacketIssueMateriality.INFORMATIONAL,
                        question_key=f"party_identity:{role_key}",
                    ))
                continue
            issue_observations = role_observations
            issues.append(
                _build_issue(
                    issue_id=f"party_mismatch:{role_key.removeprefix('party.')}",
                    severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                    issue_type=PacketConsistencyIssueType.PARTY_MISMATCH,
                    field_keys=[role_key],
                    observations=issue_observations,
                    explanation=(
                        f"Evidence for the {role_key.removeprefix('party.')} role differs across documents in the current transaction."
                    ),
                    suggested_action=(
                        "Confirm the same-role party identity and reconcile any differing tax or registration identifiers."
                    ),
                    evidence_snippets=[
                        _text_snippet(observation) for observation in issue_observations
                    ],
                    question_key=f"party_identity:{role_key}",
                )
            )
        return issues

    def _incoterm_issues(
        self,
        observations: list[_FactObservation],
        *,
        bundle: DocumentBundle,
    ) -> list[PacketConsistencyIssue]:
        """Return delivery-term (Incoterm) mismatches across packet documents."""

        from customs_assistant.batch.document_intelligence.checklist_field_sources import (
            source_shipment_linkages,
        )

        linkages = source_shipment_linkages(bundle)
        if linkages:
            observations = [
                item for item in observations
                if not item.source_document
                or item.source_document not in linkages
                or linkages[item.source_document] in CURRENT_SHIPMENT_LINKAGES
            ]

        incoterm_observations = [
            observation
            for observation in observations
            if _canonical_field_key(observation.field_key) == "incoterm.code"
            and _normalize_incoterm(observation.value)
        ]
        grouped = _text_observations_by_value(
            incoterm_observations,
            normalizer=_normalize_incoterm,
        )
        issues: list[PacketConsistencyIssue] = []
        if len(grouped) > 1:
            issue_observations = _first_observation_per_value(grouped)
            issues.append(
                _build_issue(
                    issue_id="incoterm_mismatch:delivery_terms",
                    severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                    issue_type=PacketConsistencyIssueType.INCOTERM_MISMATCH,
                    field_keys=["incoterm.code"],
                    observations=issue_observations,
                    explanation="Delivery term code evidence differs across packet documents.",
                    suggested_action="Confirm the contractual delivery term before customs valuation; freight and insurance additions depend on it.",
                    evidence_snippets=[_text_snippet(item) for item in issue_observations],
                    question_key="delivery_terms:incoterm.code",
                )
            )
        place_observations = [
            observation for observation in observations
            if _canonical_field_key(observation.field_key) == "incoterm.named_place"
            and _normalized_text_value(observation.value)
        ]
        place_groups = _text_observations_by_value(place_observations, normalizer=_normalized_text_value)
        if len(place_groups) > 1:
            issue_observations = _first_observation_per_value(place_groups)
            issues.append(_build_issue(
                issue_id="incoterm_mismatch:contractual_place",
                severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                issue_type=PacketConsistencyIssueType.INCOTERM_MISMATCH,
                field_keys=["incoterm.named_place"],
                observations=issue_observations,
                explanation="The same contractual Incoterm named place differs across packet documents.",
                suggested_action="Confirm the named place attached to the contractual Incoterm; destination fields alone do not establish this place.",
                evidence_snippets=[_text_snippet(item) for item in issue_observations],
                question_key="delivery_terms:incoterm.named_place",
            ))
        return issues

    def _transport_issues(
        self,
        observations: list[_FactObservation],
    ) -> list[PacketConsistencyIssue]:
        """Return transport identity mismatches across packet documents.

        Compares vehicle/vessel identifiers, transport document references,
        container numbers, and transport mode across documents. An issue is
        raised only when two documents provide fully disjoint value sets for
        the same field, so legitimately repeated identifiers (for example a
        tractor plus trailer plate on one document) do not false-positive.
        """

        issues: list[PacketConsistencyIssue] = []
        comparisons: list[tuple[str, str, str, Callable[[object], str]]] = [
            (
                "transport.vessel_or_vehicle",
                "transport_mismatch:vessel_or_vehicle",
                "Vehicle or vessel identifier",
                _normalize_transport_identity,
            ),
            (
                "reference.transport_reference",
                "transport_mismatch:transport_reference",
                "Transport document reference",
                _normalize_transport_identity,
            ),
            (
                "transport.container_number",
                "transport_mismatch:container_number",
                "Container number",
                _normalize_transport_identity,
            ),
            (
                "transport.mode",
                "transport_mismatch:mode",
                "Transport mode",
                _normalize_transport_mode,
            ),
        ]
        for field_key, issue_id, label, normalizer in comparisons:
            by_document: dict[str, dict[str, _FactObservation]] = {}
            for observation in observations:
                if _canonical_field_key(observation.field_key) != field_key:
                    continue
                normalized = normalizer(observation.value)
                if not normalized:
                    continue
                document = observation.source_document or "bundle"
                by_document.setdefault(document, {}).setdefault(normalized, observation)
            if len(by_document) < 2:
                continue
            conflict = _disjoint_document_conflict(by_document)
            if conflict is None:
                continue
            issues.append(
                _build_issue(
                    issue_id=issue_id,
                    severity=PacketConsistencySeverity.REVIEW_REQUIRED,
                    issue_type=PacketConsistencyIssueType.TRANSPORT_MISMATCH,
                    field_keys=[field_key],
                    observations=list(conflict),
                    explanation=(
                        f"{label} evidence differs across packet documents."
                    ),
                    suggested_action=(
                        "Confirm the transport means, document references, and "
                        "container identifiers against the CMR/B(L)/AWB before "
                        "declaration preparation."
                    ),
                    evidence_snippets=[
                        _text_snippet(observation) for observation in conflict
                    ],
                )
            )
        return issues


async def review_packet_consistency(
    bundle: DocumentBundle,
    *,
    language: str | None = None,
    semantic_reviewer: SemanticPacketReviewer | None = None,
) -> PacketConsistencyReport:
    """Run deterministic packet consistency and optional semantic review.

    Args:
        bundle: Reconciled shipment document bundle.
        language: Optional output language hint for semantic issue text.
        semantic_reviewer: Optional semantic reviewer override for tests.

    Returns:
        Merged packet consistency report. Semantic review is skipped unless
        ``CUSTOMS_SEMANTIC_PACKET_REVIEWER_ENABLED`` is true.
    """

    deterministic_report = PacketConsistencyReviewer().review(bundle)
    if not get_config().semantic_packet_reviewer_enabled:
        deterministic_report.check_outcomes["semantic"] = PacketCheckOutcome(
            status=PacketCheckStatus.NOT_CHECKED,
            reason=PacketCheckReason.DISABLED,
            explanation="Semantic packet review is disabled by configuration.",
        )
        return deterministic_report
    reviewer = semantic_reviewer or SemanticPacketReviewer()
    try:
        semantic_report = await reviewer.review(bundle=bundle, language=language)
    except Exception:
        logger.warning("Semantic packet review failed; deterministic review remains available.")
        semantic_report = PacketConsistencyReport(check_outcomes={"semantic": PacketCheckOutcome(
            status=PacketCheckStatus.NOT_CHECKED,
            reason=PacketCheckReason.FAILED,
            explanation="Semantic packet review failed before producing a result.",
        )})
    semantic_outcome = semantic_report.check_outcomes.get("semantic")
    if semantic_outcome is None or (
        semantic_outcome.status is PacketCheckStatus.NOT_CHECKED
        and semantic_outcome.reason is PacketCheckReason.NONE
    ):
        semantic_report.check_outcomes["semantic"] = PacketCheckOutcome(
            status=PacketCheckStatus.COMPLETED,
            issue_count=len(semantic_report.issues),
        )
    merged_report = merge_packet_consistency_reports(deterministic_report, semantic_report)
    emit_packet_consistency_review_completed(
        merged_report,
        extra_metadata={
            "review_stage": "merged",
            "semantic_enabled": True,
            "semantic_issue_count": len(semantic_report.issues),
        },
    )
    return merged_report


def review_current_packet(
    bundle: DocumentBundle,
    previous: PacketConsistencyReport | None,
    *, evidence_changed: bool,
) -> PacketConsistencyReport:
    """Recheck current facts and invalidate semantic findings after mutations."""
    report = PacketConsistencyReviewer().review(bundle)
    if previous is None:
        return report
    if not evidence_changed:
        # Recomputed package checks supersede old deterministic findings, even
        # for revision-zero packets loaded after a reconciliation bug fix.
        previous = previous.model_copy(update={"issues": [issue for issue in previous.issues
            if not issue.issue_id.startswith(("package_row_incomplete:", "package_total_mismatch:",
                "package_total_scope_gap:", "package_weight_confirmation:", "package_composition_mismatch", "package_composition_scope_gap"))]}, deep=True)
        return merge_packet_consistency_reports(report, previous)
    if "semantic" in previous.check_outcomes:
        outcome = previous.check_outcomes["semantic"]
        report.check_outcomes["semantic"] = (
            outcome.model_copy(deep=True) if outcome.reason == PacketCheckReason.DISABLED
            else PacketCheckOutcome(status=PacketCheckStatus.NOT_CHECKED,
                reason=PacketCheckReason.INVALIDATED,
                explanation="Packet evidence changed after the semantic check.")
        )
    return report


def merge_packet_consistency_reports(
    *reports: PacketConsistencyReport | None,
) -> PacketConsistencyReport:
    """Merge packet consistency reports with deterministic ordering.

    Args:
        reports: Reports ordered by precedence. Earlier issues are preserved
            when later reports contain duplicate issue keys.

    Returns:
        A merged packet consistency report with duplicate issues removed by
        stable issue ID, or by issue type plus affected fields/documents.
    """

    issues: list[PacketConsistencyIssue] = []
    seen: dict[tuple[str, ...], int] = {}
    all_not_checked = True
    for report in reports:
        if report is None:
            continue
        if report.status != PacketConsistencyStatus.NOT_CHECKED:
            all_not_checked = False
        for issue in report.issues:
            key = _packet_consistency_issue_key(issue)
            identity = ("id", issue.issue_id)
            if identity in seen:
                key = identity
            if key in seen:
                existing = issues[seen[key]]
                severity_rank = {"info": 0, "review_required": 1, "blocking": 2}
                materiality_rank = {"suppressed": 0, "informational": 1, "material": 2}
                if severity_rank.get(issue.severity.value, 0) > severity_rank.get(existing.severity.value, 0):
                    existing.severity = issue.severity
                if materiality_rank[issue.materiality.value] > materiality_rank[existing.materiality.value]:
                    existing.materiality = issue.materiality
                existing.supporting_issue_ids = _ordered_unique([
                    *existing.supporting_issue_ids,
                    existing.issue_id,
                    *issue.supporting_issue_ids,
                    issue.issue_id,
                ])
                existing.audit_explanations = _ordered_unique([
                    *existing.audit_explanations,
                    existing.explanation,
                    *issue.audit_explanations,
                    issue.explanation,
                ])
                references = {
                    reference.model_dump_json(): reference
                    for reference in [*existing.source_references, *issue.source_references]
                }
                existing.source_references = [references[item] for item in sorted(references)]
                existing.evidence_snippets = _ordered_unique([
                    *existing.evidence_snippets, *issue.evidence_snippets,
                ])
                existing.affected_documents = _ordered_unique([
                    *existing.affected_documents, *issue.affected_documents,
                ])
                seen[identity] = seen[key]
                continue
            seen[key] = len(issues)
            seen[identity] = len(issues)
            issues.append(issue.model_copy(deep=True))
    merged = _report_from_issues(issues, compared_fields=not all_not_checked)
    for report in reports:
        if report is None:
            continue
        for name, outcome in report.check_outcomes.items():
            existing = merged.check_outcomes.get(name)
            if existing is None or (
                outcome.status != PacketCheckStatus.NOT_CHECKED
                or outcome.reason != PacketCheckReason.NONE
            ):
                merged.check_outcomes[name] = outcome.model_copy(deep=True)
    return merged


class SemanticPacketReviewer:
    """Run optional LLM semantic checks over structured packet facts only."""

    def __init__(
        self,
        *,
        llm_provider: BaseLLMProvider | None = None,
        enabled: bool | None = None,
        deployment_profile: ExtractionDeploymentProfile | None = None,
    ) -> None:
        """Create a semantic packet reviewer.

        Args:
            llm_provider: Optional provider instance for tests or callers that
                already resolved the configured LLM provider.
            enabled: Optional override for the configuration feature flag.
        """

        self._llm_provider = llm_provider
        self._enabled = enabled
        self._deployment_profile = deployment_profile or get_config().active_extraction_profile

    async def review(
        self,
        *,
        bundle: DocumentBundle,
        language: str | None = None,
    ) -> PacketConsistencyReport:
        """Return semantic packet issues from structured facts.

        Args:
            bundle: Reconciled shipment document bundle.
            language: Optional output language hint for reviewer-facing text.

        Returns:
            Packet consistency report. Disabled or failed semantic review
            returns ``not_checked`` with no issues.
        """

        settings = get_config()
        enabled = (
            settings.semantic_packet_reviewer_enabled
            if self._enabled is None
            else self._enabled
        )
        if not enabled:
            return PacketConsistencyReport(check_outcomes={"semantic": PacketCheckOutcome(
                status=PacketCheckStatus.NOT_CHECKED,
                reason=PacketCheckReason.DISABLED,
                explanation="Semantic packet review is disabled by configuration.",
            )})

        model_config = extraction_stage_model_config(settings.semantic_packet_reviewer, self._deployment_profile)
        provider = self._llm_provider or get_llm_provider(model_config)
        prompt = _semantic_packet_review_prompt(bundle, language=language)
        try:
            raw_response = await provider.generate(
                prompt=prompt,
                system=_SEMANTIC_PACKET_REVIEW_SYSTEM,
                temperature=model_config.temperature,
                max_tokens=model_config.max_tokens,
                json_mode=True,
            )
        except Exception:
            logger.warning(
                "Semantic packet reviewer failed; semantic issues skipped."
            )
            return PacketConsistencyReport(check_outcomes={"semantic": PacketCheckOutcome(
                status=PacketCheckStatus.NOT_CHECKED,
                reason=PacketCheckReason.FAILED,
                explanation="Semantic packet review request failed.",
            )})

        payload = _parse_semantic_packet_response(raw_response)
        if payload is None:
            return PacketConsistencyReport(check_outcomes={"semantic": PacketCheckOutcome(
                status=PacketCheckStatus.NOT_CHECKED,
                reason=PacketCheckReason.FAILED,
                explanation="Semantic packet review returned an invalid response.",
            )})

        issues_payload = _semantic_issues_payload(payload)
        if issues_payload is None:
            logger.warning(
                "Semantic packet reviewer returned JSON without an issues list; "
                "semantic issues skipped."
            )
            return PacketConsistencyReport(check_outcomes={"semantic": PacketCheckOutcome(
                status=PacketCheckStatus.NOT_CHECKED,
                reason=PacketCheckReason.FAILED,
                explanation="Semantic packet review response did not contain an issues list.",
            )})

        issues: list[PacketConsistencyIssue] = []
        skipped_count = 0
        for index, item in enumerate(issues_payload, 1):
            if not isinstance(item, Mapping):
                skipped_count += 1
                continue
            issue = _semantic_issue_from_payload(item, index=index)
            if issue is None:
                skipped_count += 1
                continue
            issues.append(issue)

        if skipped_count:
            logger.warning(
                "Semantic packet reviewer skipped %s malformed issue payload(s).",
                skipped_count,
            )
        report = _report_from_issues(issues)
        report.check_outcomes["semantic"] = PacketCheckOutcome(
            status=PacketCheckStatus.COMPLETED,
            issue_count=len(issues),
            explanation=(
                f"Skipped {skipped_count} malformed semantic issue(s)."
                if skipped_count else ""
            ),
        )
        return report


@dataclass(frozen=True)
class _FactObservation:
    field_key: str
    value: object
    source_document: str
    source_document_type: DocumentType = DocumentType.UNKNOWN
    page_range: tuple[int, ...] = ()
    excerpt: str = ""
    confidence: float = 0.75
    line_id: str = ""
    material: bool = False
    calculated: bool = False


@dataclass(frozen=True)
class _NumericObservation:
    amount: Decimal
    observation: _FactObservation


@dataclass(frozen=True)
class _LineValueTotal:
    amount: Decimal
    observations: list[_FactObservation]


_INDEPENDENT_PRODUCT_ORIGIN_DOCUMENT_TYPES = {
    DocumentType.CERTIFICATE_OF_ORIGIN,
    DocumentType.PROOF_OF_ORIGIN,
    DocumentType.SUPPLIER_DECLARATION,
}

_INDEPENDENT_PRODUCT_ORIGIN_PROOF_MARKERS = {
    "certificateoforigin",
    "origincertificate",
    "origindeclaration",
    "proofoforigin",
    "statementonorigin",
    "supplierdeclaration",
    "eur1",
    "eurmed",
}


def _packet_consistency_issue_key(issue: PacketConsistencyIssue) -> tuple[str, ...]:
    """Return a stable de-duplication key for one consistency issue."""
    if issue.question_key:
        return ("question", issue.question_key)
    if issue.materiality != PacketIssueMateriality.MATERIAL:
        return ("audit", issue.issue_id)
    return (
        "derived",
        issue.issue_type.value,
        *sorted(issue.field_keys),
        *sorted(issue.affected_lines),
        *sorted(issue.affected_documents),
    )


def _report_from_issues(
    issues: list[PacketConsistencyIssue],
    *,
    compared_fields: bool = True,
) -> PacketConsistencyReport:
    """Build aggregate packet consistency status from issues."""

    if any(issue.severity == PacketConsistencySeverity.BLOCKING for issue in issues):
        status = PacketConsistencyStatus.BLOCKED
    elif any(issue.severity == PacketConsistencySeverity.REVIEW_REQUIRED for issue in issues):
        status = PacketConsistencyStatus.NEEDS_REVIEW
    elif (
        any(issue.issue_type == PacketConsistencyIssueType.SINGLE_SOURCE for issue in issues)
        and not compared_fields
    ):
        status = PacketConsistencyStatus.NOT_CHECKED
    elif not issues and not compared_fields:
        status = PacketConsistencyStatus.NOT_CHECKED
    else:
        status = PacketConsistencyStatus.READY
    return PacketConsistencyReport(status=status, issues=issues)


def _semantic_packet_review_prompt(
    bundle: DocumentBundle,
    *,
    language: str | None,
) -> str:
    """Build the structured-facts-only semantic packet review prompt."""

    payload = _semantic_structured_packet_facts(bundle, language=language)
    payload_json = json.dumps(payload, ensure_ascii=True, sort_keys=True)
    return (
        f"{_SEMANTIC_PACKET_REVIEW_SYSTEM}\n\n"
        "Task: identify review-only semantic contradictions that deterministic "
        "packet rules may miss. Use only the structured JSON facts below. "
        "Do not request, reconstruct, or infer from raw OCR/PDF text. "
        "Do not classify tariff codes and do not recommend tariff codes.\n\n"
        "Return JSON issues only with this exact shape:\n"
        '{"issues":[{"issue_id":"semantic_goods_conflict:short_stable_id",'
        '"severity":"review_required","issue_type":"semantic_goods_conflict",'
        '"field_keys":["goods.description"],'
        '"affected_documents":["invoice.pdf"],'
        '"affected_lines":["line-1"],'
        '"source_references":[{"source_document":"invoice.pdf",'
        '"page_range":[1],"field_key":"goods.description","line_id":"line-1"}],'
        '"evidence_snippets":["short structured fact only"],'
        '"explanation":"reviewer-facing explanation",'
        '"suggested_action":"human reviewer action"}]}\n'
        'If there are no semantic contradictions, return {"issues":[]}.\n\n'
        f"Structured packet facts JSON:\n{payload_json}"
    )


def _parse_semantic_packet_response(raw_response: str) -> object | None:
    """Parse semantic reviewer JSON without logging sensitive payload text."""

    if not isinstance(raw_response, str) or not raw_response.strip():
        logger.warning(
            "Semantic packet reviewer returned empty JSON; semantic issues skipped."
        )
        return None
    try:
        return json.loads(raw_response)
    except json.JSONDecodeError:
        logger.warning(
            "Semantic packet reviewer returned invalid JSON; semantic issues skipped."
        )
        return None


def _semantic_issues_payload(payload: object) -> list[object] | None:
    """Return the raw issue list from a semantic reviewer JSON payload."""

    if isinstance(payload, list):
        return list(payload)
    if not isinstance(payload, Mapping):
        return None
    issues = payload.get("issues")
    return list(issues) if isinstance(issues, list) else None


def _semantic_issue_from_payload(
    payload: Mapping[str, object],
    *,
    index: int,
) -> PacketConsistencyIssue | None:
    """Convert one LLM issue payload into the reviewable report contract."""

    issue_type = _semantic_issue_type(payload.get("issue_type") or payload.get("type"))
    if issue_type is None:
        return None
    explanation = _payload_text(
        payload.get("explanation")
        or payload.get("message")
        or payload.get("title")
    )
    if not explanation:
        return None
    issue_id = _payload_text(payload.get("issue_id")) or f"{issue_type.value}:{index}"
    try:
        return PacketConsistencyIssue(
            issue_id=issue_id,
            severity=_semantic_severity(payload.get("severity")),
            issue_type=issue_type,
            field_keys=sorted(set(_payload_text_list(payload.get("field_keys")))),
            affected_documents=sorted(set(_payload_text_list(payload.get("affected_documents")))),
            affected_lines=sorted(set(_payload_text_list(payload.get("affected_lines")))),
            source_references=_semantic_payload_source_references(
                payload.get("source_references")
            ),
            evidence_snippets=[
                _short_excerpt(snippet)
                for snippet in _payload_text_list(payload.get("evidence_snippets"))
            ],
            explanation=explanation,
            suggested_action=_payload_text(payload.get("suggested_action")),
            question_key=(
                f"{issue_type.value}:"
                f"{','.join(sorted(set(_payload_text_list(payload.get('field_keys')))))}:"
                f"{','.join(sorted(set(_payload_text_list(payload.get('affected_lines')))))}"
            ),
        )
    except ValueError:
        return None


def _semantic_issue_type(value: object) -> PacketConsistencyIssueType | None:
    """Return a supported packet issue type from an LLM string."""

    text = _payload_text(value).strip().casefold()
    aliases = {
        "goods_conflict": PacketConsistencyIssueType.SEMANTIC_GOODS_CONFLICT,
        "semantic_conflict": PacketConsistencyIssueType.SEMANTIC_GOODS_CONFLICT,
        "semantic_goods_conflict": PacketConsistencyIssueType.SEMANTIC_GOODS_CONFLICT,
    }
    if text in aliases:
        return aliases[text]
    try:
        return PacketConsistencyIssueType(text)
    except ValueError:
        return None


def _semantic_severity(value: object) -> PacketConsistencySeverity:
    """Return conservative severity for semantic reviewer output."""

    text = _payload_text(value).strip().casefold()
    if text in {"blocking", "blocker", "blocked"}:
        return PacketConsistencySeverity.BLOCKING
    if text in {"info", "informational"}:
        return PacketConsistencySeverity.INFO
    return PacketConsistencySeverity.REVIEW_REQUIRED


def _semantic_payload_source_references(
    value: object,
) -> list[PacketConsistencySourceReference]:
    """Return source references from LLM JSON issue payload."""

    if not isinstance(value, list):
        return []
    references: list[PacketConsistencySourceReference] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        source_document = _payload_text(
            item.get("source_document")
            or item.get("document")
            or item.get("filename")
        )
        if not source_document:
            continue
        references.append(
            PacketConsistencySourceReference(
                source_document=source_document,
                page_range=_payload_int_list(
                    item.get("page_range") or item.get("pages")
                ),
                field_key=_payload_text(
                    item.get("field_key") or item.get("field_path")
                ),
                line_id=_payload_text(item.get("line_id")),
            )
        )
    return references


def _payload_text(value: object) -> str:
    """Return a compact string from JSON-like payload values."""

    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _payload_text_list(value: object) -> list[str]:
    """Return a compact ordered string list from JSON-like payload values."""

    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, list):
        text = _payload_text(value)
        return [text] if text else []
    return _ordered_unique(_payload_text(item) for item in value)


def _payload_int_list(value: object) -> list[int]:
    """Return integer list from JSON-like payload values."""

    values = value if isinstance(value, list) else [value]
    page_numbers: list[int] = []
    for item in values:
        try:
            page_number = int(str(item))
        except (TypeError, ValueError):
            continue
        if page_number > 0 and page_number not in page_numbers:
            page_numbers.append(page_number)
    return page_numbers


def _semantic_structured_packet_facts(
    bundle: DocumentBundle,
    *,
    language: str | None,
) -> dict[str, object]:
    """Return compact structured packet facts for semantic review."""

    declaration_facts = bundle.declaration_facts
    return _drop_empty_payload(
        {
            "packet_id": bundle.bundle_id,
            "language": language or "",
            "review_scope": (
                "semantic packet contradictions only; no tariff code classification"
            ),
            "documents": [_semantic_document_payload(record) for record in bundle.documents],
            "primary_goods_document": bundle.primary_goods_document or "",
            "supporting_documents": list(bundle.supporting_documents),
            "invoice": {
                "invoice_number": _semantic_declaration_fact(
                    declaration_facts.invoice.invoice_number
                ),
                "invoice_date": _semantic_declaration_fact(
                    declaration_facts.invoice.invoice_date
                ),
                "goods_value": _semantic_declaration_fact(
                    declaration_facts.invoice.goods_value
                ),
                "total_amount": _semantic_declaration_fact(
                    declaration_facts.invoice.total_amount
                ),
                "transaction_currency": _semantic_declaration_fact(
                    declaration_facts.currencies.transaction_currency
                ),
                "incoterm": _semantic_declaration_fact(
                    declaration_facts.incoterms.incoterm
                ),
                "named_place": _semantic_declaration_fact(
                    declaration_facts.incoterms.named_place
                ),
            },
            "goods_lines": _semantic_goods_line_payloads(bundle),
            "packing": {
                "package_count": _semantic_declaration_fact(
                    declaration_facts.packages.package_count
                ),
                "package_type": _semantic_declaration_fact(
                    declaration_facts.packages.package_type
                ),
                "gross_weight": _semantic_declaration_fact(
                    declaration_facts.packages.gross_weight
                ),
                "net_weight": _semantic_declaration_fact(
                    declaration_facts.packages.net_weight
                ),
            },
            "transport": {
                "mode": _semantic_declaration_fact(declaration_facts.transport.mode),
                "route_from": _semantic_declaration_fact(
                    declaration_facts.transport.route_from
                ),
                "route_to": _semantic_declaration_fact(
                    declaration_facts.transport.route_to
                ),
                "carrier": _semantic_declaration_fact(
                    declaration_facts.transport.carrier
                ),
                "container_number": _semantic_declaration_fact(
                    declaration_facts.transport.container_number
                ),
                "route_from_evidence": _semantic_evidence_fact(
                    bundle.transport_evidence.route_from
                ),
                "route_to_evidence": _semantic_evidence_fact(
                    bundle.transport_evidence.route_to
                ),
                "direct_transport_hints": [
                    _semantic_evidence_fact(fact)
                    for fact in bundle.transport_evidence.direct_transport_hints
                ],
                "route_legs": [
                    {
                        "leg_id": leg.leg_id,
                        "sequence": leg.sequence,
                        "mode": leg.mode,
                        "origin": leg.origin,
                        "destination": leg.destination,
                        "customs_scope": leg.customs_scope,
                        "transit_procedure": leg.transit_procedure,
                    }
                    for leg in declaration_facts.transport.route_legs
                ],
            },
            "origin": {
                "declared_origin": _semantic_declaration_fact(
                    declaration_facts.countries.origin_country
                ),
                "dispatch_country": _semantic_declaration_fact(
                    declaration_facts.countries.dispatch_country
                ),
                "destination_country": _semantic_declaration_fact(
                    declaration_facts.countries.destination_country
                ),
                "claimed_origin_evidence": _semantic_evidence_fact(
                    bundle.origin_evidence.claimed_origin
                ),
                "dispatch_country_evidence": _semantic_evidence_fact(
                    bundle.origin_evidence.dispatch_country
                ),
                "proof_type": _semantic_evidence_fact(
                    bundle.origin_evidence.proof_type
                ),
                "supplier_declaration": _semantic_evidence_fact(
                    bundle.origin_evidence.supplier_declaration
                ),
                "bom_facts": [
                    _semantic_evidence_fact(fact)
                    for fact in bundle.origin_evidence.bom_facts
                ],
            },
            "valuation": {
                "goods_value_evidence": _semantic_evidence_fact(
                    bundle.valuation_evidence.goods_value
                ),
                "incoterm_evidence": _semantic_evidence_fact(
                    bundle.valuation_evidence.incoterm
                ),
                "freight_amounts": [
                    _semantic_evidence_fact(fact)
                    for fact in bundle.valuation_evidence.freight_amounts
                ],
                "insurance_amounts": [
                    _semantic_evidence_fact(fact)
                    for fact in bundle.valuation_evidence.insurance_amounts
                ],
            },
            "technical_or_bom_facts": _semantic_technical_or_bom_facts(bundle),
            "missing_information": list(bundle.missing_information),
            "structured_fact_observations": _semantic_observation_payloads(bundle),
        }
    )


def _semantic_document_payload(record: DocumentRecord) -> dict[str, object]:
    """Return structured document metadata for the semantic reviewer."""

    return _drop_empty_payload(
        {
            "filename": record.filename,
            "document_type": record.document_type.value,
            "role": record.role.value,
            "confidence": record.confidence,
            "title": _short_excerpt(record.title),
            "page_range": list(record.page_range),
            "warnings": [_short_excerpt(warning) for warning in record.warnings],
            "facts": [_semantic_evidence_fact(fact) for fact in record.facts],
        }
    )


def _semantic_goods_line_payloads(bundle: DocumentBundle) -> list[dict[str, object]]:
    """Return structured goods-line facts, falling back to candidates."""

    lines = [
        _semantic_goods_line_payload(line)
        for line in bundle.declaration_facts.goods.lines
    ]
    if lines:
        return lines
    return [
        _semantic_goods_candidate_payload(candidate, index=index)
        for index, candidate in enumerate(bundle.primary_extraction_candidates(), 1)
    ]


def _semantic_goods_line_payload(line: DeclarationGoodsLine) -> dict[str, object]:
    """Return one structured declaration goods line for semantic review."""

    return _drop_empty_payload(
        {
            "line_id": line.line_id,
            "description": _semantic_declaration_fact(line.description),
            "quantity": _semantic_declaration_fact(line.quantity),
            "unit": _semantic_declaration_fact(line.unit),
            "value": _semantic_declaration_fact(line.value),
            "currency": _semantic_declaration_fact(line.currency),
            "origin_country": _semantic_declaration_fact(line.origin_country),
            "package_count": _semantic_declaration_fact(line.package_count),
            "source_document_type": line.source_document_type.value,
            "confidence": line.confidence,
            "supporting_facts": [
                _semantic_declaration_fact(fact)
                for fact in line.supporting_facts
            ],
        }
    )


def _semantic_goods_candidate_payload(
    candidate: GoodsLineCandidate,
    *,
    index: int,
) -> dict[str, object]:
    """Return one structured goods candidate for semantic review."""

    return _drop_empty_payload(
        {
            "line_id": f"candidate-{index}",
            "description": _short_excerpt(candidate.description),
            "quantity": candidate.quantity,
            "unit": candidate.unit,
            "value": candidate.value,
            "currency": candidate.currency,
            "origin_country": candidate.origin_country,
            "source_document_type": candidate.source_document_type.value,
            "confidence": candidate.confidence,
            "source_references": [
                _semantic_provenance_payload(
                    provenance,
                    line_id=f"candidate-{index}",
                )
                for provenance in candidate.provenance
            ],
            "supporting_facts": [
                _semantic_declaration_fact(fact)
                for fact in candidate.supporting_facts
            ],
        }
    )


def _semantic_declaration_fact(fact: DeclarationFact | None) -> dict[str, object] | None:
    """Return a declaration fact without raw source text."""

    if fact is None:
        return None
    line_id = _line_id_from_key(fact.key)
    return _drop_empty_payload(
        {
            "key": fact.key,
            "value": _semantic_json_value(fact.value),
            "confidence": fact.confidence,
            "material": fact.material,
            "requires_confirmation": fact.requires_confirmation,
            "source_references": [
                _semantic_anchor_payload(anchor, line_id=line_id)
                for anchor in fact.anchors
            ],
            "notes": _short_excerpt(fact.notes),
        }
    )


def _semantic_evidence_fact(fact: EvidenceFact | None) -> dict[str, object] | None:
    """Return an evidence fact without raw source text."""

    if fact is None:
        return None
    line_id = _line_id_from_key(fact.key)
    return _drop_empty_payload(
        {
            "key": fact.key,
            "value": _semantic_json_value(fact.value),
            "confidence": fact.confidence,
            "material": fact.material,
            "requires_confirmation": fact.requires_confirmation,
            "source_references": [
                _semantic_provenance_payload(provenance, line_id=line_id)
                for provenance in fact.provenance
            ],
            "notes": _short_excerpt(fact.notes),
        }
    )


def _semantic_anchor_payload(
    anchor: DeclarationSourceAnchor,
    *,
    line_id: str = "",
) -> dict[str, object]:
    """Return a structured source reference without raw OCR/source text."""

    page_range = [anchor.page_number] if anchor.page_number is not None else []
    return _drop_empty_payload(
        {
            "source_document": anchor.source_document or "bundle",
            "page_range": page_range,
            "field_key": anchor.field_path,
            "line_id": line_id,
        }
    )


def _semantic_provenance_payload(
    provenance: EvidenceProvenance,
    *,
    line_id: str = "",
) -> dict[str, object]:
    """Return a structured source reference without raw OCR/source text."""

    page_range = (
        [provenance.page_number] if provenance.page_number is not None else []
    )
    return _drop_empty_payload(
        {
            "source_document": provenance.source_document or "bundle",
            "page_range": page_range,
            "field_key": provenance.field_path,
            "line_id": line_id,
        }
    )


def _semantic_technical_or_bom_facts(bundle: DocumentBundle) -> list[dict[str, object]]:
    """Return structured technical/BOM facts when they are available."""

    facts: list[dict[str, object]] = []
    for fact in bundle.origin_evidence.bom_facts:
        payload = _semantic_evidence_fact(fact)
        if payload:
            facts.append(payload)
    for line in bundle.declaration_facts.goods.lines:
        for fact in line.supporting_facts:
            if not _is_technical_or_bom_key(fact.key):
                continue
            payload = _semantic_declaration_fact(fact)
            if payload:
                facts.append(payload)
    for record in bundle.documents:
        for fact in record.facts:
            if not _is_technical_or_bom_key(fact.key):
                continue
            payload = _semantic_evidence_fact(fact)
            if payload:
                facts.append(payload)
    return facts


def _semantic_observation_payloads(bundle: DocumentBundle) -> list[dict[str, object]]:
    """Return a bounded list of normalized fact observations."""

    observations = sorted(
        _collect_observations(bundle),
        key=lambda observation: (
            observation.source_document,
            observation.field_key,
            observation.line_id,
            observation.page_range,
        ),
    )
    return [
        _drop_empty_payload(
            {
                "field_key": observation.field_key,
                "value": _semantic_json_value(observation.value),
                "source_document": observation.source_document or "bundle",
                "page_range": list(observation.page_range),
                "line_id": observation.line_id,
                "confidence": observation.confidence,
            }
        )
        for observation in observations[:80]
    ]


def _is_technical_or_bom_key(key: str) -> bool:
    """Return whether a fact key belongs in the technical/BOM prompt section."""

    normalized = key.strip().casefold()
    signals = (
        "bom",
        "bill_of_materials",
        "component",
        "material",
        "technical",
        "composition",
        "grade",
        "specification",
    )
    return any(signal in normalized for signal in signals)


def _semantic_json_value(value: object) -> object:
    """Return a JSON-safe structured value."""

    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, Decimal):
        return _format_decimal(value)
    if isinstance(value, Mapping):
        return _drop_empty_payload(
            {
                str(key): _semantic_json_value(item)
                for key, item in value.items()
            }
        )
    if isinstance(value, list | tuple):
        return [
            item
            for item in (_semantic_json_value(item) for item in value)
            if not _is_empty_payload_value(item)
        ]
    return str(value)


def _drop_empty_payload(payload: Mapping[str, object]) -> dict[str, object]:
    """Drop empty values from a JSON-like payload."""

    compact: dict[str, object] = {}
    for key, value in payload.items():
        if isinstance(value, Mapping):
            value = _drop_empty_payload(value)
        elif isinstance(value, list):
            value = [
                _drop_empty_payload(item) if isinstance(item, Mapping) else item
                for item in value
            ]
            value = [item for item in value if not _is_empty_payload_value(item)]
        if _is_empty_payload_value(value):
            continue
        compact[key] = value
    return compact


def _is_empty_payload_value(value: object) -> bool:
    """Return whether a JSON payload value carries no information."""

    return value is None or value == "" or value == [] or value == {}


def _collect_observations(
    bundle: DocumentBundle,
    *,
    include_alternatives: bool = True,
) -> list[_FactObservation]:
    """Collect packet facts from declaration facts, records, and evidence groups."""

    observations: list[_FactObservation] = []
    for fact in bundle.declaration_facts.all_facts():
        observations.extend(_observations_from_declaration_fact(fact))
    if include_alternatives:
        for fact in bundle.declaration_facts.alternatives:
            observations.extend(_observations_from_declaration_fact(fact))
    for record in bundle.documents:
        observations.extend(_observations_from_document_record(record))

    evidence_facts: list[EvidenceFact | None] = [
        bundle.valuation_evidence.goods_value,
        bundle.origin_evidence.claimed_origin,
        bundle.origin_evidence.dispatch_country,
        bundle.origin_evidence.proof_type,
        bundle.origin_evidence.supplier_declaration,
        bundle.transport_evidence.route_from,
        bundle.transport_evidence.route_to,
    ]
    evidence_facts.extend(bundle.origin_evidence.origin_needs_review)
    evidence_facts.extend(bundle.origin_evidence.invalid_country_codes)
    evidence_facts.extend(bundle.valuation_evidence.freight_amounts)
    evidence_facts.extend(bundle.valuation_evidence.insurance_amounts)
    evidence_facts.extend(bundle.transport_evidence.freight_amounts)
    evidence_facts.extend(bundle.transport_evidence.direct_transport_hints)
    for fact in evidence_facts:
        if fact is not None:
            observations.extend(_observations_from_evidence_fact(fact))
    observations = [observation for observation in observations if not (
        _canonical_field_key(observation.field_key) == "transport.vessel_or_vehicle"
        and " ".join(re.findall(r"[a-z]+", str(observation.value).casefold())) in {
            "voyage no flag", "ocean vessel voyage no flag", "vessel voyage no flag",
        }
    )]
    detail_counts: set[tuple[str, Decimal]] = set()
    total_counts: set[tuple[str, Decimal]] = set()
    for row in bundle.declaration_facts.packages.rows:
        if row.package_count is None:
            continue
        target = total_counts if row.semantic_level.value == "packet_total" or (
            row.semantic_level.value == "document_total" and row.container_number is None) else detail_counts
        for observation in _observations_from_declaration_fact(row.package_count):
            number = _decimal_from_value(observation.value)
            if number is not None:
                target.add((observation.source_document, number))
    detail_counts -= total_counts
    observations = [o for o in observations if not (
        _canonical_field_key(o.field_key) == "package.package_count"
        and (o.source_document, _decimal_from_value(o.value)) in detail_counts)]
    return _with_source_document_types(_dedupe_observations(observations), bundle)


def _with_source_document_types(
    observations: list[_FactObservation],
    bundle: DocumentBundle,
) -> list[_FactObservation]:
    """Attach source document type metadata to collected observations."""

    document_types = {
        record.filename: record.document_type
        for record in bundle.documents
        if record.filename
    }
    return [
        replace(
            observation,
            source_document_type=(
                document_types.get(observation.source_document)
                or observation.source_document_type
                or DocumentType.UNKNOWN
            ),
        )
        for observation in observations
    ]


def _atr_document_names(
    bundle: DocumentBundle,
    observations: list[_FactObservation],
) -> set[str]:
    """Return documents that provide A.TR movement/free-circulation evidence."""

    names = {
        record.filename
        for record in bundle.documents
        if record.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
        and record.filename
    }
    names.update(
        observation.source_document
        for observation in observations
        if _canonical_field_key(observation.field_key) == "origin.proof_type"
        and _is_atr_reference_value(observation.value)
        and observation.source_document
        and observation.source_document != "bundle"
    )
    return names


def _atr_observations(
    bundle: DocumentBundle,
    observations: list[_FactObservation],
    atr_document_names: set[str],
) -> list[_FactObservation]:
    """Return observations representing A.TR evidence."""

    atr_observations = [
        observation
        for observation in observations
        if observation.source_document in atr_document_names
        or (
            _canonical_field_key(observation.field_key) == "origin.proof_type"
            and _is_atr_reference_value(observation.value)
        )
    ]
    for record in bundle.documents:
        if record.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE:
            atr_observations.append(
                _observation_from_document_metadata(
                    record,
                    field_key="document.type",
                    value=record.document_type.value,
                )
            )
    return _dedupe_observations(atr_observations)


def _independent_origin_proof_observations(
    bundle: DocumentBundle,
    observations: list[_FactObservation],
    *,
    atr_document_names: set[str],
) -> list[_FactObservation]:
    """Return non-A.TR observations that can support product-origin proof."""

    proof_documents = {
        record.filename
        for record in bundle.documents
        if record.document_type in _INDEPENDENT_PRODUCT_ORIGIN_DOCUMENT_TYPES
        and record.filename
        and record.filename not in atr_document_names
    }
    proof_observations: list[_FactObservation] = []
    for record in bundle.documents:
        if (
            record.document_type in _INDEPENDENT_PRODUCT_ORIGIN_DOCUMENT_TYPES
            and record.filename not in atr_document_names
        ):
            proof_observations.append(
                _observation_from_document_metadata(
                    record,
                    field_key="document.type",
                    value=record.document_type.value,
                )
            )

    for observation in observations:
        if observation.source_document in atr_document_names:
            continue
        field_key = _canonical_field_key(observation.field_key)
        if observation.source_document in proof_documents and field_key == "country.origin_country":
            proof_observations.append(observation)
            continue
        if field_key == "origin.proof_type" and _is_independent_origin_proof_value(
            observation.value
        ):
            proof_observations.append(observation)
            continue
        if field_key == "origin.supplier_declaration" and _normalized_text_value(
            observation.value
        ):
            proof_observations.append(observation)
    return _dedupe_observations(proof_observations)


def _product_origin_observations(
    observations: list[_FactObservation],
) -> list[_FactObservation]:
    """Return observations that claim or state product origin country."""

    return [
        observation
        for observation in observations
        if _canonical_field_key(observation.field_key) == "country.origin_country"
        and _normalized_text_value(observation.value)
    ]


def _origin_context_conflict_observations(
    atr_origin_observations: list[_FactObservation],
    product_origin_observations: list[_FactObservation],
) -> list[_FactObservation]:
    """Return representative A.TR/product-origin conflict observations."""

    atr_grouped = _text_observations_by_value(
        atr_origin_observations,
        normalizer=_normalize_country,
    )
    product_grouped = _text_observations_by_value(
        product_origin_observations,
        normalizer=_normalize_country,
    )
    if not atr_grouped or not product_grouped:
        return []

    atr_representatives = _first_observation_per_value(atr_grouped)
    product_representatives = _first_observation_per_value(product_grouped)
    for atr_observation in atr_representatives:
        atr_value = _normalize_country(atr_observation.value)
        for product_observation in product_representatives:
            product_value = _normalize_country(product_observation.value)
            if atr_value and product_value and atr_value != product_value:
                return [atr_observation, product_observation]
    return []


def _representative_observations(
    observations: list[_FactObservation],
    *,
    limit: int,
) -> list[_FactObservation]:
    """Return a deterministic small sample of observations."""

    return sorted(
        _dedupe_observations(observations),
        key=lambda observation: (
            observation.source_document,
            observation.field_key,
            observation.line_id,
            observation.page_range,
        ),
    )[:limit]


def _observation_from_document_metadata(
    record: DocumentRecord,
    *,
    field_key: str,
    value: object,
) -> _FactObservation:
    """Return a source observation from document-level metadata."""

    provenance = record.provenance[0] if record.provenance else None
    page_range = tuple(record.page_range)
    if not page_range and provenance is not None and provenance.page_number is not None:
        page_range = (provenance.page_number,)
    return _FactObservation(
        field_key=provenance.field_path if provenance and provenance.field_path else field_key,
        value=value,
        source_document=record.filename or "bundle",
        page_range=page_range,
        excerpt=_short_excerpt(
            provenance.excerpt
            if provenance and provenance.excerpt
            else record.title or str(value)
        ),
        confidence=record.confidence,
    )


def _observations_from_declaration_fact(
    fact: DeclarationFact,
    *,
    line_id: str = "",
) -> list[_FactObservation]:
    calculated = fact.value_origin == FieldValueOrigin.CALCULATED or (
        fact.key in {"package.net_weight", "package.gross_weight"}
        and fact.notes in {
            "Promoted from commercial quantity.",
            "Derived by summing all distinct linked container rows.",
        }
    )
    if not fact.anchors:
        return [
            _FactObservation(
                field_key=fact.key,
                value=fact.value,
                source_document="bundle",
                confidence=fact.confidence,
                line_id=line_id or _line_id_from_key(fact.key),
                material=fact.material,
                calculated=calculated,
            )
        ]

    observations: list[_FactObservation] = []
    for anchor in fact.anchors:
        page_range = (anchor.page_number,) if anchor.page_number is not None else ()
        observations.append(
            _FactObservation(
                field_key=fact.key,
                value=fact.value,
                source_document=anchor.source_document or "bundle",
                source_document_type=anchor.source_document_type,
                page_range=page_range,
                excerpt="" if calculated else _short_excerpt(anchor.excerpt),
                calculated=calculated,
                confidence=min(fact.confidence, anchor.confidence),
                line_id=line_id or _line_id_from_key(fact.key),
                material=fact.material,
            )
        )
    return observations


def _observations_from_evidence_fact(
    fact: EvidenceFact,
    *,
    fallback_document: str = "bundle",
    fallback_page_range: list[int] | None = None,
) -> list[_FactObservation]:
    if not fact.provenance:
        return [
            _FactObservation(
                field_key=fact.key,
                value=fact.value,
                source_document=fallback_document or "bundle",
                page_range=tuple(fallback_page_range or []),
                confidence=fact.confidence,
                material=fact.material,
            )
        ]

    observations: list[_FactObservation] = []
    for provenance in fact.provenance:
        observations.append(
            _observation_from_provenance(
                fact,
                provenance,
                fallback_document=fallback_document,
                fallback_page_range=fallback_page_range,
            )
        )
    return observations


def _observation_from_provenance(
    fact: EvidenceFact,
    provenance: EvidenceProvenance,
    *,
    fallback_document: str,
    fallback_page_range: list[int] | None,
) -> _FactObservation:
    page_range = (
        (provenance.page_number,)
        if provenance.page_number is not None
        else tuple(fallback_page_range or [])
    )
    return _FactObservation(
        field_key=provenance.field_path or fact.key,
        value=fact.value,
        source_document=provenance.source_document or fallback_document or "bundle",
        page_range=page_range,
        excerpt=_short_excerpt(provenance.excerpt),
        confidence=min(fact.confidence, provenance.confidence),
        line_id=_line_id_from_key(fact.key),
        material=fact.material,
    )


def _observations_from_document_record(record: DocumentRecord) -> list[_FactObservation]:
    observations: list[_FactObservation] = []
    for fact in record.facts:
        observations.extend(
            _observations_from_evidence_fact(
                fact,
                fallback_document=record.filename or "bundle",
                fallback_page_range=record.page_range,
            )
        )
    return observations


def _source_linked_credit_adjustments(
    bundle: DocumentBundle,
    total_fact: DeclarationFact,
) -> list[tuple[str, Decimal, DeclarationFact]]:
    """Return complete, source-backed credit amounts in the total's currency."""

    from customs_assistant.batch.document_intelligence.checklist_field_sources import (
        source_shipment_linkages,
    )

    total_currency = _amount_currency(total_fact, bundle)
    if not total_currency:
        return []
    linkages = source_shipment_linkages(bundle)
    packet_documents = {
        record.filename for record in bundle.documents if record.filename
    }
    records: list[tuple[str, Decimal, DeclarationFact]] = []
    seen_record_ids: set[str] = set()
    for record in bundle.declaration_facts.invoice.amount_records:
        record_id = record.record_id.strip()
        fact = record.amount
        if (
            not record_id
            or record_id in seen_record_ids
            or record.semantic_level.value != "adjustment"
            or fact.key != "invoice.credit_amount"
            or not record.complete
            or not fact.anchors
        ):
            continue
        source_documents = {
            anchor.source_document.strip()
            for anchor in fact.anchors
            if anchor.source_document.strip()
            and anchor.source_document.strip() in packet_documents
        }
        if not source_documents:
            continue
        if not any(
            source_document not in linkages
            or linkages[source_document] in CURRENT_SHIPMENT_LINKAGES
            for source_document in source_documents
        ):
            continue
        parsed = _parse_money_value(fact.value)
        if parsed is None or parsed.currency != total_currency or parsed.amount <= 0:
            continue
        seen_record_ids.add(record_id)
        records.append((record_id, parsed.amount, fact))
    return sorted(records, key=lambda item: item[0])


def _amount_currency(fact: DeclarationFact, bundle: DocumentBundle) -> str | None:
    """Return explicit or transaction currency for one amount fact."""

    parsed = _parse_money_value(fact.value)
    if parsed is not None and parsed.currency:
        return parsed.currency
    currency_fact = bundle.declaration_facts.currencies.transaction_currency
    return _normalized_text_value(currency_fact.value).upper() if currency_fact else None


def _parse_money_value(value: object):
    """Parse a Decimal monetary value without converting through float."""

    if isinstance(value, dict):
        amount = value.get("amount", value.get("value"))
        currency = value.get("currency")
        if amount is None:
            return None
        value = f"{amount} {currency}" if currency else str(amount)
    return parse_money_amount(str(value))


def _line_value_total(bundle: DocumentBundle) -> _LineValueTotal | None:
    declaration_total = _line_value_total_from_declaration_lines(
        bundle.declaration_facts.goods.lines
    )
    if declaration_total is not None:
        return declaration_total
    return _line_value_total_from_candidates(bundle)


def _line_value_total_from_declaration_lines(
    lines: list[DeclarationGoodsLine],
) -> _LineValueTotal | None:
    if not lines:
        return None

    amounts: list[Decimal] = []
    observations: list[_FactObservation] = []
    for line in lines:
        if line.value is None:
            return None
        amount = _decimal_from_value(line.value.value)
        if amount is None:
            return None
        amounts.append(amount)
        observations.extend(_observations_from_declaration_fact(line.value, line_id=line.line_id))
    if not amounts:
        return None
    return _LineValueTotal(amount=sum(amounts, Decimal("0")), observations=observations)


def _line_value_total_from_candidates(bundle: DocumentBundle) -> _LineValueTotal | None:
    candidates = bundle.primary_extraction_candidates()
    if not candidates:
        return None

    amounts: list[Decimal] = []
    observations: list[_FactObservation] = []
    for index, candidate in enumerate(candidates, 1):
        amount = _decimal_from_value(candidate.value)
        if amount is None:
            return None
        amounts.append(amount)
        if candidate.provenance:
            fact = EvidenceFact(
                key="goods.line.value",
                value=str(candidate.value),
                confidence=candidate.confidence,
                provenance=candidate.provenance,
                material=True,
            )
            candidate_observations = _observations_from_evidence_fact(fact)
            observations.extend(
                _FactObservation(
                    field_key=observation.field_key,
                    value=observation.value,
                    source_document=observation.source_document,
                    page_range=observation.page_range,
                    excerpt=observation.excerpt,
                    confidence=observation.confidence,
                    line_id=f"candidate-{index}",
                    material=observation.material,
                )
                for observation in candidate_observations
            )
        else:
            observations.append(
                _FactObservation(
                    field_key="goods.line.value",
                    value=str(candidate.value),
                    source_document="bundle",
                    confidence=candidate.confidence,
                    line_id=f"candidate-{index}",
                    material=True,
                )
            )
    return _LineValueTotal(amount=sum(amounts, Decimal("0")), observations=observations)


def _fact_has_partial_total_scope(fact: DeclarationFact) -> bool:
    """Return whether a selected amount fact is explicitly partial."""

    text = " ".join(
        [
            fact.label,
            fact.notes,
            *(anchor.excerpt or "" for anchor in fact.anchors),
        ]
    )
    return bool(
        re.search(
            r"\b(?:sub[\s-]?total|partial|part[-\s]?shipment|"
            r"per\s+(?:container|package|pallet|case|box)|"
            r"one\s+of\s+\d+|page\s+\d+\s+of\s+\d+)\b",
            text,
            re.IGNORECASE,
        )
    )


def _current_package_rows(bundle: DocumentBundle) -> list[PackageContainerRow]:
    """Exclude package rows explicitly linked to other shipments or helpers."""
    from customs_assistant.batch.document_intelligence.checklist_field_sources import source_shipment_linkages
    linkages = source_shipment_linkages(bundle)
    return [row for row in bundle.declaration_facts.packages.rows
            if not any(linkages.get(anchor.source_document) not in CURRENT_SHIPMENT_LINKAGES
                       for fact in row.facts() for anchor in fact.anchors
                       if anchor.source_document in linkages)]


def _package_row_source(row: PackageContainerRow) -> str:
    """Return one exact source scope; ambiguous or absent anchors cannot be summed."""
    sources = {anchor.source_document_id or anchor.source_segment_id or anchor.source_document
               for fact in row.facts() for anchor in fact.anchors
               if anchor.source_document_id or anchor.source_segment_id or anchor.source_document}
    return next(iter(sources)) if len(sources) == 1 else ""


def _package_kind(row: object) -> str:
    fact = getattr(row, "package_type", None)
    return str(fact.value).strip().casefold().rstrip("s") if fact else ""


def _package_numeric_value(
    fact: DeclarationFact,
    field_name: str,
) -> Decimal | None:
    """Return a package count or mass normalized to kilograms."""

    value = _decimal_from_value(fact.value)
    if value is None:
        return None
    if field_name in {"net_weight", "gross_weight"} and re.search(
        r"\b(?:t|tonne|tonnes)\b",
        str(fact.value),
        re.IGNORECASE,
    ):
        return value * Decimal("1000")
    return value


def _package_reconciliation_issue(
    field_name: str,
    row_facts: list[tuple[object, DeclarationFact]],
    *,
    explanation: str,
) -> PacketConsistencyIssue:
    """Build one targeted package/container reconciliation blocker."""

    observations = [
        observation
        for row, fact in row_facts
        for observation in _observations_from_declaration_fact(
            fact,
            line_id=str(getattr(row, "row_id", "")),
        )
    ]
    return _build_issue(
        issue_id=f"package_total_mismatch:{field_name}",
        severity=PacketConsistencySeverity.BLOCKING,
        issue_type=PacketConsistencyIssueType.PACKAGE_TOTAL_MISMATCH,
        field_keys=[f"package.{field_name}"],
        observations=observations,
        explanation=explanation,
        suggested_action=(
            "Confirm the B/L or packing-list total against all container rows "
            "and correct the specific package or mass field before declaration preparation."
        ),
        evidence_snippets=[
            _amount_snippet(
                f"{field_name} from {observation.source_document}",
                _decimal_from_value(observation.value) or Decimal("0"),
                unit="kg" if field_name != "package_count" else "",
            )
            for observation in observations
        ],
    )


def _container_detail_weight_keys(
    bundle: DocumentBundle,
) -> set[tuple[str, str, Decimal]]:
    """Return source/field/kg keys for container-detail package rows.

    Shipment-level weight comparison must not treat per-container packing rows
    as competing packet totals. ``_package_row_issues`` already reconciles the
    sum of those rows against a B/L or packing total.
    """

    keys: set[tuple[str, str, Decimal]] = set()
    for row in bundle.declaration_facts.packages.rows:
        is_detail = row.semantic_level.value == "line" or (
            row.semantic_level.value == "document_total"
            and row.container_number is not None
        )
        if not is_detail:
            continue
        for field_name, field_key in (
            ("net_weight", "package.net_weight"),
            ("gross_weight", "package.gross_weight"),
        ):
            fact = getattr(row, field_name)
            if fact is None:
                continue
            amount = _weight_kg_from_value(fact.value)
            if amount is None:
                continue
            documents = {
                anchor.source_document
                for anchor in fact.anchors
                if anchor.source_document
            } or {"bundle"}
            for document in documents:
                keys.add((document, field_key, amount))
    return keys


def _is_container_detail_weight_observation(
    observation: _FactObservation,
    *,
    field_key: str,
    detail_keys: set[tuple[str, str, Decimal]],
) -> bool:
    """Return whether a weight observation came from a container-detail row."""

    # A B/L equipment row states the mass of that container, not a packet total.
    # Keep this source in the audit, but do not compare it with shipment totals.
    if field_key in {"package.net_weight", "package.gross_weight"} and re.search(
        r"\b(?:20|40|45)\s*(?:GP|HC|HQ|DC)\s*/\s*\d[\d.,]*\s*KGS?\s*/",
        observation.excerpt or "", re.IGNORECASE,
    ):
        return True
    if not detail_keys:
        return False
    amount = _weight_kg_from_value(observation.value)
    if amount is None:
        return False
    return (
        observation.source_document or "bundle",
        field_key,
        amount,
    ) in detail_keys


def _numeric_observations_by_document(
    observations: list[_FactObservation],
) -> list[_NumericObservation]:
    by_document: dict[str, _NumericObservation] = {}
    for observation in observations:
        amount = _weight_kg_from_value(observation.value)
        if amount is None:
            continue
        document = observation.source_document or "bundle"
        existing = by_document.get(document)
        if existing is None:
            by_document[document] = _NumericObservation(amount=amount, observation=observation)
    return [by_document[key] for key in sorted(by_document)]


def _text_observations_by_value(
    observations: list[_FactObservation],
    *,
    normalizer: Callable[[object], str],
) -> dict[str, list[_FactObservation]]:
    grouped: dict[str, list[_FactObservation]] = {}
    for observation in observations:
        normalized = normalizer(observation.value)
        if not normalized:
            continue
        grouped.setdefault(normalized, []).append(observation)
    return grouped


def _first_observation_per_value(
    grouped: dict[str, list[_FactObservation]]
) -> list[_FactObservation]:
    observations: list[_FactObservation] = []
    for key in sorted(grouped):
        observations.append(
            sorted(
                grouped[key],
                key=lambda observation: (
                    observation.source_document,
                    observation.field_key,
                    observation.line_id,
                ),
            )[0]
        )
    return observations


def _single_source_issue(
    *,
    field_key: str,
    observations: list[_FactObservation],
    label: str,
) -> PacketConsistencyIssue:
    """Return an informational issue when a field exists on only one document."""

    return _build_issue(
        issue_id=f"single_source:{field_key}",
        severity=PacketConsistencySeverity.INFO,
        issue_type=PacketConsistencyIssueType.SINGLE_SOURCE,
        field_keys=[field_key],
        observations=observations,
        explanation=(
            f"{label} appears on only one document, so it was not cross-checked."
        ),
        suggested_action=(
            "Confirm the value against another packet document when one is available."
        ),
        materiality=PacketIssueMateriality.INFORMATIONAL,
        question_key=f"single_source:{field_key}",
    )


def _build_issue(
    *,
    issue_id: str,
    severity: PacketConsistencySeverity,
    issue_type: PacketConsistencyIssueType,
    field_keys: list[str],
    observations: list[_FactObservation],
    explanation: str,
    suggested_action: str,
    evidence_snippets: list[str] | None = None,
    materiality: PacketIssueMateriality = PacketIssueMateriality.MATERIAL,
    question_key: str = "",
) -> PacketConsistencyIssue:
    unique_observations = _dedupe_observations(observations)
    snippets = evidence_snippets or [_text_snippet(observation) for observation in unique_observations]
    return PacketConsistencyIssue(
        issue_id=issue_id,
        severity=severity,
        issue_type=issue_type,
        materiality=materiality,
        question_key=question_key,
        field_keys=_ordered_unique(field_keys),
        affected_documents=_affected_documents(unique_observations),
        affected_lines=_ordered_unique(
            observation.line_id for observation in unique_observations if observation.line_id
        ),
        source_references=_source_references(unique_observations),
        evidence_snippets=_ordered_unique(_short_excerpt(snippet) for snippet in snippets if snippet),
        explanation=explanation,
        suggested_action=suggested_action,
    )


def _source_references(
    observations: list[_FactObservation],
) -> list[PacketConsistencySourceReference]:
    references: list[PacketConsistencySourceReference] = []
    seen: set[tuple[str, tuple[int, ...], str, str]] = set()
    for observation in sorted(
        observations,
        key=lambda item: (
            item.source_document,
            item.field_key,
            item.line_id,
            item.page_range,
        ),
    ):
        key = (
            observation.source_document or "bundle",
            observation.page_range,
            observation.field_key,
            observation.line_id,
        )
        if key in seen:
            continue
        seen.add(key)
        references.append(
            PacketConsistencySourceReference(
                source_document=observation.source_document or "bundle",
                page_range=list(observation.page_range),
                field_key=observation.field_key,
                line_id=observation.line_id,
            )
        )
    return references


def _affected_documents(observations: list[_FactObservation]) -> list[str]:
    documents = [observation.source_document or "bundle" for observation in observations]
    return sorted(_ordered_unique(documents)) or ["bundle"]


def _canonical_field_key(field_key: str) -> str:
    normalized = field_key.strip().casefold().replace("[", ".").replace("]", "")
    normalized = normalized.replace("..", ".")
    aliases = {
        "invoice.total": "invoice.total_amount",
        "invoice.amount_total": "invoice.total_amount",
        "invoice.goods_total": "invoice.goods_value",
        "valuation.goods_value": "invoice.goods_value",
        "origin.country": "country.origin_country",
        "origin.claimed_origin": "country.origin_country",
        "origin.origin_country": "country.origin_country",
        "goods.origin_country": "country.origin_country",
        "seller": "party.seller",
        "buyer": "party.buyer",
        "exporter": "party.exporter",
        "importer": "party.importer",
        "consignee": "party.consignee",
        "consignor": "party.consignor",
        "shipper": "party.shipper",
        "incoterm.incoterm": "incoterm.code",
        "incoterms.incoterm": "incoterm.code",
        "incoterms.code": "incoterm.code",
        "incoterms.named_place": "incoterm.named_place",
        "incoterm": "incoterm.code",
        "reference.invoice_number": "invoice.invoice_number",
        "references.invoice_number": "invoice.invoice_number",
        "reference.container_number": "transport.container_number",
        "transport.transport_reference": "reference.transport_reference",
    }
    if normalized in aliases:
        return aliases[normalized]
    if normalized.endswith(".origin_country"):
        return "country.origin_country"
    parts = normalized.split(".")
    if len(parts) >= 3 and parts[0] == "goods" and parts[-1] == "description":
        return "goods.description"
    if normalized in {
        "package.gross_weight",
        "packing.gross_weight",
        "invoice.gross_weight",
        "transport.gross_weight",
        "cmr.gross_weight",
        "goods.gross_weight",
    }:
        return "package.gross_weight"
    if normalized in {
        "package.net_weight",
        "packing.net_weight",
        "invoice.net_weight",
        "transport.net_weight",
        "cmr.net_weight",
        "goods.net_weight",
    }:
        return "package.net_weight"
    return normalized


def _decimal_from_value(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        for key in ("amount", "value", "total", "quantity", "weight"):
            if key in value:
                amount = _decimal_from_value(value[key])
                if amount is not None:
                    return amount
        return None

    match = re.search(r"[-+]?\d[\d\s,\.]*", str(value))
    if match is None:
        return None
    number = match.group(0).replace(" ", "")
    if "," in number and "." in number:
        if number.rfind(",") > number.rfind("."):
            number = number.replace(".", "").replace(",", ".")
        else:
            number = number.replace(",", "")
    elif "," in number:
        number = number.replace(",", ".")
    try:
        return Decimal(number)
    except (InvalidOperation, ValueError):
        return None


def _weight_kg_from_value(value: object) -> Decimal | None:
    amount = _decimal_from_value(value)
    if amount is None:
        return None
    unit = _weight_unit(value)
    if unit in {"g", "gram", "grams"}:
        return amount / Decimal("1000")
    if unit in {"t", "ton", "tons", "tonne", "tonnes", "mt"}:
        return amount * Decimal("1000")
    return amount


def _weight_unit(value: object) -> str:
    if isinstance(value, dict):
        unit = value.get("unit") or value.get("uom")
        return str(unit or "").strip().casefold()
    text = str(value).casefold()
    match = re.search(r"\b(kg|kgs|kilogram|kilograms|g|gram|grams|t|ton|tons|tonne|tonnes|mt)\b", text)
    if match is None:
        return ""
    unit = match.group(1)
    if unit in {"kgs", "kilogram", "kilograms"}:
        return "kg"
    return unit


def _amounts_match(
    left: Decimal,
    right: Decimal,
    absolute_tolerance: Decimal,
    relative_tolerance: Decimal,
) -> bool:
    difference = abs(left - right)
    tolerance = max(absolute_tolerance, max(abs(left), abs(right)) * relative_tolerance)
    return difference <= tolerance


def _all_amounts_match(
    amounts: list[Decimal],
    absolute_tolerance: Decimal,
    relative_tolerance: Decimal,
) -> bool:
    if len(amounts) <= 1:
        return True
    baseline = amounts[0]
    return all(
        _amounts_match(baseline, amount, absolute_tolerance, relative_tolerance)
        for amount in amounts[1:]
    )


def _normalized_text_value(value: object) -> str:
    if isinstance(value, dict):
        for key in ("raw_date", "parsed_date", "name", "country", "code", "value", "text"):
            if value.get(key):
                return str(value[key]).strip()
        return ""
    return str(value).strip() if value not in (None, "") else ""


def _normalize_country(value: object) -> str:
    text = _normalized_text_value(value)
    if not text:
        return ""
    code = normalize_country_code(text)
    if code:
        return code
    return re.sub(r"[\s._/-]+", "", text).casefold()


_INCOTERM_CODES = {
    "exw", "fca", "fas", "fob", "cfr", "cif", "cpt", "cip",
    "dap", "dpu", "ddp", "dat", "daf", "des", "deq", "ddu",
}

_TRANSPORT_MODE_SYNONYMS = {
    "road": "road",
    "truck": "road",
    "lorry": "road",
    "camion": "road",
    "highway": "road",
    "sea": "sea",
    "maritime": "sea",
    "vessel": "sea",
    "ship": "sea",
    "ocean": "sea",
    "air": "air",
    "flight": "air",
    "plane": "air",
    "aircraft": "air",
    "rail": "rail",
    "train": "rail",
    "railway": "rail",
    "inlandwaterway": "inland_waterway",
    "barge": "inland_waterway",
    "multimodal": "multimodal",
    "combined": "multimodal",
}


def _normalize_incoterm(value: object) -> str:
    """Return the three-letter Incoterm code embedded in a fact value."""

    text = _normalized_text_value(value).casefold()
    for token in re.findall(r"[a-z]{3}", text):
        if token in _INCOTERM_CODES:
            return token
    return ""


def _normalize_transport_identity(value: object) -> str:
    """Return an alphanumeric-only identity key for transport identifiers."""

    text = _normalized_text_value(value).casefold()
    return re.sub(r"[^a-z0-9]+", "", text)


def _normalize_transport_mode(value: object) -> str:
    """Return a canonical transport mode, or empty when not recognized."""

    text = _normalized_text_value(value).casefold()
    collapsed = re.sub(r"[^a-z]+", "", text)
    if collapsed in _TRANSPORT_MODE_SYNONYMS:
        return _TRANSPORT_MODE_SYNONYMS[collapsed]
    for marker, mode in _TRANSPORT_MODE_SYNONYMS.items():
        if marker in collapsed:
            return mode
    return ""


def _disjoint_document_conflict(
    by_document: dict[str, dict[str, _FactObservation]],
) -> tuple[_FactObservation, _FactObservation] | None:
    """Return one representative observation pair from disjoint document sets."""

    documents = sorted(by_document)
    for index, left_document in enumerate(documents):
        left_values = set(by_document[left_document])
        for right_document in documents[index + 1 :]:
            right_values = set(by_document[right_document])
            if left_values & right_values:
                continue
            left_observation = by_document[left_document][sorted(left_values)[0]]
            right_observation = by_document[right_document][sorted(right_values)[0]]
            return (left_observation, right_observation)
    return None


def _is_atr_reference_value(value: object) -> bool:
    text = _normalized_text_value(value).casefold()
    collapsed = _proof_marker_key(text)
    ascii_collapsed = collapsed.replace("\u015f", "s").replace("\u0131", "i")
    return "atr" in collapsed or "dolasimbelgesi" in ascii_collapsed


def _is_independent_origin_proof_value(value: object) -> bool:
    marker = _proof_marker_key(_normalized_text_value(value))
    return marker in _INDEPENDENT_PRODUCT_ORIGIN_PROOF_MARKERS


def _proof_marker_key(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _normalize_party(value: object) -> str:
    return normalize_party_identity(value)


_NON_COMPARABLE_PARTY_SUPPORT_TYPES = {
    DocumentType.FREIGHT_INVOICE,
    DocumentType.SERVICE_INVOICE,
    DocumentType.CMR,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.BILL_OF_LADING,
    DocumentType.AIR_WAYBILL,
}
_COMMERCIAL_COUNTERPARTY_KEYS = {
    "party.seller",
    "party.buyer",
}


def _party_observation_is_non_comparable_support(observation: _FactObservation) -> bool:
    """Return whether a support document party fact should stay audit-only."""

    field_key = _canonical_field_key(observation.field_key)
    if field_key not in _COMMERCIAL_COUNTERPARTY_KEYS:
        return False
    return observation.source_document_type in _NON_COMPARABLE_PARTY_SUPPORT_TYPES


def _amount_snippet(label: str, amount: Decimal, *, unit: str = "") -> str:
    suffix = f" {unit}" if unit else ""
    return _short_excerpt(f"{label}={_format_decimal(amount)}{suffix}")


def _format_decimal(amount: Decimal) -> str:
    text = format(amount.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _text_snippet(observation: _FactObservation) -> str:
    document = observation.source_document or "bundle"
    value = _normalized_text_value(observation.value)
    if (
        isinstance(observation.value, dict)
        and _canonical_field_key(observation.field_key).startswith("party.")
    ):
        identifier_keys = {
            "identifier", "raw_identifier", "vat", "vat_number", "vkn",
            "eik", "tax_id", "tax_number", "registration_number",
            "company_number",
        }
        identifiers = [
            f"{key}={observation.value[key]}"
            for key in sorted(observation.value)
            if key.casefold() in identifier_keys and observation.value[key] not in (None, "")
        ]
        if identifiers:
            value = f"{value} ({'; '.join(identifiers)})"
    return _short_excerpt(f"{observation.field_key} from {document}: {value}")


def _short_excerpt(value: str, *, limit: int = 160) -> str:
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _line_id_from_key(field_key: str) -> str:
    match = re.search(r"goods[.\[]([^.\]]+)", field_key)
    return match.group(1) if match else ""


def _dedupe_observations(observations: list[_FactObservation]) -> list[_FactObservation]:
    deduped: list[_FactObservation] = []
    seen: set[tuple[str, object, str, tuple[int, ...], str]] = set()
    for observation in observations:
        key = (
            observation.field_key,
            repr(observation.value),
            observation.source_document,
            observation.page_range,
            observation.line_id,
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(observation)
    return deduped


def _ordered_unique(values: Iterable[object]) -> list[str]:
    deduped: list[str] = []
    for value in values:
        text = str(value)
        if text and text not in deduped:
            deduped.append(text)
    return deduped
