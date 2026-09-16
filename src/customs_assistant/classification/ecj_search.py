"""
ECJ (European Court of Justice) Ruling Search.
Searches for relevant customs classification rulings from EUR-Lex and CURIA.
Supports both Google (with native search) and OpenAI (with manual URL fetching).
"""

import asyncio
import json
import logging
import re
from dataclasses import dataclass

import httpx

from customs_assistant.core.config import ECJSearchMode, get_config, get_ecj_config
from customs_assistant.core.llm_providers import BaseLLMProvider, get_llm_provider
from customs_assistant.core.localization import prompt_response_instruction
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import ECJRuling, LLMProvider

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

DEFAULT_ECJ_MIN_CONFIDENCE_SCORE = 0.8

OFFICIAL_EUR_LEX_URL_TEMPLATE = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}"

CUSTOMS_CLASSIFICATION_SIGNALS = (
    "customs classification",
    "tariff classification",
    "classification of goods",
    "classification under",
    "combined nomenclature",
    "cn code",
    "hs code",
    "taric code",
    "tariff heading",
    "tariff subheading",
    "objective characteristics",
    "objective properties",
    "general rules for the interpretation",
    "general interpretative rules",
    "gri",
    "gir",
    "regulation (eec) no 2658/87",
)

GENERIC_PRODUCT_TERMS = {
    "about",
    "also",
    "and",
    "article",
    "articles",
    "classification",
    "code",
    "codes",
    "combined",
    "customs",
    "described",
    "description",
    "for",
    "from",
    "goods",
    "heading",
    "import",
    "item",
    "made",
    "nomenclature",
    "product",
    "products",
    "taric",
    "tariff",
    "that",
    "the",
    "their",
    "under",
    "used",
    "with",
}


@dataclass(frozen=True)
class ECJRelevanceAssessment:
    """Deterministic display assessment for one ECJ candidate."""

    passed: bool
    semantic_score: float
    heading_match: bool
    classification_issue_match: bool
    product_overlap_score: float
    relevance_score: float
    relevance_reason: str
    detected_headings: list[str]
    matched_headings: list[str]


ECJ_SEARCH_PROMPT = """You are a Legal Customs Expert. Search for European Court of Justice (CJEU/ECJ) case law relevant to:

TARIC Code: {taric_code}
Product: {product_description}
HS Heading: {hs_heading}

Search Criteria:
1. Direct hits for HS Heading {hs_heading} and related Chapter Notes.
2. Competing classifications (e.g., if the product is a mix, look for rulings on 'essential character' under GRI 3b).
3. Cases where the 'objective characteristics and properties' were defined for similar goods.
4. Only include official ECJ/CJEU case law that can be resolved to a CELEX document.

Constraint: Ensure the "relevance" field explicitly mentions if the ruling supports or contradicts the user's proposed classification.

Identify the **General Rule of Interpretation (GRI)** applied (e.g., GRI 1, GRI 3b, GRI 2a).
Assign a **Confidence Score** (0.0 to 1.0):
- 0.9-1.0: Exact product match + Exact Heading match.
- 0.7-0.8: Similar product + Heading match.
- 0.4-0.6: Analogous product or different heading but relevant principle.
- <0.4: Weak relevance.

Only include rulings suitable for display as a legal precedent. Omit weak analogies with a confidence score below 0.8.

Output JSON Format is enforced by schema. Ensure all fields are filled meaningfully."""




class ECJSearchEngine:
    """
    Searches for relevant ECJ rulings.
    Supports:
    - LOCAL mode: Uses local embeddings (cheap, fast, recommended)
    - LLM mode: Google Gemini with native search grounding
    - LLM mode: OpenAI/Anthropic with web search
    """

    def __init__(
        self,
        llm_provider: BaseLLMProvider = None,
        mode: ECJSearchMode = None,
        min_confidence_score: float | None = None,
    ):
        """
        Initialize the ECJ search engine.

        Args:
            llm_provider: LLM provider (auto-configured from config.py if not provided)
            mode: Search mode (LOCAL or LLM). If None, uses config setting.
            min_confidence_score: Optional display threshold for ECJ relevance scores.
        """
        active_config = get_config()
        self._provider = llm_provider
        self._config = None
        self._mode = mode or active_config.ecj_search_mode
        configured_threshold = getattr(
            active_config,
            "ecj_min_confidence_score",
            DEFAULT_ECJ_MIN_CONFIDENCE_SCORE,
        )
        self._min_confidence_score = self._coerce_min_confidence(
            min_confidence_score if min_confidence_score is not None else configured_threshold
        )
        self._local_searcher = None
        self.embedding_not_checked = False

        logger.info(
            "ECJ Search Engine initialized in %s mode with display threshold %.2f",
            self._mode.value,
            self._min_confidence_score,
        )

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
        competing_headings: list[str] | None = None,
    ) -> list[ECJRuling]:
        """
        Search for relevant ECJ rulings.

        Args:
            taric_code: 10-digit TARIC code
            product_description: Description of the product
            max_results: Maximum number of rulings to return
            language: Preferred language for user-facing summaries.
            competing_headings: Explicit alternative four-digit headings that
                may make an ECJ case displayable even when it is not the final
                heading.

        Returns:
            List of relevant ECJ rulings
        """
        # Route to local search if configured
        if self._mode == ECJSearchMode.LOCAL:
            return await self._search_local(
                taric_code,
                product_description,
                max_results,
                competing_headings=competing_headings,
            )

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
                rulings = await self._search_with_google(
                    prompt,
                    hs_heading,
                    max_results,
                    language=language,
                )
            else:
                # OpenAI or Anthropic - use web search via LLM
                rulings = await self._search_with_llm(
                    prompt,
                    hs_heading,
                    max_results,
                    language=language,
                )
            return await self._resolve_and_gate_official_rulings(
                rulings,
                taric_code=taric_code,
                product_description=product_description,
                max_results=max_results,
                competing_headings=competing_headings,
            )

        except Exception as e:
            log_safe_event(logger, logging.ERROR, "ecj.search_failed", error=e)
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
                competing_headings=headings,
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
                competing_headings=headings,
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

    def filter_display_rulings(self, rulings: list[ECJRuling]) -> list[ECJRuling]:
        """Return rulings that meet deterministic ECJ display requirements.

        Args:
            rulings: ECJ rulings from local or LLM-backed search.

        Returns:
            Rulings with a deterministic ``relevance_score`` greater than or
            equal to the configured minimum score and all required gates set.

        Raises:
            None.
        """

        filtered: list[ECJRuling] = []
        for ruling in rulings:
            score = self._normalise_score(ruling.relevance_score)
            gates_pass = (
                ruling.heading_match
                and ruling.classification_issue_match
                and ruling.product_overlap_score > 0.0
                and ruling.official_source_verified
            )
            if gates_pass and score >= self._min_confidence_score:
                filtered.append(ruling)
                continue
            logger.info(
                "Suppressing ECJ ruling %s below deterministic display threshold %.2f "
                "(score %.2f, gates=%s)",
                ruling.case_number or ruling.title,
                self._min_confidence_score,
                score,
                gates_pass,
            )
        return filtered

    def _assess_relevance(
        self,
        *,
        taric_code: str,
        product_description: str,
        candidate_text: str,
        semantic_score: float,
        detected_headings: list[str],
        classification_signals: list[str],
        competing_headings: list[str] | None = None,
    ) -> ECJRelevanceAssessment:
        """Apply deterministic ECJ relevance gates.

        Args:
            taric_code: Final or candidate TARIC code being evaluated.
            product_description: User item description.
            candidate_text: Official ECJ title, summary, snippets, or full text.
            semantic_score: Candidate retrieval similarity.
            detected_headings: Headings extracted from official ECJ metadata/text.
            classification_signals: Classification issue terms found in ECJ text.
            competing_headings: Explicit alternative headings from the classifier.

        Returns:
            Deterministic relevance assessment for display eligibility.

        Raises:
            None.
        """

        allowed_headings = self._allowed_headings(taric_code, competing_headings)
        normalised_headings = self._normalise_headings(detected_headings)
        matched_headings = [
            heading for heading in normalised_headings if heading in allowed_headings
        ]
        heading_match = bool(matched_headings)
        classification_issue_match = self._classification_issue_detected(
            candidate_text,
            classification_signals,
        )
        product_overlap_score, overlap_terms = self._product_overlap_score(
            product_description,
            candidate_text,
        )

        passed = heading_match and classification_issue_match and product_overlap_score > 0.0
        if passed:
            relevance_score = min(
                1.0,
                0.5
                + 0.25
                + (0.15 * product_overlap_score)
                + (0.10 * self._normalise_score(semantic_score)),
            )
            reason_parts = [
                f"heading match {', '.join(matched_headings)}",
                "official text discusses customs classification",
                f"product overlap: {', '.join(overlap_terms[:5])}",
            ]
            relevance_reason = "; ".join(reason_parts)
        else:
            relevance_score = min(
                0.79,
                (0.35 if heading_match else 0.0)
                + (0.25 if classification_issue_match else 0.0)
                + (0.15 * product_overlap_score)
                + (0.04 * self._normalise_score(semantic_score)),
            )
            missing: list[str] = []
            if not normalised_headings:
                missing.append("no heading evidence")
            elif not heading_match:
                missing.append(
                    "heading mismatch "
                    f"(detected {', '.join(normalised_headings)}; expected {', '.join(allowed_headings)})"
                )
            if not classification_issue_match:
                missing.append("no customs classification issue")
            if product_overlap_score <= 0.0:
                missing.append("no meaningful product overlap")
            relevance_reason = "; ".join(missing) or "deterministic relevance gate failed"

        return ECJRelevanceAssessment(
            passed=passed,
            semantic_score=self._normalise_score(semantic_score),
            heading_match=heading_match,
            classification_issue_match=classification_issue_match,
            product_overlap_score=product_overlap_score,
            relevance_score=relevance_score,
            relevance_reason=relevance_reason,
            detected_headings=normalised_headings,
            matched_headings=matched_headings,
        )

    async def _resolve_and_gate_official_rulings(
        self,
        rulings: list[ECJRuling],
        *,
        taric_code: str,
        product_description: str,
        max_results: int,
        competing_headings: list[str] | None = None,
    ) -> list[ECJRuling]:
        """Resolve LLM-discovered cases to CELEX and apply deterministic gates.

        Args:
            rulings: LLM-discovered ECJ candidates.
            taric_code: Final or candidate TARIC code.
            product_description: User item description.
            max_results: Maximum displayable rulings to return.
            competing_headings: Explicit classifier alternatives.

        Returns:
            Official-source ECJ rulings that pass deterministic relevance gates.

        Raises:
            None.
        """

        gated: list[ECJRuling] = []
        for ruling in rulings:
            celex = self._celex_from_ruling(ruling)
            if not celex:
                logger.info(
                    "Suppressing LLM-discovered ECJ %s without official CELEX resolution",
                    ruling.case_number or ruling.title,
                )
                continue

            official_text = await self._fetch_official_text_by_celex(celex)
            if not official_text:
                logger.info("Suppressing ECJ %s because official text could not be fetched", celex)
                continue

            candidate_text = "\n".join(
                value for value in (ruling.title, ruling.summary, official_text[:8000]) if value
            )
            detected_headings = self._normalise_headings(
                ruling.detected_headings
                or ruling.taric_codes_discussed
                or self._extract_tariff_headings(candidate_text)
            )
            assessment = self._assess_relevance(
                taric_code=taric_code,
                product_description=product_description,
                candidate_text=candidate_text,
                semantic_score=ruling.semantic_score or ruling.confidence_score,
                detected_headings=detected_headings,
                classification_signals=self._classification_signals(candidate_text),
                competing_headings=competing_headings,
            )
            if not assessment.passed or assessment.relevance_score < self._min_confidence_score:
                logger.info(
                    "Suppressing ECJ %s after official-text gate: %s",
                    celex,
                    assessment.relevance_reason,
                )
                continue

            gated.append(
                ruling.model_copy(
                    update={
                        "case_number": celex,
                        "url": self._official_url_for_celex(celex),
                        "taric_codes_discussed": assessment.matched_headings,
                        "confidence_score": assessment.relevance_score,
                        "semantic_score": assessment.semantic_score,
                        "heading_match": assessment.heading_match,
                        "classification_issue_match": assessment.classification_issue_match,
                        "product_overlap_score": assessment.product_overlap_score,
                        "relevance_score": assessment.relevance_score,
                        "relevance": assessment.relevance_reason,
                        "relevance_reason": assessment.relevance_reason,
                        "detected_headings": assessment.detected_headings,
                        "official_source_verified": True,
                    }
                )
            )
            if len(gated) >= max_results:
                break

        return gated

    async def _fetch_official_text_by_celex(self, celex: str) -> str | None:
        """Fetch official EUR-Lex text for a CELEX document.

        Args:
            celex: CELEX identifier.

        Returns:
            Extracted official text when available, otherwise None.

        Raises:
            None.
        """

        url = self._official_url_for_celex(celex)
        if not url:
            return None
        try:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                response = await client.get(url)
            if response.status_code >= 400:
                return None
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(response.text, "html.parser")
            for element in soup(["script", "style", "nav", "header", "footer"]):
                element.decompose()
            return re.sub(r"\s+", " ", soup.get_text(separator=" ", strip=True))
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "ecj.official_text_fetch_failed",
                content=celex,
                error=exc,
            )
            return None

    @classmethod
    def _candidate_text(cls, row: dict[str, object]) -> str:
        """Build the text used for deterministic ECJ relevance checks.

        Args:
            row: Local ECJ index search result.

        Returns:
            Concatenated title, summary, snippets, and metadata text.

        Raises:
            None.
        """

        snippets = cls._string_list(row.get("heading_context_snippets"))
        fields = [
            str(row.get("title", "") or ""),
            str(row.get("summary", "") or ""),
            *snippets,
        ]
        return "\n".join(field for field in fields if field)

    @staticmethod
    def _string_list(value: object) -> list[str]:
        """Return a list of non-empty strings.

        Args:
            value: Raw value from model or local index metadata.

        Returns:
            Normalized list of strings.

        Raises:
            None.
        """

        if isinstance(value, list | tuple | set):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        return []

    @classmethod
    def _allowed_headings(
        cls,
        taric_code: str,
        competing_headings: list[str] | None = None,
    ) -> list[str]:
        """Normalize target and explicitly competing headings.

        Args:
            taric_code: Final or candidate TARIC code.
            competing_headings: Classifier alternative headings.

        Returns:
            Unique allowed four-digit headings.

        Raises:
            None.
        """

        headings = cls._normalise_headings([taric_code, *(competing_headings or [])])
        if not taric_code:
            return headings
        final_heading = cls._normalise_headings([taric_code])
        return [*final_heading, *(heading for heading in headings if heading not in final_heading)]

    @staticmethod
    def _normalise_headings(value: object) -> list[str]:
        """Normalize heading-like values to unique four-digit strings.

        Args:
            value: String or iterable containing HS/CN/TARIC code-like values.

        Returns:
            Unique four-digit headings.

        Raises:
            None.
        """

        raw_values: list[object]
        if isinstance(value, list | tuple | set):
            raw_values = list(value)
        else:
            raw_values = [value]

        headings: list[str] = []
        seen: set[str] = set()
        for raw in raw_values:
            clean = re.sub(r"\D", "", str(raw or ""))
            if len(clean) < 4:
                continue
            heading = clean[:4]
            if heading in seen:
                continue
            headings.append(heading)
            seen.add(heading)
        return headings

    @staticmethod
    def _classification_signals(text: str) -> list[str]:
        """Extract deterministic customs classification terms from text.

        Args:
            text: ECJ text to inspect.

        Returns:
            Matched customs classification terms.

        Raises:
            None.
        """

        lowered = text.lower()
        return [term for term in CUSTOMS_CLASSIFICATION_SIGNALS if term in lowered]

    @classmethod
    def _classification_issue_detected(
        cls,
        candidate_text: str,
        classification_signals: list[str],
    ) -> bool:
        """Determine whether a case discusses customs classification.

        Args:
            candidate_text: ECJ title, summary, snippets, or official text.
            classification_signals: Pre-extracted classification signal terms.

        Returns:
            True when classification issue evidence is present.

        Raises:
            None.
        """

        lowered = candidate_text.lower()
        signals = {
            signal.lower()
            for signal in classification_signals
            if signal.lower() in CUSTOMS_CLASSIFICATION_SIGNALS
        }
        signals.update(cls._classification_signals(candidate_text))
        if signals:
            return True
        return "classification" in {signal.lower() for signal in classification_signals} and any(
            cue in lowered
            for cue in (
                "customs",
                "tariff",
                "combined nomenclature",
                "cn heading",
                "hs heading",
                "taric",
            )
        )

    @staticmethod
    def _product_terms(text: str) -> set[str]:
        """Extract meaningful product terms for overlap checks.

        Args:
            text: User product description or ECJ case context.

        Returns:
            Normalized product tokens with generic legal terms removed.

        Raises:
            None.
        """

        terms: set[str] = set()
        for token in re.findall(r"[a-zA-Z][a-zA-Z0-9-]{2,}", text.lower()):
            normalized = token.strip("-")
            if normalized.endswith("s") and len(normalized) > 4:
                normalized = normalized[:-1]
            if normalized in GENERIC_PRODUCT_TERMS:
                continue
            terms.add(normalized)
        return terms

    @classmethod
    def _product_overlap_score(cls, product_description: str, candidate_text: str) -> tuple[float, list[str]]:
        """Score overlap between user product terms and ECJ context.

        Args:
            product_description: User item description.
            candidate_text: ECJ title, summary, snippets, or official text.

        Returns:
            Tuple of score and overlapping terms.

        Raises:
            None.
        """

        product_terms = cls._product_terms(product_description)
        if not product_terms:
            return 0.0, []
        candidate_terms = cls._product_terms(candidate_text)
        overlap = sorted(product_terms & candidate_terms)
        denominator = max(1, min(len(product_terms), 5))
        return min(1.0, len(overlap) / denominator), overlap

    @staticmethod
    def _extract_tariff_headings(text: str) -> list[str]:
        """Extract four-digit headings using the local index parser.

        Args:
            text: ECJ text to inspect.

        Returns:
            Detected four-digit headings.

        Raises:
            None.
        """

        from customs_assistant.classification.ecj_local_search import ECJLocalSearch

        return ECJLocalSearch.extract_tariff_headings(text)

    @classmethod
    def _celex_from_ruling(cls, ruling: ECJRuling) -> str | None:
        """Resolve a CELEX identifier from an ECJ ruling candidate.

        Args:
            ruling: Parsed ECJ candidate.

        Returns:
            CELEX identifier when present, otherwise None.

        Raises:
            None.
        """

        values = [ruling.case_number, ruling.url or "", ruling.title]
        for value in values:
            match = re.search(r"\b(6\d{4}[A-Z]{2}\d{4}[A-Z]?)\b", value or "", re.IGNORECASE)
            if match:
                return match.group(1).upper()
            match = re.search(r"CELEX:?(6\d{4}[A-Z]{2}\d{4}[A-Z]?)", value or "", re.IGNORECASE)
            if match:
                return match.group(1).upper()
        return None

    @staticmethod
    def _official_url_for_celex(celex: str | None) -> str | None:
        """Build the canonical EUR-Lex URL for a CELEX document.

        Args:
            celex: CELEX identifier.

        Returns:
            Official EUR-Lex URL or None.

        Raises:
            None.
        """

        clean = str(celex or "").strip().upper()
        if not re.fullmatch(r"6\d{4}[A-Z]{2}\d{4}[A-Z]?", clean):
            return None
        return OFFICIAL_EUR_LEX_URL_TEMPLATE.format(celex=clean)

    @classmethod
    def _is_official_source_verified(cls, celex: str, url: str | None) -> bool:
        """Check whether a candidate has official CELEX/EUR-Lex provenance.

        Args:
            celex: CELEX identifier.
            url: Candidate URL.

        Returns:
            True for official EUR-Lex/Cellar CELEX-backed candidates.

        Raises:
            None.
        """

        if not cls._official_url_for_celex(celex):
            return False
        lowered_url = (url or "").lower()
        return "eur-lex.europa.eu" in lowered_url or "publications.europa.eu" in lowered_url

    async def _search_local(
        self,
        taric_code: str,
        product_description: str,
        max_results: int = 5,
        *,
        competing_headings: list[str] | None = None,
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
        self.embedding_not_checked = False

        try:
            # Pass HS code for hybrid search boosting
            results = await self._local_searcher.search(
                search_query,
                top_k=max(max_results * 8, 20),
                min_similarity=0.25,
                hs_code=taric_code,  # Enable HS code boosting
            )
            self.embedding_not_checked = bool(
                getattr(self._local_searcher, "embedding_not_checked", False)
            )

            # Convert local results to ECJRuling format
            rulings: list[ECJRuling] = []
            for r in results:
                similarity = self._normalise_score(r.get("similarity", 0.0))
                text = self._candidate_text(r)
                detected_headings = self._normalise_headings(
                    r.get("detected_headings") or self._extract_tariff_headings(text)
                )
                assessment = self._assess_relevance(
                    taric_code=taric_code,
                    product_description=product_description,
                    candidate_text=text,
                    semantic_score=similarity,
                    detected_headings=detected_headings,
                    classification_signals=self._string_list(r.get("classification_signals")),
                    competing_headings=competing_headings,
                )
                if not assessment.passed or assessment.relevance_score < self._min_confidence_score:
                    logger.debug(
                        "Suppressing ECJ candidate %s: %s (score %.2f)",
                        r.get("celex") or r.get("title"),
                        assessment.relevance_reason,
                        assessment.relevance_score,
                    )
                    continue

                celex = str(r.get("celex", "") or "")
                url = str(r.get("url", "") or "") or self._official_url_for_celex(celex)
                ruling = ECJRuling(
                    case_number=celex,
                    title=str(r.get("title") or celex),
                    date=str(r.get("date", "") or ""),
                    taric_codes_discussed=assessment.matched_headings,
                    legal_principle="",
                    summary=str(r.get("summary", "") or "")[:500],
                    relevance=assessment.relevance_reason,
                    url=url,
                    confidence_score=assessment.relevance_score,
                    semantic_score=assessment.semantic_score,
                    heading_match=assessment.heading_match,
                    classification_issue_match=assessment.classification_issue_match,
                    product_overlap_score=assessment.product_overlap_score,
                    relevance_score=assessment.relevance_score,
                    relevance_reason=assessment.relevance_reason,
                    detected_headings=assessment.detected_headings,
                    official_source_verified=self._is_official_source_verified(celex, url),
                    gri_applied=None,
                )
                if not ruling.official_source_verified:
                    logger.debug("Suppressing ECJ candidate %s without official CELEX URL", celex)
                    continue
                rulings.append(ruling)
                if len(rulings) >= max_results:
                    break

            logger.info(
                "Local ECJ search returned %s display-grade result(s) from %s candidate(s)",
                len(rulings),
                len(results),
            )
            return rulings

        except Exception as e:
            self.embedding_not_checked = True
            log_safe_event(logger, logging.ERROR, "ecj.local_search_failed", error=e)
            return []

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
                    log_safe_event(
                        logger,
                        logging.ERROR,
                        "ecj.search_grounding_failed",
                        error=e,
                    )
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
            log_safe_event(logger, logging.ERROR, "ecj.standard_generation_failed", error=e)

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
            log_safe_event(
                logger,
                logging.ERROR,
                "ecj.response_parse_failed",
                content=json_str,
                error=e,
            )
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
            log_safe_event(
                logger,
                logging.ERROR,
                "ecj.response_schema_validation_failed",
                content=json_str,
                error=e,
            )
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
        return self._parse_response(response_text, [])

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
            return self.filter_display_rulings(rulings)[:max_results]
        except Exception as e:
            log_safe_event(logger, logging.ERROR, "ecj.keyword_search_failed", error=e)
            return []

    @staticmethod
    def _normalise_score(value: object) -> float:
        """Return a bounded confidence score.

        Args:
            value: Raw numeric value from search metadata or LLM output.

        Returns:
            Float clamped to the inclusive range 0.0 to 1.0.

        Raises:
            None.
        """

        try:
            score = float(value)
        except (TypeError, ValueError):
            return 0.0
        return min(max(score, 0.0), 1.0)

    @classmethod
    def _coerce_min_confidence(cls, value: object) -> float:
        """Return a safe ECJ display threshold.

        Args:
            value: Configured threshold value.

        Returns:
            Bounded threshold, defaulting to ``0.8`` when unavailable.

        Raises:
            None.
        """

        if not isinstance(value, str | int | float):
            return DEFAULT_ECJ_MIN_CONFIDENCE_SCORE
        score = cls._normalise_score(value)
        return score if score > 0.0 else DEFAULT_ECJ_MIN_CONFIDENCE_SCORE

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
