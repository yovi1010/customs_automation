"""
Session management and main CustomsAssistant orchestrator.
"""

import logging
import threading
import uuid
import warnings
from datetime import datetime, timedelta
from typing import cast

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.context_extractor import ContextExtractor
from customs_assistant.core.conversation import ConversationHandler, detect_revision_intent
from customs_assistant.core.models import (
    AssistantResponse,
    ClassificationResult,
    ECJRuling,
    Item,
    OriginResult,
    RevisionDomain,
    SessionStage,
    SessionState,
)
from customs_assistant.core.response_formatter import ResponseFormatter
from customs_assistant.core.services import OriginService, ValuationService

logger = logging.getLogger(__name__)


class CustomsAssistant:
    """
    Main orchestrator for end-to-end customs workflow.
    
    Flow:
    1. Classification: User describes item → TARIC code
    2. ECJ Search: Find relevant court rulings (parallel)
    3. Origin: Determine preferential origin eligibility
    4. Valuation: Calculate customs value (future)
    """

    def __init__(self, data_path: str = None):
        """Initialize the assistant with all engines."""
        self.classifier = TARICClassifier(data_path=data_path)
        self.ecj_search = ECJSearchEngine()
        self.origin_service = OriginService()
        self.valuation_service = ValuationService()
        self.origin_engine = self.origin_service.engine
        self.valuation_orchestrator = self.valuation_service.orchestrator
        self.sessions: dict[str, SessionState] = {}
        self._lock = threading.Lock()
        self._session_locks: dict[str, threading.Lock] = {}

        self.context_extractor = ContextExtractor()
        self.response_formatter = ResponseFormatter()
        self.conversation_handler = ConversationHandler(
            classifier=self.classifier,
            ecj_search=self.ecj_search,
            origin_engine=self.origin_engine,
            valuation_orchestrator=self.valuation_orchestrator,
            context_extractor=self.context_extractor,
            response_formatter=self.response_formatter,
            origin_service=self.origin_service,
            valuation_service=self.valuation_service,
        )

    def _cleanup_stale_sessions(self, max_age_hours: int = 2):
        """Remove sessions older than max_age_hours."""
        cutoff_time = datetime.now() - timedelta(hours=max_age_hours)
        with self._lock:
            stale_keys = [
                sid for sid, session in self.sessions.items()
                if session.last_accessed < cutoff_time
            ]
            for sid in stale_keys:
                del self.sessions[sid]
                if sid in self._session_locks:
                    del self._session_locks[sid]
            if stale_keys:
                logger.info(f"Cleaned up {len(stale_keys)} stale sessions.")

    def create_session(self) -> str:
        """Create a new session and return its ID."""
        self._cleanup_stale_sessions()
        session_id = str(uuid.uuid4())
        with self._lock:
            self.sessions[session_id] = SessionState(session_id=session_id)
            self._session_locks[session_id] = threading.Lock()
        return session_id

    def ensure_session(self, session_id: str) -> SessionState:
        """Return a session for an externally owned session ID.

        Args:
            session_id: HTTP/browser session identifier supplied by the app layer.

        Returns:
            Existing or newly created session state keyed by ``session_id``.

        Raises:
            ValueError: If ``session_id`` is empty.
        """

        if not session_id:
            raise ValueError("session_id is required")
        self._cleanup_stale_sessions()
        with self._lock:
            session = self.sessions.get(session_id)
            if session is None:
                session = SessionState(session_id=session_id)
                self.sessions[session_id] = session
                self._session_locks[session_id] = threading.Lock()
            session.last_accessed = datetime.now()
            return session

    def clear_session(self, session_id: str) -> None:
        """Remove one assistant session by ID.

        Args:
            session_id: HTTP/browser session identifier to clear.

        Returns:
            None.

        Raises:
            None.
        """

        if not session_id:
            return
        with self._lock:
            self.sessions.pop(session_id, None)
            self._session_locks.pop(session_id, None)

    def get_session(self, session_id: str) -> SessionState | None:
        """Get session by ID."""
        with self._lock:
            session = self.sessions.get(session_id)
            if session:
                session.last_accessed = datetime.now()
            return session

    async def process_message(
        self,
        session_id: str,
        message: str,
        image_base64: str | None = None,
        language: str = "en",
        active_tab: str | None = None,
    ) -> AssistantResponse:
        """
        Process a user message and advance the workflow.

        Args:
            session_id: Session identifier
            message: User's text message
            image_base64: Optional product image
            language: Language code ('en' or 'bg')
            active_tab: Which UI tab is active ('classification', 'origin', 'valuation').
                When omitted, the current session stage is preserved for API callers.

        Returns:
            AssistantResponse with results and next steps
        """
        if not session_id:
            session_id = self.create_session()
            session = self.get_session(session_id)
        else:
            session = self.ensure_session(session_id)

        with self._lock:
            if session_id not in self._session_locks:
                self._session_locks[session_id] = threading.Lock()
            session_lock = self._session_locks[session_id]

        with session_lock:
            # Add message to history
            session.messages.append({"role": "user", "content": message})

            # Update session language
            session.language = language

            # Extract context from message (countries, agreements, etc.)
            self.context_extractor.extract_context(session, message)

            # Override the effective stage based on the active UI tab so that
            # the AI stays scoped to the tab the user is looking at.
            _tab_stage = {
                "classification": SessionStage.CLASSIFICATION,
                "origin": SessionStage.ORIGIN,
                "valuation": SessionStage.VALUATION,
            }
            _stage_tab = {
                SessionStage.CLASSIFICATION: "classification",
                SessionStage.ECJ_SEARCH: "classification",
                SessionStage.ORIGIN: "origin",
                SessionStage.VALUATION: "valuation",
                SessionStage.COMPLETE: "valuation",
            }
            if active_tab is None:
                active_tab = _stage_tab.get(session.stage, "classification")
            tab_stage = _tab_stage.get(active_tab, SessionStage.CLASSIFICATION)
            domain = cast(
                "RevisionDomain",
                active_tab if active_tab in _tab_stage else "classification",
            )
            session.last_revision_intent = detect_revision_intent(
                session,
                message,
                domain,
            )
            session.stage = tab_stage
            effective_stage = tab_stage

            match effective_stage:
                case SessionStage.GREETING:
                    return await self.conversation_handler.handle_greeting(session, message, image_base64)
                case SessionStage.CLASSIFICATION:
                    return await self.conversation_handler.handle_classification(session, message, image_base64)
                case SessionStage.ORIGIN:
                    return await self.conversation_handler.handle_origin(session, message)
                case SessionStage.VALUATION:
                    return await self.conversation_handler.handle_valuation(session, message)
                case _:
                    return AssistantResponse(
                        stage=session.stage,
                        message="Session complete. Start a new session for another query.",
                    )

    # ========================================================================
    # Convenience methods for direct use (without session management)
    # ========================================================================

    async def classify(
        self,
        description: str,
        material: str = None,
        intended_use: str = None,
        image_base64: str = None,
    ) -> ClassificationResult:
        """Directly classify an item without session management."""
        item = Item(
            description=description,
            material=material,
            intended_use=intended_use,
            image_base64=image_base64,
        )
        return await self.classifier.classify(item)

    async def search_ecj(
        self,
        taric_code: str,
        product_description: str,
        language: str = "en",
    ) -> list[ECJRuling]:
        """Search for relevant ECJ rulings."""
        return await self.ecj_search.search(taric_code, product_description, language=language)

    async def query_origin(
        self,
        hs_code: str,
        question: str,
        language: str = "en",
    ) -> OriginResult:
        """Directly query origin without session management.

        Uses OriginService.query() for a lightweight origin check.
        For the full state-machine origin workflow, use process_message()
        with the origin tab.
        """
        return await self.origin_service.query(hs_code, question, language=language)

    async def determine_origin(
        self,
        hs_code: str,
        question: str,
        language: str = "en",
    ) -> OriginResult:
        """Deprecated: Use query_origin() instead."""
        warnings.warn(
            "CustomsAssistant.determine_origin() is deprecated, use query_origin() instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return await self.query_origin(hs_code, question, language=language)
