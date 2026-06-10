"""Shared display-formatting helpers for reviewer-facing surfaces."""

import re


def format_taric_display(value: object) -> str:
    """Format TARIC/CN codes with dotted reviewer-facing grouping.

    Args:
        value: Raw TARIC, CN, or masked BTI nomenclature code.

    Returns:
        Dotted TARIC/CN code when the value is code-like. Non-code text is
        returned unchanged so callers can pass placeholders safely.
    """

    if value is None:
        return ""
    text = str(value).strip()
    if not text or re.search(r"[A-Za-z]", text):
        return text

    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) < 4:
        return text

    suffix = text[text.find("*") :] if "*" in text else ""
    groups: list[str] = [digits[:4]]
    if len(digits) >= 6:
        groups.append(digits[4:6])
    if len(digits) >= 8:
        groups.append(digits[6:8])
    if len(digits) >= 10:
        groups.append(digits[8:10])
    if len(digits) > 10:
        groups.append(digits[10:])
    return ".".join(group for group in groups if group) + suffix


def normalize_taric_digits(value: object) -> str:
    """Return only numeric TARIC/CN digits from a display or raw code.

    Args:
        value: Dotted display code, raw code, or other object.

    Returns:
        Numeric digits from the supplied value.
    """

    return "".join(character for character in str(value or "") if character.isdigit())
