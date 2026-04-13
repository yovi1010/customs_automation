
import pytest
import os
import csv
from pathlib import Path
from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_search import BTISearchEngine

class TestBTILogic:
    
    @pytest.fixture
    def bti_data_dir(self, tmp_path):
        """Create a temporary directory with a sample BTI CSV file."""
        csv_dir = tmp_path / "csvs"
        csv_dir.mkdir()
        
        csv_file = csv_dir / "bti_sample.csv"
        
        # Write sample data
        headers = [
            "BTI_REFERENCE", "ISSUING_COUNTRY", "START_DATE_OF_VALIDITY", "END_DATE_OF_VALIDITY",
            "NOMENCLATURE_CODE", "CLASSIFICATION_JUSTIFICATION", "STATUS", "INVALIDATION_REASON",
            "INVALIDATION_JUSTIFICATION", "LANGUAGE", "PLACE_OF_ISSUE", "DATE_OF _ISSUE",
            "NAME_AND_ADDRESS", "DESCRIPTION_OF_GOODS", "KEYWORDS"
        ]
        
        data = [
            # Exact match item
            ["DE123", "DE", "2024-01-01", "", "85171300", "Justification 1", "VALID", "", "", "de", "Berlin", "2024-01-01", "", "Smartphone", "phone"],
            # Keyword match item
            ["FR456", "FR", "2024-02-01", "", "02023050", "Justification 2", "VALID", "", "", "fr", "Paris", "2024-02-01", "", "Frozen beef", "meat"],
            # Invalid item
            ["IT789", "IT", "2010-01-01", "2021-01-01", "85171300", "Expired", "INVALID", "", "", "it", "Rome", "2010-01-01", "", "Old phone", "phone"]
        ]
        
        with open(csv_file, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            writer.writerows(data)
            
        return csv_dir

    @pytest.fixture
    def db_path(self, tmp_path):
        """Temporary DB path."""
        return str(tmp_path / "data" / "test_bti.duckdb")

    def test_database_loading(self, bti_data_dir, db_path):
        """Test creating database and loading CSV."""
        db = BTIDatabase(db_path)
        try:
            db.load_csvs(str(bti_data_dir))
            
            stats = db.get_stats()
            assert stats['total_decisions'] == 3
            assert stats['valid_decisions'] == 2 # Only VALID status
            assert stats['countries'] == 3
            assert stats['unique_codes'] == 2 # 85171300 appears twice (one valid, one invalid)
            
        finally:
            db.close()

    def test_search_engine_by_code(self, bti_data_dir, db_path):
        """Test searching by HS code."""
        # Setup DB first
        db = BTIDatabase(db_path)
        db.load_csvs(str(bti_data_dir))
        db.close()
        
        # Test Search
        engine = BTISearchEngine(db_path)
        try:
            # Search specific valid code
            results = engine.search_by_code("85171300")
            assert len(results) == 1
            assert results[0].bti_reference == "DE123"
            assert results[0].issuing_country == "DE"
            
            # Search partial code
            results = engine.search_by_code("0202")
            assert len(results) == 1
            assert results[0].bti_reference == "FR456"
            
            # Non-existent code
            results = engine.search_by_code("9999")
            assert len(results) == 0
            
        finally:
            engine.close()

    def test_search_engine_by_keywords(self, bti_data_dir, db_path):
        """Test searching by keywords."""
        # Setup DB first
        db = BTIDatabase(db_path)
        db.load_csvs(str(bti_data_dir))
        db.close()
        
        # Test Search
        engine = BTISearchEngine(db_path)
        try:
            # Keyword "phone" - should find DE123 (valid). IT789 is invalid, check default is only_valid=True
            results = engine.search_by_keywords(["phone"])
            assert len(results) == 1
            assert results[0].bti_reference == "DE123"
            
            # Keyword "meat"
            results = engine.search_by_keywords(["meat"])
            assert len(results) == 1
            assert results[0].description_of_goods == "Frozen beef"
            
            # Case insensitive
            results = engine.search_by_keywords(["SMARTPHONE"])
            assert len(results) == 1
            
            # Multiple results checks (if we had more data)
            # Check including invalid
            results = engine.search_by_keywords(["phone"], only_valid=False, min_issue_date=None)
            assert len(results) == 2 # DE123 and IT789
        finally:
            engine.close()

    def test_search_engine_date_filter(self, bti_data_dir, db_path):
        """Test searching with date filters."""
        db = BTIDatabase(db_path)
        db.load_csvs(str(bti_data_dir))
        db.close()

        engine = BTISearchEngine(db_path)
        try:
            # 1. Default filter (should be ~5 years ago, excluding 2010 item)
            results = engine.search_by_code("85171300", only_valid=False)
            assert len(results) == 1
            assert results[0].bti_reference == "DE123"

            # 2. Specific date
            results = engine.search_by_code("85171300", only_valid=False, min_issue_date="2015-01-01")
            assert len(results) == 1
            assert results[0].bti_reference == "DE123"

            # 3. None explicit (should include 2010 item)
            results = engine.search_by_code("85171300", only_valid=False, min_issue_date=None)
            assert len(results) == 2

            # Similar test for keywords
            results = engine.search_by_keywords(["phone"], only_valid=False)
            assert len(results) == 1
            assert results[0].bti_reference == "DE123"
            
            results = engine.search_by_keywords(["phone"], only_valid=False, min_issue_date=None)
            assert len(results) == 2
        finally:
            engine.close()

    def test_get_by_reference(self, bti_data_dir, db_path):
        """Test fetching a single decision by reference."""
        db = BTIDatabase(db_path)
        db.load_csvs(str(bti_data_dir))
        db.close()
        
        engine = BTISearchEngine(db_path)
        try:
            # Exists
            bti = engine.get_by_reference("FR456")
            assert bti is not None
            assert bti.issuing_country == "FR"
            
            # Does not exist
            bti = engine.get_by_reference("XX000")
            assert bti is None
            
        finally:
            engine.close()
