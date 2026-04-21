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
        export_date_start=today - timedelta(days=1),
        export_date_end=today + timedelta(days=1),
        quantity=Decimal("100"),
        unit="kg",
        country_of_origin="CN"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    assert result.matched_record.taric_code == "1234567890"
    assert result.adjusted_value_eur == Decimal("1000")
    assert result.adjustment_factor is None
    assert result.quantity_mismatch_warning is None

@pytest.mark.asyncio
async def test_find_identical_no_match(repo):
    today = date.today()
    criteria = IdenticalGoodsCriteria(
        taric_code="9999999999",
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("100"),
        unit="kg",
        country_of_origin="CN"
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
        export_date_start=today - timedelta(days=90),
        export_date_end=today,
        quantity=Decimal("10"),
        unit="kg",
        country_of_origin="JP"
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
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("1"),
        unit="kg",
        country_of_origin="KR"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    assert result.matched_record.description == "Cheap"
    assert result.adjusted_value_eur == Decimal("100")

@pytest.mark.asyncio
async def test_find_identical_quantity_mismatch_warning(repo):
    today = date.today()
    # Record: 10 units for 100 EUR
    await repo.add_record(HistoricalGoodRecord(
        taric_code="3333333333",
        description="Bulk",
        country_of_origin="IN",
        export_date=today,
        quantity=Decimal("10"),
        customs_value_eur=Decimal("100")
    ))

    # Query: 5 units (50% difference from record — exceeds 20% threshold)
    criteria = IdenticalGoodsCriteria(
        taric_code="3333333333",
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("5"),
        unit="kg",
        country_of_origin="IN"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    # No linear scaling — customs_value_eur must NOT be altered
    assert result.adjusted_value_eur == Decimal("100")
    assert result.adjustment_factor is None
    assert result.quantity_mismatch_warning is not None
    assert "UCC rules prohibit automatic linear price scaling" in result.quantity_mismatch_warning


@pytest.mark.asyncio
async def test_find_identical_quantity_within_threshold(repo):
    today = date.today()
    # Record: 10 units for 100 EUR
    await repo.add_record(HistoricalGoodRecord(
        taric_code="4444444444",
        description="Small diff",
        country_of_origin="DE",
        export_date=today,
        quantity=Decimal("10"),
        customs_value_eur=Decimal("100")
    ))

    # Query: 11 units (10% difference — within 20% threshold)
    criteria = IdenticalGoodsCriteria(
        taric_code="4444444444",
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("11"),
        unit="kg",
        country_of_origin="DE"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    assert result.adjusted_value_eur == Decimal("100")
    assert result.quantity_mismatch_warning is None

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
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("10"),
        unit="kg",
        country_of_origin="MX",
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
        export_date_start=today,
        export_date_end=today,
        quantity=Decimal("10"),
        unit="kg",
        country_of_origin="BR",
        commercially_interchangeable=True
    )

    result = await repo.find_similar(criteria)
    assert result is not None
    assert result.matched_record.description == "Interchangeable"
    assert result.adjusted_value_eur == Decimal("120")
