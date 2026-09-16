"""Tests for HS hierarchy normalization in the classification ContextEngine.

The shipped ``customs_hierarchy.json`` stores each Section as several
fragments (notes-only record with no chapters, chapters-only record with no
notes) and repeats every chapter as legal-notes / explanatory-notes / headings
fragments. These tests reproduce that shape synthetically and, when the real
data file is present locally, assert against it as well.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from customs_assistant.classification.context import ContextEngine, normalize_hs_hierarchy


def _split_shape_fixture() -> list[dict]:
    """Return a hierarchy shaped like the shipped JSON (split + duplicated)."""

    return [
        {
            "roman_id": "XVI",
            "title": "MACHINERY AND MECHANICAL APPLIANCES",
            "legal_notes": "Section XVI Note 2: parts of machines are classified per rules (a)-(c).",
            "explanatory_notes": "",
            "chapters": [],
        },
        {
            "roman_id": "XVI",
            "title": "MACHINERY AND MECHANICAL APPLIANCES Notes. 1. - This Section does not cover ...",
            "legal_notes": "",
            "explanatory_notes": "",
            "chapters": [
                {
                    "number": "84",
                    "title": "Nuclear reactors, boilers, machinery",
                    "legal_notes": "Chapter 84 Note 1: This Chapter does not cover millstones.",
                    "explanatory_notes": "",
                    "headings": [],
                },
                {
                    "number": "84",
                    "title": "Nuclear reactors, boilers, machinery Notes. 1. - ...",
                    "legal_notes": "",
                    "explanatory_notes": "",
                    "headings": [
                        {
                            "code": "8481",
                            "description": "Taps, cocks, valves",
                            "explanatory_notes": "Valves explanatory text.",
                            "subheadings": [{"code": "848180", "description": "Other appliances"}],
                        }
                    ],
                },
                {
                    "number": "85",
                    "title": "Electrical machinery",
                    "legal_notes": "Chapter 85 Note 1.",
                    "explanatory_notes": "",
                    "headings": [],
                },
                {
                    "number": "85",
                    "title": "Electrical machinery",
                    "legal_notes": "",
                    "explanatory_notes": "Chapter 85 general explanatory text.",
                    "headings": [],
                },
            ],
        },
        {
            "roman_id": "XVII",
            "title": "VEHICLES",
            "legal_notes": "Section XVII Note 1.",
            "explanatory_notes": "",
            "chapters": [],
        },
        {
            "roman_id": "XVII",
            "title": "VEHICLES",
            "legal_notes": "",
            "explanatory_notes": "",
            "chapters": [
                {"number": "87", "title": "Vehicles", "legal_notes": "Ch 87 note.", "explanatory_notes": "", "headings": []},
            ],
        },
        # A fully duplicated section (the shipped file repeats XVII twice).
        {
            "roman_id": "XVII",
            "title": "VEHICLES",
            "legal_notes": "",
            "explanatory_notes": "",
            "chapters": [
                {"number": "87", "title": "Vehicles", "legal_notes": "Ch 87 note.", "explanatory_notes": "", "headings": []},
            ],
        },
    ]


def _engine_with(records: list[dict]) -> ContextEngine:
    engine = ContextEngine.__new__(ContextEngine)
    engine._llm_provider = None
    engine.data_path = Path(".")
    engine.hs_data = normalize_hs_hierarchy(records)
    engine.cn_data = {}
    from customs_assistant.classification.attribute_schema import AttributeSchemaRegistry

    engine.attribute_schema_registry = AttributeSchemaRegistry()
    return engine


class TestNormalizeHsHierarchy:
    def test_merges_split_sections_and_chapter_fragments(self) -> None:
        normalized = normalize_hs_hierarchy(_split_shape_fixture())

        assert [record["roman_id"] for record in normalized] == ["XVI", "XVII"]
        xvi = normalized[0]
        assert xvi["title"] == "MACHINERY AND MECHANICAL APPLIANCES"
        assert "Section XVI Note 2" in xvi["legal_notes"]
        assert [chapter["number"] for chapter in xvi["chapters"]] == ["84", "85"]

        ch84 = xvi["chapters"][0]
        assert ch84["title"] == "Nuclear reactors, boilers, machinery"
        assert "millstones" in ch84["legal_notes"]
        assert [heading["code"] for heading in ch84["headings"]] == ["8481"]
        assert ch84["headings"][0]["subheadings"][0]["code"] == "848180"

        ch85 = xvi["chapters"][1]
        assert ch85["legal_notes"] == "Chapter 85 Note 1."
        assert ch85["explanatory_notes"] == "Chapter 85 general explanatory text."

        xvii = normalized[1]
        assert xvii["legal_notes"] == "Section XVII Note 1."
        assert [chapter["number"] for chapter in xvii["chapters"]] == ["87"]

    def test_relevant_section_notes_survive_split_shape(self) -> None:
        engine = _engine_with(_split_shape_fixture())

        notes, warnings = engine.get_relevant_section_notes(["84"])

        assert "Section XVI" in notes
        assert "Note 2" in notes
        assert "Section XVII" not in notes
        assert warnings == []

    def test_chapter_context_emits_each_chapter_once(self) -> None:
        engine = _engine_with(_split_shape_fixture())

        context = engine.get_chapter_context(["84", "85"])

        assert context.count("## Chapter 84") == 1
        assert context.count("## Chapter 85") == 1
        assert "millstones" in context
        assert "**8481**" in context
        assert "Chapter 85 general explanatory text." in context

    def test_non_list_and_passthrough_records(self) -> None:
        assert normalize_hs_hierarchy({"not": "a list"}) == []
        passthrough = [{"number": "99", "title": "Chapter without section"}]
        assert normalize_hs_hierarchy(passthrough) == passthrough

    def test_idempotent(self) -> None:
        once = normalize_hs_hierarchy(_split_shape_fixture())
        assert normalize_hs_hierarchy(once) == once


_REAL_DATA = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "customs_assistant"
    / "data"
    / "hs_notes"
    / "customs_hierarchy.json"
)


@pytest.mark.skipif(not _REAL_DATA.exists(), reason="shipped customs_hierarchy.json not present locally")
class TestRealHierarchyData:
    """Guard against the split/duplicated shape regressing on the real file."""

    def test_real_file_yields_one_record_per_section_and_chapter(self) -> None:
        engine = ContextEngine(data_path=str(_REAL_DATA.parents[1]))

        roman_ids = [record["roman_id"] for record in engine.hs_data if "roman_id" in record]
        assert len(roman_ids) == len(set(roman_ids))
        chapter_numbers = [
            chapter["number"] for record in engine.hs_data for chapter in record.get("chapters", [])
        ]
        assert len(chapter_numbers) == len(set(chapter_numbers))
        assert "84" in chapter_numbers

    def test_real_file_section_notes_reach_relevant_lookup(self) -> None:
        engine = ContextEngine(data_path=str(_REAL_DATA.parents[1]))

        xvi_notes, _ = engine.get_relevant_section_notes(["84", "85"])
        assert "Section XVI" in xvi_notes
        assert len(xvi_notes) > 1000

        xi_notes, _ = engine.get_relevant_section_notes(["61", "62"])
        assert "Section XI" in xi_notes

    def test_real_file_chapter_84_rendered_once(self) -> None:
        engine = ContextEngine(data_path=str(_REAL_DATA.parents[1]))

        context = engine.get_chapter_context(["84"])
        assert context.count("## Chapter 84") == 1
        assert "### Legal Notes" in context
        assert "### Headings" in context
