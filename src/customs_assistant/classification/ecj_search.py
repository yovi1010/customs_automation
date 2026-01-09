"""
ECJ (European Court of Justice) Ruling Search.
Searches for relevant customs classification rulings from EUR-Lex and CURIA.
"""

import logging
import re
from typing import Optional

from customs_assistant.core.models import ECJRuling, ConfidenceLevel
from customs_assistant.core.llm_providers import get_search_provider, GoogleProviderWithSearch
from customs_assistant.core.config import get_ecj_config

logger = logging.getLogger(__name__)


ECJ_SEARCH_PROMPT = """Find relevant European Court of Justice (ECJ/CJEU) rulings about customs classification for:

TARIC Code: {taric_code}
Product: {product_description}
HS Heading: {hs_heading}

Search for:
1. Cases about classification of similar products
2. Rulings interpreting this tariff heading
3. Disputes about the classification criteria for this type of goods

Key sources to check:
- EUR-Lex (https://eur-lex.europa.eu) 
- CURIA InfoCuria (https://curia.europa.eu)
- EU Binding Tariff Information (BTI) database

For each relevant ruling found, provide:
- Case number (e.g., C-123/20)
- Title/parties
- Date
- TARIC/HS codes discussed
- Brief summary (2-3 sentences)
- Why it's relevant to this classification

Respond in JSON format:
```json
{{
    "rulings": [
        {{
            "case_number": "C-XXX/YY",
            "title": "Case title",
            "date": "YYYY-MM-DD",
            "taric_codes_discussed": ["XXXX.XX.XX.XX"],
            "summary": "Brief summary of the ruling...",
            "relevance": "Why this is relevant to the query...",
            "url": "https://..."
        }}
    ]
}}
```

If no relevant rulings are found, return an empty rulings array with an explanation."""


class ECJSearchEngine:
    """
    Searches for relevant ECJ rulings using Google Search.
    Uses Gemini with Google Search grounding for real-time web access.
    """
    
    def __init__(self, search_provider: GoogleProviderWithSearch = None):
        """
        Initialize the ECJ search engine.
        
        Args:
            search_provider: Google provider with search capability
        """
        self._provider = search_provider
    
    @property
    def provider(self) -> GoogleProviderWithSearch:
        """Lazy load the search provider."""
        if self._provider is None:
            config = get_ecj_config()
            self._provider = get_search_provider(config=config)
            logger.info(f"Initialized ECJ search with {config.provider.value}/{config.model}")
        return self._provider
    
    async def search(
        self,
        taric_code: str,
        product_description: str,
        max_results: int = 5,
    ) -> list[ECJRuling]:
        """
        Search for relevant ECJ rulings.
        
        Args:
            taric_code: 10-digit TARIC code
            product_description: Description of the product
            max_results: Maximum number of rulings to return
            
        Returns:
            List of relevant ECJ rulings
        """
        # Extract HS heading (first 4 digits)
        hs_heading = taric_code[:4] if taric_code else ""
        
        # Build search prompt
        prompt = ECJ_SEARCH_PROMPT.format(
            taric_code=self._format_taric(taric_code),
            product_description=product_description,
            hs_heading=hs_heading,
        )
        
        # Search URLs to check
        urls = [
            f"https://eur-lex.europa.eu/search.html?qid=&text={hs_heading}+tariff+classification",
            "https://curia.europa.eu/juris/recherche.jsf",
        ]
        
        try:
            response_text, sources = await self.provider.generate_with_search(
                prompt=prompt,
                urls=urls,
                system="You are a legal research assistant specializing in EU customs law and ECJ rulings.",
                temperature=0.2,
            )
            
            rulings = self._parse_response(response_text, sources)
            return rulings[:max_results]
            
        except Exception as e:
            logger.error(f"ECJ search failed: {e}")
            return []
    
    def _format_taric(self, code: str) -> str:
        """Format TARIC code as XXXX.XX.XX.XX."""
        code = code.replace(".", "").replace(" ", "").ljust(10, "0")[:10]
        return f"{code[:4]}.{code[4:6]}.{code[6:8]}.{code[8:10]}"
    
    def _parse_response(self, response: str, sources: list[dict]) -> list[ECJRuling]:
        """Parse the search response into ECJRuling objects."""
        import json
        
        # Extract JSON from response
        json_match = re.search(r'```json\s*(.*?)\s*```', response, re.DOTALL)
        if json_match:
            json_str = json_match.group(1)
        else:
            # Try to find JSON object in response
            json_match = re.search(r'\{.*"rulings".*\}', response, re.DOTALL)
            if json_match:
                json_str = json_match.group(0)
            else:
                logger.warning(f"No JSON found in ECJ search response")
                return []
        
        try:
            data = json.loads(json_str)
            rulings_data = data.get("rulings", [])
        except json.JSONDecodeError:
            logger.warning(f"Failed to parse ECJ search JSON: {json_str[:200]}")
            return []
        
        rulings = []
        for r in rulings_data:
            if not isinstance(r, dict):
                continue
            
            ruling = ECJRuling(
                case_number=r.get("case_number", "Unknown"),
                title=r.get("title", ""),
                date=r.get("date"),
                taric_codes_discussed=r.get("taric_codes_discussed", []),
                summary=r.get("summary", ""),
                relevance=r.get("relevance", ""),
                url=r.get("url"),
            )
            rulings.append(ruling)
        
        # Enrich with sources from Google Search grounding
        for source in sources:
            if "eur-lex" in source.get("url", "") or "curia" in source.get("url", ""):
                # Check if we already have this source
                url = source.get("url", "")
                if not any(r.url == url for r in rulings):
                    # Add as a potential relevant source
                    rulings.append(ECJRuling(
                        case_number="See source",
                        title=source.get("title", "Related document"),
                        summary="Potentially relevant source found via search.",
                        relevance="Related to the tariff classification query.",
                        url=url,
                    ))
        
        return rulings
    
    async def search_by_keyword(
        self,
        keywords: list[str],
        max_results: int = 5,
    ) -> list[ECJRuling]:
        """
        Search ECJ rulings by keywords (alternative method).
        
        Args:
            keywords: Search keywords (e.g., ["frozen", "beef", "offal"])
            max_results: Maximum results
            
        Returns:
            List of relevant rulings
        """
        keyword_str = " ".join(keywords)
        
        prompt = f"""Search for ECJ/CJEU customs classification rulings related to: {keyword_str}

Focus on:
- Combined Nomenclature interpretation
- Tariff heading disputes
- Classification methodology

Return as JSON with "rulings" array as specified."""
        
        try:
            response_text, sources = await self.provider.generate_with_search(
                prompt=prompt,
                system="You are a legal research assistant specializing in EU customs law.",
            )
            return self._parse_response(response_text, sources)[:max_results]
        except Exception as e:
            logger.error(f"ECJ keyword search failed: {e}")
            return []
