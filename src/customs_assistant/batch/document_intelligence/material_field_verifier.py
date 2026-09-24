"""Bounded LLM verification for material document extraction fields."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    DocumentReviewSchema,
    DocumentRole,
    DocumentType,
    FieldVerificationBatch,
    FieldVerificationResult,
    FieldVerificationVerdict,
    ReviewFieldSpec,
    ReviewFieldType,
    ReviewLineItemColumnSpec,
    SchemaFieldValue,
    SchemaLineItem,
    SchemaValidationIssue,
)
from customs_assistant.core.config import get_config
from customs_assistant.core.llm_providers import BaseLLMProvider, get_document_extraction_provider
from customs_assistant.core.localization import prompt_response_instruction
from customs_assistant.core.models import CustomsMetadataValue, EvidenceProvenance
from customs_assistant.observability.document_ai import (
    emit_material_field_verification_completed,
    emit_material_field_verification_review_required,
    emit_material_field_verification_started,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)

MATERIAL_FIELD_VERIFIER_SYSTEM = """
You verify candidate customs-document fields for human review.
Use only the bounded OCR text and candidate source excerpts supplied by the user.
Return only JSON. Do not perform tariff classification, do not recommend HS/CN/TARIC
codes, and do not decide customs treatment.
For each candidate_id, return exactly one verdict: confirmed, disputed, missing,
ambiguous, or not_checked.
If disputed, provide the visible OCR value and a short reason. Do not overwrite the
deterministic value.
Confirmed results may use the compact candidate_id, verdict, and confidence shape.
Disputed, missing, or ambiguous results must include a short evidence_excerpt
copied from the bounded OCR text or candidate source excerpt.
"""

MATERIAL_FIELD_VERIFICATION_ISSUE_KEY = "document.material_field_verification"
_MAX_VERIFIER_CALLS = 2
_DEFAULT_OUTPUT_TOKEN_BASE = 512
_DEFAULT_OUTPUT_TOKENS_PER_CANDIDATE = 128
_DEFAULT_MAX_OUTPUT_TOKENS = 4096

_REVIEW_VERDICTS = {
    FieldVerificationVerdict.DISPUTED,
    FieldVerificationVerdict.MISSING,
    FieldVerificationVerdict.AMBIGUOUS,
    FieldVerificationVerdict.NOT_CHECKED,
}
_VERDICT_ALIASES = {
    "confirm": FieldVerificationVerdict.CONFIRMED,
    "confirmed": FieldVerificationVerdict.CONFIRMED,
    "supported": FieldVerificationVerdict.CONFIRMED,
    "dispute": FieldVerificationVerdict.DISPUTED,
    "disputed": FieldVerificationVerdict.DISPUTED,
    "conflict": FieldVerificationVerdict.DISPUTED,
    "conflicting": FieldVerificationVerdict.DISPUTED,
    "missing": FieldVerificationVerdict.MISSING,
    "absent": FieldVerificationVerdict.MISSING,
    "ambiguous": FieldVerificationVerdict.AMBIGUOUS,
    "unclear": FieldVerificationVerdict.AMBIGUOUS,
    "not_checked": FieldVerificationVerdict.NOT_CHECKED,
    "not checked": FieldVerificationVerdict.NOT_CHECKED,
}
_HIGH_IMPACT_LINE_COLUMN_SPECS: dict[str, tuple[str, ReviewFieldType]] = {
    "line_value": ("Value", ReviewFieldType.MONEY),
    "unit_price": ("Unit price", ReviewFieldType.MONEY),
    "currency": ("Currency", ReviewFieldType.CURRENCY),
    "quantity": ("Quantity", ReviewFieldType.QUANTITY),
    "unit": ("Unit", ReviewFieldType.TEXT),
    "origin_country": ("Origin country", ReviewFieldType.COUNTRY),
}


@dataclass(frozen=True)
class _VerificationCandidate:
    """Internal bounded candidate sent to the field verifier."""

    candidate_id: str
    field_key: str
    label: str
    field_type: str
    deterministic_value: CustomsMetadataValue
    source_excerpt: str
    source_provenance: list[EvidenceProvenance]
    field_path: str
    line_index: int | None = None


class MaterialFieldVerifier:
    """Review material deterministic field candidates with a bounded LLM call.

    Args:
        llm_provider: Optional provider override for deterministic tests.
        max_ocr_chars: Maximum OCR characters sent to the verifier.
        max_excerpt_chars: Maximum source excerpt characters sent or returned.
        max_candidates: Maximum candidates sent in one verification call.
    """

    def __init__(
        self,
        *,
        llm_provider: BaseLLMProvider | None = None,
        max_ocr_chars: int | None = None,
        max_excerpt_chars: int = 300,
        max_candidates: int = 25,
        output_token_base: int = _DEFAULT_OUTPUT_TOKEN_BASE,
        output_tokens_per_candidate: int = _DEFAULT_OUTPUT_TOKENS_PER_CANDIDATE,
        max_output_tokens: int = _DEFAULT_MAX_OUTPUT_TOKENS,
    ) -> None:
        """Initialize the material field verifier."""

        config = get_config()
        self._llm_provider = llm_provider
        self.max_ocr_chars = max_ocr_chars or config.schema_agent_max_chars
        self.max_excerpt_chars = max_excerpt_chars
        self.max_candidates = max_candidates
        self.output_token_base = max(1, output_token_base)
        self.output_tokens_per_candidate = max(1, output_tokens_per_candidate)
        self.max_output_tokens = max(self.output_token_base, max_output_tokens)

    async def verify(
        self,
        *,
        ocr_text: str,
        filename: str,
        document_id: str = "",
        schema: DocumentReviewSchema,
        candidates: list[SchemaFieldValue | SchemaLineItem],
        language: str | None = None,
    ) -> FieldVerificationBatch:
        """Verify material field candidates without changing deterministic values.

        Args:
            ocr_text: OCR text for the current document. The prompt receives only
                a bounded prefix of this text.
            filename: Source document filename shown to reviewers.
            schema: Review schema defining material/required field candidates.
            candidates: Deterministic schema values or line items to check.
            language: Preferred language for reviewer-facing rationale.

        Returns:
            Field verification batch. Provider failures or invalid JSON return
            not_checked review-required results instead of raising.
        """

        verifier_candidates = self._verification_candidates(
            candidates,
            schema=schema,
            filename=filename,
        )
        document_type = schema.document_type.value
        emit_material_field_verification_started(
            document_type=document_type,
            candidate_count=len(verifier_candidates),
        )
        if not verifier_candidates:
            batch = FieldVerificationBatch(document_id=document_id, filename=filename)
            self._emit_verification_completed(
                batch,
                document_type=document_type,
                candidate_count=0,
            )
            return batch

        bounded_ocr = (ocr_text or "")[: self.max_ocr_chars]
        provider = self._llm_provider or get_document_extraction_provider()
        language_instruction = prompt_response_instruction(language)
        unresolved = list(verifier_candidates)
        resolved_by_id: dict[str, FieldVerificationResult] = {}
        terminal_reason = "Field verifier did not return a result for this candidate."
        for call_number in range(1, _MAX_VERIFIER_CALLS + 1):
            if not unresolved:
                break
            prompt = self._prompt(
                filename=filename,
                schema=schema,
                candidates=unresolved,
                ocr_text=bounded_ocr,
                language=language,
            )
            try:
                raw = await provider.generate(
                    prompt=prompt,
                    system=f"{MATERIAL_FIELD_VERIFIER_SYSTEM}\n\n{language_instruction}",
                    temperature=0.0,
                    max_tokens=self._output_token_budget(len(unresolved)),
                    json_mode=True,
                )
            except Exception:
                terminal_reason = "Field verifier failed before returning a reviewable result."
                logger.warning(
                    "material_field_verifier.provider_failed call=%d unresolved_count=%d",
                    call_number,
                    len(unresolved),
                )
                continue

            payload = self._parse_payload(raw)
            if payload is None:
                terminal_reason = "Field verifier returned invalid JSON."
                logger.info(
                    "material_field_verifier.attempt_completed call=%d response_chars=%d "
                    "resolved_count=0 unresolved_count=%d parse_outcome=invalid_json",
                    call_number,
                    len(raw or ""),
                    len(unresolved),
                )
                continue
            attempt_results, unresolved = self._results_from_payload(
                payload,
                candidates=unresolved,
                filename=filename,
                document_id=document_id,
                ocr_text=bounded_ocr,
            )
            for result in attempt_results:
                resolved_by_id[result.candidate_id] = result
            logger.info(
                "material_field_verifier.attempt_completed call=%d response_chars=%d "
                "resolved_count=%d unresolved_count=%d parse_outcome=valid_json",
                call_number,
                len(raw or ""),
                len(attempt_results),
                len(unresolved),
            )

        results = [
            resolved_by_id.get(candidate.candidate_id)
            or self._not_checked_result(
                candidate,
                filename=filename,
                document_id=document_id,
                reason=terminal_reason,
            )
            for candidate in verifier_candidates
        ]
        unresolved_ids = {candidate.candidate_id for candidate in unresolved}
        review_issues = self._review_issues(
            [
                result
                for result in results
                if result.candidate_id not in unresolved_ids
            ]
        )
        if unresolved:
            review_issues.append(self._terminal_review_issue(len(unresolved)))
        batch = FieldVerificationBatch(
            document_id=document_id,
            filename=filename,
            results=results,
            review_issues=review_issues,
        )
        self._emit_verification_completed(
            batch,
            document_type=document_type,
            candidate_count=len(verifier_candidates),
        )
        return batch

    def _output_token_budget(self, candidate_count: int) -> int:
        """Return a compact candidate-scaled output allowance with a hard cap."""

        requested = self.output_token_base + (
            max(0, candidate_count) * self.output_tokens_per_candidate
        )
        return min(requested, self.max_output_tokens)

    @staticmethod
    def _emit_verification_completed(
        batch: FieldVerificationBatch,
        *,
        document_type: str,
        candidate_count: int,
    ) -> None:
        """Emit count-only verifier completion and review-required events."""

        emit_material_field_verification_completed(
            batch=batch,
            document_type=document_type,
            candidate_count=candidate_count,
        )
        emit_material_field_verification_review_required(
            batch=batch,
            document_type=document_type,
            candidate_count=candidate_count,
        )

    def _verification_candidates(
        self,
        candidates: list[SchemaFieldValue | SchemaLineItem],
        *,
        schema: DocumentReviewSchema,
        filename: str,
    ) -> list[_VerificationCandidate]:
        """Return material/required candidates bounded to the configured limit."""

        field_specs = {field.key: field for field in schema.fields}
        column_specs = {column.key: column for column in schema.line_item_columns}
        verifier_candidates: list[_VerificationCandidate] = []
        for index, candidate in enumerate(candidates, start=1):
            if isinstance(candidate, SchemaFieldValue):
                spec = field_specs.get(candidate.key)
                if spec is None or not (spec.material or spec.required):
                    continue
                verifier_candidates.append(
                    self._field_candidate(
                        candidate,
                        spec=spec,
                        index=index,
                    )
                )
                continue
            verifier_candidates.extend(
                self._line_item_candidates(
                    candidate,
                    column_specs=column_specs,
                    always_verify_high_impact=self._schema_always_verifies_high_impact(schema),
                    line_index=candidate.source_line_index or index,
                )
            )
        return verifier_candidates[: self.max_candidates]

    def _field_candidate(
        self,
        candidate: SchemaFieldValue,
        *,
        spec: ReviewFieldSpec,
        index: int,
    ) -> _VerificationCandidate:
        """Return one schema field verification candidate."""

        return _VerificationCandidate(
            candidate_id=f"field-{index}-{candidate.key}",
            field_key=candidate.key,
            label=spec.label,
            field_type=spec.field_type.value,
            deterministic_value=candidate.value,
            source_excerpt=self._bounded_text(candidate.source_excerpt),
            source_provenance=list(candidate.source_provenance),
            field_path=candidate.key,
            line_index=None,
        )

    def _line_item_candidates(
        self,
        item: SchemaLineItem,
        *,
        column_specs: dict[str, ReviewLineItemColumnSpec],
        always_verify_high_impact: bool,
        line_index: int,
    ) -> list[_VerificationCandidate]:
        """Return reviewable line-item candidates from material columns."""

        candidates: list[_VerificationCandidate] = []
        ordered_keys: list[str] = []
        if always_verify_high_impact:
            for key in _HIGH_IMPACT_LINE_COLUMN_SPECS:
                ordered_keys.append(key)
        for key in column_specs:
            if key not in ordered_keys:
                ordered_keys.append(key)
        for key in ordered_keys:
            spec = column_specs.get(key)
            high_impact_spec = _HIGH_IMPACT_LINE_COLUMN_SPECS.get(key)
            if spec is None and high_impact_spec is None:
                continue
            if spec is None:
                label, field_type = high_impact_spec
            else:
                if not self._line_column_should_be_verified(
                    spec,
                    key=key,
                    always_verify_high_impact=always_verify_high_impact,
                ):
                    continue
                label = spec.label
                field_type = spec.field_type
            value = getattr(item, key, None)
            if value in (None, "", []):
                continue
            field_key = f"goods.{key}"
            field_path = f"line_items[{line_index}].{key}"
            candidates.append(
                _VerificationCandidate(
                    candidate_id=f"line-{line_index}-{field_key}",
                    field_key=field_key,
                    label=label,
                    field_type=field_type.value,
                    deterministic_value=value,
                    source_excerpt=self._bounded_text(item.source_excerpt),
                    source_provenance=list(item.source_provenance),
                    field_path=field_path,
                    line_index=line_index,
                )
            )
        return candidates

    @staticmethod
    def _schema_always_verifies_high_impact(schema: DocumentReviewSchema) -> bool:
        """Return whether a schema should expand high-impact line candidates."""

        return (
            schema.document_type == DocumentType.COMMERCIAL_INVOICE
            and schema.role == DocumentRole.PRIMARY_GOODS_INVOICE
        )

    @staticmethod
    def _line_column_should_be_verified(
        spec: ReviewLineItemColumnSpec,
        *,
        key: str,
        always_verify_high_impact: bool,
    ) -> bool:
        """Return whether a line-item column is material enough to verify."""

        if always_verify_high_impact and key in _HIGH_IMPACT_LINE_COLUMN_SPECS:
            return True
        if spec.material:
            return True
        return spec.required and spec.key != "description"

    def _prompt(
        self,
        *,
        filename: str,
        schema: DocumentReviewSchema,
        candidates: list[_VerificationCandidate],
        ocr_text: str,
        language: str | None,
    ) -> str:
        """Build the bounded JSON-only verifier prompt."""

        language_instruction = prompt_response_instruction(language)
        candidate_payload = [
            {
                "candidate_id": candidate.candidate_id,
                "field_key": candidate.field_key,
                "label": candidate.label,
                "type": candidate.field_type,
                "candidate_value": candidate.deterministic_value,
                "source_excerpt": candidate.source_excerpt,
                "question": self._candidate_question(candidate),
            }
            for candidate in candidates
        ]
        return f"""
Verify only these candidate customs-document fields.

Document schema:
{json.dumps({
    "document_type": schema.document_type.value,
    "role": schema.role.value,
    "title": schema.title,
}, ensure_ascii=False)}

Candidate fields:
{json.dumps(candidate_payload, ensure_ascii=False, default=str)}

Return JSON with this shape. Confirmed results should omit verifier_value,
evidence_excerpt, and reason unless they add review value:
{{
  "results": [
    {{
      "candidate_id": "candidate id from input",
      "field_key": "field key from input",
      "verdict": "confirmed | disputed | missing | ambiguous | not_checked",
      "verifier_value": "visible OCR value or null",
      "evidence_excerpt": "short exact OCR excerpt",
      "reason": "short reviewer-facing reason",
      "confidence": 0.0
    }}
  ]
}}

Rules:
- Verify candidates only; do not extract unrelated fields.
- Do not perform tariff classification or recommend HS/CN/TARIC codes.
- Do not overwrite the deterministic candidate value.
- Use confirmed only when the bounded OCR text supports the candidate value.
- Use disputed when the candidate value conflicts with visible OCR evidence.
- Use missing when the candidate field is not visible in the bounded OCR text.
- Use ambiguous when several visible OCR values could apply.
- For money fields, mark disputed if the candidate value is a quantity or weight rather than a monetary amount.
- Keep evidence_excerpt short and copied from the OCR text or candidate source excerpt.
- Language instruction: {language_instruction}

File: {filename}

Bounded OCR text:
{ocr_text}
"""

    @staticmethod
    def _candidate_question(candidate: _VerificationCandidate) -> str:
        """Return a focused review question for one candidate."""

        if candidate.field_key in {"goods.line_value", "goods.unit_price"}:
            return (
                f"Is {candidate.deterministic_value!r} the commercial {candidate.label}, "
                "or is it quantity/weight?"
            )
        return f"Does the OCR support {candidate.field_key}={candidate.deterministic_value!r}?"

    def _parse_payload(self, raw: str) -> dict[str, object] | None:
        """Parse verifier JSON without logging raw model output."""

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw or "", flags=re.DOTALL)
            if match is None:
                logger.warning("material_field_verifier.invalid_json")
                return None
            try:
                payload = json.loads(match.group(0))
            except json.JSONDecodeError:
                logger.warning("material_field_verifier.invalid_json_fallback")
                return None
        if isinstance(payload, list):
            return {"results": payload}
        if isinstance(payload, dict) and isinstance(payload.get("verification_results"), list):
            return {"results": payload["verification_results"]}
        if not isinstance(payload, dict):
            logger.warning("material_field_verifier.unexpected_payload")
            return None
        return payload

    def _results_from_payload(
        self,
        payload: dict[str, object],
        *,
        candidates: list[_VerificationCandidate],
        filename: str,
        document_id: str,
        ocr_text: str,
    ) -> tuple[list[FieldVerificationResult], list[_VerificationCandidate]]:
        """Return valid source-backed results and candidates still unresolved."""

        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            return [], list(candidates)

        by_candidate_id = {candidate.candidate_id: candidate for candidate in candidates}
        unmatched = list(candidates)
        results: list[FieldVerificationResult] = []
        for raw_result in raw_results:
            if not isinstance(raw_result, dict):
                continue
            candidate = self._candidate_for_result(
                raw_result,
                by_candidate_id=by_candidate_id,
                unmatched=unmatched,
            )
            if candidate is None or not self._recognized_verdict(
                raw_result.get("verdict")
            ):
                continue
            if candidate in unmatched:
                unmatched.remove(candidate)
            results.append(
                self._result_from_raw(
                    raw_result,
                    candidate=candidate,
                    filename=filename,
                    document_id=document_id,
                    ocr_text=ocr_text,
                )
            )
        return results, unmatched

    @staticmethod
    def _candidate_for_result(
        raw_result: Mapping[str, object],
        *,
        by_candidate_id: dict[str, _VerificationCandidate],
        unmatched: list[_VerificationCandidate],
    ) -> _VerificationCandidate | None:
        """Return the candidate matched to one raw verifier result."""

        raw_candidate_id = raw_result.get("candidate_id")
        if isinstance(raw_candidate_id, str) and raw_candidate_id in by_candidate_id:
            candidate = by_candidate_id[raw_candidate_id]
            return candidate if candidate in unmatched else None
        raw_field_key = raw_result.get("field_key")
        if isinstance(raw_field_key, str):
            return next(
                (candidate for candidate in unmatched if candidate.field_key == raw_field_key),
                None,
            )
        return None

    def _result_from_raw(
        self,
        raw_result: Mapping[str, object],
        *,
        candidate: _VerificationCandidate,
        filename: str,
        document_id: str,
        ocr_text: str,
    ) -> FieldVerificationResult:
        """Build a verification result without trusting model overwrites."""

        verdict = self._verdict_from_raw(raw_result.get("verdict"))
        evidence_excerpt = self._source_backed_excerpt(
            raw_result.get("evidence_excerpt"),
            fallback=candidate.source_excerpt,
            ocr_text=ocr_text,
        )
        confidence = self._confidence_from_raw(raw_result.get("confidence"))
        needs_human_review = self._needs_human_review(raw_result, verdict)
        verifier_value = raw_result.get("verifier_value")
        if verifier_value is None and verdict == FieldVerificationVerdict.CONFIRMED:
            verifier_value = candidate.deterministic_value
        return FieldVerificationResult(
            candidate_id=candidate.candidate_id,
            field_key=candidate.field_key,
            field_path=candidate.field_path,
            line_index=candidate.line_index,
            deterministic_value=candidate.deterministic_value,
            verifier_value=self._metadata_value(verifier_value),
            verdict=verdict,
            evidence_excerpt=evidence_excerpt,
            reason=self._bounded_text(raw_result.get("reason")),
            confidence=confidence,
            needs_human_review=needs_human_review,
            source_document=filename,
            page_range=self._page_range(candidate.source_provenance),
            source_provenance=self._source_provenance(
                candidate,
                filename=filename,
                document_id=document_id,
                evidence_excerpt=evidence_excerpt,
                confidence=confidence,
            ),
        )

    def _not_checked_result(
        self,
        candidate: _VerificationCandidate,
        *,
        filename: str,
        document_id: str,
        reason: str,
    ) -> FieldVerificationResult:
        """Return one review-required not_checked result."""

        evidence_excerpt = self._bounded_text(candidate.source_excerpt)
        return FieldVerificationResult(
            candidate_id=candidate.candidate_id,
            field_key=candidate.field_key,
            field_path=candidate.field_path,
            line_index=candidate.line_index,
            deterministic_value=candidate.deterministic_value,
            verifier_value=None,
            verdict=FieldVerificationVerdict.NOT_CHECKED,
            evidence_excerpt=evidence_excerpt,
            reason=reason,
            confidence=0.0,
            needs_human_review=True,
            source_document=filename,
            page_range=self._page_range(candidate.source_provenance),
            source_provenance=self._source_provenance(
                candidate,
                filename=filename,
                document_id=document_id,
                evidence_excerpt=evidence_excerpt,
                confidence=0.0,
            ),
        )

    def _review_issues(
        self,
        results: list[FieldVerificationResult],
    ) -> list[SchemaValidationIssue]:
        """Return review issues for disputed or unchecked material fields."""

        issues: list[SchemaValidationIssue] = []
        for result in results:
            if not result.needs_human_review:
                continue
            issues.append(
                SchemaValidationIssue(
                    field_key=result.field_key,
                    message=self._review_issue_message(result),
                    severity="review_required",
                    source_excerpt=result.evidence_excerpt,
                    line_index=result.line_index,
                )
            )
        return issues

    @staticmethod
    def _terminal_review_issue(unresolved_count: int) -> SchemaValidationIssue:
        """Return one document-level warning for terminal verifier degradation."""

        return SchemaValidationIssue(
            field_key=MATERIAL_FIELD_VERIFICATION_ISSUE_KEY,
            message=(
                "Material-field verification could not complete for "
                f"{unresolved_count} candidate(s); review the deterministic OCR values."
            ),
            severity="review_required",
        )

    @staticmethod
    def _review_issue_message(result: FieldVerificationResult) -> str:
        """Return a concise reviewer-facing field verification issue."""

        if result.verdict == FieldVerificationVerdict.DISPUTED:
            return "Field verifier disputed the deterministic value."
        if result.verdict == FieldVerificationVerdict.MISSING:
            return "Field verifier could not find source evidence for the deterministic value."
        if result.verdict == FieldVerificationVerdict.AMBIGUOUS:
            return "Field verifier found ambiguous source evidence for the deterministic value."
        return "Field verifier did not check the deterministic value."

    @staticmethod
    def _verdict_from_raw(value: object) -> FieldVerificationVerdict:
        """Return a stable verdict from model text."""

        text = str(value or "").strip().casefold()
        return _VERDICT_ALIASES.get(text, FieldVerificationVerdict.NOT_CHECKED)

    @staticmethod
    def _recognized_verdict(value: object) -> bool:
        """Return whether a response contains an explicit supported verdict."""

        return str(value or "").strip().casefold() in _VERDICT_ALIASES

    @staticmethod
    def _confidence_from_raw(value: object) -> float:
        """Return confidence in the inclusive 0.0 to 1.0 range."""

        if isinstance(value, bool):
            return 0.0
        if isinstance(value, (int, float)):
            number = float(value)
        elif isinstance(value, str):
            try:
                number = float(value.rstrip("%"))
            except ValueError:
                return 0.0
            if value.strip().endswith("%") or number > 1.0:
                number /= 100.0
        else:
            return 0.0
        return max(0.0, min(number, 1.0))

    @staticmethod
    def _needs_human_review(
        raw_result: Mapping[str, object],
        verdict: FieldVerificationVerdict,
    ) -> bool:
        """Return whether the verifier outcome should be reviewed by a human."""

        raw_value = raw_result.get("needs_human_review")
        if isinstance(raw_value, bool) and raw_value:
            return True
        return verdict in _REVIEW_VERDICTS

    def _source_backed_excerpt(
        self,
        value: object,
        *,
        fallback: str,
        ocr_text: str,
    ) -> str:
        """Return a short excerpt copied from OCR or the candidate source."""

        raw_excerpt = self._bounded_text(value)
        if raw_excerpt and self._excerpt_in_text(raw_excerpt, ocr_text):
            return raw_excerpt
        fallback_excerpt = self._bounded_text(fallback)
        if fallback_excerpt:
            return fallback_excerpt
        return ""

    def _source_provenance(
        self,
        candidate: _VerificationCandidate,
        *,
        filename: str,
        document_id: str,
        evidence_excerpt: str,
        confidence: float,
    ) -> list[EvidenceProvenance]:
        """Return provenance for the bounded verifier evidence excerpt."""

        if candidate.source_provenance:
            provenance = candidate.source_provenance[0].model_copy(deep=True)
            provenance.excerpt = evidence_excerpt or self._bounded_text(provenance.excerpt)
            provenance.field_path = candidate.field_path
            provenance.confidence = confidence
            provenance.source_document_id = provenance.source_document_id or document_id
            return [provenance]
        if not evidence_excerpt:
            return []
        return [
            EvidenceProvenance(
                source_document=filename,
                source_document_id=document_id,
                source_type="llm_field_verification",
                field_path=candidate.field_path,
                excerpt=evidence_excerpt,
                confidence=confidence,
            )
        ]

    @staticmethod
    def _page_range(source_provenance: list[EvidenceProvenance]) -> list[int]:
        """Return stable one-based pages referenced by candidate provenance."""

        pages: list[int] = []
        for provenance in source_provenance:
            if provenance.page_number is None or provenance.page_number in pages:
                continue
            pages.append(provenance.page_number)
        return pages

    def _bounded_text(self, value: object) -> str:
        """Return compact text bounded for prompts and reviewer output."""

        text = " ".join(str(value or "").split())
        return text[: self.max_excerpt_chars]

    @staticmethod
    def _excerpt_in_text(excerpt: str, text: str) -> bool:
        """Return whether an excerpt appears in text after whitespace folding."""

        needle = " ".join((excerpt or "").split()).casefold()
        haystack = " ".join((text or "").split()).casefold()
        return bool(needle and needle in haystack)

    @staticmethod
    def _metadata_value(value: object) -> CustomsMetadataValue:
        """Return a JSON-compatible verifier value without broad Any usage."""

        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, list):
            return list(value)
        if isinstance(value, dict):
            return {str(key): item for key, item in value.items()}
        return str(value)
