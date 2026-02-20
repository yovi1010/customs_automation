import pytest
from datetime import date, timedelta
from decimal import Decimal
import os
import sqlite3

from customs_assistant.valuation.historical_goods import HistoricalGoodsRepository
from customs_assistant.valuation.historical_goods_models import (
    HistoricalGoodRecord,
    IdenticalGoodsCriteria,
    SimilarGoodsCriteria,
)

@pytest.fixture
def repo(tmp_path):
    # Use a temporary database for testing
    db_path = tmp_path / "test_historical_goods.db"
    return HistoricalGoodsRepository(str(db_path))

@pytest.mark.asyncio
async def test_add_record(repo):
    record = HistoricalGoodRecord(
        taric_code="1234567890",
        description="Test Item",
        country_of_origin="US",
        export_date=date.today(),
        quantity=Decimal("100"),
        customs_value_eur=Decimal("1000")
    )
    record_id = await repo.add_record(record)
    assert record_id is not None

    # Verify directly in DB
    conn = sqlite3.connect(repo.db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM historical_goods WHERE id = ?", (record_id,))
    row = cursor.fetchone()
    conn.close()

    assert row is not None
    assert row[1] == "1234567890"

@pytest.mark.asyncio
async def test_find_identical_exact_match(repo):
    today = date.today()
    record = HistoricalGoodRecord(
        taric_code="1234567890",
        description="Test Item",
        country_of_origin="CN",
        export_date=today,
        quantity=Decimal("100"),
        customs_value_eur=Decimal("1000")
    )
    await repo.add_record(record)

    criteria = IdenticalGoodsCriteria(
        taric_code="1234567890",
        country_of_origin="CN",
        export_date_start=today - timedelta(days=1),
        export_date_end=today + timedelta(days=1),
        quantity=Decimal("100"),
        unit="kg"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    assert result.matched_record.taric_code == "1234567890"
    assert result.adjusted_value_eur == Decimal("1000")
    assert result.adjustment_factor == Decimal("1")

@pytest.mark.asyncio
async def test_find_identical_no_match(repo):
    today = date.today()
    criteria = IdenticalGoodsCriteria(
        taric_code="9999999999",
        country_of_origin="CN",
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("100"),
        unit="kg"
    )
    result = await repo.find_identical(criteria)
    assert result is None

@pytest.mark.asyncio
async def test_find_identical_date_range(repo):
    today = date.today()
    # Record outside range
    await repo.add_record(HistoricalGoodRecord(
        taric_code="1111111111",
        description="Old Item",
        country_of_origin="JP",
        export_date=today - timedelta(days=100),
        quantity=Decimal("10"),
        customs_value_eur=Decimal("100")
    ))

    # Record inside range
    await repo.add_record(HistoricalGoodRecord(
        taric_code="1111111111",
        description="New Item",
        country_of_origin="JP",
        export_date=today - timedelta(days=10),
        quantity=Decimal("10"),
        customs_value_eur=Decimal("100")
    ))

    criteria = IdenticalGoodsCriteria(
        taric_code="1111111111",
        country_of_origin="JP",
        export_date_start=today - timedelta(days=90),
        export_date_end=today,
        quantity=Decimal("10"),
        unit="kg"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    assert result.matched_record.description == "New Item"

@pytest.mark.asyncio
async def test_find_identical_lowest_value(repo):
    today = date.today()
    # Expensive record
    await repo.add_record(HistoricalGoodRecord(
        taric_code="2222222222",
        description="Expensive",
        country_of_origin="KR",
        export_date=today,
        quantity=Decimal("1"),
        customs_value_eur=Decimal("200")
    ))

    # Cheap record
    await repo.add_record(HistoricalGoodRecord(
        taric_code="2222222222",
        description="Cheap",
        country_of_origin="KR",
        export_date=today,
        quantity=Decimal("1"),
        customs_value_eur=Decimal("100")
    ))

    criteria = IdenticalGoodsCriteria(
        taric_code="2222222222",
        country_of_origin="KR",
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("1"),
        unit="kg"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    assert result.matched_record.description == "Cheap"
    assert result.adjusted_value_eur == Decimal("100")

@pytest.mark.asyncio
async def test_find_identical_quantity_adjustment(repo):
    today = date.today()
    # Record: 10 units for 100 EUR (unit price 10)
    await repo.add_record(HistoricalGoodRecord(
        taric_code="3333333333",
        description="Bulk",
        country_of_origin="IN",
        export_date=today,
        quantity=Decimal("10"),
        customs_value_eur=Decimal("100")
    ))

    # Query: 5 units
    criteria = IdenticalGoodsCriteria(
        taric_code="3333333333",
        country_of_origin="IN",
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("5"),
        unit="kg"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    # Factor = 5/10 = 0.5
    # Adjusted Value = 100 * 0.5 = 50
    assert result.adjustment_factor == Decimal("0.5")
    assert result.adjusted_value_eur == Decimal("50")

@pytest.mark.asyncio
async def test_find_similar_hs_chapter_match(repo):
    today = date.today()
    # Record with same first 4 digits (1234)
    await repo.add_record(HistoricalGoodRecord(
        taric_code="1234999999",
        description="Similar Item",
        country_of_origin="MX",
        export_date=today,
        quantity=Decimal("10"),
        customs_value_eur=Decimal("100")
    ))

    # Record with different chapter
    await repo.add_record(HistoricalGoodRecord(
        taric_code="5678000000",
        description="Different Item",
        country_of_origin="MX",
        export_date=today,
        quantity=Decimal("10"),
        customs_value_eur=Decimal("100")
    ))

    criteria = SimilarGoodsCriteria(
        taric_code="1234000000", # Different suffix, same chapter
        country_of_origin="MX",
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("10"),
        unit="kg",
        commercially_interchangeable=False # Test without this requirement first
    )

    result = await repo.find_similar(criteria)
    assert result is not None
    assert result.matched_record.taric_code == "1234999999"

@pytest.mark.asyncio
async def test_find_similar_commercially_interchangeable(repo):
    today = date.today()
    # Record NOT interchangeable
    await repo.add_record(HistoricalGoodRecord(
        taric_code="8888000001",
        description="Not Interchangeable",
        country_of_origin="BR",
        export_date=today,
        quantity=Decimal("10"),
        customs_value_eur=Decimal("100"),
        commercially_interchangeable=False
    ))

    # Record IS interchangeable
    await repo.add_record(HistoricalGoodRecord(
        taric_code="8888000002",
        description="Interchangeable",
        country_of_origin="BR",
        export_date=today,
        quantity=Decimal("10"),
        customs_value_eur=Decimal("120"), # Higher price, but only one that matches filter
        commercially_interchangeable=True
    ))

    criteria = SimilarGoodsCriteria(
        taric_code="8888000000",
        country_of_origin="BR",
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("10"),
        unit="kg",
        commercially_interchangeable=True
    )

    result = await repo.find_similar(criteria)
    assert result is not None
    assert result.matched_record.description == "Interchangeable"
    assert result.adjusted_value_eur == Decimal("120")
