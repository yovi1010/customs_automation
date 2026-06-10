import io

import pandas as pd

from customs_assistant.batch.export import generate_excel
from customs_assistant.batch.models import ConfidenceLevel, ProcessedLineItem


def test_generate_excel():
    items = [
        ProcessedLineItem(
            line_number=1,
            description="Test Item",
            taric_code="12345678",
            classification_confidence=ConfidenceLevel.HIGH,
            origin_country="CN",
            invoice_value=100.0,
            currency="USD"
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
