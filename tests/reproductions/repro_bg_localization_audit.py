"""Reproduce Bulgarian localization gaps in UI copy and LLM prompts."""

from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _flatten_keys(value: object, prefix: str = "") -> set[str]:
    """Return dot-separated keys from a nested locale dictionary."""

    if not isinstance(value, dict):
        return {prefix.rstrip(".")}
    keys: set[str] = set()
    for key, child in value.items():
        keys.update(_flatten_keys(child, f"{prefix}{key}."))
    return keys


def main() -> None:
    """Fail when known Bulgarian localization gaps are present."""

    en_locale = json.loads((ROOT / "app" / "locales" / "en.json").read_text(encoding="utf-8"))
    bg_locale = json.loads((ROOT / "app" / "locales" / "bg.json").read_text(encoding="utf-8"))
    assert _flatten_keys(en_locale) == _flatten_keys(bg_locale), "English and Bulgarian locale keys differ."

    prompt_files = [
        ROOT / "src" / "customs_assistant" / "valuation" / "prompts.py",
        ROOT / "src" / "customs_assistant" / "batch" / "document_intelligence" / "triage.py",
        ROOT / "src" / "customs_assistant" / "batch" / "ocr.py",
        ROOT / "src" / "customs_assistant" / "core" / "conversation.py",
    ]
    for prompt_file in prompt_files:
        source = prompt_file.read_text(encoding="utf-8")
        assert "language_name" in source or "language_instruction" in source, (
            f"{prompt_file.relative_to(ROOT)} has LLM prompts without an explicit language slot."
        )

    ui_sources = "\n".join(
        path.read_text(encoding="utf-8")
        for path in [
            ROOT / "app" / "components" / "banner.py",
            ROOT / "app" / "main.py",
            ROOT / "app" / "pages" / "batch" / "fasthtml_routes.py",
            ROOT / "app" / "pages" / "chat" / "fasthtml_routes.py",
            ROOT / "app" / "pages" / "operations" / "routes.py",
        ]
    )
    for phrase in [
        "Was this useful?",
        "Tax / VAT",
        "Discount",
        "Export Audit Trail",
        "advisory drafts and require human review",
    ]:
        assert phrase not in ui_sources, f"Hard-coded English UI phrase remains: {phrase}"


if __name__ == "__main__":
    main()
