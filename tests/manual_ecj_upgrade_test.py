import asyncio
import logging
import os
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.models import LLMProvider

# Configure logging
logging.basicConfig(level=logging.INFO)

async def main():
    print("Initializing ECJ Search Engine...")
    # Force Google provider for this test if not set, to test the new logic
    # (Assuming the user has set it up or wants to test the logic)
    engine = ECJSearchEngine()
    
    print(f"Provider: {engine.config.provider}")
    print(f"Model: {engine.config.model}")

    if engine.config.provider != LLMProvider.GOOGLE:
        print("WARNING: Not using Google Provider. The new schema logic is specific to Google.")
        # We can force it for testing if needed, but better to respect config

    # Test parameters - "Frozen Poultry" vs "Seasoned" is a classic ECJ topic
    taric_code = "02071290" 
    desc = "Frozen chicken breast with added salt (1.2%)"
    
    print(f"\nSearching for: {desc} ({taric_code})")
    print("Observe console for 'confidence_score' and 'GRI' in output.")
    
    try:
        results = await engine.search(taric_code, desc)
        
        print(f"\nFound {len(results)} rulings:")
        for r in results:
            print(f"\n--- Case: {r.case_number} ---")
            print(f"Title: {r.title}")
            print(f"URL: {r.url}")
            print(f"Confidence: {r.confidence_score}")
            print(f"Legal Principle: {r.legal_principle}")
            print(f"Relevance: {r.relevance}")
            
    except Exception as e:
        print(f"\nSearch failed: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    asyncio.run(main())
