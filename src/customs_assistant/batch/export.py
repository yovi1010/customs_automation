"""
Export batch results to CSV.
"""

import io
import pandas as pd
from customs_assistant.batch.models import ProcessedLineItem

def generate_csv(items: list[ProcessedLineItem]) -> str:
    """
    Generate CSV string from processed line items.
    """
    if not items:
        return ""
        
    # Convert Pydantic models to dicts
    data = []
    for item in items:
        row = {
            "Line Number": item.line_number,
            "Description": item.description,
            "TARIC Code": item.taric_code,
            "TARIC Description": item.taric_description,
            "Confidence": item.classification_confidence.value if item.classification_confidence else "",
            "Origin Country": item.origin_country,
            "Preference Eligible": "Yes" if item.preference_eligible else "No",
            "Agreement": item.preference_agreement,
            "Invoice Value": item.invoice_value,
            "Currency": item.currency,
            "Duty Rate (%)": item.duty_rate,
            "Duty Amount": item.duty_amount,
            "Customs Value": item.customs_value,
            "Legal Notes": "; ".join(item.legal_notes) if item.legal_notes else "",
            "Required Documents": "; ".join(item.required_documents) if item.required_documents else "",
            "Status": item.status,
            "Error Message": item.error_message
        }
        data.append(row)
        
    df = pd.DataFrame(data)
    
    # Export to CSV string
    output = io.StringIO()
    df.to_csv(output, index=False)
    return output.getvalue()
