"""BTI database loader and maintenance helpers."""

import logging
from pathlib import Path

import duckdb

logger = logging.getLogger(__name__)


class BTIDatabase:
    """Manages BTI decision database using DuckDB."""

    def __init__(self, db_path: str = "data/bti.duckdb", read_only: bool = False):
        """Initialize the BTI database connection.

        Args:
            db_path: Path to the DuckDB database file.
            read_only: Whether to open the database in read-only mode.

        Raises:
            duckdb.IOException: If a writable database cannot be created.
        """
        self.db_path = db_path
        self.read_only = read_only

        resolved_path = Path(db_path)
        connect_path = db_path

        if read_only and not resolved_path.exists():
            logger.warning(
                "BTI database missing at %s; using in-memory empty database.",
                resolved_path,
            )
            connect_path = ":memory:"
        elif not read_only:
            resolved_path.parent.mkdir(parents=True, exist_ok=True)

        connection_read_only = read_only and connect_path != ":memory:"
        self.conn = duckdb.connect(connect_path, read_only=connection_read_only)
        logger.info(
            "Connected to BTI database: %s (read_only=%s)",
            connect_path,
            connection_read_only,
        )

    def load_csvs(self, csv_dir: str, force_reload: bool = False):
        """
        Load all BTI CSV files into database.

        Args:
            csv_dir: Directory containing BTI CSV files
            force_reload: If True, drop existing table and reload
        """
        csv_path = Path(csv_dir)
        if not csv_path.exists():
            raise FileNotFoundError(f"CSV directory not found: {csv_dir}")

        csv_pattern = str(csv_path / "*.csv")

        # Check if table exists
        try:
            table_exists = self.conn.execute(
                "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'bti'"
            ).fetchone()[0] > 0
        except Exception:
            table_exists = False

        if force_reload and table_exists:
            logger.info("Dropping existing BTI table...")
            self.conn.execute("DROP TABLE IF EXISTS bti")
            table_exists = False

        if not table_exists:
            logger.info(f"Loading BTI CSVs from: {csv_pattern}")

            # Load all CSVs into single table
            self.conn.execute(f"""
                CREATE TABLE bti AS
                SELECT
                    BTI_REFERENCE,
                    ISSUING_COUNTRY,
                    START_DATE_OF_VALIDITY,
                    END_DATE_OF_VALIDITY,
                    CAST(NOMENCLATURE_CODE AS VARCHAR) as NOMENCLATURE_CODE,
                    CLASSIFICATION_JUSTIFICATION,
                    STATUS,
                    INVALIDATION_REASON,
                    INVALIDATION_JUSTIFICATION,
                    LANGUAGE,
                    PLACE_OF_ISSUE,
                    "DATE_OF _ISSUE" AS DATE_OF_ISSUE,
                    NAME_AND_ADDRESS,
                    DESCRIPTION_OF_GOODS,
                    KEYWORDS,
                    filename AS source_file
                FROM read_csv_auto('{csv_pattern}', header=true, ignore_errors=true, filename=true, types={{'NOMENCLATURE_CODE': 'VARCHAR'}})
            """)

            # Create indexes for fast lookup
            logger.info("Creating indexes...")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_code ON bti(NOMENCLATURE_CODE)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_status ON bti(STATUS)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_country ON bti(ISSUING_COUNTRY)")

            row_count = self.conn.execute("SELECT COUNT(*) FROM bti").fetchone()[0]
            logger.info(f"✅ Loaded {row_count:,} BTI decisions")
        else:
            logger.info("BTI table already exists, skipping load (use force_reload=True to reload)")

    def update_daily(self, new_csv_path: str):
        """
        Append new BTI decisions from daily update file.

        Args:
            new_csv_path: Path to new CSV file with daily updates
        """
        logger.info(f"Appending new BTI decisions from: {new_csv_path}")

        # Match the schema from load_csvs (including source_file column)
        self.conn.execute(f"""
            INSERT INTO bti
            SELECT
                BTI_REFERENCE,
                ISSUING_COUNTRY,
                START_DATE_OF_VALIDITY,
                END_DATE_OF_VALIDITY,
                CAST(NOMENCLATURE_CODE AS VARCHAR) as NOMENCLATURE_CODE,
                CLASSIFICATION_JUSTIFICATION,
                STATUS,
                INVALIDATION_REASON,
                INVALIDATION_JUSTIFICATION,
                LANGUAGE,
                PLACE_OF_ISSUE,
                "DATE_OF _ISSUE" AS DATE_OF_ISSUE,
                NAME_AND_ADDRESS,
                DESCRIPTION_OF_GOODS,
                KEYWORDS,
                filename AS source_file
            FROM read_csv_auto('{new_csv_path}', header=true, ignore_errors=true, filename=true, types={{'NOMENCLATURE_CODE': 'VARCHAR'}})
        """)

        new_count = self.conn.execute(
            f"SELECT COUNT(*) FROM read_csv_auto('{new_csv_path}', header=true)"
        ).fetchone()[0]

        logger.info(f"✅ Added {new_count:,} new BTI decisions")

    def get_stats(self) -> dict:
        """Get database statistics."""
        try:
            stats = self.conn.execute("""
                SELECT
                    COUNT(*) as total,
                    COUNT(DISTINCT ISSUING_COUNTRY) as countries,
                    COUNT(DISTINCT NOMENCLATURE_CODE) as unique_codes,
                    COUNT(*) FILTER (WHERE STATUS = 'VALID') as valid_count
                FROM bti
            """).fetchone()

            return {
                'total_decisions': stats[0],
                'countries': stats[1],
                'unique_codes': stats[2],
                'valid_decisions': stats[3]
            }
        except duckdb.CatalogException:
             return {
                'total_decisions': 0,
                'countries': 0,
                'unique_codes': 0,
                'valid_decisions': 0
            }

    def close(self):
        """Close database connection."""
        self.conn.close()
