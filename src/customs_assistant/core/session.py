"""
Session management and main CustomsAssistant orchestrator.
"""

import uuid
import logging
from typing import Optional

from customs_assistant.core.models import (
    Item, SessionState, SessionStage, AssistantResponse,
    ClassificationResult, OriginResult, ECJRuling,
)
from customs_assistant.core.llm_providers import get_llm_provider, get_search_provider
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.origin.engine import OriginEngine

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
        self.sessions: dict[str, SessionState] = {}
    
    def create_session(self) -> str:
        """Create a new session and return its ID."""
        session_id = str(uuid.uuid4())
        self.sessions[session_id] = SessionState(session_id=session_id)
        return session_id
    
    def get_session(self, session_id: str) -> Optional[SessionState]:
        """Get session by ID."""
        return self.sessions.get(session_id)
    
    async def process_message(
        self,
        session_id: str,
        message: str,
        image_base64: Optional[str] = None,
    ) -> AssistantResponse:
        """
        Process a user message and advance the workflow.
        
        Args:
            session_id: Session identifier
            message: User's text message
            image_base64: Optional product image
            
        Returns:
            AssistantResponse with results and next steps
        """
        session = self.get_session(session_id)
        if not session:
            session_id = self.create_session()
            session = self.get_session(session_id)
        
        # Add message to history
        session.messages.append({"role": "user", "content": message})
        
        match session.stage:
            case SessionStage.CLASSIFICATION:
                return await self._handle_classification(session, message, image_base64)
            case SessionStage.ORIGIN:
                return await self._handle_origin(session, message)
            case SessionStage.VALUATION:
                return await self._handle_valuation(session, message)
            case _:
                return AssistantResponse(
                    stage=session.stage,
                    message="Session complete. Start a new session for another query.",
                )
    
    async def _handle_classification(
        self,
        session: SessionState,
        message: str,
        image_base64: Optional[str] = None,
    ) -> AssistantResponse:
        """Handle classification stage."""
        
        # Create or update item
        if session.item is None:
            session.item = Item(description=message, image_base64=image_base64)
        else:
            # User is answering a clarification question
            session.item.description += f" {message}"
        
        # Run classification
        result = await self.classifier.classify(session.item)
        
        # Check if clarification needed
        if result.needs_clarification:
            return AssistantResponse(
                stage=SessionStage.CLASSIFICATION,
                message=result.clarification_question,
                needs_input=True,
                input_prompt=result.clarification_question,
            )
        
        # Classification complete - search ECJ in parallel
        session.classification = result
        ecj_rulings = await self.ecj_search.search(
            taric_code=result.taric_code,
            product_description=session.item.description,
        )
        session.ecj_rulings = ecj_rulings
        
        # Advance to origin stage
        session.stage = SessionStage.ORIGIN
        
        # Build response message
        msg = self._format_classification_result(result, ecj_rulings)
        
        return AssistantResponse(
            stage=SessionStage.ORIGIN,
            message=msg,
            classification=result,
            ecj_rulings=ecj_rulings,
            needs_input=True,
            input_prompt="Would you like to check preferential origin for a specific trade agreement? "
                        "Please specify the country of origin and agreement (e.g., 'EU-UK TCA', 'PEM Convention').",
        )
    
    async def _handle_origin(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """Handle origin determination stage."""
        
        if message.lower() in ["skip", "no", "n"]:
            session.stage = SessionStage.VALUATION
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message="Skipping origin determination. "
                        "Would you like to calculate customs value? Upload an invoice or provide value details.",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                needs_input=True,
                input_prompt="Provide invoice details or type 'skip' to finish.",
            )
        
        # Query origin engine
        hs_code_6 = session.classification.taric_code[:6] if session.classification else None
        
        origin_result = await self.origin_engine.query(
            hs_code=hs_code_6,
            question=message,
        )
        session.origin = origin_result
        
        # Advance to valuation
        session.stage = SessionStage.VALUATION
        
        msg = self._format_origin_result(origin_result)
        
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=msg,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=origin_result,
            needs_input=True,
            input_prompt="Would you like to calculate customs value? Provide invoice details or type 'skip' to finish.",
        )
    
    async def _handle_valuation(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """Handle valuation stage (placeholder for now)."""
        
        if message.lower() in ["skip", "no", "n"]:
            session.stage = SessionStage.COMPLETE
            return AssistantResponse(
                stage=SessionStage.COMPLETE,
                message="Session complete. Here's your full customs analysis.",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
            )
        
        # Placeholder - valuation not yet implemented
        session.stage = SessionStage.COMPLETE
        return AssistantResponse(
            stage=SessionStage.COMPLETE,
            message="Valuation module coming soon. Session complete with classification and origin.",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
        )
    
    def _format_classification_result(
        self,
        result: ClassificationResult,
        ecj_rulings: list[ECJRuling],
    ) -> str:
        """Format classification result for display."""
        lines = [
            f"## Classification Result",
            f"",
            f"**TARIC Code:** {result.taric_code_formatted}",
            f"**Description:** {result.description}",
            f"**Confidence:** {result.confidence.value}",
            f"",
            f"### Reasoning",
            result.reasoning,
        ]
        
        if result.alternatives:
            lines.append("")
            lines.append("### Alternatives Considered")
            for alt in result.alternatives:
                lines.append(f"- {alt.code}: {alt.description} - {alt.reason_rejected}")
        
        if ecj_rulings:
            lines.append("")
            lines.append("### Relevant ECJ Rulings")
            for ruling in ecj_rulings[:3]:  # Top 3
                lines.append(f"- **{ruling.case_number}**: {ruling.title}")
                lines.append(f"  {ruling.summary[:200]}...")
                if ruling.url:
                    lines.append(f"  [Read more]({ruling.url})")
        
        return "\n".join(lines)
    
    def _format_origin_result(self, result: OriginResult) -> str:
        """Format origin result for display."""
        lines = [
            f"## Origin Determination",
            f"",
            f"**HS Code:** {result.hs_code}",
            f"**Agreement:** {result.agreement}",
            f"**Qualifies for Preferential Treatment:** {result.qualifies_preferential}",
            f"**Confidence:** {result.confidence.value}",
            f"",
            f"### Explanation",
            result.explanation,
        ]
        
        if result.applicable_rules:
            lines.append("")
            lines.append("### Applicable Rules")
            for rule in result.applicable_rules:
                lines.append(f"- {rule.hs_range}: {rule.rule_text[:150]}...")
        
        if result.conditions:
            lines.append("")
            lines.append("### Conditions to Meet")
            for cond in result.conditions:
                lines.append(f"- {cond}")
        
        return "\n".join(lines)
    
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
    
    async def determine_origin(
        self,
        hs_code: str,
        question: str,
    ) -> OriginResult:
        """Directly determine origin without session."""
        return await self.origin_engine.query(hs_code, question)
