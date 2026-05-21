"""Download official TARIC daily publication ZIPs into bronze storage."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, Field

DEFAULT_USER_AGENT = "customs-assistant-content-ingest/0.1"
DEFAULT_LISTING_URL = "https://ec.europa.eu/taxation_customs/dds2/taric/daily_publications.jsp?Lang=en"
DEFAULT_MANIFEST_NAME = "taric_daily_publications_manifest.json"
ZIP_FILENAME_RE = re.compile(r"\bTARIC_\d{8}_\d{4}\.zip\b", re.IGNORECASE)


class TaricDailyPublication(BaseModel):
    """Official daily TARIC publication listed by DDS2.

    Args:
        publication_date: Source publication timestamp text.
        publication_datetime: Parsed publication timestamp.
        publication_file: Official ZIP filename.
        download_url: Official DDS2 download URL.

    Raises:
        pydantic.ValidationError: If supplied field values do not match the model schema.
    """

    publication_date: str
    publication_datetime: datetime
    publication_file: str
    download_url: str


class CapturedTaricDailyPublication(BaseModel):
    """Captured or detected TARIC daily publication metadata.

    Args:
        publication_date: Source publication timestamp text.
        publication_file: Official ZIP filename.
        download_url: Official DDS2 download URL.
        captured_path: Local bronze ZIP path, relative to the output directory when possible.
        sha256: SHA-256 checksum of the captured ZIP bytes.
        byte_count: Captured ZIP size in bytes.
        content_type: HTTP content type returned for the ZIP.
        http_status_code: HTTP status code returned for the ZIP.
        fetched_at: UTC timestamp when the ZIP was captured.
        status: Capture status for this run.

    Raises:
        pydantic.ValidationError: If supplied field values do not match the model schema.
    """

    publication_date: str
    publication_file: str
    download_url: str
    captured_path: str | None = None
    sha256: str | None = None
    byte_count: int = 0
    content_type: str | None = None
    http_status_code: int | None = None
    fetched_at: datetime | None = None
    status: Literal["downloaded", "existing", "pending"] = "downloaded"


class TaricDailyPublicationManifest(BaseModel):
    """Bronze manifest for TARIC daily publication ZIP capture.

    Args:
        source_family: Source family identifier.
        generated_at: UTC manifest generation timestamp.
        listing_url: Official DDS2 daily publication listing URL.
        listing_sha256: SHA-256 checksum of the listing HTML.
        listing_byte_count: Listing HTML size in bytes.
        listing_fetched_at: UTC timestamp when the listing was fetched.
        sources: Captured or detected daily publication records.

    Raises:
        pydantic.ValidationError: If supplied field values do not match the model schema.
    """

    source_family: str = "taric_daily_publications"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    listing_url: str
    listing_sha256: str | None = None
    listing_byte_count: int = 0
    listing_fetched_at: datetime | None = None
    sources: list[CapturedTaricDailyPublication] = Field(default_factory=list)


class _DailyPublicationHTMLParser(HTMLParser):
    def __init__(self, listing_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._listing_url = listing_url
        self._in_row = False
        self._in_cell = False
        self._cell_parts: list[str] = []
        self._row_cells: list[str] = []
        self._row_links: list[str] = []
        self.rows: list[tuple[list[str], list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "tr":
            self._in_row = True
            self._row_cells = []
            self._row_links = []
        elif self._in_row and tag.lower() == "td":
            self._in_cell = True
            self._cell_parts = []
        elif self._in_row and tag.lower() == "a":
            attrs_by_name = {name.lower(): value or "" for name, value in attrs}
            href = attrs_by_name.get("href", "")
            if href:
                self._row_links.append(_normalize_url(href, self._listing_url))

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "td" and self._in_cell:
            self._row_cells.append(_clean_text("".join(self._cell_parts)))
            self._in_cell = False
            self._cell_parts = []
        elif tag.lower() == "tr" and self._in_row:
            self.rows.append((self._row_cells, self._row_links))
            self._in_row = False
            self._row_cells = []
            self._row_links = []


def parse_daily_publications(html: str, *, listing_url: str = DEFAULT_LISTING_URL) -> list[TaricDailyPublication]:
    """Parse DDS2 daily-publication table HTML.

    Args:
        html: Raw DDS2 listing HTML.
        listing_url: Listing URL used to resolve relative download links.

    Returns:
        Parsed TARIC daily publication rows in source order.

    Raises:
        ValueError: If a row containing a TARIC ZIP entry has an invalid publication date.
    """

    parser = _DailyPublicationHTMLParser(listing_url)
    parser.feed(html)
    publications: list[TaricDailyPublication] = []
    for cells, links in parser.rows:
        if len(cells) < 2:
            continue
        filename_match = ZIP_FILENAME_RE.search(cells[1])
        if filename_match is None:
            continue
        download_url = next((link for link in links if "message=extract" in link), None)
        if download_url is None:
            continue
        publication_date = cells[0]
        publications.append(
            TaricDailyPublication(
                publication_date=publication_date,
                publication_datetime=_parse_publication_datetime(publication_date),
                publication_file=filename_match.group(0),
                download_url=download_url,
            )
        )
    return publications


async def fetch_daily_publication_listing(
    client: httpx.AsyncClient,
    listing_url: str = DEFAULT_LISTING_URL,
) -> tuple[str, int, str | None]:
    """Fetch the official DDS2 daily-publication listing page.

    Args:
        client: Shared async HTTP client.
        listing_url: Official DDS2 listing URL.

    Returns:
        Tuple of response text, HTTP status code, and content type.

    Raises:
        httpx.HTTPStatusError: If the listing returns an error status.
    """

    response = await client.get(listing_url)
    response.raise_for_status()
    return response.text, response.status_code, response.headers.get("content-type")


async def capture_daily_publications(
    output_dir: Path,
    *,
    manifest_path: Path | None = None,
    listing_url: str = DEFAULT_LISTING_URL,
    limit: int | None = None,
    since_date: date | None = None,
    force: bool = False,
    dry_run: bool = False,
    client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 60.0,
    user_agent: str = DEFAULT_USER_AGENT,
) -> TaricDailyPublicationManifest:
    """Capture new TARIC daily publication ZIPs into bronze storage.

    Args:
        output_dir: Destination bronze directory.
        manifest_path: Existing/new manifest path. Defaults under ``output_dir``.
        listing_url: Official DDS2 daily publications listing URL.
        limit: Optional maximum number of listed publications to consider.
        since_date: Optional first publication date to include.
        force: Whether to redownload files already present in the manifest.
        dry_run: Whether to list pending new files without downloading them.
        client: Optional shared async HTTP client for tests or orchestration.
        timeout_seconds: HTTP timeout in seconds when creating a client.
        user_agent: HTTP User-Agent header when creating a client.

    Returns:
        Updated bronze manifest with capture statuses.

    Raises:
        httpx.HTTPStatusError: If the listing or ZIP download returns an error status.
        ValueError: If a download does not return ZIP bytes.
    """

    output_dir.mkdir(parents=True, exist_ok=True)
    resolved_manifest_path = manifest_path or output_dir / DEFAULT_MANIFEST_NAME
    existing_manifest = load_daily_publication_manifest(resolved_manifest_path)
    close_client = client is None
    headers = {"User-Agent": user_agent, "Accept": "text/html,application/zip,*/*"}
    active_client = client or httpx.AsyncClient(
        headers=headers,
        timeout=timeout_seconds,
        follow_redirects=True,
    )
    try:
        listing_html, _, _ = await fetch_daily_publication_listing(active_client, listing_url)
        listing_fetched_at = datetime.now(UTC)
        publications = _filter_publications(
            parse_daily_publications(listing_html, listing_url=listing_url),
            limit=limit,
            since_date=since_date,
        )
        existing_by_file = {
            source.publication_file: source for source in existing_manifest.sources
        }
        captured_by_file = dict(existing_by_file)
        for publication in publications:
            existing = existing_by_file.get(publication.publication_file)
            if existing is not None and not force:
                captured_by_file[publication.publication_file] = existing.model_copy(
                    update={
                        "publication_date": publication.publication_date,
                        "download_url": publication.download_url,
                        "status": "existing",
                    }
                )
                continue
            if dry_run:
                captured_by_file[publication.publication_file] = CapturedTaricDailyPublication(
                    publication_date=publication.publication_date,
                    publication_file=publication.publication_file,
                    download_url=publication.download_url,
                    status="pending",
                )
                continue
            captured_by_file[publication.publication_file] = await _download_publication(
                client=active_client,
                publication=publication,
                output_dir=output_dir,
            )

        ordered_sources = [
            captured_by_file[publication.publication_file]
            for publication in publications
            if publication.publication_file in captured_by_file
        ]
        listed_files = {publication.publication_file for publication in publications}
        ordered_sources.extend(
            source
            for source in existing_manifest.sources
            if source.publication_file not in listed_files
        )
        return TaricDailyPublicationManifest(
            listing_url=listing_url,
            listing_sha256=_sha256_bytes(listing_html.encode("utf-8")),
            listing_byte_count=len(listing_html.encode("utf-8")),
            listing_fetched_at=listing_fetched_at,
            sources=ordered_sources,
        )
    finally:
        if close_client:
            await active_client.aclose()


def load_daily_publication_manifest(manifest_path: Path) -> TaricDailyPublicationManifest:
    """Load an existing TARIC daily publication manifest.

    Args:
        manifest_path: Manifest JSON path.

    Returns:
        Parsed manifest, or an empty manifest when the file does not exist.

    Raises:
        json.JSONDecodeError: If the existing manifest is not valid JSON.
        pydantic.ValidationError: If the existing manifest does not match the schema.
    """

    if not manifest_path.exists():
        return TaricDailyPublicationManifest(listing_url=DEFAULT_LISTING_URL)
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    return TaricDailyPublicationManifest.model_validate(payload)


def write_daily_publication_manifest(
    manifest: TaricDailyPublicationManifest,
    manifest_path: Path,
) -> None:
    """Write a TARIC daily publication bronze manifest.

    Args:
        manifest: Manifest to serialize.
        manifest_path: Destination JSON path.

    Returns:
        None.

    Raises:
        OSError: If the destination directory or manifest file cannot be written.
    """

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    """Run the TARIC daily publication downloader.

    Returns:
        Process exit code.

    Raises:
        SystemExit: If command-line arguments are invalid.
        httpx.HTTPStatusError: If the listing or ZIP download returns an error status.
        ValueError: If input dates are invalid or a download does not return ZIP bytes.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST_NAME)
    parser.add_argument("--listing-url", default=DEFAULT_LISTING_URL)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--since-date", help="YYYY-MM-DD")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--timeout-seconds", type=float, default=60.0)
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    manifest = asyncio.run(
        capture_daily_publications(
            output_dir=output_dir,
            manifest_path=output_dir / args.manifest,
            listing_url=args.listing_url,
            limit=args.limit,
            since_date=date.fromisoformat(args.since_date) if args.since_date else None,
            force=args.force,
            dry_run=args.dry_run,
            timeout_seconds=args.timeout_seconds,
            user_agent=args.user_agent,
        )
    )
    manifest_path = output_dir / args.manifest
    write_daily_publication_manifest(manifest, manifest_path)
    print(json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True))
    return 0


async def _download_publication(
    *,
    client: httpx.AsyncClient,
    publication: TaricDailyPublication,
    output_dir: Path,
) -> CapturedTaricDailyPublication:
    response = await client.get(publication.download_url)
    response.raise_for_status()
    content = response.content
    _validate_zip_response(publication, response, content)
    checksum = _sha256_bytes(content)
    captured_name = _captured_zip_filename(publication.publication_file, checksum)
    captured_path = output_dir / captured_name
    if not captured_path.exists():
        captured_path.write_bytes(content)
    return CapturedTaricDailyPublication(
        publication_date=publication.publication_date,
        publication_file=publication.publication_file,
        download_url=publication.download_url,
        captured_path=captured_name,
        sha256=checksum,
        byte_count=len(content),
        content_type=response.headers.get("content-type"),
        http_status_code=response.status_code,
        fetched_at=datetime.now(UTC),
        status="downloaded",
    )


def _filter_publications(
    publications: list[TaricDailyPublication],
    *,
    limit: int | None,
    since_date: date | None,
) -> list[TaricDailyPublication]:
    filtered = [
        publication
        for publication in publications
        if since_date is None or publication.publication_datetime.date() >= since_date
    ]
    if limit is not None:
        return filtered[:limit]
    return filtered


def _validate_zip_response(
    publication: TaricDailyPublication,
    response: httpx.Response,
    content: bytes,
) -> None:
    if not content:
        raise ValueError(f"daily publication returned no content: {publication.download_url}")
    probe = content[:4096].lower()
    content_type = (response.headers.get("content-type") or "").lower()
    if not content.startswith(b"PK") or "html" in content_type or b"<html" in probe:
        raise ValueError(
            "daily publication download did not return ZIP bytes for "
            f"{publication.publication_file}: {publication.download_url}"
        )


def _parse_publication_datetime(value: str) -> datetime:
    return datetime.strptime(value.strip(), "%Y-%m-%d %H:%M")


def _normalize_url(href: str, listing_url: str) -> str:
    raw_url = urljoin(listing_url, href)
    parts = urlsplit(raw_url)
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            quote(parts.path, safe="/:%"),
            quote(parts.query, safe="=&%"),
            parts.fragment,
        )
    )


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _captured_zip_filename(publication_file: str, checksum: str) -> str:
    path = Path(publication_file)
    return f"{path.stem}_{checksum[:12]}.zip"


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
