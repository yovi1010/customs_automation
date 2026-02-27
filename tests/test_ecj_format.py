import pytest
from unittest.mock import MagicMock, patch
import sys

# Mocking modules that might fail to import due to missing dependencies
# This is a workaround for the current environment state
mock_pydantic = MagicMock()
sys.modules["pydantic"] = mock_pydantic
mock_pydantic.BaseModel = MagicMock
mock_pydantic.Field = MagicMock

from customs_assistant.classification.ecj_search import ECJSearchEngine

class TestTaricFormatting:
    """Tests for TARIC code formatting in ECJSearchEngine."""

    @pytest.fixture
    def engine(self):
        """Provide an ECJSearchEngine instance with a mocked provider."""
        # Use patch to avoid issues with get_config() if it also uses pydantic/dotenv
        with patch("customs_assistant.classification.ecj_search.get_config") as mock_get_config:
            mock_get_config.return_value.ecj_search_mode = MagicMock()
            return ECJSearchEngine(llm_provider=MagicMock())

    def test_format_taric_standard(self, engine):
        """Test standard 10-digit TARIC code formatting."""
        assert engine._format_taric("0202305090") == "0202.30.50.90"

    def test_format_taric_short(self, engine):
        """Test short TARIC code padding."""
        assert engine._format_taric("0202") == "0202.00.00.00"
        assert engine._format_taric("020230") == "0202.30.00.00"

    def test_format_taric_cleaning(self, engine):
        """Test cleaning of spaces and dots."""
        assert engine._format_taric("0202 30 50 90") == "0202.30.50.90"
        assert engine._format_taric("0202.30.50.90") == "0202.30.50.90"
        assert engine._format_taric("0202.30 50") == "0202.30.50.00"

    def test_format_taric_long(self, engine):
        """Test truncation of long codes."""
        assert engine._format_taric("0202305090123") == "0202.30.50.90"

    def test_format_taric_empty(self, engine):
        """Test empty string formatting."""
        assert engine._format_taric("") == "0000.00.00.00"
