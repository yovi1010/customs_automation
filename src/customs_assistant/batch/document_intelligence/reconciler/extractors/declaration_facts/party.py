# ruff: noqa
"""Party and country declaration fact extraction helpers."""

from __future__ import annotations

import hashlib
import html
import logging
import re
from customs_assistant.batch.document_intelligence.field_evidence import party_evidence_rejection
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


def party_value_is_placeholder(value: str) -> bool:
    """Return whether a party string is a form caption or empty placeholder."""

    text = " ".join(str(value or "").split()).strip()
    if not text:
        return True
    return bool(party_evidence_rejection(text) or PartyFactExtractorMixin._PARTY_VALUE_REJECT_RE.search(text))


def _log_invalid_country_code_rejected(value: str, *, source: str) -> None:
    logger.info(
        "origin.invalid_country_code_rejected reason=unsupported_untrusted_country_value"
    )
    logger.debug('origin.invalid_country_code_rejected_raw value="%s" source=%s', value, source)


class PartyFactExtractorMixin:
    """Mixin for party and country declaration fact extraction helpers."""

    def _extract_cmr_party_boxes(
        self, bundle: DeclarationFactBundle, text: str, *, filename: str, source_type: str,
    ) -> None:
        """Recover numbered CMR party regions without reading conditions as names."""
        lines = [html.unescape(re.sub(r"<[^>]+>", " ", line)).strip(" |") for line in text.splitlines()]
        labels = (("shipper", r"1[.):]?\s+(?:sender|consignor|g[öo]nderen|absender)\b"),
                  ("consignee", r"2[.):]?\s+(?:consignee?s?|receiver|al[ıi]c[ıi]|alacak|empf[aä]nger)\b"))
        for role, label in labels:
            for index, line in enumerate(lines):
                match = re.match(label, line, re.IGNORECASE)
                if match is None:
                    continue
                suffix = re.sub(r"^\s*\([^)]*\)", "", line[match.end():]).strip(" :|")
                values: list[str] = [suffix] if suffix and not party_evidence_rejection(suffix) else []
                for following in lines[index + 1:index + 7]:
                    if re.match(r"^\d{1,2}[.):]?\s+(?:place|consignee?s?|receiver|sender|documents?|carrier|method|number|absender|empf[aä]nger|g[öo]nderen|alacak|al[ıi]c[ıi]|teslim|ort|lieu)\b", following, re.I):
                        break
                    if not following or "(Name" in following or "(İsim" in following:
                        continue
                    if party_evidence_rejection(following):
                        break
                    values.append(following)
                if not values:
                    continue
                value = " ".join(values)[:220]
                setattr(bundle.parties, role, self._make_declaration_fact(
                    key=f"party.{role}", category=DeclarationFactCategory.PARTY, value=value,
                    label=role.title(), filename=filename, source_type=source_type,
                    line=" ".join([line, *values]), line_number=index + 1,
                    confidence=reconciler_confidence("party_fact"), material=True,
                    requires_confirmation=True, notes="Extracted from numbered CMR party region.",
                ))
                break

    _PARTY_BLOCK_STOP_RE = re.compile(
        r"^(?:bill\s+to\s+party\b|ship\s+to\s+party\b|invoice\b|"
        r"invoice\s+number\b|invoice\s+date\b|commercial\s+invoice\s+no\b|"
        r"date\b|container\b|seal\b|shipper\s+seal\b|terms\b|payment\b|"
        r"original\s+invoice\b|"
        r"place\s+of\s+(?:loading|discharge|delivery|receipt)\b|trax+x?\b|track\b|"
        r"(?:\d+\s+)?ort\s+und\s+tag\b|место\s*/\s*ort\b|"
        r"packing\b|subtotal\b|total\b|net\s+weight\b|gross\s+weight\b|"
        r"commodity\s+description\b|description\s+of\s+goods\b|"
        r"country\s+of\s+goods\s+origin\b|hs\s+code\b|quantity\b|n\s+make\b|"
        r"shipper'?s\s+load\b|load\s*,?\s*stow\b|said\s+to\s+(?:weigh|contain)\b|"
        r"fatura\s+no\b|fatura\s+tarihi\b|ettn\b|s[ıi]ra\s+no\b|"
        r"malzeme\b|mal\s*/\s*hizmet\b|<!--\s*table\b|<table\b)",
        re.IGNORECASE,
    )
    _PARTY_EMBEDDED_STOP_RE = re.compile(
        r"(?:\b(?:commercial\s+invoice\s+no|invoice\s+no|invoice\s+number|"
        r"invoice\s+date|date|packing\s+list\s+no|proforma\s+invoice\s+no|"
        r"pro-forma\s+invoice\s+no|place\s+of\s+(?:loading|discharge|delivery|receipt)|"
        r"terms\s+of\s+sale|"
        r"terms\s+of\s+payment|packing\s*:|total\s+of|net\s+weight|"
        r"gross\s+weight|commodity\s+description|description\s+of\s+goods|"
        r"country\s+of\s+goods\s+origin|hs\s+code|"
        r"shipper\s+seal|seal\s*:|"
        r"uluslararas[ıi]\s+hamule\s+senedi|international\s+consignment\s+note|"
        r"quantity\s*\(|fatura\s+no|fatura\s+tarihi|ettn|"
        r"s[ıi]ra\s+no|malzeme\s*/\s*hizmet|mal\s*/\s*hizmet|toplam)\b|"
        r"\d+\)\s*(?:no\.?|l/?c(?:\s*no)?)\s*&?).*?$",
        re.IGNORECASE,
    )
    _EFATURA_BUYER_STOP_RE = re.compile(
        r"^(?:ettn\b|fatura\s+no\b|fatura\s+tarihi\b|özelleştirme\b|"
        r"ozellestirme\b|senaryo\b|irsaliye\b|sipariş\b|siparis\b|"
        r"s[ıi]ra\s+no\b|malzeme\b|mal\s*/\s*hizmet\b|toplam\b|"
        r"vergiler\b|ödenecek\b|odenecek\b)",
        re.IGNORECASE,
    )
    _PARTY_VALUE_REJECT_RE = re.compile(
        r"^(?:be\s+true\s+and\s+correct\b|total\b|subtotal\b|fca\b|"
        r"(?:consignor|consignee|exporter|importer|receiver|"
        r"exp[ée]diteur|destinataire|ihracat[çc][ıi]|al[ıi]c[ıi])"
        r"(?:\s*[/,;:-]\s*(?:consignor|consignee|exporter|importer|receiver|"
        r"exp[ée]diteur|destinataire|ihracat[çc][ıi]|al[ıi]c[ıi]))*\s*$)|"
        r"^(?:name|country|ad+ress|address)\s*$|"
        r"^\(?\s*(?:name|country|ad+ress|address)"
        r"(?:\s*,\s*(?:name|country|ad+ress|address))+\s*\)?\s*$|"
        r"\b(?:we\s+hereby\s+certify|invoice\s+to\s+be\s+true|"
        r"true\s+and\s+correct|total\s+fca|total\s+price|"
        r"or[iı]jinal\s+original|original\s+original|"
        r"no\s+[a-z]?\s*\d{4,}|"
        r"name\s*,?\s*anschrift\s*,?\s*land|"
        r"name\s*,?\s*add?ress\s*,?\s*country|"
        r"name\s*,?\s*full\s+add?ress\s*,?\s*country|"
        r"isim\s*,?\s*add?ress?\s*,?\s*memleket(?:i)?|"
        r"ad\s*,?\s*a[çc][ıi]k\s+adres\s*,?\s*[üu]lke|"
        r"optional\s*\)?\s*\(?\s*name\s*,?\s*full\s+add?ress\s*,?\s*country|"
        r"(?:наименование|име)\s*,?\s*адрес\s*,?\s*(?:страна|държава)|"
        r"seal\s*:?\s*\d+|"
        r"(?:shipper'?s\s+)?load\s*,?\s*stow|"
        r"['\"]?s\s+load\s*,?\s*stow)\b",
        re.IGNORECASE,
    )
    _CMR_PARTY_ALIASES: dict[PartyRoleName, tuple[str, ...]] = {
        "shipper": ("absender", "отправитель", "sender", "gönderen", "gonderen"),
        "consignee": ("empfänger", "empfaenger", "получател", "receiver", "alacak", "alıcı", "alici"),
        "carrier": ("frachtführer", "frachtfuehrer", "taşıyıcı", "tasiyici"),
    }
    _CMR_PARTY_SECTION_RE = re.compile(
        r"^\s*(?:\d+\s*)?(?:absender|empfänger|empfaenger|отправитель|"
        r"получател|receiver|consignee|sender|carrier|consignor|"
        r"g[öo]nderen|alacak|al[ıi]c[ıi])\b",
        re.IGNORECASE,
    )
    _PARTY_CAPTION_PREFIX_RE = re.compile(
        r"^(?:(?:\d+\s*)?(?:g[öo]nderen|alacak|al[ıi]c[ıi]|absender|"
        r"empfänger|empfaenger|consignee|consignor|sender|shipper|carrier|"
        r"exporter|importer)\s+)?"
        r"\(?\s*(?:name|isim|ad)\s*,?\s*(?:add?ress?e?|anschrift|adres(?:i)?)\s*,?\s*"
        r"(?:country|land|memleket(?:i)?|[üu]lke)\s*\)?\s*",
        re.IGNORECASE,
    )
    _PARTY_AMOUNT_OR_REFERENCE_FRAGMENT_RE = re.compile(
        r"^(?:[A-Z]{1,6}\s*[-/]?\s*)?\d+(?:[.,]\d+)?(?:\s*[A-Z]{1,6})?$",
        re.IGNORECASE,
    )
    _PARTY_VAT_ONLY_RE = re.compile(
        r"^\s*(?:ддс|dds|vat|vkn|eik)\s*\.?\s*(?:no|nr|number|#)?\s*:?\s*[a-z]{0,3}\d{5,}\s*$",
        re.IGNORECASE,
    )
    _PARTY_ADDRESS_HINT_RE = re.compile(
        r"\b(?:ltd|limited|gmbh|inc|llc|corp|company|co\.?|s\.?a\.?|s\.?r\.?l\.?|"
        r"eood|ood|sti|şti|tic|san|ith|ihr|importer|exporter|consignee|shipper|"
        r"street|str\.?|road|rd\.?|avenue|ave\.?|bul\.?|blvd\.?|city|country|"
        r"vat|vkn|bg:|no:|kap[iı]|kapi|cd\.?|mh\.?|istanbul|bulgaria|turkey)\b",
        re.IGNORECASE,
    )
    _CERTIFICATE_INSTRUCTION_CELL_RE = re.compile(
        r"\b(?:"
        r"ülkenin\s+i[çc]\s+hukuk|ulkenin\s+ic\s+hukuk|"
        r"belge\s+t[üu]rk[çc]e\s+dolduruldu|toplulu[ğg]un\s+resmi|"
        r"official\s+languages?|listed\s+in\s+the\s+application|"
        r"certificate\s+must\s+be\s+preceded|horizontal\s+line\s+must\s+be\s+drawn|"
        r"unused\s+spaces|subsequent\s+addition|kolilerin\s+markalari|"
        r"mallarin\s+tanimi|men[şs]e\s+şahadetnamesi|mense\s+sahadetnamesi|"
        r"customs\s+endorsement|g[üu]mr[üu]k\s+vizesi"
        r")\b",
        re.IGNORECASE,
    )
    _FROM_TO_PARTY_RE = re.compile(
        r"^\s*(?P<label>from|to)\s*[:\-]\s*(?P<value>.+)$",
        re.IGNORECASE,
    )
    _FROM_TO_PLACE_PREFIX_RE = re.compile(
        r"^(?:cif|fob|cfr|cip|dap|ddp|exw|fca|via|port of|place of)\b",
        re.IGNORECASE,
    )
    _COMPANY_PARTY_HINT_RE = re.compile(
        r"\b(?:ltd|limited|gmbh|inc|llc|corp|company|co\.?|"
        r"s\.?a\.?|a\.?\s*s\.?|s\.?r\.?l\.?|"
        r"eood|ood|sti|şti|tic|san|ith|ihr|plc)\b",
        re.IGNORECASE,
    )
    _COUNTRY_NAME_HINT_RE = re.compile(
        r"\b(?:bulgaria|turkey|germany|france|italy|spain|romania|greece|"
        r"poland|hungary|austria|china|india|netherlands)\b",
        re.IGNORECASE,
    )
    _LEGAL_SUFFIX_ONLY_RE = re.compile(
        r"^(?:ltd|limited|gmbh|eood|ood|inc|llc|corp|plc|s\.?a\.?|a\.?\s*s\.?)\.?$",
        re.IGNORECASE,
    )
    _HTML_TABLE_RE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.IGNORECASE | re.DOTALL)
    _HTML_TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
    _HTML_CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
    _TWO_COLUMN_SPLIT_RE = re.compile(r"\s{2,}|\s*\|\s*")
    _GOODS_TABLE_HEADER_RE = re.compile(
        r"description of goods|commodity description|unit price|\bquantity\b|\bamount\b",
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

    def _extract_certificate_party_table_facts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
    ) -> None:
        """Extract party boxes from A.TR and certificate-style HTML tables."""

        cells = self._html_table_cells_with_line_numbers(normalized_text)
        if not cells:
            cells = [
                (line.strip(), line_number)
                for line_number, line in enumerate(normalized_text.splitlines(), start=1)
                if line.strip()
            ]
        if not cells:
            return
        role_labels: tuple[tuple[PartyRoleName, str, tuple[str, ...]], ...] = (
            (
                "exporter",
                "Exporter",
                (
                    "exporter",
                    "consignor",
                    "shipper",
                    "ihracatçı",
                    "ihracatci",
                    "expéditeur",
                    "expediteur",
                ),
            ),
            (
                "consignee",
                "Consignee",
                (
                    "consignee",
                    "buyer",
                    "receiver",
                    "alıcı",
                    "alici",
                    "destinataire",
                    "importer",
                ),
            ),
        )
        for role, label, labels in role_labels:
            label_index = self._certificate_party_label_index(cells, labels)
            if label_index is None:
                continue
            candidate = self._certificate_party_value_after_label(cells, label_index, labels)
            if candidate is None:
                continue
            value, line_number = candidate
            setattr(
                bundle.parties,
                role,
                self._make_declaration_fact(
                    key=f"party.{role}",
                    category=DeclarationFactCategory.PARTY,
                    value=value,
                    label=label,
                    filename=filename,
                    source_type=source_type,
                    line=value,
                    line_number=line_number,
                    confidence=min(reconciler_confidence("party_fact"), 0.78),
                    material=role == "exporter",
                    requires_confirmation=True,
                    notes="Extracted from certificate party box layout; review before declaration use.",
                ),
            )

    def _html_table_cells_with_line_numbers(self, normalized_text: str) -> list[tuple[str, int]]:
        """Return cleaned HTML table cells with source line numbers."""

        cells: list[tuple[str, int]] = []
        for line_number, line in enumerate(normalized_text.splitlines(), start=1):
            for match in re.finditer(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", line, flags=re.IGNORECASE | re.DOTALL):
                value = self._clean_table_cell(match.group(1))
                if value:
                    cells.append((value, line_number))
        return cells

    def _certificate_party_label_index(
        self,
        cells: list[tuple[str, int]],
        labels: tuple[str, ...],
    ) -> int | None:
        """Return the cell index for a certificate party label."""

        for index, (cell, _line_number) in enumerate(cells):
            normalized = self._certificate_label_text(cell)
            if any(self._certificate_label_text(label) in normalized for label in labels):
                return index
        return None

    def _certificate_party_value_after_label(
        self,
        cells: list[tuple[str, int]],
        label_index: int,
        current_labels: tuple[str, ...],
    ) -> tuple[str, int] | None:
        """Return the nearest plausible party value after a certificate label cell."""

        next_role_labels = (
            "exporter",
            "consignor",
            "shipper",
            "ihracatçı",
            "ihracatci",
            "consignee",
            "buyer",
            "receiver",
            "alıcı",
            "alici",
            "destinataire",
            "importer",
            "country of origin",
            "country of destination",
            "country of exportation",
            "menşe ülkesi",
            "mense ulkesi",
        )
        for value, line_number in cells[label_index + 1 : label_index + 9]:
            normalized = self._certificate_label_text(value)
            if any(
                label not in current_labels
                and self._certificate_label_text(label) in normalized
                for label in next_role_labels
            ):
                continue
            candidate = self._certificate_party_cell_value(value)
            if candidate:
                return candidate, line_number
        return None

    def _certificate_party_cell_value(self, value: str) -> str | None:
        """Return a certificate-party value or None for labels/boilerplate."""

        normalized = re.sub(r"\s+", " ", value or "").strip()
        if not normalized:
            return None
        if self._certificate_party_cell_is_noise(normalized):
            return None
        if self._PARTY_VALUE_REJECT_RE.search(normalized):
            return None
        if not self._looks_like_certificate_party_address_text(normalized):
            return None
        return normalized

    def _certificate_party_cell_is_noise(self, value: str) -> bool:
        """Return whether a certificate table cell is form text, not a party."""

        normalized = re.sub(r"\s+", " ", value or "").strip().casefold()
        if not normalized:
            return True
        if re.fullmatch(r"(?:no\s*)?[a-z]?\s*\d{4,}", normalized):
            return True
        label_text = self._certificate_label_text(normalized)
        if re.fullmatch(r"(?:orjinal|original)(?:\s+original)*", label_text):
            return True
        noise_markers = (
            "movement certificate",
            "menşe şahadetnamesi",
            "mense sahadetnamesi",
            "country of origin",
            "country of destination",
            "country of exportation",
            "customs endorsement",
            "gümrük vizesi",
            "gumruk vizesi",
            "net weight",
            "gross weight",
            "description of goods",
            "invoice number",
            "certificate",
        )
        if any(marker in normalized for marker in noise_markers):
            return True
        if self._CERTIFICATE_INSTRUCTION_CELL_RE.search(normalized):
            return True
        return not any(character.isalpha() for character in normalized)

    def _looks_like_certificate_party_address_text(self, value: str) -> bool:
        """Return whether a certificate value has real party/address evidence."""

        if self._CERTIFICATE_INSTRUCTION_CELL_RE.search(value):
            return False
        if self._PARTY_ADDRESS_HINT_RE.search(value):
            return True
        return bool(
            re.search(
                r"\b(?:[A-Z]{2}:?\d{6,}|[A-Z][A-Z0-9&.'/-]{2,}\s+(?:LTD|LIMITED|STI|ŞTI|GMBH|EOOD|OOD|A\.?S\.?))\b",
                value,
                flags=re.IGNORECASE,
            )
        )

    @staticmethod
    def _certificate_label_text(value: str) -> str:
        """Return Turkish-tolerant lowercase text for form label matching."""

        return (
            (value or "")
            .casefold()
            .replace("i\u0307", "i")
            .replace("ı", "i")
            .replace("ç", "c")
            .replace("ğ", "g")
            .replace("ö", "o")
            .replace("ş", "s")
            .replace("ü", "u")
        )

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

    def _extract_two_column_party_header_facts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        language_codes: list[str],
        raw_text: str = "",
    ) -> None:
        """Extract seller/buyer from two-column party header tables.

        HTML and wide space-aligned columns are collapsed by OCR normalization,
        so this reads the original OCR text when it is still available.
        """

        layout_text = raw_text or normalized_text
        for left_value, right_value, left_family, right_family, excerpt, line_number in (
            *self._two_column_parties_from_html_tables(layout_text, language_codes),
            *self._two_column_parties_from_aligned_lines(layout_text, language_codes),
        ):
            self._assign_two_column_party_value(
                bundle,
                family=left_family,
                value=left_value,
                filename=filename,
                source_type=source_type,
                excerpt=excerpt,
                line_number=line_number,
                language_codes=language_codes,
            )
            self._assign_two_column_party_value(
                bundle,
                family=right_family,
                value=right_value,
                filename=filename,
                source_type=source_type,
                excerpt=excerpt,
                line_number=line_number,
                language_codes=language_codes,
            )

    def _two_column_parties_from_html_tables(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> list[tuple[str, str, str, str, str, int]]:
        """Return seller/buyer pairs from 2-column HTML party tables."""

        found: list[tuple[str, str, str, str, str, int]] = []
        for table_match in self._HTML_TABLE_RE.finditer(normalized_text):
            rows = self._html_table_rows(table_match.group(1))
            if len(rows) < 2:
                continue
            header = rows[0]
            if len(header) != 2 or self._GOODS_TABLE_HEADER_RE.search(" ".join(header)):
                continue
            left_family = self._party_family_for_header_text(header[0], language_codes)
            right_family = self._party_family_for_header_text(header[1], language_codes)
            if (
                left_family is None
                or right_family is None
                or left_family == right_family
            ):
                continue
            left_parts: list[str] = []
            right_parts: list[str] = []
            for row in rows[1:]:
                if self._GOODS_TABLE_HEADER_RE.search(" ".join(row)):
                    break
                padded = row + [""] * (2 - len(row))
                left_cell, right_cell = padded[0], padded[1]
                if not left_cell and not right_cell:
                    break
                if left_cell:
                    left_parts.append(left_cell)
                if right_cell:
                    right_parts.append(right_cell)
            left_value = " ".join(left_parts).strip()
            right_value = " ".join(right_parts).strip()
            if not left_value or not right_value:
                continue
            line_number = normalized_text[: table_match.start()].count("\n") + 1
            excerpt = f"{header[0]} | {header[1]}"
            found.append(
                (left_value, right_value, left_family, right_family, excerpt, line_number)
            )
        return found

    def _html_table_rows(self, table_html: str) -> list[list[str]]:
        """Return cleaned HTML table rows from a table inner HTML fragment."""

        rows: list[list[str]] = []
        for row_match in self._HTML_TR_RE.finditer(table_html):
            cells = [
                self._clean_table_cell(cell)
                for cell in self._HTML_CELL_RE.findall(row_match.group(1))
            ]
            if any(cells):
                rows.append(cells)
        return rows

    def _two_column_parties_from_aligned_lines(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> list[tuple[str, str, str, str, str, int]]:
        """Return seller/buyer pairs from space- or pipe-aligned party headers."""

        found: list[tuple[str, str, str, str, str, int]] = []
        lines = [line.rstrip() for line in normalized_text.splitlines()]
        index = 0
        while index < len(lines):
            split_header = self._split_two_column_line(lines[index])
            if split_header is None:
                index += 1
                continue
            left_family = self._party_family_for_header_text(split_header[0], language_codes)
            right_family = self._party_family_for_header_text(split_header[1], language_codes)
            if (
                left_family is None
                or right_family is None
                or left_family == right_family
            ):
                index += 1
                continue
            left_parts: list[str] = []
            right_parts: list[str] = []
            cursor = index + 1
            while cursor < len(lines):
                stripped = lines[cursor].strip()
                if not stripped:
                    break
                if self._GOODS_TABLE_HEADER_RE.search(stripped):
                    break
                if self._party_block_should_stop(stripped, language_codes) and (
                    self._split_two_column_line(stripped) is None
                ):
                    break
                split_row = self._split_two_column_line(stripped)
                if split_row is None:
                    break
                left_parts.append(split_row[0])
                right_parts.append(split_row[1])
                cursor += 1
            left_value = " ".join(left_parts).strip()
            right_value = " ".join(right_parts).strip()
            if left_value and right_value:
                found.append(
                    (
                        left_value,
                        right_value,
                        left_family,
                        right_family,
                        lines[index].strip(),
                        index + 1,
                    )
                )
            index = max(cursor, index + 1)
        return found

    def _split_two_column_line(self, line: str) -> tuple[str, str] | None:
        """Split a line into two columns using pipes or wide spacing."""

        stripped = line.strip().strip("|")
        if not stripped or re.fullmatch(r"[:\-| ]+", stripped):
            return None
        parts = [part.strip() for part in self._TWO_COLUMN_SPLIT_RE.split(stripped) if part.strip()]
        if len(parts) != 2:
            return None
        return parts[0], parts[1]

    def _party_family_for_header_text(
        self,
        text: str,
        language_codes: list[str],
    ) -> str | None:
        """Return seller/buyer family for a two-column header cell, if unambiguous."""

        has_seller = self._line_has_any_label(text, self._seller_family_labels(language_codes))
        has_buyer = self._line_has_any_label(text, self._buyer_family_labels(language_codes))
        if has_seller and has_buyer:
            return None
        if has_seller:
            return "seller"
        if has_buyer:
            return "buyer"
        return None

    def _seller_family_labels(self, language_codes: list[str]) -> list[str]:
        """Return labels that identify the consignor/seller column."""

        return [
            *party_aliases(language_codes, "seller"),
            *party_aliases(language_codes, "exporter"),
            *party_aliases(language_codes, "shipper"),
            *self._CMR_PARTY_ALIASES.get("shipper", ()),
        ]

    def _buyer_family_labels(self, language_codes: list[str]) -> list[str]:
        """Return labels that identify the consignee/buyer column."""

        return [
            *party_aliases(language_codes, "buyer"),
            *party_aliases(language_codes, "importer"),
            *party_aliases(language_codes, "consignee"),
            *self._CMR_PARTY_ALIASES.get("consignee", ()),
        ]

    def _line_has_both_party_families(
        self,
        line: str,
        language_codes: list[str],
    ) -> bool:
        """Return whether a line labels both counterparty families."""

        return self._line_has_any_label(
            line, self._seller_family_labels(language_codes)
        ) and self._line_has_any_label(line, self._buyer_family_labels(language_codes))

    def _assign_two_column_party_value(
        self,
        bundle: DeclarationFactBundle,
        *,
        family: str,
        value: str,
        filename: str,
        source_type: str,
        excerpt: str,
        line_number: int,
        language_codes: list[str],
    ) -> None:
        """Set seller or buyer from a two-column party table when empty."""

        cleaned = re.sub(r"\s+", " ", value).strip(" ,.;:-")
        if not cleaned or self._is_party_label_fragment(cleaned, language_codes):
            return
        if self._PARTY_VALUE_REJECT_RE.search(cleaned):
            return
        role: PartyRoleName = "seller" if family == "seller" else "buyer"
        existing = getattr(bundle.parties, role)
        if existing is not None and not self._party_fact_needs_block_value(existing):
            return
        display_label = "Seller" if role == "seller" else "Buyer"
        setattr(
            bundle.parties,
            role,
            self._make_declaration_fact(
                key=f"party.{role}",
                category=DeclarationFactCategory.PARTY,
                value=cleaned[:220],
                label=display_label,
                filename=filename,
                source_type=source_type,
                line=excerpt,
                line_number=line_number,
                confidence=min(reconciler_confidence("party_fact"), 0.8),
                material=True,
                requires_confirmation=True,
                notes="Extracted from a two-column party header; review before declaration use.",
            ),
        )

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
            ("carrier", "Carrier"),
        )
        for index, line in enumerate(lines):
            if not line:
                continue
            if self._line_has_both_party_families(line, language_codes):
                continue
            for attr, display_label in party_labels:
                existing = getattr(bundle.parties, attr)
                if existing is not None and not self._party_fact_needs_block_value(existing):
                    continue
                labels = [
                    *party_aliases(language_codes, attr),
                    *self._CMR_PARTY_ALIASES.get(attr, ()),
                ]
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
        compact = re.sub(r"\s+", " ", str(fact.value or "")).strip(" .,")
        return value in {"", "party", "to party", "bill to party", "ship to party"} or (
            self._is_party_label_fragment(value, ["en"])
        ) or bool(self._PARTY_VALUE_REJECT_RE.search(str(fact.value or ""))) or bool(
            self._PARTY_VAT_ONLY_RE.fullmatch(str(fact.value or "").strip())
        ) or bool(self._LEGAL_SUFFIX_ONLY_RE.fullmatch(compact))

    def _party_fact_needs_counterparty_replacement(self, fact: DeclarationFact | None) -> bool:
        """Return whether an invoice seller/buyer fact should yield to a stronger alias."""

        if fact is None:
            return True
        if self._party_fact_needs_block_value(fact):
            return True
        value = str(fact.value or "").strip()
        if not value:
            return True
        if self._PARTY_VALUE_REJECT_RE.search(value):
            return True
        compact = re.sub(r"\s+", " ", value).strip()
        if (
            self._PARTY_AMOUNT_OR_REFERENCE_FRAGMENT_RE.fullmatch(compact)
            and not self._looks_like_party_address_text(compact)
        ):
            return True
        alnum = [character for character in compact if character.isalnum()]
        digits = [character for character in compact if character.isdigit()]
        if alnum and len(digits) / len(alnum) >= 0.55 and not self._looks_like_party_address_text(compact):
            return True
        return False

    def _looks_like_party_address_text(self, value: str) -> bool:
        """Return whether text has company/address markers expected in party facts."""

        if self._PARTY_ADDRESS_HINT_RE.search(value):
            return True
        words = [token for token in re.split(r"[\s,;/]+", value.strip()) if token]
        return len(words) >= 3 and any(token.isalpha() and len(token) >= 4 for token in words)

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
            if self._CERTIFICATE_INSTRUCTION_CELL_RE.search(stripped):
                if collected:
                    break
                continue
            stripped = self._strip_party_caption_prefix(stripped)
            if not stripped:
                continue
            if self._PARTY_VALUE_REJECT_RE.search(stripped):
                continue
            if self._PARTY_VAT_ONLY_RE.fullmatch(stripped):
                continue
            trimmed, stop_after_line = self._trim_party_line_at_embedded_stop(stripped)
            if trimmed:
                collected.append(trimmed)
            if stop_after_line:
                break
        value = " ".join(collected).strip(" ,.;:-")
        value = self._strip_party_caption_prefix(value)
        return value[:220] if value else None

    def _strip_party_caption_prefix(self, value: str) -> str:
        """Drop CMR/box captions that OCR glued onto a printed party name."""

        cleaned = self._PARTY_CAPTION_PREFIX_RE.sub("", value or "", count=1)
        return cleaned.strip(" ,.;:-()")

    def _party_block_should_stop(
        self,
        line: str,
        language_codes: list[str],
    ) -> bool:
        """Return whether a following line starts a new non-party section."""

        if self._PARTY_BLOCK_STOP_RE.search(line):
            return True
        if self._CMR_PARTY_SECTION_RE.search(line):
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

    def _trim_party_line_at_embedded_stop(self, line: str) -> tuple[str, bool]:
        """Trim trailing invoice/table metadata accidentally joined to an address line."""

        match = self._PARTY_EMBEDDED_STOP_RE.search(line)
        if not match:
            return line, False
        trimmed = line[: match.start()].strip(" ,.;:-")
        return trimmed, True

    def _extract_turkish_efatura_party_facts(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
    ) -> None:
        """Extract seller and buyer blocks from Turkish e-fatura OCR layout."""

        if not self._looks_like_turkish_efatura(normalized_text):
            return
        lines = [line.strip() for line in normalized_text.splitlines() if line.strip()]
        sayin_index = self._efatura_sayin_index(lines)
        if sayin_index is None:
            return
        if bundle.parties.seller is None:
            seller_block = self._efatura_seller_block(lines, sayin_index)
            if seller_block:
                bundle.parties.seller = self._make_party_fact_from_block(
                    role="seller",
                    block=seller_block,
                    filename=filename,
                    source_type=source_type,
                    normalized_text=normalized_text,
                    confidence=min(reconciler_confidence("party_fact"), 0.74),
                    notes="Extracted from Turkish e-fatura seller header block; OCR candidate only.",
                )
        if bundle.parties.buyer is None:
            buyer_block = self._efatura_buyer_block(lines, sayin_index)
            if buyer_block:
                bundle.parties.buyer = self._make_party_fact_from_block(
                    role="buyer",
                    block=buyer_block,
                    filename=filename,
                    source_type=source_type,
                    normalized_text=normalized_text,
                    confidence=min(reconciler_confidence("party_fact"), 0.76),
                    notes="Extracted from Turkish e-fatura SAYIN recipient block; OCR candidate only.",
                )

    def _looks_like_turkish_efatura(self, normalized_text: str) -> bool:
        """Return whether OCR text has Turkish e-fatura layout markers."""

        normalized = self._turkish_ascii_fold(normalized_text)
        return "fatura" in normalized and (
            "e-fatura" in normalized
            or "efatura" in normalized
            or "fatura no" in normalized
            or "malzeme" in normalized
        )

    def _efatura_sayin_index(self, lines: list[str]) -> int | None:
        """Return the line index of the Turkish recipient marker."""

        for index, line in enumerate(lines):
            normalized = self._turkish_ascii_fold(line).strip(" :")
            if normalized == "sayin" or normalized.startswith("sayin "):
                return index
        return None

    def _efatura_seller_block(self, lines: list[str], sayin_index: int) -> list[str]:
        """Return the most plausible e-fatura seller block before SAYIN."""

        blocks: list[list[str]] = []
        current: list[str] = []
        for line in lines[:sayin_index]:
            normalized = self._turkish_ascii_fold(line).strip(" :")
            if normalized in {"e-fatura", "efatura", "fatura"}:
                if current:
                    blocks.append(current)
                    current = []
                continue
            if self._EFATURA_BUYER_STOP_RE.search(line):
                if current:
                    blocks.append(current)
                    current = []
                continue
            current.append(line)
        if current:
            blocks.append(current)
        for block in reversed(blocks):
            if self._looks_like_party_address_block(block):
                return block[:8]
        return []

    def _efatura_buyer_block(self, lines: list[str], sayin_index: int) -> list[str]:
        """Return the e-fatura recipient block after SAYIN."""

        block: list[str] = []
        for line in lines[sayin_index + 1 : sayin_index + 9]:
            if self._EFATURA_BUYER_STOP_RE.search(line):
                break
            if self._PARTY_BLOCK_STOP_RE.search(line):
                break
            trimmed, stop_after_line = self._trim_party_line_at_embedded_stop(line)
            if trimmed:
                block.append(trimmed)
            if stop_after_line:
                break
        return block[:8] if self._looks_like_party_address_block(block) else []

    def _make_party_fact_from_block(
        self,
        *,
        role: str,
        block: list[str],
        filename: str,
        source_type: str,
        normalized_text: str,
        confidence: float,
        notes: str,
    ) -> DeclarationFact:
        """Return a party fact from a normalized address block."""

        return self._make_declaration_fact(
            key=f"party.{role}",
            category=DeclarationFactCategory.PARTY,
            value=self._compact_party_block(block),
            label=self._party_role_label(role),
            filename=filename,
            source_type=source_type,
            line=" ".join(block),
            line_number=self._block_line_number(normalized_text, block),
            confidence=confidence,
            material=role in {"seller", "buyer", "exporter", "importer"},
            requires_confirmation=True,
            notes=notes,
        )

    @staticmethod
    def _turkish_ascii_fold(value: str) -> str:
        """Return case-folded Turkish text with ASCII-compatible key letters."""

        folded = value.casefold()
        return folded.translate(
            str.maketrans(
                {
                    "ı": "i",
                    "ğ": "g",
                    "ü": "u",
                    "ş": "s",
                    "ö": "o",
                    "ç": "c",
                    "İ": "i",
                }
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
        body_blocks = self._invoice_body_address_blocks(normalized_text, language_codes)
        if not header_blocks and not body_blocks:
            return
        seller_block: list[str] | None = None
        if bundle.parties.seller is None:
            if len(header_blocks) >= 2:
                seller_block = header_blocks[0]
            elif len(header_blocks) == 1 and self._looks_like_invoice_document(
                normalized_text,
                language_codes,
            ):
                seller_block = header_blocks[0]
            if seller_block is not None:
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
            buyer_candidates = [*header_blocks, *body_blocks]
            if seller_block is not None and len(buyer_candidates) == 1:
                return
            buyer_block = self._buyer_header_block(buyer_candidates, seller_block)
            if buyer_block != seller_block:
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

    def _sync_invoice_party_aliases(
        self,
        bundle: DeclarationFactBundle,
        normalized_text: str,
        *,
        language_codes: list[str],
    ) -> None:
        """Mirror invoice counterparty roles into seller/buyer when labels differ."""

        alias_context = self._party_alias_sync_context(normalized_text, language_codes)
        if not alias_context:
            return
        if alias_context == "packing document":
            source = bundle.parties.exporter or bundle.parties.shipper
            if source is not None and not self._party_fact_needs_block_value(source):
                bundle.parties.seller = self._copy_party_fact(
                    source,
                    role="seller",
                    notes=(
                        "Mirrored from packing document exporter/shipper because the "
                        "packing-list party role is labelled explicitly."
                    ),
                )
            source = bundle.parties.importer or bundle.parties.consignee
            if source is not None and not self._party_fact_needs_block_value(source):
                bundle.parties.buyer = self._copy_party_fact(
                    source,
                    role="buyer",
                    notes=(
                        "Mirrored from packing document importer/consignee because the "
                        "packing-list party role is labelled explicitly."
                    ),
                )
            return
        if self._party_fact_needs_counterparty_replacement(bundle.parties.seller):
            source = bundle.parties.exporter or bundle.parties.shipper
            if source is not None and not self._party_fact_needs_block_value(source):
                bundle.parties.seller = self._copy_party_fact(
                    source,
                    role="seller",
                    notes=(
                        f"Mirrored from {alias_context} exporter/shipper because no "
                        "explicit seller label was found."
                    ),
                )
        if (
            self._party_fact_needs_counterparty_replacement(bundle.parties.buyer)
            or self._party_fact_is_invoice_footer_identity(bundle.parties.buyer)
        ):
            source = bundle.parties.importer or bundle.parties.consignee
            if source is not None and not self._party_fact_needs_block_value(source):
                bundle.parties.buyer = self._copy_party_fact(
                    source,
                    role="buyer",
                    notes=(
                        f"Mirrored from {alias_context} importer/consignee because no "
                        "explicit buyer label was found."
                    ),
                )

    @staticmethod
    def _party_fact_is_invoice_footer_identity(fact: DeclarationFact | None) -> bool:
        """Return whether an unlabelled footer identity was mistaken for a buyer."""

        if fact is None:
            return False
        evidence = " ".join(
            anchor.excerpt for anchor in fact.anchors if anchor.excerpt
        ).casefold()
        return any(
            marker in evidence
            for marker in (
                "hereby certify this invoice",
                "invoice to be true and correct",
            )
        )

    def _party_alias_sync_context(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> str | None:
        """Return the document context where counterparty labels can be mirrored."""

        if self._looks_like_packing_counterparty_document(normalized_text):
            return "packing document"
        if self._looks_like_invoice_document(normalized_text, language_codes):
            return "invoice"
        return None

    @staticmethod
    def _looks_like_packing_counterparty_document(normalized_text: str) -> bool:
        """Return whether packing text can safely mirror importer/consignee to buyer."""

        lowered = normalized_text.casefold()
        if "packing list" in lowered:
            return True
        return (
            "commodity description" in lowered
            and ("gross weight" in lowered or "net weight" in lowered)
        )

    def _looks_like_invoice_document(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> bool:
        """Return whether text is invoice-like enough for seller/buyer aliases."""

        lowered = normalized_text.casefold()
        return any(alias.casefold() in lowered for alias in group_aliases(language_codes, "invoice_heading"))

    def _copy_party_fact(
        self,
        fact: DeclarationFact,
        *,
        role: str,
        notes: str,
    ) -> DeclarationFact:
        """Return a copy of a party fact under another invoice counterparty role."""

        existing_notes = str(getattr(fact, "notes", "") or "").strip()
        merged_notes = f"{existing_notes} {notes}".strip() if existing_notes else notes
        return fact.model_copy(
            update={
                "key": f"party.{role}",
                "label": self._party_role_label(role),
                "material": True,
                "notes": merged_notes,
            },
            deep=True,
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

    def _invoice_body_address_blocks(
        self,
        normalized_text: str,
        language_codes: list[str],
    ) -> list[list[str]]:
        """Return plausible recipient blocks after an invoice title/header."""

        lines = [line.strip() for line in normalized_text.splitlines()]
        heading_aliases = group_aliases(language_codes, "invoice_heading")
        heading_index = next(
            (
                index
                for index, line in enumerate(lines)
                if line and self._line_has_any_label(line, heading_aliases)
            ),
            None,
        )
        if heading_index is None:
            return []

        blocks: list[list[str]] = []
        current: list[str] = []
        for line in lines[heading_index + 1 : heading_index + 14]:
            if not line or line.startswith("#"):
                if current:
                    blocks.append(current)
                    current = []
                continue
            if self._invoice_body_party_metadata_line(line):
                if current:
                    blocks.append(current)
                    current = []
                continue
            if self._invoice_body_party_stop_line(line):
                if current:
                    blocks.append(current)
                break
            trimmed, stop_after_line = self._trim_party_line_at_embedded_stop(line)
            if trimmed:
                current.append(trimmed)
            if stop_after_line:
                blocks.append(current)
                break
        else:
            if current:
                blocks.append(current)

        return [block for block in blocks if self._looks_like_party_address_block(block)]

    @staticmethod
    def _invoice_body_party_metadata_line(line: str) -> bool:
        """Return whether a line is invoice header metadata, not a party."""

        normalized = line.casefold().strip(" ,.;:#№-")
        if normalized in {"date", "datum", "tarih", "tarihi", "nr", "no", "number"}:
            return True
        date_parse = parse_trade_document_date(line)
        if date_parse.status in {
            TradeDocumentDateStatus.PARSED,
            TradeDocumentDateStatus.AMBIGUOUS,
        } and len(line.split()) <= 4:
            return True
        return bool(
            re.fullmatch(r"[A-Z0-9][A-Z0-9./-]{3,}", line.strip(), re.IGNORECASE)
            and any(char.isdigit() for char in line)
        )

    def _invoice_body_party_stop_line(self, line: str) -> bool:
        """Return whether invoice body parsing has reached non-party content."""

        lowered = line.casefold().strip()
        if self._PARTY_BLOCK_STOP_RE.search(line):
            return True
        if re.search(r"\bdescription\b", lowered) and re.search(
            r"\b(?:unit|quantity|qty|unit\s+price|total)\b",
            lowered,
        ):
            return True
        return bool(
            re.match(
                r"^(?:payment|shipment|delivery|terms|subtotal|total|bank|only\s+)",
                lowered,
            )
        )

    def _looks_like_party_address_block(self, block: list[str]) -> bool:
        """Return whether a header block looks like a company/address block."""

        if not 2 <= len(block) <= 8:
            return False
        text = " ".join(block).casefold()
        if not any(char.isdigit() for char in text):
            return False
        company_markers = (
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
        has_country_or_address_marker = any(marker in text for marker in country_or_address_markers)
        if re.search(r"\b(?:kg|kgs|gross|net\s+weight|commodity\s+description)\b", text) and (
            not has_country_or_address_marker
        ):
            return False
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

        self._extract_addressed_from_to_party_facts(
            bundle,
            line,
            filename=filename,
            source_type=source_type,
            line_number=line_number,
            language_codes=language_codes,
        )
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
            # Role words inside contractual prose are not field labels. Keep
            # labelled cells/numbered form entries eligible without depending on
            # any supplier name or a particular conditions sentence.
            label_line = " ".join(re.sub(r"<[^>]+>", "|", line).split())
            if not any(re.search(
                rf"(?:^|[|;:]|\b\d{{1,2}}[.)]?\s+)[\s|]*{re.escape(label)}\b",
                label_line, re.IGNORECASE,
            ) for label in labels):
                continue
            value = self._extract_label_value(line, labels)
            if not value:
                continue
            if party_evidence_rejection(value):
                continue
            value = self._strip_party_caption_prefix(value)
            if not value:
                continue
            if self._is_party_label_fragment(value, language_codes):
                continue
            if self._PARTY_VALUE_REJECT_RE.search(value):
                continue
            if self._PARTY_VAT_ONLY_RE.fullmatch(value):
                continue
            if self._CERTIFICATE_INSTRUCTION_CELL_RE.search(value):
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

    def _extract_addressed_from_to_party_facts(
        self,
        bundle: DeclarationFactBundle,
        line: str,
        *,
        filename: str,
        source_type: str,
        line_number: int,
        language_codes: list[str],
    ) -> None:
        """Extract seller/buyer from invoice FROM:/TO: address lines."""

        match = self._FROM_TO_PARTY_RE.match(line)
        if match is None:
            return
        role: PartyRoleName = "seller" if match.group("label").casefold() == "from" else "buyer"
        value = re.sub(r"\s+", " ", match.group("value")).strip(" ,.;:-")
        value = self._strip_party_caption_prefix(value)
        if not self._from_to_party_value_is_usable(value, language_codes):
            return
        existing = getattr(bundle.parties, role)
        if existing is not None and not self._party_fact_needs_block_value(existing):
            return
        display_label = "Seller" if role == "seller" else "Buyer"
        setattr(
            bundle.parties,
            role,
            self._make_declaration_fact(
                key=f"party.{role}",
                category=DeclarationFactCategory.PARTY,
                value=value,
                label=display_label,
                filename=filename,
                source_type=source_type,
                line=line,
                line_number=line_number,
                confidence=min(reconciler_confidence("party_fact"), 0.78),
                material=True,
                requires_confirmation=True,
                notes="Extracted from a FROM:/TO: address line; review before declaration use.",
            ),
        )

    def _from_to_party_value_is_usable(
        self,
        value: str,
        language_codes: list[str],
    ) -> bool:
        """Return whether a FROM:/TO: tail looks like a company, not a place."""

        if not value:
            return False
        if self._is_party_label_fragment(value, language_codes):
            return False
        if self._PARTY_VALUE_REJECT_RE.search(value):
            return False
        if self._PARTY_VAT_ONLY_RE.fullmatch(value):
            return False
        if self._LEGAL_SUFFIX_ONLY_RE.fullmatch(value.strip(" .,")):
            return False
        if self._FROM_TO_PLACE_PREFIX_RE.search(value):
            return False
        if self._CERTIFICATE_INSTRUCTION_CELL_RE.search(value):
            return False
        words = [token for token in re.split(r"[\s,;/]+", value) if token]
        if len(words) < 2:
            return False
        has_company_hint = bool(self._COMPANY_PARTY_HINT_RE.search(value))
        if self._COUNTRY_NAME_HINT_RE.search(value) and not has_company_hint:
            return False
        return has_company_hint or self._looks_like_party_address_text(value)

    def _is_party_label_fragment(
        self,
        value: str,
        language_codes: list[str],
    ) -> bool:
        """Return whether an extracted value is only another party label."""

        normalized = re.sub(r"^[\\/\-|:;,.\s()]+|[\\/\-|:;,.\s()]+$", "", value or "").casefold()
        normalized = re.sub(r"\s+", " ", normalized)
        if not normalized:
            return True
        if self._PARTY_VALUE_REJECT_RE.search(normalized):
            return True
        labels: set[str] = set()
        for role in ("seller", "buyer", "exporter", "importer", "consignee", "shipper", "carrier"):
            labels.update(alias.casefold() for alias in party_aliases(language_codes, role))
        if normalized in labels:
            return True
        tokens = [token for token in re.split(r"[\s/&+,;-]+", normalized) if token]
        return bool(tokens) and len(tokens) <= 3 and all(token in labels for token in tokens)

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
