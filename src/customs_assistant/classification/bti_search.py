"""
BTI Search Engine
Search for relevant Binding Tariff Information decisions.
"""

import logging
from typing import List, Optional
from datetime import datetime, date, timedelta
import inspect

def _handle_default_date(func):
    sig = inspect.signature(func)
    def wrapper(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        if 'min_issue_date' not in bound.arguments:
            bound.arguments['min_issue_date'] = (date.today() - timedelta(days=5*365)).isoformat()
        return func(*bound.args, **bound.kwargs)
    return wrapper

from customs_assistant.core.models import BTIDecision
from customs_assistant.classification.bti_loader import BTIDatabase

logger = logging.getLogger(__name__)


class BTISearchEngine:
    """Search engine for BTI decisions."""
    
    def __init__(self, db_path: str = "data/bti.duckdb", read_only: bool = True):
        """
        Initialize BTI search engine.
        
        Args:
            db_path: Path to BTI DuckDB database
            read_only: Open database in read-only mode
        """
        self.db = BTIDatabase(db_path, read_only=read_only)
    
    @_handle_default_date
    def search_by_code(
        self, 
        hs_code: str, 
        limit: int = 10,
        only_valid: bool = True,
        min_issue_date: Optional[str] = None
    ) -> List[BTIDecision]:
        """
        Search BTI decisions by HS/TARIC code.
        
        Args:
            hs_code: HS or TARIC code (4-10 digits)
            limit: Maximum number of results
            only_valid: Only return valid (non-expired) decisions
        
        Returns:
            List of matching BTI decisions
        """
        # Normalize code (remove spaces, dots)
        clean_code = hs_code.replace(" ", "").replace(".", "")
        
        # Define search candidates (exact, 8-digit CN, 6-digit HS)
        candidates = [clean_code]
        if len(clean_code) > 8:
            candidates.append(clean_code[:8])
        if len(clean_code) > 6:
            candidates.append(clean_code[:6])
            
        # Ensure uniqueness while preserving order
        candidates = list(dict.fromkeys(candidates))
        
        for code in candidates:
            # Build query
            query = """
                SELECT 
                    BTI_REFERENCE,
                    ISSUING_COUNTRY,
                    NOMENCLATURE_CODE,
                    DESCRIPTION_OF_GOODS,
                    CLASSIFICATION_JUSTIFICATION,
                    KEYWORDS,
                    START_DATE_OF_VALIDITY,
                    END_DATE_OF_VALIDITY,
                    STATUS,
                    LANGUAGE,
                    PLACE_OF_ISSUE,
                    DATE_OF_ISSUE
                FROM bti
                WHERE NOMENCLATURE_CODE LIKE ?
            """
            
            if only_valid:
                query += " AND STATUS = 'VALID'"

            params = [f"{code}%"]
            if min_issue_date is not None:
                query += " AND DATE_OF_ISSUE >= ?"
                params.append(min_issue_date)
            
            query += " ORDER BY DATE_OF_ISSUE DESC LIMIT ?"
            params.append(limit)
            
            try:
                results = self.db.conn.execute(query, params).fetchall()
                
                if results:
                    logger.info(f"Found {len(results)} BTI decisions for code search: {code} (Original: {hs_code})")
                    bti_list = []
                    for row in results:
                        try:
                            bti_list.append(BTIDecision(
                                bti_reference=str(row[0]) if row[0] else "",
                                issuing_country=str(row[1]) if row[1] else "",
                                nomenclature_code=str(row[2]) if row[2] else "",
                                description_of_goods=str(row[3]) if row[3] else "",
                                classification_justification=str(row[4]) if row[4] else "",
                                keywords=str(row[5]) if row[5] else None,
                                start_date=str(row[6]) if row[6] else None,
                                end_date=str(row[7]) if row[7] else None,
                                status=str(row[8]) if row[8] else None,
                                language=str(row[9]) if row[9] else None,
                                place_of_issue=str(row[10]) if row[10] else None,
                                date_of_issue=str(row[11]) if row[11] else None
                            ))
                        except Exception as e:
                            logger.error(f"Error mapping BTI row {row}: {e}")
                    return bti_list
                    
            except Exception as e:
                logger.warning(f"Error querying BTI table: {e}")
                return []
        
        logger.info(f"No BTI decisions found for code: {hs_code} (tried {candidates})")
        return []
    
    @_handle_default_date
    def search_by_keywords(
        self, 
        keywords: List[str], 
        hs_prefix: Optional[str] = None,
        limit: int = 10,
        only_valid: bool = True,
        min_issue_date: Optional[str] = None
    ) -> List[BTIDecision]:
        """
        Search BTI decisions by keywords in description or keywords field.
        
        Args:
            keywords: List of search terms
            hs_prefix: Optional HS code prefix to narrow search
            limit: Maximum number of results
            only_valid: Only return valid decisions
        
        Returns:
            List of matching BTI decisions
        """
        if not keywords:
            return []

        # Build parameterized keyword search (prevents SQL injection)
        keyword_conditions = " AND ".join([
            "(LOWER(DESCRIPTION_OF_GOODS) LIKE ? OR LOWER(KEYWORDS) LIKE ?)"
            for _ in keywords
        ])
        
        # Build params: each keyword needs 2 params (description + keywords field)
        params = []
        for kw in keywords:
            safe_kw = f"%{kw.lower()}%"
            params.extend([safe_kw, safe_kw])
        
        query = f"""
            SELECT 
                BTI_REFERENCE,
                ISSUING_COUNTRY,
                NOMENCLATURE_CODE,
                DESCRIPTION_OF_GOODS,
                CLASSIFICATION_JUSTIFICATION,
                KEYWORDS,
                START_DATE_OF_VALIDITY,
                END_DATE_OF_VALIDITY,
                STATUS,
                LANGUAGE,
                PLACE_OF_ISSUE,
                DATE_OF_ISSUE
            FROM bti
            WHERE {keyword_conditions}
        """
        
        if hs_prefix:
            clean_prefix = hs_prefix.replace(" ", "").replace(".", "")
            query += " AND NOMENCLATURE_CODE LIKE ?"
            params.append(f"{clean_prefix}%")
        
        if only_valid:
            query += " AND STATUS = 'VALID'"

        if min_issue_date is not None:
            query += " AND DATE_OF_ISSUE >= ?"
            params.append(min_issue_date)
        
        query += " ORDER BY DATE_OF_ISSUE DESC LIMIT ?"
        params.append(limit)
        
        try:
            results = self.db.conn.execute(query, params).fetchall()
        except Exception as e:
            logger.warning(f"Error querying BTI table (might not exist): {e}")
            return []
        
        logger.info(f"Found {len(results)} BTI decisions for keywords: {keywords}")
        
        bti_list = []
        for row in results:
            try:
                bti_list.append(BTIDecision(
                    bti_reference=str(row[0]) if row[0] else "",
                    issuing_country=str(row[1]) if row[1] else "",
                    nomenclature_code=str(row[2]) if row[2] else "",
                    description_of_goods=str(row[3]) if row[3] else "",
                    classification_justification=str(row[4]) if row[4] else "",
                    keywords=str(row[5]) if row[5] else None,
                    start_date=str(row[6]) if row[6] else None,
                    end_date=str(row[7]) if row[7] else None,
                    status=str(row[8]) if row[8] else None,
                    language=str(row[9]) if row[9] else None,
                    place_of_issue=str(row[10]) if row[10] else None,
                    date_of_issue=str(row[11]) if row[11] else None
                ))
            except Exception as e:
                logger.error(f"Error mapping BTI row {row}: {e}")
        
        return bti_list
    
    def get_by_reference(self, bti_reference: str) -> Optional[BTIDecision]:
        """
        Get specific BTI decision by reference number.
        
        Args:
            bti_reference: BTI reference (e.g., "DE-BTI-2023-001234")
        
        Returns:
            BTI decision or None if not found
        """
        try:
            result = self.db.conn.execute("""
                SELECT 
                    BTI_REFERENCE,
                    ISSUING_COUNTRY,
                    NOMENCLATURE_CODE,
                    DESCRIPTION_OF_GOODS,
                    CLASSIFICATION_JUSTIFICATION,
                    KEYWORDS,
                    START_DATE_OF_VALIDITY,
                    END_DATE_OF_VALIDITY,
                    STATUS,
                    LANGUAGE,
                    PLACE_OF_ISSUE,
                    DATE_OF_ISSUE
                FROM bti
                WHERE BTI_REFERENCE = ?
            """, [bti_reference]).fetchone()
            
            if not result:
                return None
            
            try:
                return BTIDecision(
                    bti_reference=str(result[0]) if result[0] else "",
                    issuing_country=str(result[1]) if result[1] else "",
                    nomenclature_code=str(result[2]) if result[2] else "",
                    description_of_goods=str(result[3]) if result[3] else "",
                    classification_justification=str(result[4]) if result[4] else "",
                    keywords=str(result[5]) if result[5] else None,
                    start_date=str(result[6]) if result[6] else None,
                    end_date=str(result[7]) if result[7] else None,
                    status=str(result[8]) if result[8] else None,
                    language=str(result[9]) if result[9] else None,
                    place_of_issue=str(result[10]) if result[10] else None,
                    date_of_issue=str(result[11]) if result[11] else None
                )
            except Exception as e:
                logger.error(f"Error mapping BTI result {result}: {e}")
                return None
        except Exception as e:
            logger.warning(f"Error querying BTI table: {e}")
            return None

    def close(self):
        """Close the underlying database connection."""
        self.db.close()
