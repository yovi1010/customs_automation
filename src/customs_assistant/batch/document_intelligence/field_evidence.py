"""Deterministic semantic checks for untrusted extracted field evidence."""

from __future__ import annotations

import re

_PARTY_INSTRUCTIONS = re.compile(
    r"^(?:kabul\s+eder\b|case\s+of\s+dangerous\s+goods\b|"
    r"(?:special\s+)?(?:transportation|transport|carriage)\s+conditions\b|"
    r"this\s+carriage\s+is\s+subject\b|signature\s+and\s+stamp\b|"
    r"instructions?\s+(?:to|for)\b|in\s+case\s+of\b|"
    r"to\s+be\s+(?:completed|filled)\b|"
    r"(?:the\s+)?exporter\s+of\s+(?:the\s+)?products\b|"
    r"(?:governmental\s+)?authori[sz]ation\s+(?:no\b|number\b).*?declares?\b|"
    r"['’]?s\s+ref(?:erence)?\b|"
    r"scac\s+code\s*:|(?:to\s+)?whom\s+it\s+may\s+concern\b|"
    r"(?:port|sea|land)\s+section\s+of\s+carriage\s+as\s+provided\b|"
    r"[aà]\s+remplir\b|за\s+попълване\b|"
    r"(?:оградени|очертани|ожертания)\s+графи\b|"
    r"name\s*[,/]?\s*address\b)",
    re.IGNORECASE,
)


def party_evidence_rejection(value: str) -> str | None:
    """Reject clear instructions and empty/numeric labels, not unfamiliar names."""
    text = " ".join(value.split()).strip(" ,.;:-()")
    if not text or not any(c.isalpha() for c in text):
        return "party_identity_missing"
    if _PARTY_INSTRUCTIONS.search(text):
        return "document_instructions_not_party"
    # Require a pair of registration-shaped tokens: a name containing digits
    # alone is not sufficient evidence to reject an unfamiliar business.
    if re.fullmatch(r"[A-ZА-Я]{1,3}\s*\d{3,6}\s*[A-ZА-Я]{1,3}\s*/\s*[A-ZА-Я]{1,3}\s*\d{3,6}\s*[A-ZА-Я]{1,3}", text, re.I):
        return "vehicle_identifiers_not_party"
    return None


def is_packaging_summary(text: str) -> bool:
    """Identify explicit summary labels without guessing from product wording."""
    return bool(
        re.match(
            r"^\s*(?:quantity\s+only|total\s+packages|packaging\s+summary|"
            r"shipment\s+summary)\s*[:=]",
            text,
            re.IGNORECASE,
        )
    )


def is_ratio_package_evidence(value: str, excerpt: str) -> bool:
    """Return whether a proposed count is actually the tail of a product ratio."""
    count = re.escape(value.strip())
    return bool(
        re.search(
            rf"\d\s*/\s*{count}\s*(?:big\s*bags?|bags?|pallets?|cartons?)\b",
            excerpt,
            re.IGNORECASE,
        )
    ) and not any(
        not count_follows_product_ratio(excerpt, match.start())
        for match in re.finditer(
            rf"(?<![\w/.,]){count}\s*(?:big\s*bags?|bags?|pallets?|cartons?)\b", excerpt, re.IGNORECASE
        )
    )


def count_follows_product_ratio(text: str, offset: int) -> bool:
    """Recognize ratio punctuation even when OCR inserts arbitrary spaces."""
    return bool(re.search(r"\d\s*/\s*$", text[:offset]))


def package_evidence_unit(excerpt: str) -> str | None:
    """Identify a printed package level; never equate pallets with inner bags."""
    match = re.search(r"(?<![\w/.,])\d+\s*(big\s*bags?|bags?|pallets?|cartons?|boxes|drums?)\b", excerpt, re.IGNORECASE)
    if not match:
        return None
    token = re.sub(r"\s+", "", match[1].lower())
    if token.startswith("bigbag"):
        return "bigbag"
    return {"boxes": "box"}.get(token, token.rstrip("s"))
