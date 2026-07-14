"""Shared date-bound regulatory context for TARIC decisions."""

from __future__ import annotations

from datetime import date  # noqa: TC003
from typing import Literal

from pydantic import BaseModel, computed_field, field_validator

from customs_assistant.core.countries import normalize_country_code

TaricRegulatoryInput = Literal[
    "effective_date",
    "origin_country",
    "destination_country",
    "customs_procedure",
    "preference",
]
TaricDiscoveryInput = Literal[
    "effective_date",
    "origin_country",
    "destination_country",
]
TaricApplicabilityInput = Literal[
    "customs_procedure",
    "preference",
]


class TaricRegulatoryContext(BaseModel):
    """Date-bound legal context required before TARIC measures are evaluated.

    Optional field types allow incomplete packets to persist a reviewable
    context. ``is_complete`` must be true before an external TARIC lookup is
    treated as checked.
    """

    effective_date: date | None = None
    origin_country: str | None = None
    destination_country: str | None = None
    customs_procedure: str | None = None
    preference: str | None = None

    @field_validator("origin_country", "destination_country", mode="before")
    @classmethod
    def normalize_country(cls, value: object) -> str | None:
        """Normalize supplied country text to an ISO alpha-2 code when possible."""

        text = str(value or "").strip()
        if not text:
            return None
        return normalize_country_code(text) or text.upper()

    @field_validator("customs_procedure", "preference", mode="before")
    @classmethod
    def normalize_text(cls, value: object) -> str | None:
        """Strip blank regulatory inputs without inventing legal defaults."""

        text = str(value or "").strip()
        return text or None

    def missing_required_inputs(self) -> list[TaricRegulatoryInput]:
        """Return missing inputs in stable reviewer order."""

        return [*self.missing_discovery_inputs(), *self.missing_applicability_inputs()]

    def missing_discovery_inputs(self) -> list[TaricDiscoveryInput]:
        """Return inputs required to retrieve the dated measure set."""

        values: dict[TaricDiscoveryInput, object | None] = {
            "effective_date": self.effective_date,
            "origin_country": self.origin_country,
            "destination_country": self.destination_country,
        }
        return [key for key, value in values.items() if value is None]

    def missing_applicability_inputs(self) -> list[TaricApplicabilityInput]:
        """Return declaration inputs required to select an applicable measure."""

        values: dict[TaricApplicabilityInput, object | None] = {
            "customs_procedure": self.customs_procedure,
            "preference": self.preference,
        }
        return [key for key, value in values.items() if value is None]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def discovery_is_complete(self) -> bool:
        """Return whether dated TARIC measure discovery may run."""

        return not self.missing_discovery_inputs()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def applicability_is_complete(self) -> bool:
        """Return whether measure applicability may be finalized."""

        return not self.missing_applicability_inputs()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_complete(self) -> bool:
        """Return whether the context is safe to send to a TARIC provider."""

        return not self.missing_required_inputs()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def audit_key(self) -> str:
        """Return a stable human-readable key for decision traces."""

        return "/".join(
            (
                self.effective_date.isoformat() if self.effective_date else "missing-date",
                self.origin_country or "missing-origin",
                self.destination_country or "missing-destination",
                self.customs_procedure or "missing-procedure",
                self.preference or "missing-preference",
            )
        )
