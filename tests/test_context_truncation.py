"""
Tests for context truncation behavior (CLS-003).

Tests the section notes truncation limit and warning mechanism.
"""

from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.classification.context import ContextEngine


class TestSectionNotesTruncation:
    """Test section notes truncation behavior."""

    def test_short_section_no_truncation(self):
        """Test that short sections (e.g., Section I) don't trigger truncation warning."""
        # Create mock data with short section notes
        mock_hs_data = [
            {
                "roman_id": "I",
                "title": "Live Animals; Animal Products",
                "legal_notes": "This is a short section note that is well under the limit.",
                "chapters": []
            }
        ]

        engine = ContextEngine()
        engine.hs_data = mock_hs_data

        notes_text, warnings = engine._get_section_notes_with_truncation_check()

        assert "Section I" in notes_text
        assert len(warnings) == 0, "Short sections should not trigger truncation warning"

    def test_long_section_truncation_warning(self):
        """Test that sections exceeding 8000 chars trigger truncation warning."""
        # Create mock data with very long section notes
        long_notes = "A" * 9000  # 9000 chars, exceeds 8000 limit

        mock_hs_data = [
            {
                "roman_id": "XVI",
                "title": "Machinery and Mechanical Appliances",
                "legal_notes": long_notes,
                "chapters": []
            }
        ]

        engine = ContextEngine()
        engine.hs_data = mock_hs_data

        notes_text, warnings = engine._get_section_notes_with_truncation_check(max_length=8000)

        assert len(notes_text) <= 8000, "Notes should be truncated to max_length"
        assert "XVI" in warnings, "Section XVI should be in truncation warnings"

    @pytest.mark.asyncio
    async def test_truncation_warning_message_in_context(self):
        """Test that truncation warning is appended to classification context."""
        # Create mock data that will trigger truncation
        long_notes = "A" * 60000

        mock_hs_data = [
            {
                "roman_id": "XVI",
                "title": "Machinery and Mechanical Appliances",
                "legal_notes": long_notes,
                "chapters": [
                    {"number": "84", "title": "Nuclear reactors, boilers...", "legal_notes": "", "explanatory_notes": "", "headings": []},
                    {"number": "85", "title": "Electrical machinery...", "legal_notes": "", "explanatory_notes": "", "headings": []}
                ]
            }
        ]

        with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
            mock_provider = AsyncMock()
            mock_provider.generate_json.return_value = ["84", "85"]
            mock_get_provider.return_value = mock_provider

            engine = ContextEngine()
            engine.hs_data = mock_hs_data

            context = await engine.get_classification_context("electrical equipment")

            assert "LEGAL NOTES TRUNCATED" in context
            assert "Verify exclusions manually" in context

    def test_multiple_sections_partial_truncation(self):
        """Test that multiple sections are handled correctly when truncation occurs."""
        # Create multiple sections where later ones get truncated
        sections = []
        for i in range(10):
            sections.append({
                "roman_id": str(i + 1),
                "title": f"Section {i + 1}",
                "legal_notes": "B" * 1000,  # Each section has 1000 chars
                "chapters": []
            })

        engine = ContextEngine()
        engine.hs_data = sections

        notes_text, warnings = engine._get_section_notes_with_truncation_check(max_length=8000)

        # Should have some warnings since total would exceed 8000
        assert len(notes_text) <= 8000
        # Some later sections should be truncated
        assert len(warnings) > 0

    @pytest.mark.asyncio
    async def test_chapter_85_context_includes_section_xvi(self):
        """Test that requesting context for Chapter 85 includes Section XVI notes."""
        # Section XVI covers Chapters 84-85
        mock_hs_data = [
            {
                "roman_id": "XVI",
                "title": "Machinery and Mechanical Appliances; Electrical Equipment",
                "legal_notes": "Section XVI legal notes covering Chapters 84-85.",
                "chapters": [
                    {
                        "number": "84",
                        "title": "Nuclear reactors, boilers, machinery",
                        "legal_notes": "Chapter 84 notes",
                        "explanatory_notes": "",
                        "headings": []
                    },
                    {
                        "number": "85",
                        "title": "Electrical machinery and equipment",
                        "legal_notes": "Chapter 85 notes",
                        "explanatory_notes": "",
                        "headings": []
                    }
                ]
            }
        ]

        with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
            mock_provider = AsyncMock()
            mock_provider.generate_json.return_value = ["85"]
            mock_get_provider.return_value = mock_provider

            engine = ContextEngine()
            engine.hs_data = mock_hs_data

            context = await engine.get_classification_context("electrical phone")

            assert "Section XVI" in context
            assert "Chapter 85" in context
            assert "Electrical machinery" in context

    @pytest.mark.asyncio
    async def test_chapter_87_context_includes_relevant_section_before_early_sections(self):
        """Chapter-specific context should not spend section budget before Section XVII."""

        mock_hs_data = [
            {
                "roman_id": "I",
                "title": "Live Animals; Animal Products",
                "legal_notes": "Section I irrelevant notes. " * 200,
                "chapters": [
                    {
                        "number": "01",
                        "title": "Live animals",
                        "legal_notes": "",
                        "explanatory_notes": "",
                        "headings": [],
                    }
                ],
            },
            {
                "roman_id": "XI",
                "title": "Textiles and Textile Articles",
                "legal_notes": "Section XI irrelevant textile notes. " * 200,
                "chapters": [
                    {
                        "number": "61",
                        "title": "Knitted apparel",
                        "legal_notes": "",
                        "explanatory_notes": "",
                        "headings": [],
                    }
                ],
            },
            {
                "roman_id": "XVII",
                "title": "Vehicles, Aircraft, Vessels and Associated Transport Equipment",
                "legal_notes": "Section XVII vehicle legal notes.",
                "chapters": [
                    {
                        "number": "87",
                        "title": "Vehicles other than railway or tramway rolling stock",
                        "legal_notes": "Chapter 87 legal notes.",
                        "explanatory_notes": "",
                        "headings": [],
                    }
                ],
            },
        ]

        with patch('customs_assistant.classification.context.get_llm_provider') as mock_get_provider:
            mock_provider = AsyncMock()
            mock_provider.generate_json.return_value = ["87"]
            mock_get_provider.return_value = mock_provider

            engine = ContextEngine()
            engine.hs_data = mock_hs_data

            context = await engine.get_classification_context("passenger car")

            assert "Section XVII" in context
            assert "Chapter 87" in context
            assert "Section XI" not in context
            assert "LEGAL NOTES TRUNCATED" not in context

    def test_get_relevant_section_notes_returns_only_sections_for_detected_chapters(self):
        """Relevant section lookup should walk chapter membership in the HS hierarchy."""

        engine = ContextEngine()
        engine.hs_data = [
            {
                "roman_id": "XVI",
                "title": "Machinery and Mechanical Appliances; Electrical Equipment",
                "legal_notes": "Section XVI notes.",
                "chapters": [
                    {"number": "84", "title": "Machinery", "legal_notes": "", "explanatory_notes": "", "headings": []},
                    {"number": "85", "title": "Electrical", "legal_notes": "", "explanatory_notes": "", "headings": []},
                ],
            },
            {
                "roman_id": "XVII",
                "title": "Transport Equipment",
                "legal_notes": "Section XVII notes.",
                "chapters": [
                    {"number": "87", "title": "Vehicles", "legal_notes": "", "explanatory_notes": "", "headings": []},
                ],
            },
        ]

        notes_text, warnings = engine.get_relevant_section_notes(["85", "87"])

        assert "Section XVI" in notes_text
        assert "Section XVII" in notes_text
        assert warnings == []


class TestLoggingBehavior:
    """Test logging behavior for truncation events."""

    def test_truncation_logs_warning(self, caplog):
        """Test that truncation events are logged at WARNING level."""
        import logging

        long_notes = "A" * 9000
        mock_hs_data = [
            {
                "roman_id": "XVI",
                "title": "Machinery",
                "legal_notes": long_notes,
                "chapters": []
            }
        ]

        engine = ContextEngine()
        engine.hs_data = mock_hs_data

        with caplog.at_level(logging.WARNING):
            engine._get_section_notes_with_truncation_check(max_length=8000)

        # Check that a warning was logged
        assert any("truncated" in record.message.lower() for record in caplog.records)
        assert any(record.levelname == "WARNING" for record in caplog.records)
