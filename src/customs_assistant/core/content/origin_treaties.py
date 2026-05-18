"""Structured trade-treaty origin fixture importer."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal, TypeAlias

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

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
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    slug: str
    display_name: str = Field(
        validation_alias=AliasChoices("display_name", "name", "title")
    )
    parties: list[str] = Field(default_factory=list)
    scheme_type: str | None = "preferential"
    effective_from: str | None = None
    effective_to: str | None = None
    coverage_status: CoverageStatus | None = None
    source: TreatySourceFixture | None = None


class TreatyArticleFixture(BaseModel):
    """Treaty article extracted from a source document.

    Args:
        article_number: Article number or section identifier.
        title: Article title.
        text: Article body text.
        citation_anchor: Stable citation anchor in the source.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    article_number: str = Field(
        validation_alias=AliasChoices("article_number", "article", "number")
    )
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

    metadata: TreatyMetadataFixture = Field(
        validation_alias=AliasChoices("metadata", "agreement")
    )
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
    """

    metadata: TreatyMetadataFixture
    articles: list[NormalizedTreatyArticle] = Field(default_factory=list)
    psr_rules: list[NormalizedTreatyPsrRule] = Field(default_factory=list)
    core_rules: list[NormalizedTreatyCoreRule] = Field(default_factory=list)
    coverage: OriginTreatyCoverage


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
    psr_rules = [_normalize_psr_rule(rule) for rule in fixture.psr_rules if rule.rule_text.strip()]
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

    if "proof" in normalized or "statement_on_origin" in normalized or "certificate" in normalized:
        return "proof_requirements"
    if (
        "direct_transport" in normalized
        or "non_alteration" in normalized
        or "non_manipulation" in normalized
        or "transported_directly" in normalized
    ):
        return "direct_transport"
    if "insufficient" in normalized or "minimal_operations" in normalized:
        return "insufficient_operations"
    if "cumulation" in normalized or "accumulation" in normalized:
        return "cumulation"
    if "tolerance" in normalized or "de_minimis" in normalized:
        return "tolerance"
    return "other"


def _fixtures_from_payload(payload: object) -> list[OriginTreatyFixture]:
    if isinstance(payload, dict):
        if isinstance(payload.get("agreements"), list):
            return [
                OriginTreatyFixture.model_validate(item)
                for item in payload["agreements"]
                if isinstance(item, dict)
            ]
        if isinstance(payload.get("records"), list):
            return [
                OriginTreatyFixture.model_validate(item)
                for item in payload["records"]
                if isinstance(item, dict)
            ]
        return [OriginTreatyFixture.model_validate(payload)]

    if isinstance(payload, list):
        return [
            OriginTreatyFixture.model_validate(item)
            for item in payload
            if isinstance(item, dict)
        ]
    return []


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


def _normalize_range_endpoint(endpoint: str, peer: str | None = None) -> str:
    digits = re.sub(r"\D", "", endpoint or "")
    if not digits:
        return ""
    if peer and len(digits) < len(peer):
        return f"{peer[: len(peer) - len(digits)]}{digits}"
    if len(digits) == 1:
        return digits.zfill(2)
    return digits


def _least_complete_status(left: CoverageStatus, right: CoverageStatus) -> CoverageStatus:
    order = {"missing": 0, "metadata-only": 1, "partial": 2, "full": 3}
    return left if order[left] <= order[right] else right


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None
