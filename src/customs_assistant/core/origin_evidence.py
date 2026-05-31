"""Shared helpers for canonical origin evidence facts."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from customs_assistant.core.models import OriginRequest


_NON_MANIPULATION_MARKERS: tuple[str, ...] = (
    "non-manipulation",
    "non manipulation",
    "non_alteration",
    "non-alteration",
    "not altered",
    "customs control",
    "customs-control",
    "single transport",
    "through bill",
    "through transport",
)


def has_confirmed_transport_or_non_manipulation_evidence(request: OriginRequest) -> bool:
    """Return whether import transport requirements are evidenced.

    Args:
        request: Canonical origin request carrying direct-transport facts and
            optional structured evidence.

    Returns:
        ``True`` when direct transport is confirmed or a present non-alteration
        / non-manipulation evidence item is recorded.

    Raises:
        None.
    """

    if request.direct_transport is True:
        return True
    if request.evidence is None or request.evidence.direct_transport is None:
        return False

    evidence = request.evidence.direct_transport
    if evidence.status != "present":
        return False
    if evidence.evidence_type == "non_alteration":
        return True

    haystack = " ".join(
        value
        for value in (
            evidence.value,
            evidence.document_reference,
            evidence.notes,
        )
        if value
    ).casefold()
    return any(marker in haystack for marker in _NON_MANIPULATION_MARKERS)
