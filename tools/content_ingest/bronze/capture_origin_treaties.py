"""Capture raw origin treaty sources into bronze storage."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field


class CapturedOriginTreatySource(BaseModel):
    """Captured raw treaty source metadata.

    Args:
        source_path: Original local source path.
        captured_path: Bronze copy path.
        sha256: SHA-256 checksum of the captured bytes.
        byte_count: Captured source size in bytes.
        agreement_slug: Optional agreement slug associated with the source.
        display_name: Optional agreement display name.
        source_url: Optional official source URL.
        captured_at: Capture timestamp.
    """

    source_path: str
    captured_path: str
    sha256: str
    byte_count: int
    agreement_slug: str | None = None
    display_name: str | None = None
    source_url: str | None = None
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class OriginTreatyBronzeManifest(BaseModel):
    """Manifest for repeatable bronze origin treaty capture.

    Args:
        source_family: Source family identifier.
        generated_at: Manifest generation timestamp.
        sources: Captured raw source records.
    """

    source_family: str = "origin_treaty"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    sources: list[CapturedOriginTreatySource] = Field(default_factory=list)


def capture_origin_treaty_sources(
    source_paths: list[Path],
    output_dir: Path,
    agreement_slug: str | None = None,
    display_name: str | None = None,
    source_url: str | None = None,
) -> OriginTreatyBronzeManifest:
    """Copy raw treaty source files into bronze storage and checksum them.

    Args:
        source_paths: Local raw treaty source files to capture.
        output_dir: Destination bronze directory.
        agreement_slug: Optional agreement slug applied to each source.
        display_name: Optional agreement display name applied to each source.
        source_url: Optional official source URL applied to each source.

    Returns:
        Bronze manifest containing captured paths and SHA-256 checksums.

    Raises:
        FileNotFoundError: If a source file does not exist.
        IsADirectoryError: If a source path is a directory.
    """

    output_dir.mkdir(parents=True, exist_ok=True)
    sources: list[CapturedOriginTreatySource] = []
    for source_path in source_paths:
        resolved_source = source_path.resolve()
        if not resolved_source.exists():
            raise FileNotFoundError(str(resolved_source))
        if resolved_source.is_dir():
            raise IsADirectoryError(str(resolved_source))

        content = resolved_source.read_bytes()
        checksum = hashlib.sha256(content).hexdigest()
        captured_name = _captured_filename(resolved_source, checksum)
        captured_path = output_dir / captured_name
        captured_path.write_bytes(content)
        sources.append(
            CapturedOriginTreatySource(
                source_path=str(resolved_source),
                captured_path=str(captured_path),
                sha256=checksum,
                byte_count=len(content),
                agreement_slug=agreement_slug,
                display_name=display_name,
                source_url=source_url,
            )
        )

    return OriginTreatyBronzeManifest(sources=sources)


def write_origin_treaty_manifest(
    manifest: OriginTreatyBronzeManifest,
    manifest_path: Path,
) -> None:
    """Write a bronze origin treaty manifest as JSON.

    Args:
        manifest: Manifest to serialize.
        manifest_path: Destination JSON path.

    Returns:
        None.
    """

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    """Run the bronze origin treaty capture helper.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", help="Raw local treaty source files")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--manifest", default="origin_treaty_manifest.json")
    parser.add_argument("--agreement-slug")
    parser.add_argument("--display-name")
    parser.add_argument("--source-url")
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    manifest = capture_origin_treaty_sources(
        source_paths=[Path(source) for source in args.sources],
        output_dir=output_dir,
        agreement_slug=args.agreement_slug,
        display_name=args.display_name,
        source_url=args.source_url,
    )
    manifest_path = output_dir / args.manifest
    write_origin_treaty_manifest(manifest, manifest_path)
    print(json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True))
    return 0


def _captured_filename(source_path: Path, checksum: str) -> str:
    suffix = source_path.suffix or ".bin"
    return f"{source_path.stem}_{checksum[:12]}{suffix}"


if __name__ == "__main__":
    raise SystemExit(main())
