
import csv

import pytest

from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_search import BTISearchEngine


def test_concurrent_readonly_connections(tmp_path):
    """Test that multiple read-only connections can be opened simultaneously."""
    db_path = str(tmp_path / "bti_concurrency.duckdb")
    csv_dir = tmp_path / "csvs"
    csv_dir.mkdir()
    csv_file = csv_dir / "sample.csv"

    # Setup: Create and populate DB
    headers = ["BTI_REFERENCE", "ISSUING_COUNTRY", "START_DATE_OF_VALIDITY", "END_DATE_OF_VALIDITY",
               "NOMENCLATURE_CODE", "CLASSIFICATION_JUSTIFICATION", "STATUS", "INVALIDATION_REASON",
               "INVALIDATION_JUSTIFICATION", "LANGUAGE", "PLACE_OF_ISSUE", "DATE_OF _ISSUE",
               "NAME_AND_ADDRESS", "DESCRIPTION_OF_GOODS", "KEYWORDS"]

    with open(csv_file, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerow(["REF1", "DE", "2024-01-01", "", "123456", "Just", "VALID", "", "", "en", "Berlin", "2024-01-01", "", "Goods", "key"])

    # Load data in read-write mode
    db = BTIDatabase(db_path, read_only=False)
    db.load_csvs(str(csv_dir))
    db.close()

    # Open two read-only engines
    engine1 = BTISearchEngine(db_path, read_only=True)
    engine2 = BTISearchEngine(db_path, read_only=True)

    try:
        # Both should be able to search
        res1 = engine1.search_by_code("1234")
        res2 = engine2.search_by_code("1234")

        assert len(res1) == 1
        assert len(res2) == 1
        assert res1[0].bti_reference == "REF1"
        assert res2[0].bti_reference == "REF1"
    finally:
        engine1.close()
        engine2.close()

def test_readonly_write_failure(tmp_path):
    """Test that writing to a read-only database fails."""
    import duckdb
    db_path = str(tmp_path / "bti_readonly_fail.duckdb")

    # Create DB
    BTIDatabase(db_path, read_only=False).close()

    # Open in read-only mode
    db_ro = BTIDatabase(db_path, read_only=True)

    try:
        with pytest.raises((duckdb.IOException, duckdb.InvalidInputException, Exception)):
            db_ro.conn.execute("CREATE TABLE test (id INT)")
    finally:
        db_ro.close()


def test_missing_readonly_database_returns_empty_results(tmp_path):
    """Missing read-only BTI databases should not crash clean environments."""
    db_path = str(tmp_path / "missing_bti.duckdb")
    engine = BTISearchEngine(db_path, read_only=True)

    try:
        assert engine.search_by_code("8501") == []
        assert engine.search_by_keywords(["motor"]) == []
        assert engine.get_by_reference("NOPE") is None
        assert engine.db.get_stats() == {
            "total_decisions": 0,
            "countries": 0,
            "unique_codes": 0,
            "valid_decisions": 0,
        }
    finally:
        engine.close()
