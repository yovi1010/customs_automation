"""Compile the bundled MISV BG415A XML Schema."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

from defusedxml import ElementTree
from lxml import etree
from pydantic import BaseModel, Field

from customs_assistant.misv.release_manifest import (
    load_misv_release_manifest,
    verify_misv_release_manifest,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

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


class Bg415AXsdValidationError(BaseModel):
    """Single reviewable BG415A XSD validation error."""

    line: int | None = None
    column: int | None = None
    message: str
    schema_context: str | None = None
    validator_domain: str | None = None
    validator_type: str | None = None
    level: str | None = None


class Bg415AXsdValidationResult(BaseModel):
    """Reviewable result of validating BG415A XML against the bundled schema."""

    schema_version: str = MISV_SCHEMA_VERSION
    root_schema: str = ROOT_SCHEMA
    valid: bool
    message: str
    source_path: str | None = None
    errors: tuple[Bg415AXsdValidationError, ...] = Field(default_factory=tuple)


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
            raise MisvBg415ASchemaBundleError(f"Missing MISV BG415A schema file: {relative_path.as_posix()}.")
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
        if schema_dir is None:
            _verify_bundled_release(xsd_dir)
        schema_files = collect_bg415a_schema_files(xsd_dir, root_schema=root_schema)
        _compile_bg415a_xml_schema(xsd_dir, root_schema=root_schema)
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


def validate_bg415a_xml(
    xml_bytes: bytes | str,
    *,
    source_path: str | Path | None = None,
    schema_dir: Path | None = None,
    root_schema: str = ROOT_SCHEMA,
) -> Bg415AXsdValidationResult:
    """Validate BG415A XML content against the bundled MISV 5.07 schema.

    Args:
        xml_bytes: XML instance bytes or text to validate.
        source_path: Optional display path for review/audit output.
        schema_dir: Optional filesystem directory containing the schema bundle.
        root_schema: Root schema filename to validate against.

    Returns:
        Structured validation result suitable for later readiness issue conversion.
    """

    xsd_dir = schema_dir or bundled_bg415a_xsd_dir()
    display_path = str(source_path) if source_path is not None else None
    try:
        if schema_dir is None:
            _verify_bundled_release(xsd_dir)
        collect_bg415a_schema_files(xsd_dir, root_schema=root_schema)
        schema = _compile_bg415a_xml_schema(xsd_dir, root_schema=root_schema)
    except MisvBg415ASchemaBundleError as exc:
        return _validation_result(
            root_schema=root_schema,
            valid=False,
            message="Schema compilation: FAIL",
            source_path=display_path,
            errors=(
                Bg415AXsdValidationError(
                    message=str(exc),
                    schema_context=f"MISV {MISV_SCHEMA_VERSION} / {root_schema}",
                ),
            ),
        )
    except (OSError, etree.XMLSyntaxError, etree.XMLSchemaParseError) as exc:
        return _validation_result(
            root_schema=root_schema,
            valid=False,
            message="Schema compilation: FAIL",
            source_path=display_path,
            errors=_validation_errors_from_exception(
                exc,
                schema_context=f"MISV {MISV_SCHEMA_VERSION} / {root_schema}",
            ),
        )

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    payload = xml_bytes.encode("utf-8") if isinstance(xml_bytes, str) else xml_bytes
    try:
        document = etree.fromstring(payload, parser=parser, base_url=display_path)
    except etree.XMLSyntaxError as exc:
        return _validation_result(
            root_schema=root_schema,
            valid=False,
            message="Validation: FAIL",
            source_path=display_path,
            errors=_validation_errors_from_exception(exc, schema_context=display_path),
        )

    if schema.validate(document):
        return _validation_result(
            root_schema=root_schema,
            valid=True,
            message="Validation: PASS",
            source_path=display_path,
        )
    errors = tuple(_validation_error_from_log_entry(entry) for entry in schema.error_log)
    if not errors:
        errors = (
            Bg415AXsdValidationError(
                message="BG415A XML did not validate against the bundled schema.",
                schema_context=f"MISV {MISV_SCHEMA_VERSION} / {root_schema}",
            ),
        )
    return _validation_result(
        root_schema=root_schema,
        valid=False,
        message="Validation: FAIL",
        source_path=display_path,
        errors=errors,
    )


def _verify_bundled_release(xsd_dir: Path) -> None:
    release_root = xsd_dir.parent
    manifest = load_misv_release_manifest(release_root / "release_manifest.json")
    verification = verify_misv_release_manifest(manifest, artifact_root=release_root)
    if not verification.valid:
        issue_codes = ", ".join(f"{item.artifact_id}:{item.code}" for item in verification.issues)
        raise MisvBg415ASchemaBundleError(f"MISV release manifest verification failed: {issue_codes}.")


def validate_bg415a_xml_file(
    xml_path: str | Path,
    *,
    schema_dir: Path | None = None,
    root_schema: str = ROOT_SCHEMA,
) -> Bg415AXsdValidationResult:
    """Validate a BG415A XML file against the bundled MISV 5.07 schema."""

    path = Path(xml_path)
    try:
        xml_bytes = path.read_bytes()
    except OSError as exc:
        return _validation_result(
            root_schema=root_schema,
            valid=False,
            message="Unable to read XML file.",
            source_path=str(path),
            errors=(
                Bg415AXsdValidationError(
                    message=f"Unable to read XML file {path}: {exc}",
                    schema_context=str(path),
                ),
            ),
        )
    return validate_bg415a_xml(
        xml_bytes,
        source_path=path,
        schema_dir=schema_dir,
        root_schema=root_schema,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the BG415A XSD validator CLI."""

    parser = argparse.ArgumentParser(description="Validate BG415A XML against the bundled MISV 5.07 schema.")
    parser.add_argument(
        "xml_path",
        nargs="?",
        help="BG415A XML file to validate. Omit only when using --compile-only.",
    )
    parser.add_argument(
        "--compile-only",
        action="store_true",
        help="Compile BG415A.xsd and exit without validating an XML instance.",
    )
    args = parser.parse_args(argv)

    if args.compile_only:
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

    if args.xml_path is None:
        parser.error("XML path is required unless --compile-only is used.")

    validation_result = validate_bg415a_xml_file(args.xml_path)
    print(f"Schema: MISV {validation_result.schema_version} / {validation_result.root_schema}")
    if validation_result.valid:
        print("Validation: PASS")
        return 0

    print("Validation: FAIL")
    error = validation_result.errors[0] if validation_result.errors else None
    if error is None:
        print(f"Message: {validation_result.message}")
    else:
        print(f"Line: {_display_position(error.line)}")
        print(f"Column: {_display_position(error.column)}")
        print(f"Message: {error.message}")
        if error.schema_context:
            print(f"Schema Context: {error.schema_context}")
    return 1


def _compile_bg415a_xml_schema(xsd_dir: Path, *, root_schema: str) -> etree.XMLSchema:
    root_path = xsd_dir / _normalize_relative_schema_path(root_schema)
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    root_document = etree.parse(str(root_path), parser)
    return etree.XMLSchema(root_document)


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


def _validation_result(
    *,
    root_schema: str,
    valid: bool,
    message: str,
    source_path: str | None = None,
    errors: tuple[Bg415AXsdValidationError, ...] = (),
) -> Bg415AXsdValidationResult:
    return Bg415AXsdValidationResult(
        root_schema=root_schema,
        valid=valid,
        message=message,
        source_path=source_path,
        errors=errors,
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
        raise MisvBg415ASchemaBundleError(f"Unsafe MISV BG415A schema reference: {schema_location}.")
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
        raise MisvBg415ASchemaBundleError(f"MISV BG415A schema reference escapes bundle: {schema_location}.") from exc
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
        return tuple(f"line {entry.line}, column {entry.column}: {entry.message}" for entry in error_log)
    text = str(exc).strip()
    return (text or exc.__class__.__name__,)


def _validation_errors_from_exception(
    exc: Exception,
    *,
    schema_context: str | None,
) -> tuple[Bg415AXsdValidationError, ...]:
    error_log = getattr(exc, "error_log", None)
    if error_log:
        return tuple(_validation_error_from_log_entry(entry) for entry in error_log)

    line: int | None = None
    column: int | None = None
    position = getattr(exc, "position", None)
    if position:
        line = int(position[0])
        column = int(position[1])
    text = str(exc).strip()
    return (
        Bg415AXsdValidationError(
            line=line,
            column=column,
            message=text or exc.__class__.__name__,
            schema_context=schema_context,
        ),
    )


def _validation_error_from_log_entry(entry: etree._LogEntry) -> Bg415AXsdValidationError:
    return Bg415AXsdValidationError(
        line=_positive_or_none(entry.line),
        column=_zero_or_positive_or_none(entry.column),
        message=entry.message,
        schema_context=_schema_context_from_log_entry(entry),
        validator_domain=entry.domain_name or None,
        validator_type=entry.type_name or None,
        level=entry.level_name or None,
    )


def _schema_context_from_log_entry(entry: etree._LogEntry) -> str | None:
    context: list[str] = []
    if entry.path:
        context.append(f"path={entry.path}")
    if entry.type_name:
        context.append(f"type={entry.type_name}")
    if entry.domain_name:
        context.append(f"domain={entry.domain_name}")
    if entry.filename:
        context.append(f"file={entry.filename}")
    return "; ".join(context) or None


def _positive_or_none(value: int) -> int | None:
    return value if value > 0 else None


def _zero_or_positive_or_none(value: int) -> int | None:
    return value if value >= 0 else None


def _display_position(value: int | None) -> str:
    return str(value) if value is not None else "unknown"


if __name__ == "__main__":
    raise SystemExit(main())
