"""Versioned packet-corpus contracts and deterministic quality evaluation.

This module is deliberately provider-free. Runtime workflow code may emit
``CorpusPrediction`` objects, but expected labels are loaded only by explicit
test/evaluation callers.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Readiness = Literal["ready", "needs_review", "blocked", "not_checked"]
Split = Literal["development", "held_out"]
MetricStatus = Literal["ready", "not_checked"]
SourcePattern = Literal["generic", "SET_5", "SET_8"]
DecisionStatus = Literal["confirmed", "needs_review", "blocked", "not_checked"]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceReference(_StrictModel):
    """Exact location supporting an expected observation."""

    document_id: str
    page: int = Field(ge=1)
    region_id: str | None = None


class CorpusDocument(_StrictModel):
    """One synthetic or approved-redacted logical document."""

    document_id: str
    source_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    document_type: str
    role: str
    language: str
    scan_quality: str
    page_range: list[int] = Field(min_length=1)


class ExpectedFact(_StrictModel):
    """Stable field-level expected observation with provenance."""

    fact_id: str
    field_key: str
    value: str
    source_refs: list[SourceReference] = Field(min_length=1)


class ExpectedRow(_StrictModel):
    """Stable invoice-row expectation."""

    row_id: str
    description: str
    amount: str | None = None
    currency: str | None = None
    source_refs: list[SourceReference] = Field(min_length=1)


class ExpectedLink(_StrictModel):
    """Stable cross-document relationship expectation."""

    link_id: str
    source_document_id: str
    target_document_id: str
    relationship: str


class ExpectedIssue(_StrictModel):
    """Stable review/blocker expectation."""

    issue_id: str
    status: Readiness
    source_refs: list[SourceReference] = Field(min_length=1)


class ExpectedSegmentLabel(_StrictModel):
    """Expected page segment type and workflow role."""

    segment_id: str
    document_id: str
    page_range: list[int] = Field(min_length=1)
    document_type: str
    role: str
    source_refs: list[SourceReference] = Field(min_length=1)


class ExpectedValuationAdjustment(_StrictModel):
    """Expected customs-value addition or exclusion with exact money semantics."""

    adjustment_id: str
    treatment: Literal["addition", "exclusion"]
    amount: str
    currency: str
    source_refs: list[SourceReference] = Field(min_length=1)


class ExpectedEffectiveMeasure(_StrictModel):
    """Expected effective duty or regulatory measure for a declaration line."""

    measure_id: str
    measure_type: str
    duty_rate: str | None = None
    status: Literal["effective", "not_checked", "blocked"]
    source_refs: list[SourceReference] = Field(min_length=1)


class ExpectedSupplementaryUnit(_StrictModel):
    """Expected supplementary-unit decision, including non-applicability."""

    supplementary_unit_id: str
    unit_code: str | None = None
    quantity: str | None = None
    status: Literal["required", "not_required", "not_checked", "blocked"]
    source_refs: list[SourceReference] = Field(min_length=1)


class ExpectedDeclarationLineLabel(_StrictModel):
    """Expected source links and customs decisions for one declaration line."""

    line_id: str
    source_row_ids: list[str] = Field(min_length=1)
    group_id: str
    classification_code: str | None = None
    classification_status: DecisionStatus
    origin_country: str | None = None
    origin_status: DecisionStatus
    valuation_addition_ids: list[str] = Field(default_factory=list)
    valuation_exclusion_ids: list[str] = Field(default_factory=list)
    effective_measure_ids: list[str] = Field(default_factory=list)
    supplementary_unit_id: str
    source_refs: list[SourceReference] = Field(min_length=1)


class ExpectedTariffGroup(_StrictModel):
    """Expected grouping of declaration lines by tariff candidate."""

    group_id: str
    member_line_ids: list[str] = Field(min_length=1)
    candidate_code: str | None = None


class ExpectedDeclarationLabels(_StrictModel):
    """Declaration-grade labels spanning evidence through readiness."""

    segments: list[ExpectedSegmentLabel] = Field(min_length=1)
    lines: list[ExpectedDeclarationLineLabel] = Field(min_length=1)
    tariff_groups: list[ExpectedTariffGroup] = Field(min_length=1)
    valuation_adjustments: list[ExpectedValuationAdjustment]
    effective_measures: list[ExpectedEffectiveMeasure] = Field(min_length=1)
    supplementary_units: list[ExpectedSupplementaryUnit] = Field(min_length=1)
    readiness: Readiness

    @model_validator(mode="after")
    def validate_links(self) -> ExpectedDeclarationLabels:
        """Reject dangling line/group/adjustment/measure references."""

        line_ids = [line.line_id for line in self.lines]
        group_ids = [group.group_id for group in self.tariff_groups]
        adjustment_ids = [item.adjustment_id for item in self.valuation_adjustments]
        measure_ids = [measure.measure_id for measure in self.effective_measures]
        supplementary_ids = [unit.supplementary_unit_id for unit in self.supplementary_units]
        _require_unique(line_ids, "declaration line_id")
        _require_unique(group_ids, "tariff group_id")
        _require_unique(adjustment_ids, "valuation adjustment_id")
        _require_unique(measure_ids, "effective measure_id")
        _require_unique(supplementary_ids, "supplementary_unit_id")

        group_id_set = set(group_ids)
        addition_ids = {item.adjustment_id for item in self.valuation_adjustments if item.treatment == "addition"}
        exclusion_ids = {item.adjustment_id for item in self.valuation_adjustments if item.treatment == "exclusion"}
        measure_id_set = set(measure_ids)
        supplementary_id_set = set(supplementary_ids)
        if any(line.group_id not in group_id_set for line in self.lines):
            raise ValueError("declaration line references an unknown tariff group")
        if any(not set(line.valuation_addition_ids) <= addition_ids for line in self.lines):
            raise ValueError("declaration line references an unknown valuation addition")
        if any(not set(line.valuation_exclusion_ids) <= exclusion_ids for line in self.lines):
            raise ValueError("declaration line references an unknown valuation exclusion")
        if any(not set(line.effective_measure_ids) <= measure_id_set for line in self.lines):
            raise ValueError("declaration line references an unknown effective measure")
        if any(line.supplementary_unit_id not in supplementary_id_set for line in self.lines):
            raise ValueError("declaration line references an unknown supplementary unit")
        line_id_set = set(line_ids)
        if any(not set(group.member_line_ids) <= line_id_set for group in self.tariff_groups):
            raise ValueError("tariff group references an unknown declaration line")
        return self


class CorpusPacket(_StrictModel):
    """One independently measurable packet fixture."""

    packet_id: str
    split: Split
    source_pattern: SourcePattern = "generic"
    release_gate_required: bool = False
    packet_shape: str
    expected_readiness: Readiness
    documents: list[CorpusDocument] = Field(min_length=1)
    expected_facts: list[ExpectedFact]
    expected_rows: list[ExpectedRow]
    expected_links: list[ExpectedLink]
    expected_issues: list[ExpectedIssue]
    declaration_labels: ExpectedDeclarationLabels | None = None

    @model_validator(mode="after")
    def validate_declaration_grade_labels(self) -> CorpusPacket:
        """Require complete declaration labels for audited SET_5/SET_8 patterns."""

        declaration_pattern = self.source_pattern in {"SET_5", "SET_8"}
        if declaration_pattern != (self.declaration_labels is not None):
            raise ValueError("SET_5/SET_8 source patterns require declaration_labels")
        if declaration_pattern and not self.release_gate_required:
            raise ValueError("declaration-grade packets must participate in the release gate")
        if self.declaration_labels is not None:
            if self.declaration_labels.readiness != self.expected_readiness:
                raise ValueError("declaration readiness must match packet readiness")
            row_ids = {row.row_id for row in self.expected_rows}
            if any(not set(line.source_row_ids) <= row_ids for line in self.declaration_labels.lines):
                raise ValueError("declaration line contains a dangling source row link")
        return self


class CorpusFixtureReference(_StrictModel):
    """Content-addressed synthetic fixture set loaded by evaluation callers."""

    relative_path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    privacy_classification: Literal["synthetic", "approved_anonymized"]


class CorpusPacketFixtureSet(_StrictModel):
    """External packet labels referenced by the root corpus manifest."""

    schema_version: Literal["packet_fixture_set.v1"]
    license: str
    privacy_classification: Literal["synthetic", "approved_anonymized"]
    packets: list[CorpusPacket] = Field(min_length=1)


class CorpusManifest(_StrictModel):
    """Top-level version, scope, safety, and expected-label contract."""

    schema_version: Literal["packet_corpus.v1"]
    corpus_version: str
    license: str
    privacy_classification: Literal["synthetic", "approved_anonymized", "mixed"]
    tier_1_document_families: list[str] = Field(min_length=1)
    supported_languages: list[str] = Field(min_length=1)
    scan_quality_bands: list[str] = Field(min_length=1)
    fixture_sets: list[CorpusFixtureReference] = Field(default_factory=list)
    packets: list[CorpusPacket] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_global_ids_and_references(self) -> CorpusManifest:
        """Reject ambiguous IDs, reused sources, and dangling provenance."""

        _require_unique(
            [reference.relative_path for reference in self.fixture_sets],
            "fixture relative_path",
        )
        _require_unique(
            [reference.sha256 for reference in self.fixture_sets],
            "fixture sha256",
        )
        _require_unique([packet.packet_id for packet in self.packets], "packet_id")
        documents = [document for packet in self.packets for document in packet.documents]
        _require_unique([document.document_id for document in documents], "document_id")
        _require_unique([document.source_hash for document in documents], "source_hash")
        _require_unique(
            [fact.fact_id for packet in self.packets for fact in packet.expected_facts],
            "fact_id",
        )
        _require_unique(
            [row.row_id for packet in self.packets for row in packet.expected_rows],
            "row_id",
        )
        _require_unique(
            [link.link_id for packet in self.packets for link in packet.expected_links],
            "link_id",
        )
        _require_unique(
            [issue.issue_id for packet in self.packets for issue in packet.expected_issues],
            "issue_id",
        )
        for packet in self.packets:
            document_ids = {document.document_id for document in packet.documents}
            document_pages = {document.document_id: set(document.page_range) for document in packet.documents}
            refs: list[SourceReference] = []
            for fact in packet.expected_facts:
                refs.extend(fact.source_refs)
            for row in packet.expected_rows:
                refs.extend(row.source_refs)
            for issue in packet.expected_issues:
                refs.extend(issue.source_refs)
            if packet.declaration_labels is not None:
                labels = packet.declaration_labels
                for segment in labels.segments:
                    refs.extend(segment.source_refs)
                    if segment.document_id not in document_ids:
                        raise ValueError(f"packet {packet.packet_id} contains a dangling segment document_id")
                    if not set(segment.page_range) <= document_pages[segment.document_id]:
                        raise ValueError(f"packet {packet.packet_id} segment pages are outside its document")
                for line in labels.lines:
                    refs.extend(line.source_refs)
                for adjustment in labels.valuation_adjustments:
                    refs.extend(adjustment.source_refs)
                for measure in labels.effective_measures:
                    refs.extend(measure.source_refs)
                for unit in labels.supplementary_units:
                    refs.extend(unit.source_refs)
            if any(ref.document_id not in document_ids for ref in refs):
                raise ValueError(f"packet {packet.packet_id} contains a dangling source_refs document_id")
            if any(
                ref.document_id in document_pages and ref.page not in document_pages[ref.document_id] for ref in refs
            ):
                raise ValueError(f"packet {packet.packet_id} contains a source_refs page outside its document")
            if any(
                link.source_document_id not in document_ids or link.target_document_id not in document_ids
                for link in packet.expected_links
            ):
                raise ValueError(f"packet {packet.packet_id} contains a dangling link")
        return self


class DeclarationLabelPrediction(_StrictModel):
    """Provider-independent declaration observations for exact comparison."""

    segment_roles: dict[str, tuple[str, str, tuple[int, ...]]]
    line_source_rows: dict[str, tuple[str, ...]]
    line_group_ids: dict[str, str]
    group_candidate_codes: dict[str, str | None]
    classification_codes: dict[str, str | None]
    classification_statuses: dict[str, DecisionStatus]
    origin_countries: dict[str, str | None]
    origin_statuses: dict[str, DecisionStatus]
    line_valuation_additions: dict[str, tuple[str, ...]]
    line_valuation_exclusions: dict[str, tuple[str, ...]]
    line_effective_measures: dict[str, tuple[str, ...]]
    line_supplementary_units: dict[str, str]
    valuation_adjustments: dict[str, tuple[str, str, str]]
    effective_measures: dict[str, tuple[str, str | None, str]]
    supplementary_units: dict[str, tuple[str | None, str | None, str]]
    readiness: Readiness

    @classmethod
    def from_expected(cls, labels: ExpectedDeclarationLabels) -> DeclarationLabelPrediction:
        """Create an exact declaration-label replay for evaluator tests."""

        return cls(
            segment_roles={
                item.segment_id: (
                    item.document_type,
                    item.role,
                    tuple(item.page_range),
                )
                for item in labels.segments
            },
            line_source_rows={item.line_id: tuple(item.source_row_ids) for item in labels.lines},
            line_group_ids={item.line_id: item.group_id for item in labels.lines},
            group_candidate_codes={item.group_id: item.candidate_code for item in labels.tariff_groups},
            classification_codes={item.line_id: item.classification_code for item in labels.lines},
            classification_statuses={item.line_id: item.classification_status for item in labels.lines},
            origin_countries={item.line_id: item.origin_country for item in labels.lines},
            origin_statuses={item.line_id: item.origin_status for item in labels.lines},
            line_valuation_additions={item.line_id: tuple(item.valuation_addition_ids) for item in labels.lines},
            line_valuation_exclusions={item.line_id: tuple(item.valuation_exclusion_ids) for item in labels.lines},
            line_effective_measures={item.line_id: tuple(item.effective_measure_ids) for item in labels.lines},
            line_supplementary_units={item.line_id: item.supplementary_unit_id for item in labels.lines},
            valuation_adjustments={
                item.adjustment_id: (item.treatment, item.amount, item.currency)
                for item in labels.valuation_adjustments
            },
            effective_measures={
                item.measure_id: (item.measure_type, item.duty_rate, item.status) for item in labels.effective_measures
            },
            supplementary_units={
                item.supplementary_unit_id: (
                    item.unit_code,
                    item.quantity,
                    item.status,
                )
                for item in labels.supplementary_units
            },
            readiness=labels.readiness,
        )


class CorpusPrediction(_StrictModel):
    """Provider-independent observations produced for a packet."""

    packet_id: str
    document_types: dict[str, str]
    document_roles: dict[str, str]
    document_page_ranges: dict[str, list[int]] = Field(default_factory=dict)
    fact_ids: list[str]
    fact_values: dict[str, str] = Field(default_factory=dict)
    row_ids: list[str]
    row_money: dict[str, tuple[str | None, str | None]] = Field(default_factory=dict)
    source_refs: dict[str, list[SourceReference]] = Field(default_factory=dict)
    link_ids: list[str]
    issue_ids: list[str]
    readiness: Readiness
    declaration_labels: DeclarationLabelPrediction | None = None
    abstained: bool = False
    auto_accepted: bool = False

    @classmethod
    def from_expected(cls, packet: CorpusPacket) -> CorpusPrediction:
        """Create a perfect prediction for evaluator contract tests only."""

        return cls(
            packet_id=packet.packet_id,
            document_types={item.document_id: item.document_type for item in packet.documents},
            document_roles={item.document_id: item.role for item in packet.documents},
            document_page_ranges={item.document_id: item.page_range for item in packet.documents},
            fact_ids=[item.fact_id for item in packet.expected_facts],
            fact_values={item.fact_id: item.value for item in packet.expected_facts},
            row_ids=[item.row_id for item in packet.expected_rows],
            row_money={item.row_id: (item.amount, item.currency) for item in packet.expected_rows},
            source_refs={
                **{item.fact_id: item.source_refs for item in packet.expected_facts},
                **{item.row_id: item.source_refs for item in packet.expected_rows},
                **{item.issue_id: item.source_refs for item in packet.expected_issues},
            },
            link_ids=[item.link_id for item in packet.expected_links],
            issue_ids=[item.issue_id for item in packet.expected_issues],
            readiness=packet.expected_readiness,
            declaration_labels=(
                DeclarationLabelPrediction.from_expected(packet.declaration_labels)
                if packet.declaration_labels is not None
                else None
            ),
            auto_accepted=packet.expected_readiness == "ready",
        )


class QualityMetric(_StrictModel):
    """Ratio metric with its exact denominator and uncertainty."""

    status: MetricStatus
    value: float | None
    numerator: int
    denominator: int
    confidence_interval_95: tuple[float, float] | None


class BinaryCounts(_StrictModel):
    """Shared counts that keep abstention and silent loss explicit."""

    true_positive: int = Field(default=0, ge=0)
    false_positive: int = Field(default=0, ge=0)
    false_negative: int = Field(default=0, ge=0)
    silent_missing: int = Field(default=0, ge=0)
    abstained: int = Field(default=0, ge=0)
    auto_accepted_correct: int = Field(default=0, ge=0)
    auto_accepted_wrong: int = Field(default=0, ge=0)

    def precision(self) -> QualityMetric:
        return _ratio(self.true_positive, self.true_positive + self.false_positive)

    def recall(self) -> QualityMetric:
        missing = self.false_negative + self.silent_missing
        return _ratio(self.true_positive, self.true_positive + missing)

    def silent_loss_rate(self) -> QualityMetric:
        missing = self.false_negative + self.silent_missing
        return _ratio(self.silent_missing, self.true_positive + missing)

    def abstention_rate(self) -> QualityMetric:
        decided = self.true_positive + self.false_positive + self.false_negative + self.silent_missing
        return _ratio(self.abstained, decided + self.abstained)

    def auto_accept_precision(self) -> QualityMetric:
        return _ratio(
            self.auto_accepted_correct,
            self.auto_accepted_correct + self.auto_accepted_wrong,
        )


class PacketEvaluation(_StrictModel):
    packet_id: str
    split: Split
    passed: bool
    abstained: bool
    failures: list[str]
    declaration_delta_count: int = Field(default=0, ge=0)
    critical_silent_error_count: int = Field(default=0, ge=0)


class CorpusReleaseGate(_StrictModel):
    """Fail-closed result for the declaration-grade release corpus."""

    can_promote: bool
    required_packet_count: int = Field(ge=0)
    evaluated_required_packet_count: int = Field(ge=0)
    critical_silent_error_count: int = Field(ge=0)
    missing_required_packet_ids: list[str]
    failed_required_packet_ids: list[str]


class CorpusReport(_StrictModel):
    schema_version: Literal["packet_corpus_report.v1"] = "packet_corpus_report.v1"
    corpus_version: str
    evaluated_packet_count: int
    metrics: dict[str, QualityMetric]
    counts: dict[str, int]
    release_gate: CorpusReleaseGate
    packets: list[PacketEvaluation]


def load_corpus_manifest(path: str | Path) -> CorpusManifest:
    """Load and strictly validate a corpus manifest from an explicit path."""

    manifest_path = Path(path).resolve()
    manifest = CorpusManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    packets = list(manifest.packets)
    root = manifest_path.parent
    for reference in manifest.fixture_sets:
        relative = Path(reference.relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("packet fixture path must remain within the corpus root")
        fixture_path = (root / relative).resolve()
        if root not in fixture_path.parents or not fixture_path.is_file():
            raise ValueError("packet fixture file is missing or outside the corpus root")
        payload = fixture_path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != reference.sha256:
            raise ValueError("packet fixture checksum does not match the corpus manifest")
        fixture_set = CorpusPacketFixtureSet.model_validate_json(payload)
        if fixture_set.privacy_classification != reference.privacy_classification:
            raise ValueError("packet fixture privacy classification does not match its reference")
        if manifest.privacy_classification == "synthetic" and fixture_set.privacy_classification != "synthetic":
            raise ValueError("synthetic corpus cannot reference non-synthetic packet labels")
        packets.extend(fixture_set.packets)
    return CorpusManifest.model_validate({**manifest.model_dump(mode="json"), "packets": packets})


def evaluate_corpus(
    manifest: CorpusManifest,
    predictions: list[CorpusPrediction],
) -> CorpusReport:
    """Compare predictions with labels using stable IDs and exact denominators."""

    _require_unique([prediction.packet_id for prediction in predictions], "prediction packet_id")
    prediction_by_id = {prediction.packet_id: prediction for prediction in predictions}
    packets: list[PacketEvaluation] = []
    document_correct = document_total = role_correct = 0
    boundary_correct = fact_correct = fact_total = money_correct = money_total = 0
    source_anchor_correct = source_anchor_total = 0
    link_correct = link_total = blocker_correct = blocker_total = readiness_correct = 0
    row_counts = BinaryCounts()
    field_counts = BinaryCounts()
    observation_counts = BinaryCounts()
    group_correct = group_total = 0
    declaration_delta_count = critical_silent_error_count = 0
    auto_correct = auto_wrong = abstained = 0
    required_packet_ids = {packet.packet_id for packet in manifest.packets if packet.release_gate_required}
    missing_required_packet_ids = sorted(required_packet_ids - set(prediction_by_id))
    for packet in sorted(manifest.packets, key=lambda item: item.packet_id):
        prediction = prediction_by_id.get(packet.packet_id)
        if prediction is None:
            continue
        failures: list[str] = []
        for document in packet.documents:
            document_total += 1
            if prediction.document_types.get(document.document_id) == document.document_type:
                document_correct += 1
            else:
                failures.append(f"document_type:{document.document_id}")
            if prediction.document_roles.get(document.document_id) == document.role:
                role_correct += 1
            else:
                failures.append(f"document_role:{document.document_id}")
            if prediction.document_page_ranges.get(document.document_id) == document.page_range:
                boundary_correct += 1
            else:
                failures.append(f"document_boundary:{document.document_id}")
        expected_fact_ids = {fact.fact_id for fact in packet.expected_facts}
        actual_fact_ids = set(prediction.fact_ids)
        for fact in packet.expected_facts:
            fact_total += 1
            if prediction.fact_values.get(fact.fact_id) == fact.value:
                fact_correct += 1
                field_counts.true_positive += 1
            else:
                failures.append(f"fact_value:{fact.fact_id}")
                field_counts.false_negative += 1
                if fact.fact_id in actual_fact_ids:
                    field_counts.false_positive += 1
        field_counts.false_positive += len(actual_fact_ids - expected_fact_ids)
        expected_rows = {item.row_id for item in packet.expected_rows}
        actual_rows = set(prediction.row_ids)
        row_counts.true_positive += len(expected_rows & actual_rows)
        row_counts.false_negative += len(expected_rows - actual_rows)
        row_counts.false_positive += len(actual_rows - expected_rows)
        for row in packet.expected_rows:
            if row.amount is None and row.currency is None:
                continue
            money_total += 1
            if prediction.row_money.get(row.row_id) == (row.amount, row.currency):
                money_correct += 1
            else:
                failures.append(f"row_money:{row.row_id}")
        expected_source_refs = {
            **{item.fact_id: item.source_refs for item in packet.expected_facts},
            **{item.row_id: item.source_refs for item in packet.expected_rows},
            **{item.issue_id: item.source_refs for item in packet.expected_issues},
        }
        for expected_id, refs in expected_source_refs.items():
            source_anchor_total += 1
            if prediction.source_refs.get(expected_id) == refs:
                source_anchor_correct += 1
            else:
                failures.append(f"source_anchor:{expected_id}")
        expected_links = {item.link_id for item in packet.expected_links}
        link_total += len(expected_links)
        link_correct += len(expected_links & set(prediction.link_ids))
        expected_blockers = {item.issue_id for item in packet.expected_issues if item.status == "blocked"}
        blocker_total += len(expected_blockers)
        blocker_correct += len(expected_blockers & set(prediction.issue_ids))
        expected_ids = {
            *[item.fact_id for item in packet.expected_facts],
            *[item.row_id for item in packet.expected_rows],
            *[item.link_id for item in packet.expected_links],
            *[item.issue_id for item in packet.expected_issues],
        }
        actual_ids = {
            *prediction.fact_ids,
            *prediction.row_ids,
            *prediction.link_ids,
            *prediction.issue_ids,
        }
        missing_ids = expected_ids - actual_ids
        observation_counts.true_positive += len(expected_ids & actual_ids)
        if prediction.readiness == "ready" and not prediction.abstained:
            observation_counts.silent_missing += len(missing_ids)
        else:
            observation_counts.false_negative += len(missing_ids)
        observation_counts.false_positive += len(actual_ids - expected_ids)
        failures.extend(f"missing:{item}" for item in sorted(missing_ids))
        failures.extend(f"unexpected:{item}" for item in sorted(actual_ids - expected_ids))

        packet_declaration_failures: list[str] = []
        packet_group_correct = packet_group_total = 0
        if packet.declaration_labels is not None:
            (
                packet_declaration_failures,
                packet_group_correct,
                packet_group_total,
            ) = _declaration_label_failures(
                packet.declaration_labels,
                prediction.declaration_labels,
            )
            failures.extend(packet_declaration_failures)
            group_correct += packet_group_correct
            group_total += packet_group_total
        packet_declaration_delta_count = len(packet_declaration_failures)
        declaration_delta_count += packet_declaration_delta_count
        if prediction.readiness != packet.expected_readiness:
            failures.append("readiness")
        else:
            readiness_correct += 1
        packet_critical_silent_errors = (
            len(failures)
            if packet.release_gate_required and prediction.readiness == "ready" and not prediction.abstained
            else 0
        )
        critical_silent_error_count += packet_critical_silent_errors
        abstained += int(prediction.abstained)
        if prediction.auto_accepted:
            if not failures and packet.expected_readiness == "ready":
                auto_correct += 1
            else:
                auto_wrong += 1
        packets.append(
            PacketEvaluation(
                packet_id=packet.packet_id,
                split=packet.split,
                passed=not failures,
                abstained=prediction.abstained,
                failures=sorted(failures),
                declaration_delta_count=packet_declaration_delta_count,
                critical_silent_error_count=packet_critical_silent_errors,
            )
        )
    observation_counts.abstained = abstained
    observation_counts.auto_accepted_correct = auto_correct
    observation_counts.auto_accepted_wrong = auto_wrong
    failed_required_packet_ids = sorted(
        packet.packet_id for packet in packets if packet.packet_id in required_packet_ids and not packet.passed
    )
    evaluated_required_packet_count = sum(packet.packet_id in required_packet_ids for packet in packets)
    release_gate = CorpusReleaseGate(
        can_promote=(
            critical_silent_error_count == 0 and not missing_required_packet_ids and not failed_required_packet_ids
        ),
        required_packet_count=len(required_packet_ids),
        evaluated_required_packet_count=evaluated_required_packet_count,
        critical_silent_error_count=critical_silent_error_count,
        missing_required_packet_ids=missing_required_packet_ids,
        failed_required_packet_ids=failed_required_packet_ids,
    )
    return CorpusReport(
        corpus_version=manifest.corpus_version,
        evaluated_packet_count=len(packets),
        metrics={
            "document_type_accuracy": _ratio(document_correct, document_total),
            "document_role_accuracy": _ratio(role_correct, document_total),
            "document_boundary_accuracy": _ratio(boundary_correct, document_total),
            "material_field_exact_match": _ratio(fact_correct, fact_total),
            "field_precision": field_counts.precision(),
            "field_recall": field_counts.recall(),
            "line_item_precision": row_counts.precision(),
            "line_item_recall": row_counts.recall(),
            "exact_money_currency_match": _ratio(money_correct, money_total),
            "source_anchor_validity": _ratio(source_anchor_correct, source_anchor_total),
            "cross_document_link_recall": _ratio(link_correct, link_total),
            "blocking_issue_recall": _ratio(blocker_correct, blocker_total),
            "group_consistency": _ratio(group_correct, group_total),
            "coverage_state_accuracy": _ratio(readiness_correct, len(packets)),
            "readiness_accuracy": _ratio(readiness_correct, len(packets)),
            "observation_precision": observation_counts.precision(),
            "observation_recall": observation_counts.recall(),
            "silent_loss_rate": observation_counts.silent_loss_rate(),
            "auto_accept_precision": observation_counts.auto_accept_precision(),
            "abstention_rate": observation_counts.abstention_rate(),
        },
        counts={
            "critical_silent_error_count": critical_silent_error_count,
            "declaration_delta_count": declaration_delta_count,
        },
        release_gate=release_gate,
        packets=packets,
    )


def _declaration_label_failures(
    expected: ExpectedDeclarationLabels,
    actual: DeclarationLabelPrediction | None,
) -> tuple[list[str], int, int]:
    """Return exact declaration deltas and deterministic group consistency counts."""

    if actual is None:
        return ["declaration_labels:missing"], 0, len(expected.tariff_groups)
    expected_prediction = DeclarationLabelPrediction.from_expected(expected)
    failures: list[str] = []
    mapping_names = (
        "segment_roles",
        "line_source_rows",
        "line_group_ids",
        "group_candidate_codes",
        "classification_codes",
        "classification_statuses",
        "origin_countries",
        "origin_statuses",
        "line_valuation_additions",
        "line_valuation_exclusions",
        "line_effective_measures",
        "line_supplementary_units",
        "valuation_adjustments",
        "effective_measures",
        "supplementary_units",
    )
    for mapping_name in mapping_names:
        expected_mapping = getattr(expected_prediction, mapping_name)
        actual_mapping = getattr(actual, mapping_name)
        for key in sorted(set(expected_mapping) | set(actual_mapping)):
            if expected_mapping.get(key) != actual_mapping.get(key):
                failures.append(f"declaration:{mapping_name}:{key}")
    if actual.readiness != expected.readiness:
        failures.append("declaration:readiness")

    correct_groups = 0
    for group in expected.tariff_groups:
        actual_members = {line_id for line_id, group_id in actual.line_group_ids.items() if group_id == group.group_id}
        if (
            actual_members == set(group.member_line_ids)
            and actual.group_candidate_codes.get(group.group_id) == group.candidate_code
        ):
            correct_groups += 1
    return failures, correct_groups, len(expected.tariff_groups)


def render_corpus_report_json(report: CorpusReport) -> str:
    """Render byte-stable, machine-readable JSON."""

    return json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"


def render_corpus_report_markdown(report: CorpusReport) -> str:
    """Render a deterministic reviewer-facing Markdown summary."""

    lines = [
        "# Packet corpus quality report",
        "",
        f"Corpus version: `{report.corpus_version}`  ",
        f"Evaluated packets: {report.evaluated_packet_count}",
        f"Declaration deltas: {report.counts['declaration_delta_count']}  ",
        ("Release gate: pass" if report.release_gate.can_promote else "Release gate: blocked"),
        "",
        "| Metric | Result | 95% CI |",
        "|---|---:|---:|",
    ]
    for key, metric in sorted(report.metrics.items()):
        if metric.status == "not_checked":
            result, interval = "not checked", "—"
        else:
            result = f"{metric.numerator}/{metric.denominator} ({metric.value:.1%})"
            low, high = metric.confidence_interval_95 or (0.0, 0.0)
            interval = f"{low:.1%}-{high:.1%}"
        lines.append(f"| `{key}` | {result} | {interval} |")
    lines.extend(["", "## Packets", ""])
    for packet in report.packets:
        status = "pass" if packet.passed else "fail"
        lines.append(f"- `{packet.packet_id}` ({packet.split}): {status}")
    return "\n".join(lines) + "\n"


def wilson_interval(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Return the two-sided Wilson score interval for a binomial proportion."""

    if total <= 0:
        raise ValueError("total must be positive")
    if successes < 0 or successes > total:
        raise ValueError("successes must be between zero and total")
    proportion = successes / total
    denominator = 1 + z * z / total
    centre = (proportion + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(proportion * (1 - proportion) / total + z * z / (4 * total * total)) / denominator
    return (max(0.0, centre - margin), min(1.0, centre + margin))


def _ratio(numerator: int, denominator: int) -> QualityMetric:
    if denominator <= 0:
        return QualityMetric(
            status="not_checked",
            value=None,
            numerator=numerator,
            denominator=0,
            confidence_interval_95=None,
        )
    return QualityMetric(
        status="ready",
        value=numerator / denominator,
        numerator=numerator,
        denominator=denominator,
        confidence_interval_95=wilson_interval(numerator, denominator),
    )


def _require_unique(values: list[str], label: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"duplicate {label}")
