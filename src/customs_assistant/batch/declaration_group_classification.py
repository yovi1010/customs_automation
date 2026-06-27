"""Group-level declaration classification approval helpers."""

from __future__ import annotations

from collections.abc import Sequence

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationWorkbench,
    approve_declaration_classification,
)
from customs_assistant.batch.declaration_line_grouping import DeclarationLineReviewGroup


def approve_declaration_group_candidate(
    group: DeclarationLineReviewGroup,
    classification_workbenches: Sequence[DeclarationClassificationWorkbench],
    *,
    selected_taric_code: str,
    reviewer: str,
    notes: str = "",
) -> list[DeclarationClassificationWorkbench]:
    """Approve a group candidate by delegating to line-level approval.

    Args:
        group: Declaration line review group whose member lines are approved.
        classification_workbenches: Workbenches for the batch or group.
        selected_taric_code: Reviewer-selected group candidate TARIC code.
        reviewer: Reviewer identity or role label.
        notes: Optional reviewer notes copied to each member approval.

    Returns:
        Workbenches in the same order as supplied, with group member
        workbenches replaced by their delegated approval results.

    Raises:
        ValueError: If any group member has no workbench, or if the selected
            code is rejected by existing line-level candidate validation.
    """

    member_line_ids = set(group.line_ids)
    workbench_line_ids = {workbench.line_id for workbench in classification_workbenches}
    missing_line_ids = [
        line_id
        for line_id in group.line_ids
        if line_id not in workbench_line_ids
    ]
    if missing_line_ids:
        raise ValueError(
            "group member workbenches are missing for line IDs: "
            + ", ".join(missing_line_ids)
        )

    updated_workbenches: list[DeclarationClassificationWorkbench] = []
    for workbench in classification_workbenches:
        if workbench.line_id not in member_line_ids:
            updated_workbenches.append(workbench)
            continue
        updated_workbenches.append(
            approve_declaration_classification(
                workbench,
                selected_taric_code=selected_taric_code,
                reviewer=reviewer,
                notes=notes,
            )
        )
    return updated_workbenches
