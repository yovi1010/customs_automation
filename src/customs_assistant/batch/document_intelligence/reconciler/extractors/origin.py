# ruff: noqa
"""Origin evidence extraction helpers."""

from __future__ import annotations

import hashlib
import html
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from customs_assistant.batch.document_intelligence.reconciler.calibration import reconciler_confidence
from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationMissingSourceWarning,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentInput,
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
    TransportEvidence,
    ValuationEvidence,
    document_field_evidence_uses,
)
from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    PartyRoleName,
    combined_aliases,
    group_aliases,
    line_item_aliases,
    is_atr_signal_alias,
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
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.models import (
    Citation,
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
    OriginEvidence,
)

logger = logging.getLogger(__name__)


def _log_origin_label_fragment_rejected(value: str) -> None:
    logger.debug(
        'origin.country_label_fragment_rejected reason=label_fragment value="%s"',
        value.strip(),
    )


class OriginExtractorMixin:
    """Mixin for origin evidence extraction helpers."""

    _HTML_ROW_RE = re.compile(r"(?is)<tr\b[^>]*>(.*?)</tr>")
    _HTML_CELL_RE = re.compile(r"(?is)<t[dh]\b[^>]*>(.*?)</t[dh]>")
    _HTML_TAG_RE = re.compile(r"(?is)<[^>]+>")
    _MARKDOWN_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
    _EU_ONLY_ORIGIN_VALUES = {
        "eu",
        "e u",
        "european union",
    }
    _STATEMENT_ON_ORIGIN_RE = re.compile(r"\bstatement\s+on\s+origin\b", re.IGNORECASE)
    _ORIGIN_DECLARATION_RE = re.compile(r"\borigin\s+declaration\b", re.IGNORECASE)
    _STATEMENT_ON_INVOICE_RE = re.compile(
        r"\bexporter\s+of\s+the\s+products\s+covered\s+by\s+this\s+document\b.*\bdeclares\b",
        re.IGNORECASE,
    )
    _REX_IDENTIFIER_RE = re.compile(
        r"\b(?:REX(?:\s*(?:No|Number))?\s*[:#-]?\s*[A-Z0-9-]{5,}|registered\s+exporter)\b",
        re.IGNORECASE,
    )
    _APPROVED_EXPORTER_RE = re.compile(
        r"\bapproved\s+exporter(?:\s+(?:authori[sz]ation|number|no))?\s*[:#-]?\s*[A-Z0-9/-]*",
        re.IGNORECASE,
    )
    _MX_AUTHORIZATION_RE = re.compile(
        r"(?:customs\s+or\s+competent\s+governmental\s+authorization|authorization)\s+"
        r"No\.?\s*(?P<value>MX/[A-Z0-9./-]+)",
        re.IGNORECASE,
    )

    _COUNTRY_VALUE_LABELS: tuple[str, ...] = (
        "country of origin",
        "country of origin code",
        "declared origin",
        "claimed origin",
        "preferential origin",
        "origin country",
        "origin country code",
        "country code",
        "iso country code",
        "country",
        "origin",
        "ursprung",
        "ursprungsland",
        "mense",
        "menşe",
        "from",
        "pays d'origine",
        "pays d origine",
        "pays origine",
        "origine",
        "държава на произход",
        "страна на произход",
    )

    def _extract_origin_evidence(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        document_type: DocumentType = DocumentType.UNKNOWN,
        language_codes: list[str] | None = None,
    ) -> DocumentOriginEvidence:
        """Extract origin proof, country, supplier, and BOM evidence."""

        evidence = DocumentOriginEvidence()
        applied_language_codes = normalize_language_codes(language_codes or ["en"])
        lines = normalized_text.splitlines()
        origin_country_labels = (
            "country of origin",
            "country of origin code",
            "declared origin",
            "claimed origin",
            "preferential origin",
            "origin country",
            "origin country code",
            "country code",
            "iso country code",
            "pays d'origine",
            "pays d origine",
            "pays origine",
            "origin",
            "ursprung",
            "ursprungsland",
            "mense",
            "menşe",
            "origine",
            "държава на произход",
            "страна на произход",
        )
        for line_index, line in enumerate(lines):
            line_number = line_index + 1
            stripped = line.strip()
            if not stripped:
                continue
            self._append_typed_origin_proofs(
                evidence,
                stripped,
                filename=filename,
                source_type=source_type,
                line_number=line_number,
            )
            if evidence.proof_type is None:
                origin_match = match_any_signal(
                    stripped,
                    group_aliases(applied_language_codes, "proof_of_origin_signals"),
                )
                for proof_type, pattern in self._PROOF_PATTERNS:
                    if pattern.search(stripped):
                        evidence.proof_type = self._make_fact(
                            key="origin.proof_type",
                            value=proof_type,
                            label="Proof of origin",
                            filename=filename,
                            source_type=source_type,
                            line=stripped,
                            line_number=line_number,
                            confidence=reconciler_confidence("origin_proof_type"),
                            material=True,
                            requires_confirmation=True,
                            notes="Proof type detected from OCR text.",
                        )
                        break
                if evidence.proof_type is None and origin_match is not None:
                    proof_alias = (
                        "A.TR"
                        if is_atr_signal_alias(origin_match.alias)
                        else origin_match.alias
                    )
                    evidence.proof_type = self._make_fact(
                        key="origin.proof_type",
                        value=proof_alias,
                        label="Proof of origin",
                        filename=filename,
                        source_type=source_type,
                        line=stripped,
                        line_number=line_number,
                        confidence=reconciler_confidence("origin_proof_alias"),
                        material=True,
                        requires_confirmation=True,
                        notes="Proof type detected from multilingual OCR text.",
                    )

            if evidence.supplier_declaration is None and self._line_has_any_label(
                stripped,
                group_aliases(applied_language_codes, "supplier_declaration_signals"),
            ):
                evidence.supplier_declaration = self._make_fact(
                    key="origin.supplier_declaration",
                    value=stripped[:240],
                    label="Supplier declaration",
                    filename=filename,
                    source_type=source_type,
                    line=stripped,
                    line_number=line_number,
                    confidence=reconciler_confidence("origin_supplier_declaration"),
                    material=True,
                    requires_confirmation=True,
                    notes="Supplier declaration wording found in supporting document.",
                )

            origin_value = self._extract_country_line_value(
                stripped,
                origin_country_labels,
                context_values=self._nearby_country_context_values(
                    stripped,
                    lines=lines,
                    line_index=line_index,
                    labels=origin_country_labels,
                ),
            )
            if origin_value:
                self._record_claimed_origin_candidate(
                    evidence,
                    origin_value,
                    filename=filename,
                    source_type=source_type,
                    line=stripped,
                    line_number=line_number,
                )

            if evidence.dispatch_country is None:
                dispatch_country_labels = (
                    "country of dispatch",
                    "dispatch country",
                    "dispatch from",
                    "shipped from",
                    "exported from",
                    "country of exportation",
                    "export country",
                    "country of export",
                    "ihrac ülkesi",
                    "ihraç ülkesi",
                    "ihrac ulkesi",
                    "държава на изпращане",
                    "страна на изпращане",
                )
                dispatch_value = self._extract_country_line_value(
                    stripped,
                    dispatch_country_labels,
                    context_values=self._nearby_country_context_values(
                        stripped,
                        lines=lines,
                        line_index=line_index,
                        labels=dispatch_country_labels,
                    ),
                )
                if dispatch_value:
                    evidence.dispatch_country = self._make_fact(
                        key="origin.dispatch_country",
                        value=dispatch_value,
                        label="Country of dispatch",
                        filename=filename,
                        source_type=source_type,
                        line=stripped,
                        line_number=line_number,
                        confidence=reconciler_confidence("origin_dispatch_country"),
                        material=True,
                        requires_confirmation=True,
                        notes="Dispatch country found in OCR text.",
                    )

            bom_match = self._BOM_LINE_RE.search(stripped)
            bom_tail = self._label_tail_from_line(
                stripped,
                group_aliases(applied_language_codes, "bom_signals"),
            )
            if bom_match or bom_tail:
                component_text = bom_match.group("text") if bom_match else bom_tail or ""
                component = self._parse_bom_component(component_text, stripped)
                if component:
                    evidence.bom_facts.append(
                        self._make_fact(
                            key="origin.bom_component",
                            value=component,
                            label="BOM component",
                            filename=filename,
                            source_type=source_type,
                            line=stripped,
                            line_number=line_number,
                            confidence=reconciler_confidence("origin_bom_component"),
                            material=True,
                            requires_confirmation=True,
                            notes="BOM or input material line found in OCR text.",
                        )
                    )

        collapsed = re.sub(r"\s+", " ", normalized_text)
        # Product-origin sentences place the country before "origin", or after
        # "produced in". Do not infer origin from an issuer or supplier address.
        for pattern in (
            r"\b(?:products|goods)\b[^.;]{0,180}?\b(?:are|is)\s+of\s+([\w'’\s()-]{2,65}?)\s+(?:preferential\s+)?origin\b",
            r"\b(?:products|goods)\b[^.;]{0,100}?\b(?:produced|manufactured|made)\s+in\s+([\w'’\s()-]{2,65}?)(?=\s+and\s+(?:that|they|the)\b|[.;]|$)",
        ):
            for match in re.finditer(pattern, normalized_text, re.IGNORECASE):
                country = normalize_country_code(" ".join(match.group(1).split()))
                if country:
                    self._record_claimed_origin_candidate(
                        evidence, country, filename=filename, source_type=source_type,
                        line=match.group(0), line_number=normalized_text.count("\n", 0, match.start()) + 1,
                    )
        self._append_typed_origin_proofs(
            evidence,
            collapsed,
            filename=filename,
            source_type=source_type,
            line_number=1,
        )
        if document_type == DocumentType.CERTIFICATE_OF_ORIGIN:
            self._append_origin_proof(
                evidence,
                evidence_type="other",
                value="certificate_of_origin",
                filename=filename,
                source_type=source_type,
                line="Certificate of origin document",
                line_number=1,
                title="Generic certificate of origin",
                notes=(
                    "Generic certificate confirms a country claim only; it is not by itself "
                    "preferential-origin proof."
                ),
            )
        self._sanitize_origin_evidence_for_document_type(
            evidence,
            document_type=document_type,
        )
        return evidence

    def _append_typed_origin_proofs(
        self,
        evidence: DocumentOriginEvidence,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
    ) -> None:
        """Extract proof wording and exporter authorization as separate candidates."""

        matches: list[tuple[str, str, str]] = []
        if self._STATEMENT_ON_ORIGIN_RE.search(line):
            matches.append(("statement_on_origin", "Statement on origin", "Statement on origin wording"))
        if self._ORIGIN_DECLARATION_RE.search(line):
            matches.append(("origin_declaration", "Origin declaration", "Origin declaration wording"))
        if self._STATEMENT_ON_INVOICE_RE.search(line):
            matches.append(("statement_on_origin", "Statement on origin", "Origin statement on invoice"))
        rex_match = self._REX_IDENTIFIER_RE.search(line)
        if rex_match is not None:
            matches.append(("rex", rex_match.group(0), "REX exporter identifier"))
        authorization_match = self._APPROVED_EXPORTER_RE.search(line)
        if authorization_match is not None:
            matches.append(
                ("exporter_authorization", authorization_match.group(0), "Approved-exporter authorization")
            )
        mx_match = self._MX_AUTHORIZATION_RE.search(line)
        if mx_match is not None:
            matches.append(
                (
                    "exporter_authorization",
                    mx_match.group("value"),
                    "Mexican exporter authorization",
                )
            )
        if re.search(r"\bEUR(?:\.|-)\s*1\b", line, re.IGNORECASE):
            matches.append(("eur1", "EUR.1", "EUR.1 movement certificate"))
        if re.search(r"\bEUR[-\s]?MED\b", line, re.IGNORECASE):
            matches.append(("eur_med", "EUR-MED", "EUR-MED movement certificate"))
        if re.search(r"\bForm\s+A\b", line, re.IGNORECASE):
            matches.append(("form_a", "Form A", "Form A proof"))
        for evidence_type, value, title in matches:
            notes = "Extracted origin proof candidate requires reviewer validation."
            if evidence_type in {"rex", "exporter_authorization"}:
                notes = (
                    "Exporter authorization or identifier only; valid declaration wording is also required."
                )
            self._append_origin_proof(
                evidence,
                evidence_type=evidence_type,
                value=value,
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                title=title,
                notes=notes,
            )

    @staticmethod
    def _append_origin_proof(
        evidence: DocumentOriginEvidence,
        *,
        evidence_type: str,
        value: str,
        filename: str,
        source_type: str,
        line: str,
        line_number: int,
        title: str,
        notes: str,
    ) -> None:
        """Append one de-duplicated, provenance-bearing proof candidate."""

        reference = f"{filename} field=origin.proofs line={line_number}"
        key = (evidence_type, value.casefold(), filename)
        if any(
            (
                proof.evidence_type,
                (proof.value or "").casefold(),
                (proof.document_reference or "").split(" field=", 1)[0],
            )
            == key
            for proof in evidence.proofs
        ):
            return
        evidence.proofs.append(
            OriginEvidence(
                evidence_type=evidence_type,
                status="needs_review",
                value=value,
                document_reference=reference,
                citation=Citation(
                    source_type="origin_document_evidence",
                    title=title,
                    citation=reference,
                    excerpt=line[:240],
                    confidence=reconciler_confidence("origin_proof_type"),
                    legal_weight="document_evidence",
                ),
                notes=notes,
            )
        )

    def _sanitize_origin_evidence_for_document_type(
        self,
        evidence: DocumentOriginEvidence,
        *,
        document_type: DocumentType,
    ) -> None:
        """Downgrade origin facts whose source family cannot legally support them."""

        for attr_name in ("claimed_origin", "proof_type", "supplier_declaration"):
            fact = getattr(evidence, attr_name)
            if fact is None:
                continue
            uses = document_field_evidence_uses(
                document_type,
                fact.key,
                value=fact.value,
            )
            # An origin declaration may be printed on a packing list or a
            # technical certificate. Its host document is not itself proof.
            if (
                attr_name == "claimed_origin"
                and any(proof.evidence_type in {"statement_on_origin", "origin_declaration"}
                        for proof in evidence.proofs)
                and document_type in {
                    DocumentType.PACKING_LIST, DocumentType.CERTIFICATE_OF_ANALYSIS,
                    DocumentType.CERTIFICATE_OF_QUALITY, DocumentType.INSPECTION_CERTIFICATE,
                }
            ):
                continue
            if DocumentEvidenceUse.ORIGIN in uses:
                continue
            if (
                attr_name == "proof_type"
                and document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
                and DocumentEvidenceUse.MOVEMENT in uses
            ):
                continue
            evidence.origin_needs_review.append(
                fact.model_copy(
                    update={
                        "key": "origin.origin_needs_review",
                        "label": "Origin evidence needs review",
                        "material": False,
                        "requires_confirmation": True,
                        "notes": (
                            f"{document_type.value} evidence is not valid product-origin proof; "
                            "retained for review only."
                        ),
                    }
                )
            )
            setattr(evidence, attr_name, None)

    def _record_claimed_origin_candidate(
        self,
        evidence: DocumentOriginEvidence,
        origin_value: str,
        *,
        filename: str,
        source_type: str,
        line: str,
        line_number: int,
    ) -> None:
        """Record a claimed-origin candidate without promoting invalid values."""

        normalized_country = self._normalize_claimed_origin_country(origin_value)
        if normalized_country:
            if (
                evidence.claimed_origin is None
                or not self._normalize_claimed_origin_country(str(evidence.claimed_origin.value))
            ):
                notes = "Claimed origin country found in OCR text."
                parenthetical_country = self._eu_parenthetical_country_value(origin_value)
                if parenthetical_country:
                    notes = f"{notes} EU parent; country in parentheses {parenthetical_country}."
                evidence.claimed_origin = self._make_fact(
                    key="origin.claimed_origin",
                    value=origin_value,
                    label="Claimed origin",
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                    confidence=reconciler_confidence("origin_claimed_country"),
                    material=True,
                    requires_confirmation=True,
                    notes=notes,
                )
            return

        if self._is_eu_only_origin_value(origin_value):
            evidence.origin_needs_review.append(
                self._make_fact(
                    key="origin.origin_needs_review",
                    value=origin_value,
                    label="Origin needs review",
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                    confidence=reconciler_confidence("origin_claimed_country"),
                    material=True,
                    requires_confirmation=True,
                    notes="EU-only origin wording is not a product-origin country.",
                )
            )
            return

        evidence.invalid_country_codes.append(
            self._make_fact(
                key="origin.invalid_country_code",
                value=origin_value,
                label="Invalid origin country evidence",
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=reconciler_confidence("origin_claimed_country"),
                material=True,
                requires_confirmation=True,
                notes="Rejected origin value because it is not a supported country code or country name.",
            )
        )

    def _normalize_claimed_origin_country(self, value: str | None) -> str | None:
        """Normalize a claimed-origin value enough to separate valid from invalid."""

        text = re.sub(r"\s+", " ", value or "").strip(" |,.;:-")
        if not text:
            return None
        direct = self._normalize_field_aware_country_value(text, allow_bare_iso_code=True)
        if direct:
            return direct
        for parenthetical in reversed(re.findall(r"\(([^()]+)\)", text)):
            normalized = self._normalize_field_aware_country_value(
                parenthetical,
                allow_bare_iso_code=True,
            )
            if normalized:
                return normalized
        for token in re.split(r"[/,;]", text):
            normalized = self._normalize_field_aware_country_value(
                token.strip(),
                allow_bare_iso_code=True,
            )
            if normalized:
                return normalized
        return None

    def _normalize_field_aware_country_value(
        self,
        value: str | None,
        *,
        allow_bare_iso_code: bool,
    ) -> str | None:
        """Normalize a country value using OCR-fragment-aware ISO-code rules.

        Args:
            value: Candidate country value from an extracted field.
            allow_bare_iso_code: Whether a bare two-letter uppercase ISO code is
                trusted in this field context.

        Returns:
            ISO 3166-1 alpha-2 code, or ``None`` when the candidate is not
            trusted enough to become a country value.

        Raises:
            None.
        """

        text = re.sub(r"\s+", " ", value or "").strip(" |,.;:-")
        if not text:
            return None
        bare_alpha2 = re.fullmatch(r"[A-Za-z]{2}", text)
        if bare_alpha2:
            if not allow_bare_iso_code or text != text.upper():
                return None
            return normalize_country_code(text)
        prefix_match = re.match(r"^([A-Za-z]{2})\s*[-\u2013\u2014:]", text)
        if prefix_match and prefix_match.group(1) != prefix_match.group(1).upper():
            return None
        return normalize_country_code(text)

    def _is_eu_only_origin_value(self, value: str | None) -> bool:
        """Return whether a claimed-origin value identifies only the EU."""

        key = " ".join((value or "").casefold().replace(".", " ").split()).strip(" |,.;:-")
        return key in self._EU_ONLY_ORIGIN_VALUES

    def _eu_parenthetical_country_value(self, value: str | None) -> str | None:
        """Return the parenthetical country when an EU parent value refines it."""

        text = re.sub(r"\s+", " ", value or "").strip(" |,.;:-")
        match = re.fullmatch(r"(?P<parent>.+?)\s*\((?P<country>[^()]+)\)", text)
        if not match:
            return None
        parent = match.group("parent").strip(" |,.;:-")
        country = match.group("country").strip(" |,.;:-")
        if not self._is_eu_only_origin_value(parent):
            return None
        if not self._normalize_field_aware_country_value(country, allow_bare_iso_code=True):
            return None
        return country

    def _extract_country_line_value(
        self,
        line: str,
        labels: Sequence[str],
        *,
        context_values: Sequence[str] = (),
    ) -> str | None:
        """Extract a country-like value following one of the labels."""

        for label in sorted(labels, key=len, reverse=True):
            pattern = re.compile(
                rf"\b{re.escape(label)}\b\s*(?:[:\-]|\s+-\s+)?\s*(?P<value>.*)$",
                re.IGNORECASE,
            )
            match = pattern.search(line)
            if not match:
                continue
            if self._is_origin_document_heading(line, label):
                continue
            country_value = self._country_value_from_text(match.group("value"), labels)
            if country_value:
                return country_value
            for context_value in (
                *self._same_row_country_context_values(line, label),
                *context_values,
            ):
                country_value = self._country_value_from_text(context_value, labels)
                if country_value:
                    return country_value
        return None

    def _is_origin_document_heading(self, line: str, label: str) -> bool:
        """Return whether an ``origin`` match is only a document title."""

        if label.casefold() != "origin":
            return False
        normalized = " ".join(line.casefold().split()).strip(" |,.;:-")
        return normalized in {
            "certificate of origin",
            "proof of origin",
            "statement of origin",
            "declaration of origin",
        }

    def _nearby_country_context_values(
        self,
        line: str,
        *,
        lines: Sequence[str],
        line_index: int,
        labels: Sequence[str],
    ) -> list[str]:
        """Return candidate country values from nearby OCR/table context."""

        context_values = list(self._same_row_country_context_values(line, None))
        context_values.extend(self._country_context_values_from_rows(self._table_rows(line), labels))
        for following_line in lines[line_index + 1 : line_index + 4]:
            stripped = following_line.strip()
            if not stripped:
                continue
            row_values = self._country_context_values_from_rows(self._table_rows(stripped), labels)
            if row_values:
                context_values.extend(row_values)
                break
            if self._line_has_any_label(stripped, labels) and not self._country_value_from_text(stripped, labels):
                continue
            context_values.append(stripped)
            context_values.extend(self._following_table_cells(stripped, 0))
            break
        return context_values

    def _country_context_values_from_rows(
        self,
        rows: Sequence[str],
        labels: Sequence[str],
    ) -> list[str]:
        """Return right-cell and below-row values from parsed table rows."""

        values: list[str] = []
        for row_index, row in enumerate(rows):
            cells = self._table_cells(row)
            if len(cells) < 2:
                continue
            for cell_index, cell in enumerate(cells):
                if not self._line_has_any_label(cell, labels):
                    continue
                values.extend(self._country_value_cells(cells[cell_index + 1 :], labels))
                if row_index + 1 < len(rows):
                    values.extend(self._country_value_cells(self._table_cells(rows[row_index + 1]), labels))
                break
        return values

    def _country_value_cells(
        self,
        cells: Sequence[str],
        labels: Sequence[str],
    ) -> list[str]:
        """Return table cells that can contain country values."""

        values: list[str] = []
        for cell in cells:
            cleaned = cell.strip(" |,.;:-")
            if not cleaned:
                continue
            if self._line_has_any_label(cleaned, labels) and not self._country_value_from_text(cleaned, labels):
                continue
            values.append(cleaned)
        return values

    def _same_row_country_context_values(
        self,
        line: str,
        label: str | None,
    ) -> list[str]:
        """Return table-cell values to the right of an origin label cell."""

        cells = self._table_cells(line)
        if len(cells) < 2:
            return []
        for index, cell in enumerate(cells[:-1]):
            if label is not None:
                if re.search(rf"\b{re.escape(label)}\b", cell, flags=re.IGNORECASE):
                    return self._following_table_cells(line, index + 1)
            elif self._line_has_any_label(cell, self._COUNTRY_VALUE_LABELS):
                return self._following_table_cells(line, index + 1)
        return []

    def _following_table_cells(self, line: str, start_index: int) -> list[str]:
        """Return non-empty cells from a delimited OCR row."""

        return [cell for cell in self._table_cells(line)[start_index:] if cell]

    def _table_cells(self, line: str) -> list[str]:
        """Split an OCR row into likely table cells."""

        text = html.unescape(line.strip())
        html_cells = self._HTML_CELL_RE.findall(text)
        if html_cells:
            return self._clean_table_cells(html_cells)
        if "|" in text:
            return self._clean_table_cells(text.strip().strip("|").split("|"))
        if "\t" in text:
            return self._clean_table_cells(text.split("\t"))
        if re.search(r"\S\s{2,}\S", text):
            return self._clean_table_cells(re.split(r"\s{2,}", text))
        return []

    def _table_rows(self, line: str) -> list[str]:
        """Split an OCR line into HTML table rows when row tags are present."""

        text = html.unescape(line.strip())
        rows = self._HTML_ROW_RE.findall(text)
        return rows or [line]

    def _clean_table_cells(self, cells: Sequence[str]) -> list[str]:
        """Normalize parsed table-cell text."""

        cleaned_cells: list[str] = []
        for cell in cells:
            cleaned = self._HTML_TAG_RE.sub(" ", html.unescape(cell))
            cleaned = re.sub(r"\s+", " ", cleaned).strip(" |,.;:-")
            if not cleaned:
                continue
            if self._MARKDOWN_SEPARATOR_CELL_RE.fullmatch(cleaned):
                continue
            cleaned_cells.append(cleaned)
        return cleaned_cells

    def _country_value_from_text(
        self,
        value: str,
        labels: Sequence[str],
    ) -> str | None:
        """Return a country candidate from text after rejecting label fragments."""

        cleaned = self._strip_repeated_country_labels(value, labels)
        if self._is_country_footnote_fragment(cleaned):
            return None
        if cleaned and self._is_country_label_fragment(cleaned):
            _log_origin_label_fragment_rejected(cleaned)
            return None
        if not cleaned:
            if value.strip():
                _log_origin_label_fragment_rejected(value)
            return None
        cleaned = re.split(
            r"\b(?:invoice|certificate|statement|declaration|hs|cn|taric|date|no\.?)\b",
            cleaned,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        cleaned = cleaned.strip(" |,.;:-")
        if self._is_country_footnote_fragment(cleaned):
            return None
        if cleaned and self._is_country_label_fragment(cleaned):
            _log_origin_label_fragment_rejected(cleaned)
            return None
        if not cleaned:
            return None
        country_value = self._country_candidate_from_cleaned_value(cleaned)
        if not country_value:
            return None
        if self._is_country_label_fragment(country_value):
            _log_origin_label_fragment_rejected(country_value)
            return None
        return country_value

    def _is_country_footnote_fragment(self, value: str | None) -> bool:
        """Return whether a country candidate is only a form footnote marker."""

        return bool(re.fullmatch(r"\(?\d{1,2}\)?", (value or "").strip()))

    def _country_candidate_from_cleaned_value(self, cleaned: str) -> str | None:
        """Return a Unicode-aware whole-field country candidate."""

        text = cleaned.strip(" |,.;:-")
        if not text:
            return None
        if self._normalize_claimed_origin_country(text) or self._is_eu_only_origin_value(text):
            return text
        prefix = self._country_prefix_from_noisy_value(text)
        if prefix:
            return prefix
        if not re.search(r"[,;|]", text):
            return text
        value_match = self._COUNTRY_VALUE_RE.search(text)
        if not value_match:
            return None
        return value_match.group(1).strip(" |,.;:-")

    def _country_prefix_from_noisy_value(self, value: str) -> str | None:
        """Return a leading country token before adjacent OCR box labels."""

        text = re.sub(r"\s+", " ", value or "").strip(" |,.;:-")
        if not text:
            return None
        boundary_prefix = re.split(
            r"\s+(?:\(?\d{1,2}\)?\.?\s+)?(?:"
            r"country\s+of\s+(?:destination|exportation|dispatch|origin)|"
            r"destination\s+country|dispatch\s+country|origin\s+country|"
            r"var[ıi]ş\s+[üu]lkesi|varis\s+ulkesi|"
            r"ihrac\s+[üu]lkesi|ihra[çc]\s+[üu]lkesi|"
            r"страна\s+на|държава\s+на"
            r")\b",
            text,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(" |,.;:-")
        if not boundary_prefix or boundary_prefix == text:
            return None
        candidates = [boundary_prefix]
        words = re.findall(r"[^\s]+", boundary_prefix)
        candidates.extend(" ".join(words[:index]) for index in range(len(words) - 1, 0, -1))
        for candidate in candidates:
            cleaned_candidate = candidate.strip(" |,.;:-")
            if not cleaned_candidate:
                continue
            if (
                self._normalize_field_aware_country_value(
                    cleaned_candidate,
                    allow_bare_iso_code=True,
                )
                or self._is_eu_only_origin_value(cleaned_candidate)
            ):
                return cleaned_candidate
        return None

    def _strip_repeated_country_labels(
        self,
        value: str,
        labels: Sequence[str],
    ) -> str:
        """Remove bilingual label tails before country-value detection."""

        text = re.sub(r"\s+", " ", value).strip(" |,.;:-")
        label_candidates = tuple(dict.fromkeys([*labels, *self._COUNTRY_VALUE_LABELS]))
        for _ in range(4):
            previous = text
            for label in sorted(label_candidates, key=len, reverse=True):
                text = re.sub(
                    rf"^(?:[-:/|]\s*)?{re.escape(label)}\s*[:#-]?\s*",
                    "",
                    text,
                    flags=re.IGNORECASE,
                ).strip(" |,.;:-")
            if text == previous:
                break
        return text

    def _is_country_label_fragment(self, value: str) -> bool:
        """Return whether a candidate value is only an origin label fragment."""

        normalized = " ".join(value.replace("’", "'").casefold().split()).strip(" ,.;:-")
        fragments = {
            "country",
            "origin",
            "country of origin",
            "origin country",
            "country of dispatch",
            "dispatch country",
            "country of exportation",
            "export country",
            "country of destination",
            "destination country",
            "declared origin",
            "claimed origin",
            "preferential origin",
            "ursprung",
            "ursprungsland",
            "pays d",
            "pays d'origine",
            "pays d origine",
            "pays origine",
            "origine",
        }
        return normalized in fragments or any(
            normalized == fragment or normalized.startswith(f"{fragment} ")
            for fragment in fragments
        )

    def _parse_bom_component(
        self,
        component_text: str,
        full_line: str,
    ) -> dict[str, object] | None:
        """Parse a BOM/input line into a lightweight component record."""

        text = re.sub(r"\s+", " ", component_text).strip(" ,.;:-")
        if len(text) < 3:
            return None
        component: dict[str, object] = {"component": self._clean_component_name(text)}
        hs_match = self._HS_CODE_RE.search(full_line) or self._HS_CODE_RE.search(text)
        if hs_match:
            component["hs_code"] = re.sub(r"\D", "", hs_match.group(1))
        country = self._extract_country_line_value(
            full_line,
            ("country", "origin", "origin country", "from"),
        )
        if country:
            component["country"] = country
        value_match = self._CURRENCY_RE.search(full_line)
        if value_match:
            component["value"] = (
                f"{value_match.group('amount')} {self._normalize_currency_token(value_match.group('currency'))}"
            )
        else:
            percent_match = re.search(r"\b\d+(?:[.,]\d+)?\s*%", full_line)
            if percent_match:
                component["value"] = percent_match.group(0)
        return component

    def _clean_component_name(self, text: str) -> str:
        """Remove common HS/country/value tails from a component name."""

        name = self._HS_CODE_RE.sub("", text)
        name = re.sub(
            r"^(?:component|input|material|bom)\s*[:\-]?\s*",
            "",
            name,
            flags=re.IGNORECASE,
        )
        name = re.sub(
            r"\b(?:origin|country|from|value|exw)\b\s*[:\-]?.*$",
            "",
            name,
            flags=re.IGNORECASE,
        )
        name = re.sub(r"\b\d+(?:[.,]\d+)?\s*%.*$", "", name)
        name = self._CURRENCY_RE.sub("", name)
        name = name.strip(" ,.;:-")
        return name or text[:80]
