import asyncio
import os
import sys
import pytest

# Add src to path
sys.path.append(os.path.join(os.path.dirname(__file__), '..', 'src'))

from customs_assistant.core.llm_providers import OpenAIProvider
from dotenv import load_dotenv

load_dotenv()

@pytest.mark.asyncio
async def test_search():
    provider = OpenAIProvider(model="gpt-5-mini")
    print(f"Testing OpenAI Search with model: {provider.model}")
    
    try:
        response = await provider.generate(
            prompt="What is the latest ECJ ruling on smartwatches? Please search specifically.",
            tools=[{"type": "web_search"}]
        )
        print("Response received:")
        print(response[:500] + "..." if response and len(response) > 500 else response)
    except Exception as e:
        print(f"Error: {e}")

if __name__ == "__main__":
    asyncio.run(test_search())
