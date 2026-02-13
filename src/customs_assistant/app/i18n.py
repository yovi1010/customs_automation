"""
Internationalization — loads translations from JSON locale files.
"""

import json
from pathlib import Path

_LOCALES_DIR = Path(__file__).parent / "locales"

STRINGS: dict[str, dict] = {}

for locale_file in _LOCALES_DIR.glob("*.json"):
    lang = locale_file.stem  # e.g. "en", "bg"
    with open(locale_file, encoding="utf-8") as f:
        STRINGS[lang] = json.load(f)

DEFAULT_LANG = 'bg'


def t(key: str, lang: str = None) -> str:
    """
    Retrieve a translated string.

    Args:
        key (str): Dot-separated key (e.g., 'btn.submit').
        lang (str, optional): Language code ('en' or 'bg'). Defaults to None.

    Returns:
        str: The translated string or a formatted fallback if not found.
    """
    if lang is None:
        lang = DEFAULT_LANG

    parts = key.split('.')
    # Try getting the language dict, fallback to default language, then empty dict
    value = STRINGS.get(lang, STRINGS.get(DEFAULT_LANG, {}))

    for part in parts:
        if isinstance(value, dict):
            value = value.get(part)
        else:
            value = None
            break

    if isinstance(value, str):
        return value

    # Fallback: convert "chat.status_received" → "Status Received"
    return key.split(".")[-1].replace("_", " ").title()
