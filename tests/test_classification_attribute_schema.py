"""Tests for classification chapter attribute schemas."""

import pytest

from customs_assistant.classification.attribute_schema import (
    AttributeRequirement,
    AttributeSchemaRegistry,
    normalize_chapter,
)
from customs_assistant.classification.context import ContextEngine


def test_normalize_chapter_accepts_taric_code() -> None:
    """Should normalize full TARIC codes to a two-digit chapter."""
    assert normalize_chapter("0202305090") == "02"
    assert normalize_chapter("84.71.30.00.00") == "84"
    assert normalize_chapter("7") == "07"


def test_normalize_chapter_rejects_invalid_values() -> None:
    """Should reject values that cannot resolve to TARIC chapters."""
    with pytest.raises(ValueError, match="contain digits"):
        normalize_chapter("chapter")

    with pytest.raises(ValueError, match="between 01 and 97"):
        normalize_chapter("9900000000")


def test_registry_returns_curated_textile_schema() -> None:
    """Should return apparel-specific attributes for Chapters 61 and 62."""
    registry = AttributeSchemaRegistry()

    match = registry.get_schema_for_chapter("6109100000")
    attribute_keys = {attribute.key for attribute in match.attribute_schema.attributes}

    assert match.chapter == "61"
    assert not match.is_fallback
    assert match.attribute_schema.schema_id == "textiles-apparel-footwear"
    assert "fiber_composition" in attribute_keys
    assert "gender_size" in attribute_keys


def test_registry_returns_machinery_power_rating_schema() -> None:
    """Should include power-rating guidance for machinery chapters."""
    registry = AttributeSchemaRegistry()

    match = registry.get_schema_for_chapter("8471300000")
    power_rating = next(attribute for attribute in match.attribute_schema.attributes if attribute.key == "power_rating")

    assert match.attribute_schema.schema_id == "machinery-electrical-transport"
    assert power_rating.requirement == AttributeRequirement.CONDITIONAL
    assert "voltage" in power_rating.prompt.lower()


def test_registry_returns_alcohol_attribute_for_chapter_22() -> None:
    """Should include alcohol strength for beverage classification."""
    registry = AttributeSchemaRegistry()

    match = registry.get_schema_for_chapter("2203000100")
    attribute_keys = {attribute.key for attribute in match.attribute_schema.attributes}

    assert match.attribute_schema.schema_id == "prepared-food-beverages-tobacco"
    assert "alcohol_strength" in attribute_keys
    assert "packaging" in attribute_keys


def test_registry_uses_generic_fallback_for_uncurated_chapter() -> None:
    """Should still provide useful attributes when a chapter is not curated."""
    registry = AttributeSchemaRegistry()

    match = registry.get_schema_for_chapter("2501000000")
    attribute_keys = {attribute.key for attribute in match.attribute_schema.attributes}

    assert match.chapter == "25"
    assert match.is_fallback
    assert match.attribute_schema.schema_id == "generic-product"
    assert {"primary_material", "function", "packaging"}.issubset(attribute_keys)


def test_format_schema_context_deduplicates_chapters() -> None:
    """Should format a concise checklist without repeating duplicate chapters."""
    registry = AttributeSchemaRegistry()

    context = registry.format_schema_context(["6109100000", "61", "8471300000"])

    assert "# Product Attribute Checklist" in context
    assert context.count("## Chapter 61") == 1
    assert "Fiber composition" in context
    assert "Power rating" in context


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [False, True])
async def test_llm_chapter_identification_filters_invalid_chapters(monkeypatch, wrapped) -> None:
    """LLM chapter hints should not crash context assembly when noisy."""

    class DummyProvider:
        async def generate_json(self, **kwargs) -> list[str] | dict[str, list[str]]:
            chapters = ["99", "8471", "7", "not-a-code", "84"]
            return {"chapters": chapters} if wrapped else chapters

    monkeypatch.setattr(
        "customs_assistant.classification.context.get_llm_provider",
        lambda config: pytest.fail("injected provider must be reused"),
    )
    engine = ContextEngine(
        data_path="missing-data-path",
        llm_provider=DummyProvider(),
    )

    chapters = await engine.identify_chapters_via_llm("industrial computer")

    assert chapters == ["84", "07"]
