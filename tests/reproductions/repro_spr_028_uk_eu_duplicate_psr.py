"""Reproduce SPR-028 UK-EU PSR duplicate diagnostics noise."""

import json
from pathlib import Path

from customs_assistant.core.content.origin_treaties import (
    normalize_extracted_origin_treaties,
)


def test_uk_eu_psr_revisions_coexist_without_duplicate_range_warning(
    tmp_path: Path,
) -> None:
    """UK-EU original and Annex 3 PSR revisions preserve validity and citations."""

    extraction_path = tmp_path / "uk_eu_psr_revisions.jsonl"
    records = [
        {
            "record_type": "agreement",
            "slug": "uk_eu",
            "display_name": "EU-UK Trade and Cooperation Agreement",
            "parties": ["EU", "United Kingdom"],
        },
        {
            "record_type": "psr",
            "agreement_slug": "uk_eu",
            "hs_range": "8504",
            "rule_text": "CTH.",
            "valid_from": "2021-01-01",
            "valid_to": "2024-12-31",
            "source_citation": "EU-UK TCA Annex ORIG-2, row 8504",
            "citation_anchor": "tca-row-8504",
        },
        {
            "record_type": "psr",
            "agreement_slug": "uk_eu",
            "hs_range": "8504",
            "rule_text": "CTH; or MaxNOM 50 % (EXW).",
            "valid_from": "2025-01-01",
            "source_citation": "Decision No 1/2024 Annex 3, row 8504",
            "citation_anchor": "annex-3-row-8504",
        },
    ]
    extraction_path.write_text(
        "\n".join(json.dumps(record) for record in records),
        encoding="utf-8",
    )

    result = normalize_extracted_origin_treaties(
        [extraction_path],
        corpus_version="repro-spr-028",
    )

    treaty = result.records[0]
    duplicate_issues = [
        issue
        for issue in result.quality_report.issues
        if issue.message == "Duplicate treaty PSR range found"
    ]

    assert duplicate_issues == []
    assert [rule.valid_from for rule in treaty.psr_rules] == [
        "2021-01-01",
        "2025-01-01",
    ]
    assert {rule.source_citation for rule in treaty.psr_rules} == {
        "EU-UK TCA Annex ORIG-2, row 8504",
        "Decision No 1/2024 Annex 3, row 8504",
    }
