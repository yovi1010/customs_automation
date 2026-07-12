from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION = (ROOT / "src", ROOT / "app")
COMPATIBILITY_BOUNDARY = {
    "src/customs_assistant/batch/declaration_lines.py",
    "src/customs_assistant/batch/document_intelligence/models.py",
    "src/customs_assistant/batch/document_intelligence/__init__.py",
    "src/customs_assistant/batch/document_intelligence/review_state.py",
    "src/customs_assistant/batch/document_intelligence/legacy_link_migration.py",
}


def test_legacy_filename_link_access_is_confined_to_reviewed_boundary() -> None:
    offenders: list[str] = []
    for root in PRODUCTION:
        for path in root.rglob("*.py"):
            relative = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            uses_legacy = any(
                (
                    isinstance(node, ast.Attribute)
                    and node.attr in {"document_links", "source_filename", "target_filename"}
                )
                or (isinstance(node, ast.Name) and node.id == "DocumentLink")
                or (isinstance(node, ast.alias) and node.name == "DocumentLink")
                for node in ast.walk(tree)
            )
            if uses_legacy and relative not in COMPATIBILITY_BOUNDARY:
                offenders.append(relative)
    assert offenders == []


def test_graph_downstream_modules_do_not_import_legacy_contract() -> None:
    protected = (
        "src/customs_assistant/batch/domain_dossiers.py",
        "src/customs_assistant/batch/domain_readiness.py",
        "src/customs_assistant/batch/document_intelligence/snapshots.py",
        "app/routes/batch_review_surface.py",
        "src/customs_assistant/misv/bg415a/snapshot_export.py",
    )
    for relative in protected:
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "DocumentLink" not in text
        assert ".document_links" not in text


def test_live_normalization_boundaries_do_not_call_legacy_projection() -> None:
    for relative in (
        "src/customs_assistant/batch/decision_pipeline.py",
        "src/customs_assistant/batch/document_intelligence/validation.py",
    ):
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "project_bundle_links_for_legacy_normalizer" not in text
