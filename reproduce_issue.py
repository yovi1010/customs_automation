import datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch
import logging

from customs_assistant.valuation.currency_service import CurrencyService

logger = logging.getLogger(__name__)

def reproduce_issue():
    # Attempt to reproduce missing date handling
    service = CurrencyService(db_path=":memory:")
    
    # Target Reference Date: 2026-01-21 (Wednesday)
    target_date = datetime.date(2026, 1, 21)
    
    # Mock XML content with data only for 2026-01-20
    # Simulate that January 21st, 2026 has no data, but the 20th does.
    # If the logic is correct, it should pick the latest available rate (20th).
    xml_content = """<?xml version="1.0" encoding="UTF-8"?>
    <message:GenericData xmlns:message="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message">
        <DataSet>
            <Series>
                <Obs TIME_PERIOD="2026-01-20" OBS_VALUE="1.5000"/>
            </Series>
        </DataSet>
    </message:GenericData>
    """
    
    with patch("requests.get") as mock_get:
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.content = xml_content.encode('utf-8')
        mock_get.return_value = mock_response
        
        try:
            print(f"Calling _fetch_from_ecb for {target_date}...")
            # We bypass get_rate to test the fetch logic directly first
            rate = service._fetch_from_ecb("CAD", target_date)
            print(f"Result: {rate}")
            
            if rate == Decimal("1.5000"):
                print("SUCCESS: Code fell back to previous day automatically.")
            else:
                print(f"UNEXPECTED RESULT: {rate}")

            # Verify arguments
            call_args_list = mock_get.call_args_list
            if not call_args_list:
                print("FAILURE: requests.get was not called.")
            else:
                call_args, call_kwargs = call_args_list[0]
                params = call_kwargs.get('params')
                print(f"Called Params: {params}")

        except Exception as e:
            print(f"FAILURE: Exception raised: {e}")
            call_args_list = mock_get.call_args_list
            if call_args_list:
                call_args, call_kwargs = call_args_list[0]
                params = call_kwargs.get('params')
                print(f"Called Params: {params}")

if __name__ == "__main__":
    reproduce_issue()
