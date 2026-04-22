"""Test progressive loading implementation for Ticket 1."""
import sys
from pathlib import Path

# Add paths
ROOT_DIR = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

def read_file(filepath):
    """Read file with UTF-8 encoding."""
    with open(filepath, 'r', encoding='utf-8') as f:
        return f.read()

def test_sse_endpoint_exists():
    """Test that the SSE endpoint route is registered."""
    print("\nTesting SSE endpoint...")
    
    try:
        # Check if the route pattern exists in main.py
        main_file = ROOT_DIR / "app" / "main.py"
        content = read_file(main_file)
        
        assert '/batch/stream/{job_id}' in content, "SSE endpoint route not found"
        assert 'StreamingResponse' in content, "StreamingResponse not imported"
        assert 'event_stream' in content, "event_stream function not found"
        assert 'eta_seconds' in content, "ETA seconds not handled"
        
        print("PASS: SSE endpoint is defined")
        return True
    except Exception as e:
        print(f"FAIL: Error checking SSE endpoint: {e}")
        return False

def test_css_animations():
    """Test that CSS animations are defined."""
    print("\nTesting CSS animations...")
    
    try:
        css_file = ROOT_DIR / "app" / "assets" / "progressive-loading.css"
        content = read_file(css_file)
        
        assert 'row-enter-animation' in content, "Row enter animation not found"
        assert 'row-enter' in content, "Row enter keyframes not found"
        assert 'row-flash' in content, "Row flash keyframes not found"
        
        print("PASS: CSS animations are defined")
        return True
    except Exception as e:
        print(f"FAIL: Error checking CSS: {e}")
        return False

def test_sse_script_in_template():
    """Test that SSE script is in ProgressiveReviewTable."""
    print("\nTesting SSE script in ProgressiveReviewTable...")
    
    try:
        routes_file = ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
        content = read_file(routes_file)
        
        assert 'EventSource' in content, "EventSource not found in template"
        assert "eventSource.addEventListener('item'" in content, "Item event handler not found"
        assert "eventSource.addEventListener('progress'" in content, "Progress event handler not found"
        assert "eventSource.addEventListener('complete'" in content, "Complete event handler not found"
        assert 'eta_seconds' in content, "ETA seconds not handled"
        # Row updates now go through the AG Grid API rather than DOM swapping
        assert 'reviewGridApi' in content, "AG Grid API reference not found in SSE handler"
        assert 'flashCells' in content, "AG Grid flashCells not used for row update feedback"
        
        print("PASS: SSE script is properly defined")
        return True
    except Exception as e:
        print(f"FAIL: Error checking SSE script: {e}")
        return False

def test_batch_job_model_fields():
    """Test that BatchJob model has the new fields."""
    print("\nTesting BatchJob model fields...")
    
    try:
        models_file = ROOT_DIR / "src" / "customs_assistant" / "batch" / "models.py"
        content = read_file(models_file)
        
        assert 'processing_start_time' in content, "processing_start_time field not found"
        assert 'estimated_completion_time' in content, "estimated_completion_time field not found"
        assert 'Optional[datetime]' in content, "Optional datetime type hint not found"
        
        print("PASS: BatchJob model has ETA fields")
        return True
    except Exception as e:
        print(f"FAIL: Error checking BatchJob model: {e}")
        return False

def test_processor_update_eta():
    """Test that BatchProcessor has _update_eta method."""
    print("\nTesting BatchProcessor _update_eta method...")
    
    try:
        processor_file = ROOT_DIR / "src" / "customs_assistant" / "batch" / "processor.py"
        content = read_file(processor_file)
        
        assert '_update_eta' in content, "_update_eta method not found"
        assert 'def _update_eta' in content, "_update_eta method definition not found"
        
        print("PASS: BatchProcessor has _update_eta method")
        return True
    except Exception as e:
        print(f"FAIL: Error checking BatchProcessor: {e}")
        return False

def main():
    print("=" * 60)
    print("Progressive Loading Implementation Tests")
    print("=" * 60)
    
    all_passed = True
    
    all_passed &= test_batch_job_model_fields()
    all_passed &= test_processor_update_eta()
    all_passed &= test_sse_endpoint_exists()
    all_passed &= test_css_animations()
    all_passed &= test_sse_script_in_template()
    
    print("\n" + "=" * 60)
    if all_passed:
        print("SUCCESS: All tests passed!")
    else:
        print("FAILURE: Some tests failed")
    print("=" * 60)
    
    return 0 if all_passed else 1

if __name__ == "__main__":
    sys.exit(main())
