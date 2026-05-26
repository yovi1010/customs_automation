import re
from datetime import UTC, date, datetime
from decimal import Decimal

from customs_assistant.core.config import get_config, get_origin_config, get_valuation_config
from customs_assistant.core.lineage import compute_decision_id
from customs_assistant.core.models import (
    AssistantResponse,
    ConfidenceLevel,
    HSRuleSource,
    Item,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
    OriginSubStage,
    ProofOfOriginInfo,
    SessionStage,
    SessionState,
    ValuationBreakdown,
    ValuationResult,
    ValuationStep,
    ValuationSubStage,
)
from customs_assistant.core.utils import compute_prompt_sha
from customs_assistant.valuation.cascade_review import attach_valuation_cascade_review
from customs_assistant.valuation.models import TransferPricingRequiredError, ValuationInput
from customs_assistant.valuation.orchestrator import METHOD_AWAITING_D, METHOD_AWAITING_E


def _provider_value(provider: object) -> str:
    """Return a serializable provider value from a config enum or string.

    Args:
        provider: Provider enum or raw string.

    Returns:
        Provider value suitable for lineage fields.
    """
    return str(getattr(provider, "value", provider) or "")


def _build_mock_origin_final(session: SessionState) -> AssistantResponse:
    """Return a complete, showcase OriginResult for demo / mock mode."""
    config = get_origin_config()
    app_config = get_config()
    decided_at = datetime.now(UTC)
    prompt_sha = compute_prompt_sha("mock-origin-demo-final")
    model_provider = _provider_value(config.provider)
    model_id = config.model
    taric_version = app_config.taric_version
    agreement_version = "mock-demo"

    mock_origin = OriginResult(
        hs_code="8471.30",
        agreement="EU-Japan Economic Partnership Agreement",
        status="likely_qualifies",
        confidence=ConfidenceLevel.HIGH,
        explanation=(
            "Under the EU-Japan EPA (2019), goods of HS Chapter 84 must satisfy a "
            "Change of Chapter (CC) product-specific rule. Assembly of laptop computers "
            "from imported electronic components (typically HS Chapters 85 and 90) into a "
            "finished product under Chapter 84 constitutes sufficient transformation. "
            "The product qualifies for a 0% preferential duty rate on import into the EU."
        ),
        applicable_rules=[
            HSRuleSource(
                agreement="EU-Japan Economic Partnership Agreement",
                hs_range="8471.30",
                rule_text=(
                    "CC (Change of Chapter): Production from materials of any other chapter, "
                    "except from sub-heading 8471.30."
                ),
                article_ref="Annex 3-B Product-Specific Rules",
            )
        ],
        proof_of_origin=ProofOfOriginInfo(
            accepted_proofs=[
                "Statement on Origin (shipments ≤ €6,000 — any exporter)",
                "Statement on Origin by REX registered exporter (shipments > €6,000)",
            ],
            recommended_proof="Statement on Origin by REX registered exporter",
            requires_approved_exporter=True,
            threshold_eur=6000,
            notes="REX (Registered Exporter) registration required for consignments exceeding €6,000.",
        ),
        analysis_steps={
            "wholly_obtained_check": "Not applicable — product is manufactured from multiple sourced components.",
            "insufficient_operations_check": (
                "Assembly from electronic subassemblies constitutes more than simple assembly "
                "per Art. 3.5 of the EU-Japan EPA."
            ),
            "psr_check": (
                "PSR satisfied: CC rule met — inputs originate from Chapters 85/90, "
                "output classified under Chapter 84."
            ),
            "tolerance_check": "Not required — primary CC rule fully satisfied.",
        },
        warnings=[],
        is_preliminary=False,
        decision_id=compute_decision_id(
            domain="origin",
            input_fields={
                "session_id": session.session_id,
                "hs_code": "8471.30",
                "agreement": "EU-Japan Economic Partnership Agreement",
            },
            result_fields={
                "status": "likely_qualifies",
                "agreement": "EU-Japan Economic Partnership Agreement",
            },
            model_id=model_id,
            prompt_sha=prompt_sha,
            content_version=agreement_version,
            decided_at=decided_at,
        ),
        model_provider=model_provider,
        model_id=model_id,
        prompt_sha=prompt_sha,
        taric_version=taric_version,
        agreement_version=agreement_version,
        decided_at=decided_at,
        correlation_id=session.session_id,
    )
    session.origin = mock_origin
    session.stage = SessionStage.VALUATION

    return AssistantResponse(
        stage=SessionStage.ORIGIN,
        message=(
            "✅ **Preferential origin confirmed** under the EU-Japan Economic Partnership Agreement (EPA).\n\n"
            "The product (HS 8471.30) satisfies the **Change of Chapter (CC)** product-specific rule in "
            "Annex 3-B. Assembly from imported electronic components (Chapters 85/90) into a finished "
            "computer (Chapter 84) constitutes sufficient transformation.\n\n"
            "📄 **Proof required:** Statement on Origin from a REX-registered exporter (for shipments "
            "over €6,000). Preferential duty rate: **0%** on import into the EU."
        ),
        classification=session.classification,
        ecj_rulings=session.ecj_rulings,
        origin=mock_origin,
    )


def _build_mock_valuation_final(session: SessionState) -> AssistantResponse:
    """Return a complete, showcase ValuationResult for demo / mock mode."""
    config = get_valuation_config()
    app_config = get_config()
    decided_at = datetime.now(UTC)
    prompt_sha = compute_prompt_sha("mock-valuation-demo-final")
    model_provider = _provider_value(config.provider)
    model_id = config.model
    taric_version = app_config.taric_version

    mock_valuation = ValuationResult(
        transaction_value=Decimal("8500.00"),
        currency="EUR",
        customs_value=Decimal("8925.00"),
        valuation_method="Transaction Value (Article 70 UCC)",
        confidence=ConfidenceLevel.HIGH,
        duty_rate=Decimal("0.0"),
        duty_amount=Decimal("0.0"),
        total_landed_cost=Decimal("8925.00"),
        breakdown=ValuationBreakdown(
            base_eur=Decimal("8500.00"),
            additions_eur=Decimal("425.00"),
            deductions_eur=Decimal("0.00"),
            total_eur=Decimal("8925.00"),
            steps=[
                ValuationStep(
                    label="Invoice price (FOB Tokyo)",
                    category="base",
                    eur_amount=Decimal("8500.00"),
                    running_total=Decimal("8500.00"),
                ),
                ValuationStep(
                    label="Ocean freight (Tokyo → Rotterdam)",
                    category="addition",
                    eur_amount=Decimal("350.00"),
                    running_total=Decimal("8850.00"),
                ),
                ValuationStep(
                    label="Marine insurance",
                    category="addition",
                    eur_amount=Decimal("75.00"),
                    running_total=Decimal("8925.00"),
                ),
            ],
        ),
        decision_id=compute_decision_id(
            domain="valuation",
            input_fields={
                "session_id": session.session_id,
                "taric_code": getattr(session.classification, "taric_code", ""),
                "currency": "EUR",
                "transaction_value": Decimal("8500.00"),
            },
            result_fields={
                "customs_value": Decimal("8925.00"),
                "valuation_method": "Transaction Value (Article 70 UCC)",
                "duty_rate": Decimal("0.0"),
            },
            model_id=model_id,
            prompt_sha=prompt_sha,
            content_version=taric_version,
            decided_at=decided_at,
        ),
        model_provider=model_provider,
        model_id=model_id,
        prompt_sha=prompt_sha,
        taric_version=taric_version,
        decided_at=decided_at,
        correlation_id=session.session_id,
    )
    session.valuation = mock_valuation
    session.stage = SessionStage.COMPLETE

    return AssistantResponse(
        stage=SessionStage.VALUATION,
        message=(
            "✅ **Customs value calculated** using the **Transaction Value method (Article 70 UCC)**.\n\n"
            "| Component | Amount |\n"
            "|-----------|--------|\n"
            "| Invoice price (FOB Tokyo) | €8,500.00 |\n"
            "| + Ocean freight (Tokyo → Rotterdam) | €350.00 |\n"
            "| + Marine insurance | €75.00 |\n"
            "| **Customs value (CIF Rotterdam)** | **€8,925.00** |\n\n"
            "💶 **Duty calculation:**\n"
            "- Applicable duty rate: **0%** (EU-Japan EPA preferential rate)\n"
            "- Estimated import duty: **€0.00**\n"
            "- Total landed cost: **€8,925.00**\n\n"
            "⚠️ *VAT and other import charges are not included in this estimate.*"
        ),
        classification=session.classification,
        ecj_rulings=session.ecj_rulings,
        origin=session.origin,
        valuation=mock_valuation,
    )


class OriginConversationHandler:
    """ORIG-012: Conversational flow driver for origin determination.

    Translates OriginFlowResult statuses into conversational prompts and
    collects user responses iteratively. Maintains an OriginRequest that
    accumulates answers across turns.
    """

    def __init__(self, origin_engine):
        self.origin_engine = origin_engine

    async def handle_turn(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """
        Process one turn of the origin conversation.

        Accumulates user answers in session.conversation_context, calls
        engine.determine_origin(), and maps the result status to the next
        conversational state.
        """
        ctx = session.conversation_context

        # First, determine what stage we're at based on the substage
        substage = session.origin_substage or OriginSubStage.ASK_TARGET_MARKET

        # Map substage to field accumulation
        self._accumulate_answer(ctx, substage, message)

        # ORIG-015: If trade direction is not set, ask for it explicitly
        if ctx.trade_direction is None and ctx.target_market:
            session.origin_substage = OriginSubStage.ASK_TRADE_DIRECTION
            prompt = self._build_direction_question(session.language)
            return AssistantResponse(
                stage=SessionStage.ORIGIN,
                message="",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )

        if not self._has_classification(session):
            session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
            prompt = self._build_product_or_taric_question(session.language)
            return AssistantResponse(
                stage=SessionStage.ORIGIN,
                message="",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )

        # Build OriginRequest from accumulated context
        request = self._build_origin_request(session)

        # Call the engine
        flow_result: OriginFlowResult = await self.origin_engine.determine_origin(
            request
        )

        # Map flow result to next substage and response
        return self._map_result_to_response(session, flow_result)

    def _accumulate_answer(
        self,
        ctx,
        substage: OriginSubStage,
        message: str,
    ) -> None:
        """Store user answer in the appropriate context field based on substage."""
        msg_lower = message.lower().strip()

        # Parse boolean answers
        def _parse_bool(text: str) -> bool | None:
            if text in ("yes", "y", "true", "1"):
                return True
            if text in ("no", "n", "false", "0"):
                return False
            return None

        match substage:
            case OriginSubStage.ASK_TARGET_MARKET:
                # User provides country and direction (import/export).
                # Store the partner country cleanly so later prompts do not
                # say things like "from import from Japan".
                ctx.target_market, ctx.trade_direction = self._parse_target_market(
                    message
                )
                # ORIG-014: Also set source_country for partner_country mapping
                # source_country and target_market represent the same concept at different stages
                ctx.source_country = ctx.target_market

            case OriginSubStage.ASK_TRADE_DIRECTION:
                # ORIG-015: User specifies trade direction (import/export)
                msg_lower = message.lower().strip()
                if any(
                    word in msg_lower
                    for word in ["import", "importing", "внос", "внасям"]
                ):
                    ctx.trade_direction = "import"
                elif any(
                    word in msg_lower
                    for word in ["export", "exporting", "износ", "изнасям"]
                ):
                    ctx.trade_direction = "export"

            case OriginSubStage.ASK_AGREEMENT:
                # Auto-resolved from country, or user specifies
                ctx.source_country = message.strip()

            case OriginSubStage.ASK_PROOF:
                # User answers whether they have proof
                ctx.proof_of_origin_available = _parse_bool(msg_lower)

            case OriginSubStage.ASK_CONSULT:
                # User answers consult question (import only)
                ctx.consult_if_no_proof = _parse_bool(msg_lower)

            case OriginSubStage.ASK_DIRECT_TRANSPORT:
                # MVP-205: User answers whether goods travelled directly
                ctx.direct_transport = _parse_bool(msg_lower)

            case OriginSubStage.ASK_MANUFACTURING:
                ctx.manufacturing_location = message.strip()

            case OriginSubStage.ASK_BOM:
                ctx.bill_of_materials = message.strip()

            case OriginSubStage.ASK_INPUT_HS_CODES:
                # ORIG-017: Parse comma-separated HS codes from user message
                ctx.input_hs_codes = self._parse_hs_codes(message)

    def _parse_hs_codes(self, message: str) -> list[str]:
        """ORIG-017: Parse comma-separated HS codes, handling 'and' separator."""
        # Replace 'and' with comma to handle "5208.11 and 9606.21" format
        normalized = message.replace(" and ", ",").replace(" and", ",").replace("and ", ",")
        # Split by comma and strip whitespace
        codes = [code.strip() for code in normalized.split(",")]
        # Filter out empty strings
        return [code for code in codes if code]

    def _parse_target_market(self, message: str) -> tuple[str | None, str | None]:
        """Parse direction (import/export) and country from message.

        ORIG-015: Returns None for direction if not detected, so we can
        ask the user explicitly instead of silently defaulting to import.
        """
        msg_lower = message.lower()

        # Detect direction
        direction: str | None = None
        if any(word in msg_lower for word in ["import", "importing", "внос", "внасям"]):
            direction = "import"
        elif any(
            word in msg_lower for word in ["export", "exporting", "износ", "изнасям"]
        ):
            direction = "export"

        # ORIG-015: No direction detected - return None so we can ask the user
        # instead of silently defaulting to import

        return self._extract_partner_country(message, direction), direction

    def _extract_partner_country(self, message: str, direction: str | None) -> str:
        """Extract a clean partner country phrase from route text.

        Args:
            message: User-provided trade route text.
            direction: Parsed trade direction, if available.

        Returns:
            Partner country/destination phrase without route prepositions.
        """
        text = message.strip()
        if not text:
            return text

        if direction == "import":
            patterns = [
                r"\bimport(?:ing)?(?:\s+goods)?(?:\s+into\s+(?:the\s+)?eu)?\s+from\s+(.+)$",
                r"\bfrom\s+(.+)$",
                r"\b(?:внос|внасям|внасяне)(?:\s+в\s+ес)?\s+от\s+(.+)$",
                r"\bот\s+(.+)$",
            ]
        elif direction == "export":
            patterns = [
                r"\bexport(?:ing)?(?:\s+goods)?(?:\s+from\s+(?:the\s+)?eu)?\s+to\s+(.+)$",
                r"\bto\s+(.+)$",
                r"\b(?:износ|изнасям|изнасяне)(?:\s+от\s+ес)?\s+(?:за|към)\s+(.+)$",
                r"\b(?:за|към)\s+(.+)$",
            ]
        else:
            patterns = []

        for pattern in patterns:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                return self._clean_partner_country(match.group(1))

        return self._clean_partner_country(text)

    def _clean_partner_country(self, value: str) -> str:
        """Normalize a country phrase extracted from a trade route."""
        cleaned = value.strip(" \t\r\n'\".,;:")
        cleaned = re.sub(r"^(?:the|държава)\s+", "", cleaned, flags=re.IGNORECASE)
        return cleaned or value.strip()

    def _has_classification(self, session: SessionState) -> bool:
        """Return whether the session has a usable classification for origin."""
        if session.classification and session.classification.taric_code:
            return True
        if session.item and session.item.taric_code:
            return True
        return False

    def _get_origin_hs_code(self, session: SessionState) -> str:
        """Return the six-digit HS code for origin requests.

        Raises:
            ValueError: If the session has no classification or item TARIC code.
        """
        raw_code = ""
        if session.classification and session.classification.taric_code:
            raw_code = session.classification.taric_code
        elif session.item and session.item.taric_code:
            raw_code = session.item.taric_code

        clean_code = "".join(ch for ch in raw_code if ch.isdigit())
        if len(clean_code) < 6:
            raise ValueError("Origin determination requires a product classification or TARIC code.")
        return clean_code[:6]

    def _build_origin_request(self, session: SessionState) -> OriginRequest:
        """Build OriginRequest from accumulated conversation context."""
        ctx = session.conversation_context
        hs_code = self._get_origin_hs_code(session)

        return OriginRequest(
            trade_direction=ctx.trade_direction or "import",
            hs_code=hs_code,
            partner_country=ctx.source_country or ctx.target_market or "",
            agreement_slug=ctx.trade_agreement,
            proof_of_origin_available=ctx.proof_of_origin_available,
            proof_of_origin_type=None,  # Could be extended
            manufacturing_description=ctx.manufacturing_location,
            bom_provided={"bom": ctx.bill_of_materials}
            if ctx.bill_of_materials
            else None,
            input_hs_codes=ctx.input_hs_codes,
            exw_price=ctx.exw_price,
            consult_if_no_proof=ctx.consult_if_no_proof,
            direct_transport=ctx.direct_transport,  # MVP-205
            language=session.language,  # ORIG-018: Pass session language
        )

    def _map_result_to_response(
        self,
        session: SessionState,
        result: OriginFlowResult,
    ) -> AssistantResponse:
        """Map OriginFlowResult status to conversational response and next substage."""
        ctx = session.conversation_context

        match result.status:
            case "requires_more_info":
                return self._handle_requires_more_info(session, result)

            case "no_agreement":
                session.origin_substage = OriginSubStage.DETERMINE
                # Still need to store the result
                from customs_assistant.core.models import OriginResult

                session.origin = OriginResult(
                    hs_code=self._get_origin_hs_code(session)
                    if self._has_classification(session)
                    else "unknown",
                    agreement=result.agreement or "None",
                    status="likely_does_not_qualify",
                    confidence="high",
                    explanation=result.explanation,
                    warnings=result.warnings,
                    correlation_id=session.session_id,
                )
                self._attach_flow_details(session.origin, result, ctx)
                msg = self._format_origin_complete_message(session, result)
                return self._transition_to_valuation(session, msg)

            case "proof_required":
                session.origin_substage = OriginSubStage.ASK_PROOF
                prompt = self._build_proof_question(result, session.language)
                return AssistantResponse(
                    stage=SessionStage.ORIGIN,
                    message="",
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    origin=session.origin,
                    needs_input=True,
                    input_prompt=prompt,
                )

            case "consult_offered":
                session.origin_substage = OriginSubStage.ASK_CONSULT
                prompt = self._build_consult_question(result, session.language)
                return AssistantResponse(
                    stage=SessionStage.ORIGIN,
                    message="",
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    origin=session.origin,
                    needs_input=True,
                    input_prompt=prompt,
                )

            case "direct_transport_required":
                session.origin_substage = OriginSubStage.ASK_DIRECT_TRANSPORT
                return AssistantResponse(
                    stage=SessionStage.ORIGIN,
                    message="",
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    origin=session.origin,
                    needs_input=True,
                    input_prompt=result.next_question or "Did the goods travel directly from the partner country to the EU?",
                )

            case (
                "preferential"
                | "non_preferential"
                | "conditions_met_need_proof"
                | "conditions_not_met"
            ):
                session.origin_substage = OriginSubStage.DETERMINE
                # Store result
                if result.origin_result:
                    session.origin = result.origin_result
                    session.origin.correlation_id = session.session_id
                else:
                    from customs_assistant.core.models import OriginResult

                    session.origin = OriginResult(
                        hs_code=self._get_origin_hs_code(session)
                        if self._has_classification(session)
                        else "unknown",
                        agreement=result.agreement or "Unknown",
                        status="likely_qualifies"
                        if result.status
                        in ("preferential", "conditions_met_need_proof")
                        else "likely_does_not_qualify",
                        confidence="high",
                        explanation=result.explanation,
                        warnings=result.warnings,
                        correlation_id=session.session_id,
                    )
                self._attach_flow_details(session.origin, result, ctx)
                msg = self._format_origin_complete_message(session, result)
                return self._transition_to_valuation(session, msg)

            case _:
                # Unknown status - try to recover
                session.origin_substage = OriginSubStage.DETERMINE
                return self._transition_to_valuation(
                    session, "Unable to complete origin determination."
                )

    def _attach_flow_details(
        self,
        origin: OriginResult,
        result: OriginFlowResult,
        ctx,
    ) -> None:
        """Copy workflow-only evidence onto the stored origin result.

        Args:
            origin: Origin result persisted on the session.
            result: Flow result returned by the origin engine.
            ctx: Current conversation context.
        """
        if result.accepted_proofs and origin.proof_of_origin is None:
            origin.proof_of_origin = ProofOfOriginInfo(
                accepted_proofs=result.accepted_proofs,
            )

        if result.non_preferential_result is not None:
            origin.non_preferential_result = result.non_preferential_result

        if result.evidence_checklist is not None:
            origin.evidence_checklist = result.evidence_checklist

        if ctx.direct_transport is None:
            return

        if origin.evidence is None:
            origin.evidence = OriginEvidenceBundle()

        confirmed = bool(ctx.direct_transport)
        origin.evidence.direct_transport = OriginEvidence(
            evidence_type="direct_transport",
            status="present" if confirmed else "needs_review",
            value="confirmed" if confirmed else "not confirmed",
            notes=(
                "Direct transport was confirmed by the user."
                if confirmed
                else "Direct transport was not confirmed; non-manipulation evidence may be required."
            ),
        )

    def _handle_requires_more_info(
        self,
        session: SessionState,
        result: OriginFlowResult,
    ) -> AssistantResponse:
        """Handle requires_more_info by mapping next_field to appropriate substage."""
        next_field = result.next_field

        if next_field == "partner_country":
            session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
            prompt = self._build_target_market_question(session.language)
        elif next_field == "manufacturing_description":
            session.origin_substage = OriginSubStage.ASK_MANUFACTURING
            prompt = self._build_manufacturing_question(result, session.language)
        elif next_field == "bom_provided":
            session.origin_substage = OriginSubStage.ASK_BOM
            prompt = self._build_bom_question(result, session.language)
        elif next_field == "input_hs_codes":
            session.origin_substage = OriginSubStage.ASK_INPUT_HS_CODES
            prompt = self._build_input_hs_codes_question(session.language)
        elif next_field == "proof_of_origin_available":
            session.origin_substage = OriginSubStage.ASK_PROOF
            prompt = self._build_proof_question(result, session.language)
        elif next_field == "consult_if_no_proof":
            session.origin_substage = OriginSubStage.ASK_CONSULT
            prompt = self._build_consult_question(result, session.language)
        elif next_field == "direct_transport":
            session.origin_substage = OriginSubStage.ASK_DIRECT_TRANSPORT
            prompt = result.next_question or "Did the goods travel directly from the partner country to the EU?"
        else:
            # Default to BOM if unknown
            session.origin_substage = OriginSubStage.ASK_BOM
            prompt = result.next_question or "Please provide additional information."

        return AssistantResponse(
            stage=SessionStage.ORIGIN,
            message="",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=prompt,
        )

    def _build_target_market_question(self, language: str) -> str:
        """Build initial question for trade direction and target market."""
        if language == "bg":
            return "Нека определим преференциалния произход.\n\n**Каква е посоката на търговията и коя е държавата?**\n\n_Например: 'внос от Япония' или 'износ за Канада'_"
        return "Let's determine preferential origin.\n\n**What is the trade direction and which country?**\n\n_For example: 'import from Japan' or 'export to Canada'_"

    def _build_direction_question(self, language: str) -> str:
        """ORIG-015: Build question asking for trade direction clarification."""
        if language == "bg":
            return (
                "**Внасяте в ЕС или изнасяте от ЕС?**\n\n_Например: 'внос' или 'износ'_"
            )
        return "**Are you importing into the EU or exporting from the EU?**\n\n_For example: 'import' or 'export'_"

    def _build_product_or_taric_question(self, language: str) -> str:
        """Build question asking for product classification before origin."""
        if language == "bg":
            return (
                "За да определя произход, първо ми трябва продуктът или TARIC/HS кодът.\n\n"
                "**Моля, опишете продукта за класиране или посочете TARIC код.**"
            )
        return (
            "To determine origin, I first need the product classification.\n\n"
            "**Please describe the product for classification or provide a TARIC/HS code.**"
        )

    def _build_proof_question(self, result: OriginFlowResult, language: str) -> str:
        """Build question asking about proof of origin availability."""
        accepted = result.accepted_proofs
        proofs_str = ", ".join(accepted) if accepted else "proof of origin"
        agreement = result.agreement or "the relevant agreement"

        if language == "bg":
            return f"Намерено споразумение: **{agreement}**.\n\nПриети доказателства: {proofs_str}.\n\n**Разполагате ли с някое от тези доказателства за произход?** (да/не)"
        return f"Agreement found: **{agreement}**.\n\nAccepted proofs: {proofs_str}.\n\n**Do you have any of these proofs of origin available?** (yes/no)"

    def _build_consult_question(self, result: OriginFlowResult, language: str) -> str:
        """Build question asking if user wants to consult when no proof available."""
        if language == "bg":
            return "Няма налично доказателство за произход. Стандартните (МНО) ставки ще се прилагат, освен ако не може да се намери алтернативна възможност.\n\n**Бихте ли искали да проучим опции (напр. задна дата доказателство, декларация от доставчик)?** (да/не)"
        return "No proof of origin is available. Standard (MFN) rates will apply unless an alternative arrangement can be found.\n\n**Would you like to explore options (e.g., retrospective proof, supplier declaration)?** (yes/no)"

    def _build_manufacturing_question(
        self, result: OriginFlowResult, language: str
    ) -> str:
        """Build question asking for manufacturing description."""
        agreement = result.agreement or "the relevant agreement"
        if language == "bg":
            return f"Ще проверя спрямо **{agreement}**.\n\n**Моля, опишете производствените/преработвателните стъпки, приложени върху продукта **\n\n_Например: 'сглобяване от внесени компоненти', 'изцяло произведено'_"
        return f"I'll check against **{agreement}**.\n\n**Please describe the manufacturing/processing steps applied to the product**\n\n_For example: 'assembled from imported components', 'wholly manufactured'_"

    def _build_bom_question(self, result: OriginFlowResult, language: str) -> str:
        """Build question asking for BOM."""
        if language == "bg":
            return "**Моля, предоставете списъка на материалите (BOM) с разбивка на произхода и стойността** за всички компоненти и материали, използвани в производството."
        return "**Please provide the bill of materials (BOM) with origin and value breakdown** for all components and materials used in production."

    def _build_input_hs_codes_question(self, language: str) -> str:
        """ORIG-017: Build question asking for HS codes of non-originating inputs."""
        if language == "bg":
            return "**Какви са HS кодовете на непроизходящите материали/входове, използвани?** (Разделени със запетая, напр. 5208.11, 9606.21)"
        return "**What are the HS codes of the non-originating materials/inputs used?** (Comma-separated, e.g., 5208.11, 9606.21)"

    def _format_origin_complete_message(
        self,
        session: SessionState,
        result: OriginFlowResult,
    ) -> str:
        """Format the final origin determination message."""
        language = session.language
        agreement = result.agreement or "the relevant agreement"

        if language == "bg":
            if result.status == "preferential":
                return f"✅ **Преференциален произход потвърден** спрямо {agreement}.\n\n{result.explanation}"
            elif result.status == "non_preferential":
                return f"❌ **Без преференциален произход** спрямо {agreement}.\n\n{result.explanation}"
            elif result.status == "conditions_not_met":
                return f"❌ **Условията не са изпълнени** спрямо {agreement}.\n\n{result.explanation}"
            elif result.status == "conditions_met_need_proof":
                return f"✅ **Условията са изпълнени**, но се изисква доказателство за произход спрямо {agreement}.\n\n{result.explanation}"
            else:
                return f"Резултат от определяне на произход: {result.explanation}"
        else:
            if result.status == "preferential":
                return f"✅ **Preferential origin confirmed** under {agreement}.\n\n{result.explanation}"
            elif result.status == "non_preferential":
                return f"❌ **No preferential origin** under {agreement}.\n\n{result.explanation}"
            elif result.status == "conditions_not_met":
                return f"❌ **Conditions not met** under {agreement}.\n\n{result.explanation}"
            elif result.status == "conditions_met_need_proof":
                return f"✅ **Conditions met**, but proof of origin required under {agreement}.\n\n{result.explanation}"
            else:
                return f"Origin determination result: {result.explanation}"

    def _transition_to_valuation(
        self, session: SessionState, prefix_msg: str = ""
    ) -> AssistantResponse:
        """Transition to valuation stage."""
        session.stage = SessionStage.VALUATION
        session.valuation_substage = ValuationSubStage.ASK_VALUE

        if session.language == "bg":
            prompt = "Нека изчислим митническата стойност и митата.\n\n**Каква е стойността на фактурата и валутата?**\n\n_Например: '5000 EUR' или '$12,500'_\n\n_Напишете 'skip', за да приключите без оценка._"
        else:
            prompt = "Now let's calculate the customs value and duties.\n\n**What is the invoice value and currency?**\n\n_For example: '5000 EUR' or '$12,500'_\n\n_Type 'skip' to finish without valuation._"

        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=prefix_msg,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=prompt,
        )


class ConversationHandler:
    def __init__(
        self,
        classifier,
        ecj_search,
        origin_engine,
        valuation_orchestrator,
        context_extractor,
        response_formatter,
    ):
        self.classifier = classifier
        self.ecj_search = ecj_search
        self.origin_engine = origin_engine
        self.valuation_orchestrator = valuation_orchestrator
        self.context_extractor = context_extractor
        self.response_formatter = response_formatter
        # ORIG-012: Initialize the conversational origin flow driver
        self.origin_conversation = OriginConversationHandler(origin_engine)

    def _use_mock_demo(self) -> bool:
        """Return True only when the real MockLLMProvider is wired in.

        Checking the provider type (not an env var) means unit tests that patch
        individual engines directly are never affected — isinstance() on a
        MagicMock returns False for any concrete class.
        """
        try:
            from customs_assistant.core.mock_llm_provider import MockLLMProvider as _MP
            return isinstance(getattr(self.classifier, "llm", None), _MP)
        except Exception:
            return False

    async def handle_greeting(
        self,
        session: SessionState,
        message: str,
        image_base64: str | None = None,
    ) -> AssistantResponse:
        session.stage = SessionStage.CLASSIFICATION
        return await self.handle_classification(session, message, image_base64)

    async def handle_classification(
        self,
        session: SessionState,
        message: str,
        image_base64: str | None = None,
    ) -> AssistantResponse:
        if session.item is None:
            session.item = Item(
                description=message,
                image_base64=image_base64,
                language=session.language,
            )
        else:
            session.item.description += f" {message}"
            session.item.language = session.language

        if session.conversation_context.source_country:
            session.item.country_of_origin = session.conversation_context.source_country

        result = await self.classifier.classify(session.item)
        result.correlation_id = session.session_id
        if result.needs_clarification:
            return AssistantResponse(
                stage=SessionStage.CLASSIFICATION,
                message=result.clarification_question,
                needs_input=True,
                input_prompt=result.clarification_question,
            )

        session.classification = result
        session.item.taric_code = result.taric_code

        ecj_rulings = list(result.ecj_rulings)
        if not ecj_rulings:
            ecj_rulings = await self.ecj_search.search(
                taric_code=result.taric_code,
                product_description=session.item.description,
            )
        session.ecj_rulings = ecj_rulings

        msg = self.response_formatter.format_classification_result(result, ecj_rulings)

        # Offer next steps as part of the message (not a forced prompt bubble)
        ctx = session.conversation_context
        next_steps = ""
        if session.language == "bg":
            if ctx.detected_countries:
                countries_str = ", ".join(ctx.detected_countries).upper()
                next_steps = (
                    f"\n\n---\n\n📍 **Следващи стъпки:** Забелязах, че споменахте {countries_str}. "
                    f"Можете да продължите с:\n"
                    f'- **Проверка на преференциален произход** → Кажете "провери произхода" или преминете към раздел "Произход"\n'
                    f'- **Изчисляване на митническа стойност** → Преминете към раздел "Стойност"\n'
                    f"- **Добавете повече контекст за класификацията** → Просто продължете да описвате продукта"
                )
            else:
                next_steps = (
                    "\n\n---\n\n📍 **Следващи стъпки:** Сега, когато имаме класификацията, можете да:\n"
                    '- **Проверите преференциален произход** → Кажете "провери произхода" или преминете към раздел "Произход"\n'
                    '- **Изчислите митническа стойност** → Преминете към раздел "Стойност"\n'
                    "- **Добавите повече контекст** → Просто продължете да описвате продукта"
                )
        else:
            if ctx.detected_countries:
                countries_str = ", ".join(ctx.detected_countries).upper()
                next_steps = (
                    f"\n\n---\n\n📍 **Next steps:** I noticed you mentioned {countries_str}. You can:\n"
                    f'- **Check preferential origin** → Say "check origin" or switch to the Origin tab\n'
                    f"- **Calculate customs value** → Switch to the Valuation tab\n"
                    f"- **Add more classification context** → Just keep describing the product"
                )
            else:
                next_steps = (
                    "\n\n---\n\n📍 **Next steps:** Now that we have the classification, you can:\n"
                    '- **Check preferential origin** → Say "check origin" or switch to the Origin tab\n'
                    "- **Calculate customs value** → Switch to the Valuation tab\n"
                    "- **Add more classification context** → Just keep describing the product"
                )

        return AssistantResponse(
            stage=SessionStage.CLASSIFICATION,  # Stay in classification - don't transition
            message=msg + next_steps,
            classification=result,
            ecj_rulings=ecj_rulings,
            needs_input=True,
            input_prompt=None,  # No forced prompt bubble - stay in conversation
        )

    async def handle_origin(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        if self._use_mock_demo():
            return _build_mock_origin_final(session)

        if message.strip().lower() in {
            "skip",
            "skip origin",
            "skip origin check",
            "пропусни",
            "пропусни произход",
        }:
            return self.origin_conversation._transition_to_valuation(session)

        # Detect "fresh start" intent messages — these are triggers from UI
        # buttons that should initialize the origin flow.
        _fresh_intent_phrases = [
            "i want to check preferential origin",
            "check preferential origin for a new product",
            "check preferential origin for taric code",
            "start fresh origin",
            "check origin",
            "check the origin",
            "провери произхода",
        ]
        is_fresh_intent = any(
            phrase in message.lower() for phrase in _fresh_intent_phrases
        )

        substage = session.origin_substage

        # If this is a fresh-start intent and we haven't begun the origin
        # substage flow yet, respond with the origin welcome prompt.
        if is_fresh_intent and (
            substage is None or substage == OriginSubStage.ASK_TARGET_MARKET
        ):
            # Reset origin context for fresh start
            session.origin_substage = OriginSubStage.ASK_TARGET_MARKET
            if session.language == "bg":
                prompt = (
                    "Нека определим преференциалния произход на вашия продукт.\n\n"
                    "**Каква е посоката на търговията и коя е държавата?**\n\n"
                    "_Например: 'внос от Япония' или 'износ за Канада'_"
                )
            else:
                prompt = (
                    "Let's determine the preferential origin for your product.\n\n"
                    "**What is the trade direction and which country?**\n\n"
                    "_For example: 'import from Japan' or 'export to Canada'_"
                )
            return AssistantResponse(
                stage=SessionStage.ORIGIN,
                message="",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                needs_input=True,
                input_prompt=prompt,
            )

        # If we're starting fresh (no substage set), initialize it
        if session.origin_substage is None:
            session.origin_substage = OriginSubStage.ASK_TARGET_MARKET

        # ORIG-012: Delegate to the conversational origin handler
        return await self.origin_conversation.handle_turn(session, message)

    def _build_method_d_question(self, language: str) -> str:
        """Build prompt asking for Method D (Deductive Value) data."""
        if language == "bg":
            return (
                "Методи A, B и C не дадоха резултат. Прилагаме **Метод D (Дедуктивна стойност)**.\n\n"
                "**Моля, предоставете следните данни:**\n"
                "- Цена на препродажба в ЕС за единица (в най-голямото обобщено количество)\n"
                "- Комисионни\n"
                "- Транспортни разходи в рамките на ЕС\n"
                "- Застраховка в рамките на ЕС\n"
                "- Вносни мита и данъци\n\n"
                "_Например: '300 EUR препродажба, 30 EUR комисионни, 15 EUR транспорт ЕС, 5 EUR застраховка, 25 EUR мита'_\n\n"
                "_Напишете 'skip', за да преминете към Метод E._"
            )
        return (
            "Methods A, B, and C did not produce a result. Applying **Method D (Deductive Value)**.\n\n"
            "**Please provide the following data:**\n"
            "- EU resale price per unit (at the greatest aggregate quantity)\n"
            "- Commissions\n"
            "- Transport costs within the EU\n"
            "- Insurance within the EU\n"
            "- Import duties and taxes\n\n"
            "_For example: '300 EUR resale, 30 EUR commissions, 15 EUR EU transport, 5 EUR insurance, 25 EUR duties'_\n\n"
            "_Type 'skip' to try Method E, or 'reverse' to apply Method E before Method D per UCC Art. 74(1)._"
        )

    def _build_method_e_question(self, language: str) -> str:
        """Build prompt asking for Method E (Computed Value) data."""
        if language == "bg":
            return (
                "Метод D не е приложим. Прилагаме **Метод E (Изчислена стойност)**.\n\n"
                "**Моля, предоставете следните данни:**\n"
                "- Разходи за материали\n"
                "- Разходи за производство/изработка\n"
                "- Печалба и общи разходи (сума или процент)\n"
                "- Транспорт до границата на ЕС\n"
                "- Застраховка до границата на ЕС\n\n"
                "_Например: '150 EUR материали, 50 EUR изработка, 10% печалба, 20 EUR транспорт, 3 EUR застраховка'_\n\n"
                "_Напишете 'skip', за да преминете към Метод F._"
            )
        return (
            "Method D is not applicable. Applying **Method E (Computed Value)**.\n\n"
            "**Please provide the following data:**\n"
            "- Cost of materials\n"
            "- Cost of fabrication/processing\n"
            "- Profit & general expenses (amount or percentage)\n"
            "- Transport to EU border\n"
            "- Insurance to EU border\n\n"
            "_For example: '150 EUR materials, 50 EUR fabrication, 10% profit, 20 EUR transport, 3 EUR insurance'_\n\n"
            "_Type 'skip' to try Method F (fall-back)._"
        )

    async def _handle_transfer_pricing_substage(
        self, session: SessionState, message: str
    ) -> AssistantResponse:
        """Handle user's Yes/No response to the transfer pricing question (VAL-302)."""
        msg = message.lower().strip()

        val_input: ValuationInput = session.pending_transfer_pricing_input

        if msg in ("yes", "y"):
            val_input.relationship_justified = True
            val_input.warnings.append(
                "User confirmed possession of a valid transfer pricing study. "
                "Method A (Transaction Value) may proceed."
            )
        else:
            val_input.relationship_justified = False
            val_input.warnings.append(
                "User does not possess a valid transfer pricing study. "
                "Transaction Value (Method A) is not applicable per Art. 70(3)(d)."
            )

        session.valuation_substage = None
        session.pending_transfer_pricing_input = None

        if not session.item.country_of_origin:
            return self._ask_for_origin(session)

        # After transfer pricing, check assists
        return self._ask_assists_check(session)

    def _handle_assists_check(
        self, session: SessionState, message: str
    ) -> AssistantResponse:
        """MVP-207: Handle user's response to the assists question (Art. 71(1)(b)(ii))."""
        ctx = session.conversation_context
        msg = message.lower().strip()

        # Use startswith to handle compound responses like "yes, 5000 EUR"
        applies = msg.startswith(("yes", "y"))

        ctx.assists_applies = applies

        if applies:
            import re
            value_match = re.search(r"(\d+(?:\.\d+)?)", message.replace(",", ""))
            assists_value = Decimal(value_match.group(1)) if value_match else None
            ctx.assists_value = assists_value
        else:
            ctx.assists_value = Decimal("0")

        session.valuation_substage = ValuationSubStage.ASK_ROYALTIES_CHECK
        from customs_assistant.valuation.conditions import ROYALTIES_QUESTION

        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message="",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=ROYALTIES_QUESTION,
        )

    def _handle_royalties_check(
        self, session: SessionState, message: str
    ) -> AssistantResponse:
        """MVP-207: Handle user's response to the royalties question (Art. 71(1)(c))."""
        ctx = session.conversation_context
        msg = message.lower().strip()

        applies = msg.startswith(("yes", "y"))

        ctx.royalties_applies = applies

        if applies:
            import re
            value_match = re.search(r"(\d+(?:\.\d+)?)", message.replace(",", ""))
            royalties_value = Decimal(value_match.group(1)) if value_match else None
            ctx.royalties_value = royalties_value
        else:
            ctx.royalties_value = Decimal("0")

        session.valuation_substage = ValuationSubStage.ASK_RELATED_PARTY_CHECK
        from customs_assistant.valuation.conditions import RELATED_PARTY_QUESTION

        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message="",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=RELATED_PARTY_QUESTION,
        )

    async def _handle_related_party_check(
        self, session: SessionState, message: str
    ) -> AssistantResponse:
        """MVP-207: Handle user's response to the related-party question (Art. 70(3)(a)).

        After recording the answer, builds a ValuationInput with all three
        condition answers injected (assists, royalties, related-party) and
        triggers the full valuation calculation.
        """
        ctx = session.conversation_context
        msg = message.lower().strip()

        is_related = msg.startswith(("yes", "y"))
        ctx.related_party = is_related

        if is_related:
            # Detect whether the user indicates the price is acceptable.
            # Keywords cover: "transfer pricing study", "arm's length",
            # "price not influenced", "circumstances of the sale",
            # "acceptable price", "justified", "independent"
            justified = any(
                keyword in message.lower()
                for keyword in (
                    "circumstances",
                    "justif",
                    "independent",
                    "arm's length",
                    "transfer pricing",
                    "price is acceptable",
                    "price acceptable",
                    "not influenced",
                    "not affected",
                )
            )
            ctx.related_party_justified = justified
        else:
            ctx.related_party_justified = None

        session.valuation_substage = None

        if not session.item.country_of_origin:
            return self._ask_for_origin(session)

        # Build ValuationInput with all three condition answers injected
        val_input = self._build_val_input_with_conditions(session)

        # Run valuation calculation with condition-enriched input
        return await self._run_valuation_calculation(session, val_input)

    def _build_val_input_with_conditions(
        self, session: SessionState
    ) -> ValuationInput:
        """Build ValuationInput from session state, injecting condition answers.

        Populates:
        - additions.assists from conversation_context.assists_value
        - additions.royalties from conversation_context.royalties_value
        - buyer_seller_related / relationship_justified from context
        """
        ctx = session.conversation_context
        val_input = self._get_or_create_valuation_input(session)

        if ctx.assists_applies and ctx.assists_value:
            val_input.additions.assists = ctx.assists_value

        if ctx.royalties_applies and ctx.royalties_value:
            val_input.additions.royalties = ctx.royalties_value

        val_input.buyer_seller_related = ctx.related_party or False
        val_input.relationship_justified = ctx.related_party_justified or False

        return val_input

    def _populate_condition_audit(
        self, val_result: ValuationResult, session: SessionState
    ) -> None:
        """MVP-207: Record valuation condition answers on the result.

        Reads the conversation context for assists, royalties, and related-party
        answers and appends them to ``val_result.valuation_conditions`` as
        ``ValuationCondition`` instances for the audit trail.
        """
        from customs_assistant.core.models import ValuationCondition

        ctx = session.conversation_context
        conditions: list[ValuationCondition] = []

        if ctx.assists_applies is not None:
            note = (
                f"Assists {'apply' if ctx.assists_applies else 'do not apply'} "
                f"(Art. 71(1)(b)(ii))."
            )
            if ctx.assists_value:
                note += f" Value: {ctx.assists_value} EUR."
            conditions.append(ValuationCondition(
                condition_type="assists",
                applies=ctx.assists_applies,
                value=ctx.assists_value,
                note=note,
            ))

        if ctx.royalties_applies is not None:
            note = (
                f"Royalties {'are' if ctx.royalties_applies else 'are not'} "
                f"a condition of sale (Art. 71(1)(c))."
            )
            if ctx.royalties_value:
                note += f" Value: {ctx.royalties_value} EUR."
            conditions.append(ValuationCondition(
                condition_type="royalties",
                applies=ctx.royalties_applies,
                value=ctx.royalties_value,
                note=note,
            ))

        if ctx.related_party is not None:
            justified = ctx.related_party_justified
            if ctx.related_party and justified:
                note = "Related-party relationship confirmed and price justified. Method A may apply (Art. 70(3)(a))."
            elif ctx.related_party and not justified:
                note = "Related-party relationship confirmed but price NOT justified. Method A blocked (Art. 70(3)(a))."
            else:
                note = "Parties are not related. Method A applies."
            conditions.append(ValuationCondition(
                condition_type="related_party",
                applies=ctx.related_party,
                note=note,
            ))

        if conditions:
            val_result.valuation_conditions = conditions

    async def _handle_method_d_substage(
        self, session: SessionState, message: str
    ) -> AssistantResponse:
        """Handle user response when in ASK_METHOD_D substage."""
        msg = message.lower().strip()

        # User requests D/E reversal per UCC Art. 74(1)
        if msg == "reverse" and not session.conversation_context.method_d_e_reversal_requested:
            session.conversation_context.method_d_e_reversal_requested = True
            session.valuation_substage = ValuationSubStage.ASK_METHOD_E
            prompt = self._build_method_e_question(session.language)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message="Reversal requested: applying Method E before Method D per UCC Art. 74(1).",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )

        # User declines Method D -- skip to Method E (or F if reversal already applied)
        if msg in ["skip", "no", "n"]:
            if session.conversation_context.method_d_e_reversal_requested:
                # E was already tried before D (reversal), skip directly to F
                return await self._run_method_f_only(session)
            # Standard order: skip D, try E
            session.valuation_substage = ValuationSubStage.ASK_METHOD_E
            prompt = self._build_method_e_question(session.language)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message="Skipping Method D (Deductive Value).",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )

        # User provided Method D data
        try:
            deductive_input = await self.valuation_orchestrator.extract_method_d_data(message)
        except Exception:
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message="Could not parse Method D data. Please provide the data again or type 'skip'.",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=self._build_method_d_question(session.language),
            )

        # Store in session context for audit
        session.conversation_context.method_d_data = deductive_input.model_dump()

        # Build ValuationInput from session state
        val_input = self._get_or_create_valuation_input(session)
        val_result = await self.valuation_orchestrator.calculate_method_d(
            val_input, deductive_input, session.item
        )

        # If Method D fails (negative value), fall through to Method E
        if val_result.valuation_method == "Failed":
            session.valuation_substage = ValuationSubStage.ASK_METHOD_E
            prompt = self._build_method_e_question(session.language)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=f"Method D calculation failed: {val_result.fallback_reason}",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )

        # Method D succeeded -- proceed to final response
        self._populate_condition_audit(val_result, session)
        attach_valuation_cascade_review(
            val_result,
            val_input,
            item_info=session.item,
            deductive_input=deductive_input,
        )
        session.valuation = val_result
        session.stage = SessionStage.COMPLETE
        session.valuation_substage = None
        return self._build_final_valuation_response(session, val_result)

    async def _handle_method_e_substage(
        self, session: SessionState, message: str
    ) -> AssistantResponse:
        """Handle user response when in ASK_METHOD_E substage."""
        # User declines Method E
        if message.lower().strip() in ["skip", "no", "n"]:
            if session.conversation_context.method_d_e_reversal_requested:
                # Reversal mode: E was first; now try D
                session.valuation_substage = ValuationSubStage.ASK_METHOD_D
                prompt = self._build_method_d_question(session.language)
                return AssistantResponse(
                    stage=SessionStage.VALUATION,
                    message="Skipping Method E (Computed Value). Trying Method D next.",
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    origin=session.origin,
                    needs_input=True,
                    input_prompt=prompt,
                )
            return await self._run_method_f_only(session)

        # User provided Method E data
        try:
            computed_input = await self.valuation_orchestrator.extract_method_e_data(message)
        except Exception:
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message="Could not parse Method E data. Please provide the data again or type 'skip'.",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=self._build_method_e_question(session.language),
            )

        # Store in session context for audit
        session.conversation_context.method_e_data = computed_input.model_dump()

        # Build ValuationInput from session state
        val_input = self._get_or_create_valuation_input(session)
        val_result = await self.valuation_orchestrator.calculate_method_e(
            val_input, computed_input, session.item
        )

        # If Method E fails, try D next (reversal mode) or fall through to F (standard)
        if val_result.valuation_method == "Failed":
            if session.conversation_context.method_d_e_reversal_requested:
                session.valuation_substage = ValuationSubStage.ASK_METHOD_D
                prompt = self._build_method_d_question(session.language)
                return AssistantResponse(
                    stage=SessionStage.VALUATION,
                    message=f"Method E calculation failed: {val_result.fallback_reason}",
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    origin=session.origin,
                    needs_input=True,
                    input_prompt=prompt,
                )
            return await self._run_method_f_only(session)

        # Method E succeeded -- proceed to final response
        self._populate_condition_audit(val_result, session)
        attach_valuation_cascade_review(
            val_result,
            val_input,
            item_info=session.item,
            computed_input=computed_input,
        )
        session.valuation = val_result
        session.stage = SessionStage.COMPLETE
        session.valuation_substage = None
        return self._build_final_valuation_response(session, val_result)

    def _get_or_create_valuation_input(self, session: SessionState) -> ValuationInput:
        """Build ValuationInput from session state, reusing existing data if available."""
        if session.invoice_analysis:
            return self.valuation_orchestrator._create_valuation_input(session.invoice_analysis)
        return ValuationInput(
            base_price=Decimal(str(session.conversation_context.invoice_value or 0)),
            currency=session.conversation_context.currency or "EUR",
            invoice_date=date.today(),
            incoterm=session.conversation_context.incoterm or "CIF",
        )

    async def _run_method_f_only(self, session: SessionState) -> AssistantResponse:
        """Run only Method F (fall-back) when D and E are skipped or fail."""
        val_input = self._get_or_create_valuation_input(session)
        if session.conversation_context.method_d_e_reversal_requested:
            val_input.reverse_d_e = True

        val_result = await self.valuation_orchestrator.calculate_method_f(
            val_input, session.item
        )

        self._populate_condition_audit(val_result, session)
        attach_valuation_cascade_review(val_result, val_input, item_info=session.item)
        session.valuation = val_result
        session.stage = SessionStage.COMPLETE
        session.valuation_substage = None
        return self._build_final_valuation_response(session, val_result)

    def _build_final_valuation_response(
        self, session: SessionState, val_result
    ) -> AssistantResponse:
        """Build the final response after valuation is complete."""
        is_preferential = session.origin and session.origin.qualifies_preferential
        if is_preferential:
            val_result.duty_rate = 0.0
            val_result.duty_amount = 0.0
            val_result.total_landed_cost = val_result.customs_value

        duty_details = {
            "customs_value": val_result.customs_value,
            "duty_rate_percent": val_result.duty_rate,
            "duty_amount": val_result.duty_amount,
            "currency": val_result.currency,
        }
        origin_country = session.item.country_of_origin or "Unknown"

        return self.response_formatter.build_final_response(
            session,
            val_result.duty_rate,
            duty_details,
            origin_country,
            is_preferential,
        )

    def _ask_assists_check(self, session: SessionState) -> AssistantResponse:
        """MVP-207: Start the three-condition valuation check (assists, royalties, related party)."""
        from customs_assistant.valuation.conditions import ASSISTS_QUESTION

        session.valuation_substage = ValuationSubStage.ASK_ASSISTS_CHECK
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message="",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=ASSISTS_QUESTION,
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
            input_prompt=msg,
        )

    async def handle_valuation(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        if self._use_mock_demo():
            return _build_mock_valuation_final(session)

        # --- Handle Method D/E substage data collection ---
        current_substage = session.valuation_substage

        if current_substage == ValuationSubStage.ASK_METHOD_D:
            return await self._handle_method_d_substage(session, message)

        if current_substage == ValuationSubStage.ASK_METHOD_E:
            return await self._handle_method_e_substage(session, message)

        if current_substage == ValuationSubStage.ASK_TRANSFER_PRICING:
            return await self._handle_transfer_pricing_substage(session, message)

        # MVP-207: Valuation condition substages
        if current_substage == ValuationSubStage.ASK_ASSISTS_CHECK:
            return self._handle_assists_check(session, message)

        if current_substage == ValuationSubStage.ASK_ROYALTIES_CHECK:
            return self._handle_royalties_check(session, message)

        if current_substage == ValuationSubStage.ASK_RELATED_PARTY_CHECK:
            return await self._handle_related_party_check(session, message)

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

            question = (
                await self.valuation_orchestrator.generate_clarification_question(
                    analysis
                )
            )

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
                session.item.country_of_origin = (
                    session.conversation_context.detected_countries[-1].upper()
                )

        try:
            val_input = await self.valuation_orchestrator.collect_missing_data(
                session.invoice_analysis, message
            )
        except TransferPricingRequiredError as e:
            session.valuation_substage = ValuationSubStage.ASK_TRANSFER_PRICING
            session.pending_transfer_pricing_input = e.valuation_input
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=str(e),
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=str(e),
            )

        if not session.item.country_of_origin:
            return self._ask_for_origin(session)

        return await self._run_valuation_calculation(session, val_input)

    async def _run_valuation_calculation(
        self, session: SessionState, val_input: ValuationInput | None = None
    ) -> AssistantResponse:
        if not val_input:
            if session.invoice_analysis:
                raw_price = session.invoice_analysis.base_price
                # VAL-106: Block if base price is missing or zero
                if raw_price is None or float(raw_price) <= 0:
                    msg = "BLOCKED: Invoice base price could not be determined from the document. Please provide the total invoice value manually."
                    return AssistantResponse(
                        stage=SessionStage.VALUATION,
                        message=msg,
                        classification=session.classification,
                        ecj_rulings=session.ecj_rulings,
                        origin=session.origin,
                        needs_input=True,
                        input_prompt=msg,
                    )
                val_input = ValuationInput(
                    base_price=raw_price,
                    currency=session.invoice_analysis.currency or "EUR",
                    invoice_date=date.today(),
                    incoterm=session.invoice_analysis.incoterm or "CIF",
                )
            else:
                # No analysis at all — ask for the invoice value
                msg = "BLOCKED: Invoice base price could not be determined from the document. Please provide the total invoice value manually."
                return AssistantResponse(
                    stage=SessionStage.VALUATION,
                    message=msg,
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    origin=session.origin,
                    needs_input=True,
                    input_prompt=msg,
                )

        # VAL-106: If the price was manually provided after the LLM failed to extract it,
        # flag the input for audit — the original extraction was zero or missing.
        original_price = session.invoice_analysis.base_price if session.invoice_analysis else None
        if original_price is None or float(original_price) <= 0:
            val_input.requires_human_review = True

        # Sync back to context for the formatter
        session.conversation_context.invoice_value = float(val_input.base_price)
        session.conversation_context.currency = val_input.currency
        session.conversation_context.incoterm = val_input.incoterm

        # Apply D/E reversal if requested
        if session.conversation_context.method_d_e_reversal_requested:
            val_input.reverse_d_e = True

        val_result = await self.valuation_orchestrator.calculate(
            val_input, session.item
        )
        val_result.correlation_id = session.session_id

        # MVP-207: Populate valuation condition audit trail from conversation context
        self._populate_condition_audit(val_result, session)
        attach_valuation_cascade_review(val_result, val_input, item_info=session.item)

        # --- Detect Method D/E sentinel results ---
        if val_result.valuation_method == METHOD_AWAITING_D:
            session.valuation_substage = ValuationSubStage.ASK_METHOD_D
            prompt = self._build_method_d_question(session.language)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=val_result.fallback_reason or "",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )

        if val_result.valuation_method == METHOD_AWAITING_E:
            session.valuation_substage = ValuationSubStage.ASK_METHOD_E
            prompt = self._build_method_e_question(session.language)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=val_result.fallback_reason or "",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )

        is_preferential = session.origin and session.origin.qualifies_preferential

        if is_preferential:
            val_result.duty_rate = 0.0
            val_result.duty_amount = 0.0
            val_result.total_landed_cost = val_result.customs_value

        duty_details = {
            "customs_value": val_result.customs_value,
            "duty_rate_percent": val_result.duty_rate,
            "duty_amount": val_result.duty_amount,
            "currency": val_result.currency,
        }

        session.valuation = val_result
        session.stage = SessionStage.COMPLETE

        origin_country = session.item.country_of_origin or "Unknown"

        return self.response_formatter.build_final_response(
            session,
            val_result.duty_rate,
            duty_details,
            origin_country,
            is_preferential,
        )
