import asyncio
import hashlib
import json
import logging
import re
from decimal import Decimal

from customs_assistant.core.config import get_classification_config
from customs_assistant.core.countries import normalize_country_code, resolve_country_reference
from customs_assistant.core.fact_builders import OriginCanonicalFacts, ValuationCanonicalFacts, parse_valuation_date
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.localization import (
    localized_message,
    normalize_language_code,
    prompt_response_instruction,
)
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import (
    AssistantResponse,
    ClassificationFactDelta,
    ClassificationResult,
    ClassificationTurnIntent,
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    MethodAEligibilityFacts,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
    OriginSubStage,
    PendingClassificationRevision,
    PendingOriginEvidence,
    PendingValuationDocuments,
    ProofOfOriginInfo,
    RevisionDomain,
    RevisionIntent,
    RevisionOutcome,
    SessionStage,
    SessionState,
    SharedShipmentDocument,
    SharedShipmentDocumentContext,
    SuggestedAction,
    ValuationResult,
    ValuationSubStage,
)
from customs_assistant.core.services import OriginService, ValuationService
from customs_assistant.valuation.cascade_review import attach_valuation_cascade_review
from customs_assistant.valuation.models import TransferPricingRequiredError, ValuationInput

logger = logging.getLogger(__name__)

_ORIGIN_LABELS_EN: dict[str, str] = {
    "atr": "A.TR",
    "eur1": "EUR.1",
    "eur_1": "EUR.1",
    "eur_med": "EUR-MED",
    "form_a": "Form A",
    "invoice_declaration": "Invoice Declaration",
    "importer_knowledge": "Importer's Knowledge",
    "importers_knowledge": "Importer's Knowledge",
    "non_alteration": "Non-Alteration Evidence",
    "origin_declaration": "Origin Declaration",
    "statement_on_invoice": "Statement on Invoice",
    "statement_on_origin": "Statement on Origin",
    "supplier_declaration": "Supplier Declaration",
}

_ORIGIN_LABELS_BG: dict[str, str] = {
    "atr": "A.TR",
    "eur1": "EUR.1",
    "eur_1": "EUR.1",
    "eur_med": "EUR-MED",
    "form_a": "Формуляр A",
    "invoice_declaration": "Декларация върху фактура",
    "importer_knowledge": "Знание на вносителя",
    "importers_knowledge": "Знание на вносителя",
    "non_alteration": "Доказателство за неманипулация",
    "origin_declaration": "Декларация за произход",
    "statement_on_invoice": "Декларация върху фактура",
    "statement_on_origin": "Изявление за произход",
    "supplier_declaration": "Декларация от доставчик",
}

_NON_MANIPULATION_EVIDENCE_EXAMPLES_EN: tuple[str, ...] = (
    "single or through transport document, such as a bill of lading, CMR, air waybill, or multimodal transport document",
    "certificate or statement of non-manipulation/customs control from the transit country, bonded warehouse, or temporary storage operator",
    "transit customs documents, such as a T1/NCTS transit declaration or transit item list",
    "package, container, seal, marking, or numbering evidence showing the goods are the same goods",
)

_NON_MANIPULATION_EVIDENCE_EXAMPLES_BG: tuple[str, ...] = (
    "единен или през-транспортен документ, например коносамент, CMR, въздушна товарителница или мултимодален транспортен документ",
    "удостоверение или декларация за неманипулация/митнически контрол от транзитната държава, митнически склад или оператор на временно складиране",
    "транзитни митнически документи, например T1/NCTS транзитна декларация или списък на транзитните позиции",
    "доказателства по маркировка, номера на пакети/контейнери, пломби или номерация, че стоките са същите",
)


def _is_bulgarian(language: str | None) -> bool:
    """Return whether the UI language is Bulgarian."""

    return normalize_language_code(language) == "bg"


def _contains_cyrillic(text: str) -> bool:
    """Return whether text contains Cyrillic characters."""

    return bool(re.search(r"[А-Яа-я]", text))


def _looks_like_english_question(text: str) -> bool:
    """Return whether prompt text appears to be an English user-facing question."""

    normalized = str(text or "").strip().casefold()
    if not normalized or _contains_cyrillic(normalized):
        return False
    english_markers = (
        "please ",
        "provide ",
        "what ",
        "which ",
        "do you ",
        "did the ",
        "are there ",
        "should i ",
        "could you ",
        "i still need",
        "country of origin",
        "proof of origin",
        "preferential treatment",
        "customs value",
    )
    return "?" in normalized or any(marker in normalized for marker in english_markers)


def _ensure_question_language(
    text: str | None,
    language: str | None,
    fallback: str,
) -> str:
    """Return fallback copy when a generated question ignores Bulgarian mode."""

    candidate = str(text or "").strip()
    if not candidate:
        return fallback
    if _is_bulgarian(language) and _looks_like_english_question(candidate):
        return fallback
    return candidate

CLASSIFICATION_CORRECTION_MARKERS: tuple[str, ...] = (
    "actually",
    "correction",
    "correcting",
    "i made a mistake",
    "i was mistaken",
    "i got it wrong",
    "i misspoke",
    "i got confused",
    "got confused",
    "confused",
    "mixed up",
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

CLASSIFICATION_FACT_PREFIX_PATTERNS: tuple[str, ...] = (
    r"^\s*i\s+(?:want\s+to\s+add|need\s+to\s+add)\s+(?:a\s+)?product\s+detail\s*:?\s*",
    r"^\s*(?:the\s+)?product\s+(?:is|has|contains|uses)\s+",
    r"^\s*(?:it|they)\s+(?:is|are|has|have|contains|contain|uses|use)\s+",
    r"^\s*(?:actually|correction|correcting|my mistake)\s*,?\s*",
    r"^\s*(?:всъщност|поправка|обърках)\s*,?\s*",
)

CLASSIFICATION_FACT_CANONICAL_TERMS: dict[str, str] = {
    "употребяван": "used",
    "употребявана": "used",
    "употребявано": "used",
    "употребявани": "used",
    "втора": "used",
    "употреба": "used",
    "used": "used",
    "second": "used",
    "hand": "used",
    "new": "new",
    "unused": "new",
    "нов": "new",
    "нова": "new",
    "ново": "new",
    "нови": "new",
    "steel": "steel",
    "стомана": "steel",
    "стоманен": "steel",
    "стоманена": "steel",
    "cut": "cut",
    "cutting": "cut",
    "рязане": "cut",
    "режещ": "cut",
    "blank": "blank",
    "empty": "blank",
    "unrecorded": "blank",
    "празен": "blank",
    "празна": "blank",
    "празни": "blank",
    "незаписан": "blank",
    "незаписана": "blank",
    "незаписани": "blank",
    "recorded": "recorded",
    "music": "recorded",
    "записан": "recorded",
    "записана": "recorded",
    "записани": "recorded",
    "музика": "recorded",
}

CLASSIFICATION_FACT_CONFLICT_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"new", "used"}),
    frozenset({"blank", "recorded"}),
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
    "invoice_value": (
        "invoice value",
        "total invoice value",
        "base price",
        "invoice",
        "value",
        "price",
        "total",
        "amount",
        "стойност по фактурата",
        "стойност по фактура",
        "фактурна стойност",
        "стойност на фактурата",
        "стойност на фактура",
        "обща стойност",
        "сума по фактурата",
        "сума по фактура",
    ),
    "currency": ("currency", "eur", "usd", "gbp", "bgn", "chf", "jpy", "cny", "cad", "aud"),
    "invoice_date": ("invoice date", "date", "дата на фактурата", "дата на фактура"),
    "incoterm": ("incoterm", "exw", "fob", "fca", "fas", "cfr", "cif", "cpt", "cip", "dap", "dpu", "ddp"),
    "incoterm_named_place": (
        "incoterm named place",
        "named place",
        "destination port",
        "destination place",
        "място по incoterm",
        "място по инкотерм",
        "посочено място",
        "място на доставка",
        "пристанище на доставка",
        "местоназначение",
    ),
    "country_of_origin": (
        "country of origin",
        "origin country",
        "coo",
        "държава на произход",
        "държавата на произход",
        "страна на произход",
        "страната на произход",
        "страна на производство",
        "държава на производство",
    ),
    "quantity": ("quantity", "qty", "unit count", "количество", "кол-во", "брой", "бройки", "броя"),
    "unit": ("unit", "unit of measure", "measure unit", "мерна единица", "брой", "бройки", "броя", "kg", "кг"),
    "freight": ("freight", "transport", "shipping", "carriage", "delivery", "транспорт", "навло", "превоз", "доставка"),
    "insurance": ("insurance", "застраховка", "застрахователна премия"),
    "assists": ("assist", "assists", "tooling", "mould", "mold", "инструменти", "матрици", "шаблони", "асисти"),
    "royalties": ("royalty", "royalties", "licence fee", "license fee", "роялти", "лицензионна такса"),
    "related_party": ("related", "seller", "buyer", "transfer pricing", "arm's length"),
}

ORIGIN_FIELD_TERMS: dict[str, tuple[str, ...]] = {
    "source_country": (
        "source country",
        "country of origin",
        "origin country",
        "partner country",
        "from",
        "origin",
    ),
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


def _clean_classification_fact_phrase(message: str) -> str:
    """Return a concise product-fact phrase from a chat message."""

    cleaned = re.sub(r"\s+", " ", message.strip())
    for pattern in CLASSIFICATION_FACT_PREFIX_PATTERNS:
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip(" \t\r\n.,;:") or message.strip()


def _extract_classification_fact_phrases(message: str) -> list[str]:
    """Extract concise product-fact phrases from a classification chat turn."""

    cleaned = _clean_classification_fact_phrase(message)
    raw_parts = re.split(r"(?:[.;\n]+|\s+-\s+)", cleaned)
    phrases: list[str] = []
    for raw_part in raw_parts:
        phrase = raw_part.strip(" \t\r\n,;:")
        if not phrase or phrase.casefold() in {"yes", "no", "correct", "wrong"}:
            continue
        if phrase not in phrases:
            phrases.append(phrase)
    return phrases[:5] or [cleaned]


def _classification_fact_delta_for_turn(
    message: str,
    language: str | None,
    change_type: str,
    confidence: float,
) -> ClassificationFactDelta:
    """Build a typed classification fact delta from a mutating turn."""

    delta_type = "corrective" if change_type == "corrective" else "additive"
    return ClassificationFactDelta(
        raw_message_hash=_message_hash(message),
        extracted_fact_phrases=_extract_classification_fact_phrases(message),
        language=normalize_language_code(language),
        confidence=confidence,
        change_type=delta_type,
    )


def _classification_fact_delta_metadata(delta: ClassificationFactDelta) -> dict[str, object]:
    """Return JSON-safe fact-delta metadata for classifier debug fields."""

    return delta.model_dump(mode="json")


def _classification_fact_tokens(text: str) -> set[str]:
    """Return canonical product-fact tokens for lightweight consistency checks."""

    tokens: set[str] = set()
    normalized = _normalize_turn_text(text)
    if "second hand" in normalized or "second-hand" in normalized:
        tokens.add("used")
    if "втора употреба" in normalized:
        tokens.add("used")
    for token in re.findall(r"[\w']+", normalized, flags=re.UNICODE):
        canonical = CLASSIFICATION_FACT_CANONICAL_TERMS.get(token)
        if canonical:
            tokens.add(canonical)
        elif len(token) > 3:
            tokens.add(token[:-1] if token.endswith("s") and len(token) > 4 else token)
    return tokens


def _classification_fact_score(fact_tokens: set[str], candidate_text: str) -> int:
    """Score how many canonical fact tokens are reflected in candidate text."""

    candidate_tokens = _classification_fact_tokens(candidate_text)
    return len(fact_tokens & candidate_tokens)


def _classification_fact_conflicts(fact_tokens: set[str], candidate_text: str) -> bool:
    """Return whether candidate text contains a mutually exclusive fact token."""

    candidate_tokens = _classification_fact_tokens(candidate_text)
    for group in CLASSIFICATION_FACT_CONFLICT_GROUPS:
        fact_group_tokens = fact_tokens & group
        candidate_group_tokens = candidate_tokens & group
        if fact_group_tokens and candidate_group_tokens and fact_group_tokens.isdisjoint(candidate_group_tokens):
            return True
    return False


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


def _localized_revision_field(field: str, language: str | None) -> str:
    """Return a user-facing label for a revised field."""

    if normalize_language_code(language) != "bg":
        return field.replace("_", " ")
    labels = {
        "product_facts": "продуктовите факти",
        "product_description": "описанието на продукта",
        "product_recording_state": "състоянието на носителя",
        "material": "материала",
        "function": "функцията",
        "intended_use": "предназначението",
        "dimensions": "размерите",
        "technical_state": "техническото състояние",
    }
    return labels.get(field, field.replace("_", " "))


def _localized_revision_domains(domains: list[RevisionDomain], language: str | None) -> str:
    """Return a user-facing list of stale downstream domains."""

    if normalize_language_code(language) != "bg":
        return ", ".join(domains)
    labels: dict[RevisionDomain, str] = {
        "classification": "класификация",
        "origin": "произход",
        "valuation": "стойност",
        "unknown": "засегнатите области",
    }
    return ", ".join(labels.get(domain, str(domain)) for domain in domains)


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

        if session.pending_origin_evidence is not None:
            pending_response = await self._handle_pending_origin_evidence(
                session,
                message,
            )
            if pending_response is not None:
                return pending_response

        if substage == OriginSubStage.CONFIRM_NON_PREFERENTIAL:
            return self._handle_non_preferential_confirmation(session, message)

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

        if self._is_try_another_origin_upload(message):
            return self._build_try_another_origin_upload_response(session)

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
                pending_question_summary=self._origin_pending_question_summary(
                    None,
                    session.language,
                ),
                suggested_actions=self._origin_no_more_info_actions(session),
            )

        if self._is_no_more_origin_info(message) and substage in {
            OriginSubStage.ASK_DIRECT_TRANSPORT,
            OriginSubStage.ASK_MANUFACTURING,
            OriginSubStage.ASK_BOM,
            OriginSubStage.ASK_INPUT_HS_CODES,
        }:
            if substage == OriginSubStage.ASK_DIRECT_TRANSPORT:
                return self._offer_non_preferential_resolution(session)
            return self._complete_without_more_origin_info(session, substage)

        awaiting_non_manipulation_evidence = (
            substage == OriginSubStage.ASK_DIRECT_TRANSPORT
            and ctx.direct_transport is False
        )

        # Map substage to field accumulation
        accumulated_fields = self._accumulate_answer(ctx, substage, message)
        if accumulated_fields:
            self._reset_origin_prompt_loop(ctx)

        if (
            substage == OriginSubStage.ASK_DIRECT_TRANSPORT
            and ctx.direct_transport is False
            and self._denies_non_manipulation_evidence(
                message,
                evidence_prompted=awaiting_non_manipulation_evidence,
            )
            and not self._has_non_manipulation_evidence(session)
        ):
            return self._offer_non_preferential_resolution(session)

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
    ) -> list[str]:
        """Store user answer in the appropriate context field based on substage."""
        msg_lower = message.lower().strip()
        changed_fields: list[str] = []

        # Parse boolean answers
        def _parse_bool(text: str) -> bool | None:
            return self._parse_bool_answer(text)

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
                changed_fields.append("source_country")

            case OriginSubStage.ASK_TRADE_DIRECTION:
                # ORIG-015: User specifies trade direction (import/export)
                msg_lower = message.lower().strip()
                if any(
                    word in msg_lower
                    for word in ["import", "importing", "внос", "внасям"]
                ):
                    ctx.trade_direction = "import"
                    changed_fields.append("trade_direction")
                elif any(
                    word in msg_lower
                    for word in ["export", "exporting", "износ", "изнасям"]
                ):
                    ctx.trade_direction = "export"
                    changed_fields.append("trade_direction")

            case OriginSubStage.ASK_AGREEMENT:
                # Auto-resolved from country, or user specifies
                ctx.source_country = message.strip()
                changed_fields.append("source_country")

            case OriginSubStage.ASK_PROOF:
                # User answers whether they have proof
                proof = _parse_bool(msg_lower)
                proof_declared = self._origin_chat_proof_declared(message)
                if proof is not None:
                    ctx.proof_of_origin_available = proof
                    changed_fields.append("proof_of_origin_available")
                proof_type = self._parse_proof_type(message)
                if proof_declared and ctx.proof_of_origin_available is not True:
                    ctx.proof_of_origin_available = True
                    changed_fields.append("proof_of_origin_available")
                if proof_type:
                    ctx.proof_of_origin_type = proof_type
                    ctx.proof_of_origin_available = True
                    changed_fields.append("proof_of_origin_type")
                proof_evidence = self._origin_chat_proof_evidence(message, proof_type)
                if proof_evidence is not None:
                    ctx.origin_evidence.proofs.append(proof_evidence)
                    ctx.origin_evidence.review_required = True
                    changed_fields.append("proof_evidence")

            case OriginSubStage.ASK_CONSULT:
                # User answers consult question (import only)
                consult = _parse_bool(msg_lower)
                if consult is not None:
                    ctx.consult_if_no_proof = consult
                    changed_fields.append("consult_if_no_proof")

            case OriginSubStage.ASK_DIRECT_TRANSPORT:
                # MVP-205: User answers whether goods travelled directly
                direct_transport = self._parse_direct_transport_answer(
                    message,
                    non_manipulation_prompted=ctx.direct_transport is False,
                )
                if direct_transport is not None:
                    ctx.direct_transport = direct_transport
                    changed_fields.append("direct_transport")
                transport_evidence = self._transport_evidence_from_text(
                    message,
                    non_manipulation_prompted=ctx.direct_transport is False,
                )
                if transport_evidence is not None:
                    ctx.origin_evidence.direct_transport = transport_evidence
                    ctx.origin_evidence.review_required = True
                    changed_fields.append("direct_transport_evidence")

            case OriginSubStage.ASK_MANUFACTURING:
                if self._is_acknowledgement_only(msg_lower):
                    return changed_fields
                ctx.manufacturing_location = message.strip()
                changed_fields.append("manufacturing")

            case OriginSubStage.ASK_BOM:
                if self._is_acknowledgement_only(msg_lower):
                    return changed_fields
                ctx.bill_of_materials = message.strip()
                changed_fields.append("bom")

            case OriginSubStage.ASK_INPUT_HS_CODES:
                # ORIG-017: Parse comma-separated HS codes from user message
                input_hs_codes = self._parse_hs_codes(message)
                if input_hs_codes:
                    ctx.input_hs_codes = input_hs_codes
                    changed_fields.append("input_hs_codes")

        return list(dict.fromkeys(changed_fields))

    async def _handle_pending_origin_evidence(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse | None:
        """Confirm or discard a pending origin evidence upload."""

        pending = session.pending_origin_evidence
        if pending is None:
            return None

        normalized = self._normalize_origin_intent(message)
        if self._is_try_another_origin_upload(message):
            session.pending_origin_evidence = None
            return self._build_try_another_origin_upload_response(session)

        upload_notice = normalized.startswith("uploaded origin evidence") or normalized.startswith(
            "uploaded file"
        )
        if upload_notice:
            if self._pending_origin_evidence_is_failed_transport_requirement(session):
                session.pending_origin_evidence = None
                return self._offer_non_preferential_resolution(
                    session,
                    evidence_not_recognized=True,
                )
            return self._build_origin_evidence_confirmation(session)

        if self._is_confirm_origin_evidence(normalized):
            if not self._pending_origin_evidence_has_actionable_facts(pending):
                session.pending_origin_evidence = None
                if self._is_direct_transport_dead_end(session):
                    return self._offer_non_preferential_resolution(
                        session,
                        evidence_not_recognized=True,
                    )
                message = (
                    "## Доказателството за произход не е приложено\n\n"
                    "Не успях да извлека факти за произход от това качване, затова не го "
                    "прикачих към оценката на произхода. Моля, качете доказателство за "
                    "произход, декларация от доставчик, BOM/списък на материалите, "
                    "производствена декларация или транспортен/неманипулационен документ, "
                    "преди да претендирате преференциално третиране."
                ) if session.language == "bg" else (
                    "## Origin Evidence Not Applied\n\n"
                    "I could not extract origin facts from that upload, so I did not attach it "
                    "to the origin assessment. Please upload a proof of origin, supplier "
                    "declaration, BOM, production statement, or transport/non-manipulation "
                    "document before claiming preferential treatment."
                )
                return AssistantResponse(
                    stage=SessionStage.ORIGIN,
                    message=message,
                    classification=session.classification,
                    ecj_rulings=session.ecj_rulings,
                    origin=session.origin,
                    needs_input=True,
                    input_prompt=self._build_origin_guidance_prompt(
                        session.origin_substage or OriginSubStage.ASK_TARGET_MARKET,
                        session.language,
                    ),
                    pending_question_summary=(
                        "Изберете следващата стъпка за произход."
                        if _is_bulgarian(session.language)
                        else "Choose the next origin step."
                    ),
                    suggested_actions=self._origin_retry_or_no_more_actions(session),
                    origin_assumptions=self._origin_assumption_lines(session),
                )
            changed_fields = self._apply_pending_origin_evidence(session)
            request = self._build_origin_request(session)
            flow_result: OriginFlowResult = await self.origin_service.determine_origin(
                request
            )
            response = self._map_result_to_response(session, flow_result)
            changed_labels = [
                self._origin_label(field, session.language) for field in changed_fields
            ]
            if session.language == "bg":
                summary = (
                    "Прикачих каченото доказателство за произход"
                    + (f" ({', '.join(changed_labels)})" if changed_labels else "")
                    + " и стартирах проверката за произход отново."
                )
                heading = "## Доказателството за произход е добавено"
            else:
                summary = (
                    "I attached the uploaded origin evidence"
                    + (f" ({', '.join(changed_labels)})" if changed_labels else "")
                    + " and reran the origin check."
                )
                heading = "## Origin Evidence Added"
            response.message = (
                f"{heading}\n\n{summary}\n\n{response.message}"
                if response.message
                else f"{heading}\n\n{summary}"
            )
            return response

        if self._is_cancel_origin_evidence(normalized):
            session.pending_origin_evidence = None
            if self._is_direct_transport_dead_end(session):
                return self._offer_non_preferential_resolution(session)
            message = (
                "Игнорирах каченото доказателство за произход и запазих текущите "
                "допускания за произход без промяна.\n\n"
                "Искате ли да качите друг документ, или да приключим оценката без "
                "преференциален произход?"
            ) if session.language == "bg" else (
                "I ignored the uploaded origin evidence and kept the current origin assumptions unchanged.\n\n"
                "Would you like to try uploading a different document, or should we "
                "conclude the assessment without preferential origin?"
            )
            return AssistantResponse(
                stage=SessionStage.ORIGIN,
                message=message,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=self._build_origin_guidance_prompt(
                    session.origin_substage or OriginSubStage.ASK_TARGET_MARKET,
                    session.language,
                ),
                pending_question_summary=(
                    "Изберете следващата стъпка за произход."
                    if _is_bulgarian(session.language)
                    else "Choose the next origin step."
                ),
                suggested_actions=self._origin_retry_or_no_more_actions(session),
            )

        return self._build_origin_evidence_confirmation(session)

    def _origin_retry_or_no_more_actions(
        self,
        session: SessionState,
        *,
        include_ignore: bool = False,
    ) -> list[SuggestedAction]:
        """Return quick replies after an origin evidence dead end."""

        if session.language == "bg":
            actions = [
                SuggestedAction(
                    id="try_another_upload",
                    label="Качете друг документ",
                    target_tab="origin",
                    message="Качете друг документ",
                ),
                SuggestedAction(
                    id="origin_no_more_information",
                    label="Няма повече информация",
                    target_tab="origin",
                    message="Нямам повече информация",
                ),
            ]
            if include_ignore:
                actions.append(
                    SuggestedAction(
                        id="ignore_origin_evidence",
                        label="Игнорирай доказателство",
                        target_tab="origin",
                        message="игнорирай доказателство",
                    )
                )
            return actions

        actions = [
            SuggestedAction(
                id="try_another_upload",
                label="Try another upload",
                target_tab="origin",
                message="Try another upload",
            ),
            SuggestedAction(
                id="origin_no_more_information",
                label="No more information",
                target_tab="origin",
                message="I do not have more information",
            ),
        ]
        if include_ignore:
            actions.append(
                SuggestedAction(
                    id="ignore_origin_evidence",
                    label="Ignore evidence",
                    target_tab="origin",
                    message="ignore evidence",
                )
            )
        return actions

    def _origin_evidence_apply_ignore_actions(
        self,
        session: SessionState,
    ) -> list[SuggestedAction]:
        """Return quick replies for a usable pending evidence draft."""

        if session.language == "bg":
            return [
                SuggestedAction(
                    id="apply_origin_evidence",
                    label="Приложи доказателство",
                    target_tab="origin",
                    message="приложи доказателство",
                ),
                SuggestedAction(
                    id="ignore_origin_evidence",
                    label="Игнорирай доказателство",
                    target_tab="origin",
                    message="игнорирай доказателство",
                ),
            ]

        return [
            SuggestedAction(
                id="apply_origin_evidence",
                label="Apply evidence",
                target_tab="origin",
                message="apply evidence",
            ),
            SuggestedAction(
                id="ignore_origin_evidence",
                label="Ignore evidence",
                target_tab="origin",
                message="ignore evidence",
            ),
        ]

    def _origin_no_more_info_actions(
        self,
        session: SessionState,
    ) -> list[SuggestedAction]:
        """Return a single no-more-info quick reply where it is useful."""

        if session.language == "bg":
            return [
                SuggestedAction(
                    id="origin_no_more_information",
                    label="Няма повече информация",
                    target_tab="origin",
                    message="Нямам повече информация",
                )
            ]

        return [
            SuggestedAction(
                id="origin_no_more_information",
                label="No more information",
                target_tab="origin",
                message="I do not have more information",
            )
        ]

    def _origin_proof_availability_actions(
        self,
        session: SessionState,
    ) -> list[SuggestedAction]:
        """Return ordered quick replies for proof-of-origin availability."""

        if session.language == "bg":
            return [
                SuggestedAction(
                    id="origin_proof_available",
                    label="Да (Има доказателство)",
                    target_tab="origin",
                    message="Да, има доказателство за произход",
                ),
                SuggestedAction(
                    id="origin_proof_unavailable",
                    label="Не (Няма доказателство)",
                    target_tab="origin",
                    message="Не, няма доказателство за произход",
                ),
                SuggestedAction(
                    id="origin_no_more_information",
                    label="Няма повече информация",
                    target_tab="origin",
                    message="Нямам повече информация",
                ),
            ]

        return [
            SuggestedAction(
                id="origin_proof_available",
                label="Yes (Proof Available)",
                target_tab="origin",
                message="Yes, proof of origin is available",
            ),
            SuggestedAction(
                id="origin_proof_unavailable",
                label="No (No Proof)",
                target_tab="origin",
                message="No proof of origin is available",
            ),
            SuggestedAction(
                id="origin_no_more_information",
                label="No more information",
                target_tab="origin",
                message="I do not have more information",
            ),
        ]

    def _origin_direct_transport_actions(
        self,
        session: SessionState,
    ) -> list[SuggestedAction]:
        """Return ordered quick replies for direct transport prompts."""

        if session.language == "bg":
            return [
                SuggestedAction(
                    id="origin_direct_transport_yes",
                    label="Да (Директен транспорт)",
                    target_tab="origin",
                    message="Да, директен транспорт",
                ),
                SuggestedAction(
                    id="origin_direct_transport_no",
                    label="Не (През транзит)",
                    target_tab="origin",
                    message="Не, през транзит",
                ),
                SuggestedAction(
                    id="origin_no_more_information",
                    label="Няма повече информация",
                    target_tab="origin",
                    message="Нямам повече информация",
                ),
            ]

        return [
            SuggestedAction(
                id="origin_direct_transport_yes",
                label="Yes (Direct Transport)",
                target_tab="origin",
                message="Yes, direct transport",
            ),
            SuggestedAction(
                id="origin_direct_transport_no",
                label="No (Via Transit)",
                target_tab="origin",
                message="No, via transit",
            ),
            SuggestedAction(
                id="origin_no_more_information",
                label="No more information",
                target_tab="origin",
                message="I do not have more information",
            ),
        ]

    def _origin_non_manipulation_evidence_actions(
        self,
        session: SessionState,
    ) -> list[SuggestedAction]:
        """Return quick replies for transit evidence prompts."""

        if session.language == "bg":
            return [
                SuggestedAction(
                    id="origin_non_manipulation_available",
                    label="Имам доказателство",
                    target_tab="origin",
                    message="Имам доказателства за неманипулация",
                ),
                SuggestedAction(
                    id="origin_non_manipulation_unavailable",
                    label="Няма доказателство",
                    target_tab="origin",
                    message="Нямам доказателство за неманипулация",
                ),
                SuggestedAction(
                    id="origin_no_more_information",
                    label="Няма повече информация",
                    target_tab="origin",
                    message="Нямам повече информация",
                ),
            ]

        return [
            SuggestedAction(
                id="origin_non_manipulation_available",
                label="I have evidence",
                target_tab="origin",
                message="I have non-manipulation evidence",
            ),
            SuggestedAction(
                id="origin_non_manipulation_unavailable",
                label="No evidence",
                target_tab="origin",
                message="I do not have non-manipulation evidence",
            ),
            SuggestedAction(
                id="origin_no_more_information",
                label="No more information",
                target_tab="origin",
                message="I do not have more information",
            ),
        ]

    def _origin_consult_actions(
        self,
        session: SessionState,
    ) -> list[SuggestedAction]:
        """Return ordered quick replies for no-proof consultation prompts."""

        if session.language == "bg":
            return [
                SuggestedAction(
                    id="origin_explore_alternatives",
                    label="Да (Проучи опции)",
                    target_tab="origin",
                    message="Да, проучи алтернативни доказателства",
                ),
                SuggestedAction(
                    id="origin_no_more_information",
                    label="Няма повече информация",
                    target_tab="origin",
                    message="Нямам повече информация",
                ),
            ]

        return [
            SuggestedAction(
                id="origin_explore_alternatives",
                label="Yes (Explore Options)",
                target_tab="origin",
                message="Yes, explore alternative evidence",
            ),
            SuggestedAction(
                id="origin_no_more_information",
                label="No more information",
                target_tab="origin",
                message="I do not have more information",
            ),
        ]

    def _origin_finalize_or_retry_actions(
        self,
        session: SessionState,
    ) -> list[SuggestedAction]:
        """Return quick replies for non-preferential finalization prompts."""

        if session.language == "bg":
            return [
                SuggestedAction(
                    id="finalize_non_preferential",
                    label="Финализирай като непреференциален",
                    target_tab="origin",
                    message="Да, финализирай като непреференциален произход",
                ),
                SuggestedAction(
                    id="try_another_upload",
                    label="Качете друг документ",
                    target_tab="origin",
                    message="Качете друг документ",
                ),
            ]

        return [
            SuggestedAction(
                id="finalize_non_preferential",
                label="Finalize as non-preferential",
                target_tab="origin",
                message="Yes, finalize as Non-Preferential Origin",
            ),
            SuggestedAction(
                id="try_another_upload",
                label="Try another upload",
                target_tab="origin",
                message="Try another upload",
            ),
        ]

    def _is_try_another_origin_upload(self, message: str) -> bool:
        """Return whether the user chose to upload replacement origin evidence."""

        normalized = self._normalize_origin_intent(message)
        return normalized in {
            "try another upload",
            "upload another document",
            "upload new document",
            "upload a different document",
            "new upload",
            "different document",
            "качи друг документ",
            "качете друг документ",
            "ново качване",
            "друг документ",
        }

    def _build_try_another_origin_upload_response(
        self,
        session: SessionState,
    ) -> AssistantResponse:
        """Ask the user to upload replacement origin evidence."""

        if session.language == "bg":
            message = (
                "Качете друг документ за произход, например доказателство за произход, "
                "декларация от доставчик, BOM/списък на материалите, производствена "
                "декларация или транспортен/неманипулационен документ."
            )
            input_prompt = "Качете друг документ за произход или кажете, че няма повече информация."
            pending_summary = "Очаква се друг документ за произход."
        else:
            message = (
                "Please upload a different origin document, such as a proof of origin, "
                "supplier declaration, BOM, production statement, or "
                "transport/non-manipulation evidence."
            )
            input_prompt = "Upload a different origin document or say you do not have more information."
            pending_summary = "Awaiting replacement origin document."

        return AssistantResponse(
            stage=SessionStage.ORIGIN,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=input_prompt,
            pending_question_summary=pending_summary,
            suggested_actions=self._origin_no_more_info_actions(session),
            origin_assumptions=self._origin_assumption_lines(session),
        )

    def _pending_origin_evidence_is_failed_transport_requirement(
        self,
        session: SessionState,
    ) -> bool:
        """Return whether a pending upload failed the mandatory transport gate."""

        pending = session.pending_origin_evidence
        return (
            pending is not None
            and session.origin_substage == OriginSubStage.ASK_DIRECT_TRANSPORT
            and not self._pending_origin_evidence_has_actionable_facts(pending)
            and not self._has_non_manipulation_evidence(session)
        )

    def _is_direct_transport_dead_end(self, session: SessionState) -> bool:
        """Return whether direct transport is denied with no supporting evidence."""

        return (
            session.origin_substage == OriginSubStage.ASK_DIRECT_TRANSPORT
            and session.conversation_context.direct_transport is False
            and not self._has_non_manipulation_evidence(session)
        )

    def _has_non_manipulation_evidence(self, session: SessionState) -> bool:
        """Return whether direct transport or non-manipulation evidence is present."""

        ctx_evidence = session.conversation_context.origin_evidence.direct_transport
        if ctx_evidence is not None and ctx_evidence.status in {"present", "needs_review"}:
            return True

        if session.origin is None or session.origin.evidence is None:
            return False

        result_evidence = session.origin.evidence.direct_transport
        return result_evidence is not None and result_evidence.status in {
            "present",
            "needs_review",
        }

    def _handle_non_preferential_confirmation(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """Finalize or restate a non-preferential Origin conclusion prompt."""

        if self._is_try_another_origin_upload(message):
            return self._build_try_another_origin_upload_response(session)

        normalized = self._normalize_origin_intent(message)
        if self._is_confirm_non_preferential_finalization(normalized):
            self._set_non_preferential_origin_result(session, final=True)
            session.origin_substage = OriginSubStage.DETERMINE
            if session.language == "bg":
                message_text = (
                    "Оценката е финализирана като непреференциален произход.\n\n"
                    "Можете да видите резюмето вдясно. Да продължим ли към "
                    "митническата стойност?"
                )
            else:
                message_text = (
                    "Assessment finalized as Non-Preferential Origin.\n\n"
                    "You can view the summary on the right. Shall we move on to "
                    "Valuation?"
                )
            return self._transition_to_valuation(session, message_text)

        return self._offer_non_preferential_resolution(session)

    def _is_confirm_non_preferential_finalization(self, normalized: str) -> bool:
        """Return whether the user confirmed non-preferential finalization."""

        if self._parse_bool_answer(normalized) is True:
            return True
        return bool(
            re.search(r"\b(?:finalize|finalise|confirm|complete)\b", normalized)
        )

    def _offer_non_preferential_resolution(
        self,
        session: SessionState,
        *,
        evidence_not_recognized: bool = False,
    ) -> AssistantResponse:
        """Offer to close a transport-evidence dead end as non-preferential."""

        self._set_non_preferential_origin_result(session, final=False)
        session.pending_origin_evidence = None
        session.origin_substage = OriginSubStage.CONFIRM_NON_PREFERENTIAL
        self._reset_origin_prompt_loop(session.conversation_context)

        if session.language == "bg":
            base_message = (
                "Поради липса на доказателство за неманипулация тези стоки не могат "
                "да претендират преференциален произход.\n\n"
                "Как бихте искали да продължим?"
            )
            input_prompt = (
                "Да финализирам ли тази оценка като непреференциален произход?"
            )
            pending_summary = "Потвърдете финализиране като непреференциален произход."
            if evidence_not_recognized:
                base_message = (
                    "## Доказателството за произход не е разпознато\n\n"
                    "Не успях да извлека доказателство за директен транспорт или "
                    "неманипулация от това качване.\n\n"
                    f"{base_message}"
                )
        else:
            base_message = (
                "Based on the lack of non-manipulation evidence, these goods "
                "cannot claim preferential origin.\n\n"
                "How would you like to proceed?"
            )
            input_prompt = (
                "Shall I finalize this assessment as Non-Preferential Origin?"
            )
            pending_summary = "Confirm non-preferential finalization."
            if evidence_not_recognized:
                base_message = (
                    "## Origin Evidence Not Recognized\n\n"
                    "I could not extract direct transport or non-manipulation "
                    "evidence from that upload.\n\n"
                    f"{base_message}"
                )

        return AssistantResponse(
            stage=SessionStage.ORIGIN,
            message=base_message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=input_prompt,
            pending_question_summary=pending_summary,
            suggested_actions=self._origin_finalize_or_retry_actions(session),
            origin_assumptions=self._origin_assumption_lines(session),
        )

    def _set_non_preferential_origin_result(
        self,
        session: SessionState,
        *,
        final: bool,
    ) -> None:
        """Persist a non-preferential Origin result for the transport dead end."""

        try:
            hs_code = self._get_origin_hs_code(session)
        except ValueError:
            hs_code = "unknown"

        agreement = (
            session.conversation_context.trade_agreement
            or "Applicable preferential agreement"
        )
        missing_information = ["direct transport or non-manipulation evidence"]
        explanation = (
            "Based on the lack of non-manipulation evidence, these goods cannot "
            "claim preferential origin."
        )
        session.origin = OriginResult(
            hs_code=hs_code,
            agreement=agreement,
            status="likely_does_not_qualify",
            confidence=ConfidenceLevel.HIGH,
            explanation=explanation,
            missing_information=missing_information,
            warnings=[
                "Preferential origin is not supportable without direct transport or non-manipulation evidence.",
                "Use non-preferential origin unless valid evidence is later supplied and reviewed.",
            ],
            evidence=OriginEvidenceBundle(
                direct_transport=OriginEvidence(
                    evidence_type="direct_transport",
                    status="missing",
                    value="not provided",
                    notes="Direct transport was denied and no non-manipulation evidence was supplied.",
                ),
                missing_evidence=missing_information,
                review_required=not final,
            ),
            preference_eligible=False,
            finality="final" if final else "requires_input",
            blocking_reasons=[] if final else missing_information,
            required_evidence=missing_information,
            legal_basis=["direct_transport_or_non_manipulation_required"],
            is_preliminary=not final,
            correlation_id=session.session_id,
        )

    def _build_origin_evidence_confirmation(
        self,
        session: SessionState,
    ) -> AssistantResponse:
        """Ask the user to confirm extracted origin evidence before applying it."""

        pending = session.pending_origin_evidence
        if pending is None:
            raise ValueError("No pending origin evidence to confirm.")

        lines = pending.draft.summary_lines or [
            "I could not extract structured origin facts from the uploaded file."
        ]
        lines = self._localized_origin_evidence_lines(lines, session.language)
        summary = "\n".join(f"- {line}" for line in lines)
        warning_text = ""
        if pending.draft.warnings:
            review_label = "Бележки за преглед:" if session.language == "bg" else "Review notes:"
            warning_text = "\n\n" + review_label + "\n" + "\n".join(
                f"- {warning}" for warning in pending.draft.warnings
            )
        if self._pending_origin_evidence_has_actionable_facts(pending):
            suggested_actions = self._origin_evidence_apply_ignore_actions(session)
            if session.language == "bg":
                message = (
                    "## Потвърдете доказателството за произход\n\n"
                    "Извлякох следните чернови факти от качения документ. "
                    "Няма да ги използвам, докато не потвърдите.\n\n"
                    f"{summary}{warning_text}\n\n"
                    "Отговорете с **приложи доказателство**, за да използвам тези факти, "
                    "или с **игнорирай доказателство**, за да ги отхвърлите."
                )
                input_prompt = "Да приложа или да игнорирам каченото доказателство за произход?"
                pending_summary = "Прегледайте каченото доказателство за произход."
            else:
                message = (
                    "## Confirm Origin Evidence\n\n"
                    "I extracted the following draft facts from the upload. "
                    "I will not use them until you confirm.\n\n"
                    f"{summary}{warning_text}\n\n"
                    "Reply **apply evidence** to use these facts, or **ignore evidence** to discard them."
                )
                input_prompt = "Apply or ignore the uploaded origin evidence?"
                pending_summary = "Review uploaded origin evidence."
        else:
            suggested_actions = self._origin_retry_or_no_more_actions(
                session,
                include_ignore=True,
            )
            if session.language == "bg":
                message = (
                    "## Доказателството за произход не е разпознато\n\n"
                    "Не успях да извлека използваемо доказателство за произход от това качване. "
                    "То няма да бъде използвано за оценката на произхода.\n\n"
                    f"{summary}{warning_text}\n\n"
                    "Качете доказателство за произход, декларация от доставчик, BOM/списък "
                    "на материалите, производствена декларация или транспортен/неманипулационен "
                    "документ. Можете също да отговорите с **игнорирай доказателство**, "
                    "за да продължите без това качване."
                )
                input_prompt = "Качете друг документ за произход или игнорирайте това качване."
                pending_summary = "Качете използваемо доказателство за произход."
            else:
                message = (
                    "## Origin Evidence Not Recognized\n\n"
                    "I could not extract usable origin evidence from this upload. "
                    "It will not be used for the origin assessment.\n\n"
                    f"{summary}{warning_text}\n\n"
                    "Upload a proof of origin, supplier declaration, BOM, production statement, "
                    "or transport/non-manipulation document. You can also reply **ignore evidence** "
                    "to continue without this upload."
                )
                input_prompt = "Upload another Origin document or ignore this upload."
                pending_summary = "Upload usable origin evidence."
        return AssistantResponse(
            stage=SessionStage.ORIGIN,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=input_prompt,
            pending_question_summary=pending_summary,
            origin_evidence_draft=pending.draft,
            origin_assumptions=self._origin_assumption_lines(session),
            suggested_actions=suggested_actions,
        )

    def _localized_origin_evidence_lines(
        self,
        lines: list[str],
        language: str | None,
    ) -> list[str]:
        """Translate deterministic origin evidence summary lines where possible."""

        if language != "bg":
            return lines

        translations = {
            "I could not extract structured origin facts from the uploaded file.": (
                "Не успях да извлека структурирани факти за произход от качения файл."
            ),
            "No structured origin facts were confidently extracted.": (
                "Не бяха извлечени надеждни структурирани факти за произход."
            ),
        }
        return [translations.get(line, line) for line in lines]

    def _pending_origin_evidence_has_actionable_facts(
        self,
        pending: PendingOriginEvidence,
    ) -> bool:
        """Return whether a pending upload contains facts worth applying."""

        draft = pending.draft
        evidence = pending.evidence
        return bool(
            draft.claimed_origin_country
            or draft.proof_type
            or draft.supplier_declaration_present
            or draft.bom_components
            or draft.direct_transport_evidence
            or evidence.proofs
            or evidence.supplier_declarations
            or evidence.bom_components
            or evidence.manufacturing_notes
            or evidence.direct_transport is not None
        )

    def _origin_assumption_lines(self, session: SessionState) -> list[str]:
        """Return compact current Origin assumptions for chat-side rendering."""

        ctx = session.conversation_context
        language = session.language
        lines: list[str] = []
        if ctx.trade_direction:
            label = "Посока на търговията" if language == "bg" else "Trade direction"
            direction = self._localized_origin_assumption_value(
                ctx.trade_direction,
                language,
            )
            lines.append(f"{label}: {direction}")
        partner_country = ctx.source_country or ctx.target_market
        if partner_country:
            label = (
                "Партньорска държава/държава на произход"
                if language == "bg"
                else "Partner/origin country"
            )
            lines.append(f"{label}: {partner_country}")
        if ctx.trade_agreement:
            label = "Споразумение" if language == "bg" else "Agreement"
            lines.append(f"{label}: {ctx.trade_agreement}")
        elif session.origin and session.origin.agreement:
            label = "Споразумение" if language == "bg" else "Agreement"
            lines.append(f"{label}: {session.origin.agreement}")
        if ctx.proof_of_origin_available is not None:
            label = "Доказателство за произход" if language == "bg" else "Proof of origin"
            proof = (
                "налично"
                if ctx.proof_of_origin_available
                else "не е налично"
            ) if language == "bg" else (
                "available" if ctx.proof_of_origin_available else "not available"
            )
            lines.append(f"{label}: {proof}")
        if ctx.proof_of_origin_type:
            label = "Тип доказателство" if language == "bg" else "Proof type"
            lines.append(f"{label}: {ctx.proof_of_origin_type}")
        if ctx.direct_transport is not None:
            label = "Директен транспорт" if language == "bg" else "Direct transport"
            transport = (
                "потвърден"
                if ctx.direct_transport
                else "не е потвърден"
            ) if language == "bg" else (
                "confirmed" if ctx.direct_transport else "not confirmed"
            )
            lines.append(f"{label}: {transport}")
        if ctx.manufacturing_location:
            label = "Производство" if language == "bg" else "Manufacturing"
            lines.append(f"{label}: {ctx.manufacturing_location}")
        if ctx.bill_of_materials:
            lines.append("BOM: предоставен" if language == "bg" else "BOM: provided")
        return lines

    def _localized_origin_assumption_value(
        self,
        value: str,
        language: str | None,
    ) -> str:
        """Return localized labels for deterministic Origin assumption values."""

        if language != "bg":
            return value

        translations = {
            "import": "внос",
            "export": "износ",
        }
        return translations.get(value.casefold(), value)

    def _apply_pending_origin_evidence(self, session: SessionState) -> list[str]:
        """Merge confirmed uploaded origin evidence into conversation context."""

        pending = session.pending_origin_evidence
        if pending is None:
            return []

        ctx = session.conversation_context
        draft = pending.draft
        changed_fields: list[str] = []

        if draft.claimed_origin_country:
            country = self._clean_partner_country(draft.claimed_origin_country)
            if country and country != ctx.source_country:
                ctx.source_country = country
                ctx.target_market = country
                if session.item is not None:
                    session.item.country_of_origin = country
                changed_fields.append("source_country")

        if draft.proof_type:
            if ctx.proof_of_origin_available is not True:
                ctx.proof_of_origin_available = True
                changed_fields.append("proof_of_origin_available")
            if draft.proof_type != ctx.proof_of_origin_type:
                ctx.proof_of_origin_type = draft.proof_type
                changed_fields.append("proof_of_origin_type")

        if draft.bom_components and not ctx.bill_of_materials:
            ctx.bill_of_materials = "; ".join(draft.bom_components)
            changed_fields.append("bom")

        if pending.evidence.direct_transport is not None:
            ctx.origin_evidence.direct_transport = pending.evidence.direct_transport
            changed_fields.append("direct_transport_evidence")

        ctx.origin_evidence.proofs.extend(pending.evidence.proofs)
        ctx.origin_evidence.supplier_declarations.extend(
            pending.evidence.supplier_declarations
        )
        ctx.origin_evidence.bom_components.extend(pending.evidence.bom_components)
        ctx.origin_evidence.manufacturing_notes.extend(
            pending.evidence.manufacturing_notes
        )
        if pending.evidence.review_required:
            ctx.origin_evidence.review_required = True
        if pending.evidence.proofs:
            changed_fields.append("proof_evidence")
        if pending.evidence.supplier_declarations:
            changed_fields.append("supplier_declaration")
        if pending.evidence.bom_components:
            changed_fields.append("bom_evidence")

        session.pending_origin_evidence = None
        session.origin = None
        if session.valuation is not None:
            session.valuation = None
        session.valuation_substage = None
        session.stage = SessionStage.ORIGIN
        self._reset_origin_prompt_loop(ctx)
        return list(dict.fromkeys(changed_fields))

    def _is_confirm_origin_evidence(self, normalized: str) -> bool:
        """Return whether the user confirmed pending uploaded origin evidence."""

        return normalized in {
            "yes",
            "y",
            "apply",
            "apply evidence",
            "use evidence",
            "confirm",
            "confirmed",
            "ok",
            "okay",
            "да",
            "приложи",
            "приложи доказателство",
            "използвай доказателство",
            "потвърди",
            "потвърдено",
        }

    def _is_cancel_origin_evidence(self, normalized: str) -> bool:
        """Return whether the user rejected pending uploaded origin evidence."""

        return normalized in {
            "no",
            "n",
            "ignore",
            "ignore evidence",
            "discard",
            "discard evidence",
            "cancel",
            "не",
            "игнорирай",
            "игнорирай доказателство",
            "отхвърли",
            "отхвърли доказателство",
            "отказ",
        }

    def _is_acknowledgement_only(self, normalized: str) -> bool:
        """Return whether a reply acknowledges a prompt but supplies no facts."""

        return normalized in {
            "ok",
            "okay",
            "k",
            "thanks",
            "thank you",
            "understood",
            "got it",
            "sure",
            "fine",
            "yes",
            "y",
        }

    def _parse_direct_transport_answer(
        self,
        message: str,
        *,
        non_manipulation_prompted: bool = False,
    ) -> bool | None:
        """Parse a natural direct-transport answer."""

        normalized = self._normalize_origin_intent(message)
        if re.search(r"\b(?:not sure|unsure|do not know|don't know|dont know|unknown|maybe)\b", normalized):
            return None
        if re.search(r"\b(?:не знам|неизвестно|може би)\b", normalized):
            return None
        if re.search(r"\b(?:no|not|without)\s+(?:direct|directly|direct transport|direct shipment)\b", normalized):
            return False
        if re.search(r"\b(?:не|без)\s+директ", normalized):
            return False
        if re.search(r"\b(?:directly|direct)\s+(?:from|to)\b", normalized):
            return True
        if re.search(r"\bдиректно\s+(?:от|до)\b", normalized):
            return True
        if "direct transport" in normalized or "travelled directly" in normalized or "traveled directly" in normalized:
            return True
        if "директен транспорт" in normalized or "пътуваха директно" in normalized:
            return True
        if (
            self._transport_evidence_from_text(
                message,
                non_manipulation_prompted=non_manipulation_prompted,
            )
            is not None
        ):
            return False
        if re.search(
            r"\b(?:no|via|through|transit|tranship|transshipped|first\s+\w+\s+travelled|first\s+\w+\s+traveled|first travelled|first traveled|not directly|not direct)\b",
            normalized,
        ):
            return False
        if re.search(r"\b(?:не|през|транзит|недиректно)\b", normalized):
            return False
        if normalized in {"direct", "directly", "direct shipment", "direct transport"}:
            return True
        if normalized in {"директно", "директен транспорт", "директна доставка"}:
            return True
        if non_manipulation_prompted:
            return None
        return self._parse_bool_answer(normalized)

    def _denies_non_manipulation_evidence(
        self,
        message: str,
        *,
        evidence_prompted: bool = False,
    ) -> bool:
        """Return whether the user explicitly says transit evidence is unavailable."""

        normalized = self._normalize_origin_intent(message)
        if evidence_prompted and normalized in {"no", "n", "none", "nope", "не", "няма", "нямам"}:
            return True
        positive_patterns = (
            r"\b(?:i|we)\s+(?:do\s+)?have\b",
            r"\b(?:available|hold|holding|possess|possession)\b",
            r"\b(?:имам|има|налично|налични|разполагам)\b",
        )
        temporary_unavailable_patterns = (
            r"\b(?:not uploaded|not attached|not scanned|cannot find|can't find|cant find|cannot upload|can't upload|cant upload)\b",
            r"\b(?:не е качен|не е качено|не са качени|не мога да го намеря|не мога да ги намеря|не мога да кача)\b",
        )
        has_positive_claim = any(re.search(pattern, normalized) for pattern in positive_patterns)
        has_temporary_unavailable_note = any(
            re.search(pattern, normalized) for pattern in temporary_unavailable_patterns
        )
        if has_positive_claim and has_temporary_unavailable_note:
            return False
        evidence_terms = (
            "non manipulation",
            "non-manipulation",
            "non alteration",
            "non-alteration",
            "customs control",
            "customs certificate",
            "transport evidence",
            "transit evidence",
            "proof documents",
            "доказателство",
            "доказателства",
            "неманипулация",
            "митнически контрол",
            "удостоверение",
            "документ",
            "документи",
        )
        if not any(term in normalized for term in evidence_terms):
            return False
        denial_patterns = (
            r"\b(?:no|none|without)\s+(?:evidence|proof|certificate|document|documents)\b",
            r"\b(?:do not have|don't have|dont have|cannot provide|can't provide|cant provide)\b",
            r"\b(?:нямам|няма|без|не разполагам|не мога да предоставя)\b",
        )
        return any(re.search(pattern, normalized) for pattern in denial_patterns)

    def _transport_evidence_from_text(
        self,
        message: str,
        *,
        non_manipulation_prompted: bool = False,
    ) -> OriginEvidence | None:
        """Build non-alteration evidence from transport proof wording."""

        normalized = self._normalize_origin_intent(message)
        if self._denies_non_manipulation_evidence(
            message,
            evidence_prompted=non_manipulation_prompted,
        ):
            return None
        markers = (
            "customs control",
            "customs certificate",
            "certificate of non manipulation",
            "certificate of non-manipulation",
            "through bill",
            "bill of lading",
            "single transport",
            "single transport document",
            "transit declaration",
            "transit item list",
            "temporary storage",
            "bonded warehouse",
            "ncts",
            "t1",
            "seal number",
            "container number",
            "package marking",
            "non manipulation",
            "non manipulation certificate",
            "non-manipulation",
            "non-manipulation certificate",
            "non alteration",
            "non alteration certificate",
            "non-alteration",
            "non-alteration certificate",
            "митнически контрол",
            "митническо удостоверение",
            "удостоверение за неманипулация",
            "доказателство за неманипулация",
            "доказателства за неманипулация",
            "декларация за неманипулация",
            "транзитна декларация",
            "списък на транзитните позиции",
            "единен транспортен документ",
            "коносамент",
            "въздушна товарителница",
            "товарителница",
            "временно складиране",
            "митнически склад",
            "пломба",
            "номер на контейнер",
            "маркировка",
        )
        generic_prompted_markers = (
            "yes",
            "y",
            "have it",
            "have the certificate",
            "have the document",
            "have the documents",
            "have evidence",
            "have proof",
            "certificate",
            "document",
            "documents",
            "evidence",
            "proof",
            "да",
            "имам",
            "имам го",
            "имам ги",
            "удостоверение",
            "документ",
            "документи",
        )
        has_specific_marker = any(marker in normalized for marker in markers)
        has_prompted_reference = non_manipulation_prompted and any(
            marker in normalized for marker in generic_prompted_markers
        )
        if not has_specific_marker and not has_prompted_reference:
            return None
        return OriginEvidence(
            evidence_type="non_alteration",
            status="needs_review",
            value=message.strip(),
            document_reference="User statement in chat; document not uploaded.",
            notes=(
                "User claims non-manipulation or customs-control evidence exists; "
                "the document was not uploaded or scanned by the system."
            ),
        )

    def _parse_proof_type(self, message: str) -> str | None:
        """Extract a known proof-of-origin type from user text."""

        normalized = self._normalize_origin_intent(message)
        proof_aliases = (
            ("eur med", "eur_med"),
            ("eur 1", "eur1"),
            ("eur1", "eur1"),
            ("statement on origin", "statement_on_origin"),
            ("изявление за произход", "statement_on_origin"),
            ("origin declaration", "origin_declaration"),
            ("declaration of origin", "origin_declaration"),
            ("декларация за произход", "origin_declaration"),
            ("invoice declaration", "statement_on_invoice"),
            ("декларация върху фактура", "statement_on_invoice"),
            ("a tr", "atr"),
            ("atr", "atr"),
            ("form a", "form_a"),
            ("формуляр a", "form_a"),
            ("знание на вносителя", "importers_knowledge"),
            ("importer knowledge", "importers_knowledge"),
            ("rex", "rex"),
        )
        for marker, proof_type in proof_aliases:
            if marker in normalized:
                return proof_type
        return None

    def _origin_chat_proof_declared(self, message: str) -> bool:
        """Return whether the user declares holding proof in chat."""

        normalized = self._normalize_origin_intent(message)
        proof_type = self._parse_proof_type(message)
        proof_markers = (
            "proof",
            "proof of origin",
            "origin declaration",
            "statement on origin",
            "invoice declaration",
            "declaration on invoice",
            "доказателство",
            "доказателство за произход",
            "декларация за произход",
            "изявление за произход",
            "декларация върху фактура",
        )
        positive_markers = (
            "have",
            "hold",
            "available",
            "possess",
            "имам",
            "разполагам",
            "налично",
            "налична",
            "наличен",
        )
        physical_markers = (
            "paper",
            "hard copy",
            "physical",
            "not digital",
            "not electronic",
            "not scanned",
            "хартиен",
            "хартиен носител",
            "на хартия",
            "не дигитал",
            "не е дигитал",
            "не електрон",
            "не е електрон",
            "не съм ги сканирал",
            "не е сканиран",
        )
        has_proof_marker = bool(proof_type and proof_type != "rex") or any(
            marker in normalized for marker in proof_markers
        )
        if not has_proof_marker:
            return False
        has_positive_marker = any(marker in normalized for marker in positive_markers)
        has_physical_marker = any(marker in normalized for marker in physical_markers)
        if not has_positive_marker and not has_physical_marker:
            return False
        total_negative = re.search(
            r"\b(?:do not have|don't have|dont have|without|нямам|няма|без)\b",
            normalized,
        )
        if total_negative and not (
            has_positive_marker
            and has_physical_marker
            and re.search(r"\b(?:but|но)\b", normalized)
        ):
            return False
        return True

    def _origin_chat_proof_evidence(
        self,
        message: str,
        proof_type: str | None,
    ) -> OriginEvidence | None:
        """Build declared proof evidence from advisory chat wording."""

        if not self._origin_chat_proof_declared(message):
            return None
        evidence_type = proof_type or "origin_declaration"
        if evidence_type == "importers_knowledge":
            evidence_type = "importer_knowledge"
        allowed_types = {
            "eur1",
            "eur_med",
            "rex",
            "statement_on_origin",
            "origin_declaration",
            "statement_on_invoice",
            "form_a",
            "atr",
            "importer_knowledge",
        }
        if evidence_type not in allowed_types:
            evidence_type = "origin_declaration"
        return OriginEvidence(
            evidence_type=evidence_type,
            status="present",
            value=message.strip(),
            notes=(
                "Proof of origin was declared by the user in advisory chat; "
                "document validation remains a reviewer responsibility."
            ),
        )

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

        proof_type = self._parse_proof_type(message)
        proof_declared = self._origin_chat_proof_declared(message)
        if proof_declared and ctx.proof_of_origin_available is not True:
            ctx.proof_of_origin_available = True
            changed_fields.append("proof_of_origin_available")
        if proof_type and proof_type != ctx.proof_of_origin_type:
            ctx.proof_of_origin_type = proof_type
            ctx.proof_of_origin_available = True
            changed_fields.append("proof_of_origin_type")
        proof_evidence = self._origin_chat_proof_evidence(message, proof_type)
        if proof_evidence is not None:
            ctx.origin_evidence.proofs.append(proof_evidence)
            ctx.origin_evidence.review_required = True
            changed_fields.append("proof_evidence")

        if (
            "direct transport" in normalized
            or "non manipulation" in normalized
            or "non-manipulation" in normalized
            or "неманипулация" in normalized
            or "transit" in normalized
            or "транзит" in normalized
            or "through" in normalized
            or "travelled" in normalized
            or "traveled" in normalized
            or "митнически контрол" in normalized
        ):
            direct_transport = self._parse_direct_transport_answer(
                message,
                non_manipulation_prompted=ctx.direct_transport is False,
            )
            if direct_transport is not None and direct_transport != ctx.direct_transport:
                ctx.direct_transport = direct_transport
                changed_fields.append("direct_transport")
            transport_evidence = self._transport_evidence_from_text(
                message,
                non_manipulation_prompted=ctx.direct_transport is False,
            )
            if transport_evidence is not None:
                ctx.origin_evidence.direct_transport = transport_evidence
                ctx.origin_evidence.review_required = True
                changed_fields.append("direct_transport_evidence")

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

        if "source_country" in changed_fields or "trade_direction" in changed_fields:
            ctx.trade_agreement = None
            ctx.proof_of_origin_available = None
            ctx.proof_of_origin_type = None
            ctx.direct_transport = None
            ctx.consult_if_no_proof = None
            ctx.origin_evidence = OriginEvidenceBundle()

        session.origin = None
        if session.valuation is not None:
            session.valuation = None
        session.valuation_substage = None
        session.stage = SessionStage.ORIGIN
        session.origin_substage = self._earliest_origin_substage(changed_fields)
        self._reset_origin_prompt_loop(ctx)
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
            r"\b(?:they|goods|product|items?)\s+(?:are|is|come|comes|originate|originates)\s+from\s+([A-Za-z][A-Za-z\s.'-]+)$",
            r"\b(?:actually|rather|instead)\s+(?:they\s+are\s+|it\s+is\s+|goods\s+are\s+)?from\s+([A-Za-z][A-Za-z\s.'-]+)$",
            r"\bnot\s+[A-Za-z][A-Za-z\s.'-]+,\s*([A-Za-z][A-Za-z\s.'-]+)$",
            r"\b(?:from|от)\s+([A-Za-z][A-Za-z\s.'-]+)$",
        )
        for pattern in patterns:
            match = re.search(pattern, message, flags=re.IGNORECASE)
            if match:
                country = self._clean_partner_country(match.group(1))
                if self._is_plausible_partner_country(country):
                    return country
        return None

    def _is_plausible_partner_country(self, value: str) -> bool:
        """Return False for route fragments that are not country corrections."""

        normalized = self._normalize_origin_intent(value)
        if not normalized or normalized in {"there", "here"}:
            return False
        return not re.search(
            r"\b(?:to|from|via|through|transit|travelled|traveled)\b",
            normalized,
        )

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

        if re.search(r"\b(?:no|n|false|not available|do not have|dont have|without)\b", normalized):
            return False
        if re.search(r"\b(?:няма|нямам|без)\b", normalized):
            return False
        if re.search(r"\bне\s+(?:разполагам|е налично|е валидно|съществува)\b", normalized):
            return False
        if re.search(r"\b(?:yes|ye|yeah|yep|yup|y|true|sure|correct|available|hold|have)\b", normalized):
            return True
        if re.search(r"\b(?:да|има|имам|налично|разполагам)\b", normalized):
            return True
        if normalized == "не":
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
        unknown = "неизвестно" if session.language == "bg" else "unknown"
        if session.language == "bg":
            proof_held = (
                "да" if ctx.proof_of_origin_available else "не"
                if ctx.proof_of_origin_available is not None
                else unknown
            )
            assumptions = [
                f"посока на търговията: {ctx.trade_direction or unknown}",
                f"държава: {ctx.source_country or ctx.target_market or unknown}",
                f"споразумение: {ctx.trade_agreement or (session.origin.agreement if session.origin else unknown)}",
                f"доказателство: {proof_held}",
            ]
            message = (
                "## Произходът изисква преглед\n\n"
                "Не мога да променя позицията за произход само на база несъгласие. "
                f"Текущите допускания са: {', '.join(assumptions)}.\n\n"
                "Кой факт за произход да коригирам първо: държава/посока на търговията, "
                "доказателство за произход, директен транспорт, производство, BOM или "
                "HS кодове на входящите материали?"
            )
            input_prompt = "Кой факт за произход да коригирам първо?"
        else:
            assumptions = [
                f"trade direction: {ctx.trade_direction or unknown}",
                f"country: {ctx.source_country or ctx.target_market or unknown}",
                f"agreement: {ctx.trade_agreement or (session.origin.agreement if session.origin else unknown)}",
                f"proof held: {ctx.proof_of_origin_available if ctx.proof_of_origin_available is not None else unknown}",
            ]
            message = (
                "## Origin Needs Review\n\n"
                "I cannot change the origin position from disagreement alone. "
                f"Current assumptions are {', '.join(assumptions)}.\n\n"
                "Which origin fact should I correct first: country/trade direction, "
                "proof of origin, direct transport, manufacturing, BOM, or input HS codes?"
            )
            input_prompt = "Which origin fact should I correct first?"
        outcome = RevisionOutcome(
            intent=intent,
            domain="origin",
            label="Произходът изисква преглед" if session.language == "bg" else "Origin Needs Review",
            summary=(
                "Оспорване на произхода без факти изисква един коригиран факт."
                if session.language == "bg"
                else "Disagreement-only origin challenge needs one corrected fact."
            ),
        )
        session.last_revision_outcome = outcome
        return AssistantResponse(
            stage=SessionStage.ORIGIN,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=input_prompt,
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
            "what now",
            "what next",
            "next step",
            "next steps",
            "what should i do",
            "what should i upload",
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
            "нямам повече",
            "няма повече информация",
            "няма допълнителна информация",
            "нямам допълнителна информация",
            "не знам",
            "неизвестно",
        )
        return normalized in {"none", "n/a", "na", "skip"} or any(
            phrase in normalized for phrase in no_more_phrases
        )

    def _normalize_origin_intent(self, message: str) -> str:
        """Normalize short conversational intents for guardrail matching."""
        lowered = message.lower().strip()
        lowered = lowered.replace("don't", "dont").replace("can't", "cant")
        lowered = re.sub(r"[^\w\s]", " ", lowered).replace("_", " ")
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
        missing_text = ", ".join(
            self._origin_missing_information_label(item, session.language)
            for item in missing_information
        )
        partner = (
            session.conversation_context.source_country
            or session.conversation_context.target_market
            or "the partner country"
        )
        is_bg = _is_bulgarian(session.language)
        try:
            hs_code = self._get_origin_hs_code(session)
        except ValueError:
            hs_code = "unknown"

        if is_bg:
            explanation = (
                f"Преференциален произход не може да бъде подкрепен с наличната "
                f"информация за {partner}. Липсват доказателства: {missing_text}. "
                "За целите на митническата стойност третирайте позицията като "
                "непреференциална, освен ако по-късно не бъде представено и "
                "прегледано валидно доказателство."
            )
            warnings = [
                "Преференциална претенция не е подкрепена без липсващите доказателства за произход.",
                "За митническата стойност използвайте MFN/непреференциално третиране, освен ако доказателството не бъде представено по-късно.",
            ]
        else:
            explanation = (
                "Preferential origin cannot be supported from the information "
                f"currently available for {partner}. Missing evidence: {missing_text}. "
                "Use MFN/non-preferential treatment for valuation unless valid "
                "evidence is later supplied and reviewed."
            )
            warnings = [
                "Preference claim is unsupported without the missing origin evidence.",
                "Use MFN/non-preferential treatment for valuation unless evidence is later supplied.",
            ]
        session.origin = OriginResult(
            hs_code=hs_code,
            agreement=session.conversation_context.trade_agreement
            or "Applicable preferential agreement",
            status="likely_does_not_qualify",
            confidence=ConfidenceLevel.LOW,
            explanation=explanation,
            missing_information=missing_information,
            warnings=warnings,
            evidence=OriginEvidenceBundle(
                missing_evidence=missing_information,
                review_required=True,
            ),
            advisory_origin_status="does_not_qualify",
            filing_readiness="blocked",
            preference_eligible=False,
            finality="requires_review",
            blocking_reasons=missing_information,
            required_evidence=missing_information,
            legal_basis=["preferential_origin_evidence_incomplete"],
            correlation_id=session.session_id,
        )
        session.origin_substage = OriginSubStage.DETERMINE

        if is_bg:
            message = (
                f"{explanation}\n\n"
                "Пристъпваме към оценка на митническата стойност с "
                "непреференциално третиране и без допускане за преференциална ставка."
            )
        else:
            message = (
                f"{explanation}\n\n"
                "Proceeding to customs valuation using a non-preferential treatment assumption. "
                "Duty calculations should not assume preferential rates."
            )
        return self._transition_to_valuation(session, message)

    def _missing_information_for_substage(
        self,
        substage: OriginSubStage,
    ) -> list[str]:
        """Return reviewer-facing missing origin evidence for the substage."""
        if substage == OriginSubStage.ASK_PROOF:
            return ["valid proof of origin"]
        if substage == OriginSubStage.ASK_DIRECT_TRANSPORT:
            return ["direct transport or non-manipulation evidence"]
        if substage == OriginSubStage.ASK_MANUFACTURING:
            return ["manufacturing operations"]
        if substage == OriginSubStage.ASK_INPUT_HS_CODES:
            return ["HS codes of non-originating input materials"]
        return [
            "bill of materials with component origin and value breakdown",
            "HS codes of non-originating input materials",
        ]

    def _origin_missing_information_label(
        self,
        item: str,
        language: str | None,
    ) -> str:
        """Return a localized missing-origin evidence label.

        Args:
            item: Canonical missing evidence description.
            language: Session language code.

        Returns:
            Human-readable label in the session language.

        Raises:
            None.
        """

        if not _is_bulgarian(language):
            return item
        labels = {
            "valid proof of origin": "валидно доказателство за произход",
            "direct transport or non-manipulation evidence": "доказателство за директен транспорт или неманипулация",
            "manufacturing operations": "описание на производствените операции",
            "HS codes of non-originating input materials": "HS кодове на непроизхождащите материали",
            "bill of materials with component origin and value breakdown": (
                "BOM/списък на материалите с произход и стойност на компонентите"
            ),
        }
        return labels.get(item, item)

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
        cleaned = re.sub(
            r"^(?:from|to|от|към|за)\s+",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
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

        request = OriginCanonicalFacts(
            trade_direction=ctx.trade_direction or "import",
            hs_code=hs_code,
            partner_country=ctx.source_country or ctx.target_market or "",
            agreement_slug=ctx.trade_agreement,
            proof_of_origin_available=ctx.proof_of_origin_available,
            proof_of_origin_type=ctx.proof_of_origin_type,
            manufacturing_description=ctx.manufacturing_location,
            bom_provided={"bom": ctx.bill_of_materials}
            if ctx.bill_of_materials
            else None,
            input_hs_codes=ctx.input_hs_codes,
            exw_price=ctx.exw_price,
            consult_if_no_proof=ctx.consult_if_no_proof,
            direct_transport=ctx.direct_transport,  # MVP-205
            evidence=ctx.origin_evidence,
            language=session.language,  # ORIG-018: Pass session language
        ).to_request()
        request.origin_decision_channel = "chat_advisory"
        return request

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
                return self._origin_input_response(
                    session,
                    prompt,
                    next_field="proof_of_origin_available",
                )

            case "consult_offered":
                session.origin_substage = OriginSubStage.ASK_CONSULT
                prompt = self._build_consult_question(result, session.language)
                return self._origin_input_response(
                    session,
                    prompt,
                    next_field="consult_if_no_proof",
                )

            case "direct_transport_required":
                session.origin_substage = OriginSubStage.ASK_DIRECT_TRANSPORT
                return self._origin_input_response(
                    session,
                    self._build_direct_transport_question(session, result),
                    next_field="direct_transport",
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

        if result.origin_evidence_pack is not None:
            origin.origin_evidence_pack = result.origin_evidence_pack

        origin.advisory_origin_status = result.advisory_origin_status
        origin.filing_readiness = result.filing_readiness
        origin.filing_blocking_reasons = list(result.filing_blocking_reasons)
        origin.filing_required_evidence = list(result.filing_required_evidence)
        origin.preference_eligible = result.preference_eligible
        origin.finality = result.finality
        origin.blocking_reasons = list(result.blocking_reasons)
        origin.required_evidence = list(result.required_evidence)
        origin.legal_basis = list(result.legal_basis)

        if self._origin_evidence_bundle_has_content(ctx.origin_evidence):
            origin.evidence = ctx.origin_evidence.model_copy(deep=True)

        if ctx.direct_transport is None:
            return

        if origin.evidence is None:
            origin.evidence = OriginEvidenceBundle()

        if origin.evidence.direct_transport is not None:
            return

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

    def _origin_evidence_bundle_has_content(
        self,
        evidence: OriginEvidenceBundle,
    ) -> bool:
        """Return whether an origin evidence bundle carries supplied evidence."""

        return bool(
            evidence.proofs
            or evidence.supplier_declarations
            or evidence.bom_components
            or evidence.manufacturing_notes
            or evidence.direct_transport is not None
            or evidence.missing_evidence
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
            prompt = self._build_direct_transport_question(session, result)
        elif next_field in {
            "statement_on_origin",
            "origin_declaration",
            "proof_or_licence_present",
            "proof_of_origin_type",
        }:
            session.origin_substage = OriginSubStage.ASK_PROOF
            prompt = self._build_origin_evidence_question(
                result,
                session.language,
                next_field,
            )
        elif next_field == "origin_evidence":
            session.origin_substage = OriginSubStage.ASK_BOM
            prompt = self._build_origin_evidence_question(
                result,
                session.language,
                next_field,
            )
        else:
            # Default to BOM if unknown
            session.origin_substage = OriginSubStage.ASK_BOM
            prompt = self._localized_origin_more_info_prompt(result, session.language)

        return self._origin_input_response(
            session,
            prompt,
            next_field=next_field,
        )

    def _build_origin_evidence_question(
        self,
        result: OriginFlowResult,
        language: str | None,
        next_field: str | None,
    ) -> str:
        """Return a localized Origin evidence prompt for the current blocker."""

        agreement = result.agreement or "избраното споразумение"
        if next_field in {"proof_or_licence_present", "proof_of_origin_type"}:
            proofs_str = self._origin_label_list(result.accepted_proofs, language)
            if _is_bulgarian(language):
                return (
                    f"Посочете формалното доказателство за произход за претенцията по {agreement}. "
                    f"Допустимите видове са: {proofs_str}."
                )
            return (
                f"Which formal proof of origin do you have for the claim under {agreement}? "
                f"Accepted proof types include: {proofs_str}."
            )

        if not _is_bulgarian(language):
            return result.next_question or (
                "Provide the missing origin evidence before claiming preferential treatment."
            )

        if next_field in {"statement_on_origin", "origin_declaration"}:
            return (
                f"Предоставете валидно {_ORIGIN_LABELS_BG.get(next_field, 'доказателство за произход')} "
                f"за стоките, преди да претендирате преференциално третиране по {agreement}."
            )
        return (
            f"Предоставете липсващото доказателство за произход, преди да претендирате "
            f"преференциално третиране по {agreement}."
        )

    def _localized_origin_more_info_prompt(
        self,
        result: OriginFlowResult,
        language: str | None,
    ) -> str:
        """Return a localized fallback for unknown Origin input blockers."""

        if not _is_bulgarian(language):
            return result.next_question or "Please provide additional information."
        if result.next_question and not _looks_like_english_question(result.next_question):
            return result.next_question
        return "Предоставете липсващата информация за произход, за да продължим оценката."

    def _origin_input_response(
        self,
        session: SessionState,
        prompt: str,
        *,
        next_field: str | None,
    ) -> AssistantResponse:
        """Return an Origin input prompt with same-field loop protection."""

        prompt = self._with_initial_origin_answer_guidance(
            next_field,
            prompt,
            session.language,
        )
        ctx = session.conversation_context
        if next_field:
            if (
                ctx.origin_last_prompt_field == next_field
                and ctx.origin_last_prompt_text == prompt
            ):
                ctx.origin_repeat_count += 1
            else:
                ctx.origin_last_prompt_field = next_field
                ctx.origin_last_prompt_text = prompt
                ctx.origin_repeat_count = 0

        if ctx.origin_repeat_count == 1:
            prompt = self._clarify_repeated_origin_prompt(
                next_field,
                prompt,
                session.language,
            )
        elif ctx.origin_repeat_count >= 2:
            return self._complete_without_more_origin_info(
                session,
                session.origin_substage or OriginSubStage.ASK_BOM,
            )

        return AssistantResponse(
            stage=SessionStage.ORIGIN,
            message="",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=prompt,
            pending_question_summary=self._origin_pending_question_summary(
                next_field,
                session.language,
            ),
            suggested_actions=self._origin_prompt_suggested_actions(
                session,
                next_field,
            ),
            origin_assumptions=self._origin_assumption_lines(session),
        )

    def _origin_prompt_suggested_actions(
        self,
        session: SessionState,
        next_field: str | None,
    ) -> list[SuggestedAction]:
        """Return quick replies for Origin prompts where shortcuts reduce friction."""

        if next_field == "proof_of_origin_available":
            return self._origin_proof_availability_actions(session)
        if next_field == "consult_if_no_proof":
            return self._origin_consult_actions(session)
        if next_field == "direct_transport":
            return self._origin_direct_transport_actions(session)
        if next_field == "direct_transport_or_non_manipulation":
            return self._origin_non_manipulation_evidence_actions(session)
        if next_field in {
            "origin_evidence",
            "statement_on_origin",
            "origin_declaration",
            "proof_or_licence_present",
            "manufacturing_description",
            "bom_provided",
            "input_hs_codes",
        }:
            return self._origin_no_more_info_actions(session)
        return []

    def _origin_pending_question_summary(
        self,
        next_field: str | None,
        language: str | None,
    ) -> str | None:
        """Return concise right-panel copy for pending Origin prompts."""

        if language == "bg":
            summaries = {
                "partner_country": "Посочете държавата партньор.",
                "manufacturing_description": "Опишете производствените операции.",
                "bom_provided": "Предоставете BOM и произход на компонентите.",
                "input_hs_codes": "Посочете HS кодове на непроизходящите материали.",
                "proof_of_origin_available": "Потвърдете наличното доказателство за произход.",
                "proof_of_origin_type": "Посочете вида доказателство за произход.",
                "proof_or_licence_present": "Посочете формалното доказателство за произход.",
                "statement_on_origin": "Предоставете изявление за произход.",
                "origin_declaration": "Предоставете декларация за произход.",
                "consult_if_no_proof": "Потвърдете дали да се търсят алтернативи.",
                "direct_transport": "Потвърдете директен транспорт или неманипулация.",
                "direct_transport_or_non_manipulation": (
                    "Потвърдете доказателство за неманипулация при транзит."
                ),
                "origin_evidence": "Предоставете липсващото доказателство за произход.",
            }
        else:
            summaries = {
                "partner_country": "Provide the partner country.",
                "manufacturing_description": "Describe the manufacturing operations.",
                "bom_provided": "Provide BOM and component origin details.",
                "input_hs_codes": "Provide HS codes for non-originating inputs.",
                "proof_of_origin_available": "Confirm proof of origin availability.",
                "proof_of_origin_type": "Confirm the proof of origin type.",
                "proof_or_licence_present": "Confirm the formal proof of origin basis.",
                "statement_on_origin": "Provide the statement on origin.",
                "origin_declaration": "Provide the origin declaration.",
                "consult_if_no_proof": "Confirm whether to explore alternatives.",
                "direct_transport": "Confirm direct transport or non-manipulation.",
                "direct_transport_or_non_manipulation": (
                    "Confirm non-manipulation evidence for the transit route."
                ),
                "origin_evidence": "Provide the missing origin evidence.",
            }
        return summaries.get(next_field or "")

    def _clarify_repeated_origin_prompt(
        self,
        next_field: str | None,
        prompt: str,
        language: str | None,
    ) -> str:
        """Return a clearer prompt when the same origin field repeats."""

        if next_field in {"direct_transport", "direct_transport_or_non_manipulation"}:
            if language == "bg":
                return (
                    f"{prompt}\n\n"
                    "Все още трябва да потвърдим дали транспортът е директен или "
                    "има доказателство за неманипулация."
                )
            return (
                f"{prompt}\n\n"
                "I still need to know whether the shipment was direct or supported "
                "by non-manipulation evidence."
            )
        if next_field == "proof_of_origin_available":
            if language == "bg":
                return (
                    f"{prompt}\n\n"
                    "Все още трябва да знам дали има валидно доказателство за "
                    "произход, или можете да качите документа."
                )
            return (
                f"{prompt}\n\n"
                "I still need to know whether a valid proof of origin is available, "
                "or you can upload the proof document."
            )
        if next_field in {
            "origin_evidence",
            "statement_on_origin",
            "origin_declaration",
            "proof_or_licence_present",
        }:
            if language == "bg":
                return (
                    f"{prompt}\n\n"
                    "Все още ми трябва един релевантен документ за произход или ясно "
                    "потвърждение, че няма повече доказателства за произход."
                )
            return (
                f"{prompt}\n\n"
                "I still need one relevant origin evidence document or a clear note "
                "that no more origin evidence is available."
            )
        if language == "bg":
            return (
                f"{prompt}\n\n"
                "Ако тази информация не е налична, кажете, че няма повече доказателства "
                "за произход и временно ще маркирам преференцията като неподкрепена."
            )
        return (
            f"{prompt}\n\n"
            "If this information is not available, say that no more origin evidence "
            "is available and I will mark preference as unsupported for now."
        )

    def _with_initial_origin_answer_guidance(
        self,
        next_field: str | None,
        prompt: str,
        language: str | None,
    ) -> str:
        """Return natural Origin prompt text without in-message command syntax."""

        prompt = self._strip_origin_answer_format_guidance(prompt)
        normalized_prompt = self._normalize_origin_intent(prompt)
        if next_field in {"direct_transport", "direct_transport_or_non_manipulation"}:
            return prompt
        if next_field == "proof_of_origin_available":
            return prompt
        if next_field in {
            "origin_evidence",
            "statement_on_origin",
            "origin_declaration",
            "proof_or_licence_present",
        }:
            if "supplier declaration" in normalized_prompt and "transport" in normalized_prompt:
                return prompt
            if language == "bg":
                return (
                    f"{prompt}\n\n"
                    "Можете да качите доказателство за произход, декларация от доставчик, "
                    "BOM/списък на материалите, производствена декларация или "
                    "транспортен/неманипулационен документ, или да кажете, че няма "
                    "повече доказателства за произход."
                )
            return (
                f"{prompt}\n\n"
                "You can upload the proof, supplier declaration, BOM, production statement, "
                "or transport/non-manipulation document, or say that no more origin evidence "
                "is available."
            )
        return prompt

    def _strip_origin_answer_format_guidance(self, prompt: str) -> str:
        """Remove legacy in-text answer instructions from Origin prompts."""

        text = prompt.strip()
        patterns = (
            r"\n\nPlease answer with one of:.*?customs-control certificate\.\s*$",
            r"\n\nМоля, отговорете с едно от следните:.*?митнически контрол\.\s*$",
            r"\n\nPlease answer \*\*yes\*\*.*?proof document for extraction\.\s*$",
            r"\n\nМоля, отговорете \*\*да\*\*.*?доказателство за извличане\.\s*$",
        )
        for pattern in patterns:
            text = re.sub(pattern, "", text, flags=re.IGNORECASE | re.DOTALL)
        text = re.sub(r"\s*\((?:yes/no|да/не)\)", "", text, flags=re.IGNORECASE)
        return text.strip()

    def _reset_origin_prompt_loop(self, ctx) -> None:
        """Clear same-field Origin prompt loop tracking after state changes."""

        ctx.origin_last_prompt_field = None
        ctx.origin_last_prompt_text = None
        ctx.origin_repeat_count = 0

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

    def _origin_label(self, value: object, language: str | None) -> str:
        """Return a user-facing Origin label instead of backend enum text."""

        text = str(value or "").strip()
        if not text:
            return ""
        normalized = text.casefold().replace(" ", "_").replace("-", "_").replace(".", "")
        labels = _ORIGIN_LABELS_BG if language == "bg" else _ORIGIN_LABELS_EN
        if normalized in labels:
            return labels[normalized]
        if "_" not in text:
            return text
        return " ".join(part.capitalize() for part in text.split("_") if part)

    def _origin_label_list(self, values: list[str], language: str | None) -> str:
        """Format Origin labels for a short conversational list."""

        labels = [self._origin_label(value, language) for value in values if value]
        labels = [label for label in labels if label]
        if not labels:
            return "proof of origin" if language != "bg" else "доказателство за произход"
        if len(labels) == 1:
            return labels[0]
        conjunction = " или " if language == "bg" else " or "
        return f"{', '.join(labels[:-1])}{conjunction}{labels[-1]}"

    def _build_proof_question(self, result: OriginFlowResult, language: str) -> str:
        """Build question asking about proof of origin availability."""
        proofs_str = self._origin_label_list(result.accepted_proofs, language)
        agreement = result.agreement or "the relevant agreement"

        if language == "bg":
            return (
                f"Открих **{agreement}** за този маршрут.\n\n"
                f"**Разполагате ли с {proofs_str}?**"
            )
        return (
            f"I've identified **{agreement}** for this route.\n\n"
            f"**Do you have {proofs_str} available?**"
        )

    def _build_consult_question(self, result: OriginFlowResult, language: str) -> str:
        """Build question asking if user wants to consult when no proof available."""
        if language == "bg":
            return "Няма налично доказателство за произход. Стандартните (МНО) ставки ще се прилагат, освен ако не може да се намери алтернативна възможност.\n\n**Бихте ли искали да проучим опции (напр. задна дата доказателство, декларация от доставчик)?**"
        return "No proof of origin is available. Standard (MFN) rates will apply unless an alternative arrangement can be found.\n\n**Would you like to explore options (e.g., retrospective proof, supplier declaration)?**"

    def _build_direct_transport_question(
        self,
        session: SessionState,
        result: OriginFlowResult,
    ) -> str:
        """Build a localized direct-transport question.

        Args:
            session: Current session state with language and route context.
            result: Origin flow result that may carry an engine-generated prompt.

        Returns:
            Localized direct-transport prompt for the chat UI.

        Raises:
            None.
        """

        partner = (
            session.conversation_context.source_country
            or session.conversation_context.target_market
            or (
                "държавата партньор"
                if session.language == "bg"
                else "the partner country"
            )
        )
        if (
            result.next_field == "direct_transport_or_non_manipulation"
            or session.conversation_context.direct_transport is False
        ):
            if session.language == "bg":
                examples = "\n".join(
                    f"- {example}" for example in _NON_MANIPULATION_EVIDENCE_EXAMPLES_BG
                )
                return (
                    f"Потвърдихме, че маршрутът от {partner} е през транзит. "
                    "Разполагате ли с доказателство за неманипулация или друго "
                    "доказателство, че стоките са останали под митнически контрол "
                    "и не са били променяни по време на транзита?\n\n"
                    f"Примери за подходящи доказателства:\n{examples}\n\n"
                    "Ако разполагате с такива документи, може да ги качите или да ги изброите. "
                    "Ако ги имате, но не можете да ги намерите сега, кажете това изрично и ще "
                    "маркирам оценката като вероятно подкрепена, но непроверена от системата."
                )
            examples = "\n".join(
                f"- {example}" for example in _NON_MANIPULATION_EVIDENCE_EXAMPLES_EN
            )
            return (
                f"We confirmed the route from {partner} went through transit. "
                "Do you have non-manipulation evidence showing that the goods remained "
                "under customs control and were not altered during transit?\n\n"
                f"Examples of suitable evidence:\n{examples}\n\n"
                "If you have those documents, upload them or list them. If you have them "
                "but cannot find them now, say so and I will mark the assessment as likely "
                "supported but not verified by the system."
            )
        if session.language == "bg":
            return (
                f"Пътуваха ли стоките директно от {partner} до ЕС? "
                "Директният транспорт или транзитът без въвеждане в свободно "
                "обращение е необходим за прилагане на преференциален произход."
            )
        return (
            result.next_question
            or f"Did the goods travel directly from {partner} to the EU? Direct transport "
            "or transit under customs control is required for preferential origin to apply."
        )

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
        explanation = self._localized_origin_complete_explanation(session, result)
        transport_claim_note = self._unuploaded_transport_claim_note(session)

        if language == "bg":
            if result.status == "preferential":
                heading = (
                    "**Вероятно отговаря за преференциален произход**"
                    if transport_claim_note
                    else "**Преференциален произход потвърден**"
                )
                return f"{heading} спрямо {agreement}.\n\n{explanation}{transport_claim_note}"
            elif result.status == "non_preferential":
                return f"**Без преференциален произход** спрямо {agreement}.\n\n{explanation}"
            elif result.status == "conditions_not_met":
                return f"**Условията не са изпълнени** спрямо {agreement}.\n\n{explanation}"
            elif result.status == "conditions_met_need_proof":
                return f"**Условията са изпълнени**, но се изисква доказателство за произход спрямо {agreement}.\n\n{explanation}"
            else:
                return f"Резултат от определяне на произход: {explanation}"
        else:
            if result.status == "preferential":
                heading = (
                    "**Likely qualifies for preferential origin**"
                    if transport_claim_note
                    else "**Preferential origin confirmed**"
                )
                return f"{heading} under {agreement}.\n\n{explanation}{transport_claim_note}"
            elif result.status == "non_preferential":
                return f"**No preferential origin** under {agreement}.\n\n{explanation}"
            elif result.status == "conditions_not_met":
                return f"**Conditions not met** under {agreement}.\n\n{explanation}"
            elif result.status == "conditions_met_need_proof":
                return f"**Conditions met**, but proof of origin required under {agreement}.\n\n{explanation}"
            else:
                return f"Origin determination result: {explanation}"

    def _localized_origin_complete_explanation(
        self,
        session: SessionState,
        result: OriginFlowResult,
    ) -> str:
        """Return final Origin explanation in the current chat language."""

        explanation = str(result.explanation or "").strip()
        if session.language != "bg":
            return explanation
        if explanation and re.search(r"[\u0400-\u04FF]", explanation):
            return explanation

        agreement = result.agreement or "избраното споразумение"
        country = (
            session.conversation_context.source_country
            or session.conversation_context.target_market
            or "държавата партньор"
        )
        if result.status in {"preferential", "conditions_met_need_proof"}:
            if session.conversation_context.direct_transport is False:
                transport_text = (
                    "има заявено доказателство за неманипулация/митнически контрол "
                    "за транзитния маршрут"
                )
            else:
                transport_text = f"са транспортирани директно от {country}"
            return (
                f"Налично е доказателство за произход по {agreement} и стоките "
                f"{transport_text}. Преференциалното тарифно "
                "третиране е приложимо, ако изявлението или декларацията за произход "
                "е валидна, идентификаторът на износителя е валиден, когато се изисква, "
                "и записите за произход се съхраняват."
            )
        if result.status in {"non_preferential", "conditions_not_met"}:
            return (
                "Наличната информация не е достатъчна за потвърден преференциален "
                "произход. Добавете липсващите документи или третирайте стоките като "
                "непреференциални до експертна проверка."
            )
        return explanation or "Оценката за произход е приключена."

    def _unuploaded_transport_claim_note(self, session: SessionState) -> str:
        """Return a localized caveat for user-claimed but unuploaded transit proof."""

        evidence = session.conversation_context.origin_evidence.direct_transport
        if evidence is None:
            return ""
        text = " ".join(
            value
            for value in (
                evidence.document_reference,
                evidence.notes,
            )
            if value
        ).casefold()
        if "not uploaded" not in text and "not uploaded or scanned" not in text:
            return ""
        if session.language == "bg":
            return (
                "\n\nБележка: потребителят заяви, че разполага с доказателство за "
                "неманипулация/митнически контрол, но документът не е качен или "
                "прочетен от системата. Запазете оценката като условна до преглед "
                "на документа."
            )
        return (
            "\n\nNote: the user stated that non-manipulation/customs-control evidence "
            "exists, but the document was not uploaded or read by the system. Keep this "
            "assessment conditional until the document is reviewed."
        )

    def _origin_completion_actions(self, session: SessionState) -> list[SuggestedAction]:
        """Return next-step quick replies after a terminal Origin consultation."""

        qualifies = False
        if session.origin is not None:
            status = str(session.origin.status or "").casefold()
            qualifies = status == "likely_qualifies" or session.origin.preference_eligible is True

        if session.language == "bg":
            if qualifies:
                primary = SuggestedAction(
                    id="continue_to_valuation",
                    label="Продължи към митническа стойност",
                    target_tab="valuation",
                    message="Изчисли митническа стойност",
                )
            else:
                primary = SuggestedAction(
                    id="try_another_upload",
                    label="Добави документи",
                    target_tab="origin",
                    message="Качете друг документ",
                )
            return [
                primary,
                SuggestedAction(
                    id="start_new_session",
                    label="Нова сесия",
                    target_tab="classification",
                    message="Започни нова сесия",
                ),
            ]

        if qualifies:
            primary = SuggestedAction(
                id="continue_to_valuation",
                label="Continue with customs value",
                target_tab="valuation",
                message="Calculate customs value",
            )
        else:
            primary = SuggestedAction(
                id="try_another_upload",
                label="Add documents",
                target_tab="origin",
                message="Try another upload",
            )
        return [
            primary,
            SuggestedAction(
                id="start_new_session",
                label="New session",
                target_tab="classification",
                message="Start a new session",
            ),
        ]

    def _transition_to_valuation(
        self, session: SessionState, prefix_msg: str = ""
    ) -> AssistantResponse:
        """Transition to valuation stage."""
        session.stage = SessionStage.VALUATION
        session.valuation_substage = ValuationSubStage.ASK_VALUE

        prompt = ConversationHandler._valuation_value_prompt(session.language)

        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=prefix_msg,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=prompt,
            has_new_result=True,
            suggested_actions=self._origin_completion_actions(session)
            if prefix_msg and session.origin is not None
            else [],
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
        fact_delta: ClassificationFactDelta | None,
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
            classification_fact_delta=fact_delta,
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

        identity = self._strip_superseded_fact_terms(previous.description)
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

    def _strip_superseded_fact_terms(self, description: str) -> str:
        """Remove generic fact modifiers that a correction may supersede."""

        cleaned = description
        patterns = (
            r"\bnot\s+(?:empty|blank|unrecorded|new|used)\b",
            r"\b(?:pre-recorded|pre recorded|prerecorded|recorded with music|recorded|unrecorded|blank|empty)\b",
            r"\b(?:new|unused|used|second-hand|second hand)\b",
            r"\b(?:празни|празна|празно|незаписани|незаписана|записани|записана|записано)\b",
            r"\b(?:нов|нова|ново|нови|употребяван|употребявана|употребявано|употребявани)\b",
            r"\bвтора\s+употреба\b",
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

        is_bg = normalize_language_code(session.language) == "bg"
        classification = session.classification
        alternatives = classification.alternatives if classification else []
        candidates = ""
        if alternatives:
            candidate_lines = [
                f"- {alt.code}: {alt.description}" for alt in alternatives[:3]
            ]
            heading = (
                "Кандидатни алтернативи, които мога да сравня:"
                if is_bg
                else "Candidate alternatives I can compare:"
            )
            candidates = f"\n\n{heading}\n" + "\n".join(candidate_lines)

        issue = self._classification_consistency_issue(session)
        if issue:
            if is_bg:
                prompt = (
                    "Открих обективно несъответствие в текущата класификация. "
                    f"{issue} Моля, потвърдете коригирания продуктов факт, който да използвам."
                )
            else:
                prompt = (
                    "I found an objective consistency issue in the current classification. "
                    f"{issue} Please confirm the corrected product fact I should use."
                )
        else:
            if is_bg:
                prompt = (
                    "Не мога да променя резултата само въз основа на несъгласие. "
                    "Продуктовите факти сочат текущия резултат; "
                    "Моля, коригирайте един отличителен факт: материал, функция, предназначение, "
                    "размери, техническо състояние или дали носителят е записан/празен."
                )
            else:
                prompt = (
                    "I cannot change the result from disagreement alone. "
                    "The product facts still support the current result. "
                    "Please correct one distinguishing fact: "
                    "material, function, intended use, dimensions, technical state, or whether the media is recorded/blank."
                )

        label = "Класификацията изисква преглед" if is_bg else "Classification Needs Review"
        summary = (
            "Оспорването без нов факт изисква коригиран продуктов факт."
            if is_bg
            else "Disagreement-only challenge needs a corrected product fact."
        )
        outcome = RevisionOutcome(
            intent=intent,
            domain="classification",
            label=label,
            summary=summary,
        )
        session.last_revision_outcome = outcome
        message = f"## {label}\n\n{prompt}{candidates}"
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
        delta = (
            session.latest_classification_fact_delta
            or session.item.classification_fact_delta
        )
        if delta is None or not delta.extracted_fact_phrases:
            return None
        fact_tokens: set[str] = set()
        for phrase in delta.extracted_fact_phrases:
            fact_tokens.update(_classification_fact_tokens(phrase))
        if not fact_tokens:
            return None
        selected_score = _classification_fact_score(
            fact_tokens,
            session.classification.description,
        )
        selected_conflicts = _classification_fact_conflicts(
            fact_tokens,
            session.classification.description,
        )
        alternative_scores = [
            _classification_fact_score(fact_tokens, alternative.description)
            for alternative in session.classification.alternatives
        ]
        better_alternative_exists = bool(alternative_scores) and max(alternative_scores) > selected_score
        if selected_conflicts or (selected_score == 0 and better_alternative_exists):
            if normalize_language_code(session.language) == "bg":
                return (
                    "Последните продуктови факти не съвпадат добре с избраното "
                    "описание, а има алтернативен кандидат с по-добро съвпадение."
                )
            return (
                "The latest product facts do not match the selected description well, "
                "and an alternative candidate matches them better."
            )
        return None

    def _classification_revision_summary(
        self,
        intent: RevisionIntent,
        previous_result: ClassificationResult | None,
        result: ClassificationResult,
        invalidated: list[RevisionDomain],
        language: str | None = None,
    ) -> tuple[str, RevisionOutcome]:
        """Build user copy and outcome metadata for a classification revision."""

        is_bg = normalize_language_code(language) == "bg"
        previous_code = previous_result.taric_code_formatted if previous_result else None
        result_changed = previous_result is None or previous_result.taric_code != result.taric_code
        if is_bg:
            changed_text = ", ".join(
                _localized_revision_field(field, language)
                for field in (intent.corrected_fields or ["product_facts"])
            )
            invalidated_text = (
                f" Изчистих и остарелите резултати за {_localized_revision_domains(invalidated, language)}."
                if invalidated
                else ""
            )
            if previous_code and result_changed:
                summary = (
                    f"Промених {changed_text} и преизчислих класификацията "
                    f"от {previous_code} към {result.taric_code_formatted}.{invalidated_text}"
                )
            else:
                summary = f"Промених {changed_text} и преизчислих класификацията.{invalidated_text}"
            label = "Преразгледана класификация"
        else:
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
            label = "Classification Revised"
        outcome = RevisionOutcome(
            intent=intent,
            domain="classification",
            changed_fields=intent.corrected_fields or ["product_facts"],
            invalidated_domains=invalidated,
            result_changed=result_changed,
            recalculated=True,
            label=label,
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
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.intent_resolver_failed",
                content=session.session_id,
                error=exc,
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
            deterministic = self._attach_classification_fact_delta(
                session,
                message,
                deterministic,
            )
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
        intent = self._attach_classification_fact_delta(session, message, intent)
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

    def _attach_classification_fact_delta(
        self,
        session: SessionState,
        message: str,
        intent: ClassificationTurnIntent,
    ) -> ClassificationTurnIntent:
        """Attach a typed fact delta to mutating post-classification turns."""

        if intent.fact_delta is not None:
            return intent
        if intent.turn_type == "factual_correction":
            delta = _classification_fact_delta_for_turn(
                message,
                session.language,
                "corrective",
                max(intent.confidence, 0.85),
            )
            return intent.model_copy(update={"fact_delta": delta})
        if intent.turn_type == "product_information" and session.classification is not None:
            delta = _classification_fact_delta_for_turn(
                message,
                session.language,
                "additive",
                min(max(intent.confidence, 0.65), 0.9),
            )
            return intent.model_copy(update={"fact_delta": delta})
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
                "fact_delta_hash": intent.fact_delta.raw_message_hash if intent.fact_delta else "",
                "fact_delta_phrase_count": (
                    len(intent.fact_delta.extracted_fact_phrases) if intent.fact_delta else 0
                ),
                "fact_delta_change_type": intent.fact_delta.change_type if intent.fact_delta else "",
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
                SuggestedAction(
                    id="explain_code_choice",
                    label="Защо този код?",
                    target_tab="classification",
                    message="Защо избра този код?",
                ),
                SuggestedAction(
                    id="check_origin",
                    label="Провери произход",
                    target_tab="origin",
                    message="Провери преференциален произход",
                ),
                SuggestedAction(
                    id="calculate_valuation",
                    label="Изчисли стойност",
                    target_tab="valuation",
                    message="Изчисли митническа стойност",
                ),
                SuggestedAction(
                    id="add_product_detail",
                    label="Добави детайл",
                    target_tab="classification",
                    message="Искам да добавя детайл за продукта: ",
                ),
            ]
        return [
            SuggestedAction(
                id="explain_code_choice",
                label="Why this code?",
                target_tab="classification",
                message="Why did you choose this code?",
            ),
            SuggestedAction(
                id="check_origin",
                label="Check origin",
                target_tab="origin",
                message="Check preferential origin",
            ),
            SuggestedAction(
                id="calculate_valuation",
                label="Calculate value",
                target_tab="valuation",
                message="Calculate customs value",
            ),
            SuggestedAction(
                id="add_product_detail",
                label="Add detail",
                target_tab="classification",
                message="I want to add a product detail: ",
            ),
        ]

    def _is_origin_start_action(self, message: str) -> bool:
        """Return whether a chat action is starting a fresh Origin intake."""

        normalized = re.sub(
            r"\s+",
            " ",
            re.sub(r"[^\w\s.]", " ", message.casefold()).replace("_", " "),
        ).strip()
        exact_phrases = {
            "check preferential origin",
            "check origin",
            "check the origin",
            "start fresh origin",
            "i want to check preferential origin",
            "check preferential origin for a new product",
            "провери преференциален произход",
            "провери произхода",
            "започни нов произход",
        }
        if normalized in exact_phrases:
            return True

        taric_patterns = (
            r"^check preferential origin for taric code \d{4}(?:[.\s]?\d{2}){1,3}$",
            r"^check origin for taric code \d{4}(?:[.\s]?\d{2}){1,3}$",
            r"^провери преференциален произход за тарик код \d{4}(?:[.\s]?\d{2}){1,3}$",
            r"^провери произход за тарик код \d{4}(?:[.\s]?\d{2}){1,3}$",
        )
        return any(re.match(pattern, normalized) for pattern in taric_patterns)

    def _reset_origin_intake_state(self, session: SessionState) -> None:
        """Clear stale Origin answers before asking the first intake question."""

        ctx = session.conversation_context
        trade_direction = ctx.trade_direction
        ctx.target_market = None
        ctx.source_country = None
        ctx.trade_agreement = None
        ctx.manufacturing_location = None
        ctx.bill_of_materials = None
        ctx.manufacturing_operations = None
        ctx.proof_of_origin_available = None
        ctx.proof_of_origin_type = None
        ctx.consult_if_no_proof = None
        ctx.direct_transport = None
        ctx.origin_evidence = OriginEvidenceBundle()
        ctx.input_hs_codes = None
        ctx.exw_price = None
        ctx.origin_last_prompt_field = None
        ctx.origin_last_prompt_text = None
        ctx.origin_repeat_count = 0
        ctx.trade_direction = trade_direction
        session.origin = None
        session.pending_origin_evidence = None
        session.origin_substage = OriginSubStage.ASK_TARGET_MARKET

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
                normalized_code = _normalize_classification_code(code)
                requested_prefix = (
                    f"Requested code {normalized_code} matched "
                    f"nomenclature node {context.code}: "
                    if normalized_code and normalized_code != context.code
                    else f"Compared code {context.code}: "
                )
                evidence.append(
                    f"{requested_prefix}{context.description} "
                    f"(level {context.level}, declarable={context.declarable})."
                )
                for note in repo.get_explanatory_notes(code)[:2]:
                    excerpt = note.text[:300]
                    evidence.append(
                        f"Note for {note.code_start}: {excerpt} "
                        f"[{note.citation_anchor}]"
                    )
                if normalized_code and len(normalized_code) < 10:
                    children = repo.get_nomenclature_children(normalized_code, limit=8)
                    if children:
                        evidence.append(f"Child codes under {normalized_code}:")
                        evidence.extend(
                            f"- {child.code}: {child.description} "
                            f"(level {child.level}, declarable={child.declarable})."
                            for child in children
                        )
                    else:
                        evidence.append(
                            f"No child codes under {normalized_code} were found "
                            "in the local content bundle."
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
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.followup_composer_failed",
                content=session.session_id,
                error=exc,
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
        referenced_codes: list[str] | None = None,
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
        for code in referenced_codes or []:
            allowed_codes.add(_normalize_classification_code(code))
        return evidence, {code for code in allowed_codes if code}

    def _validate_classification_followup_answer(
        self,
        session: SessionState,
        draft: str,
        lookup_evidence: list[str],
        referenced_codes: list[str] | None = None,
    ) -> tuple[str, int]:
        """Strip unsupported codes, rates, and legal references from a draft."""

        evidence, allowed_codes = self._allowed_classification_claim_text(
            session,
            lookup_evidence,
            referenced_codes,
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
        answer = self._repair_unsupported_claim_replacement_context(
            answer,
            replacement,
            session.language,
        )
        return answer.strip(), stripped

    def _repair_unsupported_claim_replacement_context(
        self,
        answer: str,
        replacement: str,
        language: str | None,
    ) -> str:
        """Replace awkward code grammar left after unsupported-code stripping."""

        evidence_sentence = localized_message(
            "classification.unsupported_claim_sentence",
            language,
        )
        escaped = re.escape(replacement)
        quote = r"[`'\"“”„]*"
        if normalize_language_code(language) == "bg":
            patterns = (
                rf"\bКодът\s+{quote}{escaped}{quote}\s+не\s+е\s+приложим"
                rf"[^.?!\n]*(?:[.?!]|$)",
                rf"\bКодът\s+{quote}{escaped}{quote}[^.?!\n]*(?:[.?!]|$)",
            )
        else:
            patterns = (
                rf"\b(?:The\s+)?code\s+{quote}{escaped}{quote}[^.?!\n]*(?:[.?!]|$)",
            )
        repaired = answer
        for pattern in patterns:
            repaired = re.sub(
                pattern,
                evidence_sentence,
                repaired,
                flags=re.IGNORECASE,
            )
        return re.sub(
            rf"(?:{re.escape(evidence_sentence)}\s*)+",
            f"{evidence_sentence} ",
            repaired,
        )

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
            referenced_codes=turn_intent.referenced_codes,
        )
        if stripped:
            log_safe_event(
                logger,
                logging.WARNING,
                "classification.followup_claims_stripped",
                content=session.session_id,
                metrics={"stripped_claims": stripped},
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
                classification_fact_delta=turn_intent.fact_delta,
            )
        elif classification_revision:
            invalidated_domains = self._invalidate_after_classification_revision(session)
            session.item = self._replace_classification_item(
                session,
                message,
                image_base64,
                intent,
                turn_intent.fact_delta,
            )
            session.classification = None
            session.ecj_rulings = []
        else:
            session.item.description += f" {message}"
            session.item.language = session.language
            session.item.classification_fact_delta = turn_intent.fact_delta

        if turn_intent.fact_delta is not None:
            session.latest_classification_fact_delta = turn_intent.fact_delta

        if session.conversation_context.source_country:
            session.item.country_of_origin = session.conversation_context.source_country

        try:
            result = await self.classifier.classify(session.item)
        except Exception as exc:
            log_safe_event(
                logger,
                logging.ERROR,
                "classification.provider_failed",
                content=session.session_id,
                error=exc,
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
        if turn_intent.fact_delta is not None:
            result.debug_metadata["classification_fact_delta"] = (
                _classification_fact_delta_metadata(turn_intent.fact_delta)
            )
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
            clarification_question = _ensure_question_language(
                result.clarification_question,
                session.language,
                localized_message(
                    "classification.clarification_default",
                    session.language,
                ),
            )
            result.clarification_question = clarification_question
            return AssistantResponse(
                stage=SessionStage.CLASSIFICATION,
                message=clarification_question,
                needs_input=True,
                input_prompt=clarification_question,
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
            language=session.language,
        )
        if classification_revision:
            summary, outcome = self._classification_revision_summary(
                intent,
                previous_result,
                result,
                invalidated_domains,
                session.language,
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

        is_fresh_intent = self._is_origin_start_action(message)

        # Explicit action chips start Origin intake from the beginning instead
        # of treating the chip label as an answer to an old Origin question.
        if is_fresh_intent:
            self._reset_origin_intake_state(session)
            taric_match = re.search(
                r"\b(?P<code>\d{4}(?:[.\s]?\d{2}){1,3})\b",
                message,
            )
            taric_code = taric_match.group("code") if taric_match else ""
            if session.language == "bg":
                taric_ack = (
                    f"Ще използвам ТАРИК код {taric_code} за тази оценка на произхода.\n\n"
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

        if self._parse_valuation_confirmation(msg) is True:
            val_input.relationship_justified = True
            if normalize_language_code(session.language) == "bg":
                val_input.warnings.append(
                    "Потребителят потвърди наличие на валидно изследване за трансферно ценообразуване. "
                    "Method A (Transaction Value) може да продължи."
                )
            else:
                val_input.warnings.append(
                    "User confirmed possession of a valid transfer pricing study. "
                    "Method A (Transaction Value) may proceed."
                )
        else:
            val_input.relationship_justified = False
            if normalize_language_code(session.language) == "bg":
                val_input.warnings.append(
                    "Потребителят няма валидно изследване за трансферно ценообразуване. "
                    "Transaction Value (Method A) не е приложим съгласно Art. 70(3)(d)."
                )
            else:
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
        applies = self._parse_valuation_confirmation(msg) is True

        ctx.assists_applies = applies

        if applies:
            import re
            value_match = re.search(r"(\d+(?:\.\d+)?)", message.replace(",", ""))
            assists_value = Decimal(value_match.group(1)) if value_match else None
            ctx.assists_value = assists_value
        else:
            ctx.assists_value = Decimal("0")

        session.valuation_substage = ValuationSubStage.ASK_ROYALTIES_CHECK
        from customs_assistant.valuation.conditions import royalties_question

        question = royalties_question(session.language)

        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message="",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=question,
        )

    def _handle_royalties_check(
        self, session: SessionState, message: str
    ) -> AssistantResponse:
        """MVP-207: Handle user's response to the royalties question (Art. 71(1)(c))."""
        ctx = session.conversation_context
        msg = message.lower().strip()

        applies = self._parse_valuation_confirmation(msg) is True

        ctx.royalties_applies = applies

        if applies:
            import re
            value_match = re.search(r"(\d+(?:\.\d+)?)", message.replace(",", ""))
            royalties_value = Decimal(value_match.group(1)) if value_match else None
            ctx.royalties_value = royalties_value
        else:
            ctx.royalties_value = Decimal("0")

        session.valuation_substage = ValuationSubStage.ASK_RELATED_PARTY_CHECK
        from customs_assistant.valuation.conditions import related_party_question

        question = related_party_question(session.language)

        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message="",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=question,
        )

    async def _handle_sale_for_export_check(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """Handle confirmation that the transaction is a sale for EU export.

        Args:
            session: Current Valuation chat session.
            message: User reply to the sale-for-export prompt.

        Returns:
            Next Valuation response after storing the confirmation.

        Raises:
            None.
        """

        confirmed = self._parse_valuation_confirmation(message.casefold().strip())
        if confirmed is None:
            prompt = self._sale_for_export_prompt(session.language)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=prompt,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )

        session.conversation_context.sale_for_export_to_eu_confirmed = confirmed
        session.valuation_substage = None
        if not session.item.country_of_origin:
            return self._ask_for_origin(session)
        val_input = self._build_val_input_with_conditions(session)
        return await self._run_valuation_calculation(session, val_input)

    @staticmethod
    def _sale_for_export_prompt(language: str) -> str:
        """Return the Method A sale-for-export confirmation prompt.

        Args:
            language: Current session language.

        Returns:
            Localized yes/no prompt.

        Raises:
            None.
        """

        if normalize_language_code(language) == "bg":
            return (
                "Моля, потвърдете дали сделката е продажба за износ към ЕС. "
                "Отговорете с `Да` или `Не`."
            )
        return (
            "Please confirm whether this transaction is a sale for export to the EU. "
            "Reply `Yes` or `No`."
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

        is_related = self._parse_valuation_confirmation(msg) is True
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
        self._apply_valuation_context_to_input(session, val_input)

        return val_input

    def _apply_valuation_context_to_input(
        self,
        session: SessionState,
        val_input: ValuationInput,
    ) -> None:
        """Apply collected chat valuation facts to a canonical valuation input.

        Args:
            session: Current conversation state.
            val_input: Canonical valuation input to enrich in place.

        Returns:
            None.

        Raises:
            None.
        """

        ctx = session.conversation_context

        if ctx.assists_applies and ctx.assists_value:
            val_input.additions.assists = ctx.assists_value

        if ctx.royalties_applies and ctx.royalties_value:
            val_input.additions.royalties = ctx.royalties_value

        val_input.buyer_seller_related = ctx.related_party or False
        val_input.relationship_justified = ctx.related_party_justified or False

        sale_for_export_confirmed = ctx.sale_for_export_to_eu_confirmed
        if sale_for_export_confirmed is None and ctx.trade_direction == "import":
            sale_for_export_confirmed = True
            ctx.sale_for_export_to_eu_confirmed = True

        if sale_for_export_confirmed is not None:
            facts = val_input.method_a_eligibility or MethodAEligibilityFacts()
            val_input.method_a_eligibility = facts.model_copy(
                update={
                    "sale_for_export_to_eu_confirmed": sale_for_export_confirmed,
                }
            )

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
        is_bg = normalize_language_code(session.language) == "bg"

        if ctx.assists_applies is not None:
            if is_bg:
                note = (
                    f"Безплатно предоставените материали/услуги "
                    f"{'се прилагат' if ctx.assists_applies else 'не се прилагат'} "
                    f"(Art. 71(1)(b)(ii))."
                )
            else:
                note = (
                    f"Assists {'apply' if ctx.assists_applies else 'do not apply'} "
                    f"(Art. 71(1)(b)(ii))."
                )
            if ctx.assists_value:
                note += (
                    f" Стойност: {ctx.assists_value} EUR."
                    if is_bg
                    else f" Value: {ctx.assists_value} EUR."
                )
            conditions.append(ValuationCondition(
                condition_type="assists",
                applies=ctx.assists_applies,
                value=ctx.assists_value,
                note=note,
            ))

        if ctx.royalties_applies is not None:
            if is_bg:
                note = (
                    f"Роялтите {'са' if ctx.royalties_applies else 'не са'} "
                    f"условие за продажба (Art. 71(1)(c))."
                )
            else:
                note = (
                    f"Royalties {'are' if ctx.royalties_applies else 'are not'} "
                    f"a condition of sale (Art. 71(1)(c))."
                )
            if ctx.royalties_value:
                note += (
                    f" Стойност: {ctx.royalties_value} EUR."
                    if is_bg
                    else f" Value: {ctx.royalties_value} EUR."
                )
            conditions.append(ValuationCondition(
                condition_type="royalties",
                applies=ctx.royalties_applies,
                value=ctx.royalties_value,
                note=note,
            ))

        if ctx.related_party is not None:
            justified = ctx.related_party_justified
            if is_bg and ctx.related_party and justified:
                note = "Потвърдена е свързаност и цената е обоснована. Method A може да се приложи (Art. 70(3)(a))."
            elif is_bg and ctx.related_party and not justified:
                note = "Потвърдена е свързаност, но цената НЕ е обоснована. Method A е блокиран (Art. 70(3)(a))."
            elif is_bg:
                note = "Страните не са свързани. Method A се прилага."
            elif ctx.related_party and justified:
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
            response_message = (
                "Поискано е обръщане на реда: прилагаме Method E преди Method D съгласно UCC Art. 74(1)."
                if normalize_language_code(session.language) == "bg"
                else "Reversal requested: applying Method E before Method D per UCC Art. 74(1)."
            )
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=response_message,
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
            response_message = (
                "Пропускаме Method D (Deductive Value)."
                if normalize_language_code(session.language) == "bg"
                else "Skipping Method D (Deductive Value)."
            )
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=response_message,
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
            response_message = (
                "Не успях да разчета данните за Method D. Моля, предоставете данните отново или напишете 'skip'."
                if normalize_language_code(session.language) == "bg"
                else "Could not parse Method D data. Please provide the data again or type 'skip'."
            )
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=response_message,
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
            response_message = (
                f"Изчислението по Method D не успя: {val_result.fallback_reason}"
                if normalize_language_code(session.language) == "bg"
                else f"Method D calculation failed: {val_result.fallback_reason}"
            )
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=response_message,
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
                response_message = (
                    "Пропускаме Method E (Computed Value). Следва Method D."
                    if normalize_language_code(session.language) == "bg"
                    else "Skipping Method E (Computed Value). Trying Method D next."
                )
                return AssistantResponse(
                    stage=SessionStage.VALUATION,
                    message=response_message,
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
            response_message = (
                "Не успях да разчета данните за Method E. Моля, предоставете данните отново или напишете 'skip'."
                if normalize_language_code(session.language) == "bg"
                else "Could not parse Method E data. Please provide the data again or type 'skip'."
            )
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=response_message,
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
                response_message = (
                    f"Изчислението по Method E не успя: {val_result.fallback_reason}"
                    if normalize_language_code(session.language) == "bg"
                    else f"Method E calculation failed: {val_result.fallback_reason}"
                )
                return AssistantResponse(
                    stage=SessionStage.VALUATION,
                    message=response_message,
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
        from customs_assistant.valuation.conditions import assists_question

        session.valuation_substage = ValuationSubStage.ASK_ASSISTS_CHECK
        question = assists_question(session.language)
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message="",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=question,
        )

    def _ask_for_origin(self, session: SessionState) -> AssistantResponse:
        candidate = self._valuation_origin_country_candidate(session)
        if candidate:
            display_candidate = self._valuation_country_display_value(session, candidate)
            session.valuation_substage = ValuationSubStage.ASK_ORIGIN_COUNTRY_CONFIRM
            if session.language == "bg":
                msg = (
                    "В анализа за произход предоставихте информация, че "
                    f"**{display_candidate}** е държавата на произход.\n\n"
                    "Моля, потвърдете дали да използвам тази държава за "
                    "митническата стойност и митата."
                )
            else:
                msg = (
                    "In the Origin analysis, you provided information indicating that "
                    f"**{display_candidate}** is the country of origin.\n\n"
                    "Please confirm whether I should use this country for customs value "
                    "and duty calculation."
                )
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=msg,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=msg,
                suggested_actions=self._valuation_origin_country_actions(
                    session,
                ),
            )

        return self._ask_for_origin_country_from_scratch(session)

    def _valuation_country_display_value(
        self,
        session: SessionState,
        country_value: str,
    ) -> str:
        """Return a user-facing country name for Valuation confirmation prompts.

        Args:
            session: Current session state used for language and original context.
            country_value: Normalized or raw country value selected for Valuation.

        Returns:
            Localized display country text where available.

        Raises:
            None.
        """

        normalized = self._normalize_country_reply_value(country_value)
        context_values = (
            session.conversation_context.source_country,
            session.conversation_context.target_market,
        )
        for value in context_values:
            text = str(value or "").strip(" \t\r\n'\".,;:")
            if not text:
                continue
            if normalized and self._normalize_country_reply_value(text) == normalized:
                return text
        country = resolve_country_reference(country_value)
        if country is None:
            return country_value
        if _is_bulgarian(session.language):
            for alias in country.aliases:
                if re.search(r"[\u0400-\u04FF]", alias):
                    return alias
        return country.name

    def _ask_for_origin_country_from_scratch(
        self,
        session: SessionState,
    ) -> AssistantResponse:
        """Ask for country of origin when no Origin-module candidate exists."""

        session.valuation_substage = ValuationSubStage.ASK_ORIGIN_COUNTRY
        if session.language == "bg":
            msg = (
                "Трябва ми **държавата на произход**, за да изчисля митата коректно. "
                "Моля, посочете я (напр. Китай, Обединено кралство)."
            )
        else:
            msg = (
                "I need to know the **Country of Origin** to calculate duties correctly. "
                "Please specify it (e.g. China, UK)."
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

    def _valuation_origin_country_candidate(
        self,
        session: SessionState,
    ) -> str | None:
        """Return the best known Origin country candidate for Valuation reuse."""

        ctx = session.conversation_context
        candidates = [
            ctx.source_country,
        ]
        if session.origin is not None and session.origin.non_preferential_result is not None:
            non_pref = session.origin.non_preferential_result
            candidates.extend(
                [
                    non_pref.origin_country_name,
                    non_pref.origin_country,
                ]
            )
        if ctx.target_market:
            candidates.append(ctx.target_market)
        for candidate in candidates:
            country = str(candidate or "").strip(" \t\r\n'\".,;:")
            lowered = country.casefold()
            if not country or lowered in {"undetermined", "unknown", "eu", "ec", "european union", "ес"}:
                continue
            normalized = self._normalize_country_reply_value(country)
            if normalized is not None:
                return normalized
            if country:
                return country
        return None

    def _valuation_origin_country_actions(
        self,
        session: SessionState,
    ) -> list[SuggestedAction]:
        """Return quick replies for confirming Origin-country reuse in Valuation."""

        if session.language == "bg":
            return [
                SuggestedAction(
                    id="valuation_confirm_origin_country",
                    label="Потвърди",
                    target_tab="valuation",
                    message="Потвърди",
                ),
                SuggestedAction(
                    id="valuation_change_origin_country",
                    label="Друга държава",
                    target_tab="valuation",
                    message="Друга държава",
                ),
            ]
        return [
            SuggestedAction(
                id="valuation_confirm_origin_country",
                label="Confirm",
                target_tab="valuation",
                message="Confirm",
            ),
            SuggestedAction(
                id="valuation_change_origin_country",
                label="Other country",
                target_tab="valuation",
                message="Other country",
            ),
        ]

    def _format_valuation_clarification_questions(
        self,
        question: str,
        session: SessionState,
        *,
        include_origin_question: bool,
    ) -> str:
        """Return valuation questions with app-controlled numbering.

        Args:
            question: LLM-generated clarification text.
            session: Current session state used for language.
            include_origin_question: Whether to append country of origin.

        Returns:
            Markdown text with question numbering generated once.

        Raises:
            None.
        """

        intro_lines: list[str] = []
        question_lines: list[str] = []
        explanatory_lines: list[str] = []
        current_target = intro_lines

        for raw_line in question.splitlines():
            line = raw_line.rstrip()
            stripped = line.strip()
            if not stripped:
                continue
            if re.match(r"^\d+[\.)]\s+", stripped):
                current_target = question_lines
                cleaned_question = re.sub(r"^\d+[\.)]\s+", "", stripped).strip()
                if cleaned_question:
                    question_lines.append(cleaned_question)
                continue
            if stripped.endswith("?") or stripped.endswith("؟"):
                current_target = question_lines
                question_lines.append(stripped)
                continue
            if current_target is question_lines and stripped:
                explanatory_lines.append(stripped)
            else:
                current_target.append(line)

        if include_origin_question:
            if session.language == "bg":
                question_lines.append("Коя е държавата на произход на стоките? (напр. Китай, САЩ)")
            else:
                question_lines.append("What is the country of origin of the goods? (e.g. China, USA)")

        output: list[str] = [line for line in intro_lines if line.strip()]
        if question_lines:
            if output:
                output.append("")
            output.extend(f"{idx}. {line}" for idx, line in enumerate(question_lines, 1))
        if explanatory_lines:
            if output:
                output.append("")
            output.extend(explanatory_lines)
        return "\n".join(output).strip() or question

    def _localized_valuation_clarification_questions(
        self,
        question: str,
        analysis: InvoiceAnalysis,
        session: SessionState,
        *,
        include_origin_question: bool,
    ) -> str:
        """Return Valuation clarification questions in the session language."""

        formatted = self._format_valuation_clarification_questions(
            question,
            session,
            include_origin_question=include_origin_question,
        )
        if not _is_bulgarian(session.language) or not _looks_like_english_question(formatted):
            return formatted

        questions = [
            self._valuation_missing_field_question(field, session.language)
            for field in analysis.missing_fields
        ]
        questions = [question for question in dict.fromkeys(questions) if question]
        if include_origin_question:
            questions.append("Коя е държавата на произход на стоките? (напр. Китай, САЩ)")
        if not questions:
            questions.append("Моля, предоставете липсващите данни за митническата стойност.")
        return "\n".join(f"{idx}. {line}" for idx, line in enumerate(questions, 1))

    def _valuation_missing_field_question(
        self,
        field: str,
        language: str,
    ) -> str:
        """Return a deterministic question for one Valuation missing field."""

        lowered = str(field or "").casefold()
        if not _is_bulgarian(language):
            if "incoterm" in lowered and "named" not in lowered:
                return "Please provide the Incoterm for the transaction."
            if "quantity" in lowered:
                return "Please provide the goods quantity."
            if "unit" in lowered:
                return "Please provide the unit of measure."
            cleaned = self._clean_valuation_internal_text(str(field or ""))
            return f"Please provide {cleaned or 'the missing valuation data'}."
        if "incoterm_named_place" in lowered or "named place" in lowered:
            return "Кое е мястото или пристанището, посочено към Incoterm?"
        if "incoterm" in lowered:
            return "Кой Incoterm е посочен за сделката?"
        if "country_of_origin" in lowered or "country of origin" in lowered:
            return "Коя е държавата на произход на стоките?"
        if "invoice_date" in lowered or "invoice date" in lowered:
            return "Коя е датата на фактурата?"
        if (
            "invoice_value" in lowered
            or "base_price" in lowered
            or "total invoice value" in lowered
            or "invoice value" in lowered
        ):
            return "Каква е общата стойност по фактурата?"
        if "currency" in lowered:
            return "Каква е валутата на фактурата?"
        if "quantity" in lowered:
            return "Какво е количеството на стоките?"
        if "unit" in lowered:
            return "Каква е мерната единица?"
        if "freight" in lowered or "transport" in lowered:
            return "Каква е стойността на транспорта до границата на ЕС?"
        if "insurance" in lowered:
            return "Каква е стойността на застраховката?"
        return "Моля, предоставете липсващите данни за митническата стойност."

    async def _handle_valuation_origin_country_confirmation(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """Handle confirmation of the Origin-country candidate for Valuation.

        Args:
            session: Current Valuation chat session.
            message: User confirmation or rejection text.

        Returns:
            Next Valuation response.

        Raises:
            None.
        """

        candidate = self._valuation_origin_country_candidate(session)
        normalized = _normalize_turn_text(message)
        if self._parse_valuation_confirmation(normalized) is True and candidate:
            if session.item is None:
                self._ensure_valuation_item(session)
            if session.item is not None:
                session.item.country_of_origin = candidate
            session.conversation_context.source_country = candidate
            if session.invoice_analysis is not None:
                return await self._continue_valuation_after_country_update(session, message)
            session.valuation_substage = None
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message="",
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=self._valuation_value_prompt(session.language),
            )

        if self._parse_valuation_confirmation(normalized) is False:
            return self._ask_for_origin_country_from_scratch(session)

        if self._apply_valuation_country_hint(session, message):
            if session.invoice_analysis is not None:
                return await self._continue_valuation_after_country_update(session, message)
            session.valuation_substage = None

        if self._apply_valuation_country_reply(session, message):
            if session.invoice_analysis is not None:
                return await self._continue_valuation_after_country_update(session, message)
            session.valuation_substage = None

        return self._ask_for_origin(session)

    def _parse_valuation_confirmation(self, normalized: str) -> bool | None:
        """Parse a compact Valuation yes/no confirmation."""

        if re.search(r"\b(?:no|n|false|different|another|not this|change)\b", normalized):
            return False
        if re.search(r"\b(?:не|друга|различна|смени)\b", normalized):
            return False
        if re.search(r"\b(?:yes|y|true|use|confirm|correct|ok|okay)\b", normalized):
            return True
        if re.search(r"\b(?:да|използвай|потвърждавам|потвърди|правилно)\b", normalized):
            return True
        return None

    async def _continue_valuation_after_country_update(
        self,
        session: SessionState,
        message: str,
    ) -> AssistantResponse:
        """Continue valuation after country of origin has been collected.

        Args:
            session: Current Valuation chat session.
            message: User message that supplied or confirmed country of origin.

        Returns:
            Next assistant response from missing-data collection or calculation.

        Raises:
            None.
        """

        session.valuation_substage = None
        if session.invoice_analysis is not None:
            session.invoice_analysis = session.invoice_analysis.model_copy(
                update={
                    "missing_fields": self._clear_invoice_missing_fields(
                        session.invoice_analysis.missing_fields,
                        ["country_of_origin"],
                    )
                }
            )
            updated_analysis, _changed_fields = self._merge_invoice_analysis_correction(
                session.invoice_analysis,
                message,
            )
            session.invoice_analysis = updated_analysis
            self._sync_invoice_analysis_missing_fields(session)
            if (
                session.invoice_analysis.base_price is None
                or not session.invoice_analysis.currency
                or not session.invoice_analysis.invoice_date
            ):
                try:
                    val_input = await self.valuation_service.collect_missing_data(
                        session.invoice_analysis,
                        message,
                        language=session.language,
                    )
                except TransferPricingRequiredError as e:
                    session.valuation_substage = ValuationSubStage.ASK_TRANSFER_PRICING
                    session.pending_transfer_pricing_input = e.valuation_input
                    prompt = self._valuation_structural_prompt(ValueError(str(e)), session.language)
                    return AssistantResponse(
                        stage=SessionStage.VALUATION,
                        message=prompt,
                        classification=session.classification,
                        ecj_rulings=session.ecj_rulings,
                        origin=session.origin,
                        needs_input=True,
                        input_prompt=prompt,
                    )
                except ValueError as e:
                    prompt = self._valuation_structural_prompt(e, session.language)
                    return AssistantResponse(
                        stage=SessionStage.VALUATION,
                        message=prompt,
                        classification=session.classification,
                        ecj_rulings=session.ecj_rulings,
                        origin=session.origin,
                        needs_input=True,
                        input_prompt=prompt,
                    )
                return await self._run_valuation_calculation(session, val_input)
            return await self._run_valuation_calculation(session)

        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message="",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=self._valuation_value_prompt(session.language),
        )

    @staticmethod
    def _valuation_value_prompt(language: str) -> str:
        """Return the initial Valuation value prompt."""

        if language == "bg":
            return (
                "Нека изчислим митническата стойност и митата.\n\n"
                "**Каква е стойността на фактурата и валутата?**\n\n"
                "_Например: '5000 EUR' или '$12,500'_\n\n"
                "_Напишете 'skip', за да приключите без оценка._"
            )
        return (
            "Now let's calculate the customs value and duties.\n\n"
            "**What is the invoice value and currency?**\n\n"
            "_For example: '5000 EUR' or '$12,500'_\n\n"
            "_Type 'skip' to finish without valuation._"
        )

    def _ensure_valuation_item(self, session: SessionState) -> None:
        """Ensure valuation has an item object for origin and duty lookups."""

        if session.item is None:
            session.item = Item(
                description=(
                    session.classification.description
                    if session.classification
                    else "Valuation item"
                ),
                taric_code=session.classification.taric_code if session.classification else None,
                language=session.language,
            )
        elif session.classification and not session.item.taric_code:
            session.item.taric_code = session.classification.taric_code
        if session.classification and not session.item.description:
            session.item.description = session.classification.description
        if session.item is not None and not session.item.country_of_origin:
            candidate = self._valuation_origin_country_candidate(session)
            if candidate:
                country_value = self._normalize_country_reply_value(candidate) or candidate
                session.item.country_of_origin = country_value
                session.conversation_context.source_country = country_value

    def _valuation_taric_for_session(self, session: SessionState) -> str | None:
        """Return the active TARIC code for Valuation carryover copy."""

        if session.item and session.item.taric_code:
            return session.item.taric_code
        if session.classification and session.classification.taric_code:
            return session.classification.taric_code
        return None

    def _valuation_document_type_label(
        self,
        document: SharedShipmentDocument,
        language: str,
    ) -> str:
        """Return a readable Valuation document label."""

        doc_type = document.document_type.casefold()
        role = document.role.casefold()
        if language == "bg":
            if doc_type == "commercial_invoice" or role == "primary_goods_invoice":
                return "търговска фактура"
            if doc_type == "freight_invoice":
                return "фактура за транспорт"
            if doc_type in {"transport_document", "bill_of_lading", "cmr", "air_waybill"}:
                return "транспортен документ"
            if doc_type == "packing_list":
                return "опаковъчен лист"
            if doc_type in {"proof_of_origin", "supplier_declaration"}:
                return "документ за произход"
            return document.document_type_label or document.title or "документ"
        if doc_type == "commercial_invoice" or role == "primary_goods_invoice":
            return "commercial invoice"
        if doc_type == "freight_invoice":
            return "freight/transport invoice"
        if doc_type in {"transport_document", "bill_of_lading", "cmr", "air_waybill"}:
            return "transport document"
        if doc_type == "packing_list":
            return "packing list"
        if doc_type in {"proof_of_origin", "supplier_declaration"}:
            return "origin document"
        return document.document_type_label or document.title or "document"

    def _valuation_document_filename_list(
        self,
        documents: list[SharedShipmentDocument],
    ) -> str:
        """Return a markdown-safe filename list for Valuation prompts."""

        filenames: list[str] = []
        for document in documents:
            if document.filename and document.filename not in filenames:
                filenames.append(document.filename)
        return ", ".join(f"`{filename}`" for filename in filenames)

    def _valuation_document_type_list(
        self,
        documents: list[SharedShipmentDocument],
        language: str,
    ) -> str:
        """Return a compact natural-language list of detected document types."""

        labels: list[str] = []
        for document in documents:
            if document.document_type.casefold() in {"unknown", "other"} and document.role.casefold() == "unknown":
                continue
            label = self._valuation_document_type_label(document, language)
            if label and label not in labels:
                labels.append(label)
        if not labels:
            return ""
        if len(labels) == 1:
            return labels[0]
        connector = " и " if language == "bg" else " and "
        return ", ".join(labels[:-1]) + connector + labels[-1]

    def _valuation_document_context_summary(
        self,
        pending: PendingValuationDocuments,
        language: str,
    ) -> str:
        """Return a short summary of pending Valuation documents."""

        parts: list[str] = []
        filenames = self._valuation_document_filename_list(pending.documents)
        if filenames:
            parts.append(("Качени документи: " if language == "bg" else "Uploaded documents: ") + filenames)
        doc_types = self._valuation_document_type_list(pending.documents, language)
        if doc_types:
            parts.append(("Разпознати типове: " if language == "bg" else "Detected types: ") + doc_types)
        if pending.warnings:
            warning_label = "Предупреждения: " if language == "bg" else "Warnings: "
            parts.append(warning_label + "; ".join(pending.warnings[:3]))
        return "\n".join(parts)

    def _valuation_pending_from_shared(
        self,
        session: SessionState,
    ) -> PendingValuationDocuments | None:
        """Build pending Valuation intake from shared shipment documents."""

        context = session.shared_document_context
        if not context.documents and not context.source_text.strip():
            return None
        filenames = []
        for document in context.documents:
            if document.filename and document.filename not in filenames:
                filenames.append(document.filename)
        return PendingValuationDocuments(
            filenames=filenames,
            documents=list(context.documents),
            source_text=context.source_text,
        )

    def _valuation_shared_context_without_module(
        self,
        context: SharedShipmentDocumentContext,
        source_module: str,
    ) -> SharedShipmentDocumentContext:
        """Return shared evidence after removing one module's documents."""

        documents = [
            document
            for document in context.documents
            if document.source_module != source_module
        ]
        filenames = {document.filename for document in documents}
        source_blocks: list[str] = []
        for block in context.source_text.split("\n\n"):
            first_line = block.splitlines()[0] if block.splitlines() else ""
            if not (first_line.startswith("--- ") and first_line.endswith(" ---")):
                continue
            filename = first_line[4:-4].strip()
            if filename in filenames:
                source_blocks.append(block)
        return SharedShipmentDocumentContext(
            documents=documents,
            source_text="\n\n".join(source_blocks)[:16000],
        )

    def _valuation_goods_tokens(self, text: str) -> set[str]:
        """Return comparable goods tokens for valuation/classification checks."""

        synonyms = {
            "accumulator": "battery",
            "accumulators": "battery",
            "batteries": "battery",
            "battery": "battery",
            "cars": "vehicle",
            "car": "vehicle",
            "automobile": "vehicle",
            "automobiles": "vehicle",
            "vehicles": "vehicle",
            "vehicle": "vehicle",
            "laptops": "computer",
            "laptop": "computer",
            "notebook": "computer",
            "notebooks": "computer",
            "computers": "computer",
            "computer": "computer",
        }
        stop_words = {
            "and",
            "for",
            "from",
            "goods",
            "invoice",
            "item",
            "items",
            "new",
            "old",
            "pcs",
            "piece",
            "pieces",
            "product",
            "products",
            "quantity",
            "total",
            "unit",
            "used",
            "with",
        }
        tokens: set[str] = set()
        for raw_token in re.findall(r"[A-Za-zА-Яа-я0-9]+", text.casefold()):
            if raw_token in stop_words or len(raw_token) < 3:
                continue
            token = synonyms.get(raw_token, raw_token)
            if token.endswith("ies") and len(token) > 4:
                token = f"{token[:-3]}y"
            elif token.endswith("s") and len(token) > 4:
                token = token[:-1]
            tokens.add(synonyms.get(token, token))
        return tokens

    def _valuation_display_classified_goods(self, session: SessionState) -> str:
        """Return a concise classified-goods label for mismatch warnings."""

        item_description = str(session.item.description or "").strip() if session.item else ""
        if item_description:
            return item_description

        classification_description = (
            str(session.classification.description or "").strip()
            if session.classification
            else ""
        )
        lowered = classification_description.casefold()
        broad_markers = (
            "електрически машини и апарати",
            "електроматериали и техните части",
            "electrical machinery and equipment",
            "parts thereof",
        )
        if classification_description and not any(marker in lowered for marker in broad_markers):
            return classification_description

        taric = self._valuation_taric_for_session(session)
        return f"TARIC {taric}" if taric else ""

    def _valuation_document_mismatch(
        self,
        session: SessionState,
        pending: PendingValuationDocuments,
    ) -> tuple[str, str] | None:
        """Return invoice/classification goods labels when they clearly conflict."""

        if not pending.goods_descriptions:
            return None
        classified_goods = self._valuation_display_classified_goods(session)
        if not classified_goods:
            return None

        classified_tokens = self._valuation_goods_tokens(classified_goods)
        if not classified_tokens:
            return None
        for invoice_goods in pending.goods_descriptions[:3]:
            invoice_tokens = self._valuation_goods_tokens(invoice_goods)
            if not invoice_tokens:
                continue
            if invoice_tokens.isdisjoint(classified_tokens):
                return invoice_goods, classified_goods
        return None

    def _valuation_mismatch_actions(self, session: SessionState) -> list[SuggestedAction]:
        """Return quick replies for a Valuation evidence mismatch warning."""

        if session.language == "bg":
            return [
                SuggestedAction(
                    id="valuation_continue_mismatch",
                    label="Продължи въпреки това",
                    target_tab="valuation",
                    message="Продължи с тези документи за митническа стойност",
                ),
                SuggestedAction(
                    id="valuation_upload_correct",
                    label="Ще кача правилния документ",
                    target_tab="valuation",
                    message="Ще кача още документи за митническа стойност",
                ),
                SuggestedAction(
                    id="valuation_start_fresh",
                    label="Нов старт",
                    target_tab="valuation",
                    message="Започни нова митническа стойност",
                ),
            ]
        return [
            SuggestedAction(
                id="valuation_continue_mismatch",
                label="Continue anyway",
                target_tab="valuation",
                message="Continue with these valuation documents",
            ),
            SuggestedAction(
                id="valuation_upload_correct",
                label="Upload correct document",
                target_tab="valuation",
                message="I will upload more valuation documents",
            ),
            SuggestedAction(
                id="valuation_start_fresh",
                label="Start fresh",
                target_tab="valuation",
                message="Start fresh valuation",
            ),
        ]

    def _valuation_document_mismatch_response(
        self,
        session: SessionState,
        pending: PendingValuationDocuments,
        mismatch: tuple[str, str],
    ) -> AssistantResponse:
        """Pause Valuation when uploaded evidence conflicts with classification."""

        session.pending_valuation_documents = pending
        invoice_goods, classified_goods = mismatch
        taric = self._valuation_taric_for_session(session)
        if session.language == "bg":
            taric_part = f" ({taric})" if taric else ""
            message = (
                f"Предупреждение: качената фактура изглежда е за `{invoice_goods}`, "
                f"но текущата класификация е `{classified_goods}`{taric_part}. "
                "Сигурни ли сте, че това е правилният документ?"
            )
        else:
            taric_part = f" ({taric})" if taric else ""
            message = (
                f"Warning: The uploaded invoice appears to be for `{invoice_goods}`, "
                f"but the current classification is `{classified_goods}`{taric_part}. "
                "Are you sure this is the correct document?"
            )
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=None,
            suggested_actions=self._valuation_mismatch_actions(session),
        )

    def _valuation_document_actions(
        self,
        session: SessionState,
        *,
        can_use_documents: bool,
    ) -> list[SuggestedAction]:
        """Return ordered quick replies for Valuation document intake."""

        if session.language == "bg":
            actions: list[SuggestedAction] = []
            if can_use_documents:
                actions.append(
                    SuggestedAction(
                        id="valuation_use_documents",
                        label="Използвай качените документи",
                        target_tab="valuation",
                        message="Използвай качените документи за митническа стойност",
                    )
                )
            actions.extend(
                [
                    SuggestedAction(
                        id="valuation_upload_more",
                        label="Ще кача още документи",
                        target_tab="valuation",
                        message="Ще кача още документи за митническа стойност",
                    ),
                    SuggestedAction(
                        id="valuation_start_fresh",
                        label="Нов старт",
                        target_tab="valuation",
                        message="Започни нова митническа стойност",
                    ),
                ]
            )
            return actions
        actions = []
        if can_use_documents:
            actions.append(
                SuggestedAction(
                    id="valuation_use_documents",
                    label="Use uploaded documents",
                    target_tab="valuation",
                    message="Use the uploaded documents for valuation",
                )
            )
        actions.extend(
            [
                SuggestedAction(
                    id="valuation_upload_more",
                    label="I'll upload more documents",
                    target_tab="valuation",
                    message="I will upload more valuation documents",
                ),
                SuggestedAction(
                    id="valuation_start_fresh",
                    label="Start fresh",
                    target_tab="valuation",
                    message="Start fresh valuation",
                ),
            ]
        )
        return actions

    def _valuation_document_intake_response(
        self,
        session: SessionState,
        pending: PendingValuationDocuments,
    ) -> AssistantResponse:
        """Acknowledge carried-over Valuation evidence and ask for next step."""

        session.pending_valuation_documents = pending
        session.stage = SessionStage.VALUATION
        session.valuation_substage = ValuationSubStage.ASK_VALUE
        language = session.language
        filenames = self._valuation_document_filename_list(pending.documents)
        doc_types = self._valuation_document_type_list(pending.documents, language)
        has_source_text = bool(pending.source_text.strip())

        if language == "bg":
            if filenames and doc_types:
                evidence_line = f"Вече качихте {filenames}. Разпознах {doc_types}."
            elif filenames:
                evidence_line = f"Вече качихте {filenames}."
            else:
                evidence_line = "Не виждам качени документи, които мога да използвам за митническата стойност."
            missing_line = (
                "За митническата стойност са полезни и застрахователни документи, "
                "разбивка на транспорта до границата на ЕС, данни за assists/инструменти, "
                "роялти или лицензионни такси и подкрепа при свързани лица."
            )
            baton = "Имате ли още документи за добавяне преди изчислението?"
            message = f"{evidence_line}\n\n{missing_line} {baton}"
        else:
            if filenames and doc_types:
                evidence_line = f"You already uploaded {filenames}. I identified {doc_types}."
            elif filenames:
                evidence_line = f"You already uploaded {filenames}."
            else:
                evidence_line = "I do not see uploaded documents that I can use for valuation yet."
            missing_line = (
                "For customs value, I need the invoice value and currency from a commercial invoice "
                "or manual entry. Useful additional evidence includes insurance documents, freight "
                "or route allocation to the EU border, assists or tooling, royalties or licence fees, "
                "and related-party price support."
            )
            baton = "Do you have more supporting documents to add before I calculate?"
            message = f"{evidence_line}\n\n{missing_line} {baton}"

        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=None,
            suggested_actions=self._valuation_document_actions(
                session,
                can_use_documents=has_source_text,
            ),
        )

    def _valuation_upload_more_response(self, session: SessionState) -> AssistantResponse:
        """Ask the user to upload more Valuation documents."""

        if session.language == "bg":
            message = (
                "Разбира се. Качете търговската фактура и, ако са налични, "
                "фактура за транспорт/CMR/товарителница, застрахователен документ, "
                "опаковъчен лист и документи за assists, роялти или свързани лица. "
                "Ще ги разпозная и ще ви покажа какво липсва преди изчислението."
            )
        else:
            message = (
                "Of course. Upload the commercial invoice and, if available, "
                "the freight invoice, CMR or bill of lading, insurance document, "
                "packing list, and any assists, royalties, or related-party support. "
                "I will identify what each document is and tell you what is still missing before calculation."
            )
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=None,
            suggested_actions=self._valuation_document_actions(
                session,
                can_use_documents=bool(
                    session.pending_valuation_documents
                    and session.pending_valuation_documents.source_text.strip()
                ),
            ),
        )

    def _valuation_fresh_start_response(self, session: SessionState) -> AssistantResponse:
        """Reset Valuation intake and ask for fresh documents."""

        session.valuation = None
        session.invoice_analysis = None
        session.pending_valuation_documents = None
        session.shared_document_context = self._valuation_shared_context_without_module(
            session.shared_document_context,
            "valuation",
        )
        session.valuation_substage = ValuationSubStage.ASK_VALUE
        ctx = session.conversation_context
        ctx.invoice_value = None
        ctx.incoterm = None
        if session.language == "bg":
            message = (
                "Започваме митническата стойност на чисто. Качете търговската фактура "
                "и всички документи за транспорт до границата на ЕС, застраховка, "
                "опаковка, assists/инструменти, роялти или свързани лица. "
                "Ако предпочитате ръчно, напишете стойност по фактура, валута, дата, Incoterm и държава на произход."
            )
        else:
            message = (
                "Fresh valuation started. Please upload the commercial invoice and any documents for freight "
                "to the EU border, insurance, packing, assists or tooling, royalties, or related-party support. "
                "If you prefer manual entry, provide the invoice value, currency, invoice date, Incoterm, and country of origin."
            )
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=None,
        )

    def _is_valuation_carryover_request(self, message: str) -> bool:
        """Return whether the user is starting Valuation from carried-over TARIC data."""

        normalized = _normalize_turn_text(message)
        return (
            "calculate customs value for taric code" in normalized
            or "calculate value for taric code" in normalized
            or "митническа стойност" in normalized and "тарик" in normalized
        )

    def _is_valuation_document_continue(self, message: str) -> bool:
        """Return whether the user wants to calculate from uploaded documents."""

        normalized = _normalize_turn_text(message)
        return any(
            phrase in normalized
            for phrase in (
                "use the uploaded documents",
                "use uploaded documents",
                "use existing documents",
                "continue with these documents",
                "continue with these valuation documents",
                "continue anyway",
                "continue with uploaded documents",
                "no more documents",
                "no more supporting documents",
                "nothing else to upload",
                "използвай качените документи",
                "използвай документите",
                "няма повече документи",
                "продължи с тези документи",
                "продължи въпреки това",
            )
        )

    def _is_valuation_mismatch_override(self, message: str) -> bool:
        """Return whether the user accepted a Valuation evidence mismatch."""

        normalized = _normalize_turn_text(message)
        return any(
            phrase in normalized
            for phrase in (
                "continue anyway",
                "continue with these valuation documents",
                "use this document anyway",
                "yes this is correct",
                "продължи въпреки това",
                "продължи с тези документи",
            )
        )

    def _is_valuation_upload_more(self, message: str) -> bool:
        """Return whether the user intends to upload more Valuation documents."""

        normalized = _normalize_turn_text(message)
        return any(
            phrase in normalized
            for phrase in (
                "upload more valuation documents",
                "upload more documents",
                "i will upload more",
                "i'll upload more",
                "add more documents",
                "ще кача още документи",
                "качи още документи",
                "добавя още документи",
            )
        )

    def _is_valuation_fresh_start(self, message: str) -> bool:
        """Return whether the user wants a fresh Valuation intake."""

        normalized = _normalize_turn_text(message)
        return any(
            phrase in normalized
            for phrase in (
                "start fresh valuation",
                "fresh valuation",
                "start over valuation",
                "new valuation",
                "започни нова митническа стойност",
                "нова митническа стойност",
                "нов старт",
            )
        )

    async def _analyze_pending_valuation_documents(
        self,
        session: SessionState,
        pending: PendingValuationDocuments,
    ) -> AssistantResponse:
        """Analyze confirmed Valuation document text and continue the cascade."""

        if not pending.source_text.strip():
            return self._valuation_upload_more_response(session)

        mismatch = self._valuation_document_mismatch(session, pending)
        if mismatch is not None and not pending.mismatch_acknowledged:
            return self._valuation_document_mismatch_response(session, pending, mismatch)

        context_summary = self._valuation_document_context_summary(
            pending,
            session.language,
        )
        analysis_text = "\n\n".join(
            part
            for part in (
                context_summary,
                f"TARIC code: {self._valuation_taric_for_session(session) or 'unknown'}",
                f"Product: {session.item.description if session.item else 'unknown'}",
                "=== Uploaded document text ===",
                pending.source_text,
            )
            if part
        )
        analysis = await self.valuation_service.analyze_invoice(
            analysis_text,
            language=session.language,
        )
        analysis, _changed_fields = self._merge_invoice_analysis_correction(
            analysis,
            analysis_text,
        )
        session.invoice_analysis = analysis
        self._sync_invoice_analysis_missing_fields(session)
        analysis = session.invoice_analysis or analysis
        session.pending_valuation_documents = None

        if not analysis.missing_fields:
            if not session.item.country_of_origin:
                return self._ask_for_origin(session)
            return await self._run_valuation_calculation(session)

        question = await self.valuation_service.generate_clarification_question(
            analysis,
            context_summary=context_summary,
            language=session.language,
        )
        question = self._localized_valuation_clarification_questions(
            question,
            analysis,
            session,
            include_origin_question=not bool(session.item.country_of_origin),
        )
        ledger_message = self._valuation_fact_ledger_response(session, question)
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=ledger_message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            needs_input=True,
            input_prompt=ledger_message,
        )

    async def _handle_valuation_revision(
        self,
        session: SessionState,
        message: str,
        intent: RevisionIntent,
        *,
        country_changed: bool = False,
    ) -> AssistantResponse | None:
        """Merge valuation corrections and recalculate from updated inputs."""

        if session.invoice_analysis is None:
            return None

        if not country_changed:
            country_changed = self._apply_valuation_country_hint(session, message)
        updated_analysis, changed_fields = self._merge_invoice_analysis_correction(
            session.invoice_analysis,
            message,
        )
        if country_changed:
            changed_fields.append("country_of_origin")
            updated_analysis = updated_analysis.model_copy(
                update={
                    "missing_fields": self._clear_invoice_missing_fields(
                        updated_analysis.missing_fields,
                        ["country_of_origin"],
                    )
                }
            )
        if not changed_fields:
            if not country_changed:
                return None
            session.invoice_analysis = updated_analysis
            return await self._run_valuation_calculation(session)

        session.invoice_analysis = updated_analysis
        previous_valuation = session.valuation
        previous_substage = session.valuation_substage
        try:
            val_input = self.valuation_service.create_valuation_input(updated_analysis)
        except ValueError as exc:
            prompt = self._valuation_structural_prompt(exc, session.language)
            session.valuation = previous_valuation
            session.valuation_substage = previous_substage
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=prompt,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                valuation=session.valuation,
                needs_input=True,
                input_prompt=prompt,
                revision_intent=intent,
            )

        session.valuation = None
        session.valuation_substage = None
        self._sync_invoice_analysis_missing_fields(session)
        response = await self._run_valuation_calculation(session, val_input)
        if response.needs_input and response.valuation is None:
            response.revision_intent = intent
            return response
        changed_text = self._format_valuation_changed_fields(changed_fields, session.language)
        summary = f"I updated {changed_text} and recalculated the customs value and duty assumptions."
        label = "Valuation Revised"
        if session.language == "bg":
            summary = f"Актуализирах {changed_text} и преизчислих митническата стойност и предположенията за мито."
            label = "Преразгледана митническа стойност"
        outcome = RevisionOutcome(
            intent=intent,
            domain="valuation",
            changed_fields=changed_fields,
            invalidated_domains=["valuation"],
            result_changed=True,
            recalculated=True,
            label=label,
            summary=summary,
        )
        session.last_revision_outcome = outcome
        session.stale_domains = []
        response.message = f"## {label}\n\n{summary}\n\n{response.message}"
        response.revision_intent = intent
        response.revision_outcome = outcome
        response.stale_domains = []
        return response

    def _sync_invoice_analysis_missing_fields(self, session: SessionState) -> None:
        """Clear invoice-analysis missing fields satisfied by current structured facts."""

        analysis = session.invoice_analysis
        if analysis is None:
            return
        satisfied: list[str] = []
        if analysis.base_price is not None and float(analysis.base_price) > 0:
            satisfied.append("invoice_value")
        if analysis.currency:
            satisfied.append("currency")
        if parse_valuation_date(analysis.invoice_date) is not None:
            satisfied.append("invoice_date")
        if analysis.incoterm:
            satisfied.append("incoterm")
        if analysis.incoterm_named_place:
            satisfied.append("incoterm_named_place")
        if analysis.quantity is not None:
            satisfied.append("quantity")
        if analysis.unit:
            satisfied.append("unit")
        if session.item is not None and session.item.country_of_origin:
            satisfied.append("country_of_origin")
        if analysis.commercial_level:
            satisfied.append("commercial_level")
        if analysis.is_related_party is not None:
            satisfied.append("related_party")
        if self._valuation_addition_amount(analysis, ("transport_to_border", "freight_to_eu_border")) is not None:
            satisfied.append("freight")
        if self._valuation_addition_amount(analysis, ("insurance",)) is not None:
            satisfied.append("insurance")
        if not satisfied:
            return
        missing_fields = self._clear_invoice_missing_fields(analysis.missing_fields, satisfied)
        if missing_fields != analysis.missing_fields:
            session.invoice_analysis = analysis.model_copy(update={"missing_fields": missing_fields})

    def _format_valuation_changed_fields(self, fields: list[str], language: str) -> str:
        """Return a localized, user-facing list of changed Valuation fields."""

        is_bg = (language or "").lower() == "bg"
        labels = {
            "invoice_value": "стойността по фактурата" if is_bg else "invoice value",
            "currency": "валутата" if is_bg else "currency",
            "invoice_date": "датата на фактурата" if is_bg else "invoice date",
            "incoterm": "Incoterm" if is_bg else "Incoterm",
            "incoterm_named_place": "мястото по Incoterm" if is_bg else "Incoterm destination place",
            "quantity": "количеството" if is_bg else "quantity",
            "unit": "мерната единица" if is_bg else "unit",
            "commercial_level": "търговското ниво" if is_bg else "commercial level",
            "country_of_origin": "държавата на произход" if is_bg else "country of origin",
            "freight": "транспорта" if is_bg else "freight",
            "insurance": "застраховката" if is_bg else "insurance",
            "assists": "assists" if is_bg else "assists",
            "royalties": "роялтите" if is_bg else "royalties",
            "related_party": "свързаните лица" if is_bg else "related-party status",
        }
        values = [labels.get(field, field.replace("_", " ")) for field in fields]
        return ", ".join(dict.fromkeys(values))

    def _valuation_structural_prompt(self, error: ValueError, language: str) -> str:
        """Return a user-facing prompt for missing Valuation facts."""

        text = str(error).replace("BLOCKED:", "").strip()
        lowered = text.casefold()
        if language == "bg":
            if "incoterm_named_place" in lowered or "named place" in lowered:
                return (
                    "Виждам Incoterm, но ми липсва мястото по него. "
                    "Кое е пристанището или мястото на доставка, посочено към Incoterm?"
                )
            if "invoice date" in lowered:
                return (
                    "Все още ми липсва датата на фактурата за изчисляване на митническата "
                    "стойност. Можете да я напишете като `2026-05-24`, `24.05.2026` "
                    "или `24 май 2026`."
                )
            if "currency" in lowered:
                return "Все още ми липсва валутата на фактурата. Моля, посочете я, например `EUR`, `USD` или `JPY`."
            if "base price" in lowered or "invoice value" in lowered:
                return "Все още ми липсва общата стойност по фактурата. Моля, посочете сумата и валутата."
            if "incoterm" in lowered:
                return "Все още ми липсва Incoterm, за да определя правилното третиране на транспорта и застраховката. Кой Incoterm е посочен за сделката?"
            if "quantity" in lowered:
                return "Все още ми липсва количеството на стоките. Моля, посочете броя или количеството."
            if "unit" in lowered:
                return "Все още ми липсва мерната единица за количеството, например бройки, kg или m."
            if "country_of_origin" in lowered or "country of origin" in lowered:
                return "Все още ми липсва държавата на произход за изчисляване на митото. Къде са произведени стоките?"
            if "sale_for_export" in lowered or "sale for export" in lowered:
                return self._sale_for_export_prompt(language)
            if self._mentions_optional_article70_facts(lowered):
                return self._optional_article70_prompt(language)
            if (
                "duty_rate" in lowered
                or "confirmed duty rate" in lowered
                or "taric duty lookup" in lowered
            ):
                return (
                    "Митническата стойност е изчислена, но митническата ставка не е потвърдена. "
                    "Проверете ставката в TARIC или въведете потвърдена ставка, за да изчислим митото."
                )
            missing_costs = []
            if "freight" in lowered or "transport" in lowered:
                missing_costs.append("транспорт до границата на ЕС")
            if "insurance" in lowered:
                missing_costs.append("застраховката")
            if missing_costs:
                return (
                    "Все още ми липсват разходите за "
                    f"{' и '.join(dict.fromkeys(missing_costs))}. "
                    "Моля, попълнете ги във формата по-долу."
                )
            return f"Все още ми липсват данни за митническата стойност: {self._valuation_blocker_label(text, language)}"

        if "incoterm_named_place" in lowered or "named place" in lowered:
            return (
                "I see the Incoterm. What is the destination port or place named in the Incoterm? "
                "This tells me whether freight and insurance reach the EU border."
            )
        if "invoice date" in lowered:
            return (
                "I still need the invoice date to continue the customs value calculation. "
                "You can write it as `2026-05-24`, `24/05/2026`, or `24 May 2026`."
            )
        if "currency" in lowered:
            return "I still need the invoice currency. Please provide it, for example `EUR`, `USD`, or `JPY`."
        if "base price" in lowered or "invoice value" in lowered:
            return "I still need the total invoice value. Please provide the amount and currency."
        if "incoterm" in lowered:
            return "I still need the Incoterm to determine the correct freight and insurance treatment. Which Incoterm applies to the transaction?"
        if "quantity" in lowered:
            return "I still need the goods quantity. Please provide the count or quantity."
        if "unit" in lowered:
            return "I still need the unit of measure, for example pieces, kg, or m."
        if "country_of_origin" in lowered or "country of origin" in lowered:
            return "I still need the country of origin for duty calculation. Which country were the goods made in?"
        if "sale_for_export" in lowered or "sale for export" in lowered:
            return self._sale_for_export_prompt(language)
        if self._mentions_optional_article70_facts(lowered):
            return self._optional_article70_prompt(language)
        if "duty_rate" in lowered or "confirmed duty rate" in lowered or "taric duty lookup" in lowered:
            return (
                "The customs value is calculated, but the duty rate is not confirmed. "
                "Check TARIC or provide a confirmed duty rate so I can calculate duty."
            )
        missing_costs = []
        if "freight" in lowered or "transport" in lowered:
            missing_costs.append("freight to the EU border")
        if "insurance" in lowered:
            missing_costs.append("insurance")
        if missing_costs:
            return f"I still need {' and '.join(dict.fromkeys(missing_costs))}. Please fill them in below."
        return f"I still need more valuation data: {self._clean_valuation_internal_text(text)}"

    @staticmethod
    def _mentions_optional_article70_facts(lowered_text: str) -> bool:
        """Return whether text references optional Article 70 Method A checks."""

        return any(
            marker in lowered_text
            for marker in (
                "buyer_restrictions_present",
                "buyer restrictions",
                "buyer disposition/use restrictions",
                "restrictions_present",
                "restrictions_permissible",
                "indeterminable_conditions",
                "indeterminable conditions",
                "indeterminable value",
                "resale_proceeds",
                "resale proceeds",
            )
        )

    @staticmethod
    def _optional_article70_prompt(language: str) -> str:
        """Return a plain-language prompt for optional Article 70 checks."""

        if normalize_language_code(language) == "bg":
            return (
                "За Метод A трябва да потвърдим дали има необичайни условия по сделката: "
                "ограничения от продавача върху използването или препродажбата, условия без "
                "определима стойност, или част от приходите от последваща препродажба за продавача. "
                "Ако няма такива условия, отговорете `Няма такива условия`; ако има, опишете кои."
            )
        return (
            "For Method A, I need to confirm whether there are unusual sale terms: seller restrictions "
            "on the buyer's use or resale, conditions with no determinable value, or resale proceeds "
            "that go back to the seller. If none apply, reply `None of these`; otherwise describe which apply."
        )

    def _valuation_fact_ledger_response(
        self,
        session: SessionState,
        next_question: str,
        *,
        blockers: list[str] | None = None,
    ) -> str:
        """Return a compact valuation fact ledger plus the next question."""

        is_bg = _is_bulgarian(session.language)
        known = self._valuation_known_fact_lines(session)
        missing = self._valuation_missing_fact_lines(session, blockers or [])
        blocker_lines = [
            self._valuation_blocker_label(blocker, session.language)
            for blocker in blockers or []
            if self._valuation_blocker_label(blocker, session.language)
        ]
        blocker_lines = list(dict.fromkeys(blocker_lines))
        lines: list[str] = []
        if known:
            lines.append("**Известни данни:**" if is_bg else "**Known facts:**")
            lines.extend(f"- {line}" for line in known)
        if missing:
            if lines:
                lines.append("")
            lines.append("**Липсващи данни:**" if is_bg else "**Missing fields:**")
            lines.extend(f"- {line}" for line in missing)
        if blocker_lines:
            if lines:
                lines.append("")
            lines.append("**Блокери:**" if is_bg else "**Blockers:**")
            lines.extend(f"- {line}" for line in blocker_lines)
        if next_question.strip():
            if lines:
                lines.append("")
            lines.append("**Следващ въпрос:**" if is_bg else "**Next question:**")
            lines.append(next_question.strip())
        return "\n".join(lines).strip() or next_question

    def _valuation_known_fact_lines(self, session: SessionState) -> list[str]:
        """Return user-facing known valuation fact lines."""

        is_bg = _is_bulgarian(session.language)
        analysis = session.invoice_analysis
        lines: list[str] = []
        if analysis is not None:
            if analysis.base_price is not None:
                currency = f" {analysis.currency}" if analysis.currency else ""
                label = "стойност по фактурата" if is_bg else "invoice value"
                lines.append(f"{label}: {analysis.base_price}{currency}")
            elif analysis.currency:
                label = "валута" if is_bg else "currency"
                lines.append(f"{label}: {analysis.currency}")
            if analysis.invoice_date:
                label = "дата на фактурата" if is_bg else "invoice date"
                lines.append(f"{label}: {analysis.invoice_date}")
            if analysis.incoterm:
                label = "Incoterm"
                place = f" - {analysis.incoterm_named_place}" if analysis.incoterm_named_place else ""
                lines.append(f"{label}: {analysis.incoterm}{place}")
            if analysis.quantity is not None:
                label = "количество" if is_bg else "quantity"
                quantity_text = f"{analysis.quantity:g}" if isinstance(analysis.quantity, float) else str(analysis.quantity)
                unit_text = f" {analysis.unit}" if analysis.unit else ""
                lines.append(f"{label}: {quantity_text}{unit_text}")
            elif analysis.unit:
                label = "мерна единица" if is_bg else "unit"
                lines.append(f"{label}: {analysis.unit}")
            if analysis.commercial_level:
                label = "търговско ниво" if is_bg else "commercial level"
                lines.append(f"{label}: {self._commercial_level_display(analysis.commercial_level, session.language)}")
            transport = self._valuation_addition_amount(analysis, ("transport_to_border", "freight_to_eu_border"))
            if transport is not None:
                label = "транспорт до границата на ЕС" if is_bg else "freight to the EU border"
                lines.append(f"{label}: {transport}")
            insurance = self._valuation_addition_amount(analysis, ("insurance",))
            if insurance is not None:
                label = "застраховка" if is_bg else "insurance"
                lines.append(f"{label}: {insurance}")
        if session.item is not None and session.item.country_of_origin:
            label = "държава на произход" if is_bg else "country of origin"
            lines.append(f"{label}: {session.item.country_of_origin}")
        return list(dict.fromkeys(lines))

    @staticmethod
    def _commercial_level_display(value: str, language: str) -> str:
        """Return a localized display value for a commercial-level enum."""

        is_bg = _is_bulgarian(language)
        normalized = (value or "").strip().casefold()
        labels = {
            "wholesale": "на едро" if is_bg else "wholesale",
            "retail": "на дребно" if is_bg else "retail",
            "distributor": "дистрибутор/препродажба" if is_bg else "distributor/resale",
            "end_user": "краен потребител" if is_bg else "end user",
        }
        return labels.get(normalized, value)

    @staticmethod
    def _valuation_addition_amount(
        analysis: InvoiceAnalysis,
        keys: tuple[str, ...],
    ) -> float | None:
        """Return the first known detected addition amount for the keys."""

        for key in keys:
            value = analysis.detected_additions.get(key)
            if value is not None:
                return value
        return None

    def _valuation_missing_fact_lines(
        self,
        session: SessionState,
        blockers: list[str],
    ) -> list[str]:
        """Return cleaned user-facing missing valuation facts."""

        is_bg = _is_bulgarian(session.language)
        raw_fields: list[str] = []
        if session.invoice_analysis is not None:
            raw_fields.extend(session.invoice_analysis.missing_fields)
        raw_fields.extend(self._valuation_missing_keys_from_blockers(blockers))
        labels = [
            self._valuation_missing_field_label(field, session.language)
            for field in raw_fields
        ]
        if not labels and blockers:
            labels = [
                "данни за митническата стойност" if is_bg else "valuation data",
            ]
        return [label for label in dict.fromkeys(labels) if label]

    def _valuation_missing_keys_from_blockers(self, blockers: list[str]) -> list[str]:
        """Extract missing-field keys from valuation blocker text."""

        fields: list[str] = []
        for blocker in blockers:
            lowered = blocker.casefold()
            if "incoterm_named_place" in lowered or "named place" in lowered:
                fields.append("incoterm_named_place")
            if "country_of_origin" in lowered or "country of origin" in lowered:
                fields.append("country_of_origin")
            if "invoice date" in lowered:
                fields.append("invoice_date")
            if "invoice value" in lowered or "base price" in lowered:
                fields.append("invoice_value")
            if "currency" in lowered:
                fields.append("currency")
            if "incoterm" in lowered:
                fields.append("incoterm")
            if "quantity" in lowered:
                fields.append("quantity")
            if "unit" in lowered:
                fields.append("unit")
            if "freight" in lowered or "transport" in lowered:
                fields.append("freight")
            if "insurance" in lowered:
                fields.append("insurance")
            if (
                "duty_rate" in lowered
                or "confirmed duty rate" in lowered
                or "taric duty lookup" in lowered
            ):
                fields.append("duty_rate")
            if (
                "buyer_restrictions_present" in lowered
                or "buyer disposition/use restrictions" in lowered
                or "buyer restrictions" in lowered
            ):
                fields.append("buyer_restrictions_present")
            if "indeterminable_conditions" in lowered or "indeterminable value" in lowered:
                fields.append("indeterminable_conditions_present")
            if "resale_proceeds" in lowered or "resale proceeds" in lowered:
                fields.append("resale_proceeds")
        return fields

    def _valuation_missing_field_label(self, field: str, language: str) -> str:
        """Return a cleaned missing-field label for the valuation ledger."""

        is_bg = _is_bulgarian(language)
        lowered = str(field or "").casefold()
        if "incoterm_named_place" in lowered or "named place" in lowered:
            return "място/пристанище по Incoterm" if is_bg else "destination port or place"
        if "country_of_origin" in lowered or "country of origin" in lowered:
            return "държава на произход" if is_bg else "country of origin"
        if "invoice_date" in lowered or "invoice date" in lowered:
            return "дата на фактурата" if is_bg else "invoice date"
        if "invoice_value" in lowered or "base_price" in lowered or "invoice value" in lowered or "total invoice value" in lowered:
            return "стойност по фактурата" if is_bg else "invoice value"
        if "currency" in lowered:
            return "валута" if is_bg else "currency"
        if "incoterm" in lowered:
            return "Incoterm"
        if "quantity" in lowered:
            return "количество" if is_bg else "quantity"
        if "unit" in lowered:
            return "мерна единица" if is_bg else "unit of measure"
        if "freight" in lowered or "transport" in lowered:
            return "транспорт до границата на ЕС" if is_bg else "freight to the EU border"
        if "insurance" in lowered:
            return "застраховка" if is_bg else "insurance"
        if "duty_rate" in lowered or "confirmed duty rate" in lowered or "taric duty lookup" in lowered:
            return "митническа ставка" if is_bg else "duty rate"
        if "buyer_restrictions_present" in lowered or "buyer restrictions" in lowered:
            return (
                "ограничения за използване или препродажба от купувача"
                if is_bg
                else "buyer use or resale restrictions"
            )
        if "indeterminable_conditions" in lowered or "indeterminable value" in lowered:
            return (
                "условия на сделката без определима стойност"
                if is_bg
                else "sale conditions with indeterminable value"
            )
        if "resale_proceeds" in lowered or "resale proceeds" in lowered:
            return (
                "приходи от последваща препродажба към продавача"
                if is_bg
                else "resale proceeds accruing to the seller"
            )
        return self._clean_valuation_internal_text(str(field or ""))

    def _valuation_blocker_label(self, blocker: str, language: str) -> str:
        """Return a localized user-facing label for a valuation blocker."""

        is_bg = _is_bulgarian(language)
        lowered = str(blocker or "").casefold()
        if (
            "duty_rate" in lowered
            or "confirmed duty rate" in lowered
            or "taric duty lookup" in lowered
        ):
            return "митническа ставка" if is_bg else "duty rate"
        if (
            "buyer_restrictions_present" in lowered
            or "buyer disposition/use restrictions" in lowered
            or "buyer restrictions" in lowered
        ):
            return (
                "ограничения за използване или препродажба от купувача"
                if is_bg
                else "buyer use or resale restrictions"
            )
        if "restrictions_permissible" in lowered:
            return (
                "потвърждение, че ограниченията не влияят на митническата стойност"
                if is_bg
                else "confirmation that restrictions do not affect customs value"
            )
        if "indeterminable_conditions" in lowered or "indeterminable value" in lowered:
            return (
                "условия на сделката без определима стойност"
                if is_bg
                else "sale conditions with indeterminable value"
            )
        if "resale_proceeds" in lowered or "resale proceeds" in lowered:
            return (
                "приходи от последваща препродажба към продавача"
                if is_bg
                else "resale proceeds accruing to the seller"
            )
        cleaned = self._clean_valuation_internal_text(str(blocker or ""))
        if is_bg and re.search(r"[A-Za-z]{4,}", cleaned):
            return "допълнителни данни за митническата стойност"
        return cleaned

    def _clean_valuation_internal_text(self, text: str) -> str:
        """Remove internal Valuation status codes and field keys from UI text."""

        cleaned = re.sub(r"\b(?:BLOCKED|REQUIRES_MORE_INFO)\s*:\s*", "", text, flags=re.IGNORECASE)
        replacements = {
            "incoterm_named_place": "destination port or place",
            "country_of_origin": "country of origin",
            "invoice_date": "invoice date",
            "invoice_value": "invoice value",
            "base_price": "invoice value",
            "quantity": "quantity",
            "unit": "unit of measure",
            "method_d_data": "Method D data",
            "method_e_data": "Method E data",
            "related_party_justification": "related-party justification",
            "freight_to_eu_border": "freight to the EU border",
        }
        for raw, friendly in replacements.items():
            cleaned = re.sub(raw, friendly, cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\b[a-z]+(?:_[a-z0-9]+)+\b", lambda m: m.group(0).replace("_", " "), cleaned)
        return re.sub(r"\s+", " ", cleaned).strip()

    def _apply_valuation_country_hint(
        self,
        session: SessionState,
        message: str,
    ) -> bool:
        """Apply an explicit country-of-origin fact during Valuation chat."""

        if session.item is None:
            return False
        match = re.search(
            (
                r"\b(?:country of origin|origin country|coo|държава на произход|държавата на произход|страна на произход|страната на произход|държава на производство|страна на производство)"
                r"\s*(?:is|е|=|:|-|–|—)\s+([A-Za-zА-Яа-я][A-Za-zА-Яа-я .'()/-]+?)(?=$|[\r\n.;,]|\s+\d+\.)"
            ),
            message,
            flags=re.IGNORECASE,
        )
        if not match:
            match = re.search(
                (
                    r"\b([A-Za-zА-Яа-я][A-Za-zА-Яа-я .'-]+?)\s+(?:is|е)\s+"
                    r"(?:the\s+)?(?:country of origin|origin country|държава на произход|държавата на произход|страна на произход|страната на произход|държава на производство|страна на производство)"
                    r"(?=$|[\r\n.;,]|\s+\d+\.)"
                ),
                message,
                flags=re.IGNORECASE,
            )
        if not match:
            return False
        country = match.group(1).strip(" \t\r\n'\".,;:")
        country_value = self._normalize_country_reply_value(country)
        if country_value is None:
            country_value = self._normalize_country_reply_value(message[match.start(1) :])
        if country_value is None and re.search(
            r"\b(?:unit|quantity|incoterm|currency|invoice|мерна единица|количество|фактура|валута)\b",
            country,
            flags=re.IGNORECASE,
        ):
            return False
        country_value = country_value or country
        if country_value == session.item.country_of_origin:
            return False
        session.item.country_of_origin = country_value
        session.conversation_context.source_country = country_value
        return True

    def _apply_valuation_country_reply(
        self,
        session: SessionState,
        message: str,
    ) -> bool:
        """Apply a bare country reply when Valuation explicitly asked for origin.

        Args:
            session: Current Valuation chat session.
            message: User reply that may contain only a country name.

        Returns:
            ``True`` when a supported country value was applied.

        Raises:
            None.
        """

        if session.item is None:
            return False
        country = self._parse_bare_country_reply(message)
        if country is None:
            return False
        country_code = self._normalize_country_reply_value(country) or country
        if country_code == session.item.country_of_origin:
            return False
        session.item.country_of_origin = country_code
        session.conversation_context.source_country = country_code
        return True

    @staticmethod
    def _normalize_country_reply_value(value: str) -> str | None:
        """Return a supported ISO country code from chat text.

        Args:
            value: Country name, code, or bilingual parenthetical value.

        Returns:
            ISO alpha-2 country code when recognized, otherwise ``None``.

        Raises:
            None.
        """

        cleaned = value.strip(" \t\r\n'\".,;:")
        if not cleaned:
            return None
        candidates = [cleaned]
        parenthetical = re.search(r"\(([^)]+)\)", cleaned)
        if parenthetical:
            candidates.append(parenthetical.group(1).strip())
            before_parenthetical = cleaned[: parenthetical.start()].strip(" \t\r\n'\".,;:")
            if before_parenthetical:
                candidates.append(before_parenthetical)
        for split_pattern in (r"\s*/\s*", r"\s+\|\s+"):
            candidates.extend(part.strip() for part in re.split(split_pattern, cleaned) if part.strip())
        for fragment in re.split(r"[\r\n.;,]+", cleaned):
            fragment = fragment.strip(" \t\r\n'\".,;:")
            if fragment:
                candidates.append(fragment)
                label_split = re.split(r"\s*(?:=|:|-|–|—)\s*", fragment, maxsplit=1)
                if len(label_split) == 2 and label_split[1].strip():
                    candidates.append(label_split[1].strip())
        candidates = list(dict.fromkeys(reversed(candidates)))
        for candidate in candidates:
            country_code = normalize_country_code(candidate)
            if country_code is not None:
                return country_code
        return None

    def _parse_bare_country_reply(self, message: str) -> str | None:
        """Return a country name from a compact reply, or ``None``.

        Args:
            message: User text from a Valuation turn.

        Returns:
            Cleaned user-facing country text when it resolves to a supported
            country, otherwise ``None``.

        Raises:
            None.
        """

        text = message.strip(" \t\r\n'\".,;:")
        lines = [line.strip(" \t\r\n'\".,;:") for line in message.splitlines() if line.strip(" \t\r\n'\".,;:")]
        if len(lines) > 1:
            last_line = lines[-1]
            if len(last_line) <= 80 and not re.search(r"\d", last_line):
                if self._normalize_country_reply_value(last_line) is not None:
                    return last_line
        if not text or len(text) > 80 or re.search(r"\d", text):
            return None
        if re.search(
            r"\b(?:yes|no|да|не|incoterm|invoice|currency|date|freight|insurance|стойност|фактура)\b",
            text,
            flags=re.IGNORECASE,
        ):
            return None
        phrase_patterns = (
            r"\b(?:the\s+)?(?:goods|products|items|стоките)\s+(?:are|were|са)?\s*(?:from|made\s+in|произведени\s+в|от)\s+([A-Za-zА-Яа-я][A-Za-zА-Яа-я\s.'-]+)$",
            r"\b(?:made\s+in|manufactured\s+in|produced\s+in|произведени\s+в|произведено\s+в)\s+([A-Za-zА-Яа-я][A-Za-zА-Яа-я\s.'-]+)$",
            r"\b(?:from|от|във|в)\s+([A-Za-zА-Яа-я][A-Za-zА-Яа-я\s.'-]+)$",
        )
        for pattern in phrase_patterns:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                candidate = match.group(1).strip(" \t\r\n'\".,;:")
                if self._normalize_country_reply_value(candidate) is not None:
                    return candidate
        cleaned = re.sub(r"^(?:in|from|made\s+in|произведени\s+в|произход\s+от|от|във|в)\s+", "", text, flags=re.IGNORECASE)
        cleaned = cleaned.strip(" \t\r\n'\".,;:")
        if not cleaned or self._normalize_country_reply_value(cleaned) is None:
            return None
        return cleaned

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

        named_place = self._parse_incoterm_named_place(
            message,
            incoterm or analysis.incoterm,
        )
        if named_place is not None and named_place != analysis.incoterm_named_place:
            update_data["incoterm_named_place"] = named_place
            changed_fields.append("incoterm_named_place")

        quantity, unit = self._parse_quantity_and_unit(message)
        if quantity is not None and quantity != analysis.quantity:
            update_data["quantity"] = quantity
            changed_fields.append("quantity")
        if unit is not None and unit != analysis.unit:
            update_data["unit"] = unit
            changed_fields.append("unit")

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

        effective_base = update_data.get("base_price", analysis.base_price)
        effective_additions = update_data.get("detected_additions", analysis.detected_additions)
        if (
            analysis.invoice_total_payable is None
            and effective_base is not None
            and any(field in changed_fields for field in ("freight", "insurance", "assists", "royalties"))
        ):
            additions_total = sum(
                float(value)
                for value in effective_additions.values()
                if value is not None and float(value) > 0
            )
            if additions_total > 0:
                update_data["invoice_total_payable"] = round(float(effective_base) + additions_total, 2)
                if analysis.invoice_total_includes_tax is None:
                    update_data["invoice_total_includes_tax"] = False

        related_party = self._parse_related_party(message)
        if related_party is not None and related_party != analysis.is_related_party:
            update_data["is_related_party"] = related_party
            changed_fields.append("related_party")

        commercial_level = self._parse_commercial_level(message)
        if commercial_level is not None and commercial_level != analysis.commercial_level:
            update_data["commercial_level"] = commercial_level
            changed_fields.append("commercial_level")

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

        currency_aliases = self._currency_aliases()
        candidates = self._money_currency_candidates(message)
        invoice_terms = self._invoice_value_amount_terms()
        non_invoice_terms = (
            *VALUATION_FIELD_TERMS["freight"],
            *VALUATION_FIELD_TERMS["insurance"],
            *VALUATION_FIELD_TERMS["assists"],
            *VALUATION_FIELD_TERMS["royalties"],
        )

        for amount, raw_currency, start, end in candidates:
            if self._same_clause_has_terms(message, start, end, invoice_terms):
                return amount, raw_currency

        if any(
            self._same_clause_has_terms(message, start, end, non_invoice_terms)
            for _amount, _currency, start, end in candidates
        ):
            return None, self._parse_explicit_invoice_currency(message, currency_aliases)

        if candidates:
            for amount, raw_currency, _start, _end in candidates:
                if raw_currency is not None:
                    return amount, raw_currency

        return None, self._parse_explicit_invoice_currency(message, currency_aliases)

    @staticmethod
    def _currency_aliases() -> dict[str, str]:
        """Return currency aliases accepted in deterministic chat parsing."""

        return {
            "EURO": "EUR",
            "EUROS": "EUR",
            "ЕВРО": "EUR",
            "€": "EUR",
            "DOLLAR": "USD",
            "DOLLARS": "USD",
            "$": "USD",
            "LEV": "BGN",
            "LEVA": "BGN",
            "ЛЕВ": "BGN",
            "ЛЕВА": "BGN",
            "ЛВ": "BGN",
        }

    @staticmethod
    def _invoice_value_amount_terms() -> tuple[str, ...]:
        """Return labels specific enough to identify invoice-value amounts."""

        return (
            "invoice value",
            "total invoice value",
            "base price",
            "goods value",
            "invoice total",
            "стойност по фактурата",
            "стойност по фактура",
            "фактурна стойност",
            "стойност на фактурата",
            "стойност на фактура",
            "обща стойност",
            "сума",
            "сума по фактурата",
            "сума по фактура",
        )

    def _money_currency_candidates(self, message: str) -> list[tuple[float, str | None, int, int]]:
        """Return money amount candidates with optional normalized currency."""

        currency_aliases = self._currency_aliases()
        currency_or_alias_pattern = self._currency_or_alias_pattern(currency_aliases)
        amount_pattern = self._amount_pattern()
        candidates: list[tuple[float, str | None, int, int]] = []
        seen_spans: set[tuple[int, int]] = set()

        patterns = (
            rf"(?P<amount>{amount_pattern})\s*(?P<currency>{currency_or_alias_pattern})(?=$|\W)",
            rf"(?P<currency>{currency_or_alias_pattern})\s*(?P<amount>{amount_pattern})(?=$|\W)",
        )
        for pattern in patterns:
            for match in re.finditer(pattern, message, flags=re.IGNORECASE):
                parsed = self._parse_amount_text(match.group("amount"))
                if parsed is None:
                    continue
                span = (match.start("amount"), match.end("amount"))
                if span in seen_spans:
                    continue
                seen_spans.add(span)
                candidates.append(
                    (
                        parsed,
                        self._normalize_currency_token(match.group("currency"), currency_aliases),
                        match.start("amount"),
                        match.end("amount"),
                    )
                )

        if candidates:
            return sorted(candidates, key=lambda candidate: candidate[2])

        for match in re.finditer(amount_pattern, message, flags=re.IGNORECASE):
            parsed = self._parse_amount_text(match.group(0))
            if parsed is None:
                continue
            candidates.append((parsed, None, match.start(), match.end()))
        return candidates

    @staticmethod
    def _amount_pattern() -> str:
        """Return the numeric amount regex used by valuation chat parsing."""

        return r"\d{1,3}(?:[\s,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"

    @staticmethod
    def _parse_amount_text(value: str) -> float | None:
        """Parse a localized amount string into a float."""

        cleaned = value.strip().replace(" ", "")
        if "," in cleaned and "." not in cleaned:
            before, after = cleaned.rsplit(",", 1)
            if 1 <= len(after) <= 2:
                cleaned = f"{before}.{after}"
            else:
                cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(",", "")
        try:
            return float(cleaned)
        except ValueError:
            return None

    @staticmethod
    def _currency_or_alias_pattern(currency_aliases: dict[str, str]) -> str:
        """Return a regex alternation for ISO currencies and supported aliases."""

        tokens = sorted([*CURRENCY_CODES, *currency_aliases.keys()], key=len, reverse=True)
        return "|".join(re.escape(token) for token in tokens)

    @staticmethod
    def _normalize_currency_token(token: str | None, aliases: dict[str, str]) -> str | None:
        """Normalize a currency token or alias to an ISO code."""

        if token is None:
            return None
        normalized = token.strip().upper()
        return aliases.get(normalized, normalized if normalized in CURRENCY_CODES else None)

    def _parse_explicit_invoice_currency(
        self,
        message: str,
        currency_aliases: dict[str, str],
    ) -> str | None:
        """Parse currency only when it is not merely attached to a labelled cost."""

        currency_terms = (
            "currency",
            "invoice currency",
            "валута",
            "валутата",
            "валута на фактурата",
            "валутата на фактурата",
        )
        currency_or_alias_pattern = self._currency_or_alias_pattern(currency_aliases)
        for match in re.finditer(currency_or_alias_pattern, message, flags=re.IGNORECASE):
            if self._near_terms(message, match.start(), match.end(), currency_terms):
                return self._normalize_currency_token(match.group(0), currency_aliases)

        upper = message.upper()
        currency_pattern = "|".join(CURRENCY_CODES)
        negated = set(re.findall(rf"\bNOT\s+({currency_pattern})\b", upper))
        currencies = [
            cur for cur in re.findall(rf"\b({currency_pattern})\b", upper) if cur not in negated
        ]
        if len(currencies) == 1 and not any(
            term in _normalize_turn_text(message)
            for term in (
                *VALUATION_FIELD_TERMS["freight"],
                *VALUATION_FIELD_TERMS["insurance"],
                *VALUATION_FIELD_TERMS["assists"],
                *VALUATION_FIELD_TERMS["royalties"],
            )
        ):
            return currencies[0]
        return None

    @staticmethod
    def _near_terms(
        message: str,
        start: int,
        end: int,
        terms: tuple[str, ...],
        *,
        radius: int = 48,
    ) -> bool:
        """Return whether any term occurs near a matched value."""

        window_start = max(start - radius, 0)
        window_end = min(end + radius, len(message))
        window = _normalize_turn_text(message[window_start:window_end])
        return any(term.casefold() in window for term in terms)

    @staticmethod
    def _same_clause_has_terms(
        message: str,
        start: int,
        end: int,
        terms: tuple[str, ...],
    ) -> bool:
        """Return whether any term occurs in the same clause as a value."""

        for clause_start, clause_end in ConversationHandler._clause_spans(message):
            if clause_start <= start and end <= clause_end:
                clause = _normalize_turn_text(message[clause_start:clause_end])
                return any(term.casefold() in clause for term in terms)
        return False

    @staticmethod
    def _clause_spans(message: str) -> list[tuple[int, int]]:
        """Return spans for punctuation- or conjunction-delimited clauses."""

        spans: list[tuple[int, int]] = []
        last_end = 0
        for match in re.finditer(r"[.;\n]+|,\s+(?=[A-Za-zА-Яа-я])|\s+(?:and|и)\s+", message, flags=re.IGNORECASE):
            spans.append((last_end, match.start()))
            last_end = match.end()
        spans.append((last_end, len(message)))
        return spans

    def _parse_invoice_date(self, message: str) -> str | None:
        """Parse an invoice date in common numeric or natural-language forms."""

        iso = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", message)
        if iso:
            return iso.group(1)
        slash = re.search(r"\b(\d{2})/(\d{2})/(20\d{2})\b", message)
        if slash:
            day, month, year = slash.groups()
            return f"{year}-{month}-{day}"
        parsed = parse_valuation_date(message)
        if parsed is not None:
            return parsed.isoformat()
        return None

    def _parse_incoterm(self, message: str) -> str | None:
        """Parse an Incoterm from text."""

        upper = message.upper()
        for incoterm in INCOTERMS:
            if re.search(rf"\b{incoterm}\b", upper):
                return incoterm
        return None

    def _parse_incoterm_named_place(
        self,
        message: str,
        incoterm: str | None = None,
    ) -> str | None:
        """Parse a destination port/place named with the Incoterm."""

        label_patterns = (
            r"(?:i?n?coterm[_\s-]*named[_\s-]*place|named\s+place)",
            r"(?:destination\s+(?:port|place|airport|city)|port\s+of\s+destination)",
            r"(?:port|airport|destination)",
            r"(?:място\s+по\s+incoterm|място\s+по\s+инкотерм|посочено\s+място|местоназначение|пристанище\s+на\s+доставка|място\s+на\s+доставка|пристанище|порт|летище)",
        )
        for label in label_patterns:
            match = re.search(
                rf"\b{label}\s*(?:is|е|=|:|-|–|—)?\s+([A-Za-zА-Яа-я][A-Za-zА-Яа-я\s.'/-]+?)(?=$|[.;,]|\s+\d+\.)",
                message,
                flags=re.IGNORECASE,
            )
            if match:
                return self._clean_incoterm_place(match.group(1))

        if incoterm:
            match = re.search(
                rf"\b{re.escape(incoterm)}\b\s+(?:to\s+|до\s+)?([A-Za-zА-Яа-я][A-Za-zА-Яа-я\s.'/-]+?)(?=$|[.;,]|\s+\d+\.)",
                message,
                flags=re.IGNORECASE,
            )
            if match:
                return self._clean_incoterm_place(match.group(1))
            stripped = message.strip()
            if (
                2 <= len(stripped) <= 80
                and not re.search(r"\d", stripped)
                and not self._looks_like_valuation_fact_reply(stripped)
                and self._parse_bare_country_reply(stripped) is None
            ):
                return self._clean_incoterm_place(stripped)
        return None

    @staticmethod
    def _looks_like_valuation_fact_reply(value: str) -> bool:
        """Return whether text looks like a non-place valuation fact."""

        return bool(
            re.search(
                (
                    r"\b(?:yes|no|да|не|country|origin|currency|invoice|date|incoterm|"
                    r"quantity|qty|unit|units|pieces|pcs|freight|transport|shipping|"
                    r"insurance|value|price|amount|commercial|wholesale|retail|"
                    r"държава|произход|валута|фактура|дата|количество|кол-во|"
                    r"мерна\s+единица|единици|брой|бройка|бройки|броя|стоките|"
                    r"транспорт|застраховка|стойност|сума|продажба)\b"
                ),
                value,
                flags=re.IGNORECASE,
            )
        )

    def _clean_incoterm_place(self, value: str) -> str | None:
        """Return a normalized Incoterm named place, or None for non-place text."""

        cleaned = re.sub(
            (
                r"\b(?:country of origin|origin country|държава на произход|"
                r"държавата на произход|страна на произход|страната на произход|"
                r"държава на производство|страна на производство|"
                r"invoice date|incoterm|currency|quantity|unit|freight|insurance|"
                r"количество|мерна\s+единица|единици|транспорт|застраховка)\b.*$"
            ),
            "",
            value,
            flags=re.IGNORECASE,
        ).strip(" \t\r\n'\".,;:")
        cleaned = re.sub(r"^(?:in|at|to|до|във|в)\s+", "", cleaned, flags=re.IGNORECASE).strip(" \t\r\n'\".,;:")
        if not cleaned:
            return None
        normalized_aliases = {
            "бургас": "Burgas",
            "bourgas": "Burgas",
            "burgas": "Burgas",
            "варна": "Varna",
            "varna": "Varna",
            "софия": "Sofia",
            "sofia": "Sofia",
            "пловдив": "Plovdiv",
            "plovdiv": "Plovdiv",
        }
        alias = normalized_aliases.get(cleaned.casefold())
        if alias:
            return alias
        if cleaned.upper() in INCOTERMS or cleaned.upper() in CURRENCY_CODES:
            return None
        if self._parse_bare_country_reply(cleaned) is not None:
            return None
        if self._looks_like_valuation_fact_reply(cleaned):
            return None
        return cleaned

    def _parse_quantity_and_unit(self, message: str) -> tuple[float | None, str | None]:
        """Parse quantity and unit from a valuation correction turn.

        Args:
            message: User message containing missing valuation facts.

        Returns:
            Tuple of quantity and unit when present.

        Raises:
            None.
        """

        quantity_terms = (
            "quantity",
            "qty",
            "количество",
            "кол-во",
            "брой",
            "бройки",
            "броя",
        )
        unit_pattern = r"[A-Za-zА-Яа-я][A-Za-zА-Яа-я./-]*"
        amount_pattern = self._amount_pattern()
        quantity_label = (
            r"(?:quantity|qty|unit\s+count|количество|кол-во|брой|бройки|броя)"
            r"(?:\s+(?:of\s+(?:the\s+)?(?:goods|items|products)|"
            r"на\s+(?:стоките|артикулите|продуктите)))?"
        )
        quantity: float | None = None
        unit: str | None = None

        match = re.search(
            rf"\b{quantity_label}\s*(?:is|е|=|:|-|–|—)?\s*({amount_pattern})(?:\s+({unit_pattern}))?",
            message,
            flags=re.IGNORECASE,
        )
        if match:
            quantity = self._parse_amount_text(match.group(1))
            unit = self._clean_valuation_unit(match.group(2)) if match.group(2) else None

        unit_label = r"(?:unit\s+of\s+measure|measure\s+unit|uom|unit|units|мерна\s+единица|единици|мярка)"
        unit_match = re.search(
            rf"\b{unit_label}\s*(?:is|е|=|:|-|–|—)?\s*({unit_pattern})",
            message,
            flags=re.IGNORECASE,
        )
        if unit_match:
            unit = unit or self._clean_valuation_unit(unit_match.group(1))

        if quantity is not None or unit is not None:
            return quantity, unit

        unit_only_after_quantity_label = re.search(
            rf"\b{quantity_label}\s*(?:is|е|=|:|-|–|—)\s*({unit_pattern})(?=$|[\s.;,])",
            message,
            flags=re.IGNORECASE,
        )
        if unit_only_after_quantity_label:
            return None, self._clean_valuation_unit(unit_only_after_quantity_label.group(1))

        unit_aliases = (
            "pcs",
            "pieces",
            "piece",
            "units",
            "unit",
            "бр",
            "бр.",
            "брой",
            "бройка",
            "броя",
            "бройки",
            "kg",
            "кг",
            "m",
            "метра",
        )
        unit_alternation = "|".join(re.escape(unit) for unit in sorted(unit_aliases, key=len, reverse=True))
        match = re.search(
            rf"\b({amount_pattern})\s*({unit_alternation})\b",
            message,
            flags=re.IGNORECASE,
        )
        if match and any(term in _normalize_turn_text(message) for term in quantity_terms):
            return self._parse_amount_text(match.group(1)), self._clean_valuation_unit(match.group(2))
        return None, None

    @staticmethod
    def _clean_valuation_unit(value: str | None) -> str | None:
        """Return a compact unit label for valuation facts.

        Args:
            value: Raw unit token from chat text.

        Returns:
            Normalized unit text when present.

        Raises:
            None.
        """

        if value is None:
            return None
        cleaned = value.strip(" \t\r\n'\".,;:").casefold()
        if not cleaned:
            return None
        aliases = {
            "бр": "бройки",
            "бр.": "бройки",
            "броя": "бройки",
            "брой": "бройки",
            "бройка": "бройка",
            "бройки": "бройки",
            "pieces": "pcs",
            "piece": "pcs",
            "units": "pcs",
            "unit": "pcs",
            "pcs.": "pcs",
        }
        return aliases.get(cleaned, cleaned)

    def _parse_amount_for_terms(
        self,
        message: str,
        terms: tuple[str, ...],
    ) -> float | None:
        """Parse a monetary amount near one of the given valuation terms."""

        normalized_terms = tuple(term.casefold() for term in terms)
        normalized = _normalize_turn_text(message)
        if not any(term in normalized for term in normalized_terms):
            return None

        clauses = re.split(r"[.;\n]+|,\s+(?=[A-Za-zА-Яа-я])|\s+(?:and|и)\s+", message, flags=re.IGNORECASE)
        for clause in clauses:
            clause_normalized = _normalize_turn_text(clause)
            if not any(term in clause_normalized for term in normalized_terms):
                continue
            for match in re.finditer(self._amount_pattern(), clause, flags=re.IGNORECASE):
                parsed = self._parse_amount_text(match.group(0))
                if parsed is not None:
                    return parsed

        for amount, _currency, start, end in self._money_currency_candidates(message):
            if self._near_terms(message, start, end, terms):
                return amount
        return None

    def _parse_related_party(self, message: str) -> bool | None:
        """Parse related-party correction facts."""

        normalized = _normalize_turn_text(message)
        if "not related" in normalized or "unrelated" in normalized:
            return False
        if "related" in normalized or "transfer pricing" in normalized:
            return True
        return None

    def _parse_commercial_level(self, message: str) -> str | None:
        """Parse transaction commercial level from broker shorthand."""

        normalized = _normalize_turn_text(message)
        if re.search(r"\b(end[\s-]?user|consumer)\b", normalized):
            return "end_user"
        if re.search(r"\b(retailer|retail|retailer sale|retail sale)\b", normalized):
            return "retail"
        if re.search(r"\b(distributor|distribution)\b", normalized):
            return "distributor"
        if re.search(r"\b(wholesaler|wholesale)\b", normalized):
            return "wholesale"
        if "краен потребител" in normalized:
            return "end_user"
        if "търговец на дребно" in normalized or "продажба на дребно" in normalized:
            return "retail"
        if "дистрибутор" in normalized or "прекупвач" in normalized or "препродажба" in normalized:
            return "distributor"
        if (
            "търговец на едро" in normalized
            or "продажба на едро" in normalized
            or re.search(r"\bпродажба\s*(?:=|:|-|–|—)?\s*на\s+едро\b", normalized)
        ):
            return "wholesale"
        if re.search(r"\b(reseller|resale)\b", normalized):
            return "distributor"
        return None

    def _clear_invoice_missing_fields(
        self,
        missing_fields: list[str],
        changed_fields: list[str],
    ) -> list[str]:
        """Remove missing-field prompts satisfied by corrected valuation facts."""

        clear_terms = {
            "invoice_value": (
                "total invoice value",
                "invoice value",
                "base price",
                "стойност по фактура",
                "фактурна стойност",
                "сума по фактура",
            ),
            "currency": ("currency",),
            "invoice_date": ("invoice date", "date", "дата на фактура"),
            "incoterm": ("incoterm",),
            "incoterm_named_place": (
                "incoterm_named_place",
                "incoterm named place",
                "named place",
                "destination port",
                "destination place",
                "място по incoterm",
                "място по инкотерм",
                "посочено място",
                "местоназначение",
            ),
            "country_of_origin": (
                "country_of_origin",
                "country of origin",
                "origin country",
                "държава на произход",
                "страна на произход",
                "държава на производство",
                "страна на производство",
            ),
            "quantity": ("quantity", "qty", "количество", "брой", "бройки", "броя"),
            "unit": ("unit", "unit of measure", "measure unit", "мерна единица", "брой", "бройки", "броя"),
            "commercial_level": (
                "commercial level",
                "market level",
                "sale level",
                "retail",
                "wholesale",
                "distributor",
                "end user",
                "прекупвач",
                "препродажба",
            ),
            "freight": ("freight", "transport", "транспорт", "навло", "превоз"),
            "insurance": ("insurance", "застраховка"),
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
        country_changed = self._apply_valuation_country_hint(session, message)
        if country_changed and session.invoice_analysis is not None:
            session.invoice_analysis = session.invoice_analysis.model_copy(
                update={
                    "missing_fields": self._clear_invoice_missing_fields(
                        session.invoice_analysis.missing_fields,
                        ["country_of_origin"],
                    )
                }
            )
        intent = _current_turn_intent(session, message, "valuation")
        if self._is_valuation_fresh_start(message):
            return self._valuation_fresh_start_response(session)
        if intent.turn_type == "disagreement_only" and session.valuation is not None:
            return self._build_valuation_disagreement_response(session, intent)

        if session.valuation_substage == ValuationSubStage.ASK_ORIGIN_COUNTRY:
            if not country_changed:
                country_changed = self._apply_valuation_country_reply(session, message)
            if country_changed:
                return await self._continue_valuation_after_country_update(session, message)
            return self._ask_for_origin_country_from_scratch(session)

        if session.valuation_substage == ValuationSubStage.ASK_ORIGIN_COUNTRY_CONFIRM:
            return await self._handle_valuation_origin_country_confirmation(
                session,
                message,
            )

        if session.invoice_analysis is not None and intent.turn_type != "disagreement_only":
            revised_response = await self._handle_valuation_revision(
                session,
                message,
                intent,
                country_changed=country_changed,
            )
            if revised_response is not None:
                return revised_response

        pending_documents = (
            session.pending_valuation_documents
            or self._valuation_pending_from_shared(session)
        )
        if self._is_valuation_upload_more(message):
            if pending_documents is not None:
                session.pending_valuation_documents = pending_documents
            return self._valuation_upload_more_response(session)
        if pending_documents is not None and not session.invoice_analysis:
            if (
                self._is_valuation_document_continue(message)
                or message.strip().casefold() in {"continue", "proceed", "calculate", "продължи"}
            ):
                if self._is_valuation_mismatch_override(message):
                    pending_documents = pending_documents.model_copy(
                        update={"mismatch_acknowledged": True}
                    )
                return await self._analyze_pending_valuation_documents(
                    session,
                    pending_documents,
                )
            if (
                self._is_valuation_carryover_request(message)
                or "Uploaded valuation documents:" in message
            ):
                return self._valuation_document_intake_response(
                    session,
                    pending_documents,
                )
        if (
            pending_documents is None
            and not session.invoice_analysis
            and self._is_valuation_carryover_request(message)
        ):
            return self._valuation_document_intake_response(
                session,
                PendingValuationDocuments(),
            )

        # --- Handle Method D/E substage data collection ---
        current_substage = session.valuation_substage

        if current_substage == ValuationSubStage.ASK_METHOD_D:
            return await self._handle_method_d_substage(session, message)

        if current_substage == ValuationSubStage.ASK_METHOD_E:
            return await self._handle_method_e_substage(session, message)

        if current_substage == ValuationSubStage.ASK_TRANSFER_PRICING:
            return await self._handle_transfer_pricing_substage(session, message)

        if current_substage == ValuationSubStage.ASK_SALE_FOR_EXPORT:
            return await self._handle_sale_for_export_check(session, message)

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
            analysis, _changed_fields = self._merge_invoice_analysis_correction(
                analysis,
                message,
            )
            session.invoice_analysis = analysis
            self._sync_invoice_analysis_missing_fields(session)
            analysis = session.invoice_analysis or analysis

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

            question = self._localized_valuation_clarification_questions(
                question,
                analysis,
                session,
                include_origin_question=not bool(session.item.country_of_origin),
            )

            ledger_message = self._valuation_fact_ledger_response(session, question)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=ledger_message,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=ledger_message,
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
            prompt = self._valuation_structural_prompt(ValueError(str(e)), session.language)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=prompt,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
            )
        except ValueError as e:
            prompt = self._valuation_structural_prompt(e, session.language)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=prompt,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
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
                    msg = self._valuation_structural_prompt(
                        ValueError("invoice value could not be determined from the document"),
                        session.language,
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
                    msg = self._valuation_structural_prompt(
                        ValueError("invoice currency could not be determined from the document"),
                        session.language,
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
                    msg = self._valuation_structural_prompt(
                        ValueError("invoice date could not be determined from the document"),
                        session.language,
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
                canonical_analysis = session.invoice_analysis.model_copy(
                    update={"invoice_date": invoice_date.isoformat()}
                )
                val_input = ValuationCanonicalFacts.from_invoice_analysis(
                    canonical_analysis
                ).to_input()
            else:
                # No analysis at all — ask for the invoice value
                msg = self._valuation_structural_prompt(
                    ValueError("invoice value could not be determined from the document"),
                    session.language,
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
        self._apply_valuation_context_to_input(session, val_input)

        # Sync back to context for the formatter
        session.conversation_context.invoice_value = float(val_input.base_price)
        session.conversation_context.currency = val_input.currency
        session.conversation_context.incoterm = val_input.incoterm
        session.conversation_context.freight_to_eu_border = val_input.freight_to_eu_border
        session.conversation_context.freight_internal_eu = val_input.freight_internal_eu
        session.conversation_context.insurance_cost = val_input.insurance_cost
        self._sync_invoice_analysis_missing_fields(session)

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
            prompt = self._valuation_structural_prompt(e, session.language)
            return AssistantResponse(
                stage=SessionStage.VALUATION,
                message=prompt,
                classification=session.classification,
                ecj_rulings=session.ecj_rulings,
                origin=session.origin,
                needs_input=True,
                input_prompt=prompt,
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
                message=self._valuation_result_prompt(val_result, session.language),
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
                message=self._valuation_result_prompt(val_result, session.language),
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

        attach_valuation = val_result.valuation_method != "Requires More Information"
        if attach_valuation:
            session.valuation = val_result
        session.stage = SessionStage.VALUATION
        if self._valuation_result_needs_country(val_result):
            session.valuation_substage = ValuationSubStage.ASK_ORIGIN_COUNTRY
        elif self._valuation_result_needs_sale_for_export(val_result):
            session.valuation_substage = ValuationSubStage.ASK_SALE_FOR_EXPORT
        details = list(dict.fromkeys([
            *val_result.missing_information,
            *val_result.calculation_blockers,
        ]))
        detail_text = "; ".join(details)
        prompt = self._valuation_result_prompt(val_result, session.language, detail_text=detail_text)
        message = self._valuation_fact_ledger_response(
            session,
            prompt,
            blockers=list(val_result.calculation_blockers),
        )
        return AssistantResponse(
            stage=SessionStage.VALUATION,
            message=message,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            valuation=val_result if attach_valuation else None,
            needs_input=True,
            input_prompt=prompt,
        )

    def _valuation_result_needs_country(self, val_result: ValuationResult) -> bool:
        """Return whether a Valuation result is blocked by missing origin country.

        Args:
            val_result: Result returned from the valuation service.

        Returns:
            ``True`` when country of origin is one of the unresolved facts.

        Raises:
            None.
        """

        details = [*val_result.missing_information, *val_result.calculation_blockers]
        return any(
            "country_of_origin" in str(detail).casefold()
            or "country of origin" in str(detail).casefold()
            for detail in details
        )

    def _valuation_result_needs_sale_for_export(self, val_result: ValuationResult) -> bool:
        """Return whether a Valuation result needs sale-for-export confirmation.

        Args:
            val_result: Result returned from the valuation service.

        Returns:
            ``True`` when Method A sale-for-export confirmation is unresolved.

        Raises:
            None.
        """

        details = [*val_result.missing_information, *val_result.calculation_blockers]
        return any(
            "sale_for_export" in str(detail).casefold()
            or "sale for export" in str(detail).casefold()
            for detail in details
        )

    def _valuation_result_prompt(
        self,
        val_result: ValuationResult,
        language: str,
        *,
        detail_text: str = "",
    ) -> str:
        """Return a natural chat prompt for a non-final valuation result."""

        raw_prompt = val_result.fallback_reason or detail_text
        if raw_prompt:
            return self._valuation_structural_prompt(ValueError(raw_prompt), language)
        if (language or "").lower() == "bg":
            return "Тази митническа стойност има нужда от преглед, преди да бъде готова за подаване."
        return "This valuation needs review before a filing-ready customs value can be finalised."
