import sys
import os
import unittest
from unittest.mock import MagicMock, patch
import base64

# Add src to path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '../src')))

# Mock dependencies to allow import without errors
# These must be mocked before import
sys.modules['customs_assistant.app.app_factory'] = MagicMock()
sys.modules['customs_assistant.batch.models'] = MagicMock()
sys.modules['customs_assistant.app.pages.batch._state'] = MagicMock()
sys.modules['customs_assistant.valuation.ingestion'] = MagicMock()

# Import the module under test
try:
    from customs_assistant.app.pages.batch.callbacks_ocr import _run_ocr_for_file
except ImportError:
    # If import fails (e.g. due to other unmocked deps), fail the test
    raise

class TestOCRIntegration(unittest.TestCase):
    @patch('customs_assistant.app.pages.batch.callbacks_ocr.DocumentIngestion')
    def test_run_ocr_converts_html_real_logic(self, mock_doc_cls):
        # Setup mock ingestion
        mock_instance = mock_doc_cls.return_value

        # HTML output
        html_output = "Text before <table><tr><td>Cell1</td></tr></table> Text after"
        mock_instance.ocr_document.return_value = (html_output, 1, [html_output])
        mock_instance.extract_invoice_data.return_value = {}
        mock_instance.validate_extraction.return_value = ([], False)

        file_data = {
            "filename": "test.pdf",
            "content": "data:application/pdf;base64," + base64.b64encode(b"fake").decode('utf-8')
        }

        result = _run_ocr_for_file(file_data)

        # Check if conversion happened
        self.assertIn("| Cell1 |", result["text"])
        self.assertNotIn("<table>", result["text"])

        # Verify call arguments
        args, _ = mock_instance.extract_invoice_data.call_args
        self.assertIn("| Cell1 |", args[0])

if __name__ == '__main__':
    unittest.main()
