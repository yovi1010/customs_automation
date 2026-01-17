
import asyncio
import os
from dotenv import load_dotenv

# Force reload of env vars since we just changed .env
load_dotenv()

from customs_assistant.core.config import get_classification_config
from customs_assistant.core.llm_providers import get_llm_provider

async def test_classification_config():
    config = get_classification_config()
    print(f"Config: Provider={config.provider}, Model={config.model}")
    
    provider = get_llm_provider(config=config)
    print(f"Provider initialized: {type(provider).__name__}")
    
    try:
        response = await provider.generate("Test prompt")
        print("Generation successful!")
    except Exception as e:
        print(f"Generation failed: {e}")

if __name__ == "__main__":
    asyncio.run(test_classification_config())
