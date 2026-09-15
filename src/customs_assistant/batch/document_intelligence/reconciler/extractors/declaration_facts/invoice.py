# ruff: noqa
"""Invoice declaration fact extraction helpers."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from customs_assistant.batch.document_intelligence.reconciler.calibration import reconciler_confidence
from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationAmountRecord,
    DeclarationAmountSemanticLevel,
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
    GoodsLineCandidate,
    TransportEvidence,
    ValuationEvidence,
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
from customs_assistant.core.money import parse_money_amount
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)

logger = logging.getLogger(__name__)

_TAX_EXEMPT_CONTEXT_RE = re.compile(
    r"\b(?:"
    r"tax[-\s]?free|tax\s+exempt|vat\s+exempt|zero[-\s]?rated|"
    r"steuerfrei(?:e)?|umsatzsteuer\s+befreit|befreit|vata\s+1994"
    r")\b",
    flags=re.IGNORECASE,
)
_ZERO_TAX_RATE_CONTEXT_RE = re.compile(
    r"(?<!\d)0(?:[,.]0+)?\s*%|%\s*0(?:[,.]0+)?",
    flags=re.IGNORECASE,
)
_PARTIAL_AMOUNT_SCOPE_RE = re.compile(
    r"\b(?:partial|part[-\s]?shipment|per\s+(?:container|package|pallet|case|box)|"
    r"one\s+of\s+\d+|page\s+\d+\s+of\s+\d+)\b",
    flags=re.IGNORECASE,
)
_PACKET_TOTAL_SCOPE_RE = re.compile(
    r"\b(?:packet|shipment|consignment)\s+(?:grand\s+)?total\b",
    flags=re.IGNORECASE,
)
_DOCUMENT_TOTAL_SCOPE_RE = re.compile(
    r"\b(?:invoice\s+total|grand\s+total|total\s+amount|amount\s+due|"
    r"amount\s+payable|total\s+payable|total\s+due|sum\s+due)\b",
    flags=re.IGNORECASE,
)
_SUBTOTAL_SCOPE_RE = re.compile(
    r"\b(?:sub[\s-]?total|tax\s+base|vat\s+base|goods\s+subtotal)\b",
    flags=re.IGNORECASE,
)
_LINE_AMOUNT_SCOPE_RE = re.compile(
    r"\b(?:line|item|row|unit)\s+(?:amount|price|total|value)\b",
    flags=re.IGNORECASE,
)
_TOTAL_FOOTER_LABEL_RE = re.compile(
    r"^(?:invoice\s+)?total(?:\s+(?:amount|invoice|due|payable))?\s*[:.]?\s*$",
    flags=re.IGNORECASE,
)
_CIF_OR_FREIGHT_TOTAL_RE = re.compile(
    r"\b(?:total\s+cif|cif\s+total|total\s+c\.i\.f\.|c\.i\.f\.\s+total|"
    r"total\s+freight|freight\s+total)\b",
    flags=re.IGNORECASE,
)


class InvoiceFactExtractorMixin:
    """Mixin for invoice declaration fact extraction helpers."""

    def _extract_invoice_amount_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
        currency_hint: str | None = None,
        following_line: str = "",
    ) -> None:
        """Extract invoice amount and currency facts."""

        amount_text = self._amount_text_from_line(line)
        # An explicitly priced credit/discount row adjusts the invoice total;
        # it is neither a goods subtotal nor another invoice total. Do not use
        # the bare-number fallback here: credit-note dates are not amounts.
        adjustment = re.match(r"^\s*(credit\s+note|discount)\b", line, re.IGNORECASE)
        adjustment_line = line
        if adjustment and not amount_text and re.match(r"^\s*\d{1,2}[./]\d{1,2}[./]\d{4}\s+", following_line):
            amount_text = self._amount_text_from_line(following_line)
            adjustment_line = f"{line} {following_line}"
        if adjustment and amount_text:
            key = "invoice.credit_amount" if adjustment.group(1).lower().startswith("credit") else "invoice.discount_amount"
            self._append_invoice_amount_record(
                bundle, amount_text=amount_text,
                semantic_level=DeclarationAmountSemanticLevel.ADJUSTMENT,
                complete=True, filename=filename, source_type=source_type,
                line=adjustment_line, line_number=line_number, field_key=key,
            )
            return
        is_total_label = self._line_has_any_label(
            line,
            group_aliases(language_codes, "total_labels"),
        )
        joined_total_line = line
        if not amount_text and following_line and (
            _TOTAL_FOOTER_LABEL_RE.match(line.strip())
            or _DOCUMENT_TOTAL_SCOPE_RE.search(line)
        ):
            following_amount = self._amount_text_from_line(following_line)
            if following_amount:
                amount_text = following_amount
                joined_total_line = f"{line} {following_line}"
        if self._line_has_any_label(line, group_aliases(language_codes, "freight_signals")):
            return
        if self._line_has_measurement_context(line) and not amount_text:
            return
        if (
            not amount_text
            and currency_hint
            and not self._line_is_amount_words_currency_artifact(line)
        ):
            bare_amount = self._rightmost_amount_match(line)
            if bare_amount and not self._amount_match_is_column_marker(line, bare_amount):
                amount_text = f"{bare_amount.group(0)} {currency_hint}"
        if not amount_text:
            return
        currency = self._currency_from_text(amount_text) or currency_hint
        if currency is None:
            return
        unit_price_aliases = line_item_aliases(language_codes, "unit_price")
        unit_price_alias_set = {alias.casefold() for alias in unit_price_aliases}
        goods_value_aliases = [
            alias
            for alias in group_aliases(language_codes, "goods_value_labels")
            if alias.casefold() not in unit_price_alias_set
        ]
        has_unit_price_label = self._line_has_any_label(line, unit_price_aliases)
        has_multiple_currency_amounts = (
            len(list(self._CURRENCY_RE.finditer(line)))
            + len(list(self._CURRENCY_PREFIX_RE.finditer(line)))
            >= 2
        )
        has_goods_value_label = self._line_has_any_label(
            line,
            goods_value_aliases,
        )
        has_line_total_label = self._line_has_any_label(
            line,
            line_item_aliases(language_codes, "total_price"),
        )
        is_goods_value = (
            has_goods_value_label
            or has_line_total_label
            or (has_unit_price_label and has_multiple_currency_amounts)
        )
        is_total = self._line_has_any_label(
            line,
            group_aliases(language_codes, "total_labels"),
        )
        is_tax_inclusive_total = bool(
            re.search(
                r"\b(?:"
                r"vergiler\s+dahil|"
                r"tax(?:es)?\s+included|"
                r"including\s+vat|"
                r"incl\.?\s*vat|"
                r"vat\s+included|"
                r"ttc"
                r")\b",
                line,
                flags=re.IGNORECASE,
            )
        )
        is_tax = bool(
            re.search(
                r"\b(?:vat|tax|ддс|данък|kdv|vergi|iva|tva|mwst|ust)\b",
                line,
                flags=re.IGNORECASE,
            )
        ) and not is_tax_inclusive_total
        tax_amount_text = amount_text
        if is_tax:
            amount_matches = list(self._CURRENCY_RE.finditer(line))
            if amount_matches:
                last_amount = amount_matches[-1]
                tax_amount_text = (
                    f"{last_amount.group('amount')} "
                    f"{self._normalize_currency_token(last_amount.group('currency'))}"
                )
            parsed_tax = self._parse_decimal_amount(tax_amount_text)
            if (
                parsed_tax is not None
                and parsed_tax != 0
                and (
                    _TAX_EXEMPT_CONTEXT_RE.search(line)
                    or _ZERO_TAX_RATE_CONTEXT_RE.search(line)
                )
            ):
                is_tax = False
        semantic_level = self._invoice_amount_semantic_level(
            line,
            is_total=is_total,
            is_tax=is_tax,
            has_goods_value_label=has_goods_value_label,
            has_line_total_label=has_line_total_label,
        )
        complete = _PARTIAL_AMOUNT_SCOPE_RE.search(line) is None
        if semantic_level is not None:
            self._append_invoice_amount_record(
                bundle,
                amount_text=tax_amount_text if is_tax else amount_text,
                semantic_level=semantic_level,
                complete=complete,
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
            )
        cif_or_freight_total = self._line_is_cif_or_freight_total(
            line,
            following_line,
            joined_total_line,
        )
        selectable_goods_value = (
            has_goods_value_label
            and not is_tax
            and not cif_or_freight_total
            and semantic_level
            in {
                DeclarationAmountSemanticLevel.SUBTOTAL,
                DeclarationAmountSemanticLevel.DOCUMENT_TOTAL,
            }
            and complete
        )
        if selectable_goods_value and bundle.invoice.goods_value is None:
            bundle.invoice.goods_value = self._make_declaration_fact(
                key="invoice.goods_value",
                category=DeclarationFactCategory.INVOICE,
                value=amount_text,
                label="Goods value",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("invoice_amount"),
                material=True,
                requires_confirmation=True,
            )
        if is_tax and bundle.invoice.tax_amount is None:
            bundle.invoice.tax_amount = self._make_declaration_fact(
                key="invoice.tax_amount",
                category=DeclarationFactCategory.INVOICE,
                value=tax_amount_text,
                label="Tax / VAT amount",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("invoice_amount"),
                material=True,
                requires_confirmation=True,
            )
        if (
            is_total
            and semantic_level == DeclarationAmountSemanticLevel.DOCUMENT_TOTAL
            and complete
            and bundle.invoice.total_amount is None
        ):
            bundle.invoice.total_amount = self._make_declaration_fact(
                key="invoice.total_amount",
                category=DeclarationFactCategory.INVOICE,
                value=amount_text,
                label="Invoice total amount",
                filename=filename,
                source_type=source_type,
                line=joined_total_line,
                line_number=line_number,
                confidence=reconciler_confidence("invoice_amount"),
                material=True,
                requires_confirmation=True,
            )
            if (
                bundle.invoice.goods_value is None
                and joined_total_line != line
                and not cif_or_freight_total
            ):
                bundle.invoice.goods_value = self._make_declaration_fact(
                    key="invoice.goods_value",
                    category=DeclarationFactCategory.INVOICE,
                    value=amount_text,
                    label="Goods value",
                    filename=filename,
                    source_type=source_type,
                    line=joined_total_line,
                    line_number=line_number,
                    confidence=reconciler_confidence("invoice_amount"),
                    material=True,
                    requires_confirmation=True,
                )
        if bundle.currencies.transaction_currency is None and currency not in {
            "KG",
            "KGS",
            "KGM",
        }:
            bundle.currencies.transaction_currency = self._make_declaration_fact(
                key="currency.transaction_currency",
                category=DeclarationFactCategory.CURRENCY,
                value=currency,
                label="Transaction currency",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("invoice_goods_value"),
                material=True,
            )

    def _exclude_unusable_invoice_tax(
        self,
        bundle: DeclarationFactBundle,
    ) -> tuple[DeclarationFact, str] | None:
        """Remove a semantically invalid or impossible tax from arithmetic use."""

        tax_fact = bundle.invoice.tax_amount
        if tax_fact is None:
            return None
        currency_fact = bundle.currencies.transaction_currency
        default_currency = str(currency_fact.value) if currency_fact is not None else None
        source_excerpt = tax_fact.anchors[0].excerpt if tax_fact.anchors else ""
        parsed_tax = parse_money_amount(
            str(tax_fact.value),
            default_currency,
            source_excerpt=source_excerpt,
            field_key=tax_fact.key,
        )
        if parsed_tax is None and (
            _ZERO_TAX_RATE_CONTEXT_RE.search(source_excerpt)
            or _TAX_EXEMPT_CONTEXT_RE.search(source_excerpt)
        ):
            zero_tax = parse_money_amount(
                str(tax_fact.value),
                default_currency,
                field_key=tax_fact.key,
            )
            if zero_tax is not None and zero_tax.amount == 0:
                parsed_tax = zero_tax
        reason = ""
        if parsed_tax is None or parsed_tax.currency is None:
            reason = "Tax evidence is not a usable amount/currency pair."
        else:
            total_fact = bundle.invoice.total_amount
            total_excerpt = total_fact.anchors[0].excerpt if total_fact and total_fact.anchors else ""
            parsed_total = (
                parse_money_amount(
                    str(total_fact.value),
                    default_currency,
                    source_excerpt=total_excerpt,
                    field_key=total_fact.key,
                )
                if total_fact is not None
                else None
            )
            if (
                parsed_total is None
                or parsed_total.currency is None
                or parsed_total.amount <= 0
                or parsed_tax.currency != parsed_total.currency
                or parsed_tax.amount <= parsed_total.amount
            ):
                return None
            reason = "Tax amount exceeds the document total and is an impossible outlier."

        retained = tax_fact.model_copy(deep=True)
        retained.material = False
        retained.requires_confirmation = True
        retained.notes = self._append_fact_note(
            retained.notes,
            f"Excluded from declaration arithmetic: {reason}",
        )
        bundle.alternatives.append(retained)
        bundle.invoice.tax_amount = None
        tax_anchor_keys = {
            (anchor.source_document, anchor.line_number, anchor.excerpt)
            for anchor in tax_fact.anchors
        }
        bundle.invoice.amount_records = [
            record
            for record in bundle.invoice.amount_records
            if not (
                str(record.amount.value) == str(tax_fact.value)
                and tax_anchor_keys.intersection(
                    {
                        (anchor.source_document, anchor.line_number, anchor.excerpt)
                        for anchor in record.amount.anchors
                    }
                )
            )
        ]
        return retained, reason

    @staticmethod
    def _line_is_cif_or_freight_total(*parts: str) -> bool:
        """Return whether amount text is a CIF or freight document total."""

        joined = " ".join(part for part in parts if part)
        return _CIF_OR_FREIGHT_TOTAL_RE.search(joined) is not None

    @staticmethod
    def _invoice_amount_semantic_level(
        line: str,
        *,
        is_total: bool,
        is_tax: bool,
        has_goods_value_label: bool,
        has_line_total_label: bool,
    ) -> DeclarationAmountSemanticLevel | None:
        """Return the explicit aggregation scope of one invoice amount line."""

        if _PACKET_TOTAL_SCOPE_RE.search(line):
            return DeclarationAmountSemanticLevel.PACKET_TOTAL
        if _DOCUMENT_TOTAL_SCOPE_RE.search(line):
            return DeclarationAmountSemanticLevel.DOCUMENT_TOTAL
        if _SUBTOTAL_SCOPE_RE.search(line):
            return DeclarationAmountSemanticLevel.SUBTOTAL
        if _LINE_AMOUNT_SCOPE_RE.search(line) or (
            has_line_total_label and not is_total and not has_goods_value_label
        ):
            return DeclarationAmountSemanticLevel.LINE
        if is_total:
            return DeclarationAmountSemanticLevel.DOCUMENT_TOTAL
        if is_tax or has_goods_value_label:
            return DeclarationAmountSemanticLevel.SUBTOTAL
        if has_line_total_label:
            return DeclarationAmountSemanticLevel.LINE
        return None

    def _append_invoice_amount_record(
        self,
        bundle: DeclarationFactBundle,
        *,
        amount_text: str,
        semantic_level: DeclarationAmountSemanticLevel,
        complete: bool,
        filename: str,
        source_type: str,
        line: str,
        line_number: int,
        field_key: str | None = None,
    ) -> None:
        """Append one source-scoped invoice amount without promoting its scope."""

        digest = hashlib.sha256(
            f"{filename}|{line_number}|{semantic_level.value}|{amount_text}".encode()
        ).hexdigest()[:16]
        record_id = f"amount-{digest}"
        if any(record.record_id == record_id for record in bundle.invoice.amount_records):
            return
        label = semantic_level.value.replace("_", " ").title()
        notes = (
            "The source limits this amount to part of the document or shipment."
            if not complete
            else ""
        )
        bundle.invoice.amount_records.append(
            DeclarationAmountRecord(
                record_id=record_id,
                semantic_level=semantic_level,
                amount=self._make_declaration_fact(
                    key=field_key or f"invoice.amount.{semantic_level.value}.{digest}",
                    category=DeclarationFactCategory.INVOICE,
                    value=amount_text,
                    label=label,
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                    confidence=reconciler_confidence("invoice_amount"),
                    material=True,
                    requires_confirmation=(
                        not complete
                        or semantic_level
                        != DeclarationAmountSemanticLevel.DOCUMENT_TOTAL
                    ),
                    notes=notes,
                ),
                complete=complete,
                notes=notes,
            )
        )

    @staticmethod
    def _amount_match_is_column_marker(line: str, match: re.Match[str]) -> bool:
        """Return whether a bare amount match is an OCR column-number marker."""

        tail = line[match.end() : match.end() + 2]
        if tail.startswith(")"):
            return True
        prefix = line[max(0, match.start() - 2) : match.start()]
        return bool(prefix.strip("#")) and prefix.strip().endswith("#")

    def _extract_incoterm_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
    ) -> None:
        """Extract incoterm and named place facts."""

        match = self._INCOTERM_RE.search(line)
        if not match:
            return
        if bundle.incoterms.incoterm is None:
            bundle.incoterms.incoterm = self._make_declaration_fact(
                key="incoterm.code",
                category=DeclarationFactCategory.INCOTERM,
                value=match.group("term").upper(),
                label="Incoterm",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("invoice_incoterm"),
                material=True,
                requires_confirmation=True,
            )
        place = self._clean_incoterm_place(match.group("place") or "")
        if place and bundle.incoterms.named_place is None:
            bundle.incoterms.named_place = self._make_declaration_fact(
                key="incoterm.named_place",
                category=DeclarationFactCategory.INCOTERM,
                value=place,
                label="Incoterm named place",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("invoice_named_place"),
                material=True,
                requires_confirmation=True,
            )

    @staticmethod
    def _clean_incoterm_place(place: str) -> str:
        """Return an ASCII-folded Incoterm named place."""

        folded = place.translate(
            str.maketrans(
                {
                    "\u0131": "i",
                    "\u0130": "I",
                }
            )
        )
        folded = re.split(
            r"\b(?:Incoterms?\s*20\d{2}|Incoterms?|with\s+atr|terms?|payment|"
            r"teslim|delivery|g\.?\s*t\.?\s*i\.?\s*p|gtip|istisna|"
            r"[öo]deme|banka|iban|kdv|vat|tax)\b|"
            r"\b(?:EUR|USD|GBP|BGN|CHF|TRY|CAD|AUD|CNY|JPY)\s*(?=\d)",
            folded,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        cleaned = re.sub(r"\s+", " ", folded).strip(" ,.;:-")
        if not cleaned:
            return ""
        if re.match(r"^px\b", cleaned, flags=re.IGNORECASE):
            return ""
        if re.search(r"\d", cleaned) and not re.search(
            r"\b(?:street|str\.?|road|rd\.?|avenue|ave\.?|bul\.?|blvd\.?|city|"
            r"istanbul|sofia|haskovo|varna|burgas|bulgaria|turkey|t[üu]rkiye)\b",
            cleaned,
            flags=re.IGNORECASE,
        ):
            return ""
        return cleaned

    def _extract_reference_number_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
    ) -> None:
        """Extract shipment, order, transport, and container references."""

        reference_labels: tuple[tuple[str, tuple[str, ...], str], ...] = (
            ("order_number", ("order number", "order no", "auftragsnr"), "Order number"),
            (
                "shipment_reference",
                ("shipment reference", "shipping reference", "consignment"),
                "Shipment reference",
            ),
            (
                "transport_reference",
                (
                    "bill of lading number",
                    "bill of landing number",
                    "bill of lading no",
                    "bill of landing no",
                    "bill of lading",
                    "bill of landing",
                    "b/l number",
                    "b/l no",
                    "bl no",
                    "sea waybill no",
                    "booking no",
                    "awb",
                    "cmr",
                    "transport reference",
                ),
                "Transport reference",
            ),
        )
        for attr, labels, display_label in reference_labels:
            if getattr(bundle.reference_numbers, attr) is not None:
                continue
            value = self._extract_label_value(line, labels)
            if not value:
                continue
            fact = self._make_declaration_fact(
                key=f"reference.{attr}",
                category=DeclarationFactCategory.REFERENCE_NUMBER,
                value=value,
                label=display_label,
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("invoice_reference_number"),
                material=True,
                requires_confirmation=True,
            )
            setattr(bundle.reference_numbers, attr, fact)
            if attr == "shipment_reference" and bundle.shipment.shipment_reference is None:
                bundle.shipment.shipment_reference = self._copy_fact_for_group(
                    fact,
                    key="shipment.shipment_reference",
                    category=DeclarationFactCategory.SHIPMENT,
                )
        if bundle.transport.container_number and bundle.reference_numbers.container_number is None:
            bundle.reference_numbers.container_number = self._copy_fact_for_group(
                bundle.transport.container_number,
                key="reference.container_number",
                category=DeclarationFactCategory.REFERENCE_NUMBER,
            )
