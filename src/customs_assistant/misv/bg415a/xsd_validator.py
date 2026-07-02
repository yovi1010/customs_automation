"""Compile the bundled MISV BG415A XML Schema."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path, PurePosixPath
from typing import Final, Sequence

from defusedxml import ElementTree
from lxml import etree
from pydantic import BaseModel, Field

MISV_SCHEMA_VERSION: Final = "5.07"
ROOT_SCHEMA: Final = "BG415A.xsd"
SCHEMA_PACKAGE: Final = "customs_assistant.misv.schemas.misv_5_07"
SCHEMA_XSD_DIRNAME: Final = "xsd"
XSD_NAMESPACE: Final = "http://www.w3.org/2001/XMLSchema"


class MisvBg415ASchemaError(RuntimeError):
    """Base error for MISV BG415A schema bundle failures."""


class MisvBg415ASchemaBundleError(MisvBg415ASchemaError):
    """Raised when a schema resource is missing or cannot be inspected."""


class Bg415ASchemaCompilationResult(BaseModel):
    """Result of compiling the MISV BG415A root schema."""

    schema_version: str = MISV_SCHEMA_VERSION
    root_schema: str = ROOT_SCHEMA
    compiled: bool
    message: str
    schema_files: tuple[str, ...] = Field(default_factory=tuple)
    checksums: tuple[str, ...] = Field(default_factory=tuple)
    errors: tuple[str, ...] = Field(default_factory=tuple)


def bundled_bg415a_xsd_dir() -> Path:
    """Return the bundled MISV 5.07 BG415A XSD directory."""

    from importlib import resources

    return Path(str(resources.files(SCHEMA_PACKAGE).joinpath(SCHEMA_XSD_DIRNAME)))


def collect_bg415a_schema_files(
    schema_dir: Path | None = None,
    *,
    root_schema: str = ROOT_SCHEMA,
) -> tuple[Path, ...]:
    """Return the relative XSD dependency graph for the BG415A root schema.

    Args:
        schema_dir: Optional filesystem directory containing the schema bundle.
        root_schema: Root schema filename to inspect.

    Returns:
        Relative XSD paths needed to compile the root schema.

    Raises:
        MisvBg415ASchemaBundleError: If a referenced schema file is missing or unsafe.
    """

    xsd_dir = schema_dir or bundled_bg415a_xsd_dir()
    seen: set[Path] = set()
    pending: list[Path] = [_normalize_relative_schema_path(root_schema)]

    while pending:
        relative_path = pending.pop()
        if relative_path in seen:
            continue
        schema_path = xsd_dir / relative_path
        if not schema_path.is_file():
            raise MisvBg415ASchemaBundleError(
                f"Missing MISV BG415A schema file: {relative_path.as_posix()}."
            )
        seen.add(relative_path)
        try:
            document = ElementTree.parse(schema_path)
        except ElementTree.ParseError as exc:
            raise MisvBg415ASchemaBundleError(
                f"Unable to parse MISV BG415A schema file {relative_path.as_posix()}: {exc}."
            ) from exc
        for schema_location in _schema_locations(document.getroot()):
            child_path = _resolve_relative_schema_path(
                schema_dir=xsd_dir,
                current_schema=relative_path,
                schema_location=schema_location,
            )
            if child_path not in seen:
                pending.append(child_path)

    return tuple(sorted(seen, key=lambda path: path.as_posix()))


def compile_bg415a_schema(
    schema_dir: Path | None = None,
    *,
    root_schema: str = ROOT_SCHEMA,
) -> Bg415ASchemaCompilationResult:
    """Compile the BG415A schema bundle and return a reviewable result.

    Args:
        schema_dir: Optional filesystem directory containing the schema bundle.
        root_schema: Root schema filename to compile.

    Returns:
        Compilation result with clear errors instead of raw validator tracebacks.
    """

    xsd_dir = schema_dir or bundled_bg415a_xsd_dir()
    try:
        schema_files = collect_bg415a_schema_files(xsd_dir, root_schema=root_schema)
        root_path = xsd_dir / _normalize_relative_schema_path(root_schema)
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        root_document = etree.parse(str(root_path), parser)
        etree.XMLSchema(root_document)
    except MisvBg415ASchemaBundleError as exc:
        return _failed_result(root_schema=root_schema, message=str(exc))
    except (OSError, etree.XMLSyntaxError, etree.XMLSchemaParseError) as exc:
        errors = _lxml_error_messages(exc)
        return _failed_result(
            root_schema=root_schema,
            message=f"MISV BG415A schema compilation failed for {root_schema}.",
            errors=errors,
        )

    schema_file_names = tuple(path.as_posix() for path in schema_files)
    return Bg415ASchemaCompilationResult(
        root_schema=root_schema,
        compiled=True,
        message="Schema compilation: OK",
        schema_files=schema_file_names,
        checksums=_schema_checksums(xsd_dir, schema_files),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the BG415A XSD validator CLI."""

    parser = argparse.ArgumentParser(description="Compile the bundled MISV 5.07 BG415A schema.")
    parser.add_argument(
        "--compile-only",
        action="store_true",
        help="Compile BG415A.xsd and exit without validating an XML instance.",
    )
    args = parser.parse_args(argv)
    if not args.compile_only:
        parser.error("BGXML-01 supports only --compile-only.")

    result = compile_bg415a_schema()
    print(f"MISV schema version: {result.schema_version}")
    print(f"Root schema: {result.root_schema}")
    if result.compiled:
        print("Schema compilation: OK")
        return 0

    print("Schema compilation: FAIL")
    for error in result.errors or (result.message,):
        print(f"Error: {error}", file=sys.stderr)
    return 1


def _failed_result(
    *,
    root_schema: str,
    message: str,
    errors: tuple[str, ...] | None = None,
) -> Bg415ASchemaCompilationResult:
    return Bg415ASchemaCompilationResult(
        root_schema=root_schema,
        compiled=False,
        message=message,
        errors=errors or (message,),
    )


def _schema_locations(root: ElementTree.Element) -> tuple[str, ...]:
    locations: list[str] = []
    for child in root:
        if child.tag in {f"{{{XSD_NAMESPACE}}}include", f"{{{XSD_NAMESPACE}}}import"}:
            schema_location = child.attrib.get("schemaLocation", "").strip()
            if schema_location:
                locations.append(schema_location)
    return tuple(locations)


def _normalize_relative_schema_path(schema_location: str) -> Path:
    normalized = PurePosixPath(schema_location.replace("\\", "/"))
    if normalized.is_absolute() or ".." in normalized.parts:
        raise MisvBg415ASchemaBundleError(
            f"Unsafe MISV BG415A schema reference: {schema_location}."
        )
    return Path(*normalized.parts)


def _resolve_relative_schema_path(
    *,
    schema_dir: Path,
    current_schema: Path,
    schema_location: str,
) -> Path:
    child_relative_path = current_schema.parent / _normalize_relative_schema_path(schema_location)
    child_path = schema_dir / child_relative_path
    try:
        child_path.resolve().relative_to(schema_dir.resolve())
    except ValueError as exc:
        raise MisvBg415ASchemaBundleError(
            f"MISV BG415A schema reference escapes bundle: {schema_location}."
        ) from exc
    if not child_path.is_file():
        raise MisvBg415ASchemaBundleError(
            "Missing MISV BG415A schema file: "
            f"{child_relative_path.as_posix()} referenced by {current_schema.as_posix()}."
        )
    return child_relative_path


def _schema_checksums(schema_dir: Path, schema_files: tuple[Path, ...]) -> tuple[str, ...]:
    checksums: list[str] = []
    for relative_path in schema_files:
        digest = hashlib.sha256((schema_dir / relative_path).read_bytes()).hexdigest()
        checksums.append(f"{digest}  {relative_path.as_posix()}")
    return tuple(checksums)


def _lxml_error_messages(exc: Exception) -> tuple[str, ...]:
    error_log = getattr(exc, "error_log", None)
    if error_log:
        return tuple(
            f"line {entry.line}, column {entry.column}: {entry.message}"
            for entry in error_log
        )
    text = str(exc).strip()
    return (text or exc.__class__.__name__,)


if __name__ == "__main__":
    raise SystemExit(main())
