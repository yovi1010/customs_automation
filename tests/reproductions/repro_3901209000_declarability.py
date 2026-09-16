"""Live TARIC probe for 3901209000 declarability vs the 2026-09-02 batch skip.

Reuses ``TaricDutyService`` from the product path, then dumps the raw
``goodsDescrForWs`` nodes so a parser bug can be distinguished from TARIC
actually returning non-declarable.

Run:
    python tests/reproductions/repro_3901209000_declarability.py
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path
from xml.etree import ElementTree as ET

import httpx

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"
for path in (str(ROOT), str(SRC)):
    if path not in sys.path:
        sys.path.insert(0, path)

from customs_assistant.core.duty_service import (  # noqa: E402
    TARIC_API_URL,
    TaricDutyService,
)

CODE = "3901209000"
ORIGIN = "DE"
DATES = (
    None,  # service default = today
    date(2026, 7, 28),  # job duty_evidence declaration_date
    date(2024, 2, 9),  # commercial invoice date
)


def _local(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _goods_nodes(xml_text: str) -> list[dict[str, str | None]]:
    root = ET.fromstring(xml_text)
    rows: list[dict[str, str | None]] = []
    for elem in root.iter():
        if _local(elem.tag) not in {"goods", "goodsNomenclature", "nomenclature"}:
            continue
        row: dict[str, str | None] = {}
        for child in list(elem) + [elem]:
            name = _local(child.tag)
            if name in {
                "goodsCode",
                "code",
                "declarable",
                "description",
                "produclineSuffix",
                "indents",
            }:
                row[name] = (child.text or "").strip() or None
        if row:
            rows.append(row)
    if rows:
        return rows
    # Fallback: collect every goodsCode/declarable pair in document order.
    codes: list[str] = []
    flags: list[str] = []
    descriptions: list[str] = []
    for elem in root.iter():
        name = _local(elem.tag)
        text = (elem.text or "").strip()
        if name == "goodsCode" and text:
            codes.append(text)
        elif name == "declarable" and text:
            flags.append(text)
        elif name == "description" and text:
            descriptions.append(text[:120])
    count = max(len(codes), len(flags), 1)
    out: list[dict[str, str | None]] = []
    for index in range(count):
        out.append(
            {
                "goodsCode": codes[index] if index < len(codes) else None,
                "declarable": flags[index] if index < len(flags) else None,
                "description": descriptions[index] if index < len(descriptions) else None,
            }
        )
    return out


async def _raw_goods_call(code: str, reference_date: date) -> tuple[int, str]:
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Header/>
   <soapenv:Body>
      <goo:goodsDescrForWs>
         <goo:goodsCode>{code}</goo:goodsCode>
         <goo:languageCode>en</goo:languageCode>
         <goo:referenceDate>{reference_date.isoformat()}</goo:referenceDate>
      </goo:goodsDescrForWs>
   </soapenv:Body>
</soapenv:Envelope>
"""
    headers = {
        "Content-Type": "text/xml;charset=UTF-8",
        "User-Agent": "CustomsAssistant/1.0",
    }
    async with httpx.AsyncClient() as client:
        response = await client.post(TARIC_API_URL, content=xml, headers=headers, timeout=20)
    return response.status_code, response.text


def _print_xml_tags(xml_text: str) -> None:
    root = ET.fromstring(xml_text)
    interesting = {
        "goodsCode",
        "declarable",
        "description",
        "produclineSuffix",
        "indents",
        "faultstring",
        "error",
    }
    print("  raw interesting tags:")
    for elem in root.iter():
        name = _local(elem.tag)
        if name not in interesting:
            continue
        text = (elem.text or "").strip().replace("\n", " ")
        if len(text) > 160:
            text = text[:160] + "..."
        print(f"    <{name}>{text}</{name}>")


async def main() -> int:
    service = TaricDutyService()
    print(f"CODE={CODE} ORIGIN={ORIGIN}")
    print(f"today={date.today().isoformat()}")
    print()

    for lookup_date in DATES:
        label = "today/default" if lookup_date is None else lookup_date.isoformat()
        print("=" * 72)
        print(f"check_declarable_status reference_date={label}")
        status = await service.check_declarable_status(CODE, reference_date=lookup_date)
        print(
            "  parsed:",
            {
                "taric_code": status.taric_code,
                "is_declarable": status.is_declarable,
                "status": status.status.value,
                "error": status.error,
                "warning": status.warning,
                "warning_code": status.warning_code,
                "status_code": status.status_code,
                "degraded": status.degraded,
            },
        )
        parser_bool = await service.check_declarable(CODE) if lookup_date is None else None
        if parser_bool is not None:
            print(f"  check_declarable()={parser_bool}")

        raw_date = lookup_date or date.today()
        http_status, raw_xml = await _raw_goods_call(CODE, raw_date)
        print(f"  raw HTTP {http_status}, xml_chars={len(raw_xml)}")
        _print_xml_tags(raw_xml)
        print("  goods nodes:")
        for row in _goods_nodes(raw_xml):
            print("   ", row)
        parsed_from_raw = TaricDutyService._extract_declarable_from_xml(raw_xml)
        print(f"  _extract_declarable_from_xml={parsed_from_raw}")

        print(f"\nget_duty_rate_with_warnings({CODE}, {ORIGIN}, date={label})")
        result = await service.get_duty_rate_with_warnings(
            CODE,
            ORIGIN,
            reference_date=lookup_date,
        )
        evaluation = result.measure_evaluation
        print(
            "  duty result:",
            {
                "rate": result.rate,
                "effective_rate": result.effective_rate,
                "base_rate": result.base_rate,
                "lookup_outcome": (
                    result.lookup_outcome.value if result.lookup_outcome else None
                ),
                "lookup_error_code": result.lookup_error_code,
                "source": result.source,
                "rate_is_final": result.rate_is_final,
            },
        )
        if evaluation is not None:
            print(
                "  evaluation:",
                {
                    "lookup_outcome": evaluation.lookup_outcome.value,
                    "lookup_error_code": evaluation.lookup_error_code,
                    "measure_count": len(evaluation.measures),
                    "effective_rate": evaluation.effective_rate,
                    "is_final": evaluation.is_final,
                },
            )
            if evaluation.effective_measure is not None:
                print("  effective_measure:", asdict(evaluation.effective_measure))
            elif evaluation.measures:
                print("  first measures:")
                for measure in evaluation.measures[:5]:
                    print("   ", asdict(measure))
        print()

    print("=" * 72)
    print("Sibling probes that reproduce the logged skip warning")
    for code, origin in (
        ("3917211000", "DE"),  # pipe parent from the same run
        ("3917211090", "DE"),
        ("0000000000", "DE"),  # valuation placeholder when taric_code is empty
        ("3901209000", "TR"),  # dispatch country, not product origin
    ):
        status = await service.check_declarable_status(code)
        result = await service.get_duty_rate_with_warnings(code, origin)
        print(
            {
                "code": code,
                "origin": origin,
                "is_declarable": status.is_declarable,
                "rate": result.rate,
                "outcome": result.lookup_outcome.value if result.lookup_outcome else None,
                "error": result.lookup_error_code,
            }
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
