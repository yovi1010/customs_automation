
import asyncio
import os
from dotenv import load_dotenv

# Ensure we can import from src
import sys
sys.path.append(os.path.join(os.getcwd(), "src"))

load_dotenv()

async def manual_verification():
    from customs_assistant import CustomsAssistant
    from customs_assistant.core.models import SessionStage, Item, ClassificationResult, ConfidenceLevel
    
    print("🚀 Starting Integration Verification...")
    
    assistant = CustomsAssistant()
    session_id = assistant.create_session()
    
    # 1. Simulating Classification (Mocking for speed/reliability in test)
    print("\n1️⃣  Simulating Classification...")
    session = assistant.get_session(session_id)
    session.item = Item(description="Frozen boneless beef")
    session.classification = ClassificationResult(
        taric_code="0202309000", # Real code for frozen boneless beef
        taric_code_formatted="0202.30.90.00",
        description="Frozen boneless beef",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test reasoning"
    )
    session.stage = SessionStage.ORIGIN
    
    # 2. Simulating Origin
    print("\n2️⃣  Simulating Origin (Non-preferential)...")
    response_origin = await assistant.process_message(
        session_id=session_id, 
        message="No, standard import from China."
    )
    print(f"   Stage: {response_origin.stage}")
    print(f"   Message: {response_origin.message[:100]}...")
    
    # 3. Triggering Valuation
    print("\n3️⃣  Triggering Valuation...")
    # Input: Value 50000, CIF, from China (implied by previous flow or default in session logic)
    val_response = await assistant.process_message(
        session_id=session_id, 
        message="Invoice value is 50000 EUR, Incoterm CIF."
    )
    
    print("\n✅ Valuation Response:")
    print(val_response.message)
    
    # Validation
    if "Duty Rate:" in val_response.message and "Duty Amount:" in val_response.message:
        print("\nSUCCESS: Duty Rate and Amount found in response.")
    else:
        print("\nFAILURE: Duty Rate/Amount missing.")

if __name__ == "__main__":
    asyncio.run(manual_verification())
