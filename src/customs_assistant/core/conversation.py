import re
from datetime import date
from typing import Optional

from customs_assistant.core.models import (
    Item, SessionState, SessionStage, AssistantResponse,
    OriginSubStage, ValuationSubStage
)
from customs_assistant.valuation.models import ValuationInput

class ConversationHandler:
    def __init__(
        self,
        classifier,
        ecj_search,
        origin_engine,
        valuation_orchestrator,
        context_extractor,
        response_formatter
    ):
        self.classifier = classifier
        self.ecj_search = ecj_search
        self.origin_engine = origin_engine
        self.valuation_orchestrator = valuation_orchestrator
        self.context_extractor = context_extractor
        self.response_formatter = response_formatter

    async def handle_greeting(
        self,
        session: SessionState,
        message: str,
        image_base64: Optional[str] = None,
    ) -> AssistantResponse:
        session.stage = SessionStage.CLASSIFICATION
        return await self.handle_classification(session, message, image_base64)
        
    async def handle_classification(
        self,
        session: SessionState,
        message: str,
        image_base64: Optional[str] = None,
    ) -> AssistantResponse:
        if session.item is None:
            session.item = Item(description=message, image_base64=image_base64, language=session.language)
        else:
            session.item.description += f" {message}"
            session.item.language = session.language
        
        result = await self.classifier.classify(session.item)
        if result.needs_clarification:
            return AssistantResponse(
                stage=SessionStage.CLASSIFICATION,
                message=result.clarification_question,
                needs_input=True,
                input_prompt=result.clarification_question,
            )
            
        session.classification = result
        session.item.taric_code = result.taric_code
        if session.conversation_context.source_country:
            session.item.country_of_origin = session.conversation_context.source_country

        ecj_rulings = await self.ecj_search.search(
            taric_code=result.taric_code,
            product_description=session.item.description,
        )
        session.ecj_rulings = ecj_rulings
        
        session.stage = SessionStage.ORIGIN
        session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
        
        msg = self.response_formatter.format_classification_result(result, ecj_rulings)
        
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

    async def handle_origin(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        if message.lower() in ["skip", "no", "n"]:
            return self._transition_to_valuation(session)
        
        ctx = session.conversation_context
        substage = session.origin_substage or OriginSubStage.ASK_TARGET_MARKET
        
        match substage:
            case OriginSubStage.ASK_TARGET_MARKET:
                ctx.target_market = message.strip()
                session.origin_substage = OriginSubStage.ASK_AGREEMENT
                
                suggestion = self.context_extractor.suggest_agreement(ctx)
                if session.language == "bg":
                    if suggestion:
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
                if ctx.detected_agreement:
                    ctx.trade_agreement = ctx.detected_agreement
                else:
                    ctx.source_country = message.strip()
                    ctx.trade_agreement = self.context_extractor.detect_agreement(ctx.target_market, ctx.source_country)
                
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
                
                return await self._run_origin_determination(session)
            
            case _:
                return await self._run_origin_determination(session)

    async def _run_origin_determination(self, session: SessionState) -> AssistantResponse:
        ctx = session.conversation_context
        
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
        
        hs_code_6 = session.classification.taric_code[:6] if session.classification else None
        
        origin_result = await self.origin_engine.query(
            hs_code=hs_code_6,
            question=question,
            language=session.language,
        )
        session.origin = origin_result
        
        msg = self.response_formatter.format_origin_result(origin_result)
        
        return self._transition_to_valuation(session, msg)

    def _transition_to_valuation(self, session: SessionState, prefix_msg: str = "") -> AssistantResponse:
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

    async def handle_valuation(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        if message.lower() in ["skip", "no", "n"]:
            session.stage = SessionStage.COMPLETE
            return self.response_formatter.build_final_response(session)

        if not session.invoice_analysis:
            analysis = await self.valuation_orchestrator.analyze_invoice(message)
            session.invoice_analysis = analysis
            
            if not analysis.missing_fields:
                if not session.item.country_of_origin:
                    return self._ask_for_origin(session)
                return await self._run_valuation_calculation(session)
            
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
                input_prompt=question,
            )

        if not session.item.country_of_origin:
            self.context_extractor.extract_context(session, message)
            if session.conversation_context.detected_countries:
                session.item.country_of_origin = session.conversation_context.detected_countries[-1].upper()

        val_input = await self.valuation_orchestrator.collect_missing_data(session.invoice_analysis, message)
        
        if not session.item.country_of_origin:
            return self._ask_for_origin(session)

        return await self._run_valuation_calculation(session, val_input)

    async def _run_valuation_calculation(
        self, 
        session: SessionState, 
        val_input: Optional[ValuationInput] = None
    ) -> AssistantResponse:
        if not val_input:
            if session.invoice_analysis:
                val_input = ValuationInput(
                    base_price=session.invoice_analysis.base_price or 0,
                    currency=session.invoice_analysis.currency or "EUR",
                    invoice_date=date.today(),
                    incoterm=session.invoice_analysis.incoterm or "CIF",
                )
            else:
                val_input = ValuationInput(base_price=0, currency="EUR", invoice_date=date.today())

        # Sync back to context for the formatter
        session.conversation_context.invoice_value = float(val_input.base_price)
        session.conversation_context.currency = val_input.currency
        session.conversation_context.incoterm = val_input.incoterm

        val_result = await self.valuation_orchestrator.calculate(val_input, session.item)
        
        is_preferential = session.origin and session.origin.qualifies_preferential
        
        if is_preferential:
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

        return self.response_formatter.build_final_response(
            session,
            val_result.duty_rate or 0.0,
            duty_details,
            origin_country,
            is_preferential
        )
