"""Structure checks for the SPR-050 customer discovery validation plan."""

from __future__ import annotations

from pathlib import Path

PLAN_PATH = Path("docs/product/customer_discovery_validation_plan.md")


def test_customer_discovery_plan_covers_required_personas() -> None:
    """The plan must keep all target discovery personas visible."""

    plan = PLAN_PATH.read_text(encoding="utf-8").lower()

    required_personas = [
        "customs brokers",
        "import compliance managers",
        "e-commerce operators",
        "freight forwarders",
        "customs consultants",
    ]

    for persona in required_personas:
        assert persona in plan


def test_customer_discovery_plan_validates_core_decisions() -> None:
    """The plan must preserve validation coverage for workflow and GTM choices."""

    plan = PLAN_PATH.read_text(encoding="utf-8").lower()

    required_topics = [
        "product master",
        "batch review",
        "origin qualification",
        "pain points",
        "trust requirements",
        "pricing signals",
        "integration requirements",
        "decision thresholds",
        "synthesis output",
    ]

    for topic in required_topics:
        assert topic in plan


def test_customer_discovery_plan_has_operational_artifacts() -> None:
    """The plan must include reusable interview, scoring, and capture structures."""

    plan = PLAN_PATH.read_text(encoding="utf-8").lower()

    required_sections = [
        "## interview structure",
        "## required questions",
        "## scenario prompts",
        "## scoring rubric",
        "## evidence capture template",
    ]

    for section in required_sections:
        assert section in plan
