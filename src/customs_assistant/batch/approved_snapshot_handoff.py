"""Fail-closed handoff from an approved extraction snapshot to declaration work."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.batch.declaration_lines import (
    DeclarationLineNormalizationResult,  # noqa: TC001 - Pydantic resolves this contract.
    NormalizedDeclarationLine,  # noqa: TC001 - Pydantic resolves this contract.
)
from customs_assistant.batch.document_intelligence.entity_graph import LinkDecision
from customs_assistant.batch.line_set_integrity import (
    LineSetStage,
    apply_reviewed_rows_to_normalized_lines,
    line_set_snapshot_from_reviewed_rows,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.document_intelligence.review_commands import PacketReviewCommandLog
    from customs_assistant.batch.document_intelligence.snapshots import PacketSnapshotLedger
    from customs_assistant.batch.line_set_integrity import LineSetChangeEvent


HandoffStatus = Literal["ready", "needs_review", "blocked", "not_checked"]
_DOWNSTREAM_LINK_USES = frozenset(
    {"classification", "origin", "valuation", "transport", "movement", "taric_ntm", "duty"}
)


class _HandoffCommon(TypedDict):
    algorithm_version: str
    snapshot_id: str
    snapshot_sha256: str
    approval_id: str | None
    schema_versions: dict[str, str]


class _HandoffModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ApprovedHandoffIssue(_HandoffModel):
    """One stable, actionable reason why approved work cannot continue."""

    issue_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    reviewer_action: str = Field(min_length=1)


class ApprovedLineLineage(_HandoffModel):
    """Approved source authority retained on one normalized declaration line."""

    source_line_id: str = Field(min_length=1)
    normalized_line_id: str = Field(min_length=1)
    observation_ids: tuple[str, ...] = ()
    review_command_ids: tuple[str, ...] = ()


class HandoffDomainStates(_HandoffModel):
    """Explicit downstream state before and after domain execution."""

    declaration_lines: HandoffStatus = "not_checked"
    classification: HandoffStatus = "not_checked"
    origin: HandoffStatus = "not_checked"
    valuation: HandoffStatus = "not_checked"
    taric_ntm: HandoffStatus = "not_checked"
    duty: HandoffStatus = "not_checked"
    draft_export: HandoffStatus = "not_checked"


class ApprovedExtractionSnapshotHandoff(_HandoffModel):
    """Content-bound input contract for every downstream customs domain."""

    schema_version: Literal["approved_extraction_snapshot_handoff.v1"] = "approved_extraction_snapshot_handoff.v1"
    algorithm_version: str = "approved_snapshot_handoff.v1"
    status: HandoffStatus
    snapshot_id: str
    snapshot_sha256: str
    approval_id: str | None = None
    line_set_sha256: str | None = None
    approved_row_ids: tuple[str, ...] = ()
    approved_link_ids: tuple[str, ...] = ()
    observation_ids: tuple[str, ...] = ()
    review_command_ids: tuple[str, ...] = ()
    extraction_run_ids: tuple[str, ...] = ()
    prompt_versions: tuple[str, ...] = ()
    extractor_versions: tuple[str, ...] = ()
    evaluator_versions: tuple[str, ...] = ()
    schema_versions: dict[str, str] = Field(default_factory=dict)
    normalized_lines: tuple[NormalizedDeclarationLine, ...] = ()
    line_lineage: tuple[ApprovedLineLineage, ...] = ()
    issues: tuple[ApprovedHandoffIssue, ...] = ()
    domain_states: HandoffDomainStates = Field(default_factory=HandoffDomainStates)


class ApprovedSnapshotHandoffBlockedError(RuntimeError):
    """Raised before domain calls when approved extraction input is unavailable."""

    def __init__(self, handoff: ApprovedExtractionSnapshotHandoff) -> None:
        issue = handoff.issues[0]
        super().__init__(issue.reason)
        self.handoff = handoff


def build_approved_extraction_snapshot_handoff(
    *,
    ledger: PacketSnapshotLedger,
    normalization: DeclarationLineNormalizationResult,
    bundle: DocumentBundle,
    command_log: PacketReviewCommandLog | None = None,
    change_events: Sequence[LineSetChangeEvent] = (),
    enabled: bool = True,
    algorithm_version: str = "approved_snapshot_handoff.v1",
) -> ApprovedExtractionSnapshotHandoff:
    """Build declaration lines exclusively from the current approved row set."""

    snapshot = ledger.current_snapshot
    approval = ledger.active_approval
    common: _HandoffCommon = {
        "algorithm_version": algorithm_version,
        "snapshot_id": snapshot.snapshot_id,
        "snapshot_sha256": snapshot.content_sha256,
        "approval_id": approval.approval_id if approval is not None else None,
        "schema_versions": dict(sorted(snapshot.schema_versions.items())),
    }
    if not enabled:
        return _blocked(
            **common,
            issue_id="approved_handoff.disabled",
            reason="The approved extraction handoff version is disabled.",
            action="Enable the approved handoff version and resume this packet; do not use raw candidates.",
        )
    if approval is None:
        return _needs_review(
            **common,
            issue_id="approved_handoff.snapshot_not_approved",
            reason="The current reviewed packet snapshot is not approved.",
            action="Review and approve the current snapshot before running customs decisions.",
        )
    if not snapshot.reviewed_rows:
        return _blocked(
            **common,
            issue_id="approved_handoff.no_approved_rows",
            reason="The approved snapshot contains no reviewed goods rows.",
            action="Recover or add the invoice goods rows, review them, and approve a new snapshot.",
        )
    expected_line_set = line_set_snapshot_from_reviewed_rows(
        snapshot.reviewed_rows,
        stage=LineSetStage.REVIEW,
    )
    persisted_line_set = snapshot.line_set_snapshot
    if persisted_line_set is None or persisted_line_set.line_set_sha256 != expected_line_set.line_set_sha256:
        return _blocked(
            **common,
            issue_id="approved_handoff.stale_line_coverage",
            reason="The approved row set does not match its persisted line-set coverage hash.",
            action="Replay extraction coverage for the reviewed rows and approve the refreshed snapshot.",
        )
    if command_log is None and snapshot.command_log_position:
        return _blocked(
            **common,
            issue_id="approved_handoff.command_log_missing",
            reason="The review commands referenced by the approved snapshot are unavailable.",
            action="Restore the append-only review command log and retry the approved handoff.",
        )
    if command_log is not None and command_log.revision < snapshot.command_log_position:
        return _blocked(
            **common,
            issue_id="approved_handoff.command_log_stale",
            reason="The review command log is older than the approved snapshot.",
            action="Restore the command log through the approved snapshot revision and retry.",
        )

    from customs_assistant.batch.document_intelligence.review_state import effective_reviewed_rows

    rows = effective_reviewed_rows(snapshot, bundle)
    if not rows:
        return _blocked(
            **common,
            issue_id="approved_handoff.no_active_rows",
            reason="Document inclusion leaves no active reviewed goods rows.",
            action="Review the excluded sources or add attributable goods evidence.",
        )
    persisted_line_set = line_set_snapshot_from_reviewed_rows(rows, stage=LineSetStage.REVIEW)

    commands = () if command_log is None else command_log.commands[: snapshot.command_log_position]
    command_ids_by_row: dict[str, list[str]] = {row.line_id: [] for row in rows}
    for command in commands:
        referenced = {
            command.target_id,
            *command.affected_ids,
            *command.related_target_ids,
            *(row.line_id for row in command.goods_rows),
        }
        if command.goods_row is not None:
            referenced.add(command.goods_row.line_id)
        for row_id in referenced & set(command_ids_by_row):
            command_ids_by_row[row_id].append(command.command_id)

    raw_by_source: dict[str, list[NormalizedDeclarationLine]] = {}
    for line in normalization.lines:
        raw_by_source.setdefault(line.source_line_id, []).append(line)
    ambiguous = sorted(row_id for row_id in command_ids_by_row if len(raw_by_source.get(row_id, ())) > 1)
    if ambiguous:
        return _blocked(
            **common,
            issue_id="approved_handoff.ambiguous_row_lineage",
            reason="An approved row maps to more than one normalized source line.",
            action="Resolve the duplicate row lineage and approve a refreshed line set.",
        )
    approved_base_lines = [
        raw_by_source[row.line_id][0] for row in rows if raw_by_source.get(row.line_id)
    ]
    lines = apply_reviewed_rows_to_normalized_lines(
        approved_base_lines,
        rows,
        change_events=change_events,
    )
    if len(lines) != len(rows) or {line.source_line_id for line in lines} != set(command_ids_by_row):
        return _blocked(
            **common,
            issue_id="approved_handoff.row_lineage_incomplete",
            reason="Not every approved row produced exactly one declaration line.",
            action="Repair the reviewed-row lineage and approve a refreshed line set.",
        )

    rows_by_id = {row.line_id: row for row in rows}
    bound_lines: list[NormalizedDeclarationLine] = []
    lineage: list[ApprovedLineLineage] = []
    for line in lines:
        row = rows_by_id[line.source_line_id]
        command_ids = tuple(dict.fromkeys(command_ids_by_row[row.line_id]))
        updated = line.model_copy(
            update={
                "source_observation_ids": row.observation_ids,
                "review_command_ids": command_ids,
                "approved_snapshot_id": snapshot.snapshot_id,
                "approved_snapshot_sha256": snapshot.content_sha256,
                "approved_line_set_sha256": persisted_line_set.line_set_sha256,
            },
            deep=True,
        )
        bound_lines.append(updated)
        lineage.append(
            ApprovedLineLineage(
                source_line_id=row.line_id,
                normalized_line_id=updated.line_id,
                observation_ids=row.observation_ids,
                review_command_ids=command_ids,
            )
        )

    approved_links = tuple(
        sorted(
            link.link_id
            for link in snapshot.reviewed_links
            if link.decision is LinkDecision.APPROVED
            and _DOWNSTREAM_LINK_USES.intersection(link.usable_for)
        )
    )
    traces = bundle.extraction_run_traces
    evaluator_version = bundle.invoice_line_extraction.coverage.evaluator_version
    extractor_profile_version = bundle.invoice_line_extraction.extractor_profile_version
    return ApprovedExtractionSnapshotHandoff(
        **common,
        status="ready",
        line_set_sha256=persisted_line_set.line_set_sha256,
        approved_row_ids=tuple(row.line_id for row in rows),
        approved_link_ids=approved_links,
        observation_ids=tuple(sorted({item for row in rows for item in row.observation_ids})),
        review_command_ids=tuple(command.command_id for command in commands),
        extraction_run_ids=tuple(trace.run_id for trace in traces),
        prompt_versions=tuple(sorted({trace.prompt_version for trace in traces})),
        extractor_versions=tuple(
            sorted(
                {
                    *(trace.extractor_version for trace in traces),
                    *([extractor_profile_version] if extractor_profile_version else []),
                }
            )
        ),
        evaluator_versions=((evaluator_version,) if evaluator_version else ()),
        normalized_lines=tuple(bound_lines),
        line_lineage=tuple(lineage),
        domain_states=HandoffDomainStates(declaration_lines="ready"),
    )


def _blocked(
    *,
    algorithm_version: str,
    snapshot_id: str,
    snapshot_sha256: str,
    approval_id: str | None,
    schema_versions: dict[str, str],
    issue_id: str,
    reason: str,
    action: str,
) -> ApprovedExtractionSnapshotHandoff:
    return ApprovedExtractionSnapshotHandoff(
        algorithm_version=algorithm_version,
        status="blocked",
        snapshot_id=snapshot_id,
        snapshot_sha256=snapshot_sha256,
        approval_id=approval_id,
        schema_versions=schema_versions,
        issues=(ApprovedHandoffIssue(issue_id=issue_id, reason=reason, reviewer_action=action),),
        domain_states=HandoffDomainStates(
            declaration_lines="blocked",
            classification="blocked",
            origin="blocked",
            valuation="blocked",
            taric_ntm="blocked",
            duty="blocked",
            draft_export="blocked",
        ),
    )


def _needs_review(
    *,
    algorithm_version: str,
    snapshot_id: str,
    snapshot_sha256: str,
    approval_id: str | None,
    schema_versions: dict[str, str],
    issue_id: str,
    reason: str,
    action: str,
) -> ApprovedExtractionSnapshotHandoff:
    """Return an explicit review gate without claiming any domain was checked."""

    return ApprovedExtractionSnapshotHandoff(
        algorithm_version=algorithm_version,
        status="needs_review",
        snapshot_id=snapshot_id,
        snapshot_sha256=snapshot_sha256,
        approval_id=approval_id,
        schema_versions=schema_versions,
        issues=(
            ApprovedHandoffIssue(
                issue_id=issue_id,
                reason=reason,
                reviewer_action=action,
            ),
        ),
        domain_states=HandoffDomainStates(),
    )


def requires_approved_extraction_handoff(
    ledger: PacketSnapshotLedger | None,
) -> bool:
    """Return whether a current packet snapshot belongs to the review-gated path."""

    if ledger is None or not ledger.snapshots:
        return False
    if ledger.active_approval is not None:
        return True
    versions = ledger.current_snapshot.schema_versions
    return "schema_extraction_result" in versions
