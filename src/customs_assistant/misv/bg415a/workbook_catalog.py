"""Typed, content-addressed coverage inventory for the official BG415A workbook."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WorkbookOptionalityCounts(_Model):
    required: int = Field(ge=0)
    dependent: int = Field(ge=0)
    optional: int = Field(ge=0)
    cyrillic_optional: int = Field(default=0, ge=0)


class ImplementedCatalogCoverage(_Model):
    catalog_id: str
    entry_count: int = Field(ge=0)
    workbook_row_count: int = Field(ge=0)
    referenced_rule_count: int = Field(ge=0)
    code_list_reference_count: int = Field(ge=0)


class WorkbookRuleCoverage(_Model):
    rule_id: str
    source_rows: tuple[int, ...]
    definition_row: int | None = None
    coverage_status: Literal["implemented", "not_checked", "source_missing", "out_of_scope"]

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if not self.source_rows or tuple(sorted(set(self.source_rows))) != self.source_rows:
            raise ValueError("workbook rule source rows must be non-empty, unique, and sorted")
        if (self.definition_row is None) != (self.coverage_status == "source_missing"):
            raise ValueError("missing rule definitions must remain explicit source_missing gaps")
        return self


class WorkbookSourceAnomaly(_Model):
    code: str
    status: Literal["not_checked", "source_missing"]
    source_reference: str
    message: str


class Bg415AWorkbookCatalog(_Model):
    """Generated metadata for full workbook inventory versus implemented subset."""

    schema_version: str = "BG415A.workbook_catalog.v1"
    catalog_id: str
    misv_release_id: str
    workbook_filename: str
    workbook_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    worksheet: Literal["BG415A"] = "BG415A"
    worksheet_range: str
    worksheet_entry_count: int = Field(ge=1)
    referenced_rule_count: int = Field(ge=1)
    defined_rule_count: int = Field(ge=1)
    cl_nl_reference_count: int = Field(ge=0)
    pseudo_list_ids: tuple[str, ...] = ()
    raw_optionality_counts: WorkbookOptionalityCounts
    normalized_optionality_counts: WorkbookOptionalityCounts
    normalized_rows_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    current_code_list_status: Literal["not_checked"] = "not_checked"
    implemented_catalog: ImplementedCatalogCoverage
    referenced_rules: tuple[WorkbookRuleCoverage, ...]
    anomalies: tuple[WorkbookSourceAnomaly, ...]

    @model_validator(mode="after")
    def validate_inventory(self) -> Self:
        rules = tuple(sorted(self.referenced_rules, key=lambda rule: rule.rule_id))
        if len(rules) != self.referenced_rule_count or len({rule.rule_id for rule in rules}) != len(rules):
            raise ValueError("referenced rule inventory count or uniqueness is invalid")
        object.__setattr__(self, "referenced_rules", rules)
        object.__setattr__(self, "pseudo_list_ids", tuple(sorted(set(self.pseudo_list_ids))))
        object.__setattr__(self, "anomalies", tuple(sorted(self.anomalies, key=lambda item: item.code)))
        return self

    @property
    def is_full_workbook_coverage(self) -> bool:
        """Return true only when every referenced rule has been implemented."""

        return all(rule.coverage_status == "implemented" for rule in self.referenced_rules)


def bundled_bg415a_workbook_catalog_path() -> Path:
    """Return the generated metadata path shipped with the MISV 5.07 subset."""

    return Path(__file__).resolve().parents[1] / "schemas" / "misv_5_07" / "workbook_catalog.json"


def load_bg415a_workbook_catalog(path: str | Path) -> Bg415AWorkbookCatalog:
    """Load deterministic official-workbook coverage metadata."""

    return Bg415AWorkbookCatalog.model_validate_json(Path(path).read_text(encoding="utf-8"))


def workbook_coverage_sha256(catalog: Bg415AWorkbookCatalog) -> str:
    """Return the canonical digest used to bind conformance and specialist review."""

    payload = json.dumps(
        catalog.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


__all__ = [
    "Bg415AWorkbookCatalog",
    "ImplementedCatalogCoverage",
    "WorkbookOptionalityCounts",
    "WorkbookRuleCoverage",
    "WorkbookSourceAnomaly",
    "bundled_bg415a_workbook_catalog_path",
    "load_bg415a_workbook_catalog",
    "workbook_coverage_sha256",
]
