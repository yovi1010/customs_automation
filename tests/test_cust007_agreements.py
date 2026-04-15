import sys
import os
import unittest
from unittest.mock import MagicMock, patch

# Ensure we can import from src
sys.path.append('src')

from customs_assistant.origin.rules_data import get_agreement_rules, ProofOfOriginType
from customs_assistant.origin.engine import AGREEMENT_ALIASES, AGREEMENT_NAMES, OriginEngine

class TestCust007Agreements(unittest.TestCase):

    def test_evfta_exists(self):
        rules = get_agreement_rules("evfta")
        self.assertIsNotNone(rules)
        self.assertEqual(rules.agreement_slug, "evfta")
        self.assertEqual(rules.agreement_name, "EU-Vietnam Free Trade Agreement")
        textile_rule = rules.tolerance.get_rule_for_chapter(55)  # Ch. 55 — Man-made staple fibres
        self.assertIsNotNone(textile_rule)
        self.assertEqual(textile_rule.value, 10.0)
        self.assertTrue(ProofOfOriginType.EUR1 in rules.proof_requirements.accepted_proofs)

    def test_eu_korea_exists(self):
        rules = get_agreement_rules("eu_korea")
        self.assertIsNotNone(rules)
        self.assertEqual(rules.agreement_name, "EU-South Korea Free Trade Agreement")
        # EU-Korea requires Approved Exporter > 6000 EUR
        self.assertEqual(rules.proof_requirements.approved_exporter_threshold_eur, 6000)

    def test_eusfta_exists(self):
        rules = get_agreement_rules("eusfta")
        self.assertIsNotNone(rules)
        self.assertEqual(rules.agreement_name, "EU-Singapore Free Trade Agreement")

    def test_eu_turkey_exists(self):
        rules = get_agreement_rules("eu_turkey")
        self.assertIsNotNone(rules)
        self.assertEqual(rules.agreement_name, "EU-Turkey Customs Union")
        self.assertTrue(ProofOfOriginType.ATR in rules.proof_requirements.accepted_proofs)

    def test_gsp_standard_exists(self):
        rules = get_agreement_rules("gsp_standard")
        self.assertIsNotNone(rules)
        self.assertEqual(rules.agreement_name, "Generalised Scheme of Preferences (GSP) - Standard")
        any_rule = rules.tolerance.get_rule_for_chapter(85)  # GSP has uniform 15% for all chapters
        self.assertIsNotNone(any_rule)
        self.assertEqual(any_rule.value, 15.0)

    def test_gsp_plus_exists(self):
        rules = get_agreement_rules("gsp_plus")
        self.assertIsNotNone(rules)
        self.assertEqual(rules.agreement_name, "Generalised Scheme of Preferences (GSP) - Special Incentive Arrangement (GSP+)")
        any_rule = rules.tolerance.get_rule_for_chapter(85)  # GSP+ has uniform 15% for all chapters
        self.assertIsNotNone(any_rule)
        self.assertEqual(any_rule.value, 15.0)

    def test_gsp_eba_exists(self):
        rules = get_agreement_rules("gsp_eba")
        self.assertIsNotNone(rules)
        self.assertEqual(rules.agreement_name, "Generalised Scheme of Preferences (GSP) - Everything But Arms (EBA)")
        any_rule = rules.tolerance.get_rule_for_chapter(85)  # EBA has uniform 15% for all chapters
        self.assertIsNotNone(any_rule)
        self.assertEqual(any_rule.value, 15.0)

    def test_aliases_resolution(self):
        # Mock dependencies for OriginEngine initialization
        with patch('customs_assistant.origin.engine.get_origin_config') as mock_config, \
             patch('customs_assistant.origin.engine.get_llm_provider'):

            # Setup mock config
            mock_config.return_value.provider.value = "mock"
            mock_config.return_value.model = "mock"

            engine = OriginEngine(db_path=":memory:", chroma_path=":memory:")

            test_cases = [
                ("I am importing from Vietnam under EVFTA", "evfta"),
                ("Products from South Korea", "eu_korea"),
                ("Goods from Singapore", "eusfta"),
                ("Turkey Customs Union A.TR", "eu_turkey"),
                ("GSP scheme", "gsp_standard"),
                ("GSP+ arrangement", "gsp_plus"),
                ("EBA benefits", "gsp_eba"),
                ("Everything But Arms", "gsp_eba"),
            ]

            for text, expected_slug in test_cases:
                slug, _ = engine._extract_agreement(text)
                self.assertEqual(slug, expected_slug, f"Failed for text: {text}")

if __name__ == '__main__':
    unittest.main()
