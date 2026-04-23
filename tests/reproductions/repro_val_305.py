"""
VAL-305: Unit Normalization for Method B/C Historical Matching

Reproduction test: verifies that Method B/C queries match records
regardless of unit case/format differences (e.g. "kg" vs "KG" vs
"kilogram") and that non-standard units emit a warning.
"""
import asyncio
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
from customs_assistant.valuation.unit_normalizer import normalize_unit


@pytest.fixture
def repo(tmp_path):
    db_path = tmp_path / "test_historical_goods.db"
    return HistoricalGoodsRepository(str(db_path))


@pytest.mark.asyncio
async def test_add_record_normalizes_unit_kilogram(repo):
    today = date.today()
    record = HistoricalGoodRecord(
        taric_code="1234567890",
        description="Test Item",
        country_of_origin="US",
        export_date=today,
        quantity=Decimal("100"),
        unit="kilogram",  # free-text variant
        customs_value_eur=Decimal("1000")
    )
    record_id = await repo.add_record(record)

    # Verify directly in DB: unit should be canonical "KG"
    conn = sqlite3.connect(repo.db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT unit FROM historical_goods WHERE id = ?", (record_id,))
    row = cursor.fetchone()
    conn.close()

    assert row is not None
    assert row[0] == "KG"


@pytest.mark.asyncio
async def test_find_identical_case_insensitive_match(repo):
    today = date.today()
    # Store with canonical unit "KG"
    await repo.add_record(HistoricalGoodRecord(
        taric_code="5555555555",
        description="Stored Item",
        country_of_origin="CN",
        export_date=today,
        quantity=Decimal("10"),
        unit="KG",
        customs_value_eur=Decimal("200")
    ))

    # Query with lowercase variant "kg"
    criteria = IdenticalGoodsCriteria(
        taric_code="5555555555",
        export_date_start=today - timedelta(days=1),
        export_date_end=today + timedelta(days=1),
        quantity=Decimal("10"),
        unit="kg",  # lowercase variant
        country_of_origin="CN"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    assert result.matched_record.taric_code == "5555555555"
    assert result.adjusted_value_eur == Decimal("200")


@pytest.mark.asyncio
async def test_find_identical_freetext_variant_match(repo):
    today = date.today()
    # Store with free-text variant "kilograms"
    await repo.add_record(HistoricalGoodRecord(
        taric_code="6666666666",
        description="Stored Item",
        country_of_origin="DE",
        export_date=today,
        quantity=Decimal("5"),
        unit="kilograms",  # free-text variant
        customs_value_eur=Decimal("150")
    ))

    # Query with canonical "KG"
    criteria = IdenticalGoodsCriteria(
        taric_code="6666666666",
        export_date_start=today - timedelta(days=1),
        export_date_end=today + timedelta(days=1),
        quantity=Decimal("5"),
        unit="KG",  # canonical
        country_of_origin="DE"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    assert result.matched_record.taric_code == "6666666666"
    assert result.adjusted_value_eur == Decimal("150")


@pytest.mark.asyncio
async def test_find_identical_nonstandard_unit_warning(repo):
    today = date.today()
    # Store with non-standard unit
    await repo.add_record(HistoricalGoodRecord(
        taric_code="7777777777",
        description="Stored Item",
        country_of_origin="FR",
        export_date=today,
        quantity=Decimal("2"),
        unit="buckets",  # non-standard
        customs_value_eur=Decimal("50")
    ))

    # Query with same non-standard unit
    criteria = IdenticalGoodsCriteria(
        taric_code="7777777777",
        export_date_start=today - timedelta(days=1),
        export_date_end=today + timedelta(days=1),
        quantity=Decimal("2"),
        unit="buckets",
        country_of_origin="FR"
    )

    result = await repo.find_identical(criteria)
    assert result is not None
    assert result.unit_normalization_warning is not None
    assert "Non-standard unit" in result.unit_normalization_warning
    assert "buckets" in result.unit_normalization_warning


@pytest.mark.asyncio
async def test_find_similar_case_insensitive_match(repo):
    today = date.today()
    # Store with canonical unit "PCS"
    await repo.add_record(HistoricalGoodRecord(
        taric_code="1234999999",
        description="Similar Item",
        country_of_origin="MX",
        export_date=today,
        quantity=Decimal("10"),
        unit="PCS",
        customs_value_eur=Decimal("100")
    ))

    # Query with variant "pieces"
    criteria = SimilarGoodsCriteria(
        taric_code="1234000000",
        export_date_start=today - timedelta(days=1),
        export_date_end=today + timedelta(days=1),
        quantity=Decimal("10"),
        unit="pieces",  # variant
        country_of_origin="MX",
        commercially_interchangeable=False
    )

    result = await repo.find_similar(criteria)
    assert result is not None
    assert result.matched_record.taric_code == "1234999999"
    assert result.unit_normalization_warning is None  # "pieces" is mapped


@pytest.mark.asyncio
async def test_find_similar_nonstandard_unit_warning(repo):
    today = date.today()
    # Store with non-standard unit
    await repo.add_record(HistoricalGoodRecord(
        taric_code="8888000001",
        description="Not Interchangeable",
        country_of_origin="BR",
        export_date=today,
        quantity=Decimal("10"),
        unit="crates",  # non-standard
        customs_value_eur=Decimal("100"),
        commercially_interchangeable=False
    ))

    criteria = SimilarGoodsCriteria(
        taric_code="8888000000",
        export_date_start=today - timedelta(days=1),
        export_date_end=today + timedelta(days=1),
        quantity=Decimal("10"),
        unit="crates",
        country_of_origin="BR",
        commercially_interchangeable=False
    )

    result = await repo.find_similar(criteria)
    assert result is not None
    assert result.unit_normalization_warning is not None
    assert "Non-standard unit" in result.unit_normalization_warning


# ---- standalone runner ----
if __name__ == "__main__":
    import tempfile
    from pathlib import Path

    tmp = Path(tempfile.mktemp()) / "test_historical_goods.db"
    repo = HistoricalGoodsRepository(str(tmp))

    async def _run():
        # 1. add_record normalizes unit
        record = HistoricalGoodRecord(
            taric_code="9999999999",
            description="Test",
            country_of_origin="US",
            export_date=date.today(),
            quantity=Decimal("1"),
            unit="kilogram",
            customs_value_eur=Decimal("10")
        )
        rid = await repo.add_record(record)
        conn = sqlite3.connect(repo.db_path)
        row = conn.execute("SELECT unit FROM historical_goods WHERE id=?", (rid,)).fetchone()
        conn.close()
        assert row[0] == "KG", f"Expected KG, got {row[0]}"
        print("PASS: add_record normalizes 'kilogram' to KG")

        # 2. find_identical matches across case differences
        await repo.add_record(HistoricalGoodRecord(
            taric_code="1111111111",
            description="Case Test",
            country_of_origin="CN",
            export_date=date.today(),
            quantity=Decimal("1"),
            unit="KG",
            customs_value_eur=Decimal("100")
        ))
        criteria = IdenticalGoodsCriteria(
            taric_code="1111111111",
            export_date_start=date.today() - timedelta(days=1),
            export_date_end=date.today() + timedelta(days=1),
            quantity=Decimal("1"),
            unit="kg",
            country_of_origin="CN"
        )
        result = await repo.find_identical(criteria)
        assert result is not None, "find_identical should match across case"
        print("PASS: find_identical matches 'kg' against stored 'KG'")

        # 3. non-standard unit emits warning
        await repo.add_record(HistoricalGoodRecord(
            taric_code="2222222222",
            description="Warning Test",
            country_of_origin="FR",
            export_date=date.today(),
            quantity=Decimal("1"),
            unit="buckets",
            customs_value_eur=Decimal("50")
        ))
        criteria2 = IdenticalGoodsCriteria(
            taric_code="2222222222",
            export_date_start=date.today() - timedelta(days=1),
            export_date_end=date.today() + timedelta(days=1),
            quantity=Decimal("1"),
            unit="buckets",
            country_of_origin="FR"
        )
        result2 = await repo.find_identical(criteria2)
        assert result2 is not None
        assert result2.unit_normalization_warning is not None
        assert "buckets" in result2.unit_normalization_warning
        print("PASS: non-standard unit 'buckets' emits warning")

        print("\nALL VAL-305 REPRO TESTS PASSED")

    asyncio.run(_run())
