"""Tests for the cloud-safe regulatory content CI fixture."""

import json
from pathlib import Path

from customs_assistant.core.content.builder import build_content_bundle
from customs_assistant.core.content.validation import validate_content_bundle

CI_FIXTURE_DATA_DIR = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "content_ingest"
    / "ci_fixtures"
    / "data"
)


def test_ci_fixture_builds_a_valid_content_bundle(tmp_path: Path) -> None:
    """CI fixtures exercise every required runtime content table."""
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=CI_FIXTURE_DATA_DIR,
        corpus_version="ci-fixture-test",
    )

    diagnostics = validate_content_bundle(
        db_path=db_path,
        manifest_path=manifest_path,
        data_dir=CI_FIXTURE_DATA_DIR,
    )

    assert diagnostics.ok is True
    assert diagnostics.corpus_version == "ci-fixture-test"
    assert {check.table for check in diagnostics.table_checks} == {
        "content_manifest",
        "source_documents",
        "nomenclature_nodes",
        "explanatory_notes",
        "taric_measures",
        "trade_agreements",
        "agreement_aliases",
        "agreement_articles",
        "origin_psr_rules",
        "origin_core_rules",
        "origin_content_chunks",
        "origin_content_chunks_fts",
    }
    assert diagnostics.origin_chunk_count is not None
    assert diagnostics.origin_fts_count == diagnostics.origin_chunk_count
    assert diagnostics.row_counts["origin_content_chunks"] == diagnostics.origin_chunk_count
    assert diagnostics.manifest_row_counts["taric_measures"] == diagnostics.row_counts["taric_measures"]
    assert diagnostics.blocking_issue_count == 0
    assert diagnostics.source_checksum_checks
    assert diagnostics.agreement_coverage
    assert any(report.status == "full" for report in diagnostics.agreement_coverage)
    assert diagnostics.taric_measure_coverage.total_measure_count >= 1
    assert diagnostics.taric_measure_coverage.add_cvd_count >= 1
    assert diagnostics.taric_measure_coverage.quota_count >= 1

    manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest_payload["taric_measure_count"] == diagnostics.row_counts["taric_measures"]
