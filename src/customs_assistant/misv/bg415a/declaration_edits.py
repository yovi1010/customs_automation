"""Validated, reviewer-owned leaf overrides for unsigned declaration XML."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from lxml import etree

from customs_assistant.misv.bg415a.field_catalog import get_bg415a_field_catalog


def normalize_declaration_path(path: str) -> str:
    """Remove occurrence indexes for exact catalog matching."""
    return re.sub(r"\[[1-9]\d*\]", "", path)


def validate_declaration_edit(path: str, value: str) -> str:
    """Validate a catalog leaf and normalize a reviewer-entered scalar."""
    catalog = get_bg415a_field_catalog()
    normalized = normalize_declaration_path(path)
    entry = next((entry for entry in catalog if entry.xml_path == normalized), None)
    if entry is None or entry.kind != "element" or any(e.xml_path.startswith(normalized + "/") for e in catalog):
        raise ValueError("Unknown declaration field")
    value = value.strip()
    if not value:
        return ""
    # Reject characters XML cannot serialize, without reflecting user data.
    try:
        etree.Element("value").text = value
    except ValueError as exc:
        raise ValueError("Invalid XML text") from exc
    fmt = entry.format_type or ""
    numeric = re.fullmatch(r"n(\.\.)?(\d+)(?:\.(\d+))?", fmt)
    if numeric:
        decimal_places = int(numeric.group(3) or 0)
        value = value.replace(" ", "").replace("\u00a0", "").replace("\u202f", "").replace(",", ".")
        try:
            amount = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("Invalid number") from exc
        if not amount.is_finite() or amount < 0:
            raise ValueError("Invalid number")
        if not re.fullmatch(r"\d+(?:\.\d+)?", value):
            raise ValueError("Invalid number")
        if len(value.partition(".")[2]) > decimal_places or len(value.replace(".", "")) > int(numeric.group(2)):
            raise ValueError("Number exceeds field precision")
        if not numeric.group(1) and len(value) != int(numeric.group(2)):
            raise ValueError("Incorrect number length")
    else:
        text_format = re.fullmatch(r"(an|a)(\.\.)?(\d+)", fmt)
        if text_format:
            limit = int(text_format.group(3))
            if len(value) > limit or (not text_format.group(2) and len(value) != limit):
                raise ValueError("Incorrect field length")
            if text_format.group(1) == "a" and not value.isalpha():
                raise ValueError("Letters required")
    return value


def apply_declaration_edits(root: etree._Element, edits: dict[str, str]) -> None:
    """Apply validated leaf edits in catalog order to a local draft tree.

    Existing repeated groups require an explicit occurrence. New goods items
    cannot be created by a scalar edit. Empty values remove the leaf text.
    """
    catalog = get_bg415a_field_catalog()
    rank = {entry.xml_path.replace("/CUSDEC", ""): i for i, entry in enumerate(catalog)}
    for path, raw in edits.items():
        value = validate_declaration_edit(path, raw)
        parts = path.replace("/CUSDEC", "").split("/")[1:]
        parent = root
        prefix = "BG415A"
        for position, part in enumerate(parts):
            match = re.fullmatch(r"([A-Za-z][A-Za-z0-9]*)(?:\[([1-9]\d*)\])?", part)
            if match is None:
                raise ValueError("Invalid declaration path")
            tag, occurrence = match.groups()
            siblings = parent.findall(tag)
            if len(siblings) > 1 and occurrence is None:
                raise ValueError("Choose an individual occurrence")
            index = int(occurrence or 1) - 1
            prefix += "/" + tag
            if index < len(siblings):
                child = siblings[index]
            else:
                if occurrence is not None or tag == "GOODITEM":
                    raise ValueError("Declaration occurrence does not exist")
                child = etree.Element(tag)
                parent_prefix = prefix.rsplit("/", 1)[0]
                insert_at = next(
                    (
                        i
                        for i, sibling in enumerate(parent)
                        if rank.get(parent_prefix + "/" + sibling.tag, 10**9) > rank.get(prefix, 10**9)
                    ),
                    len(parent),
                )
                parent.insert(insert_at, child)
            if position == len(parts) - 1:
                child.text = value or None
            parent = child
