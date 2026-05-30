"""Language helpers shared by UI-facing LLM workflows."""

from __future__ import annotations

LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "bg": "Bulgarian",
}


def normalize_language_code(language: str | None) -> str:
    """Return a supported language code for UI-facing model output.

    Args:
        language: Optional ISO-like language code from the session or batch job.

    Returns:
        Supported two-letter language code, defaulting to ``"en"``.

    Raises:
        None.
    """

    code = (language or "en").strip().lower()
    return code if code in LANGUAGE_NAMES else "en"


def language_name(language: str | None) -> str:
    """Return the English display name for a supported language code.

    Args:
        language: Optional ISO-like language code.

    Returns:
        Language name suitable for inclusion in cross-provider prompts.

    Raises:
        None.
    """

    return LANGUAGE_NAMES[normalize_language_code(language)]


def prompt_response_instruction(language: str | None) -> str:
    """Return a consistent language instruction for LLM prompts.

    Args:
        language: Optional ISO-like language code.

    Returns:
        Prompt instruction preserving machine-readable schema values while
        localizing user-facing text.

    Raises:
        None.
    """

    name = language_name(language)
    return (
        f"Respond in {name}. Keep JSON keys, enum values, codes, currency codes, "
        "country codes, and cited source excerpts exactly as requested. Translate "
        f"user-facing explanations, rationales, questions, and descriptions into {name}."
    )
