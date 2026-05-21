"""Tests for TARIC daily publication bronze downloader."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

from tools.content_ingest.bronze import fetch_taric_daily_publications
from tools.content_ingest.bronze.fetch_taric_daily_publications import (
    CapturedTaricDailyPublication,
    TaricDailyPublicationManifest,
    capture_daily_publications,
    parse_daily_publications,
    write_daily_publication_manifest,
)

DAILY_PUBLICATIONS_HTML = """
<html>
  <body>
    <div class="form-content">
      <form name="publications_form" method="post">
        <table class="ecl-table ecl-table--zebra table-result">
          <tbody class="ecl-table__body">
            <tr class="ecl-table__row">
              <td class="ecl-table__cell" data-ecl-table-header="Publication date">
                2026-05-20 19:15
              </td>
              <td class="ecl-table__cell" data-ecl-table-header="Publication file">
                TARIC_20260520_1915.zip
              </td>
              <td class="ecl-table__cell" style="text-align:right">
                <a class="ecl-link" href="https://ec.europa.eu/taxation_customs/dds2/taric/taric_management.jsp?publicationDate=2026-05-20 19:15&amp;message=extract">Download</a>
              </td>
            </tr>
            <tr class="ecl-table__row">
              <td class="ecl-table__cell" data-ecl-table-header="Publication date">
                2026-05-19 19:15
              </td>
              <td class="ecl-table__cell" data-ecl-table-header="Publication file">
                TARIC_20260519_1915.zip
              </td>
              <td class="ecl-table__cell" style="text-align:right">
                <a class="ecl-link" href="/taxation_customs/dds2/taric/taric_management.jsp?publicationDate=2026-05-19 19:15&amp;message=extract">Download</a>
              </td>
            </tr>
          </tbody>
        </table>
      </form>
    </div>
  </body>
</html>
"""


def test_parse_daily_publications_extracts_rows_and_links() -> None:
    """The official DDS2 table is parsed into typed publication rows."""

    publications = parse_daily_publications(
        DAILY_PUBLICATIONS_HTML,
        listing_url="https://ec.europa.eu/taxation_customs/dds2/taric/daily_publications.jsp?Lang=en",
    )

    assert [publication.publication_file for publication in publications] == [
        "TARIC_20260520_1915.zip",
        "TARIC_20260519_1915.zip",
    ]
    assert publications[0].publication_datetime.isoformat() == "2026-05-20T19:15:00"
    assert "publicationDate=2026-05-20%2019%3A15" in publications[0].download_url
    assert publications[1].download_url.startswith("https://ec.europa.eu/taxation_customs/")


@pytest.mark.asyncio
async def test_capture_daily_publications_downloads_new_zips(tmp_path: Path) -> None:
    """Downloader stores immutable ZIPs and source metadata for new publications."""

    zip_bytes = b"PK\x03\x04fixture-zip"

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/daily_publications.jsp"):
            return httpx.Response(
                200,
                text=DAILY_PUBLICATIONS_HTML,
                headers={"content-type": "text/html; charset=UTF-8"},
            )
        return httpx.Response(
            200,
            content=zip_bytes,
            headers={"content-type": "application/zip"},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        manifest = await capture_daily_publications(
            output_dir=tmp_path,
            client=client,
            listing_url="https://ec.europa.eu/taxation_customs/dds2/taric/daily_publications.jsp?Lang=en",
        )

    assert manifest.listing_byte_count == len(DAILY_PUBLICATIONS_HTML.encode("utf-8"))
    assert len(manifest.sources) == 2
    first = manifest.sources[0]
    captured_path = tmp_path / first.captured_path
    assert captured_path.exists()
    assert captured_path.read_bytes() == zip_bytes
    assert captured_path.name.startswith("TARIC_20260520_1915_")
    assert first.status == "downloaded"
    assert first.byte_count == len(zip_bytes)
    assert first.content_type == "application/zip"


@pytest.mark.asyncio
async def test_capture_daily_publications_skips_existing_manifest_entries(tmp_path: Path) -> None:
    """Existing publication files are skipped unless force is requested."""

    existing = TaricDailyPublicationManifest(
        listing_url="https://example.test/daily",
        sources=[
            CapturedTaricDailyPublication(
                publication_date="2026-05-20 19:15",
                publication_file="TARIC_20260520_1915.zip",
                download_url="https://example.test/download",
                captured_path="TARIC_20260520_1915_existing.zip",
                sha256="abc123",
                byte_count=12,
                content_type="application/zip",
                http_status_code=200,
                status="downloaded",
            )
        ],
    )
    write_daily_publication_manifest(existing, tmp_path / "taric_daily_publications_manifest.json")
    download_count = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal download_count
        if request.url.path.endswith("/daily_publications.jsp"):
            return httpx.Response(200, text=DAILY_PUBLICATIONS_HTML)
        download_count += 1
        return httpx.Response(
            200,
            content=b"PK\x03\x04new-publication",
            headers={"content-type": "application/zip"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        manifest = await capture_daily_publications(
            output_dir=tmp_path,
            client=client,
            listing_url="https://ec.europa.eu/taxation_customs/dds2/taric/daily_publications.jsp?Lang=en",
        )

    assert download_count == 1
    statuses = {source.publication_file: source.status for source in manifest.sources}
    assert statuses["TARIC_20260520_1915.zip"] == "existing"
    assert statuses["TARIC_20260519_1915.zip"] == "downloaded"


def test_daily_publications_cli_writes_manifest_with_mocked_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI writes the bronze manifest returned by the capture function."""

    async def fake_capture_daily_publications(**kwargs: object) -> TaricDailyPublicationManifest:
        output_dir = Path(str(kwargs["output_dir"]))
        return TaricDailyPublicationManifest(
            listing_url="https://example.test/daily",
            sources=[
                CapturedTaricDailyPublication(
                    publication_date="2026-05-20 19:15",
                    publication_file="TARIC_20260520_1915.zip",
                    download_url="https://example.test/download",
                    captured_path=str(output_dir / "TARIC_20260520_1915_fixture.zip"),
                    sha256="abc123",
                    byte_count=12,
                    content_type="application/zip",
                    http_status_code=200,
                    status="downloaded",
                )
            ],
        )

    monkeypatch.setattr(
        fetch_taric_daily_publications,
        "capture_daily_publications",
        fake_capture_daily_publications,
    )
    original_argv = sys.argv
    try:
        sys.argv = [
            "fetch_taric_daily_publications.py",
            "--output-dir",
            str(tmp_path),
            "--limit",
            "1",
        ]
        assert fetch_taric_daily_publications.main() == 0
    finally:
        sys.argv = original_argv

    payload = json.loads((tmp_path / "taric_daily_publications_manifest.json").read_text(encoding="utf-8"))
    assert payload["source_family"] == "taric_daily_publications"
    assert payload["sources"][0]["publication_file"] == "TARIC_20260520_1915.zip"
