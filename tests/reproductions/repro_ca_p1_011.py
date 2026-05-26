"""Reproduce CA-P1-011 narrow GIR 3(b) prompt language."""

from customs_assistant.classification.classifier import CLASSIFICATION_PROMPT_TEMPLATE, CLASSIFICATION_SYSTEM_PROMPT


def main() -> None:
    """Fail until composite-goods prompting requires multi-factor GIR 3(b)."""

    prompt_text = f"{CLASSIFICATION_SYSTEM_PROMPT}\n{CLASSIFICATION_PROMPT_TEMPLATE}".lower()
    required_phrases = [
        "consumer perception",
        "marketing/presentation",
        "end-use",
        "function of each component",
        "why gir 1 did not resolve",
        "gir_rule_applied",
        "essential_character_factors",
    ]
    missing = [phrase for phrase in required_phrases if phrase not in prompt_text]
    if missing:
        raise AssertionError(f"Missing GIR 3(b) prompt phrases: {missing}")


if __name__ == "__main__":
    main()
