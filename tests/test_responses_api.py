import asyncio
import os
from openai import AsyncOpenAI
from dotenv import load_dotenv
import pytest

load_dotenv()

@pytest.mark.asyncio
async def test_responses():
    client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    print("Testing Responses API with gpt-5-mini and web_search...")
    
    try:
        # Note: 'messages' in chat completions might be 'input' or 'instructions' in Responses API
        # Search result said parameters include 'instructions'.
        
        response = await client.responses.create(
            model="gpt-5-mini",
            input=[{"role": "user", "content": "Find the latest ECJ ruling on smartwatches."}], 
            tools=[{"type": "web_search"}] 
        )
        print("Response received.")
        # Attempt to inspect response structure
        print(f"Response type: {type(response)}")
        
        # Hypothetical access pattern based on typical OpenAI objects
        if hasattr(response, 'output_text'):
             print("Output text:", response.output_text)
        elif hasattr(response, 'choices'):
             print("Content from choices:", response.choices[0].message.content)
        else:
             print("Raw response:", response)
            
    except Exception as e:
        print(f"Error: {e}")

if __name__ == "__main__":
    asyncio.run(test_responses())
