"""Tests for TARIC bronze page-capture helpers."""

from datetime import date
from pathlib import Path

import pytest

from tools.content_ingest.bronze import fetch_taric_measure_pages
from tools.content_ingest.bronze.fetch_taric_measure_pages import (
    TaricMeasurePageFetchResult,
    build_taric_measures_url,
)


def test_build_taric_measures_url_uses_simulation_date_and_code() -> None:
    """DDS2 URL builder preserves TARIC code, language, and date filters."""
    url = build_taric_measures_url(
        taric_code="7318156890",
        simulation_date=date(2026, 5, 19),
        language="en",
        area="CN",
        measure_type="552",
        additional_code="A123",
        order_number="09.1234",
        regulation="R2026/123",
    )

    assert url.startswith("https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp?")
    assert "Taric=7318156890" in url
    assert "SimDate=20260519" in url
    assert "DatePicker=19-05-2026" in url
    assert "Lang=en" in url
    assert "Area=CN" in url
    assert "MeasType=552" in url
    assert "AdditionalCode=A123" in url
    assert "OrderNum=09.1234" in url
    assert "Regulation=R2026%2F123" in url


def test_build_taric_measures_url_includes_publication_and_validity_filters() -> None:
    """DDS2 URL builder preserves official publication and validity filters."""
    url = build_taric_measures_url(
        taric_code="1701991000",
        simulation_date=date(2026, 5, 19),
        start_publication="01-01-2026",
        end_publication="31-12-2026",
        measure_start_date="01-01-2026",
        measure_end_date="31-12-2026",
    )

    assert "StartPub=01-01-2026" in url
    assert "EndPub=31-12-2026" in url
    assert "measStartDat=01-01-2026" in url
    assert "measEndDat=31-12-2026" in url


@pytest.mark.asyncio
async def test_fetch_many_writes_fingerprinted_source_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bronze capture metadata records checksums, byte counts, HTTP metadata, and filters."""

    async def fake_fetch_taric_measure_page_result(
        **kwargs: object,
    ) -> TaricMeasurePageFetchResult:
        url = build_taric_measures_url(
            taric_code=str(kwargs["taric_code"]),
            simulation_date=kwargs["simulation_date"],  # type: ignore[arg-type]
            language=str(kwargs["language"]),
            area=str(kwargs["area"]),
            start_publication=str(kwargs["start_publication"]),
        )
        return TaricMeasurePageFetchResult(
            url=url,
            html="<html>TARIC fixture</html>",
            status_code=200,
            content_type="text/html; charset=UTF-8",
        )

    monkeypatch.setattr(
        fetch_taric_measure_pages,
        "fetch_taric_measure_page_result",
        fake_fetch_taric_measure_page_result,
    )

    metadata = await fetch_taric_measure_pages.fetch_many(
        taric_codes=["1701991000"],
        simulation_date=date(2026, 5, 19),
        language="en",
        output_dir=tmp_path,
        area="BR",
        start_publication="01-01-2026",
    )

    record = metadata[0]
    html_path = Path(str(record["path"]))
    assert html_path.exists()
    assert html_path.name.startswith("taric_measures_1701991000_en_20260519_")
    assert record["byte_count"] == len(b"<html>TARIC fixture</html>")
    assert record["http_status_code"] == 200
    assert record["content_type"] == "text/html; charset=UTF-8"
    assert record["source_metadata"]["query"]["area"] == "BR"  # type: ignore[index]
    assert record["source_metadata"]["query"]["start_publication"] == "01-01-2026"  # type: ignore[index]
