import asyncio
import logging
import os
import sqlite3
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

from customs_assistant.core.config import get_config
from customs_assistant.valuation.historical_goods_models import (
    HistoricalGoodRecord,
    IdenticalGoodsCriteria,
    MethodBResult,
    MethodCResult,
    SimilarGoodsCriteria,
)
from customs_assistant.valuation.unit_normalizer import normalize_unit

logger = logging.getLogger(__name__)

_QUANTITY_MISMATCH_WARNING = (
    "Warning: Historical match found, but quantities differ. "
    "UCC rules prohibit automatic linear price scaling. "
    "Manual adjustment based on published price lists is required."
)


def _is_unknown_country(value: str | None) -> bool:
    """Return True when a country value is a missing-data placeholder."""

    if value is None:
        return False
    normalized = value.strip().lower()
    return normalized in {"unknown", "none", "null", "n/a", "na"}


class HistoricalGoodsRepository:
    """
    Repository for historical goods valuation data.

    Uses SQLite for storage. Methods are async wrappers around synchronous DB operations.
    Thread safety is ensured by creating a new SQLite connection for each operation
    (avoiding shared connections across threads).
    """

    def __init__(self, db_path: str | None = None):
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
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_historical_goods_country ON historical_goods(country_of_origin)"
            )
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_historical_goods_date ON historical_goods(export_date)")
            conn.commit()

    def _validate_record(self, record: HistoricalGoodRecord) -> None:
        """Basic validation for the record."""
        if not record.taric_code or not record.taric_code.isdigit():
            raise ValueError(f"Invalid TARIC code: {record.taric_code}. Must be numeric.")
        if len(record.taric_code) not in [8, 10]:
            # TARIC codes are typically 8 or 10 digits
            pass  # Keep it flexible but could log a warning

        # Normalize unit on write
        normalized_unit, warning = normalize_unit(record.unit)
        record.unit = normalized_unit
        record.unit_normalization_warning = warning

    async def add_record(self, record: HistoricalGoodRecord) -> str:
        self._validate_record(record)
        if not record.id:
            record.id = str(uuid4())

        return await asyncio.to_thread(self._add_record_sync, record)

    def _add_record_sync(self, record: HistoricalGoodRecord) -> str:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO historical_goods (
                    id, taric_code, description, country_of_origin,
                    physical_characteristics, quality_grade, brand_reputation,
                    export_date, commercial_level, quantity, unit,
                    customs_value_eur, valuation_method_used, source,
                    commercially_interchangeable, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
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
                    record.created_at.isoformat(),
                ),
            )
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
            created_at=datetime.fromisoformat(row[15]),
        )

    async def find_identical(self, criteria: IdenticalGoodsCriteria) -> MethodBResult | None:
        return await asyncio.to_thread(self._find_identical_sync, criteria)

    def _find_identical_sync(self, criteria: IdenticalGoodsCriteria) -> MethodBResult | None:
        if _is_unknown_country(criteria.country_of_origin):
            logger.warning("Method B historical lookup blocked for Unknown country_of_origin.")
            return None

        # Normalize unit on read
        normalized_unit, unit_warning = normalize_unit(criteria.unit)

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

            if criteria.commercial_level:
                query += " AND commercial_level = ?"
                params.append(criteria.commercial_level)

            query += """
                AND (unit = ? OR UPPER(unit) = UPPER(?))
                AND export_date BETWEEN ? AND ?
            """
            params.extend(
                [
                    normalized_unit,
                    criteria.unit,
                    criteria.export_date_start.isoformat(),
                    criteria.export_date_end.isoformat(),
                ]
            )

            cursor.execute(query, params)
            rows = cursor.fetchall()

        if not rows:
            return None

        records = [self._row_to_record(row) for row in rows]

        best_result = None
        min_value = None
        threshold = get_config().quantity_mismatch_threshold_pct

        for record in records:
            if min_value is None or record.customs_value_eur < min_value:
                min_value = record.customs_value_eur
                mismatch_warning = self._check_quantity_mismatch(record.quantity, criteria.quantity, threshold)
                best_result = MethodBResult(
                    matched_record=record,
                    adjusted_value_eur=record.customs_value_eur,
                    quantity_mismatch_warning=mismatch_warning,
                    unit_normalization_warning=unit_warning,
                )

        return best_result

    async def find_similar(self, criteria: SimilarGoodsCriteria) -> MethodCResult | None:
        return await asyncio.to_thread(self._find_similar_sync, criteria)

    def _find_similar_sync(self, criteria: SimilarGoodsCriteria) -> MethodCResult | None:
        if _is_unknown_country(criteria.country_of_origin):
            logger.warning("Method C historical lookup blocked for Unknown country_of_origin.")
            return None

        # Relaxed matching: same HS chapter (first 4 digits)
        hs_chapter = criteria.taric_code[:4]

        # Normalize unit on read
        normalized_unit, unit_warning = normalize_unit(criteria.unit)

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

            if criteria.commercial_level:
                query += " AND commercial_level = ?"
                params.append(criteria.commercial_level)

            query += """
                AND (unit = ? OR UPPER(unit) = UPPER(?))
                AND export_date BETWEEN ? AND ?
            """
            params.extend(
                [
                    normalized_unit,
                    criteria.unit,
                    criteria.export_date_start.isoformat(),
                    criteria.export_date_end.isoformat(),
                ]
            )

            if criteria.commercially_interchangeable:
                query += " AND commercially_interchangeable = 1"

            cursor.execute(query, params)
            rows = cursor.fetchall()

        if not rows:
            return None

        records = [self._row_to_record(row) for row in rows]

        best_result = None
        min_value = None
        threshold = get_config().quantity_mismatch_threshold_pct

        for record in records:
            if min_value is None or record.customs_value_eur < min_value:
                min_value = record.customs_value_eur
                mismatch_warning = self._check_quantity_mismatch(record.quantity, criteria.quantity, threshold)
                best_result = MethodCResult(
                    matched_record=record,
                    adjusted_value_eur=record.customs_value_eur,
                    quantity_mismatch_warning=mismatch_warning,
                    unit_normalization_warning=unit_warning,
                )

        return best_result

    def _check_quantity_mismatch(
        self, record_quantity: Decimal, query_quantity: Decimal, threshold_pct: float
    ) -> str | None:
        """Check if query and record quantities differ beyond the threshold.

        Returns the UCC compliance warning if the difference exceeds threshold_pct,
        or None if quantities are within tolerance.
        """
        if record_quantity == 0 or query_quantity == 0:
            return _QUANTITY_MISMATCH_WARNING
        ratio = abs(query_quantity - record_quantity) / record_quantity
        if ratio * 100 > threshold_pct:
            return _QUANTITY_MISMATCH_WARNING
        return None
