"""
Internationalization — loads translations from JSON locale files.
"""

import json
from contextvars import ContextVar
from pathlib import Path

_LOCALES_DIR = Path(__file__).parent / "locales"

STRINGS: dict[str, dict] = {}

for locale_file in _LOCALES_DIR.glob("*.json"):
    lang = locale_file.stem  # e.g. "en", "bg"
    with open(locale_file, encoding="utf-8") as f:
        STRINGS[lang] = json.load(f)

DEFAULT_LANG = "bg"

# Per-request language storage
_current_lang: ContextVar[str] = ContextVar("current_lang", default=DEFAULT_LANG)


def set_lang(lang: str):
    """Set the current language for this context."""
    _current_lang.set(lang)


def get_lang() -> str:
    """Get the current language for this context, with a fallback to the session."""
    lang = _current_lang.get()

    # ContextVar might not propagate correctly across all async/sync boundaries in FastHTML
    # Fallback to checking the current request's session directly if available
    try:
        from fasthtml.common import get_request

        req = get_request()
        if req and hasattr(req, "session"):
            session_lang = req.session.get("lang")
            if session_lang:
                return session_lang
    except Exception:
        pass

    return lang


def t(key: str, lang: str | None = None) -> str:
    """
    Retrieve a translated string.

    Args:
        key (str): Dot-separated key (e.g., 'btn.submit').
        lang (str, optional): Language code ('en' or 'bg'). Defaults to None.

    Returns:
        str: The translated string or a formatted fallback if not found.
    """
    if lang is None:
        lang = get_lang()

    parts = key.split(".")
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


def t_strict(key: str, lang: str | None = None) -> str:
    """Return a translation and fail closed when the locale key is missing.

    Reviewer-facing validation and approval guidance must never fall back to a
    humanized internal key.  Callers that render those trust-boundary messages
    use this strict accessor so missing locale coverage is caught by tests.

    Args:
        key: Dot-separated locale key.
        lang: Explicit language code, or the current request language.

    Returns:
        The translated string.

    Raises:
        KeyError: If the language or translation key is missing.
    """

    resolved_lang = lang or get_lang()
    if resolved_lang not in STRINGS:
        raise KeyError(f"Unknown locale: {resolved_lang}")

    value: object = STRINGS[resolved_lang]
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            raise KeyError(f"Missing translation key for {resolved_lang}: {key}")
        value = value[part]

    if not isinstance(value, str):
        raise KeyError(f"Translation key is not text for {resolved_lang}: {key}")
    return value
