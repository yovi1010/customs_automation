"""
Example usage of Customs Assistant.

Run with:
    python example_usage.py

Logs will be written to ./logs/customs_assistant_YYYYMMDD_HHMMSS.log
"""

import asyncio
import os
from dotenv import load_dotenv

load_dotenv()


async def main():
    """Demonstrate basic usage."""
    
    from customs_assistant import CustomsAssistant, setup_logging
    
    # Initialize logging - logs to console (INFO) and file (DEBUG)
    log_file = setup_logging()
    print(f"📝 Logging to: {log_file}")
    
    # Initialize
    assistant = CustomsAssistant()
    
    print("=" * 60)
    print("CUSTOMS ASSISTANT - Example Usage")
    print("=" * 60)
    
    # Example 1: Simple classification
    print("\n📦 Example 1: Classify 'frozen boneless beef cuts'")
    print("-" * 40)
    
    result = await assistant.classify(
        description="frozen boneless beef cuts for retail sale",
        intended_use="human consumption",
    )
    
    print(f"TARIC Code: {result.taric_code_formatted}")
    print(f"Description: {result.description}")
    print(f"Confidence: {result.confidence.value}")
    print(f"\nReasoning:\n{result.reasoning[:500]}...")
    
    # Example 2: Search ECJ rulings
    print("\n⚖️ Example 2: Search ECJ rulings for this code")
    print("-" * 40)
    
    rulings = await assistant.search_ecj(
        taric_code=result.taric_code,
        product_description="frozen boneless beef",
    )
    
    for ruling in rulings[:3]:
        print(f"\n• {ruling.case_number}: {ruling.title}")
        print(f"  {ruling.summary[:150]}...")
        if ruling.url:
            print(f"  URL: {ruling.url}")
    
    # Example 3: Origin determination
    print("\n🌍 Example 3: Check origin under EU-UK TCA")
    print("-" * 40)
    
    origin = await assistant.determine_origin(
        hs_code=result.taric_code[:6],
        question="Can beef from the UK qualify for preferential treatment under EU-UK TCA?",
    )
    
    print(f"Agreement: {origin.agreement}")
    print(f"Qualifies: {origin.qualifies_preferential}")
    print(f"Confidence: {origin.confidence.value}")
    print(f"\nExplanation:\n{origin.explanation[:500]}...")
    
    print("\n" + "=" * 60)
    print("Done!")


async def interactive_session():
    """Run an interactive session."""
    
    from customs_assistant import CustomsAssistant
    
    assistant = CustomsAssistant()
    session_id = assistant.create_session()
    
    print("=" * 60)
    print("CUSTOMS ASSISTANT - Interactive Session")
    print("Type 'quit' to exit, 'skip' to skip origin/valuation")
    print("=" * 60)
    
    while True:
        user_input = input("\nYou: ").strip()
        
        if user_input.lower() == 'quit':
            break
        
        response = await assistant.process_message(
            session_id=session_id,
            message=user_input,
        )
        
        print(f"\n🤖 Assistant ({response.stage.value}):")
        print(response.message)
        
        if response.stage.value == "complete":
            print("\n✅ Session complete!")
            break


if __name__ == "__main__":
    # Check for API key
    if not os.getenv("OPENAI_API_KEY") and not os.getenv("ANTHROPIC_API_KEY") and not os.getenv("GOOGLE_API_KEY"):
        print("⚠️  No API key found. Set OPENAI_API_KEY, ANTHROPIC_API_KEY, or GOOGLE_API_KEY")
        print("   Example: export OPENAI_API_KEY=sk-...")
        exit(1)
    
    # Run example
    asyncio.run(main())
    
    # Uncomment for interactive mode:
    # asyncio.run(interactive_session())
