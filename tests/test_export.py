import io

import pandas as pd

from customs_assistant.batch.export import generate_excel
from customs_assistant.batch.models import ConfidenceLevel, ProcessedLineItem
from customs_assistant.core.models import EvidenceProvenance


def test_generate_excel():
    items = [
        ProcessedLineItem(
            line_number=1,
            description="Test Item",
            taric_code="12345678",
            classification_confidence=ConfidenceLevel.HIGH,
            origin_country="CN",
            invoice_value=100.0,
            currency="USD",
            extraction_confidence=0.91,
            source_provenance=[
                EvidenceProvenance(
                    source_document="invoice.pdf",
                    source_type="ocr_table",
                    field_path="goods[1]",
                    excerpt="Test Item 100.00 USD",
                    page_number=2,
                    table_id="T1",
                    line_number=5,
                    confidence=0.91,
                )
            ],
        )
    ]
    excel_bytes = generate_excel(items)
    assert excel_bytes is not None
    assert len(excel_bytes) > 0

    # Verify content
    df = pd.read_excel(io.BytesIO(excel_bytes))
    assert len(df) == 1
    assert df.iloc[0]["Description"] == "Test Item"
    assert df.iloc[0]["TARIC Code"] == "1234.56.78"
    assert df.iloc[0]["TARIC Code Raw"] == 12345678  # Pandas might infer int
    assert df.iloc[0]["Confidence"] == "high"
    assert df.iloc[0]["Extraction Confidence"] == 0.91
    assert "invoice.pdf p.2 table T1 line 5" in df.iloc[0]["Source Provenance"]
    assert "Test Item 100.00 USD" in df.iloc[0]["Source Provenance"]
