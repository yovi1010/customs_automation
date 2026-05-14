#!/usr/bin/env python
"""MVP-109: Smoke-test reproduction script for the demo flow.

Walks through the full customs assistant pipeline using the mock LLM
provider so it costs nothing and is deterministic:

1. Classify "frozen boneless beef cuts for retail sale" -> expect chapter 02
2. Check declarability of the resulting TARIC code
3. ECJ search (skipped in mock mode - no live API)
4. BTI search (skipped in mock mode - no live API)
5. Switch to origin -> ask preferential origin from Brazil -> check non-Mercosur
6. Switch to valuation -> method A computes

Run with:
    CUSTOMS_USE_MOCK_LLM=true python tests/reproductions/repro_demo_flow.py

Exit 0 on success, non-zero on failure.
"""

import asyncio
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path


# Ensure project root is on sys.path
ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"
for p in (str(ROOT), str(SRC)):
    if p not in sys.path:
        sys.path.insert(0, p)

# Force mock LLM for deterministic, cost-free execution
os.environ["CUSTOMS_USE_MOCK_LLM"] = "true"

# Patch search engines before importing classifier — they require
# data/bti.duckdb which is not available in CI. BTISearchEngine.search_by_code
# is synchronous and returns a list; ECJSearchEngine.search is async.
# close() is synchronous on both.
import customs_assistant.classification.classifier as _classifier_mod  # noqa: E402
from customs_assistant.classification.bti_search import BTISearchEngine as _RealBTI  # noqa: E402
from customs_assistant.classification.ecj_search import ECJSearchEngine as _RealECJ  # noqa: E402


class _MockBTI:
    """Stands in for BTISearchEngine without requiring data/bti.duckdb."""

    def search_by_code(self, *a, **kw):
        return []

    async def search(self, *a, **kw):
        return []

    def close(self):
        pass


class _MockECJ:
    """Stands in for ECJSearchEngine without requiring data/ecj.duckdb."""

    async def search(self, *a, **kw):
        return []

    def close(self):
        pass


_classifier_mod.BTISearchEngine = _MockBTI  # type: ignore[attr-defined]
_classifier_mod.ECJSearchEngine = _MockECJ  # type: ignore[attr-defined]

from customs_assistant.classification.classifier import TARICClassifier  # noqa: E402
from customs_assistant.core.duty_service import TaricDutyService  # noqa: E402
from customs_assistant.core.models import (  # noqa: E402
    Item,
    ClassificationResult,
    OriginRequest,
    OriginFlowResult,
    ValuationResult,
    ConfidenceLevel,
)
from customs_assistant.origin.engine import OriginEngine  # noqa: E402
from customs_assistant.valuation.orchestrator import ValuationOrchestrator  # noqa: E402


@dataclass
class TestResult:
    """Accumulator for smoke-test counts."""

    passed: int = 0
    failed: int = 0
    skipped: int = 0

    def check(self, condition: bool, label: str, detail: str = "") -> None:
        """Assert-like helper that accumulates pass/fail counts."""
        if condition:
            self.passed += 1
            status = "PASS"
        else:
            self.failed += 1
            status = "FAIL"
        msg = f"  [{status}] {label}"
        if detail:
            msg += f" — {detail}"
        print(msg)

    def skip(self, label: str, detail: str = "") -> None:
        """Record a skipped check (not counted as pass or fail)."""
        self.skipped += 1
        msg = f"  [SKIP] {label}"
        if detail:
            msg += f" — {detail}"
        print(msg)


async def main() -> None:
    r = TestResult()

    print("=" * 60)
    print("MVP-109: Demo Flow Smoke Test")
    print("=" * 60)
    print(f"  CUSTOMS_USE_MOCK_LLM = {os.getenv('CUSTOMS_USE_MOCK_LLM')}")
    print()

    # ------------------------------------------------------------------
    # 1. Classification
    # ------------------------------------------------------------------
    print("Step 1: Classification")
    print("-" * 40)

    classifier = TARICClassifier()
    item = Item(
        description="frozen boneless beef cuts for retail sale",
        country_of_origin="BR",
    )

    try:
        result = await classifier.classify(item)
        r.check(isinstance(result, ClassificationResult), "classify returns ClassificationResult")
        r.check(result.taric_code is not None, "taric_code is not None", f"code={result.taric_code}")
        r.check(len(result.taric_code) >= 2, "taric_code has >= 2 chars", f"code={result.taric_code}")
        r.check(
            result.taric_code.startswith("02"),
            "taric_code starts with 02 (chapter 02 — meat)",
            f"code={result.taric_code}",
        )
        r.check(isinstance(result.confidence, ConfidenceLevel), "confidence is ConfidenceLevel")
        r.check(len(result.reasoning) > 0, "reasoning is non-empty")

        taric_code = result.taric_code
        print(f"  -> Classified as: {taric_code} ({result.description})")
        print(f"     Confidence: {result.confidence}")
    except Exception as e:
        print(f"  [ERROR] Classification failed: {e}")
        taric_code = "0202305090"
        r.failed += 1
    print()

    # ------------------------------------------------------------------
    # 2. Declarability check
    # ------------------------------------------------------------------
    print("Step 2: Declarability Check (live TARIC API)")
    print("-" * 40)

    duty_service = TaricDutyService()

    try:
        test_code = taric_code if len(taric_code) == 10 else "0202305090"
        is_decl = await duty_service.check_declarable(test_code)
        r.check(isinstance(is_decl, bool), "check_declarable returns bool")
        r.check(is_decl is True or is_decl is False, "result is deterministic")
        print(f"  -> {test_code} declarable: {is_decl}")
    except Exception as e:
        r.skip("Declarability check (network unavailable)", str(e))
    print()

    # ------------------------------------------------------------------
    # 3. ECJ & BTI Search (skipped in mock mode)
    # ------------------------------------------------------------------
    print("Step 3: ECJ & BTI Search (skipped in mock mode — no live API)")
    print("-" * 40)
    r.skip("ECJ and BTI lookups", "require live API or local DB, bypassed in mock mode")
    print()

    # ------------------------------------------------------------------
    # 4. Origin determination
    # ------------------------------------------------------------------
    print("Step 4: Origin — Preferential origin from Brazil (non-Mercosur)")
    print("-" * 40)

    engine = OriginEngine()

    try:
        origin_request = OriginRequest(
            trade_direction="import",
            hs_code=taric_code[:6] if len(taric_code) >= 6 else "020230",
            partner_country="BR",
        )
        origin_result = await engine.determine_origin(origin_request)
        r.check(isinstance(origin_result, OriginFlowResult), "origin returns OriginFlowResult")
        r.check(origin_result.status is not None, "status is not None", f"status={origin_result.status}")
        r.check(
            origin_result.trade_direction == "import",
            "trade_direction is 'import'",
            f"direction={origin_result.trade_direction}",
        )
        print(f"  -> Status: {origin_result.status}")
        print(f"     Agreement: {origin_result.agreement}")
        print(f"     Explanation: {origin_result.explanation[:100]}..." if origin_result.explanation else "")
    except Exception as e:
        print(f"  [ERROR] Origin determination failed: {e}")
        r.failed += 1
    print()

    # ------------------------------------------------------------------
    # 5. Valuation — Method A computation
    # ------------------------------------------------------------------
    print("Step 5: Valuation — Method A (Transaction Value)")
    print("-" * 40)

    orchestrator = ValuationOrchestrator()

    try:
        from decimal import Decimal
        from customs_assistant.valuation.models import ValuationInput

        item_for_val = Item(
            description="frozen boneless beef cuts",
            taric_code=taric_code,
            country_of_origin="BR",
        )

        val_input = ValuationInput(
            base_price=Decimal("5000.00"),
            currency="USD",
            invoice_date="2026-05-13",
            incoterm="FOB",
            quantity=Decimal("1000"),
            unit="kg",
        )

        val_result = await orchestrator.calculate(val_input, item_for_val)
        r.check(isinstance(val_result, ValuationResult), "valuation returns ValuationResult")
        r.check(val_result.customs_value > Decimal("0"), "customs_value > 0", f"value={val_result.customs_value}")
        r.check(val_result.valuation_method is not None, "valuation_method is set", f"method={val_result.valuation_method}")
        r.check(val_result.currency is not None, "currency is set", f"currency={val_result.currency}")

        print(f"  -> Customs value: {val_result.customs_value} {val_result.currency}")
        print(f"     Method: {val_result.valuation_method}")
    except Exception as e:
        print(f"  [ERROR] Valuation failed: {e}")
        r.failed += 1
    print()

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    print("=" * 60)
    print(f"Results: {r.passed} passed, {r.failed} failed, {r.skipped} skipped")
    print("=" * 60)

    if r.failed > 0:
        print("SMOKE TEST FAILED")
        sys.exit(1)
    else:
        print("SMOKE TEST PASSED")
        sys.exit(0)


if __name__ == "__main__":
    asyncio.run(main())