"""Conservative normalization of packet text at the BG415A boundary."""

from __future__ import annotations

import re

from customs_assistant.core.countries import normalize_country_code


def bg415a_country_code(value: str | None) -> str | None:
    """Resolve a country or an unambiguous delimited place/country value."""
    if not value:
        return None
    exact = normalize_country_code(value)
    if exact:
        return exact
    candidates = {code for part in re.split(r"[/,;\n]", value) if (code := normalize_country_code(part.strip()))}
    return next(iter(candidates)) if len(candidates) == 1 else None


def bg415a_transport_mode(value: str | None) -> str | None:
    """Return a known mode code; leave unrecognized OCR text unresolved."""
    text = (value or "").strip().upper()
    aliases = {"ROAD": "3", "RAIL": "2", "AIR": "4", "SEA": "1", "INLAND WATERWAY": "8"}
    return aliases.get(text, text if text in {"1", "2", "3", "4", "5", "7", "8", "9"} else None)


def bg415a_package_type(value: str | None) -> str | None:
    """Map known names to UN/CEFACT Rec 21 codes; preserve supplied short codes.

    Code-list validation remains the responsibility of export validation.
    Source: https://service.unece.org/trade/uncefact/vocabulary/rec21/
    """
    text = (value or "").strip().upper()
    aliases = {"PALLET": "PX", "PALLETS": "PX"}
    return aliases.get(text, text if re.fullmatch(r"[A-Z0-9]{2}", text) else None)
