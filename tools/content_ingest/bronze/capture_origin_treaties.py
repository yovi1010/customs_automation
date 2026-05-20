"""Capture raw origin treaty sources into bronze storage."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

DEFAULT_USER_AGENT = "customs-assistant-content-ingest/0.1"
DEFAULT_ACCEPT = (
    "application/zip,application/xhtml+xml,text/html,application/xml,"
    "application/pdf,*/*"
)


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
        source_title: Optional official source title.
        parser_profile: Optional silver parser profile for this source.
        content_type: Source media type, when known.
        captured_at: Capture timestamp.
    """

    source_path: str
    captured_path: str
    sha256: str
    byte_count: int
    agreement_slug: str | None = None
    display_name: str | None = None
    source_url: str | None = None
    source_title: str | None = None
    parser_profile: str | None = None
    content_type: str | None = None
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class OriginTreatySourceSpec(BaseModel):
    """Official origin treaty source to download into bronze storage.

    Args:
        url: Official source URL.
        agreement_slug: Canonical agreement slug.
        display_name: Human-readable agreement name.
        parser_profile: Silver parser profile for this source.
        source_title: Human-readable official source title.
        filename: Optional deterministic bronze filename stem or name.
    """

    url: str
    agreement_slug: str | None = None
    display_name: str | None = None
    parser_profile: str | None = None
    source_title: str | None = None
    filename: str | None = None


class OriginTreatySourceSpecManifest(BaseModel):
    """Manifest listing official origin treaty sources to capture.

    Args:
        source_family: Source family identifier.
        sources: Official source specifications.
    """

    source_family: str = "origin_treaty_official_sources"
    sources: list[OriginTreatySourceSpec] = Field(default_factory=list)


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
    source_title: str | None = None,
    parser_profile: str | None = None,
) -> OriginTreatyBronzeManifest:
    """Copy raw treaty source files into bronze storage and checksum them.

    Args:
        source_paths: Local raw treaty source files to capture.
        output_dir: Destination bronze directory.
        agreement_slug: Optional agreement slug applied to each source.
        display_name: Optional agreement display name applied to each source.
        source_url: Optional official source URL applied to each source.
        source_title: Optional official source title applied to each source.
        parser_profile: Optional silver parser profile applied to each source.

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
                source_title=source_title,
                parser_profile=parser_profile,
                content_type=_content_type_for_path(resolved_source),
            )
        )

    return OriginTreatyBronzeManifest(sources=sources)


async def capture_origin_treaty_source_urls(
    source_specs: list[OriginTreatySourceSpec],
    output_dir: Path,
    timeout_seconds: float = 60.0,
    user_agent: str = DEFAULT_USER_AGENT,
) -> OriginTreatyBronzeManifest:
    """Download official treaty source URLs into bronze storage.

    Args:
        source_specs: Official source specifications to fetch.
        output_dir: Destination bronze directory.
        timeout_seconds: HTTP timeout in seconds.
        user_agent: HTTP User-Agent header.

    Returns:
        Bronze manifest containing captured paths and checksums.

    Raises:
        httpx.HTTPError: If an official source cannot be fetched.
        ValueError: If an official source returns an empty response.
    """

    output_dir.mkdir(parents=True, exist_ok=True)
    sources: list[CapturedOriginTreatySource] = []
    headers = {"Accept": DEFAULT_ACCEPT, "User-Agent": user_agent}
    async with httpx.AsyncClient(
        timeout=timeout_seconds,
        follow_redirects=True,
        headers=headers,
    ) as client:
        for spec in source_specs:
            response = await client.get(spec.url)
            response.raise_for_status()
            content = response.content
            if not content:
                raise ValueError(f"official source returned no content: {spec.url}")
            challenge_probe = content[:4096].lower()
            if (
                response.status_code == 202
                or b"awswaf" in challenge_probe
                or b"not a robot" in challenge_probe
            ):
                raise ValueError(
                    "official source returned an anti-bot challenge instead of "
                    f"content: {spec.url}"
                )
            checksum = hashlib.sha256(content).hexdigest()
            content_type = response.headers.get("content-type")
            captured_path = output_dir / _captured_url_filename(
                spec=spec,
                checksum=checksum,
                content_type=content_type,
            )
            captured_path.write_bytes(content)
            sources.append(
                CapturedOriginTreatySource(
                    source_path=spec.url,
                    captured_path=str(captured_path),
                    sha256=checksum,
                    byte_count=len(content),
                    agreement_slug=spec.agreement_slug,
                    display_name=spec.display_name,
                    source_url=spec.url,
                    source_title=spec.source_title,
                    parser_profile=spec.parser_profile,
                    content_type=content_type,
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
    parser.add_argument("sources", nargs="*", help="Raw local treaty source files")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--manifest", default="origin_treaty_manifest.json")
    parser.add_argument("--agreement-slug")
    parser.add_argument("--display-name")
    parser.add_argument("--source-url")
    parser.add_argument("--source-title")
    parser.add_argument("--parser-profile")
    parser.add_argument(
        "--url",
        action="append",
        default=[],
        help="Official treaty source URL to download into bronze storage",
    )
    parser.add_argument(
        "--source-manifest",
        action="append",
        default=[],
        help="JSON manifest listing official treaty source URLs",
    )
    parser.add_argument("--timeout-seconds", type=float, default=60.0)
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    source_specs = _source_specs_from_args(args)
    local_manifest = (
        capture_origin_treaty_sources(
            source_paths=[Path(source) for source in args.sources],
            output_dir=output_dir,
            agreement_slug=args.agreement_slug,
            display_name=args.display_name,
            source_url=args.source_url,
            source_title=args.source_title,
            parser_profile=args.parser_profile,
        )
        if args.sources
        else OriginTreatyBronzeManifest()
    )
    url_manifest = (
        asyncio.run(
            capture_origin_treaty_source_urls(
                source_specs=source_specs,
                output_dir=output_dir,
                timeout_seconds=args.timeout_seconds,
                user_agent=args.user_agent,
            )
        )
        if source_specs
        else OriginTreatyBronzeManifest()
    )
    manifest = OriginTreatyBronzeManifest(
        sources=[*local_manifest.sources, *url_manifest.sources]
    )
    if not manifest.sources:
        parser.error("provide at least one local source, --url, or --source-manifest")
    manifest_path = output_dir / args.manifest
    write_origin_treaty_manifest(manifest, manifest_path)
    print(json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True))
    return 0


def _source_specs_from_args(args: argparse.Namespace) -> list[OriginTreatySourceSpec]:
    specs: list[OriginTreatySourceSpec] = []
    for manifest_path in [Path(path) for path in args.source_manifest]:
        specs.extend(load_origin_treaty_source_specs(manifest_path).sources)
    for url in args.url:
        specs.append(
            OriginTreatySourceSpec(
                url=url,
                agreement_slug=args.agreement_slug,
                display_name=args.display_name,
                parser_profile=args.parser_profile,
                source_title=args.source_title,
            )
        )
    return specs


def load_origin_treaty_source_specs(
    manifest_path: Path,
) -> OriginTreatySourceSpecManifest:
    """Load official origin treaty source specifications.

    Args:
        manifest_path: JSON source manifest path.

    Returns:
        Parsed source specification manifest.
    """

    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    return OriginTreatySourceSpecManifest.model_validate(payload)


def _captured_filename(source_path: Path, checksum: str) -> str:
    suffix = source_path.suffix or ".bin"
    return f"{source_path.stem}_{checksum[:12]}{suffix}"


def _captured_url_filename(
    spec: OriginTreatySourceSpec,
    checksum: str,
    content_type: str | None,
) -> str:
    if spec.filename:
        configured = Path(spec.filename)
        suffix = configured.suffix or _suffix_for_content_type(content_type)
        stem = configured.stem
    else:
        stem = _slug_filename(
            "-".join(
                part
                for part in (
                    spec.agreement_slug,
                    spec.parser_profile,
                    spec.source_title,
                )
                if part
            )
            or spec.url
        )
        suffix = _suffix_for_content_type(content_type)
    return f"{stem}_{checksum[:12]}{suffix}"


def _suffix_for_content_type(content_type: str | None) -> str:
    value = (content_type or "").lower()
    if "zip" in value:
        return ".zip"
    if "pdf" in value:
        return ".pdf"
    if "html" in value:
        return ".html"
    if "xml" in value:
        return ".xml"
    if "json" in value:
        return ".json"
    return ".bin"


def _content_type_for_path(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in {".html", ".htm"}:
        return "text/html"
    if suffix == ".pdf":
        return "application/pdf"
    if suffix == ".zip":
        return "application/zip"
    if suffix == ".xml":
        return "application/xml"
    if suffix == ".xhtml":
        return "application/xhtml+xml"
    if suffix == ".json":
        return "application/json"
    if suffix == ".jsonl":
        return "application/jsonl"
    if suffix == ".txt":
        return "text/plain"
    return None


def _slug_filename(value: str) -> str:
    cleaned = "".join(char.lower() if char.isalnum() else "-" for char in value)
    return "-".join(part for part in cleaned.split("-") if part)[:120] or "origin-treaty"


if __name__ == "__main__":
    raise SystemExit(main())
