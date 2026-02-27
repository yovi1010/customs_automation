import sqlite3
import os
import asyncio
from decimal import Decimal, getcontext
from datetime import date, datetime
from typing import List, Optional
from uuid import uuid4

from customs_assistant.valuation.historical_goods_models import (
    HistoricalGoodRecord,
    IdenticalGoodsCriteria,
    SimilarGoodsCriteria,
    MethodBResult,
    MethodCResult,
)
from customs_assistant.core.config import get_config

class HistoricalGoodsRepository:
    """
    Repository for historical goods valuation data.

    Uses SQLite for storage. Methods are async wrappers around synchronous DB operations.
    Thread safety is ensured by creating a new SQLite connection for each operation
    (avoiding shared connections across threads).
    """
    def __init__(self, db_path: str = None):
        if db_path is None:
            # Use configured data path
            data_path = get_config().data_path
            os.makedirs(data_path, exist_ok=True)
            self.db_path = os.path.join(data_path, "historical_goods.db")
        else:
            self.db_path = db_path
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)

        self._init_db()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS historical_goods (
                    id TEXT PRIMARY KEY,
                    taric_code TEXT NOT NULL,
                    description TEXT NOT NULL,
                    country_of_origin TEXT NOT NULL,
                    physical_characteristics TEXT,
                    quality_grade TEXT,
                    brand_reputation TEXT,
                    export_date TEXT NOT NULL,
                    commercial_level TEXT,
                    quantity TEXT NOT NULL,
                    unit TEXT NOT NULL,
                    customs_value_eur TEXT NOT NULL,
                    valuation_method_used TEXT,
                    source TEXT,
                    commercially_interchangeable INTEGER,
                    created_at TEXT
                )
            """)

            # Create indices for faster searches
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_historical_goods_taric ON historical_goods(taric_code)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_historical_goods_country ON historical_goods(country_of_origin)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_historical_goods_date ON historical_goods(export_date)")
            conn.commit()

    def _validate_record(self, record: HistoricalGoodRecord):
        """Basic validation for the record."""
        if not record.taric_code or not record.taric_code.isdigit():
            raise ValueError(f"Invalid TARIC code: {record.taric_code}. Must be numeric.")
        if len(record.taric_code) not in [8, 10]:
            # TARIC codes are typically 8 or 10 digits
            pass # Keep it flexible but could log a warning

    async def add_record(self, record: HistoricalGoodRecord) -> str:
        self._validate_record(record)
        if not record.id:
            record.id = str(uuid4())

        return await asyncio.to_thread(self._add_record_sync, record)

    def _add_record_sync(self, record: HistoricalGoodRecord) -> str:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO historical_goods (
                    id, taric_code, description, country_of_origin,
                    physical_characteristics, quality_grade, brand_reputation,
                    export_date, commercial_level, quantity, unit,
                    customs_value_eur, valuation_method_used, source,
                    commercially_interchangeable, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record.id,
                record.taric_code,
                record.description,
                record.country_of_origin,
                record.physical_characteristics,
                record.quality_grade,
                record.brand_reputation,
                record.export_date.isoformat(),
                record.commercial_level,
                str(record.quantity),
                record.unit,
                str(record.customs_value_eur),
                record.valuation_method_used,
                record.source,
                1 if record.commercially_interchangeable else 0,
                record.created_at.isoformat()
            ))
            conn.commit()
        return record.id

    def _row_to_record(self, row) -> HistoricalGoodRecord:
        return HistoricalGoodRecord(
            id=row[0],
            taric_code=row[1],
            description=row[2],
            country_of_origin=row[3],
            physical_characteristics=row[4],
            quality_grade=row[5],
            brand_reputation=row[6],
            export_date=date.fromisoformat(row[7]),
            commercial_level=row[8],
            quantity=Decimal(row[9]),
            unit=row[10],
            customs_value_eur=Decimal(row[11]),
            valuation_method_used=row[12],
            source=row[13],
            commercially_interchangeable=bool(row[14]),
            created_at=datetime.fromisoformat(row[15])
        )

    async def find_identical(self, criteria: IdenticalGoodsCriteria) -> Optional[MethodBResult]:
        return await asyncio.to_thread(self._find_identical_sync, criteria)

    def _find_identical_sync(self, criteria: IdenticalGoodsCriteria) -> Optional[MethodBResult]:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            query = """
                SELECT * FROM historical_goods
                WHERE taric_code = ?
            """
            params = [criteria.taric_code]

            if criteria.country_of_origin:
                query += " AND country_of_origin = ?"
                params.append(criteria.country_of_origin)

            query += """
                AND unit = ?
                AND export_date BETWEEN ? AND ?
            """
            params.extend([
                criteria.unit,
                criteria.export_date_start.isoformat(),
                criteria.export_date_end.isoformat()
            ])

            cursor.execute(query, params)
            rows = cursor.fetchall()

        if not rows:
            return None

        records = [self._row_to_record(row) for row in rows]

        best_result = None
        min_adjusted_value = None

        for record in records:
            # Calculate adjustment based on linear scaling of quantity
            adjustment_factor = self._calculate_adjustment_factor(record.quantity, criteria.quantity)
            adjusted_value = record.customs_value_eur * adjustment_factor

            # We want the lowest value match
            if min_adjusted_value is None or adjusted_value < min_adjusted_value:
                min_adjusted_value = adjusted_value
                best_result = MethodBResult(
                    matched_record=record,
                    adjusted_value_eur=adjusted_value,
                    adjustment_factor=adjustment_factor
                )

        return best_result

    async def find_similar(self, criteria: SimilarGoodsCriteria) -> Optional[MethodCResult]:
        return await asyncio.to_thread(self._find_similar_sync, criteria)

    def _find_similar_sync(self, criteria: SimilarGoodsCriteria) -> Optional[MethodCResult]:
        # Relaxed matching: same HS chapter (first 4 digits)
        hs_chapter = criteria.taric_code[:4]

        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            query = """
                SELECT * FROM historical_goods
                WHERE substr(taric_code, 1, 4) = ?
            """
            params = [hs_chapter]

            if criteria.country_of_origin:
                query += " AND country_of_origin = ?"
                params.append(criteria.country_of_origin)

            query += """
                AND unit = ?
                AND export_date BETWEEN ? AND ?
            """
            params.extend([
                criteria.unit,
                criteria.export_date_start.isoformat(),
                criteria.export_date_end.isoformat()
            ])

            if criteria.commercially_interchangeable:
                query += " AND commercially_interchangeable = 1"

            cursor.execute(query, params)
            rows = cursor.fetchall()

        if not rows:
            return None

        records = [self._row_to_record(row) for row in rows]

        best_result = None
        min_adjusted_value = None

        for record in records:
            adjustment_factor = self._calculate_adjustment_factor(record.quantity, criteria.quantity)
            adjusted_value = record.customs_value_eur * adjustment_factor

            if min_adjusted_value is None or adjusted_value < min_adjusted_value:
                min_adjusted_value = adjusted_value
                best_result = MethodCResult(
                    matched_record=record,
                    adjusted_value_eur=adjusted_value,
                    adjustment_factor=adjustment_factor
                )

        return best_result

    def _calculate_adjustment_factor(self, record_quantity: Decimal, query_quantity: Decimal) -> Decimal:
        """
        Calculates the adjustment factor to scale the value from the record quantity to the query quantity.

        Factor = query_quantity / record_quantity
        Adjusted Value = Record Value * Factor
        """
        if record_quantity == 0:
             return Decimal("0")
        return query_quantity / record_quantity
