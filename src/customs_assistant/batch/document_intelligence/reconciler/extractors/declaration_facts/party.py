# ruff: noqa
"""Party and country declaration fact extraction helpers."""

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
    DocumentInput,
    DocumentLink,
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
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)

logger = logging.getLogger(__name__)


def _log_invalid_country_code_rejected(value: str, *, source: str) -> None:
    logger.info(
        "origin.invalid_country_code_rejected reason=unsupported_untrusted_country_value"
    )
    logger.debug('origin.invalid_country_code_rejected_raw value="%s" source=%s', value, source)


class PartyFactExtractorMixin:
    """Mixin for party and country declaration fact extraction helpers."""

    _PARTY_BLOCK_STOP_RE = re.compile(
        r"^(?:bill\s+to\s+party\b|ship\s+to\s+party\b|invoice\b|"
        r"invoice\s+number\b|invoice\s+date\b|container\b|terms\b|"
        r"payment\b|original\s+invoice\b|subtotal\b|total\b|n\s+make\b|"
        r"<!--\s*table\b|<table\b)",
        re.IGNORECASE,
    )

    def _extract_bulgarian_customs_party_table_facts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
    ) -> None:
        """Extract SAD/AIS trader rows from Bulgarian customs declarations."""

        for row in self._bulgarian_customs_party_rows(normalized_text):
            role = self._bulgarian_customs_party_role(row["role"])
            existing = getattr(bundle.parties, role) if role is not None else None
            if role is None or self._has_structured_customs_party(existing):
                continue
            name = row["name"].strip()
            if not name:
                continue
            value = self._bulgarian_customs_party_value(
                role=role,
                name=name,
                address=row["address"],
                identifier=row["identifier"],
                contact=row["contact"],
            )
            setattr(
                bundle.parties,
                role,
                self._make_declaration_fact(
                    key=f"party.{role}",
                    category=DeclarationFactCategory.PARTY,
                    value=value,
                    label=self._party_role_label(role),
                    filename=filename,
                    source_type=source_type,
                    line=row["excerpt"],
                    line_number=row["line_number"],
                    confidence=reconciler_confidence("party_fact"),
                    material=role in {"exporter", "importer", "declarant", "representative"},
                    requires_confirmation=True,
                    notes="Extracted from Bulgarian customs declaration trader table; OCR candidate only.",
                ),
            )

    @staticmethod
    def _has_structured_customs_party(fact: DeclarationFact | None) -> bool:
        """Return whether an existing fact is already a structured party row."""

        return isinstance(getattr(fact, "value", None), dict)

    def _bulgarian_customs_party_rows(self, normalized_text: str) -> list[dict[str, object]]:
        """Return normalized party rows from HTML or Markdown tables."""

        rows: list[dict[str, object]] = []
        for match in re.finditer(r"<tr\b[^>]*>(?P<row>.*?)</tr>", normalized_text, re.IGNORECASE | re.DOTALL):
            cells = [
                self._clean_table_cell(cell)
                for cell in re.findall(
                    r"<t[dh]\b[^>]*>(.*?)</t[dh]>",
                    match.group("row"),
                    re.IGNORECASE | re.DOTALL,
                )
            ]
            maybe_row = self._bulgarian_customs_party_row_from_cells(
                cells,
                line_number=normalized_text[: match.start()].count("\n") + 1,
                excerpt=" ".join(cells),
            )
            if maybe_row is not None:
                rows.append(maybe_row)

        markdown_lines = normalized_text.splitlines()
        for line_index, line in enumerate(markdown_lines, 1):
            plain_row = self._bulgarian_customs_party_row_from_plain_line(line, line_index)
            if plain_row is not None:
                rows.append(plain_row)
                continue
            if "|" not in line:
                continue
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            maybe_row = self._bulgarian_customs_party_row_from_cells(
                cells,
                line_number=line_index,
                excerpt=line.strip(),
            )
            if maybe_row is not None:
                rows.append(maybe_row)
        return rows

    def _bulgarian_customs_party_row_from_cells(
        self,
        cells: list[str],
        *,
        line_number: int,
        excerpt: str,
    ) -> dict[str, object] | None:
        """Return a normalized Bulgarian trader row from table cells."""

        if len(cells) < 4:
            return None
        if self._bulgarian_customs_party_role(cells[0]) is None:
            return None
        return {
            "role": cells[0],
            "name": cells[1],
            "address": cells[2],
            "identifier": cells[3],
            "contact": cells[4] if len(cells) > 4 else "",
            "line_number": line_number,
            "excerpt": excerpt,
        }

    def _bulgarian_customs_party_row_from_plain_line(
        self,
        line: str,
        line_number: int,
    ) -> dict[str, object] | None:
        """Return a party row from normalized text after HTML stripping."""

        stripped = re.sub(r"\s+", " ", line or "").strip()
        if not stripped:
            return None
        role_match = re.match(
            r"^(?P<role>13\s+06\s+Представител|13\s+01\s+Износител|"
            r"13\s+05\s+Декларатор|Вносител)\b\s*(?P<rest>.+)$",
            stripped,
            re.IGNORECASE,
        )
        if not role_match:
            return None
        rest = role_match.group("rest").strip()
        address_match = re.search(r"\b[A-Z]{2}\s*,", rest)
        if address_match is None:
            return None
        name = rest[: address_match.start()].strip(" ,;:-")
        address_and_identifier = rest[address_match.start() :].strip()
        identifier_match = re.search(r"\b(?P<identifier>[A-Z]{2,3}[A-Z0-9]{6,})\b", address_and_identifier)
        identifier = ""
        contact = ""
        address = address_and_identifier
        if identifier_match is not None:
            identifier = identifier_match.group("identifier")
            address = address_and_identifier[: identifier_match.start()].strip(" ,;:-")
            contact = address_and_identifier[identifier_match.end() :].strip(" ,;:-")
        return {
            "role": role_match.group("role"),
            "name": name,
            "address": address,
            "identifier": identifier,
            "contact": contact,
            "line_number": line_number,
            "excerpt": stripped,
        }

    @staticmethod
    def _clean_table_cell(value: str) -> str:
        """Return table-cell text without HTML tags."""

        text = re.sub(r"<[^>]+>", " ", value)
        text = html.unescape(text)
        return re.sub(r"\s+", " ", text).strip(" |")

    @staticmethod
    def _bulgarian_customs_party_role(value: str) -> str | None:
        """Map Bulgarian customs party role labels to declaration roles."""

        normalized = re.sub(r"\s+", " ", value or "").strip().casefold()
        if "13 06" in normalized or "представител" in normalized:
            return "representative"
        if "13 01" in normalized or "износител" in normalized:
            return "exporter"
        if "13 05" in normalized or "декларатор" in normalized:
            return "declarant"
        if "вносител" in normalized:
            return "importer"
        return None

    def _bulgarian_customs_party_value(
        self,
        *,
        role: str,
        name: str,
        address: str,
        identifier: str,
        contact: str,
    ) -> dict[str, object]:
        """Return structured party candidate values."""

        raw_identifier = re.sub(r"\s+", "", identifier or "").strip()
        country = self._party_country_from_address(address)
        return {
            "role": role,
            "name": name,
            "address": address.strip() or None,
            "country": country,
            "identifier": raw_identifier or None,
            "raw_identifier": identifier.strip() or None,
            "contact": contact.strip() or None,
            "confirmed": False,
        }

    @staticmethod
    def _party_country_from_address(address: str) -> str | None:
        """Return a leading ISO country code from an address, if present."""

        if not address:
            return None
        lowered = address.casefold()
        if "държава" in lowered or "country" in lowered:
            return None
        match = re.match(r"\s*([A-Z]{2})\b", address.strip(), re.IGNORECASE)
        if not match:
            return None
        return normalize_country_code(match.group(1))

    @staticmethod
    def _party_role_label(role: str) -> str:
        """Return reviewer-facing party role label."""

        return role.replace("_", " ").title()

    def _extract_multiline_party_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_codes: list[str],
    ) -> None:
        """Extract party facts where OCR placed the label and value on separate lines."""

        lines = [line.strip() for line in normalized_text.splitlines()]
        party_labels: tuple[tuple[PartyRoleName, str], ...] = (
            ("seller", "Seller"),
            ("buyer", "Buyer"),
            ("exporter", "Exporter"),
            ("importer", "Importer"),
            ("consignee", "Consignee"),
            ("shipper", "Shipper"),
        )
        for index, line in enumerate(lines):
            if not line:
                continue
            for attr, display_label in party_labels:
                existing = getattr(bundle.parties, attr)
                if existing is not None and not self._party_fact_needs_block_value(existing):
                    continue
                labels = party_aliases(language_codes, attr)
                if not self._line_has_any_label(line, labels):
                    continue
                value = self._party_block_value(lines, index, language_codes)
                if not value:
                    continue
                setattr(
                    bundle.parties,
                    attr,
                    self._make_declaration_fact(
                        key=f"party.{attr}",
                        category=DeclarationFactCategory.PARTY,
                        value=value,
                        label=display_label,
                        filename=filename,
                        source_type=source_type,
                        line=" ".join([line, value]).strip(),
                        line_number=index + 1,
                        confidence=reconciler_confidence("party_fact"),
                        material=attr in {"seller", "buyer", "exporter", "importer"},
                        requires_confirmation=True,
                    ),
                )

    def _party_fact_needs_block_value(self, fact: DeclarationFact) -> bool:
        """Return whether a party fact is only a section-word artifact."""

        value = str(fact.value or "").strip().casefold()
        return value in {"", "party", "to party", "bill to party", "ship to party"}

    def _party_block_value(
        self,
        lines: list[str],
        label_index: int,
        language_codes: list[str],
    ) -> str | None:
        """Collect the value lines below a party section label."""

        collected: list[str] = []
        for next_line in lines[label_index + 1 : label_index + 7]:
            stripped = next_line.strip()
            if not stripped:
                if collected:
                    break
                continue
            if self._party_block_should_stop(stripped, language_codes):
                break
            collected.append(stripped)
        value = " ".join(collected).strip(" ,.;:-")
        return value[:220] if value else None

    def _party_block_should_stop(
        self,
        line: str,
        language_codes: list[str],
    ) -> bool:
        """Return whether a following line starts a new non-party section."""

        if self._PARTY_BLOCK_STOP_RE.search(line):
            return True
        return any(
            self._line_has_any_label(line, party_aliases(language_codes, role))
            for role in (
                "seller",
                "buyer",
                "exporter",
                "importer",
                "consignee",
                "shipper",
                "carrier",
            )
        )

    def _extract_unlabelled_header_party_facts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_codes: list[str],
    ) -> None:
        """Extract sender/recipient blocks from invoices without party labels."""

        if bundle.parties.seller is not None and bundle.parties.buyer is not None:
            return
        header_blocks = self._header_address_blocks(normalized_text, language_codes)
        if not header_blocks:
            return
        seller_block: list[str] | None = None
        if bundle.parties.seller is None and len(header_blocks) >= 2:
            seller_block = header_blocks[0]
            bundle.parties.seller = self._make_declaration_fact(
                key="party.seller",
                category=DeclarationFactCategory.PARTY,
                value=self._compact_party_block(seller_block),
                label="Seller",
                filename=filename,
                source_type=source_type,
                line=" ".join(seller_block),
                line_number=self._block_line_number(normalized_text, seller_block),
                confidence=min(reconciler_confidence("party_fact"), 0.68),
                material=True,
                requires_confirmation=True,
            )
        if bundle.parties.buyer is None:
            buyer_block = self._buyer_header_block(header_blocks, seller_block)
            bundle.parties.buyer = self._make_declaration_fact(
                key="party.buyer",
                category=DeclarationFactCategory.PARTY,
                value=self._compact_party_block(buyer_block),
                label="Buyer",
                filename=filename,
                source_type=source_type,
                line=" ".join(buyer_block),
                line_number=self._block_line_number(normalized_text, buyer_block),
                confidence=min(reconciler_confidence("party_fact"), 0.68),
                material=True,
                requires_confirmation=True,
            )

    def _buyer_header_block(
        self,
        header_blocks: list[list[str]],
        seller_block: list[str] | None,
    ) -> list[str]:
        """Return the most plausible recipient block before the invoice heading."""

        if seller_block is None:
            return header_blocks[-1]
        seller_token = self._first_party_token(seller_block)
        for block in reversed(header_blocks):
            if block == seller_block:
                continue
            if seller_token and self._first_party_token(block) == seller_token:
                continue
            return block
        return header_blocks[-1]

    def _header_address_blocks(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> list[list[str]]:
        """Return plausible address blocks before the invoice heading."""

        lines = [line.strip() for line in normalized_text.splitlines()]
        heading_index = len(lines)
        heading_aliases = group_aliases(language_codes, "invoice_heading")
        for index, line in enumerate(lines):
            if self._line_has_any_label(line, heading_aliases):
                heading_index = index
                break
        blocks: list[list[str]] = []
        current: list[str] = []
        for line in lines[:heading_index]:
            if not line or line.startswith("#"):
                if current:
                    blocks.append(current)
                    current = []
                continue
            current.append(line)
        if current:
            blocks.append(current)
        return [block for block in blocks if self._looks_like_party_address_block(block)]

    def _looks_like_party_address_block(self, block: list[str]) -> bool:
        """Return whether a header block looks like a company/address block."""

        if not 2 <= len(block) <= 8:
            return False
        text = " ".join(block).casefold()
        if not any(char.isdigit() for char in text):
            return False
        company_markers = (
            "kg",
            "gmbh",
            "inc",
            "ltd",
            "llc",
            "ood",
            "eood",
            "ооd",
            "еоод",
            "фирма",
        )
        country_or_address_markers = (
            "deutschland",
            "austria",
            "bulgaria",
            "българия",
            "strasse",
            "straße",
            "street",
            "ул.",
            "address",
            "адрес",
        )
        return any(marker in text for marker in company_markers) or any(
            marker in text for marker in country_or_address_markers
        )

    @staticmethod
    def _compact_party_block(block: list[str]) -> str:
        """Return a compact party value from OCR address lines."""

        return " ".join(" ".join(block).split())[:220]

    @staticmethod
    def _first_party_token(block: list[str]) -> str:
        """Return a coarse company-name token for repeated letterhead detection."""

        text = " ".join(block).strip()
        match = re.search(r"[A-Za-zА-Яа-я]{3,}", text)
        return match.group(0).casefold() if match else ""

    @staticmethod
    def _block_line_number(normalized_text: str, block: list[str]) -> int:
        """Return the first line number of a block."""

        first = block[0] if block else ""
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            if line.strip() == first:
                return line_number
        return 1

    def _extract_party_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
    ) -> None:
        """Extract party facts from labelled lines."""

        party_labels: tuple[tuple[PartyRoleName, str], ...] = (
            ("seller", "Seller"),
            ("buyer", "Buyer"),
            ("exporter", "Exporter"),
            ("importer", "Importer"),
            ("consignee", "Consignee"),
            ("shipper", "Shipper"),
            ("carrier", "Carrier"),
        )
        for attr, display_label in party_labels:
            if getattr(bundle.parties, attr) is not None:
                continue
            labels = party_aliases(language_codes, attr)
            value = self._extract_label_value(line, labels)
            if not value:
                continue
            setattr(
                bundle.parties,
                attr,
                self._make_declaration_fact(
                    key=f"party.{attr}",
                    category=DeclarationFactCategory.PARTY,
                    value=value,
                    label=display_label,
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                    confidence=reconciler_confidence("party_fact"),
                    material=attr in {"seller", "buyer", "exporter", "importer"},
                    requires_confirmation=True,
                ),
            )

    def _extract_country_declaration_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
        context_values: Sequence[str] = (),
    ) -> None:
        """Extract country facts from labelled lines."""

        country_labels: tuple[tuple[str, tuple[str, ...], str], ...] = (
            (
                "origin_country",
                (
                    "country of origin",
                    "country of origin code",
                    "declared origin",
                    "claimed origin",
                    "preferential origin",
                    "origin country",
                    "origin country code",
                    "country code",
                    "iso country code",
                    "origin",
                    "ursprung",
                    "ursprungsland",
                    "mense",
                    "menşe",
                    "pays d'origine",
                    "pays d origine",
                    "pays origine",
                    "origine",
                    "държава на произход",
                    "страна на произход",
                ),
                "Origin country",
            ),
            (
                "dispatch_country",
                (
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
                ),
                "Dispatch country",
            ),
            (
                "destination_country",
                (
                    "destination country",
                    "country of destination",
                    "destination",
                    "ship to country",
                    "varış ülkesi",
                    "varis ulkesi",
                    "държава на местоназначение",
                    "дестинация",
                ),
                "Destination country",
            ),
            ("seller_country", ("seller country",), "Seller country"),
            ("buyer_country", ("buyer country",), "Buyer country"),
        )
        for attr, labels, display_label in country_labels:
            if getattr(bundle.countries, attr) is not None:
                continue
            value = self._extract_country_line_value(
                line,
                labels,
                context_values=context_values,
            )
            if not value:
                continue
            if not self._is_valid_country_declaration_value(value):
                _log_invalid_country_code_rejected(value, source=filename)
                continue
            notes = ""
            if attr == "origin_country":
                parenthetical_country = self._eu_parenthetical_country_value(value)
                if parenthetical_country:
                    notes = f"EU parent; country in parentheses {parenthetical_country}."
            setattr(
                bundle.countries,
                attr,
                self._make_declaration_fact(
                    key=f"country.{attr}",
                    category=DeclarationFactCategory.COUNTRY,
                    value=value,
                    label=display_label,
                    filename=filename,
                    source_type=source_type,
                    line=line,
                    line_number=line_number,
                    confidence=reconciler_confidence("country_fact"),
                    material=attr in {"origin_country", "dispatch_country"},
                    requires_confirmation=True,
                    notes=notes,
                ),
            )

    def _is_valid_country_declaration_value(self, value: str | None) -> bool:
        """Return whether a country declaration value resolves to a country."""

        text = re.sub(r"\s+", " ", value or "").strip(" |,.;:-")
        if not text:
            return False
        if self._normalize_field_aware_country_value(text, allow_bare_iso_code=True):
            return True
        for parenthetical in reversed(re.findall(r"\(([^()]+)\)", text)):
            if self._normalize_field_aware_country_value(
                parenthetical,
                allow_bare_iso_code=True,
            ):
                return True
        for token in re.split(r"[/,;]", text):
            if self._normalize_field_aware_country_value(
                token.strip(),
                allow_bare_iso_code=True,
            ):
                return True
        return False
