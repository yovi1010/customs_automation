
import asyncio
import logging
from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import Item

# Configure logging to see our info messages
logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)s | %(name)s | %(message)s')
logger = logging.getLogger("verify_fix")

async def test_bti_fallback():
    print("\n--- Testing BTI Fallback Search ---")
    bti = BTISearchEngine()
    
    # 1. Test exact match (known code from DB check: 6914909090)
    print("Testing exact match (6914909090)...")
    results = bti.search_by_code("6914909090", limit=1)
    print(f"Results for 6914909090: {len(results)}")
    
    # 2. Test fallback (modify last digit to ensure no exact match: 6914909099)
    # Should fallback to 69149090 or 691490
    print("Testing fallback (6914909099)...")
    results = bti.search_by_code("6914909099", limit=1)
    print(f"Results for 6914909099: {len(results)}")
    if results:
        print(f"Fallback successful! Found result for code: {results[0].nomenclature_code}")
    else:
        print("Fallback returned no results (might be expected if no broader BTI exists)")

    bti.close()

async def test_classifier_integration():
    print("\n--- Testing Classifier Integration ---")
    # We will try to instantiate the classifier to ensure imports and init are correct
    # We won't make a full LLM call if not needed, or we rely on the fact that init initializes ECJ search
    try:
        classifier = TARICClassifier()
        print("TARICClassifier initialized successfully.")
        
        if hasattr(classifier, 'ecj_search'):
            print("Verified: classifier.ecj_search is initialized.")
        else:
            print("FAILED: classifier.ecj_search is MISSING.")
            
        # Check if ecj_rulings field exists in ClassificationResult (via introspection or dummy creation)
        from customs_assistant.core.models import ClassificationResult, ConfidenceLevel
        try:
            dummy_result = ClassificationResult(
                taric_code="1234567890",
                taric_code_formatted="1234.56.78.90",
                description="Test",
                confidence=ConfidenceLevel.LOW,
                reasoning="Test",
                ecj_rulings=[] # This arg should be accepted now
            )
            print("Verified: ClassificationResult accepts 'ecj_rulings'.")
        except Exception as e:
            print(f"FAILED: ClassificationResult model update issue: {e}")

        classifier.close()
        
    except Exception as e:
        print(f"FAILED to initialize classifier: {e}")

if __name__ == "__main__":
    asyncio.run(test_bti_fallback())
    asyncio.run(test_classifier_integration())
