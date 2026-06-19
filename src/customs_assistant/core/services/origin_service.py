"""Canonical origin application service for chat and batch adapters."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Protocol

from customs_assistant.core.models import (
    ConfidenceLevel,
    DecisionFinality,
    OriginEvidenceChecklistView,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
    ReviewerOverride,
)
from customs_assistant.core.origin_evidence import (
    has_claimed_transport_or_non_manipulation_evidence,
    has_confirmed_transport_or_non_manipulation_evidence,
)
from customs_assistant.origin.engine import OriginEngine

logger = logging.getLogger(__name__)


class OriginDeterminationEngine(Protocol):
    """Protocol for origin engines wrapped by the service."""

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Return an origin flow result for a canonical request."""


class OriginService:
    """Shared production-finality service for origin decisions.

    Args:
        engine: Optional origin engine implementation. When omitted, the
            service owns the configured ``OriginEngine`` instance.

    Returns:
        A service that Chat and Batch can call with ``OriginRequest``.

    Raises:
        None.
    """

    def __init__(self, engine: OriginDeterminationEngine | None = None) -> None:
        self.engine = engine or OriginEngine()

    @classmethod
    def apply_finality_to_flow(
        cls,
        result: OriginFlowResult,
        request: OriginRequest,
    ) -> OriginFlowResult:
        """Apply production finality without constructing an origin engine.

        Args:
            result: Origin flow result from a canonical or declaration adapter.
            request: Canonical request facts used to validate evidence gates.

        Returns:
            Finality-annotated origin flow result.

        Raises:
            None.
        """

        service = cls.__new__(cls)
        return service.apply_finality(result, request)

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Run origin determination and apply production finality gates.

        Args:
            request: Canonical origin request built by a workflow adapter.

        Returns:
            Origin flow result annotated with finality, preference eligibility,
            blockers, and required evidence.

        Raises:
            Exceptions raised by the wrapped engine.
        """

        result = await self.engine.determine_origin(request)
        return self.apply_finality(result, request)

    async def query(
        self,
        hs_code: str,
        question: str,
        language: str = "en",
    ) -> OriginResult:
        """Run a lightweight origin query through the owned engine.

        Args:
            hs_code: HS or TARIC code to query.
            question: User's origin question.
            language: Response language code.

        Returns:
            Raw origin query result from the engine.

        Raises:
            AttributeError: If the wrapped test double does not implement
                the lightweight query surface.
        """

        query = getattr(self.engine, "query")
        return await query(hs_code, question, language=language)

    def apply_finality(
        self,
        result: OriginFlowResult,
        request: OriginRequest,
    ) -> OriginFlowResult:
        """Apply strict finality gates to an engine result.

        Args:
            result: Origin result returned by the engine.
            request: Canonical request that produced the result.

        Returns:
            The same result object with production contract fields populated.

        Raises:
            None.
        """

        decision_channel = request.origin_decision_channel
        blockers: list[str] = list(result.blocking_reasons)
        required_evidence: list[str] = list(result.required_evidence)
        legal_basis: list[str] = list(result.legal_basis)
        if result.origin_result is not None:
            legal_basis.extend(result.origin_result.legal_basis)
        finality: DecisionFinality
        preference_eligible: bool | None
        filing_blockers: list[str] = []
        filing_required_evidence: list[str] = []

        if result.status == "preferential":
            filing_blockers = self._preferential_blockers(result, request)
            filing_required_evidence = self._preferential_required_evidence(result, request)

        evidence_pack = result.origin_evidence_pack
        if evidence_pack is not None:
            result.filing_readiness = evidence_pack.readiness
        result.filing_blocking_reasons = self._dedupe(filing_blockers)
        result.filing_required_evidence = self._dedupe(filing_required_evidence)

        if result.status == "preferential":
            finality = "final"
            preference_eligible = True
            if decision_channel == "chat_advisory":
                advisory_blockers = self._advisory_blockers(result, request)
                advisory_required_evidence = self._advisory_required_evidence(result, request)
                if advisory_blockers or advisory_required_evidence:
                    blockers.extend(advisory_blockers)
                    required_evidence.extend(advisory_required_evidence)
                    finality = "requires_input"
                    preference_eligible = None
                    result.status = "requires_more_info"
                    result.next_field = result.next_field or (
                        required_evidence[0] if required_evidence else result.next_field
                    )
                    result.next_question = result.next_question or self._advisory_next_question(
                        request,
                        required_evidence,
                    )
                    result.advisory_origin_status = "needs_more_facts"
                else:
                    result.advisory_origin_status = "likely_qualifies"
                    result.explanation = self._advisory_preferential_explanation(result)
            else:
                blockers.extend(filing_blockers)
                required_evidence.extend(filing_required_evidence)
            if decision_channel != "chat_advisory" and (blockers or required_evidence):
                finality = "requires_input"
                preference_eligible = None
                result.status = "requires_more_info"
                result.next_field = result.next_field or required_evidence[0] if required_evidence else result.next_field
                result.next_question = result.next_question or self._next_question(
                    required_evidence,
                    request.language,
                )
        elif result.status in {"non_preferential", "no_agreement", "conditions_not_met"}:
            finality = "final"
            preference_eligible = False
            result.advisory_origin_status = "does_not_qualify"
        elif result.status == "conditions_met_need_proof":
            finality = "requires_input"
            preference_eligible = None
            result.advisory_origin_status = "needs_more_facts"
            self._append_once(blockers, "valid proof of origin is required before preferential duty can be applied")
            self._append_once(required_evidence, "proof_of_origin_available")
        else:
            finality = result.finality if result.finality in {"requires_review", "blocked"} else "requires_input"
            preference_eligible = None
            result.advisory_origin_status = result.advisory_origin_status or "needs_more_facts"
            if result.next_field:
                self._append_once(required_evidence, result.next_field)

        annex_blocker = self._annex_22_01_blocker(result)
        if annex_blocker:
            if decision_channel == "chat_advisory":
                self._append_once(result.filing_blocking_reasons, annex_blocker)
            else:
                self._append_once(blockers, annex_blocker)
                finality = "requires_review"
                if preference_eligible is True:
                    preference_eligible = None

        coverage_blocker = self._coverage_blocker(result.origin_result)
        if coverage_blocker:
            if decision_channel == "chat_advisory":
                self._append_once(result.filing_blocking_reasons, coverage_blocker)
            else:
                self._append_once(blockers, coverage_blocker)
                finality = "requires_review"
                if preference_eligible is True:
                    preference_eligible = None

        llm_only_blocker = self._llm_only_psr_blocker(result.origin_result)
        if llm_only_blocker:
            if decision_channel == "chat_advisory":
                self._append_once(result.filing_blocking_reasons, llm_only_blocker)
            else:
                self._append_once(blockers, llm_only_blocker)
                finality = "requires_review"
                if preference_eligible is True:
                    preference_eligible = None

        result.finality = finality
        result.preference_eligible = preference_eligible
        result.blocking_reasons = self._dedupe(blockers)
        result.required_evidence = self._dedupe(required_evidence)
        result.filing_blocking_reasons = self._dedupe(result.filing_blocking_reasons)
        result.filing_required_evidence = self._dedupe(result.filing_required_evidence)
        result.legal_basis = self._dedupe(legal_basis)
        if not result.decision_id and result.origin_result is not None:
            result.decision_id = result.origin_result.decision_id
        if not result.decision_id and result.non_preferential_result is not None:
            result.decision_id = result.non_preferential_result.decision_id
        self._apply_to_origin_result(result.origin_result, result)
        logger.info("Origin finality resolved: status=%s finality=%s", result.status, result.finality)
        return result

    def apply_reviewer_override(
        self,
        result: OriginFlowResult,
        override: ReviewerOverride,
    ) -> OriginFlowResult:
        """Apply an auditable closed-list reviewer override to origin.

        Args:
            result: Finality-annotated origin flow result.
            override: Reviewer override to apply.

        Returns:
            The same result object with override metadata and finality updated.

        Raises:
            ValueError: If the override is expired, out of scope, or not
                applicable to the result's current blockers.
        """

        if override.expiry is not None and override.expiry <= datetime.now(tz=override.expiry.tzinfo):
            raise ValueError("Reviewer override is already expired.")
        if result.override_applied or result.applied_override is not None:
            raise ValueError("Reviewer override has already been applied to this decision.")
        self._validate_override_decision_id(result, override)

        applicable_blockers = [
            blocker for blocker in result.blocking_reasons if self._override_matches(override.scope, blocker)
        ]
        applicable_evidence = [
            evidence for evidence in result.required_evidence if self._override_matches(override.scope, evidence)
        ]
        if not applicable_blockers and not applicable_evidence:
            raise ValueError(f"Reviewer override scope {override.scope!r} is not applicable to this origin result.")

        result.blocking_reasons = [
            blocker for blocker in result.blocking_reasons if blocker not in applicable_blockers
        ]
        result.required_evidence = [
            evidence for evidence in result.required_evidence if evidence not in applicable_evidence
        ]
        result.override_applied = True
        result.applied_override = override
        self._append_once(result.legal_basis, f"reviewer_override:{override.scope}")

        if result.blocking_reasons:
            result.finality = "requires_review"
            result.preference_eligible = None if result.preference_eligible is True else result.preference_eligible
        elif result.required_evidence:
            result.finality = "requires_input"
            result.preference_eligible = None if result.preference_eligible is True else result.preference_eligible
        else:
            result.finality = "final"
            self._restore_final_preference(result, override.scope)

        self._apply_to_origin_result(result.origin_result, result)
        return result

    def _advisory_blockers(
        self,
        result: OriginFlowResult,
        request: OriginRequest,
    ) -> list[str]:
        blockers: list[str] = []
        proof_type = request.proof_of_origin_type or ""
        if request.proof_of_origin_available is not True:
            blockers.append("valid proof of origin is required before preferential duty can be applied")
        elif not proof_type.strip():
            blockers.append("confirm the formal proof basis used for the preference claim")
        elif self._proof_type_is_rex_only(proof_type):
            blockers.append("REX registration must be paired with a statement on origin or origin declaration")
        elif not self._proof_type_is_accepted(proof_type, result.accepted_proofs):
            blockers.append("proof of origin type is not accepted under the selected agreement")

        if request.trade_direction == "import" and not self._advisory_transport_requirement_satisfied(request):
            blockers.append("direct transport or non-manipulation evidence is required before preference can be applied")

        checklist = result.evidence_checklist
        if checklist is not None and self._advisory_checklist_blocks_preference(checklist, request):
            blockers.append("origin evidence checklist has blocking or review-required items")

        evidence_pack = result.origin_evidence_pack
        if evidence_pack is not None:
            advisory_missing = self._advisory_pack_missing_evidence(
                evidence_pack.missing_evidence,
                request,
            )
            if advisory_missing:
                blockers.extend(evidence_pack.blocking_reasons or evidence_pack.review_reasons)
        return blockers

    def _advisory_required_evidence(
        self,
        result: OriginFlowResult,
        request: OriginRequest,
    ) -> list[str]:
        evidence: list[str] = []
        proof_type = request.proof_of_origin_type or ""
        if request.proof_of_origin_available is not True:
            evidence.append("proof_of_origin_available")
        elif not proof_type.strip():
            evidence.append("proof_of_origin_type")
        elif self._proof_type_is_rex_only(proof_type):
            evidence.append("statement_on_origin")
        elif not self._proof_type_is_accepted(proof_type, result.accepted_proofs):
            evidence.append("proof_of_origin_type")

        if request.trade_direction == "import" and not self._advisory_transport_requirement_satisfied(request):
            evidence.append("direct_transport_or_non_manipulation")

        if result.evidence_checklist is not None:
            evidence.extend(result.evidence_checklist.missing_fields)

        evidence_pack = result.origin_evidence_pack
        if evidence_pack is not None:
            evidence.extend(
                self._advisory_pack_missing_evidence(
                    evidence_pack.missing_evidence,
                    request,
                )
            )
        return evidence

    def _advisory_pack_missing_evidence(
        self,
        missing_evidence: list[str],
        request: OriginRequest,
    ) -> list[str]:
        ignored = {"origin_corpus_coverage"}
        if self._advisory_transport_requirement_satisfied(request):
            ignored.add("direct_transport")
        return [
            evidence
            for evidence in missing_evidence
            if evidence not in ignored
        ]

    def _advisory_transport_requirement_satisfied(self, request: OriginRequest) -> bool:
        """Return whether Chat has enough transport facts for advisory output."""

        if request.origin_decision_channel != "chat_advisory":
            return self._transport_requirement_satisfied(request)
        return has_claimed_transport_or_non_manipulation_evidence(request)

    def _advisory_checklist_blocks_preference(
        self,
        checklist: OriginEvidenceChecklistView,
        request: OriginRequest,
    ) -> bool:
        """Return whether checklist gaps still need more chat facts."""

        if not checklist.review_required and checklist.can_claim_preference is not False:
            return False
        if not self._advisory_transport_requirement_satisfied(request):
            return True
        non_transport_items = [
            item
            for item in checklist.checklist_items
            if item.status not in {"present", "not_applicable"}
            and "direct_transport" not in item.evidence_types
            and "non_alteration" not in item.evidence_types
        ]
        return bool(non_transport_items)

    def _proof_type_is_rex_only(self, proof_type: str | None) -> bool:
        normalized = (proof_type or "").casefold()
        if "rex" not in normalized:
            return False
        proof_basis_terms = (
            "statement",
            "origin declaration",
            "declaration of origin",
            "invoice declaration",
            "importer knowledge",
            "importer's knowledge",
        )
        return not any(term in normalized for term in proof_basis_terms)

    def _advisory_preferential_explanation(self, result: OriginFlowResult) -> str:
        caveat = (
            "Likely qualifies, provided the statement/origin declaration is valid, "
            "the exporter identifier is valid where required, and origin records are retained."
        )
        filing_note = ""
        if result.filing_readiness and result.filing_readiness != "filing_ready":
            filing_note = (
                " Declaration filing still needs review because filing readiness is "
                f"{result.filing_readiness}."
            )
        explanation = result.explanation.strip()
        if not explanation:
            return caveat + filing_note
        if caveat in explanation:
            return explanation
        return f"{explanation}\n\n{caveat}{filing_note}"

    def _advisory_next_question(
        self,
        request: OriginRequest,
        required_evidence: list[str],
    ) -> str:
        is_bg = (request.language or "").lower() == "bg"
        if self._proof_type_is_rex_only(request.proof_of_origin_type):
            if is_bg:
                return (
                    "REX е разрешение или идентификатор на износител, не самостоятелно "
                    "доказателство за произход. Разполагате ли и с изявление за произход "
                    "или декларация за произход за стоките?"
                )
            return (
                "REX is an exporter authorization or identifier, not proof of origin by itself. "
                "Do you also have the statement on origin or origin declaration for the goods?"
            )
        if "proof_of_origin_type" in required_evidence or "proof_or_licence_present" in required_evidence:
            if is_bg:
                return (
                    "Какво доказателство за произход имате за преференциалната претенция, "
                    "например изявление за произход, декларация за произход, сертификат "
                    "EUR.1/EUR-MED или знание на вносителя?"
                )
            return (
                "Which proof basis do you have for the preference claim, for example a statement "
                "on origin, origin declaration, EUR.1/EUR-MED certificate, or importer's knowledge?"
            )
        if "direct_transport_or_non_manipulation" in required_evidence:
            if is_bg:
                return (
                    "Пътуваха ли стоките директно, или имате доказателство за неманипулация "
                    "за евентуален транзит?"
                )
            return (
                "Did the goods travel directly, or do you have non-manipulation evidence for any transit?"
            )
        return self._next_question(required_evidence, request.language)

    def _preferential_blockers(
        self,
        result: OriginFlowResult,
        request: OriginRequest,
    ) -> list[str]:
        blockers: list[str] = []
        if request.proof_of_origin_available is not True:
            blockers.append("valid proof of origin is required before preferential duty can be applied")

        if not self._proof_type_is_accepted(request.proof_of_origin_type, result.accepted_proofs):
            blockers.append("proof of origin type is not accepted under the selected agreement")

        if request.trade_direction == "import" and not self._transport_requirement_satisfied(request):
            blockers.append("direct transport or non-manipulation evidence is required before preference can be applied")

        checklist = result.evidence_checklist
        if checklist is not None and (checklist.review_required or checklist.can_claim_preference is False):
            blockers.append("origin evidence checklist has blocking or review-required items")
        evidence_pack = result.origin_evidence_pack
        if evidence_pack is not None and evidence_pack.readiness != "filing_ready":
            blockers.extend(evidence_pack.blocking_reasons or evidence_pack.review_reasons)
        return blockers

    def _preferential_required_evidence(
        self,
        result: OriginFlowResult,
        request: OriginRequest,
    ) -> list[str]:
        evidence: list[str] = []
        if request.proof_of_origin_available is not True:
            evidence.append("proof_of_origin_available")
        if not self._proof_type_is_accepted(request.proof_of_origin_type, result.accepted_proofs):
            evidence.append("proof_of_origin_type")
        if request.trade_direction == "import" and not self._transport_requirement_satisfied(request):
            evidence.append("direct_transport_or_non_manipulation")
        if result.evidence_checklist is not None:
            evidence.extend(result.evidence_checklist.missing_fields)
        if result.origin_evidence_pack is not None:
            evidence.extend(result.origin_evidence_pack.missing_evidence)
        return evidence

    def _apply_to_origin_result(
        self,
        origin_result: OriginResult | None,
        flow_result: OriginFlowResult,
    ) -> None:
        if origin_result is None:
            return
        origin_result.preference_eligible = flow_result.preference_eligible
        origin_result.finality = flow_result.finality
        origin_result.blocking_reasons = list(flow_result.blocking_reasons)
        origin_result.required_evidence = list(flow_result.required_evidence)
        origin_result.legal_basis = list(flow_result.legal_basis)
        origin_result.override_applied = flow_result.override_applied
        origin_result.applied_override = flow_result.applied_override
        origin_result.origin_evidence_pack = flow_result.origin_evidence_pack
        origin_result.advisory_origin_status = flow_result.advisory_origin_status
        origin_result.filing_readiness = flow_result.filing_readiness
        origin_result.filing_blocking_reasons = list(flow_result.filing_blocking_reasons)
        origin_result.filing_required_evidence = list(flow_result.filing_required_evidence)
        if flow_result.finality != "final" and origin_result.status == "likely_qualifies":
            origin_result.status = "requires_more_info"

    def _annex_22_01_blocker(self, result: OriginFlowResult) -> str | None:
        non_pref = result.non_preferential_result
        if non_pref is None:
            return None
        if non_pref.annex_22_01_check == "applicable_list_rule_required" or non_pref.manual_review_required:
            return "Annex 22-01 list-rule review is required before non-preferential origin is final"
        return None

    def _coverage_blocker(self, origin_result: OriginResult | None) -> str | None:
        if origin_result is None or origin_result.agreement_coverage is None:
            return None
        coverage = origin_result.agreement_coverage
        if coverage.status != "full":
            missing = f": {', '.join(coverage.missing_categories)}" if coverage.missing_categories else ""
            return f"origin agreement corpus coverage is {coverage.status}{missing}"
        return None

    def _llm_only_psr_blocker(self, origin_result: OriginResult | None) -> str | None:
        if origin_result is None:
            return None
        if "llm_only_preferential_psr" not in origin_result.legal_basis:
            return None
        if origin_result.status != "likely_qualifies":
            return None
        if origin_result.confidence == ConfidenceLevel.HIGH:
            origin_result.confidence = ConfidenceLevel.MEDIUM
        return "LLM-only preferential PSR requires reviewer override before preference can be applied"

    def _proof_type_is_accepted(
        self,
        proof_type: str | None,
        accepted_proofs: list[str],
    ) -> bool:
        if not accepted_proofs:
            return proof_type is not None
        if proof_type is None:
            return False
        normalized = self._normalize_proof(proof_type)
        accepted = {self._normalize_proof(proof) for proof in accepted_proofs}
        if normalized in accepted:
            return True
        statement_keys = {
            "statement_on_invoice",
            "statement_on_origin",
            "origin_statement",
            "origin_declaration",
        }
        if any(statement_key in normalized for statement_key in statement_keys):
            return bool(accepted & (statement_keys | {"rex"}))
        if "rex" in normalized and "rex" in accepted:
            return True
        importer_knowledge_keys = {"importer_knowledge", "importers_knowledge"}
        if any(key in normalized for key in importer_knowledge_keys):
            return bool(accepted & importer_knowledge_keys)
        return False

    def _normalize_proof(self, value: str) -> str:
        normalized = value.casefold()
        normalized = normalized.replace("&", "and")
        normalized = re.sub(r"[^a-z0-9]+", "_", normalized).strip("_")
        aliases = {
            "eur_1": "eur1",
            "eur1": "eur1",
            "eur_med": "eur_med",
            "statement_on_origin": "statement_on_invoice",
            "origin_statement": "statement_on_invoice",
            "invoice_declaration": "statement_on_invoice",
            "exporter_declaration": "statement_on_invoice",
            "origin_declaration": "origin_declaration",
            "rex": "rex",
            "form_a": "form_a",
            "a_tr": "atr",
            "atr": "atr",
        }
        return aliases.get(normalized, normalized)

    def _transport_requirement_satisfied(self, request: OriginRequest) -> bool:
        """Return whether import transport/non-manipulation evidence is confirmed.

        Args:
            request: Canonical origin request under finality review.

        Returns:
            ``True`` when direct transport or present non-manipulation evidence
            satisfies the preference transport condition.

        Raises:
            None.
        """

        return has_confirmed_transport_or_non_manipulation_evidence(request)

    def _next_question(
        self,
        required_evidence: list[str],
        language: str | None = None,
    ) -> str | None:
        is_bg = (language or "").lower() == "bg"
        if "direct_transport_or_non_manipulation" in required_evidence:
            if is_bg:
                return (
                    "Предоставете доказателство за директен транспорт или неманипулация, "
                    "преди да претендирате преференциално третиране."
                )
            return (
                "Provide direct-transport evidence or non-manipulation evidence "
                "before claiming preferential treatment."
            )
        if "proof_of_origin_type" in required_evidence:
            if is_bg:
                return "Посочете вида доказателство за произход, прието от избраното споразумение."
            return "Provide the proof of origin type accepted by the selected agreement."
        if "proof_of_origin_available" in required_evidence:
            if is_bg:
                return (
                    "Предоставете валидно доказателство за произход, преди да претендирате "
                    "преференциално третиране."
                )
            return "Provide valid proof of origin before claiming preferential treatment."
        return None

    def _append_once(self, values: list[str], value: str) -> None:
        if value not in values:
            values.append(value)

    def _dedupe(self, values: list[str]) -> list[str]:
        deduped: list[str] = []
        for value in values:
            if value and value not in deduped:
                deduped.append(value)
        return deduped

    def _override_matches(self, scope: str, value: str) -> bool:
        lowered = value.casefold()
        if scope == "annex_22_01_list_rule_required":
            return "annex 22-01" in lowered
        if scope == "partial_agreement_corpus_coverage":
            return "corpus coverage" in lowered or "agreement corpus" in lowered
        if scope == "llm_only_preferential_psr":
            return "llm" in lowered and ("psr" in lowered or "origin rule" in lowered)
        if scope == "direct_transport_non_manipulation_evidence":
            return "direct_transport" in lowered or "direct transport" in lowered or "non-manipulation" in lowered
        return False

    def _validate_override_decision_id(
        self,
        result: OriginFlowResult,
        override: ReviewerOverride,
    ) -> None:
        decision_id = result.decision_id
        if not decision_id and result.origin_result is not None:
            decision_id = result.origin_result.decision_id
        if not decision_id:
            return
        if override.original_decision_id != decision_id:
            raise ValueError("Reviewer override original_decision_id must match the overridden origin decision.")

    def _restore_final_preference(self, result: OriginFlowResult, override_scope: str) -> None:
        if result.status in {"non_preferential", "no_agreement", "conditions_not_met"}:
            result.preference_eligible = False
            return
        origin_result = result.origin_result
        if (
            override_scope == "direct_transport_non_manipulation_evidence"
            and result.status == "requires_more_info"
        ) or result.status in {"preferential", "conditions_met_need_proof"} or (
            origin_result is not None and origin_result.status == "likely_qualifies"
        ):
            result.status = "preferential"
            result.preference_eligible = True
            result.next_field = None
            result.next_question = None
            return
        if origin_result is not None and origin_result.status == "likely_does_not_qualify":
            result.preference_eligible = False
            return
        result.preference_eligible = None
