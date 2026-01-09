"""
ECJ (European Court of Justice) Ruling Search.
Searches for relevant customs classification rulings from EUR-Lex and CURIA.
Supports both Google (with native search) and OpenAI (with manual URL fetching).
"""

import logging
import re
import httpx
from typing import Optional, List

from customs_assistant.core.models import ECJRuling, ConfidenceLevel, LLMProvider
from customs_assistant.core.llm_providers import get_llm_provider, BaseLLMProvider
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
    Searches for relevant ECJ rulings.
    Supports:
    - Google Gemini with native search grounding
    - OpenAI with manual URL fetching
    - Anthropic with manual URL fetching
    """
    
    def __init__(self, llm_provider: BaseLLMProvider = None):
        """
        Initialize the ECJ search engine.
        
        Args:
            llm_provider: LLM provider (auto-configured from config.py if not provided)
        """
        self._provider = llm_provider
        self._config = None
    
    @property
    def provider(self) -> BaseLLMProvider:
        """Lazy load the LLM provider."""
        if self._provider is None:
            self._config = get_ecj_config()
            self._provider = get_llm_provider(config=self._config)
            logger.info(f"Initialized ECJ search with {self._config.provider.value}/{self._config.model}")
        return self._provider
    
    @property
    def config(self):
        """Get the config (lazy load)."""
        if self._config is None:
            self._config = get_ecj_config()
        return self._config
    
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
        
        try:
            # Use different search strategies based on provider
            if self.config.provider == LLMProvider.GOOGLE:
                return await self._search_with_google(prompt, hs_heading, max_results)
            else:
                # OpenAI or Anthropic - use manual URL fetching
                return await self._search_with_manual_fetch(prompt, hs_heading, max_results)
            
        except Exception as e:
            logger.error(f"ECJ search failed: {e}")
            return []
    
    async def _search_with_google(
        self, 
        prompt: str, 
        hs_heading: str, 
        max_results: int
    ) -> List[ECJRuling]:
        """Search using Google Gemini with native search grounding."""
        from customs_assistant.core.llm_providers import GoogleProviderWithSearch
        
        if not isinstance(self.provider, GoogleProviderWithSearch):
            logger.error("Google provider required for native search")
            return []
        
        urls = [
            f"https://eur-lex.europa.eu/search.html?qid=&text={hs_heading}+tariff+classification",
            "https://curia.europa.eu/juris/recherche.jsf",
        ]
        
        response_text, sources = await self.provider.generate_with_search(
            prompt=prompt,
            urls=urls,
            system="You are a legal research assistant specializing in EU customs law and ECJ rulings.",
            temperature=0.2,
        )
        
        return self._parse_response(response_text, sources)[:max_results]
    
    async def _search_with_manual_fetch(
        self, 
        prompt: str, 
        hs_heading: str, 
        max_results: int
    ) -> List[ECJRuling]:
        """Search using OpenAI/Anthropic with manual URL content fetching."""
        
        # Fetch content from key EUR-Lex and CURIA pages
        search_urls = [
            f"https://eur-lex.europa.eu/search.html?qid=&text={hs_heading}+tariff+classification",
            f"https://eur-lex.europa.eu/search.html?qid=&text={hs_heading}+customs",
        ]
        
        context_parts = []
        async with httpx.AsyncClient(timeout=10.0) as client:
            for url in search_urls:
                try:
                    response = await client.get(url)
                    if response.status_code == 200:
                        # Extract text content (simplified - could use BeautifulSoup for better parsing)
                        text = response.text[:5000]  # First 5K chars
                        context_parts.append(f"Content from {url}:\n{text}\n")
                except Exception as e:
                    logger.warning(f"Failed to fetch {url}: {e}")
        
        # Combine prompt with fetched context
        full_prompt = f"{prompt}\n\n--- Web Search Results ---\n{''.join(context_parts)}"
        
        response_text = await self.provider.generate(
            prompt=full_prompt,
            system="You are a legal research assistant specializing in EU customs law and ECJ rulings.",
            temperature=0.2,
        )
        
        return self._parse_response(response_text, [])[:max_results]
    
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
