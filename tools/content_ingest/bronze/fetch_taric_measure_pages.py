"""Fetch raw TARIC measure consultation pages into bronze storage.

This tool captures source pages for audit and parser development. It does not
replace the structured official-measures normalizer; use the silver normalizer
when an official JSON/XML export is available.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel

TARIC_MEASURES_URL = "https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp"


class TaricMeasurePageFetchResult(BaseModel):
    """Fetched TARIC measure page plus HTTP source metadata.

    Args:
        url: Official DDS2 URL fetched.
        html: Raw HTML response body.
        status_code: HTTP status code returned by DDS2.
        content_type: HTTP content type header, when supplied.
    """

    url: str
    html: str
    status_code: int
    content_type: str | None = None


def build_taric_measures_url(
    taric_code: str,
    simulation_date: date,
    language: str = "en",
    area: str = "",
    measure_type: str = "",
    additional_code: str = "",
    order_number: str = "",
    regulation: str = "",
    start_publication: str = "",
    end_publication: str = "",
    measure_start_date: str = "",
    measure_end_date: str = "",
) -> str:
    """Build an official DDS2 TARIC measures consultation URL.

    Args:
        taric_code: TARIC/CN code to query.
        simulation_date: TARIC simulation date.
        language: DDS language code.
        area: Optional geographical-area filter.
        measure_type: Optional measure-type filter.
        additional_code: Optional TARIC additional-code filter.
        order_number: Optional quota order-number filter.
        regulation: Optional regulation filter.
        start_publication: Optional publication start-date filter in DDS format.
        end_publication: Optional publication end-date filter in DDS format.
        measure_start_date: Optional measure validity start-date filter in DDS format.
        measure_end_date: Optional measure validity end-date filter in DDS format.

    Returns:
        Fully qualified TARIC measures URL.
    """

    params = {
        "Lang": language,
        "SimDate": simulation_date.strftime("%Y%m%d"),
        "Area": area,
        "MeasType": measure_type,
        "StartPub": start_publication,
        "EndPub": end_publication,
        "MeasText": "",
        "GoodsText": "",
        "op": "",
        "Taric": taric_code,
        "AdditionalCode": additional_code,
        "search_text": "goods",
        "textSearch": "",
        "LangDescr": language,
        "OrderNum": order_number,
        "Regulation": regulation,
        "measStartDat": measure_start_date,
        "measEndDat": measure_end_date,
        "DatePicker": simulation_date.strftime("%d-%m-%Y"),
    }
    return f"{TARIC_MEASURES_URL}?{urlencode(params)}"


async def fetch_taric_measure_page(
    client: httpx.AsyncClient,
    taric_code: str,
    simulation_date: date,
    language: str,
    area: str = "",
    measure_type: str = "",
    additional_code: str = "",
    order_number: str = "",
    regulation: str = "",
    start_publication: str = "",
    end_publication: str = "",
    measure_start_date: str = "",
    measure_end_date: str = "",
) -> tuple[str, str]:
    """Fetch one raw TARIC measures page.

    Args:
        client: Shared async HTTP client.
        taric_code: TARIC/CN code to query.
        simulation_date: TARIC simulation date.
        language: DDS language code.
        area: Optional geographical-area filter.
        measure_type: Optional measure-type filter.
        additional_code: Optional TARIC additional-code filter.
        order_number: Optional quota order-number filter.
        regulation: Optional regulation filter.
        start_publication: Optional publication start-date filter in DDS format.
        end_publication: Optional publication end-date filter in DDS format.
        measure_start_date: Optional measure validity start-date filter in DDS format.
        measure_end_date: Optional measure validity end-date filter in DDS format.

    Returns:
        Tuple of ``(url, response_text)``.

    Raises:
        httpx.HTTPStatusError: If the official site returns an error status.
    """

    url = build_taric_measures_url(
        taric_code,
        simulation_date,
        language,
        area=area,
        measure_type=measure_type,
        additional_code=additional_code,
        order_number=order_number,
        regulation=regulation,
        start_publication=start_publication,
        end_publication=end_publication,
        measure_start_date=measure_start_date,
        measure_end_date=measure_end_date,
    )
    response = await client.get(url)
    response.raise_for_status()
    return url, response.text


async def fetch_taric_measure_page_result(
    client: httpx.AsyncClient,
    taric_code: str,
    simulation_date: date,
    language: str,
    area: str = "",
    measure_type: str = "",
    additional_code: str = "",
    order_number: str = "",
    regulation: str = "",
    start_publication: str = "",
    end_publication: str = "",
    measure_start_date: str = "",
    measure_end_date: str = "",
) -> TaricMeasurePageFetchResult:
    """Fetch one raw TARIC measures page with HTTP metadata.

    Args:
        client: Shared async HTTP client.
        taric_code: TARIC/CN code to query.
        simulation_date: TARIC simulation date.
        language: DDS language code.
        area: Optional geographical-area filter.
        measure_type: Optional measure-type filter.
        additional_code: Optional TARIC additional-code filter.
        order_number: Optional quota order-number filter.
        regulation: Optional regulation filter.
        start_publication: Optional publication start-date filter in DDS format.
        end_publication: Optional publication end-date filter in DDS format.
        measure_start_date: Optional measure validity start-date filter in DDS format.
        measure_end_date: Optional measure validity end-date filter in DDS format.

    Returns:
        Raw HTML and HTTP/source metadata.

    Raises:
        httpx.HTTPStatusError: If the official site returns an error status.
    """

    url = build_taric_measures_url(
        taric_code,
        simulation_date,
        language,
        area=area,
        measure_type=measure_type,
        additional_code=additional_code,
        order_number=order_number,
        regulation=regulation,
        start_publication=start_publication,
        end_publication=end_publication,
        measure_start_date=measure_start_date,
        measure_end_date=measure_end_date,
    )
    response = await client.get(url)
    response.raise_for_status()
    return TaricMeasurePageFetchResult(
        url=url,
        html=response.text,
        status_code=response.status_code,
        content_type=response.headers.get("content-type"),
    )


async def fetch_many(
    taric_codes: list[str],
    simulation_date: date,
    language: str,
    output_dir: Path,
    area: str = "",
    measure_type: str = "",
    additional_code: str = "",
    order_number: str = "",
    regulation: str = "",
    start_publication: str = "",
    end_publication: str = "",
    measure_start_date: str = "",
    measure_end_date: str = "",
) -> list[dict[str, object]]:
    """Fetch several raw TARIC measures pages.

    Args:
        taric_codes: TARIC/CN codes to query.
        simulation_date: TARIC simulation date.
        language: DDS language code.
        output_dir: Destination directory for HTML and metadata.
        area: Optional geographical-area filter.
        measure_type: Optional measure-type filter.
        additional_code: Optional TARIC additional-code filter.
        order_number: Optional quota order-number filter.
        regulation: Optional regulation filter.
        start_publication: Optional publication start-date filter in DDS format.
        end_publication: Optional publication end-date filter in DDS format.
        measure_start_date: Optional measure validity start-date filter in DDS format.
        measure_end_date: Optional measure validity end-date filter in DDS format.

    Returns:
        Bronze metadata records for fetched pages.
    """

    output_dir.mkdir(parents=True, exist_ok=True)
    metadata: list[dict[str, object]] = []
    headers = {"User-Agent": "customs-assistant-content-ingest/0.1"}
    async with httpx.AsyncClient(headers=headers, timeout=30.0, follow_redirects=True) as client:
        for taric_code in taric_codes:
            fetched = await fetch_taric_measure_page_result(
                client=client,
                taric_code=taric_code,
                simulation_date=simulation_date,
                language=language,
                area=area,
                measure_type=measure_type,
                additional_code=additional_code,
                order_number=order_number,
                regulation=regulation,
                start_publication=start_publication,
                end_publication=end_publication,
                measure_start_date=measure_start_date,
                measure_end_date=measure_end_date,
            )
            captured_at = datetime.now(UTC).isoformat()
            checksum = _sha256_text(fetched.html)
            url_fingerprint = _sha256_text(fetched.url)[:12]
            byte_count = len(fetched.html.encode("utf-8"))
            stem = f"taric_measures_{taric_code}_{language}_{simulation_date:%Y%m%d}_{url_fingerprint}"
            html_path = output_dir / f"{stem}.html"
            html_path.write_text(fetched.html, encoding="utf-8")
            metadata.append(
                {
                    "source_family": "taric_official_measures",
                    "source_metadata": {
                        "source_family": "taric_official_measures",
                        "source_file": str(html_path),
                        "source_url": fetched.url,
                        "source_title": f"DDS2 TARIC measures for {taric_code}",
                        "language": language,
                        "checksum_sha256": checksum,
                        "fetched_at": captured_at,
                        "http_status_code": fetched.status_code,
                        "content_type": fetched.content_type,
                        "byte_count": byte_count,
                        "query": {
                            "taric_code": taric_code,
                            "simulation_date": simulation_date.isoformat(),
                            "language": language,
                            "area": area,
                            "measure_type": measure_type,
                            "additional_code": additional_code,
                            "order_number": order_number,
                            "regulation": regulation,
                            "start_publication": start_publication,
                            "end_publication": end_publication,
                            "measure_start_date": measure_start_date,
                            "measure_end_date": measure_end_date,
                        },
                    },
                    "taric_code": taric_code,
                    "language": language,
                    "simulation_date": simulation_date.isoformat(),
                    "url": fetched.url,
                    "path": str(html_path),
                    "sha256": checksum,
                    "byte_count": byte_count,
                    "http_status_code": fetched.status_code,
                    "content_type": fetched.content_type,
                    "fetched_at": captured_at,
                }
            )
    return metadata


def main() -> int:
    """Run the bronze TARIC page fetcher.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--taric-code", action="append", required=True)
    parser.add_argument("--simulation-date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--language", default="en")
    parser.add_argument("--area", default="")
    parser.add_argument("--measure-type", default="")
    parser.add_argument("--additional-code", default="")
    parser.add_argument("--order-number", default="")
    parser.add_argument("--regulation", default="")
    parser.add_argument("--start-publication", default="")
    parser.add_argument("--end-publication", default="")
    parser.add_argument("--measure-start-date", default="")
    parser.add_argument("--measure-end-date", default="")
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()

    metadata = asyncio.run(
        fetch_many(
            taric_codes=args.taric_code,
            simulation_date=date.fromisoformat(args.simulation_date),
            language=args.language,
            output_dir=Path(args.output_dir),
            area=args.area,
            measure_type=args.measure_type,
            additional_code=args.additional_code,
            order_number=args.order_number,
            regulation=args.regulation,
            start_publication=args.start_publication,
            end_publication=args.end_publication,
            measure_start_date=args.measure_start_date,
            measure_end_date=args.measure_end_date,
        )
    )
    metadata_path = Path(args.output_dir) / "metadata.json"
    metadata_path.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(metadata, indent=2, sort_keys=True))
    return 0


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
