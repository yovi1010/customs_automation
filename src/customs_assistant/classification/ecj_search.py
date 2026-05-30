"""
ECJ (European Court of Justice) Ruling Search.
Searches for relevant customs classification rulings from EUR-Lex and CURIA.
Supports both Google (with native search) and OpenAI (with manual URL fetching).
"""

import asyncio
import json
import logging
import re

import httpx

from customs_assistant.core.config import ECJSearchMode, get_config, get_ecj_config
from customs_assistant.core.llm_providers import BaseLLMProvider, get_llm_provider
from customs_assistant.core.localization import prompt_response_instruction
from customs_assistant.core.models import ConfidenceLevel, ECJRuling, LLMProvider

# Schema for structured output
RULING_SCHEMA = {
    "type": "object",
    "properties": {
        "rulings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "case_number": {"type": "string"},
                    "title": {"type": "string"},
                    "date": {"type": "string"},
                    "taric_codes_discussed": {"type": "array", "items": {"type": "string"}},
                    "legal_principle": {"type": "string"},
                    "summary": {"type": "string"},
                    "relevance": {"type": "string"},
                    "confidence_score": {"type": "number"},
                    "gri_applied": {"type": "string"},
                    "url": {"type": "string"}
                },
                "required": ["case_number", "title", "summary", "relevance", "confidence_score"]
            }
        },
        "no_results_explanation": {"type": "string"}
    }
}

logger = logging.getLogger(__name__)


ECJ_SEARCH_PROMPT = """You are a Legal Customs Expert. Search for European Court of Justice (CJEU/ECJ) case law and Binding Tariff Information (BTI/OTI) relevant to:

TARIC Code: {taric_code}
Product: {product_description}
HS Heading: {hs_heading}

Search Criteria:
1. Direct hits for HS Heading {hs_heading} and related Chapter Notes.
2. Competing classifications (e.g., if the product is a mix, look for rulings on 'essential character' under GRI 3b).
3. Cases where the 'objective characteristics and properties' were defined for similar goods.
4. Include BTI (Binding Tariff Information) from the EBTI database if high-profile cases are absent.

Constraint: Ensure the "relevance" field explicitly mentions if the ruling supports or contradicts the user's proposed classification.

Identify the **General Rule of Interpretation (GRI)** applied (e.g., GRI 1, GRI 3b, GRI 2a).
Assign a **Confidence Score** (0.0 to 1.0):
- 0.9-1.0: Exact product match + Exact Heading match.
- 0.7-0.8: Similar product + Heading match.
- 0.4-0.6: Analogous product or different heading but relevant principle.
- <0.4: Weak relevance.

Output JSON Format is enforced by schema. Ensure all fields are filled meaningfully."""




class ECJSearchEngine:
    """
    Searches for relevant ECJ rulings.
    Supports:
    - LOCAL mode: Uses local embeddings (cheap, fast, recommended)
    - LLM mode: Google Gemini with native search grounding
    - LLM mode: OpenAI/Anthropic with web search
    """

    def __init__(self, llm_provider: BaseLLMProvider = None, mode: ECJSearchMode = None):
        """
        Initialize the ECJ search engine.

        Args:
            llm_provider: LLM provider (auto-configured from config.py if not provided)
            mode: Search mode (LOCAL or LLM). If None, uses config setting.
        """
        self._provider = llm_provider
        self._config = None
        self._mode = mode or get_config().ecj_search_mode
        self._local_searcher = None

        logger.info(f"ECJ Search Engine initialized in {self._mode.value} mode")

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
        language: str | None = None,
    ) -> list[ECJRuling]:
        """
        Search for relevant ECJ rulings.

        Args:
            taric_code: 10-digit TARIC code
            product_description: Description of the product
            max_results: Maximum number of rulings to return
            language: Preferred language for user-facing summaries.

        Returns:
            List of relevant ECJ rulings
        """
        # Route to local search if configured
        if self._mode == ECJSearchMode.LOCAL:
            return await self._search_local(taric_code, product_description, max_results)

        # Extract HS heading (first 4 digits)
        hs_heading = taric_code[:4] if taric_code else ""

        # Build search prompt
        prompt = ECJ_SEARCH_PROMPT.format(
            taric_code=self._format_taric(taric_code),
            product_description=product_description,
            hs_heading=hs_heading,
        )
        language_instruction = prompt_response_instruction(language)
        prompt = f"{prompt}\n\nLanguage instruction: {language_instruction}"

        try:
            # Use different search strategies based on provider
            if self.config.provider == LLMProvider.GOOGLE:
                return await self._search_with_google(
                    prompt,
                    hs_heading,
                    max_results,
                    language=language,
                )
            else:
                # OpenAI or Anthropic - use web search via LLM
                return await self._search_with_llm(
                    prompt,
                    hs_heading,
                    max_results,
                    language=language,
                )

        except Exception as e:
            logger.error(f"ECJ search failed: {e}")
            return []

    async def search_pre_classification(
        self,
        product_description: str,
        candidate_headings: list[str],
        max_results: int = 5,
        language: str | None = None,
    ) -> list[ECJRuling]:
        """Search ECJ precedents before the final classification LLM call.

        Args:
            product_description: User-supplied product description.
            candidate_headings: Candidate HS headings or prefixes from BTI/context retrieval.
            max_results: Maximum number of rulings to return.
            language: Preferred language for user-facing summaries.

        Returns:
            De-duplicated ECJ rulings relevant to the product and candidate headings.
        """

        headings = []
        for heading in candidate_headings:
            clean_heading = "".join(character for character in heading if character.isdigit())
            if clean_heading and clean_heading not in headings:
                headings.append(clean_heading[:4] if len(clean_heading) >= 4 else clean_heading)

        if not headings:
            return await self.search(
                taric_code="",
                product_description=product_description,
                max_results=max_results,
                language=language,
            )

        rulings: list[ECJRuling] = []
        seen: set[str] = set()
        for heading in headings[:3]:
            search_code = heading.ljust(10, "0")
            for ruling in await self.search(
                taric_code=search_code,
                product_description=product_description,
                max_results=max_results,
                language=language,
            ):
                key = ruling.case_number or ruling.title
                if key in seen:
                    continue
                rulings.append(ruling)
                seen.add(key)
                if len(rulings) >= max_results:
                    return rulings
        return rulings

    def corpus_version(self) -> str:
        """Return a compact ECJ corpus version for lineage.

        Args:
            None.

        Returns:
            Stable corpus version string for the configured ECJ search mode.
        """

        if self._mode == ECJSearchMode.LOCAL:
            return "ecj-local-index"
        config = self.config
        return f"ecj-llm:{config.provider.value}:{config.model}"

    async def _search_local(
        self,
        taric_code: str,
        product_description: str,
        max_results: int = 5,
    ) -> list[ECJRuling]:
        """
        Search using local embeddings (cost-effective).
        """
        # Lazy import to avoid loading embeddings unless needed
        if self._local_searcher is None:
            from customs_assistant.classification.ecj_local_search import ECJLocalSearch
            self._local_searcher = ECJLocalSearch()

        # Build search query from product description and TARIC code
        search_query = f"{product_description} customs classification {taric_code[:4] if taric_code else ''}"

        try:
            # Pass HS code for hybrid search boosting
            results = await self._local_searcher.search(
                search_query,
                top_k=max_results,
                hs_code=taric_code,  # Enable HS code boosting
            )

            # Convert local results to ECJRuling format
            rulings = []
            for r in results:
                ruling = ECJRuling(
                    case_number=r.get('celex', ''),
                    title=r.get('celex', ''),  # Use CELEX as title if no title
                    date=r.get('date', ''),
                    taric_codes_discussed=[taric_code[:4]] if taric_code else [],
                    legal_principle="",
                    summary=r.get('summary', '')[:500],
                    relevance=f"Similarity score: {r.get('similarity', 0):.2f}",
                    url=r.get('url', ''),
                    confidence=self._similarity_to_confidence(r.get('similarity', 0)),
                    gri_applied=None,
                )
                rulings.append(ruling)

            logger.info(f"Local ECJ search returned {len(rulings)} results")
            return rulings

        except Exception as e:
            logger.error(f"Local ECJ search failed: {e}")
            return []

    def _similarity_to_confidence(self, similarity: float) -> ConfidenceLevel:
        """Convert similarity score to confidence level."""
        if similarity >= 0.5:
            return ConfidenceLevel.HIGH
        elif similarity >= 0.35:
            return ConfidenceLevel.MEDIUM
        else:
            return ConfidenceLevel.LOW

    async def _search_with_google(
        self,
        prompt: str,
        hs_heading: str,
        max_results: int,
        language: str | None = None,
    ) -> list[ECJRuling]:
        """
        Search using Google Gemini.
        Strategy: Try Search Grounding first. If Rate Limited (429), fall back to standard text generation.
        """
        # Check if provider is Google
        if self.config.provider != LLMProvider.GOOGLE:
            logger.error("Google provider required for native search")
            return []

        try:
            from google.genai import types
            # Ensure client exists
            if not hasattr(self.provider, "client"):
                 logger.error("Provider missing client attribute")
                 return []
            client = self.provider.client
        except ImportError:
            logger.error("google-genai SDK not installed")
            return []

        model_name = self.config.model
        language_instruction = prompt_response_instruction(language)

        # Configuration WITH Search
        tools_search = [types.Tool(google_search=types.GoogleSearch())]
        config_search = types.GenerateContentConfig(
            temperature=0.1,
            max_output_tokens=4096,
            tools=tools_search,
            response_mime_type="application/json",
            response_schema=RULING_SCHEMA,
            system_instruction=(
                "You are a legal research assistant specializing in EU customs law. "
                f"{language_instruction}"
            ),
        )

        # Configuration WITHOUT Search (Standard LLM)
        config_standard = types.GenerateContentConfig(
            temperature=0.2, # Slightly higher for internal knowledge reasoning
            max_output_tokens=4096,
            # NO TOOLS HERE
            response_mime_type="application/json",
            response_schema=RULING_SCHEMA,
            system_instruction=(
                "You are a legal research assistant. Use your internal knowledge "
                f"of ECJ case law. {language_instruction}"
            ),
        )

        # --- Attempt 1: Try with Search Grounding (with exponential backoff for 429) ---
        max_retries = 3
        base_delay = 1.0  # seconds

        for attempt in range(max_retries):
            try:
                logger.info(f"Attempting Gemini Search Grounding (attempt {attempt + 1}/{max_retries})...")
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=config_search
                )
                # If successful, parse and return
                if response and hasattr(response, 'text'):
                    return await self._parse_structured_response(response.text)
                break  # Exit retry loop if we got a response (even if empty)

            except Exception as e:
                error_str = str(e)
                if "429" in error_str or "RESOURCE_EXHAUSTED" in error_str:
                    if attempt < max_retries - 1:
                        delay = base_delay * (2 ** attempt)  # 1s, 2s, 4s
                        logger.warning(f"⚠️ Search Grounding rate limited (429). Retrying in {delay}s... (attempt {attempt + 1}/{max_retries})")
                        await asyncio.sleep(delay)
                        continue
                    else:
                        logger.warning("⚠️ Search Grounding Quota Exceeded after all retries. Switching to Standard Generation mode.")
                else:
                    # If it's a different error (like Auth), we might still want to try standard,
                    # but let's log specifically.
                    logger.error(f"Search Grounding failed with error: {e}")
                break  # Don't retry for non-429 errors

        # --- Attempt 2: Fallback to Standard Generation (Internal Knowledge) ---
        # We reach here if the try block failed or raised an exception
        try:
            logger.info("Falling back to internal knowledge (Standard LLM generation)...")

            # Slightly modify prompt to acknowledge no search
            fallback_prompt = prompt + "\n\n(Note: access to live search is unavailable. Please rely on your training data regarding ECJ case law.)"

            response = client.models.generate_content(
                model=model_name,
                contents=fallback_prompt,
                config=config_standard
            )

            if response and hasattr(response, 'text'):
                return await self._parse_structured_response(response.text)

        except Exception as e:
            logger.error(f"Standard generation also failed: {e}")

        return []

    async def _check_url_liveness(self, url: str) -> bool:
        """Verify if a URL is accessible using a HEAD request."""
        if not url or not url.startswith("http"):
            return False
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                response = await client.head(url, follow_redirects=True)
                return response.status_code < 400
        except Exception:
            return False

    async def _parse_structured_response(self, json_str: str) -> list[ECJRuling]:
        """Parse the guaranteed JSON from the API and validate URLs."""
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse JSON response: {e}")
            logger.error(f"Raw response start: {json_str[:500]}")
            return []

        try:
            rulings_data = data.get("rulings", [])

            rulings = []
            for r in rulings_data:
                url = r.get("url", "")

                # Validation check
                is_live = True
                if url:
                    is_live = await self._check_url_liveness(url)
                    if not is_live:
                         r["relevance"] += " [Warning: URL validity check failed]"

                ruling = ECJRuling(
                    case_number=r.get("case_number", "Unknown"),
                    title=r.get("title", ""),
                    date=r.get("date"),
                    taric_codes_discussed=r.get("taric_codes_discussed", []),
                    summary=r.get("summary", ""),
                    relevance=r.get("relevance", ""),
                    legal_principle=f"{r.get('legal_principle', '')} (GRI: {r.get('gri_applied', 'N/A')})",
                    url=url if is_live else None,
                    confidence_score=float(r.get("confidence_score", 0.0))
                )
                rulings.append(ruling)
            return rulings

        except Exception as e:
            logger.error(f"Schema validation/parsing failed: {e}")
            return []

    async def _search_with_llm(
        self,
        prompt: str,
        hs_heading: str,
        max_results: int,
        language: str | None = None,
    ) -> list[ECJRuling]:
        """
        Search using OpenAI/Anthropic with web search instruction.
        The LLM will use its knowledge and reasoning to find relevant cases.
        """

        # Enhanced prompt that guides the LLM to search its knowledge
        search_prompt = f"""{prompt}

Please search for and identify relevant ECJ/CJEU rulings by:
1. Using your knowledge of EU customs classification case law
2. Focusing on cases involving HS heading {hs_heading}
3. Looking for cases about similar products: {prompt.split('Product:')[1].split('HS Heading:')[0].strip() if 'Product:' in prompt else ''}

If you don't have specific case information, provide general guidance on:
- Common classification principles for this product category
- Relevant GIR (General Interpretative Rules) that apply
- Key factors customs authorities consider

        Return your findings in JSON format as specified."""
        language_instruction = prompt_response_instruction(language)
        search_prompt = f"{search_prompt}\n\nLanguage instruction: {language_instruction}"

        # Prepare tools if supported by provider
        tools = None
        if self.config.provider == LLMProvider.OPENAI:
            # Enable native web search for OpenAI models if available
            # (e.g. gpt-5-mini, gpt-4o-search)
            tools = [{"type": "web_search"}]

        response_text = await self.provider.generate(
            prompt=search_prompt,
            system=(
                "You are an expert EU customs classification legal researcher with "
                "deep knowledge of ECJ case law, tariff classification principles, "
                f"and the Combined Nomenclature. {language_instruction}"
            ),
            temperature=0.2,
            json_mode=True, # Force JSON even in fallback
            tools=tools,
        )

        # Legacy parser handles unstructured but JSON-containing strings better
        return self._parse_response(response_text, [])[:max_results]

    def _format_taric(self, code: str) -> str:
        """Format TARIC code as XXXX.XX.XX.XX."""
        code = code.replace(".", "").replace(" ", "").ljust(10, "0")[:10]
        return f"{code[:4]}.{code[4:6]}.{code[6:8]}.{code[8:10]}"

    def _parse_response(self, response: str, sources: list[dict]) -> list[ECJRuling]:
        """Legacy parser for non-structured responses (OpenAI/Anthropic)."""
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
                return []

        try:
            data = json.loads(json_str)
            rulings_data = data.get("rulings", [])
        except json.JSONDecodeError:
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
                legal_principle=r.get("legal_principle"),
                url=r.get("url"),
                # Default low confidence for regex scraped results
                confidence_score=0.5
            )
            rulings.append(ruling)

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

        # Build a synthetic search using the main search method
        prompt = ECJ_SEARCH_PROMPT.format(
            taric_code="",
            product_description=keyword_str,
            hs_heading="",
        )

        try:
            if self.config.provider == LLMProvider.GOOGLE:
                rulings = await self._search_with_google(prompt, "", max_results)
            else:
                rulings = await self._search_with_llm(prompt, "", max_results)
            return rulings[:max_results]
        except Exception as e:
            logger.error(f"ECJ keyword search failed: {e}")
            return []

    def close(self, *, log: bool = True) -> None:
        """Close resources.

        Args:
            log: Whether to emit cleanup log messages.

        Returns:
            None.

        Raises:
            None.
        """
        if hasattr(self, '_http_client') and self._http_client:
            self._http_client.close()
            if log:
                logger.info("ECJSearchEngine: httpx client closed")

    def __del__(self):
        """Destructor to ensure cleanup."""
        self.close(log=False)
