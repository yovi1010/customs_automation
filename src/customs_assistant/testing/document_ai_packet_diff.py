"""Deterministic diff harness for Document AI golden packet contracts."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Literal, TypeAlias

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

JsonScalar: TypeAlias = str | int | float | bool | None
PacketDiffArea: TypeAlias = Literal[
    "triage",
    "extraction",
    "line_normalization",
    "origin",
    "valuation",
    "classification",
    "review_issue",
    "export",
]


class _DiffModel(BaseModel):
    """Base model for strict packet-diff contracts."""

    model_config = ConfigDict(extra="forbid")


class _ActualModel(BaseModel):
    """Base model for normalized actual pipeline snapshots."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class ActualDocumentRecord(_ActualModel):
    """Actual document classification and role emitted by a pipeline run."""

    document_id: str = Field(default="", validation_alias=AliasChoices("document_id", "id", "segment_id"))
    filename: str = ""
    document_type: str = Field(default="", validation_alias=AliasChoices("document_type", "type"))
    role: str = Field(default="", validation_alias=AliasChoices("role", "document_role"))
    primary_invoice: bool = Field(
        default=False,
        validation_alias=AliasChoices("primary_invoice", "is_primary", "primary_goods_invoice"),
    )


class ActualFieldValue(_ActualModel):
    """Actual extracted material field value with optional provenance."""

    field_key: str = Field(validation_alias=AliasChoices("field_key", "key"))
    value: JsonScalar = None
    currency: str | None = None
    source_document_id: str | None = None
    source_pages: list[int] = Field(default_factory=list)


class ActualDeclarationLine(_ActualModel):
    """Actual normalized or synthesized declaration line outcome."""

    line_id: str = ""
    source_line_id: str | None = None
    description: str = Field(
        default="",
        validation_alias=AliasChoices("description", "product_identity_summary"),
    )
    taric: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "taric",
            "taric_code",
            "selected_taric_code",
            "hs_code",
            "commodity_code",
        ),
    )
    origin: str | None = Field(default=None, validation_alias=AliasChoices("origin", "origin_country"))
    customs_value: JsonScalar = Field(
        default=None,
        validation_alias=AliasChoices("customs_value", "customs_value_eur", "value", "invoice_value"),
    )
    currency: str | None = None
    duty_treatment: str | None = Field(
        default=None,
        validation_alias=AliasChoices("duty_treatment", "duty_treatment_basis"),
    )
    source_document_type: str | None = None
    source_document_role: str | None = None
    source_document_id: str | None = None
    source_pages: list[int] = Field(default_factory=list)
    group_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("group_id", "expected_group_id", "duplicate_group_id"),
    )


class ActualPacketResult(_ActualModel):
    """Normalized actual packet output accepted by the diff harness."""

    packet_id: str = ""
    documents: list[ActualDocumentRecord] = Field(default_factory=list)
    primary_invoice_document_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("primary_invoice_document_id", "primary_goods_document"),
    )
    fields: list[ActualFieldValue] = Field(default_factory=list)
    lines: list[ActualDeclarationLine] = Field(default_factory=list)
    issue_ids: list[str] = Field(default_factory=list)


class PacketDiffFailure(_DiffModel):
    """One deterministic packet-diff failure for JSON and human review.

    Args:
        area: Stage-like workflow area that produced the mismatch.
        code: Stable machine-readable failure code.
        message: Human-readable failure message.
        expected: Expected scalar value, when applicable.
        actual: Actual scalar value, when applicable.
        document_id: Expected document ID related to the failure.
        field_key: Expected field key related to the failure.
        line_id: Expected declaration line ID related to the failure.
        issue_id: Expected or forbidden review issue ID related to the failure.
    """

    area: PacketDiffArea
    code: str
    message: str
    expected: JsonScalar = None
    actual: JsonScalar = None
    document_id: str | None = None
    field_key: str | None = None
    line_id: str | None = None
    issue_id: str | None = None


class PacketDiffResult(_DiffModel):
    """Packet diff result that can be serialized as machine-readable JSON.

    Args:
        packet_id: Packet fixture identifier.
        passed: Whether no failures were detected.
        failures: Deterministic ordered failure records.
        warnings: Non-fatal notes produced while normalizing actual output.
        metric_summary: Stable counters for downstream quality snapshots.
    """

    packet_id: str
    passed: bool
    failures: list[PacketDiffFailure] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metric_summary: dict[str, int | float] = Field(default_factory=dict)

    def human_failure_messages(self) -> list[str]:
        """Return reviewer-friendly failure messages in deterministic order."""

        return [failure.message for failure in self.failures]


def compare_packet_to_contract(
    contract: object,
    actual: ActualPacketResult | Mapping[str, object] | object,
    *,
    customs_value_tolerance: str | int | float | Decimal = "0.01",
) -> PacketDiffResult:
    """Compare actual packet output against a golden packet contract.

    Args:
        contract: GoldenPacketContract-like object with expected documents,
            fields, declaration lines, and issue IDs.
        actual: Actual pipeline result, normalized snapshot, dict, or object
            containing document bundle, declaration facts, lines, and issues.
        customs_value_tolerance: Absolute tolerance used for declaration-line
            customs value comparisons when the line contract has no tolerance.

    Returns:
        PacketDiffResult with stable JSON fields and human-readable failures.
    """

    actual_result, warnings = normalize_actual_packet_result(actual)
    packet_id = _text(_read(contract, "packet_id")) or actual_result.packet_id
    failures: list[PacketDiffFailure] = []
    metrics: dict[str, int | float] = {}

    expected_documents = _as_sequence(_read(contract, "expected_documents"))
    _compare_documents(
        failures=failures,
        expected_documents=expected_documents,
        actual=actual_result,
    )
    metrics["documents_checked"] = len(expected_documents)

    expected_fields = _as_sequence(_read(contract, "expected_fields"))
    _compare_fields(
        failures=failures,
        expected_fields=expected_fields,
        actual=actual_result,
        contract=contract,
    )
    metrics["fields_checked"] = len(expected_fields)

    expected_lines = _as_sequence(_read(contract, "expected_lines"))
    _compare_lines(
        failures=failures,
        expected_lines=expected_lines,
        actual=actual_result,
        contract=contract,
        customs_value_tolerance=customs_value_tolerance,
    )
    metrics["lines_checked"] = len(expected_lines)

    expected_issues = _read(contract, "expected_issues")
    expected_issue_ids = _string_list(_read(expected_issues, "expected_issue_ids"))
    forbidden_issue_ids = _string_list(_read(expected_issues, "forbidden_issue_ids"))
    _compare_issue_ids(
        failures=failures,
        expected_issue_ids=expected_issue_ids,
        forbidden_issue_ids=forbidden_issue_ids,
        actual_issue_ids=actual_result.issue_ids,
    )
    metrics["expected_issues_checked"] = len(expected_issue_ids)
    metrics["forbidden_issues_checked"] = len(forbidden_issue_ids)
    _add_failure_metrics(metrics, failures)

    return PacketDiffResult(
        packet_id=packet_id,
        passed=not failures,
        failures=failures,
        warnings=warnings,
        metric_summary=metrics,
    )


def normalize_actual_packet_result(
    actual: ActualPacketResult | Mapping[str, object] | object,
) -> tuple[ActualPacketResult, list[str]]:
    """Normalize actual pipeline output into the packet-diff input shape.

    Args:
        actual: ActualPacketResult, dict-like snapshot, or domain object.

    Returns:
        A normalized ActualPacketResult and non-fatal normalization warnings.
    """

    if isinstance(actual, ActualPacketResult):
        return actual, []

    warnings: list[str] = []
    bundle = _first_present(_read(actual, "document_bundle"), actual if _has(actual, "documents") else None)
    validation_report = _read(actual, "validation_report") or _read(
        actual,
        "document_validation_report",
    )
    declaration_facts = _first_present(
        _read(actual, "declaration_facts"),
        _read(bundle, "declaration_facts"),
    )

    documents = _actual_documents(_first_present(_read(actual, "documents"), _read(bundle, "documents")))
    fields = _actual_fields(_first_present(_read(actual, "fields"), declaration_facts))
    lines = _actual_lines(
        _first_present(
            _read(actual, "lines"),
            _read(actual, "normalized_lines"),
            _read(actual, "processed_items"),
            _read(actual, "line_summaries"),
            _read(_read(actual, "decision_synthesis"), "line_summaries"),
        )
    )
    issue_ids = _actual_issue_ids(
        _first_present(
            _read(actual, "issue_ids"),
            _read(actual, "issues"),
            _read(actual, "validation_issues"),
            _read(actual, "review_issues"),
            _read(validation_report, "issues"),
        )
    )
    packet_id = _text(_first_present(_read(actual, "packet_id"), _read(actual, "bundle_id"), _read(bundle, "bundle_id")))
    primary_invoice = _text(
        _first_present(
            _read(actual, "primary_invoice_document_id"),
            _read(actual, "primary_goods_document"),
            _read(bundle, "primary_goods_document"),
        )
    )

    if not documents:
        warnings.append("No actual document records were available for packet diff.")
    if not fields:
        warnings.append("No actual material field values were available for packet diff.")
    if not lines:
        warnings.append("No actual declaration lines were available for packet diff.")

    return (
        ActualPacketResult(
            packet_id=packet_id,
            documents=documents,
            primary_invoice_document_id=primary_invoice or None,
            fields=fields,
            lines=lines,
            issue_ids=issue_ids,
        ),
        warnings,
    )


def _compare_documents(
    *,
    failures: list[PacketDiffFailure],
    expected_documents: list[object],
    actual: ActualPacketResult,
) -> None:
    actual_by_id = {document.document_id: document for document in actual.documents if document.document_id}
    actual_by_filename = {document.filename: document for document in actual.documents if document.filename}
    primary_refs = {
        ref
        for ref in [
            actual.primary_invoice_document_id,
            *[
                document.document_id or document.filename
                for document in actual.documents
                if document.primary_invoice
            ],
            *[document.filename for document in actual.documents if document.primary_invoice],
        ]
        if ref
    }

    for expected in expected_documents:
        document_id = _text(_read(expected, "document_id"))
        filename = _text(_read(expected, "filename"))
        actual_document = actual_by_id.get(document_id) or actual_by_filename.get(filename)
        if actual_document is None:
            _append_failure(
                failures,
                area="triage",
                code="document_missing",
                message=f"triage: expected document {document_id or filename} was not produced.",
                expected=document_id or filename,
                actual=None,
                document_id=document_id or None,
            )
            continue

        _compare_scalar(
            failures,
            area="triage",
            code="document_type_mismatch",
            message_prefix=f"triage: document {document_id or filename} type",
            expected=_read(expected, "expected_document_type"),
            actual=actual_document.document_type,
            document_id=document_id or None,
            matcher=_labels_match,
        )
        _compare_scalar(
            failures,
            area="triage",
            code="document_role_mismatch",
            message_prefix=f"triage: document {document_id or filename} role",
            expected=_read(expected, "expected_role"),
            actual=actual_document.role,
            document_id=document_id or None,
            matcher=_labels_match,
        )

        expected_primary = bool(_read(expected, "primary_invoice"))
        actual_primary = (
            actual_document.primary_invoice
            or bool(document_id and document_id in primary_refs)
            or bool(filename and filename in primary_refs)
        )
        if expected_primary != actual_primary:
            _append_failure(
                failures,
                area="triage",
                code="primary_invoice_mismatch",
                message=(
                    f"triage: document {document_id or filename} expected primary_invoice "
                    f"{expected_primary} but got {actual_primary}."
                ),
                expected=expected_primary,
                actual=actual_primary,
                document_id=document_id or None,
            )


def _compare_fields(
    *,
    failures: list[PacketDiffFailure],
    expected_fields: list[object],
    actual: ActualPacketResult,
    contract: object,
) -> None:
    actual_by_key = {field.field_key: field for field in actual.fields}
    for expected in expected_fields:
        field_key = _text(_read(expected, "field_key"))
        if not field_key:
            continue
        actual_field = actual_by_key.get(field_key)
        required = _read(expected, "required")
        expected_required = True if required is None else bool(required)
        if actual_field is None:
            if expected_required:
                _append_failure(
                    failures,
                    area="extraction",
                    code="field_missing",
                    message=f"extraction: expected field {field_key} was not produced.",
                    expected=_read(expected, "expected_value"),
                    actual=None,
                    field_key=field_key,
                )
            continue

        _compare_scalar(
            failures,
            area="extraction",
            code="field_value_mismatch",
            message_prefix=f"extraction: field {field_key}",
            expected=_read(expected, "expected_value"),
            actual=actual_field.value,
            field_key=field_key,
            tolerance=_read(expected, "tolerance"),
        )
        if _read(expected, "currency") is not None:
            _compare_scalar(
                failures,
                area="extraction",
                code="field_currency_mismatch",
                message_prefix=f"extraction: field {field_key} currency",
                expected=_read(expected, "currency"),
                actual=actual_field.currency,
                field_key=field_key,
                matcher=_currency_match,
            )
        expected_source_document = _text(_read(expected, "source_document_id"))
        if expected_source_document and not _document_ref_matches(
            expected_source_document,
            actual_field.source_document_id,
            contract,
        ):
            _append_failure(
                failures,
                area="extraction",
                code="field_source_document_mismatch",
                message=(
                    f"extraction: field {field_key} expected source document "
                    f"{expected_source_document} but got {actual_field.source_document_id or '<missing>'}."
                ),
                expected=expected_source_document,
                actual=actual_field.source_document_id,
                field_key=field_key,
            )


def _compare_lines(
    *,
    failures: list[PacketDiffFailure],
    expected_lines: list[object],
    actual: ActualPacketResult,
    contract: object,
    customs_value_tolerance: str | int | float | Decimal,
) -> None:
    actual_by_id = {line.line_id: line for line in actual.lines if line.line_id}
    matched_actual_ids: set[str] = set()
    expected_line_ids = {_text(_read(line, "line_id")) for line in expected_lines if _text(_read(line, "line_id"))}

    for expected in expected_lines:
        line_id = _text(_read(expected, "line_id"))
        actual_line = actual_by_id.get(line_id) if line_id else None
        if actual_line is None:
            actual_line = _find_line_by_description(expected, actual.lines, matched_actual_ids)
        if actual_line is None:
            _append_failure(
                failures,
                area="line_normalization",
                code="line_missing",
                message=f"line_normalization: expected declaration line {line_id or '<unidentified>'} was not produced.",
                expected=line_id or None,
                actual=None,
                line_id=line_id or None,
            )
            continue
        if actual_line.line_id:
            matched_actual_ids.add(actual_line.line_id)

        _compare_description_terms(failures, expected, actual_line)
        _compare_scalar(
            failures,
            area="classification",
            code="line_taric_mismatch",
            message_prefix=f"classification: line {line_id or actual_line.line_id} TARIC",
            expected=_read(expected, "expected_taric"),
            actual=actual_line.taric,
            line_id=line_id or actual_line.line_id or None,
            matcher=_code_match,
        )
        _compare_scalar(
            failures,
            area="origin",
            code="line_origin_mismatch",
            message_prefix=f"origin: line {line_id or actual_line.line_id} origin",
            expected=_read(expected, "expected_origin"),
            actual=actual_line.origin,
            line_id=line_id or actual_line.line_id or None,
            matcher=_origin_match,
        )
        _compare_scalar(
            failures,
            area="valuation",
            code="line_customs_value_mismatch",
            message_prefix=f"valuation: line {line_id or actual_line.line_id} customs value",
            expected=_read(expected, "expected_customs_value"),
            actual=actual_line.customs_value,
            line_id=line_id or actual_line.line_id or None,
            tolerance=customs_value_tolerance,
        )
        _compare_scalar(
            failures,
            area="valuation",
            code="line_currency_mismatch",
            message_prefix=f"valuation: line {line_id or actual_line.line_id} currency",
            expected=_read(expected, "expected_currency"),
            actual=actual_line.currency,
            line_id=line_id or actual_line.line_id or None,
            matcher=_currency_match,
        )
        _compare_scalar(
            failures,
            area="valuation",
            code="line_duty_treatment_mismatch",
            message_prefix=f"valuation: line {line_id or actual_line.line_id} duty treatment",
            expected=_read(expected, "expected_duty_treatment"),
            actual=actual_line.duty_treatment,
            line_id=line_id or actual_line.line_id or None,
            matcher=_labels_match,
        )
        _compare_scalar(
            failures,
            area="triage",
            code="line_source_document_type_mismatch",
            message_prefix=f"triage: line {line_id or actual_line.line_id} source document type",
            expected=_read(expected, "expected_source_document_type"),
            actual=actual_line.source_document_type,
            line_id=line_id or actual_line.line_id or None,
            matcher=_labels_match,
        )
        _compare_scalar(
            failures,
            area="triage",
            code="line_source_document_role_mismatch",
            message_prefix=f"triage: line {line_id or actual_line.line_id} source document role",
            expected=_read(expected, "expected_source_document_role"),
            actual=actual_line.source_document_role,
            line_id=line_id or actual_line.line_id or None,
            matcher=_labels_match,
        )
        _compare_scalar(
            failures,
            area="line_normalization",
            code="line_group_mismatch",
            message_prefix=f"line_normalization: line {line_id or actual_line.line_id} group",
            expected=_read(expected, "expected_group_id"),
            actual=actual_line.group_id,
            line_id=line_id or actual_line.line_id or None,
            matcher=_labels_match,
        )

        expected_source_document = _text(_read(expected, "source_document_id"))
        if expected_source_document and not _document_ref_matches(
            expected_source_document,
            actual_line.source_document_id,
            contract,
        ):
            _append_failure(
                failures,
                area="extraction",
                code="line_source_document_mismatch",
                message=(
                    f"extraction: line {line_id or actual_line.line_id} expected source document "
                    f"{expected_source_document} but got {actual_line.source_document_id or '<missing>'}."
                ),
                expected=expected_source_document,
                actual=actual_line.source_document_id,
                line_id=line_id or actual_line.line_id or None,
            )

    if expected_line_ids:
        for actual_line in actual.lines:
            if actual_line.line_id and actual_line.line_id not in matched_actual_ids and actual_line.line_id not in expected_line_ids:
                _append_failure(
                    failures,
                    area="line_normalization",
                    code="unexpected_line",
                    message=f"line_normalization: unexpected declaration line {actual_line.line_id} was produced.",
                    expected=None,
                    actual=actual_line.line_id,
                    line_id=actual_line.line_id,
                )


def _compare_issue_ids(
    *,
    failures: list[PacketDiffFailure],
    expected_issue_ids: list[str],
    forbidden_issue_ids: list[str],
    actual_issue_ids: list[str],
) -> None:
    actual_issue_set = set(actual_issue_ids)
    for issue_id in expected_issue_ids:
        if issue_id not in actual_issue_set:
            _append_failure(
                failures,
                area="review_issue",
                code="expected_issue_missing",
                message=f"review_issue: expected issue {issue_id} was not produced.",
                expected=issue_id,
                actual=None,
                issue_id=issue_id,
            )
    for issue_id in forbidden_issue_ids:
        if issue_id in actual_issue_set:
            _append_failure(
                failures,
                area="review_issue",
                code="forbidden_issue_present",
                message=f"review_issue: forbidden issue {issue_id} was produced.",
                expected=None,
                actual=issue_id,
                issue_id=issue_id,
            )


def _compare_description_terms(
    failures: list[PacketDiffFailure],
    expected: object,
    actual_line: ActualDeclarationLine,
) -> None:
    line_id = _text(_read(expected, "line_id")) or actual_line.line_id
    description = _compact_text(actual_line.description)
    for term in _string_list(_read(expected, "description_contains")):
        if _compact_text(term) not in description:
            _append_failure(
                failures,
                area="line_normalization",
                code="line_description_missing_term",
                message=(
                    f"line_normalization: line {line_id} expected description "
                    f"to contain {term!r} but got {actual_line.description!r}."
                ),
                expected=term,
                actual=actual_line.description,
                line_id=line_id or None,
            )


def _compare_scalar(
    failures: list[PacketDiffFailure],
    *,
    area: PacketDiffArea,
    code: str,
    message_prefix: str,
    expected: object,
    actual: object,
    document_id: str | None = None,
    field_key: str | None = None,
    line_id: str | None = None,
    tolerance: object = None,
    matcher: object = None,
) -> None:
    if matcher is not None:
        matches = bool(matcher(expected, actual))
    else:
        matches = _values_match(expected, actual, tolerance=tolerance)
    if matches:
        return
    _append_failure(
        failures,
        area=area,
        code=code,
        message=(
            f"{message_prefix} expected {_display(expected)} "
            f"but got {_display(actual)}."
        ),
        expected=_json_scalar(expected),
        actual=_json_scalar(actual),
        document_id=document_id,
        field_key=field_key,
        line_id=line_id,
    )


def _append_failure(
    failures: list[PacketDiffFailure],
    *,
    area: PacketDiffArea,
    code: str,
    message: str,
    expected: object,
    actual: object,
    document_id: str | None = None,
    field_key: str | None = None,
    line_id: str | None = None,
    issue_id: str | None = None,
) -> None:
    failures.append(
        PacketDiffFailure(
            area=area,
            code=code,
            message=message,
            expected=_json_scalar(expected),
            actual=_json_scalar(actual),
            document_id=document_id,
            field_key=field_key,
            line_id=line_id,
            issue_id=issue_id,
        )
    )


def _add_failure_metrics(metrics: dict[str, int | float], failures: list[PacketDiffFailure]) -> None:
    metrics["failure_count"] = len(failures)
    for area in (
        "triage",
        "extraction",
        "line_normalization",
        "origin",
        "valuation",
        "classification",
        "review_issue",
        "export",
    ):
        metrics[f"{area}_failure_count"] = sum(1 for failure in failures if failure.area == area)


def _actual_documents(value: object) -> list[ActualDocumentRecord]:
    documents: list[ActualDocumentRecord] = []
    for record in _as_sequence(value):
        payload = {
            "document_id": _text(_first_present(_read(record, "document_id"), _read(record, "segment_id"))),
            "filename": _text(_read(record, "filename")),
            "document_type": _text(_read(record, "document_type")),
            "role": _text(_read(record, "role")),
            "primary_invoice": bool(
                _first_present(
                    _read(record, "primary_invoice"),
                    _read(record, "is_primary"),
                    False,
                )
            ),
        }
        documents.append(ActualDocumentRecord.model_validate(payload))
    return documents


def _actual_fields(value: object) -> list[ActualFieldValue]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        fields: list[ActualFieldValue] = []
        for key, item in value.items():
            if isinstance(item, Mapping):
                payload = {"field_key": str(key), **item}
            else:
                payload = {"field_key": str(key), "value": _json_scalar(item)}
            fields.append(ActualFieldValue.model_validate(payload))
        return fields

    all_facts = getattr(value, "all_facts", None)
    if callable(all_facts):
        return _actual_fields(all_facts())

    fields = []
    for item in _as_sequence(value):
        field_key = _text(_first_present(_read(item, "field_key"), _read(item, "key")))
        if not field_key:
            continue
        first_anchor = _first_sequence_item(_read(item, "anchors"))
        source_pages = _source_pages_from_anchors(_read(item, "anchors"))
        payload = {
            "field_key": field_key,
            "value": _json_scalar(_read(item, "value")),
            "currency": _text_or_none(_read(item, "currency")),
            "source_document_id": _text_or_none(
                _first_present(
                    _read(item, "source_document_id"),
                    _read(first_anchor, "source_document"),
                )
            ),
            "source_pages": source_pages,
        }
        fields.append(ActualFieldValue.model_validate(payload))
    return fields


def _actual_lines(value: object) -> list[ActualDeclarationLine]:
    lines: list[ActualDeclarationLine] = []
    for item in _as_sequence(value):
        first_reference = _first_sequence_item(_read(item, "document_references"))
        payload = {
            "line_id": _text(_read(item, "line_id")),
            "source_line_id": _text_or_none(_read(item, "source_line_id")),
            "description": _text(
                _first_present(
                    _read(item, "description"),
                    _read(item, "product_identity_summary"),
                )
            ),
            "taric": _text_or_none(
                _first_present(
                    _read(item, "taric"),
                    _read(item, "taric_code"),
                    _read(item, "selected_taric_code"),
                    _read(item, "hs_code"),
                    _read(item, "commodity_code"),
                )
            ),
            "origin": _text_or_none(
                _first_present(
                    _read(item, "origin"),
                    _read(item, "origin_country"),
                )
            ),
            "customs_value": _json_scalar(
                _first_present(
                    _read(item, "customs_value"),
                    _read(item, "customs_value_eur"),
                    _read(item, "value"),
                    _read(item, "invoice_value"),
                )
            ),
            "currency": _text_or_none(_read(item, "currency")),
            "duty_treatment": _text_or_none(
                _first_present(
                    _read(item, "duty_treatment"),
                    _read(item, "duty_treatment_basis"),
                )
            ),
            "source_document_type": _text_or_none(_read(item, "source_document_type")),
            "source_document_role": _text_or_none(_read(item, "source_document_role")),
            "source_document_id": _text_or_none(
                _first_present(
                    _read(item, "source_document_id"),
                    _read(first_reference, "source_document"),
                )
            ),
            "source_pages": _source_pages_from_references(_read(item, "document_references")),
            "group_id": _text_or_none(
                _first_present(
                    _read(item, "group_id"),
                    _read(item, "expected_group_id"),
                    _read(item, "duplicate_group_id"),
                )
            ),
        }
        lines.append(ActualDeclarationLine.model_validate(payload))
    return lines


def _actual_issue_ids(value: object) -> list[str]:
    issue_ids: list[str] = []
    for item in _as_sequence(value):
        issue_id = _text(item) if isinstance(item, str) else _text(_first_present(_read(item, "issue_id"), _read(item, "id")))
        if issue_id and issue_id not in issue_ids:
            issue_ids.append(issue_id)
    return issue_ids


def _find_line_by_description(
    expected: object,
    actual_lines: list[ActualDeclarationLine],
    matched_actual_ids: set[str],
) -> ActualDeclarationLine | None:
    terms = _string_list(_read(expected, "description_contains"))
    if not terms:
        return None
    for line in actual_lines:
        if line.line_id in matched_actual_ids:
            continue
        description = _compact_text(line.description)
        if all(_compact_text(term) in description for term in terms):
            return line
    return None


def _document_ref_matches(expected_document_id: str, actual_ref: object, contract: object) -> bool:
    actual = _text(actual_ref)
    if not actual:
        return False
    if actual == expected_document_id:
        return True
    for document in _as_sequence(_read(contract, "expected_documents")):
        if _text(_read(document, "document_id")) == expected_document_id:
            return actual == _text(_read(document, "filename"))
    return False


def _values_match(expected: object, actual: object, *, tolerance: object = None) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    expected_decimal = _decimal_or_none(expected)
    actual_decimal = _decimal_or_none(actual)
    if expected_decimal is not None and actual_decimal is not None:
        tolerance_decimal = _decimal_or_none(tolerance)
        if tolerance_decimal is not None:
            return abs(expected_decimal - actual_decimal) <= tolerance_decimal
        return expected_decimal == actual_decimal
    return _compact_text(expected) == _compact_text(actual)


def _labels_match(expected: object, actual: object) -> bool:
    return _compact_text(expected) == _compact_text(actual)


def _currency_match(expected: object, actual: object) -> bool:
    return _text(expected).upper() == _text(actual).upper()


def _origin_match(expected: object, actual: object) -> bool:
    return _text(expected).upper() == _text(actual).upper()


def _code_match(expected: object, actual: object) -> bool:
    expected_text = _text(expected)
    actual_text = _text(actual)
    expected_digits = _digits(expected_text)
    actual_digits = _digits(actual_text)
    if expected_digits or actual_digits:
        return expected_digits == actual_digits
    return _compact_text(expected_text) == _compact_text(actual_text)


def _decimal_or_none(value: object) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return None
    text = _text(value)
    if not text:
        return None
    cleaned = re.sub(r"[^0-9,.\-]", "", text)
    if not cleaned or cleaned in {"-", ".", ",", "-.", "-,"}:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        comma_tail = cleaned.rsplit(",", 1)[-1]
        cleaned = cleaned.replace(",", ".") if len(comma_tail) <= 2 else cleaned.replace(",", "")
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _read(source: object, key: str) -> object:
    if source is None:
        return None
    if isinstance(source, Mapping):
        return source.get(key)
    return getattr(source, key, None)


def _has(source: object, key: str) -> bool:
    if source is None:
        return False
    if isinstance(source, Mapping):
        return key in source
    return hasattr(source, key)


def _first_present(*values: object) -> object:
    for value in values:
        if value is not None:
            return value
    return None


def _as_sequence(value: object) -> list[object]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return list(value.values())
    if isinstance(value, Sequence):
        return list(value)
    return [value]


def _first_sequence_item(value: object) -> object:
    sequence = _as_sequence(value)
    return sequence[0] if sequence else None


def _string_list(value: object) -> list[str]:
    return [_text(item) for item in _as_sequence(value) if _text(item)]


def _source_pages_from_anchors(value: object) -> list[int]:
    pages: list[int] = []
    for anchor in _as_sequence(value):
        page_number = _int_or_none(_read(anchor, "page_number"))
        if page_number is not None and page_number not in pages:
            pages.append(page_number)
    return pages


def _source_pages_from_references(value: object) -> list[int]:
    pages: list[int] = []
    for reference in _as_sequence(value):
        page_number = _int_or_none(_read(reference, "page_number"))
        if page_number is not None and page_number not in pages:
            pages.append(page_number)
    return pages


def _int_or_none(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _json_scalar(value: object) -> JsonScalar:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return _json_scalar(value.value)
    return str(value)


def _text_or_none(value: object) -> str | None:
    text = _text(value)
    return text or None


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, Enum):
        return _text(value.value)
    return str(value).strip()


def _compact_text(value: object) -> str:
    return " ".join(_text(value).casefold().split())


def _digits(value: object) -> str:
    return "".join(character for character in _text(value) if character.isdigit())


def _display(value: object) -> str:
    text = _text(value)
    return text if text else "<missing>"
