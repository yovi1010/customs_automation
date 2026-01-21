import asyncio
import os
import sys
from dotenv import load_dotenv

load_dotenv()

async def inspect_client():
    try:
        from openai import AsyncOpenAI
        client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        
        print("Client attributes:", [d for d in dir(client) if not d.startswith('_')])
        
        if hasattr(client, 'responses'):
            print("Client has 'responses' attribute.")
        else:
            print("Client does NOT have 'responses' attribute.")

        print("\nChecking available models...")
        models = await client.models.list()
        found_gpt5 = False
        for m in models.data:
            if "gpt-5" in m.id:
                print(f" - {m.id}")
                found_gpt5 = True
        
        if not found_gpt5:
            print("No models with 'gpt-5' in ID found.")
            
    except Exception as e:
        print(f"Error during inspection: {e}")

if __name__ == "__main__":
    asyncio.run(inspect_client())
