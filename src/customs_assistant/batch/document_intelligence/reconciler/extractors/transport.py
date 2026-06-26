# ruff: noqa
"""Transport evidence extraction helpers."""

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
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)

logger = logging.getLogger(__name__)


class TransportExtractorMixin:
    """Mixin for transport evidence extraction helpers."""

    def _extract_transport_evidence(
        self,
        normalized_text: str,
        *,
        filename: str,
        source_type: str,
        freight_facts: list[EvidenceFact],
        language_codes: list[str] | None = None,
    ) -> TransportEvidence:
        """Extract route and direct-transport evidence from OCR text."""

        evidence = TransportEvidence(freight_amounts=list(freight_facts))
        applied_language_codes = normalize_language_codes(language_codes or ["en"])
        pending_cmr_route_direction: str | None = None
        pending_cmr_route_city: str | None = None
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            stripped = line.strip()
            if not stripped:
                continue
            cmr_route_hint = self._cmr_route_direction_hint(stripped)
            if cmr_route_hint is not None:
                pending_cmr_route_direction = cmr_route_hint
                pending_cmr_route_city = None
            cmr_place = self._cmr_route_place_value(stripped)
            if pending_cmr_route_direction is not None and cmr_place:
                pending_cmr_route_city = cmr_place
            cmr_country = self._cmr_route_country_value(stripped)
            if pending_cmr_route_direction is not None and (cmr_place or cmr_country):
                route_value = self._cmr_route_value(
                    city=cmr_place or pending_cmr_route_city,
                    country=cmr_country,
                )
                if route_value:
                    if (
                        pending_cmr_route_direction == "from"
                        and evidence.route_from is None
                    ):
                        evidence.route_from = self._make_fact(
                            key="transport.route_from",
                            value=route_value,
                            label="Route from",
                            filename=filename,
                            source_type=source_type,
                            line=stripped,
                            line_number=line_number,
                            confidence=reconciler_confidence("transport_route"),
                            material=False,
                            notes="CMR loading place found in OCR text.",
                        )
                    elif (
                        pending_cmr_route_direction == "from"
                        and evidence.route_from is not None
                        and cmr_country
                        and pending_cmr_route_city
                        and str(evidence.route_from.value).upper() == pending_cmr_route_city
                    ):
                        evidence.route_from.value = route_value
                    elif (
                        pending_cmr_route_direction == "to"
                        and evidence.route_to is None
                    ):
                        evidence.route_to = self._make_fact(
                            key="transport.route_to",
                            value=route_value,
                            label="Route to",
                            filename=filename,
                            source_type=source_type,
                            line=stripped,
                            line_number=line_number,
                            confidence=reconciler_confidence("transport_route"),
                            material=False,
                            notes="CMR delivery place found in OCR text.",
                        )
                    elif (
                        pending_cmr_route_direction == "to"
                        and evidence.route_to is not None
                        and cmr_country
                        and pending_cmr_route_city
                        and str(evidence.route_to.value).upper() == pending_cmr_route_city
                    ):
                        evidence.route_to.value = route_value
                    if cmr_country:
                        pending_cmr_route_direction = None
                        pending_cmr_route_city = None
            route_from = self._route_line_value(
                stripped,
                tuple(self._route_aliases_for_direction(applied_language_codes, "from")),
            )
            if route_from and evidence.route_from is None:
                evidence.route_from = self._make_fact(
                    key="transport.route_from",
                    value=route_from,
                    label="Route from",
                    filename=filename,
                    source_type=source_type,
                    line=stripped,
                    line_number=line_number,
                    confidence=reconciler_confidence("transport_route"),
                    material=False,
                    notes="Route origin found in OCR text.",
                )
            route_to = self._route_line_value(
                stripped,
                tuple(self._route_aliases_for_direction(applied_language_codes, "to")),
            )
            if route_to and evidence.route_to is None:
                evidence.route_to = self._make_fact(
                    key="transport.route_to",
                    value=route_to,
                    label="Route to",
                    filename=filename,
                    source_type=source_type,
                    line=stripped,
                    line_number=line_number,
                    confidence=reconciler_confidence("transport_route"),
                    material=False,
                    notes="Route destination found in OCR text.",
                )
            if self._DIRECT_TRANSPORT_RE.search(stripped):
                evidence.direct_transport_hints.append(
                    self._make_fact(
                        key="origin.direct_transport",
                        value=stripped[:240],
                        label="Direct transport evidence",
                        filename=filename,
                        source_type=source_type,
                        line=stripped,
                        line_number=line_number,
                        confidence=reconciler_confidence("transport_direct_hint"),
                        material=True,
                        requires_confirmation=True,
                        notes="Direct transport or non-alteration wording found.",
                    )
                )
        return evidence

    @staticmethod
    def _cmr_route_direction_hint(line: str) -> str | None:
        """Return route direction hinted by CMR box labels."""

        lowered = line.casefold()
        if any(
            token in lowered
            for token in (
                "место разгрузки",
                "auslieferungsort",
                "place of delivery",
                "delivery place",
            )
        ):
            return "to"
        if any(
            token in lowered
            for token in (
                "übernahme",
                "ubernahme",
                "taking over",
                "place of taking",
                "place of loading",
            )
        ):
            return "from"
        return None

    @staticmethod
    def _cmr_route_place_value(line: str) -> str | None:
        """Return CMR city/place value from multilingual box rows."""

        match = re.search(
            r"^\s*(?:место\s*/\s*ort|place\s*/\s*ort)\s*:?\s*(?P<value>[A-ZА-Я][A-ZА-Я .'-]{1,80})$",
            line,
            re.IGNORECASE,
        )
        if match is None:
            return None
        value = re.sub(r"\s+", " ", match.group("value")).strip(" ,.;:-")
        return value.upper() if value else None

    @staticmethod
    def _cmr_route_country_value(line: str) -> str | None:
        """Return CMR country value from multilingual box rows."""

        match = re.search(
            r"^\s*(?:страна\s*/\s*land|country\s*/\s*land|land)\s*:?\s*(?P<value>.+)$",
            line,
            re.IGNORECASE,
        )
        if match is None:
            return None
        value = re.split(
            r"\s+\d+\s+|\s+(?:оговорки|remarks|последующий|nachfolgende)\b",
            match.group("value"),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        value = re.sub(r"\s+", " ", value).strip(" ,.;:-")
        return value.upper() if value else None

    @staticmethod
    def _cmr_route_value(*, city: str | None, country: str | None) -> str | None:
        """Combine CMR city and country route components."""

        parts = [part for part in (city, country) if part]
        if not parts:
            return None
        return ", ".join(dict.fromkeys(parts))

    def _route_line_value(self, line: str, labels: tuple[str, ...]) -> str | None:
        """Extract route endpoint from a route-labelled line."""

        for label in labels:
            pattern = re.compile(
                rf"^\s*{re.escape(label)}\s*[:#-]\s*(?P<value>.+)$",
                re.IGNORECASE,
            )
            match = pattern.search(line)
            if match:
                value = re.sub(r"\s+", " ", match.group("value")).strip(" ,.;:-")
                return value[:160] if value else None
        return None

    def _route_aliases_for_direction(
        self,
        language_codes: list[str],
        direction: str,
    ) -> list[str]:
        """Return dictionary-backed route labels for origin or destination."""

        from_aliases = (
            "from",
            "von",
            "от",
            "de",
            "da",
            "desde",
            "de la",
            "od",
            "tól",
            "από",
        )
        to_aliases = (
            "to",
            "nach",
            "до",
            "à",
            "a",
            "către",
            "do",
            "ig",
            "προς",
        )
        wanted = from_aliases if direction == "from" else to_aliases
        wanted_keys = {value.casefold() for value in wanted}
        aliases = [alias for alias in group_aliases(language_codes, "route_signals") if alias.casefold() in wanted_keys]
        aliases.extend(wanted)
        return list(dict.fromkeys(aliases))
