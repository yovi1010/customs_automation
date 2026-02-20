"""
Session management and main CustomsAssistant orchestrator.
"""

import uuid
import logging
from datetime import date
from typing import Optional

from customs_assistant.core.models import (
    Item, SessionState, SessionStage, AssistantResponse,
    ClassificationResult, OriginResult, ECJRuling,
    OriginSubStage, ValuationSubStage, ConversationContext,
)
from customs_assistant.core.llm_providers import get_llm_provider, get_search_provider
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.origin.engine import OriginEngine
from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.valuation.models import ValuationInput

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
        language: str = "en",
    ) -> AssistantResponse:
        """
        Process a user message and advance the workflow.
        
        Args:
            session_id: Session identifier
            message: User's text message
            image_base64: Optional product image
            language: Language code ('en' or 'bg')
            
        Returns:
            AssistantResponse with results and next steps
        """
        session = self.get_session(session_id)
        if not session:
            session_id = self.create_session()
            session = self.get_session(session_id)
        
        # Add message to history
        session.messages.append({"role": "user", "content": message})
        
        # Update session language
        session.language = language
        
        # Extract context from message (countries, agreements, etc.)
        self._extract_context(session, message)
        
        match session.stage:
            case SessionStage.GREETING:
                return await self._handle_greeting(session, message, image_base64)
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
    
    def _extract_context(self, session: SessionState, message: str):
        """Extract useful context from user message for smart suggestions."""
        import re
        msg_lower = message.lower()
        ctx = session.conversation_context
        
        # Common country patterns
        country_patterns = {
            'eu': ['eu', 'europe', 'european union'],
            'uk': ['uk', 'united kingdom', 'britain', 'england'],
            'us': ['us', 'usa', 'united states', 'america'],
            'cn': ['china', 'chinese', 'prc'],
            'vn': ['vietnam', 'vietnamese'],
            'jp': ['japan', 'japanese'],
            'kr': ['korea', 'korean', 'south korea'],
            'th': ['thailand', 'thai'],
            'my': ['malaysia', 'malaysian'],
            'in': ['india', 'indian'],
            'tw': ['taiwan', 'taiwanese'],
            'ca': ['canada', 'canadian'],
            'mx': ['mexico', 'mexican'],
            'tr': ['turkey', 'turkish', 'türkiye'],
        }
        
        for code, patterns in country_patterns.items():
            for pattern in patterns:
                if pattern in msg_lower:
                    if code not in ctx.detected_countries:
                        ctx.detected_countries.append(code)
        
        # Trade agreement patterns
        agreement_patterns = {
            'EVFTA': ['evfta', 'eu-vietnam', 'vietnam fta'],
            'EU-UK TCA': ['tca', 'eu-uk', 'brexit'],
            'CETA': ['ceta', 'eu-canada', 'canada fta'],
            'USMCA': ['usmca', 'nafta', 'us-mexico-canada'],
            'PEM': ['pem', 'pan-euro-med', 'pan-european'],
            'GSP': ['gsp', 'generalised system', 'generalized system'],
            'RCEP': ['rcep', 'regional comprehensive'],
        }
        
        for agreement, patterns in agreement_patterns.items():
            for pattern in patterns:
                if pattern in msg_lower:
                    ctx.detected_agreement = agreement
                    break
    
    async def _handle_greeting(
        self,
        session: SessionState,
        message: str,
        image_base64: Optional[str] = None,
    ) -> AssistantResponse:
        """Handle initial greeting - transition to classification."""
        # User's first message is their product description
        session.stage = SessionStage.CLASSIFICATION
        return await self._handle_classification(session, message, image_base64)
    
    async def _handle_classification(
        self,
        session: SessionState,
        message: str,
        image_base64: Optional[str] = None,
    ) -> AssistantResponse:
        """Handle classification stage."""
        
        # Create or update item
        if session.item is None:
            session.item = Item(description=message, image_base64=image_base64, language=session.language)
        else:
            session.item.description += f" {message}"
            session.item.language = session.language  # Update in case language changed
        
        # Add language context to classifier if possible, or just rely on description
        # but for LLM-based classification, we might want to hint the language
        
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
        session.item.taric_code = result.taric_code
        if session.conversation_context.source_country:
            session.item.country_of_origin = session.conversation_context.source_country

        ecj_rulings = await self.ecj_search.search(
            taric_code=result.taric_code,
            product_description=session.item.description,
        )
        session.ecj_rulings = ecj_rulings
        
        # Advance to origin stage
        session.stage = SessionStage.ORIGIN
        session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
        
        # Build response message
        msg = self._format_classification_result(result, ecj_rulings)
        
        # Proactive conversational prompt
        ctx = session.conversation_context
        if session.language == "bg":
            if ctx.detected_countries:
                countries_str = ", ".join(ctx.detected_countries).upper()
                prompt = (
                    f"Забелязах, че споменахте {countries_str}. "
                    f"Искате ли да проверим дали този продукт отговаря на условията за преференциален произход?\n\n"
                    f"**За къде внасяте стоката?** (напр. ЕС, Великобритания, САЩ)"
                )
            else:
                prompt = (
                    "Сега, след като имаме класификацията, искате ли да проверим за преференциален произход? "
                    "За къде внасяте стоката? (напр. Европа, Великобритания, САЩ)\n\n"
                    "Напишете 'skip', за да преминете направо към стойността."
                )
        else:
            if ctx.detected_countries:
                # Smart suggestion based on detected countries
                countries_str = ", ".join(ctx.detected_countries).upper()
                prompt = (
                    f"I noticed you mentioned {countries_str}. "
                    f"Would you like to check if this product qualifies for preferential origin treatment?\n\n"
                    f"**Where are you importing this to?** (e.g., EU, UK, USA)"
                )
            else:
                prompt = (
                    "Now that we have the classification, would you like to check preferential origin eligibility? "
                    "Where are you importing this to? for instance Europe, UK, USA\n\n"
                    "Type skip to go straight to valuation"
                )
        
        return AssistantResponse(
            stage=SessionStage.ORIGIN,
            message=msg,
            classification=result,
            ecj_rulings=ecj_rulings,
            needs_input=True,
            input_prompt=prompt,
        )
    
    async def _handle_origin(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """Handle origin determination stage with conversational sub-stages."""
        
        if message.lower() in ["skip", "no", "n"]:
            return self._transition_to_valuation(session)
        
        ctx = session.conversation_context
        substage = session.origin_substage or OriginSubStage.ASK_TARGET_MARKET
        
        match substage:
            case OriginSubStage.ASK_TARGET_MARKET:
                ctx.target_market = message.strip()
                session.origin_substage = OriginSubStage.ASK_AGREEMENT
                
                # Smart agreement suggestion
                suggestion = self._suggest_agreement(ctx)
                if session.language == "bg":
                    if suggestion:
                        # Translate suggestion part roughly or keep english name if unknown
                        prompt = (
                            f"Разбрах, внос в **{ctx.target_market}**.\n\n"
                            f"{suggestion}\n\n"
                            f"_Или напишете името на споразумението, или 'skip', за да продължите._"
                        )
                    else:
                        prompt = (
                            f"Разбрах, внос в **{ctx.target_market}**.\n\n"
                            f"**Откъде идва продуктът?** (държава на производство/износ)\n\n"
                            f"_Това помага за идентифициране на търговското споразумение._"
                        )
                else:
                    if suggestion:
                        prompt = (
                            f"Got it, importing to **{ctx.target_market}**.\n\n"
                            f"{suggestion}\n\n"
                            f"_Or type the agreement name, or 'skip' to proceed._"
                        )
                    else:
                        prompt = (
                            f"Got it, importing to **{ctx.target_market}**.\n\n"
                            f"**Where is the product coming from?** (country of manufacture/export)\n\n"
                            f"_This helps me identify the relevant trade agreement._"
                        )
                
                return AssistantResponse(
                    stage=SessionStage.ORIGIN,
                    message="",
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    needs_input=True,
                    input_prompt=prompt,
                )
            
            case OriginSubStage.ASK_AGREEMENT:
                # User might provide source country or agreement name
                if ctx.detected_agreement:
                    ctx.trade_agreement = ctx.detected_agreement
                else:
                    # Treat as source country, try to detect agreement
                    ctx.source_country = message.strip()
                    ctx.trade_agreement = self._detect_agreement(ctx.target_market, ctx.source_country)
                
                session.origin_substage = OriginSubStage.ASK_MANUFACTURING
                
                agreement_str = ctx.trade_agreement or ("стандартни м.н.о. правила" if session.language == "bg" else "standard MFN rules")
                
                if session.language == "bg":
                    prompt = (
                        f"Ще проверя спрямо **{agreement_str}**.\n\n"
                        f"**Къде се извършва окончателното производство/сглобяване?**\n\n"
                        f"_Това е необходимо за проверка на съществена трансформация._"
                    )
                else:
                    prompt = (
                        f"I'll check against **{agreement_str}**.\n\n"
                        f"**Where is the final manufacturing/assembly performed?**\n\n"
                        f"_This is needed to verify substantial transformation._"
                    )
                
                return AssistantResponse(
                    stage=SessionStage.ORIGIN,
                    message="",
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    needs_input=True,
                    input_prompt=prompt,
                )
            
            case OriginSubStage.ASK_MANUFACTURING:
                ctx.manufacturing_location = message.strip()
                session.origin_substage = OriginSubStage.ASK_BOM
                
                if session.language == "bg":
                    prompt = (
                        f"Производство в **{ctx.manufacturing_location}**.\n\n"
                        f"**Можете ли накратко да опишете основните компоненти и техния произход?**\n\n"
                        f"_Например: 'Стоманена рамка от Китай (40%), електроника от Корея (30%), сглобяване във Виетнам'_\n\n"
                        f"_Или напишете 'determine' за предварителна оценка._"
                    )
                else:
                    prompt = (
                        f"Manufacturing in **{ctx.manufacturing_location}**.\n\n"
                        f"**Can you briefly describe the main components and where they come from?**\n\n"
                        f"_For example: 'Steel frame from China (40%), electronics from Korea (30%), assembly in Vietnam'_\n\n"
                        f"_Or type 'determine' to get a preliminary assessment with the info we have._"
                    )
                
                return AssistantResponse(
                    stage=SessionStage.ORIGIN,
                    message="",
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    needs_input=True,
                    input_prompt=prompt,
                )
            
            case OriginSubStage.ASK_BOM | OriginSubStage.DETERMINE:
                if message.lower() not in ["determine", "done", "that's all"]:
                    ctx.bill_of_materials = message.strip()
                
                # Now run the origin determination
                return await self._run_origin_determination(session)
            
            case _:
                return await self._run_origin_determination(session)
    
    def _suggest_agreement(self, ctx: ConversationContext) -> Optional[str]:
        """Suggest a trade agreement based on detected context."""
        if ctx.detected_agreement:
            return f"Based on what you mentioned, it looks like **{ctx.detected_agreement}** might apply. Is that correct?"
        
        # Suggest based on detected countries
        if 'vn' in ctx.detected_countries and 'eu' in ctx.detected_countries:
            return "Since you mentioned Vietnam and the EU, the **EVFTA** (EU-Vietnam Free Trade Agreement) likely applies. Shall I use that?"
        if 'uk' in ctx.detected_countries and 'eu' in ctx.detected_countries:
            return "Since you mentioned the UK and EU, the **EU-UK Trade and Cooperation Agreement (TCA)** applies. Shall I use that?"
        if 'ca' in ctx.detected_countries and 'eu' in ctx.detected_countries:
            return "Since you mentioned Canada and the EU, **CETA** applies. Shall I use that?"
        
        return None
    
    def _detect_agreement(self, target: Optional[str], source: Optional[str]) -> Optional[str]:
        """Detect likely trade agreement from target and source."""
        if not target or not source:
            return None
        
        target_l, source_l = target.lower(), source.lower()
        
        agreements = {
            ('eu', 'vietnam'): 'EVFTA',
            ('eu', 'uk'): 'EU-UK TCA',
            ('eu', 'canada'): 'CETA',
            ('eu', 'japan'): 'EU-Japan EPA',
            ('eu', 'korea'): 'EU-Korea FTA',
            ('eu', 'singapore'): 'EUSFTA',
            ('eu', 'turkey'): 'EU-Turkey Customs Union',
            ('uk', 'eu'): 'EU-UK TCA',
        }
        
        import re as _re
        for (t, s), agreement in agreements.items():
            if _re.search(rf'\b{t}\b', target_l) and _re.search(rf'\b{s}\b', source_l):
                return agreement
        
        return None
    
    async def _run_origin_determination(self, session: SessionState) -> AssistantResponse:
        """Run the actual origin determination with collected context."""
        ctx = session.conversation_context
        
        # Build a comprehensive question from collected context
        question_parts = []
        if ctx.target_market:
            question_parts.append(f"Importing to {ctx.target_market}")
        if ctx.source_country:
            question_parts.append(f"from {ctx.source_country}")
        if ctx.trade_agreement:
            question_parts.append(f"under {ctx.trade_agreement}")
        if ctx.manufacturing_location:
            question_parts.append(f"manufactured in {ctx.manufacturing_location}")
        if ctx.bill_of_materials:
            question_parts.append(f"BOM: {ctx.bill_of_materials}")
        
        question = ". ".join(question_parts) if question_parts else "General origin inquiry"
        
        # Query origin engine
        hs_code_6 = session.classification.taric_code[:6] if session.classification else None
        
        origin_result = await self.origin_engine.query(
            hs_code=hs_code_6,
            question=question,
            language=session.language,
        )
        session.origin = origin_result
        
        msg = self._format_origin_result(origin_result)
        
        # Transition to valuation
        return self._transition_to_valuation(session, msg)
    
    def _transition_to_valuation(self, session: SessionState, prefix_msg: str = "") -> AssistantResponse:
        """Transition to valuation stage with conversational prompt."""
        session.stage = SessionStage.VALUATION
        session.valuation_substage = ValuationSubStage.ASK_VALUE
        
        if session.language == "bg":
            prompt = (
                "Нека изчислим митническата стойност и митата.\n\n"
                "**Каква е стойността на фактурата и валутата?**\n\n"
                "_Например: '5000 EUR' или '$12,500'_\n\n"
                "_Напишете 'skip', за да приключите без оценка._"
            )
        else:
            prompt = (
                "Now let's calculate the customs value and duties.\n\n"
                "**What is the invoice value and currency?**\n\n"
                "_For example: '5000 EUR' or '$12,500'_\n\n"
                "_Type 'skip' to finish without valuation._"
            )
        
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=prefix_msg,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=prompt,
        )
    
    def _ask_for_origin(self, session: SessionState) -> AssistantResponse:
        """Prompt user for country of origin."""
        msg = "I need to know the **Country of Origin** to calculate duties correctly. Please specify it (e.g. China, UK)."
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=msg,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=msg
        )

    async def _handle_valuation(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """Handle valuation stage with orchestrator."""
        
        if message.lower() in ["skip", "no", "n"]:
            session.stage = SessionStage.COMPLETE
            return self._build_final_response(session)

        # 1. Analyze Invoice (if not already done)
        if not session.invoice_analysis:
            # First message in valuation stage is treated as invoice text or initial input
            analysis = await self.valuation_orchestrator.analyze_invoice(message)
            session.invoice_analysis = analysis
            
            # If high confidence/complete, proceed to calculation
            if not analysis.missing_fields:
                if not session.item.country_of_origin:
                    return self._ask_for_origin(session)
                return await self._run_valuation_calculation(session)
            
            # Otherwise, ask for missing info
            question = await self.valuation_orchestrator.generate_clarification_question(analysis)

            if not session.item.country_of_origin:
                question += "\n\nAlso, please specify the **Country of Origin** (e.g., China, USA)."

            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=question,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=question, # Reuse question as prompt
            )

        # 2. Collect Missing Data (secondary messages)
        # Update analysis/input with user response
        # Note: In a real app, we'd iteratively update InvoiceAnalysis. 
        # For this MVP, we'll try to create ValuationInput from the combination.
        
        # Try to extract origin from message if missing (simple heuristic via context extraction)
        if not session.item.country_of_origin:
            self._extract_context(session, message)
            if session.conversation_context.detected_countries:
                session.item.country_of_origin = session.conversation_context.detected_countries[-1].upper()

        # We need to merge the new info into the analysis or context
        # Simplified: Just re-analyze the concatenation or use specific extracting logic
        # For now, let's assume the orchestrator can take the previous analysis + new message
        
        # Try to build ValuationInput (this will use defaults for anything still missing)
        val_input = await self.valuation_orchestrator.collect_missing_data(session.invoice_analysis, message)
        
        if not session.item.country_of_origin:
            return self._ask_for_origin(session)

        # We might still want to verify if critical fields are present before calculating
        # But collect_missing_data returns a valid input object (with 0s/defaults if needed)
        
        # Run calculation
        return await self._run_valuation_calculation(session, val_input)

    async def _run_valuation_calculation(
        self, 
        session: SessionState, 
        val_input: Optional[ValuationInput] = None
    ) -> AssistantResponse:
        """Run the actual valuation calculation via orchestrator."""
        
        # If no input provided, try to build from current context/analysis
        if not val_input:
            # Fallback to creating input from analysis if it exists
            if session.invoice_analysis:
                val_input = ValuationInput(
                    base_price=session.invoice_analysis.base_price or 0,
                    currency=session.invoice_analysis.currency or "EUR",
                    invoice_date=date.today(), # Placeholder
                    # Additions/Deductions could be mapped here if detailed in analysis
                )
            else:
                val_input = ValuationInput(base_price=0, currency="EUR", invoice_date=date.today())

        # Calculate using orchestrator
        # We need the item description for Method B/C
        val_result = await self.valuation_orchestrator.calculate(val_input, session.item)
        
        # Duty is now handled by the orchestrator
        # Check if preferential origin applies, override duty if so
        is_preferential = session.origin and session.origin.qualifies_preferential
        
        if is_preferential:
            # If preferential, we override the rate/amount to 0
            # Note: The orchestrator might not know about preference if it wasn't passed in Item
            # but currently Item doesn't hold preference info easily reachable by orchestrator.
            # So we enforce it here.
            val_result.duty_rate = 0.0
            val_result.duty_amount = 0.0
            val_result.total_landed_cost = val_result.customs_value
        
        duty_details = {
            "customs_value": val_result.customs_value,
            "duty_rate_percent": val_result.duty_rate or 0.0,
            "duty_amount": val_result.duty_amount or 0.0,
            "currency": val_result.currency,
        }
        
        session.valuation = val_result
        session.stage = SessionStage.COMPLETE
        
        origin_country = session.item.country_of_origin or "Unknown"

        return self._build_final_response(
            session,
            val_result.duty_rate or 0.0,
            duty_details,
            origin_country,
            is_preferential
        )
    
    def _build_final_response(
        self,
        session: SessionState,
        duty_rate: float = 0.0,
        duty_details: dict = None,
        origin_country: str = "",
        is_preferential: bool = False,
    ) -> AssistantResponse:
        """Build the final summary response."""
        ctx = session.conversation_context
        
        if session.language == "bg":
            if session.valuation and duty_details:
                val = session.valuation
                msg = f"""## ✅ Пълен Митнически Анализ

### Класификация
- **ТАРИК Код:** {session.classification.taric_code_formatted if session.classification else 'N/A'}
- **Описание:** {session.classification.description if session.classification else 'N/A'}

### Произход
- **Източник:** {ctx.source_country or origin_country}
- **Споразумение:** {ctx.trade_agreement or 'МНО (стандартни ставки)'}
- **Преференциален:** {'Да ✓' if is_preferential else 'Не'}

### Стойност и Мита
- **Стойност на фактура:** {ctx.invoice_value:,.2f} {ctx.currency}
- **Инкотерм:** {ctx.incoterm or 'CIF'}
- **Митническа стойност:** {val.customs_value:,.2f} {val.currency}
- **Мито ставка:** {duty_rate}%
- **Сума на митото:** {duty_details['duty_amount']:,.2f} {duty_details['currency']}

### 💰 Обща цена на придобиване
**{val.customs_value + duty_details['duty_amount']:,.2f} {val.currency}**

---
_Започнете нова сесия за анализ на друг продукт._
"""
            else:
                msg = f"""## ✅ Резюме на Митнически Анализ

### Класификация
- **ТАРИК Код:** {session.classification.taric_code_formatted if session.classification else 'N/A'}
- **Описание:** {session.classification.description if session.classification else 'N/A'}

### Произход
{f"- **Източник:** {ctx.source_country}" if ctx.source_country else "- Не е определен"}
{f"- **Споразумение:** {ctx.trade_agreement}" if ctx.trade_agreement else ""}

---
_Започнете нова сесия за анализ на друг продукт._
"""
        else:
            if session.valuation and duty_details:
                val = session.valuation
                msg = f"""## ✅ Complete Customs Analysis

### Classification
- **TARIC Code:** {session.classification.taric_code_formatted if session.classification else 'N/A'}
- **Description:** {session.classification.description if session.classification else 'N/A'}

### Origin
- **Source:** {ctx.source_country or origin_country}
- **Agreement:** {ctx.trade_agreement or 'MFN (standard rates)'}
- **Preferential:** {'Yes ✓' if is_preferential else 'No'}

### Valuation & Duties
- **Invoice Value:** {ctx.invoice_value:,.2f} {ctx.currency}
- **Incoterm:** {ctx.incoterm or 'CIF'}
- **Customs Value:** {val.customs_value:,.2f} {val.currency}
- **Duty Rate:** {duty_rate}%
- **Duty Amount:** {duty_details['duty_amount']:,.2f} {duty_details['currency']}

### 💰 Total Landed Cost
**{val.customs_value + duty_details['duty_amount']:,.2f} {val.currency}**

---
_Start a new session to analyze another product._
"""
            else:
                msg = f"""## ✅ Customs Analysis Summary

### Classification
- **TARIC Code:** {session.classification.taric_code_formatted if session.classification else 'N/A'}
- **Description:** {session.classification.description if session.classification else 'N/A'}

### Origin
{f"- **Source:** {ctx.source_country}" if ctx.source_country else "- Not determined"}
{f"- **Agreement:** {ctx.trade_agreement}" if ctx.trade_agreement else ""}

---
_Start a new session to analyze another product._
"""
        
        return AssistantResponse(
            stage=SessionStage.COMPLETE,
            message=msg,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            valuation=session.valuation,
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
        language: str = "en",
    ) -> OriginResult:
        """Directly determine origin without session."""
        return await self.origin_engine.query(hs_code, question, language=language)
