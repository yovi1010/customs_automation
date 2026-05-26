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
        for line_number, line in enumerate(normalized_text.splitlines(), 1):
            stripped = line.strip()
            if not stripped:
                continue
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
