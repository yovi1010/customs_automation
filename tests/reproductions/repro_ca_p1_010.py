"""Reproduce CA-P1-010 unsafe TARIC padding and residual specificity issues."""

from unittest.mock import MagicMock, patch

from customs_assistant.classification.classifier import TARICClassifier


def main() -> None:
    """Fail until short codes are not blindly padded and specificity scoring exists."""

    with patch("customs_assistant.classification.classifier.BTISearchEngine"), patch(
        "customs_assistant.classification.classifier.ECJSearchEngine"
    ):
        classifier = TARICClassifier(llm_provider=MagicMock())

    result = classifier._parse_response(
        '{"taric_code":"330210","description":"Odoriferous mixtures",'
        '"confidence":"medium","reasoning":"HS 3302 applies.",'
        '"alternatives":[],"legal_notes_used":[],"needs_clarification":false}'
    )
    if result.taric_code == "3302100000":
        raise AssertionError("Short 6-digit code was blindly padded to 10 digits")

    specific_score = classifier._score_specificity(
        "8528720010",
        "Reception apparatus for television, colour, with built-in tuner",
    )
    residual_score = classifier._score_specificity(
        "8528720090",
        "Other reception apparatus for television",
    )
    if specific_score <= residual_score:
        raise AssertionError("Specific child did not outrank residual Other child")


if __name__ == "__main__":
    main()
