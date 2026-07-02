from __future__ import annotations

import hashlib
import shutil
from importlib import resources
from pathlib import Path
from xml.etree import ElementTree

from customs_assistant.misv.bg415a.xsd_validator import (
    ROOT_SCHEMA,
    SCHEMA_PACKAGE,
    bundled_bg415a_xsd_dir,
    collect_bg415a_schema_files,
    compile_bg415a_schema,
)


EXPECTED_SCHEMA_FILES = {
    "BG415A.xsd",
    "authreq8f.xsd",
    "auto-elements.xsd",
    "common-elements.xsd",
    "complex_types.xsd",
    "cusdec.xsd",
    "types.xsd",
    "xmldsig-core-schema.xsd",
}


def test_bg415a_schema_compiles_from_package_resources() -> None:
    result = compile_bg415a_schema()

    assert result.compiled is True
    assert result.schema_version == "5.07"
    assert result.root_schema == ROOT_SCHEMA
    assert result.message == "Schema compilation: OK"
    assert set(result.schema_files) == EXPECTED_SCHEMA_FILES


def test_bg415a_schema_imports_resolve_relative_paths() -> None:
    schema_dir = bundled_bg415a_xsd_dir()
    schema_files = collect_bg415a_schema_files(schema_dir)

    assert set(path.as_posix() for path in schema_files) == EXPECTED_SCHEMA_FILES
    for relative_path in schema_files:
        document = ElementTree.parse(schema_dir / relative_path)
        for child in document.getroot():
            schema_location = child.attrib.get("schemaLocation")
            if not schema_location:
                continue
            assert not Path(schema_location).is_absolute()
            assert ".." not in Path(schema_location).parts
            assert (schema_dir / relative_path.parent / schema_location).is_file()


def test_bg415a_schema_checksum_manifest_matches() -> None:
    schema_root = Path(str(resources.files(SCHEMA_PACKAGE)))
    manifest = _read_checksum_manifest(schema_root / "checksums.sha256")

    assert set(manifest) == {f"xsd/{name}" for name in EXPECTED_SCHEMA_FILES}
    for relative_path, expected_digest in manifest.items():
        digest = hashlib.sha256((schema_root / relative_path).read_bytes()).hexdigest()
        assert digest == expected_digest


def test_bg415a_schema_compile_missing_file_reports_clear_error(tmp_path: Path) -> None:
    schema_copy = tmp_path / "xsd"
    shutil.copytree(bundled_bg415a_xsd_dir(), schema_copy)
    (schema_copy / "types.xsd").unlink()

    result = compile_bg415a_schema(schema_copy)

    assert result.compiled is False
    assert "Missing MISV BG415A schema file" in result.message
    assert "types.xsd" in result.message
    assert "referenced by" in result.message


def _read_checksum_manifest(manifest_path: Path) -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        digest, relative_path = line.split("  ", maxsplit=1)
        rows[relative_path] = digest
    return rows
