import datetime
import pytest
from decimal import Decimal
from unittest.mock import MagicMock, AsyncMock, patch
from customs_assistant.valuation.currency_service import CurrencyService

@pytest.fixture
def service():
    return CurrencyService(db_path=":memory:")

@pytest.mark.asyncio
async def test_fallback_logic_mocked(service):
    """
    Test that the service correctly falls back to the previous available rate
    when the specific date is missing in the ECB response, but previous data exists.
    Simulating: Target 2026-01-21 (Working Day but missing), Available 2026-01-20.
    """
    target_date = datetime.date(2026, 1, 21)
    
    # Mock XML with data only for 2026-01-20
    xml_content = """
        <message:GenericData xmlns:message="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message" xmlns:generic="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/data/generic">
            <generic:DataSet>
                <generic:Series>
                    <generic:Obs>
                        <generic:ObsDimension value="2026-01-20"/>
                        <generic:ObsValue value="1.5000"/>
                    </generic:Obs>
                </generic:Series>
            </generic:DataSet>
        </message:GenericData>
    """
    
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.content = xml_content.encode('utf-8')
        mock_get.return_value = mock_response
        
        rate, _ = await service._fetch_from_ecb("CAD", target_date)
        
        assert rate == Decimal("1.5000")
        
        # Verify it called with a range
        args, kwargs = mock_get.call_args
        params = kwargs['params']
        # Confirm it asks for a window
        assert params['startPeriod'] < params['endPeriod']
        assert params['endPeriod'] == target_date.isoformat()

@pytest.mark.asyncio
async def test_mocked_access_2026_02_11(service):
    """
    Mocked test to validate logic for requested date 2026-02-11.
    Simulates successful API response.
    """
    target_date = datetime.date(2026, 2, 11)
    xml_content = """
        <message:GenericData xmlns:message="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message" xmlns:generic="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/data/generic">
            <generic:DataSet>
                <generic:Series>
                    <generic:Obs>
                        <generic:ObsDimension value="2026-02-11"/>
                        <generic:ObsValue value="1.5555"/>
                    </generic:Obs>
                </generic:Series>
            </generic:DataSet>
        </message:GenericData>
    """
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.content = xml_content.encode('utf-8')
        mock_get.return_value = mock_response
        
        rate, _ = await service._fetch_from_ecb("CAD", target_date)
        assert rate == Decimal("1.5555")

@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_ecb_connectivity(service):
    """
    Real integration test to validate proper access to the data source.
    Verifies that we can reach the ECB API (Status 200) even if data is missing in the test environment.
    """
    import requests
    target_date = datetime.date(2023, 9, 20)
    
    # Construct URL manually using service config
    config = service.config
    currency = "CAD"
    start_date = target_date - datetime.timedelta(days=30)
    url = config.api_url.format(currency=currency)
    params = {
        "startPeriod": start_date.isoformat(),
        "endPeriod": target_date.isoformat(),
        # "detail": "dataonly" # Removed as it might cause empty/issues in some envs, standard query preferred
    }
    
    try:
        async with __import__('httpx').AsyncClient() as client:
            response = await client.get(url, params=params, timeout=10)
        print(f"Connectivity Status: {response.status_code}")
        assert response.status_code == 200, f"Failed to connect to ECB API. Status: {response.status_code}"
    except Exception as e:
        pytest.fail(f"Live access failed with connection error: {e}")
