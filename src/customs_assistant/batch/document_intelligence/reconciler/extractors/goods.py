# ruff: noqa
"""Goods-line extraction helpers."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from html.parser import HTMLParser

from customs_assistant.batch.document_intelligence.reconciler.calibration import reconciler_confidence
from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
    effective_candidate_currency,
    filter_recomputable_invoice_coverage_gaps,
    fuse_invoice_line_candidates,
)
from customs_assistant.batch.document_intelligence.extraction_coverage import (
    INVOICE_COVERAGE_EVALUATOR_VERSION,
    canonicalize_invoice_coverage_evaluation_input,
    evaluate_invoice_line_coverage,
)
from customs_assistant.batch.document_intelligence.models import (
    DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationMissingSourceWarning,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentInput,
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionCoverageReport,
    ExtractionRowInventoryItem,
    ExtractionRunStatus,
    FieldValueOrigin,
    GoodsLineCandidate,
    InvoiceCoverageEvaluationInput,
    InvoiceCoverageReplayInputs,
    InvoiceLineCandidateAlternative,
    InvoiceLineCandidateBatch,
    InvoiceLineFusionInput,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
    InvoiceLineMergeDiagnostic,
    InvoiceLineStrategyAttempt,
    OcrTable,
    OcrTableRow,
    ReviewTotalsMode,
    TransportEvidence,
    ValuationEvidence,
    stamp_goods_candidate_source_identity,
)
from customs_assistant.batch.document_intelligence.review_schemas import (
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    PartyRoleName,
    combined_aliases,
    group_aliases,
    line_item_aliases,
    match_any_signal,
    match_trade_token,
    normalize_language_codes,
    party_aliases,
)
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.money import looks_like_money_only_text
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_candidate_id,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)
from customs_assistant.batch.document_intelligence.table_columns import (
    resolve_table_column_role,
)
from customs_assistant.batch.language_detection import (
    DocumentLanguageContext,
    detect_document_languages,
)
from customs_assistant.batch.text_normalization import normalize_ocr_text
from customs_assistant.batch.trade_dates import (
    TradeDocumentDateParseResult,
    TradeDocumentDateStatus,
    parse_trade_document_date,
)
from customs_assistant.core.config import get_config
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)

logger = logging.getLogger(__name__)

_PROVEN_INVOICE_ROW_EXCLUSION_CODES = frozenset(
    {
        "blank_row",
        "column_header",
        "duplicate_parser_representation",
        "non_goods_packaging_note",
        "repeated_table_header",
        "separator_row",
        "subtotal_row",
        "table_header",
        "table_separator",
        "total_row",
    }
)


class _OcrHtmlTableParser(HTMLParser):
    """Collect simple table rows from OCR HTML without adding dependencies."""

    def __init__(self) -> None:
        """Initialize an HTML table row collector.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """

        super().__init__(convert_charrefs=True)
        self.tables: list[OcrTable] = []
        self._current_rows: list[OcrTableRow] | None = None
        self._current_cells: list[str] | None = None
        self._current_cell_parts: list[str] | None = None
        self._current_cell_colspan = 1
        self._current_cell_rowspan = 1
        self._current_cell_column: int | None = None
        self._current_line_number: int | None = None
        self._rowspan_carryover: dict[int, tuple[str, int]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Record table, row, and cell boundaries.

        Args:
            tag: HTML tag name.
            attrs: HTML attributes.

        Returns:
            None.

        Raises:
            None.
        """

        lowered = tag.lower()
        if lowered == "table":
            self._current_rows = []
            self._rowspan_carryover = {}
            return
        if lowered == "tr" and self._current_rows is not None:
            self._current_cells = []
            self._current_line_number = self.getpos()[0]
            return
        if lowered in {"td", "th"} and self._current_cells is not None:
            self._append_rowspan_carryover_cells()
            self._current_cell_parts = []
            self._current_cell_column = len(self._current_cells)
            attr_map = {name.lower(): value for name, value in attrs if value is not None}
            self._current_cell_colspan = self._positive_int_attr(attr_map.get("colspan"), default=1)
            self._current_cell_rowspan = self._positive_int_attr(attr_map.get("rowspan"), default=1)

    def handle_data(self, data: str) -> None:
        """Collect text for the current cell.

        Args:
            data: Cell text fragment.

        Returns:
            None.

        Raises:
            None.
        """

        if self._current_cell_parts is not None:
            self._current_cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Finalize cells, rows, and tables.

        Args:
            tag: HTML tag name.

        Returns:
            None.

        Raises:
            None.
        """

        lowered = tag.lower()
        if lowered in {"td", "th"} and self._current_cells is not None:
            text = " ".join(" ".join(self._current_cell_parts or []).split())
            start_column = self._current_cell_column
            if start_column is None:
                start_column = len(self._current_cells)
            for offset in range(self._current_cell_colspan):
                column = start_column + offset
                cell_text = text if offset == 0 else ""
                self._current_cells.append(cell_text)
                if self._current_cell_rowspan > 1:
                    self._rowspan_carryover[column] = (
                        cell_text,
                        self._current_cell_rowspan - 1,
                    )
            self._current_cell_parts = None
            self._current_cell_colspan = 1
            self._current_cell_rowspan = 1
            self._current_cell_column = None
            return
        if lowered == "tr" and self._current_rows is not None and self._current_cells is not None:
            self._append_rowspan_carryover_cells()
            if any(cell.strip() for cell in self._current_cells):
                row_number = len(self._current_rows) + 1
                excerpt = " | ".join(cell for cell in self._current_cells if cell)
                self._current_rows.append(
                    OcrTableRow(
                        cells=list(self._current_cells),
                        source_format="html",
                        excerpt=excerpt,
                        line_number=self._current_line_number,
                        row_number=row_number,
                    )
                )
            self._current_cells = None
            return
        if lowered == "table" and self._current_rows is not None:
            if self._current_rows:
                table_id = f"html-table-{len(self.tables) + 1}"
                self.tables.append(
                    OcrTable(
                        table_id=table_id,
                        source_format="html",
                        rows=list(self._current_rows),
                    )
                )
            self._current_rows = None

    def _append_rowspan_carryover_cells(self) -> None:
        """Append row-spanned cells that belong before the next explicit cell."""

        if self._current_cells is None:
            return
        column = len(self._current_cells)
        while column in self._rowspan_carryover:
            text, remaining = self._rowspan_carryover.pop(column)
            self._current_cells.append(text)
            if remaining > 1:
                self._rowspan_carryover[column] = (text, remaining - 1)
            column += 1

    @staticmethod
    def _positive_int_attr(value: str | None, *, default: int) -> int:
        """Return a positive integer HTML span attribute."""

        if value is None:
            return default
        try:
            parsed = int(value)
        except ValueError:
            return default
        return parsed if parsed > 0 else default


class GoodsExtractorMixin:
    """Mixin for goods-line extraction helpers."""

    _NOTIFICATION_LETTER_RE = re.compile(
        r"\b(?:notification|notificaiton)\s+letter\b|"
        r"\bnotification\s+of\s+forwarding\b|"
        r"уведомително\s+писмо|"
        r"препращане\s+на\s+документи",
        flags=re.IGNORECASE,
    )
    _ARRIVAL_NOTICE_RE = re.compile(
        r"\b(?:notice\s+of\s+arrival|arrival\s+notice|cargo\s+arrival\s+notice)\b|"
        r"уведомление\s+за\s+пристигане|"
        r"известие\s+за\s+пристигане",
        flags=re.IGNORECASE,
    )
    _NOTIFICATION_COMMERCIAL_INVOICE_RE = re.compile(
        r"\b(?:commercial\s+invoice|invoice\s+(?:no|number|date)|"
        r"total\s+(?:amount|cif|fob)|unit\s+price|price\s*\()",
        flags=re.IGNORECASE,
    )
    _LOGISTICS_DESCRIPTION_TAIL_RE = re.compile(
        r"(?:\s+(?:[-,;:/]\s*)?|\(\s*|[-,;:/]\s*)\b(?:(?:sea\s+)?container\s+loading|"
        r"freight\s+prepaid|shipping\s+marks?|cif\s+port\s+of)\b.*$",
        flags=re.IGNORECASE,
    )
    _LOGISTICS_ONLY_DESCRIPTION_RE = re.compile(
        r"^\s*(?:(?:sea\s+)?container\s+loading|freight\s+prepaid|"
        r"shipping\s+marks?|cif\s+port\s+of)\b.*$",
        flags=re.IGNORECASE,
    )
    _LOGISTICS_ROW_RE = re.compile(
        r"^(?:(?:sea\s+)?container\s+loading|freight\s+prepaid|"
        r"shipping\s+marks?|cif\s+port\s+of)\b|"
        r"^(?:sea\s+)?container(?:\s+(?:loading|no\.?|number|nr\.?|seal|"
        r"type|details?|stuffing)|\b)|"
        r"\bcontainer\s+(?:loading|no\.?|number|nr\.?|seal|type|details?|stuffing)\b|"
        r"\b(?:seal\s+no\.?|container\s*#|контейнер)\b",
        flags=re.IGNORECASE,
    )
    _DATE_HEADER_FRAGMENT_RE = re.compile(
        r"^\s*(?:date|tarih|дата)\s*[:./\\\-\s]*(?:\d|$)",
        flags=re.IGNORECASE,
    )

    _NON_DECLARATION_GOODS_CANDIDATE_DOCUMENT_TYPES = {
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.DISPATCH_INSTRUCTION,
        DocumentType.HEALTH_CERTIFICATE,
        DocumentType.INSTRUCTION_PAGE,
        DocumentType.NOTICE_OF_ARRIVAL,
        DocumentType.PAYMENT_ORDER,
        DocumentType.RULES_OR_GUIDANCE,
        DocumentType.SERVICE_INVOICE,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
    }
    _INVOICE_LINE_STRATEGY_REGISTRY = (
        "html_ocr_table",
        "grid_table_rows",
        "label_value_split_form",
        "plain_row",
        "fallback_single_line_invoice",
        "reviewer_rescue_candidates",
    )

    def _extract_goods_candidates(
        self,
        normalized_text: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        language_codes: list[str] | None = None,
        raw_text: str | None = None,
    ) -> list[GoodsLineCandidate]:
        """Extract candidate goods descriptions from product-labelled rows."""

        return self._extract_invoice_line_candidates(
            normalized_text,
            document_type=document_type,
            filename=filename,
            source_type=source_type,
            language_codes=language_codes,
            raw_text=raw_text,
        ).candidates

    def _extract_invoice_line_candidates(
        self,
        normalized_text: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        language_codes: list[str] | None = None,
        raw_text: str | None = None,
        document_id: str | None = None,
        segment_id: str | None = None,
    ) -> InvoiceLineExtractionResult:
        """Extract invoice line candidates through an ordered strategy registry."""

        applied_document_id = document_id or self._invoice_extraction_document_id(
            normalized_text,
            filename=filename,
        )
        if document_type in self._NON_DECLARATION_GOODS_CANDIDATE_DOCUMENT_TYPES:
            return self._build_current_invoice_line_extraction_result(
                normalized_text=normalized_text,
                document_id=applied_document_id,
                segment_id=segment_id,
                candidates=[],
                tables=[],
                strategy_attempts=[
                    InvoiceLineStrategyAttempt(
                        strategy_name="document_type_gate",
                        status="skipped",
                        reason=f"{document_type.value} is not eligible for declaration goods extraction.",
                    )
                ],
                warnings=["invoice_line_extraction_skipped_document_type"],
                unresolved_gaps=["document_type_not_eligible"],
                status_override=ExtractionRunStatus.NOT_CHECKED,
            )
        if self._is_notification_letter_document(normalized_text, filename=filename):
            return self._build_current_invoice_line_extraction_result(
                normalized_text=normalized_text,
                document_id=applied_document_id,
                segment_id=segment_id,
                candidates=[],
                tables=[],
                strategy_attempts=[
                    InvoiceLineStrategyAttempt(
                        strategy_name="document_type_gate",
                        status="skipped",
                        reason="Notification letter was not treated as an invoice line source.",
                    )
                ],
                warnings=["invoice_line_extraction_skipped_notification_letter"],
                unresolved_gaps=["notification_letter_not_eligible"],
                status_override=ExtractionRunStatus.NOT_CHECKED,
            )

        currency = self._first_currency(normalized_text)
        applied_language_codes = normalize_language_codes(language_codes or ["en"])
        tables = self._ocr_tables_from_text(
            raw_text or normalized_text,
            normalized_text,
            applied_language_codes,
        )
        strategy_candidates_seen: list[GoodsLineCandidate] = []
        strategy_batches: list[InvoiceLineCandidateBatch] = []
        attempts: list[InvoiceLineStrategyAttempt] = []
        warnings: list[str] = []
        supporting_candidate_keys: set[str] = set()

        for strategy_name in self._INVOICE_LINE_STRATEGY_REGISTRY:
            skip_reason = self._invoice_line_strategy_skip_reason(
                strategy_name,
                candidates=strategy_candidates_seen,
                tables=tables,
                normalized_text=normalized_text,
            )
            if skip_reason:
                attempts.append(
                    InvoiceLineStrategyAttempt(
                        strategy_name=strategy_name,
                        status="skipped",
                        reason=skip_reason,
                    )
                )
                continue
            try:
                strategy_candidates, strategy_warnings, reason = self._invoice_line_strategy_candidates(
                    strategy_name,
                    normalized_text=normalized_text,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    currency=currency,
                    language_codes=applied_language_codes,
                    tables=tables,
                )
            except Exception as exc:
                logger.warning("Invoice line strategy failed: %s", strategy_name)
                warning = f"invoice_line_strategy_failed:{strategy_name}"
                warnings.append(warning)
                strategy_batches.append(
                    InvoiceLineCandidateBatch(
                        source_kind="deterministic",
                        strategy_name=strategy_name,
                        status="failed",
                        reason="Strategy failed; other extraction evidence was retained.",
                    )
                )
                attempts.append(
                    InvoiceLineStrategyAttempt(
                        strategy_name=strategy_name,
                        status="error",
                        reason="Strategy failed; other extraction evidence was retained.",
                        warnings=[warning],
                    )
                )
                continue
            if document_type != DocumentType.COMMERCIAL_INVOICE:
                unique_supporting_candidates: list[GoodsLineCandidate] = []
                for candidate in strategy_candidates:
                    candidate_key = self._goods_candidate_key(candidate)
                    if candidate_key in supporting_candidate_keys:
                        continue
                    supporting_candidate_keys.add(candidate_key)
                    unique_supporting_candidates.append(candidate)
                strategy_candidates = unique_supporting_candidates
            for candidate in strategy_candidates:
                candidate.strategy_name = strategy_name
                candidate.strategy_reason = reason
            strategy_candidates_seen.extend(strategy_candidates)
            strategy_batches.append(
                InvoiceLineCandidateBatch(
                    source_kind="deterministic",
                    strategy_name=strategy_name,
                    candidates=[
                        candidate.model_copy(deep=True)
                        for candidate in strategy_candidates
                    ],
                    reason=reason,
                )
            )
            attempts.append(
                InvoiceLineStrategyAttempt(
                    strategy_name=strategy_name,
                    status="pending_fusion" if strategy_candidates else "no_candidates",
                    candidate_count=len(strategy_candidates),
                    reason=reason,
                    warnings=strategy_warnings,
                )
            )
            warnings.extend(strategy_warnings)

        self._assign_deterministic_representation_aliases(strategy_batches)
        fusion = fuse_invoice_line_candidates(
            strategy_batches,
            document_id=applied_document_id,
            segment_id=segment_id,
        )
        candidates = [candidate.model_copy(deep=True) for candidate in fusion.candidates]
        dispositions_by_strategy: dict[str, list[str]] = {}
        for fusion_input in fusion.fusion_inputs:
            dispositions_by_strategy.setdefault(fusion_input.strategy_name, []).append(
                fusion_input.disposition
            )
        attempts = [
            attempt
            if attempt.status in {"error", "skipped", "no_candidates"}
            else attempt.model_copy(
                update={
                    "status": (
                        "accepted"
                        if any(
                            disposition != "duplicate"
                            for disposition in dispositions_by_strategy.get(
                                attempt.strategy_name,
                                [],
                            )
                        )
                        else "rejected"
                    ),
                    "accepted_count": sum(
                        disposition != "duplicate"
                        for disposition in dispositions_by_strategy.get(
                            attempt.strategy_name,
                            [],
                        )
                    ),
                    "rejected_count": sum(
                        disposition == "duplicate"
                        for disposition in dispositions_by_strategy.get(
                            attempt.strategy_name,
                            [],
                        )
                    ),
                }
            )
            for attempt in attempts
        ]
        if not candidates:
            warnings.append("no_invoice_lines_extracted")
        unresolved_gaps = [
            gap
            for gap in fusion.unresolved_gap_codes
            if gap != "coverage_recompute_required"
        ]
        if self._invoice_total_is_unreconciled(normalized_text, candidates):
            unresolved_gaps.append("invoice_total_unreconciled")
        state = (
            InvoiceLineExtractionState.BLOCKED
            if not candidates
            else InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
        )
        source_row_inventory = self._invoice_table_row_inventory(
            candidates=candidates,
            tables=tables,
            document_id=applied_document_id,
            segment_id=segment_id,
            language_codes=applied_language_codes,
        )
        return self._build_current_invoice_line_extraction_result(
            normalized_text=normalized_text,
            document_id=applied_document_id,
            segment_id=segment_id,
            candidates=candidates,
            tables=tables,
            warnings=warnings,
            strategy_attempts=attempts,
            merge_diagnostics=fusion.merge_diagnostics,
            fusion_policy_version=fusion.fusion_policy_version,
            fusion_inputs=fusion.fusion_inputs,
            candidate_alternatives=fusion.candidate_alternatives,
            state=state,
            coverage_invariants_passed=False,
            unresolved_gaps=unresolved_gaps,
            recompute_coverage_after_fusion=True,
            row_inventory_override=(source_row_inventory or None),
        )

    def _assign_deterministic_representation_aliases(
        self,
        strategy_batches: Sequence[InvoiceLineCandidateBatch],
    ) -> None:
        """Alias exact cross-parser proposals from one physical source line."""

        grouped: dict[str, list[tuple[int, int, str]]] = {}
        for batch_index, batch in enumerate(strategy_batches):
            if batch.status == "failed":
                continue
            for candidate_index, candidate in enumerate(batch.candidates):
                key = self._deterministic_representation_key(candidate)
                if key:
                    grouped.setdefault(key, []).append(
                        (batch_index, candidate_index, batch.strategy_name)
                    )
        aliases_by_batch: dict[int, list[str]] = {}
        for key, items in grouped.items():
            if len({item[2] for item in items}) < 2:
                continue
            alias = "representation-" + hashlib.sha256(
                key.encode("utf-8")
            ).hexdigest()[:24]
            for batch_index, candidate_index, _strategy_name in items:
                aliases = aliases_by_batch.setdefault(
                    batch_index,
                    [""] * len(strategy_batches[batch_index].candidates),
                )
                aliases[candidate_index] = alias
        for batch_index, aliases in aliases_by_batch.items():
            strategy_batches[batch_index].candidate_identity_aliases = aliases

    @staticmethod
    def _deterministic_representation_key(
        candidate: GoodsLineCandidate,
    ) -> str:
        """Return an exact source-line key shared by deterministic parsers."""

        if not candidate.provenance:
            return ""
        provenance = candidate.provenance[0]
        if provenance.line_number is None or not provenance.excerpt.strip():
            return ""
        parser_prefixes = (
            "markdown-table-",
            "html-table-",
            "plain-table-",
            "flattened-invoice-lines",
            "split-form-invoice-lines",
        )
        parser_representation = bool(
            provenance.table_id
            and provenance.table_id.startswith(parser_prefixes)
        )
        table_scope = (
            "deterministic-parser-representation"
            if parser_representation
            else provenance.table_id or ""
        )
        row_scope = "" if parser_representation else str(provenance.row_number or 0)
        cell_scope = "|".join(sorted(set(provenance.cell_ids)))
        material = (
            candidate.description.casefold().strip(),
            "" if candidate.quantity is None else str(Decimal(str(candidate.quantity)).normalize()),
            (candidate.unit or "").casefold().strip(),
            "" if candidate.unit_price is None else str(Decimal(str(candidate.unit_price)).normalize()),
            "" if candidate.value is None else str(Decimal(str(candidate.value)).normalize()),
            candidate.currency.casefold().strip(),
            (candidate.origin_country or "").casefold().strip(),
        )
        source_scope = (
            provenance.source_document_id or provenance.source_document,
            provenance.source_segment_id,
            provenance.page_id,
            "" if provenance.page_number is None else str(provenance.page_number),
            table_scope,
            row_scope,
            cell_scope,
            str(provenance.line_number),
            re.sub(r"\s+", " ", provenance.excerpt).casefold().strip(),
        )
        return "\x1f".join((*source_scope, *material))

    def _invoice_table_row_inventory(
        self,
        *,
        candidates: Sequence[GoodsLineCandidate],
        tables: Sequence[OcrTable],
        document_id: str,
        segment_id: str | None,
        language_codes: list[str],
    ) -> list[ExtractionRowInventoryItem]:
        """Inventory every row in a deterministically recognized goods table."""

        primary_candidates: dict[str, GoodsLineCandidate] = {}
        secondary_candidate_rows: set[str] = set()
        continuation_excerpts = {
            re.sub(r"\s+", " ", provenance.excerpt).casefold().strip()
            for candidate in candidates
            for provenance in candidate.provenance
            if provenance.excerpt.strip()
        }
        for candidate in candidates:
            identities = [
                identity
                for provenance in candidate.provenance
                if (
                    identity := self._invoice_provenance_row_identity(
                        provenance,
                        document_id=document_id,
                        segment_id=segment_id,
                    )
                )
                is not None
            ]
            if not identities or not candidate.candidate_id:
                continue
            primary_index = next(
                (
                    index
                    for index, identity in enumerate(identities)
                    if build_extraction_candidate_id(
                        identity,
                        candidate_kind="source_row",
                    )
                    == candidate.candidate_id
                ),
                0,
            )
            primary_row_id = build_extraction_source_row_id(
                identities[primary_index]
            )
            primary_candidates.setdefault(primary_row_id, candidate)
            secondary_candidate_rows.update(
                build_extraction_source_row_id(identity)
                for index, identity in enumerate(identities)
                if index != primary_index
            )

        inventory: list[ExtractionRowInventoryItem] = []
        source_sequence = 0
        for table in tables:
            header_index, roles = self._table_header_roles(table, language_codes)
            if table.source_format == "plain" and table.rows:
                header_index = 0
            if header_index is None:
                continue
            for row_index, row in enumerate(table.rows):
                identity = self._invoice_table_row_identity(
                    table,
                    row,
                    row_index=row_index,
                    document_id=document_id,
                    segment_id=segment_id,
                )
                source_sequence += 1
                source_row_id = build_extraction_source_row_id(identity)
                observation_id = build_extraction_observation_id(identity)
                candidate = primary_candidates.get(source_row_id)
                if candidate is not None:
                    inventory.append(
                        ExtractionRowInventoryItem(
                            source_row_id=source_row_id,
                            source_sequence=source_sequence,
                            candidate_ids=(candidate.candidate_id,),
                            source_observation_ids=tuple(
                                dict.fromkeys(
                                    [*candidate.observation_ids, observation_id]
                                )
                            ),
                            disposition="accepted",
                            reason_codes=("source_row_candidate",),
                        )
                    )
                    continue
                if source_row_id in secondary_candidate_rows:
                    disposition = "excluded"
                    reason_code = "duplicate_parser_representation"
                else:
                    disposition, reason_code = self._invoice_table_row_disposition(
                        row,
                        row_index=row_index,
                        header_index=header_index,
                        roles=roles,
                        language_codes=language_codes,
                        continuation_excerpts=continuation_excerpts,
                    )
                inventory.append(
                    ExtractionRowInventoryItem(
                        source_row_id=source_row_id,
                        source_sequence=source_sequence,
                        source_observation_ids=(observation_id,),
                        disposition=disposition,
                        reason_codes=(reason_code,),
                        disposition_proof_origin=(
                            "deterministic_source_semantics"
                            if disposition == "excluded"
                            and reason_code
                            in _PROVEN_INVOICE_ROW_EXCLUSION_CODES
                            else None
                        ),
                        disposition_proof_version=(
                            DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
                            if disposition == "excluded"
                            and reason_code
                            in _PROVEN_INVOICE_ROW_EXCLUSION_CODES
                            else ""
                        ),
                    )
                )
        return inventory

    def _invoice_table_row_disposition(
        self,
        row: OcrTableRow,
        *,
        row_index: int,
        header_index: int,
        roles: dict[str, list[int]],
        language_codes: list[str],
        continuation_excerpts: set[str],
    ) -> tuple[str, str]:
        """Return a conservative deterministic disposition for one table row."""

        row_text = " ".join(cell for cell in row.cells if cell).strip()
        normalized = re.sub(
            r"\s+",
            " ",
            row_text or row.excerpt.strip(),
        ).strip()
        if row_index < header_index:
            return "excluded", "non_goods_preamble"
        if row_index == header_index:
            return "excluded", "table_header"
        if self._row_repeats_goods_header(row, language_codes):
            return "excluded", "repeated_table_header"
        if not normalized:
            return "excluded", "blank_row"
        if re.fullmatch(r"[-_=:;|\s]+", normalized):
            return "excluded", "separator_row"
        description = (
            self._description_from_cells(row, roles)
            if roles and row.cells
            else normalized
        )
        total_reason = self._invoice_total_label_row_reason(description)
        if total_reason is not None:
            return "excluded", total_reason
        if (
            self._invoice_non_goods_note_row_reason(description) is not None
            and self._invoice_note_row_has_no_material_cells(row, roles)
        ):
            return "excluded", "non_goods_packaging_note"
        if any(
            excerpt
            and normalized.casefold() in excerpt
            and normalized.casefold() != excerpt
            for excerpt in continuation_excerpts
        ):
            return "excluded", "description_continuation"
        if description and self._non_goods_description(description):
            return "unresolved", "non_goods_supporting_row_unverified"
        if any(character.isalpha() for character in normalized):
            return "unresolved", "unclassified_goods_row"
        return "unresolved", "unclassified_invoice_row"

    @staticmethod
    def _invoice_total_label_row_reason(value: str | None) -> str | None:
        """Recognize only closed, label-like subtotal and total rows."""

        if not value:
            return None
        normalized = re.sub(r"\s+", " ", value).casefold().strip(" :-=")
        amount_suffix = (
            r"(?:\s*[:=-]?\s*(?:[a-z]{3}\s*)?"
            r"[-+]?\d[\d\s.,']*(?:\s*[a-z]{3})?)?"
        )
        subtotal_label = (
            r"(?:sub[ -]?total(?:\s+(?:amount|value))?|zwischensumme)"
        )
        total_label = (
            r"(?:(?:invoice|grand|goods)\s+(?:total|value)"
            r"(?:\s+amount)?|total(?:\s+(?:amount|value))?|"
            r"summe|toplam|общо|vat(?:\s+(?:amount|total))?|"
            r"tax(?:\s+(?:amount|total))?)"
        )
        if re.fullmatch(subtotal_label + amount_suffix, normalized):
            return "subtotal_row"
        if re.fullmatch(total_label + amount_suffix, normalized):
            return "total_row"
        return None

    @staticmethod
    def _invoice_non_goods_note_row_reason(value: str | None) -> str | None:
        """Recognize an explicit packaging-note label, never a goods name."""

        if not value:
            return None
        normalized = re.sub(r"\s+", " ", value).casefold().strip()
        if re.match(
            r"^(?:packaging|packing|package)\s+"
            r"(?:note|notes|remark|remarks|information)\s*:",
            normalized,
        ):
            return "non_goods_packaging_note"
        return None

    @staticmethod
    def _invoice_note_row_has_no_material_cells(
        row: OcrTableRow,
        roles: dict[str, list[int]],
    ) -> bool:
        """Return whether a labelled note has no commercial row values."""

        if not row.cells:
            return True
        description_indices = set(roles.get("description", []))
        if not description_indices:
            if len(row.cells) == 1:
                description_indices = {0}
            else:
                return False
        return not any(
            cell.strip()
            for index, cell in enumerate(row.cells)
            if index not in description_indices
        )

    @staticmethod
    def _invoice_table_row_identity(
        table: OcrTable,
        row: OcrTableRow,
        *,
        row_index: int,
        document_id: str,
        segment_id: str | None,
    ) -> ExtractionSourceRowIdentity:
        """Return the canonical identity of one normalized OCR table row."""

        page_number = (
            row.page_number
            if row.page_number is not None and row.page_number > 0
            else None
        )
        row_number = (
            row.row_number
            if row.row_number is not None and row.row_number > 0
            else row_index + 1
        )
        line_number = (
            row.line_number
            if row.line_number is not None and row.line_number > 0
            else None
        )
        return ExtractionSourceRowIdentity(
            document_id=document_id,
            segment_id=segment_id,
            page_id=(f"page-{page_number}" if page_number is not None else None),
            page_number=page_number,
            table_id=table.table_id,
            row_number=row_number,
            line_number=line_number,
        )

    @staticmethod
    def _invoice_provenance_row_identity(
        provenance: EvidenceProvenance,
        *,
        document_id: str,
        segment_id: str | None,
    ) -> ExtractionSourceRowIdentity | None:
        """Return a positioned identity from candidate provenance when present."""

        row_number = (
            provenance.row_number
            if provenance.row_number is not None and provenance.row_number > 0
            else None
        )
        line_number = (
            provenance.line_number
            if provenance.line_number is not None and provenance.line_number > 0
            else None
        )
        if row_number is None and line_number is None and not provenance.cell_ids:
            return None
        page_number = (
            provenance.page_number
            if provenance.page_number is not None and provenance.page_number > 0
            else None
        )
        return ExtractionSourceRowIdentity(
            document_id=provenance.source_document_id or document_id,
            segment_id=provenance.source_segment_id or segment_id,
            page_id=(
                provenance.page_id
                or (f"page-{page_number}" if page_number is not None else None)
            ),
            page_number=page_number,
            table_id=provenance.table_id or None,
            row_number=row_number,
            line_number=line_number,
            cell_ids=tuple(sorted(set(provenance.cell_ids))),
        )

    def _build_current_invoice_line_extraction_result(
        self,
        *,
        normalized_text: str,
        document_id: str,
        segment_id: str | None,
        candidates: list[GoodsLineCandidate],
        tables: list[OcrTable],
        warnings: list[str],
        strategy_attempts: list[InvoiceLineStrategyAttempt],
        merge_diagnostics: list[InvoiceLineMergeDiagnostic] | None = None,
        fusion_policy_version: str = "",
        fusion_inputs: list[InvoiceLineFusionInput] | None = None,
        candidate_alternatives: list[InvoiceLineCandidateAlternative] | None = None,
        state: InvoiceLineExtractionState = InvoiceLineExtractionState.BLOCKED,
        coverage_invariants_passed: bool = False,
        unresolved_gaps: list[str] | None = None,
        input_artifact_ids: Sequence[str] | None = None,
        force_recompute_identity: bool = False,
        status_override: ExtractionRunStatus | None = None,
        prior_quantity_price_checks_passed: bool | None = None,
        prior_line_total_check_passed: bool | None = None,
        prior_currency_check_passed: bool | None = None,
        recompute_coverage_after_fusion: bool = False,
        row_inventory_override: Sequence[ExtractionRowInventoryItem] | None = None,
        declared_total: ExactCustomsNumber | None = None,
        declared_subtotal: ExactCustomsNumber | None = None,
        transaction_currency: str | None = None,
        explicit_currency_conversion: bool = False,
        allow_negative_rows: bool = False,
        coverage_inputs: InvoiceCoverageReplayInputs | None = None,
        prior_coverage: ExtractionCoverageReport | None = None,
    ) -> InvoiceLineExtractionResult:
        """Build an invoice extraction using the authoritative coverage gate."""

        candidates = [candidate.model_copy(deep=True) for candidate in candidates]
        applied_gaps = list(dict.fromkeys(unresolved_gaps or []))
        row_inventory: list[ExtractionRowInventoryItem] = []
        inferred_anchor_sequences: set[int] = set()
        candidate_id_map: dict[str, str] = {}
        for source_sequence, candidate in enumerate(candidates, 1):
            effective_currency = effective_candidate_currency(candidate)
            if not candidate.currency.strip() and isinstance(
                effective_currency,
                str,
            ):
                candidate.currency = effective_currency
            prior_candidate_id = candidate.candidate_id
            if not candidate.provenance:
                candidate.provenance = [
                    EvidenceProvenance(
                        source_document_id=document_id,
                        source_segment_id=segment_id or "",
                        source_type="deterministic_row_sequence",
                        field_path="goods.description",
                        line_number=source_sequence,
                        source_region="extracted-row-sequence",
                        confidence=candidate.confidence,
                    )
                ]
                inferred_anchor_sequences.add(source_sequence)
            elif not any(
                provenance.row_number is not None
                or provenance.line_number is not None
                or bool(provenance.cell_ids)
                for provenance in candidate.provenance
            ):
                candidate.provenance[0].line_number = source_sequence
                candidate.provenance[0].source_region = "extracted-row-sequence"
                inferred_anchor_sequences.add(source_sequence)
            for provenance in candidate.provenance:
                if not provenance.source_document_id:
                    provenance.source_document_id = document_id
                if segment_id and not provenance.source_segment_id:
                    provenance.source_segment_id = segment_id
            inventory_item = stamp_goods_candidate_source_identity(
                candidate,
                document_id=document_id,
                segment_id=segment_id,
                source_sequence=source_sequence,
                force_recompute=force_recompute_identity,
            )
            if inventory_item is not None:
                if prior_candidate_id and prior_candidate_id != candidate.candidate_id:
                    candidate_id_map[prior_candidate_id] = candidate.candidate_id
                if source_sequence in inferred_anchor_sequences:
                    inventory_item = inventory_item.model_copy(
                        update={
                            "disposition": "accepted",
                            "reason_codes": ("source_row_anchor_inferred",),
                        }
                    )
                row_inventory.append(inventory_item)

        row_inventory = self._merge_invoice_coverage_inventory(
            generated=row_inventory,
            supplied=row_inventory_override,
            candidate_id_map=candidate_id_map,
        )
        if any(
            item.disposition == "excluded" and item.candidate_ids
            for item in row_inventory
        ):
            applied_gaps.append("source_row_exclusion_candidate_present")
        if any(item.disposition == "unresolved" for item in row_inventory):
            applied_gaps.append("source_row_unresolved")

        applied_fusion_inputs = [
            item.model_copy(
                deep=True,
                update={
                    "output_candidate_ids": tuple(
                        candidate_id_map.get(candidate_id, candidate_id)
                        for candidate_id in item.output_candidate_ids
                    )
                },
            )
            for item in (fusion_inputs or [])
        ]
        applied_candidate_alternatives = [
            item.model_copy(
                deep=True,
                update={
                    "selected_candidate_id": candidate_id_map.get(
                        item.selected_candidate_id,
                        item.selected_candidate_id,
                    )
                },
            )
            for item in (candidate_alternatives or [])
        ]
        applied_merge_diagnostics = [
            item.model_copy(
                deep=True,
                update={
                    "output_candidate_ids": tuple(
                        candidate_id_map.get(candidate_id, candidate_id)
                        for candidate_id in item.output_candidate_ids
                    )
                },
            )
            for item in (merge_diagnostics or [])
        ]

        source_anchors_complete = bool(candidates) and not inferred_anchor_sequences
        quantity_price_check = self._conservative_invoice_check(
            self._invoice_quantity_price_check(candidates),
            prior_quantity_price_checks_passed,
        )
        currency_check = self._conservative_invoice_check(
            self._invoice_currency_check(candidates),
            prior_currency_check_passed,
        )
        line_total_check = self._conservative_invoice_check(
            self._invoice_line_total_check(normalized_text, candidates),
            prior_line_total_check_passed,
        )
        if (
            prior_line_total_check_passed is False
            and self._invoice_line_total_check(normalized_text, candidates) is None
        ):
            applied_gaps.append("prior_line_total_check_failed")
        exact_number_review_required = any(
            exact_number is not None
            and (
                exact_number.ambiguous
                or exact_number.requires_review
                or exact_number.migrated_from_float
            )
            for candidate in candidates
            for exact_number in (
                candidate.exact_quantity,
                candidate.exact_unit_price,
                candidate.exact_value,
            )
        )
        material_measure_missing = any(
            candidate.exact_value is None
            and candidate.value is None
            and not (
                (candidate.exact_quantity is not None or candidate.quantity is not None)
                and (
                    candidate.exact_unit_price is not None
                    or candidate.unit_price is not None
                )
            )
            for candidate in candidates
        )
        material_currency_missing = any(
            (
                candidate.exact_value is not None
                or candidate.value is not None
                or candidate.exact_unit_price is not None
                or candidate.unit_price is not None
            )
            and not (
                candidate.currency.strip()
                or any(
                    exact_number is not None
                    and exact_number.currency
                    and exact_number.currency.strip()
                    for exact_number in (
                        candidate.exact_unit_price,
                        candidate.exact_value,
                    )
                )
            )
            for candidate in candidates
        )
        if not source_anchors_complete and candidates:
            applied_gaps.append("candidate_source_anchor_missing")
        if quantity_price_check is False:
            applied_gaps.append("quantity_price_reconciliation_failed")
        if currency_check is False:
            applied_gaps.append("currency_reconciliation_failed")
        if line_total_check is False:
            applied_gaps.append("invoice_total_unreconciled")
        if exact_number_review_required:
            applied_gaps.append("exact_number_source_precision_unverified")
        if material_measure_missing:
            applied_gaps.append("invoice_line_material_field_missing")
        if material_currency_missing:
            applied_gaps.append("invoice_line_material_field_missing")
        applied_gaps = list(dict.fromkeys(applied_gaps))

        legacy_state = state
        legacy_passed = coverage_invariants_passed
        if candidates and not source_anchors_complete:
            legacy_state = InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW
            legacy_passed = False
        if (
            recompute_coverage_after_fusion
            and candidates
            and source_anchors_complete
            and not applied_gaps
        ):
            legacy_state = InvoiceLineExtractionState.COMPLETE
            legacy_passed = True
        if applied_gaps and legacy_state == InvoiceLineExtractionState.COMPLETE:
            legacy_state = InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
            legacy_passed = False
        if status_override in {ExtractionRunStatus.FAILED, ExtractionRunStatus.NOT_CHECKED}:
            legacy_state = InvoiceLineExtractionState.BLOCKED
            legacy_passed = False
        legacy_status = status_override or {
            InvoiceLineExtractionState.COMPLETE: ExtractionRunStatus.COMPLETE,
            InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY: ExtractionRunStatus.NEEDS_REVIEW,
            InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW: ExtractionRunStatus.NEEDS_REVIEW,
            InvoiceLineExtractionState.BLOCKED: ExtractionRunStatus.BLOCKED,
        }[legacy_state]
        candidate_ids = [candidate.candidate_id for candidate in candidates]
        input_observation_ids = list(
            dict.fromkeys(
                [
                    *(
                        observation_id
                        for item in row_inventory
                        for observation_id in item.source_observation_ids
                    ),
                    *(
                        observation_id
                        for candidate in candidates
                        for observation_id in candidate.observation_ids
                    ),
                ]
            )
        )
        accepted_ids = [
            candidate_id
            for item in row_inventory
            if item.disposition == "accepted"
            for candidate_id in item.candidate_ids
        ]
        duplicate_ids = [
            candidate_id
            for item in row_inventory
            if item.disposition == "duplicate"
            for candidate_id in item.candidate_ids
        ]
        legacy_coverage = ExtractionCoverageReport(
            status=legacy_status,
            line_state=legacy_state,
            invoice_signal_count=self._invoice_signal_count(normalized_text),
            source_table_count=len(tables),
            source_row_signal_count=len(row_inventory),
            candidate_row_count=len(candidate_ids),
            accepted_row_count=len(accepted_ids),
            duplicate_candidate_count=len(duplicate_ids),
            material_field_missing=(
                (["line_items"] if not candidates else [])
                + (["line_items[*].value_or_quantity_price"] if material_measure_missing else [])
                + (["line_items[*].currency"] if material_currency_missing else [])
            ),
            unresolved_gap_codes=applied_gaps,
            quantity_price_checks_passed=quantity_price_check,
            line_total_check_passed=line_total_check,
            currency_check_passed=currency_check,
            source_anchor_check_passed=source_anchors_complete,
            candidate_row_ids=candidate_ids,
            accepted_candidate_ids=accepted_ids,
            duplicate_candidate_ids=duplicate_ids,
            input_observation_ids=input_observation_ids,
        )
        active_gaps, cross_document_warnings = self._invoice_coverage_gap_inputs(
            applied_gaps
        )
        source_declared_total = self._invoice_declared_total_exact(
            normalized_text,
            candidates,
        )
        replay_inputs = (
            coverage_inputs.model_copy(deep=True)
            if coverage_inputs is not None
            else None
        )
        inferred_currency = self._single_invoice_currency(candidates)
        invoice_policy = get_review_schema(
            DocumentType.COMMERCIAL_INVOICE
        ).totals_policy.model_copy(deep=True)
        if replay_inputs is None:
            initial_total = declared_total or source_declared_total
            replay_inputs = InvoiceCoverageReplayInputs(
                declared_total=initial_total,
                declared_total_origin=(
                    FieldValueOrigin.PRINTED
                    if initial_total is not None
                    else FieldValueOrigin.MISSING
                ),
                declared_subtotal=declared_subtotal,
                declared_subtotal_origin=(
                    FieldValueOrigin.PRINTED
                    if declared_subtotal is not None
                    else FieldValueOrigin.MISSING
                ),
                transaction_currency=transaction_currency or inferred_currency,
                transaction_currency_origin=(
                    FieldValueOrigin.PRINTED
                    if transaction_currency
                    else FieldValueOrigin.INFERRED
                    if inferred_currency
                    else FieldValueOrigin.MISSING
                ),
                totals_policy=invoice_policy,
                explicit_currency_conversion=explicit_currency_conversion,
                allow_negative_rows=allow_negative_rows,
            )
        if source_declared_total is not None:
            replay_updates: dict[str, object] = {}
            if (
                replay_inputs.declared_total is None
                or replay_inputs.declared_total_origin
                in {
                    FieldValueOrigin.CALCULATED,
                    FieldValueOrigin.INFERRED,
                    FieldValueOrigin.MISSING,
                }
            ):
                replay_updates.update(
                    declared_total=source_declared_total,
                    declared_total_origin=FieldValueOrigin.PRINTED,
                )
            if replay_inputs.totals_policy.mode is ReviewTotalsMode.NONE:
                replay_updates["totals_policy"] = invoice_policy
            if replay_inputs.transaction_currency is None and inferred_currency:
                replay_updates.update(
                    transaction_currency=inferred_currency,
                    transaction_currency_origin=FieldValueOrigin.INFERRED,
                )
            if replay_updates:
                replay_inputs = replay_inputs.model_copy(
                    update=replay_updates,
                    deep=True,
                )
        replay_is_active = replay_inputs is not None
        persisted_replay_inputs = replay_inputs or InvoiceCoverageReplayInputs()
        replay_gap = persisted_replay_inputs.total_reconciliation_gap_code
        if replay_gap is not None:
            active_gaps.append(replay_gap)
        applied_total = (
            persisted_replay_inputs.evaluation_declared_total
            if replay_is_active
            else declared_total or source_declared_total
        )
        applied_subtotal = (
            persisted_replay_inputs.evaluation_declared_subtotal
            if replay_is_active
            else declared_subtotal
        )
        applied_transaction_currency = (
            persisted_replay_inputs.evaluation_transaction_currency
            if replay_is_active
            else transaction_currency
        ) or transaction_currency or self._single_invoice_currency(candidates)
        applied_explicit_conversion = (
            persisted_replay_inputs.explicit_currency_conversion
            if replay_is_active
            else explicit_currency_conversion
        )
        applied_allow_negative_rows = (
            persisted_replay_inputs.allow_negative_rows
            if replay_is_active
            else allow_negative_rows
        )
        shadow_coverage = prior_coverage or legacy_coverage
        shadow_passed = (
            prior_coverage.status is ExtractionRunStatus.COMPLETE
            and prior_coverage.line_state is InvoiceLineExtractionState.COMPLETE
            if prior_coverage is not None
            else legacy_passed
        )
        evaluation_input = InvoiceCoverageEvaluationInput(
            evaluator_version=INVOICE_COVERAGE_EVALUATOR_VERSION,
            document_id=document_id or "unknown-invoice-document",
            segment_id=segment_id,
            candidates=tuple(candidates),
            row_inventory=tuple(row_inventory),
            candidate_alternatives=tuple(applied_candidate_alternatives),
            invoice_signal_count=self._invoice_signal_count(normalized_text),
            source_table_count=len(tables),
            declared_total=applied_total,
            declared_subtotal=applied_subtotal,
            amount_sources=persisted_replay_inputs.amount_sources,
            transaction_currency=applied_transaction_currency,
            explicit_currency_conversion=applied_explicit_conversion,
            allow_negative_rows=applied_allow_negative_rows,
            require_balanced=(
                persisted_replay_inputs.totals_policy.require_balanced
            ),
            required_line_fields=("description", "line_value", "currency"),
            material_line_fields=(),
            prior_gap_codes=tuple(active_gaps),
            cross_document_warning_codes=tuple(cross_document_warnings),
            status_override=status_override,
            legacy_coverage=shadow_coverage,
            legacy_coverage_invariants_passed=shadow_passed,
        )
        evaluation = evaluate_invoice_line_coverage(evaluation_input)
        persisted_evaluation_input = (
            canonicalize_invoice_coverage_evaluation_input(
                evaluation_input,
                evaluation,
            )
        )
        return InvoiceLineExtractionResult(
            schema_version="invoice_line_extraction_result.v2",
            document_id=document_id,
            segment_id=segment_id,
            input_artifact_ids=list(dict.fromkeys(input_artifact_ids or [])),
            input_observation_ids=list(evaluation.coverage.input_observation_ids),
            extractor_profile_version="candidate_r3.contract.v1",
            status=evaluation.coverage.status,
            coverage=evaluation.coverage,
            coverage_inputs=persisted_replay_inputs,
            coverage_evaluation_input=persisted_evaluation_input,
            requested_keys=list(evaluation.requested_keys),
            not_found_keys=list(evaluation.not_found_keys),
            unresolved_keys=list(evaluation.unresolved_keys),
            row_inventory=list(evaluation.row_inventory),
            candidates=list(evaluation.candidates),
            tables=tables,
            warnings=warnings,
            strategy_attempts=strategy_attempts,
            merge_diagnostics=applied_merge_diagnostics,
            fusion_policy_version=fusion_policy_version,
            fusion_inputs=applied_fusion_inputs,
            candidate_alternatives=applied_candidate_alternatives,
            state=evaluation.coverage.line_state,
            coverage_invariants_passed=evaluation.coverage_invariants_passed,
            unresolved_gaps=list(
                dict.fromkeys(
                    [
                        *evaluation.coverage.unresolved_gap_codes,
                        *(
                            ["invoice_line_material_measure_missing"]
                            if material_measure_missing
                            else []
                        ),
                        *(
                            ["invoice_line_currency_missing"]
                            if material_currency_missing
                            else []
                        ),
                    ]
                )
            ),
        )

    @staticmethod
    def _merge_invoice_coverage_inventory(
        *,
        generated: Sequence[ExtractionRowInventoryItem],
        supplied: Sequence[ExtractionRowInventoryItem] | None,
        candidate_id_map: dict[str, str],
    ) -> list[ExtractionRowInventoryItem]:
        """Merge full evidence inventory with generated candidate identities."""

        generated_items = [item.model_copy(deep=True) for item in generated]
        if supplied is None:
            return generated_items
        known_candidate_ids = {
            candidate_id
            for item in generated_items
            for candidate_id in item.candidate_ids
        }
        generated_by_row = {item.source_row_id: item for item in generated_items}
        generated_by_candidate = {
            candidate_id: item
            for item in generated_items
            for candidate_id in item.candidate_ids
        }
        merged: list[ExtractionRowInventoryItem] = []
        owned_candidates: set[str] = set()
        used_rows: set[str] = set()
        used_sequences: set[int] = set()
        for supplied_item in sorted(
            supplied,
            key=lambda item: (item.source_sequence, item.source_row_id),
        ):
            mapped_ids = tuple(
                dict.fromkeys(
                    candidate_id_map.get(candidate_id, candidate_id)
                    for candidate_id in supplied_item.candidate_ids
                    if candidate_id_map.get(candidate_id, candidate_id)
                    in known_candidate_ids
                )
            )
            generated_item = generated_by_row.get(supplied_item.source_row_id)
            if generated_item is None:
                generated_item = next(
                    (
                        generated_by_candidate[candidate_id]
                        for candidate_id in mapped_ids
                        if candidate_id in generated_by_candidate
                    ),
                    None,
                )
            if generated_item is not None:
                mapped_ids = generated_item.candidate_ids
                source_row_id = generated_item.source_row_id
                observation_ids = tuple(
                    dict.fromkeys(
                        [
                            *supplied_item.source_observation_ids,
                            *generated_item.source_observation_ids,
                        ]
                    )
                )
                disposition, reason_codes = (
                    GoodsExtractorMixin._preserved_invoice_row_disposition(
                        supplied_item,
                        generated_disposition=generated_item.disposition,
                    )
                )
            else:
                source_row_id = supplied_item.source_row_id
                observation_ids = supplied_item.source_observation_ids
                disposition, reason_codes = (
                    GoodsExtractorMixin._preserved_invoice_row_disposition(
                        supplied_item,
                        generated_disposition=None,
                    )
                )
                if disposition is None:
                    continue
            mapped_ids = tuple(
                candidate_id
                for candidate_id in mapped_ids
                if candidate_id not in owned_candidates
            )
            if not mapped_ids and disposition in {"accepted", "duplicate"}:
                continue
            sequence = supplied_item.source_sequence
            if source_row_id in used_rows:
                continue
            if sequence in used_sequences:
                sequence = max(used_sequences, default=0) + 1
            merged.append(
                supplied_item.model_copy(
                    update={
                        "source_row_id": source_row_id,
                        "source_sequence": sequence,
                        "candidate_ids": mapped_ids,
                        "source_observation_ids": observation_ids,
                        "disposition": disposition,
                        "reason_codes": tuple(dict.fromkeys(reason_codes)),
                        "disposition_proof_origin": (
                            supplied_item.disposition_proof_origin
                            if disposition == "excluded"
                            else None
                        ),
                        "disposition_proof_version": (
                            supplied_item.disposition_proof_version
                            if disposition == "excluded"
                            else ""
                        ),
                    },
                    deep=True,
                )
            )
            owned_candidates.update(mapped_ids)
            used_rows.add(source_row_id)
            used_sequences.add(sequence)
        for generated_item in generated_items:
            missing_ids = tuple(
                candidate_id
                for candidate_id in generated_item.candidate_ids
                if candidate_id not in owned_candidates
            )
            if not missing_ids:
                continue
            sequence = generated_item.source_sequence
            if sequence in used_sequences:
                sequence = max(used_sequences, default=0) + 1
            merged.append(
                generated_item.model_copy(
                    update={
                        "source_sequence": sequence,
                        "candidate_ids": missing_ids,
                    },
                    deep=True,
                )
            )
            owned_candidates.update(missing_ids)
            used_sequences.add(sequence)
        return sorted(merged, key=lambda item: (item.source_sequence, item.source_row_id))

    @staticmethod
    def _preserved_invoice_row_disposition(
        supplied_item: ExtractionRowInventoryItem,
        *,
        generated_disposition: str | None,
    ) -> tuple[str | None, list[str]]:
        """Keep non-candidate evidence conservative across candidate rebuilds."""

        reasons = list(supplied_item.reason_codes)
        if supplied_item.disposition in {"accepted", "duplicate"}:
            if generated_disposition is None:
                return None, reasons
            return generated_disposition, reasons
        if supplied_item.disposition == "unresolved":
            return "unresolved", reasons
        if (
            supplied_item.disposition_proof_origin
            == "deterministic_source_semantics"
            and supplied_item.disposition_proof_version
            == DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
            and _PROVEN_INVOICE_ROW_EXCLUSION_CODES & set(reasons)
        ):
            return "excluded", reasons
        reasons.append("unrecognized_exclusion_reason")
        return "unresolved", reasons

    @staticmethod
    def _invoice_coverage_gap_inputs(
        gaps: Sequence[str],
    ) -> tuple[list[str], list[str]]:
        """Split active extraction gaps from warning-only packing/weight gaps."""

        active: list[str] = []
        warnings: list[str] = []
        for normalized in filter_recomputable_invoice_coverage_gaps(gaps):
            target = (
                warnings
                if any(token in normalized for token in ("packing", "weight"))
                else active
            )
            target.append(normalized)
        return list(dict.fromkeys(active)), list(dict.fromkeys(warnings))

    def _invoice_declared_total_exact(
        self,
        normalized_text: str,
        candidates: Sequence[GoodsLineCandidate],
    ) -> ExactCustomsNumber | None:
        """Parse the printed invoice/goods total without binary float conversion."""

        total_lines = [
            line
            for line in normalized_text.splitlines()
            if re.search(
                r"\b(?:grand\s+total|(?:invoice|goods)\s+(?:total|value)|"
                r"total\s+(?:invoice(?:\s+value)?|amount))\b",
                line,
                re.IGNORECASE,
            )
        ]
        if not total_lines:
            return None
        matches = list(
            re.finditer(
                r"(?<![A-Za-z0-9-])[-+]?(?:\d{1,3}(?:[,\.\s]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)(?![A-Za-z0-9-])",
                total_lines[-1],
            )
        )
        matches = [
            match
            for match in matches
            if not self._amount_match_is_percent(total_lines[-1], match)
            and not self._amount_match_is_slash_ratio(total_lines[-1], match)
        ]
        if not matches:
            return None
        try:
            parsed = ExactCustomsNumber.parse(
                matches[-1].group(0),
                locale=None,
                currency=self._single_invoice_currency(candidates),
            )
        except ValueError:
            return None
        return parsed

    @staticmethod
    def _single_invoice_currency(
        candidates: Sequence[GoodsLineCandidate],
    ) -> str | None:
        """Return one consistent row currency, leaving conflicts to evaluation."""

        currencies: set[str] = set()
        for candidate in candidates:
            currency = effective_candidate_currency(candidate)
            if isinstance(currency, tuple):
                currencies.update(currency)
            elif currency:
                currencies.add(currency)
        return next(iter(currencies)) if len(currencies) == 1 else None

    @staticmethod
    def _conservative_invoice_check(
        recomputed: bool | None,
        prior: bool | None,
    ) -> bool | None:
        """Combine coverage checks without allowing a prior failure to disappear."""

        if prior is False:
            return False
        if recomputed is None and prior is True:
            return True
        return recomputed

    def _invoice_extraction_document_id(
        self,
        normalized_text: str,
        *,
        filename: str,
    ) -> str:
        """Return an opaque content identity when intake supplied no document ID."""

        identity_input = normalized_text.strip() or filename.strip()
        digest = hashlib.sha256(identity_input.encode("utf-8")).hexdigest()[:24]
        return f"document-{digest}"

    def _invoice_candidate_field_accounting(
        self,
        candidates: Sequence[GoodsLineCandidate],
    ) -> tuple[list[str], list[str]]:
        """Return requested and explicit-not-found keys for accepted rows."""

        requested: list[str] = []
        not_found: list[str] = []
        for candidate in candidates:
            prefix = f"line_items[{candidate.candidate_id}]"
            values = (
                ("description", candidate.description),
                (
                    "quantity",
                    candidate.exact_quantity.value if candidate.exact_quantity is not None else candidate.quantity,
                ),
                ("unit", candidate.unit),
                (
                    "unit_price",
                    candidate.exact_unit_price.value
                    if candidate.exact_unit_price is not None
                    else candidate.unit_price,
                ),
                (
                    "line_value",
                    candidate.exact_value.value if candidate.exact_value is not None else candidate.value,
                ),
                ("currency", candidate.currency),
                ("origin_country", candidate.origin_country),
            )
            for field_name, value in values:
                key = f"{prefix}.{field_name}"
                requested.append(key)
                if value is None or (isinstance(value, str) and not value.strip()):
                    not_found.append(key)
        return requested, not_found

    def _invoice_signal_count(self, normalized_text: str) -> int:
        """Count source lines carrying deterministic invoice structure signals."""

        signal_pattern = re.compile(
            r"\b(?:commercial\s+invoice|invoice\s+(?:no|number|date|total)|"
            r"description\s+of\s+goods|unit[-\s]*price|goods\s+value|grand\s+total)\b",
            re.IGNORECASE,
        )
        return sum(1 for line in normalized_text.splitlines() if signal_pattern.search(line))

    def _invoice_quantity_price_check(
        self,
        candidates: Sequence[GoodsLineCandidate],
    ) -> bool | None:
        """Check quantity times unit price only when all three values are present."""

        checked = False
        for candidate in candidates:
            quantity = candidate.exact_quantity.value if candidate.exact_quantity is not None else candidate.quantity
            unit_price = (
                candidate.exact_unit_price.value if candidate.exact_unit_price is not None else candidate.unit_price
            )
            value = candidate.exact_value.value if candidate.exact_value is not None else candidate.value
            if quantity is None or unit_price is None or value is None:
                continue
            checked = True
            quantity_decimal = Decimal(str(quantity))
            unit_price_decimal = Decimal(str(unit_price))
            value_decimal = Decimal(str(value))
            if abs((quantity_decimal * unit_price_decimal) - value_decimal) > Decimal("0.01"):
                return False
        return True if checked else None

    def _invoice_currency_check(
        self,
        candidates: Sequence[GoodsLineCandidate],
    ) -> bool | None:
        """Check explicit and exact monetary currency consistency."""

        currencies: set[str] = set()
        for candidate in candidates:
            effective_currency = effective_candidate_currency(candidate)
            if isinstance(effective_currency, tuple):
                currencies.update(effective_currency)
            elif effective_currency:
                currencies.add(effective_currency)
        if not currencies:
            return None
        return len(currencies) == 1

    def _invoice_line_total_check(
        self,
        normalized_text: str,
        candidates: Sequence[GoodsLineCandidate],
    ) -> bool | None:
        """Check extracted row values against an explicit invoice total."""

        total_lines = [
            line
            for line in normalized_text.splitlines()
            if re.search(r"\b(?:invoice|grand|goods)\s+total\b", line, re.IGNORECASE)
        ]
        if not total_lines or not candidates:
            return None
        expected_float = self._numeric_amount_from_text(total_lines[-1])
        values = [candidate.value for candidate in candidates]
        if expected_float is None or any(value is None for value in values):
            return None
        return not self._invoice_total_is_unreconciled(normalized_text, candidates)

    def _invoice_total_is_unreconciled(
        self,
        normalized_text: str,
        candidates: Sequence[GoodsLineCandidate],
    ) -> bool:
        """Return whether explicit invoice total differs from extracted rows."""

        total_lines = [
            line
            for line in normalized_text.splitlines()
            if re.search(r"\b(?:invoice|grand|goods)\s+total\b", line, re.IGNORECASE)
        ]
        if not total_lines or not candidates:
            return False
        expected_float = self._numeric_amount_from_text(total_lines[-1])
        values = [candidate.value for candidate in candidates]
        if expected_float is None or any(value is None for value in values):
            return False
        expected = Decimal(str(expected_float))
        actual = sum((Decimal(str(value)) for value in values if value is not None), Decimal("0"))
        return abs(expected - actual) > Decimal("0.01")

    def _invoice_line_strategy_skip_reason(
        self,
        strategy_name: str,
        *,
        candidates: Sequence[GoodsLineCandidate],
        tables: Sequence[OcrTable],
        normalized_text: str,
    ) -> str:
        """Return a recorded deterministic non-applicability reason."""

        if not candidates:
            return ""
        has_plain_table = any(table.source_format == "plain" for table in tables)
        if (
            strategy_name == "grid_table_rows"
            and any(table.source_format in {"html", "markdown"} for table in tables)
            and not self._invoice_total_is_unreconciled(normalized_text, candidates)
        ):
            return "Complete structured table rows reconcile; overlapping grid recovery is not applicable."
        if strategy_name == "plain_row":
            return "Structured candidates exist; overlapping plain-row fallback is not applicable."
        if (
            strategy_name == "label_value_split_form"
            and any(table.source_format in {"html", "markdown"} for table in tables)
            and not self._invoice_total_is_unreconciled(normalized_text, candidates)
        ):
            return "Complete structured table rows exist; split-form recovery is not applicable."
        if strategy_name == "fallback_single_line_invoice" and (
            not has_plain_table or not self._invoice_total_is_unreconciled(normalized_text, candidates)
        ):
            return "Completeness evidence does not require flattened-row recovery."
        if strategy_name == "reviewer_rescue_candidates":
            return "Higher-structure candidates exist; low-structure fallback is not applicable."
        return ""

    def _invoice_line_strategy_candidates(
        self,
        strategy_name: str,
        *,
        normalized_text: str,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        language_codes: list[str],
        tables: list[OcrTable],
    ) -> tuple[list[GoodsLineCandidate], list[str], str]:
        """Return candidates, warnings, and reason for one registry strategy."""

        match strategy_name:
            case "html_ocr_table":
                html_tables = [table for table in tables if table.source_format in {"html", "markdown"}]
                if not html_tables:
                    return [], [], "No HTML or markdown OCR tables were found."
                candidates, warnings = self._invoice_line_candidates_from_tables(
                    html_tables,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    currency=currency,
                    language_codes=language_codes,
                )
                reason = (
                    "Accepted goods rows from HTML/markdown OCR table anchors."
                    if candidates
                    else f"{len(html_tables)} HTML/markdown OCR table(s) had no goods rows."
                )
                return candidates, warnings, reason
            case "grid_table_rows":
                efatura_candidates = self._extract_turkish_efatura_multiline_candidates(
                    normalized_text,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    currency=currency,
                )
                if efatura_candidates:
                    return (
                        efatura_candidates,
                        [],
                        "Accepted goods rows from Turkish e-Fatura grid lines.",
                    )
                plain_tables = [table for table in tables if table.source_format == "plain"]
                if not plain_tables:
                    return [], [], "No plain OCR grid/table rows were found."
                candidates, warnings = self._invoice_line_candidates_from_tables(
                    plain_tables,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    currency=currency,
                    language_codes=language_codes,
                )
                reason = (
                    "Accepted goods rows from plain OCR grid/table rows."
                    if candidates
                    else f"{len(plain_tables)} plain OCR table(s) had no goods rows."
                )
                return candidates, warnings, reason
            case "label_value_split_form":
                candidates = self._extract_split_form_invoice_line_candidates(
                    normalized_text,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    currency=currency,
                )
                reason = (
                    "Accepted goods rows from label-value split invoice form."
                    if candidates
                    else "No label-value split invoice form rows matched."
                )
                return candidates, [], reason
            case "plain_row":
                candidates = self._extract_description_weight_amount_invoice_candidates(
                    normalized_text,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    currency=currency,
                )
                reason = (
                    "Accepted goods rows from description/weight/amount plain rows."
                    if candidates
                    else "No description/weight/amount plain rows matched."
                )
                return candidates, [], reason
            case "fallback_single_line_invoice":
                candidates = self._fallback_single_line_invoice_candidates(
                    normalized_text,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    currency=currency,
                    language_codes=language_codes,
                )
                reason = (
                    "Accepted goods rows from single-line flattened invoice rows."
                    if candidates
                    else "No single-line flattened invoice rows matched."
                )
                return candidates, [], reason
            case "reviewer_rescue_candidates":
                candidates = self._reviewer_rescue_invoice_line_candidates(
                    normalized_text,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    currency=currency,
                    language_codes=language_codes,
                )
                reason = (
                    "Accepted low-structure reviewer-rescue goods candidates."
                    if candidates
                    else "No reviewer-rescue goods candidates matched."
                )
                return candidates, [], reason
            case _:
                return [], [], f"Unknown invoice line strategy {strategy_name!r}."

    def _invoice_line_candidates_from_tables(
        self,
        tables: list[OcrTable],
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        language_codes: list[str],
    ) -> tuple[list[GoodsLineCandidate], list[str]]:
        """Extract candidates from pre-parsed OCR tables with table warnings."""

        candidates: list[GoodsLineCandidate] = []
        warnings: list[str] = []
        for table in tables:
            table_candidates = self._goods_candidates_from_ocr_table(
                table,
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                currency=currency,
                language_codes=language_codes,
            )
            if not table_candidates:
                warnings.append(f"no_goods_rows:{table.table_id}")
            candidates.extend(table_candidates)
        return candidates, warnings

    def _accept_invoice_line_strategy_candidates(
        self,
        accepted: list[GoodsLineCandidate],
        candidates: list[GoodsLineCandidate],
        *,
        strategy_name: str,
        strategy_reason: str,
        seen: set[str],
        seen_identity: set[str],
        merge_diagnostics: list[InvoiceLineMergeDiagnostic],
    ) -> int:
        """Append non-duplicate strategy candidates and record de-dupe decisions."""

        accepted_count = 0
        for candidate in candidates:
            key = self._goods_candidate_key(candidate)
            identity = self._goods_candidate_identity_key(candidate)
            duplicate_reason = ""
            duplicate_key = key
            if key in seen:
                duplicate_reason = "Duplicate candidate matched full goods/value key."
            elif identity in seen_identity and self._has_cross_strategy_identity_match(
                accepted,
                identity=identity,
                strategy_name=strategy_name,
            ):
                duplicate_reason = "Duplicate candidate matched goods identity key across strategies."
                duplicate_key = identity
            if duplicate_reason:
                merge_diagnostics.append(
                    InvoiceLineMergeDiagnostic(
                        action="deduped",
                        strategy_name=strategy_name,
                        description=candidate.description,
                        candidate_key=duplicate_key,
                        reason=duplicate_reason,
                    )
                )
                continue
            candidate.strategy_name = strategy_name
            candidate.strategy_reason = strategy_reason
            seen.add(key)
            seen_identity.add(identity)
            accepted.append(candidate)
            accepted_count += 1
        return accepted_count

    def _has_cross_strategy_identity_match(
        self,
        accepted: Sequence[GoodsLineCandidate],
        *,
        identity: str,
        strategy_name: str,
    ) -> bool:
        """Return whether identity de-dupe should apply across strategies only."""

        return any(
            self._goods_candidate_identity_key(existing) == identity and existing.strategy_name != strategy_name
            for existing in accepted
        )

    def _fallback_single_line_invoice_candidates(
        self,
        normalized_text: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        language_codes: list[str],
    ) -> list[GoodsLineCandidate]:
        """Return candidates from flattened one-row invoice text."""

        candidates: list[GoodsLineCandidate] = []
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            if self._reviewer_rescue_label_candidate(line, language_codes) is not None:
                continue
            candidate = self._candidate_from_flattened_invoice_line(
                line,
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                currency=currency,
                line_number=line_number,
            )
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def _reviewer_rescue_label_candidate(
        self,
        line: str,
        language_codes: list[str],
    ) -> str | None:
        """Return a cleaned product-label tail that should bypass flat parsing."""

        product_tail = self._label_tail_from_line(
            line,
            line_item_aliases(language_codes, "description"),
        )
        if product_tail is None:
            return None
        if self._is_line_item_header_tail(product_tail, language_codes):
            return None
        description = self._clean_product_description(product_tail)
        if description is None or self._non_goods_description(description):
            return None
        return description

    def _reviewer_rescue_invoice_line_candidates(
        self,
        normalized_text: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        language_codes: list[str],
    ) -> list[GoodsLineCandidate]:
        """Return low-structure goods candidates retained for human review."""

        candidates: list[GoodsLineCandidate] = []
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            logistics_candidate = self._candidate_from_logistics_goods_line(
                line,
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                line_number=line_number,
                table_id="logistics-goods-lines",
            )
            if logistics_candidate is not None:
                candidates.append(logistics_candidate)
                continue

            description = self._reviewer_rescue_label_candidate(line, language_codes)
            if description is not None:
                candidates.append(
                    self._build_goods_candidate(
                        description=description,
                        value=None,
                        quantity=None,
                        unit=None,
                        currency=currency,
                        document_type=document_type,
                        filename=filename,
                        source_type=source_type,
                        excerpt=line,
                        line_number=line_number,
                        confidence=None,
                    )
                )
                continue

            vehicle = self._vehicle_goods_candidate_from_line(line)
            if vehicle is None:
                continue
            description, value = vehicle
            candidates.append(
                self._build_goods_candidate(
                    description=description,
                    value=value,
                    quantity=None,
                    unit=None,
                    currency=currency,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    excerpt=line,
                    line_number=line_number,
                    confidence=(
                        reconciler_confidence("goods_candidate_commercial_invoice")
                        if document_type == DocumentType.COMMERCIAL_INVOICE
                        else reconciler_confidence("goods_candidate_supporting_document")
                    ),
                )
            )
        return candidates

    def _is_line_item_header_tail(
        self,
        text: str,
        language_codes: list[str],
    ) -> bool:
        """Return whether a product-label tail is only table header text."""

        lowered = text.casefold()
        normalized = re.sub(r"[^a-zа-я0-9]+", " ", lowered).strip()
        if normalized in {
            "goods",
            "net",
            "gross",
            "of goods",
            "description of goods",
            "net weight gross weight",
            "net weight total gross weight",
            "address country",
            "name address country",
            "адрес страна",
            "name anschrift land",
            "anschrift land",
            "наименование адрес страна",
            "marks and numbers",
            "marks and numbers of pkgs",
            "number and kind of packages description of goods",
        }:
            return True
        header_terms = {
            "vin",
            "vehicle identification number",
            "year",
            "make",
            "model",
            "amount",
            "година",
            "марка",
            "модел",
            "сума",
            "рама",
            "шаси",
        }
        for header_name in ("quantity", "unit_price", "total_price"):
            header_terms.update(alias.casefold() for alias in line_item_aliases(language_codes, header_name))
        matches = sum(1 for term in header_terms if term and term in lowered)
        has_value = self._amount_text_from_line(text) is not None
        return matches >= 2 and not has_value

    def _extract_structured_invoice_line_candidates(
        self,
        raw_text: str,
        *,
        normalized_text: str,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        language_codes: list[str],
    ) -> InvoiceLineExtractionResult:
        """Extract line-item candidates from OCR tables and aligned text rows."""

        efatura_candidates = self._extract_turkish_efatura_multiline_candidates(
            normalized_text,
            document_type=document_type,
            filename=filename,
            source_type=source_type,
            currency=currency,
        )
        if efatura_candidates:
            return InvoiceLineExtractionResult(
                candidates=efatura_candidates,
                tables=[],
                warnings=[],
            )

        tables = self._ocr_tables_from_text(raw_text, normalized_text, language_codes)
        candidates: list[GoodsLineCandidate] = []
        seen: set[str] = set()
        warnings: list[str] = []
        for table in tables:
            table_candidates = self._goods_candidates_from_ocr_table(
                table,
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                currency=currency,
                language_codes=language_codes,
            )
            if not table_candidates:
                warnings.append(f"no_goods_rows:{table.table_id}")
            for candidate in table_candidates:
                key = self._goods_candidate_key(candidate)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(candidate)
        return InvoiceLineExtractionResult(candidates=candidates, tables=tables, warnings=warnings)

    def _extract_split_form_invoice_line_candidates(
        self,
        normalized_text: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
    ) -> list[GoodsLineCandidate]:
        """Extract invoice rows when OCR splits form columns onto separate lines."""

        if document_type != DocumentType.COMMERCIAL_INVOICE:
            return []
        lines = [
            (line_number, re.sub(r"\s+", " ", line).strip())
            for line_number, line in enumerate(normalized_text.splitlines(), 1)
            if line.strip()
        ]
        if not lines:
            return []

        candidates: list[GoodsLineCandidate] = []
        header_end_index: int | None = None
        for index in range(len(lines)):
            header_end = self._split_form_invoice_header_end(lines, index)
            if header_end is not None:
                header_end_index = header_end
                break
        if header_end_index is None:
            return []

        index = header_end_index
        while index < len(lines):
            line_number, line = lines[index]
            description = self._split_form_description(line)
            if description is None:
                index += 1
                continue
            description_parts = [description]
            value_start_index = index + 1
            for next_index in range(index + 1, min(index + 5, len(lines))):
                _next_line_number, next_line = lines[next_index]
                continuation = self._split_form_description(next_line)
                if continuation is None:
                    break
                description_parts.append(continuation)
                value_start_index = next_index + 1
            description = self._clean_product_description(" ".join(description_parts)) or description
            parsed = self._split_form_values_after(lines, value_start_index)
            if parsed is None:
                index += 1
                continue
            quantity, unit, value, row_currency, value_end_index, value_lines = parsed
            excerpt = " | ".join([*description_parts, *value_lines])
            candidates.append(
                self._build_goods_candidate(
                    description=description,
                    value=value,
                    quantity=quantity,
                    unit=unit,
                    currency=row_currency or currency,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    excerpt=excerpt,
                    line_number=line_number,
                    confidence=0.8,
                    table_id="split-form-invoice-lines",
                )
            )
            index = max(value_end_index + 1, index + 1)
        return candidates

    def _extract_description_weight_amount_invoice_candidates(
        self,
        normalized_text: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
    ) -> list[GoodsLineCandidate]:
        """Extract one-item invoice rows split as description, weight, and amount."""

        if document_type != DocumentType.COMMERCIAL_INVOICE:
            return []
        lines = [
            (line_number, re.sub(r"\s+", " ", line).strip())
            for line_number, line in enumerate(normalized_text.splitlines(), 1)
            if line.strip()
        ]
        candidates: list[GoodsLineCandidate] = []
        index = 0
        while index < len(lines):
            line_number, line = lines[index]
            description = self._standalone_invoice_description(line)
            if description is None:
                index += 1
                continue
            parsed = self._invoice_weight_amount_values_after(lines, index + 1)
            if parsed is None:
                index += 1
                continue
            quantity, unit, value, row_currency, end_index, value_lines, unit_price = parsed
            if value <= 0:
                index = max(end_index + 1, index + 1)
                continue
            candidates.append(
                self._build_goods_candidate(
                    description=description,
                    value=value,
                    quantity=quantity,
                    unit=unit,
                    currency=row_currency or currency,
                    document_type=document_type,
                    filename=filename,
                    source_type=source_type,
                    excerpt=" | ".join([description, *value_lines]),
                    line_number=line_number,
                    confidence=0.78,
                    table_id="invoice-description-weight-amount",
                    unit_price=unit_price,
                )
            )
            index = max(end_index + 1, index + 1)
        return candidates

    def _standalone_invoice_description(self, line: str) -> str | None:
        """Return a goods description from an invoice line without table headers."""

        if self._split_form_noise_line(line):
            return None
        lowered = line.casefold()
        if any(
            token in lowered
            for token in (
                "commercial invoice",
                "proforma invoice",
                "pro forma invoice",
                "tax invoice",
                "order number",
                "order no",
                "purchase order",
                "country of origin",
                "origin country",
                "invoice date",
                "date:",
                "invoice no",
                "invoice number",
                "seller",
                "buyer",
                "consignee",
                "shipper",
                "exporter",
                "importer",
                "продавач",
                "купувач",
                "вносител",
                "получател",
                "доставчик",
                "номер на поръчка",
                "malzeme / hizmet",
                "malzeme hizmet",
                "hizmet kodu",
                "sira no",
                "sıra no",
            )
        ):
            return None
        if ":" in line and not re.search(
            r"\b(?:product|goods|description|commodity|item|артикул|стока)\b",
            lowered,
        ):
            return None
        label_match = re.match(
            r"^\s*(?:product|commodity|item|goods(?:\s+description)?|description)\s*[:#-]?\s*(?P<tail>.+)$",
            line,
            flags=re.IGNORECASE,
        )
        if label_match is not None:
            line = label_match.group("tail")
        if self._rightmost_quantity_unit_match(line) is not None:
            return None
        if self._rightmost_amount_match(line) is not None:
            return None
        description = self._clean_product_description(line)
        if description is None or self._non_goods_description(description):
            return None
        if self._looks_like_party_name(description):
            return None
        if len(description.split()) < 2:
            return None
        return description

    def _invoice_weight_amount_values_after(
        self,
        lines: Sequence[tuple[int, str]],
        start_index: int,
    ) -> tuple[float, str | None, float, str, int, list[str], float | None] | None:
        """Return quantity and non-unit-price amount after a standalone description."""

        quantity: float | None = None
        unit: str | None = None
        unit_price: float | None = None
        money_rows: list[tuple[int, str, float, str]] = []
        consumed: list[str] = []
        end_index = start_index

        for index in range(start_index, min(start_index + 8, len(lines))):
            _line_number, line = lines[index]
            if not line.strip():
                continue
            lowered = line.casefold()
            if re.match(r"^(?:credit\s+note|payment|bank|vat|tax)\b", lowered):
                break
            if self._standalone_invoice_description(line) is not None and (quantity is not None or money_rows):
                break

            row_quantity, row_unit = self._quantity_unit_from_text(line)
            if row_quantity is not None and quantity is None:
                quantity = row_quantity
                unit = row_unit
                consumed.append(line)
                end_index = index
                # OCR can flatten quantity, unit price and row value onto one line.
                # Keep both printed prices so arithmetic can challenge an OCR total.
                quantity_match = self._rightmost_quantity_unit_match(line)
                tail = line[quantity_match.end():].strip() if quantity_match else ""
                total_match = self._rightmost_precise_amount_match(tail)
                if total_match and total_match.groupdict().get("currency"):
                    before_total = tail[:total_match.start()].strip()
                    price_match = self._rightmost_precise_amount_match(before_total)
                    if (
                        price_match
                        and price_match.groupdict().get("currency")
                        and not before_total[:price_match.start()].strip()
                        and not before_total[price_match.end():].strip()
                        and self._currency_from_text(price_match.group())
                        == self._currency_from_text(total_match.group())
                    ):
                        unit_price = self._parse_decimal_amount(price_match.group("amount"))
                        row_value = self._parse_decimal_amount(total_match.group("amount"))
                        if row_value is not None:
                            money_rows.append(
                                (index, line, row_value, self._currency_from_text(total_match.group()))
                            )
                continue

            row_value = self._numeric_amount_from_text(line)
            row_currency = self._currency_from_text(line)
            is_unit_price = bool(
                re.search(
                    r"\bunit[-\s]*price\b|/\s*(?:kg|kgs|mt|t|pcs?|pieces?|units?)\b",
                    line,
                    flags=re.IGNORECASE,
                )
            )
            if row_value is not None and row_currency and not is_unit_price:
                money_rows.append((index, line, row_value, row_currency))
                consumed.append(line)
                end_index = index
                continue

        if quantity is None or not money_rows:
            return None

        line_value_index, _line_value_text, line_value, row_currency = money_rows[-1]
        end_index = max(end_index, line_value_index)
        return quantity, unit, line_value, row_currency, end_index, consumed, unit_price

    @staticmethod
    def _looks_like_party_name(description: str) -> bool:
        """Return whether a standalone description is probably a company name."""

        lowered = description.casefold().strip(" .,:;-")
        if not lowered:
            return False
        return bool(
            re.search(
                r"\b(?:ltd|limited|llc|gmbh|bv|sarl|ood|eood|plc|corp|corporation|"
                r"company|co|a\.s|a\.ş|san|tic|sti|şti)\b\.?$",
                lowered,
                flags=re.IGNORECASE,
            )
        )

    def _split_form_invoice_header_end(
        self,
        lines: Sequence[tuple[int, str]],
        start_index: int,
    ) -> int | None:
        """Return the exclusive end index for split invoice row headers."""

        window_lines = list(lines[start_index : start_index + 8])
        window = " ".join(line for _line_number, line in window_lines)
        lowered = window.casefold()
        has_description = bool(re.search(r"\bdescription\s+of\s+goods\b|\bgoods\s+description\b", lowered))
        has_quantity = bool(re.search(r"\bquantity\b|\bqty\b", lowered))
        has_amount = bool(re.search(r"\bamount\b|\bline\s+value\b|\btotal\b", lowered))
        if not (has_description and has_quantity and has_amount):
            return None

        last_header_index = start_index
        header_pattern = re.compile(
            r"\b(?:description\s+of\s+goods|goods\s+description|quantity\s*/?\s*unit|"
            r"quantity|qty|unit[-\s]*price|amount|line\s+value)\b",
            re.IGNORECASE,
        )
        for offset, (_line_number, line) in enumerate(window_lines):
            if header_pattern.search(line):
                last_header_index = start_index + offset
        return last_header_index + 1

    def _split_form_description(self, line: str) -> str | None:
        """Return a candidate product description from one split OCR line."""

        if self._split_form_noise_line(line):
            return None
        if self._rightmost_amount_match(line) is not None:
            return None
        if self._rightmost_quantity_unit_match(line) is not None:
            return None
        description = self._clean_product_description(line)
        if description is None or self._non_goods_description(description):
            return None
        return description

    def _split_form_noise_line(self, line: str) -> bool:
        """Return whether a split-form line is a label or non-row context."""

        lowered = line.casefold().strip(" :")
        if not lowered:
            return True
        if re.search(
            r"\b(?:description\s+of\s+goods|quantity\s*/?\s*unit|unit[-\s]*price|amount)\b",
            lowered,
        ):
            return True
        return any(
            token in lowered
            for token in (
                "delivery terms",
                "delivery term",
                "terms of delivery",
                "incoterm",
                "incoterms",
                "country of origin",
                "origin country",
                "dispatch country",
                "country of dispatch",
                "destination country",
                "country of destination",
                "currency",
                "payment term",
                "payment terms",
                "terms of payment",
                "shipper",
                "exporter",
                "buyer",
                "seller",
                "invoice no",
                "no & date",
            )
        )

    def _split_form_values_after(
        self,
        lines: Sequence[tuple[int, str]],
        start_index: int,
    ) -> tuple[float, str | None, float, str, int, list[str]] | None:
        """Return quantity, value, and consumed lines after a split description."""

        quantity: float | None = None
        unit: str | None = None
        money_rows: list[tuple[int, str, float, str]] = []
        consumed: list[str] = []
        end_index = start_index

        for index in range(start_index, min(start_index + 8, len(lines))):
            _line_number, line = lines[index]
            if not line.strip():
                continue
            lowered = line.casefold()
            if re.match(r"^(?:total|subtotal|vat|payment|bank)\b", lowered):
                break
            if self._split_form_description(line) is not None and (quantity is not None or money_rows):
                break

            row_quantity, row_unit = self._quantity_unit_from_text(line)
            if row_quantity is not None and quantity is None:
                quantity = row_quantity
                unit = row_unit
                consumed.append(line)
                end_index = index
                continue

            row_value = self._numeric_amount_from_text(line)
            row_currency = self._currency_from_text(line)
            if row_value is not None and row_currency:
                money_rows.append((index, line, row_value, row_currency))
                consumed.append(line)
                end_index = index
                continue

        if quantity is None or not money_rows:
            return None

        line_value_index, line_value_text, line_value, row_currency = money_rows[-1]
        end_index = max(end_index, line_value_index)
        return quantity, unit, line_value, row_currency, end_index, consumed

    def _ocr_tables_from_text(
        self,
        raw_text: str,
        normalized_text: str,
        language_codes: list[str],
    ) -> list[OcrTable]:
        """Return structured OCR tables from HTML, markdown, and plain text."""

        tables: list[OcrTable] = []
        html_tables = self._html_ocr_tables(raw_text)
        markdown_tables = self._markdown_ocr_tables(raw_text)
        tables.extend(html_tables)
        tables.extend(markdown_tables)
        plain_source = normalized_text
        if html_tables or markdown_tables:
            plain_source = re.sub(
                r"<table\b[^>]*>.*?</table>",
                "",
                raw_text,
                flags=re.IGNORECASE | re.DOTALL,
            )
            plain_source = "\n".join(line for line in plain_source.splitlines() if "|" not in line)
            plain_source = normalize_ocr_text(plain_source).normalized_text
        tables.extend(
            self._plain_ocr_tables(
                plain_source,
                language_codes,
                offset=len(tables),
            )
        )
        return tables

    def _html_ocr_tables(self, raw_text: str) -> list[OcrTable]:
        """Extract HTML table rows from OCR text."""

        if "<table" not in raw_text.lower():
            return []
        parser = _OcrHtmlTableParser()
        try:
            parser.feed(raw_text)
        except Exception as exc:
            log_safe_event(logger, logging.WARNING, "ocr.html_table_parse_failed", error=exc)
            return []
        return parser.tables

    def _markdown_ocr_tables(self, raw_text: str) -> list[OcrTable]:
        """Extract markdown pipe tables from OCR text."""

        tables: list[OcrTable] = []
        current_rows: list[OcrTableRow] = []
        for line_number, raw_line in enumerate(raw_text.splitlines(), 1):
            line = raw_line.strip()
            if "|" not in line:
                if current_rows:
                    tables.append(
                        OcrTable(
                            table_id=f"markdown-table-{len(tables) + 1}",
                            source_format="markdown",
                            rows=current_rows,
                        )
                    )
                    current_rows = []
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) < 2:
                continue
            if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells if cell):
                continue
            current_rows.append(
                OcrTableRow(
                    cells=cells,
                    source_format="markdown",
                    excerpt=line,
                    line_number=line_number,
                    row_number=len(current_rows) + 1,
                )
            )
        if current_rows:
            tables.append(
                OcrTable(
                    table_id=f"markdown-table-{len(tables) + 1}",
                    source_format="markdown",
                    rows=current_rows,
                )
            )
        return tables

    def _plain_ocr_tables(
        self,
        normalized_text: str,
        language_codes: list[str],
        *,
        offset: int = 0,
    ) -> list[OcrTable]:
        """Extract plain OCR table blocks after recognizable line-item headers."""

        tables: list[OcrTable] = []
        lines = normalized_text.splitlines()
        index = 0
        while index < len(lines):
            line = lines[index].strip()
            if not line or "|" in line or not self._plain_line_item_header(line, language_codes):
                index += 1
                continue
            rows = [
                OcrTableRow(
                    cells=[line],
                    source_format="plain",
                    excerpt=line,
                    line_number=index + 1,
                    row_number=1,
                )
            ]
            index += 1
            while index < len(lines):
                row_text = lines[index].strip()
                if not row_text:
                    break
                if "|" in row_text:
                    break
                if self._plain_line_item_header(row_text, language_codes):
                    break
                if self._plain_table_block_boundary(row_text):
                    break
                rows.append(
                    OcrTableRow(
                        cells=[row_text],
                        source_format="plain",
                        excerpt=row_text,
                        line_number=index + 1,
                        row_number=len(rows) + 1,
                    )
                )
                index += 1
            if len(rows) > 1:
                tables.append(
                    OcrTable(
                        table_id=f"plain-table-{offset + len(tables) + 1}",
                        source_format="plain",
                        rows=rows,
                    )
                )
            index += 1
        return tables

    def _plain_line_item_header(self, line: str, language_codes: list[str]) -> bool:
        """Return whether a plain OCR line looks like a line-item table header."""

        if self._amount_text_from_line(line):
            return False
        lowered = line.casefold()
        description_terms = {
            "description",
            "goods description",
            "goods",
            "product",
            "item",
            "commodity",
            "name",
            "details",
            "описание",
            "стока",
            "продукт",
        }
        for alias in line_item_aliases(language_codes, "description"):
            description_terms.add(alias.casefold())
        value_terms = {
            "amount",
            "total",
            "value",
            "price",
            "unit price",
            "сума",
            "стойност",
            "цена",
        }
        for header_name in ("quantity", "unit_price", "total_price"):
            value_terms.update(alias.casefold() for alias in line_item_aliases(language_codes, header_name))
        return any(term in lowered for term in description_terms) and any(term in lowered for term in value_terms)

    def _plain_table_block_boundary(self, row_text: str) -> bool:
        """Return whether a row is a likely footer within a plain OCR table block."""

        lowered = row_text.casefold()
        return any(
            token in lowered
            for token in (
                "subtotal",
                "invoice total",
                "grand total",
                "gesamtpreis",
                "zwischensumme",
                "zahlbetrag",
                "vat",
                "ust.",
                "ust ",
                "ust gesamt",
                "mwst",
                "umsatzsteuer",
                "gst",
                "qst",
                "discount",
                "payment terms",
                "bank",
            )
        )

    def _goods_candidates_from_ocr_table(
        self,
        table: OcrTable,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        language_codes: list[str],
    ) -> list[GoodsLineCandidate]:
        """Extract goods candidates from one normalized OCR table."""

        if table.source_format == "plain":
            return self._goods_candidates_from_plain_table(
                table,
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                currency=currency,
                language_codes=language_codes,
            )

        header_index, roles = self._table_header_roles(table, language_codes)
        if header_index is None:
            return []

        candidates: list[GoodsLineCandidate] = []
        header_row = table.rows[header_index]
        for row in table.rows[header_index + 1 :]:
            if self._row_repeats_goods_header(row, language_codes):
                continue
            if candidates and self._row_is_description_continuation(row, roles):
                self._append_candidate_continuation(candidates[-1], row)
                continue
            candidate = self._candidate_from_structured_row(
                row,
                roles,
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                currency=currency,
                table_id=table.table_id,
                header_cells=header_row.cells,
            )
            if candidate is not None:
                candidates.append(candidate)
                continue
        return candidates

    def _row_repeats_goods_header(
        self,
        row: OcrTableRow,
        language_codes: list[str],
    ) -> bool:
        """Return whether a continuation-page row repeats goods column labels."""

        repeated_roles = {
            role
            for cell in row.cells
            if (role := self._column_role(cell, language_codes)) is not None
        }
        has_description = bool(
            repeated_roles & {"description", "description_component"}
        )
        has_measure = bool(
            repeated_roles & {"quantity", "unit_price", "line_value"}
        )
        return has_description and has_measure

    def _table_header_roles(
        self,
        table: OcrTable,
        language_codes: list[str],
    ) -> tuple[int | None, dict[str, list[int]]]:
        """Return the header row index and semantic column roles."""

        # Some OCR providers wrap the complete invoice form in one HTML table,
        # placing the actual goods header below several seller/buyer/terms rows.
        # Scan the normalized table instead of assuming the header is near row 1.
        for index, row in enumerate(table.rows):
            roles: dict[str, list[int]] = {}
            for cell_index, cell in enumerate(row.cells):
                role = self._column_role(cell, language_codes)
                if role is None:
                    continue
                roles.setdefault(role, []).append(cell_index)
            has_description = bool(roles.get("description") or roles.get("description_component"))
            has_value = bool(roles.get("line_value") or roles.get("unit_price"))
            has_quantity = bool(roles.get("quantity"))
            if has_description and (has_value or has_quantity):
                return index, roles
        return None, {}

    def _column_role(self, header: str, language_codes: list[str]) -> str | None:
        """Classify one OCR table header cell."""

        return resolve_table_column_role(header, language_codes)

    def _candidate_from_structured_row(
        self,
        row: OcrTableRow,
        roles: dict[str, list[int]],
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        table_id: str,
        header_cells: Sequence[str] | None = None,
    ) -> GoodsLineCandidate | None:
        """Build one candidate from a cell-based table row."""

        description = self._description_from_cells(row, roles)
        if description is None:
            return None
        if self._non_goods_description(description):
            return None

        row_currency = self._currency_from_text(" ".join(row.cells)) or currency
        value = self._value_from_structured_cells(row, roles, header_cells=header_cells)
        unit_price = self._unit_price_from_structured_cells(row, roles)
        quantity, unit = self._quantity_unit_from_structured_cells(
            row,
            roles,
            header_cells=header_cells,
        )
        if value is None and quantity is None:
            return None
        supporting_facts = self._supporting_facts_from_structured_row(
            row,
            roles,
            filename=filename,
            source_type=source_type,
            table_id=table_id,
            header_cells=header_cells,
        )
        confidence = 0.86 if document_type == DocumentType.COMMERCIAL_INVOICE else 0.74
        return self._build_goods_candidate(
            description=description,
            value=value,
            quantity=quantity,
            unit=unit,
            unit_price=unit_price,
            currency=row_currency,
            document_type=document_type,
            filename=filename,
            source_type=source_type,
            excerpt=row.excerpt or " | ".join(row.cells),
            line_number=row.line_number or row.row_number or 1,
            row_number=row.row_number,
            page_number=row.page_number,
            confidence=confidence,
            table_id=table_id,
            supporting_facts=supporting_facts,
        )

    def _description_from_cells(
        self,
        row: OcrTableRow,
        roles: dict[str, list[int]],
    ) -> str | None:
        """Return a cleaned goods description from semantic row cells."""

        description_indexes = roles.get("description") or []
        component_indexes = roles.get("description_component") or []
        indexes = description_indexes + component_indexes
        if not indexes:
            return None
        parts = [row.cells[index].strip() for index in indexes if index < len(row.cells) and row.cells[index].strip()]
        description = self._clean_product_description(" ".join(parts))
        return description

    def _value_from_structured_cells(
        self,
        row: OcrTableRow,
        roles: dict[str, list[int]],
        *,
        header_cells: Sequence[str] | None = None,
    ) -> float | None:
        """Return the line value from semantic amount cells."""

        for role in ("line_value", "gross_line_value", "unit_price"):
            for index in reversed(roles.get(role, [])):
                if index >= len(row.cells):
                    continue
                value = self._numeric_amount_from_text(row.cells[index])
                if value is not None:
                    if role == "unit_price":
                        quantity, _unit = self._quantity_unit_from_structured_cells(
                            row,
                            roles,
                            header_cells=header_cells,
                        )
                        return value * quantity if quantity is not None else value
                    return value
        return None

    def _unit_price_from_structured_cells(
        self,
        row: OcrTableRow,
        roles: dict[str, list[int]],
    ) -> float | None:
        """Return the explicit unit price from a semantically labelled cell."""

        for index in reversed(roles.get("unit_price", [])):
            if index >= len(row.cells):
                continue
            value = self._numeric_amount_from_text(row.cells[index])
            if value is not None:
                return value
        return None

    def _quantity_unit_from_structured_cells(
        self,
        row: OcrTableRow,
        roles: dict[str, list[int]],
        *,
        header_cells: Sequence[str] | None = None,
    ) -> tuple[float | None, str | None]:
        """Return quantity and unit from semantic quantity cells."""

        quantity: float | None = None
        unit: str | None = None
        for role in ("net_weight", "gross_weight"):
            for index in roles.get(role, []):
                if index >= len(row.cells):
                    continue
                header = header_cells[index] if header_cells and index < len(header_cells) else ""
                weight_unit = self._unit_from_weight_header(header)
                quantity, parsed_unit = self._quantity_unit_from_text(row.cells[index])
                cell = row.cells[index].strip()
                if (
                    quantity is None
                    and re.fullmatch(r"\d+(?:[.,]\d+)?", cell)
                    and not (
                        re.fullmatch(r"\d{1,2}", cell)
                        and re.search(rf"(?:^|[\s]){re.escape(cell)}\)", header)
                    )
                ):
                    quantity = self._parse_quantity_amount(row.cells[index], weight_unit or "kg")
                if quantity is not None:
                    return quantity, parsed_unit or weight_unit or "kg"
        for index in roles.get("unit", []):
            if index < len(row.cells) and row.cells[index].strip():
                unit = row.cells[index].strip()
                break
        for index in roles.get("quantity", []):
            if index < len(row.cells):
                header = header_cells[index] if header_cells and index < len(header_cells) else ""
                header_unit = self._unit_from_weight_header(header)
                quantity, parsed_unit = self._quantity_unit_from_text(row.cells[index])
                if quantity is None and re.fullmatch(r"\d+(?:[.,]\d+)?", row.cells[index].strip()):
                    quantity = self._parse_quantity_amount(
                        row.cells[index],
                        unit or header_unit or "",
                    )
                if parsed_unit and (not unit or self._is_packaging_unit_marker(unit)):
                    unit = parsed_unit
                elif header_unit and not unit:
                    unit = header_unit
                if quantity is not None:
                    break
        return quantity, unit

    @staticmethod
    def _unit_from_weight_header(header: str) -> str | None:
        """Return the unit declared in a weight column header."""

        lowered = header.casefold()
        unit_match = re.search(
            r"\b(kg|kgs|mt|t|ton|tons|tonnes|g|grams|grammes|lb|lbs)\b",
            lowered,
            flags=re.IGNORECASE,
        )
        if unit_match is not None:
            unit = unit_match.group(1)
            return "kg" if unit in {"kgs"} else unit
        if "weight" in lowered or "тегло" in lowered or "gewicht" in lowered:
            return "kg"
        return None

    def _supporting_facts_from_structured_row(
        self,
        row: OcrTableRow,
        roles: dict[str, list[int]],
        *,
        filename: str,
        source_type: str,
        table_id: str,
        header_cells: Sequence[str] | None = None,
    ) -> list[DeclarationFact]:
        """Return row-scoped facts that should not overwrite line basics."""

        facts: list[DeclarationFact] = []
        excerpt = row.excerpt or " | ".join(row.cells)

        def append_cell_fact(
            *,
            role: str,
            key: str,
            label: str,
            confidence: float,
            material: bool,
            requires_confirmation: bool,
        ) -> None:
            for index in roles.get(role, []):
                if index >= len(row.cells):
                    continue
                value = re.sub(r"\s+", " ", row.cells[index]).strip(" |,.;:-")
                if not value:
                    continue
                if role in {"net_weight", "gross_weight"} and re.fullmatch(r"[\d., ]+", value):
                    header = header_cells[index] if header_cells and index < len(header_cells) else ""
                    unit = self._unit_from_weight_header(header)
                    if unit is None:
                        continue
                    value = f"{value} {unit}"
                if key == "goods.document_hs_code":
                    code = re.sub(r"\D", "", value)
                    if not code:
                        continue
                    value = code
                facts.append(
                    DeclarationFact(
                        key=key,
                        category=DeclarationFactCategory.GOODS,
                        value=value,
                        label=label,
                        confidence=confidence,
                        anchors=[
                            DeclarationSourceAnchor(
                                source_document=filename,
                                source_type=source_type,
                                field_path=key,
                                excerpt=excerpt[:240],
                                page_number=row.page_number,
                                row_number=row.row_number,
                                line_number=row.line_number,
                                table_id=table_id,
                                confidence=confidence,
                            )
                        ],
                        material=material,
                        requires_confirmation=requires_confirmation,
                    )
                )
                return

        append_cell_fact(
            role="identifier",
            key="goods.supplier_material_code",
            label="Supplier material code",
            confidence=0.82,
            material=False,
            requires_confirmation=False,
        )
        append_cell_fact(
            role="hs_code",
            key="goods.document_hs_code",
            label="Document-supplied tariff code",
            confidence=0.84,
            material=True,
            requires_confirmation=True,
        )
        append_cell_fact(
            role="unit_price",
            key="goods.unit_price",
            label="Goods unit price",
            confidence=0.82,
            material=True,
            requires_confirmation=True,
        )
        for role in ("net_weight", "gross_weight", "package_count", "package_type"):
            append_cell_fact(
                role=role, key=f"goods.{role}", label=role.replace("_", " ").title(),
                confidence=0.82, material=True, requires_confirmation=True,
            )
        return facts

    def _goods_candidates_from_plain_table(
        self,
        table: OcrTable,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        language_codes: list[str],
    ) -> list[GoodsLineCandidate]:
        """Extract goods candidates from a plain OCR line-item block."""

        if not table.rows:
            return []
        header = table.rows[0].excerpt
        unit_price_column_count = self._plain_unit_price_column_count(header, language_codes)
        has_unit_price = unit_price_column_count > 0
        has_quantity = (
            "quantity" in header.casefold()
            or "qty" in header.casefold()
            or any(alias.casefold() in header.casefold() for alias in line_item_aliases(language_codes, "quantity"))
        )
        candidates: list[GoodsLineCandidate] = []
        pending_rows: list[OcrTableRow] = []
        for row in table.rows[1:]:
            if candidates and self._plain_row_is_continuation(row.excerpt):
                self._append_candidate_continuation(candidates[-1], row)
                pending_rows = []
                continue
            effective_row = self._combined_plain_row(pending_rows, row)
            candidate = self._candidate_from_plain_row(
                effective_row,
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                currency=currency,
                has_unit_price=has_unit_price,
                unit_price_column_count=unit_price_column_count,
                has_quantity=has_quantity,
                header=header,
                table_id=table.table_id,
            )
            if candidate is not None:
                candidates.append(candidate)
                pending_rows = []
                continue
            if self._plain_row_is_continuation(row.excerpt):
                pending_rows.append(row)
                continue
            pending_rows = []
        return candidates

    def _plain_unit_price_column_count(
        self,
        header: str,
        language_codes: list[str],
    ) -> int:
        """Return the number of unit-price columns suggested by a plain header."""

        lowered = header.casefold()
        aliases = {"unit price", "stueckpreis", "stückpreis", "einzelpreis", "цена"}
        aliases.update(alias.casefold() for alias in line_item_aliases(language_codes, "unit_price"))
        specific_counts = [lowered.count(alias) for alias in aliases if alias not in {"price", "цена"} and alias in lowered]
        if specific_counts:
            return max(specific_counts)
        counts = [lowered.count(alias) for alias in aliases if alias]
        return max(counts, default=0)

    def _combined_plain_row(
        self,
        pending_rows: Sequence[OcrTableRow],
        row: OcrTableRow,
    ) -> OcrTableRow:
        """Return a row with pending wrapped description text prepended."""

        if not pending_rows:
            return row
        excerpts = [pending.excerpt.strip() for pending in pending_rows if pending.excerpt.strip()]
        excerpts.append(row.excerpt.strip())
        excerpt = " ".join(part for part in excerpts if part)
        return OcrTableRow(
            cells=[excerpt],
            source_format=row.source_format,
            excerpt=excerpt,
            line_number=pending_rows[0].line_number or row.line_number,
            row_number=pending_rows[0].row_number or row.row_number,
        )

    def _candidate_from_plain_row(
        self,
        row: OcrTableRow,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        has_unit_price: bool,
        unit_price_column_count: int,
        has_quantity: bool,
        header: str,
        table_id: str,
    ) -> GoodsLineCandidate | None:
        """Build one goods candidate from a plain OCR table row."""

        text = row.excerpt.strip()
        if not text or self._non_goods_description(text):
            return None
        flat_bg_candidate = self._candidate_from_bulgarian_plain_invoice_row(
            text,
            header=header,
            document_type=document_type,
            filename=filename,
            source_type=source_type,
            currency=currency,
            row=row,
            table_id=table_id,
        )
        if flat_bg_candidate is not None:
            return flat_bg_candidate
        logistics_candidate = self._candidate_from_logistics_goods_line(
            text,
            document_type=document_type,
            filename=filename,
            source_type=source_type,
            line_number=row.line_number or row.row_number or 1,
            table_id=table_id,
        )
        if logistics_candidate is not None:
            return logistics_candidate
        vehicle = self._vehicle_goods_candidate_from_line(text)
        if vehicle is not None:
            description, value = vehicle
            return self._build_goods_candidate(
                description=description,
                value=value,
                quantity=None,
                unit=None,
                currency=self._currency_from_text(text) or currency,
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                excerpt=row.excerpt,
                line_number=row.line_number or row.row_number or 1,
                row_number=row.row_number,
                confidence=(
                    reconciler_confidence("goods_candidate_commercial_invoice")
                    if document_type == DocumentType.COMMERCIAL_INVOICE
                    else reconciler_confidence("goods_candidate_supporting_document")
                ),
                table_id=table_id,
            )
        working = re.sub(r"^\s*\d+\s+", "", text)
        amount_match = self._rightmost_amount_match(working)
        if amount_match is None:
            return None
        value = self._numeric_amount_from_text(amount_match.group(0))
        row_currency = self._currency_from_text(working) or currency
        working = f"{working[: amount_match.start()]} {working[amount_match.end() :]}".strip()
        unit_price: float | None = None
        has_financial_percent = bool(re.search(r"\b(?:VAT|TAX|DISCOUNT|ДДС|ОТСТЪПКА)\b", header, re.IGNORECASE))
        if has_unit_price:
            for _index in range(max(1, unit_price_column_count)):
                if has_financial_percent:
                    working = self._remove_rightmost_percent_token(working)
                unit_price_match = self._rightmost_precise_amount_match(working)
                if unit_price_match is None:
                    break
                if unit_price is None:
                    unit_price = self._parse_decimal_amount(unit_price_match.group("amount"))
                working = f"{working[: unit_price_match.start()]} {working[unit_price_match.end() :]}".strip()
        if has_financial_percent:
            working = self._remove_rightmost_percent_token(working)
        quantity, unit = self._quantity_unit_from_text(working)
        if quantity is not None:
            quantity_match = self._rightmost_quantity_unit_match(working)
            if quantity_match is not None:
                working = f"{working[: quantity_match.start()]} {working[quantity_match.end() :]}".strip()
        else:
            unit_quantity_match = self._rightmost_unit_quantity_match(working)
            if unit_quantity_match is not None and any(
                char.isalpha() for char in working[: unit_quantity_match.start()]
            ):
                unit = unit_quantity_match.group("unit")
                quantity = self._parse_quantity_amount(unit_quantity_match.group("qty"), unit)
                working = (f"{working[: unit_quantity_match.start()]} {working[unit_quantity_match.end() :]}").strip()
        if quantity is None and has_quantity:
            quantity_match = self._rightmost_amount_match(working)
            if quantity_match is not None and any(char.isalpha() for char in working[: quantity_match.start()]):
                quantity = self._numeric_amount_from_text(quantity_match.group(0))
                working = f"{working[: quantity_match.start()]} {working[quantity_match.end() :]}".strip()
        description = self._clean_product_description(working)
        if description is None or self._non_goods_description(description):
            return None
        return self._build_goods_candidate(
            description=description,
            value=value,
            quantity=quantity,
            unit=unit,
            unit_price=unit_price,
            currency=row_currency,
            document_type=document_type,
            filename=filename,
            source_type=source_type,
            excerpt=row.excerpt,
            line_number=row.line_number or row.row_number or 1,
            row_number=row.row_number,
            confidence=0.78 if document_type == DocumentType.COMMERCIAL_INVOICE else 0.72,
            table_id=table_id,
        )

    def _candidate_from_flattened_invoice_line(
        self,
        line: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        line_number: int,
    ) -> GoodsLineCandidate | None:
        """Build a candidate from one OCR-flattened invoice item row."""

        if document_type != DocumentType.COMMERCIAL_INVOICE:
            return None
        text = re.sub(r"\s+", " ", line).strip()
        if text.startswith("|") and text.endswith("|") and text.count("|") >= 3:
            return None
        if not text or self._non_goods_description(text):
            return None
        if self._rightmost_amount_match(text) is None:
            return None
        if self._rightmost_quantity_unit_match(text) is None:
            return None
        if not self._currency_from_text(text):
            return None
        quantity_match = self._rightmost_quantity_unit_match(text)
        if quantity_match is None or not any(char.isalpha() for char in text[: quantity_match.start()]):
            return None

        row = OcrTableRow(
            cells=[text],
            source_format="plain",
            excerpt=text,
            line_number=line_number,
            row_number=line_number,
        )
        return self._candidate_from_plain_row(
            row,
            document_type=document_type,
            filename=filename,
            source_type=source_type,
            currency=currency,
            has_unit_price=True,
            unit_price_column_count=1,
            has_quantity=True,
            header="description quantity unit price amount",
            table_id="flattened-invoice-lines",
        )

    def _extract_turkish_efatura_multiline_candidates(
        self,
        normalized_text: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
    ) -> list[GoodsLineCandidate]:
        """Extract split Turkish e-Fatura line rows from OCR text."""

        if document_type != DocumentType.COMMERCIAL_INVOICE:
            return []
        lowered_text = normalized_text.casefold()
        if "e-fatura" not in lowered_text or "malzeme / hizmet" not in lowered_text:
            return []

        lines = [
            (line_number, re.sub(r"\s+", " ", line).strip())
            for line_number, line in enumerate(normalized_text.splitlines(), 1)
            if line.strip()
        ]
        header_index = next(
            (index for index, (_line_number, line) in enumerate(lines) if "malzeme / hizmet" in line.casefold()),
            None,
        )
        if header_index is None:
            return []

        candidates: list[GoodsLineCandidate] = []
        index = header_index + 1
        while index < len(lines):
            line_number, line = lines[index]
            row_start = re.match(r"^\s*\d+\s+\d{3,}\b", line)
            if row_start is None:
                index += 1
                continue

            row_parts = [line]
            end_index = index
            for next_index in range(index + 1, min(index + 12, len(lines))):
                _next_line_number, next_line = lines[next_index]
                lowered = next_line.casefold()
                if re.match(r"^\s*\d+\s+\d{3,}\b", next_line):
                    break
                if re.match(r"^(?:mal\s*/\s*hizmet\s+toplam|toplam|vergiler|ödenecek|odenecek)\b", lowered):
                    break
                row_parts.append(next_line)
                end_index = next_index
                if re.search(r"\b\d{10,12}\b", next_line):
                    break

            candidate = self._candidate_from_turkish_efatura_row(
                " ".join(row_parts),
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                currency=currency,
                line_number=line_number,
            )
            if candidate is not None:
                candidates.append(candidate)
            index = max(end_index + 1, index + 1)
        return candidates

    def _candidate_from_turkish_efatura_row(
        self,
        row_text: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        line_number: int,
    ) -> GoodsLineCandidate | None:
        """Build one goods candidate from a split Turkish e-Fatura row."""

        working = re.sub(r"^\s*\d+\s+\d{3,}\s*", "", row_text).strip()
        quantity_match = re.search(
            rf"\b(?P<qty>{self._AMOUNT_PATTERN})\s*(?P<unit>kg|kgs|mt|t|pcs|pieces|units?)\b",
            working,
            re.IGNORECASE,
        )
        if quantity_match is None:
            return None

        description = self._clean_product_description(working[: quantity_match.start()])
        if description is None or self._non_goods_description(description):
            return None

        quantity = self._parse_quantity_amount(quantity_match.group("qty"), quantity_match.group("unit"))
        line_value = self._line_value_from_turkish_efatura_row(working)
        if quantity is None or line_value is None:
            return None

        row_currency = self._currency_from_text(working) or currency
        return self._build_goods_candidate(
            description=description,
            value=line_value,
            quantity=quantity,
            unit=quantity_match.group("unit").upper(),
            currency=row_currency,
            document_type=document_type,
            filename=filename,
            source_type=source_type,
            excerpt=row_text,
            line_number=line_number,
            confidence=0.84,
            table_id="turkish-efatura-lines",
        )

    def _line_value_from_turkish_efatura_row(self, row_text: str) -> float | None:
        """Return the largest two-decimal money amount from an e-Fatura row."""

        money_pattern = re.compile(
            rf"(?P<amount>(?:\d{{1,3}}(?:[.\s]\d{{3}})+,\d{{2}}|\d+,\d{{2}}|"
            rf"\d{{1,3}}(?:,\d{{3}})+\.\d{{2}}|\d+\.\d{{2}}))\s*"
            rf"(?P<currency>{self._CURRENCY_TOKEN_PATTERN})",
            re.IGNORECASE,
        )
        values = [
            parsed
            for match in money_pattern.finditer(row_text)
            if (parsed := self._parse_decimal_amount(match.group("amount"))) is not None
        ]
        positive_values = [value for value in values if value > 0]
        return max(positive_values, default=None)

    def _candidate_from_logistics_goods_line(
        self,
        line: str,
        *,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        line_number: int,
        table_id: str,
    ) -> GoodsLineCandidate | None:
        """Build a supporting goods candidate from CMR or packing rows."""

        if document_type not in {
            DocumentType.PACKING_LIST,
            DocumentType.CMR,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.BILL_OF_LADING,
            DocumentType.AIR_WAYBILL,
        }:
            return None

        text = re.sub(r"\s+", " ", line).strip()
        amount = self._AMOUNT_PATTERN
        package = r"(?:big\s*bags?|bigbags?|bags?|pallets?|cartons?|boxes?|packages?)"
        patterns = (
            re.compile(
                rf"^(?P<description>.+?)\s+"
                rf"(?P<net>{amount})\s*(?P<net_unit>kg|kgs)\s+"
                rf"(?P<gross>{amount})\s*(?P<gross_unit>kg|kgs)\b",
                re.IGNORECASE,
            ),
            re.compile(
                rf"^(?:(?P<count>\d+(?:[.,]\d+)?)\s*(?P<package>{package})\s+)?"
                rf"(?P<description>.+?)\s+(?P<gross>{amount})\s*(?P<unit>kg|kgs)?\s+gross\b",
                re.IGNORECASE,
            ),
        )
        for pattern in patterns:
            match = pattern.match(text)
            if match is None:
                continue
            description = self._clean_product_description(match.group("description"))
            if description is None or self._non_goods_description(description):
                continue
            quantity_text = match.groupdict().get("net") or match.groupdict().get("gross")
            unit = match.groupdict().get("net_unit") or match.groupdict().get("unit") or "KG"
            quantity = self._parse_quantity_amount(quantity_text, unit) if quantity_text else None
            return self._build_goods_candidate(
                description=description,
                value=None,
                quantity=quantity,
                unit=unit.upper(),
                currency="",
                document_type=document_type,
                filename=filename,
                source_type=source_type,
                excerpt=text,
                line_number=line_number,
                confidence=0.74,
                table_id=table_id,
            )
        return None

    def _remove_rightmost_percent_token(self, text: str) -> str:
        """Remove a rightmost VAT/tax percentage token from a row fragment."""

        matches = list(re.finditer(r"(?<![A-Za-z0-9-])\d+(?:[.,]\d+)?\s*%\s*$", text))
        if not matches:
            return text
        match = matches[-1]
        return f"{text[: match.start()]} {text[match.end() :]}".strip()

    def _candidate_from_bulgarian_plain_invoice_row(
        self,
        text: str,
        *,
        header: str,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        currency: str,
        row: OcrTableRow,
        table_id: str,
    ) -> GoodsLineCandidate | None:
        """Build a candidate from a flattened Bulgarian invoice table row."""

        header_text = re.sub(r"\s+", " ", header.casefold())
        if not all(token in header_text for token in ("наименование", "кол", "цена", "стойност")):
            return None

        amount = r"\d+(?:[.,]\d+)?"
        base = (
            r"^\s*\d+\s+\S+\s+"
            r"(?P<description>.+?)\s+"
            r"(?P<unit>[^\W\d_]+)\s+"
            rf"(?P<quantity>{amount})\s+"
            rf"(?P<unit_price>{amount})\s+"
        )
        patterns = (
            re.compile(
                base
                + rf"(?P<discount_percent>{amount})\s+"
                + rf"(?P<discount_value>{amount})\s+"
                + rf"(?P<line_value>{amount})\s+"
                + rf"(?P<vat_percent>{amount})\s+"
                + rf"(?P<vat_value>{amount})\s+"
                + rf"(?P<gross_value>{amount})(?:\s+[A-Z]{{3}})?\s*$",
                re.IGNORECASE,
            ),
            re.compile(
                base
                + rf"(?P<line_value>{amount})\s+"
                + rf"(?P<vat_percent>{amount})\s+"
                + rf"(?P<vat_value>{amount})\s+"
                + rf"(?P<gross_value>{amount})(?:\s+[A-Z]{{3}})?\s*$",
                re.IGNORECASE,
            ),
        )

        match: re.Match[str] | None = None
        for pattern in patterns:
            match = pattern.match(text)
            if match is not None:
                break
        if match is None:
            return None

        description = self._clean_product_description(match.group("description"))
        if description is None or self._non_goods_description(description):
            return None
        quantity = self._parse_decimal_amount(match.group("quantity"))
        unit_price = self._parse_decimal_amount(match.group("unit_price"))
        value = self._parse_decimal_amount(match.group("line_value"))
        if value is None and quantity is not None:
            value = unit_price * quantity if unit_price is not None else None
        if value is None:
            return None

        return self._build_goods_candidate(
            description=description,
            value=value,
            quantity=quantity,
            unit=match.group("unit"),
            unit_price=unit_price,
            currency=self._currency_from_text(text) or currency,
            document_type=document_type,
            filename=filename,
            source_type=source_type,
            excerpt=row.excerpt,
            line_number=row.line_number or row.row_number or 1,
            row_number=row.row_number,
            page_number=row.page_number,
            confidence=0.82 if document_type == DocumentType.COMMERCIAL_INVOICE else 0.72,
            table_id=table_id,
        )

    def _row_is_description_continuation(
        self,
        row: OcrTableRow,
        roles: dict[str, list[int]],
    ) -> bool:
        """Return whether a cell row should extend the previous description."""

        if re.search(
            r"\b(?:gross|net)\s+weight\b|\bweight\b|\b(?:gross|net)\s*/?\s*(?:kg|kgs|mt)\b",
            row.excerpt,
            flags=re.IGNORECASE,
        ):
            return False
        description = self._description_from_cells(row, roles)
        if description is None or self._non_goods_description(description):
            return False
        quantity, _unit = self._quantity_unit_from_structured_cells(row, roles)
        return self._value_from_structured_cells(row, roles) is None and quantity is None

    def _plain_row_is_continuation(self, text: str) -> bool:
        """Return whether a plain text row should extend the previous line."""

        cleaned = text.strip()
        if not cleaned or self._non_goods_description(cleaned):
            return False
        if self._rightmost_amount_match(cleaned) is not None:
            return False
        return any(char.isalpha() for char in cleaned)

    def _append_candidate_continuation(
        self,
        candidate: GoodsLineCandidate,
        row: OcrTableRow,
    ) -> None:
        """Append a wrapped OCR description row to an existing candidate."""

        continuation = " ".join(cell for cell in row.cells if cell).strip() or row.excerpt.strip()
        continuation = self._clean_product_description(continuation) or continuation
        if not continuation:
            return
        if continuation.casefold() not in candidate.description.casefold():
            candidate.description = f"{candidate.description} {continuation}".strip()
        if candidate.provenance:
            candidate.provenance[0].excerpt = f"{candidate.provenance[0].excerpt} {row.excerpt}".strip()

    def _build_goods_candidate(
        self,
        *,
        description: str,
        value: float | None,
        quantity: float | None,
        unit: str | None,
        unit_price: float | None = None,
        currency: str,
        document_type: DocumentType,
        filename: str,
        source_type: str,
        excerpt: str,
        line_number: int,
        row_number: int | None = None,
        page_number: int | None = None,
        confidence: float | None = None,
        table_id: str | None = None,
        supporting_facts: list[DeclarationFact] | None = None,
    ) -> GoodsLineCandidate:
        """Build a typed goods candidate with provenance and review flags."""

        missing: list[str] = []
        requires_confirmation = False
        if document_type != DocumentType.COMMERCIAL_INVOICE:
            missing = [
                "Commercial invoice value missing; product detected from transport/freight document.",
                "Review commercial invoice, quantity, and goods value before valuation.",
            ]
            requires_confirmation = True
        calibrated_confidence = (
            confidence
            if confidence is not None
            else 0.82
            if document_type == DocumentType.COMMERCIAL_INVOICE
            else 0.78
            if document_type == DocumentType.FREIGHT_INVOICE
            else 0.72
        )
        applied_unit_price = (
            unit_price
            if unit_price is not None
            else self._unit_price_from_per_unit_source(excerpt, unit=unit)
        )
        row_supporting_facts = [
            fact.model_copy(deep=True) for fact in (supporting_facts or [])
        ]
        row_supporting_facts.extend(
            self._package_supporting_facts_from_source_row(
                excerpt,
                filename=filename,
                source_type=source_type,
                line_number=line_number,
                row_number=row_number,
                page_number=page_number,
                table_id=table_id,
                confidence=calibrated_confidence,
            )
        )
        return GoodsLineCandidate(
            description=description,
            value=value,
            exact_value=self._exact_number_from_source_row(
                excerpt,
                value,
                currency=currency or None,
            ),
            currency=currency,
            quantity=quantity,
            exact_quantity=self._exact_number_from_source_row(
                excerpt,
                quantity,
                unit=unit,
                quantity=True,
            ),
            unit=unit,
            unit_price=applied_unit_price,
            exact_unit_price=self._exact_number_from_source_row(
                excerpt,
                applied_unit_price,
                currency=currency or None,
            ),
            source_document_type=document_type,
            confidence=calibrated_confidence,
            provenance=[
                EvidenceProvenance(
                    source_document=filename,
                    source_type=source_type,
                    field_path="goods.description",
                    excerpt=excerpt.strip(),
                    page_number=page_number,
                    row_number=row_number,
                    line_number=line_number,
                    table_id=table_id,
                    confidence=calibrated_confidence,
                )
            ],
            supporting_facts=row_supporting_facts,
            missing_information=missing,
            requires_confirmation=requires_confirmation,
        )

    def _package_supporting_facts_from_source_row(
        self,
        source_row: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        row_number: int | None,
        page_number: int | None,
        table_id: str | None,
        confidence: float,
    ) -> list[DeclarationFact]:
        """Return row-scoped package count and form facts from visible source text."""

        match = re.search(
            r"/\s*(?P<count>\d+(?:[.,]\d+)?)\s*"
            r"(?P<form>IBC(?:\s+DRUMS?)?|DRUMS?|BAGS?|CARTONS?|BOXES|BOX|PALLETS?|CRATES?)\b",
            source_row,
            flags=re.IGNORECASE,
        )
        if match is None:
            return []
        raw_count = match.group("count").replace(",", ".")
        count = raw_count[:-2] if raw_count.endswith(".0") else raw_count
        raw_form = " ".join(match.group("form").upper().split())
        package_form = "IBC" if raw_form.startswith("IBC") else "drums" if raw_form.startswith("DRUM") else raw_form.casefold()
        facts: list[DeclarationFact] = []
        for key, value, label, category in (
            (
                "goods.package_count",
                count,
                "Package count",
                DeclarationFactCategory.PACKAGE,
            ),
            (
                "goods.package_form",
                package_form,
                "Package form",
                DeclarationFactCategory.GOODS,
            ),
        ):
            facts.append(
                DeclarationFact(
                    key=key,
                    category=category,
                    value=value,
                    label=label,
                    confidence=confidence,
                    anchors=[
                        DeclarationSourceAnchor(
                            source_document=filename,
                            source_type=source_type,
                            field_path=key,
                            excerpt=source_row.strip()[:240],
                            page_number=page_number,
                            table_id=table_id,
                            row_number=row_number or line_number,
                            line_number=line_number,
                            confidence=confidence,
                        )
                    ],
                    material=True,
                    notes="Persisted from package evidence printed on the invoice row.",
                )
            )
        return facts

    def _unit_price_from_per_unit_source(
        self,
        source_row: str,
        *,
        unit: str | None,
    ) -> float | None:
        """Return a visible per-unit rate such as ``EUR 1,100.00/MT``."""

        number = (
            r"(?:\d{1,3}(?:[,\.\s]\d{3})+(?:[.,]\d+)?|"
            r"\d+(?:[.,]\d+)?)"
        )
        matches = list(
            re.finditer(
                rf"(?P<amount>{number})\s*(?:/|\bper\s+)"
                r"(?P<unit>[A-Za-z]{1,12})\b",
                source_row,
                flags=re.IGNORECASE,
            )
        )
        expected_unit = self._normalized_unit_price_unit(unit)
        for match in reversed(matches):
            matched_unit = self._normalized_unit_price_unit(match.group("unit"))
            if expected_unit and matched_unit != expected_unit:
                continue
            value = self._parse_decimal_amount(match.group("amount"))
            if value is not None:
                return value
        return None

    @staticmethod
    def _normalized_unit_price_unit(unit: str | None) -> str:
        """Return a compact unit token for cautious per-unit matching."""

        normalized = re.sub(r"[^A-Za-z]", "", unit or "").casefold()
        aliases = {
            "t": "mt",
            "ton": "mt",
            "tons": "mt",
            "tonne": "mt",
            "tonnes": "mt",
            "kgs": "kg",
            "kilogram": "kg",
            "kilograms": "kg",
            "pc": "pcs",
            "pce": "pcs",
            "piece": "pcs",
            "pieces": "pcs",
            "unit": "pcs",
            "units": "pcs",
        }
        return aliases.get(normalized, normalized)

    def _exact_number_from_source_row(
        self,
        source_row: str,
        parsed_value: float | None,
        *,
        currency: str | None = None,
        unit: str | None = None,
        quantity: bool = False,
    ) -> ExactCustomsNumber | None:
        """Recover the visible numeric token matching a parsed row value."""

        if parsed_value is None:
            return None
        matches: list[tuple[str, float]] = []
        for match in re.finditer(
            r"(?<![A-Za-z0-9-])(?:\d{1,3}(?:[,\.\s]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)(?![A-Za-z0-9-])",
            source_row,
        ):
            raw_token = match.group(0)
            candidate_value = (
                self._parse_quantity_amount(raw_token, unit or "")
                if quantity and unit
                else self._parse_decimal_amount(raw_token)
            )
            if candidate_value is None:
                continue
            tolerance = max(abs(parsed_value), 1.0) * 1e-9
            if abs(candidate_value - parsed_value) <= tolerance:
                matches.append((raw_token, candidate_value))
        if not matches:
            return None
        raw_token, _matched_value = matches[0] if quantity else matches[-1]
        scale = self._source_number_scale(
            raw_token,
            unit=unit,
            quantity=quantity,
        )
        decimal_value = self._source_number_decimal(
            raw_token,
            unit=unit,
            quantity=quantity,
        )
        if decimal_value is None:
            return None
        canonical = (
            f"{decimal_value:.{scale}f}"
            if scale > 0
            else format(decimal_value, "f")
        )
        return ExactCustomsNumber(
            raw_token=raw_token,
            canonical=canonical,
            value=Decimal(canonical),
            currency=currency,
            scale=scale,
            locale="deterministic-ocr",
        )

    @staticmethod
    def _source_number_decimal(
        raw_token: str,
        *,
        unit: str | None,
        quantity: bool,
    ) -> Decimal | None:
        """Parse an accepted OCR token directly, without a binary-float hop."""

        normalized = raw_token.strip().replace(" ", "").strip(".,")
        metric_ton = (unit or "").strip().casefold() in {
            "mt",
            "t",
            "ton",
            "tons",
            "tonne",
            "tonnes",
        }
        if "," in normalized and "." in normalized:
            if normalized.rfind(",") > normalized.rfind("."):
                normalized = normalized.replace(".", "").replace(",", ".")
            else:
                normalized = normalized.replace(",", "")
        elif "," in normalized:
            digits = len(normalized.rsplit(",", 1)[-1])
            if digits != 3 or normalized.split(",", 1)[0].lstrip("+-") == "0" or (quantity and metric_ton and digits == 3):
                normalized = normalized.replace(",", ".")
            else:
                normalized = normalized.replace(",", "")
        elif normalized.count(".") > 1:
            normalized = normalized.replace(".", "")
        elif "." in normalized:
            integer, decimal = normalized.rsplit(".", 1)
            if (
                not (quantity and metric_ton and len(decimal) == 3)
                and len(decimal) == 3
                and integer.lstrip("+-") != "0"
                and 1 <= len(integer.lstrip("+-")) <= 3
            ):
                normalized = normalized.replace(".", "")
        try:
            return Decimal(normalized)
        except ArithmeticError:
            return None

    @staticmethod
    def _source_number_scale(
        raw_token: str,
        *,
        unit: str | None,
        quantity: bool,
    ) -> int:
        """Return source decimal scale using the deterministic parser's rules."""

        compact = raw_token.strip().replace(" ", "").strip(".,")
        if "," in compact and "." in compact:
            separator = "," if compact.rfind(",") > compact.rfind(".") else "."
            return len(compact.rsplit(separator, 1)[-1])
        if "," in compact:
            digits = len(compact.rsplit(",", 1)[-1])
            metric_ton = (unit or "").strip().casefold() in {
                "mt",
                "t",
                "ton",
                "tons",
                "tonne",
                "tonnes",
            }
            return digits if digits != 3 or compact.split(",", 1)[0].lstrip("+-") == "0" or (quantity and metric_ton and digits == 3) else 0
        if "." not in compact:
            return 0
        if compact.count(".") > 1:
            return 0
        integer, decimal = compact.rsplit(".", 1)
        if len(decimal) == 3 and integer.lstrip("+-") != "0" and 1 <= len(integer.lstrip("+-")) <= 3:
            metric_ton = (unit or "").strip().casefold() in {
                "mt",
                "t",
                "ton",
                "tons",
                "tonne",
                "tonnes",
            }
            if quantity and metric_ton:
                return 3
            return 0
        return len(decimal)

    def _goods_candidate_key(self, candidate: GoodsLineCandidate) -> str:
        """Return a stable de-duplication key for extracted goods."""

        return self._goods_candidate_key_values(
            description=candidate.description,
            value=candidate.value,
            quantity=candidate.quantity,
            unit=candidate.unit,
        )

    def _goods_candidate_identity_key(self, candidate: GoodsLineCandidate) -> str:
        """Return a value-agnostic key for cross-extractor de-duplication."""

        return self._goods_candidate_identity_key_values(
            description=candidate.description,
            quantity=candidate.quantity,
            unit=candidate.unit,
        )

    @staticmethod
    def _goods_candidate_key_values(
        *,
        description: str,
        value: float | None,
        quantity: float | None,
        unit: str | None,
    ) -> str:
        """Return a stable de-duplication key from candidate fields."""

        return "|".join(
            [
                description.casefold().strip(),
                "" if value is None else f"{value:.6g}",
                "" if quantity is None else f"{quantity:.6g}",
                (unit or "").casefold().strip(),
            ]
        )

    @staticmethod
    def _goods_candidate_identity_key_values(
        *,
        description: str,
        quantity: float | None,
        unit: str | None,
    ) -> str:
        """Return a goods identity key that ignores extracted amount."""

        return "|".join(
            [
                description.casefold().strip(),
                "" if quantity is None else f"{quantity:.6g}",
                (unit or "").casefold().strip(),
            ]
        )

    def _rightmost_amount_match(self, text: str) -> re.Match[str] | None:
        """Return the rightmost amount-like token in text."""

        matches = list(self._CURRENCY_RE.finditer(text)) + list(self._CURRENCY_PREFIX_RE.finditer(text))
        if matches:
            return sorted(matches, key=lambda match: match.start())[-1]
        bare_matches = list(
            re.finditer(
                r"(?<![A-Za-z0-9-])(?:\d{1,3}(?:[,\.\s]\d{3})+(?:[.,]\d{2})?|\d+(?:[.,]\d{2})?)(?![A-Za-z0-9-])",
                text,
            )
        )
        bare_matches = [
            match
            for match in bare_matches
            if not self._amount_match_is_percent(text, match) and not self._amount_match_is_slash_ratio(text, match)
        ]
        return bare_matches[-1] if bare_matches else None

    def _rightmost_precise_amount_match(self, text: str) -> re.Match[str] | None:
        """Return a precise unit-price token, including its currency marker."""

        number = (
            r"(?:\d{1,3}(?:[,\.\s]\d{3})+(?:[.,]\d{1,6})?|"
            r"\d+(?:[.,]\d{1,6})?)"
        )
        currency_matches = list(
            re.finditer(
                rf"(?P<currency>{self._CURRENCY_TOKEN_PATTERN})\s*"
                rf"(?P<amount>{number})(?![A-Za-z0-9-])",
                text,
            )
        )
        currency_matches.extend(
            re.finditer(
                rf"(?<![A-Za-z0-9-])(?P<amount>{number})[\s.]*"
                rf"(?P<currency>{self._CURRENCY_TOKEN_PATTERN})",
                text,
            )
        )
        if currency_matches:
            return sorted(currency_matches, key=lambda match: match.start())[-1]

        matches = list(
            re.finditer(
                rf"(?<![A-Za-z0-9-])(?P<amount>{number})(?![A-Za-z0-9-])",
                text,
            )
        )
        matches = [
            match
            for match in matches
            if not self._amount_match_is_percent(text, match)
            and not self._amount_match_is_slash_ratio(text, match)
        ]
        return matches[-1] if matches else None

    def _numeric_amount_from_text(self, text: str) -> float | None:
        """Parse a numeric amount from a cell or row fragment."""

        stripped = text.strip()
        if re.fullmatch(r"\d{1,3}(?:[,\.\s]\d{3})+(?:[.,]\d{2})?|\d+(?:[.,]\d{2})?", stripped):
            return self._parse_decimal_amount(stripped)
        suffix_match = self._CURRENCY_RE.search(text)
        if suffix_match:
            return self._parse_decimal_amount(suffix_match.group("amount"))
        prefix_match = self._CURRENCY_PREFIX_RE.search(text)
        if prefix_match:
            return self._parse_decimal_amount(prefix_match.group("amount"))
        matches = list(
            re.finditer(
                r"(?<![A-Za-z0-9-])(?:\d{1,3}(?:[,\.\s]\d{3})+(?:[.,]\d{2})?|\d+(?:[.,]\d{2})?)(?![A-Za-z0-9-])",
                text,
            )
        )
        matches = [
            match
            for match in matches
            if not self._amount_match_is_percent(text, match) and not self._amount_match_is_slash_ratio(text, match)
        ]
        if not matches:
            return None
        return self._parse_decimal_amount(matches[-1].group(0))

    @staticmethod
    def _amount_match_is_percent(text: str, match: re.Match[str]) -> bool:
        """Return whether an amount-like match is actually a percentage."""

        return text[match.end() : match.end() + 1] == "%"

    @staticmethod
    def _amount_match_is_slash_ratio(text: str, match: re.Match[str]) -> bool:
        """Return whether an amount-like token is one side of a product ratio."""

        before = text[max(0, match.start() - 16) : match.start()]
        after = text[match.end() : min(len(text), match.end() + 16)]
        return bool(re.search(r"\d\s*/\s*$", before) or re.search(r"/\s*$", before) or re.search(r"^\s*/\s*\d", after))

    def _quantity_unit_from_text(self, text: str) -> tuple[float | None, str | None]:
        """Extract the rightmost quantity and unit from text."""

        match = self._rightmost_quantity_unit_match(text)
        if not match:
            return None, None
        unit = match.group("unit")
        quantity = self._parse_quantity_amount(match.group("qty"), unit)
        return quantity, unit

    def _rightmost_quantity_unit_match(self, text: str) -> re.Match[str] | None:
        """Return the rightmost quantity/unit pair from text."""

        unit_pattern = (
            r"pcs?|pieces?|units?|kg|kgs|g|grammes?|grams?|l|litres?|liters?|"
            r"mt|tonnes?|tons?|boxes|cartons?|sets?|pairs?|dozen|m2|m3"
        )
        matches = list(
            re.finditer(
                rf"(?<![\d.,])(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{unit_pattern})\b",
                text,
                re.IGNORECASE,
            )
        )
        for match in reversed(matches):
            qty = match.group("qty")
            if re.fullmatch(r"\d{1,2}", qty) and text[match.end("qty") : match.end("qty") + 1] == ")":
                continue
            return match
        return None

    @staticmethod
    def _rightmost_unit_quantity_match(text: str) -> re.Match[str] | None:
        """Return the rightmost unit/quantity pair from text."""

        unit_pattern = (
            r"pcs?|pieces?|units?|kg|kgs|g|grammes?|grams?|l|litres?|liters?|"
            r"mt|tonnes?|tons?|boxes|cartons?|sets?|pairs?|dozen|m2|m3"
        )
        matches = list(
            re.finditer(
                rf"\b(?P<unit>{unit_pattern})\s*(?P<qty>\d+(?:[.,]\d+)?)\b",
                text,
                re.IGNORECASE,
            )
        )
        return matches[-1] if matches else None

    def _parse_quantity_amount(self, value: str, unit: str) -> float | None:
        """Parse quantity text, allowing metric-ton decimal precision."""

        unit_key = unit.strip().casefold()
        normalized = value.strip()
        if (
            unit_key in {"mt", "t", "ton", "tons", "tonne", "tonnes"}
            and "," in normalized
            and "." not in normalized
            and len(normalized.rsplit(",", 1)[-1]) == 3
        ):
            try:
                return float(normalized.replace(",", "."))
            except ValueError:
                return None
        if (
            unit_key in {"mt", "t", "ton", "tons", "tonne", "tonnes"}
            and "." in normalized
            and "," not in normalized
            and len(normalized.rsplit(".", 1)[-1]) == 3
        ):
            try:
                return float(normalized)
            except ValueError:
                return None
        return self._parse_decimal_amount(normalized)

    def _non_goods_description(self, description: str) -> bool:
        """Return whether text is a charge, footer, party, or payment row."""

        gate_description = self._description_before_logistics_tail(description)
        if gate_description is None:
            return True

        lowered = gate_description.casefold().strip()
        if not lowered:
            return True
        if self._DATE_HEADER_FRAGMENT_RE.match(gate_description):
            return True
        normalized = re.sub(r"[^a-zа-я0-9]+", " ", lowered).strip()
        if normalized in {
            "goods",
            "net",
            "gross",
            "weight",
            "of goods",
            "description of goods",
            "marks and numbers",
            "marks and numbers of pkgs",
            "number and kind of packages description of goods",
            "damage",
            "damages",
        }:
            return True
        if re.fullmatch(r"damage(?:s)?(?:\s+\d+)?", normalized):
            return True
        if not any(char.isalpha() for char in lowered):
            return True
        if looks_like_money_only_text(description):
            return True
        if re.match(r"^(?:total|toplam|summe|общо)(?:\b|[\s/:.-])", lowered):
            return True
        if re.match(r"^net[\s-]+price(?:\s*[:\-]?\s*(?:\d|[A-Z]{3}\b)|\s*$)", gate_description, re.IGNORECASE):
            return True
        if re.match(r"^only\s+.+\b(?:eur|euro|usd|gbp|cad|try)\b", lowered):
            return True
        if self._LOGISTICS_ROW_RE.search(lowered):
            return True
        blocked_terms = (
            "application and on the certificate",
            "subtotal",
            "zwischensumme",
            "invoice total",
            "grand total",
            "gesamtpreis",
            "total amount",
            "total charges",
            "total charge",
            "total deduct",
            "total deduction",
            "total deductions",
            "total to pay",
            "zahlbetrag",
            "deductions",
            "net weight",
            "gross weight",
            "packing",
            "packaging note",
            "package note",
            "no separate charge",
            "vat",
            "ust.",
            "ust ",
            "ust gesamt",
            "mwst",
            "umsatzsteuer",
            "gst",
            "qst",
            "discount",
            "freight",
            "fracht",
            "shipping",
            "versand",
            "versandkosten",
            "lieferkosten",
            "porto",
            "transport",
            "insurance",
            "bank",
            "payment",
            "payment conditions",
            "shipment conditions",
            "seller",
            "buyer",
            "bill to",
            "ship to",
            "адрес",
            "anschrift",
            "signed by",
            "terms",
            "tax",
            "hereby certify",
            "true and correct",
            "say:",
            "two thousand",
            "horizontal line must be drawn",
            "immediately below the final entry",
            "subsequent addition impossible",
            "kolilerin markalari",
            "kolilerin markaları",
            "mallarin tanimi",
            "malların tanımı",
            "dokme mallar",
            "dökme mallar",
            "стойност на сделката",
            "сума за плащане",
            "данъчна основа",
            "ддс",
            "словом",
            "общо",
        )
        return any(term in lowered for term in blocked_terms)

    def _is_notification_letter_document(self, normalized_text: str, *, filename: str) -> bool:
        """Return whether a document is a forwarding/notification letter, not goods evidence."""

        combined = f"{filename}\n{normalized_text}"
        if self._ARRIVAL_NOTICE_RE.search(combined):
            return False
        if not self._NOTIFICATION_LETTER_RE.search(combined):
            return False
        heading_text = "\n".join([filename, *[line for line in normalized_text.splitlines() if line.strip()][:8]])
        return (
            not self._NOTIFICATION_COMMERCIAL_INVOICE_RE.search(combined)
            or self._NOTIFICATION_LETTER_RE.search(heading_text) is not None
        )

    def _vehicle_goods_candidate_from_line(
        self,
        line: str,
    ) -> tuple[str, float | None] | None:
        """Extract a vehicle goods candidate from an invoice table row."""

        stripped = re.sub(r"\s+", " ", line).strip()
        vin_match = self._vehicle_vin_match(stripped)
        if not vin_match:
            return None

        year_match = self._vehicle_year_match(stripped, vin_match.span())
        amount_match = self._vehicle_amount_match(
            stripped,
            ignored_spans=[
                vin_match.span(),
                year_match.span() if year_match else None,
            ],
        )
        working = stripped
        removal_spans = [vin_match.span()]
        if year_match is not None:
            removal_spans.append(year_match.span())
        if amount_match is not None:
            removal_spans.append(amount_match.span())
        for start, end in sorted(removal_spans, reverse=True):
            working = f"{working[:start]} {working[end:]}"
        working = re.sub(r"^\s*\d+\s+", " ", working)
        working = self._CURRENCY_CODE_RE.sub(" ", working)
        working = re.sub(
            r"\b(?:vin|vehicle\s+identification\s+number|year|make|model|"
            r"details?|amount|сума|година|марка|модел|вин|рама|шаси)\b",
            " ",
            working,
            flags=re.IGNORECASE,
        )
        description_tail = re.sub(r"\s+", " ", working).strip(" ,.;:-")
        description_tail = self._clean_product_description(description_tail)
        if description_tail is None:
            return None

        year = year_match.group(0) if year_match else None
        if year:
            tokens = description_tail.split()
            if year not in tokens:
                if len(tokens) >= 2:
                    description = " ".join([tokens[0], tokens[1], year, *tokens[2:]])
                else:
                    description = f"{description_tail} {year}"
            else:
                description = description_tail
        else:
            description = description_tail
        value = self._parse_decimal_amount(amount_match.group(0)) if amount_match is not None else None
        return description, value

    def _vehicle_vin_match(self, line: str) -> re.Match[str] | None:
        """Return a VIN-like token, allowing common OCR character confusion."""

        return self._VIN_RE.search(line) or self._OCR_VIN_RE.search(line)

    def _vehicle_year_match(
        self,
        line: str,
        vin_span: tuple[int, int],
    ) -> re.Match[str] | None:
        """Return a model year match that is outside the VIN span."""

        for match in re.finditer(r"\b(?:19|20)\d{2}\b", line):
            if self._spans_overlap(match.span(), vin_span):
                continue
            return match
        return None

    def _vehicle_amount_match(
        self,
        line: str,
        *,
        ignored_spans: list[tuple[int, int] | None],
    ) -> re.Match[str] | None:
        """Return the rightmost vehicle amount outside VIN/year spans."""

        ignored = [span for span in ignored_spans if span is not None]
        candidates: list[re.Match[str]] = []
        for match in re.finditer(self._AMOUNT_PATTERN, line):
            span = match.span()
            if span[0] == 0 and re.fullmatch(r"\d+", match.group(0)):
                continue
            if any(self._spans_overlap(span, ignored_span) for ignored_span in ignored):
                continue
            parsed = self._parse_decimal_amount(match.group(0))
            if parsed is None:
                continue
            candidates.append(match)
        return candidates[-1] if candidates else None

    @staticmethod
    def _spans_overlap(left: tuple[int, int], right: tuple[int, int]) -> bool:
        """Return whether two string spans overlap."""

        return left[0] < right[1] and right[0] < left[1]

    def _clean_product_description(self, raw_description: str) -> str | None:
        """Remove package/count/freight tails from a product row."""

        description = self._description_before_logistics_tail(raw_description)
        if description is None:
            return None
        description = re.sub(
            r"(?:^|\s)/\s*(?:mt|kg|kgs|t|tons?|tonnes?|pcs?|pieces?|units?)\s*$",
            " ",
            description,
            flags=re.IGNORECASE,
        ).strip(" :-")
        description = re.sub(
            r"\b(?:gewicht|weight|fracht|freight|versand|versandkosten|lieferkosten|porto|betrag|amount|netto)\b.*$|"
            r"(?:тегло|транспорт|превоз|сума).*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"\b(?:HS|CN|TARIC)\s*(?:[-/]?\s*(?:no\.?|number|code))?\b.*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"\b(?:quantity|goods\s+value|invoice\s+value|line\s+value)\b.*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"\b\d{1,3}(?:[.,]\d{2})?\s*(?:EUR|USD|GBP|BGN|CHF|TRY)\b.*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        description = re.sub(
            r"^\d+(?:[.,]\d+)?\s*(?:EWP|PAL|PK|CT|COLLI|KOLLI|PCS|PCE|STK|KRT|BOX|CARTONS?|PALETTEN?)?\s*",
            "",
            description,
            flags=re.IGNORECASE,
        ).strip(" :-")
        description = re.sub(
            r"^(?:EWP|PAL|PK|CT|COLLI|KOLLI|PCS|PCE|STK|KRT|BOX|CARTONS?|PALETTEN?)\s+",
            "",
            description,
            flags=re.IGNORECASE,
        ).strip(" :-")
        description = self._normalize_turkish_product_tokens(description)

        if len(description) < 3 or not any(char.isalpha() for char in description):
            return None
        if self._DATE_HEADER_FRAGMENT_RE.match(description):
            return None
        if any(term in description.lower() for term in self._STOP_TERMS):
            return None
        return description

    def _description_before_logistics_tail(self, raw_description: str) -> str | None:
        """Return product text before a known logistics tail, or None for logistics-only text."""

        description = re.sub(r"\s+", " ", raw_description).strip(" :-")
        if self._LOGISTICS_ONLY_DESCRIPTION_RE.match(description):
            return None
        description = self._LOGISTICS_DESCRIPTION_TAIL_RE.sub("", description).strip(" :-")
        return description or None

    def _quantity_from_candidate(
        self,
        candidate: GoodsLineCandidate,
    ) -> tuple[str | None, str | None]:
        """Extract quantity and unit from a goods candidate if present."""

        if candidate.quantity is not None:
            return f"{candidate.quantity:g}", candidate.unit
        excerpt = candidate.provenance[0].excerpt if candidate.provenance else ""
        match = re.search(
            r"\b(?:quantity\s*)?(?P<qty>\d+(?:[.,]\d+)?)\s*"
            r"(?P<unit>pcs|pieces|cartons?|cases?|kg|kgs|mt|t|tons?|tonnes?|units?)\b",
            excerpt,
            re.IGNORECASE,
        )
        if not match:
            return None, None
        quantity = self._parse_quantity_amount(match.group("qty"), match.group("unit"))
        return (f"{quantity:g}" if quantity is not None else match.group("qty").replace(",", ".")), match.group("unit")

    def _amount_from_candidate(self, candidate: GoodsLineCandidate) -> str | None:
        """Extract a goods amount from candidate metadata or source excerpt."""

        if candidate.value is not None:
            return f"{candidate.value} {candidate.currency}"
        excerpt = candidate.provenance[0].excerpt if candidate.provenance else ""
        if any(
            marker in excerpt.lower()
            for marker in (
                "freight",
                "fracht",
                "shipping",
                "versand",
                "versandkosten",
                "transport",
                "превоз",
                "транспорт",
            )
        ):
            return None
        return self._amount_text_from_line(excerpt)

    def _hs_code_from_candidate(self, candidate: GoodsLineCandidate) -> str | None:
        """Extract HS/CN/TARIC code from a candidate source excerpt."""

        excerpt = candidate.provenance[0].excerpt if candidate.provenance else ""
        match = self._HS_CODE_RE.search(excerpt)
        if not match:
            return None
        code = re.sub(r"\D", "", match.group(1))
        return code if len(code) <= 10 else None

    @staticmethod
    def _normalize_turkish_product_tokens(description: str) -> str:
        """Fold Turkish OCR characters and known product-token slips."""

        folded = description.translate(
            str.maketrans(
                {
                    "\u0131": "i",
                    "\u0130": "I",
                }
            )
        )
        folded = re.sub(r"\bINOVYI\b", "INOVYN", folded, flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", folded).strip()

    @staticmethod
    def _is_packaging_unit_marker(unit: str | None) -> bool:
        """Return whether a unit cell contains a packaging marker, not a UOM."""

        normalized = re.sub(r"[^A-Za-z]", "", unit or "").upper()
        return normalized in {
            "PX",
            "PK",
            "PKG",
            "PAL",
            "BOX",
            "CT",
            "COLLI",
            "KOLLI",
        }
