# ruff: noqa
"""Party and country declaration fact extraction helpers."""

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


class PartyFactExtractorMixin:
    """Mixin for party and country declaration fact extraction helpers."""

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
    ) -> None:
        """Extract country facts from labelled lines."""

        country_labels: tuple[tuple[str, tuple[str, ...], str], ...] = (
            (
                "origin_country",
                (
                    "country of origin",
                    "declared origin",
                    "claimed origin",
                    "preferential origin",
                    "origin country",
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
                    "държава на изпращане",
                    "страна на изпращане",
                ),
                "Dispatch country",
            ),
            (
                "destination_country",
                (
                    "destination country",
                    "destination",
                    "ship to country",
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
            value = self._extract_country_line_value(line, labels)
            if not value:
                continue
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
                ),
            )
