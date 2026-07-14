import datetime
import os
import tempfile
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.core.money import MoneyAmount
from customs_assistant.valuation.currency_service import (
    CurrencyService,
    CustomsExchangeRateQuote,
)


@pytest.fixture
def service():
    # Use a temporary file for DB
    fd, path = tempfile.mkstemp()
    os.close(fd)
    try:
        svc = CurrencyService(db_path=path)
        yield svc
    finally:
        svc.close()
        if os.path.exists(path):
            os.remove(path)

def test_get_penultimate_wednesday_normal_month(service):
    # September 2023. Wednesdays: 6, 13, 20, 27. Penultimate: 20.
    # Invoice date in Oct 2023 -> Prev month Sept 2023.
    invoice_date = datetime.date(2023, 10, 15)
    expected = datetime.date(2023, 9, 20)
    assert service._get_penultimate_wednesday(invoice_date) == expected

def test_get_penultimate_wednesday_five_wednesdays(service):
    # August 2023. Wednesdays: 2, 9, 16, 23, 30. Penultimate: 23.
    # Invoice date in Sept 2023 -> Prev month Aug 2023.
    invoice_date = datetime.date(2023, 9, 15)
    expected = datetime.date(2023, 8, 23)
    assert service._get_penultimate_wednesday(invoice_date) == expected

def test_get_penultimate_wednesday_january(service):
    # Invoice in Jan 2024 -> Prev month Dec 2023.
    # Dec 2023 Wednesdays: 6, 13, 20, 27. Penultimate: 20.
    invoice_date = datetime.date(2024, 1, 10)
    expected = datetime.date(2023, 12, 20)
    assert service._get_penultimate_wednesday(invoice_date) == expected

@pytest.mark.asyncio
async def test_to_eur_mocked(service):
    # Mock get_rate
    service.get_rate = AsyncMock(return_value=Decimal("1.10")) # 1 EUR = 1.10 USD

    amount_usd = Decimal("110.00")
    # 110 USD / 1.10 = 100 EUR
    result = await service.to_eur(amount_usd, "USD", datetime.date(2023, 10, 15))
    assert result == Decimal("100.00")

    service.get_rate.assert_called_once()

@pytest.mark.asyncio
async def test_to_eur_eur(service):
    result = await service.to_eur(Decimal("50.00"), "EUR", datetime.date(2023, 10, 15))
    assert result == Decimal("50.00")

@pytest.mark.skip(reason="Integration test with live API")
@pytest.mark.asyncio
async def test_get_rate_live_integration(service):
    # This hits the real ECB API.
    # Invoice date: Oct 2023 -> Rate date: Sept 20, 2023.
    # Rate on 2023-09-20 for USD/EUR was 1.0713
    rate = await service.get_rate("USD", datetime.date(2023, 10, 15))
    print(f"Fetched rate: {rate}")
    assert isinstance(rate, Decimal)
    assert rate > 0
    # Allow some fluctuation if history changes (unlikely) or if logic uses nearby date
    # But for 2023-09-20 it is fixed.
    assert abs(rate - Decimal("1.0713")) < Decimal("0.0001")

@pytest.mark.asyncio
async def test_fetch_from_ecb_mocked(service):
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_response = MagicMock()
        mock_response.status_code = 200
        # Minimal SDMX XML mock (Generic Data Format 2.1)
        xml_content = """
        <message:GenericData xmlns:message="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
                             xmlns:generic="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/data/generic">
            <message:DataSet>
                <generic:Series>
                    <generic:Obs>
                        <generic:ObsDimension value="2023-09-20"/>
                        <generic:ObsValue value="1.0713"/>
                    </generic:Obs>
                </generic:Series>
            </message:DataSet>
        </message:GenericData>
        """
        mock_response.content = xml_content.encode('utf-8')
        mock_get.return_value = mock_response

        rate, fetched_date = await service._fetch_from_ecb("USD", datetime.date(2023, 9, 20))
        assert rate == Decimal("1.0713")
        assert fetched_date == datetime.date(2023, 9, 20)

@pytest.mark.asyncio
async def test_cache_logic(service):
    date = datetime.date(2023, 9, 20)
    service._cache_rate("USD", Decimal("1.0713"), date)

    # Check if retrieval hits cache (mock fetch to fail if called)
    with patch.object(service, '_fetch_from_ecb', new_callable=AsyncMock, side_effect=Exception("Should not be called")) as mock_fetch:
        # We need to manually calculate the invoice date that maps to 2023-09-20
        # Sept 20 is penultimate wed of Sept 2023. So invoice date is Oct 2023.
        rate = await service.get_rate("USD", datetime.date(2023, 10, 15))
        assert rate == Decimal("1.0713")


@pytest.mark.asyncio
async def test_declaration_quote_does_not_use_arbitrary_stale_cache(service):
    service._cache_rate(
        "USD",
        Decimal("1.10"),
        datetime.date(2023, 8, 23),
        source_date=datetime.date(2023, 8, 23),
    )

    with patch.object(
        service,
        "_fetch_from_ecb",
        new_callable=AsyncMock,
        side_effect=RuntimeError("provider unavailable"),
    ):
        quote = await service.get_customs_exchange_rate_quote(
            "USD",
            datetime.date(2023, 10, 15),
            declaration_currency="BGN",
        )

    assert quote.status == "not_available"
    assert quote.rate is None
    assert quote.requested_customs_date == datetime.date(2023, 10, 15)
    assert quote.customs_reference_date == datetime.date(2023, 9, 20)
    assert quote.observed_source_date is None


def test_set8_approved_quote_preserves_currency_and_rounds_only_at_output():
    quote = CustomsExchangeRateQuote(
        transaction_currency="USD",
        declaration_currency="BGN",
        requested_customs_date=datetime.date(2020, 10, 2),
        customs_reference_date=datetime.date(2020, 9, 23),
        observed_source_date=datetime.date(2020, 9, 23),
        rate=Decimal("1.67279"),
        source="Approved Bulgarian customs monthly rate",
        status="available",
    )

    converted = quote.convert(MoneyAmount(amount=Decimal("41859"), currency="USD"))

    assert converted.currency == "BGN"
    assert converted.amount == Decimal("70021.31661")
    assert quote.declaration_amount(converted) == Decimal("70021.32")
