"""
Tests for ORIG-003: EU-Turkey Customs Union vs. Origin Routing
"""
import sys
import asyncio
import unittest
from unittest.mock import MagicMock, AsyncMock, patch

sys.path.append('src')

from customs_assistant.origin.engine import is_eu_turkey_customs_union, OriginEngine
from customs_assistant.core.models import ConfidenceLevel


class TestIsEuTurkeyCustomsUnion(unittest.TestCase):
    """Test the is_eu_turkey_customs_union() chapter classification function."""

    def test_industrial_goods_ch25(self):
        self.assertTrue(is_eu_turkey_customs_union("2523"))

    def test_industrial_goods_ch84(self):
        self.assertTrue(is_eu_turkey_customs_union("8471"))

    def test_industrial_goods_ch97(self):
        self.assertTrue(is_eu_turkey_customs_union("9701"))

    def test_agricultural_ch08(self):
        self.assertFalse(is_eu_turkey_customs_union("0808"))

    def test_ecsc_steel_ch72(self):
        self.assertFalse(is_eu_turkey_customs_union("7208"))

    def test_ch73_is_customs_union(self):
        self.assertTrue(is_eu_turkey_customs_union("7318"))

    def test_empty_string(self):
        self.assertFalse(is_eu_turkey_customs_union(""))


class TestEuTurkeyQueryRouting(unittest.TestCase):
    """Test OriginEngine.query() routing for eu_turkey agreement."""

    def _make_engine(self):
        mock_llm = MagicMock()
        mock_llm.generate = AsyncMock(return_value=(
            '```json\n{"qualifies": null, "confidence": "medium", '
            '"explanation": "PEM origin rules apply.", '
            '"conditions": ["Determine origin under PEM rules"]}```'
        ))
        with patch("customs_assistant.origin.engine.get_origin_config") as mock_config, \
             patch("customs_assistant.origin.engine.get_llm_provider", return_value=mock_llm):
            mock_config.return_value.provider.value = "mock"
            mock_config.return_value.model = "mock"
            engine = OriginEngine(db_path=":memory:", chroma_path=":memory:")
        return engine, mock_llm

    def test_customs_union_bypass_no_llm(self):
        engine, mock_llm = self._make_engine()
        result = asyncio.get_event_loop().run_until_complete(
            engine.query("8471.30", "Origin for machinery from Turkey under EU-Turkey customs union")
        )
        mock_llm.generate.assert_not_called()
        self.assertTrue(result.qualifies_preferential)
        self.assertEqual(result.confidence, ConfidenceLevel.HIGH)
        self.assertIn("A.TR", result.explanation)
        self.assertFalse(result.is_preliminary)

    def test_agricultural_routes_to_pem(self):
        engine, mock_llm = self._make_engine()
        result = asyncio.get_event_loop().run_until_complete(
            engine.query("0808.10", "Origin for apples from Turkey under EU-Turkey")
        )
        self.assertIn("PEM", result.agreement)
        mock_llm.generate.assert_called_once()

    def test_ecsc_steel_routes_to_pem(self):
        engine, mock_llm = self._make_engine()
        result = asyncio.get_event_loop().run_until_complete(
            engine.query("7208.90", "Origin for steel from Turkey under EU-Turkey customs union")
        )
        self.assertIn("PEM", result.agreement)


class TestEuTurkeyRulesData(unittest.TestCase):
    """Test eu_turkey agreement rules in rules_data.py."""

    def test_eu_turkey_rules_exist(self):
        from customs_assistant.origin.rules_data import get_agreement_rules
        rules = get_agreement_rules("eu_turkey")
        self.assertIsNotNone(rules)
        self.assertEqual(rules.agreement_slug, "eu_turkey")

    def test_eu_turkey_ecsc_chapter(self):
        from customs_assistant.origin.rules_data import get_agreement_rules
        rules = get_agreement_rules("eu_turkey")
        ecsc_rule = rules.tolerance.get_rule_for_chapter(72)
        self.assertIsNotNone(ecsc_rule)
        self.assertEqual(ecsc_rule.value, 0.0)

    def test_eu_turkey_special_provisions(self):
        from customs_assistant.origin.rules_data import get_agreement_rules
        rules = get_agreement_rules("eu_turkey")
        provisions = " ".join(rules.special_provisions).lower()
        # Verify ECSC steel exclusion is documented (Ch 72 = coal and steel)
        self.assertIn("steel", provisions)


if __name__ == '__main__':
    unittest.main()
