"""
Origin Determination Engine
Simplified version for unified customs assistant.
"""

import os
import re
import sqlite3
import logging
from typing import Optional

from customs_assistant.core.models import (
    OriginResult, HSRuleSource, ArticleSource, ConfidenceLevel
)
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.config import get_origin_config

logger = logging.getLogger(__name__)

# Default agreement name mapping
AGREEMENT_NAMES = {
    'pem_2023': 'PEM Convention (2023 Amendment)',
    'pem_original': 'PEM Convention (Original)',
    'ch_eu': 'EU-Switzerland Agreement',
    'uk_eu': 'EU-UK Trade and Cooperation Agreement',
    'eu_japan': 'EU-Japan Economic Partnership Agreement',
    'ceta': 'CETA (EU-Canada)',
}

# Agreement aliases for extraction from text
AGREEMENT_ALIASES = [
    ('pan-euro-med', 'pem_2023'), ('pem convention', 'pem_2023'), ('pem', 'pem_2023'),
    ('eu-uk', 'uk_eu'), ('uk tca', 'uk_eu'), ('united kingdom', 'uk_eu'), ('britain', 'uk_eu'),
    ('eu-canada', 'ceta'), ('canada', 'ceta'), ('ceta', 'ceta'),
    ('eu-japan', 'eu_japan'), ('japan', 'eu_japan'), ('jefta', 'eu_japan'),
    ('switzerland', 'ch_eu'), ('swiss', 'ch_eu'),
]


class OriginEngine:
    """
    Engine for origin determination queries.
    Uses RAG with SQLite (rules) + ChromaDB (articles) + LLM.
    """
    
    def __init__(
        self,
        db_path: str = None,
        chroma_path: str = None,
    ):
        """
        Initialize the origin engine.
        
        Args:
            db_path: Path to SQLite database with origin rules
            chroma_path: Path to ChromaDB for article embeddings
        """
        self.db_path = db_path or os.environ.get('ORIGIN_DB', 'origin.db')
        self.chroma_path = chroma_path or './chroma_db'
        self._db = None
        self._chroma = None
        self._collection = None
        config = get_origin_config()
        self.llm = get_llm_provider(config=config)
        logger.info(f"Initialized origin engine with {config.provider.value}/{config.model}")
    
    @property
    def db(self):
        """Lazy load database connection (thread-safe)."""
        if self._db is None:
            if os.path.exists(self.db_path):
                # check_same_thread=False allows use across threads
                self._db = sqlite3.connect(self.db_path, check_same_thread=False)
                logger.info(f"Connected to origin database: {self.db_path}")
            else:
                logger.warning(f"Origin database not found: {self.db_path}")
                self._db = self._create_empty_db()
        return self._db
    
    def _create_empty_db(self):
        """Create an empty in-memory database if no data exists."""
        db = sqlite3.connect(':memory:')
        db.execute('''CREATE TABLE hs_rules (
            agreement_slug TEXT, code TEXT, desc TEXT, rule TEXT,
            PRIMARY KEY (agreement_slug, code)
        )''')
        db.execute('''CREATE TABLE articles (
            id INTEGER PRIMARY KEY, agreement_slug TEXT, 
            article TEXT, subtitle TEXT, text TEXT
        )''')
        return db
    
    async def query(
        self,
        hs_code: str,
        question: str,
    ) -> OriginResult:
        """
        Query origin determination.
        
        Args:
            hs_code: HS code (4-6 digits) or full TARIC code
            question: User's question about origin
            
        Returns:
            OriginResult with determination and sources
        """
        # Normalize HS code to 4 digits (heading level)
        hs_heading = hs_code.replace('.', '')[:4] if hs_code else None
        
        # Extract agreement from question
        agreement = self._extract_agreement(question)
        
        # Query HS rules
        hs_rules = self._query_hs_rules(hs_heading, agreement)
        
        # Query relevant articles (if ChromaDB available)
        articles = await self._query_articles(question, agreement)
        
        # Build context for LLM
        context = self._build_context(hs_rules, articles)
        
        # Generate answer with LLM
        response = await self._generate_answer(
            hs_code=hs_code,
            question=question,
            agreement=agreement,
            context=context,
        )
        
        return OriginResult(
            hs_code=hs_code,
            agreement=AGREEMENT_NAMES.get(agreement, agreement) if agreement else "Multiple/Unspecified",
            qualifies_preferential=response.get('qualifies'),
            confidence=ConfidenceLevel(response.get('confidence', 'medium')),
            explanation=response.get('explanation', ''),
            applicable_rules=hs_rules,
            relevant_articles=articles,
            conditions=response.get('conditions', []),
        )
    
    def _extract_agreement(self, text: str) -> Optional[str]:
        """Extract agreement reference from text."""
        text_lower = text.lower()
        
        # Sort by length (longest first) for more specific matches
        sorted_aliases = sorted(AGREEMENT_ALIASES, key=lambda x: len(x[0]), reverse=True)
        
        for alias, slug in sorted_aliases:
            if alias in text_lower:
                return slug
        return None
    
    def _query_hs_rules(
        self,
        hs_code: str,
        agreement: str = None,
    ) -> list[HSRuleSource]:
        """Query HS rules from database."""
        if not hs_code:
            return []
        
        rules = []
        try:
            if agreement:
                cursor = self.db.execute(
                    "SELECT agreement_slug, code, desc, rule FROM hs_rules WHERE agreement_slug = ?",
                    (agreement,)
                )
            else:
                cursor = self.db.execute(
                    "SELECT agreement_slug, code, desc, rule FROM hs_rules"
                )
            
            for row in cursor:
                slug, code, desc, rule = row
                if self._code_matches(hs_code, code):
                    rules.append(HSRuleSource(
                        agreement=AGREEMENT_NAMES.get(slug, slug),
                        hs_range=code,
                        rule_text=rule,
                    ))
        except Exception as e:
            logger.error(f"Error querying HS rules: {e}")
        
        return rules[:10]  # Limit results
    
    def _code_matches(self, hs_code: str, db_code: str) -> bool:
        """Check if hs_code matches db_code (exact, prefix, or range)."""
        hs_norm = hs_code.replace('.', '')
        db_norm = re.sub(r'[^0-9\-]', '', db_code.split('(')[0])
        
        if '-' in db_norm:
            parts = db_norm.split('-')
            if len(parts) == 2 and parts[0] and parts[1]:
                start = parts[0].ljust(len(hs_norm), '0')
                end = parts[1].ljust(len(hs_norm), '9')
                return start <= hs_norm <= end
        
        return hs_norm.startswith(db_norm) or db_norm.startswith(hs_norm)
    
    async def _query_articles(
        self,
        question: str,
        agreement: str = None,
    ) -> list[ArticleSource]:
        """Query relevant articles using ChromaDB embeddings."""
        # Placeholder - implement with actual ChromaDB if available
        return []
    
    def _build_context(
        self,
        hs_rules: list[HSRuleSource],
        articles: list[ArticleSource],
    ) -> str:
        """Build context string for LLM."""
        parts = []
        
        if hs_rules:
            parts.append("## Applicable Rules of Origin\n")
            for rule in hs_rules:
                parts.append(f"**{rule.agreement}** ({rule.hs_range}):\n{rule.rule_text}\n")
        
        if articles:
            parts.append("\n## Relevant Agreement Articles\n")
            for art in articles:
                parts.append(f"**{art.agreement} - Article {art.article_number}** ({art.title}):\n{art.excerpt}\n")
        
        return "\n".join(parts) if parts else "No specific rules found in database."
    
    async def _generate_answer(
        self,
        hs_code: str,
        question: str,
        agreement: str,
        context: str,
    ) -> dict:
        """Generate answer using LLM."""
        
        prompt = f"""Answer this question about preferential origin determination.

## Question
{question}

## HS Code
{hs_code}

## Agreement
{AGREEMENT_NAMES.get(agreement, agreement) if agreement else "Not specified - consider all relevant agreements"}

## Rules and Articles
{context}

## Instructions
Based on the rules above, determine:
1. Does the product qualify for preferential origin treatment?
2. What specific conditions must be met?
3. What is your confidence level (high/medium/low)?

Respond in JSON:
```json
{{
    "qualifies": true/false/null,
    "confidence": "high|medium|low",
    "explanation": "Detailed explanation of origin determination...",
    "conditions": ["List of conditions to meet"]
}}
```

If you cannot determine eligibility from the available information, set qualifies to null and explain what additional information is needed."""

        response = await self.llm.generate(
            prompt=prompt,
            system="You are an EU customs origin specialist. Determine preferential origin eligibility based on rules of origin.",
            temperature=0.1,
        )
        
        # Parse JSON response
        import json
        json_match = re.search(r'```json\s*(.*?)\s*```', response, re.DOTALL)
        if json_match:
            try:
                return json.loads(json_match.group(1))
            except json.JSONDecodeError:
                pass
        
        return {
            'qualifies': None,
            'confidence': 'low',
            'explanation': response,
            'conditions': [],
        }
