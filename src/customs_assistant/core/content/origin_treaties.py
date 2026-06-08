"""Structured trade-treaty origin fixture importer."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from customs_assistant.core.content.origin_treaty_profiles import (
    OriginTreatyParserProfile,
    parse_origin_treaty_profile_records,
)
from customs_assistant.core.models import (
    AgreementCoverageReport,
    Citation,
    ContentQualityIssue,
    ContentQualityReport,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

CoverageStatus: TypeAlias = Literal["full", "partial", "metadata-only", "missing"]
CoreRuleType: TypeAlias = Literal[
    "insufficient_operations",
    "cumulation",
    "proof_requirements",
    "direct_transport",
    "tolerance",
    "other",
]

ORIGIN_TREATY_FILES = (
    Path("origin_treaties") / "agreements.json",
    Path("origin_treaties") / "agreements.jsonl",
    Path("origin_rules") / "treaties.json",
    Path("origin_rules") / "treaties.jsonl",
)

REQUIRED_COVERAGE_CATEGORIES = (
    "articles",
    "psr_rules",
    "proof_requirements",
    "direct_transport",
    "insufficient_operations",
    "cumulation",
)

EXTRACTION_RECORD_ALIASES = {
    "agreement": "agreement",
    "agreement_metadata": "agreement",
    "metadata": "agreement",
    "article": "article",
    "agreement_article": "article",
    "psr": "psr",
    "psr_rule": "psr",
    "product_specific_rule": "psr",
    "product_specific_rules": "psr",
    "core_rule": "core_rule",
    "origin_core_rule": "core_rule",
    "rule": "core_rule",
}


class TreatySourceFixture(BaseModel):
    """Source-document metadata for a treaty fixture.

    Args:
        url_or_path: URL or local path of the treaty source.
        title: Human-readable source title.
        jurisdiction: Source jurisdiction.
        language: Source language code.
        publication_date: Publication date from the source.
        effective_from: Source validity start date.
        effective_to: Source validity end date.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    url_or_path: str | None = Field(
        default=None,
        validation_alias=AliasChoices("url_or_path", "url", "path", "source_url"),
    )
    title: str | None = None
    jurisdiction: str | None = "EU"
    language: str | None = "en"
    publication_date: str | None = None
    effective_from: str | None = None
    effective_to: str | None = None


class TreatyMetadataFixture(BaseModel):
    """Agreement metadata supplied by offline treaty extraction.

    Args:
        slug: Canonical agreement slug.
        display_name: Human-readable agreement name.
        parties: Agreement parties.
        scheme_type: Preferential scheme family.
        effective_from: Agreement validity start date.
        effective_to: Agreement validity end date.
        coverage_status: Optional explicit coverage status.
        source: Optional source-document metadata.
        aliases: Alternative names that resolve to this agreement.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    slug: str
    display_name: str = Field(validation_alias=AliasChoices("display_name", "name", "title"))
    parties: list[str] = Field(default_factory=list)
    scheme_type: str | None = "preferential"
    effective_from: str | None = None
    effective_to: str | None = None
    coverage_status: CoverageStatus | None = None
    source: TreatySourceFixture | None = None
    aliases: list[str] = Field(default_factory=list)


class TreatyArticleFixture(BaseModel):
    """Treaty article extracted from a source document.

    Args:
        article_number: Article number or section identifier.
        title: Article title.
        text: Article body text.
        citation_anchor: Stable citation anchor in the source.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    article_number: str = Field(validation_alias=AliasChoices("article_number", "article", "number"))
    title: str = ""
    text: str
    citation_anchor: str | None = Field(
        default=None,
        validation_alias=AliasChoices("citation_anchor", "anchor", "source_anchor"),
    )


class TreatyPsrFixture(BaseModel):
    """Product-specific rule row extracted from a treaty annex.

    Args:
        hs_range: HS/CN heading, subheading, chapter, or range.
        description: Product description in the PSR row.
        rule_text: Product-specific rule text.
        is_ex_rule: Whether the source row is an ``ex`` rule.
        valid_from: Rule validity start date.
        valid_to: Rule validity end date.
        source_citation: Human-readable treaty citation.
        citation_anchor: Stable source anchor for the row.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    hs_range: str = Field(
        validation_alias=AliasChoices(
            "hs_range",
            "cn_range",
            "range",
            "code",
            "heading",
            "subheading",
        )
    )
    description: str | None = None
    rule_text: str = Field(validation_alias=AliasChoices("rule_text", "rule", "text"))
    is_ex_rule: bool = False
    valid_from: str | None = None
    valid_to: str | None = None
    source_citation: str | None = None
    citation_anchor: str | None = Field(
        default=None,
        validation_alias=AliasChoices("citation_anchor", "anchor", "source_anchor"),
    )


class TreatyCoreRuleFixture(BaseModel):
    """Core origin rule extracted from a treaty article.

    Args:
        rule_type: Source-provided category, when available.
        title: Article or section title.
        text: Rule text.
        citation_anchor: Stable source anchor for the rule.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    rule_type: str | None = Field(
        default=None,
        validation_alias=AliasChoices("rule_type", "category", "type"),
    )
    title: str = ""
    text: str
    citation_anchor: str | None = Field(
        default=None,
        validation_alias=AliasChoices("citation_anchor", "anchor", "source_anchor"),
    )


class OriginTreatyFixture(BaseModel):
    """Offline agreement fixture before normalization.

    Args:
        metadata: Agreement metadata.
        articles: Extracted agreement articles.
        psr_rules: Extracted product-specific rules.
        core_rules: Extracted core origin rules.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    metadata: TreatyMetadataFixture = Field(validation_alias=AliasChoices("metadata", "agreement"))
    articles: list[TreatyArticleFixture] = Field(default_factory=list)
    psr_rules: list[TreatyPsrFixture] = Field(
        default_factory=list,
        validation_alias=AliasChoices("psr_rules", "psr", "product_specific_rules"),
    )
    core_rules: list[TreatyCoreRuleFixture] = Field(
        default_factory=list,
        validation_alias=AliasChoices("core_rules", "rules", "origin_rules"),
    )

    @model_validator(mode="before")
    @classmethod
    def _lift_flat_metadata(cls, data: object) -> object:
        """Accept fixtures that put agreement metadata at the top level.

        Args:
            data: Raw fixture object.

        Returns:
            Fixture object with a ``metadata`` mapping.
        """

        if not isinstance(data, dict) or "metadata" in data or "agreement" in data:
            return data

        metadata_keys = {
            "slug",
            "display_name",
            "name",
            "title",
            "parties",
            "scheme_type",
            "effective_from",
            "effective_to",
            "coverage_status",
            "source",
            "aliases",
        }
        if "slug" not in data:
            return data

        metadata = {key: value for key, value in data.items() if key in metadata_keys}
        normalized = dict(data)
        normalized["metadata"] = metadata
        return normalized


class NormalizedTreatyArticle(BaseModel):
    """Normalized treaty article ready for content storage.

    Args:
        article_number: Article number or section identifier.
        title: Article title.
        text: Article body.
        citation_anchor: Stable source anchor.
    """

    article_number: str
    title: str
    text: str
    citation_anchor: str | None = None


class NormalizedTreatyPsrRule(BaseModel):
    """Normalized product-specific origin rule.

    Args:
        hs_range: Normalized HS/CN range.
        description: Product description.
        rule_text: Product-specific rule text.
        is_ex_rule: Whether this is an ``ex`` rule.
        valid_from: Rule validity start date.
        valid_to: Rule validity end date.
        source_citation: Human-readable source citation.
        citation_anchor: Stable source anchor.
    """

    hs_range: str
    description: str | None = None
    rule_text: str
    is_ex_rule: bool = False
    valid_from: str | None = None
    valid_to: str | None = None
    source_citation: str | None = None
    citation_anchor: str | None = None


class NormalizedTreatyCoreRule(BaseModel):
    """Normalized core origin rule.

    Args:
        rule_type: Canonical core-rule category.
        title: Article or section title.
        text: Rule text.
        citation_anchor: Stable source anchor.
    """

    rule_type: CoreRuleType
    title: str = ""
    text: str
    citation_anchor: str | None = None


class OriginTreatyCoverage(BaseModel):
    """Coverage status calculation for a normalized agreement.

    Args:
        status: Overall coverage status.
        missing_categories: Categories absent from the normalized fixture.
    """

    status: CoverageStatus
    missing_categories: list[str] = Field(default_factory=list)


class NormalizedOriginTreaty(BaseModel):
    """Normalized agreement fixture ready for content bundle ingestion.

    Args:
        metadata: Agreement metadata.
        articles: Normalized agreement articles.
        psr_rules: Normalized product-specific rules.
        core_rules: Normalized core origin rules.
        coverage: Calculated coverage signal.
        aliases: Normalized lookup aliases for this agreement.
    """

    metadata: TreatyMetadataFixture
    articles: list[NormalizedTreatyArticle] = Field(default_factory=list)
    psr_rules: list[NormalizedTreatyPsrRule] = Field(default_factory=list)
    core_rules: list[NormalizedTreatyCoreRule] = Field(default_factory=list)
    coverage: OriginTreatyCoverage
    aliases: list[str] = Field(default_factory=list)


class TreatyExtractionNormalizationResult(BaseModel):
    """Result from normalizing raw treaty extraction outputs.

    Args:
        records: Normalized agreement records ready for ``agreements.json``.
        coverage_reports: Per-agreement coverage reports.
        quality_report: Ingestion quality report for CI and operators.
        invalid_records: Raw extraction records that could not be validated.
    """

    records: list[NormalizedOriginTreaty] = Field(default_factory=list)
    coverage_reports: list[AgreementCoverageReport] = Field(default_factory=list)
    quality_report: ContentQualityReport
    invalid_records: list[dict[str, object]] = Field(default_factory=list)


class _TreatyExtractionBucket(BaseModel):
    metadata: TreatyMetadataFixture | None = None
    articles: list[TreatyArticleFixture] = Field(default_factory=list)
    psr_rules: list[TreatyPsrFixture] = Field(default_factory=list)
    core_rules: list[TreatyCoreRuleFixture] = Field(default_factory=list)


def discover_origin_treaty_files(data_dir: Path) -> list[Path]:
    """Return structured treaty fixture files under a data directory.

    Args:
        data_dir: Root content data directory.

    Returns:
        Existing structured treaty fixture paths.
    """

    return [data_dir / relative for relative in ORIGIN_TREATY_FILES if (data_dir / relative).exists()]


def load_origin_treaty_records(path: Path) -> list[NormalizedOriginTreaty]:
    """Load normalized treaty records from a JSON or JSONL fixture.

    Args:
        path: Fixture path.

    Returns:
        Normalized treaty records.
    """

    if path.suffix.lower() == ".jsonl":
        fixtures: list[OriginTreatyFixture] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            payload: object = json.loads(line)
            fixtures.extend(_fixtures_from_payload(payload))
    else:
        payload = json.loads(path.read_text(encoding="utf-8"))
        fixtures = _fixtures_from_payload(payload)

    return [normalize_origin_treaty_fixture(fixture) for fixture in fixtures]


def normalize_extracted_origin_treaties(
    paths: list[Path],
    corpus_version: str = "",
    minimum_coverage_status: CoverageStatus | None = None,
    parser_profile: OriginTreatyParserProfile | None = None,
    parser_profiles_by_path: Mapping[str, OriginTreatyParserProfile | None] | None = None,
) -> TreatyExtractionNormalizationResult:
    """Normalize raw extracted treaty JSON, JSONL, or text files.

    Args:
        paths: Offline extraction files to normalize.
        corpus_version: Optional corpus version for the emitted quality report.
        minimum_coverage_status: Optional minimum coverage gate for accepted agreements.
        parser_profile: Optional source parser profile for non-JSON captures.
        parser_profiles_by_path: Optional path-specific source parser profiles.

    Returns:
        Normalized records plus coverage and quality reports.
    """

    buckets: dict[str, _TreatyExtractionBucket] = {}
    invalid_records: list[dict[str, object]] = []
    inspected_count = 0

    for path in paths:
        path_profile = (
            parser_profiles_by_path.get(str(path), parser_profile)
            if parser_profiles_by_path is not None
            else parser_profile
        )
        for raw_record in _load_extraction_records(path, parser_profile=path_profile):
            inspected_count += 1
            try:
                _append_extraction_record(buckets, raw_record, source_key=str(path))
            except (TypeError, ValueError) as exc:
                invalid_records.append(
                    {
                        "source_key": str(path),
                        "message": str(exc),
                        "record": raw_record,
                    }
                )

    fixtures: list[OriginTreatyFixture] = []
    for slug, bucket in buckets.items():
        if bucket.metadata is None:
            invalid_records.append(
                {
                    "source_key": slug,
                    "message": "agreement metadata record is required",
                    "record": {"agreement_slug": slug},
                }
            )
            continue
        fixtures.append(
            OriginTreatyFixture(
                metadata=bucket.metadata,
                articles=bucket.articles,
                psr_rules=bucket.psr_rules,
                core_rules=bucket.core_rules,
            )
        )

    records = [normalize_origin_treaty_fixture(fixture) for fixture in fixtures]
    coverage_reports = [build_agreement_coverage_report(record) for record in records]
    quality_report = build_origin_treaty_quality_report(
        records=records,
        coverage_reports=coverage_reports,
        total_records=inspected_count,
        invalid_records=invalid_records,
        corpus_version=corpus_version,
        minimum_coverage_status=minimum_coverage_status,
    )
    return TreatyExtractionNormalizationResult(
        records=records,
        coverage_reports=coverage_reports,
        quality_report=quality_report,
        invalid_records=invalid_records,
    )


def serialize_origin_treaty_agreements(
    records: list[NormalizedOriginTreaty],
    source_files: list[str],
) -> dict[str, object]:
    """Serialize normalized treaties to the ``origin_treaties/agreements.json`` contract.

    Args:
        records: Normalized treaty records.
        source_files: Source files used to build the payload.

    Returns:
        JSON-serializable agreements payload.
    """

    return {
        "source": "offline origin treaty extraction",
        "source_family": "origin_treaty",
        "normalized_at": datetime.now(UTC).isoformat(),
        "source_files": source_files,
        "agreements": [_serialize_origin_treaty_record(record) for record in records],
    }


def normalize_origin_treaty_fixture(
    fixture: OriginTreatyFixture,
) -> NormalizedOriginTreaty:
    """Normalize a treaty fixture into storage-ready records.

    Args:
        fixture: Validated treaty fixture.

    Returns:
        Normalized treaty record.
    """

    articles = [
        NormalizedTreatyArticle(
            article_number=article.article_number.strip(),
            title=article.title.strip(),
            text=article.text.strip(),
            citation_anchor=_clean_text(article.citation_anchor),
        )
        for article in fixture.articles
        if article.text.strip()
    ]
    psr_rules = _deduplicate_normalized_psr_rules(
        [_normalize_psr_rule(rule) for rule in fixture.psr_rules if rule.rule_text.strip()]
    )
    core_rules = [
        NormalizedTreatyCoreRule(
            rule_type=classify_core_rule_type(rule.rule_type, rule.title, rule.text),
            title=rule.title.strip(),
            text=rule.text.strip(),
            citation_anchor=_clean_text(rule.citation_anchor),
        )
        for rule in fixture.core_rules
        if rule.text.strip()
    ]
    coverage = calculate_origin_treaty_coverage(
        article_count=len(articles),
        psr_rule_count=len(psr_rules),
        core_rule_types=[rule.rule_type for rule in core_rules],
        explicit_status=fixture.metadata.coverage_status,
    )
    return NormalizedOriginTreaty(
        metadata=fixture.metadata,
        articles=articles,
        psr_rules=psr_rules,
        core_rules=core_rules,
        coverage=coverage,
        aliases=_normalize_aliases(
            [
                *fixture.metadata.aliases,
                fixture.metadata.slug,
                fixture.metadata.display_name,
                *fixture.metadata.parties,
            ]
        ),
    )


def calculate_origin_treaty_coverage(
    article_count: int,
    psr_rule_count: int,
    core_rule_types: list[CoreRuleType],
    explicit_status: CoverageStatus | None = None,
) -> OriginTreatyCoverage:
    """Calculate treaty coverage from normalized record counts.

    Args:
        article_count: Number of extracted treaty articles.
        psr_rule_count: Number of product-specific rules.
        core_rule_types: Canonical core-rule categories present.
        explicit_status: Optional source-declared coverage status.

    Returns:
        Coverage status and missing categories.
    """

    if explicit_status == "missing":
        return OriginTreatyCoverage(status="missing", missing_categories=list(REQUIRED_COVERAGE_CATEGORIES))

    present_core_types = set(core_rule_types)
    missing: list[str] = []
    if article_count <= 0:
        missing.append("articles")
    if psr_rule_count <= 0:
        missing.append("psr_rules")
    for category in REQUIRED_COVERAGE_CATEGORIES[2:]:
        if category not in present_core_types:
            missing.append(category)

    if len(missing) == len(REQUIRED_COVERAGE_CATEGORIES):
        status: CoverageStatus = "metadata-only"
    elif missing:
        status = "partial"
    else:
        status = "full"

    if explicit_status in {"metadata-only", "partial", "full"}:
        status = _least_complete_status(status, explicit_status)

    return OriginTreatyCoverage(status=status, missing_categories=missing)


def _deduplicate_normalized_psr_rules(
    rules: list[NormalizedTreatyPsrRule],
) -> list[NormalizedTreatyPsrRule]:
    merged_by_revision: dict[tuple[str, str, str], NormalizedTreatyPsrRule] = {}
    ordered_keys: list[tuple[str, str, str]] = []
    for rule in rules:
        key = _psr_revision_key(rule)
        if key not in merged_by_revision:
            merged_by_revision[key] = rule
            ordered_keys.append(key)
            continue
        merged_by_revision[key] = _merge_normalized_psr_rule(
            merged_by_revision[key],
            rule,
        )
    return [merged_by_revision[key] for key in ordered_keys]


def _merge_normalized_psr_rule(
    existing: NormalizedTreatyPsrRule,
    duplicate: NormalizedTreatyPsrRule,
) -> NormalizedTreatyPsrRule:
    return existing.model_copy(
        update={
            "description": existing.description or duplicate.description,
            "rule_text": _append_unique_text(
                existing.rule_text,
                duplicate.rule_text,
                separator=" | ",
            ),
            "source_citation": _append_unique_text(
                existing.source_citation,
                duplicate.source_citation,
                separator="; ",
            ),
            "citation_anchor": _append_unique_text(
                existing.citation_anchor,
                duplicate.citation_anchor,
                separator="; ",
            ),
        }
    )


def _append_unique_text(
    existing: str | None,
    candidate: str | None,
    separator: str,
) -> str | None:
    existing_text = _clean_text(existing)
    candidate_text = _clean_text(candidate)
    if not existing_text:
        return candidate_text
    if not candidate_text:
        return existing_text
    existing_parts = {part.strip() for part in existing_text.split(separator) if part.strip()}
    if candidate_text in existing_parts:
        return existing_text
    return f"{existing_text}{separator}{candidate_text}"


def _psr_revision_key(rule: NormalizedTreatyPsrRule) -> tuple[str, str, str]:
    return (
        rule.hs_range,
        rule.valid_from or "",
        rule.valid_to or "",
    )


def build_agreement_coverage_report(
    record: NormalizedOriginTreaty,
    content_manifest_version: str = "",
) -> AgreementCoverageReport:
    """Build the shared coverage report for a normalized treaty.

    Args:
        record: Normalized treaty record.
        content_manifest_version: Optional content manifest/corpus version.

    Returns:
        Agreement coverage report compatible with ``core.models``.
    """

    loaded_categories = _loaded_coverage_categories(record)
    source = record.metadata.source
    citation = (
        Citation(
            source_type="origin_treaty",
            title=source.title or record.metadata.display_name,
            citation=record.metadata.display_name,
            url_or_path=source.url_or_path,
            effective_date=_format_effective_dates(
                source.effective_from or record.metadata.effective_from,
                source.effective_to or record.metadata.effective_to,
            ),
            confidence=1.0,
            legal_weight="binding_law",
            corpus_version=content_manifest_version or None,
            valid_from=source.effective_from or record.metadata.effective_from,
            valid_to=source.effective_to or record.metadata.effective_to,
        )
        if source is not None and (source.url_or_path or source.title)
        else None
    )
    warnings = [f"Missing treaty content category: {category}" for category in record.coverage.missing_categories]
    return AgreementCoverageReport(
        agreement_slug=record.metadata.slug,
        display_name=record.metadata.display_name,
        status=record.coverage.status,
        loaded_categories=loaded_categories,
        missing_categories=list(record.coverage.missing_categories),
        article_count=len(record.articles),
        psr_rule_count=len(record.psr_rules),
        core_rule_count=len({rule.rule_type for rule in record.core_rules}),
        source_count=1 if source is not None and source.url_or_path else 0,
        content_manifest_version=content_manifest_version,
        warnings=warnings,
        citations=[citation] if citation is not None else [],
    )


def build_origin_treaty_quality_report(
    records: list[NormalizedOriginTreaty],
    coverage_reports: list[AgreementCoverageReport],
    total_records: int,
    invalid_records: list[dict[str, object]],
    corpus_version: str = "",
    minimum_coverage_status: CoverageStatus | None = None,
) -> ContentQualityReport:
    """Build a shared content-quality report for treaty normalization.

    Args:
        records: Normalized treaty records accepted by the importer.
        coverage_reports: Per-agreement coverage reports.
        total_records: Number of raw extraction records inspected.
        invalid_records: Invalid raw records with diagnostics.
        corpus_version: Optional corpus version for CI output.
        minimum_coverage_status: Optional minimum coverage gate for accepted agreements.

    Returns:
        Content-quality report compatible with ``core.models``.
    """

    issues: list[ContentQualityIssue] = []
    for invalid in invalid_records:
        issues.append(
            ContentQualityIssue(
                severity="blocked",
                source_family="origin_treaty",
                source_key=str(invalid.get("source_key", "")),
                code=None,
                message=str(invalid.get("message", "Invalid treaty extraction record")),
                metadata={"record": invalid.get("record")},
            )
        )
    for coverage in coverage_reports:
        for category in coverage.missing_categories:
            issues.append(
                ContentQualityIssue(
                    severity="warning",
                    source_family="origin_treaty",
                    source_key=coverage.citations[0].url_or_path if coverage.citations else "",
                    code=coverage.agreement_slug,
                    message=f"Agreement is missing {category} content",
                    metadata={"category": category, "status": coverage.status},
                )
            )
    issues.extend(_build_structural_quality_issues(records))
    issues.extend(
        _build_quality_gate_issues(
            coverage_reports=coverage_reports,
            minimum_coverage_status=minimum_coverage_status,
        )
    )

    counts = {
        "agreements": len(records),
        "full_coverage": sum(1 for report in coverage_reports if report.status == "full"),
        "partial_coverage": sum(1 for report in coverage_reports if report.status == "partial"),
        "metadata_only": sum(1 for report in coverage_reports if report.status == "metadata-only"),
        "missing_coverage": sum(1 for report in coverage_reports if report.status == "missing"),
        "articles": sum(len(record.articles) for record in records),
        "psr_rules": sum(len(record.psr_rules) for record in records),
        "core_rules": sum(len(record.core_rules) for record in records),
        "quality_gate_failures": sum(1 for issue in issues if issue.metadata.get("quality_gate") is True),
    }
    return ContentQualityReport(
        source_family="origin_treaty",
        corpus_version=corpus_version,
        generated_at=datetime.now(UTC),
        total_records=total_records,
        valid_records=len(records),
        invalid_records=len(invalid_records),
        warning_count=sum(1 for issue in issues if issue.severity == "warning"),
        counts=counts,
        issues=issues,
    )


def normalize_hs_range(value: str) -> tuple[str, bool]:
    """Normalize treaty HS/CN ranges while preserving ``ex`` markers.

    Args:
        value: Source HS/CN range text.

    Returns:
        Tuple of normalized range text and whether it is an ``ex`` range.
    """

    text = " ".join((value or "").strip().split())
    is_ex = bool(re.match(r"(?i)^ex\b", text))
    text_without_ex = re.sub(r"(?i)^ex\b\.?\s*", "", text).strip()
    if not text_without_ex:
        return ("ex" if is_ex else "", is_ex)

    chapter_match = re.match(
        r"(?i)^(?:hs\s+|cn\s+)?chapters?\s+(\d{1,2})(?:\s*(?:-|to|through|\u2013|\u2014)\s*(\d{1,2}))?$",
        text_without_ex,
    )
    if chapter_match:
        start = chapter_match.group(1).zfill(2)
        end = chapter_match.group(2)
        normalized = f"Chapter {start}-{end.zfill(2)}" if end else f"Chapter {start}"
        return (f"ex {normalized}" if is_ex else normalized, is_ex)

    endpoints = re.split(
        r"\s*(?:-|to|through|\u2013|\u2014)\s*",
        text_without_ex,
        maxsplit=1,
    )
    start = _normalize_range_endpoint(endpoints[0])
    if len(endpoints) == 2:
        end = _normalize_range_endpoint(endpoints[1], peer=start)
        normalized = f"{start}-{end}" if start and end else start or end
    else:
        normalized = start

    if is_ex and normalized:
        return (f"ex {normalized}", True)
    return (normalized, is_ex)


def classify_core_rule_type(
    rule_type: str | None,
    title: str,
    text: str,
) -> CoreRuleType:
    """Classify a treaty core rule into a canonical storage category.

    Args:
        rule_type: Optional source-provided category.
        title: Article or section title.
        text: Rule text.

    Returns:
        Canonical core-rule category.
    """

    haystack = " ".join(part for part in (rule_type, title, text[:500]) if part).lower()
    normalized = re.sub(r"[^a-z0-9]+", "_", haystack).strip("_")

    if _is_origin_proof_signal(normalized):
        return "proof_requirements"
    if _is_direct_transport_signal(normalized):
        return "direct_transport"
    if _is_insufficient_operations_signal(normalized):
        return "insufficient_operations"
    if _has_normalized_token(normalized, "cumulation"):
        return "cumulation"
    if "tolerance" in normalized or "de_minimis" in normalized:
        return "tolerance"
    return "other"


def _is_origin_proof_signal(normalized: str) -> bool:
    proof_terms = (
        "proof_of_origin",
        "statement_on_origin",
        "origin_declaration",
        "certificate_of_origin",
        "movement_certificate",
        "importer_s_knowledge",
        "importer_knowledge",
        "claim_for_preferential_tariff_treatment",
        "eur_1",
        "eur_med",
        "rex",
    )
    if any(term in normalized for term in proof_terms):
        return True
    if "proof" in normalized and (
        "origin" in normalized or "preferential" in normalized
    ):
        return True
    return "certificate" in normalized and "origin" in normalized


def _has_normalized_token(normalized: str, token: str) -> bool:
    return bool(re.search(rf"(?:^|_){re.escape(token)}(?:_|$)", normalized))


def _is_direct_transport_signal(normalized: str) -> bool:
    direct_terms = (
        "direct_transport",
        "transported_directly",
        "non_alteration",
        "non_manipulation",
        "transport_through_a_third_country",
        "transport_through_a_non_party",
        "proof_related_to_transport",
        "not_be_altered",
        "not_be_transformed",
        "altered_in_a_third_country",
    )
    if any(term in normalized for term in direct_terms):
        return True
    return "customs_control" in normalized and (
        "transport" in normalized
        or "third_country" in normalized
        or "non_alteration" in normalized
    )


def _is_insufficient_operations_signal(normalized: str) -> bool:
    return any(
        term in normalized
        for term in (
            "insufficient_operations",
            "minimal_operations",
            "insufficient_production",
            "insufficient_working",
            "insufficient_processing",
            "operations_are_insufficient",
            "only_insufficient",
        )
    )


def _fixtures_from_payload(payload: object) -> list[OriginTreatyFixture]:
    if isinstance(payload, dict):
        if isinstance(payload.get("agreements"), list):
            return [
                OriginTreatyFixture.model_validate(item) for item in payload["agreements"] if isinstance(item, dict)
            ]
        if isinstance(payload.get("records"), list):
            return [OriginTreatyFixture.model_validate(item) for item in payload["records"] if isinstance(item, dict)]
        return [OriginTreatyFixture.model_validate(payload)]

    if isinstance(payload, list):
        return [OriginTreatyFixture.model_validate(item) for item in payload if isinstance(item, dict)]
    return []


def _load_extraction_records(
    path: Path,
    parser_profile: OriginTreatyParserProfile | None = None,
) -> list[dict[str, object]]:
    suffix = path.suffix.lower()
    if suffix == ".jsonl":
        records: list[dict[str, object]] = []
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            payload = json.loads(line)
            if isinstance(payload, dict):
                payload.setdefault("source_record_id", f"{path.name}:{line_number}")
                records.append(payload)
        return records
    if suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        return _extraction_records_from_payload(payload)
    if parser_profile is not None:
        return parse_origin_treaty_profile_records(path, parser_profile)
    return _parse_extracted_treaty_text(path.read_text(encoding="utf-8"), source_key=str(path))


def _extraction_records_from_payload(payload: object) -> list[dict[str, object]]:
    if isinstance(payload, dict):
        for key in ("extracted_records", "records", "items"):
            if isinstance(payload.get(key), list):
                return [item for item in payload[key] if isinstance(item, dict)]
        if isinstance(payload.get("agreements"), list):
            records: list[dict[str, object]] = []
            for agreement in payload["agreements"]:
                if not isinstance(agreement, dict):
                    continue
                records.extend(_agreement_contract_to_extraction_records(agreement))
            return records
        return [payload]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def _agreement_contract_to_extraction_records(agreement: dict[str, object]) -> list[dict[str, object]]:
    metadata_raw = agreement.get("metadata") or agreement.get("agreement") or agreement
    if not isinstance(metadata_raw, dict):
        return []
    slug = _record_slug(metadata_raw)
    records: list[dict[str, object]] = [
        {"record_type": "agreement", **metadata_raw},
    ]
    for article in agreement.get("articles", []):
        if isinstance(article, dict):
            records.append({"record_type": "article", "agreement_slug": slug, **article})
    psr_items = agreement.get("psr_rules", agreement.get("psr", []))
    if isinstance(psr_items, list):
        for rule in psr_items:
            if isinstance(rule, dict):
                records.append({"record_type": "psr", "agreement_slug": slug, **rule})
    for rule in agreement.get("core_rules", []):
        if isinstance(rule, dict):
            records.append({"record_type": "core_rule", "agreement_slug": slug, **rule})
    return records


def _append_extraction_record(
    buckets: dict[str, _TreatyExtractionBucket],
    raw_record: dict[str, object],
    source_key: str,
) -> None:
    record_type = _normalize_record_type(raw_record)
    slug = _record_slug(raw_record)
    if not slug:
        raise ValueError("agreement slug is required")
    bucket = buckets.setdefault(slug, _TreatyExtractionBucket())

    if record_type == "agreement":
        metadata_payload = {**raw_record, "slug": slug}
        bucket.metadata = TreatyMetadataFixture.model_validate(metadata_payload)
        return
    if bucket.metadata is None:
        bucket.metadata = TreatyMetadataFixture(
            slug=slug,
            display_name=str(raw_record.get("display_name") or raw_record.get("agreement_name") or slug),
            source=TreatySourceFixture(url_or_path=source_key),
        )
    if record_type == "article":
        bucket.articles.append(TreatyArticleFixture.model_validate(raw_record))
        return
    if record_type == "psr":
        bucket.psr_rules.append(TreatyPsrFixture.model_validate(raw_record))
        return
    if record_type == "core_rule":
        bucket.core_rules.append(TreatyCoreRuleFixture.model_validate(raw_record))
        return
    raise ValueError(f"unsupported treaty extraction record type: {record_type}")


def _normalize_record_type(raw_record: dict[str, object]) -> str:
    value = raw_record.get("record_type") or raw_record.get("kind") or raw_record.get("type")
    if value is None:
        if "article_number" in raw_record or "article" in raw_record:
            value = "article"
        elif "hs_range" in raw_record or "code" in raw_record or "rule_text" in raw_record:
            value = "psr"
        elif "rule_type" in raw_record or "category" in raw_record:
            value = "core_rule"
        else:
            value = "agreement"
    normalized = re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")
    return EXTRACTION_RECORD_ALIASES.get(normalized, normalized)


def _record_slug(raw_record: dict[str, object]) -> str:
    for key in ("agreement_slug", "slug", "agreement_id"):
        value = raw_record.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _parse_extracted_treaty_text(text: str, source_key: str) -> list[dict[str, object]]:
    metadata: dict[str, object] = {
        "record_type": "agreement",
        "source": {"url_or_path": source_key},
    }
    records: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    body_lines: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        metadata_match = re.match(r"(?i)^(agreement_slug|slug|display_name|parties|source_url_or_path):\s*(.+)$", line)
        if metadata_match and current is None:
            _apply_text_metadata(metadata, metadata_match.group(1), metadata_match.group(2))
            continue
        table_record = _parse_text_table_record(line, metadata)
        if table_record is not None:
            _flush_text_block(records, current, body_lines)
            current = None
            body_lines = []
            records.append(table_record)
            continue
        heading = _parse_text_heading(line)
        if heading:
            _flush_text_block(records, current, body_lines)
            current = _new_text_block(
                kind=heading["kind"],
                identifier=heading["identifier"],
                title=heading["title"],
                metadata=metadata,
            )
            body_lines = []
            continue
        field_match = re.match(r"(?i)^(rule|citation|anchor|description|category):\s*(.+)$", line)
        if field_match and current is not None:
            _apply_text_block_field(current, field_match.group(1), field_match.group(2))
            continue
        if current is not None:
            body_lines.append(line)

    _flush_text_block(records, current, body_lines)
    if "slug" not in metadata:
        raise ValueError(f"Extracted treaty text {source_key} is missing agreement_slug")
    records.insert(0, metadata)
    return records


def _parse_text_heading(line: str) -> dict[str, str] | None:
    markdown = re.match(
        r"^#{1,6}\s+(Article|PSR|Core)\s+([^:]+)(?::\s*(.*))?$",
        line,
        re.IGNORECASE,
    )
    if markdown:
        return {
            "kind": markdown.group(1),
            "identifier": markdown.group(2),
            "title": markdown.group(3) or "",
        }

    plain = re.match(
        r"^(Article|PSR|Core)\s+(.+?)(?:\s+-\s+(.+))?$",
        line,
        re.IGNORECASE,
    )
    if plain:
        return {
            "kind": plain.group(1),
            "identifier": plain.group(2),
            "title": plain.group(3) or "",
        }
    return None


def _parse_text_table_record(
    line: str,
    metadata: dict[str, object],
) -> dict[str, object] | None:
    parts = [part.strip() for part in line.strip("|").split("|")]
    if len(parts) < 4 or parts[0].lower() != "psr":
        return None
    if parts[1].lower() in {"hs_range", "code", "heading"}:
        return None
    record: dict[str, object] = {
        "record_type": "psr",
        "agreement_slug": str(metadata.get("slug", "")).strip(),
        "hs_range": parts[1],
        "description": parts[2] or None,
        "rule_text": parts[3],
    }
    if len(parts) > 4 and parts[4]:
        record["source_citation"] = parts[4]
    if len(parts) > 5 and parts[5]:
        record["citation_anchor"] = parts[5]
    return record


def _apply_text_metadata(metadata: dict[str, object], key: str, value: str) -> None:
    normalized_key = key.lower()
    if normalized_key == "agreement_slug":
        metadata["slug"] = value.strip()
    elif normalized_key == "parties":
        metadata["parties"] = [part.strip() for part in re.split(r"[;,]", value) if part.strip()]
    elif normalized_key == "source_url_or_path":
        source = metadata.setdefault("source", {})
        if isinstance(source, dict):
            source["url_or_path"] = value.strip()
    else:
        metadata[normalized_key] = value.strip()


def _new_text_block(
    kind: str,
    identifier: str,
    title: str,
    metadata: dict[str, object],
) -> dict[str, object]:
    slug = str(metadata.get("slug", "")).strip()
    kind_lower = kind.lower()
    if kind_lower == "article":
        return {
            "record_type": "article",
            "agreement_slug": slug,
            "article_number": identifier.strip(),
            "title": title.strip(),
        }
    if kind_lower == "psr":
        return {
            "record_type": "psr",
            "agreement_slug": slug,
            "hs_range": identifier.strip(),
            "description": title.strip() or None,
        }
    return {
        "record_type": "core_rule",
        "agreement_slug": slug,
        "rule_type": identifier.strip(),
        "title": title.strip(),
    }


def _apply_text_block_field(block: dict[str, object], key: str, value: str) -> None:
    normalized_key = key.lower()
    if normalized_key == "rule":
        block["rule_text" if block.get("record_type") == "psr" else "text"] = value.strip()
    elif normalized_key == "citation":
        block["source_citation"] = value.strip()
    elif normalized_key == "anchor":
        block["citation_anchor"] = value.strip()
    elif normalized_key == "category":
        block["rule_type"] = value.strip()
    else:
        block[normalized_key] = value.strip()


def _flush_text_block(
    records: list[dict[str, object]],
    block: dict[str, object] | None,
    body_lines: list[str],
) -> None:
    if block is None:
        return
    body = " ".join(body_lines).strip()
    if block.get("record_type") == "psr":
        block.setdefault("rule_text", body)
    else:
        block.setdefault("text", body)
    records.append(block)


def _build_structural_quality_issues(
    records: list[NormalizedOriginTreaty],
) -> list[ContentQualityIssue]:
    issues: list[ContentQualityIssue] = []
    for record in records:
        source_key = _treaty_source_key(record)
        seen_psr_revisions: set[tuple[str, str, str]] = set()
        for article in record.articles:
            if article.citation_anchor is None:
                issues.append(
                    ContentQualityIssue(
                        severity="warning",
                        source_family="origin_treaty",
                        source_key=source_key,
                        code=record.metadata.slug,
                        message="Treaty article is missing a citation anchor",
                        metadata={"article_number": article.article_number},
                    )
                )
        for rule in record.psr_rules:
            revision_key = _psr_revision_key(rule)
            if revision_key in seen_psr_revisions:
                issues.append(
                    ContentQualityIssue(
                        severity="warning",
                        source_family="origin_treaty",
                        source_key=source_key,
                        code=record.metadata.slug,
                        message="Duplicate treaty PSR range found",
                        metadata={
                            "hs_range": rule.hs_range,
                            "valid_from": rule.valid_from,
                            "valid_to": rule.valid_to,
                        },
                    )
                )
            seen_psr_revisions.add(revision_key)
            if rule.source_citation is None and rule.citation_anchor is None:
                issues.append(
                    ContentQualityIssue(
                        severity="warning",
                        source_family="origin_treaty",
                        source_key=source_key,
                        code=record.metadata.slug,
                        message="Treaty PSR row is missing source citation evidence",
                        metadata={"hs_range": rule.hs_range},
                    )
                )
        for rule in record.core_rules:
            if rule.rule_type == "other":
                issues.append(
                    ContentQualityIssue(
                        severity="warning",
                        source_family="origin_treaty",
                        source_key=source_key,
                        code=record.metadata.slug,
                        message="Treaty core rule could not be classified",
                        metadata={"title": rule.title},
                    )
                )
    return issues


def _build_quality_gate_issues(
    coverage_reports: list[AgreementCoverageReport],
    minimum_coverage_status: CoverageStatus | None,
) -> list[ContentQualityIssue]:
    if minimum_coverage_status is None:
        return []

    issues: list[ContentQualityIssue] = []
    for coverage in coverage_reports:
        if _coverage_rank(coverage.status) >= _coverage_rank(minimum_coverage_status):
            continue
        issues.append(
            ContentQualityIssue(
                severity="blocked",
                source_family="origin_treaty",
                source_key=coverage.citations[0].url_or_path if coverage.citations else "",
                code=coverage.agreement_slug,
                message=(f"Agreement coverage does not meet the required {minimum_coverage_status} gate"),
                metadata={
                    "quality_gate": True,
                    "required_status": minimum_coverage_status,
                    "actual_status": coverage.status,
                },
            )
        )
    return issues


def _treaty_source_key(record: NormalizedOriginTreaty) -> str:
    if record.metadata.source is None:
        return ""
    return record.metadata.source.url_or_path or ""


def _normalize_psr_rule(rule: TreatyPsrFixture) -> NormalizedTreatyPsrRule:
    hs_range, is_ex = normalize_hs_range(rule.hs_range)
    citation = _clean_text(rule.source_citation) or _clean_text(rule.citation_anchor)
    return NormalizedTreatyPsrRule(
        hs_range=hs_range,
        description=_clean_text(rule.description),
        rule_text=rule.rule_text.strip(),
        is_ex_rule=bool(rule.is_ex_rule or is_ex),
        valid_from=rule.valid_from,
        valid_to=rule.valid_to,
        source_citation=citation,
        citation_anchor=_clean_text(rule.citation_anchor),
    )


def _serialize_origin_treaty_record(record: NormalizedOriginTreaty) -> dict[str, object]:
    return {
        "metadata": record.metadata.model_dump(mode="json", exclude_none=True),
        "articles": [article.model_dump(mode="json", exclude_none=True) for article in record.articles],
        "psr_rules": [rule.model_dump(mode="json", exclude_none=True) for rule in record.psr_rules],
        "core_rules": [rule.model_dump(mode="json", exclude_none=True) for rule in record.core_rules],
        "coverage": record.coverage.model_dump(mode="json"),
        "aliases": record.aliases,
    }


def _loaded_coverage_categories(record: NormalizedOriginTreaty) -> list[str]:
    categories: list[str] = []
    if record.articles:
        categories.append("articles")
    if record.psr_rules:
        categories.append("psr_rules")
    categories.extend(
        category
        for category in REQUIRED_COVERAGE_CATEGORIES[2:]
        if category in {rule.rule_type for rule in record.core_rules}
    )
    return categories


def _format_effective_dates(start: str | None, end: str | None) -> str | None:
    if start and end:
        return f"{start}/{end}"
    return start or end


def _normalize_range_endpoint(endpoint: str, peer: str | None = None) -> str:
    digits = re.sub(r"\D", "", endpoint or "")
    if not digits:
        return ""
    if peer and len(digits) < len(peer):
        return f"{peer[: len(peer) - len(digits)]}{digits}"
    if len(digits) == 1:
        return digits.zfill(2)
    return digits


def _normalize_aliases(values: list[str]) -> list[str]:
    aliases: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = re.sub(r"\s+", " ", str(value or "").strip().lower())
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        aliases.append(normalized)
    return aliases


def _least_complete_status(left: CoverageStatus, right: CoverageStatus) -> CoverageStatus:
    return left if _coverage_rank(left) <= _coverage_rank(right) else right


def _coverage_rank(status: str) -> int:
    order = {"missing": 0, "metadata-only": 1, "partial": 2, "full": 3}
    return order.get(status, -1)


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None
