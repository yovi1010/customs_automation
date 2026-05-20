"""Tests for TARIC bronze page-capture helpers."""

from datetime import date

from tools.content_ingest.bronze.fetch_taric_measure_pages import build_taric_measures_url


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
