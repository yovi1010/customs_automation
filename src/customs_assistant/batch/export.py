"""
Export batch results to CSV and Excel.
"""

import io
import pandas as pd
from openpyxl.utils import get_column_letter
from openpyxl.styles import Font
from customs_assistant.batch.models import ProcessedLineItem

def _items_to_dataframe(items: list[ProcessedLineItem]) -> pd.DataFrame:
    if not items:
        return pd.DataFrame()
        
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
            "Duty Rate (%)": item.duty_rate if item.duty_rate is not None else "BLOCKED — Duty Rate Unavailable",
            "Duty Amount": item.duty_amount if item.duty_amount is not None else "BLOCKED — Duty Rate Unavailable",
            "Customs Value": item.customs_value,
            "Legal Notes": "; ".join(item.legal_notes) if item.legal_notes else "",
            "Required Documents": "; ".join(item.required_documents) if item.required_documents else "",
            "Status": item.status,
            "Error Message": item.error_message
        }
        data.append(row)
        
    return pd.DataFrame(data)

def generate_csv(items: list[ProcessedLineItem]) -> str:
    """
    Generate CSV string from processed line items.
    """
    df = _items_to_dataframe(items)
    if df.empty:
        return ""
    
    output = io.StringIO()
    df.to_csv(output, index=False)
    return output.getvalue()

def generate_excel(items: list[ProcessedLineItem]) -> bytes:
    """
    Generate Excel bytes from processed line items.
    """
    df = _items_to_dataframe(items)
    if df.empty:
        return b""

    output = io.BytesIO()
    # Use 'openpyxl' as the engine
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Sheet1')
        worksheet = writer.sheets['Sheet1']

        # Apply formatting
        for i, column in enumerate(worksheet.columns, 1):
            column_letter = get_column_letter(i)
            max_length = 0

            # Header styling
            worksheet.cell(row=1, column=i).font = Font(bold=True)

            # Auto-width calculation
            for cell in column:
                try:
                    if len(str(cell.value)) > max_length:
                        max_length = len(str(cell.value))
                except Exception:
                    pass

            # Set width with some padding, max out at 50
            adjusted_width = (max_length + 2)
            worksheet.column_dimensions[column_letter].width = min(adjusted_width, 50)

    return output.getvalue()
