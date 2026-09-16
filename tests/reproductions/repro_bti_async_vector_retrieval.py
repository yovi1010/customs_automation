"""Reproduce async BTI vector retrieval gaps."""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = PROJECT_ROOT / "src"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from customs_assistant.classification import bti_search as bti_search_module  # noqa: E402
from customs_assistant.classification.bti_search import BTISearchEngine  # noqa: E402
from customs_assistant.classification.classifier import TARICClassifier  # noqa: E402
from customs_assistant.core.config import EmbeddingProvider, get_config, set_config  # noqa: E402
from customs_assistant.core.embedding_providers import EmbeddingProviderError  # noqa: E402
from customs_assistant.core.models import Item  # noqa: E402


def _bare_vector_engine(index_path: Path) -> BTISearchEngine:
    engine = BTISearchEngine.__new__(BTISearchEngine)
    engine.vector_retrieval_enabled = True
    engine.vector_index_path = index_path
    engine.vector_collection_name = "fixture_bti"
    engine.vector_diagnostics = []
    return engine


async def _public_async_api_is_loop_safe(tmp_path: Path) -> list[str]:
    failures: list[str] = []
    engine = _bare_vector_engine(tmp_path / "bti-chroma")
    engine.vector_index_path.mkdir(parents=True)

    def keyword_candidates(*_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    async def vector_candidates(*_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    engine._search_by_product_keyword_candidates = keyword_candidates
    engine._search_vector_candidates = vector_candidates

    search_async = getattr(engine, "search_by_product_candidates_async", None)
    if not callable(search_async):
        return ["REPRODUCED: public async BTI candidate search API is missing."]

    candidates = await search_async(
        "lithium battery pack",
        material=None,
        intended_use=None,
        chapter_hints=["85"],
        country=None,
        language="en",
        importer_eori=None,
        limit=3,
        only_valid=True,
    )
    if candidates != []:
        failures.append("REPRODUCED: public async BTI candidate search returned unexpected candidates.")
    if any(diagnostic["code"] == "active_event_loop_skip" for diagnostic in engine.vector_diagnostics):
        failures.append("REPRODUCED: public async BTI candidate search recorded active_event_loop_skip.")
    return failures


async def _classifier_prefers_async_api() -> list[str]:
    class AsyncPreferredBTI:
        corpus_version = "async-preferred"

        def __init__(self) -> None:
            self.async_called = False
            self.sync_called = False
            self.product_called = False
            self.vector_diagnostics: list[dict[str, str]] = []

        async def search_by_product_candidates_async(self, *_args: Any, **_kwargs: Any) -> list[Any]:
            self.async_called = True
            return []

        def search_by_product_candidates(self, *_args: Any, **_kwargs: Any) -> list[Any]:
            self.sync_called = True
            return []

        def search_by_product(self, *_args: Any, **_kwargs: Any) -> list[Any]:
            self.product_called = True
            return []

    class EmptyECJ:
        corpus_version = "ecj"

        async def search_pre_classification(self, **_kwargs: Any) -> list[Any]:
            return []

    bti = AsyncPreferredBTI()
    classifier = TARICClassifier.__new__(TARICClassifier)
    classifier.context_engine = type(
        "ContextProbe",
        (),
        {"identify_likely_chapters": lambda self, _description: ["85"]},
    )()
    classifier.bti_search = bti
    classifier.ecj_search = EmptyECJ()

    await classifier._retrieve_pre_classification_evidence(
        Item(description="lithium battery pack"),
        "",
    )

    failures: list[str] = []
    if not bti.async_called:
        failures.append("REPRODUCED: classifier did not call search_by_product_candidates_async.")
    if bti.sync_called:
        failures.append("REPRODUCED: classifier called sync BTI candidate search despite async API.")
    if bti.product_called:
        failures.append("REPRODUCED: classifier fell back to search_by_product despite async API.")
    return failures


async def _classifier_falls_back_to_threaded_sync() -> list[str]:
    class ThreadProbeBTI:
        corpus_version = "thread-probe"

        def __init__(self) -> None:
            self.called = False
            self.vector_diagnostics: list[dict[str, str]] = []

        def search_by_product_candidates(self, *_args: Any, **_kwargs: Any) -> list[Any]:
            self.called = True
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return []
            raise AssertionError("sync BTI retrieval ran inside the caller event loop")

    class EmptyECJ:
        corpus_version = "ecj"

        async def search_pre_classification(self, **_kwargs: Any) -> list[Any]:
            return []

    bti = ThreadProbeBTI()
    classifier = TARICClassifier.__new__(TARICClassifier)
    classifier.context_engine = type(
        "ContextProbe",
        (),
        {"identify_likely_chapters": lambda self, _description: ["85"]},
    )()
    classifier.bti_search = bti
    classifier.ecj_search = EmptyECJ()

    _evidence, _query_hash, _corpus_version, diagnostics, _failed = await classifier._retrieve_pre_classification_evidence(
        Item(description="lithium battery pack"),
        "",
    )
    failures: list[str] = []
    if not bti.called:
        failures.append("REGRESSION: classifier did not fall back to sync BTI retrieval.")
    if diagnostics:
        failures.append(f"REGRESSION: sync fallback emitted unexpected diagnostics: {diagnostics}")
    return failures


def _missing_vector_index_is_nonfatal(tmp_path: Path) -> list[str]:
    previous_config = get_config()
    set_config(previous_config.model_copy(update={"embedding_provider": EmbeddingProvider.OPENAI}))
    try:
        engine = _bare_vector_engine(tmp_path / "missing-index")
        candidates = engine._search_vector_candidates_sync(
            "lithium battery pack",
            material=None,
            intended_use=None,
            importer_eori=None,
            limit=3,
            only_valid=True,
        )
    finally:
        set_config(previous_config)

    if candidates != []:
        return ["REGRESSION: missing vector index returned candidates."]
    if not engine.vector_diagnostics or engine.vector_diagnostics[-1]["code"] != "missing_vector_index":
        return ["REGRESSION: missing vector index did not record structured diagnostics."]
    return []


async def _embedding_failure_is_nonfatal(tmp_path: Path) -> list[str]:
    class FailingProvider:
        async def embed_texts(self, _texts: list[str]) -> list[list[float]]:
            raise EmbeddingProviderError("embedding unavailable")

    fake_module = ModuleType("chromadb")
    fake_module.PersistentClient = object
    original_provider = bti_search_module.get_embedding_provider
    original_chromadb = sys.modules.get("chromadb")
    sys.modules["chromadb"] = fake_module
    bti_search_module.get_embedding_provider = lambda: FailingProvider()
    try:
        index_path = tmp_path / "bti-chroma"
        index_path.mkdir(parents=True)
        engine = _bare_vector_engine(index_path)
        candidates = await engine._search_vector_candidates(
            "lithium battery pack",
            material=None,
            intended_use=None,
            importer_eori=None,
            limit=3,
            only_valid=True,
        )
    finally:
        bti_search_module.get_embedding_provider = original_provider
        if original_chromadb is None:
            sys.modules.pop("chromadb", None)
        else:
            sys.modules["chromadb"] = original_chromadb

    if candidates != []:
        return ["REGRESSION: embedding failure returned vector candidates."]
    if not engine.vector_diagnostics or engine.vector_diagnostics[-1]["code"] != "embedding_provider_error":
        return ["REGRESSION: embedding failure did not record structured diagnostics."]
    return []


async def main() -> None:
    """Run async BTI retrieval reproductions."""

    tmp_path = Path(tempfile.mkdtemp(prefix="bti-async-repro-"))
    failures: list[str] = []
    failures.extend(await _public_async_api_is_loop_safe(tmp_path / "api"))
    failures.extend(await _classifier_prefers_async_api())
    failures.extend(await _classifier_falls_back_to_threaded_sync())
    failures.extend(_missing_vector_index_is_nonfatal(tmp_path / "missing"))
    failures.extend(await _embedding_failure_is_nonfatal(tmp_path / "embedding"))

    if failures:
        raise SystemExit("\n".join(failures))

    print("PASS: async BTI vector retrieval works from active event loops")


if __name__ == "__main__":
    asyncio.run(main())
