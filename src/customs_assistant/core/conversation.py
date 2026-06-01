import asyncio
import hashlib
import json
import logging
import re
from decimal import Decimal

from customs_assistant.core.config import get_classification_config
from customs_assistant.core.models import (
    AssistantResponse,
    ClassificationResult,
    ClassificationTurnIntent,
    ConfidenceLevel,
    EvidenceProvenance,
    InvoiceAnalysis,
    Item,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
    OriginSubStage,
    PendingClassificationRevision,
    ProofOfOriginInfo,
    RevisionDomain,
    RevisionIntent,
    RevisionOutcome,
    SessionStage,
    SessionState,
    SuggestedAction,
    ValuationResult,
    ValuationSubStage,
)
from customs_assistant.core.fact_builders import OriginCanonicalFacts, ValuationCanonicalFacts
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.localization import localized_message, prompt_response_instruction
from customs_assistant.core.services import OriginService, ValuationService
from customs_assistant.valuation.cascade_review import attach_valuation_cascade_review
from customs_assistant.valuation.models import TransferPricingRequiredError, ValuationInput

logger = logging.getLogger(__name__)

CLASSIFICATION_CORRECTION_MARKERS: tuple[str, ...] = (
    "actually",
    "correction",
    "correcting",
    "i made a mistake",
    "i was mistaken",
    "i got it wrong",
    "i misspoke",
    "my mistake",
    "please re-check",
    "please recheck",
    "re-check",
    "recheck",
    "reclassify",
    "re-classify",
    "instead",
    "rather",
    "not blank",
    "not unrecorded",
    "pre-recorded",
    "prerecorded",
    "recorded with music",
    "всъщност",
    "обърках",
    "грешка",
    "поправка",
    "поправям",
    "преразгледай",
    "провери пак",
    "не са празни",  # noqa: RUF001
    "не е праз",  # noqa: RUF001
    "имат музика",
    "има музика",
    "записани",
    "записана",
    "записано",
)

DISAGREEMENT_ONLY_MARKERS: tuple[str, ...] = (
    "wrong code",
    "wrong result",
    "wrong classification",
    "this is wrong",
    "that is wrong",
    "this is incorrect",
    "that is incorrect",
    "incorrect",
    "not correct",
    "try again",
    "recalculate",
    "re-check",
    "recheck",
    "не е вярно",  # noqa: RUF001
    "грешно",  # noqa: RUF001
)

CLASSIFICATION_RESULT_QUESTION_MARKERS: tuple[str, ...] = (
    "why",
    "explain",
    "how did",
    "how do",
    "what does",
    "what is",
    "what makes",
    "why did",
    "why is",
    "can you walk",
    "разясни",
    "обясни",
    "защо",
)

CLASSIFICATION_COMPARISON_MARKERS: tuple[str, ...] = (
    "why not",
    "compare",
    "instead of",
    "rather than",
    "vs",
    "versus",
    "not code",
    "not heading",
    "защо не",
    "сравни",
)

CLASSIFICATION_PRODUCT_FACT_MARKERS: tuple[str, ...] = (
    "made of",
    "material",
    "composition",
    "contains",
    "with",
    "has",
    "for use",
    "used for",
    "intended",
    "dimensions",
    "weight",
    "size",
    "it is",
    "they are",
    "product is",
    "made in",
    "произвед",
    "материал",
    "съдържа",
)

CLASSIFICATION_INTENT_SYSTEM_PROMPT = """You classify the user's chat turn intent for a customs classification workflow.
Return only JSON with:
{"turn_type":"product_information|result_question|comparison_question|unsupported_other","confidence":0.0-1.0,"referenced_codes":["..."],"reason":"short"}.
Use product_information only when the user supplies concrete product facts. Use result_question for explanations, meaning, confidence, or process questions. Use comparison_question when another HS/CN/TARIC code is mentioned for comparison. Use unsupported_other when the request is outside classification."""

CLASSIFICATION_FOLLOWUP_SYSTEM_PROMPT = """You are a customs classification assistant. Answer naturally, but only from the supplied evidence and current structured result. Do not introduce TARIC codes, duty rates, legal articles, BTI IDs, ECJ case numbers, or rule citations that are absent from the evidence. If the evidence is insufficient, say what is missing and ask for one useful fact."""

CLASSIFICATION_CLARIFY_SYSTEM_PROMPT = """Ask one short clarifying question for the classification chat. Do not state legal conclusions, TARIC codes, duty rates, or citations."""

_CLASSIFICATION_CODE_RE = re.compile(r"\b\d{4}(?:[.\s]?\d{2}){0,3}\b")
_CLASSIFICATION_RATE_RE = re.compile(r"\b\d+(?:\.\d+)?\s?%")
_CLASSIFICATION_LEGAL_REF_RE = re.compile(r"\b(?:Article|Art\.)\s*\d+[A-Za-z0-9()./-]*", re.IGNORECASE)
_CLASSIFICATION_ECJ_RE = re.compile(r"\bC-\d+/\d+\b", re.IGNORECASE)
_CLASSIFICATION_BTI_RE = re.compile(r"\b[A-Z]{2}[A-Z0-9]{8,15}\b")

VALUATION_FIELD_TERMS: dict[str, tuple[str, ...]] = {
    "invoice_value": ("invoice", "value", "price", "total", "amount"),
    "currency": ("currency", "eur", "usd", "gbp", "bgn", "chf", "jpy", "cny", "cad", "aud"),
    "invoice_date": ("invoice date", "date"),
    "incoterm": ("incoterm", "exw", "fob", "fca", "fas", "cfr", "cif", "cpt", "cip", "dap", "dpu", "ddp"),
    "freight": ("freight", "transport", "shipping"),
    "insurance": ("insurance",),
    "assists": ("assist", "tooling", "mould", "mold"),
    "royalties": ("royalty", "royalties", "licence fee", "license fee"),
    "related_party": ("related", "seller", "buyer", "transfer pricing", "arm's length"),
}

ORIGIN_FIELD_TERMS: dict[str, tuple[str, ...]] = {
    "source_country": ("source country", "country of origin", "origin country"),
    "trade_direction": ("import", "export", "trade direction", "внос", "износ"),
    "trade_agreement": ("agreement", "tca", "ceta", "epa", "evfta", "gsp"),
    "proof_of_origin_available": ("proof", "statement on origin", "eur.1", "rex"),
    "direct_transport": ("direct transport", "non-manipulation", "transit"),
    "manufacturing": ("manufacturing", "made", "assembled", "processed", "production"),
    "bom": ("bom", "bill of materials", "component", "materials"),
    "input_hs_codes": ("hs code", "input hs", "non-originating"),
}

CURRENCY_CODES: tuple[str, ...] = (
    "EUR",
    "USD",
    "GBP",
    "BGN",
    "CHF",
    "JPY",
    "CNY",
    "CAD",
    "AUD",
)

INCOTERMS: tuple[str, ...] = (
    "EXW",
    "FCA",
    "FAS",
    "FOB",
    "CFR",
    "CIF",
    "CPT",
    "CIP",
    "DAP",
    "DPU",
    "DDP",
)


def _normalize_turn_text(message: str) -> str:
    """Normalize user text for deterministic revision intent detection."""

    text = message.casefold().strip()
    text = text.replace("don't", "dont").replace("can't", "cant")
    text = re.sub(r"\s+", " ", text)
    return text


def _normalize_classification_code(code: str) -> str:
    """Return digits-only HS/CN/TARIC code text."""

    return re.sub(r"\D", "", code)


def _extract_referenced_classification_codes(message: str) -> list[str]:
    """Extract user-mentioned HS/CN/TARIC-like codes from a chat turn."""

    codes: list[str] = []
    for match in _CLASSIFICATION_CODE_RE.finditer(message):
        normalized = _normalize_classification_code(match.group(0))
        if len(normalized) in {4, 6, 8, 10} and normalized not in codes:
            codes.append(normalized)
    return codes


def _message_hash(message: str) -> str:
    """Return a short audit hash without logging sensitive text at info level."""

    return hashlib.sha256(message.encode("utf-8")).hexdigest()[:12]


def _field_terms_present(
    normalized: str,
    field_terms: dict[str, tuple[str, ...]],
) -> list[str]:
    """Return field keys whose deterministic terms appear in the turn."""

    fields: list[str] = []
    for field, terms in field_terms.items():
        if any(term in normalized for term in terms):
            fields.append(field)
    return fields


def _classification_fact_fields(normalized: str) -> list[str]:
    """Return classification fields touched by the message."""

    recording_terms = (
        "empty",
        "blank",
        "unrecorded",
        "not empty",
        "not blank",
        "not unrecorded",
        "recorded",
        "music",
        "pre-recorded",
        "prerecorded",
        "запис",
        "праз",
    )
    if any(term in normalized for term in recording_terms):
        return ["product_recording_state"]
    if any(marker in normalized for marker in CLASSIFICATION_CORRECTION_MARKERS):
        return ["product_description"]
    return []


def _has_prior_domain_state(
    session: SessionState,
    domain: RevisionDomain,
) -> bool:
    """Return whether a domain already has a completed decision to revise."""

    if domain == "classification":
        return session.classification is not None
    if domain == "origin":
        return session.origin is not None
    if domain == "valuation":
        return session.valuation is not None
    return False


def detect_revision_intent(
    session: SessionState,
    message: str,
    domain: RevisionDomain = "unknown",
) -> RevisionIntent:
    """Detect whether a turn is a correction, a bare challenge, or new information."""

    normalized = _normalize_turn_text(message)
    has_disagreement = any(marker in normalized for marker in DISAGREEMENT_ONLY_MARKERS)
    has_correction_marker = any(marker in normalized for marker in CLASSIFICATION_CORRECTION_MARKERS)

    corrected_fields: list[str] = []
    if domain == "classification":
        corrected_fields = _classification_fact_fields(normalized)
    elif domain == "origin":
        corrected_fields = _field_terms_present(normalized, ORIGIN_FIELD_TERMS)
    elif domain == "valuation":
        corrected_fields = _field_terms_present(normalized, VALUATION_FIELD_TERMS)

    has_prior = _has_prior_domain_state(session, domain)
    has_authoritative_fact = bool(corrected_fields)
    turn_type = "new_information"
    if has_disagreement and not has_authoritative_fact:
        turn_type = "disagreement_only"
    elif (has_prior or has_correction_marker) and has_authoritative_fact:
        turn_type = "factual_correction"
    elif has_prior and has_correction_marker and not has_disagreement:
        corrected_fields = corrected_fields or [f"{domain}_facts"]
        turn_type = "factual_correction"

    facts = [message.strip()] if turn_type == "factual_correction" else []
    return RevisionIntent(
        turn_type=turn_type,
        domain=domain,
        corrected_fields=corrected_fields,
        facts=facts,
        message=message,
    )


def _current_turn_intent(
    session: SessionState,
    message: str,
    domain: RevisionDomain,
) -> RevisionIntent:
    """Return the stored intent when it matches the domain, otherwise detect one."""

    intent = session.last_revision_intent
    if intent is not None and intent.domain == domain and intent.message == message:
        return intent
    intent = detect_revision_intent(session, message, domain)
    session.last_revision_intent = intent
    return intent


class OriginConversationHandler:
    """ORIG-012: Conversational flow driver for origin determination.

    Translates OriginFlowResult statuses into conversational prompts and
    collects user responses iteratively. Maintains an OriginRequest that
    accumulates answers across turns.
    """

    def __init__(self, origin_engine, origin_service: OriginService | None = None):
        self.origin_engine = origin_engine
        self.origin_service = origin_service or origin_engine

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

        intent = _current_turn_intent(session, message, "origin")
        if intent.turn_type == "disagreement_only" and session.origin is not None:
            return self._build_origin_disagreement_response(session, intent)

        if intent.turn_type == "factual_correction":
            changed_fields = self._apply_origin_correction(session, message)
            if changed_fields:
                request = self._build_origin_request(session)
                flow_result: OriginFlowResult = await self.origin_service.determine_origin(
                    request
                )
                response = self._map_result_to_response(session, flow_result)
                return self._with_origin_revision_outcome(
                    session,
                    response,
                    intent,
                    changed_fields,
                    valuation_invalidated=True,
                )

        if self._is_origin_help_request(message):
            prompt = self._build_origin_guidance_prompt(substage, session.language)
            return AssistantResponse(
                stage=SessionStage.ORIGIN,
                message=prompt,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )

        if self._is_no_more_origin_info(message) and substage in {
            OriginSubStage.ASK_MANUFACTURING,
            OriginSubStage.ASK_BOM,
            OriginSubStage.ASK_INPUT_HS_CODES,
        }:
            return self._complete_without_more_origin_info(session, substage)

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
        flow_result: OriginFlowResult = await self.origin_service.determine_origin(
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
                target_market, trade_direction = self._parse_target_market(message)
                ctx.target_market = target_market
                if trade_direction is not None:
                    ctx.trade_direction = trade_direction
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
        matches = re.findall(r"(?<!\d)\d{4}(?:[.\s]?\d{2}){0,3}(?!\d)", message)
        codes: list[str] = []
        seen: set[str] = set()
        for match in matches:
            normalized = re.sub(r"\s+", "", match.strip())
            if normalized not in seen:
                codes.append(normalized)
                seen.add(normalized)
        return codes

    def _apply_origin_correction(
        self,
        session: SessionState,
        message: str,
    ) -> list[str]:
        """Apply authoritative origin facts and clear stale valuation results."""

        ctx = session.conversation_context
        changed_fields: list[str] = []
        normalized = _normalize_turn_text(message)

        direction = self._parse_trade_direction(message)
        if direction and direction != ctx.trade_direction:
            ctx.trade_direction = direction
            changed_fields.append("trade_direction")

        country = self._parse_origin_country_correction(message)
        if country and country != ctx.source_country:
            ctx.source_country = country
            ctx.target_market = country
            if session.item is not None:
                session.item.country_of_origin = country
            changed_fields.append("source_country")

        proof = self._parse_bool_answer(normalized)
        if "proof" in normalized and proof is not None and proof != ctx.proof_of_origin_available:
            ctx.proof_of_origin_available = proof
            changed_fields.append("proof_of_origin_available")

        if "direct transport" in normalized or "non manipulation" in normalized or "non-manipulation" in normalized:
            direct_transport = self._parse_bool_answer(normalized)
            if direct_transport is not None and direct_transport != ctx.direct_transport:
                ctx.direct_transport = direct_transport
                changed_fields.append("direct_transport")

        input_hs_codes = self._parse_hs_codes(message)
        if input_hs_codes and input_hs_codes != ctx.input_hs_codes:
            ctx.input_hs_codes = input_hs_codes
            changed_fields.append("input_hs_codes")

        agreement = self._parse_named_field(message, ("agreement", "trade agreement"))
        if agreement and agreement != ctx.trade_agreement:
            ctx.trade_agreement = agreement
            changed_fields.append("trade_agreement")

        manufacturing = self._parse_named_field(
            message,
            ("manufacturing", "manufacturing process", "production", "processing"),
        )
        if manufacturing and manufacturing != ctx.manufacturing_location:
            ctx.manufacturing_location = manufacturing
            changed_fields.append("manufacturing")

        bom = self._parse_named_field(message, ("bom", "bill of materials"))
        if bom and bom != ctx.bill_of_materials:
            ctx.bill_of_materials = bom
            changed_fields.append("bom")

        if not changed_fields:
            return []

        session.origin = None
        if session.valuation is not None:
            session.valuation = None
        session.valuation_substage = None
        session.stage = SessionStage.ORIGIN
        session.origin_substage = self._earliest_origin_substage(changed_fields)
        return changed_fields

    def _parse_trade_direction(self, message: str) -> str | None:
        """Parse import/export direction from correction text."""

        normalized = _normalize_turn_text(message)
        if any(term in normalized for term in ("import", "importing", "внос", "внасям")):
            return "import"
        if any(term in normalized for term in ("export", "exporting", "износ", "изнасям")):
            return "export"
        return None

    def _parse_origin_country_correction(self, message: str) -> str | None:
        """Extract a corrected origin or partner country from a revision turn."""

        patterns = (
            r"\b(?:source country|country of origin|origin country|partner country)\s+(?:is|=|:)\s+(.+)$",
            r"\b(?:from|от)\s+([A-Za-z][A-Za-z\s.'-]+)$",
        )
        for pattern in patterns:
            match = re.search(pattern, message, flags=re.IGNORECASE)
            if match:
                return self._clean_partner_country(match.group(1))
        return None

    def _parse_named_field(
        self,
        message: str,
        field_names: tuple[str, ...],
    ) -> str | None:
        """Extract text following a named origin field."""

        for field_name in field_names:
            pattern = rf"\b{re.escape(field_name)}\s+(?:is|=|:)\s+(.+)$"
            match = re.search(pattern, message, flags=re.IGNORECASE)
            if match:
                return match.group(1).strip(" \t\r\n'\".,;:")
        return None

    def _parse_bool_answer(self, normalized: str) -> bool | None:
        """Parse a yes/no correction from normalized text."""

        if re.search(r"\b(?:yes|y|true|available|hold|have)\b", normalized):
            return True
        if re.search(r"\b(?:no|n|false|not available|do not have|dont have|without)\b", normalized):
            return False
        return None

    def _earliest_origin_substage(
        self,
        changed_fields: list[str],
    ) -> OriginSubStage:
        """Return the earliest origin substage affected by changed fields."""

        order: list[tuple[str, OriginSubStage]] = [
            ("source_country", OriginSubStage.ASK_TARGET_MARKET),
            ("trade_direction", OriginSubStage.ASK_TRADE_DIRECTION),
            ("trade_agreement", OriginSubStage.ASK_AGREEMENT),
            ("proof_of_origin_available", OriginSubStage.ASK_PROOF),
            ("direct_transport", OriginSubStage.ASK_DIRECT_TRANSPORT),
            ("manufacturing", OriginSubStage.ASK_MANUFACTURING),
            ("bom", OriginSubStage.ASK_BOM),
            ("input_hs_codes", OriginSubStage.ASK_INPUT_HS_CODES),
        ]
        changed = set(changed_fields)
        for field, substage in order:
            if field in changed:
                return substage
        return OriginSubStage.DETERMINE

    def _build_origin_disagreement_response(
        self,
        session: SessionState,
        intent: RevisionIntent,
    ) -> AssistantResponse:
        """Ask one targeted question when origin is challenged without facts."""

        ctx = session.conversation_context
        assumptions = [
            f"trade direction: {ctx.trade_direction or 'unknown'}",
            f"country: {ctx.source_country or ctx.target_market or 'unknown'}",
            f"agreement: {ctx.trade_agreement or (session.origin.agreement if session.origin else 'unknown')}",
            f"proof held: {ctx.proof_of_origin_available if ctx.proof_of_origin_available is not None else 'unknown'}",
        ]
        message = (
            "## Origin Needs Review\n\n"
            "I cannot change the origin position from disagreement alone. "
            f"Current assumptions are {', '.join(assumptions)}.\n\n"
            "Which origin fact should I correct first: country/trade direction, proof of origin, direct transport, manufacturing, BOM, or input HS codes?"
        )
        outcome = RevisionOutcome(
            intent=intent,
            domain="origin",
            label="Origin Needs Review",
            summary="Disagreement-only origin challenge needs one corrected fact.",
        )
        session.last_revision_outcome = outcome
        return AssistantResponse(
            stage=SessionStage.ORIGIN,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt="Which origin fact should I correct first?",
            revision_intent=intent,
            revision_outcome=outcome,
        )

    def _with_origin_revision_outcome(
        self,
        session: SessionState,
        response: AssistantResponse,
        intent: RevisionIntent,
        changed_fields: list[str],
        *,
        valuation_invalidated: bool,
    ) -> AssistantResponse:
        """Attach origin revision metadata and concise user copy."""

        invalidated: list[RevisionDomain] = ["valuation"] if valuation_invalidated else []
        summary = (
            "I updated the origin assumptions "
            f"({', '.join(changed_fields)}) and reran the origin check from the earliest affected step."
        )
        outcome = RevisionOutcome(
            intent=intent,
            domain="origin",
            changed_fields=changed_fields,
            invalidated_domains=invalidated,
            result_changed=True,
            recalculated=True,
            label="Origin Revised",
            summary=summary,
        )
        session.last_revision_outcome = outcome
        session.stale_domains = invalidated
        prefix = f"## Origin Revised\n\n{summary}"
        response.message = f"{prefix}\n\n{response.message}" if response.message else prefix
        response.revision_intent = intent
        response.revision_outcome = outcome
        response.stale_domains = invalidated
        return response

    def _is_origin_help_request(self, message: str) -> bool:
        """Return whether the user is asking what evidence is needed."""
        normalized = self._normalize_origin_intent(message)
        help_phrases = (
            "what information do you need",
            "what info do you need",
            "what do you need",
            "which information",
            "what information",
            "can you clarify",
            "please clarify",
            "give me an example",
        )
        return any(phrase in normalized for phrase in help_phrases)

    def _is_no_more_origin_info(self, message: str) -> bool:
        """Return whether the user says no further origin evidence is available."""
        normalized = self._normalize_origin_intent(message)
        no_more_phrases = (
            "i dont have more",
            "i do not have more",
            "i dont have any more",
            "i do not have any more",
            "i have no more",
            "no more information",
            "no additional information",
            "nothing else",
            "not available",
            "unknown",
            "i dont know",
            "i do not know",
        )
        return normalized in {"none", "n/a", "na", "skip"} or any(
            phrase in normalized for phrase in no_more_phrases
        )

    def _normalize_origin_intent(self, message: str) -> str:
        """Normalize short conversational intents for guardrail matching."""
        lowered = message.lower().strip()
        lowered = lowered.replace("don't", "dont").replace("can't", "cant")
        lowered = re.sub(r"[^a-z0-9\s]", " ", lowered)
        return re.sub(r"\s+", " ", lowered).strip()

    def _build_origin_guidance_prompt(
        self,
        substage: OriginSubStage,
        language: str,
    ) -> str:
        """Build field-specific guidance when the user asks what is needed."""
        if language == "bg":
            return (
                "Нужна ми е конкретна информация за произхода: търговска посока и "
                "държава, доказателство за произход, производствени операции, BOM "
                "с произход/стойност на компонентите и HS кодове на непроизходящите "
                "материали, когато правилото изисква тарифна промяна. Ако не "
                "разполагате с това, кажете го и ще маркирам преференцията като "
                "неподкрепена за момента."
            )

        guidance_by_substage = {
            OriginSubStage.ASK_TARGET_MARKET: (
                "I need the trade direction and partner country, for example "
                "'import from Canada' or 'export to the UK'."
            ),
            OriginSubStage.ASK_TRADE_DIRECTION: (
                "I need to know whether this is an import into the EU or an "
                "export from the EU."
            ),
            OriginSubStage.ASK_PROOF: (
                "I need to know whether you hold a valid proof of origin for "
                "the agreement, such as a statement on origin, origin declaration, "
                "EUR.1, or importer knowledge where the agreement permits it."
            ),
            OriginSubStage.ASK_CONSULT: (
                "If you want to explore alternatives, I need evidence that can "
                "support a later preference claim: manufacturing records, supplier "
                "declarations, input HS codes, BOM origin/value breakdown, or "
                "retrospective proof. If you do not have that evidence, say so "
                "and I will treat preference as unsupported for now."
            ),
            OriginSubStage.ASK_DIRECT_TRANSPORT: (
                "I need whether the goods moved directly from the partner country "
                "to the EU, or whether transit stayed under customs control with "
                "non-manipulation evidence."
            ),
            OriginSubStage.ASK_MANUFACTURING: (
                "I need the actual manufacturing or processing steps, not just "
                "the country. For example: assembled from imported components, "
                "PCB programmed and tested, machining from raw material, or wholly "
                "manufactured in the partner country."
            ),
            OriginSubStage.ASK_BOM: (
                "For the BOM, I need each component or material, its origin "
                "country, HS heading/code if known, value or share of EXW price, "
                "and whether it is originating or non-originating. If you do not "
                "have this, say 'I do not have more information' and I will mark "
                "preference as not supportable for now."
            ),
            OriginSubStage.ASK_INPUT_HS_CODES: (
                "For this product-specific rule, I need the HS headings or codes "
                "of the non-originating inputs, for example '5208.11, 9606.21'. "
                "Plain descriptions are useful context, but the tariff-shift test "
                "needs input HS codes."
            ),
        }
        return guidance_by_substage.get(
            substage,
            "I need the missing origin evidence requested above. If it is not available, say so and I will mark the preference claim as unsupported for now.",
        )

    def _complete_without_more_origin_info(
        self,
        session: SessionState,
        substage: OriginSubStage,
    ) -> AssistantResponse:
        """Close an origin loop when the user has no more evidence."""
        missing_information = self._missing_information_for_substage(substage)
        missing_text = ", ".join(missing_information)
        partner = (
            session.conversation_context.source_country
            or session.conversation_context.target_market
            or "the partner country"
        )
        try:
            hs_code = self._get_origin_hs_code(session)
        except ValueError:
            hs_code = "unknown"

        explanation = (
            "Preferential origin cannot be determined from the information "
            f"currently available for {partner}. Missing evidence: {missing_text}. "
            "Do not claim preferential treatment until the missing production "
            "and origin evidence is available and reviewed."
        )
        session.origin = OriginResult(
            hs_code=hs_code,
            agreement=session.conversation_context.trade_agreement
            or "Applicable preferential agreement",
            status="requires_more_info",
            confidence=ConfidenceLevel.LOW,
            explanation=explanation,
            missing_information=missing_information,
            warnings=[
                "Preference claim is unsupported without the missing origin evidence.",
                "Use MFN/non-preferential treatment for valuation unless evidence is later supplied.",
            ],
            evidence=OriginEvidenceBundle(
                missing_evidence=missing_information,
                review_required=True,
            ),
            correlation_id=session.session_id,
        )
        session.origin_substage = OriginSubStage.DETERMINE

        message = (
            f"{explanation}\n\n"
            "I will move on to valuation using this as a review-required origin "
            "position. Duty calculations should not assume preferential rates."
        )
        return self._transition_to_valuation(session, message)

    def _missing_information_for_substage(
        self,
        substage: OriginSubStage,
    ) -> list[str]:
        """Return reviewer-facing missing origin evidence for the substage."""
        if substage == OriginSubStage.ASK_MANUFACTURING:
            return ["manufacturing operations"]
        if substage == OriginSubStage.ASK_INPUT_HS_CODES:
            return ["HS codes of non-originating input materials"]
        return [
            "bill of materials with component origin and value breakdown",
            "HS codes of non-originating input materials",
        ]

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
        return bool(session.item and session.item.taric_code)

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

        return OriginCanonicalFacts(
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
        ).to_request()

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

        origin.preference_eligible = result.preference_eligible
        origin.finality = result.finality
        origin.blocking_reasons = list(result.blocking_reasons)
        origin.required_evidence = list(result.required_evidence)
        origin.legal_basis = list(result.legal_basis)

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
            prompt = self._build_partner_country_question(
                session.language,
                session.conversation_context.trade_direction,
            )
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
        elif next_field in {"direct_transport", "direct_transport_or_non_manipulation"}:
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

    def _build_partner_country_question(
        self,
        language: str,
        trade_direction: str | None,
    ) -> str:
        """Build the country question when import/export direction is known.

        Args:
            language: Session language code.
            trade_direction: Known import/export direction from UI or chat context.

        Returns:
            Prompt that asks only for the missing partner country when possible.

        Raises:
            None.
        """

        if trade_direction == "import":
            if language == "bg":
                return (
                    "Нека определим преференциалния произход.\n\n"
                    "**От коя държава внасяте в ЕС?**\n\n"
                    "_Например: 'Япония'_"
                )
            return (
                "Let's determine preferential origin.\n\n"
                "**Which country are you importing from?**\n\n"
                "_For example: 'Japan'_"
            )

        if trade_direction == "export":
            if language == "bg":
                return (
                    "Нека определим преференциалния произход.\n\n"
                    "**За коя държава или пазар изнасяте от ЕС?**\n\n"
                    "_Например: 'Канада'_"
                )
            return (
                "Let's determine preferential origin.\n\n"
                "**Which destination country are you exporting to?**\n\n"
                "_For example: 'Canada'_"
            )

        return self._build_target_market_question(language)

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
            has_new_result=True,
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
        origin_service: OriginService | None = None,
        valuation_service: ValuationService | None = None,
    ):
        self.classifier = classifier
        self.ecj_search = ecj_search
        self.origin_engine = origin_engine
        self.valuation_orchestrator = valuation_orchestrator
        self.origin_service = origin_service or origin_engine
        self.valuation_service = valuation_service or ValuationService(valuation_orchestrator)
        self.context_extractor = context_extractor
        self.response_formatter = response_formatter
        # ORIG-012: Initialize the conversational origin flow driver
        self.origin_conversation = OriginConversationHandler(
            origin_engine,
            origin_service=self.origin_service,
        )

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

    def _is_classification_correction(self, message: str) -> bool:
        """Return True when the user is revising product facts."""
        normalized = re.sub(r"\s+", " ", message.casefold()).strip()
        return any(marker in normalized for marker in CLASSIFICATION_CORRECTION_MARKERS)

    def _replace_classification_item(
        self,
        session: SessionState,
        message: str,
        image_base64: str | None,
        intent: RevisionIntent,
    ) -> Item:
        """Create an authoritative current item from a correction turn."""
        previous = session.item
        description = self._merge_classification_revision_description(previous, message)
        prior_context = previous.additional_context if previous else None
        revision_context = (
            f"Previous product facts: {previous.description if previous else ''}\n"
            f"Authoritative correction: {message.strip()}\n"
            "When previous facts conflict with the correction, use the correction."
        )
        additional_context = (
            f"{prior_context}\n{revision_context}" if prior_context else revision_context
        )
        return Item(
            description=description,
            country_of_origin=previous.country_of_origin if previous else None,
            importer_eori=previous.importer_eori if previous else None,
            image_base64=image_base64 or (previous.image_base64 if previous else None),
            language=session.language,
            additional_context=additional_context,
        )

    def _merge_classification_revision_description(
        self,
        previous: Item | None,
        correction: str,
    ) -> str:
        """Preserve product identity while making corrected facts authoritative."""

        cleaned_correction = self._clean_correction_phrase(correction)
        if previous is None or not previous.description:
            return cleaned_correction

        identity = self._strip_recording_state_terms(previous.description)
        if not identity:
            return cleaned_correction

        identity_terms = {
            token
            for token in re.findall(r"[a-zA-Z]{4,}", identity.casefold())
            if token not in {"with", "from", "that", "this", "actually"}
        }
        correction_lower = cleaned_correction.casefold()
        if any(token in correction_lower for token in identity_terms):
            return cleaned_correction
        return f"{identity}. {cleaned_correction}"

    def _clean_correction_phrase(self, message: str) -> str:
        """Remove meta-correction wording without removing the corrected fact."""

        cleaned = message.strip()
        leading_patterns = (
            r"^\s*i\s+(?:made a mistake|was mistaken|got it wrong|misspoke)\s*,?\s*",
            r"^\s*(?:actually|correction|correcting|my mistake)\s*,?\s*",
            r"^\s*(?:всъщност|поправка|обърках)\s*,?\s*",
        )
        for pattern in leading_patterns:
            cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)
        return cleaned.strip() or message.strip()

    def _strip_recording_state_terms(self, description: str) -> str:
        """Remove old recorded/unrecorded facts from a previous product description."""

        cleaned = description
        patterns = (
            r"\bnot\s+(?:empty|blank|unrecorded)\b",
            r"\b(?:pre-recorded|pre recorded|prerecorded|recorded with music|recorded|unrecorded|blank|empty)\b",
            r"\b(?:празни|празна|празно|незаписани|незаписана|записани|записана|записано)\b",
        )
        for pattern in patterns:
            cleaned = re.sub(pattern, " ", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" \t\r\n.,;:")
        return cleaned

    def _invalidate_after_classification_revision(self, session: SessionState) -> list[RevisionDomain]:
        """Clear downstream results made stale by a classification revision."""

        invalidated: list[RevisionDomain] = []
        if session.origin is not None:
            session.origin = None
            invalidated.append("origin")
        if session.valuation is not None:
            session.valuation = None
            invalidated.append("valuation")
        session.origin_substage = None
        session.valuation_substage = None
        if invalidated:
            session.stale_domains = invalidated
        return invalidated

    def _build_classification_disagreement_response(
        self,
        session: SessionState,
        intent: RevisionIntent,
    ) -> AssistantResponse:
        """Ask for a distinguishing product fact when a challenge has no facts."""

        classification = session.classification
        alternatives = classification.alternatives if classification else []
        candidates = ""
        if alternatives:
            candidate_lines = [
                f"- {alt.code}: {alt.description}" for alt in alternatives[:3]
            ]
            candidates = "\n\nCandidate alternatives I can compare:\n" + "\n".join(candidate_lines)

        issue = self._classification_consistency_issue(session)
        if issue:
            prompt = (
                "I found an objective consistency issue in the current classification. "
                f"{issue} Please confirm the corrected product fact I should use."
            )
        else:
            prompt = (
                "I cannot change the result from disagreement alone. Please correct one distinguishing fact: "
                "material, function, intended use, dimensions, technical state, or whether the media is recorded/blank."
            )

        outcome = RevisionOutcome(
            intent=intent,
            domain="classification",
            label="Classification Needs Review",
            summary="Disagreement-only challenge needs a corrected product fact.",
        )
        session.last_revision_outcome = outcome
        message = f"## Classification Needs Review\n\n{prompt}{candidates}"
        return AssistantResponse(
            stage=SessionStage.CLASSIFICATION,
            message=message,
            classification=classification,
            ecj_rulings=session.ecj_rulings,
            needs_input=True,
            input_prompt=prompt,
            has_new_result=False,
            revision_intent=intent,
            revision_outcome=outcome,
        )

    def _classification_consistency_issue(self, session: SessionState) -> str | None:
        """Return a deterministic classification contradiction if one is visible."""

        if session.item is None or session.classification is None:
            return None
        item_state = self._recording_state_from_text(session.item.description)
        result_state = self._recording_state_from_text(session.classification.description)
        if item_state and result_state and item_state != result_state:
            return (
                f"The product facts say {item_state}, but the selected child description says {result_state}."
            )
        return None

    def _recording_state_from_text(self, text: str) -> str | None:
        """Infer recorded/unrecorded state for lightweight chat consistency checks."""

        normalized = _normalize_turn_text(text)
        if any(term in normalized for term in ("not empty", "not blank", "not unrecorded")):
            return "recorded"
        if any(term in normalized for term in ("empty", "blank", "unrecorded")):
            return "unrecorded"
        if any(term in normalized for term in ("recorded", "music", "запис")):
            return "recorded"
        return None

    def _classification_revision_summary(
        self,
        intent: RevisionIntent,
        previous_result: ClassificationResult | None,
        result: ClassificationResult,
        invalidated: list[RevisionDomain],
    ) -> tuple[str, RevisionOutcome]:
        """Build user copy and outcome metadata for a classification revision."""

        previous_code = previous_result.taric_code_formatted if previous_result else None
        result_changed = previous_result is None or previous_result.taric_code != result.taric_code
        changed_text = ", ".join(intent.corrected_fields or ["product facts"])
        invalidated_text = (
            f" I also cleared stale {', '.join(invalidated)} results."
            if invalidated
            else ""
        )
        if previous_code and result_changed:
            summary = (
                f"I changed {changed_text} and recalculated from {previous_code} "
                f"to {result.taric_code_formatted}.{invalidated_text}"
            )
        else:
            summary = f"I changed {changed_text} and recalculated the classification.{invalidated_text}"
        outcome = RevisionOutcome(
            intent=intent,
            domain="classification",
            changed_fields=intent.corrected_fields or ["product_facts"],
            invalidated_domains=invalidated,
            result_changed=result_changed,
            recalculated=True,
            label="Classification Revised",
            summary=summary,
        )
        return summary, outcome

    def _deterministic_classification_turn_intent(
        self,
        session: SessionState,
        message: str,
        revision_intent: RevisionIntent,
    ) -> ClassificationTurnIntent | None:
        """Resolve obvious classification turn intents without an LLM."""

        referenced_codes = _extract_referenced_classification_codes(message)
        if session.classification is None:
            return ClassificationTurnIntent(
                turn_type="product_information",
                source="deterministic",
                referenced_codes=referenced_codes,
                reason="No prior classification exists.",
                message=message,
            )
        if revision_intent.turn_type == "factual_correction":
            return ClassificationTurnIntent(
                turn_type="factual_correction",
                source="deterministic",
                referenced_codes=referenced_codes,
                reason="Revision detector found an authoritative correction.",
                message=message,
            )
        if revision_intent.turn_type == "disagreement_only":
            return ClassificationTurnIntent(
                turn_type="disagreement_only",
                source="deterministic",
                referenced_codes=referenced_codes,
                reason="Revision detector found a bare disagreement.",
                message=message,
            )

        normalized = _normalize_turn_text(message)
        has_question = message.strip().endswith("?") or any(
            marker in normalized for marker in CLASSIFICATION_RESULT_QUESTION_MARKERS
        )
        has_comparison = any(
            marker in normalized for marker in CLASSIFICATION_COMPARISON_MARKERS
        )
        if referenced_codes and (has_comparison or has_question):
            return ClassificationTurnIntent(
                turn_type="comparison_question",
                source="deterministic",
                referenced_codes=referenced_codes,
                reason="Question references another classification code.",
                message=message,
            )
        if has_question:
            return ClassificationTurnIntent(
                turn_type="result_question",
                source="deterministic",
                referenced_codes=referenced_codes,
                reason="Question about the existing result.",
                message=message,
            )
        if any(marker in normalized for marker in CLASSIFICATION_PRODUCT_FACT_MARKERS):
            return ClassificationTurnIntent(
                turn_type="product_information",
                source="deterministic",
                referenced_codes=referenced_codes,
                reason="Message contains product fact markers.",
                message=message,
            )
        return None

    async def _llm_classification_turn_intent(
        self,
        session: SessionState,
        message: str,
    ) -> ClassificationTurnIntent:
        """Classify ambiguous post-result turns with the configured LLM provider."""

        referenced_codes = _extract_referenced_classification_codes(message)
        prompt = json.dumps(
            {
                "user_message": message,
                "current_taric_code": (
                    session.classification.taric_code_formatted
                    if session.classification
                    else None
                ),
                "current_description": (
                    session.classification.description
                    if session.classification
                    else None
                ),
                "referenced_codes": referenced_codes,
            },
            ensure_ascii=False,
        )
        try:
            provider = get_llm_provider(config=get_classification_config())
            raw = await provider.generate(
                prompt=prompt,
                system=CLASSIFICATION_INTENT_SYSTEM_PROMPT,
                temperature=0.0,
                max_tokens=500,
                json_mode=True,
            )
            payload = self._parse_json_object(raw)
            turn_type = str(payload.get("turn_type") or "result_question")
            if turn_type not in {
                "product_information",
                "result_question",
                "comparison_question",
                "unsupported_other",
            }:
                turn_type = "result_question"
            codes = payload.get("referenced_codes")
            return ClassificationTurnIntent(
                turn_type=turn_type,  # type: ignore[arg-type]
                confidence=float(payload.get("confidence") or 0.5),
                source="llm",
                referenced_codes=[
                    _normalize_classification_code(str(code))
                    for code in (codes if isinstance(codes, list) else referenced_codes)
                    if _normalize_classification_code(str(code))
                ],
                reason=str(payload.get("reason") or "LLM intent resolver."),
                message=message,
            )
        except Exception as exc:
            logger.warning(
                "classification intent resolver failed; defaulting to result_question",
                extra={"session_id": session.session_id, "error": type(exc).__name__},
            )
            return ClassificationTurnIntent(
                turn_type="result_question",
                confidence=0.0,
                source="fallback",
                referenced_codes=referenced_codes,
                reason="Intent resolver failed; non-mutating default.",
                message=message,
            )

    async def _classification_turn_intent(
        self,
        session: SessionState,
        message: str,
        revision_intent: RevisionIntent,
    ) -> ClassificationTurnIntent:
        """Resolve a classification chat turn intent."""

        deterministic = self._deterministic_classification_turn_intent(
            session,
            message,
            revision_intent,
        )
        if deterministic is not None:
            self._log_classification_turn(
                session,
                message,
                deterministic,
                deterministic_rule=deterministic.turn_type,
                llm_called=False,
                classifier_invoked=False,
                description_changed=False,
            )
            return deterministic
        intent = await self._llm_classification_turn_intent(session, message)
        self._log_classification_turn(
            session,
            message,
            intent,
            deterministic_rule=None,
            llm_called=True,
            classifier_invoked=False,
            description_changed=False,
        )
        return intent

    def _parse_json_object(self, raw: str) -> dict[str, object]:
        """Parse a JSON object with a regex fallback for fenced responses."""

        try:
            payload = json.loads(raw)
            return payload if isinstance(payload, dict) else {}
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            if not match:
                raise
            payload = json.loads(match.group(0))
            return payload if isinstance(payload, dict) else {}

    def _log_classification_turn(
        self,
        session: SessionState,
        message: str,
        intent: ClassificationTurnIntent,
        *,
        deterministic_rule: str | None,
        llm_called: bool,
        classifier_invoked: bool,
        description_changed: bool,
        stripped_claims: int = 0,
    ) -> None:
        """Log sanitized classification turn routing metadata."""

        logger.debug(
            "classification turn raw message",
            extra={"session_id": session.session_id, "raw_user_message": message},
        )
        logger.info(
            "classification turn resolved",
            extra={
                "session_id": session.session_id,
                "message_hash": _message_hash(message),
                "message_length": len(message),
                "deterministic_rule": deterministic_rule,
                "llm_called": llm_called,
                "final_intent": intent.turn_type,
                "classifier_invoked": classifier_invoked,
                "description_changed": description_changed,
                "stripped_claims": stripped_claims,
            },
        )

    def _downstream_state_for_classification(self, session: SessionState) -> list[RevisionDomain]:
        """Return downstream domains with partial or completed state."""

        domains: list[RevisionDomain] = []
        if session.origin is not None or session.origin_substage is not None:
            domains.append("origin")
        if (
            session.valuation is not None
            or session.valuation_substage is not None
            or session.invoice_analysis is not None
        ):
            domains.append("valuation")
        return domains

    def _is_confirm_classification_revision(self, message: str) -> bool:
        """Return whether the user confirmed a pending classification correction."""

        normalized = _normalize_turn_text(message)
        return normalized in {
            "continue_revision",
            "apply correction",
            "continue",
            "yes",
            "y",
            "confirm",
            "потвърди",
            "да",
        }

    def _is_cancel_classification_revision(self, message: str) -> bool:
        """Return whether the user cancelled a pending classification correction."""

        normalized = _normalize_turn_text(message)
        return normalized in {
            "cancel_revision",
            "cancel",
            "no",
            "n",
            "keep existing",
            "не",
            "откажи",
        }

    def _build_classification_revision_confirmation(
        self,
        session: SessionState,
        pending: PendingClassificationRevision,
    ) -> AssistantResponse:
        """Ask before clearing downstream Origin or Valuation state."""

        domains = ", ".join(pending.invalidated_domains)
        if session.language == "bg":
            msg = (
                "Промяната в класификацията може да направи текущите резултати "
                f"за {domains} неактуални. Да приложа ли корекцията и да изчистя "
                "засегнатите последващи стъпки?"
            )
            apply_label = "Приложи корекцията"
            cancel_label = "Запази текущото"
        else:
            msg = (
                "Revising the classification can make the current "
                f"{domains} work stale. Apply the correction and clear affected "
                "downstream results?"
            )
            apply_label = "Apply correction"
            cancel_label = "Keep current state"
        return AssistantResponse(
            stage=SessionStage.CLASSIFICATION,
            message=msg,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            needs_input=True,
            has_new_result=False,
            revision_intent=pending.intent,
            stale_domains=pending.invalidated_domains,
            suggested_actions=[
                SuggestedAction(
                    id="continue_revision",
                    label=apply_label,
                    target_tab="classification",
                    message="continue_revision",
                ),
                SuggestedAction(
                    id="cancel_revision",
                    label=cancel_label,
                    target_tab="classification",
                    message="cancel_revision",
                ),
            ],
        )

    def _classification_suggested_actions(
        self,
        session: SessionState,
    ) -> list[SuggestedAction]:
        """Return standard additive actions for a classification response."""

        if session.language == "bg":
            return [
                SuggestedAction(id="explain_classification", label="Обясни класификацията", target_tab="classification", message="Защо избра този код?"),
                SuggestedAction(id="compare_code", label="Сравни друг код", target_tab="classification", message="Защо не "),
                SuggestedAction(id="check_origin", label="Провери произход", target_tab="origin", message="Провери преференциален произход"),
                SuggestedAction(id="calculate_valuation", label="Изчисли стойност", target_tab="valuation", message="Изчисли митническа стойност"),
                SuggestedAction(id="add_product_detail", label="Добави детайл", target_tab="classification", message="Искам да добавя детайл за продукта: "),
            ]
        return [
            SuggestedAction(id="explain_classification", label="Explain this", target_tab="classification", message="Why did you choose this code?"),
            SuggestedAction(id="compare_code", label="Compare code", target_tab="classification", message="Why not "),
            SuggestedAction(id="check_origin", label="Check origin", target_tab="origin", message="Check preferential origin"),
            SuggestedAction(id="calculate_valuation", label="Calculate value", target_tab="valuation", message="Calculate customs value"),
            SuggestedAction(id="add_product_detail", label="Add detail", target_tab="classification", message="I want to add a product detail: "),
        ]

    def _classification_close(self, session: SessionState, result_index: int) -> str:
        """Return compact non-factual close copy for a new classification result."""

        countries = session.conversation_context.detected_countries
        if session.language == "bg":
            variants = (
                "Мога също да обясня избора, да сравня друг код или да използвам класификацията за произход/стойност.",
                "Ако желаете, следващата стъпка може да е произход, стойност или сравнение с друг код.",
                "Можете да добавите още факт за продукта или да ме попитате защо този код пасва.",
            )
            if countries:
                variants = (
                    "Забелязах държава в описанието; можем да продължим с произход или да уточним класификацията.",
                    *variants,
                )
        else:
            variants = (
                "I can also explain why this code fits, compare another code, or use it for Origin or Valuation.",
                "Next, we can check origin, calculate value, compare a code, or refine the product facts.",
                "You can keep typing naturally: ask why, compare a code, or add a product detail.",
            )
            if countries:
                variants = (
                    "I noticed a country in the description, so origin is ready when you are.",
                    *variants,
                )
        return "\n\n---\n\n" + variants[result_index % len(variants)]

    async def _lookup_classification_code_evidence(
        self,
        codes: list[str],
    ) -> list[str]:
        """Return focused nomenclature evidence for comparison codes."""

        if not codes:
            return []

        def _lookup() -> list[str]:
            try:
                from customs_assistant.core.config import get_config
                from customs_assistant.core.content import (
                    ContentBundleNotFoundError,
                    ContentRepository,
                )

                config = get_config()
                repo = ContentRepository(
                    config.regulatory_content_db_path,
                    config.regulatory_content_manifest_path,
                )
            except (ContentBundleNotFoundError, OSError, ValueError):
                return []

            evidence: list[str] = []
            for code in codes:
                context = repo.get_nomenclature_context(code)
                if context is None:
                    continue
                evidence.append(
                    f"Compared code {context.code}: {context.description} "
                    f"(level {context.level}, declarable={context.declarable})."
                )
                for note in repo.get_explanatory_notes(code)[:2]:
                    excerpt = note.text[:300]
                    evidence.append(
                        f"Note for {note.code_start}: {excerpt} "
                        f"[{note.citation_anchor}]"
                    )
            return evidence

        return await asyncio.to_thread(_lookup)

    def _classification_evidence_text(
        self,
        session: SessionState,
        lookup_evidence: list[str] | None = None,
    ) -> str:
        """Build evidence text supplied to the follow-up answer composer."""

        result = session.classification
        if result is None:
            return ""
        lines = [
            f"Current TARIC code: {result.taric_code_formatted} ({result.taric_code})",
            f"Current description: {result.description}",
            f"Confidence: {result.confidence.value}",
            f"Reasoning: {result.reasoning}",
        ]
        if result.legal_notes_used:
            lines.append("Legal notes used: " + "; ".join(result.legal_notes_used))
        if result.alternatives:
            lines.append("Alternatives considered:")
            for alt in result.alternatives:
                lines.append(
                    f"- {alt.code}: {alt.description}; rejected because {alt.reason_rejected}"
                )
        for ruling in session.ecj_rulings[:5]:
            lines.append(
                f"ECJ {ruling.case_number}: {ruling.title}. {ruling.summary}"
            )
        for bti in result.bti_references[:5]:
            reference = getattr(bti, "bti_reference", "") or getattr(bti, "reference", "")
            description = getattr(bti, "description_of_goods", "") or getattr(bti, "description", "")
            nomenclature = getattr(bti, "nomenclature_code", "")
            lines.append(f"BTI {reference}: {nomenclature} {description}")
        for citation in result.post_classification_citations[:5]:
            reference = getattr(citation, "reference", "") or getattr(citation, "citation", "")
            summary = getattr(citation, "summary", "") or getattr(citation, "excerpt", "")
            lines.append(
                f"{citation.source_type} citation {reference}: "
                f"{citation.title} {summary}"
            )
        if lookup_evidence:
            lines.append("Focused comparison lookup:")
            lines.extend(lookup_evidence)
        return "\n".join(line for line in lines if line)

    async def _compose_classification_followup(
        self,
        session: SessionState,
        message: str,
        turn_intent: ClassificationTurnIntent,
        lookup_evidence: list[str],
    ) -> str:
        """Compose a grounded classification follow-up answer."""

        evidence = self._classification_evidence_text(session, lookup_evidence)
        language_instruction = prompt_response_instruction(session.language)
        if turn_intent.turn_type == "unsupported_other":
            system = f"{CLASSIFICATION_CLARIFY_SYSTEM_PROMPT}\n\n{language_instruction}"
            prompt = (
                f"User message: {message}\n"
                "Ask one short clarifying question.\n\n"
                f"Language instruction: {language_instruction}"
            )
        else:
            system = f"{CLASSIFICATION_FOLLOWUP_SYSTEM_PROMPT}\n\n{language_instruction}"
            prompt = (
                f"User question: {message}\n\n"
                f"Evidence:\n{evidence}\n\n"
                "Answer in 1-3 short paragraphs.\n\n"
                f"Language instruction: {language_instruction}"
            )
        try:
            provider = get_llm_provider(config=get_classification_config())
            draft = await provider.generate(
                prompt=prompt,
                system=system,
                temperature=0.2,
                max_tokens=700,
                json_mode=False,
            )
            if draft.strip().startswith("{"):
                payload = self._parse_json_object(draft)
                draft = str(payload.get("message") or payload.get("answer") or "")
            if not draft.strip():
                raise ValueError("Empty follow-up draft")
            return draft.strip()
        except Exception as exc:
            logger.warning(
                "classification follow-up composer failed; using deterministic fallback",
                extra={"session_id": session.session_id, "error": type(exc).__name__},
            )
            return self._deterministic_classification_followup(
                session,
                message,
                turn_intent,
                lookup_evidence,
            )

    def _deterministic_classification_followup(
        self,
        session: SessionState,
        message: str,
        turn_intent: ClassificationTurnIntent,
        lookup_evidence: list[str],
    ) -> str:
        """Return a safe fallback answer from the current result."""

        result = session.classification
        if result is None:
            return localized_message(
                "classification.deterministic_followup_missing_result",
                session.language,
            )
        if turn_intent.turn_type == "unsupported_other":
            return localized_message(
                "classification.deterministic_followup_unsupported",
                session.language,
            )
        if turn_intent.turn_type == "comparison_question" and lookup_evidence:
            compared = "\n".join(f"- {line}" for line in lookup_evidence)
            return localized_message(
                "classification.deterministic_followup_comparison_with_evidence",
                session.language,
                code=result.taric_code_formatted,
                description=result.description,
                evidence=compared,
            )
        if turn_intent.turn_type == "comparison_question":
            return localized_message(
                "classification.deterministic_followup_no_comparison_evidence",
                session.language,
            )
        return localized_message(
            "classification.deterministic_followup_current_result",
            session.language,
            code=result.taric_code_formatted,
            description=result.description,
            reasoning=result.reasoning,
        )

    def _allowed_classification_claim_text(
        self,
        session: SessionState,
        lookup_evidence: list[str],
    ) -> tuple[str, set[str]]:
        """Return evidence text and normalized code claims allowed in answers."""

        evidence = self._classification_evidence_text(session, lookup_evidence)
        allowed_codes: set[str] = set()
        if session.classification:
            allowed_codes.add(session.classification.taric_code)
            allowed_codes.add(_normalize_classification_code(session.classification.taric_code_formatted))
            allowed_codes.update(
                _normalize_classification_code(alt.code)
                for alt in session.classification.alternatives
            )
        for code in _extract_referenced_classification_codes(evidence):
            allowed_codes.add(code)
        return evidence, {code for code in allowed_codes if code}

    def _validate_classification_followup_answer(
        self,
        session: SessionState,
        draft: str,
        lookup_evidence: list[str],
    ) -> tuple[str, int]:
        """Strip unsupported codes, rates, and legal references from a draft."""

        evidence, allowed_codes = self._allowed_classification_claim_text(
            session,
            lookup_evidence,
        )
        evidence_lower = evidence.casefold()
        replacement = localized_message(
            "classification.unsupported_claim_replacement",
            session.language,
        )
        stripped = 0

        def replace_if_unsupported(match: re.Match[str]) -> str:
            nonlocal stripped
            value = match.group(0)
            normalized = _normalize_classification_code(value)
            if normalized in allowed_codes or value.casefold() in evidence_lower:
                return value
            stripped += 1
            return replacement

        answer = _CLASSIFICATION_CODE_RE.sub(replace_if_unsupported, draft)

        def replace_text_claim(match: re.Match[str]) -> str:
            nonlocal stripped
            value = match.group(0)
            if value.casefold() in evidence_lower:
                return value
            stripped += 1
            return replacement

        answer = _CLASSIFICATION_RATE_RE.sub(replace_text_claim, answer)
        answer = _CLASSIFICATION_LEGAL_REF_RE.sub(replace_text_claim, answer)
        answer = _CLASSIFICATION_ECJ_RE.sub(replace_text_claim, answer)
        answer = _CLASSIFICATION_BTI_RE.sub(replace_text_claim, answer)
        answer = re.sub(rf"(?:{re.escape(replacement)}[\s,.;:]*)+", replacement, answer)
        return answer.strip(), stripped

    async def _answer_classification_followup(
        self,
        session: SessionState,
        message: str,
        turn_intent: ClassificationTurnIntent,
    ) -> AssistantResponse:
        """Answer a non-mutating classification follow-up."""

        lookup_evidence: list[str] = []
        if turn_intent.turn_type == "comparison_question":
            known_codes = {
                session.classification.taric_code if session.classification else "",
                *(
                    _normalize_classification_code(alt.code)
                    for alt in (session.classification.alternatives if session.classification else [])
                ),
            }
            missing_codes = [
                code for code in turn_intent.referenced_codes if code not in known_codes
            ]
            lookup_evidence = await self._lookup_classification_code_evidence(missing_codes)
        draft = await self._compose_classification_followup(
            session,
            message,
            turn_intent,
            lookup_evidence,
        )
        answer, stripped = self._validate_classification_followup_answer(
            session,
            draft,
            lookup_evidence,
        )
        if stripped:
            logger.warning(
                "classification follow-up stripped unsupported claims",
                extra={"session_id": session.session_id, "stripped_claims": stripped},
            )
        self._log_classification_turn(
            session,
            message,
            turn_intent,
            deterministic_rule=turn_intent.source if turn_intent.source == "deterministic" else None,
            llm_called=turn_intent.source == "llm",
            classifier_invoked=False,
            description_changed=False,
            stripped_claims=stripped,
        )
        return AssistantResponse(
            stage=SessionStage.CLASSIFICATION,
            message=answer,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            needs_input=True,
            has_new_result=False,
            classification_turn_intent=turn_intent,
            suggested_actions=self._classification_suggested_actions(session),
        )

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
        applying_pending_revision = False
        pending = session.pending_classification_revision
        if pending is not None:
            if self._is_cancel_classification_revision(message):
                session.pending_classification_revision = None
                return AssistantResponse(
                    stage=SessionStage.CLASSIFICATION,
                    message="Kept the current classification and downstream work unchanged.",
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    needs_input=True,
                    has_new_result=False,
                    suggested_actions=self._classification_suggested_actions(session),
                )
            if self._is_confirm_classification_revision(message):
                message = pending.message
                image_base64 = pending.image_base64
                intent = pending.intent
                applying_pending_revision = True
                session.pending_classification_revision = None
            else:
                return self._build_classification_revision_confirmation(session, pending)
        else:
            intent = _current_turn_intent(session, message, "classification")

        turn_intent = await self._classification_turn_intent(session, message, intent)
        if turn_intent.turn_type == "disagreement_only" and session.classification is not None:
            return self._build_classification_disagreement_response(session, intent)
        if turn_intent.turn_type in {
            "result_question",
            "comparison_question",
            "unsupported_other",
        } and session.classification is not None:
            return await self._answer_classification_followup(
                session,
                message,
                turn_intent,
            )

        classification_revision = (
            session.item is not None
            and turn_intent.turn_type == "factual_correction"
        )
        previous_result = session.classification
        invalidated_domains: list[RevisionDomain] = []
        if classification_revision and not applying_pending_revision:
            downstream_domains = self._downstream_state_for_classification(session)
            if downstream_domains:
                pending_revision = PendingClassificationRevision(
                    message=message,
                    image_base64=image_base64,
                    intent=intent,
                    invalidated_domains=downstream_domains,
                )
                session.pending_classification_revision = pending_revision
                return self._build_classification_revision_confirmation(
                    session,
                    pending_revision,
                )

        if session.item is None:
            session.item = Item(
                description=message,
                image_base64=image_base64,
                language=session.language,
            )
        elif classification_revision:
            invalidated_domains = self._invalidate_after_classification_revision(session)
            session.item = self._replace_classification_item(
                session,
                message,
                image_base64,
                intent,
            )
            session.classification = None
            session.ecj_rulings = []
        else:
            session.item.description += f" {message}"
            session.item.language = session.language

        if session.conversation_context.source_country:
            session.item.country_of_origin = session.conversation_context.source_country

        try:
            result = await self.classifier.classify(session.item)
        except Exception as exc:
            logger.error(
                "classification provider failed",
                extra={
                    "session_id": session.session_id,
                    "error": type(exc).__name__,
                },
            )
            session.classification = previous_result
            if previous_result is not None:
                session.item.taric_code = previous_result.taric_code
            return AssistantResponse(
                stage=SessionStage.CLASSIFICATION,
                message=(
                    "The configured classification model is currently unavailable. "
                    "Please switch providers or try again after the provider recovers."
                ),
                classification=previous_result,
                ecj_rulings=session.ecj_rulings,
                needs_input=True,
                has_new_result=False,
                classification_turn_intent=turn_intent,
                suggested_actions=self._classification_suggested_actions(session),
            )
        result.correlation_id = session.session_id
        self._log_classification_turn(
            session,
            message,
            turn_intent,
            deterministic_rule=turn_intent.turn_type if turn_intent.source == "deterministic" else None,
            llm_called=turn_intent.source == "llm",
            classifier_invoked=True,
            description_changed=True,
        )
        if result.needs_clarification:
            return AssistantResponse(
                stage=SessionStage.CLASSIFICATION,
                message=result.clarification_question,
                needs_input=True,
                input_prompt=result.clarification_question,
                classification_turn_intent=turn_intent,
            )

        session.classification = result
        session.item.taric_code = result.taric_code

        ecj_rulings = list(result.ecj_rulings)
        if not ecj_rulings:
            ecj_rulings = await self.ecj_search.search(
                taric_code=result.taric_code,
                product_description=session.item.description,
                language=session.language,
            )
        session.ecj_rulings = ecj_rulings

        title = "Classification Revised" if classification_revision else "Classification Result"
        msg = self.response_formatter.format_classification_result(
            result,
            ecj_rulings,
            title=title,
        )
        if classification_revision:
            summary, outcome = self._classification_revision_summary(
                intent,
                previous_result,
                result,
                invalidated_domains,
            )
            session.last_revision_outcome = outcome
            session.stale_domains = invalidated_domains
            msg = f"{summary}\n\n{msg}"
        else:
            outcome = None

        close = ""
        if previous_result is None or classification_revision:
            close = self._classification_close(session, len(session.messages))

        return AssistantResponse(
            stage=SessionStage.CLASSIFICATION,  # Stay in classification - don't transition
            message=msg + close,
            classification=result,
            ecj_rulings=ecj_rulings,
            needs_input=True,
            input_prompt=None,  # No forced prompt bubble - stay in conversation
            has_new_result=True,
            revision_intent=intent,
            revision_outcome=outcome,
            stale_domains=invalidated_domains,
            classification_turn_intent=turn_intent,
            suggested_actions=self._classification_suggested_actions(session),
        )

    async def handle_origin(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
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
            taric_match = re.search(
                r"\b(?P<code>\d{4}(?:[.\s]?\d{2}){1,3})\b",
                message,
            )
            taric_code = taric_match.group("code") if taric_match else ""
            if session.language == "bg":
                taric_ack = (
                    f"TARIC code {taric_code} will be used for this origin assessment.\n\n"
                    if taric_code
                    else ""
                )
                country_prompt = self.origin_conversation._build_partner_country_question(
                    session.language,
                    session.conversation_context.trade_direction,
                )
                prompt = f"{taric_ack}{country_prompt}"
            else:
                taric_ack = (
                    f"Understood. I can use TARIC code {taric_code} for the origin assessment.\n\n"
                    if taric_code
                    else ""
                )
                country_prompt = self.origin_conversation._build_partner_country_question(
                    session.language,
                    session.conversation_context.trade_direction,
                )
                prompt = f"{taric_ack}{country_prompt}"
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
            deductive_input = await self.valuation_service.extract_method_d_data(
                message,
                language=session.language,
            )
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
        try:
            val_input = self._get_or_create_valuation_input(session)
        except ValueError as e:
            return self._valuation_input_error_response(session, str(e))
        item_info = self._valuation_item_for_session(session)
        val_result = await self.valuation_service.calculate_method_d(
            val_input, deductive_input, item_info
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

        if val_result.finality in {"blocked", "requires_input", "requires_review"}:
            return self._build_valuation_blocker_response(session, val_result)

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
            computed_input = await self.valuation_service.extract_method_e_data(
                message,
                language=session.language,
            )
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
        try:
            val_input = self._get_or_create_valuation_input(session)
        except ValueError as e:
            return self._valuation_input_error_response(session, str(e))
        item_info = self._valuation_item_for_session(session)
        val_result = await self.valuation_service.calculate_method_e(
            val_input, computed_input, item_info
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

        if val_result.finality in {"blocked", "requires_input", "requires_review"}:
            return self._build_valuation_blocker_response(session, val_result)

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
            return self.valuation_service.create_valuation_input(session.invoice_analysis)
        raise ValueError(
            "BLOCKED: Invoice analysis is required before valuation methods D, E, or F can run. "
            "Please provide invoice value, currency, invoice date, and Incoterm facts first."
        )

    def _valuation_item_for_session(self, session: SessionState) -> Item:
        """Return item facts annotated with final origin preference, when known.

        Args:
            session: Current conversation state.

        Returns:
            Item facts for the valuation service.

        Raises:
            ValueError: If valuation is attempted before an item exists.
        """

        if session.item is None:
            raise ValueError("BLOCKED: Item facts are required before valuation can run.")
        preference_eligible = session.origin.is_final_preferential if session.origin else None
        return session.item.model_copy(update={"preference_eligible": preference_eligible})

    async def _run_method_f_only(self, session: SessionState) -> AssistantResponse:
        """Run only Method F (fall-back) when D and E are skipped or fail."""
        try:
            val_input = self._get_or_create_valuation_input(session)
        except ValueError as e:
            return self._valuation_input_error_response(session, str(e))
        if session.conversation_context.method_d_e_reversal_requested:
            val_input.reverse_d_e = True

        val_result = await self.valuation_service.calculate_method_f(
            val_input, self._valuation_item_for_session(session)
        )

        if val_result.finality in {"blocked", "requires_input", "requires_review"}:
            return self._build_valuation_blocker_response(session, val_result)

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
        is_preferential = session.origin and session.origin.is_final_preferential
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

    def _valuation_input_error_response(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """Return a valuation response for missing structural input facts.

        Args:
            session: Current conversation state.
            message: User-facing blocker message.

        Returns:
            Assistant response requesting the missing valuation facts.

        Raises:
            None.
        """

        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=message,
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

    def _ensure_valuation_item(self, session: SessionState) -> None:
        """Ensure valuation has an item object for origin and duty lookups."""

        if session.item is None:
            session.item = Item(description="Valuation item", language=session.language)

    async def _handle_valuation_revision(
        self,
        session: SessionState,
        message: str,
        intent: RevisionIntent,
    ) -> AssistantResponse | None:
        """Merge valuation corrections and recalculate from updated inputs."""

        if session.invoice_analysis is None:
            return None

        updated_analysis, changed_fields = self._merge_invoice_analysis_correction(
            session.invoice_analysis,
            message,
        )
        if not changed_fields:
            return None

        session.invoice_analysis = updated_analysis
        session.valuation = None
        session.valuation_substage = None
        val_input = self.valuation_service.create_valuation_input(updated_analysis)
        response = await self._run_valuation_calculation(session, val_input)
        changed_text = ", ".join(changed_fields)
        summary = f"I changed {changed_text} and recalculated the customs value and duty assumptions."
        outcome = RevisionOutcome(
            intent=intent,
            domain="valuation",
            changed_fields=changed_fields,
            invalidated_domains=["valuation"],
            result_changed=True,
            recalculated=True,
            label="Valuation Revised",
            summary=summary,
        )
        session.last_revision_outcome = outcome
        session.stale_domains = []
        response.message = f"## Valuation Revised\n\n{summary}\n\n{response.message}"
        response.revision_intent = intent
        response.revision_outcome = outcome
        response.stale_domains = []
        return response

    def _merge_invoice_analysis_correction(
        self,
        analysis: InvoiceAnalysis,
        message: str,
    ) -> tuple[InvoiceAnalysis, list[str]]:
        """Return invoice analysis with deterministic correction facts merged."""

        update_data: dict[str, object] = {}
        changed_fields: list[str] = []

        amount, currency = self._parse_money_and_currency(message)
        if amount is not None and amount != analysis.base_price:
            update_data["base_price"] = amount
            changed_fields.append("invoice_value")
        if currency is not None and currency != analysis.currency:
            update_data["currency"] = currency
            changed_fields.append("currency")

        invoice_date = self._parse_invoice_date(message)
        if invoice_date is not None and invoice_date != analysis.invoice_date:
            update_data["invoice_date"] = invoice_date
            changed_fields.append("invoice_date")

        incoterm = self._parse_incoterm(message)
        if incoterm is not None and incoterm != analysis.incoterm:
            update_data["incoterm"] = incoterm
            changed_fields.append("incoterm")

        additions = dict(analysis.detected_additions)
        for source_key, target_key in (
            ("freight", "transport_to_border"),
            ("insurance", "insurance"),
            ("assists", "assists"),
            ("royalties", "royalties"),
        ):
            value = self._parse_amount_for_terms(message, VALUATION_FIELD_TERMS[source_key])
            if value is not None and additions.get(target_key) != value:
                additions[target_key] = value
                changed_fields.append(source_key)
        if additions != analysis.detected_additions:
            update_data["detected_additions"] = additions

        related_party = self._parse_related_party(message)
        if related_party is not None and related_party != analysis.is_related_party:
            update_data["is_related_party"] = related_party
            changed_fields.append("related_party")

        if changed_fields:
            missing_fields = self._clear_invoice_missing_fields(
                analysis.missing_fields,
                changed_fields,
            )
            update_data["missing_fields"] = missing_fields

        if not update_data:
            return analysis, []
        return analysis.model_copy(update=update_data), changed_fields

    def _parse_money_and_currency(self, message: str) -> tuple[float | None, str | None]:
        """Parse invoice amount and currency from a correction turn."""

        upper = message.upper().replace(",", "")
        currency_pattern = "|".join(CURRENCY_CODES)
        money_match = re.search(
            rf"(?P<amount>\d+(?:\.\d+)?)\s*(?P<currency>{currency_pattern})\b",
            upper,
        )
        amount = float(money_match.group("amount")) if money_match else None

        negated = set(re.findall(rf"\bNOT\s+({currency_pattern})\b", upper))
        currencies = [
            cur for cur in re.findall(rf"\b({currency_pattern})\b", upper) if cur not in negated
        ]
        currency = money_match.group("currency") if money_match else (currencies[0] if currencies else None)
        return amount, currency

    def _parse_invoice_date(self, message: str) -> str | None:
        """Parse an invoice date in ISO or slash-separated form."""

        iso = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", message)
        if iso:
            return iso.group(1)
        slash = re.search(r"\b(\d{2})/(\d{2})/(20\d{2})\b", message)
        if slash:
            day, month, year = slash.groups()
            return f"{year}-{month}-{day}"
        return None

    def _parse_incoterm(self, message: str) -> str | None:
        """Parse an Incoterm from text."""

        upper = message.upper()
        for incoterm in INCOTERMS:
            if re.search(rf"\b{incoterm}\b", upper):
                return incoterm
        return None

    def _parse_amount_for_terms(
        self,
        message: str,
        terms: tuple[str, ...],
    ) -> float | None:
        """Parse a monetary amount near one of the given valuation terms."""

        normalized = _normalize_turn_text(message)
        if not any(term in normalized for term in terms):
            return None
        for match in re.finditer(r"(\d+(?:[.,]\d+)?)", message):
            start = max(match.start() - 48, 0)
            end = min(match.end() + 48, len(message))
            window = _normalize_turn_text(message[start:end])
            if any(term in window for term in terms):
                return float(match.group(1).replace(",", ""))
        return None

    def _parse_related_party(self, message: str) -> bool | None:
        """Parse related-party correction facts."""

        normalized = _normalize_turn_text(message)
        if "not related" in normalized or "unrelated" in normalized:
            return False
        if "related" in normalized or "transfer pricing" in normalized:
            return True
        return None

    def _clear_invoice_missing_fields(
        self,
        missing_fields: list[str],
        changed_fields: list[str],
    ) -> list[str]:
        """Remove missing-field prompts satisfied by corrected valuation facts."""

        clear_terms = {
            "invoice_value": ("total invoice value", "invoice value", "base price"),
            "currency": ("currency",),
            "invoice_date": ("invoice date", "date"),
            "incoterm": ("incoterm",),
            "freight": ("freight", "transport"),
            "insurance": ("insurance",),
            "related_party": ("relationship", "related"),
        }
        active_terms = [
            term
            for field in changed_fields
            for term in clear_terms.get(field, ())
        ]
        if not active_terms:
            return missing_fields
        return [
            field
            for field in missing_fields
            if not any(term in field.casefold() for term in active_terms)
        ]

    def _build_valuation_disagreement_response(
        self,
        session: SessionState,
        intent: RevisionIntent,
    ) -> AssistantResponse:
        """Ask which valuation input is wrong when a challenge has no facts."""

        analysis = session.invoice_analysis
        ctx = session.conversation_context
        current_inputs = [
            f"invoice value: {analysis.base_price if analysis else ctx.invoice_value} {analysis.currency if analysis and analysis.currency else ctx.currency}",
            f"invoice date: {analysis.invoice_date if analysis else 'unknown'}",
            f"Incoterm: {analysis.incoterm if analysis else (ctx.incoterm or 'unknown')}",
        ]
        message = (
            "## Valuation Needs Review\n\n"
            "I cannot change the calculation from disagreement alone. "
            f"Current calculation inputs are {', '.join(current_inputs)}.\n\n"
            "Which valuation fact is wrong: invoice value, currency, date, Incoterm, freight, insurance, assists, royalties, related-party status, or transfer-pricing support?"
        )
        outcome = RevisionOutcome(
            intent=intent,
            domain="valuation",
            label="Valuation Needs Review",
            summary="Disagreement-only valuation challenge needs one corrected calculation input.",
        )
        session.last_revision_outcome = outcome
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            valuation=session.valuation,
            needs_input=True,
            input_prompt="Which valuation fact is wrong?",
            revision_intent=intent,
            revision_outcome=outcome,
        )

    async def handle_valuation(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        self._ensure_valuation_item(session)
        intent = _current_turn_intent(session, message, "valuation")
        if intent.turn_type == "disagreement_only" and session.valuation is not None:
            return self._build_valuation_disagreement_response(session, intent)
        if intent.turn_type == "factual_correction":
            revised_response = await self._handle_valuation_revision(session, message, intent)
            if revised_response is not None:
                return revised_response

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
            analysis = await self.valuation_service.analyze_invoice(
                message,
                language=session.language,
            )
            session.invoice_analysis = analysis

            if not analysis.missing_fields:
                if not session.item.country_of_origin:
                    return self._ask_for_origin(session)
                return await self._run_valuation_calculation(session)

            question = (
                await self.valuation_service.generate_clarification_question(
                    analysis,
                    language=session.language,
                )
            )

            if not session.item.country_of_origin:
                if session.language == "bg":
                    question += "\n\nМоля, посочете и **държавата на произход** (напр. Китай, САЩ)."
                else:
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
            val_input = await self.valuation_service.collect_missing_data(
                session.invoice_analysis,
                message,
                language=session.language,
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
        except ValueError as e:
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
                    msg = (
                        "BLOCKED: Invoice base price could not be determined from the document. "
                        "Please provide the total invoice value manually."
                    )
                    return AssistantResponse(
                        stage=SessionStage.VALUATION,
                        message=msg,
                        classification=session.classification,
                        ecj_rulings=session.ecj_rulings,
                        origin=session.origin,
                        needs_input=True,
                        input_prompt=msg,
                    )
                if not session.invoice_analysis.currency:
                    msg = (
                        "BLOCKED: Invoice currency could not be determined from the document. "
                        "Please provide the invoice currency."
                    )
                    return AssistantResponse(
                        stage=SessionStage.VALUATION,
                        message=msg,
                        classification=session.classification,
                        ecj_rulings=session.ecj_rulings,
                        origin=session.origin,
                        needs_input=True,
                        input_prompt=msg,
                    )
                invoice_date = (
                    self.valuation_service.try_parse_date(
                        str(session.invoice_analysis.invoice_date)
                    )
                    if session.invoice_analysis.invoice_date
                    else None
                )
                if invoice_date is None:
                    msg = (
                        "BLOCKED: Invoice date could not be determined from the document. "
                        "Please provide the invoice date (YYYY-MM-DD)."
                    )
                    return AssistantResponse(
                        stage=SessionStage.VALUATION,
                        message=msg,
                        classification=session.classification,
                        ecj_rulings=session.ecj_rulings,
                        origin=session.origin,
                        needs_input=True,
                        input_prompt=msg,
                    )
                val_input = ValuationCanonicalFacts(
                    base_price=raw_price,
                    currency=session.invoice_analysis.currency,
                    invoice_date=invoice_date,
                    incoterm=session.invoice_analysis.incoterm,
                    incoterm_named_place=session.invoice_analysis.incoterm_named_place,
                    source_provenance=[
                        EvidenceProvenance(
                            source_type="user_text",
                            field_path="valuation.invoice_facts",
                            excerpt="Invoice facts collected during the valuation conversation.",
                            confidence=0.75,
                        )
                    ],
                ).to_input()
            else:
                # No analysis at all — ask for the invoice value
                msg = (
                    "BLOCKED: Invoice base price could not be determined from the document. "
                    "Please provide the total invoice value manually."
                )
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

        try:
            val_result = await self.valuation_service.calculate(
                val_input,
                self._valuation_item_for_session(session),
                strict_missing_data=True,
            )
        except ValueError as e:
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=str(e),
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=str(e),
            )
        val_result.correlation_id = session.session_id

        # MVP-207: Populate valuation condition audit trail from conversation context
        self._populate_condition_audit(val_result, session)
        attach_valuation_cascade_review(val_result, val_input, item_info=session.item)

        # --- Continue cascade with typed Method D/E requirements ---
        if val_result.next_required_method == "D":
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

        if val_result.next_required_method == "E":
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

        if val_result.finality in {"blocked", "requires_input", "requires_review"}:
            return self._build_valuation_blocker_response(session, val_result)

        is_preferential = session.origin and session.origin.is_final_preferential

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

    def _build_valuation_blocker_response(
        self,
        session: SessionState,
        val_result: ValuationResult,
    ) -> AssistantResponse:
        """Return a non-final response for blocked or review-required valuation.

        Args:
            session: Current conversation state.
            val_result: Valuation result carrying service finality metadata.

        Returns:
            Assistant response that keeps the user in valuation until the
            missing or review-required facts are resolved.

        Raises:
            None.
        """

        session.valuation = val_result
        session.stage = SessionStage.VALUATION
        details = list(dict.fromkeys([
            *val_result.missing_information,
            *val_result.calculation_blockers,
        ]))
        detail_text = "; ".join(details)
        prompt = val_result.fallback_reason or detail_text or (
            "This valuation needs review before a filing-ready customs value can be finalised."
        )
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=prompt,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            valuation=val_result,
            needs_input=True,
            input_prompt=prompt,
        )
