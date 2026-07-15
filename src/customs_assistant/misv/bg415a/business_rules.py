"""Deterministic, source-traceable business checks for BG415A drafts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from customs_assistant.misv.bg415a.models import Bg415ADraftDeclaration

LOCAL_POLICY_SOURCE: Final = "docs/misv_bg415a_limitations.md#versioned-conformance-evidence"
REQUIRED_BG415A_RULE_FAMILIES: Final = (
    "AUTHORIZATION",
    "CURRENCY",
    "CUSTOMS_OFFICE",
    "DOCUMENT_CODE",
    "GROSS_MASS",
    "GUARANTEE",
    "INVOICE_TOTAL",
    "NET_LE_GROSS",
    "NET_MASS",
    "PARTY_IDENTIFIER",
    "PROCEDURE_PREFERENCE",
    "SUPPLEMENTARY_UNIT",
    "TARIC_NTM_CURRENTNESS",
    "TOTAL_ITEMS",
    "TOTAL_PACKAGES",
)


class ConformanceStatus(StrEnum):
    """Outcome of one deterministic or unavailable conformance check."""

    PASSED = "passed"
    FAILED = "failed"
    NOT_CHECKED = "not_checked"


class RuleSeverity(StrEnum):
    """Effect of a failed or unavailable rule on draft approval."""

    BLOCKING = "blocking"
    REVIEW = "review"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class CodeListSnapshot(_Model):
    """Offline code-list evidence pinned to a version and retrieval window."""

    list_id: str
    version: str
    retrieved_at: datetime
    valid_until: datetime
    values: frozenset[str] = Field(default_factory=frozenset)
    source_reference: str
    availability: Literal["available", "unavailable"] = "available"
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @classmethod
    def build(cls, **values: object) -> CodeListSnapshot:
        """Build a snapshot with a digest over normalized metadata and values."""

        values["content_sha256"] = "0" * 64
        provisional = cls.model_validate(values)
        return cls.model_validate(provisional.model_copy(update={"content_sha256": _code_list_hash(provisional)}))

    @model_validator(mode="after")
    def validate_digest(self) -> CodeListSnapshot:
        if self.content_sha256 != "0" * 64 and self.content_sha256 != _code_list_hash(self):
            raise ValueError("code-list snapshot digest does not match content")
        return self


class BusinessRuleResult(_Model):
    """Stable result for one BG415A business rule."""

    rule_id: str
    status: ConformanceStatus
    severity: RuleSeverity
    field_path: str
    source_reference: str
    message: str
    reviewer_action: str
    affected_line_ids: tuple[str, ...] = ()
    evidence_version: str | None = None
    retrieval_timestamp: datetime | None = None


class EnrichmentSnapshotBinding(_Model):
    """Content-addressed enrichment input used by the report."""

    enrichment_id: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Bg415AConformanceReport(_Model):
    """PII-safe accounting of deterministic BG415A business-rule checks."""

    schema_version: Literal[
        "BG415A.conformance_report.v1", "BG415A.conformance_report.v2"
    ] = "BG415A.conformance_report.v2"
    misv_release_id: str
    release_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    declaration_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    xml_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rule_set_version: str
    rule_coverage_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    enrichment_snapshots: tuple[EnrichmentSnapshotBinding, ...] = ()
    results: tuple[BusinessRuleResult, ...]
    checked_count: int
    passed_count: int
    failed_count: int
    not_checked_count: int
    approval_blocked: bool
    can_submit: Literal[False] = False
    operator_notice: str = "Unsigned local review draft—not submitted/not accepted."

    @model_validator(mode="after")
    def validate_accounting(self) -> Bg415AConformanceReport:
        if (
            self.schema_version == "BG415A.conformance_report.v2"
            and self.rule_coverage_sha256 is None
        ):
            raise ValueError("v2 conformance reports require workbook coverage evidence")
        ids = [result.rule_id for result in self.results]
        if not ids or len(ids) != len(set(ids)) or ids != sorted(ids):
            raise ValueError("conformance results must be non-empty, unique, and sorted")
        passed = sum(result.status is ConformanceStatus.PASSED for result in self.results)
        failed = sum(result.status is ConformanceStatus.FAILED for result in self.results)
        unchecked = sum(result.status is ConformanceStatus.NOT_CHECKED for result in self.results)
        blocked = any(
            result.severity is RuleSeverity.BLOCKING
            and result.status in {ConformanceStatus.FAILED, ConformanceStatus.NOT_CHECKED}
            for result in self.results
        )
        if (
            self.checked_count != passed + failed
            or self.passed_count != passed
            or self.failed_count != failed
            or self.not_checked_count != unchecked
            or self.approval_blocked != blocked
        ):
            raise ValueError("conformance report accounting does not match results")
        return self


def evaluate_bg415a_business_rules(
    declaration: Bg415ADraftDeclaration,
    *,
    currency_codes: CodeListSnapshot | None,
    evaluated_at: datetime,
    expected_currency_list_id: str = "currency",
    expected_currency_version: str | None = None,
) -> tuple[BusinessRuleResult, ...]:
    """Evaluate the locally supported rules and fail closed for unavailable sources."""

    now = _utc(evaluated_at)
    items = declaration.goods_shipment.goods_items
    results = [
        _result(
            "BG415A.BR.TOTAL_ITEMS.001",
            len(items) == declaration.dechea.total_number_of_items,
            "DECHEA.total_number_of_items",
            f"{LOCAL_POLICY_SOURCE} clause LC-ITEM-COUNT-001",
            "Declared item count matches the goods shipment.",
        ),
        _result(
            "BG415A.BR.GROSS_MASS.001",
            sum((item.measures.gross_mass_kg for item in items), Decimal(0)) == declaration.dechea.total_gross_mass_kg,
            "DECHEA.total_gross_mass_kg",
            f"{LOCAL_POLICY_SOURCE} clause LC-GROSS-MASS-001",
            "Header gross mass equals the sum of item gross masses.",
            affected=tuple(item.line_id for item in items),
        ),
        _optional_total_result(
            rule_id="BG415A.BR.NET_MASS.001",
            header_value=declaration.dechea.total_net_mass_kg,
            component_values=tuple(item.measures.net_mass_kg for item in items),
            field_path="DECHEA.total_net_mass_kg",
            source=f"{LOCAL_POLICY_SOURCE} clause LC-NET-MASS-001",
            message="Header net mass equals the sum of item net masses.",
            affected=tuple(item.line_id for item in items),
        ),
        _optional_total_result(
            rule_id="BG415A.BR.TOTAL_PACKAGES.001",
            header_value=declaration.dechea.total_packages,
            component_values=tuple(package.number_of_packages for item in items for package in item.packages),
            field_path="DECHEA.total_packages",
            source=f"{LOCAL_POLICY_SOURCE} clause LC-PACKAGE-COUNT-001",
            message="Header package count equals the sum of item package counts.",
            affected=tuple(item.line_id for item in items),
        ),
        _result(
            "BG415A.BR.INVOICE_TOTAL.001",
            declaration.dechea.total_amount_invoiced is not None
            and sum((item.invoice_line.value for item in items), Decimal(0))
            == declaration.dechea.total_amount_invoiced,
            "DECHEA.total_amount_invoiced",
            f"{LOCAL_POLICY_SOURCE} clause LC-INVOICE-TOTAL-001",
            "Header invoice total equals the sum of item invoice values.",
            affected=tuple(item.line_id for item in items),
        ),
        _result(
            "BG415A.BR.NET_LE_GROSS.001",
            all(
                item.measures.net_mass_kg is None or item.measures.net_mass_kg <= item.measures.gross_mass_kg
                for item in items
            ),
            "GOODITEM.measures",
            f"{LOCAL_POLICY_SOURCE} clause LC-NET-GROSS-001",
            "Each item net mass does not exceed its gross mass.",
            affected=tuple(item.line_id for item in items),
        ),
        _currency_result(
            declaration,
            currency_codes,
            now,
            expected_list_id=expected_currency_list_id,
            expected_version=expected_currency_version,
        ),
    ]
    results.extend(_scope_results(declaration))
    return tuple(sorted(results, key=lambda result: result.rule_id))


def build_bg415a_conformance_report(
    *,
    misv_release_id: str,
    release_manifest_sha256: str,
    declaration_snapshot_sha256: str,
    xml_sha256: str,
    rule_set_version: str,
    rule_coverage_sha256_value: str,
    enrichment_snapshot_sha256: dict[str, str] | None = None,
    results: tuple[BusinessRuleResult, ...],
) -> Bg415AConformanceReport:
    """Build deterministic conformance accounting with a fail-closed approval gate."""

    passed = sum(result.status is ConformanceStatus.PASSED for result in results)
    failed = sum(result.status is ConformanceStatus.FAILED for result in results)
    unchecked = sum(result.status is ConformanceStatus.NOT_CHECKED for result in results)
    blocked = any(
        result.severity is RuleSeverity.BLOCKING
        and result.status in {ConformanceStatus.FAILED, ConformanceStatus.NOT_CHECKED}
        for result in results
    )
    return Bg415AConformanceReport(
        misv_release_id=misv_release_id,
        release_manifest_sha256=release_manifest_sha256,
        declaration_snapshot_sha256=declaration_snapshot_sha256,
        xml_sha256=xml_sha256,
        rule_set_version=rule_set_version,
        rule_coverage_sha256=rule_coverage_sha256_value,
        enrichment_snapshots=tuple(
            EnrichmentSnapshotBinding(enrichment_id=key, sha256=value)
            for key, value in sorted((enrichment_snapshot_sha256 or {}).items())
        ),
        results=tuple(sorted(results, key=lambda result: result.rule_id)),
        checked_count=passed + failed,
        passed_count=passed,
        failed_count=failed,
        not_checked_count=unchecked,
        approval_blocked=blocked,
    )


def _result(
    rule_id: str,
    passed: bool,
    field_path: str,
    source: str,
    message: str,
    *,
    affected: tuple[str, ...] = (),
) -> BusinessRuleResult:
    return BusinessRuleResult(
        rule_id=rule_id,
        status=ConformanceStatus.PASSED if passed else ConformanceStatus.FAILED,
        severity=RuleSeverity.BLOCKING,
        field_path=field_path,
        source_reference=source,
        message=message if passed else f"Failed: {message}",
        reviewer_action="No action required."
        if passed
        else "Correct the approved declaration snapshot and rerun conformance.",
        affected_line_ids=affected,
    )


def _optional_total_result(
    *,
    rule_id: str,
    header_value: Decimal | int | None,
    component_values: tuple[Decimal | int | None, ...],
    field_path: str,
    source: str,
    message: str,
    affected: tuple[str, ...],
) -> BusinessRuleResult:
    """Reconcile an optional header total without treating absent data as checked."""

    if header_value is None or any(value is None for value in component_values):
        return BusinessRuleResult(
            rule_id=rule_id,
            status=ConformanceStatus.NOT_CHECKED,
            severity=RuleSeverity.BLOCKING,
            field_path=field_path,
            source_reference=source,
            message=f"Not checked: {message} Required total components are missing.",
            reviewer_action=("Complete the approved declaration snapshot and rerun conformance."),
            affected_line_ids=affected,
        )
    return _result(
        rule_id,
        sum(component_values, Decimal(0)) == header_value,
        field_path,
        source,
        message,
        affected=affected,
    )


def _currency_result(
    declaration: Bg415ADraftDeclaration,
    codes: CodeListSnapshot | None,
    now: datetime,
    *,
    expected_list_id: str,
    expected_version: str | None,
) -> BusinessRuleResult:
    unavailable = codes is None or codes.availability == "unavailable"
    invalid_pin = codes is not None and (
        codes.list_id != expected_list_id
        or (expected_version is not None and codes.version != expected_version)
        or _utc(codes.retrieved_at) > now
        or _utc(codes.valid_until) < now
    )
    if unavailable or invalid_pin:
        return BusinessRuleResult(
            rule_id="BG415A.BR.CURRENCY.001",
            status=ConformanceStatus.NOT_CHECKED,
            severity=RuleSeverity.BLOCKING,
            field_path="DECHEA.invoice_currency",
            source_reference=codes.source_reference if codes else "Authoritative currency code list unavailable",
            message="Currency membership was not checked against a current pinned code list.",
            reviewer_action="Load an approved current code-list snapshot and rerun conformance.",
            evidence_version=codes.version if codes else None,
            retrieval_timestamp=codes.retrieved_at if codes else None,
        )
    assert codes is not None
    currencies = {
        declaration.dechea.invoice_currency,
        *(item.invoice_line.currency for item in declaration.goods_shipment.goods_items),
    }
    return BusinessRuleResult(
        rule_id="BG415A.BR.CURRENCY.001",
        status=ConformanceStatus.PASSED if currencies <= codes.values else ConformanceStatus.FAILED,
        severity=RuleSeverity.BLOCKING,
        field_path="DECHEA.invoice_currency",
        source_reference=codes.source_reference,
        message="All declaration currencies exist in the pinned code list."
        if currencies <= codes.values
        else "One or more declaration currencies are absent from the pinned code list.",
        reviewer_action="No action required."
        if currencies <= codes.values
        else "Correct the currency or update the approved code-list snapshot.",
        evidence_version=codes.version,
        retrieval_timestamp=codes.retrieved_at,
    )


def _scope_results(declaration: Bg415ADraftDeclaration) -> list[BusinessRuleResult]:
    del declaration  # Scope inventory is blocking until authoritative sources are implemented.
    areas = (
        (
            "SUPPLEMENTARY_UNIT",
            "supplementary-unit applicability requires an authoritative TARIC measure",
        ),
        (
            "DOCUMENT_CODE",
            "document-code conditions require the authoritative workbook and current TARIC/NTM",
        ),
        (
            "PROCEDURE_PREFERENCE",
            "procedure/preference combinations require the authoritative workbook",
        ),
        ("GUARANTEE", "guarantee applicability is not implemented"),
        (
            "AUTHORIZATION",
            "authorization applicability is deferred",
        ),
        (
            "TARIC_NTM_CURRENTNESS",
            "current TARIC/NTM enrichment is required",
        ),
        (
            "PARTY_IDENTIFIER",
            "party identifier formats and role requirements need approved national rules and code lists",
        ),
        (
            "CUSTOMS_OFFICE",
            "customs-office validity needs an approved current national office code list",
        ),
    )
    return [
        BusinessRuleResult(
            rule_id=f"BG415A.BR.{name}.001",
            status=ConformanceStatus.NOT_CHECKED,
            severity=RuleSeverity.BLOCKING,
            field_path="draft_scope",
            source_reference="Authoritative MISV workbook/TARIC/NTM source not stored in repository",
            message=message,
            reviewer_action="Provide approved, version-pinned source evidence and implement the cited rule before promotion.",
        )
        for name, message in areas
    ]


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _code_list_hash(snapshot: CodeListSnapshot) -> str:
    payload = snapshot.model_dump(mode="json", exclude={"content_sha256"})
    payload["values"] = sorted(snapshot.values)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()
