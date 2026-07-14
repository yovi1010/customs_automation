"""
Origin Determination Engine
Simplified version for unified customs assistant.
"""

import asyncio
import hashlib
import logging
import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from customs_assistant.core.config import get_config, get_origin_config
from customs_assistant.core.content import ContentBundleNotFoundError, ContentRepository
from customs_assistant.core.countries import normalize_country_name
from customs_assistant.core.lineage import compute_decision_id
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.localization import localized_message
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import (
    AgreementCoverageReport,
    ArticleSource,
    ChapterToleranceInfo,
    ConfidenceLevel,
    CumulationInfo,
    EvidenceProvenance,
    HSRuleSource,
    NonPreferentialResult,
    OriginClaimEvidencePack,
    OriginClaimEvidencePackRequest,
    OriginEvidenceChecklistView,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
    ProofOfOriginInfo,
    ToleranceInfo,
)
from customs_assistant.core.origin_evidence import (
    has_claimed_transport_or_non_manipulation_evidence,
    has_confirmed_transport_or_non_manipulation_evidence,
)
from customs_assistant.observability import record_metric_tag
from customs_assistant.origin.core_article_store import CoreArticleStore
from customs_assistant.origin.deterministic_evaluator import (
    CumulationClaim,
    DeterministicOriginEvaluationRequest,
    DeterministicOriginEvaluationResult,
    DeterministicOriginStatus,
    MaterialOriginStatus,
    OriginMaterial,
    evaluate_origin_deterministically,
)
from customs_assistant.origin.evidence_matcher import (
    OriginEvidenceChecklistRequest,
    build_origin_evidence_checklist,
    origin_evidence_checklist_to_view,
)
from customs_assistant.origin.filing_requirements import OriginClaimRequirementService
from customs_assistant.origin.hybrid_retriever import OriginHybridRetriever
from customs_assistant.origin.import_flow import import_flow_step
from customs_assistant.origin.llm_query import build_origin_llm_prompt, parse_origin_llm_response
from customs_assistant.origin.non_preferential_lite import determine_non_preferential_origin
from customs_assistant.origin.rules_data import (
    AGREEMENT_RULES,
    PEM_PARALLEL_SLUGS,
    PEM_PARALLEL_WARNING,
    AgreementRules,
    CumulationType,
    ProofOfOriginType,
    format_tolerance_rule_text,
    get_agreement_rules,
)

logger = logging.getLogger(__name__)


ORIGIN_SYSTEM_PROMPT = (
    "You are an EU customs origin specialist. "
    "Apply the mandatory four-step origin determination methodology strictly. "
    "Never skip a step. "
    "Write user-facing JSON values for a customs broker, not a software developer. "
    "Do not expose internal routing, LLM mechanics, or raw debug logic. "
    "If the user has not provided a country of origin or manufacturing location, "
    "you MUST NOT assume one; ask where the goods were manufactured. "
    "If the user has not provided manufacturing operations or BOM facts needed for "
    "the applicable product-specific rule, return requires_more_info instead of "
    "inventing the facts. "
    "Output only valid JSON — no prose outside the JSON block."
)


def _has_country_signal(text: str) -> bool:
    """Return True if the text contains a meaningful country reference.

    Filters out texts that only contain "unknown" or generic terms
    without a real country name. This is used to short-circuit the LLM
    call when the origin country is UNKNOWN (AUDIT-006).
    """
    text_lower = text.lower()
    known_tokens = {"unknown", "country", "import", "importing", "export", "exporting",
                    "to", "from", "under", "for", "auto-detect", "preferential", "treatment"}
    words = set(text_lower.replace(".", "").replace(",", "").split())
    meaningful = words - known_tokens
    return len(meaningful) >= 1


def _is_bg(language: str | None) -> bool:
    """Return whether the requested output language is Bulgarian."""

    return (language or "").strip().lower() == "bg"


def _manufacturing_operations_from_request(request: OriginRequest) -> list[str]:
    """Return manufacturing-operation snippets from request evidence.

    Args:
        request: Origin request with optional structured evidence.

    Returns:
        Non-empty manufacturing operation snippets.
    """

    operations: list[str] = []
    if request.manufacturing_description:
        operations.append(request.manufacturing_description)
    if request.evidence is not None:
        for item in request.evidence.manufacturing_notes:
            if item.value:
                operations.append(item.value)
            elif item.notes:
                operations.append(item.notes)
    return [operation for operation in operations if operation.strip()]


def _supplier_declarations_available_from_request(request: OriginRequest) -> bool:
    """Return whether structured supplier declaration evidence is present.

    Args:
        request: Origin request with optional structured evidence.

    Returns:
        ``True`` when at least one supplier declaration is marked present.
    """

    if request.evidence is None:
        return False
    return any(item.status == "present" for item in request.evidence.supplier_declarations)


def _direct_transport_evidence_from_request(request: OriginRequest) -> list[str]:
    """Return transport evidence snippets from the request evidence bundle.

    Args:
        request: Origin request with optional structured evidence.

    Returns:
        Non-empty transport evidence snippets.
    """

    if request.evidence is None or request.evidence.direct_transport is None:
        return []
    evidence = request.evidence.direct_transport
    values = [
        evidence.value or "",
        evidence.document_reference or "",
        evidence.notes or "",
    ]
    return [value for value in values if value.strip()]


_ORIGIN_COVERAGE_CATEGORIES: tuple[str, ...] = (
    "articles",
    "psr_rules",
    "core_rules",
)


@dataclass(frozen=True)
class _OriginResultMetadata:
    """Common origin metadata attached to LLM and deterministic PSR results."""

    cumulation_info: CumulationInfo | None
    tolerance_info: ToleranceInfo | None
    proof_info: ProofOfOriginInfo | None
    insufficient_ops: list[str]
    warnings: list[str]


# ============================================================================
# EU-Turkey Customs Union domain logic (ORIG-003)
# ============================================================================

# ECSC (European Coal and Steel Community) steel products are excluded from
# the EU-Turkey Customs Union. These are covered by a separate FTA with PEM rules.
ECSC_STEEL_CHAPTER = 72  # Iron and steel (primary forms)


def is_eu_turkey_customs_union(hs_code: str) -> bool:
    """
    Determine if an HS code falls under the EU-Turkey Customs Union regime.

    The Customs Union covers industrial goods in Chapters 25-97 of the
    Combined Nomenclature, excluding ECSC steel products (Chapter 72).

    Returns False for:
    - Chapters 1-24 (agricultural products — covered by separate FTA/PEM rules)
    - Chapter 72 (ECSC steel products — covered by separate ECSC agreement)
    - Invalid/empty HS codes

    Args:
        hs_code: HS code (2-10 digits, dots ignored)

    Returns:
        True if the product falls under the Customs Union (A.TR regime).
    """
    if not hs_code:
        return False
    chapter_str = hs_code.replace(".", "")[:2]
    try:
        chapter = int(chapter_str)
    except ValueError:
        return False
    if chapter < 25 or chapter > 97:
        return False
    if chapter == ECSC_STEEL_CHAPTER:
        return False
    return True


# Default agreement name mapping (sync with rules_data.py)
AGREEMENT_NAMES = {
    "pem_2023": "PEM Convention (2023 Transitional Rules)",
    "pem_original": "PEM Convention (Original)",
    "eu_switzerland": "EU-Switzerland Free Trade Agreement",
    "uk_eu": "EU-UK Trade and Cooperation Agreement",
    "eu_japan": "EU-Japan Economic Partnership Agreement",
    "ceta": "CETA (EU-Canada)",
    "evfta": "EU-Vietnam Free Trade Agreement",
    "eu_korea": "EU-South Korea Free Trade Agreement",
    "eusfta": "EU-Singapore Free Trade Agreement",
    "eu_turkey": "EU-Turkey Customs Union",
    "gsp_standard": "Generalised Scheme of Preferences (GSP) - Standard",
    "gsp_plus": "Generalised Scheme of Preferences (GSP+) - Special Incentive Arrangement",
    "gsp_eba": "Everything But Arms (EBA) - Least Developed Countries",
}

# Agreement aliases for extraction from text
# ORIG-007: 'pem original' / 'original pem' resolve to pem_original;
# bare 'pem' / 'pem convention' default to pem_2023 (with warning).
AGREEMENT_ALIASES = [
    ("pem original", "pem_original"),
    ("original pem", "pem_original"),
    ("original pem convention", "pem_original"),
    ("pem convention original", "pem_original"),
    ("pem original rules", "pem_original"),
    ("pan-euro-med", "pem_2023"),
    ("pem convention", "pem_2023"),
    ("pem", "pem_2023"),
    ("pem 2023", "pem_2023"),
    ("pem transitional", "pem_2023"),
    ("pem 2023 transitional", "pem_2023"),
    ("transitional pem", "pem_2023"),
    ("euro-mediterranean", "pem_2023"),
    ("eu-uk", "uk_eu"),
    ("uk tca", "uk_eu"),
    ("uk-eu", "uk_eu"),
    ("united kingdom", "uk_eu"),
    ("britain", "uk_eu"),
    ("brexit", "uk_eu"),
    ("eu-canada", "ceta"),
    ("canada", "ceta"),
    ("ceta", "ceta"),
    ("eu-japan", "eu_japan"),
    ("japan", "eu_japan"),
    ("jefta", "eu_japan"),
    ("epa japan", "eu_japan"),
    ("switzerland", "eu_switzerland"),
    ("swiss", "eu_switzerland"),
    ("norway", "eu_switzerland"),
    ("iceland", "eu_switzerland"),
    ("liechtenstein", "eu_switzerland"),
    ("efta", "eu_switzerland"),
    ("evfta", "evfta"),
    ("eu-vietnam", "evfta"),
    ("vietnam", "evfta"),
    ("eu-vn", "evfta"),
    ("eu-korea", "eu_korea"),
    ("korea", "eu_korea"),
    ("eu-kr", "eu_korea"),
    ("korea fta", "eu_korea"),
    ("south korea", "eu_korea"),
    ("eusfta", "eusfta"),
    ("eu-singapore", "eusfta"),
    ("singapore", "eusfta"),
    ("eu-sg", "eusfta"),
    ("eu-turkey", "eu_turkey"),
    ("turkey", "eu_turkey"),
    ("customs union", "eu_turkey"),
    ("atr", "eu_turkey"),
    # GSP Scheme Differentiation (ORIG-006)
    # Standard GSP aliases
    ("gsp standard", "gsp_standard"),
    ("standard gsp", "gsp_standard"),
    ("gsp", "gsp_standard"),  # Default to standard with clarification prompt
    ("generalized system of preferences", "gsp_standard"),
    ("generalised system of preferences", "gsp_standard"),
    ("generalized scheme of preferences", "gsp_standard"),
    ("generalised scheme of preferences", "gsp_standard"),
    # GSP+ aliases
    ("gsp+", "gsp_plus"),
    ("gsp-plus", "gsp_plus"),
    ("gsp plus", "gsp_plus"),
    ("special incentive arrangement", "gsp_plus"),
    ("gsp special incentive", "gsp_plus"),
    ("vulnerable developing country", "gsp_plus"),
    ("vulnerable developing countries", "gsp_plus"),
    # EBA aliases
    ("eba", "gsp_eba"),
    ("everything but arms", "gsp_eba"),
    ("ldc", "gsp_eba"),
    ("least developed country", "gsp_eba"),
    ("least developed countries", "gsp_eba"),
]


class OriginEngine:
    """
    Engine for origin determination queries.
    Uses RAG with SQLite (rules) + ChromaDB (articles) + LLM.
    """

    def __init__(
        self,
        db_path: str | None = None,
        chroma_path: str | None = None,
        content_repo: ContentRepository | None = None,
    ):
        """
        Initialize the origin engine.

        Args:
            db_path: Legacy path to SQLite database with origin rules.
            chroma_path: Legacy path to ChromaDB for article embeddings.
            content_repo: Optional regulatory content repository.
        """
        app_config = get_config()
        self._legacy_db_enabled = db_path is not None
        self.db_path = db_path
        self.chroma_path = chroma_path
        self.content_repo = content_repo
        if self.content_repo is None and not self._legacy_db_enabled:
            content_db_path, content_manifest_path = self._resolve_content_paths(
                app_config
            )
            try:
                self.content_repo = ContentRepository(
                    content_db_path,
                    content_manifest_path,
                )
            except ContentBundleNotFoundError:
                logger.error(
                    "Regulatory content bundle not found at %s",
                    content_db_path,
                )
                raise
        self._lock = threading.RLock()
        self._db = None
        self._chroma = None
        self._collection = None
        self._core_store: CoreArticleStore | None = None
        self._hybrid_retriever: OriginHybridRetriever | None = (
            OriginHybridRetriever(self.content_repo, AGREEMENT_NAMES)
            if self.content_repo is not None
            else None
        )
        config = get_origin_config()
        self.llm = get_llm_provider(config=config)
        self._model_provider = config.provider.value
        self._model_id = config.model
        self._taric_version = app_config.taric_version
        self._content_manifest_version = ""
        if self.content_repo is not None:
            try:
                self._content_manifest_version = (
                    self.content_repo.get_manifest().corpus_version
                )
            except Exception as exc:
                log_safe_event(logger, logging.WARNING, "origin.content_manifest_load_failed", error=exc)
        self._prompt_sha = hashlib.sha256(
            ORIGIN_SYSTEM_PROMPT.encode("utf-8")
        ).hexdigest()[:12]
        logger.info(
            f"Initialized origin engine with {config.provider.value}/{config.model}"
        )

    def _resolve_content_paths(self, app_config) -> tuple[Path, Path]:
        """Resolve configured regulatory content paths.

        Args:
            app_config: Application config object.

        Returns:
            Tuple of content database path and manifest path.
        """

        package_data_dir = Path(__file__).resolve().parents[1] / "data"
        default_dir = package_data_dir / "regulatory_content"

        db_path = getattr(app_config, "regulatory_content_db_path", None)
        manifest_path = getattr(app_config, "regulatory_content_manifest_path", None)

        if not isinstance(db_path, (str, Path)):
            db_path = default_dir / "content.db"
        if not isinstance(manifest_path, (str, Path)):
            manifest_path = default_dir / "manifest.json"

        return Path(db_path), Path(manifest_path)

    def _stamp_result(
        self,
        result: OriginResult,
        input_fields: dict[str, object],
    ) -> OriginResult:
        """Stamp origin lineage fields on a result.

        Args:
            result: Origin result to mutate.
            input_fields: Stable input facts used for the decision.

        Returns:
            The same result with lineage populated.

        Raises:
            TypeError: If lineage values cannot be serialised deterministically.
        """

        result.model_provider = self._model_provider
        result.model_id = self._model_id
        result.prompt_sha = self._prompt_sha
        result.taric_version = self._taric_version
        if not result.agreement_version and self._content_manifest_version:
            result.agreement_version = self._content_manifest_version
        result.decided_at = datetime.now(UTC)
        content_version = "|".join(
            part
            for part in (
                result.taric_version,
                self._content_manifest_version,
                result.agreement_version or result.agreement,
            )
            if part
        )
        result.decision_id = compute_decision_id(
            domain="origin",
            input_fields=input_fields,
            result_fields={
                "hs_code": result.hs_code,
                "agreement": result.agreement,
                "status": result.status,
                "confidence": result.confidence,
                "missing_information": result.missing_information,
            },
            model_id=result.model_id,
            prompt_sha=result.prompt_sha,
            content_version=content_version,
            decided_at=result.decided_at,
        )
        return result

    def _agreement_coverage_report(
        self,
        agreement_slug: str | None,
    ) -> AgreementCoverageReport | None:
        """Build a user-visible content coverage report for an agreement.

        Args:
            agreement_slug: Canonical agreement slug, if one was resolved.

        Returns:
            Agreement coverage report, or ``None`` when no content repository or
            agreement is available.
        """

        if self.content_repo is None or not agreement_slug:
            return None
        try:
            coverage = self.content_repo.get_agreement_coverage(agreement_slug)
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "origin.content_coverage_load_failed",
                content=agreement_slug,
                error=exc,
            )
            return AgreementCoverageReport(
                agreement_slug=agreement_slug,
                display_name=AGREEMENT_NAMES.get(agreement_slug, agreement_slug),
                status="missing",
                missing_categories=list(_ORIGIN_COVERAGE_CATEGORIES),
                content_manifest_version=self._content_manifest_version,
                warnings=[
                    (
                        "Preliminary origin corpus: coverage diagnostics could not "
                        "be loaded; verify against the official treaty text."
                    )
                ],
            )

        display_name = AGREEMENT_NAMES.get(agreement_slug, agreement_slug)
        loaded_categories = [
            category
            for category in _ORIGIN_COVERAGE_CATEGORIES
            if category not in coverage.missing_categories
        ]
        report = AgreementCoverageReport(
            agreement_slug=coverage.agreement_slug,
            display_name=display_name,
            status=coverage.status,
            loaded_categories=loaded_categories,
            missing_categories=list(coverage.missing_categories),
            content_manifest_version=self._content_manifest_version,
        )
        report.warnings.append(self._format_coverage_status(report))
        return report

    def _format_coverage_status(self, report: AgreementCoverageReport) -> str:
        """Return a concise user-facing corpus coverage status string.

        Args:
            report: Agreement coverage report to summarize.

        Returns:
            Diagnostic text suitable for chat and batch result surfaces.
        """

        agreement = report.display_name or report.agreement_slug
        version = (
            f" corpus {report.content_manifest_version}"
            if report.content_manifest_version
            else ""
        )
        if report.status == "full":
            return (
                f"Authoritative origin corpus: {agreement}{version} includes "
                "agreement articles, product-specific rules, and core origin rules."
            )

        missing = (
            ", ".join(report.missing_categories)
            if report.missing_categories
            else "some treaty categories"
        )
        if report.status == "partial":
            return (
                f"Partial origin corpus: {agreement}{version} is missing {missing}; "
                "treat affected origin findings as preliminary."
            )

        return (
            f"Preliminary origin corpus: {agreement}{version} has "
            f"{report.status} treaty coverage and is missing {missing}; verify "
            "against the official treaty text before filing."
        )

    def _origin_vector_diagnostic(self) -> str | None:
        """Return the optional origin-vector retrieval diagnostic.

        Returns:
            Diagnostic text when vector retrieval is disabled or unavailable.
        """

        if self.content_repo is None:
            return None
        try:
            manifest = self.content_repo.get_manifest()
        except Exception as exc:
            log_safe_event(logger, logging.WARNING, "origin.vector_manifest_load_failed", error=exc)
            return None

        if not manifest.origin_vector_index_path:
            return (
                "Origin vector retrieval disabled for this corpus; exact rules "
                "and FTS treaty text were used."
            )

        resolved_index_path = Path(manifest.origin_vector_index_path)
        if not resolved_index_path.is_absolute():
            resolved_index_path = self.content_repo.manifest_path.parent / resolved_index_path
        if not resolved_index_path.exists():
            return f"Origin vector index configured but missing: {resolved_index_path}"
        return None

    def _content_diagnostic_warnings(
        self,
        agreement_slug: str | None,
    ) -> list[str]:
        """Return deduplicated content diagnostics for an agreement.

        Args:
            agreement_slug: Canonical agreement slug, if available.

        Returns:
            User-visible content diagnostic strings.
        """

        warnings: list[str] = []
        coverage = self._agreement_coverage_report(agreement_slug)
        if coverage is not None:
            warnings.extend(coverage.warnings)
        vector_warning = self._origin_vector_diagnostic()
        if vector_warning:
            warnings.append(vector_warning)
        return self._dedupe_warnings(warnings)

    def _dedupe_warnings(self, warnings: list[str]) -> list[str]:
        """Return warnings with blank and duplicate entries removed.

        Args:
            warnings: Warning strings from content, flow, and LLM paths.

        Returns:
            Ordered unique warning strings.
        """

        deduped: list[str] = []
        seen: set[str] = set()
        for warning in warnings:
            text = str(warning).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            deduped.append(text)
        return deduped

    @property
    def db(self):
        """Lazy load database connection (thread-safe)."""
        if not self._legacy_db_enabled:
            raise RuntimeError(
                "Legacy origin database access is disabled. Use ContentRepository."
            )
        if self._db is None:
            with self._lock:
                if self._db is None:
                    if self.db_path == ":memory:":
                        self._db = self._create_empty_db()
                    elif self.db_path and Path(self.db_path).exists():
                        # check_same_thread=False allows use across threads
                        self._db = sqlite3.connect(
                            self.db_path, check_same_thread=False
                        )
                        logger.info(f"Connected to origin database: {self.db_path}")
                    else:
                        logger.warning(f"Origin database not found: {self.db_path}")
                        self._db = self._create_empty_db()
        return self._db

    @property
    def core_store(self) -> CoreArticleStore:
        """Lazy-load CoreArticleStore, seeding it on first access."""
        if not self._legacy_db_enabled:
            raise RuntimeError(
                "Legacy core article store is disabled. Use ContentRepository."
            )
        if self._core_store is None:
            with self._lock:
                if self._core_store is None:
                    self._core_store = CoreArticleStore(self.db, self._lock)
                    if not self._core_store.is_seeded():
                        self._core_store.seed_from_rules_data()
        return self._core_store

    def _create_empty_db(self):
        """Create an empty in-memory database if no data exists."""
        # check_same_thread=False needed as this db connection is shared
        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.execute("""CREATE TABLE hs_rules (
            agreement_slug TEXT, code TEXT, desc TEXT, rule TEXT, is_ex_rule INTEGER DEFAULT 0,
            PRIMARY KEY (agreement_slug, code)
        )""")
        db.execute("""CREATE TABLE articles (
            id INTEGER PRIMARY KEY, agreement_slug TEXT,
            article TEXT, subtitle TEXT, text TEXT
        )""")
        return db

    async def query(
        self,
        hs_code: str,
        question: str,
        language: str = "en",
        origin_request: OriginRequest | None = None,
    ) -> OriginResult:
        """
        Query origin determination.

        Args:
            hs_code: HS code (4-6 digits) or full TARIC code
            question: User's question about origin
            language: Language code ('en' or 'bg')
            origin_request: Optional structured request. When supplied, encoded
                deterministic PSR rules are evaluated before the LLM path.

        Returns:
            OriginResult with determination and sources
        """
        # Normalize HS code to 4 digits (heading level)
        hs_heading = hs_code.replace(".", "")[:4] if hs_code else None

        # Extract agreement from question (returns tuple: primary_agreement, warnings)
        agreement, disambiguation_warnings = self._extract_agreement(question)

        # AUDIT-006: Short-circuit when no agreement can be identified and
        # the question contains no meaningful country signal (e.g. "UNKNOWN").
        # Feeding garbage like "Importing from UNKNOWN" to the LLM wastes tokens
        # and produces low-confidence guesses.
        if agreement is None:
            question_lower = question.lower()
            if "unknown" in question_lower or not _has_country_signal(question):
                logger.warning(
                    f"query() short-circuited: no agreement identified and "
                    f"no country signal in question. hs_code={hs_code}"
                )
                return self._stamp_result(OriginResult(
                    hs_code=hs_code,
                    agreement="",
                    status="requires_more_info",
                    explanation=(
                        "Insufficient information: the country of origin could not be "
                        "determined from the provided data. Please provide a valid "
                        "country of origin to check for preferential trade agreements."
                    ),
                    confidence=ConfidenceLevel.LOW,
                ), {"hs_code": hs_code, "question": question, "agreement": agreement})

        # ORIG-003: EU-Turkey Customs Union routing
        # Industrial goods (Ch 25-97, excl. ECSC steel) under the Customs Union
        # do NOT use origin rules — they use A.TR certificates instead.
        if agreement == "eu_turkey":
            if is_eu_turkey_customs_union(hs_code):
                return self._build_customs_union_result(hs_code, question)
            # Agricultural (Ch 1-24) and ECSC steel products: route to PEM flow
            agreement = "pem_2023"

        # Query HS rules
        hs_rules = self._query_hs_rules(hs_heading, agreement)

        # Query relevant articles (if ChromaDB available)
        articles = await self._query_articles(question, agreement)

        # Get agreement-specific rules data
        agreement_rules = get_agreement_rules(agreement) if agreement else None
        agreement_coverage = self._agreement_coverage_report(agreement)
        metadata = self._build_origin_result_metadata(
            agreement_rules=agreement_rules,
            agreement_coverage=agreement_coverage,
            disambiguation_warnings=disambiguation_warnings,
            agreement=agreement,
            hs_code=hs_code,
        )

        deterministic_result = self._try_deterministic_psr_result(
            hs_code=hs_code,
            agreement=agreement,
            agreement_name=AGREEMENT_NAMES.get(agreement, agreement) if agreement else "",
            hs_rules=hs_rules,
            articles=articles,
            agreement_coverage=agreement_coverage,
            origin_request=origin_request,
            metadata=metadata,
            question=question,
        )
        if deterministic_result is not None:
            return deterministic_result

        # Build context for LLM (core articles from SQLite + situational from ChromaDB)
        context = self._build_context(
            hs_rules, articles, agreement_rules, hs_code, agreement
        )

        # Generate answer with LLM
        response = await self._generate_answer(
            hs_code=hs_code,
            question=question,
            agreement=agreement,
            context=context,
            language=language,
        )

        # Build enriched result with cumulation, tolerance, proof info
        warnings = list(metadata.warnings)

        # ORIG-007: PEM parallel rule warning
        if agreement and agreement in PEM_PARALLEL_SLUGS:
            requested_rule = AGREEMENT_NAMES.get(agreement, agreement)
            warnings.append(PEM_PARALLEL_WARNING.format(requested_rule=requested_rule))

        # Always add the preliminary assessment warning
        warnings.append(localized_message("origin.preliminary_assessment_warning", language))

        # ORIG-002: Map LLM response fields to the new tri-state schema.
        # The LLM now returns "status" directly; fall back to the legacy
        # "qualifies" bool for any cached/older responses still in flight.
        raw_status = response.get("status")
        if raw_status not in (
            "requires_more_info",
            "likely_qualifies",
            "likely_does_not_qualify",
        ):
            # Legacy mapping from old bool "qualifies" field
            legacy_qualifies = response.get("qualifies")
            if legacy_qualifies is True:
                raw_status = "likely_qualifies"
            elif legacy_qualifies is False:
                raw_status = "likely_does_not_qualify"
            else:
                raw_status = "requires_more_info"

        raw_steps = response.get("analysis_steps") or {}
        analysis_steps = {
            "wholly_obtained_check": raw_steps.get("wholly_obtained_check", ""),
            "insufficient_operations_check": raw_steps.get(
                "insufficient_operations_check", ""
            ),
            "psr_check": raw_steps.get("psr_check", ""),
            "tolerance_check": raw_steps.get("tolerance_check", ""),
        }

        confidence = ConfidenceLevel(response.get("confidence", "medium"))
        legal_basis = ["llm_preferential_psr"]
        if raw_status == "likely_qualifies":
            legal_basis = ["llm_only_preferential_psr"]
            if confidence == ConfidenceLevel.HIGH:
                confidence = ConfidenceLevel.MEDIUM

        return self._stamp_result(OriginResult(
            hs_code=hs_code,
            agreement=AGREEMENT_NAMES.get(agreement, agreement)
            if agreement
            else "Multiple/Unspecified",
            status=raw_status,
            analysis_steps=analysis_steps,
            missing_information=response.get("missing_information", []),
            confidence=confidence,
            explanation=response.get("explanation", ""),
            applicable_rules=hs_rules,
            relevant_articles=articles,
            conditions=response.get("conditions", []),
            cumulation=metadata.cumulation_info,
            tolerance=metadata.tolerance_info,
            proof_of_origin=metadata.proof_info,
            insufficient_operations=metadata.insufficient_ops[:5],  # Limit to top 5 relevant
            agreement_coverage=agreement_coverage,
            warnings=self._dedupe_warnings(warnings),
            legal_basis=legal_basis,
            source_provenance=[
                EvidenceProvenance(
                    source_type="llm_inferred",
                    field_path="origin.psr_decision",
                    excerpt=question[:500],
                    confidence=0.75,
                )
            ],
            is_preliminary=True,
        ), {"hs_code": hs_code, "question": question, "agreement": agreement})

    def _build_origin_result_metadata(
        self,
        *,
        agreement_rules: AgreementRules | None,
        agreement_coverage: AgreementCoverageReport | None,
        disambiguation_warnings: list[str],
        agreement: str | None,
        hs_code: str,
    ) -> _OriginResultMetadata:
        """Build common origin metadata for deterministic and LLM PSR results.

        Args:
            agreement_rules: Agreement rule bundle, if resolved.
            agreement_coverage: Corpus coverage report, if available.
            disambiguation_warnings: Warnings from agreement alias resolution.
            agreement: Canonical agreement slug.
            hs_code: Finished product HS/TARIC code.

        Returns:
            Common origin result metadata.

        Raises:
            None.
        """

        cumulation_info = None
        tolerance_info = None
        proof_info = None
        insufficient_ops: list[str] = []
        warnings = (
            list(agreement_coverage.warnings)
            if agreement_coverage is not None
            else []
        )
        vector_warning = self._origin_vector_diagnostic()
        if vector_warning:
            warnings.append(vector_warning)
        if self._hybrid_retriever is not None and self._hybrid_retriever.diagnostics:
            warnings.extend(self._hybrid_retriever.diagnostics)
            self._hybrid_retriever.diagnostics.clear()

        warnings.extend(disambiguation_warnings)

        if agreement_rules:
            cum = agreement_rules.cumulation
            cumulation_info = CumulationInfo(
                type=cum.cumulation_type.value,
                partner_countries=cum.partner_countries,
                zone=cum.diagonal_zone,
                notes=cum.notes,
            )

            tol = agreement_rules.tolerance
            hs_chapter = self._get_hs_chapter(hs_code)
            is_textile = self._is_textile_product(hs_code)
            applicable_rule = None
            rules_list = []
            if hs_chapter is not None:
                chapter_rule = tol.get_rule_for_chapter(hs_chapter)
                if chapter_rule:
                    applicable_rule = ChapterToleranceInfo(
                        chapters=chapter_rule.chapters,
                        type=chapter_rule.type,
                        value=chapter_rule.value,
                        notes=chapter_rule.notes,
                        rule_text=format_tolerance_rule_text(chapter_rule),
                        agricultural_chapters_permitted=chapter_rule.agricultural_chapters_permitted,
                        restriction=chapter_rule.restriction,
                    )

            for rule in tol.rules:
                rules_list.append(
                    ChapterToleranceInfo(
                        chapters=rule.chapters,
                        type=rule.type,
                        value=rule.value,
                        notes=rule.notes,
                        rule_text=format_tolerance_rule_text(rule),
                        agricultural_chapters_permitted=rule.agricultural_chapters_permitted,
                        restriction=rule.restriction,
                    )
                )

            if applicable_rule:
                basis = "weight-based" if applicable_rule.type == "weight" else "value-based"
                notes_text = (
                    f"Chapter {hs_chapter}: {applicable_rule.value}% "
                    f"{basis} tolerance. {tol.notes}"
                )
            else:
                notes_text = (
                    f"{'Textile rules apply (weight-based)' if is_textile else 'Value-based tolerance'}. "
                    f"{tol.notes}"
                )

            tolerance_info = ToleranceInfo(
                general_percent=0.0,
                textile_percent=None,
                applies_to_product=True,
                notes=notes_text,
                rules=rules_list,
                applicable_rule=applicable_rule,
            )

            proof = agreement_rules.proof_requirements
            proof_info = ProofOfOriginInfo(
                accepted_proofs=[p.value for p in proof.accepted_proofs],
                recommended_proof=self._recommend_proof(proof, is_textile, agreement or ""),
                requires_approved_exporter=proof.approved_exporter_threshold_eur is not None,
                threshold_eur=proof.approved_exporter_threshold_eur,
                notes=proof.notes,
            )

            insufficient_ops = agreement_rules.insufficient_operations

            if cum.cumulation_type == CumulationType.DIAGONAL:
                warnings.append(
                    f"Diagonal cumulation in {cum.diagonal_zone}: Verify that all parties "
                    "in the production chain apply the same origin rules."
                )
            if cum.requires_supplier_declaration:
                warnings.append(
                    "Supplier declarations required to prove origin of input materials."
                )

        return _OriginResultMetadata(
            cumulation_info=cumulation_info,
            tolerance_info=tolerance_info,
            proof_info=proof_info,
            insufficient_ops=insufficient_ops,
            warnings=self._dedupe_warnings(warnings),
        )

    def _try_deterministic_psr_result(
        self,
        *,
        hs_code: str,
        agreement: str | None,
        agreement_name: str,
        hs_rules: list[HSRuleSource],
        articles: list[ArticleSource],
        agreement_coverage: AgreementCoverageReport | None,
        origin_request: OriginRequest | None,
        metadata: _OriginResultMetadata,
        question: str,
    ) -> OriginResult | None:
        """Return a deterministic PSR result when an encoded rule can decide.

        Args:
            hs_code: Finished product HS/TARIC code.
            agreement: Canonical agreement slug.
            agreement_name: Human-readable agreement name.
            hs_rules: Candidate product-specific rule sources.
            articles: Retrieved legal article references.
            agreement_coverage: Corpus coverage report.
            origin_request: Structured request facts.
            metadata: Common result metadata.
            question: User-facing question text used for lineage/provenance.

        Returns:
            Deterministic origin result, or ``None`` when the deterministic
            evaluator cannot cover the rule and the LLM path should run.

        Raises:
            None.
        """

        if origin_request is None or not agreement or not hs_rules:
            return None
        selected_rule = self._select_deterministic_rule(hs_rules)
        if selected_rule is None:
            return None

        try:
            evaluation_request = self._build_deterministic_psr_request(
                origin_request,
                selected_rule,
                agreement,
                agreement_name,
            )
            evaluation = evaluate_origin_deterministically(evaluation_request)
        except ValueError as exc:
            log_safe_event(logger, logging.WARNING, "origin.deterministic_evaluation_failed", error=exc)
            return None

        if evaluation.status == DeterministicOriginStatus.UNSUPPORTED_RULE:
            logger.info(
                "Deterministic origin evaluator does not support PSR for %s/%s; using LLM path.",
                agreement,
                hs_code,
            )
            return None

        return self._deterministic_origin_result(
            evaluation=evaluation,
            hs_code=hs_code,
            agreement=agreement,
            agreement_name=agreement_name,
            hs_rules=hs_rules,
            selected_rule=selected_rule,
            articles=articles,
            agreement_coverage=agreement_coverage,
            metadata=metadata,
            question=question,
        )

    def _select_deterministic_rule(
        self,
        hs_rules: list[HSRuleSource],
    ) -> HSRuleSource | None:
        """Select the PSR rule to try deterministically.

        Args:
            hs_rules: Candidate rules already filtered to the HS code and agreement.

        Returns:
            Selected rule source, or ``None`` when no rule text is available.

        Raises:
            None.
        """

        for rule in hs_rules:
            if rule.rule_text.strip():
                return rule
        return None

    def _build_deterministic_psr_request(
        self,
        request: OriginRequest,
        selected_rule: HSRuleSource,
        agreement_slug: str,
        agreement_name: str,
    ) -> DeterministicOriginEvaluationRequest:
        """Build deterministic PSR evaluator input from canonical origin facts.

        Args:
            request: Canonical origin request.
            selected_rule: Product-specific rule selected for the HS code.
            agreement_slug: Canonical agreement slug.
            agreement_name: Human-readable agreement name.

        Returns:
            Deterministic evaluator request.

        Raises:
            pydantic.ValidationError: If evaluator input validation fails.
        """

        materials = self._origin_materials_from_request(request)
        manufacturing_operations = _manufacturing_operations_from_request(request)
        return DeterministicOriginEvaluationRequest(
            hs_code=request.hs_code,
            rule_text=selected_rule.rule_text,
            agreement_slug=agreement_slug,
            agreement_name=agreement_name,
            product_value=request.exw_price,
            value_basis="exw" if request.exw_price is not None else "unknown",
            materials=materials,
            manufacturing_operations=manufacturing_operations,
            bom_complete=bool(request.bom_provided or materials),
            is_wholly_obtained=self._is_wholly_obtained_request(request),
            cumulation=CumulationClaim(
                applied=request.cumulation_applied,
                cumulation_type=CumulationType(request.cumulation_type)
                if request.cumulation_type
                else None,
                supplier_declarations_available=_supplier_declarations_available_from_request(request),
                partner_origin_proof_available=request.cumulation_partner_proof_available,
                pem_rule_compatibility_confirmed=request.pem_rule_compatibility_confirmed,
                long_term_supplier_declaration_available=request.long_term_supplier_declaration_available,
                repeated_supplies=request.repeated_supplies,
            ),
        )

    def _origin_materials_from_request(self, request: OriginRequest) -> list[OriginMaterial]:
        """Return deterministic evaluator material facts from origin evidence.

        Args:
            request: Canonical origin request.

        Returns:
            Non-duplicated material facts for PSR evaluation.

        Raises:
            None.
        """

        materials: list[OriginMaterial] = []
        seen_hs: set[str] = set()

        def add_material(material: OriginMaterial) -> None:
            key = "|".join(
                [
                    material.hs_code or "",
                    material.description,
                    str(material.value or ""),
                    material.origin_status.value,
                ]
            )
            if key in seen_hs:
                return
            seen_hs.add(key)
            materials.append(material)

        for hs_code in request.input_hs_codes or []:
            add_material(
                OriginMaterial(
                    hs_code=hs_code,
                    origin_status=MaterialOriginStatus.NON_ORIGINATING,
                )
            )

        if request.evidence is not None:
            for item in request.evidence.bom_components:
                add_material(
                    OriginMaterial(
                        hs_code=item.hs_code,
                        description=item.component_description or item.value or item.notes,
                        value=item.exw_value,
                        origin_country=item.country,
                        origin_status=self._material_origin_status(item.value, item.notes),
                    )
                )

        return materials

    def _material_origin_status(
        self,
        value: str | None,
        notes: str,
    ) -> MaterialOriginStatus:
        """Infer a deterministic material-origin status from reviewer text.

        Args:
            value: Extracted value text.
            notes: Reviewer or OCR notes.

        Returns:
            Material origin status. Defaults to non-originating.

        Raises:
            None.
        """

        text = f"{value or ''} {notes}".lower()
        if "cumulated" in text or "cumulation" in text:
            return MaterialOriginStatus.CUMULATED
        if "non-originating" in text or "non originating" in text:
            return MaterialOriginStatus.NON_ORIGINATING
        if "originating" in text:
            return MaterialOriginStatus.ORIGINATING
        return MaterialOriginStatus.NON_ORIGINATING

    def _is_wholly_obtained_request(self, request: OriginRequest) -> bool:
        """Return whether the request explicitly says goods are wholly obtained.

        Args:
            request: Canonical origin request.

        Returns:
            True only for an explicit wholly-obtained signal.

        Raises:
            None.
        """

        snippets = [request.manufacturing_description or ""]
        if request.evidence is not None:
            snippets.extend(
                note.value or note.notes or "" for note in request.evidence.manufacturing_notes
            )
        text = " ".join(snippets).lower()
        if "not wholly" in text or "not entirely" in text:
            return False
        return "wholly obtained" in text or "entirely obtained" in text

    def _deterministic_origin_result(
        self,
        *,
        evaluation: DeterministicOriginEvaluationResult,
        hs_code: str,
        agreement: str | None,
        agreement_name: str,
        hs_rules: list[HSRuleSource],
        selected_rule: HSRuleSource,
        articles: list[ArticleSource],
        agreement_coverage: AgreementCoverageReport | None,
        metadata: _OriginResultMetadata,
        question: str,
    ) -> OriginResult:
        """Map deterministic PSR evaluation to the shared origin result contract.

        Args:
            evaluation: Deterministic evaluator output.
            hs_code: Finished product HS/TARIC code.
            agreement: Canonical agreement slug.
            agreement_name: Human-readable agreement name.
            hs_rules: Candidate rule sources.
            selected_rule: Rule source evaluated.
            articles: Retrieved legal article sources.
            agreement_coverage: Corpus coverage report.
            metadata: Common origin result metadata.
            question: User question used for lineage/provenance.

        Returns:
            Stamped origin result.

        Raises:
            None.
        """

        status_map = {
            DeterministicOriginStatus.LIKELY_QUALIFIES: "likely_qualifies",
            DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY: "likely_does_not_qualify",
            DeterministicOriginStatus.REQUIRES_MORE_INFO: "requires_more_info",
        }
        result_status = status_map.get(evaluation.status, "requires_more_info")
        warnings = list(metadata.warnings)
        warnings.extend(evaluation.warnings)
        if agreement and agreement in PEM_PARALLEL_SLUGS:
            requested_rule = AGREEMENT_NAMES.get(agreement, agreement)
            warnings.append(PEM_PARALLEL_WARNING.format(requested_rule=requested_rule))
        warnings.append(
            "Deterministic PSR evaluator used encoded rule text as the authoritative preferential-origin decision path."
        )

        return self._stamp_result(
            OriginResult(
                hs_code=hs_code,
                agreement=agreement_name or "Multiple/Unspecified",
                status=result_status,
                analysis_steps=self._deterministic_analysis_steps(evaluation),
                missing_information=list(evaluation.missing_information),
                confidence=ConfidenceLevel.HIGH,
                explanation=evaluation.explanation,
                applicable_rules=hs_rules,
                relevant_articles=articles,
                conditions=self._deterministic_conditions(evaluation),
                cumulation=metadata.cumulation_info,
                tolerance=metadata.tolerance_info,
                proof_of_origin=metadata.proof_info,
                insufficient_operations=metadata.insufficient_ops[:5],
                agreement_coverage=agreement_coverage,
                warnings=self._dedupe_warnings(warnings),
                legal_basis=["deterministic_psr"],
                source_provenance=[
                    EvidenceProvenance(
                        source_type="deterministic",
                        field_path="origin.psr_decision",
                        excerpt=selected_rule.rule_text[:500],
                        confidence=1.0,
                    )
                ],
                is_preliminary=True,
            ),
            {
                "hs_code": hs_code,
                "question": question,
                "agreement": agreement,
                "psr_rule": selected_rule.rule_text,
                "deterministic_status": evaluation.status.value,
            },
        )

    def _deterministic_analysis_steps(
        self,
        evaluation: DeterministicOriginEvaluationResult,
    ) -> dict[str, str]:
        """Build the four-step origin audit text from deterministic criteria."""

        steps = {
            "wholly_obtained_check": "",
            "insufficient_operations_check": "",
            "psr_check": "",
            "tolerance_check": "",
        }
        for criterion in evaluation.criterion_results:
            criterion_value = criterion.criterion_type.value
            line = criterion.explanation or criterion.rule_text
            if not line:
                continue
            if criterion_value == "wholly_obtained":
                key = "wholly_obtained_check"
            elif criterion_value == "insufficient_operations":
                key = "insufficient_operations_check"
            elif criterion_value == "tolerance":
                key = "tolerance_check"
            else:
                key = "psr_check"
            steps[key] = f"{steps[key]} {line}".strip()
        for key, value in list(steps.items()):
            if not value:
                steps[key] = "Not deterministically evaluated."
        return steps

    def _deterministic_conditions(
        self,
        evaluation: DeterministicOriginEvaluationResult,
    ) -> list[str]:
        """Return compact deterministic condition summaries."""

        conditions: list[str] = []
        if evaluation.selected_criterion is not None:
            conditions.append(f"Selected criterion: {evaluation.selected_criterion.value}")
        if evaluation.tolerance_applied:
            conditions.append("Tolerance applied")
        if evaluation.cumulation_applied:
            conditions.append("Cumulation applied")
        return conditions

    def _build_customs_union_result(self, hs_code: str, question: str = "") -> OriginResult:
        """
        Build a deterministic OriginResult for EU-Turkey Customs Union goods.

        Industrial goods in free circulation do not use preferential origin
        rules — they enter the EU duty-free with an A.TR certificate.
        This bypasses the LLM entirely.
        """
        return self._stamp_result(OriginResult(
            hs_code=hs_code,
            agreement=AGREEMENT_NAMES["eu_turkey"],
            status="likely_qualifies",
            analysis_steps={
                "wholly_obtained_check": "Not applicable — Customs Union goods bypass origin rules entirely.",
                "insufficient_operations_check": "Not applicable — A.TR regime, no origin test required.",
                "psr_check": "Not applicable — product-specific rules do not apply under the Customs Union.",
                "tolerance_check": "Not applicable — tolerance is irrelevant when origin rules are not tested.",
            },
            missing_information=[],
            confidence=ConfidenceLevel.HIGH,
            explanation=(
                "EU-Turkey Customs Union applies. Preferential origin rules "
                "do not apply. Goods in free circulation in Turkey enter EU "
                "duty-free with A.TR certificate."
            ),
            applicable_rules=[],
            relevant_articles=[],
            conditions=[
                "Goods must be in free circulation in Turkey",
                "A.TR movement certificate must accompany the shipment",
                "A.TR must be stamped by Turkish customs authority",
            ],
            cumulation=CumulationInfo(
                type="none",
                notes="Cumulation not applicable — Customs Union goods are not subject to origin rules.",
            ),
            tolerance=ToleranceInfo(
                general_percent=0.0,
                applies_to_product=False,
                notes="Tolerance rules do not apply to Customs Union goods in free circulation.",
            ),
            proof_of_origin=ProofOfOriginInfo(
                accepted_proofs=["A.TR"],
                recommended_proof="A.TR Movement Certificate",
                notes="A.TR certificate required for Customs Union goods in free circulation.",
            ),
            insufficient_operations=[],
            warnings=[
                "This determination applies only to industrial goods (Chapters 25-97) "
                "under the EU-Turkey Customs Union. Agricultural products and ECSC steel "
                "are covered by separate preferential origin rules.",
            ],
            is_preliminary=False,
        ), {"hs_code": hs_code, "question": question, "agreement": "eu_turkey"})

    def _extract_agreement(self, text: str) -> tuple[str | None, list[str]]:
        """
        Extract agreement reference(s) from text with disambiguation.

        Returns up to 3 matched agreement slugs, along with any disambiguation warnings.

        Special disambiguation cases:
        - "north korea"/"dprk": Returns empty match + warning (no FTA exists)
        - "efta": Returns eu_switzerland + warning about separate EEA agreements

        Args:
            text: User query text to search for agreement references

        Returns:
            Tuple of (primary_agreement_slug or None, list_of_warnings)
            - primary_agreement_slug: The best match to use, or None if ambiguous/no match
            - warnings: List of disambiguation warning messages to show to user
        """
        country_name = normalize_country_name(text)
        text_lower = f"{text} {country_name}".lower() if country_name else text.lower()
        warnings: list[str] = []
        matches: list[str] = []

        # Special case 1: North Korea / DPRK - no FTA exists
        if (
            "north korea" in text_lower
            or "dprk" in text_lower
            or "democratic people's republic of korea" in text_lower
        ):
            logger.warning("North Korea (DPRK) reference detected - no EU FTA exists")
            warnings.append(
                "North Korea (DPRK) has no Free Trade Agreement with the EU. "
                "Preferential origin rules do not apply. Standard MFN (Most Favored Nation) "
                "tariff rates and rules of origin apply."
            )
            return (None, warnings)

        # Special case 2: EFTA - ambiguous, conflates Switzerland/Norway/Iceland/Liechtenstein
        # EFTA members have different agreements with EU:
        # - Switzerland: EU-Switzerland FTA (via PEM)
        # - Norway, Iceland, Liechtenstein: EEA Agreement (not FTAs)
        efta_match = "efta" in text_lower
        if efta_match:
            # Default to Switzerland (the only EFTA member with a standalone FTA)
            matches.append("eu_switzerland")
            warnings.append(
                "EFTA members have separate agreements with the EU. "
                "Switzerland is covered by the EU-Switzerland FTA (PEM rules). "
                "Norway, Iceland, and Liechtenstein are EEA members with different origin rules. "
                "Specify 'Norway', 'Iceland', or 'Switzerland' for precise determination."
            )

        # Find all matching aliases (up to 3 unique slugs)
        seen_slugs = set(matches)  # Track already-added slugs from special cases

        # Sort by length (longest first) for more specific matches
        sorted_aliases = sorted(
            AGREEMENT_ALIASES, key=lambda x: len(x[0]), reverse=True
        )

        for alias, slug in sorted_aliases:
            if alias in text_lower and slug not in seen_slugs:
                matches.append(slug)
                seen_slugs.add(slug)
                if len(matches) >= 3:
                    break

        if not matches:
            for slug, rules in AGREEMENT_RULES.items():
                if slug in seen_slugs:
                    continue
                if any(
                    candidate in text_lower
                    for partner_country in rules.cumulation.partner_countries
                    for candidate in self._partner_country_match_candidates(partner_country)
                ):
                    matches.append(slug)
                    seen_slugs.add(slug)
                    if len(matches) >= 3:
                        break

        if not matches and self._hybrid_retriever is not None:
            resolved = self._hybrid_retriever.resolve_agreement_alias(text_lower)
            if resolved is not None:
                matches.append(resolved)

        # Return primary match (first one) or None if no matches
        primary = matches[0] if matches else None
        return (primary, warnings)

    @staticmethod
    def _partner_country_match_candidates(partner_country: str) -> tuple[str, ...]:
        """Return country-name candidates for agreement partner matching.

        Args:
            partner_country: Country label from an agreement's cumulation rules.

        Returns:
            Casefolded country names that can be matched in normalized user text.

        Raises:
            None.
        """

        partner_text = partner_country.strip()
        partner_lower = partner_text.casefold()
        if (
            not partner_text
            or partner_lower == "eu"
            or "(" in partner_text
            or "countries" in partner_lower
            or "beneficiary" in partner_lower
        ):
            return ()

        candidates = {partner_lower}
        canonical_name = normalize_country_name(partner_text)
        if canonical_name:
            candidates.add(canonical_name.casefold())
        return tuple(sorted(candidates, key=len, reverse=True))

    def _query_hs_rules(
        self,
        hs_code: str,
        agreement: str = None,
    ) -> list[HSRuleSource]:
        """Query HS rules from database.

        Handles 'ex' rules (specific exceptions) by:
        1. Detecting if the product matches an 'ex' rule specifically
        2. If yes, returning ONLY the 'ex' rule + the general rule for that code
        3. Tagging each rule explicitly as 'ex' or 'general'
        """
        if not hs_code:
            return []

        if self.content_repo is not None:
            return self._query_content_hs_rules(hs_code, agreement)

        rules = []
        ex_rules = []
        general_rules = []

        try:
            with self._lock:
                if agreement:
                    cursor = self.db.execute(
                        "SELECT agreement_slug, code, desc, rule, is_ex_rule FROM hs_rules WHERE agreement_slug = ?",
                        (agreement,),
                    )
                else:
                    cursor = self.db.execute(
                        "SELECT agreement_slug, code, desc, rule, is_ex_rule FROM hs_rules"
                    )

                rows = cursor.fetchall()

            for row in rows:
                slug, code, desc, rule, is_ex_raw = row
                is_ex_rule = bool(is_ex_raw)

                if self._code_matches(hs_code, code):
                    rule_source = HSRuleSource(
                        agreement=AGREEMENT_NAMES.get(slug, slug),
                        hs_range=code,
                        rule_text=rule,
                        is_ex_rule=is_ex_rule,
                    )
                    if is_ex_rule:
                        ex_rules.append(rule_source)
                    else:
                        general_rules.append(rule_source)

            # ORIG-004: If we have ex rules matching this HS code specifically,
            # return only ex rules + the general rule for the same base code
            if ex_rules:
                # Find the general rule that matches the same code prefix as the ex rules
                relevant_general = []
                for ex_rule in ex_rules:
                    # Extract the base code from the ex rule (e.g., "8501" from "ex 8501 10")
                    base_code_match = self._extract_base_code(ex_rule.hs_range)
                    if base_code_match:
                        for general in general_rules:
                            if self._code_matches(base_code_match, general.hs_range):
                                relevant_general.append(general)
                                break

                # Return ex rules + their relevant general rules
                rules = ex_rules + relevant_general
            else:
                # No ex rules, return all matching general rules
                rules = general_rules

        except Exception as e:
            log_safe_event(logger, logging.ERROR, "origin.hs_rules_query_failed", error=e)

        return rules[:10]  # Limit results

    def _query_content_hs_rules(
        self,
        hs_code: str,
        agreement: str | None = None,
    ) -> list[HSRuleSource]:
        """Query HS rules from the regulatory content repository.

        Args:
            hs_code: HS code, CN code, or TARIC code.
            agreement: Optional canonical agreement slug.

        Returns:
            Matching product-specific rule sources.
        """

        if self.content_repo is None:
            return []
        if self._hybrid_retriever is not None:
            return self._hybrid_retriever.query_hs_rules(hs_code, agreement)

        slugs = [agreement] if agreement else list(AGREEMENT_NAMES)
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
                    "origin.content_psr_query_failed",
                    content=f"{slug}|{hs_code}",
                    error=exc,
                )
                continue
            for rule in content_rules:
                rules.append(
                    HSRuleSource(
                        agreement=AGREEMENT_NAMES.get(rule.agreement_slug, rule.agreement_slug),
                        hs_range=rule.hs_range,
                        rule_text=rule.rule_text,
                        article_ref=rule.source_citation,
                        is_ex_rule=rule.is_ex_rule,
                    )
                )
        return rules[:10]

    def _extract_base_code(self, code: str) -> str | None:
        """Extract the base HS code from an 'ex' rule code.

        Examples:
        - "ex 8501 10" -> "8501" (heading level)
        - "ex 850110" -> "8501" (heading level)
        - "8501" -> "8501"
        """
        # Remove 'ex' prefix and normalize
        cleaned = re.sub(r"^ex\s*", "", code.lower()).strip()
        # Extract just the digits
        digits = re.sub(r"[^0-9]", "", cleaned)
        # Return first 4 digits (heading level) if we have enough
        if len(digits) >= 4:
            return digits[:4]
        return digits if digits else None

    def _code_matches(self, hs_code: str, db_code: str) -> bool:
        """Check if hs_code matches db_code (exact, prefix, or range)."""
        hs_norm = hs_code.replace(".", "")
        db_norm = re.sub(r"[^0-9\-]", "", db_code.split("(")[0])

        # Fix for "Chapter X" entries: zero-pad single-digit chapter codes to 2 digits
        # HS chapters are always 2 digits (e.g., Chapter 8 = "08", not "8")
        if "chapter" in db_code.lower() and db_norm and len(db_norm) == 1:
            db_norm = db_norm.zfill(2)

        if "-" in db_norm:
            parts = db_norm.split("-")
            if len(parts) == 2 and parts[0] and parts[1]:
                start = parts[0].ljust(len(hs_norm), "0")
                end = parts[1].ljust(len(hs_norm), "9")
                return start <= hs_norm <= end

        return hs_norm.startswith(db_norm) or db_norm.startswith(hs_norm)

    async def _query_articles(
        self,
        question: str,
        agreement: str = None,
    ) -> list[ArticleSource]:
        """Query relevant articles from the content repository.

        Args:
            question: User's origin question.
            agreement: Optional canonical agreement slug.

        Returns:
            Relevant agreement article sources.
        """

        if self._hybrid_retriever is not None and agreement:
            return await self._hybrid_retriever.query_articles(question, agreement)

        if self.content_repo is not None and agreement:
            try:
                articles = self.content_repo.get_agreement_articles(
                    agreement, query=question
                )
                if not articles:
                    articles = self.content_repo.get_agreement_articles(agreement)
                return [
                    ArticleSource(
                        agreement=AGREEMENT_NAMES.get(
                            article.agreement_slug, article.agreement_slug
                        ),
                        article_number=article.article_number,
                        title=article.title,
                        excerpt=article.text[:1200],
                        similarity_score=1.0,
                    )
                    for article in articles[:8]
                ]
            except Exception as exc:
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "origin.agreement_articles_query_failed",
                    content=agreement,
                    error=exc,
                )
        return []

    def _is_textile_product(self, hs_code: str) -> bool:
        """Check if HS code is in textile chapters (50-63)."""
        if not hs_code:
            return False
        heading = hs_code.replace(".", "")[:2]
        try:
            chapter = int(heading)
            return 50 <= chapter <= 63
        except ValueError:
            return False

    def _get_hs_chapter(self, hs_code: str) -> int | None:
        """Extract 2-digit HS chapter from HS code."""
        if not hs_code:
            return None
        heading = hs_code.replace(".", "")[:2]
        try:
            return int(heading)
        except ValueError:
            return None

    def _recommend_proof(self, proof_req, is_textile: bool, agreement: str) -> str:
        """Recommend the most appropriate proof of origin."""
        proofs = proof_req.accepted_proofs

        # For PEM with diagonal cumulation potential, recommend EUR-MED
        if agreement in ("pem_2023", "eu_switzerland"):
            if ProofOfOriginType.EUR_MED in proofs:
                return "EUR-MED (recommended for potential diagonal cumulation)"

        # For self-certification agreements, recommend statement
        if ProofOfOriginType.STATEMENT_ON_INVOICE in proofs:
            return "Statement on Invoice (self-certification)"
        if ProofOfOriginType.ORIGIN_DECLARATION in proofs:
            return "Origin Declaration (self-certification)"
        if ProofOfOriginType.EUR1 in proofs:
            return "EUR.1 Movement Certificate"

        return proofs[0].value if proofs else "Consult customs authority"

    def _build_context(
        self,
        hs_rules: list[HSRuleSource],
        articles: list[ArticleSource],
        agreement_rules=None,
        hs_code: str = None,
        agreement: str | None = None,
    ) -> str:
        """
        Build context string for LLM.

        Structure (in order):
        0. PEM Parallel Rule Advisory (ORIG-007) — when agreement is pem_2023 or pem_original
        1. Core Legal Articles (SQLite) — always injected for the agreement:
           - Insufficient Operations
           - Cumulation Provisions
        2. Situational Articles (ChromaDB) — retrieved per user question
        3. Applicable Product-Specific Rules (PSR) — from SQLite hs_rules
        4. Tolerance (De Minimis) Rules — from agreement_rules
        5. Proof of Origin Requirements — from agreement_rules
        """
        parts: list[str] = []

        # ------------------------------------------------------------------
        # Section 0: PEM Parallel Rule Advisory (ORIG-007)
        # ------------------------------------------------------------------
        if agreement and agreement in PEM_PARALLEL_SLUGS:
            requested_rule = AGREEMENT_NAMES.get(agreement, agreement)
            other_slug = "pem_original" if agreement == "pem_2023" else "pem_2023"
            other_rule = AGREEMENT_NAMES.get(other_slug, other_slug)
            parts.append(
                "## PEM PARALLEL RULES ADVISORY\n\n"
                f"**Both Original PEM and 2023 Transitional rules are legally valid.** "
                f"Assessing under **{requested_rule}**.\n\n"
                f"WARNING: Supply chain partners may use **{other_rule}** — "
                f"verify compatibility. Key differences:\n"
                f"- **{requested_rule}**: "
                + (
                    "Diagonal cumulation permitted; EUR-MED available.\n"
                    if agreement == "pem_2023"
                    else "Bilateral cumulation only; no EUR-MED.\n"
                )
                + f"- **{other_rule}**: "
                + (
                    "Bilateral cumulation only; no EUR-MED.\n\n"
                    if agreement == "pem_2023"
                    else "Diagonal cumulation permitted; EUR-MED available.\n\n"
                )
                + "When cumulation is claimed, ALL parties in the production chain must "
                "apply the same rule set. Incompatible cumulation claims invalidate origin.\n"
            )

        # ------------------------------------------------------------------
        # Section 1: Core Legal Articles (SQLite — always injected)
        # ------------------------------------------------------------------
        if agreement:
            if self.content_repo is not None:
                try:
                    content_core = self.content_repo.get_origin_core_rules(agreement)
                    core_articles = {
                        "insufficient_operations": content_core.insufficient_operations,
                        "cumulation": content_core.cumulation,
                        "proof_requirements": content_core.proof_requirements,
                        "direct_transport": content_core.direct_transport,
                    }
                except Exception as exc:
                    log_safe_event(
                        logger,
                        logging.WARNING,
                        "origin.content_core_rules_failed",
                        content=agreement,
                        error=exc,
                    )
                    core_articles = {}
            else:
                try:
                    core_articles = self.core_store.get_core_articles(agreement)
                except Exception as exc:
                    log_safe_event(
                        logger,
                        logging.WARNING,
                        "origin.core_articles_failed",
                        content=agreement,
                        error=exc,
                    )
                    core_articles = {}

            if core_articles:
                parts.append("## Core Legal Articles\n")

                insuff_text = core_articles.get("insufficient_operations")
                if insuff_text:
                    parts.append(f"### Insufficient Operations\n\n{insuff_text}\n")

                cum_text = core_articles.get("cumulation")
                if cum_text:
                    parts.append(f"### Cumulation Provisions\n\n{cum_text}\n")

                proof_text = core_articles.get("proof_requirements")
                if proof_text:
                    parts.append(f"### Proof Requirements\n\n{proof_text}\n")

                transport_text = core_articles.get("direct_transport")
                if transport_text:
                    parts.append(
                        "### Direct Transport / Non-Alteration\n\n"
                        f"{transport_text}\n"
                    )

        # ------------------------------------------------------------------
        # Section 2: Situational Articles (ChromaDB — retrieved per query)
        # ------------------------------------------------------------------
        if articles:
            parts.append("## Situational Agreement Articles\n")
            for art in articles:
                parts.append(
                    f"**{art.agreement} - Article {art.article_number}** ({art.title}):\n"
                    f"{art.excerpt}\n"
                )

        # ------------------------------------------------------------------
        # Section 3: Applicable Product-Specific Rules (PSR)
        # ------------------------------------------------------------------
        if hs_rules:
            parts.append("## Applicable Product-Specific Rules (PSR)\n")

            # ORIG-004: Add guidance about 'ex' rules
            has_ex_rules = any(r.is_ex_rule for r in hs_rules)
            if has_ex_rules:
                parts.append(
                    "**IMPORTANT: 'ex' Rule Guidance**\n"
                    "'ex' rules are SPECIFIC EXCEPTIONS to general rules. They apply ONLY to the "
                    "specific product description attached to the 'ex' rule.\n\n"
                    "Rule Selection Logic:\n"
                    "- If the product description matches the 'ex' rule's specific description, "
                    "  apply ONLY the 'ex' rule (ignore the general rule for that code).\n"
                    "- If the product does NOT match the 'ex' description, apply the general rule.\n"
                    "- 'ex' rules take precedence over general rules when the specific description matches.\n\n"
                )

            for rule in hs_rules:
                rule_type = (
                    " [EX RULE - SPECIFIC]" if rule.is_ex_rule else " [GENERAL RULE]"
                )
                parts.append(
                    f"**{rule.agreement}** ({rule.hs_range}){rule_type}:\n{rule.rule_text}\n"
                )

        # ------------------------------------------------------------------
        # Section 4 & 5: Tolerance and Proof of Origin (from agreement_rules)
        # Cumulation and insufficient ops are covered by core articles above.
        # ------------------------------------------------------------------
        if agreement_rules:
            parts.append("## Tolerance (De Minimis) Rules\n")
            tol = agreement_rules.tolerance
            hs_chapter = self._get_hs_chapter(hs_code)

            # Get chapter-specific rule
            if hs_chapter is not None:
                chapter_rule = tol.get_rule_for_chapter(hs_chapter)
                if chapter_rule:
                    basis = (
                        "by weight"
                        if chapter_rule.type == "weight"
                        else "of ex-works price"
                    )
                    parts.append(
                        f"**Applicable tolerance for Chapter {hs_chapter}:** {chapter_rule.value}% {basis}\n"
                    )
                    if chapter_rule.notes:
                        parts.append(f"**Note:** {chapter_rule.notes}\n")
                else:
                    parts.append(
                        f"No specific tolerance rule found for Chapter {hs_chapter}.\n"
                    )
                    parts.append(f"**General note:** {tol.notes}\n")
            else:
                # Show all tolerance rules
                for rule in tol.rules:
                    for ch_range in rule.chapters:
                        basis = (
                            "by weight"
                            if rule.type == "weight"
                            else "of ex-works price"
                        )
                        parts.append(f"- Ch. {ch_range}: {rule.value}% {basis}\n")
                parts.append(f"**General note:** {tol.notes}\n")

            parts.append("## Proof of Origin Requirements\n")
            proof = agreement_rules.proof_requirements
            proofs_str = ", ".join([p.value for p in proof.accepted_proofs])
            parts.append(f"**Accepted proofs:** {proofs_str}\n")
            if proof.approved_exporter_threshold_eur:
                parts.append(
                    f"**Threshold for approved exporter:** "
                    f"EUR {proof.approved_exporter_threshold_eur}\n"
                )
            parts.append(f"**Note:** {proof.notes}\n")

        return "\n".join(parts) if parts else "No specific rules found in database."

    async def _generate_answer(
        self,
        hs_code: str,
        question: str,
        agreement: str,
        context: str,
        language: str = "en",
    ) -> dict:
        """Generate answer using LLM."""

        agreement_display = (
            AGREEMENT_NAMES.get(agreement, agreement)
            if agreement
            else "Not specified — consider all relevant agreements"
        )

        prompt = build_origin_llm_prompt(
            hs_code=hs_code,
            question=question,
            agreement_display=agreement_display,
            context=context,
            language=language,
        )

        response = await self.llm.generate(
            prompt=prompt,
            system=ORIGIN_SYSTEM_PROMPT,
            temperature=0.1,
        )
        return parse_origin_llm_response(response, logger=logger)

    # =========================================================================
    # ORIG-009: Trade-direction-aware entry point
    # =========================================================================

    def _build_request_evidence_checklist(
        self,
        request: OriginRequest,
        agreement_slug: str,
        accepted_proofs: list[str],
    ) -> OriginEvidenceChecklistView | None:
        """Build a checklist from structured request evidence when available.

        Args:
            request: Origin flow request.
            agreement_slug: Resolved agreement slug.
            accepted_proofs: Accepted proof types for the agreement.

        Returns:
            UI-safe checklist view, or ``None`` when the request has no
            structured evidence that needs checklist rendering.
        """

        if not request.cumulation_applied and request.evidence is None:
            return None

        manufacturing_operations = _manufacturing_operations_from_request(request)
        supplier_declarations_available = _supplier_declarations_available_from_request(request)
        transport_requirement_satisfied = has_confirmed_transport_or_non_manipulation_evidence(request)
        direct_transport_evidence = _direct_transport_evidence_from_request(request)
        claim = (
            CumulationClaim(
                applied=True,
                cumulation_type=CumulationType(request.cumulation_type)
                if request.cumulation_type
                else None,
                supplier_declarations_available=supplier_declarations_available,
                partner_origin_proof_available=request.cumulation_partner_proof_available,
                pem_rule_compatibility_confirmed=request.pem_rule_compatibility_confirmed,
                long_term_supplier_declaration_available=request.long_term_supplier_declaration_available,
                repeated_supplies=request.repeated_supplies,
            )
            if request.cumulation_applied
            else None
        )

        checklist = build_origin_evidence_checklist(
            OriginEvidenceChecklistRequest(
                evaluation_request=DeterministicOriginEvaluationRequest(
                    hs_code=request.hs_code,
                    rule_text="Wholly obtained.",
                    agreement_slug=agreement_slug,
                    agreement_name=AGREEMENT_NAMES.get(agreement_slug, agreement_slug),
                    product_value=request.exw_price,
                    value_basis="exw" if request.exw_price is not None else "unknown",
                    materials=[],
                    manufacturing_operations=manufacturing_operations,
                    bom_complete=True,
                    is_wholly_obtained=True,
                    cumulation=claim,
                ),
                supplier_declarations_available=supplier_declarations_available,
                proof_of_origin_available=request.proof_of_origin_available,
                proof_of_origin_type=request.proof_of_origin_type,
                accepted_proofs=accepted_proofs,
                direct_transport=True if transport_requirement_satisfied else request.direct_transport,
                direct_transport_evidence=direct_transport_evidence,
                cumulation_type=CumulationType(request.cumulation_type)
                if request.cumulation_type
                else None,
                cumulation_partner_proof_available=request.cumulation_partner_proof_available,
                pem_rule_compatibility_confirmed=request.pem_rule_compatibility_confirmed,
                long_term_supplier_declaration_available=request.long_term_supplier_declaration_available,
                repeated_supplies=request.repeated_supplies,
                language=request.language,
            )
        )
        return origin_evidence_checklist_to_view(checklist)

    def _evidence_checklist_blocks_preference(
        self,
        checklist: OriginEvidenceChecklistView | None,
    ) -> bool:
        """Return whether a checklist prevents confident preference.

        Args:
            checklist: UI-safe origin evidence checklist view.

        Returns:
            ``True`` when blocking evidence is missing or needs review.
        """

        return bool(checklist is not None and checklist.can_claim_preference is not True)

    async def _build_request_evidence_pack(
        self,
        request: OriginRequest,
        agreement_slug: str,
        agreement_name: str,
        accepted_proofs: list[str],
    ) -> OriginClaimEvidencePack:
        """Build filing-prep origin evidence requirements for a request.

        Args:
            request: Origin flow request.
            agreement_slug: Resolved agreement slug.
            agreement_name: Human-readable agreement name.
            accepted_proofs: Accepted proof types for the agreement.

        Returns:
            Origin claim evidence pack for proof, authorization, and transport.
        """

        return await OriginClaimRequirementService(
            content_repository=self.content_repo,
        ).build_evidence_pack(
            OriginClaimEvidencePackRequest(
                agreement_slug=agreement_slug,
                agreement_name=agreement_name,
                source_country=request.partner_country,
                destination_market="EU" if request.trade_direction == "import" else request.partner_country,
                hs_code=request.hs_code,
                accepted_proofs=accepted_proofs,
                proof_available=request.proof_of_origin_available,
                proof_type=request.proof_of_origin_type,
                direct_transport=True
                if has_confirmed_transport_or_non_manipulation_evidence(request)
                else request.direct_transport,
                direct_transport_evidence=_direct_transport_evidence_from_request(request),
            )
        )

    async def _run_non_pref_alongside(
        self,
        request: OriginRequest,
        label_prefix: str,
    ) -> NonPreferentialResult:
        """Run non-preferential origin assessment (MVP-206 always-run).

        Called alongside preferential determination so that
        ``OriginFlowResult.non_preferential_result`` is populated regardless
        of whether preferential status is confirmed.

        Args:
            request: The origin request with product/country info.
            label_prefix: Context label (e.g. "import" or "export").

        Returns:
            NonPreferentialResult from the Art. 60 LLM call.
        """
        try:
            return await determine_non_preferential_origin(
                product_description=f"HS {request.hs_code} ({label_prefix}) from/to {request.partner_country}",
                hs_code=request.hs_code,
                manufacturing_description=request.manufacturing_description or "",
                bom=str(request.bom_provided) if request.bom_provided else None,
                source_country=request.partner_country or None,
                language=request.language or "en",
            )
        except Exception as e:
            log_safe_event(logger, logging.WARNING, "origin.non_preferential_assessment_failed", error=e)
            language = request.language or "en"
            return NonPreferentialResult(
                origin_country="undetermined",
                origin_country_name="Undetermined",
                rule_applied=localized_message("origin.llm_failed_rule", language),
                processing_assessment=localized_message("origin.llm_failed_processing", language),
                is_substantial=False,
                confidence="low",
                confidence_reasoning=f"{localized_message('origin.llm_failed_processing', language)}: {e}",
                explanation=localized_message("origin.failure_fallback", language),
                art_61_check="",
            )

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Top-level entry point for structured origin determination.

        Delegates to ``_import_flow`` or ``_export_flow`` based on
        ``request.trade_direction``.  Both Chat and Batch callers should use
        this method rather than ``query()`` directly.
        """
        if request.trade_direction == "import":
            result = await self._import_flow(request)
        else:
            result = await self._export_flow(request)
        record_metric_tag(
            "origin.flow_step",
            import_flow_step(result) if result.trade_direction == "import" else result.status,
        )
        return result

    async def _import_flow(self, request: OriginRequest) -> OriginFlowResult:
        """Handle the import trade direction (ORIG-010).

        Decision tree:
        Step 1 — Agreement check: Resolve partner_country → agreement slug.
                 No agreement → no_agreement (final).
        Step 2 — Proof check: proof_of_origin_available is None → proof_required.
        Step 3a — Proof exists: proof_of_origin_available=True → preferential (final).
        Step 3b — No proof & consult not answered: consult_if_no_proof is None → consult_offered.
        Step 4a — User declines consult: consult_if_no_proof=False → non_preferential (final).
        Step 4b — User accepts consult: consult_if_no_proof=True → run PSR analysis → return origin_result.
        """
        if not request.partner_country:
            return OriginFlowResult(
                status="requires_more_info",
                trade_direction="import",
                next_field="partner_country",
                next_question=(
                    "От коя държава са стоките?"
                    if _is_bg(request.language)
                    else "Which country are the goods originating from?"
                ),
                explanation="Partner country (origin) is required to determine the applicable agreement.",
            )

        agreement_slug, warnings = self._resolve_agreement(request)
        if agreement_slug is None:
            # MVP-206: Run non-preferential origin assessment alongside
            np_result = await determine_non_preferential_origin(
                product_description=f"HS {request.hs_code} from {request.partner_country}",
                hs_code=request.hs_code,
                manufacturing_description=request.manufacturing_description or "",
                bom=str(request.bom_provided) if request.bom_provided else None,
                source_country=request.partner_country or None,
                language=request.language or "en",
            )
            return OriginFlowResult(
                status="no_agreement",
                trade_direction="import",
                warnings=self._dedupe_warnings(warnings),
                explanation=(
                    f"No preferential agreement with {request.partner_country}. "
                    "Non-preferential origin applies."
                ),
                non_preferential_result=np_result,
            )

        agreement_name = AGREEMENT_NAMES.get(agreement_slug, agreement_slug)
        agreement_rules = get_agreement_rules(agreement_slug)
        accepted_proofs: list[str] = []
        if agreement_rules:
            accepted_proofs = [
                p.value for p in agreement_rules.proof_requirements.accepted_proofs
            ]

        # Step 2 — Proof check
        if request.proof_of_origin_available is None:
            proofs_list = (
                ", ".join(accepted_proofs) if accepted_proofs else "proof of origin"
            )
            return OriginFlowResult(
                status="proof_required",
                trade_direction="import",
                agreement=agreement_name,
                next_field="proof_of_origin_available",
                next_question=(
                    (
                        f"Приети доказателства по {agreement_name}: {proofs_list}. "
                        "Разполагате ли с някое от тях?"
                    )
                    if _is_bg(request.language)
                    else (
                        f"Accepted proofs under {agreement_name}: {proofs_list}. "
                        "Do you hold any of these?"
                    )
                ),
                accepted_proofs=accepted_proofs,
                warnings=self._dedupe_warnings(warnings),
                explanation=f"Agreement found: {agreement_name}. Preferential treatment requires valid proof of origin.",
            )

        # Step 3a — Proof exists → check direct transport before confirming preferential
        if request.proof_of_origin_available:
            transport_requirement_satisfied = has_confirmed_transport_or_non_manipulation_evidence(request)
            transport_requirement_claimed = (
                transport_requirement_satisfied
                or (
                    request.origin_decision_channel == "chat_advisory"
                    and has_claimed_transport_or_non_manipulation_evidence(request)
                )
            )
            # MVP-205: Direct transport question (UCC Art. 71(1) condition)
            if request.direct_transport is None and not transport_requirement_claimed:
                return OriginFlowResult(
                    status="direct_transport_required",
                    trade_direction="import",
                    agreement=agreement_name,
                    next_field="direct_transport",
                    next_question=(
                        (
                            f"Пътуваха ли стоките директно от {request.partner_country} до ЕС? "
                            "Директният транспорт или транзитът без въвеждане в свободно "
                            "обращение е необходим за прилагане на преференциален произход."
                        )
                        if _is_bg(request.language)
                        else (
                            f"Did the goods travel directly from {request.partner_country} to the EU? "
                            "Direct transport (or transhipment without entering customs) is required "
                            "for preferential origin to apply."
                        )
                    ),
                    accepted_proofs=accepted_proofs,
                    warnings=self._dedupe_warnings(warnings),
                    explanation=(
                        "Under most EU FTAs, goods must be transported directly from the partner "
                        "country to the EU customs territory. Transit through third countries "
                        "requires non-manipulation evidence."
                    ),
                )

            # MVP-206: Run non-preferential alongside preferential confirmation
            np_result = await self._run_non_pref_alongside(request, "import")
            evidence_checklist = self._build_request_evidence_checklist(
                request,
                agreement_slug,
                accepted_proofs,
            )
            evidence_pack = await self._build_request_evidence_pack(
                request,
                agreement_slug,
                agreement_name,
                accepted_proofs,
            )

            # Direct transport or confirmed non-manipulation evidence -> preferential
            if transport_requirement_claimed:
                if (
                    transport_requirement_satisfied
                    and self._evidence_checklist_blocks_preference(evidence_checklist)
                ):
                    return OriginFlowResult(
                        status="requires_more_info",
                        trade_direction="import",
                        agreement=agreement_name,
                        next_field=(
                            evidence_pack.missing_evidence[0]
                            if evidence_pack.missing_evidence
                            else "origin_evidence"
                        ),
                        next_question=(
                            (
                                "Предоставете липсващото доказателство за произход, преди "
                                f"да претендирате преференциално третиране по {agreement_name}."
                            )
                            if _is_bg(request.language)
                            else (
                                "Provide the missing origin evidence before claiming "
                                f"preferential treatment under {agreement_name}."
                            )
                        ),
                        accepted_proofs=accepted_proofs,
                        warnings=self._dedupe_warnings(
                            [
                                *warnings,
                                "Missing or review-required origin evidence prevents a confident preferential-origin claim."
                            ]
                        ),
                        explanation=(
                            "Proof and transport/non-manipulation evidence are present, but the origin evidence "
                            "pack or checklist still has blocking items."
                        ),
                        non_preferential_result=np_result,
                        evidence_checklist=evidence_checklist,
                        origin_evidence_pack=evidence_pack,
                    )
                transport_explanation = (
                    f"travelled directly from {request.partner_country}"
                    if request.direct_transport is True
                    else f"met the non-manipulation evidence requirement for goods from {request.partner_country}"
                )
                if not transport_requirement_satisfied:
                    transport_explanation = (
                        "has user-claimed non-manipulation evidence for goods "
                        f"from {request.partner_country}, pending document review"
                    )
                return OriginFlowResult(
                    status="preferential",
                    trade_direction="import",
                    agreement=agreement_name,
                    accepted_proofs=accepted_proofs,
                    warnings=self._dedupe_warnings(warnings),
                    explanation=(
                        f"Proof of origin is available under {agreement_name} and goods "
                        f"{transport_explanation}. "
                        "Preferential tariff treatment applies."
                    ),
                    non_preferential_result=np_result,
                    evidence_checklist=evidence_checklist,
                    origin_evidence_pack=evidence_pack,
                )

            # Goods transited through third country -> non-manipulation evidence required
            transport_warning = (
                "Preferential status requires non-manipulation evidence "
                "(single transport doc / customs certificate). "
                "Verify before declaring."
            )
            return OriginFlowResult(
                status="requires_more_info",
                trade_direction="import",
                agreement=agreement_name,
                next_field="direct_transport_or_non_manipulation",
                next_question=(
                    (
                        "Предоставете доказателство за неманипулация за транзитния маршрут, "
                        "например единен транспортен документ или удостоверение за митнически контрол."
                    )
                    if _is_bg(request.language)
                    else (
                        "Provide non-manipulation evidence for the transit route, "
                        "such as a single transport document or customs-control certificate."
                    )
                ),
                accepted_proofs=accepted_proofs,
                warnings=self._dedupe_warnings([*warnings, transport_warning]),
                explanation=(
                    f"Proof of origin is available under {agreement_name}, but goods "
                    f"did not travel directly from {request.partner_country}. "
                    "Preferential tariff treatment cannot be confirmed until "
                    "non-manipulation evidence is reviewed."
                ),
                non_preferential_result=np_result,
                evidence_checklist=evidence_checklist,
                origin_evidence_pack=evidence_pack,
            )

        # Step 3b — No proof, consult not yet answered
        if request.consult_if_no_proof is None:
            return OriginFlowResult(
                status="consult_offered",
                trade_direction="import",
                agreement=agreement_name,
                next_field="consult_if_no_proof",
                next_question=(
                    (
                        "Няма налично доказателство за произход. Стандартните (МНО) ставки "
                        "ще се прилагат, освен ако не намерим алтернативна възможност. "
                        "Искате ли да проучим опции, например последващо доказателство "
                        "или декларация от доставчик?"
                    )
                    if _is_bg(request.language)
                    else (
                        "No proof of origin is available. Standard (MFN) rates will apply unless "
                        "an alternative arrangement can be found. Would you like to explore options "
                        "(e.g., retrospective proof, supplier declaration)?"
                    )
                ),
                accepted_proofs=accepted_proofs,
                warnings=self._dedupe_warnings(warnings),
                explanation="Without proof of origin, preferential rates cannot be claimed.",
            )

        # Step 4a — User declines consult → non_preferential
        if not request.consult_if_no_proof:
            return OriginFlowResult(
                status="non_preferential",
                trade_direction="import",
                agreement=agreement_name,
                accepted_proofs=accepted_proofs,
                warnings=self._dedupe_warnings(warnings),
                explanation=(
                    "No proof of origin available and no consultation requested. "
                    "Standard (MFN) tariff rates apply."
                ),
            )

        # Step 4b — User accepts consult → delegate to ORIG-002 four-step PSR analysis
        question = (
            f"Does HS {request.hs_code} qualify for preferential origin under {agreement_name}? "
            + (
                f"Manufacturing: {request.manufacturing_description}. "
                if request.manufacturing_description
                else ""
            )
            + (
                f"Input HS codes: {', '.join(request.input_hs_codes)}. "
                if request.input_hs_codes
                else ""
            )
            + (
                f"EXW price: {request.exw_price}. "
                if request.exw_price is not None
                else ""
            )
        )
        # MVP-206: Run non-preferential alongside PSR analysis
        origin_result, np_result = await asyncio.gather(
            self.query(
                hs_code=request.hs_code,
                question=question,
                language=request.language or "en",
                origin_request=request,
            ),
            self._run_non_pref_alongside(request, "import"),
        )
        if origin_result.status == "likely_qualifies":
            flow_status = "preferential"
        elif origin_result.status == "likely_does_not_qualify":
            flow_status = "non_preferential"
        else:
            flow_status = "requires_more_info"

        all_warnings = self._dedupe_warnings(
            list(warnings) + list(origin_result.warnings)
        )
        return OriginFlowResult(
            status=flow_status,
            trade_direction="import",
            agreement=agreement_name,
            accepted_proofs=accepted_proofs,
            origin_result=origin_result,
            warnings=all_warnings,
            explanation=origin_result.explanation,
            non_preferential_result=np_result,
        )

    async def _export_flow(self, request: OriginRequest) -> OriginFlowResult:
        """Handle the export trade direction.

        Decision tree:
        1. No partner_country → ask for it.
        2. Resolve agreement slug.
        3. No agreement found → no_agreement (final).
        4. Run PSR via query() (ORIG-002 four-step methodology) →
           - requires_more_info → requires_more_info (propagate with next_field)
           - likely_does_not_qualify → conditions_not_met (final)
           - likely_qualifies → continue to proof check
        5. Conditions met, proof_of_origin_available is None → conditions_met_need_proof,
           next_field="proof_of_origin_available", list accepted proofs.
        6. Has proof (proof_of_origin_available=True) → preferential (final).
        7. No proof (proof_of_origin_available=False) → non_preferential (final) with explanation.
        """
        # Step 1: Check for partner_country
        if not request.partner_country:
            return OriginFlowResult(
                status="requires_more_info",
                trade_direction="export",
                next_field="partner_country",
                next_question=(
                    "За коя държава или пазар се изнасят стоките?"
                    if _is_bg(request.language)
                    else "Which country are the goods being exported to?"
                ),
                explanation="Destination country is required to determine the applicable agreement.",
            )

        # Step 1: Agreement check
        agreement_slug, warnings = self._resolve_agreement(request)
        if agreement_slug is None:
            # MVP-206: Run non-preferential origin assessment alongside
            np_result = await determine_non_preferential_origin(
                product_description=f"HS {request.hs_code} exported to {request.partner_country}",
                hs_code=request.hs_code,
                manufacturing_description=request.manufacturing_description or "",
                bom=str(request.bom_provided) if request.bom_provided else None,
                source_country=request.partner_country or None,
                language=request.language or "en",
            )
            return OriginFlowResult(
                status="no_agreement",
                trade_direction="export",
                warnings=self._dedupe_warnings(warnings),
                explanation=(
                    f"No preferential agreement with {request.partner_country}. "
                    "Preferential origin cannot be granted."
                ),
                non_preferential_result=np_result,
            )

        agreement_name = AGREEMENT_NAMES.get(agreement_slug, agreement_slug)
        agreement_rules = get_agreement_rules(agreement_slug)
        accepted_proofs: list[str] = []
        if agreement_rules:
            accepted_proofs = [
                p.value for p in agreement_rules.proof_requirements.accepted_proofs
            ]

        # Step 2: PSR analysis (ORIG-002 four-step methodology)
        question = (
            f"Does HS {request.hs_code} qualify for preferential origin under {agreement_name} "
            f"for export to {request.partner_country}? "
            + (
                f"Manufacturing: {request.manufacturing_description}. "
                if request.manufacturing_description
                else ""
            )
            + (
                f"Input HS codes: {', '.join(request.input_hs_codes)}. "
                if request.input_hs_codes
                else ""
            )
            + (
                f"EXW price: {request.exw_price}. "
                if request.exw_price is not None
                else ""
            )
        )
        # MVP-206: Run non-preferential alongside PSR analysis
        origin_result, np_result = await asyncio.gather(
            self.query(
                hs_code=request.hs_code,
                question=question,
                language=request.language or "en",
                origin_request=request,
            ),
            self._run_non_pref_alongside(request, "export"),
        )

        # Step 2: requires_more_info - propagate with next_field if available
        if origin_result.status == "requires_more_info":
            # Determine next_field from missing_information or use a sensible default
            next_field = self._determine_next_field_from_missing(
                origin_result.missing_information
            )
            all_warnings = self._dedupe_warnings(
                list(warnings) + list(origin_result.warnings)
            )
            return OriginFlowResult(
                status="requires_more_info",
                trade_direction="export",
                agreement=agreement_name,
                next_field=next_field,
                next_question=self._build_next_question(
                    next_field,
                    agreement_name,
                    request.language,
                ),
                accepted_proofs=accepted_proofs,
                origin_result=origin_result,
                warnings=all_warnings,
                explanation=origin_result.explanation
                or f"Additional information required to complete PSR analysis under {agreement_name}.",
            )

        # Step 3a: Conditions not met
        if origin_result.status == "likely_does_not_qualify":
            all_warnings = self._dedupe_warnings(
                list(warnings) + list(origin_result.warnings)
            )
            return OriginFlowResult(
                status="conditions_not_met",
                trade_direction="export",
                agreement=agreement_name,
                accepted_proofs=accepted_proofs,
                origin_result=origin_result,
                warnings=all_warnings,
                explanation=origin_result.explanation,
            )

        # At this point: origin_result.status == "likely_qualifies"
        # Step 3b & 4: Proof check

        # Step 3b: Conditions met, need to check proof
        if request.proof_of_origin_available is None:
            proofs_hint = f" ({', '.join(accepted_proofs)})" if accepted_proofs else ""
            return OriginFlowResult(
                status="conditions_met_need_proof",
                trade_direction="export",
                agreement=agreement_name,
                next_field="proof_of_origin_available",
                next_question=(
                    (
                        f"Продуктово-специфичните правила са изпълнени по {agreement_name}. "
                        "Разполагате ли с доказателство за произход, за да претендирате "
                        f"преференциално третиране?{proofs_hint}"
                    )
                    if _is_bg(request.language)
                    else (
                        f"Product-specific rules are met under {agreement_name}. "
                        f"Do you have proof of origin available to claim preferential treatment?"
                        f"{proofs_hint}"
                    )
                ),
                accepted_proofs=accepted_proofs,
                origin_result=origin_result,
                warnings=self._dedupe_warnings(
                    list(warnings) + list(origin_result.warnings)
                ),
                explanation=(
                    f"Product-specific rules (PSR) are met under {agreement_name}. "
                    "To claim preference on export, you must have the appropriate proof of origin "
                    f"({', '.join(accepted_proofs) if accepted_proofs else 'see agreement'})."
                ),
            )

        # Step 4a: Has proof → preferential
        if request.proof_of_origin_available:
            all_warnings = self._dedupe_warnings(
                list(warnings) + list(origin_result.warnings)
            )
            return OriginFlowResult(
                status="preferential",
                trade_direction="export",
                agreement=agreement_name,
                accepted_proofs=accepted_proofs,
                origin_result=origin_result,
                warnings=all_warnings,
                explanation=(
                    f"Goods qualify for preferential origin under {agreement_name} "
                    "and proof of origin is available. Preferential treatment can be claimed at destination."
                ),
                non_preferential_result=np_result,
            )

        # Step 4b: No proof → non_preferential
        all_warnings = self._dedupe_warnings(
            list(warnings) + list(origin_result.warnings)
        )
        return OriginFlowResult(
            status="non_preferential",
            trade_direction="export",
            agreement=agreement_name,
            accepted_proofs=accepted_proofs,
            origin_result=origin_result,
            warnings=all_warnings,
            explanation=(
                "Goods meet origin rules but preferential treatment cannot be "
                "claimed without valid proof of origin."
            ),
        )

    def _determine_next_field_from_missing(self, missing_information: list[str]) -> str:
        """Determine the next_field to request based on missing information."""
        if not missing_information:
            return "manufacturing_description"

        # Map common missing information to field names
        missing_text = " ".join(missing_information).lower()

        if "bom" in missing_text or "bill of materials" in missing_text:
            return "bom_provided"
        if (
            "manufacturing" in missing_text
            or "production" in missing_text
            or "process" in missing_text
        ):
            return "manufacturing_description"
        if (
            "hs code" in missing_text
            or "input" in missing_text
            or "tariff" in missing_text
        ):
            return "input_hs_codes"
        if "price" in missing_text or "exw" in missing_text or "value" in missing_text:
            return "exw_price"

        # Default to manufacturing_description
        return "manufacturing_description"

    def _build_next_question(
        self,
        next_field: str,
        agreement_name: str,
        language: str | None = None,
    ) -> str:
        """Build a human-readable question for the next required field."""
        if _is_bg(language):
            questions = {
                "bom_provided": (
                    "Предоставете списък на материалите (BOM) с произход и стойност "
                    "за всички компоненти и материали, използвани в производството."
                ),
                "manufacturing_description": (
                    "Опишете производствените или преработвателните стъпки, приложени "
                    f"върху продукта за износ по {agreement_name}."
                ),
                "input_hs_codes": (
                    "Предоставете HS кодовете на всички непроизходящи входящи "
                    "материали или компоненти, използвани в производството."
                ),
                "exw_price": "Предоставете EXW стойността на готовия продукт в EUR.",
            }
            return questions.get(
                next_field, "Предоставете допълнителната информация, необходима за произхода."
            )

        questions = {
            "bom_provided": (
                "Please provide the bill of materials (BOM) with origin and value breakdown "
                "for all components and materials used in production."
            ),
            "manufacturing_description": (
                "Please describe the manufacturing or processing steps applied to the product "
                f"for export under {agreement_name} (e.g., 'assembled from imported components', "
                "'wholly manufactured')."
            ),
            "input_hs_codes": (
                "Please provide the HS codes of all non-originating input materials/components "
                "used in the production of this product."
            ),
            "exw_price": (
                "Please provide the EXW (ex-works) price of the finished product in EUR."
            ),
        }
        return questions.get(
            next_field, "Please provide the additional information required."
        )

    def _resolve_agreement(
        self, request: OriginRequest
    ) -> tuple[str | None, list[str]]:
        """Resolve the agreement slug for a request.

        Uses ``request.agreement_slug`` if explicitly set; otherwise extracts
        it from ``request.partner_country`` via ``_extract_agreement()``.
        """
        if request.agreement_slug:
            agreement_slug = request.agreement_slug
            warnings: list[str] = []
        else:
            agreement_slug, warnings = self._extract_agreement(request.partner_country)
        warnings.extend(self._content_diagnostic_warnings(agreement_slug))
        return agreement_slug, self._dedupe_warnings(warnings)
