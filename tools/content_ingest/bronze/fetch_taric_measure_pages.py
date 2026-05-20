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

TARIC_MEASURES_URL = "https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp"


def build_taric_measures_url(
    taric_code: str,
    simulation_date: date,
    language: str = "en",
    area: str = "",
    measure_type: str = "",
    additional_code: str = "",
    order_number: str = "",
    regulation: str = "",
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

    Returns:
        Fully qualified TARIC measures URL.
    """

    params = {
        "Lang": language,
        "SimDate": simulation_date.strftime("%Y%m%d"),
        "Area": area,
        "MeasType": measure_type,
        "StartPub": "",
        "EndPub": "",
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
        "measStartDat": "",
        "measEndDat": "",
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
    )
    response = await client.get(url)
    response.raise_for_status()
    return url, response.text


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

    Returns:
        Bronze metadata records for fetched pages.
    """

    output_dir.mkdir(parents=True, exist_ok=True)
    metadata: list[dict[str, object]] = []
    headers = {"User-Agent": "customs-assistant-content-ingest/0.1"}
    async with httpx.AsyncClient(headers=headers, timeout=30.0, follow_redirects=True) as client:
        for taric_code in taric_codes:
            url, html = await fetch_taric_measure_page(
                client=client,
                taric_code=taric_code,
                simulation_date=simulation_date,
                language=language,
                area=area,
                measure_type=measure_type,
                additional_code=additional_code,
                order_number=order_number,
                regulation=regulation,
            )
            stem = f"taric_measures_{taric_code}_{language}_{simulation_date:%Y%m%d}"
            html_path = output_dir / f"{stem}.html"
            html_path.write_text(html, encoding="utf-8")
            metadata.append(
                {
                    "source_family": "taric_official_measures",
                    "source_metadata": {
                        "source_family": "taric_official_measures",
                        "source_file": str(html_path),
                        "source_url": url,
                        "source_title": f"DDS2 TARIC measures for {taric_code}",
                        "language": language,
                        "checksum_sha256": _sha256_text(html),
                        "fetched_at": datetime.now(UTC).isoformat(),
                        "query": {
                            "taric_code": taric_code,
                            "simulation_date": simulation_date.isoformat(),
                            "language": language,
                            "area": area,
                            "measure_type": measure_type,
                            "additional_code": additional_code,
                            "order_number": order_number,
                            "regulation": regulation,
                        },
                    },
                    "taric_code": taric_code,
                    "language": language,
                    "simulation_date": simulation_date.isoformat(),
                    "url": url,
                    "path": str(html_path),
                    "sha256": _sha256_text(html),
                    "fetched_at": datetime.now(UTC).isoformat(),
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
