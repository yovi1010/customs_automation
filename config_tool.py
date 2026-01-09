#!/usr/bin/env python3
"""
Config Tool - View and update Customs Assistant configuration.

Usage:
    python config_tool.py                    # Show current config
    python config_tool.py --set-classification gpt-4o  # Change classification model
    python config_tool.py --show-models      # Show all available models
"""

import sys
from customs_assistant.core.config import get_config


def show_config():
    """Display current configuration."""
    config = get_config()
    
    print("=" * 70)
    print("CUSTOMS ASSISTANT - Current Configuration")
    print("=" * 70)
    
    print("\n📋 CLASSIFICATION (TARIC Code)")
    print(f"   Provider: {config.classification.provider.value}")
    print(f"   Model: {config.classification.model}")
    print(f"   Temperature: {config.classification.temperature}")
    print(f"   Max Tokens: {config.classification.max_tokens}")
    
    print("\n⚖️  ECJ RULING SEARCH")
    print(f"   Provider: {config.ecj_search.provider.value}")
    print(f"   Model: {config.ecj_search.model}")
    print(f"   Temperature: {config.ecj_search.temperature}")
    print(f"   Max Tokens: {config.ecj_search.max_tokens}")
    
    print("\n🌍 ORIGIN DETERMINATION")
    print(f"   Provider: {config.origin.provider.value}")
    print(f"   Model: {config.origin.model}")
    print(f"   Temperature: {config.origin.temperature}")
    print(f"   Max Tokens: {config.origin.max_tokens}")
    
    print("\n💰 VALUATION")
    print(f"   Provider: {config.valuation.provider.value}")
    print(f"   Model: {config.valuation.model}")
    print(f"   Temperature: {config.valuation.temperature}")
    print(f"   Max Tokens: {config.valuation.max_tokens}")
    
    print("\n📁 DATA & LOGGING")
    print(f"   Data Path: {config.data_path}")
    print(f"   Log Level: {config.log_level}")
    print(f"   Log Dir: {config.log_dir}")
    
    print("\n" + "=" * 70)
    print("To change settings, edit your .env file or set environment variables:")
    print("  CUSTOMS_CLASSIFICATION_PROVIDER=openai")
    print("  CUSTOMS_CLASSIFICATION_MODEL=gpt-4o-mini")
    print("=" * 70)


def show_models():
    """Show recommended models for each provider."""
    print("=" * 70)
    print("AVAILABLE MODELS")
    print("=" * 70)
    
    print("\n🤖 OpenAI")
    print("   Fast & Cost-effective:")
    print("     - gpt-4o-mini       (Recommended for most tasks)")
    print("     - gpt-5-mini        (Newer, very fast)")
    print("   High Performance:")
    print("     - gpt-4o            (Best accuracy)")
    print("     - o1-mini           (Advanced reasoning)")
    
    print("\n🧠 Anthropic")
    print("   Fast:")
    print("     - claude-sonnet-4-20250514  (Recommended)")
    print("   High Performance:")
    print("     - claude-opus-4-20250514    (Most capable)")
    
    print("\n🔍 Google")
    print("   Fast & Free Tier:")
    print("     - gemini-2.0-flash   (Recommended, has web search)")
    print("     - gemini-1.5-flash")
    print("   High Performance:")
    print("     - gemini-1.5-pro")
    print("     - gemini-2.0-pro")
    
    print("\n💡 Recommendations:")
    print("   Classification: gpt-4o-mini or claude-sonnet-4")
    print("   ECJ Search: gemini-2.0-flash (only provider with web search)")
    print("   Origin: gpt-4o-mini")
    print("=" * 70)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--show-models":
        show_models()
    else:
        show_config()
