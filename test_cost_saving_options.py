"""
Demo and test script for cost-saving LLM options.

This script demonstrates three approaches to reduce API costs:

1. MOCK Provider: Returns pre-defined responses - ZERO cost, good for unit tests
2. OLLAMA Provider: Uses local models - ZERO cost, requires local setup
3. ECJ Local Search: Uses local embeddings instead of web search - 90% cheaper

Usage:
    # Test with mock provider (no API calls)
    CUSTOMS_USE_MOCK_LLM=true python test_cost_saving_options.py
    
    # Test with Ollama (local LLM)
    CUSTOMS_LLM_PROVIDER=ollama CUSTOMS_LLM_MODEL=llama3.2 python test_cost_saving_options.py
    
    # Test with OpenAI (default, costs money)
    python test_cost_saving_options.py
"""

import asyncio
import logging
import os

try:
    import pytest
except ImportError:
    pytest = None
else:
    pytestmark = pytest.mark.asyncio

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


async def test_mock_provider():
    """Test the mock LLM provider (zero cost)."""
    logger.info("=" * 60)
    logger.info("TESTING MOCK PROVIDER (Zero Cost)")
    logger.info("=" * 60)

    # Force mock provider
    previous_use_mock = os.environ.get("CUSTOMS_USE_MOCK_LLM")
    os.environ["CUSTOMS_USE_MOCK_LLM"] = "true"

    try:
        from customs_assistant.core.llm_providers import get_llm_provider
        from customs_assistant.core.mock_llm_provider import MockLLMProvider

        provider = get_llm_provider()

        # Verify it's a mock provider
        if not isinstance(provider, MockLLMProvider):
            logger.error(f"Expected MockLLMProvider, got {type(provider)}")
            return False

        # Test classification
        prompt = """Classify the following item into a TARIC code.
## Item Description
laptop computer portable notebook
"""
        response = await provider.generate_json(prompt)
        logger.info(f"Mock classification result: {response.get('taric_code')}")
        logger.info(f"Confidence: {response.get('confidence')}")

        # Test origin
        origin_prompt = """Determine origin for UK manufactured goods
HS code: 847130
"""
        origin_response = await provider.generate_json(origin_prompt)
        logger.info(f"Mock origin result: qualifies={origin_response.get('qualifies')}")

        # Show stats
        stats = provider.get_stats()
        logger.info(f"Mock stats: {stats}")
        logger.info(f"Estimated cost saved: ${stats['estimated_cost_saved']:.4f}")

        return True
    finally:
        from customs_assistant.core.llm_providers import shutdown

        await shutdown()
        if previous_use_mock is None:
            os.environ.pop("CUSTOMS_USE_MOCK_LLM", None)
        else:
            os.environ["CUSTOMS_USE_MOCK_LLM"] = previous_use_mock


async def test_ollama_provider():
    """Test Ollama local LLM provider (zero cost, local GPU/CPU)."""
    logger.info("\n" + "=" * 60)
    logger.info("TESTING OLLAMA PROVIDER (Local - Zero Cost)")
    logger.info("=" * 60)

    running_under_pytest = "PYTEST_CURRENT_TEST" in os.environ
    ollama_enabled = os.getenv("CUSTOMS_TEST_OLLAMA", "").lower() in ("true", "1", "yes")
    if pytest is not None and running_under_pytest and not ollama_enabled:
        pytest.skip("Ollama smoke test requires CUSTOMS_TEST_OLLAMA=true")

    from customs_assistant.core.ollama_provider import check_ollama_available, list_ollama_models

    # Check if Ollama is available
    if not check_ollama_available():
        if pytest is not None and running_under_pytest:
            pytest.skip("Ollama is not available at http://localhost:11434")
        logger.warning("Ollama not available at http://localhost:11434")
        logger.info("To use Ollama:")
        logger.info("  1. Install: https://ollama.com")
        logger.info("  2. Pull model: ollama pull llama3.2")
        logger.info("  3. Run this test again")
        return False

    logger.info("Ollama is available!")

    # List available models
    models = list_ollama_models()
    logger.info(f"Available models: {models}")

    # Test with Ollama provider
    from customs_assistant.core.config import LLMProvider, ModelConfig
    from customs_assistant.core.llm_providers import get_llm_provider

    config = ModelConfig(
        provider=LLMProvider.OLLAMA,
        model="llama3.2",
        temperature=0.1,
    )

    provider = get_llm_provider(config=config)

    # Simple test prompt
    prompt = "What is 2 + 2? Answer with a single number."
    try:
        response = await provider.generate(prompt)
        logger.info(f"Ollama response: {response[:100]}...")
        return True
    except Exception as e:
        logger.error(f"Ollama test failed: {e}")
        return False


async def test_ecj_local_search():
    """Test ECJ local search vs LLM web search (90% cheaper)."""
    logger.info("\n" + "=" * 60)
    logger.info("TESTING ECJ LOCAL SEARCH (90% Cheaper)")
    logger.info("=" * 60)

    from customs_assistant.core.config import ECJSearchMode, get_config

    config = get_config()

    logger.info(f"Current ECJ search mode: {config.ecj_search_mode}")
    logger.info("Options: LOCAL (cheap, embeddings) vs LLM (expensive, web search)")

    if config.ecj_search_mode == ECJSearchMode.LOCAL:
        logger.info("✓ Using LOCAL mode - embeddings search (cheap)")
    else:
        logger.info("✗ Using LLM mode - web search with Google Gemini (expensive)")
        logger.info("  To switch to local mode:")
        logger.info("  export CUSTOMS_ECJ_MODE=local")
        logger.info("  Or run: python setup_ecj_index.py")

    return config.ecj_search_mode == ECJSearchMode.LOCAL


async def estimate_batch_costs():
    """Estimate costs for batch processing with different providers."""
    logger.info("\n" + "=" * 60)
    logger.info("BATCH PROCESSING COST COMPARISON")
    logger.info("=" * 60)

    # Typical invoice: 10 line items
    items_per_invoice = 10
    calls_per_item = 3  # Classification + Origin + Valuation
    total_calls = items_per_invoice * calls_per_item

    logger.info(f"Assumptions: {items_per_invoice} items, {calls_per_item} LLM calls per item")
    logger.info(f"Total LLM calls per invoice: {total_calls}")

    # Cost estimates (per 1K tokens, approximate)
    costs = {
        "OpenAI GPT-5-mini": {
            "cost_per_call": 0.005,  # Input ~3K + Output ~1K tokens
            "total": total_calls * 0.005,
        },
        "OpenAI GPT-4o": {
            "cost_per_call": 0.03,  # More expensive
            "total": total_calls * 0.03,
        },
        "Google Gemini (with search)": {
            "cost_per_call": 0.02,  # ECJ search with web grounding
            "total": total_calls * 0.02,
        },
        "Ollama (local)": {
            "cost_per_call": 0.0,  # FREE!
            "total": 0.0,
        },
        "Mock Provider": {
            "cost_per_call": 0.0,  # FREE!
            "total": 0.0,
        },
    }

    logger.info("\nCost per invoice:")
    for provider, data in costs.items():
        logger.info(f"  {provider:30s}: ${data['total']:.3f}")

    # Annual estimate
    invoices_per_month = 100
    logger.info(f"\nAnnual cost ({invoices_per_month} invoices/month):")
    for provider, data in costs.items():
        annual = data['total'] * invoices_per_month * 12
        logger.info(f"  {provider:30s}: ${annual:,.2f}")


async def main():
    """Run all cost-saving tests."""
    logger.info("COST-SAVING LLM OPTIONS DEMO")
    logger.info("=" * 60)

    # Run tests
    results = {
        "mock": await test_mock_provider(),
        "ollama": await test_ollama_provider(),
        "ecj_local": await test_ecj_local_search(),
    }

    # Show cost estimates
    await estimate_batch_costs()

    # Summary
    logger.info("\n" + "=" * 60)
    logger.info("SUMMARY")
    logger.info("=" * 60)

    for test, passed in results.items():
        status = "✓ PASS" if passed else "✗ SKIP/FAIL"
        logger.info(f"  {test:20s}: {status}")

    logger.info("\nRECOMMENDATIONS:")
    logger.info("  1. Development/Testing: Use CUSTOMS_USE_MOCK_LLM=true")
    logger.info("  2. Local Development: Use Ollama with llama3.2 or qwen2.5")
    logger.info("  3. Production: Use OpenAI GPT-5-mini with ECJ_LOCAL mode")
    logger.info("  4. ECJ Search: Always use local mode (CUSTOMS_ECJ_MODE=local)")

    # Cleanup
    from customs_assistant.core.llm_providers import shutdown
    await shutdown()


if __name__ == "__main__":
    asyncio.run(main())
