"""
ECJ Local Search - SPARQL-based ECJ ruling search with OpenAI embeddings.

This module provides a cost-effective alternative to LLM-based web search
by building a local vector index of ECJ customs rulings.

Usage:
    # Build/update the index (one-time or periodic)
    python -m customs_assistant.classification.ecj_local_search --build

    # Search for relevant rulings
    from customs_assistant.classification.ecj_local_search import ECJLocalSearch
    searcher = ECJLocalSearch()
    results = await searcher.search("frozen beef cuts for retail sale", top_k=5)
"""

import asyncio
import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from bs4 import BeautifulSoup

from customs_assistant.core.embedding_providers import (
    DisabledEmbeddingProvider,
    EmbeddingProviderError,
    get_embedding_provider,
)
from customs_assistant.core.log_safety import log_safe_event

logger = logging.getLogger(__name__)

# SPARQL endpoint for EUR-Lex/Cellar
SPARQL_ENDPOINT = "https://publications.europa.eu/webapi/rdf/sparql"

# Subject matter codes for customs-related cases
CUSTOMS_SUBJECTS = [
    "http://publications.europa.eu/resource/authority/subject-matter/TDC",   # Common Customs Tariff
    "http://publications.europa.eu/resource/authority/subject-matter/UD",    # Customs Union
    "http://publications.europa.eu/resource/authority/subject-matter/LCM",   # Free movement of goods
]

# Default data directory
DEFAULT_DATA_DIR = Path(__file__).parent.parent / "data" / "ecj_index"

CLASSIFICATION_SIGNAL_TERMS = (
    "classification",
    "tariff classification",
    "customs classification",
    "combined nomenclature",
    "tariff heading",
    "heading",
    "subheading",
    "objective characteristics",
    "objective properties",
    "general rules for the interpretation",
    "general interpretative rules",
    "gri",
    "gir",
    "cn code",
    "hs code",
    "taric",
)

HEADING_CONTEXT_CUES = (
    "cn",
    "hs",
    "taric",
    "heading",
    "subheading",
    "nomenclature",
    "classification",
    "tariff",
)


@dataclass
class ECJCase:
    """Represents an ECJ case with metadata and content."""
    celex: str
    title: str
    date: str
    subject_matter: list[str]
    summary: str  # Extracted from ruling
    full_text_url: str
    embedding: list[float] | None = None
    detected_headings: list[str] = field(default_factory=list)
    classification_signals: list[str] = field(default_factory=list)
    heading_context_snippets: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        # Convert embedding to list for JSON serialization
        if d['embedding'] is not None:
            d['embedding'] = list(d['embedding'])
        return d

    @classmethod
    def from_dict(cls, d: dict) -> 'ECJCase':
        """Create an ECJ case from persisted metadata.

        Args:
            d: Raw JSON object from the local ECJ index.

        Returns:
            ECJCase with defaults for metadata absent from older indexes.

        Raises:
            TypeError: If required persisted ECJ fields are missing.
        """

        data = dict(d)
        data.setdefault("detected_headings", [])
        data.setdefault("classification_signals", [])
        data.setdefault("heading_context_snippets", [])
        return cls(**data)


class ECJLocalSearch:
    """
    Local ECJ search engine using SPARQL + OpenAI embeddings.
    
    This provides a cost-effective alternative to LLM web search:
    - One-time cost to build index: ~$0.04 (1,700 cases × 1K tokens)
    - Per-query cost: ~$0.00002 (one embedding)
    - vs LLM search: ~$0.01-0.10 per query
    """

    def __init__(
        self,
        data_dir: Path | None = None,
        openai_api_key: str | None = None,
        embedding_model: str = "text-embedding-3-small",
    ):
        """
        Initialize the ECJ local search engine.
        
        Args:
            data_dir: Directory to store the index. Defaults to data/ecj_index/
            openai_api_key: OpenAI API key. Defaults to OPENAI_API_KEY env var.
            embedding_model: OpenAI embedding model to use.
        """
        self.data_dir = Path(data_dir or DEFAULT_DATA_DIR)
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.openai_api_key = openai_api_key or os.getenv("OPENAI_API_KEY")
        self.embedding_model = embedding_model

        self._cases: list[ECJCase] = []
        self._embeddings: np.ndarray | None = None
        self._loaded = False
        self.embedding_not_checked = False

    @property
    def index_path(self) -> Path:
        return self.data_dir / "ecj_cases.json"

    @property
    def embeddings_path(self) -> Path:
        return self.data_dir / "ecj_embeddings.npy"

    @property
    def metadata_path(self) -> Path:
        return self.data_dir / "ecj_metadata.json"

    def _load_index(self):
        """Load the index from disk."""
        if self._loaded:
            return

        if not self.index_path.exists():
            logger.warning(f"No index found at {self.index_path}. Run --build first.")
            self._loaded = True
            return

        logger.info(f"Loading ECJ index from {self.data_dir}")

        # Load cases
        with open(self.index_path) as f:
            cases_data = json.load(f)
            self._cases = [ECJCase.from_dict(c) for c in cases_data]

        # Load embeddings
        if self.embeddings_path.exists():
            self._embeddings = np.load(self.embeddings_path)

            # Validate sync between embeddings and metadata
            if self._embeddings is not None and len(self._cases) != self._embeddings.shape[0]:
                logger.error(
                    f"ECJ index mismatch: {len(self._cases)} cases vs "
                    f"{self._embeddings.shape[0]} embeddings. Truncating embeddings to match."
                )
                self._embeddings = self._embeddings[:len(self._cases)]

        self._loaded = True
        logger.info(f"Loaded {len(self._cases)} cases with embeddings")

    async def search(
        self,
        query: str,
        top_k: int = 5,
        min_similarity: float = 0.3,
        hs_code: str | None = None,
        hs_code_boost: float = 0.15,
    ) -> list[dict[str, Any]]:
        """
        Search for relevant ECJ rulings using hybrid semantic + HS code matching.
        
        Args:
            query: Product description or search terms
            top_k: Number of results to return
            min_similarity: Minimum cosine similarity threshold
            hs_code: Optional HS/TARIC code to boost matching cases (e.g., "8471300000")
            hs_code_boost: Similarity boost for cases mentioning matching HS code prefixes
            
        Returns:
            List of relevant cases with similarity scores
        """
        self._load_index()
        self.embedding_not_checked = False

        if not self._cases or self._embeddings is None:
            logger.warning("No index available. Run --build first.")
            return []

        # Get query embedding
        query_embedding = await self._get_embedding(query)
        if query_embedding is None:
            return self._keyword_search_results(
                query,
                top_k=top_k,
                min_similarity=min_similarity,
                hs_code=hs_code,
                hs_code_boost=hs_code_boost,
            )

        # Compute cosine similarities
        query_vec = np.array(query_embedding)
        similarities = np.dot(self._embeddings, query_vec) / (
            np.linalg.norm(self._embeddings, axis=1) * np.linalg.norm(query_vec)
        )

        # Apply HS code boosting if provided
        if hs_code:
            hs_code_clean = hs_code.replace(".", "").replace(" ", "")
            # Generate prefixes for matching: 2-digit (chapter), 4-digit (heading), 6-digit (subheading)
            hs_prefixes = [
                hs_code_clean[:2],  # Chapter (e.g., "84")
                hs_code_clean[:4],  # Heading (e.g., "8471")
                hs_code_clean[:6],  # Subheading (e.g., "847130")
            ]

            boost_counts = {prefix: 0 for prefix in hs_prefixes}
            for idx, case in enumerate(self._cases):
                # Check if any HS prefix appears in the case title or summary
                text_to_search = (case.title + " " + case.summary).lower()

                # Apply graduated boost based on specificity
                for i, prefix in enumerate(hs_prefixes):
                    if prefix in text_to_search:
                        # More specific matches get higher boost
                        boost = hs_code_boost * (1 + i * 0.5)  # 0.15, 0.225, 0.30
                        similarities[idx] = min(1.0, similarities[idx] + boost)
                        boost_counts[prefix] += 1
                        break  # Apply only the most specific match

            for prefix, count in boost_counts.items():
                if count > 0:
                    logger.debug(f"Boosted {count} cases for HS match {prefix}")

        # Get top-k results above threshold
        top_indices = np.argsort(similarities)[::-1][:top_k * 2]  # Get extra for filtering

        results = []
        seen_celex = set()
        for idx in top_indices:
            if similarities[idx] < min_similarity:
                continue

            case = self._cases[idx]
            metadata_text = f"{case.title}\n{case.summary}"
            detected_headings = case.detected_headings or self.extract_tariff_headings(metadata_text)
            classification_signals = (
                case.classification_signals
                or self.extract_classification_signals(metadata_text)
            )
            heading_context_snippets = (
                case.heading_context_snippets
                or self.extract_heading_context_snippets(metadata_text, detected_headings)
            )

            # Avoid duplicate CELEXes from appearing
            if case.celex in seen_celex:
                continue
            seen_celex.add(case.celex)

            results.append({
                "celex": case.celex,
                "title": case.title,
                "date": case.date,
                "summary": case.summary,
                "url": case.full_text_url,
                "similarity": float(similarities[idx]),
                "detected_headings": detected_headings,
                "classification_signals": classification_signals,
                "heading_context_snippets": heading_context_snippets,
            })

            if len(results) >= top_k:
                break

        return results

    def _keyword_search_results(
        self,
        query: str,
        *,
        top_k: int,
        min_similarity: float,
        hs_code: str | None,
        hs_code_boost: float,
    ) -> list[dict[str, Any]]:
        """Score local ECJ cases with keyword overlap when embeddings are unavailable."""

        terms = {
            token.casefold()
            for token in re.findall(r"[A-Za-z0-9]{3,}", query)
            if token.strip()
        }
        if not terms:
            return []
        hs_code_clean = (hs_code or "").replace(".", "").replace(" ", "")
        scored: list[tuple[float, ECJCase]] = []
        for case in self._cases:
            text = f"{case.title} {case.summary}".casefold()
            overlap = sum(1 for term in terms if term in text)
            if overlap == 0:
                continue
            score = overlap / max(len(terms), 1)
            if hs_code_clean:
                if hs_code_clean[:6] and hs_code_clean[:6] in text:
                    score = min(1.0, score + hs_code_boost * 1.5)
                elif hs_code_clean[:4] and hs_code_clean[:4] in text:
                    score = min(1.0, score + hs_code_boost)
            if score >= min(min_similarity, 0.05):
                scored.append((score, case))
        scored.sort(key=lambda item: item[0], reverse=True)
        results: list[dict[str, Any]] = []
        seen_celex: set[str] = set()
        for score, case in scored:
            if case.celex in seen_celex:
                continue
            seen_celex.add(case.celex)
            metadata_text = f"{case.title}\n{case.summary}"
            results.append(
                {
                    "celex": case.celex,
                    "title": case.title,
                    "date": case.date,
                    "summary": case.summary,
                    "url": case.full_text_url,
                    "similarity": float(score),
                    "detected_headings": case.detected_headings
                    or self.extract_tariff_headings(metadata_text),
                    "classification_signals": case.classification_signals
                    or self.extract_classification_signals(metadata_text),
                    "heading_context_snippets": case.heading_context_snippets
                    or self.extract_heading_context_snippets(
                        metadata_text,
                        case.detected_headings or self.extract_tariff_headings(metadata_text),
                    ),
                }
            )
            if len(results) >= top_k:
                break
        return results

    @staticmethod
    def extract_tariff_headings(text: str) -> list[str]:
        """Extract HS/CN/TARIC headings from tariff-aware text.

        Args:
            text: ECJ title, summary, or full official text.

        Returns:
            Unique four-digit headings detected near tariff/classification cues.

        Raises:
            None.
        """

        if not text:
            return []

        compact_text = re.sub(r"\s+", " ", text)
        headings: list[str] = []
        seen: set[str] = set()

        # First pass: require an explicit tariff cue before the code.
        cue_pattern = re.compile(
            r"\b(?:CN|HS|TARIC|customs|tariff|nomenclature|heading|subheading|code)"
            r"[\w\s,.;:/()'-]{0,80}?"
            r"(\d{2}(?:[\s.]?\d{2})(?:[\s.]?\d{2})?(?:[\s.]?\d{2})?(?:[\s.]?\d{2})?)\b",
            re.IGNORECASE,
        )
        for match in cue_pattern.finditer(compact_text):
            clean = re.sub(r"\D", "", match.group(1))
            if len(clean) < 4:
                continue
            heading = clean[:4]
            if heading not in seen:
                headings.append(heading)
                seen.add(heading)

        # Second pass: catch phrases such as "9503, 9504 and 9505" when the
        # surrounding sentence is tariff-aware.
        code_pattern = re.compile(r"\b(\d{4})(?:[\s.]\d{2}){0,3}\b")
        lowered = compact_text.lower()
        for match in code_pattern.finditer(compact_text):
            sentence_start = max(
                compact_text.rfind(".", 0, match.start()),
                compact_text.rfind(";", 0, match.start()),
                compact_text.rfind(":", 0, match.start()),
            ) + 1
            sentence_end_candidates = [
                position
                for position in (
                    compact_text.find(".", match.end()),
                    compact_text.find(";", match.end()),
                    compact_text.find(":", match.end()),
                )
                if position != -1
            ]
            sentence_end = min(sentence_end_candidates) if sentence_end_candidates else len(compact_text)
            start = max(sentence_start, match.start() - 90)
            end = min(sentence_end, match.end() + 90)
            window = lowered[start:end]
            if not any(cue in window for cue in HEADING_CONTEXT_CUES):
                continue
            heading = match.group(1)
            if heading not in seen:
                headings.append(heading)
                seen.add(heading)

        return headings

    @staticmethod
    def extract_classification_signals(text: str) -> list[str]:
        """Extract customs classification issue signals from ECJ text.

        Args:
            text: ECJ title, summary, or full official text.

        Returns:
            Matched classification terms in deterministic priority order.

        Raises:
            None.
        """

        lowered = text.lower()
        signals: list[str] = []
        for term in CLASSIFICATION_SIGNAL_TERMS:
            if term in lowered and term not in signals:
                signals.append(term)
        return signals

    @staticmethod
    def extract_heading_context_snippets(
        text: str,
        headings: list[str],
        *,
        max_snippets: int = 5,
        radius: int = 180,
    ) -> list[str]:
        """Extract compact snippets around detected headings and signals.

        Args:
            text: ECJ title, summary, or official text.
            headings: Four-digit headings detected in the text.
            max_snippets: Maximum snippets to return.
            radius: Character radius around a match.

        Returns:
            Product/context snippets supporting the heading extraction.

        Raises:
            None.
        """

        compact_text = re.sub(r"\s+", " ", text).strip()
        if not compact_text:
            return []

        snippets: list[str] = []
        seen: set[str] = set()
        patterns = [re.escape(heading) for heading in headings]
        patterns.extend(
            re.escape(term)
            for term in CLASSIFICATION_SIGNAL_TERMS
            if term in compact_text.lower()
        )

        for pattern in patterns:
            match = re.search(pattern, compact_text, re.IGNORECASE)
            if not match:
                continue
            start = max(0, match.start() - radius)
            end = min(len(compact_text), match.end() + radius)
            snippet = compact_text[start:end].strip(" ;,.-")
            if snippet and snippet not in seen:
                snippets.append(snippet)
                seen.add(snippet)
            if len(snippets) >= max_snippets:
                break

        return snippets

    async def _get_embedding(self, text: str) -> list[float] | None:
        """Get an embedding from the configured embedding provider."""
        try:
            provider = get_embedding_provider(model=self.embedding_model)
            if isinstance(provider, DisabledEmbeddingProvider):
                self.embedding_not_checked = True
                logger.warning("ECJ embeddings are disabled; using keyword-only search")
                return None
            vectors = await provider.embed_texts([text[:8000]])
        except EmbeddingProviderError as exc:
            self.embedding_not_checked = True
            log_safe_event(
                logger,
                logging.WARNING,
                "ecj.embedding_provider_failed",
                error=exc,
            )
            return None
        except Exception as exc:
            self.embedding_not_checked = True
            log_safe_event(
                logger,
                logging.WARNING,
                "ecj.embedding_request_failed",
                error=exc,
            )
            return None
        if not vectors:
            self.embedding_not_checked = True
            return None
        return list(vectors[0])

    # =========================================================================
    # Index Building
    # =========================================================================

    async def build_index(
        self,
        subjects: list[str] | None = None,
        limit: int | None = None,
        skip_existing: bool = True,
    ) -> int:
        """
        Build or update the ECJ case index.
        
        Args:
            subjects: Subject matter URIs to filter by. Defaults to customs subjects.
            limit: Maximum number of cases to fetch (for testing)
            skip_existing: Skip cases already in index (for incremental updates)
            
        Returns:
            Number of new cases added
        """
        subjects = subjects or CUSTOMS_SUBJECTS

        logger.info("Fetching ECJ cases from SPARQL endpoint...")
        cases_metadata = await self._fetch_cases_sparql(subjects, limit)
        logger.info(f"Found {len(cases_metadata)} cases")

        # Load existing cases if doing incremental update
        existing_celex = set()
        if skip_existing and self.index_path.exists():
            self._load_index()
            existing_celex = {c.celex for c in self._cases}
            logger.info(f"Skipping {len(existing_celex)} existing cases")

        # Filter to new cases
        new_cases_meta = [c for c in cases_metadata if c['celex'] not in existing_celex]
        logger.info(f"Processing {len(new_cases_meta)} new cases")

        if not new_cases_meta:
            logger.info("No new cases to process")
            return 0

        # Save a copy of the original cases
        original_cases = list(self._cases)

        # Fetch content and create embeddings
        new_cases = []
        for i, meta in enumerate(new_cases_meta):
            logger.info(f"Processing {i+1}/{len(new_cases_meta)}: {meta['celex']}")

            # Fetch ruling text
            text = await self._fetch_ruling_text(meta['celex'])
            if not text:
                logger.warning(f"Could not fetch text for {meta['celex']}")
                continue

            # Extract summary (first ~500 chars of substantive text)
            summary = self._extract_summary(text)
            metadata_text = f"{meta.get('title', '')}\n{text}"
            detected_headings = self.extract_tariff_headings(metadata_text)
            classification_signals = self.extract_classification_signals(metadata_text)
            heading_context_snippets = self.extract_heading_context_snippets(
                metadata_text,
                detected_headings,
            )

            # Create case object
            case = ECJCase(
                celex=meta['celex'],
                title=meta.get('title', ''),
                date=meta.get('date', ''),
                subject_matter=meta.get('subjects', []),
                summary=summary,
                full_text_url=f"https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:{meta['celex']}",
                detected_headings=detected_headings,
                classification_signals=classification_signals,
                heading_context_snippets=heading_context_snippets,
            )

            # Get embedding
            embed_text = f"{case.title}\n\n{case.summary}"
            embedding = await self._get_embedding(embed_text)
            if embedding:
                case.embedding = embedding
                new_cases.append(case)

            # Rate limiting - be nice to the APIs
            await asyncio.sleep(0.5)

            # Incremental save every 50 cases
            if (len(new_cases) % 50 == 0):
                # We need to take care not to add the same ones multiple times in self._cases
                # new_cases grows, but self._save_index sets self._cases to the argument passed
                # To avoid O(N^2) duplication we can construct all_cases from original _cases (before this loop) + current new_cases
                all_cases = original_cases + new_cases
                self._save_index(all_cases)
                logger.info(f"Incremental save: {len(all_cases)} total cases")

        # Merge with existing and save
        all_cases = self._cases + new_cases
        self._save_index(all_cases)

        logger.info(f"Added {len(new_cases)} new cases. Total: {len(all_cases)}")
        return len(new_cases)

    async def _fetch_cases_sparql(
        self,
        subjects: list[str],
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch case metadata from SPARQL endpoint."""

        # Build subject filter
        subject_values = " ".join(f"<{s}>" for s in subjects)
        limit_clause = f"LIMIT {limit}" if limit else ""

        query = f"""
PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
PREFIX cmr: <http://publications.europa.eu/ontology/cdm/cmr#>

SELECT DISTINCT ?celex ?title ?work_title ?date
WHERE {{
  VALUES ?subject {{ {subject_values} }}
  ?work cdm:resource_legal_is_about_subject-matter ?subject.
  ?work cdm:resource_legal_id_celex ?celex.
  FILTER(STRSTARTS(?celex, "6"))
  
  OPTIONAL {{ 
    ?expr cdm:expression_belongs_to_work ?work .
    ?expr cmr:lang "en"^^<http://www.w3.org/2001/XMLSchema#language> .
    ?expr cdm:expression_title ?title .
  }}
  OPTIONAL {{ ?work cdm:work_title ?work_title . }}
  OPTIONAL {{ ?work cdm:work_date_document ?date. }}
}}
ORDER BY DESC(?date)
{limit_clause}
"""

        async with httpx.AsyncClient() as client:
            response = await client.get(
                SPARQL_ENDPOINT,
                params={"query": query, "format": "application/json"},
                timeout=60,
            )
            response.raise_for_status()
            data = response.json()

        cases = []
        for binding in data["results"]["bindings"]:
            # Prefer expression title, fallback to work title
            title = binding.get("title", {}).get("value", "")
            if not title:
                title = binding.get("work_title", {}).get("value", "")

            cases.append({
                "celex": binding.get("celex", {}).get("value", ""),
                "title": title,
                "date": binding.get("date", {}).get("value", "")[:10] if binding.get("date") else "",
                "subjects": subjects,
            })

        return cases

    async def _fetch_ruling_text(self, celex: str) -> str | None:
        """Fetch the full text of a ruling from EUR-Lex."""
        url = f"https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:{celex}"

        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(url, timeout=30, follow_redirects=True)
                if response.status_code != 200:
                    return None

                soup = BeautifulSoup(response.text, 'html.parser')

                # Remove script and style elements
                for element in soup(['script', 'style', 'nav', 'header', 'footer']):
                    element.decompose()

                # Get text content
                text = soup.get_text(separator='\n', strip=True)
                return text

        except Exception as e:
            log_safe_event(
                logger,
                logging.ERROR,
                "ecj.local_document_fetch_failed",
                content=celex,
                error=e,
            )
            return None

    def _extract_summary(self, text: str, max_length: int = 1000) -> str:
        """Extract a summary from the ruling text."""
        # Try to find the "Grounds" or "Legal context" section
        lines = text.split('\n')
        summary_lines = []
        in_content = False

        for line in lines:
            line = line.strip()
            if not line:
                continue

            # Skip header/navigation content
            if any(skip in line.lower() for skip in ['cookie', 'menu', 'navigation', 'skip to']):
                continue

            # Start capturing after we see substantive content
            if any(start in line for start in ['Grounds', 'Legal context', 'Judgment', 'Opinion']):
                in_content = True

            if in_content or len(summary_lines) > 5:  # Start capturing after initial headers
                summary_lines.append(line)

            if sum(len(l) for l in summary_lines) > max_length:
                break

        summary = ' '.join(summary_lines)
        if len(summary) <= max_length:
            return summary

        # Smart truncation: find sentence or word boundary
        truncated = summary[:max_length]
        for sep in ['. ', '! ', '? ']:
            last_sep = truncated.rfind(sep)
            if last_sep > max_length * 0.5:
                return truncated[:last_sep + 1]

        last_space = truncated.rfind(' ')
        if last_space > max_length * 0.6:
            return truncated[:last_space] + "..."
        return truncated + "..."

    def _save_index(self, cases: list[ECJCase]):
        """Save the index to disk."""
        self.data_dir.mkdir(parents=True, exist_ok=True)

        # Save cases (without embeddings in JSON for readability)
        cases_data = []
        embeddings = []

        for case in cases:
            case_dict = case.to_dict()
            if case.embedding:
                embeddings.append(case.embedding)
                case_dict['embedding'] = None  # Don't store in JSON
            cases_data.append(case_dict)

        with open(self.index_path, 'w') as f:
            json.dump(cases_data, f, indent=2)

        # Save embeddings as numpy array
        if embeddings:
            embeddings_arr = np.array(embeddings)
            assert len(cases) == embeddings_arr.shape[0], (
                f"Cannot save: {len(cases)} cases vs {embeddings_arr.shape[0]} embeddings"
            )
            np.save(self.embeddings_path, embeddings_arr)

        # Save metadata
        metadata = {
            "created_at": datetime.now().isoformat(),
            "num_cases": len(cases),
            "embedding_model": self.embedding_model,
            "subjects": CUSTOMS_SUBJECTS,
        }
        with open(self.metadata_path, 'w') as f:
            json.dump(metadata, f, indent=2)

        self._cases = cases
        self._embeddings = np.array(embeddings) if embeddings else None
        self._loaded = True

        logger.info(f"Saved index with {len(cases)} cases to {self.data_dir}")

    def get_stats(self) -> dict[str, Any]:
        """Get statistics about the index."""
        self._load_index()

        if not self.metadata_path.exists():
            return {"status": "no_index"}

        with open(self.metadata_path) as f:
            metadata = json.load(f)

        return {
            "status": "ready",
            "num_cases": len(self._cases),
            "created_at": metadata.get("created_at"),
            "embedding_model": metadata.get("embedding_model"),
            "data_dir": str(self.data_dir),
        }


# =============================================================================
# CLI Interface
# =============================================================================

async def main():
    import argparse

    parser = argparse.ArgumentParser(description="ECJ Local Search Index Builder")
    parser.add_argument("--build", action="store_true", help="Build/update the index")
    parser.add_argument("--stats", action="store_true", help="Show index statistics")
    parser.add_argument("--search", type=str, help="Search query")
    parser.add_argument("--limit", type=int, help="Limit number of cases (for testing)")
    parser.add_argument("--data-dir", type=str, help="Data directory path")

    args = parser.parse_args()

    # Configure logging
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')

    data_dir = Path(args.data_dir) if args.data_dir else None
    searcher = ECJLocalSearch(data_dir=data_dir)

    if args.stats:
        stats = searcher.get_stats()
        print(json.dumps(stats, indent=2))

    elif args.build:
        print("Building ECJ index...")
        print("This will:")
        print("  1. Fetch customs tariff cases from EUR-Lex SPARQL API")
        print("  2. Download ruling text for each case")
        print("  3. Generate OpenAI embeddings")
        print()

        count = await searcher.build_index(limit=args.limit)
        print(f"\nDone! Added {count} cases to index.")

        stats = searcher.get_stats()
        print(f"Total cases: {stats['num_cases']}")
        print(f"Index location: {stats['data_dir']}")

    elif args.search:
        results = await searcher.search(args.search)
        print(f"\nFound {len(results)} relevant cases:\n")
        for r in results:
            print(f"  [{r['similarity']:.3f}] {r['celex']} ({r['date']})")
            print(f"           {r['title'][:80]}...")
            print(f"           {r['url']}")
            print()

    else:
        parser.print_help()


if __name__ == "__main__":
    asyncio.run(main())
