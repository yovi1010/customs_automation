"""Hybrid origin retrieval over exact rules, FTS chunks, and optional vectors."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from customs_assistant.core.embedding_providers import (
    EmbeddingProviderError,
    get_embedding_provider,
)
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import ArticleSource, HSRuleSource

if TYPE_CHECKING:
    from customs_assistant.core.content import ContentRepository, OriginContentChunk

logger = logging.getLogger(__name__)


class OriginHybridRetriever:
    """Retrieve origin legal context from the canonical content bundle.

    Args:
        content_repo: Read-only regulatory content repository.
        agreement_names: Mapping from canonical agreement slug to display name.
    """

    def __init__(
        self,
        content_repo: ContentRepository,
        agreement_names: dict[str, str],
    ) -> None:
        self.content_repo = content_repo
        self.agreement_names = agreement_names
        self.diagnostics: list[str] = []

    def resolve_agreement_alias(self, text: str) -> str | None:
        """Resolve agreement alias text through the content bundle.

        Args:
            text: Candidate alias, agreement name, country, or slug.

        Returns:
            Canonical agreement slug, or ``None``.
        """

        return self.content_repo.resolve_agreement_alias(text)

    def query_hs_rules(
        self,
        hs_code: str,
        agreement: str | None = None,
    ) -> list[HSRuleSource]:
        """Query exact product-specific rules of origin.

        Args:
            hs_code: HS/CN/TARIC code.
            agreement: Optional canonical agreement slug.

        Returns:
            Product-specific rules converted to runtime source models.
        """

        slugs = [agreement] if agreement else list(self.agreement_names)
        rules: list[HSRuleSource] = []
        for slug in slugs:
            if not slug:
                continue
            try:
                content_rules = self.content_repo.get_origin_rules(slug, hs_code)
            except Exception as exc:
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "origin.hybrid_psr_query_failed",
                    content=f"{slug}|{hs_code}",
                    error=exc,
                )
                continue
            for rule in content_rules:
                rules.append(
                    HSRuleSource(
                        agreement=self.agreement_names.get(
                            rule.agreement_slug,
                            rule.agreement_slug,
                        ),
                        hs_range=rule.hs_range,
                        rule_text=rule.rule_text,
                        article_ref=rule.source_citation,
                        is_ex_rule=rule.is_ex_rule,
                    )
                )
        return rules[:10]

    async def query_articles(
        self,
        question: str,
        agreement: str,
        limit: int = 8,
    ) -> list[ArticleSource]:
        """Query supporting origin articles and core provisions.

        Args:
            question: User query or retrieval prompt.
            agreement: Canonical agreement slug.
            limit: Maximum number of sources.

        Returns:
            Supporting article sources ordered with exact/FTS hits first.
        """

        chunks = self.content_repo.search_origin_chunks(
            question,
            agreement_slug=agreement,
            content_types=["article", "core_rule"],
            limit=limit,
        )
        chunks = self._merge_chunks(
            chunks,
            await self._query_vector_chunks(question, agreement, limit),
            limit=limit,
        )
        if chunks:
            return [self._chunk_to_article_source(chunk) for chunk in chunks[:limit]]

        articles = self.content_repo.get_agreement_articles(agreement, query=question)
        if not articles:
            articles = self.content_repo.get_agreement_articles(agreement)
        return [
            ArticleSource(
                agreement=self.agreement_names.get(
                    article.agreement_slug,
                    article.agreement_slug,
                ),
                article_number=article.article_number,
                title=article.title,
                excerpt=article.text[:1200],
                similarity_score=0.75,
            )
            for article in articles[:limit]
        ]

    async def _query_vector_chunks(
        self,
        question: str,
        agreement: str,
        limit: int,
    ) -> list[OriginContentChunk]:
        manifest = self.content_repo.get_manifest()
        index_path = manifest.origin_vector_index_path
        if not index_path:
            return []
        resolved_index_path = self._resolve_vector_index_path(index_path)
        if not resolved_index_path.exists():
            self.diagnostics.append(
                f"Origin vector index configured but missing: {resolved_index_path}"
            )
            return []

        try:
            import chromadb

            embedding = (await get_embedding_provider().embed_texts([question]))[0]
            client = chromadb.PersistentClient(path=str(resolved_index_path))
            collection = client.get_collection("origin_content_chunks")
            result = collection.query(
                query_embeddings=[embedding],
                n_results=limit,
                where={"agreement_slug": agreement},
            )
        except (EmbeddingProviderError, Exception) as exc:
            self.diagnostics.append(
                "Origin vector retrieval unavailable; using exact and FTS retrieval."
            )
            log_safe_event(logger, logging.WARNING, "origin.vector_retrieval_unavailable", error=exc)
            return []

        chunk_ids = result.get("ids", [[]])[0] if isinstance(result, dict) else []
        chunks: list[OriginContentChunk] = []
        for chunk_id in chunk_ids:
            if not isinstance(chunk_id, str):
                continue
            chunk = self.content_repo.get_origin_chunk(chunk_id)
            if chunk is not None:
                chunks.append(chunk)
        return chunks

    def _merge_chunks(
        self,
        primary: list[OriginContentChunk],
        secondary: list[OriginContentChunk],
        limit: int,
    ) -> list[OriginContentChunk]:
        merged: list[OriginContentChunk] = []
        seen: set[str] = set()
        for chunk in [*primary, *secondary]:
            key = chunk.chunk_id or chunk.citation_anchor or chunk.text[:120]
            if key in seen:
                continue
            seen.add(key)
            merged.append(chunk)
            if len(merged) >= limit:
                break
        return merged

    def _resolve_vector_index_path(self, index_path: str) -> Path:
        path = Path(index_path)
        if path.is_absolute():
            return path
        return self.content_repo.manifest_path.parent / path

    def _chunk_to_article_source(self, chunk: OriginContentChunk) -> ArticleSource:
        article_number = str(
            chunk.metadata.get("article_number")
            or chunk.metadata.get("rule_type")
            or chunk.citation_anchor
            or chunk.content_type
        )
        score = chunk.score if chunk.score is not None else 0.8
        return ArticleSource(
            agreement=self.agreement_names.get(chunk.agreement_slug, chunk.agreement_slug),
            article_number=article_number,
            title=chunk.title or chunk.content_type.replace("_", " ").title(),
            excerpt=chunk.text[:1200],
            similarity_score=max(0.0, min(float(score), 1.0)),
        )
