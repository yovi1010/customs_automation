"""Typed contract for Document AI golden packet fixtures."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

SourceSafety: TypeAlias = Literal["synthetic", "approved_anonymized", "local_private"]
PacketScenario: TypeAlias = Literal["ready", "needs_review", "blocked", "not_checked"]
ExpectedScalar: TypeAlias = str | int | float | None


class _ContractModel(BaseModel):
    """Base model for strict fixture contracts."""

    model_config = ConfigDict(extra="forbid")


class ExpectedDocument(_ContractModel):
    """Expected document classification and workflow role for a packet file.

    Args:
        document_id: Stable logical document identifier within the packet.
        filename: Safe synthetic, anonymized, or local-private filename.
        expected_document_type: Expected document family label.
        expected_role: Expected downstream document role.
        page_range: One-based logical pages covered by the document.
        primary_invoice: Whether this document should be the primary invoice.
    """

    document_id: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    expected_document_type: str = Field(min_length=1)
    expected_role: str = Field(min_length=1)
    page_range: list[PositiveInt] = Field(min_length=1)
    primary_invoice: bool = False


class ExpectedField(_ContractModel):
    """Expected extracted fact with optional source provenance.

    Args:
        field_key: Stable canonical field key.
        expected_value: Expected value or explicit null when missing is expected.
        currency: Monetary currency for value fields, when relevant.
        tolerance: Numeric comparison tolerance for downstream diff tests.
        source_document_id: Document expected to support the field.
        source_pages: One-based source pages expected to support the field.
        required: Whether downstream packet review should require the field.
    """

    field_key: str = Field(min_length=1)
    expected_value: ExpectedScalar
    currency: str | None = None
    tolerance: str | int | float | None = None
    source_document_id: str | None = None
    source_pages: list[PositiveInt] = Field(default_factory=list)
    required: bool = True


class ExpectedDeclarationLine(_ContractModel):
    """Expected declaration-line outcome for a normalized goods line.

    Args:
        line_id: Stable declaration line identifier.
        source_line_id: Optional source goods-row identifier.
        description_contains: Terms expected in the normalized description.
        expected_taric: Expected TARIC/CN code or explicit null.
        expected_origin: Expected origin country or explicit null.
        expected_customs_value: Expected customs value or explicit null.
        expected_currency: Expected value currency or explicit null.
        expected_duty_treatment: Expected duty treatment or explicit null.
        expected_source_document_type: Source document type for this line.
        expected_source_document_role: Source document role for this line.
        source_document_id: Document expected to support the line.
        source_pages: One-based source pages expected to support the line.
        expected_group_id: Optional expected tariff-group identifier.
        review_status: Expected review status for the line.
    """

    REQUIRED_EXPECTATION_KEYS: ClassVar[tuple[str, ...]] = (
        "expected_taric",
        "expected_origin",
        "expected_customs_value",
        "expected_currency",
        "expected_duty_treatment",
        "expected_source_document_type",
        "expected_source_document_role",
    )

    line_id: str = Field(min_length=1)
    source_line_id: str | None = None
    description_contains: list[str] = Field(default_factory=list)
    expected_taric: str | None
    expected_origin: str | None
    expected_customs_value: ExpectedScalar
    expected_currency: str | None
    expected_duty_treatment: str | None
    expected_source_document_type: str | None
    expected_source_document_role: str | None
    source_document_id: str | None = None
    source_pages: list[PositiveInt] = Field(default_factory=list)
    expected_group_id: str | None = None
    review_status: PacketScenario = "not_checked"

    @model_validator(mode="before")
    @classmethod
    def _require_explicit_expectation_keys(cls, data: object) -> object:
        """Require explicit expected declaration outputs, including nulls."""

        if not isinstance(data, dict):
            return data
        missing = [key for key in cls.REQUIRED_EXPECTATION_KEYS if key not in data]
        if missing:
            line_id = data.get("line_id", "<unknown>")
            missing_keys = ", ".join(missing)
            raise ValueError(
                f"declaration line {line_id} is missing required expectation keys: "
                f"{missing_keys}"
            )
        return data


class ExpectedPacketIssues(_ContractModel):
    """Issue IDs expected or forbidden for a packet review run.

    Args:
        expected_issue_ids: Stable issue IDs that should be produced.
        forbidden_issue_ids: Stable issue IDs that must not be produced.
    """

    expected_issue_ids: list[str] = Field(default_factory=list)
    forbidden_issue_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_issue_ids(self) -> ExpectedPacketIssues:
        """Reject duplicated or contradictory issue expectations."""

        duplicate_expected = _duplicates(self.expected_issue_ids)
        if duplicate_expected:
            raise ValueError(
                "duplicate expected issue IDs: " + ", ".join(duplicate_expected)
            )
        duplicate_forbidden = _duplicates(self.forbidden_issue_ids)
        if duplicate_forbidden:
            raise ValueError(
                "duplicate forbidden issue IDs: " + ", ".join(duplicate_forbidden)
            )
        overlap = sorted(set(self.expected_issue_ids) & set(self.forbidden_issue_ids))
        if overlap:
            raise ValueError(
                "issue IDs cannot be both expected and forbidden: " + ", ".join(overlap)
            )
        return self


class GoldenPacketContract(_ContractModel):
    """Golden customs packet fixture contract for Document AI regression tests.

    Args:
        packet_id: Stable packet fixture identifier.
        contract_version: Fixture contract version.
        source_safety: Fixture source safety category.
        scenario_class: Expected packet review scenario.
        review_focus: Stable labels describing the scenario focus.
        expected_documents: Expected document classifications and roles.
        expected_fields: Expected extracted fields and source provenance.
        expected_lines: Expected normalized declaration-line outcomes.
        expected_issues: Expected and forbidden packet issue IDs.
    """

    packet_id: str = Field(min_length=1)
    contract_version: str = Field(default="document_ai_packet_contract.v1")
    source_safety: SourceSafety
    scenario_class: PacketScenario
    review_focus: list[str] = Field(default_factory=list)
    expected_documents: list[ExpectedDocument] = Field(min_length=1)
    expected_fields: list[ExpectedField] = Field(default_factory=list)
    expected_lines: list[ExpectedDeclarationLine] = Field(min_length=1)
    expected_issues: ExpectedPacketIssues = Field(default_factory=ExpectedPacketIssues)

    @model_validator(mode="after")
    def _validate_packet_contract(self) -> GoldenPacketContract:
        """Reject unstable IDs and broken document references."""

        duplicate_document_ids = _duplicates(
            [document.document_id for document in self.expected_documents]
        )
        if duplicate_document_ids:
            raise ValueError(
                "duplicate expected document IDs: " + ", ".join(duplicate_document_ids)
            )

        duplicate_line_ids = _duplicates([line.line_id for line in self.expected_lines])
        if duplicate_line_ids:
            raise ValueError(
                "duplicate expected declaration line IDs: " + ", ".join(duplicate_line_ids)
            )

        document_ids = {document.document_id for document in self.expected_documents}
        unknown_field_refs = sorted(
            {
                field.source_document_id
                for field in self.expected_fields
                if field.source_document_id is not None
                and field.source_document_id not in document_ids
            }
        )
        if unknown_field_refs:
            raise ValueError(
                "expected fields reference unknown document IDs: "
                + ", ".join(unknown_field_refs)
            )

        unknown_line_refs = sorted(
            {
                line.source_document_id
                for line in self.expected_lines
                if line.source_document_id is not None
                and line.source_document_id not in document_ids
            }
        )
        if unknown_line_refs:
            raise ValueError(
                "expected declaration lines reference unknown document IDs: "
                + ", ".join(unknown_line_refs)
            )

        return self


def load_golden_packet_contract(path: str | Path) -> GoldenPacketContract:
    """Load and validate a golden packet contract JSON file.

    Args:
        path: Path to a packet contract JSON file.

    Returns:
        Validated golden packet contract.
    """

    contract_path = Path(path)
    return GoldenPacketContract.model_validate_json(
        contract_path.read_text(encoding="utf-8")
    )


def _duplicates(values: list[str]) -> list[str]:
    """Return duplicated values in first repeated occurrence order."""

    seen: set[str] = set()
    duplicates: list[str] = []
    for value in values:
        if value in seen and value not in duplicates:
            duplicates.append(value)
        seen.add(value)
    return duplicates
