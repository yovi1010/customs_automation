"""Versioned packet-corpus contracts and deterministic quality evaluation.

This module is deliberately provider-free. Runtime workflow code may emit
``CorpusPrediction`` objects, but expected labels are loaded only by explicit
test/evaluation callers.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Readiness = Literal["ready", "needs_review", "blocked", "not_checked"]
Split = Literal["development", "held_out"]
MetricStatus = Literal["ready", "not_checked"]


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


class CorpusPacket(_StrictModel):
    """One independently measurable packet fixture."""

    packet_id: str
    split: Split
    packet_shape: str
    expected_readiness: Readiness
    documents: list[CorpusDocument] = Field(min_length=1)
    expected_facts: list[ExpectedFact]
    expected_rows: list[ExpectedRow]
    expected_links: list[ExpectedLink]
    expected_issues: list[ExpectedIssue]


class CorpusManifest(_StrictModel):
    """Top-level version, scope, safety, and expected-label contract."""

    schema_version: Literal["packet_corpus.v1"]
    corpus_version: str
    license: str
    privacy_classification: Literal["synthetic", "approved_anonymized", "mixed"]
    tier_1_document_families: list[str] = Field(min_length=1)
    supported_languages: list[str] = Field(min_length=1)
    scan_quality_bands: list[str] = Field(min_length=1)
    packets: list[CorpusPacket] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_global_ids_and_references(self) -> CorpusManifest:
        """Reject ambiguous IDs, reused sources, and dangling provenance."""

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
        for packet in self.packets:
            document_ids = {document.document_id for document in packet.documents}
            refs: list[SourceReference] = []
            for fact in packet.expected_facts:
                refs.extend(fact.source_refs)
            for row in packet.expected_rows:
                refs.extend(row.source_refs)
            for issue in packet.expected_issues:
                refs.extend(issue.source_refs)
            if any(ref.document_id not in document_ids for ref in refs):
                raise ValueError(f"packet {packet.packet_id} contains a dangling source_refs document_id")
            if any(
                link.source_document_id not in document_ids or link.target_document_id not in document_ids
                for link in packet.expected_links
            ):
                raise ValueError(f"packet {packet.packet_id} contains a dangling link")
        return self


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
    link_ids: list[str]
    issue_ids: list[str]
    readiness: Readiness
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
            link_ids=[item.link_id for item in packet.expected_links],
            issue_ids=[item.issue_id for item in packet.expected_issues],
            readiness=packet.expected_readiness,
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
        return _ratio(missing, self.true_positive + missing)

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


class CorpusReport(_StrictModel):
    schema_version: Literal["packet_corpus_report.v1"] = "packet_corpus_report.v1"
    corpus_version: str
    evaluated_packet_count: int
    metrics: dict[str, QualityMetric]
    packets: list[PacketEvaluation]


def load_corpus_manifest(path: str | Path) -> CorpusManifest:
    """Load and strictly validate a corpus manifest from an explicit path."""

    return CorpusManifest.model_validate_json(Path(path).read_text(encoding="utf-8"))


def evaluate_corpus(
    manifest: CorpusManifest,
    predictions: list[CorpusPrediction],
) -> CorpusReport:
    """Compare predictions with labels using stable IDs and exact denominators."""

    prediction_by_id = {prediction.packet_id: prediction for prediction in predictions}
    packets: list[PacketEvaluation] = []
    document_correct = document_total = role_correct = 0
    boundary_correct = fact_correct = fact_total = money_correct = money_total = 0
    link_correct = link_total = blocker_correct = blocker_total = readiness_correct = 0
    row_counts = BinaryCounts()
    observation_counts = BinaryCounts()
    auto_correct = auto_wrong = abstained = 0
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
        for fact in packet.expected_facts:
            fact_total += 1
            if prediction.fact_values.get(fact.fact_id) == fact.value:
                fact_correct += 1
            else:
                failures.append(f"fact_value:{fact.fact_id}")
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
        observation_counts.true_positive += len(expected_ids & actual_ids)
        observation_counts.false_negative += len(expected_ids - actual_ids)
        observation_counts.false_positive += len(actual_ids - expected_ids)
        failures.extend(f"missing:{item}" for item in sorted(expected_ids - actual_ids))
        failures.extend(f"unexpected:{item}" for item in sorted(actual_ids - expected_ids))
        if prediction.readiness != packet.expected_readiness:
            failures.append("readiness")
        else:
            readiness_correct += 1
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
            )
        )
    observation_counts.abstained = abstained
    observation_counts.auto_accepted_correct = auto_correct
    observation_counts.auto_accepted_wrong = auto_wrong
    return CorpusReport(
        corpus_version=manifest.corpus_version,
        evaluated_packet_count=len(packets),
        metrics={
            "document_type_accuracy": _ratio(document_correct, document_total),
            "document_role_accuracy": _ratio(role_correct, document_total),
            "document_boundary_accuracy": _ratio(boundary_correct, document_total),
            "material_field_exact_match": _ratio(fact_correct, fact_total),
            "line_item_precision": row_counts.precision(),
            "line_item_recall": row_counts.recall(),
            "exact_money_currency_match": _ratio(money_correct, money_total),
            "cross_document_link_recall": _ratio(link_correct, link_total),
            "blocking_issue_recall": _ratio(blocker_correct, blocker_total),
            "readiness_accuracy": _ratio(readiness_correct, len(packets)),
            "observation_precision": observation_counts.precision(),
            "observation_recall": observation_counts.recall(),
            "silent_loss_rate": observation_counts.silent_loss_rate(),
            "auto_accept_precision": observation_counts.auto_accept_precision(),
            "abstention_rate": observation_counts.abstention_rate(),
        },
        packets=packets,
    )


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
    return (centre - margin, centre + margin)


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
