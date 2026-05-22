"""Structure checks for the SPR-062 competitive positioning pilot package."""

from __future__ import annotations

from pathlib import Path

PACKAGE_PATH = Path("docs/product/competitive_positioning_pilot_package.md")


def test_competitive_positioning_package_covers_required_icps() -> None:
    """The pilot package must keep the target pilot customer profiles explicit."""

    package = PACKAGE_PATH.read_text(encoding="utf-8").lower()

    required_profiles = [
        "import compliance manager",
        "customs broker operations lead",
        "high-sku e-commerce",
    ]

    for profile in required_profiles:
        assert profile in package


def test_competitive_positioning_package_preserves_pilot_artifacts() -> None:
    """The package must include the reusable materials needed for pilot calls."""

    package = PACKAGE_PATH.read_text(encoding="utf-8").lower()

    required_sections = [
        "## sample document sets",
        "## benchmark scenarios",
        "## success metrics",
        "## pricing hypotheses",
        "## demo path",
        "## pilot operating model",
    ]

    for section in required_sections:
        assert section in package


def test_competitive_positioning_package_addresses_compliance_handoff() -> None:
    """The package must preserve liability language and broker handoff boundaries."""

    package = PACKAGE_PATH.read_text(encoding="utf-8").lower()

    required_topics = [
        "human reviewer",
        "does not make autonomous customs declarations",
        "broker handoff",
        "audit dossier",
        "csv/xlsx",
        "source citations",
        "production data",
    ]

    for topic in required_topics:
        assert topic in package


def test_competitive_positioning_package_measures_core_value_claims() -> None:
    """The package must tie positioning to measurable pilot outcomes."""

    package = PACKAGE_PATH.read_text(encoding="utf-8").lower()

    required_metrics = [
        "time saved",
        "error reduction",
        "audit readiness",
        "handoff quality",
        "pricing signal",
    ]

    for metric in required_metrics:
        assert metric in package
