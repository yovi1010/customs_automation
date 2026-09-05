"""Manual live probe: TARIC measures SOAP for several (code, origin) pairs.

Does not run in default pytest. Use:

    python tests/reproductions/repro_taric_duty_by_origin.py

Logs HTTP status, redirect host+path (no query), whether the body looks like
SOAP XML, and the parsed official rate from ``TaricDutyService``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"
for path in (str(ROOT), str(SRC)):
    if path not in sys.path:
        sys.path.insert(0, path)

from customs_assistant.core.duty_service import (  # noqa: E402
    TARIC_API_URL,
    TaricDutyService,
    _post_taric_soap,
    _taric_soap_headers,
)

PAIRS: tuple[tuple[str, str], ...] = (
    ("8703809000", "CN"),
    ("8703809000", "US"),
    ("8703809000", "DE"),
    ("3901209000", "TR"),
    ("3901200000", "CN"),
)


def _measures_envelope(taric_code: str, origin: str, lookup_date: date) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Header/>
   <soapenv:Body>
      <goo:goodsMeasForWs>
         <goo:goodsCode>{taric_code}</goo:goodsCode>
         <goo:countryCode>{origin}</goo:countryCode>
         <goo:referenceDate>{lookup_date.isoformat()}</goo:referenceDate>
         <goo:tradeMovement>I</goo:tradeMovement>
      </goo:goodsMeasForWs>
   </soapenv:Body>
</soapenv:Envelope>
""".strip()


def _body_kind(text: str) -> str:
    lowered = text[:800].casefold()
    if "<html" in lowered or "<!doctype html" in lowered:
        return "html"
    if "goodsmeas" in lowered or "measure" in lowered or "soapenv" in lowered:
        return "soap_xml"
    if not text.strip():
        return "empty"
    return "other"


def _location_host_path(response: object) -> tuple[str | None, str | None]:
    headers = getattr(response, "headers", None) or {}
    location = headers.get("location") or headers.get("Location")
    if not location:
        return None, None
    parsed = urlparse(str(location))
    return parsed.hostname, parsed.path


async def probe_raw(taric_code: str, origin: str) -> dict[str, object]:
    """POST measures SOAP once through the shared client and report HTTP facts."""

    import httpx

    lookup_date = date.today()
    async with httpx.AsyncClient(follow_redirects=False, timeout=20.0) as client:
        response = await _post_taric_soap(
            client,
            content=_measures_envelope(taric_code, origin, lookup_date),
            headers=_taric_soap_headers(),
            timeout=20.0,
            url=TARIC_API_URL,
        )
    host, path = _location_host_path(response)
    return {
        "taric_code": taric_code,
        "origin": origin,
        "http_status": response.status_code,
        "location_host": host,
        "location_path": path,
        "final_url": str(getattr(response, "url", "") or ""),
        "body_kind": _body_kind(response.text),
        "body_chars": len(response.text),
        "content_type": (getattr(response, "headers", None) or {}).get("content-type"),
    }


async def probe_pair(taric_code: str, origin: str, *, parse: bool) -> dict[str, object]:
    """Return raw HTTP facts plus the product-path parsed rate."""

    raw = await probe_raw(taric_code, origin)
    print(raw, flush=True)
    if not parse:
        return raw
    service = TaricDutyService()
    result = await service.get_duty_rate_with_warnings(taric_code, origin)
    outcome = result.lookup_outcome.value if result.lookup_outcome else None
    parsed = {
        **raw,
        "parsed_rate": result.rate,
        "lookup_outcome": outcome,
        "lookup_error_code": result.lookup_error_code,
    }
    print({"parsed_rate": result.rate, "lookup_outcome": outcome}, flush=True)
    return parsed


async def main(pairs: tuple[tuple[str, str], ...], *, parse: bool) -> int:
    print(f"TARIC_API_URL={TARIC_API_URL}")
    print(f"today={date.today().isoformat()}")
    print()
    for taric_code, origin in pairs:
        await probe_pair(taric_code, origin, parse=parse)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Live TARIC duty probe (code + origin).")
    parser.add_argument(
        "--pair",
        action="append",
        metavar="CODE,ORIGIN",
        help="Optional extra CODE,ORIGIN pair (repeatable).",
    )
    parser.add_argument(
        "--raw-only",
        action="store_true",
        help="Skip TaricDutyService parsing after the raw SOAP POST.",
    )
    args = parser.parse_args()
    extra: list[tuple[str, str]] = []
    for raw in args.pair or []:
        code, origin = raw.split(",", 1)
        extra.append((code.strip(), origin.strip().upper()))
    raise SystemExit(asyncio.run(main(tuple(extra) or PAIRS, parse=not args.raw_only)))
