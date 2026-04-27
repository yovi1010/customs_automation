"""
Session management and main CustomsAssistant orchestrator.
"""

import uuid
import logging
import threading
import warnings
from typing import Optional
from datetime import datetime, timedelta

from customs_assistant.core.models import (
    Item, SessionState, SessionStage, AssistantResponse,
    ClassificationResult, OriginResult, ECJRuling,
)
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.origin.engine import OriginEngine
from customs_assistant.valuation.orchestrator import ValuationOrchestrator

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.context_extractor import ContextExtractor
from customs_assistant.core.response_formatter import ResponseFormatter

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
        self.origin_engine = OriginEngine()
        self.valuation_orchestrator = ValuationOrchestrator()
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
            response_formatter=self.response_formatter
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
    
    def get_session(self, session_id: str) -> Optional[SessionState]:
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
        image_base64: Optional[str] = None,
        language: str = "en",
        active_tab: str = "classification",
    ) -> AssistantResponse:
        """
        Process a user message and advance the workflow.

        Args:
            session_id: Session identifier
            message: User's text message
            image_base64: Optional product image
            language: Language code ('en' or 'bg')
            active_tab: Which UI tab is active ('classification', 'origin', 'valuation')

        Returns:
            AssistantResponse with results and next steps
        """
        session = self.get_session(session_id)
        if not session:
            session_id = self.create_session()
            session = self.get_session(session_id)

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
            _stage_order = {
                SessionStage.GREETING: 0,
                SessionStage.CLASSIFICATION: 1,
                SessionStage.ECJ_SEARCH: 1,
                SessionStage.ORIGIN: 2,
                SessionStage.VALUATION: 3,
                SessionStage.COMPLETE: 4,
            }
            tab_stage = _tab_stage.get(active_tab, SessionStage.CLASSIFICATION)

            # Allow the tab to override the session stage when:
            #  1. Session is still in GREETING (honour the tab directly), OR
            #  2. The target tab is forward from the current stage (forward
            #     transition, e.g. classification → origin → valuation), OR
            #  3. The session is COMPLETE and the user is starting fresh on
            #     any tab.
            # This prevents accidental backward jumps (e.g. origin →
            # classification) that would discard progress, while still
            # allowing explicit "start fresh" actions to work.
            current_order = _stage_order.get(session.stage, 0)
            target_order = _stage_order.get(tab_stage, 0)
            if (
                session.stage == SessionStage.GREETING
                or target_order > current_order
                or session.stage == SessionStage.COMPLETE
            ):
                session.stage = tab_stage

            effective_stage = session.stage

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
    ) -> list[ECJRuling]:
        """Search for relevant ECJ rulings."""
        return await self.ecj_search.search(taric_code, product_description)
    
    async def query_origin(
        self,
        hs_code: str,
        question: str,
        language: str = "en",
    ) -> OriginResult:
        """Directly query origin without session management.

        Uses OriginEngine.query() for a lightweight origin check.
        For the full state-machine origin workflow, use process_message()
        with the origin tab.
        """
        return await self.origin_engine.query(hs_code, question, language=language)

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
