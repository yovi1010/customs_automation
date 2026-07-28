import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal, cast

from fasthtml.common import *
from pydantic import BaseModel

import app.state as app_state
from app.components.runtime_readiness import RuntimeReadinessBanner
from app.db.batch_files import BatchFileRepository
from app.i18n import get_lang, t, t_strict
from app.pages.shared.citations import (
    coerce_source_citation,
    render_source_citation_card,
)
from app.pages.shared.design_system import (
    render_detail_list,
    render_evidence_card,
    render_flush_accordion,
    render_risk_badge,
)
from app.review_issue_localization import (
    localize_review_issue,
    review_issue_document_label,
    review_issue_field_label,
)
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentPageSegment,
    DocumentReconciler,
    DocumentRecord,
    DocumentReviewSchema,
    DocumentRole,
    DocumentTriageResult,
    DocumentType,
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    FieldVerificationResult,
    FieldVerificationVerdict,
    GoodsLineCandidate,
    PacketDocumentChecklist,
    PacketReviewIssueCard,
    PacketReviewIssueSection,
    PacketReviewIssueSectionSummary,
    PacketReviewStatus,
    PacketReviewSummary,
    ReviewFieldSpec,
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.material_field_verifier import (
    MATERIAL_FIELD_VERIFICATION_ISSUE_KEY,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    ReviewQueueItem as PacketReviewQueueItem,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    rebuild_review_queue_after_validation,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    packet_review_issue_identity,
    review_issue_error_class,
    stable_packet_review_issue_code,
)
from customs_assistant.batch.document_intelligence.segments import (
    build_document_page_segments,
)
from customs_assistant.batch.customs_decision_table import (
    CustomsDecisionCellState,
    CustomsDecisionTableProjection,
    CustomsDecisionTableRow,
    build_customs_decision_table,
)
from customs_assistant.batch.domain_confirmation_models import (
    DomainConfirmationAction,
    DomainConfirmationPanelState,
)
from customs_assistant.batch.models import (
    REGULATORY_FIELD_LABELS,
    REGULATORY_REVIEW_FIELD_ORDER,
    BatchJob,
    ItemStatus,
    JobStatus,
    RegulatoryReviewField,
    determine_regulatory_review_fields,
)
from customs_assistant.batch.workflow_navigation import (
    BatchWorkflowNavigation,
    BatchWorkflowStage,
    build_batch_workflow_navigation,
    build_batch_workflow_stepper,
)
from customs_assistant.batch.ocr_quality import OcrPageResult
from customs_assistant.batch.review_queue import (
    BatchReviewQueueRow,
    ReviewQueueApprovalStatus,
    ReviewQueueIssue,
    build_review_queue_rows,
    review_queue_issue_label,
)
from customs_assistant.batch.sse_events import (
    OcrExecutionStatus,
    OcrFileExecutionState,
)
from customs_assistant.core.confidence import build_confidence_explanation
from customs_assistant.core.config import get_config
from customs_assistant.core.countries import (
    normalize_country_code,
    resolve_country_reference,
)
from customs_assistant.core.display import format_taric_display, normalize_taric_digits
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceFact,
    EvidenceProvenance,
    TaricAdditionalCode,
    TaricMeasureRisk,
)
from customs_assistant.core.startup_diagnostics import ProductionReadinessReport

_TARIC_NOMENCLATURE_DESCRIPTIONS: dict[str, str] | None = None
_ALTERNATIVE_REASON_COLLAPSE_CHAR_LIMIT = 150
_FILENAME_REF_RE = re.compile(r"^[\w .()\\/-]+\.(?:pdf|png|jpe?g|xlsx?|csv|docx?|txt)$", re.IGNORECASE)
_FILENAME_TOKEN_RE = re.compile(r"\b[\w.-]+\.(?:pdf|png|jpe?g|xlsx?|csv|docx?|txt)\b", re.IGNORECASE)
_PACKET_EVIDENCE_REFERENCE_RE = re.compile(
    r"^\s*(?P<field>[A-Za-z][A-Za-z0-9_.\[\]-]*)\s+from\s+"
    r"(?P<document>[\w.-]+\.(?:pdf|png|jpe?g|xlsx?|csv|docx?|txt))"
    r"(?P<page_anchor>#pages?=[0-9,\-\s]+)?"
    r"(?:\s*[:=]\s*|\s+)(?P<value>.+?)\s*$",
    re.IGNORECASE,
)
_BACKEND_REFERENCE_RE = re.compile(
    r"(?:#pages=|#page=|\bfield=|\bsha-?256\b|[a-f0-9]{32,})",
    re.IGNORECASE,
)
_MEASUREMENT_UNIT_TEXT_RE = re.compile(r"\b(?:KG|KGS|KGM)\b", re.IGNORECASE)
_MONEY_CURRENCY_TEXT_RE = re.compile(
    r"\b(?:EUR|USD|BGN|TRY|GBP|CHF|CAD|AUD|JPY|CNY|RMB)\b|[€$£¥]",
    re.IGNORECASE,
)
BATCH_OCR_REVIEW_RUNTIME_VERSION = "batch-ocr-review-v6"
_BG_NOMENCLATURE_DESCRIPTION_OVERRIDES: dict[str, str] = {
    "39041000": "Поли(винилхлорид), несмесен с други вещества",
    "3904100015": "Под формата на гранули, за използване в някои видове въздухоплавателни средства",
    "3904100025": "Суспензионен поливинилхлорид (S-PVC), несмесен с други вещества",
    "3904100080": "Суспензионен поливинилхлорид (S-PVC), несмесен с други вещества",
    "3904100085": "Други",
    "39012090": "Друг",
    "3901209000": "Друг",
}


@dataclass(frozen=True)
class ReviewFieldView:
    """Compact private view model for one OCR review field."""

    label: str
    value: str
    missing: bool = False
    confidence: float | None = None
    page_number: int | None = None
    table_id: str | None = None
    source_excerpt: str = ""
    review_state: str = ""


@dataclass(frozen=True)
class ReviewWarningView:
    """Compact private view model for one reviewer-facing OCR warning."""

    title: str
    severity: str = "warning"
    page_number: int | None = None
    code: str = ""


@dataclass(frozen=True)
class PacketConflictChoice:
    """One selectable source value for an inline packet conflict."""

    value: str
    source: str
    control_value: str


@dataclass(frozen=True)
class PacketFieldConflictView:
    """Field-level packet conflict routed to an existing item detail control."""

    field_key: str
    issue_id: str
    label: str
    choices: tuple[PacketConflictChoice, ...]


OcrProgressStatus = Literal[
    "completed",
    "processing",
    "queued",
    "retrying",
    "failed",
    "timed_out",
]


@dataclass(frozen=True)
class OcrProgressFileView:
    """Compact private view model for one file in the OCR progress queue."""

    file_id: int
    filename: str
    status: OcrProgressStatus


@dataclass(frozen=True)
class DocumentPanelView:
    """Private view model for a document-specific verification panel."""

    document_type: DocumentType
    role: DocumentRole
    title: str
    fields: tuple[ReviewFieldView, ...] = ()
    warnings: tuple[ReviewWarningView, ...] = ()
    blocker_state: str = ""


def _lucide_svg(
    name: str,
    *,
    cls: str = "",
    aria_hidden: bool = True,
    size: int = 16,
) -> object:
    """Return a small inline Lucide-style SVG icon."""

    paths = {
        "chevron-left": '<path d="m15 18-6-6 6-6"></path>',
        "chevron-right": '<path d="m9 18 6-6-6-6"></path>',
        "plus": '<path d="M5 12h14"></path><path d="M12 5v14"></path>',
    }
    return NotStr(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        'viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" '
        f'class="{cls}" aria-hidden="{str(aria_hidden).lower()}">'
        f'{paths[name]}</svg>'
    )


# Bootstrap Helper Components
def Card(*c, **kwargs):
    """Render a Bootstrap card wrapper."""
    return Div(
        *c,
        cls=f"card {kwargs.get('cls', '')}",
        **{k: v for k, v in kwargs.items() if k != "cls"},
    )


def CardHeader(*c, **kwargs):
    """Render a Bootstrap card header wrapper."""
    return Div(
        *c,
        cls=f"card-header {kwargs.get('cls', '')}",
        **{k: v for k, v in kwargs.items() if k != "cls"},
    )


def CardBody(*c, **kwargs):
    """Render a Bootstrap card body wrapper."""
    return Div(
        *c,
        cls=f"card-body {kwargs.get('cls', '')}",
        **{k: v for k, v in kwargs.items() if k != "cls"},
    )


# Production shares the operation-local repository from ``app.state``. Isolated
# route harnesses may provide only the legacy assistant/processor globals.
batch_files = getattr(app_state, "batch_files", None) or BatchFileRepository(
    get_config().batch_file_repository_path
)
batch_retention_service = getattr(app_state, "batch_retention_service", None)


def get_taric_url(taric_code: str | None, lang: str = "en") -> str | None:
    """Build a link to the EU TARIC measures page for a given code."""
    if not taric_code:
        return None
    clean = "".join(filter(str.isdigit, taric_code))
    if len(clean) != 10:
        return None
    return (
        "https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp"
        f"?Taric={clean}&Lang={lang}&GoodsText=&Domain=TARIC&MeasType=&StartPub=&EndPub=&MeasExpr=&DatePicker="
    )


def _classification_ui_taric_display(value: object) -> str:
    """Return the current classification code display for review UI surfaces."""

    digits = normalize_taric_digits(value)
    if len(digits) == 10 and digits.endswith("00"):
        return format_taric_display(digits[:8])
    return format_taric_display(value)


def _classification_ui_code_label(value: object) -> str:
    """Return the correct reviewer-facing label for the code length."""

    digits = normalize_taric_digits(value)
    if len(digits) == 8:
        return t("batch.cn_code_label")
    if len(digits) == 6:
        return t("batch.subheading_label")
    if len(digits) == 4:
        return t("batch.heading_label")
    if len(digits) == 2:
        return t("batch.chapter_label")
    return t("batch.taric_code_label")


def _classification_grid_code_display(value: object) -> str:
    """Return the grid display value with HS/CN prefixes for non-TARIC codes."""

    display = _classification_ui_taric_display(value)
    digits = normalize_taric_digits(value)
    if len(digits) == 8:
        return f"CN {display}"
    if 2 <= len(digits) <= 6:
        return f"HS {display}"
    return display


def _is_intermediate_taric_code(value: object) -> bool:
    """Return whether a selected code is not a declarable TARIC."""

    digits = normalize_taric_digits(value)
    return bool(digits) and (len(digits) != 10 or digits.endswith("0000"))


def _intermediate_taric_blocker_text() -> str:
    """Return localized approval blocker copy for generic intermediate TARIC codes."""

    return t("batch.intermediate_taric_blocker")


def _append_approval_missing(existing: str, blocker: str) -> str:
    """Append one approval blocker to existing semicolon-delimited copy."""

    if not blocker:
        return existing
    if not existing:
        return blocker
    if blocker in existing:
        return existing
    return f"{existing}; {blocker}"


def _item_to_dict(item: object) -> dict[str, object]:
    """Return a typed dictionary for item-like objects used by FastHTML views."""
    if isinstance(item, dict):
        return cast("dict[str, object]", item)
    model_dump = getattr(item, "model_dump", None)
    if callable(model_dump):
        return cast("dict[str, object]", model_dump())
    legacy_dict = getattr(item, "dict", None)
    if callable(legacy_dict):
        return cast("dict[str, object]", legacy_dict())
    return {}


def _string_list(value: object) -> list[str]:
    """Normalize a scalar or list-like value into non-empty strings."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if item]
    return [str(value)]


def _object_list(value: object) -> list[object]:
    """Normalize a scalar or iterable value into a list of objects."""
    if value is None:
        return []
    if isinstance(value, list | tuple | set):
        return list(value)
    return [value]


def _review_value_text(value: object) -> str:
    """Return a compact reviewer-facing text value."""
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"none", "null", "n/a"}:
        return ""
    return text


def _is_backend_reference(value: object) -> bool:
    """Return whether text is raw provenance/debug data not fit for reviewers."""

    text = _review_value_text(value)
    if not text:
        return False
    return bool(_BACKEND_REFERENCE_RE.search(text))


_SNAKE_CASE_DISPLAY_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_MACHINE_STATUS_PREFIX_RE = re.compile(
    r"^\s*(?:REQUIRES_MORE_INFO|BLOCKED|AWAITING_DATA)\s*:\s*",
    re.IGNORECASE,
)
_MACHINE_REVIEW_DETAIL_RE = re.compile(
    r"^\s*decl-line-[^:]+:\s*cascade blocker:\s*\d+\s*$",
    re.IGNORECASE,
)
_REVIEW_LABEL_TRANSLATION_KEYS: dict[str, str] = {
    "additional taric code": "batch.additional_taric_code_label",
    "additional taric codes": "batch.additional_taric_codes_label",
    "agreement selection": "batch.review_reason_agreement_selection",
    "atr free circulation evidence": "batch.review_reason_atr_free_circulation_evidence",
    "classification candidate confirmation": "batch.classification_confirmation_label",
    "classification evidence conflict": "batch.review_reason_classification_evidence_conflict",
    "commercial invoice value": "batch.commercial_invoice_value_label",
    "certificate of origin": "batch.origin_certificate_country_only",
    "country of origin": "batch.country_of_origin",
    "country of origin is required for duty calculation": "batch.origin_required_for_duty",
    "duty rate override": "batch.review_reason_duty_rate_override",
    "duty treatment review": "batch.review_reason_duty_treatment_review",
    "invoice value": "batch.invoice_value_label",
    "manual signoff": "batch.manual_signoff_label",
    "manual treatment review": "batch.review_reason_duty_treatment_review",
    "manufacturer": "batch.manufacturer_label",
    "origin country": "batch.country_of_origin",
    "origin evidence": "batch.doc_type_proof_of_origin",
    "partner country": "batch.partner_country",
    "proof/licence present": "batch.proof_licence_present_label",
    "quota claim": "batch.quota_claim_label",
    "review comment": "batch.review_comment_label",
    "reviewer decision required": "batch.review_reason_reviewer_decision_required",
    "sale for export": "batch.review_reason_sale_for_export",
    "valuation data": "batch.valuation_data_label",
}


def _strip_machine_status_prefix(value: str) -> str:
    """Return display copy without leading internal status labels."""

    return _MACHINE_STATUS_PREFIX_RE.sub("", value).strip()


def _review_copy_translation_key(value: str) -> str | None:
    """Return a translation key for common reviewer-facing blocker details."""

    lookup_key = _review_label_lookup_key(value)
    exact_key = _REVIEW_LABEL_TRANSLATION_KEYS.get(lookup_key)
    if exact_key:
        return exact_key
    if (
        "valuation flow still needs explicit" in lookup_key
        and (
            "incoterm named place" in lookup_key
            or "incoterm named destination" in lookup_key
            or "destination port or place" in lookup_key
        )
        and "customs value" in lookup_key
    ):
        return "batch.valuation_incoterm_required_for_customs_value"
    if "confirmed duty rate" in lookup_key and "landed cost" in lookup_key:
        return "batch.duty_rate_required_before_landed_cost_final"
    if "country of origin" in lookup_key and "duty calculation" in lookup_key:
        return "batch.origin_required_for_duty"
    return None


def _review_label_lookup_key(value: str) -> str:
    """Return a normalized key for reviewer-facing label translation."""

    return re.sub(r"\s+", " ", value.replace("_", " ").replace("-", " ")).strip().casefold()


def _humanize_snake_case_display(value: object) -> str:
    """Return reviewer-facing copy with raw snake_case tokens cleaned up."""

    text = _strip_machine_status_prefix(_review_value_text(value))
    if not text:
        return ""
    if _MACHINE_REVIEW_DETAIL_RE.match(text):
        return ""
    translation_key = _review_copy_translation_key(text)
    if translation_key:
        return t(translation_key)

    def _replace(match: re.Match[str]) -> str:
        words = match.group(0).replace("_", " ").lower()
        translated_key = _review_copy_translation_key(words)
        if translated_key:
            return t(translated_key)
        return words[:1].upper() + words[1:]

    display_text = _SNAKE_CASE_DISPLAY_RE.sub(_replace, text)
    display_text = re.sub(
        r"\bChapter\s+(\d+)\s+Note\s+(\d+)\b",
        lambda match: f"{t('batch.chapter_label')} {match.group(1)} {t('batch.note_label')} {match.group(2)}",
        display_text,
        flags=re.IGNORECASE,
    )
    return display_text


def _display_string_list(value: object) -> list[str]:
    """Normalize UI list values and humanize machine-style field keys."""

    labels: list[str] = []
    for item in _string_list(value):
        label = _humanize_snake_case_display(item)
        if label:
            labels.append(label)
    return labels


def _render_batch_source_cards(
    value: object,
    *,
    default_source_family: str,
    default_title: str,
    icon_cls: str = "bi-link-45deg",
    official_url_or_path: str | None = None,
    coverage_status: str | None = None,
    confidence: float | str | None = None,
) -> object | None:
    """Render standardized source citation cards for batch detail surfaces.

    Args:
        value: Legacy string, mapping, model, or collection of citations.
        default_source_family: Source family used when the citation omits one.
        default_title: Title used when the citation omits one.
        icon_cls: Bootstrap icon class used in each card header.
        official_url_or_path: Optional source URL/path fallback.
        coverage_status: Optional coverage status fallback.
        confidence: Optional confidence fallback.

    Returns:
        FastHTML container with citation cards, or None when empty.
    """

    cards: list[object] = []
    for item in _object_list(value):
        card = coerce_source_citation(
            item,
            default_source_family=default_source_family,
            default_title=default_title,
            official_url_or_path=official_url_or_path,
            coverage_status=coverage_status,
            confidence=confidence,
        )
        if card is not None:
            cards.append(render_source_citation_card(card, icon_cls=icon_cls))

    if not cards:
        return None

    return Div(
        *cards,
        style="display:flex; flex-direction:column; gap:8px;",
    )


def _is_filename_reference(value: object) -> bool:
    """Return whether text is only a filename/path reference."""

    text = _review_value_text(value)
    if not text:
        return False
    return bool(_FILENAME_REF_RE.match(text))


def _filename_reference_tokens(value: object) -> list[str]:
    """Return filename-looking tokens embedded in reviewer-facing text."""

    text = _review_value_text(value)
    if not text or _is_backend_reference(text):
        return []
    return [Path(match.group(0)).name for match in _FILENAME_TOKEN_RE.finditer(text)]


def _mapping_text(value: dict[str, object], *keys: str) -> str:
    """Return the first present string value from a mapping."""

    for key in keys:
        text = _review_value_text(value.get(key))
        if text:
            return text
    return ""


def _review_status_key(status: object) -> str:
    """Return a normalized status key for valuation review badges."""

    status_text = _review_value_text(status) or "not_applicable"
    return status_text.strip().replace("-", "_").replace(" ", "_").lower()


def _localized_review_status(status_key: str) -> str:
    """Return localized valuation review status text."""

    labels = {
        "selected": t("batch.review_status_selected"),
        "present": t("batch.review_status_present"),
        "attempted": t("batch.review_status_attempted"),
        "awaiting_data": t("batch.review_status_awaiting_data"),
        "needs_review": t("batch.review_status_needs_review"),
        "missing": t("batch.review_status_missing"),
        "blocked": t("batch.review_status_blocked"),
        "skipped": t("batch.review_status_skipped"),
        "not_applicable": t("batch.review_status_not_applicable"),
    }
    return labels.get(status_key, status_key.replace("_", " ").title())


def _localized_valuation_review_text(value: object) -> str:
    """Localize stable backend valuation copy while preserving unknown evidence text."""

    text = _review_value_text(value)
    if not text:
        return ""
    lookup = {
        "commercial invoice value": t("batch.valuation_requirement_commercial_invoice_value"),
        "resale price": t("batch.valuation_requirement_resale_price"),
        "method d - deductive value": t("batch.valuation_method_d"),
        "method e - computed value": t("batch.valuation_method_e"),
        "method f - fall-back / reasonable means": t("batch.valuation_method_f"),
        "non-eur invoice requires an exchange rate for valuation review.": t(
            "batch.valuation_note_exchange_rate_missing"
        ),
        "no currency conversion needed.": t("batch.valuation_note_no_currency_conversion"),
        "named-place coverage is reviewed to confirm freight and insurance reach the eu border.": t(
            "batch.valuation_note_incoterm_named_place"
        ),
        "no related-party relationship was identified.": t(
            "batch.valuation_note_no_related_party"
        ),
        "transport to eu border": t("batch.valuation_adjustment_transport_to_border"),
        "insurance to eu border": t("batch.valuation_adjustment_insurance_to_border"),
        "loading and handling charges": t("batch.valuation_adjustment_loading_handling"),
        "commissions": t("batch.valuation_adjustment_commissions"),
        "brokerage fees": t("batch.valuation_adjustment_brokerage"),
        "packaging costs": t("batch.valuation_adjustment_packaging"),
        "resale proceeds accruing to seller": t("batch.valuation_adjustment_resale_proceeds"),
        "intra-eu transport": t("batch.valuation_adjustment_intra_eu_transport"),
        "installation or assembly after import": t("batch.valuation_adjustment_installation_after_import"),
        "interest charges": t("batch.valuation_adjustment_interest"),
        "buying commissions": t("batch.valuation_adjustment_buying_commissions"),
        "eu duties and taxes": t("batch.valuation_adjustment_eu_duties_taxes"),
        "transport after eu entry": t("batch.valuation_adjustment_transport_after_eu_entry"),
        "assists, tooling, materials, or design work": t("batch.valuation_adjustment_assists"),
        "royalties and licence fees": t("batch.valuation_adjustment_royalties"),
        "not needed when method a is selected.": t("batch.valuation_fallback_not_needed_method_a"),
        "method a selected.": t("batch.valuation_fallback_method_a_selected"),
    }
    return lookup.get(text.casefold().strip(), text)


def _localized_valuation_method_row_label(method: dict[str, object]) -> str:
    """Return localized UCC method label for the cascade list."""

    method_code = (_review_value_text(method.get("method_code")) or "").upper()
    labels = {
        "A": t("batch.valuation_method_a"),
        "B": t("batch.valuation_method_b"),
        "C": t("batch.valuation_method_c"),
        "D": t("batch.valuation_method_d"),
        "E": t("batch.valuation_method_e"),
        "F": t("batch.valuation_method_f"),
    }
    if method_code in labels:
        return labels[method_code]
    method_name = _localized_valuation_review_text(method.get("method_name"))
    if method_code and method_name:
        return f"{t('batch.valuation_method_prefix')} {method_code} - {method_name}"
    return method_name or _review_value_text(method.get("method_code")) or ""


def _currency_rate_review_note(currency_rate: dict[str, object]) -> str:
    """Return explicit currency-rate review copy for the valuation card."""

    note = _localized_valuation_review_text(currency_rate.get("note"))
    if note:
        return note
    if _review_status_key(currency_rate.get("status")) == "not_applicable":
        return t("batch.valuation_note_no_currency_conversion")
    return ""


def _review_status_badge(status: object) -> object:
    """Render a compact valuation review status badge."""
    status_key = _review_status_key(status)
    status_label = _localized_review_status(status_key)
    if status_key in {"skipped", "not_applicable"}:
        return Span(
            f"— {status_label}",
            cls="vibe-review-status-muted",
        )
    colors = {
        "selected": ("#DCFCE7", "#166534"),
        "present": ("#DCFCE7", "#166534"),
        "attempted": ("#EFF6FF", "#1D4ED8"),
        "awaiting_data": ("#FEF9C3", "#854D0E"),
        "needs_review": ("#FEF9C3", "#854D0E"),
        "missing": ("#FEE2E2", "#991B1B"),
        "blocked": ("#FEE2E2", "#991B1B"),
    }.get(status_key, ("#F1F5F9", "#475569"))
    return Span(
        status_label,
        style=(
            f"background:{colors[0]}; color:{colors[1]}; border-radius:6px; "
            "padding:8px; font-size:12px; font-weight:600; white-space:nowrap;"
        ),
    )


def _review_dict(value: object) -> dict[str, object]:
    """Return a dict for valuation review objects."""
    return _item_to_dict(value)


def _review_list(value: object) -> list[dict[str, object]]:
    """Return a list of dicts for valuation review collections."""
    if not isinstance(value, list | tuple):
        return []
    return [_review_dict(item) for item in value if _review_dict(item)]


def _valuation_adjustment_source_state(item: dict[str, object]) -> str:
    """Return the normalized source state for one valuation adjustment."""

    raw_state = _review_value_text(item.get("source_state"))
    if raw_state:
        state = _review_status_key(raw_state)
        if state in {
            "document_extracted",
            "fallback_estimate",
            "reviewer_override",
            "missing",
            "not_applicable",
        }:
            return state
    status = _review_status_key(item.get("status"))
    if status in {"missing", "not_applicable"}:
        return status
    source = _review_status_key(item.get("source"))
    if source in {"estimated", "estimate", "fallback", "fallback_estimate"}:
        return "fallback_estimate"
    if source in {"reviewer", "reviewer_override", "manual_override"}:
        return "reviewer_override"
    if status in {"present", "selected"}:
        return "document_extracted"
    if status == "needs_review":
        return "missing"
    return "not_applicable"


def _valuation_source_badge(item: dict[str, object]) -> object:
    """Render a compact valuation adjustment source badge."""

    state = _valuation_adjustment_source_state(item)
    label = {
        "document_extracted": t("batch.valuation_source_document_extracted"),
        "fallback_estimate": t("batch.valuation_source_fallback_estimate"),
        "reviewer_override": t("batch.valuation_source_reviewer_override"),
        "missing": t("batch.review_status_missing"),
        "not_applicable": t("batch.review_status_not_applicable"),
    }.get(state, state.replace("_", " ").title())
    return Span(
        label,
        cls=f"vibe-valuation-source-badge vibe-valuation-source-{state}",
        data_valuation_source_state=state,
    )


def _valuation_adjustment_field_name(item: dict[str, object]) -> str:
    """Return a stable form field name for a valuation adjustment row."""

    category = (_review_value_text(item.get("category")) or "addition").lower()
    prefix = "valuation_deduction" if category == "deduction" else "valuation_addition"
    key = (_review_value_text(item.get("key")) or _review_value_text(item.get("label"))).lower()
    key = re.sub(r"[^a-z0-9]+", "_", key).strip("_") or "adjustment"
    return f"{prefix}_{key}"


def _valuation_adjustment_amount_value(item: dict[str, object]) -> str:
    """Return an input-friendly decimal amount for one valuation adjustment."""

    amount_text = _review_value_text(item.get("amount"))
    if not amount_text:
        return ""
    try:
        amount = Decimal(amount_text)
    except InvalidOperation:
        parsed = _decimal_from_text(amount_text)
        if parsed is None:
            return ""
        amount = parsed
    return format(amount.quantize(Decimal("0.01")), "f")


def _valuation_fallback_insurance_tooltip(item: dict[str, object]) -> str:
    """Return fallback insurance explanation copy when applicable."""

    if _valuation_adjustment_source_state(item) != "fallback_estimate":
        return ""
    if _review_value_text(item.get("key")).lower() != "insurance":
        return ""
    amount = _review_value_text(item.get("amount")) or "62.10"
    currency = _review_value_text(item.get("currency")) or "EUR"
    return (
        "No insurance amount was found in uploaded documents. "
        "This value is not extracted evidence. "
        f"Calculation basis: 20,700.00 EUR × 0.3% = {amount} {currency}. "
        "The reviewer should replace it with the actual insurance cost or mark it not applicable if supported."
    )


def _render_valuation_adjustment_row(
    item: dict[str, object],
    *,
    form_id: str | None,
) -> object:
    """Render one editable valuation adjustment review row."""

    field_name = _valuation_adjustment_field_name(item)
    state = _valuation_adjustment_source_state(item)
    status = _review_status_key(item.get("status"))
    currency = _review_value_text(item.get("currency"))
    tooltip = _valuation_fallback_insurance_tooltip(item)
    return Div(
        Div(
            Span(
                _localized_valuation_review_text(item.get("label"))
                or _humanize_snake_case_display(_review_value_text(item.get("key"))),
                cls="vibe-valuation-adjustment-label",
            ),
            Span(
                I(cls="bi bi-info-circle"),
                cls="vibe-valuation-estimate-info",
                title=tooltip,
                aria_label=tooltip,
            )
            if tooltip
            else None,
            cls="vibe-valuation-adjustment-name",
        ),
        Div(
            Input(
                type="number",
                name=field_name,
                value=_valuation_adjustment_amount_value(item),
                step="0.01",
                min="0",
                form=form_id,
                cls="form-control form-control-sm vibe-override-input vibe-valuation-adjustment-input",
                data_original=_valuation_adjustment_amount_value(item),
                data_valuation_source_state=state,
                disabled=status == "not_applicable",
            ),
            Span(currency, cls="vibe-valuation-adjustment-currency") if currency else None,
            cls="vibe-valuation-adjustment-control",
        ),
        Div(
            _review_status_badge(item.get("status")),
            _valuation_source_badge(item),
            cls="vibe-valuation-adjustment-meta",
        ),
        data_valuation_source_state=state,
        cls="vibe-valuation-adjustment-row",
    )


def _valuation_review_blocker_labels_from_data(item_data: dict[str, object]) -> list[str]:
    """Return valuation review blockers that prevent approval."""

    review = _review_dict(item_data.get("valuation_cascade_review"))
    if not review:
        return []
    blockers: list[str] = [
        _localized_valuation_review_text(reason) or str(reason)
        for reason in _string_list(review.get("blocking_reasons"))
        if _review_value_text(reason)
    ]
    incoterm_review = _review_dict(review.get("incoterm"))
    incoterm = (
        _review_value_text(incoterm_review.get("incoterm"))
        or _review_value_text(item_data.get("incoterm"))
    ).upper()
    if incoterm != "FCA":
        return blockers
    for adjustment in _review_list(review.get("additions")):
        key = _review_value_text(adjustment.get("key")).lower()
        status = _review_status_key(adjustment.get("status"))
        source_state = _valuation_adjustment_source_state(adjustment)
        label = (
            _localized_valuation_review_text(adjustment.get("label"))
            or _humanize_snake_case_display(key)
        )
        if key == "transport_to_border" and status in {"missing", "needs_review"}:
            blockers.append(f"{label} must be reviewed for FCA.")
        if key == "insurance" and source_state == "fallback_estimate":
            blockers.append(f"{label} fallback estimate must be reviewed for FCA.")
    deduped: list[str] = []
    seen: set[str] = set()
    for blocker in blockers:
        cleaned = blocker.strip()
        lowered = cleaned.casefold()
        if cleaned and lowered not in seen:
            deduped.append(cleaned)
            seen.add(lowered)
    return deduped


def _render_requirement_rows(requirements: object) -> list[object]:
    """Render valuation review requirement rows."""
    rows: list[object] = []
    for requirement in _review_list(requirements):
        rows.append(
            Div(
                Div(
                    Span(
                        _localized_valuation_review_text(requirement.get("label"))
                        or _review_value_text(requirement.get("key")),
                        style="font-size:13px; color:#334155;",
                    ),
                    _review_status_badge(requirement.get("status")),
                    style="display:flex; justify-content:space-between; align-items:center; gap:8px;",
                ),
                Div(
                    _localized_valuation_review_text(requirement.get("note"))
                    or _review_value_text(requirement.get("article")),
                    style="font-size:12px; color:#64748B; margin-top:4px;",
                )
                if _review_value_text(requirement.get("note")) or _review_value_text(requirement.get("article"))
                else None,
                style="padding:8px 0; border-bottom:1px solid #F1F5F9;",
            )
        )
    return rows


def _render_valuation_method_row(method: dict[str, object]) -> object:
    """Render a compact row for one UCC valuation cascade method."""
    status = _review_status_key(method.get("status"))
    is_skipped = status in {"skipped", "not_applicable"}
    method_article = _review_value_text(method.get("article"))
    fallback_reason = _localized_valuation_review_text(method.get("fallback_reason"))
    requirement_rows = [] if is_skipped else _render_requirement_rows(method.get("required_data"))

    return Div(
        Div(
            Span(
                _localized_valuation_method_row_label(method),
                style="font-size:13px; font-weight:600; color:#0F172A;",
            ),
            _review_status_badge(method.get("status")),
            style="display:flex; justify-content:space-between; align-items:center; gap:8px;",
        ),
        Div(
            method_article,
            style="font-size:12px; color:#64748B; margin-top:4px;",
        )
        if method_article
        else None,
        Div(
            fallback_reason,
            style="font-size:12px; color:#854D0E; margin-top:4px;",
        )
        if fallback_reason and not is_skipped
        else None,
        Div(
            *requirement_rows,
            style="margin-top:4px;",
        )
        if requirement_rows
        else None,
        style="padding:8px 0; border-bottom:1px solid #E2E8F0;",
    )


def _render_batch_valuation_cascade_review(
    review_value: object,
    *,
    form_id: str | None = None,
) -> object | None:
    """Render the UCC Article 70-74 valuation cascade review for batch items."""
    review = _review_dict(review_value)
    if not review:
        return None

    methods = _review_list(review.get("methods"))
    additions = _review_list(review.get("additions"))
    deductions = _review_list(review.get("deductions"))
    manual_inputs = _review_list(review.get("manual_inputs"))
    currency_rate = _review_dict(review.get("currency_rate"))
    incoterm = _review_dict(review.get("incoterm"))
    related_party = _review_dict(review.get("related_party"))
    visible_adjustments = [
        item
        for item in additions + deductions
        if _review_status_key(item.get("status"))
        in {"present", "missing", "needs_review", "not_applicable"}
    ]
    method_statuses = {
        _review_value_text(method.get("method_code")): (
            _review_value_text(method.get("status")) or ""
        ).lower()
        for method in methods
        if _review_value_text(method.get("method_code"))
    }
    visible_manual_inputs = [
        manual_input
        for manual_input in manual_inputs
        if method_statuses.get(_review_value_text(manual_input.get("method_code")))
        not in {"skipped", "not_applicable"}
    ]

    return Div(
        Div(
            Div(
                t("batch.valuation_cascade_title"),
                style="font-size:12px; font-weight:600; color:#64748B; text-transform:uppercase; margin-bottom:8px;",
            ),
            *[_render_valuation_method_row(method) for method in methods],
            style="padding:12px; border:1px solid #E2E8F0; border-radius:8px; margin-bottom:12px;",
        ),
        Div(
            Div(
                Div(t("batch.currency_rate"), style="font-size:12px; color:#64748B; font-weight:600; text-transform:uppercase;"),
                _review_status_badge(currency_rate.get("status")),
                Div(
                    _currency_rate_review_note(currency_rate),
                    style="font-size:12px; color:#334155; margin-top:4px;",
                ),
                style="padding:8px; border:1px solid #E2E8F0; border-radius:8px;",
            ),
            Div(
                Div(t("batch.incoterm_logic"), style="font-size:12px; color:#64748B; font-weight:600; text-transform:uppercase;"),
                Div(
                    _localized_valuation_review_text(incoterm.get("logic")),
                    style="font-size:12px; color:#334155; margin-top:4px;",
                ),
                style="padding:8px; border:1px solid #E2E8F0; border-radius:8px;",
            ),
            Div(
                Div(t("batch.related_party_check"), style="font-size:12px; color:#64748B; font-weight:600; text-transform:uppercase;"),
                _review_status_badge(related_party.get("status")),
                Div(
                    _localized_valuation_review_text(related_party.get("note")),
                    style="font-size:12px; color:#334155; margin-top:4px;",
                ),
                style="padding:8px; border:1px solid #E2E8F0; border-radius:8px;",
            ),
            style="display:grid; grid-template-columns:1fr; gap:8px; margin-bottom:12px;",
        ),
        Div(
            Div(t("batch.additions_deductions"), style="font-size:12px; color:#64748B; font-weight:600; text-transform:uppercase; margin-bottom:8px;"),
            *[
                _render_valuation_adjustment_row(item, form_id=form_id)
                for item in visible_adjustments
            ],
            Div(
                t("batch.valuation_adjustment_action_hint"),
                cls="vibe-valuation-adjustment-action",
                style="font-size:12px; color:#64748B; margin-top:8px;",
            ),
            style="padding:12px; border:1px solid #E2E8F0; border-radius:8px; margin-bottom:12px;",
        )
        if visible_adjustments
        else None,
        Div(
            Div(t("batch.manual_methods_inputs"), style="font-size:12px; color:#64748B; font-weight:600; text-transform:uppercase; margin-bottom:8px;"),
            *[
                Div(
                    Div(
                        Span(
                            _localized_valuation_review_text(manual_input.get("label")),
                            style="font-size:13px; font-weight:600; color:#0F172A;",
                        ),
                        _review_status_badge("present" if manual_input.get("provided") else "needs_review"),
                        style="display:flex; justify-content:space-between; align-items:center;",
                    ),
                    *_render_requirement_rows(manual_input.get("required_fields")),
                    style="padding:8px 0; border-bottom:1px solid #F1F5F9;",
                )
                for manual_input in visible_manual_inputs
            ],
            style="padding:12px; border:1px solid #E2E8F0; border-radius:8px;",
        )
        if visible_manual_inputs
        else None,
        style="padding:12px 0 0; border-top:1px solid #F1F5F9; margin-top:12px;",
    )


def _int_list(value: object) -> list[int]:
    """Normalize a scalar or list-like value into integers."""
    raw_values: list[object]
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw_values = list(value)
    else:
        raw_values = [value]

    ids: list[int] = []
    for raw_value in raw_values:
        try:
            ids.append(int(str(raw_value)))
        except (TypeError, ValueError):
            continue
    return ids


def _measure_risks_from_data(value: object) -> list[TaricMeasureRisk]:
    """Normalize serialized TARIC measure risk data into shared risk models."""
    if value is None:
        return []
    raw_values = value if isinstance(value, (list, tuple)) else [value]
    risks: list[TaricMeasureRisk] = []
    for raw_value in raw_values:
        if isinstance(raw_value, TaricMeasureRisk):
            risks.append(raw_value)
            continue
        if isinstance(raw_value, dict):
            try:
                risks.append(TaricMeasureRisk.model_validate(raw_value))
            except Exception:
                continue
    return risks


def _additional_codes_from_data(
    value: object,
    *,
    risks: list[TaricMeasureRisk] | None = None,
    item_data: dict[str, object] | None = None,
) -> list[str]:
    """Return separate 4-character TARIC additional codes for display."""

    codes: list[str] = []

    def append(raw_code: object) -> None:
        text = str(raw_code or "").strip().upper()
        if text and text not in codes:
            codes.append(text)

    raw_values = value if isinstance(value, (list, tuple)) else [value] if value is not None else []
    for raw_value in raw_values:
        if isinstance(raw_value, TaricAdditionalCode):
            append(raw_value.code)
        elif isinstance(raw_value, dict):
            append(raw_value.get("code"))
        else:
            append(raw_value)

    for risk in risks or []:
        for additional_code in risk.additional_codes:
            append(additional_code.code)
        if risk.additional_code is not None and risk.additional_code.additional_code:
            append(risk.additional_code.additional_code)

    if item_data is not None:
        append(item_data.get("regulatory_additional_taric_code"))
        append(item_data.get("additional_taric_code"))
    return codes


def _optional_bool_from_data(value: object) -> bool | None:
    """Normalize form/model boolean values while preserving unanswered fields."""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on", "present", "claimed"}:
        return True
    if normalized in {"0", "false", "no", "off", "absent", "not_present", "not_claimed"}:
        return False
    return None


def _text_value(item_data: dict[str, object], field: str) -> str:
    """Return a stripped text value from item data."""
    value = item_data.get(field)
    return str(value).strip() if value is not None else ""


def _text_value_any(item_data: dict[str, object], *fields: str) -> str:
    """Return the first non-empty text value from canonical or legacy fields."""
    for field in fields:
        value = _text_value(item_data, field)
        if value:
            return value
    return ""


def _clean_nomenclature_description(
    value: object,
    *,
    product_description: str = "",
) -> str:
    """Return UI-safe nomenclature text, excluding the goods title fallback."""

    text = _humanize_snake_case_display(value).strip().lstrip("- ").rstrip(".")
    if not text:
        return ""
    product = str(product_description or "").strip()
    if product and text.casefold() == product.casefold():
        return ""
    if ":" in text:
        leaf = next(
            (
                part.strip(" \t\r\n.-")
                for part in reversed(text.split(":"))
                if part.strip(" \t\r\n.-")
            ),
            "",
        )
        if leaf:
            text = leaf
    return text


def _find_taric_nomenclature_cache() -> Path | None:
    """Locate the local TARIC nomenclature cache used for UI descriptions."""

    relative_path = (
        Path("src")
        / "customs_assistant"
        / "data"
        / "taric_cache"
        / "processed_taric_level_10.json"
    )
    cursor = Path(__file__).resolve().parent
    for _ in range(10):
        candidate = cursor / relative_path
        if candidate.exists():
            return candidate
        cursor = cursor.parent
    return None


def _taric_nomenclature_descriptions() -> dict[str, str]:
    """Return cached TARIC/CN descriptions keyed by normalized code."""

    global _TARIC_NOMENCLATURE_DESCRIPTIONS
    if _TARIC_NOMENCLATURE_DESCRIPTIONS is not None:
        return _TARIC_NOMENCLATURE_DESCRIPTIONS

    descriptions: dict[str, str] = {}
    cache_path = _find_taric_nomenclature_cache()
    if cache_path is None:
        _TARIC_NOMENCLATURE_DESCRIPTIONS = descriptions
        return descriptions

    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _TARIC_NOMENCLATURE_DESCRIPTIONS = descriptions
        return descriptions

    if isinstance(payload, list):
        for raw_record in payload:
            if not isinstance(raw_record, dict):
                continue
            raw_code = str(
                raw_record.get("short_code") or raw_record.get("code") or ""
            ).split("_", 1)[0]
            code = normalize_taric_digits(raw_code)
            description = _clean_nomenclature_description(
                raw_record.get("description")
            )
            if code and description:
                descriptions[code] = description

    _TARIC_NOMENCLATURE_DESCRIPTIONS = descriptions
    return descriptions


def _taric_cache_description(code: str) -> str:
    """Return exact local TARIC/CN cache description for a code."""

    clean_code = normalize_taric_digits(code)
    if not clean_code:
        return ""
    return _taric_nomenclature_descriptions().get(clean_code, "")


def _code_matches_hierarchy(candidate_code: object, clean_taric_code: str) -> bool:
    """Return whether a candidate code describes the selected hierarchy branch."""

    candidate = normalize_taric_digits(candidate_code)
    if not candidate or not clean_taric_code:
        return False
    return (
        candidate == clean_taric_code
        or candidate.startswith(clean_taric_code)
        or clean_taric_code.startswith(candidate)
        or (
            len(candidate) >= 8
            and len(clean_taric_code) >= 8
            and candidate[:8] == clean_taric_code[:8]
        )
    )


def _selected_candidate_nomenclature_description(
    workbench: dict[str, object],
    clean_taric_code: str,
    *,
    product_description: str,
) -> str:
    """Return selected candidate nomenclature text when it matches the code."""

    candidates = workbench.get("candidates")
    if not isinstance(candidates, list):
        return ""
    for raw_candidate in candidates:
        candidate = _item_to_dict(raw_candidate)
        if not candidate.get("selected"):
            continue
        candidate_code = _text_value(candidate, "taric_code") or _text_value(
            candidate,
            "code",
        )
        if not _code_matches_hierarchy(candidate_code, clean_taric_code):
            continue
        description = _clean_nomenclature_description(
            candidate.get("description"),
            product_description=product_description,
        )
        if description:
            return description
    return ""


def _classification_nomenclature_description(
    item_data: dict[str, object],
    workbench: dict[str, object],
    clean_taric_code: str,
    *,
    level_length: int,
) -> str:
    """Return nomenclature text for CN/TARIC hierarchy rows."""

    level_code = clean_taric_code[:level_length]
    if get_lang() == "bg":
        override = _BG_NOMENCLATURE_DESCRIPTION_OVERRIDES.get(level_code)
        if override:
            return override

    cache_description = _taric_cache_description(level_code)
    if cache_description:
        return cache_description

    product_description = _text_value(item_data, "description")
    for field in (
        "taric_description",
        "goods_nomenclature_description",
        "nomenclature_description",
        "classification_description",
        "reviewer_candidate_description",
    ):
        description = _clean_nomenclature_description(
            item_data.get(field),
            product_description=product_description,
        )
        if description:
            return description

    return _selected_candidate_nomenclature_description(
        workbench,
        clean_taric_code,
        product_description=product_description,
    )


def _optional_bool_from_fields(
    item_data: dict[str, object],
    *fields: str,
) -> bool | None:
    """Return the first answered boolean from canonical or legacy fields."""
    for field in fields:
        value = _optional_bool_from_data(item_data.get(field))
        if value is not None:
            return value
    return None


def _regulatory_review_fields_for_data(
    item_data: dict[str, object],
) -> list[RegulatoryReviewField]:
    """Return required TARIC regulatory review fields for item data."""
    fields = determine_regulatory_review_fields(
        _int_list(item_data.get("regulatory_measure_type_ids")),
        _string_list(item_data.get("regulatory_warnings")),
        _measure_risks_from_data(item_data.get("measure_risks")),
    )
    missing_text = " ".join(_string_list(item_data.get("missing_information"))).lower()
    manual_signoff_required = _optional_bool_from_data(
        item_data.get("manual_signoff_required")
    )
    if "manufacturer" in missing_text and RegulatoryReviewField.MANUFACTURER not in fields:
        fields.append(RegulatoryReviewField.MANUFACTURER)
    if (
        "additional taric" in missing_text or "additional code" in missing_text
    ) and RegulatoryReviewField.ADDITIONAL_TARIC_CODE not in fields:
        fields.append(RegulatoryReviewField.ADDITIONAL_TARIC_CODE)
    if (
        "proof" in missing_text or "licence" in missing_text or "license" in missing_text
    ) and RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT not in fields:
        fields.append(RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT)
    if "quota" in missing_text and RegulatoryReviewField.QUOTA_CLAIMED not in fields:
        fields.append(RegulatoryReviewField.QUOTA_CLAIMED)
    if (
        manual_signoff_required is True or "manual signoff" in missing_text
    ) and RegulatoryReviewField.MANUAL_SIGNOFF not in fields:
        fields.append(RegulatoryReviewField.MANUAL_SIGNOFF)
    if (
        manual_signoff_required is True or "manual signoff" in missing_text
    ) and RegulatoryReviewField.REVIEW_COMMENT not in fields:
        fields.append(RegulatoryReviewField.REVIEW_COMMENT)
    return _ordered_review_fields(fields)


def _missing_regulatory_review_fields_for_data(
    item_data: dict[str, object],
) -> list[RegulatoryReviewField]:
    """Return missing TARIC regulatory review fields for item data."""
    required = _regulatory_review_fields_for_data(item_data)
    missing: list[RegulatoryReviewField] = []
    if (
        RegulatoryReviewField.MANUFACTURER in required
        and not _text_value_any(item_data, "regulatory_manufacturer", "manufacturer_name")
    ):
        missing.append(RegulatoryReviewField.MANUFACTURER)
    if (
        RegulatoryReviewField.ADDITIONAL_TARIC_CODE in required
        and not _text_value_any(
            item_data,
            "regulatory_additional_taric_code",
            "additional_taric_code",
        )
    ):
        missing.append(RegulatoryReviewField.ADDITIONAL_TARIC_CODE)
    if (
        RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT in required
        and _optional_bool_from_fields(
            item_data,
            "regulatory_proof_or_licence_present",
            "proof_or_licence_present",
        )
        is None
    ):
        missing.append(RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT)
    if (
        RegulatoryReviewField.QUOTA_CLAIMED in required
        and _optional_bool_from_fields(item_data, "regulatory_quota_claimed", "quota_claim")
        is None
    ):
        missing.append(RegulatoryReviewField.QUOTA_CLAIMED)
    if (
        RegulatoryReviewField.MANUAL_SIGNOFF in required
        and _optional_bool_from_fields(
            item_data,
            "regulatory_manual_signoff",
            "manual_signoff_completed",
        )
        is not True
    ):
        missing.append(RegulatoryReviewField.MANUAL_SIGNOFF)
    if (
        RegulatoryReviewField.REVIEW_COMMENT in required
        and not _text_value_any(
            item_data,
            "regulatory_review_comment",
            "manual_signoff_comment",
        )
    ):
        missing.append(RegulatoryReviewField.REVIEW_COMMENT)
    return missing


def _field_labels(fields: list[RegulatoryReviewField]) -> str:
    """Render regulatory review fields as a comma-separated label string."""
    if get_lang() == "en":
        return ", ".join(REGULATORY_FIELD_LABELS[field] for field in fields)
    labels: list[str] = []
    for field in fields:
        fallback = REGULATORY_FIELD_LABELS[field]
        translation_key = _REVIEW_LABEL_TRANSLATION_KEYS.get(
            _review_label_lookup_key(fallback)
        )
        labels.append(t(translation_key) if translation_key else fallback)
    return ", ".join(labels)


def _ordered_review_fields(
    fields: list[RegulatoryReviewField],
) -> list[RegulatoryReviewField]:
    """Return regulatory review fields in stable reviewer-facing order."""
    field_set = set(fields)
    return [field for field in REGULATORY_REVIEW_FIELD_ORDER if field in field_set]


def _risk_category_label(risk: TaricMeasureRisk) -> str:
    """Return a reviewer-facing TARIC risk category label."""
    labels = {
        "add_cvd": "ADD/CVD",
        "quota": "Quota",
        "restriction": "Restriction",
        "licence": "Licence",
        "proof": "Proof",
        "other": "Measure",
    }
    return labels.get(risk.risk_category, "Measure")


def _risk_detail_lines(risk: TaricMeasureRisk) -> list[str]:
    """Return compact detail lines for structured TARIC risk cards."""
    details: list[str] = []
    if risk.measure_type_id is not None:
        details.append(f"Measure type {risk.measure_type_id}")
    if risk.duty_expression:
        details.append(risk.duty_expression)
    if risk.additional_code is not None:
        if risk.additional_code.additional_code:
            details.append(f"Additional code {risk.additional_code.additional_code}")
        if risk.additional_code.manufacturer_name:
            details.append(f"Manufacturer {risk.additional_code.manufacturer_name}")
    for additional_code in risk.additional_codes:
        details.append(f"Additional TARIC code {additional_code.code}")
    if risk.quota is not None:
        if risk.quota.order_number:
            details.append(f"Quota order {risk.quota.order_number}")
        if risk.quota.licence_required:
            details.append("Licence required")
    if risk.licence_or_restriction is not None:
        requirement = risk.licence_or_restriction
        if requirement.document_code:
            details.append(f"Document {requirement.document_code}")
        if requirement.document_description:
            details.append(requirement.document_description)
        if requirement.blocking:
            details.append("Blocking restriction")
    if risk.regulation_oj_ref:
        details.append(risk.regulation_oj_ref)
    return details


def _regulatory_measure_risk_cards(risks: list[TaricMeasureRisk]) -> object | None:
    """Render structured TARIC measure risks for the batch detail panel."""
    if not risks:
        return None

    cards: list[object] = []
    for risk in risks:
        is_blocking = bool(
            risk.severity == "blocked"
            or (
                risk.licence_or_restriction is not None
                and risk.licence_or_restriction.blocking
            )
        )
        tone = "danger" if is_blocking else "warning"
        cards.append(
            render_evidence_card(
                risk.label,
                render_detail_list(_risk_detail_lines(risk)),
                badge=render_risk_badge(_risk_category_label(risk), tone),
                cls="ca-evidence-card--compact",
            )
        )
    return Div(*cards, style="margin-bottom:8px;")


def _regulatory_review_status(item_data: dict[str, object]) -> str:
    """Return the row-level regulatory review status label."""
    required = _regulatory_review_fields_for_data(item_data)
    if not required:
        return ""
    if _missing_regulatory_review_fields_for_data(item_data):
        return t("batch.evidence_status_review_required")
    return t("batch.regulatory_review_complete")


def get_session_batch_files(session_id: str) -> list[dict[str, object]]:
    """Return all batch files for a given session, ordered by id."""
    if batch_retention_service is not None:
        batch_retention_service.touch_sources(
            owner_id=session_id,
            tenant_id="default",
        )
    return batch_files.list_for_owner(session_id)


def WorkflowHeader(
    active_step: str = "documents",
    job_id: str | None = None,
    job: BatchJob | None = None,
):
    """Render the business workflow navigation with strict readiness gating."""

    steps = [
        ("documents", "Documents"),
        ("goods", "Verification"),
        ("customs_decisions", "Classification & Value"),
        ("declaration", "Declaration"),
    ]
    aliases = {
        "upload": "documents",
        "verify": "goods",
        "review": "customs_decisions",
        "export": "declaration",
    }
    active_key = aliases.get(active_step, active_step)
    active_idx = next(
        (index for index, (key, _label) in enumerate(steps) if key == active_key),
        0,
    )
    step_states = {}
    if job is not None:
        step_states = {
            step.stage.value: step
            for step in build_batch_workflow_stepper(
                job,
                active_stage=BatchWorkflowStage(active_key),
            ).steps
        }
    destinations = {
        "documents": "/batch",
        "goods": f"/batch/packet-review/{job_id}/surface" if job_id else None,
        "customs_decisions": f"/batch/review/{job_id}" if job_id else None,
        "declaration": f"/batch/workflow/{job_id}/declaration" if job_id else None,
    }
    step_elements = []
    for i, (key, label) in enumerate(steps):
        step = step_states.get(key)
        state = step.state.value if step is not None else (
            "active" if i == active_idx else "completed" if i < active_idx else "disabled"
        )
        enabled = step.enabled if step is not None else True
        if state == "active":
            dot_cls = "vibe-step-dot-active"
            text_cls = "vibe-step-text-active"
        elif state == "completed":
            dot_cls = "vibe-step-dot-completed"
            text_cls = "vibe-step-text-completed"
        elif state == "attention":
            dot_cls = "vibe-step-dot-attention"
            text_cls = "vibe-step-text-attention"
        else:
            dot_cls = "vibe-step-dot-pending"
            text_cls = "vibe-step-text-pending"

        step_elements.append(
            Div(
                Span(str(i + 1), cls=f"vibe-step-num {dot_cls}"),
                (
                    A(
                        label,
                        href=destinations[key],
                        cls=f"vibe-step-label {text_cls}",
                        aria_current="step" if key == active_key else None,
                    )
                    if destinations.get(key) and enabled and key != active_key
                    else Span(
                        label,
                        cls=(
                            f"vibe-step-label {text_cls} vibe-step-label-disabled"
                            if not enabled
                            else f"vibe-step-label {text_cls}"
                        ),
                        aria_current="step" if key == active_key else None,
                        aria_disabled="true" if not enabled else None,
                    )
                ),
                cls="d-flex align-items-center gap-2",
                data_workflow_stage=key,
                data_workflow_state=state,
            )
        )
        if i < len(steps) - 1:
            step_elements.append(Div(cls="vibe-step-line"))

    return Div(
        Div(
            A(
                I(cls="bi bi-arrow-left me-2"),
                t("chat.back"),
                href="/",
                cls="vibe-back-link",
            ),
            cls="workflow-back",
        ),
        Div(*step_elements, cls="vibe-stepper", role="navigation", aria_label="Batch workflow"),
        id="workflow-header",
        hx_swap_oob="true",
        cls="workflow-header d-flex align-items-center mb-8",
    )


def WorkflowIssueBanner(
    job: BatchJob,
    *,
    navigation: BatchWorkflowNavigation | None = None,
) -> object | None:
    """Render compact, source-linked action blockers without raw OCR content."""

    state = navigation or build_batch_workflow_navigation(job)
    if not state.issues:
        return None
    counts: dict[str, int] = {}
    for issue in state.issues:
        counts[issue.domain] = counts.get(issue.domain, 0) + 1
    domain_copy = " · ".join(
        f"{count} affect{'s' if count == 1 else ''} {domain}"
        for domain, count in sorted(counts.items())
    )
    continuation_copy = " · ".join(
        f"{domain} may continue" for domain in state.continuable_domains
    )
    return Div(
        Div(
            Strong(f"{state.issue_count} unresolved issue{'s' if state.issue_count != 1 else ''}"),
            Span(" · ", aria_hidden="true") if domain_copy else None,
            Span(domain_copy) if domain_copy else None,
            Span(" · ", aria_hidden="true") if continuation_copy else None,
            Span(continuation_copy) if continuation_copy else None,
            cls="small fw-semibold",
        ),
        A(
            "Resolve issues",
            href=f"/batch/packet-review/{job.job_id}/surface",
            cls="btn btn-sm btn-outline-secondary mt-2",
        ),
        cls="alert alert-warning d-flex justify-content-between align-items-center gap-3 mb-3",
        role="status",
        aria_live="polite",
        id="workflow-issue-banner",
    )


def WorkflowPrimaryAction(
    job: BatchJob,
    navigation: BatchWorkflowNavigation,
) -> object:
    """Render the one visible CTA and its exact resolution guidance."""

    action = navigation.primary_action
    issue_rows = [
        Li(_workflow_requirement_text(issue.message), cls="small")
        for issue in action.blockers
    ]
    button = (
        A(action.label, href=action.href, cls="btn btn-primary")
        if action.allowed
        else Button(
            action.label,
            type="button",
            cls="btn btn-primary",
            disabled="disabled",
            aria_disabled="true",
        )
    )
    return Div(
        button,
        Details(
            Summary(t("batch.workflow_view_details"), cls="small fw-semibold"),
            Div(
                Strong(
                    t("batch.workflow_requirements_remaining").format(
                        count=len(action.blockers)
                    ),
                    cls="small d-block mt-2",
                ),
                Ul(*issue_rows, cls="mb-2 ps-3") if issue_rows else None,
                cls="small",
            ),
            cls="mt-2",
        )
        if action.blockers
        else None,
        A(
            t("batch.workflow_resolve_issues"),
            href=action.href,
            cls="small mt-2 d-inline-block",
        )
        if action.blockers
        else None,
        cls="vibe-workflow-primary-action mb-3",
        data_workflow_primary_action=navigation.stage.value,
    )


_WORKFLOW_REQUIREMENT_METADATA = re.compile(r"\s*(?:Lines|Fields):.*$", re.IGNORECASE)


def _workflow_requirement_text(message: str) -> str:
    """Return reviewer-facing requirement copy without schema metadata."""

    return _WORKFLOW_REQUIREMENT_METADATA.sub("", message).strip()


def DeclarationWorkflowStage(job_id: str, job: BatchJob) -> object:
    """Render the business-facing declaration preparation stage."""

    navigation = build_batch_workflow_navigation(job, stage=BatchWorkflowStage.DECLARATION)
    return Div(
        WorkflowHeader(BatchWorkflowStage.DECLARATION.value, job_id=job_id, job=job),
        WorkflowIssueBanner(job, navigation=navigation),
        Div(
            H2("Declaration", cls="h4 mb-2"),
            P(
                "Review declaration readiness and create a draft snapshot only when all required decisions are complete.",
                cls="text-muted mb-3",
            ),
            WorkflowPrimaryAction(job, navigation),
            A("View source", href=f"/batch/packet-review/{job_id}/surface", cls="small"),
            cls="review-table-card p-4",
            id="declaration-workflow-stage",
        ),
        cls="workflow-content",
    )


def get_file_icon(filename: str) -> str:
    ext = filename.split(".")[-1].lower() if "." in filename else ""
    icons = {
        "pdf": "bi bi-file-earmark-pdf",
        "xlsx": "bi bi-file-earmark-spreadsheet",
        "xls": "bi bi-file-earmark-spreadsheet",
        "csv": "bi bi-file-earmark-text",
        "png": "bi bi-file-earmark-image",
        "jpg": "bi bi-file-earmark-image",
        "jpeg": "bi bi-file-earmark-image",
        "gif": "bi bi-file-earmark-image",
        "webp": "bi bi-file-earmark-image",
    }
    return icons.get(ext, "bi bi-file-earmark")


_OCR_MARKUP_ARTIFACT_RE = re.compile(r"</?[A-Za-z][^>]*>")
_OCR_ORPHAN_MARKUP_RE = re.compile(r"</[A-Za-z][^>]*>")


def _review_issue_display_label(issue: ReviewQueueIssue) -> str:
    """Return localized reviewer-facing issue labels."""

    labels = {
        ReviewQueueIssue.ALL: t("batch.issue_all"),
        ReviewQueueIssue.LOW_CONFIDENCE: t("batch.issue_low_confidence"),
        ReviewQueueIssue.BLOCKED_REGULATORY_RISK: t("batch.issue_regulatory_blocked"),
        ReviewQueueIssue.MISSING_ORIGIN_PROOF: t("batch.issue_missing_origin"),
        ReviewQueueIssue.MISSING_VALUATION_DATA: t("batch.issue_missing_valuation"),
        ReviewQueueIssue.DUTY_RATE_PENDING: t("batch.issue_duty_rate_pending"),
        ReviewQueueIssue.VALUATION_ASSUMPTION_REVIEW: t(
            "batch.issue_valuation_assumption_review"
        ),
        ReviewQueueIssue.DUPLICATE_PRODUCT: t("batch.issue_duplicate"),
    }
    return labels.get(issue, review_queue_issue_label(issue))


def _review_queue_status_label(status: ReviewQueueApprovalStatus) -> str:
    """Return a localized workflow filter label."""

    labels = {
        ReviewQueueApprovalStatus.BLOCKED: t("batch.workflow_blocked"),
        ReviewQueueApprovalStatus.NEEDS_REVIEW: t("batch.workflow_needs_review"),
        ReviewQueueApprovalStatus.READY: t("batch.workflow_ready"),
        ReviewQueueApprovalStatus.APPROVED: t("batch.workflow_approved"),
    }
    return labels.get(status, status.value.replace("_", " ").title())


def _status_token(value: object) -> str:
    """Return a normalized status token for enum or string values."""

    if hasattr(value, "value"):
        value = getattr(value, "value")
    elif hasattr(value, "name"):
        value = getattr(value, "name")
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _is_processing_item(item_data: dict[str, object]) -> bool:
    """Return whether a row still represents an in-flight processing item."""

    return _status_token(item_data.get("status")) in {"pending", "processing"}


def _workflow_state(
    item_data: dict[str, object],
    queue_row: BatchReviewQueueRow,
) -> tuple[str, str]:
    """Return a stable workflow key and localized label for one row."""

    if _is_intermediate_taric_code(item_data.get("taric_code")):
        return "blocked", t("batch.workflow_blocked")
    if bool(item_data.get("approved")):
        return "approved", t("batch.workflow_approved")
    if _is_processing_item(item_data):
        return "processing", t("batch.workflow_processing")
    if queue_row.approval_status == ReviewQueueApprovalStatus.BLOCKED:
        return "blocked", t("batch.workflow_blocked")
    clarification = item_data.get("clarification") or item_data.get("clarification_needed")
    if (
        queue_row.approval_status == ReviewQueueApprovalStatus.NEEDS_REVIEW
        or (clarification and item_data.get("resolution_status") != "resolved")
    ):
        return "needs_review", t("batch.workflow_needs_review")
    return "ready", t("batch.workflow_ready")


def _review_reason_labels(
    item_data: dict[str, object],
    queue_row: BatchReviewQueueRow,
) -> list[str]:
    """Return localized primary review reasons for one item."""

    reasons: list[str] = []
    clarification = item_data.get("clarification") or item_data.get("clarification_needed")
    if clarification and item_data.get("resolution_status") != "resolved":
        reasons.append(t("batch.review_reason_clarification"))
    for issue in queue_row.issue_keys:
        if issue == ReviewQueueIssue.VALUATION_ASSUMPTION_REVIEW:
            for label in _valuation_assumption_review_labels(item_data):
                if label not in reasons:
                    reasons.append(label)
            continue
        label = _humanize_snake_case_display(_review_issue_display_label(issue))
        if label not in reasons:
            reasons.append(label)
    if not reasons:
        reasons.append(
            t("batch.review_reason_approved")
            if bool(item_data.get("approved"))
            else t("batch.review_reason_ready")
        )
    return [_humanize_snake_case_display(reason) for reason in reasons]


def _valuation_assumption_review_labels(item_data: dict[str, object]) -> list[str]:
    """Return reviewer-facing labels for valuation assumptions needing review."""

    labels: list[str] = []
    for raw_assumption in _string_list(
        item_data.get("valuation_review_required_assumptions")
    ):
        key = _review_label_lookup_key(raw_assumption)
        if "unsplit freight" in key or "freight split" in key:
            labels.append(t("batch.valuation_assumption_unsplit_freight"))
        else:
            labels.append(_humanize_snake_case_display(raw_assumption))
    if not labels:
        labels.append(t("batch.issue_valuation_assumption_review"))
    return list(dict.fromkeys(label for label in labels if label))


def _review_focus_counts(items: list[object]) -> dict[str, int]:
    """Return compact counts for blocked, review, and ready queue states."""

    queue_rows = build_review_queue_rows(items)
    counts = {"blocked": 0, "needs_review": 0, "ready": 0}
    for idx, item in enumerate(items):
        item_data = _item_to_dict(item)
        workflow_key, _ = _workflow_state(item_data, queue_rows[idx])
        if workflow_key == "blocked":
            counts["blocked"] += 1
        elif workflow_key == "needs_review":
            counts["needs_review"] += 1
        else:
            counts["ready"] += 1
    return counts


def ReviewFocusSummary(items: list[object]) -> object:
    """Render the review-priority summary instead of raw model confidence."""

    counts = _review_focus_counts(items)
    metrics = (
        ("blocked", "bi bi-shield-exclamation", t("batch.summary_blocked"), counts["blocked"]),
        ("needs-review", "bi bi-search", t("batch.summary_needs_review"), counts["needs_review"]),
        ("ready", "bi bi-check-circle", t("batch.summary_ready"), counts["ready"]),
    )
    return Div(
        *[
            Span(
                I(cls=f"{icon} me-1"),
                f"{label} {count}",
                cls=f"summary-badge summary-badge-{tone}",
            )
            for tone, icon, label, count in metrics
        ],
        cls="d-flex gap-2 flex-wrap",
    )


def _ocr_review_flags(ocr_text: str) -> list[str]:
    """Return stable OCR quality flags for reviewer trust cues."""

    warnings: list[str] = []
    if _OCR_MARKUP_ARTIFACT_RE.search(ocr_text or ""):
        warnings.append("markup_artifacts")
    if _OCR_ORPHAN_MARKUP_RE.search(ocr_text or ""):
        warnings.append("orphan_markup")
    header_cells: list[str] = []
    for raw_line in (ocr_text or "").splitlines():
        line = raw_line.strip()
        if "|" not in line:
            continue
        cells = [cell.strip() for cell in line.split("|")[1:-1]]
        if len(cells) < 6:
            continue
        lowered_cells = [cell.casefold() for cell in cells]
        if any("description" in cell for cell in lowered_cells) and (
            any("hs" in cell or "taric" in cell or "commodity" in cell for cell in lowered_cells)
            or any("qty" in cell or "quantity" in cell for cell in lowered_cells)
        ):
            header_cells = lowered_cells
            continue
        if not header_cells:
            continue

        def column_index(*needles: str) -> int | None:
            for index, header in enumerate(header_cells):
                if any(needle in header for needle in needles):
                    return index
            return None

        hs_index = column_index("hs", "taric", "commodity")
        quantity_index = column_index("qty", "quantity")
        description_index = column_index("description")
        hs_code = cells[hs_index] if hs_index is not None and len(cells) > hs_index else ""
        quantity = (
            cells[quantity_index]
            if quantity_index is not None and len(cells) > quantity_index
            else ""
        )
        description = (
            cells[description_index]
            if description_index is not None and len(cells) > description_index
            else ""
        )
        if re.search(r"[A-Za-z]{2,}", hs_code) or (
            re.fullmatch(r"(?:19|20)\d{2}", quantity) and "vintage" in description.lower()
        ):
            warnings.append("table_alignment")
            break
    return warnings


def normalize_ocr_review_text(ocr_text: str) -> str:
    """Return the sanitized OCR text used for structured review and submission."""

    return DocumentReconciler().normalize_text(ocr_text or "")


def _ocr_review_warning_copy(flag: str) -> str:
    """Return localized copy for an OCR quality flag."""

    mapping = {
        "markup_artifacts": t("ocr.warning_markup_artifacts"),
        "orphan_markup": t("ocr.warning_orphan_markup"),
        "table_alignment": t("ocr.warning_table_alignment"),
    }
    return mapping.get(flag, t("ocr.warning_generic"))


def FlushAccordion(title: str, content_id: str, content, initially_open: bool = False):
    """Flush-style accordion (no outer border) per DESIGN.md Section 5.

    Ticket 2: White background, flush dividers, 14px Semi-Bold #0F172A titles,
    #64748B chevron, no double borders.
    """
    return render_flush_accordion(
        title,
        content_id,
        content,
        initially_open=initially_open,
        header_padding="flush",
    )


def _build_origin_assessment_accordion(job_id: str, idx: int, item_data: dict) -> object:
    """Build origin assessment accordion: dispatching country, proof of origin, agreement status."""
    dispatching_country = (
        item_data.get("dispatching_country") or item_data.get("origin_country") or "—"
    )
    proof_of_origin = _origin_proof_display_label(
        item_data.get("proof_of_origin") or item_data.get("origin_certificate_type")
    )
    agreement_conditions_met = item_data.get("agreement_conditions_met")
    preference_eligible = item_data.get("preference_eligible")
    origin_flow_status = item_data.get("origin_flow_status")
    origin_reasoning = _origin_reasoning_display(item_data)
    origin_evidence = _string_list(item_data.get("origin_evidence"))
    annex_warnings = [
        item for item in origin_evidence if "annex 22-01" in item.lower()
    ]
    certificate_warnings = [
        item
        for item in origin_evidence
        if "annex 22-02" in item.lower() or "certificate of origin" in item.lower()
    ]
    if _origin_reasoning_duplicates_warning(
        origin_reasoning,
        [*annex_warnings, *certificate_warnings],
    ):
        origin_reasoning = ""
    origin_diagnostics = [
        item
        for item in origin_evidence
        if item not in annex_warnings
        and item not in certificate_warnings
        and not _is_backend_reference(item)
    ]
    origin_proof_status = _render_origin_proof_status(item_data)
    origin_source_materials = _render_origin_source_materials(item_data)
    origin_review_payload = _origin_review_payload_from_text(
        item_data.get("clarification") or item_data.get("clarification_needed")
    )
    missing_information = _origin_missing_information(item_data)
    origin_proof_missing = _origin_proof_missing_for_data(item_data)

    if agreement_conditions_met is True or preference_eligible is True:
        conditions_indicator = Div(
            I(cls="bi bi-check-circle-fill", style="color:#166534; font-size:0.875rem; margin-right:0.5rem;"),
            Span(t("table.yes"), style="font-size:0.875rem; color:#166534; font-weight:500;"),
            cls="d-flex align-items-center",
        )
    elif agreement_conditions_met is False or preference_eligible is False:
        conditions_indicator = Div(
            I(cls="bi bi-x-circle-fill", style="color:#991B1B; font-size:0.875rem; margin-right:0.5rem;"),
            Span(t("table.no"), style="font-size:0.875rem; color:#991B1B; font-weight:500;"),
            cls="d-flex align-items-center",
        )
    else:
        conditions_indicator = Div(
            I(cls="bi bi-question-circle-fill", style="color:#64748B; font-size:0.875rem; margin-right:0.5rem;"),
            Span(t("table.status_pending"), style="font-size:0.875rem; color:#64748B; font-weight:500;"),
            cls="d-flex align-items-center",
        )

    accordion_content = Div(
        _origin_review_card(job_id, idx, origin_review_payload)
        if origin_review_payload
        else None,
        Div(
            I(cls="bi bi-exclamation-triangle-fill", style="font-size:0.875rem; margin-top:2px;"),
            Div(
                Div(
                    t("batch.annex_2201_review_required"),
                    style="font-size:0.875rem; font-weight:600; color:#854D0E; margin-bottom:0.25rem;",
                ),
                Ul(
                    *[
                        Li(_origin_diagnostic_display(warning), style="font-size:0.8125rem; color:#854D0E;")
                        for warning in annex_warnings
                    ],
                    style="padding-left:1rem; margin-bottom:0;",
                ),
            ),
            style="display:flex; gap:8px; background:#FEF9C3; color:#854D0E; border:1px solid #FDE047; border-radius:8px; padding:12px; margin-bottom:1rem;",
        )
        if annex_warnings
        else None,
        Div(
            I(cls="bi bi-file-earmark-text-fill", style="font-size:0.875rem; margin-top:2px;"),
            Div(
                Div(
                    t("batch.annex_2202_certificate_required"),
                    style="font-size:0.875rem; font-weight:600; color:#854D0E; margin-bottom:0.25rem;",
                ),
                Ul(
                    *[
                        Li(_origin_diagnostic_display(warning), style="font-size:0.8125rem; color:#854D0E;")
                        for warning in certificate_warnings
                    ],
                    style="padding-left:1rem; margin-bottom:0;",
                ),
            ),
            style="display:flex; gap:8px; background:#FEF9C3; color:#854D0E; border:1px solid #FDE047; border-radius:8px; padding:12px; margin-bottom:1rem;",
        )
        if certificate_warnings
        else None,
        Div(
            Div(t("batch.dispatching_country"), cls="vibe-origin-field-label"),
            Div(dispatching_country, cls="vibe-origin-field-value"),
            cls="vibe-origin-field",
        ),
        Div(
            Div(t("batch.proof_of_origin_presented"), cls="vibe-origin-field-label"),
            Div(proof_of_origin, cls="vibe-origin-field-value"),
            cls="vibe-origin-field",
        ),
        Div(
            Div(t("batch.agreement_conditions_met"), cls="vibe-origin-field-label"),
            conditions_indicator,
            cls="vibe-origin-field",
        ),
        Div(
            Div(t("batch.origin_flow_status"), cls="vibe-origin-field-label"),
            Div(
                _origin_flow_status_label(origin_flow_status, item_data),
                cls="vibe-origin-field-value",
            ),
            cls="vibe-origin-field",
        ) if origin_flow_status else None,
        Div(
            Div(t("batch.origin_reasoning"), cls="vibe-origin-field-label"),
            Div(str(origin_reasoning), cls="vibe-origin-field-value"),
            cls="vibe-origin-field",
        ) if origin_reasoning else None,
        Div(
            Div(t("batch.missing_information"), cls="vibe-origin-field-label"),
            Ul(
                *[Li(item) for item in missing_information],
                cls="vibe-origin-list",
            ),
            _origin_supplemental_upload_panel(job_id, idx),
            cls="vibe-origin-field",
        ) if missing_information else None,
        _origin_supplemental_upload_panel(job_id, idx)
        if origin_proof_missing and not missing_information
        else None,
        Div(
            origin_proof_status,
            cls="vibe-origin-field",
        ) if origin_proof_status else None,
        Div(
            Div(t("batch.origin_evidence_diagnostics"), cls="vibe-origin-field-label"),
            Ul(
                *[Li(_origin_diagnostic_display(item)) for item in origin_diagnostics],
                cls="vibe-origin-list",
            ),
            cls="vibe-origin-field",
        ) if origin_diagnostics else None,
        Div(
            origin_source_materials,
            cls="vibe-origin-field",
        ) if origin_source_materials else None,
        cls="vibe-origin-assessment-content",
    )

    return FlushAccordion(
        t("panel.origin_assessment"),
        "origin-assessment-accordion",
        accordion_content,
        initially_open=False,
    )


def _classification_confidence_state(item_data: dict[str, object]) -> str:
    """Return the reviewer-facing classification confidence state for UI surfaces."""

    if bool(item_data.get("user_edited")):
        return "manual"
    if bool(item_data.get("classification_candidate_confirmed")):
        return "confirmed"
    confidence = item_data.get("classification_confidence") or "medium"
    if hasattr(confidence, "name"):
        return str(confidence.name).lower()
    if hasattr(confidence, "value"):
        return str(confidence.value).lower()
    return str(confidence or "medium").lower()


def _reviewer_confidence_explanation(confidence_key: str) -> dict[str, object]:
    """Return localized confidence explanation for reviewer-owned classifications."""

    if confidence_key == "manual":
        return {
            "display_title": t("batch.action_audit_title"),
            "source": "reviewer",
            "calibrated_meaning": t("batch.manual_confidence_meaning"),
            "explanation": t("batch.manual_confidence_explanation"),
            "downgrade_reasons": [],
        }
    return {
        "display_title": t("batch.classification_status_title"),
        "source": "reviewer",
        "calibrated_meaning": t("batch.confirmed_confidence_meaning"),
        "explanation": t("batch.confirmed_confidence_explanation"),
        "downgrade_reasons": [],
    }


def _workbench_with_reviewer_confidence(
    workbench: dict[str, object],
    item_data: dict[str, object],
) -> dict[str, object]:
    """Overlay reviewer-owned confidence state onto raw workbench data."""

    confidence_key = _classification_confidence_state(item_data)
    if confidence_key not in {"manual", "confirmed"}:
        return workbench
    reviewer_workbench = dict(workbench)
    reviewer_workbench["confidence"] = confidence_key
    reviewer_workbench["confidence_explanation"] = _reviewer_confidence_explanation(
        confidence_key
    )
    reviewer_workbench["review_actions"] = []
    reviewer_workbench["can_advance_to_taric_enrichment"] = True
    return reviewer_workbench


def _classification_missing_attributes(item_data: dict[str, object]) -> list[str]:
    """Return specific classification facts missing from confidence evidence."""

    raw_workbench = item_data.get("classification_workbench")
    workbench = _item_to_dict(raw_workbench)
    confidence_explanation = _item_to_dict(workbench.get("confidence_explanation"))
    candidate_values = (
        item_data.get("missing_classification_attributes"),
        item_data.get("classification_missing_attributes"),
        workbench.get("missing_classification_attributes"),
        confidence_explanation.get("missing_classification_attributes"),
    )
    for value in candidate_values:
        attributes = [attribute.strip() for attribute in _string_list(value) if attribute.strip()]
        if attributes:
            return list(dict.fromkeys(attributes))
    return []


def _workbench_with_classification_metadata(
    workbench: dict[str, object],
    item_data: dict[str, object],
) -> dict[str, object]:
    """Overlay reviewer state and structured confidence details onto workbench data."""

    normalized = _workbench_with_reviewer_confidence(workbench, item_data)
    confidence_key = str(normalized.get("confidence") or "").lower()
    if confidence_key in {"manual", "confirmed"}:
        return normalized

    missing_attributes = _classification_missing_attributes(item_data)
    if not missing_attributes:
        return normalized

    enriched = dict(normalized)
    enriched["missing_classification_attributes"] = missing_attributes
    confidence_explanation = _item_to_dict(enriched.get("confidence_explanation"))
    if confidence_explanation:
        confidence_explanation = dict(confidence_explanation)
        confidence_explanation["missing_classification_attributes"] = missing_attributes
        enriched["confidence_explanation"] = confidence_explanation
    return enriched


def _classification_workbench_data(item_data: dict[str, object]) -> dict[str, object]:
    """Return declaration classification workbench data for an item."""

    raw_workbench = item_data.get("classification_workbench")
    if isinstance(raw_workbench, dict):
        return _workbench_with_classification_metadata(raw_workbench, item_data)
    model_dump = getattr(raw_workbench, "model_dump", None)
    if callable(model_dump):
        return _workbench_with_classification_metadata(
            cast("dict[str, object]", model_dump()),
            item_data,
        )

    taric_code = _text_value(item_data, "taric_code")
    if not taric_code or taric_code == "N/A":
        return {}

    candidates: list[dict[str, object]] = [
        {
            "rank": 1,
            "taric_code": taric_code,
            "duty_rate": item_data.get("duty_rate"),
            "regulatory_exposure": _candidate_regulatory_exposure_text(item_data),
            "bti_references": _string_list(item_data.get("bti_references")),
            "ecj_references": _ecj_references_from_item_data(item_data),
            "additional_codes": _additional_codes_from_data(
                item_data.get("additional_codes"),
                item_data=item_data,
            ),
            "description": _text_value_any(item_data, "taric_description", "description"),
            "source": "model_primary",
            "reasoning": _text_value(item_data, "classification_reasoning"),
            "selected": True,
        }
    ]
    alternatives = item_data.get("alternatives")
    if isinstance(alternatives, list):
        for raw_alternative in alternatives:
            alternative = _item_to_dict(raw_alternative)
            code = _text_value(alternative, "code")
            if not code:
                continue
            candidates.append(
                {
                    "rank": len(candidates) + 1,
                    "taric_code": code,
                    "description": _text_value(alternative, "description"),
                    "source": "model_alternative",
                    "reasoning": _text_value(alternative, "reason_rejected"),
                    "selected": False,
                }
            )
    reviewer_candidate_code = _text_value(item_data, "reviewer_candidate_code")
    reviewer_candidate_description = _text_value(item_data, "reviewer_candidate_description")
    reviewer_candidate_reasoning = _text_value(item_data, "reviewer_candidate_reasoning")
    if reviewer_candidate_code:
        candidates.append(
            {
                "rank": len(candidates) + 1,
                "taric_code": reviewer_candidate_code,
                "description": reviewer_candidate_description
                or t("batch.reviewer_supplied_classification_candidate"),
                "source": "reviewer_supplied",
                "reasoning": reviewer_candidate_reasoning,
                "selected": False,
            }
        )

    confidence = _classification_confidence_state(item_data)
    review_actions: list[dict[str, object]] = []
    if confidence in {"low", "medium"}:
        review_actions.append(
            {
                "label": t("batch.review_classification_confidence"),
                "reason": _text_value_any(
                    item_data,
                    "confidence_reasoning",
                    "clarification_needed",
                    "classification_reasoning",
                )
                or t("batch.confirm_classification_before_approval"),
                "blocking": confidence == "low",
            }
        )
    confidence_explanation = (
        _reviewer_confidence_explanation(confidence)
        if confidence in {"manual", "confirmed"}
        else build_confidence_explanation(
            domain="classification",
            label=confidence,
            explanation=_text_value(item_data, "confidence_reasoning"),
            downgrade_reasons=_classification_confidence_downgrade_reasons(item_data),
            source="mixed",
        ).model_dump()
    )
    missing_attributes = (
        []
        if confidence in {"manual", "confirmed"}
        else _classification_missing_attributes(item_data)
    )
    if missing_attributes:
        confidence_explanation["missing_classification_attributes"] = missing_attributes
    return {
        "candidates": candidates,
        "confidence": confidence,
        "confidence_reasoning": _text_value(item_data, "confidence_reasoning"),
        "missing_classification_attributes": missing_attributes,
        "confidence_explanation": confidence_explanation,
        "gir_reasoning": _text_value(item_data, "classification_reasoning"),
        "legal_notes": _string_list(item_data.get("legal_notes")),
        "ecj_references": _ecj_references_from_item_data(item_data),
        "review_actions": review_actions,
        "can_advance_to_taric_enrichment": not review_actions and not _classification_confirmation_missing_for_data(item_data),
    }


def _candidate_regulatory_exposure_text(item_data: dict[str, object]) -> str:
    """Return compact regulatory exposure text for a candidate."""

    risks = _measure_risks_from_data(item_data.get("measure_risks"))
    warnings = _string_list(item_data.get("regulatory_warnings"))
    if risks:
        categories = _dedupe_strings([str(risk.risk_category).replace("_", "/") for risk in risks])
        return f"{len(risks)} exposure(s): {', '.join(categories)}"
    if warnings:
        return "; ".join(warnings[:2])
    return ""


def _candidate_regulatory_exposure_is_surfaceable(value: object) -> bool:
    """Return whether a candidate has meaningful regulatory exposure copy."""

    text = _review_value_text(value)
    if not text:
        return False
    key = _review_label_lookup_key(text)
    return key not in {
        "no regulatory exposure surfaced.",
        "no regulatory exposure surfaced",
        "no surfaced regulatory exposure",
        "няма изведена регулаторна експозиция.",
        "няма изведена регулаторна експозиция",
    }


def _classification_confidence_downgrade_reasons(item_data: dict[str, object]) -> list[str]:
    """Return confidence downgrade reasons scoped to classification only."""

    classification_reasons = _string_list(
        item_data.get("classification_missing_information")
        or item_data.get("classification_downgrade_reasons")
    )
    if classification_reasons:
        return classification_reasons

    excluded_terms = (
        "country of origin",
        "customs value",
        "duty",
        "freight",
        "incoterm",
        "insurance",
        "invoice",
        "landed cost",
        "origin",
        "partner country",
        "preferential",
        "transport",
        "valuation",
        "value",
    )
    scoped_reasons: list[str] = []
    for reason in _string_list(item_data.get("missing_information")):
        key = _review_label_lookup_key(reason)
        if not any(term in key for term in excluded_terms):
            scoped_reasons.append(reason)
    return scoped_reasons


def _classification_confirmation_missing_for_data(item_data: dict[str, object]) -> bool:
    """Return whether candidate confirmation blocks item approval."""

    confirmed = bool(item_data.get("classification_candidate_confirmed"))
    if confirmed:
        return False

    raw_workbench = item_data.get("classification_workbench")
    workbench = _item_to_dict(raw_workbench) if raw_workbench is not None else {}
    if workbench:
        confirmation = _item_to_dict(workbench.get("confirmation"))
        if str(confirmation.get("status") or "").lower() == "confirmed":
            return False

    requires_confirmation = bool(item_data.get("taric_code"))
    return requires_confirmation and not confirmed


def _classification_confirmation_blocker_text(item_data: dict[str, object]) -> str:
    """Return approval blocker text for missing classification confirmation."""

    return t("batch.classification_confirmation_required")


def _has_origin_country_value(item_data: dict[str, object]) -> bool:
    """Return whether the item has a reviewer-usable origin country value."""

    origin_country = _review_value_text(item_data.get("origin_country")).upper()
    return bool(origin_country and origin_country not in {"N/A", "—", "-"})


def _origin_physical_acknowledged_for_data(item_data: dict[str, object]) -> bool:
    """Return whether the reviewer accepted physical proof responsibility."""

    acknowledgement = _item_to_dict(item_data.get("origin_proof_acknowledgement"))
    if acknowledgement and bool(acknowledgement.get("filing_ready_override")):
        return True
    return bool(item_data.get("origin_proof_risk_acknowledged"))


def _origin_extracted_proof_for_data(item_data: dict[str, object]) -> bool:
    """Return whether uploaded digital proof produced usable extracted facts."""

    for raw_attachment in _object_list(item_data.get("origin_evidence_attachments")):
        attachment = _item_to_dict(raw_attachment)
        if str(attachment.get("extraction_status") or "").lower() == "extracted":
            return True
    return False


def _origin_legacy_evidence_material(item_data: dict[str, object]) -> bool:
    """Return whether legacy evidence/citation strings describe usable proof."""

    attachment_filenames: set[str] = set()
    for raw_attachment in _object_list(item_data.get("origin_evidence_attachments")):
        attachment = _item_to_dict(raw_attachment)
        filename = _review_value_text(attachment.get("filename"))
        if filename:
            attachment_filenames.add(Path(filename).name)

    for line in _string_list(item_data.get("origin_evidence")):
        if _is_backend_reference(line):
            continue
        key = line.lower()
        if key.startswith("digital origin evidence attached:") and any(
            marker in key
            for marker in ("status=failed", "status=no_structured_facts", "status=conflict")
        ):
            continue
        if key.startswith("no structured origin facts"):
            continue
        return True
    for citation in _string_list(item_data.get("origin_citations")):
        if _is_backend_reference(citation):
            continue
        if Path(citation).name not in attachment_filenames:
            return True
    return False


def _origin_has_proof_material(item_data: dict[str, object]) -> bool:
    """Return whether the row has digital proof or an explicit physical acknowledgement."""

    return bool(
        _origin_physical_acknowledged_for_data(item_data)
        or _origin_extracted_proof_for_data(item_data)
        or _origin_legacy_evidence_material(item_data)
    )


def _origin_missing_information(item_data: dict[str, object]) -> list[str]:
    """Return missing-information rows that belong only to Origin."""

    origin_present = _has_origin_country_value(item_data)
    proof_acknowledged = _origin_physical_acknowledged_for_data(item_data)
    raw_values = _string_list(
        item_data.get("origin_missing_information")
        or item_data.get("missing_information")
    )
    valuation_markers = (
        "customs value",
        "duty",
        "freight",
        "incoterm",
        "insurance",
        "invoice value",
        "landed cost",
        "митническа ставка",
        "митническата стойност",
    )
    origin_markers = (
        "certificate",
        "country of origin",
        "direct transport",
        "exporter",
        "origin",
        "partner country",
        "proof",
        "rex",
        "statement on origin",
        "supplier declaration",
        "доказателство",
        "държава на произход",
        "произход",
    )
    labels: list[str] = []
    for value in raw_values:
        key = _review_label_lookup_key(value)
        if any(marker in key for marker in valuation_markers):
            continue
        if origin_present and any(
            marker in key
            for marker in (
                "country of origin",
                "origin country",
                "partner country",
                "държава на произход",
            )
        ):
            continue
        if any(marker in key for marker in origin_markers):
            if proof_acknowledged and (
                "origin evidence" in key
                or "proof of origin" in key
                or "statement on origin" in key
                or "certificate of origin" in key
                or "доказателство" in key
            ):
                continue
            labels.append(
                t("batch.doc_type_proof_of_origin")
                if (
                    "origin evidence" in key
                    or "proof of origin" in key
                    or "statement on origin" in key
                    or "certificate of origin" in key
                    or "доказателство" in key
                )
                else _humanize_snake_case_display(value)
            )

    if (
        not proof_acknowledged
        and (
            item_data.get("requires_proof_review")
            or item_data.get("origin_review_required")
            or (
                _string_list(item_data.get("required_documents"))
                and not _origin_has_proof_material(item_data)
            )
        )
    ):
        labels.append(t("batch.doc_type_proof_of_origin"))

    return list(dict.fromkeys(label for label in labels if label))


def _origin_proof_display_label(value: object) -> str:
    """Return reviewer-facing proof/treatment evidence label."""

    text = _review_value_text(value)
    if not text:
        return "—"
    key = _review_label_lookup_key(text)
    if key in {
        "certificate_of_origin",
        "certificate of origin",
        "certificat origin",
    }:
        return t("batch.origin_certificate_country_only")
    if key in {"atr", "a tr"}:
        return _origin_localized_display_text(
            "A.TR movement/free-circulation evidence; not product-origin proof."
        )
    return _humanize_snake_case_display(text)


def _origin_treatment_choice_pending(item_data: dict[str, object]) -> bool:
    """Return whether unresolved origin state is a treatment-choice issue."""

    values = [
        *_string_list(item_data.get("origin_missing_information")),
        *_string_list(item_data.get("missing_information")),
        *_string_list(item_data.get("origin_evidence")),
    ]
    if not values:
        return False
    joined = " ".join(_review_label_lookup_key(value) for value in values)
    has_choice_prompt = (
        "agreement_selection" in joined
        or (
            "preferential agreement" in joined
            and ("a.tr" in joined or "a tr" in joined or "customs union" in joined)
        )
    )
    if not has_choice_prompt:
        return False
    return _has_origin_country_value(item_data) or _origin_has_proof_material(item_data)


def _origin_proof_missing_for_data(item_data: dict[str, object]) -> bool:
    """Return whether the line still lacks digital proof of origin."""

    if _origin_physical_acknowledged_for_data(item_data):
        return False
    missing = " ".join(_string_list(item_data.get("missing_information"))).lower()
    has_proof_marker = any(
        marker in missing
        for marker in (
            "origin evidence",
            "proof of origin",
            "statement on origin",
            "certificate of origin",
            "доказателство за произход",
        )
    )
    return bool(
        item_data.get("requires_proof_review")
        or item_data.get("origin_review_required")
        or has_proof_marker
        or (
            _string_list(item_data.get("required_documents"))
            and not _origin_has_proof_material(item_data)
        )
    )


def _origin_reasoning_display(item_data: dict[str, object]) -> str:
    """Return origin reasoning after removing stale country-required copy."""

    reasoning = _review_value_text(item_data.get("origin_reasoning"))
    if not reasoning:
        return ""
    key = _review_label_lookup_key(reasoning)
    if _has_origin_country_value(item_data) and (
        "partner country" in key
        or "country of origin" in key
        or "origin country" in key
    ) and "required" in key:
        return ""
    if (
        "partner country" in key
        and "required" in key
        and "agreement" in key
    ):
        return t("batch.origin_partner_country_required_reason")
    return _origin_localized_display_text(reasoning)


def _origin_reasoning_duplicates_warning(
    reasoning: str,
    warnings: list[str],
) -> bool:
    """Return whether origin reasoning repeats an already rendered warning."""

    if not reasoning:
        return False
    reasoning_key = _review_label_lookup_key(reasoning)
    return any(
        reasoning_key == _review_label_lookup_key(_origin_localized_display_text(warning))
        for warning in warnings
    )


def _origin_localized_display_text(value: object) -> str:
    """Return localized origin copy for common backend English summaries."""

    text = _humanize_snake_case_display(value)
    if not text or get_lang() != "bg":
        return text
    key = _review_label_lookup_key(text)
    if key.startswith("missing evidence for"):
        if (
            "preferential agreement" in key
            and ("a.tr" in key or "a tr" in key or "customs union" in key)
        ):
            return t("batch.origin_treatment_choice_needed")
        suffix = text.split(":", 1)[1].strip() if ":" in text else ""
        suffix = _origin_localized_display_text(suffix)
        return f"Липсващо доказателство за: {suffix}" if suffix else "Липсващо доказателство"
    if (
        "select a preferential agreement" in key
        and ("a.tr" in key or "a tr" in key or "customs union" in key)
    ):
        return t("batch.origin_treatment_choice_needed")
    if "select a preferential agreement" in key and "a.tr customs union treatment" in key:
        return (
            "Изберете преференциално споразумение, изберете митнически режим A.TR "
            "за митнически съюз или отбележете, че няма преференциална претенция. "
            "Общ сертификат за произход подкрепя само държавата на произход; сам по себе си "
            "не доказва преференциален произход."
        )
    if "a.tr movement/free circulation evidence" in key and "not product origin proof" in key:
        return (
            "A.TR е доказателство за движение/свободно обращение; "
            "не доказва произхода на продукта."
        )
    if "choose a preferential agreement" in key:
        return "Изберете преференциално споразумение."
    return text


def _origin_diagnostic_display(value: object) -> str:
    """Return localized display copy for origin diagnostic evidence."""

    if _is_backend_reference(value):
        return ""
    raw_text = _review_value_text(value)
    text = (
        raw_text
        if re.search(r"\.[A-Za-z0-9]{2,5}\b", raw_text)
        else _humanize_snake_case_display(value)
    )
    if not text:
        return ""
    key = text.strip().lower()
    lookup_key = _review_label_lookup_key(text)
    if (
        (
            lookup_key.startswith("missing evidence for")
            or "select a preferential agreement" in lookup_key
            or "choose a preferential agreement" in lookup_key
        )
        and ("a.tr" in lookup_key or "a tr" in lookup_key or "customs union" in lookup_key)
    ):
        return t("batch.origin_treatment_choice_needed")
    prefix_map = {
        "claimed origin country:": t("batch.country_of_origin"),
        "country of dispatch:": t("batch.dispatching_country"),
        "exporter country:": t("batch.origin_exporter_country"),
        "direct transport hint:": t("batch.origin_direct_transport_hint"),
        "bom component:": t("batch.origin_bom_component"),
    }
    for prefix, label in prefix_map.items():
        if key.startswith(prefix):
            suffix = text[len(prefix) :].strip()
            return f"{label}: {suffix}" if suffix else label
    return _origin_localized_display_text(text)


def _origin_flow_status_label(
    value: object,
    item_data: dict[str, object] | None = None,
) -> str:
    """Return localized display label for origin flow status."""

    status = _review_label_lookup_key(_review_value_text(value))
    if (
        item_data is not None
        and status in {"missing evidence", "requires more info", "requires input"}
        and _origin_treatment_choice_pending(item_data)
    ):
        return t("batch.origin_status_treatment_choice_pending")
    labels = {
        "conditions met need proof": t("batch.origin_status_conditions_need_proof"),
        "proof required": t("batch.origin_status_proof_required"),
        "review required": t("batch.origin_status_review_required"),
        "likely qualifies": t("status.likely_qualifies"),
        "likely does not qualify": t("status.likely_not_qualifies"),
    }
    return labels.get(status, _humanize_snake_case_display(value))


def _origin_citation_has_specific_excerpt(citation: object) -> bool:
    """Return whether a citation has a real quoted excerpt, not only a filename."""

    mapping = _item_to_dict(citation)
    if not mapping:
        text = _review_value_text(citation)
        return bool(
            text
            and not _is_filename_reference(text)
            and not _is_backend_reference(text)
            and len(text) > 24
        )
    excerpt = _mapping_text(mapping, "excerpt", "text", "rule_text", "summary", "detail")
    if not excerpt or _is_filename_reference(excerpt) or _is_backend_reference(excerpt):
        return False
    anchors = {
        _mapping_text(mapping, "citation_anchor", "citation", "reference", "document_ref"),
        _mapping_text(mapping, "title", "label", "source", "document", "name"),
        _mapping_text(mapping, "official_url_or_path", "path", "document_path", "url_or_path"),
    }
    return excerpt not in anchors and len(excerpt) > 12


def _origin_document_references(item_data: dict[str, object]) -> list[str]:
    """Return consolidated origin document references from citations and evidence."""

    refs: list[str] = []
    for raw_attachment in _object_list(item_data.get("origin_evidence_attachments")):
        attachment = _item_to_dict(raw_attachment)
        filename = _review_value_text(attachment.get("filename"))
        if filename:
            refs.append(Path(filename).name)
    for value in [
        *_object_list(item_data.get("origin_citations")),
        *_object_list(item_data.get("origin_evidence")),
    ]:
        mapping = _item_to_dict(value)
        candidates = (
            (
                _mapping_text(
                    mapping,
                    "citation_anchor",
                    "citation",
                    "document_ref",
                    "document",
                    "filename",
                    "source",
                    "path",
                    "document_path",
                    "excerpt",
                ),
            )
            if mapping
            else (_review_value_text(value),)
        )
        for candidate in candidates:
            if _is_backend_reference(candidate):
                continue
            if _is_filename_reference(candidate):
                refs.append(Path(candidate).name)
                continue
            refs.extend(_filename_reference_tokens(candidate))
    return list(dict.fromkeys(refs))


def _render_origin_proof_status(item_data: dict[str, object]) -> object | None:
    """Render structured Origin proof state without implying digital validation."""

    acknowledgement = _item_to_dict(item_data.get("origin_proof_acknowledgement"))
    attachments = [
        _item_to_dict(raw_attachment)
        for raw_attachment in _object_list(item_data.get("origin_evidence_attachments"))
    ]
    cards: list[object] = []
    if acknowledgement and bool(acknowledgement.get("filing_ready_override")):
        cards.append(
            Div(
                Div(
                    I(cls="bi bi-file-earmark-check"),
                    Span(t("batch.origin_physical_proof_acknowledged")),
                    cls="vibe-origin-proof-card-title",
                ),
                Div(
                    t("batch.origin_physical_proof_not_digital"),
                    cls="vibe-origin-proof-card-copy",
                ),
                Div(
                    _review_value_text(acknowledgement.get("acknowledgement_id")),
                    cls="vibe-origin-proof-card-meta",
                )
                if acknowledgement.get("acknowledgement_id")
                else None,
                cls="vibe-origin-proof-card vibe-origin-proof-card-physical",
            )
        )

    for attachment in attachments:
        filename = _review_value_text(attachment.get("filename"))
        status = str(attachment.get("extraction_status") or "").lower()
        status_label = (
            t("batch.origin_digital_proof_extracted")
            if status == "extracted"
            else t("batch.origin_digital_proof_needs_review")
        )
        meta_lines: list[str] = []
        extracted_origin = _review_value_text(attachment.get("extracted_origin_country"))
        proof_type = _review_value_text(attachment.get("proof_type"))
        if extracted_origin:
            meta_lines.append(f"{t('batch.origin_attachment_extracted_origin')}: {extracted_origin}")
        if proof_type:
            meta_lines.append(f"{t('batch.origin_attachment_proof_type')}: {proof_type}")
        cards.append(
            Div(
                Div(
                    I(cls="bi bi-paperclip"),
                    Span(filename or t("batch.origin_documents")),
                    cls="vibe-origin-proof-card-title",
                ),
                Div(status_label, cls="vibe-origin-proof-card-copy"),
                Ul(
                    *[Li(line) for line in meta_lines if line.strip()],
                    cls="vibe-origin-list",
                ),
                cls="vibe-origin-proof-card",
            )
        )

    if not cards:
        return None
    return Div(
        Div(t("batch.origin_proof_status"), cls="vibe-origin-field-label"),
        Div(*cards, cls="vibe-origin-proof-card-list"),
        cls="vibe-origin-proof-status",
    )


def _render_origin_source_materials(item_data: dict[str, object]) -> object | None:
    """Render useful origin source material without duplicate filename-only cards."""

    document_refs = _origin_document_references(item_data)
    quote_citations = [
        citation
        for citation in _object_list(item_data.get("origin_citations"))
        if _origin_citation_has_specific_excerpt(citation)
    ]
    cards = _render_batch_source_cards(
        quote_citations,
        default_source_family="origin_treaty",
        default_title=t("batch.origin_citation"),
    )
    if not document_refs and not cards:
        return None
    return Div(
        Div(
            Div(t("batch.origin_documents"), cls="vibe-origin-source-title"),
            Ul(
                *[
                    Li(
                        I(cls="bi bi-paperclip"),
                        Span(ref),
                        cls="vibe-origin-document-row",
                    )
                    for ref in document_refs
                ],
                cls="vibe-origin-document-list",
            )
            if document_refs
            else None,
            cls="vibe-origin-document-block",
        )
        if document_refs
        else None,
        Div(
            Div(t("batch.origin_citations"), cls="vibe-origin-source-title"),
            cards,
            cls="vibe-origin-citation-block",
        )
        if cards
        else None,
        cls="vibe-origin-source-materials",
    )


def _origin_supplemental_upload_panel(
    job_id: str,
    idx: int,
    *,
    show_all_scope: bool = True,
) -> object:
    """Render supplemental origin-proof upload controls for one line."""

    modal_id = f"origin-upload-modal-{job_id}-{idx}"
    form_id = f"origin-upload-form-{job_id}-{idx}"
    file_input_id = f"origin-evidence-file-{job_id}-{idx}"
    file_name_id = f"origin-evidence-file-name-{job_id}-{idx}"
    submit_id = f"origin-evidence-submit-{job_id}-{idx}"
    no_file_label = json.dumps(t("batch.no_file_chosen"), ensure_ascii=False)
    close_script = (
        f"const modal=document.getElementById('{modal_id}');"
        "if(modal){modal.hidden=true;modal.classList.remove('is-open');}"
    )
    open_script = (
        f"const modal=document.getElementById('{modal_id}');"
        "if(modal){modal.hidden=false;modal.classList.add('is-open');}"
    )
    return Div(
        Button(
            I(cls="bi bi-plus-lg"),
            t("batch.upload_origin_proof"),
            type="button",
            cls="vibe-origin-secondary-action",
            onclick=open_script,
        ),
        Div(
            Div(cls="vibe-origin-modal-backdrop", onclick=close_script),
            Div(
                Div(
                    H6(t("batch.upload_origin_proof"), cls="vibe-origin-modal-title"),
                    Button(
                        I(cls="bi bi-x-lg"),
                        type="button",
                        cls="vibe-origin-modal-close",
                        aria_label=t("btn.cancel"),
                        onclick=close_script,
                    ),
                    cls="vibe-origin-modal-header",
                ),
                P(t("batch.origin_upload_scope_prompt"), cls="vibe-origin-modal-copy"),
                Form(
                    Div(
                        Label(
                            Span(t("batch.choose_file"), cls="vibe-origin-file-button"),
                            Input(
                                type="file",
                                id=file_input_id,
                                name="origin_evidence_file",
                                required=True,
                                cls="vibe-origin-file-input-native",
                                onchange=(
                                    f"const label=document.getElementById('{file_name_id}');"
                                    "if(label){label.textContent=this.files&&this.files[0]"
                                    f"?this.files[0].name:{no_file_label};}}"
                                ),
                            ),
                            cls="vibe-origin-file-picker",
                        ),
                        Span(
                            t("batch.no_file_chosen"),
                            id=file_name_id,
                            cls="vibe-origin-file-name",
                        ),
                        cls="vibe-origin-file-control",
                    ),
                    Div(
                        Label(
                            Input(type="radio", name="scope", value="item", checked=True),
                            Span(t("batch.origin_upload_scope_item")),
                            cls="vibe-origin-radio-row",
                        ),
                        Label(
                            Input(type="radio", name="scope", value="all_missing_origin"),
                            Span(t("batch.origin_upload_scope_all")),
                            cls="vibe-origin-radio-row",
                        )
                        if show_all_scope
                        else None,
                        cls="vibe-origin-radio-group",
                    ),
                    Div(
                        Button(
                            t("btn.cancel"),
                            type="button",
                            cls="vibe-batch-action-btn vibe-batch-action-ghost",
                            onclick=close_script,
                        ),
                        Button(
                            t("batch.attach_origin_proof"),
                            id=submit_id,
                            type="submit",
                            cls="vibe-batch-action-btn vibe-batch-action-outline",
                            data_batch_loading_button="true",
                            data_loading_label=t("batch.analyzing_origin_document"),
                        ),
                        cls="vibe-origin-modal-actions",
                    ),
                    id=form_id,
                    data_batch_loading_form="true",
                    hx_post=f"/batch/item/{job_id}/{idx}/origin-evidence",
                    hx_encoding="multipart/form-data",
                    hx_target="#detail-panel-container",
                    hx_swap="outerHTML",
                ),
                cls="vibe-origin-modal-card",
                role="dialog",
                aria_modal="true",
                aria_label=t("batch.upload_origin_proof"),
            ),
            id=modal_id,
            cls="vibe-origin-modal",
            hidden=True,
        ),
        cls="vibe-origin-upload-panel",
    )


def _origin_review_payload_from_text(text: object) -> dict[str, object] | None:
    """Return a structured origin-review payload from JSON clarification text.

    Args:
        text: Clarification text that may contain a serialized JSON object.

    Returns:
        Parsed origin-review payload when the expected keys are present.
    """

    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    expected_keys = {"agreement", "explanation", "rule_applied", "required_evidence", "next_steps"}
    if not expected_keys.intersection(payload):
        return None
    return cast("dict[str, object]", payload)


def _origin_review_card(job_id: str, idx: int, payload: dict[str, object]) -> object:
    """Render a parsed origin-review card as structured review copy."""

    required_evidence = _string_list(payload.get("required_evidence"))
    evidence_text = ", ".join(required_evidence) if required_evidence else "—"
    agreement = _review_value_text(payload.get("agreement")) or t("panel.origin_assessment")
    explanation = _review_value_text(payload.get("explanation")) or "—"
    rule_applied = _review_value_text(payload.get("rule_applied")) or "—"
    next_steps = _review_value_text(payload.get("next_steps")) or "—"

    return Div(
        Div(
            Div(agreement, cls="vibe-origin-review-title"),
            P(explanation, cls="vibe-origin-review-description"),
            Div(
                Span(t("batch.rule_applied"), cls="vibe-origin-review-label"),
                Span(rule_applied, cls="vibe-origin-review-value"),
                cls="vibe-origin-review-row",
            ),
            Div(
                Span(t("batch.required_evidence"), cls="vibe-origin-review-label"),
                Span(evidence_text, cls="vibe-origin-review-value"),
                cls="vibe-origin-review-row",
            ),
            Div(
                Span(t("batch.next_steps"), cls="vibe-origin-review-label"),
                Span(next_steps, cls="vibe-origin-review-value vibe-origin-review-next"),
                cls="vibe-origin-review-row",
            ),
            cls="vibe-origin-review-content",
        ),
        cls="vibe-origin-review-card",
    )


def _clarification_review_card(
    job_id: str,
    idx: int,
    clarification_text: object,
) -> object | None:
    """Render either parsed origin review details or plain clarification copy."""

    clean_text = _humanize_snake_case_display(clarification_text)
    if not clean_text:
        return None

    origin_payload = _origin_review_payload_from_text(clarification_text)
    if origin_payload is not None:
        return _origin_review_card(job_id, idx, origin_payload)

    return Div(
        P(clean_text),
        cls="vibe-batch-clarification-alert",
    )


def _detail_summary_value(value: object, *, monospace: bool = False) -> object:
    """Render one Decision Summary value cell."""

    text = _humanize_snake_case_display(value) or "—"
    classes = "vibe-detail-summary-value"
    if monospace:
        classes += " font-monospace"
    return Span(text, cls=classes)


def _detail_summary_item(label: str, value: object, *, monospace: bool = False) -> tuple[object, object]:
    """Return label/value cells for the Decision Summary grid."""

    return (
        Span(label, cls="vibe-detail-summary-label"),
        _detail_summary_value(value, monospace=monospace),
    )


def _decision_detail_labels(details: list[str]) -> list[str]:
    """Return deduplicated descriptive Decision Summary reason details."""

    clean_details = _dedupe_strings(
        [
            _humanize_snake_case_display(detail)
            for detail in details
            if _humanize_snake_case_display(detail)
        ]
    )
    origin_duty_key = _review_label_lookup_key(t("batch.origin_required_for_duty"))
    compact_details: list[str] = []
    for detail in clean_details:
        key = _review_label_lookup_key(detail)
        if key in {"partner country", "country of origin", "origin country"} and any(
            _review_label_lookup_key(other) == origin_duty_key
            for other in clean_details
        ):
            continue
        if any(
            key != _review_label_lookup_key(other)
            and key in _review_label_lookup_key(other)
            and len(other) > len(detail)
            for other in clean_details
        ):
            continue
        compact_details.append(detail)
    return compact_details


def _split_decision_reason_values(values: list[str]) -> list[str]:
    """Return readable reason entries from array or concatenated backend text."""

    split_values: list[str] = []
    boundary_re = re.compile(
        r"\s+(?=(?:Потвърдете|Проверете|Попълнете|Уточнете|Confirm|Review|Validate)\b)"
    )
    delimiter_re = re.compile(r"\r?\n|\s+•\s+|(?<=[.!?])\s+")
    for value in values:
        text = _humanize_snake_case_display(value)
        if not text:
            continue
        text = boundary_re.sub("\n", text)
        for part in delimiter_re.split(text):
            clean_part = _humanize_snake_case_display(part)
            if clean_part:
                split_values.append(clean_part)
    return _dedupe_strings(split_values)


def _decision_reason_is_tag(reason: str) -> bool:
    """Return whether a review reason should remain a compact grey tag."""

    text = reason.strip()
    if not text:
        return False
    if text.startswith("[") and text.endswith("]"):
        return True
    if len(text) > 72:
        return False
    return not any(marker in text for marker in (":", ".", "?", "!"))


def _detail_summary_reason_pills(
    label: str,
    reasons: list[str],
    details: list[str] | None = None,
) -> tuple[object, object]:
    """Return Decision Summary cells with tags and readable reason bullets."""

    split_reasons = _split_decision_reason_values(reasons)
    clean_reasons = [reason for reason in split_reasons if _decision_reason_is_tag(reason)]
    descriptive_reasons = [
        reason for reason in split_reasons if not _decision_reason_is_tag(reason)
    ]
    reason_keys = [_review_label_lookup_key(reason) for reason in clean_reasons]
    clean_details = [
        detail
        for detail in _split_decision_reason_values(
            _decision_detail_labels(details or []) + descriptive_reasons
        )
        if not any(
            _review_label_lookup_key(detail) in reason_key
            or reason_key in _review_label_lookup_key(detail)
            for reason_key in reason_keys
        )
    ]
    if not clean_reasons and not clean_details:
        return (
            Span(label, cls="vibe-detail-summary-label"),
            _detail_summary_value("—"),
        )
    reason_tags = [
        Span(reason, cls="vibe-detail-review-reason-pill")
        for reason in clean_reasons
    ]
    detail_list = (
        Ul(
            *[
                Li(
                    detail,
                    cls=(
                        "vibe-detail-review-reason-detail "
                        "text-sm text-slate-700 leading-snug"
                    ),
                )
                for detail in clean_details
            ],
            cls=(
                "vibe-detail-review-reason-detail-list "
                "list-disc pl-4 space-y-1.5 mt-2"
            ),
        )
        if clean_details
        else None
    )
    return (
        Span(label, cls="vibe-detail-summary-label"),
        Div(
            Div(
                *reason_tags,
                cls="vibe-detail-review-reason-list",
            )
            if reason_tags
            else None,
            detail_list,
            cls="vibe-detail-review-reason-stack",
        ),
    )


def _markdown_bold_inline_nodes(value: object) -> list[object]:
    """Return inline nodes with basic bold and code-like tokens rendered."""

    text = _humanize_snake_case_display(value)
    if not text:
        return []

    code_token_re = re.compile(
        r"\bTARIC\b"
        r"|\b[a-z]+(?:_[a-z0-9]+)+\b"
        r"|(?<![\d.])\d{10}(?![\d.])"
        r"|(?<![\d.])\d{4}(?:\.\d{2}){1,3}(?![\d.])",
        re.IGNORECASE,
    )

    def append_text_nodes(raw_text: str, target: list[object]) -> None:
        cursor = 0
        for match in code_token_re.finditer(raw_text):
            if match.start() > cursor:
                target.append(raw_text[cursor : match.start()])
            target.append(
                Span(match.group(0), cls="vibe-confidence-code-token")
            )
            cursor = match.end()
        if cursor < len(raw_text):
            target.append(raw_text[cursor:])

    nodes: list[object] = []
    for part in re.split(r"(\*\*[^*]+\*\*)", text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            nodes.append(Strong(part[2:-2]))
        else:
            append_text_nodes(part, nodes)
    return nodes


_LEGAL_TERM_RE = re.compile(
    r"\b(?:GIR|GRI)\s+\d(?:\([a-z]\))?"
    r"|\bHeading\s+\d{4}\b"
    r"|\bSubheading\s+\d{4}(?:\.\d{2})?\b",
    re.IGNORECASE,
)


def _legal_term_bold_inline_nodes(value: object) -> list[object]:
    """Return inline nodes with key customs legal references emphasized.

    Args:
        value: Raw reasoning copy from the classification workbench.

    Returns:
        Text and ``Strong`` nodes with GIR, heading, and subheading terms bolded.

    Raises:
        None.
    """

    text = _humanize_snake_case_display(value)
    if not text:
        return []

    nodes: list[object] = []
    cursor = 0
    for match in _LEGAL_TERM_RE.finditer(text):
        if match.start() > cursor:
            nodes.append(text[cursor : match.start()])
        nodes.append(Strong(match.group(0)))
        cursor = match.end()
    if cursor < len(text):
        nodes.append(text[cursor:])
    return nodes


def _review_field(
    label: str,
    control: object,
    *,
    helper: str | None = None,
) -> object:
    """Render a labeled review form field using the detail panel label style."""

    return Div(
        Label(label, cls="vibe-review-field-label"),
        control,
        Div(helper, cls="vibe-review-field-helper") if helper else None,
        cls="vibe-review-field",
    )


_PACKET_CONFLICT_FIELD_CONTROLS: dict[str, tuple[str, ...]] = {
    "taric_code": (
        "taric_code",
        "classification.taric_code",
        "goods.document_hs_code",
        "document_hs_code",
    ),
    "invoice_value": (
        "invoice.total_amount",
        "invoice.goods_value",
        "valuation.invoice_value",
        "commercial_invoice_value",
        "line.invoice_value",
    ),
    "duty_amount": (
        "valuation.duty_amount",
        "duty_amount",
        "duty_amount_override",
        "invoice.tax_amount",
    ),
    "duty_rate": (
        "valuation.duty_rate",
        "duty_rate",
        "duty_rate_override",
    ),
    "origin_country": (
        "country.origin_country",
        "goods.origin_country",
        "origin.origin_country",
    ),
}


def _packet_conflict_control_for_field(field_key: str) -> str:
    """Return the item-detail control name that can resolve a packet field."""

    normalized = field_key.strip().lower()
    if not normalized:
        return ""
    for control, aliases in _PACKET_CONFLICT_FIELD_CONTROLS.items():
        if normalized in aliases or any(normalized.endswith(f".{alias}") for alias in aliases):
            return control
    return ""


def _packet_conflict_label(control_name: str, field_key: str) -> str:
    """Return a concise label for a routed packet conflict."""

    labels = {
        "taric_code": t("batch.override_taric"),
        "invoice_value": t("batch.override_value"),
        "duty_amount": t("batch.override_duty"),
        "duty_rate": t("batch.override_duty_rate"),
        "origin_country": t("batch.override_origin"),
    }
    return labels.get(control_name, _humanize_snake_case_display(field_key))


def _packet_conflict_decimal_value(value: str) -> str:
    """Return a number-input-safe decimal from a source value when possible."""

    if "=" in value:
        value = value.rsplit("=", 1)[1]
    text = re.sub(r"\b(?:EUR|USD|BGN|TRY|CAD|KGS?|KG|GROSS|NET)\b", "", value, flags=re.IGNORECASE)
    text = re.sub(r"[^\d,.\-]", "", text).strip()
    if not text:
        return value
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return value
    return format(amount.normalize(), "f")


def _packet_conflict_control_value(value: str, control_name: str) -> str:
    """Return the value written into an override control for a source choice."""

    if control_name in {"invoice_value", "duty_amount", "duty_rate"}:
        return _packet_conflict_decimal_value(value)
    if control_name == "taric_code":
        digits = re.sub(r"\D", "", value)
        return digits[:10] if len(digits) >= 8 else value
    if control_name == "origin_country":
        return normalize_country_code(value) or value
    return value


def _packet_conflict_summary_text(issue: PacketReviewIssueCard) -> str:
    """Return the source/value part of a validation disagreement message."""

    message = issue.message or ""
    marker = f"for {issue.field_key}:"
    if marker in message:
        message = message.split(marker, 1)[1]
    message = re.split(r"\.\s+(?:Selected|Review)\b", message, maxsplit=1)[0]
    return message.strip()


def _packet_conflict_choices(
    issue: PacketReviewIssueCard,
    *,
    control_name: str,
) -> tuple[PacketConflictChoice, ...]:
    """Return selectable conflict values from packet issue evidence."""

    choices: list[PacketConflictChoice] = []
    seen: set[str] = set()
    source_summary = _packet_conflict_summary_text(issue)
    if source_summary:
        for part in source_summary.split(";"):
            candidate = part.strip()
            if ":" not in candidate:
                continue
            source, value = candidate.split(":", 1)
            source = source.strip()
            value = value.strip().rstrip(".;")
            if not value:
                continue
            control_value = _packet_conflict_control_value(value, control_name)
            key = control_value.casefold()
            if key in seen:
                continue
            seen.add(key)
            choices.append(
                PacketConflictChoice(
                    value=value,
                    source=source or issue.document or t("batch.document_source"),
                    control_value=control_value,
                )
            )

    if len(choices) < 2:
        fallback_source = issue.document or t("batch.document_source")
        for value in issue.evidence_snippets:
            clean_value = _review_value_text(value)
            if not clean_value:
                continue
            control_value = _packet_conflict_control_value(clean_value, control_name)
            key = control_value.casefold()
            if key in seen:
                continue
            seen.add(key)
            choices.append(
                PacketConflictChoice(
                    value=clean_value,
                    source=fallback_source,
                    control_value=control_value,
                )
            )

    return tuple(choices)


def _packet_review_conflicts_by_control(
    summary: PacketReviewSummary | None,
    *,
    resolved_fields: set[str],
) -> dict[str, PacketFieldConflictView]:
    """Return unresolved packet conflicts that have an editable side-panel field."""

    if summary is None:
        return {}
    resolved_lookup = {field.strip().lower() for field in resolved_fields if field}
    conflicts: dict[str, PacketFieldConflictView] = {}
    for issue in summary.issues:
        if "value_disagreement" not in (issue.message or ""):
            continue
        control_name = _packet_conflict_control_for_field(issue.field_key)
        if not control_name:
            continue
        field_key = issue.field_key.strip()
        if field_key.lower() in resolved_lookup or control_name.lower() in resolved_lookup:
            continue
        choices = _packet_conflict_choices(issue, control_name=control_name)
        if len(choices) < 2:
            continue
        conflicts.setdefault(
            control_name,
            PacketFieldConflictView(
                field_key=field_key,
                issue_id=issue.issue_id,
                label=_packet_conflict_label(control_name, field_key),
                choices=choices,
            ),
        )
    return conflicts


def _packet_conflict_control_class(base_cls: str, conflict: PacketFieldConflictView | None) -> str:
    """Return control classes with conflict state when needed."""

    return (
        f"{base_cls} vibe-packet-conflict-control is-conflicted"
        if conflict is not None
        else base_cls
    )


def _packet_conflict_control_attrs(
    control_name: str,
    conflict: PacketFieldConflictView | None,
) -> dict[str, str]:
    """Return data attributes for a conflicted override control."""

    if conflict is None:
        return {}
    return {
        "data_packet_conflict_control": control_name,
        "data_packet_conflict_field_key": conflict.field_key,
    }


def _packet_conflict_field(
    control: object,
    conflict: PacketFieldConflictView | None,
) -> object:
    """Wrap an override control with inline conflict resolution UI."""

    if conflict is None:
        return control
    return Div(
        control,
        Div(
            Div(t("batch.conflict_choose_value"), cls="vibe-packet-conflict-popover-title"),
            *[
                Button(
                    Span(choice.value, cls="vibe-packet-conflict-option-value"),
                    Span(
                        f"{t('batch.conflict_source_prefix')} {choice.source}",
                        cls="vibe-packet-conflict-option-source",
                    ),
                    type="button",
                    cls="vibe-packet-conflict-option",
                    data_packet_conflict_option="true",
                    data_packet_conflict_value=choice.control_value,
                    data_packet_conflict_display_value=choice.value,
                )
                for choice in conflict.choices
            ],
            Div(cls="vibe-packet-conflict-separator"),
            Input(
                type="text",
                placeholder=t("batch.conflict_manual_placeholder"),
                cls="form-control vibe-packet-conflict-manual-input",
                data_packet_conflict_manual="true",
            ),
            cls="vibe-packet-conflict-popover",
            role="menu",
        ),
        Div(
            I(cls="bi bi-exclamation-triangle-fill", aria_hidden="true"),
            Span(t("batch.document_conflict")),
            cls="vibe-packet-conflict-helper",
        ),
        Div(
            *[
                Span(
                    Span(choice.source, cls="vibe-packet-conflict-source-name"),
                    Span(": "),
                    Span(choice.value, cls="vibe-packet-conflict-source-value"),
                    cls="vibe-packet-conflict-source-item",
                )
                for choice in conflict.choices
            ],
            cls="vibe-packet-conflict-source-summary",
        ),
        cls="vibe-packet-conflict-field",
        data_packet_conflict_field=conflict.field_key,
        data_packet_conflict_issue=conflict.issue_id,
    )


_BATCH_REVIEW_ORIGIN_COUNTRIES: tuple[tuple[str, str], ...] = (
    ("", "—"),
    ("AT", "AT - Austria"),
    ("BE", "BE - Belgium"),
    ("BG", "BG - Bulgaria"),
    ("CA", "CA - Canada"),
    ("CH", "CH - Switzerland"),
    ("CN", "CN - China"),
    ("CZ", "CZ - Czechia"),
    ("DE", "DE - Germany"),
    ("DK", "DK - Denmark"),
    ("EE", "EE - Estonia"),
    ("ES", "ES - Spain"),
    ("FI", "FI - Finland"),
    ("FR", "FR - France"),
    ("GB", "GB - United Kingdom"),
    ("GR", "GR - Greece"),
    ("HU", "HU - Hungary"),
    ("IE", "IE - Ireland"),
    ("IT", "IT - Italy"),
    ("JP", "JP - Japan"),
    ("KR", "KR - South Korea"),
    ("LT", "LT - Lithuania"),
    ("LV", "LV - Latvia"),
    ("MX", "MX - Mexico"),
    ("NL", "NL - Netherlands"),
    ("NO", "NO - Norway"),
    ("PL", "PL - Poland"),
    ("PT", "PT - Portugal"),
    ("RO", "RO - Romania"),
    ("SE", "SE - Sweden"),
    ("TR", "TR - Turkey"),
    ("UA", "UA - Ukraine"),
    ("US", "US - United States"),
)


def _origin_country_options(selected: object) -> list[object]:
    """Return ISO country options for the manual origin override select."""

    selected_text = _review_value_text(selected).upper()
    known_codes = {code for code, _label in _BATCH_REVIEW_ORIGIN_COUNTRIES}
    options = [
        Option(label, value=code, selected=(code == selected_text))
        for code, label in _BATCH_REVIEW_ORIGIN_COUNTRIES
    ]
    if selected_text and selected_text not in known_codes:
        options.append(
            Option(
                f"{selected_text} - Current value",
                value=selected_text,
                selected=True,
            )
        )
    return options


def _manual_override_panel(
    job_id: str,
    idx: int,
    *,
    taric_code: str,
    invoice_value: object,
    currency: object,
    duty_rate: object,
    duty_amount: object,
    origin_country: object,
) -> object:
    """Render editable side-sheet override fields for one batch item."""

    form_id = f"item-override-form-{job_id}-{idx}"
    return Form(
        Div(
            _review_field(
                t("batch.override_taric"),
                Input(
                    type="text",
                    name="taric_code",
                    value="" if taric_code == "N/A" else taric_code,
                    cls="form-control vibe-override-input",
                    pattern=r"\d{10}",
                    maxlength="10",
                    inputmode="numeric",
                    required=True,
                    data_original="" if taric_code == "N/A" else taric_code,
                    title=t("batch.override_taric_help"),
                ),
                helper=t("batch.override_taric_help"),
            ),
            _review_field(
                t("batch.override_value"),
                Input(
                    type="number",
                    name="invoice_value",
                    value=_formatted_amount_text(invoice_value).replace(",", ""),
                    cls="form-control vibe-override-input",
                    step="0.01",
                    min="0",
                    data_original=_formatted_amount_text(invoice_value).replace(",", ""),
                ),
            ),
            _review_field(
                t("batch.override_duty_rate"),
                Input(
                    type="number",
                    name="duty_rate",
                    value=_formatted_amount_text(duty_rate).replace(",", ""),
                    cls="form-control vibe-override-input",
                    step="0.01",
                    min="0",
                    data_original=_formatted_amount_text(duty_rate).replace(",", ""),
                ),
            ),
            _review_field(
                t("batch.override_duty_amount"),
                Input(
                    type="number",
                    name="duty_amount",
                    value=_formatted_amount_text(duty_amount).replace(",", ""),
                    cls="form-control vibe-override-input",
                    step="0.01",
                    min="0",
                    data_original=_formatted_amount_text(duty_amount).replace(",", ""),
                ),
            ),
            _review_field(
                t("batch.override_origin"),
                Select(
                    *_origin_country_options(origin_country),
                    name="origin_country",
                    cls="form-select vibe-override-input",
                    data_original=_review_value_text(origin_country).upper(),
                ),
            ),
            Input(
                type="hidden",
                name="currency",
                value=_review_value_text(currency).upper(),
            ),
            cls="vibe-detail-override-grid",
        ),
        id=form_id,
        cls="vibe-detail-override-form",
        data_job_id=job_id,
        data_idx=str(idx),
    )


def _manual_override_form_shell(
    job_id: str,
    idx: int,
    *,
    currency: object,
    active_tab: str,
) -> object:
    """Return the form target used by domain-scoped override controls."""

    form_id = f"item-override-form-{job_id}-{idx}"
    active_tab_id = f"active-tab-{job_id}-{idx}"
    return Form(
        Input(
            type="hidden",
            name="currency",
            value=_review_value_text(currency).upper(),
        ),
        Input(
            type="hidden",
            name="active_tab",
            value=active_tab,
            id=active_tab_id,
        ),
        Input(
            type="hidden",
            name="resolved_packet_conflict_fields",
            value="",
            id=f"resolved-packet-conflict-fields-{job_id}-{idx}",
        ),
        id=form_id,
        cls="vibe-detail-override-form-shell",
        data_job_id=job_id,
        data_idx=str(idx),
    )


def _domain_override_card(domain: str, title: str, *fields: object) -> object:
    """Render a contextual override card inside one side-panel domain tab."""

    return Div(
        Div(title, cls="vibe-domain-override-title"),
        *fields,
        cls=f"vibe-domain-override-card vibe-domain-override-{domain}",
    )


def _classification_inline_taric_editor(
    form_id: str,
    job_id: str,
    idx: int,
    taric_code: str,
    taric_url: str | None = None,
    conflict: PacketFieldConflictView | None = None,
) -> object:
    """Render inline TARIC editing beside the primary classification code."""

    value = "" if taric_code == "N/A" else taric_code
    display_value = _classification_ui_taric_display(value) if value else "—"
    editor_id = f"taric-inline-editor-{job_id}-{idx}"
    input_id = f"taric-inline-input-{job_id}-{idx}"
    save_button_id = f"save-override-{job_id}-{idx}"
    edit_onclick = (
        f"const editor=document.getElementById('{editor_id}');"
        f"const input=document.getElementById('{input_id}');"
        "if(editor){editor.classList.add('is-editing');}"
        "if(input){input.focus();input.select();}"
    )
    cancel_onclick = (
        f"const editor=document.getElementById('{editor_id}');"
        f"const input=document.getElementById('{input_id}');"
        "if(input){input.value=input.dataset.original||'';"
        "input.dispatchEvent(new Event('input',{bubbles:true}));}"
        "if(editor){editor.classList.remove('is-editing');}"
    )
    save_onclick = (
        f"const input=document.getElementById('{input_id}');"
        "if(input){input.dispatchEvent(new Event('input',{bubbles:true}));"
        "if(!input.reportValidity()){return false;}}"
        f"const button=document.getElementById('{save_button_id}');"
        "if(button&&!button.disabled){button.click();}"
        "return false;"
    )
    return Div(
        Div(
            Span(display_value, cls="vibe-detail-taric-code taric-code"),
            Div(
                A(
                    I(cls="bi bi-box-arrow-up-right"),
                    href=taric_url or "#",
                    target="_blank" if taric_url else None,
                    rel="noopener" if taric_url else None,
                    cls="vibe-taric-icon-button vibe-taric-external-link",
                    title=t("batch.open_taric_measures"),
                    aria_label=t("batch.open_taric_measures"),
                    tabindex="0" if taric_url else "-1",
                ),
                Button(
                    I(cls="bi bi-pencil"),
                    type="button",
                    cls="vibe-taric-icon-button vibe-taric-edit-button",
                    title=t("batch.edit_taric_code"),
                    aria_label=t("batch.edit_taric_code"),
                    onclick=edit_onclick,
                ),
                cls="vibe-taric-action-icons",
            ),
            cls="vibe-taric-display-row",
        ),
        _packet_conflict_field(
            Div(
                Input(
                    type="text",
                    id=input_id,
                    name="taric_code",
                    value=value,
                    cls=_packet_conflict_control_class(
                        "form-control vibe-override-input vibe-taric-inline-input taric-code",
                        conflict,
                    ),
                    pattern=r"\d{10}",
                    maxlength="10",
                    inputmode="numeric",
                    data_original=value,
                    title=t("batch.override_taric_help"),
                    form=form_id,
                    **_packet_conflict_control_attrs("taric_code", conflict),
                ),
                Button(
                    I(cls="bi bi-check-lg"),
                    type="button",
                    cls="vibe-taric-icon-button vibe-taric-inline-save",
                    title=t("batch.save_taric_override"),
                    aria_label=t("batch.save_taric_override"),
                    onclick=save_onclick,
                ),
                Button(
                    I(cls="bi bi-x-lg"),
                    type="button",
                    cls="vibe-taric-icon-button vibe-taric-inline-cancel",
                    title=t("btn.cancel"),
                    aria_label=t("btn.cancel"),
                    onclick=cancel_onclick,
                ),
                cls="vibe-taric-edit-row",
            ),
            conflict,
        ),
        id=editor_id,
        cls="vibe-taric-inline-editor",
    )


def _valuation_override_card(
    form_id: str,
    *,
    invoice_value: object,
    duty_rate: object,
    duty_amount: object,
    conflicts: dict[str, PacketFieldConflictView] | None = None,
) -> object:
    """Render valuation override fields below the valuation summary."""

    conflicts = conflicts or {}
    invoice_text = _formatted_amount_text(invoice_value).replace(",", "")
    duty_rate_text = _formatted_amount_text(duty_rate).replace(",", "")
    duty_text = _formatted_amount_text(duty_amount).replace(",", "")
    invoice_conflict = conflicts.get("invoice_value")
    duty_rate_conflict = conflicts.get("duty_rate")
    duty_conflict = conflicts.get("duty_amount")
    return _domain_override_card(
        "valuation",
        t("batch.valuation_overrides"),
        _review_field(
            t("batch.override_value"),
            _packet_conflict_field(
                Input(
                    type="number",
                    name="invoice_value",
                    value=invoice_text,
                    cls=_packet_conflict_control_class(
                        "form-control vibe-override-input",
                        invoice_conflict,
                    ),
                    step="0.01",
                    min="0",
                    data_original=invoice_text,
                    form=form_id,
                    **_packet_conflict_control_attrs("invoice_value", invoice_conflict),
                ),
                invoice_conflict,
            ),
        ),
        _review_field(
            t("batch.override_duty_rate"),
            _packet_conflict_field(
                Input(
                    type="number",
                    name="duty_rate",
                    value=duty_rate_text,
                    cls=_packet_conflict_control_class(
                        "form-control vibe-override-input",
                        duty_rate_conflict,
                    ),
                    step="0.01",
                    min="0",
                    data_original=duty_rate_text,
                    form=form_id,
                    **_packet_conflict_control_attrs("duty_rate", duty_rate_conflict),
                ),
                duty_rate_conflict,
            ),
            helper=t("batch.override_duty_rate_help"),
        ),
        _review_field(
            t("batch.override_duty_amount"),
            _packet_conflict_field(
                Input(
                    type="number",
                    name="duty_amount",
                    value=duty_text,
                    cls=_packet_conflict_control_class(
                        "form-control vibe-override-input",
                        duty_conflict,
                    ),
                    step="0.01",
                    min="0",
                    data_original=duty_text,
                    form=form_id,
                    **_packet_conflict_control_attrs("duty_amount", duty_conflict),
                ),
                duty_conflict,
            ),
        ),
    )


def _origin_override_card(
    form_id: str,
    origin_country: object,
    conflict: PacketFieldConflictView | None = None,
) -> object:
    """Render origin override control inside the origin assumptions tab."""

    return _domain_override_card(
        "origin",
        t("batch.override_origin"),
        _review_field(
            t("batch.override_origin"),
            _packet_conflict_field(
                Select(
                    *_origin_country_options(origin_country),
                    name="origin_country",
                    cls=_packet_conflict_control_class(
                        "form-select vibe-override-input",
                        conflict,
                    ),
                    data_original=_review_value_text(origin_country).upper(),
                    form=form_id,
                    **_packet_conflict_control_attrs("origin_country", conflict),
                ),
                conflict,
            ),
        ),
    )


def _detail_save_override_actions(job_id: str, idx: int) -> object:
    """Render the persistent footer save action for manual overrides."""

    form_id = f"item-override-form-{job_id}-{idx}"
    button_id = f"save-override-{job_id}-{idx}"
    indicator_id = f"detail-panel-loading-{job_id}-{idx}"
    root_id = f"detail-tabs-{job_id}-{idx}"
    return Button(
        I(cls="bi bi-floppy me-1"),
        t("batch.save_changes_short"),
        id=button_id,
        cls="vibe-batch-action-btn vibe-batch-action-outline vibe-save-override-btn",
        hx_post=f"/batch/item/{job_id}/{idx}/override",
        hx_include=f"#{form_id}",
        hx_target="#detail-panel-container",
        hx_indicator=f"#{indicator_id}",
        hx_disabled_elt=(
            f"#{root_id} button, #{root_id} input, "
            f"#{root_id} textarea, #{root_id} select"
        ),
        data_idle_label=t("batch.save_changes_short"),
        data_loading_label=t("batch.recalculating_action_short"),
        aria_label=t("batch.save_changes"),
        disabled=True,
        title=t("batch.no_changes_made"),
    )


def _detail_save_override_helper(job_id: str, idx: int) -> object:
    """Render the footer helper explaining save side effects."""

    return Div(
        t("batch.save_recalculates_notice"),
        id=f"save-override-helper-{job_id}-{idx}",
        cls="vibe-save-override-helper",
        hidden=True,
        aria_live="polite",
    )


def _detail_cancel_action() -> object:
    """Render the persistent side-panel cancel/close action."""

    return Button(
        t("btn.cancel"),
        type="button",
        cls="vibe-batch-action-btn vibe-batch-action-ghost",
        hx_get="/batch/item/clear-detail",
        hx_target="#detail-panel-container",
        aria_label=t("btn.cancel"),
        onclick=(
            "if (window.closeBatchItemDetails) { "
            "window.closeBatchItemDetails(); return false; "
            "} window.lastSelectedRowIdx = null; "
            "if (window.refreshBatchReviewActiveRow) window.refreshBatchReviewActiveRow();"
        ),
    )


def _detail_approve_action(
    job_id: str,
    idx: int,
    *,
    is_approved: bool,
    approval_blocked: bool,
    approval_title: str,
    active_tab: str = "classification",
    origin_risk_ack_required: bool = False,
) -> object:
    """Render the strict aggregate declaration approval action."""

    visible_label = "Approved for declaration" if is_approved else "Approve for declaration"
    full_label = visible_label
    if origin_risk_ack_required and not is_approved and not approval_blocked:
        modal_id = f"origin-risk-modal-{job_id}-{idx}"
        return Button(
            I(cls="bi bi-check-all me-1"),
            t("batch.approve_with_reservations_short"),
            id=f"approve-item-{job_id}-{idx}",
            type="button",
            cls="vibe-batch-action-btn vibe-batch-action-approve",
            onclick=(
                f"const modal=document.getElementById('{modal_id}');"
                "if(modal){modal.hidden=false;modal.classList.add('is-open');}"
                "return false;"
            ),
            title=t("batch.origin_risk_approval_title"),
            aria_label=t("batch.approve_with_reservations"),
        )
    return Button(
        I(cls="bi bi-check-all me-1"),
        visible_label,
        id=f"approve-item-{job_id}-{idx}",
        type="button",
        cls=(
            "vibe-batch-action-btn "
            f"{'vibe-batch-action-approve' if active_tab == 'valuation' else 'vibe-batch-action-approved' if is_approved else 'vibe-batch-action-approve'}"
        ),
        hx_post=f"/batch/item/{job_id}/{idx}/approve",
        hx_target="#detail-panel-container",
        hx_swap="outerHTML",
        hx_include=f"#active-tab-{job_id}-{idx}",
        disabled="disabled" if is_approved or approval_blocked else None,
        data_batch_loading_button="true",
        data_loading_label=t("batch.approving_item"),
        title=approval_title or full_label,
        aria_label=full_label,
    )


def _domain_confirmation_panel(
    job_id: str,
    idx: int,
    action: DomainConfirmationAction | None,
) -> object | None:
    """Render one snapshot-bound domain confirmation control in its own tab."""

    if action is None:
        return None
    if action.confirmed:
        return Div(
            Div(action.label.replace("Confirm", "Confirmed"), cls="fw-semibold text-success"),
            Div("Recorded for the current packet snapshot.", cls="small text-muted"),
            cls="vibe-detail-domain-card",
            data_domain_confirmation_domain=action.domain.value,
            data_domain_confirmation_state="confirmed",
        )
    blocker_rows = [
        Li(blocker.message, cls="small")
        for blocker in action.blockers
    ]
    return Form(
        Input(type="hidden", name="source_snapshot_id", value=action.source_snapshot_id or ""),
        Input(
            type="hidden",
            name="source_snapshot_sha256",
            value=action.source_snapshot_sha256 or "",
        ),
        Input(type="hidden", name="decision_id", value=action.decision_id or ""),
        Div(action.label, cls="fw-semibold"),
        Div(
            "This confirmation is limited to the current domain decision and does not approve the declaration.",
            cls="small text-muted mb-2",
        ),
        Ul(*blocker_rows, cls="mb-2 ps-3") if blocker_rows else None,
        Button(
            action.label,
            type="submit",
            cls="vibe-batch-action-btn vibe-batch-action-primary w-100",
            disabled="disabled" if not action.allowed else None,
            title="; ".join(blocker.message for blocker in action.blockers) or action.label,
        ),
        hx_post=f"/batch/item/{job_id}/{idx}/confirm-domain/{action.domain.value}",
        hx_target="#detail-panel-container",
        hx_swap="outerHTML",
        cls="vibe-detail-domain-card",
        data_domain_confirmation_domain=action.domain.value,
        data_domain_confirmation_state="blocked" if action.blockers else "ready",
    )


def _origin_risk_approval_modal(job_id: str, idx: int) -> object:
    """Render inline approval confirmation for missing digital origin proof."""

    modal_id = f"origin-risk-modal-{job_id}-{idx}"
    checkbox_id = f"origin-risk-checkbox-{job_id}-{idx}"
    submit_id = f"origin-risk-submit-{job_id}-{idx}"
    close_script = (
        f"const modal=document.getElementById('{modal_id}');"
        "if(modal){modal.hidden=true;modal.classList.remove('is-open');}"
    )
    return Div(
        Div(
            Div(
                H6(t("batch.origin_risk_approval_title"), cls="vibe-origin-modal-title"),
                Button(
                    I(cls="bi bi-x-lg"),
                    type="button",
                    cls="vibe-origin-modal-close",
                    aria_label=t("btn.cancel"),
                    onclick=close_script,
                ),
                cls="vibe-origin-modal-header",
            ),
            P(t("batch.origin_risk_approval_body"), cls="vibe-origin-modal-copy"),
            Form(
                Input(type="hidden", name="active_tab", value="origin"),
                Label(
                    Input(
                        type="checkbox",
                        id=checkbox_id,
                        name="origin_risk_accept",
                        value="true",
                        required=True,
                    ),
                    Span(t("batch.origin_risk_accept_label")),
                    cls="vibe-origin-risk-checkbox",
                ),
                Div(
                    Button(
                        t("btn.cancel"),
                        type="button",
                        cls="vibe-batch-action-btn vibe-batch-action-ghost",
                        onclick=close_script,
                    ),
                    Button(
                        t("batch.approve_with_reservations"),
                        id=submit_id,
                        type="submit",
                        cls="vibe-batch-action-btn vibe-batch-action-approve",
                        data_batch_loading_button="true",
                        data_loading_label=t("batch.approving_item"),
                    ),
                    cls="vibe-origin-modal-actions",
                ),
                hx_post=f"/batch/item/{job_id}/{idx}/approve",
                hx_target="#detail-panel-container",
                hx_swap="outerHTML",
            ),
            cls="vibe-origin-risk-card",
            role="dialog",
            aria_label=t("batch.origin_risk_approval_title"),
        ),
        id=modal_id,
        cls="vibe-origin-risk-popover",
        hidden=True,
    )


def _detail_tab_button(
    job_id: str,
    idx: int,
    tab_key: str,
    label: str,
    *,
    active: bool = False,
) -> object:
    """Render one side-panel domain tab button."""

    return Button(
        label,
        type="button",
        role="tab",
        aria_selected="true" if active else "false",
        aria_controls=f"detail-tab-{job_id}-{idx}-{tab_key}",
        data_detail_tab=tab_key,
        cls=f"vibe-detail-tab-button{' is-active' if active else ''}",
    )


def _detail_tab_panel(
    job_id: str,
    idx: int,
    tab_key: str,
    *content: object,
    active: bool = False,
) -> object:
    """Render one side-panel domain tab panel."""

    return Div(
        *content,
        id=f"detail-tab-{job_id}-{idx}-{tab_key}",
        role="tabpanel",
        data_detail_tab_panel=tab_key,
        hidden=None if active else "hidden",
        cls=(
            f"vibe-detail-tab-panel vibe-detail-tab-panel-{tab_key}"
            f"{' is-active' if active else ''}"
        ),
    )


def _detail_tabs_script(job_id: str, idx: int) -> object:
    """Return isolated tab switching behavior for one side-panel instance."""

    root_id = f"detail-tabs-{job_id}-{idx}"
    active_tab_id = f"active-tab-{job_id}-{idx}"
    return Script(f"""
(function() {{
    const root = document.getElementById('{root_id}');
    if (!root) return;
    const buttons = Array.from(root.querySelectorAll('[data-detail-tab]'));
    const panels = Array.from(root.querySelectorAll('[data-detail-tab-panel]'));
    const activeInput = document.getElementById('{active_tab_id}');

    function activate(tab) {{
        if (activeInput) activeInput.value = tab;
        buttons.forEach(function(button) {{
            const active = button.dataset.detailTab === tab;
            button.classList.toggle('is-active', active);
            button.setAttribute('aria-selected', active ? 'true' : 'false');
        }});
        panels.forEach(function(panel) {{
            const active = panel.dataset.detailTabPanel === tab;
            panel.classList.toggle('is-active', active);
            panel.hidden = !active;
        }});
    }}

    buttons.forEach(function(button) {{
        button.addEventListener('click', function() {{
            activate(button.dataset.detailTab);
        }});
    }});
    if (activeInput && activeInput.value) activate(activeInput.value);
}})();
""")


def _detail_action_feedback_script(job_id: str, idx: int) -> object:
    """Return loading-state wiring for side-panel action buttons."""

    root_id = f"detail-tabs-{job_id}-{idx}"
    return Script(f"""
(function() {{
    const root = document.getElementById('{root_id}');
    if (!root) return;

    function setLoading(button) {{
        if (!button || button.dataset.loadingActive === 'true') return;
        button.dataset.loadingActive = 'true';
        button.dataset.originalHtml = button.innerHTML;
        button.disabled = true;
        const label = button.dataset.loadingLabel || button.textContent || '';
        button.innerHTML = '<span class="vibe-button-spinner" aria-hidden="true"></span>' + label;
    }}

    function restore(button) {{
        if (!button || button.dataset.loadingActive !== 'true') return;
        button.innerHTML = button.dataset.originalHtml || button.textContent || '';
        button.disabled = false;
        button.dataset.loadingActive = 'false';
    }}

    root.querySelectorAll('[data-batch-loading-button]').forEach(function(button) {{
        button.addEventListener('htmx:beforeRequest', function() {{
            setLoading(button);
        }});
        button.addEventListener('htmx:afterRequest', function(event) {{
            if (event.detail && event.detail.successful) return;
            restore(button);
        }});
    }});

    root.querySelectorAll('[data-batch-loading-form]').forEach(function(form) {{
        form.addEventListener('htmx:beforeRequest', function() {{
            const button = form.querySelector('[data-batch-loading-button]');
            setLoading(button);
        }});
        form.addEventListener('htmx:afterRequest', function(event) {{
            if (event.detail && event.detail.successful) return;
            restore(form.querySelector('[data-batch-loading-button]'));
        }});
    }});
}})();
""")


def _manual_override_script(job_id: str, idx: int) -> object:
    """Return client validation and dirty-state wiring for override fields."""

    form_id = f"item-override-form-{job_id}-{idx}"
    button_id = f"save-override-{job_id}-{idx}"
    helper_id = f"save-override-helper-{job_id}-{idx}"
    root_id = f"detail-tabs-{job_id}-{idx}"
    invalid_taric_message = json.dumps(t("batch.taric_must_be_10_digits"), ensure_ascii=False)
    no_changes_title = json.dumps(t("batch.no_changes_made"), ensure_ascii=False)
    save_changes_title = json.dumps(t("batch.save_changes"), ensure_ascii=False)
    processing_label = json.dumps(t("batch.workflow_processing"), ensure_ascii=False)
    blocked_label = json.dumps(t("batch.workflow_blocked"), ensure_ascii=False)
    ready_label = json.dumps(t("batch.workflow_ready"), ensure_ascii=False)
    timeout_message = json.dumps(t("batch.timeout_retry"), ensure_ascii=False)
    bulk_prompt_sample = json.dumps(
        t("batch.origin_bulk_apply_prompt").format(country="CZ", count=3),
        ensure_ascii=False,
    )
    bulk_apply_label = json.dumps(t("batch.apply_to_all"), ensure_ascii=False)
    return Script(f"""
(function() {{
    const form = document.getElementById('{form_id}');
    const button = document.getElementById('{button_id}');
    const helper = document.getElementById('{helper_id}');
    const root = document.getElementById('{root_id}');
    const processingLabel = {processing_label};
    const blockedLabel = {blocked_label};
    const readyLabel = {ready_label};
    const timeoutMessage = {timeout_message};
    const bulkPromptSample = {bulk_prompt_sample};
    const bulkApplyLabel = {bulk_apply_label};
    let pendingTimeout = null;
    let previousRowData = null;
    if (!form || !button) return;
    const controls = Array.from(document.querySelectorAll('.vibe-override-input[form="{form_id}"]'));

    function isDirty(input) {{
        return String(input.value || '').trim() !== String(input.dataset.original || '').trim();
    }}

    function validateTaric(input) {{
        if (!input) return true;
        const value = String(input.value || '').trim();
        const valid = (!value && !isDirty(input)) || /^\\d{{10}}$/.test(value);
        input.setCustomValidity(valid ? '' : {invalid_taric_message});
        return valid;
    }}

    function controlValue(name) {{
        const control = document.querySelector('[name="' + name + '"][form="{form_id}"]');
        return control ? String(control.value || '').trim() : '';
    }}

    function controlByName(name) {{
        return document.querySelector('[name="' + name + '"][form="{form_id}"]');
    }}

    function isOriginOnlyChange() {{
        const origin = controlByName('origin_country');
        if (!origin || !isDirty(origin) || !String(origin.value || '').trim()) return false;
        return controls.every(function(input) {{
            return input.name === 'origin_country' || !isDirty(input);
        }});
    }}

    function formatTaricDisplay(value) {{
        const digits = String(value || '').replace(/\\D/g, '');
        if (digits.length === 10 && digits.endsWith('00')) {{
            return digits.slice(0, 4) + '.' + digits.slice(4, 6) + '.' + digits.slice(6, 8);
        }}
        if (digits.length !== 10) return value || '';
        return digits.slice(0, 4) + '.' + digits.slice(4, 6) + '.' + digits.slice(6, 8) + '.' + digits.slice(8, 10);
    }}

    function classificationCodeDisplay(value) {{
        const digits = String(value || '').replace(/\\D/g, '');
        const display = formatTaricDisplay(value);
        if (digits.length === 8) return 'CN ' + display;
        if (digits.length >= 2 && digits.length <= 6) return 'HS ' + display;
        return display;
    }}

    function currentRowData() {{
        let rowData = null;
        if (!window.reviewGridApi || typeof window.reviewGridApi.forEachNode !== 'function') return rowData;
        window.reviewGridApi.forEachNode(function(node) {{
            if (node && node.data && Number(node.data.idx) === {idx}) {{
                rowData = Object.assign({{}}, node.data);
            }}
        }});
        return rowData;
    }}

    function showInlineToast(message) {{
        const target = document.getElementById('detail-inline-action-bar-{job_id}-{idx}')
            || document.getElementById('batch-inline-action-bar')
            || document.body;
        const toast = document.createElement('div');
        toast.className = 'vibe-batch-inline-toast is-error';
        toast.textContent = message;
        target.innerHTML = '';
        target.appendChild(toast);
        setTimeout(function() {{
            if (toast.parentNode) toast.parentNode.removeChild(toast);
        }}, 6000);
    }}

    function syncSaveOverrideState() {{
        const taric = document.querySelector('[name="taric_code"][form="{form_id}"]');
        const dirty = controls.some(isDirty);
        const valid = validateTaric(taric) && controls.every(function(input) {{
            return input.checkValidity();
        }});
        button.disabled = !(dirty && valid);
        button.title = button.disabled ? {no_changes_title} : {save_changes_title};
        button.classList.toggle('is-dirty', dirty && valid);
        if (helper) {{
            helper.hidden = !dirty;
        }}
    }}

    function markRowProcessing() {{
        if (button.disabled || !window.updateBatchReviewRow) return;
        previousRowData = currentRowData();
        const originCountry = controlValue('origin_country');
        if (isOriginOnlyChange()) {{
            const base = Object.assign({{}}, previousRowData || {{ idx: {idx} }});
            const wasProcessing = base.workflow_key === 'processing';
            const nextWorkflowKey = wasProcessing
                ? (base.approval_blocked ? 'blocked' : 'ready')
                : (base.workflow_key || 'ready');
            const nextWorkflowLabel = wasProcessing
                ? (base.approval_blocked ? blockedLabel : readyLabel)
                : (base.workflow_label || readyLabel);
            window.updateBatchReviewRow(Object.assign(base, {{
                idx: {idx},
                origin_country: originCountry || '—',
                workflow_key: nextWorkflowKey,
                workflow_label: nextWorkflowLabel,
                classification_confidence: base.classification_confidence === 'pending'
                    ? 'medium'
                    : (base.classification_confidence || 'medium'),
                approval_missing: wasProcessing ? '' : base.approval_missing,
                review_issue_labels: wasProcessing ? '' : base.review_issue_labels,
                review_reason_labels: wasProcessing ? [] : base.review_reason_labels,
                review_reason_summary: wasProcessing ? '' : base.review_reason_summary
            }}));
            return;
        }}
        const taricCodeRaw = controlValue('taric_code');
        window.updateBatchReviewRow({{
            idx: {idx},
            taric_code: classificationCodeDisplay(taricCodeRaw),
            taric_code_raw: taricCodeRaw,
            origin_country: originCountry || '—',
            duty_amount: null,
            duty_amount_display: '—',
            classification_confidence: 'pending',
            workflow_key: 'processing',
            workflow_label: processingLabel,
            approval_blocked: true,
            approval_missing: processingLabel,
            review_issue_labels: processingLabel,
            review_reason_labels: [processingLabel],
            review_reason_summary: processingLabel
        }});
    }}

    function setButtonLoading() {{
        root && root.classList.add('is-recalculating');
        button.classList.add('is-recalculating');
        button.textContent = '';
        const spinner = document.createElement('span');
        spinner.className = 'vibe-button-spinner';
        spinner.setAttribute('aria-hidden', 'true');
        button.appendChild(spinner);
        button.appendChild(document.createTextNode(button.dataset.loadingLabel || processingLabel));
    }}

    function restoreButton() {{
        root && root.classList.remove('is-recalculating');
        button.classList.remove('is-recalculating');
        button.textContent = '';
        const icon = document.createElement('i');
        icon.className = 'bi bi-floppy me-1';
        button.appendChild(icon);
        button.appendChild(document.createTextNode(button.dataset.idleLabel || {save_changes_title}));
        syncSaveOverrideState();
    }}

    function clearPendingTimeout() {{
        if (pendingTimeout) {{
            clearTimeout(pendingTimeout);
            pendingTimeout = null;
        }}
    }}

    controls.forEach(function(input) {{
        input.addEventListener('input', syncSaveOverrideState);
        input.addEventListener('change', syncSaveOverrideState);
    }});
    button.addEventListener('click', markRowProcessing);
    button.addEventListener('htmx:beforeRequest', function() {{
        setButtonLoading();
        clearPendingTimeout();
        pendingTimeout = setTimeout(function() {{
            if (previousRowData && window.updateBatchReviewRow) {{
                window.updateBatchReviewRow(previousRowData);
            }}
            restoreButton();
            showInlineToast(timeoutMessage);
            pendingTimeout = null;
        }}, 15000);
    }});
    button.addEventListener('htmx:afterRequest', function(event) {{
        clearPendingTimeout();
        if (event.detail && event.detail.successful) return;
        restoreButton();
    }});
    syncSaveOverrideState();
    window.__batchOriginBulkPromptSample = bulkPromptSample;
    window.__batchOriginBulkApplyLabel = bulkApplyLabel;
}})();
""")


def _packet_conflict_script(job_id: str, idx: int) -> object:
    """Return client behavior for inline packet conflict choices."""

    root_id = f"detail-tabs-{job_id}-{idx}"
    resolved_input_id = f"resolved-packet-conflict-fields-{job_id}-{idx}"
    return Script(f"""
(function() {{
    const root = document.getElementById('{root_id}');
    const resolvedInput = document.getElementById('{resolved_input_id}');
    if (!root || !resolvedInput) return;

    function resolvedFields() {{
        return String(resolvedInput.value || '')
            .split('|')
            .map(function(value) {{ return value.trim(); }})
            .filter(Boolean);
    }}

    function markResolved(wrapper) {{
        if (!wrapper) return;
        wrapper.classList.add('is-resolved');
        const field = wrapper.dataset.packetConflictField || '';
        const values = resolvedFields();
        if (field && values.indexOf(field) === -1) {{
            values.push(field);
            resolvedInput.value = values.join('|');
        }}
        const control = wrapper.querySelector('[data-packet-conflict-control]');
        if (control) {{
            control.classList.remove('is-conflicted');
            control.classList.add('is-resolved');
        }}
    }}

    function setControlValue(control, value) {{
        if (!control) return;
        const rawValue = String(value || '').trim();
        if (control.tagName === 'SELECT') {{
            const direct = Array.from(control.options).find(function(option) {{
                return option.value === rawValue;
            }});
            if (direct) {{
                control.value = direct.value;
            }} else {{
                const normalized = rawValue.toLowerCase();
                const match = Array.from(control.options).find(function(option) {{
                    return option.textContent.toLowerCase().indexOf(normalized) >= 0
                        || normalized.indexOf(option.value.toLowerCase()) >= 0;
                }});
                if (match) control.value = match.value;
            }}
        }} else {{
            control.value = rawValue;
        }}
        control.dispatchEvent(new Event('input', {{ bubbles: true }}));
        control.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }}

    root.querySelectorAll('[data-packet-conflict-option]').forEach(function(button) {{
        button.addEventListener('click', function() {{
            const wrapper = button.closest('[data-packet-conflict-field]');
            const control = wrapper ? wrapper.querySelector('[data-packet-conflict-control]') : null;
            setControlValue(control, button.dataset.packetConflictValue || '');
            markResolved(wrapper);
        }});
    }});

    root.querySelectorAll('[data-packet-conflict-manual]').forEach(function(input) {{
        input.addEventListener('keydown', function(event) {{
            if (event.key !== 'Enter') return;
            event.preventDefault();
            const wrapper = input.closest('[data-packet-conflict-field]');
            const control = wrapper ? wrapper.querySelector('[data-packet-conflict-control]') : null;
            setControlValue(control, input.value);
            markResolved(wrapper);
        }});
        input.addEventListener('change', function() {{
            const wrapper = input.closest('[data-packet-conflict-field]');
            const control = wrapper ? wrapper.querySelector('[data-packet-conflict-control]') : null;
            setControlValue(control, input.value);
            markResolved(wrapper);
        }});
    }});

    root.querySelectorAll('[data-packet-conflict-control]').forEach(function(control) {{
        control.addEventListener('change', function() {{
            if (!String(control.value || '').trim()) return;
            markResolved(control.closest('[data-packet-conflict-field]'));
        }});
    }});
}})();
""")


def _detail_summary_currency_value(value: object) -> str:
    """Return a legacy amount display value, or empty text for missing data."""

    return _source_currency_value_display(value, "")


def _formatted_amount_text(value: object) -> str:
    """Return a two-decimal reviewer-facing amount string."""

    text = _review_value_text(value)
    if not text:
        return ""
    try:
        amount = value if isinstance(value, Decimal) else Decimal(text.replace(",", ""))
    except (InvalidOperation, ValueError):
        return text
    return f"{amount:,.2f}"


def _source_currency_value_display(value: object, currency: object) -> str:
    """Return invoice-value display text in the source transaction currency."""

    text = _formatted_amount_text(value)
    if not text:
        return ""
    currency_text = _review_value_text(currency).upper()
    return f"{text} {currency_text}" if currency_text else text


def _eur_currency_value_display(value: object) -> str:
    """Return customs value or duty display text in EUR."""

    text = _formatted_amount_text(value)
    return f"€ {text}" if text else ""


def _percentage_value_display(value: object) -> str:
    """Return a two-decimal percentage display value."""

    text = _formatted_amount_text(value)
    return f"{text}%" if text else ""


def _review_grid_money_payload(item_data: dict[str, object]) -> dict[str, str]:
    """Return preformatted money fields used by AG Grid and SSE updates."""

    return {
        "invoice_value_display": _source_currency_value_display(
            item_data.get("invoice_value"),
            item_data.get("currency"),
        )
        or "—",
        "customs_value_display": _eur_currency_value_display(
            item_data.get("customs_value")
        )
        or "—",
        "duty_rate_display": _percentage_value_display(item_data.get("duty_rate"))
        or "—",
        "duty_amount_display": _eur_currency_value_display(
            item_data.get("duty_amount")
        )
        or "—",
    }


def _projected_review_grid_money_payload(
    item_data: dict[str, object],
    decision: CustomsDecisionTableRow | None,
) -> dict[str, object]:
    """Overlay current snapshot decisions on stale line-level display fields.

    This is a display-only projection. It deliberately keeps provisional and
    review state explicit instead of mutating the processed line item or
    presenting an incomplete valuation as final.
    """

    payload: dict[str, object] = dict(_review_grid_money_payload(item_data))
    if decision is None:
        payload.update(
            customs_value_provisional=False,
            duty_provisional=False,
        )
        return payload

    line_id = str(item_data.get("line_id") or "")
    if line_id and decision.line_id != line_id:
        payload.update(
            customs_value_provisional=False,
            duty_provisional=False,
        )
        return payload

    customs_value = decision.customs_value.amount
    duty_rate = decision.duty.rate_percent
    duty_amount = decision.duty.amount
    duty_amount_derived = False
    if duty_amount is None and customs_value is not None and duty_rate is not None:
        duty_amount = customs_value * duty_rate / Decimal("100")
        duty_amount_derived = True

    if customs_value is not None:
        payload["customs_value"] = float(customs_value)
        payload["customs_value_display"] = _eur_currency_value_display(customs_value)
    if duty_rate is not None:
        payload["duty_rate"] = float(duty_rate)
        payload["duty_rate_display"] = _percentage_value_display(duty_rate)
    if duty_amount is not None:
        payload["duty_amount"] = float(duty_amount)
        payload["duty_amount_display"] = _eur_currency_value_display(duty_amount)

    payload["customs_value_provisional"] = decision.customs_value.provisional
    payload["duty_provisional"] = bool(
        duty_amount_derived
        or decision.customs_value.provisional
        or decision.duty.state is not CustomsDecisionCellState.CONFIRMED
    )
    return payload


def _working_rows_need_review(job: BatchJob) -> bool:
    """Return whether any extracted-goods row still needs reviewer action."""

    queue_rows = build_review_queue_rows(list(job.items))
    return any(
        _workflow_state(_item_to_dict(item), queue_rows[index])[0]
        in {"blocked", "needs_review"}
        for index, item in enumerate(job.items)
    )


def _current_customs_decisions_by_line(
    job: BatchJob,
) -> dict[str, CustomsDecisionTableRow]:
    """Return current snapshot-bound decisions keyed by declaration line."""

    projection = build_customs_decision_table(job)
    if projection.status != "ready":
        return {}
    return {row.line_id: row for row in projection.rows}


def CustomsDecisionTable(job_id: str, job: BatchJob) -> object | None:
    """Render the snapshot-bound four-output Customs Decisions table.

    The component deliberately consumes the pure table projection instead of
    rebuilding classification, origin, duty, or valuation logic in the UI.
    """

    if _working_rows_need_review(job):
        return None
    projection = build_customs_decision_table(job)
    if projection.status != "ready":
        return None
    indices = {
        item.line_id: index
        for index, item in enumerate(job.items)
        if item.line_id
    }
    return Div(
        Div(
            Div(
                H3("Customs Decisions", cls="h5 mb-1"),
                P(
                    "Available decisions remain visible while other domains need review.",
                    cls="text-muted small mb-0",
                ),
            ),
            A(
                "View source",
                href=f"/batch/packet-review/{job_id}/surface",
                cls="btn btn-sm btn-outline-secondary",
            ),
            cls="d-flex justify-content-between align-items-start gap-3 mb-3",
        ),
        Div(
            Table(
                Thead(
                    Tr(
                        Th("Goods", scope="col"),
                        Th("TARIC code", scope="col"),
                        Th("Origin", scope="col"),
                        Th("Customs duty", scope="col"),
                        Th("Customs value", scope="col"),
                        Th("Declaration status", scope="col"),
                    )
                ),
                Tbody(
                    *(
                        _customs_decision_table_row(
                            job_id,
                            row,
                            item_index=indices.get(row.line_id),
                        )
                        for row in projection.rows
                    )
                ),
                cls="table table-sm align-middle mb-0",
            ),
            cls="table-responsive",
        ),
        _customs_decision_summary(projection),
        cls="review-table-card mt-3 p-3",
        id="customs-decisions-table",
        data_snapshot_id=projection.source_snapshot_id,
        data_snapshot_sha256=projection.source_snapshot_sha256,
    )


def _customs_decision_table_row(
    job_id: str,
    row: object,
    *,
    item_index: int | None,
) -> object:
    """Render one accessible, source-linked Customs Decisions row."""

    return Tr(
        Td(
            Div(getattr(row, "description", ""), cls="fw-semibold"),
            Small(
                f"Line {getattr(row, 'line_id', '')}",
                cls="text-muted d-block",
            ),
        ),
        Td(_customs_decision_cell_content(row.taric, item_index, job_id, "classification")),
        Td(_customs_decision_cell_content(row.origin, item_index, job_id, "origin")),
        Td(_customs_decision_cell_content(row.duty, item_index, job_id, "valuation")),
        Td(_customs_decision_cell_content(row.customs_value, item_index, job_id, "valuation")),
        Td(
            Span(
                str(getattr(row, "declaration_status", "not_checked")).replace("_", " "),
                cls="badge text-bg-light text-dark text-capitalize",
            ),
            _customs_decision_reason(getattr(row, "blocker_reason_codes", ())),
        ),
    )


def _customs_decision_cell_content(
    cell: object,
    item_index: int | None,
    job_id: str,
    active_tab: str,
) -> object:
    """Render a cell value, typed state, first reason, and domain link."""

    value = _customs_decision_cell_value(cell)
    state = getattr(cell, "state", CustomsDecisionCellState.NOT_CHECKED)
    state_text = getattr(state, "value", state).replace("_", " ")
    action = (
        Button(
            (
                t("batch.customs_decision_enter_required_data")
                if state is CustomsDecisionCellState.REQUIRES_INPUT
                else t("batch.customs_decision_review")
            ),
            type="button",
            cls="btn btn-link btn-sm p-0 mt-1",
            hx_get=f"/batch/item/{job_id}/{item_index}/detail?active_tab={active_tab}",
            hx_target="#detail-panel-container",
            hx_swap="innerHTML",
        )
        if item_index is not None
        else None
    )
    return Div(
        Span(value, cls="d-block fw-semibold" if value else "d-block"),
        Span(
            state_text,
            cls="badge text-bg-light text-dark text-capitalize",
            aria_label=f"Status: {state_text}",
        ),
        _customs_decision_reason(getattr(cell, "reason_codes", ())),
        Small(
            t("batch.customs_decision_provisional_value"),
            cls="text-warning-emphasis d-block mt-1",
        )
        if getattr(cell, "provisional", False)
        else None,
        action,
    )


def _customs_decision_cell_value(cell: object) -> str:
    """Format one projected cell without converting absent values to zero."""

    code = getattr(cell, "code", None) or getattr(cell, "cn_code", None)
    if code:
        return str(code)
    country_code = getattr(cell, "country_code", None)
    if country_code:
        label = getattr(cell, "country_label", None)
        return f"{country_code} — {label}" if label else str(country_code)
    amount = getattr(cell, "amount", None)
    rate = getattr(cell, "rate_percent", None)
    currency = getattr(cell, "currency", None)
    if rate is not None and amount is not None:
        amount_text = f"{amount:,.2f}" + (f" {currency}" if currency else "")
        return f"{rate:g}% · {amount_text}"
    if rate is not None:
        return f"{rate:g}%"
    if amount is not None:
        return f"{amount:,.2f}" + (f" {currency}" if currency else "")
    return "Value unavailable"


def _customs_decision_reason(reason_codes: object) -> object | None:
    """Show the first stable unresolved reason without exposing raw evidence."""

    reasons = [str(value) for value in reason_codes if str(value).strip()]
    return Small(reasons[0], cls="text-muted d-block mt-1") if reasons else None


def _customs_decision_summary(projection: CustomsDecisionTableProjection) -> object | None:
    """Render allocation context without copying shipment totals into rows."""

    summary = projection.summary
    if summary.shipment_customs_value is None:
        return None
    total = f"{summary.shipment_customs_value:,.2f}"
    if summary.currency:
        total = f"{total} {summary.currency}"
    if summary.provisional:
        detail = t("batch.customs_decision_provisional_summary")
    elif summary.line_allocations_reconciled:
        detail = "Line allocations reconcile to the shipment total."
    else:
        detail = summary.reason_codes[0] if summary.reason_codes else "Line allocations need review."
    return Div(
        Strong(
            f"{t('batch.customs_decision_provisional_base')}: {total}"
            if summary.provisional
            else f"Shipment customs value: {total}"
        ),
        Span(detail, cls="text-muted small ms-2"),
        cls="small mt-2",
    )


def review_grid_row_payload(
    idx: int,
    item: object,
    *,
    customs_decision: CustomsDecisionTableRow | None = None,
    packet_review_summary: PacketReviewSummary | None = None,
    total_rows: int | None = None,
) -> dict[str, object]:
    """Return one AG Grid row payload for a batch review item.

    Args:
        idx: Zero-based item index in the batch job.
        item: Processed line item or serialized item mapping.
        packet_review_summary: Optional packet issues used by result filters.
        total_rows: Total result rows used for issue-to-row routing.

    Returns:
        Row data with server-formatted display values and workflow metadata.
    """

    d = _item_to_dict(item)
    queue_row = build_review_queue_rows([d])[0]
    is_processing_item = _is_processing_item(d)
    if is_processing_item:
        conf = "pending"
    else:
        conf = _classification_confidence_state(d)
    missing_regulatory_fields = _missing_regulatory_review_fields_for_data(d)
    classification_confirmation_missing = _classification_confirmation_missing_for_data(d)
    raw_taric_code = d.get("taric_code", "")
    intermediate_taric_blocked = _is_intermediate_taric_code(raw_taric_code)
    workflow_key, workflow_label = _workflow_state(d, queue_row)
    if intermediate_taric_blocked:
        workflow_key, workflow_label = "blocked", t("batch.workflow_blocked")
    if is_processing_item:
        reason_labels = [t("batch.workflow_processing")]
    else:
        reason_labels = _review_reason_labels(d, queue_row)
    if not is_processing_item and _origin_physical_acknowledged_for_data(d):
        acknowledgement_label = t("batch.origin_physical_proof_acknowledged")
        if acknowledgement_label not in reason_labels:
            reason_labels.append(acknowledgement_label)
    approval_missing = _field_labels(missing_regulatory_fields)
    if classification_confirmation_missing:
        approval_missing = (
            f"{approval_missing}; {_classification_confirmation_blocker_text(d)}"
            if approval_missing
            else _classification_confirmation_blocker_text(d)
        )
    if intermediate_taric_blocked:
        blocker_text = _intermediate_taric_blocker_text()
        approved_reason = t("batch.review_reason_approved")
        reason_labels = [label for label in reason_labels if label != approved_reason]
        approval_missing = _append_approval_missing(approval_missing, blocker_text)
        if blocker_text not in reason_labels:
            reason_labels.append(blocker_text)
    if is_processing_item:
        approval_missing = t("batch.workflow_processing")
    approved = bool(d.get("approved", False)) and not intermediate_taric_blocked
    money_payload = _projected_review_grid_money_payload(d, customs_decision)
    payload: dict[str, object] = {
        "select": approved and not is_processing_item,
        "description": d.get("description", ""),
        "taric_code": _classification_grid_code_display(raw_taric_code),
        "taric_code_raw": raw_taric_code,
        "clarification": "Resolved"
        if d.get("resolution_status") == "resolved"
        else (d.get("clarification") or d.get("clarification_needed") or ""),
        "classification_confidence": conf,
        "regulatory_review": _regulatory_review_status(d),
        "approval_blocked": bool(missing_regulatory_fields)
        or classification_confirmation_missing
        or intermediate_taric_blocked
        or is_processing_item,
        "approval_missing": approval_missing,
        "review_issue_labels": ", ".join(reason_labels),
        "review_reason_labels": reason_labels,
        "review_reason_summary": " • ".join(reason_labels),
        "workflow_key": workflow_key,
        "workflow_label": workflow_label,
        "origin_country": d.get("origin_country") or "—",
        "invoice_value": d.get("invoice_value"),
        "currency": d.get("currency"),
        "customs_value": money_payload.get("customs_value", d.get("customs_value")),
        "duty_rate": money_payload.get("duty_rate", d.get("duty_rate")),
        "duty_amount": money_payload.get("duty_amount", d.get("duty_amount")),
        **money_payload,
        "approved": approved,
        "idx": idx,
    }
    result_packet_summary = _result_review_packet_summary(packet_review_summary)
    if result_packet_summary and _packet_review_sections(result_packet_summary):
        payload["packet_review_sections"] = _packet_review_sections_for_grid_row(
            item,
            payload,
            result_packet_summary,
            total_rows=max(1, total_rows or 1),
        )
    return payload


def _dedupe_strings(values: list[str]) -> list[str]:
    results: list[str] = []
    for value in values:
        text = value.strip()
        if text and text not in results:
            results.append(text)
    return results


def _ecj_references_from_item_data(item_data: dict[str, object]) -> list[str]:
    """Return compact ECJ references from serialized item data."""

    rulings = item_data.get("ecj_rulings")
    if not isinstance(rulings, list):
        return []
    references: list[str] = []
    for raw_ruling in rulings:
        ruling = _item_to_dict(raw_ruling)
        case_number = _text_value(ruling, "case_number")
        title = _text_value(ruling, "title")
        if case_number and title:
            references.append(f"{case_number}: {title}")
        elif case_number:
            references.append(case_number)
    return references


def _split_legal_context_rows(rows: list[str]) -> list[str]:
    """Return legal-context rows split from backend ``#`` packed strings.

    Args:
        rows: Raw legal note, BTI, or ECJ reference strings.

    Returns:
        Human-readable rows with empty fragments removed and order preserved.

    Raises:
        None.
    """

    split_rows: list[str] = []
    for row in rows:
        for part in str(row or "").replace("\r", "\n").split("#"):
            clean_part = part.strip(" \n\t")
            if clean_part:
                split_rows.append(clean_part)
    return _dedupe_strings(split_rows)


def _classification_candidate_source_label(source: str) -> str:
    """Return localized candidate-source copy for the side panel."""

    labels = {
        "model_primary": t("batch.model_primary"),
        "model_alternative": t("batch.model_alternative"),
        "reviewer_input": t("batch.reviewer_candidate"),
        "reviewer_supplied": t("batch.reviewer_candidate"),
        "candidate": t("batch.candidate"),
    }
    return labels.get(source, _humanize_snake_case_display(source) or t("batch.candidate"))


def _classification_candidate_reasoning_text(value: object) -> str:
    """Return candidate reasoning without leaked workflow labels like ``Used``."""

    text = _humanize_snake_case_display(value)
    if not text:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    label_leaks = {
        "used",
        "употребявани",
        "използвани",
        "използвано",
        "използвана",
    }
    while lines and _review_label_lookup_key(lines[0]) in label_leaks:
        lines.pop(0)
    return "\n".join(lines)


def _classification_confidence_label(value: object) -> str:
    """Return localized confidence copy for the classification workbench pill."""

    key = str(value or "medium").lower()
    reviewer_labels = {
        "manual": t("batch.manual_entry"),
        "confirmed": t("batch.confirmed_entry"),
        "pending": t("batch.workflow_processing"),
    }
    if key in reviewer_labels:
        return reviewer_labels[key]
    if key in {"high", "medium", "low"}:
        return f"{t(f'table.{key}')} {t('lbl.confidence').lower()}"
    return f"{_humanize_snake_case_display(key).upper()} {t('lbl.confidence').lower()}"


_CONFIDENCE_COPY_BG: dict[str, str] = {
    "Evidence is specific, consistent, and sufficient for reviewer confirmation.": (
        "Доказателствата са конкретни, последователни и достатъчни за потвърждение от експерт."
    ),
    "Evidence supports a likely answer, but one or more material facts should be reviewed.": (
        "Доказателствата подкрепят вероятен отговор, но един или повече съществени факта трябва да бъдат прегледани."
    ),
    "Evidence is incomplete, conflicting, or model-dependent; reviewer confirmation is required.": (
        "Доказателствата са непълни, противоречиви или зависими от модела; необходимо е потвърждение от експерт."
    ),
    "The classification is based on the description 'Ford Fusion 2017'. The exact engine displacement is not provided.": (
        "Класификацията се основава на описанието 'Ford Fusion 2017'. Точният работен обем на двигателя не е посочен."
    ),
}


def _looks_like_unlocalized_english(text: str) -> bool:
    """Return whether text appears to be untranslated English copy."""

    if re.search(r"[А-Яа-я]", text):
        return False
    return bool(
        re.search(
            r"\b(the|evidence|classification|supports|reviewed|based|description|provided|confidence)\b",
            text,
            re.IGNORECASE,
        )
    )


def _localized_confidence_text(value: object) -> str:
    """Return localized confidence copy for standardized explanation strings."""

    text = _humanize_snake_case_display(value)
    if not text or get_lang() != "bg":
        return text
    mapped = _CONFIDENCE_COPY_BG.get(text)
    if mapped:
        return mapped
    if _looks_like_unlocalized_english(text):
        return t("batch.confidence_explanation_review_required")
    return text


def _confidence_source_label(value: object) -> str:
    """Return localized label for confidence source enums."""

    key = str(value or "mixed").strip().lower().replace("-", "_")
    labels = {
        "model": t("batch.confidence_source_model"),
        "deterministic": t("batch.confidence_source_deterministic"),
        "mixed": t("batch.confidence_source_mixed"),
        "reviewer": t("batch.confidence_source_reviewer"),
        "manual": t("batch.confidence_source_reviewer"),
        "confirmed": t("batch.confidence_source_reviewer"),
        "reviewer_confirmed": t("batch.confidence_source_reviewer"),
        "manual_reviewer": t("batch.confidence_source_reviewer"),
    }
    return labels.get(key, _humanize_snake_case_display(key))


def _classification_workbench_panel(
    item_data: dict[str, object],
) -> object | None:
    """Render the declaration classification workbench summary."""

    workbench = _classification_workbench_data(item_data)
    if not workbench:
        return None

    workbench_bti_refs = _string_list(workbench.get("bti_references"))
    workbench_ecj_refs = _string_list(workbench.get("ecj_references"))
    workbench_legal_notes = _string_list(workbench.get("legal_notes"))
    reviewer_owned_classification = bool(item_data.get("user_edited")) or str(
        workbench.get("confidence") or ""
    ).lower() in {"manual", "manual_reviewer", "reviewer_confirmed"}
    candidates = workbench.get("candidates")
    candidate_cards: list[object] = []
    if isinstance(candidates, list):
        for raw_candidate in candidates[:5]:
            candidate = _item_to_dict(raw_candidate)
            code = _text_value(candidate, "taric_code")
            display_code = code or _text_value(candidate, "display_code")
            if not display_code:
                continue
            selected = bool(candidate.get("selected"))
            if reviewer_owned_classification and not selected:
                continue
            source = str(candidate.get("source") or "candidate")
            reasoning = _classification_candidate_reasoning_text(
                _text_value(candidate, "reasoning")
            )
            reasoning_needs_toggle = (
                source == "model_alternative"
                and len(reasoning) > _ALTERNATIVE_REASON_COLLAPSE_CHAR_LIMIT
            )
            reasoning_cls = "vibe-candidate-reason-text"
            if source == "model_alternative":
                reasoning_cls = (
                    "vibe-alt-reason-text is-clamped"
                    if reasoning_needs_toggle
                    else "vibe-alt-reason-text"
                )
            candidate_additional_codes = _additional_codes_from_data(
                candidate.get("additional_codes")
            )
            duty_rate = _text_value(candidate, "duty_rate")
            regulatory_exposure = _text_value(candidate, "regulatory_exposure")
            bti_refs = _string_list(candidate.get("bti_references"))
            ecj_refs = _string_list(candidate.get("ecj_references"))
            legal_notes = _string_list(candidate.get("legal_notes"))
            if selected:
                bti_refs = bti_refs or workbench_bti_refs
                ecj_refs = ecj_refs or workbench_ecj_refs
                legal_notes = legal_notes or workbench_legal_notes
            candidate_cards.append(
                Div(
                    Div(
                        Span(
                            f"#{_text_value(candidate, 'rank') or len(candidate_cards) + 1}",
                            style="font-size:12px; font-weight:600; color:#64748B;",
                        ),
                        Span(
                            display_code,
                            cls="vibe-classification-candidate-code taric-code",
                        ),
                        Span(
                            t("batch.selected")
                            if selected
                            else _classification_candidate_source_label(source),
                            style=(
                                "font-size:11px; font-weight:600; color:#166534; background:#DCFCE7; "
                                "border-radius:6px; padding:8px;"
                            )
                            if selected
                            else (
                                "font-size:11px; font-weight:600; color:#64748B; background:#F8FAFC; "
                                "border-radius:6px; padding:8px;"
                            ),
                        ),
                        style="display:flex; align-items:center; gap:8px; margin-bottom:4px;",
                    ),
                    Div(
                        _text_value(candidate, "description") or t("batch.no_description_supplied"),
                        style="font-size:13px; color:#334155; margin-bottom:4px;",
                    ),
                    Div(
                        Span(t("batch.additional_taric_codes_label"), style="font-size:12px; font-weight:600; color:#64748B;"),
                        Span(
                            ", ".join(candidate_additional_codes),
                            style=(
                                "font-family:'JetBrains Mono', monospace; font-size:12px; "
                                "font-weight:600; color:#0F172A;"
                            ),
                        ),
                        style="display:flex; justify-content:space-between; gap:8px; margin-bottom:4px;",
                    )
                    if candidate_additional_codes
                    else None,
                    Div(
                        Div(t("batch.applied_logic"), cls="vibe-candidate-reason-label"),
                        P(
                            reasoning,
                            cls=reasoning_cls,
                        ),
                        Button(
                            t("batch.show_more"),
                            type="button",
                            cls="vibe-alt-show-more",
                            onclick=(
                                "const p=this.previousElementSibling;"
                                "const expanded=p.classList.toggle('is-expanded');"
                                f"this.textContent=expanded ? '{t('batch.show_less')}' : '{t('batch.show_more')}';"
                            ),
                        )
                        if reasoning_needs_toggle
                        else None,
                        cls=(
                            "vibe-alt-reason-wrap"
                            if source == "model_alternative"
                            else "vibe-candidate-reason-wrap"
                        ),
                    )
                    if reasoning
                    else None,
                    Div(
                        Span(t("batch.candidate_duty"), cls="vibe-classification-kv-label"),
                        Span(
                            f"{duty_rate}%" if duty_rate else t("batch.not_surfaced"),
                            cls="vibe-classification-kv-value",
                        ),
                        cls="vibe-classification-kv-row",
                    )
                    if selected or duty_rate
                    else None,
                    Div(
                        Span(t("batch.regulatory_exposure"), cls="vibe-classification-kv-label"),
                        Span(
                            regulatory_exposure,
                            cls="vibe-classification-kv-value",
                        ),
                        cls="vibe-classification-kv-row",
                    )
                    if _candidate_regulatory_exposure_is_surfaceable(regulatory_exposure)
                    else None,
                    _classification_context_section(
                        t("batch.legal_basis"),
                        legal_notes[:5],
                    )
                    if legal_notes
                    else None,
                    _classification_context_section(
                        t("batch.bti_ecj_evidence"),
                        [
                            *[f"BTI {ref}" for ref in bti_refs[:2]],
                            *[f"ECJ {ref}" for ref in ecj_refs[:2]],
                        ],
                        collapse_threshold=3,
                    )
                    if bti_refs or ecj_refs
                    else None,
                    cls="vibe-classification-candidate-card",
                    style="border:1px solid #E2E8F0; border-radius:8px; padding:12px; margin-bottom:8px;",
                )
            )

    ready = bool(workbench.get("can_advance_to_taric_enrichment"))
    confidence_explanation = _item_to_dict(workbench.get("confidence_explanation"))
    confidence_help = _confidence_tooltip_text(confidence_explanation)
    return Div(
        Span(t("batch.classification_workbench"), cls="visually-hidden"),
        Div(
            Span(
                Span(_classification_confidence_label(workbench.get("confidence"))),
                I(
                    cls="bi bi-info-circle vibe-confidence-help",
                    title=confidence_help,
                    aria_label=confidence_help,
                )
                if confidence_help
                else None,
                cls=f"vibe-conf-pill vibe-conf-{workbench.get('confidence') or 'medium'}",
            ),
            Span(
                t("batch.ready_for_taric_enrichment")
                if ready
                else t("batch.reviewer_approval_required"),
                style=(
                    "font-size:12px; font-weight:600; color:#166534;"
                    if ready
                    else "font-size:12px; font-weight:600; color:#854D0E;"
                ),
            ),
            style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:12px;",
        ),
        _confidence_missing_attributes_panel(confidence_explanation),
        Div(*candidate_cards)
        if candidate_cards
        else Div(
            P(t("batch.no_candidate_codes"), style="font-size:13px; color:#64748B;"),
        ),
        style="padding:16px;",
    )


def _classification_confirmation_panel(
    job_id: str,
    idx: int,
    item_data: dict[str, object],
) -> object | None:
    """Render the explicit reviewer action required by the approval gate."""

    if not _classification_confirmation_missing_for_data(item_data):
        return None
    return Div(
        Div(
            I(cls="bi bi-shield-check me-2", aria_hidden="true"),
            Div(
                Div(
                    t("batch.classification_confirmation_label"),
                    cls="fw-semibold",
                ),
                Div(
                    t("batch.confirm_classification_before_approval"),
                    cls="small text-muted",
                ),
            ),
            cls="d-flex align-items-start mb-3",
        ),
        Button(
            I(cls="bi bi-check-circle me-1", aria_hidden="true"),
            f"{t('btn.confirm')}: {t('batch.tab_classification')}",
            type="button",
            cls="vibe-batch-action-btn vibe-batch-action-primary w-100",
            hx_post=f"/batch/item/{job_id}/{idx}/review",
            hx_target="#detail-panel-container",
            hx_swap="outerHTML",
            data_classification_confirmation_action="true",
        ),
        cls="vibe-detail-domain-card",
    )


def _confidence_tooltip_text(explanation: dict[str, object]) -> str:
    """Return compact confidence explanation text for badge tooltip."""

    if not explanation:
        return ""

    def clean_tooltip_part(value: object) -> str:
        text = _localized_confidence_text(value)
        return re.sub(r"\*\*(.*?)\*\*", r"\1", text).strip()

    parts: list[str] = []
    meaning = clean_tooltip_part(explanation.get("calibrated_meaning"))
    why = clean_tooltip_part(explanation.get("explanation"))
    if meaning:
        parts.append(f"{t('batch.meaning_label')}: {meaning}")
    if why:
        parts.append(f"{t('batch.why_label')}: {why}")
    for reason in _string_list(explanation.get("downgrade_reasons"))[:3]:
        localized_reason = clean_tooltip_part(reason)
        if localized_reason:
            parts.append(localized_reason)
    return " ".join(parts)


def _confidence_missing_attributes_panel(
    explanation: dict[str, object],
) -> object | None:
    """Render only actionable missing attributes from confidence metadata."""

    if not explanation:
        return None
    missing_attributes = _string_list(explanation.get("missing_classification_attributes"))
    if not missing_attributes:
        return None
    return Div(
        Div(t("batch.missing_classification_attributes"), cls="vibe-confidence-missing-title"),
        Ul(
            *[
                Li(attribute)
                for attribute in missing_attributes
            ],
            cls="vibe-confidence-missing-list",
        ),
        cls="vibe-confidence-missing-block",
    )


def _classification_context_section(
    title: str,
    rows: list[str],
    *,
    collapse_threshold: int = 5,
) -> object:
    """Render a compact classification context list."""

    context_rows = _split_legal_context_rows(rows)
    should_collapse = len(context_rows) >= collapse_threshold
    list_cls = (
        "vibe-legal-context-list is-collapsed"
        if should_collapse
        else "vibe-legal-context-list"
    )
    return Div(
        Div(title, cls="vibe-legal-context-heading"),
        Ul(
            *[
                Li(_humanize_snake_case_display(row))
                for row in context_rows
            ],
            cls=list_cls,
        )
        if context_rows
        else P(t("batch.no_context_surfaced"), style="font-size:13px; color:#64748B; margin:4px 0 0;"),
        Button(
            t("batch.show_more"),
            type="button",
            cls="vibe-legal-context-toggle",
            onclick=(
                "const list=this.previousElementSibling;"
                "const expanded=list.classList.toggle('is-expanded');"
                "list.classList.toggle('is-collapsed', !expanded);"
                f"this.textContent=expanded ? '{t('batch.show_less')}' : '{t('batch.show_more')}';"
            ),
        )
        if should_collapse
        else None,
        style="border-top:1px solid #F1F5F9; padding-top:12px; margin-top:8px;",
    )


def _line_decision_synthesis_data(
    item_data: dict[str, object],
    decision_synthesis: object | None,
    idx: int,
) -> dict[str, object]:
    """Return the line-level decision synthesis mapping for the detail panel."""

    raw_synthesis = (
        decision_synthesis
        if decision_synthesis is not None
        else item_data.get("decision_synthesis")
        or item_data.get("batch_decision_synthesis")
    )
    synthesis_data = _item_to_dict(raw_synthesis)
    if not synthesis_data:
        return {}
    line_summaries = synthesis_data.get("line_summaries")
    if isinstance(line_summaries, list):
        if 0 <= idx < len(line_summaries):
            return _item_to_dict(line_summaries[idx])
        if line_summaries:
            return _item_to_dict(line_summaries[0])
        return {}
    if any(
        key in synthesis_data
        for key in (
            "selected_taric_code",
            "product_identity_summary",
            "classification_reasoning",
            "evidence_table",
        )
    ):
        return synthesis_data
    return {}


def _synthesis_evidence_entries(
    line_synthesis: dict[str, object],
    *domains: str,
) -> list[dict[str, object]]:
    """Return synthesis evidence entries, optionally filtered by domain."""

    wanted = {domain.lower() for domain in domains}
    entries: list[dict[str, object]] = []
    raw_entries = line_synthesis.get("evidence_table")
    if not isinstance(raw_entries, list):
        return entries
    for raw_entry in raw_entries:
        entry = _item_to_dict(raw_entry)
        if not entry:
            continue
        domain = _review_value_text(entry.get("domain")).lower()
        if wanted and domain not in wanted:
            continue
        entries.append(entry)
    return entries


def _synthesis_values_for_keys(
    entries: list[dict[str, object]],
    key_fragments: tuple[str, ...],
) -> list[str]:
    """Return evidence values whose fact key contains one of the fragments."""

    values: list[str] = []
    for entry in entries:
        fact_key = _review_value_text(entry.get("fact_key")).lower()
        if not any(fragment in fact_key for fragment in key_fragments):
            continue
        value = _review_value_text(entry.get("value"))
        if value:
            values.append(value)
    return _dedupe_strings(values)


def _synthesis_detail_row(label: str, value: object, *, monospace: bool = False) -> object | None:
    """Render one compact synthesis detail row."""

    text = _humanize_snake_case_display(value)
    if not text:
        return None
    value_cls = "vibe-detail-summary-value"
    if monospace:
        value_cls += " font-monospace"
    return Div(
        Span(label, cls="vibe-detail-summary-label"),
        Span(text, cls=value_cls),
        cls="vibe-detail-kv-row vibe-detail-kv-row-stack",
    )


def _synthesis_evidence_list(
    entries: list[dict[str, object]],
    *,
    limit: int = 8,
) -> object | None:
    """Render compact synthesis evidence table entries."""

    rows: list[object] = []
    for entry in entries[:limit]:
        fact_key = _humanize_snake_case_display(entry.get("fact_key"))
        value = _review_value_text(entry.get("value"))
        source = _review_value_text(entry.get("source_document"))
        note = _review_value_text(entry.get("note"))
        excerpt = _review_value_text(entry.get("excerpt"))
        if not value and not excerpt:
            continue
        meta = " · ".join(part for part in (fact_key, source, note) if part)
        rows.append(
            Li(
                Span(value or excerpt, cls="vibe-synthesis-evidence-value"),
                Span(meta, cls="vibe-synthesis-evidence-meta") if meta else None,
            )
        )
    if not rows:
        return None
    return Div(
        Div("Evidence table", cls="vibe-detail-summary-label"),
        Ul(*rows, cls="vibe-synthesis-evidence-list"),
        cls="vibe-synthesis-evidence-block",
    )


def _line_classification_evidence_panel(
    line_synthesis: dict[str, object],
) -> object | None:
    """Render classification evidence and candidate comparison from synthesis."""

    if not line_synthesis:
        return None
    classification_entries = _synthesis_evidence_entries(
        line_synthesis,
        "classification",
        "packing",
    )
    technical_values = _dedupe_strings(
        [
            *_synthesis_values_for_keys(
                classification_entries,
                (
                    "material",
                    "polymer",
                    "density",
                    "specific_gravity",
                    "technical",
                ),
            ),
        ]
    )
    physical_values = _dedupe_strings(
        [
            *_synthesis_values_for_keys(
                classification_entries,
                (
                    "physical_presentation",
                    "package",
                    "pallet",
                    "bags",
                ),
            ),
        ]
    )
    document_codes = _synthesis_values_for_keys(
        classification_entries,
        ("document_hs_code", "hs_code", "taric_code"),
    )
    rejected = [
        _item_to_dict(raw_alternative)
        for raw_alternative in _object_list(line_synthesis.get("rejected_alternatives"))
    ]
    rejected_rows = [
        Li(
            Span(_review_value_text(alternative.get("code")), cls="font-monospace"),
            " rejected",
            Span(
                f": {_review_value_text(alternative.get('reason'))}",
                cls="vibe-synthesis-rejection-reason",
            )
            if _review_value_text(alternative.get("reason"))
            else None,
        )
        for alternative in rejected
        if _review_value_text(alternative.get("code"))
    ]
    blocker_rows = [
        Li(_humanize_snake_case_display(value))
        for value in _string_list(line_synthesis.get("blockers"))
        if _humanize_snake_case_display(value)
    ]
    reviewer_action_rows = [
        Li(_humanize_snake_case_display(value))
        for value in _string_list(line_synthesis.get("reviewer_actions"))
        if _humanize_snake_case_display(value)
    ]
    rows = [
        _synthesis_detail_row(
            "Product identity",
            line_synthesis.get("product_identity_summary"),
        ),
        _synthesis_detail_row(
            "Physical presentation",
            "; ".join(physical_values),
        ),
        _synthesis_detail_row(
            "Technical evidence",
            "; ".join(technical_values),
        ),
        _synthesis_detail_row(
            "Document-supplied codes",
            "; ".join(document_codes),
            monospace=True,
        ),
        _synthesis_detail_row(
            "Selected TARIC",
            line_synthesis.get("selected_taric_code"),
            monospace=True,
        ),
        _synthesis_detail_row(
            "Classification reasoning",
            line_synthesis.get("classification_reasoning"),
        ),
        Div(
            Div("Rejected alternatives", cls="vibe-detail-summary-label"),
            Ul(*rejected_rows, cls="vibe-synthesis-rejection-list"),
            cls="vibe-synthesis-rejections",
        )
        if rejected_rows
        else None,
        Div(
            Div("Missing/conflicting evidence", cls="vibe-detail-summary-label"),
            Ul(*blocker_rows, cls="vibe-synthesis-evidence-list"),
            cls="vibe-synthesis-evidence-block",
        )
        if blocker_rows
        else None,
        Div(
            Div("Reviewer actions", cls="vibe-detail-summary-label"),
            Ul(*reviewer_action_rows, cls="vibe-synthesis-evidence-list"),
            cls="vibe-synthesis-evidence-block",
        )
        if reviewer_action_rows
        else None,
        _synthesis_evidence_list(classification_entries),
    ]
    visible_rows = [row for row in rows if row is not None]
    if not visible_rows:
        return None
    return Div(*visible_rows, style="padding:16px;")


def _line_decision_domain_panel(
    line_synthesis: dict[str, object],
    *,
    title: str,
    summary_key: str,
    domains: tuple[str, ...],
) -> object | None:
    """Render one origin or valuation decision synthesis card."""

    if not line_synthesis:
        return None
    summary = _review_value_text(line_synthesis.get(summary_key))
    entries = _synthesis_evidence_entries(line_synthesis, *domains)
    if not summary and not entries:
        return None
    return Div(
        Div(title, cls="vibe-detail-summary-title"),
        P(summary, cls="vibe-detail-subtitle") if summary else None,
        _synthesis_evidence_list(entries, limit=6),
        cls="vibe-detail-domain-card",
    )


def ProvisionalValuationPanel(
    job_id: str,
    idx: int,
    item_data: dict[str, object],
) -> object:
    """Render provisional valuation status and reviewer controls."""

    provisional = _item_to_dict(item_data.get("provisional_valuation"))
    if provisional:
        return Div(
            Div(t("batch.provisional_valuation"), style="font-size:12px; font-weight:600; color:#64748B; text-transform:uppercase;"),
            P(str(provisional.get("reason") or ""), style="font-size:13px; color:#334155; margin:4px 0;"),
            Div(
                Span(f"{t('batch.adjustment_label')}: {provisional.get('expected_adjustment_type') or t('batch.unknown_adjustment')}", style="font-size:12px; color:#475569;"),
                Span(f"{t('batch.follow_up_label')}: {provisional.get('follow_up_date') or t('batch.not_set')}", style="font-size:12px; color:#475569;"),
                Span(f"{t('batch.guarantee_required')}: {provisional.get('guarantee_required')}", style="font-size:12px; color:#475569;"),
                style="display:flex; flex-direction:column; gap:4px;",
            ),
            style="border-top:1px solid #F1F5F9; padding-top:12px; margin-top:12px;",
        )

    form = Form(
        _review_field(
            t("batch.reason_label"),
            Textarea(
                name="provisional_reason",
                rows="2",
                cls="form-control form-control-sm",
                style="font-size:13px;",
            ),
            helper=t("batch.provisional_reason_helper"),
        ),
        Div(
            _review_field(
                t("batch.adjustment_type"),
                Select(
                    Option(t("batch.unknown_adjustment"), value="unknown"),
                    Option(t("batch.adjustment_royalty"), value="royalty"),
                    Option(t("batch.adjustment_true_up"), value="true_up"),
                    Option(t("batch.adjustment_post_import"), value="post_import_adjustment"),
                    Option(t("batch.adjustment_transfer_pricing"), value="transfer_pricing"),
                    name="expected_adjustment_type",
                    cls="form-select form-select-sm",
                    style="font-size:13px;",
                ),
            ),
            _review_field(
                t("batch.follow_up_date"),
                Input(
                    type="date",
                    name="follow_up_date",
                    cls="form-control form-control-sm",
                    style="font-size:13px;",
                ),
            ),
            style="display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:8px;",
        ),
        Div(
            _review_field(
                t("batch.min_value"),
                Input(
                    name="estimated_value_min",
                    cls="form-control form-control-sm",
                    style="font-size:13px;",
                ),
            ),
            _review_field(
                t("batch.max_value"),
                Input(
                    name="estimated_value_max",
                    cls="form-control form-control-sm",
                    style="font-size:13px;",
                ),
            ),
            _review_field(
                t("batch.currency"),
                Input(
                    name="provisional_currency",
                    value=str(item_data.get("currency") or "EUR"),
                    cls="form-control form-control-sm",
                    style="font-size:13px;",
                ),
            ),
            style="display:grid; grid-template-columns:1fr 1fr 0.7fr; gap:8px; margin-top:8px;",
        ),
        Div(
            _review_field(
                t("batch.guarantee_required"),
                _boolean_review_select(
                    "guarantee_required",
                    f"guarantee-required-{job_id}-{idx}",
                    None,
                    t("batch.guarantee_required_yes"),
                    t("batch.guarantee_required_no"),
                ),
            ),
            _review_field(
                t("batch.guarantee_amount"),
                Input(
                    name="guarantee_amount",
                    cls="form-control form-control-sm",
                    style="font-size:13px;",
                ),
            ),
            style="display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:8px;",
        ),
        _review_field(
            t("batch.supporting_evidence"),
            Input(
                name="supporting_evidence",
                cls="form-control form-control-sm",
                style="font-size:13px;",
            ),
            helper=t("batch.supporting_evidence_helper"),
        ),
        Button(
            I(cls="bi bi-flag me-1"),
            t("batch.mark_provisional"),
            type="submit",
            cls="vibe-batch-action-btn vibe-batch-action-outline mt-2",
        ),
        hx_post=f"/batch/item/{job_id}/{idx}/provisional-valuation",
        hx_target="#detail-panel-container",
        cls="vibe-provisional-form",
    )
    return Details(
        Summary(
            Span("", cls="vibe-provisional-toggle-box", aria_hidden="true"),
            Span(t("batch.provisional_required_toggle"), cls="vibe-provisional-toggle-label"),
            Span(t("batch.provisional_required_hint"), cls="vibe-provisional-toggle-hint"),
            cls="vibe-provisional-summary",
        ),
        form,
        cls="vibe-provisional-disclosure",
    )


def _boolean_review_select(
    name: str,
    input_id: str,
    current_value: bool | None,
    true_label: str,
    false_label: str,
) -> object:
    """Render a required yes/no reviewer select."""
    return Select(
        Option(t("form.select"), value="", selected=current_value is None),
        Option(true_label, value="yes", selected=current_value is True),
        Option(false_label, value="no", selected=current_value is False),
        id=input_id,
        name=name,
        cls="form-select form-select-sm",
        style="font-size:13px;",
    )


def RegulatoryReviewPanel(
    job_id: str,
    idx: int,
    item_data: dict[str, object],
    approval_guard_fields: list[RegulatoryReviewField] | None = None,
) -> object | None:
    """Render conditional TARIC regulatory review controls.

    Args:
        job_id: Batch job ID.
        idx: Item index in the batch job.
        item_data: Serialized item data for the row/detail panel.
        approval_guard_fields: Missing fields that blocked an approval attempt.

    Returns:
        FastHTML panel with only the fields required for surfaced TARIC measures,
        or None when no regulatory review is required.
    """
    required = _regulatory_review_fields_for_data(item_data)
    if not required:
        return None

    missing = _missing_regulatory_review_fields_for_data(item_data)
    guard_fields = approval_guard_fields or []
    guard_message = (
        t("batch.approval_blocked_until_completed").format(fields=_field_labels(guard_fields))
        if guard_fields
        else t("batch.required_before_approval").format(fields=_field_labels(missing))
        if missing
        else t("batch.regulatory_review_complete")
    )
    guard_icon = "bi-shield-exclamation" if guard_fields or missing else "bi-shield-check"
    guard_color = "#854D0E" if guard_fields or missing else "#166534"
    guard_bg = "#FEF9C3" if guard_fields or missing else "#DCFCE7"
    guard_border = "#FDE68A" if guard_fields or missing else "#BBF7D0"

    controls: list[object] = []
    if RegulatoryReviewField.MANUFACTURER in required:
        controls.append(
            Div(
                Label(t("batch.manufacturer_label"), fr=f"regulatory-manufacturer-{idx}", cls="form-label mb-1", style="font-size:12px; color:#64748B; font-weight:500;"),
                Input(
                    type="text",
                    id=f"regulatory-manufacturer-{idx}",
                    name="regulatory_manufacturer",
                    value=_text_value_any(
                        item_data,
                        "regulatory_manufacturer",
                        "manufacturer_name",
                    ),
                    cls="form-control form-control-sm",
                    style="font-size:13px;",
                ),
                cls="mb-3",
            )
        )
    if RegulatoryReviewField.ADDITIONAL_TARIC_CODE in required:
        controls.append(
            Div(
                Label(t("batch.additional_taric_code_label"), fr=f"regulatory-additional-code-{idx}", cls="form-label mb-1", style="font-size:12px; color:#64748B; font-weight:500;"),
                Input(
                    type="text",
                    id=f"regulatory-additional-code-{idx}",
                    name="regulatory_additional_taric_code",
                    value=_text_value_any(
                        item_data,
                        "regulatory_additional_taric_code",
                        "additional_taric_code",
                    ),
                    cls="form-control form-control-sm",
                    style="font-size:13px; font-family:'JetBrains Mono', monospace;",
                ),
                cls="mb-3",
            )
        )
    if RegulatoryReviewField.PROOF_OR_LICENCE_PRESENT in required:
        controls.append(
            Div(
                Label(t("batch.proof_licence_present_label"), fr=f"regulatory-proof-{idx}", cls="form-label mb-1", style="font-size:12px; color:#64748B; font-weight:500;"),
                _boolean_review_select(
                    "regulatory_proof_or_licence_present",
                    f"regulatory-proof-{idx}",
                    _optional_bool_from_fields(
                        item_data,
                        "regulatory_proof_or_licence_present",
                        "proof_or_licence_present",
                    ),
                    t("batch.present"),
                    t("batch.not_present"),
                ),
                cls="mb-3",
            )
        )
    if RegulatoryReviewField.QUOTA_CLAIMED in required:
        controls.append(
            Div(
                Label(t("batch.quota_claim_label"), fr=f"regulatory-quota-{idx}", cls="form-label mb-1", style="font-size:12px; color:#64748B; font-weight:500;"),
                _boolean_review_select(
                    "regulatory_quota_claimed",
                    f"regulatory-quota-{idx}",
                    _optional_bool_from_fields(
                        item_data,
                        "regulatory_quota_claimed",
                        "quota_claim",
                    ),
                    t("batch.claimed"),
                    t("batch.not_claimed"),
                ),
                cls="mb-3",
            )
        )
    if RegulatoryReviewField.MANUAL_SIGNOFF in required:
        controls.append(
            Div(
                Input(
                    type="checkbox",
                    id=f"regulatory-signoff-{idx}",
                    name="regulatory_manual_signoff",
                    value="yes",
                    cls="form-check-input",
                    checked=_optional_bool_from_fields(
                        item_data,
                        "regulatory_manual_signoff",
                        "manual_signoff_completed",
                    )
                    is True,
                ),
                Label(t("batch.manual_signoff_label"), fr=f"regulatory-signoff-{idx}", cls="form-check-label", style="font-size:13px; color:#334155; font-weight:500;"),
                cls="form-check mb-3",
            )
        )
    if RegulatoryReviewField.REVIEW_COMMENT in required:
        controls.append(
            Div(
                Label(t("batch.review_comment_label"), fr=f"regulatory-comment-{idx}", cls="form-label mb-1", style="font-size:12px; color:#64748B; font-weight:500;"),
                Textarea(
                    _text_value_any(
                        item_data,
                        "regulatory_review_comment",
                        "manual_signoff_comment",
                    ),
                    id=f"regulatory-comment-{idx}",
                    name="regulatory_review_comment",
                    rows="3",
                    cls="form-control form-control-sm",
                    style="font-size:13px; resize:vertical;",
                ),
                cls="mb-3",
            )
        )

    return Div(
        Div(
            I(cls=f"bi {guard_icon} me-2", style=f"color:{guard_color};"),
            Span(guard_message, style=f"font-size:13px; color:{guard_color}; font-weight:500;"),
            style=(
                f"display:flex; align-items:flex-start; padding:8px; background:{guard_bg}; "
                f"border:1px solid {guard_border}; border-radius:8px; margin-bottom:16px;"
            ),
        ),
        Form(
            *controls,
            Button(
                I(cls="bi bi-save me-1"),
                t("batch.save_review"),
                cls="vibe-batch-action-btn vibe-batch-action-primary w-100",
                hx_post=f"/batch/item/{job_id}/{idx}/regulatory-review",
                hx_target="#detail-panel-container",
                hx_swap="outerHTML",
            ),
        ),
        cls="mb-4",
        style="padding:16px; border:1px solid #E2E8F0; border-radius:8px; background:#FFFFFF;",
    )


def ItemDetailPanel(
    job_id: str,
    idx: int,
    item,
    show_add_details: bool = False,
    approval_guard_fields: list[RegulatoryReviewField] | None = None,
    active_tab: str = "classification",
    decision_synthesis: object | None = None,
    packet_review_summary: PacketReviewSummary | None = None,
    domain_confirmation_state: DomainConfirmationPanelState | None = None,
) -> object:
    """Inline side panel for batch item details (replaces Bootstrap offcanvas).

    Args:
        job_id: The batch job ID
        idx: Index of the item in the job
        item: The item data
        show_add_details: Whether to show the chat input interface
        approval_guard_fields: Missing regulatory fields that blocked approval
        active_tab: Domain tab that should be visible when the panel renders.
        decision_synthesis: Optional line or batch decision synthesis to render
            in the detail panel.
        packet_review_summary: Optional packet validation summary used to route
            unresolved source conflicts into editable item fields.
        domain_confirmation_state: Optional authoritative confirmation controls
            for the current snapshot-bound Customs Decisions row.
    """
    d = _item_to_dict(item)
    if active_tab not in {"classification", "origin", "valuation"}:
        active_tab = "classification"
    packet_review_summary = _result_review_packet_summary(packet_review_summary)
    line_synthesis = _line_decision_synthesis_data(d, decision_synthesis, idx)
    packet_conflicts = _packet_review_conflicts_by_control(
        packet_review_summary,
        resolved_fields=set(_string_list(d.get("packet_conflict_resolved_fields"))),
    )
    domain_actions = {
        action.domain.value: action
        for action in (domain_confirmation_state.actions if domain_confirmation_state else [])
    }

    conf = _classification_confidence_state(d)

    raw_taric_code = str(d.get("taric_code") or "").strip()
    taric_code = raw_taric_code or "N/A"
    taric_display = _classification_ui_taric_display(raw_taric_code) if raw_taric_code else "N/A"
    intermediate_taric_blocked = _is_intermediate_taric_code(raw_taric_code)
    taric_desc = str(d.get("description") or "")
    hierarchy_items = []

    clean_taric_code = normalize_taric_digits(raw_taric_code)
    if clean_taric_code and len(clean_taric_code) >= 2:
        chapter = clean_taric_code[:2]
        heading = clean_taric_code[:4]
        subheading = clean_taric_code[:6]
        cn_code = clean_taric_code[:8]

        hierarchy_items = [(t("batch.chapter_label"), chapter, f"{t('batch.chapter_label')} {chapter}")]
        if len(clean_taric_code) >= 4:
            hierarchy_items.append((t("batch.heading_label"), heading, f"{t('batch.heading_label')} {heading}"))
        if len(clean_taric_code) >= 6:
            hierarchy_items.append((t("batch.subheading_label"), subheading, f"{t('batch.subheading_label')} {subheading}"))
        if len(clean_taric_code) >= 8:
            hierarchy_items.append((t("batch.cn_code_label"), cn_code, f"{t('batch.cn_code_label')} {cn_code}"))
        if len(clean_taric_code) >= 10:
            hierarchy_items.append((t("batch.taric_code_label"), clean_taric_code, f"{t('batch.taric_code_label')} {taric_display}"))

    needs_clarification = conf in ("low", "medium")
    clarification_text = d.get(
        "clarification", d.get("clarification_needed", t("batch.item_requires_review"))
    )

    invoice_value = d.get("invoice_value", 0)
    invoice_currency = d.get("currency")
    customs_value = d.get("customs_value")
    duty_rate = d.get("duty_rate")
    duty_amount = d.get("duty_amount")
    override_form_id = f"item-override-form-{job_id}-{idx}"
    origin_country = d.get("origin_country", "N/A")
    measure_risks = _measure_risks_from_data(d.get("measure_risks"))
    additional_taric_codes = _additional_codes_from_data(
        d.get("additional_codes"),
        risks=measure_risks,
        item_data=d,
    )
    regulatory_warnings = [str(value) for value in d.get("regulatory_warnings", []) if value]
    taric_measures_url = get_taric_url(raw_taric_code)
    regulatory_citation_cards = _render_batch_source_cards(
        d.get("regulatory_citations"),
        default_source_family="taric_official_measures",
        default_title=t("batch.regulatory_citation"),
        icon_cls="bi-box-arrow-up-right",
        official_url_or_path=taric_measures_url,
        coverage_status="official" if taric_measures_url else None,
    )
    valuation_cascade_review = _render_batch_valuation_cascade_review(
        d.get("valuation_cascade_review"),
        form_id=override_form_id,
    )

    # Format duty values — None means duty lookup was blocked
    invoice_value_display = (
        _source_currency_value_display(invoice_value, invoice_currency) or "—"
    )
    customs_value_display = _eur_currency_value_display(customs_value) or "—"
    duty_rate_display = (
        f"{duty_rate:.2f}%"
        if duty_rate is not None
        else t("batch.duty_rate_pending")
    )
    duty_amount_display = (
        _eur_currency_value_display(duty_amount) or t("batch.duty_rate_pending")
    )

    is_reviewed = d.get("status") == "reviewed" or d.get("reviewed_at") is not None
    is_resolved = d.get("resolution_status") == "resolved"
    is_approved = bool(d.get("approved", False)) and not intermediate_taric_blocked
    missing_regulatory_fields = _missing_regulatory_review_fields_for_data(d)
    classification_confirmation_missing = _classification_confirmation_missing_for_data(d)
    valuation_blocker_labels = _valuation_review_blocker_labels_from_data(d)
    approval_blocked = (
        bool(missing_regulatory_fields)
        or classification_confirmation_missing
        or intermediate_taric_blocked
        or bool(valuation_blocker_labels)
    )
    aggregate_action = (
        domain_confirmation_state.declaration_approval
        if domain_confirmation_state is not None
        else None
    )
    if aggregate_action is not None:
        approval_blocked = approval_blocked or not aggregate_action.allowed
    origin_risk_ack_required = _origin_proof_missing_for_data(d) and not approval_blocked
    queue_row = build_review_queue_rows([d])[0]
    workflow_key, workflow_label = _workflow_state(d, queue_row)
    review_reasons = _review_reason_labels(d, queue_row)
    if intermediate_taric_blocked:
        blocker_text = _intermediate_taric_blocker_text()
        approved_reason = t("batch.review_reason_approved")
        review_reasons = [label for label in review_reasons if label != approved_reason]
        if blocker_text not in review_reasons:
            review_reasons.append(blocker_text)
    missing_information_labels = _display_string_list(d.get("missing_information"))
    recommendation_label = (
        t("batch.decision_finish_regulatory")
        if approval_blocked
        else t("batch.decision_capture_more_detail")
        if needs_clarification and not is_resolved
        else t("batch.decision_ready_for_approval")
    )
    default_open_section = (
        "valuation"
        if ReviewQueueIssue.MISSING_VALUATION_DATA in queue_row.issue_keys
        or ReviewQueueIssue.DUTY_RATE_PENDING in queue_row.issue_keys
        or ReviewQueueIssue.VALUATION_ASSUMPTION_REVIEW in queue_row.issue_keys
        else "origin"
        if ReviewQueueIssue.MISSING_ORIGIN_PROOF in queue_row.issue_keys
        else "classification"
        if needs_clarification
        else "hierarchy"
    )
    approval_title = (
        f"{t('batch.complete_review_before_approval')}: {_field_labels(missing_regulatory_fields)}"
        if missing_regulatory_fields
        else _classification_confirmation_blocker_text(d)
        if classification_confirmation_missing
        else _intermediate_taric_blocker_text()
        if intermediate_taric_blocked
        else "; ".join(valuation_blocker_labels)
        if valuation_blocker_labels
        else ""
    )
    if aggregate_action is not None and aggregate_action.blockers:
        approval_title = "; ".join(blocker.message for blocker in aggregate_action.blockers)
    origin_decision_display = (
        _review_value_text(origin_country)
        if _review_value_text(origin_country) and _review_value_text(origin_country) != "N/A"
        else "—"
    )
    taric_decision_display = taric_display if taric_display != "N/A" else "—"
    decision_summary_cells: list[object] = []
    for label_cell, value_cell in [
        _detail_summary_item(t("batch.decision_recommendation"), recommendation_label),
        _detail_summary_reason_pills(
            t("batch.decision_reasons"),
            review_reasons,
            missing_information_labels,
        ),
        _detail_summary_item(t("batch.decision_origin"), origin_decision_display),
        _detail_summary_item(t("batch.decision_value"), invoice_value_display, monospace=True),
        _detail_summary_item(t("batch.decision_taric"), taric_decision_display, monospace=True),
    ]:
        decision_summary_cells.extend([label_cell, value_cell])

    def make_flush_accordion(title, content, acc_id, *, initially_open=False):
        return render_flush_accordion(title, acc_id, content, initially_open=initially_open)

    def _hierarchy_item(label, code, description, is_last=False):
        """Render a single hierarchy level with Chat UI styling (vertical tree layout)."""
        line_color = "#E2E8F0"
        label_style = "font-size:0.875rem; font-weight:600; color:#1d4ed8;" if is_last else "font-size:0.875rem; font-weight:600; color:#1E293B;"
        box_style = "padding:0.125rem 0.375rem;"
        if is_last:
            box_style += " background:#eff6ff; border-radius:4px;"

        desc_el = (
            Span(f" — {description}", style="color:#64748B; font-weight:600; font-size:0.875rem;")
            if description and is_last else
            Span(f" — {description}", style="color:#64748B; font-weight:400; font-size:0.875rem;")
            if description else None
        )

        return Div(
            Div(style=f"width: 1.5rem; height: 1px; margin-top: 0.6rem; flex-shrink: 0; background-color: {line_color};"),
            Div(
                Span(label, style=label_style),
                desc_el,
                style=box_style + " max-width:100%; overflow-wrap:break-word;"
            ),
            style="display: flex; align-items: flex-start; gap: 1rem;"
        )

    hierarchy_content = None
    if hierarchy_items:
        # Build hierarchy with descriptions from JSON
        hier_descs = {}
        try:
            from app.pages.chat.fasthtml_routes import _get_hierarchy_descriptions
            clean_taric = clean_taric_code
            hier_descs = _get_hierarchy_descriptions(clean_taric)
        except Exception:
            pass

        hierarchy_workbench = _classification_workbench_data(d)
        cn_description = _classification_nomenclature_description(
            d,
            hierarchy_workbench,
            clean_taric_code,
            level_length=8,
        )
        taric_nomenclature_description = _classification_nomenclature_description(
            d,
            hierarchy_workbench,
            clean_taric_code,
            level_length=10,
        )

        hierarchy_levels = []
        if len(clean_taric_code) >= 2:
            hierarchy_levels.append(_hierarchy_item(f"{t('batch.chapter_label')} {clean_taric_code[:2]}", clean_taric_code[:2], hier_descs.get('chapter'), is_last=False))
        if len(clean_taric_code) >= 4:
            hierarchy_levels.append(_hierarchy_item(f"{t('batch.heading_label')} {clean_taric_code[:2]}.{clean_taric_code[2:4]}", clean_taric_code[:4], hier_descs.get('heading'), is_last=False))
        if len(clean_taric_code) >= 6:
            hierarchy_levels.append(_hierarchy_item(f"{t('batch.subheading_label')} {clean_taric_code[:4]}.{clean_taric_code[4:6]}", clean_taric_code[:6], hier_descs.get('subheading'), is_last=False))
        if len(clean_taric_code) >= 8:
            hierarchy_levels.append(_hierarchy_item(f"{t('batch.cn_code_label')} {clean_taric_code[:4]}.{clean_taric_code[4:6]}.{clean_taric_code[6:8]}", clean_taric_code[:8], cn_description, is_last=len(clean_taric_code) < 10))
        if len(clean_taric_code) >= 10:
            hierarchy_levels.append(_hierarchy_item(f"{t('batch.taric_code_label')} {taric_display}", clean_taric_code, taric_nomenclature_description, is_last=True))

        hierarchy_content = Div(
            *hierarchy_levels,
            style="padding: 1rem 1rem 1.25rem 1.25rem; border-left: 2px solid #E2E8F0; margin-left: 1rem; display: flex; flex-direction: column; gap: 0.75rem;"
        )

    valuation_content = Div(
        Div(
            Div(t("panel.invoice_value"), style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(invoice_value_display, style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace; text-align:right;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
        ),
        Div(
            Div(t("panel.final_customs_value"), style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(customs_value_display, style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace; text-align:right;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
        ),
        Div(
            Div(t("panel.duty_rate"), style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(duty_rate_display, style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace; text-align:right;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
        ),
        Div(
            Div(t("panel.calc_duty"), style="font-size:12px; font-weight:500; color:#64748B;"),
            Div(duty_amount_display, style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace; text-align:right;"),
            style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0;"
        ),
        valuation_cascade_review,
        ProvisionalValuationPanel(job_id, idx, d),
        Div(
            Div(t("batch.regulatory_measures"), style="font-size:12px; font-weight:500; color:#64748B; text-transform:uppercase; margin-bottom:0.5rem;"),
            _regulatory_measure_risk_cards(measure_risks),
            Ul(
                *[
                    Li(
                        _humanize_snake_case_display(warning),
                        style="font-size:13px; color:#854D0E; margin-bottom:0.25rem;",
                    )
                    for warning in regulatory_warnings
                ],
                style="padding-left:1rem; margin-bottom:0.5rem;",
            ) if regulatory_warnings and not measure_risks else P(t("batch.no_regulatory_measures"), style="font-size:13px; color:#64748B; margin-bottom:0.5rem;") if not measure_risks else None,
            Div(
                regulatory_citation_cards,
                style="margin-bottom:0.5rem;",
            ) if regulatory_citation_cards else None,
            A(
                t("batch.open_taric_measures"),
                href=taric_measures_url,
                target="_blank",
                rel="noopener",
                style="font-size:12px; color:#2563EB; font-weight:500;",
            ) if taric_measures_url and (regulatory_warnings or measure_risks) else None,
            style="padding:0.75rem 0 0; border-top:1px solid #F1F5F9; margin-top:0.75rem;",
        ),
        style="padding:0.25rem 0;"
    )

    # Origin accordion content
    origin_preference = d.get("origin_preference", "")
    origin_status = d.get("origin_status", "")
    origin_confidence = d.get("origin_confidence", "medium")

    # Determine origin status display
    if origin_status == "likely_qualifies":
        qual_text, qual_cls = t("status.likely_qualifies"), "vibe-origin-qualifies"
    elif origin_status == "likely_does_not_qualify":
        qual_text, qual_cls = t("status.likely_not_qualifies"), "vibe-origin-not-qualifies"
    elif origin_status == "requires_more_info":
        qual_text, qual_cls = t("status.requires_info"), "vibe-origin-unknown"
    else:
        qual_text, qual_cls = t("status.pending"), "vibe-origin-unknown"

    origin_content = Div(
        Div(
            Div(
                Div(qual_text, cls=f"vibe-origin-badge {qual_cls}"),
                cls="mb-3"
            ) if origin_status else Div(
                Div(t("origin.no_analysis"), style="font-size:14px; color:#64748B;"),
                cls="mb-3"
            ),
            Div(
                Div(t("batch.origin_country_label"), style="font-size:12px; font-weight:500; color:#64748B;"),
                Div(origin_country, style="font-size:14px; font-weight:400; color:#334155;"),
                style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
            ) if origin_country and origin_country != "N/A" else None,
            Div(
                Div(t("batch.preference_status"), style="font-size:12px; font-weight:500; color:#64748B;"),
                Div(origin_preference or t("batch.not_determined"), style="font-size:14px; font-weight:400; color:#334155;"),
                style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-bottom:1px solid #F1F5F9;"
            ) if origin_preference else None,
            Div(
                Div(t("lbl.confidence"), style="font-size:12px; font-weight:500; color:#64748B;"),
                Div(origin_confidence.upper(), style="font-size:14px; font-weight:400; color:#334155; font-family:'JetBrains Mono', monospace;"),
                style="display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0;"
            ) if origin_status else None,
            style="padding:0.25rem 0;"
        )
    )
    classification_workbench_content = _classification_workbench_panel(d)
    classification_evidence_content = _line_classification_evidence_panel(line_synthesis)

    classification_summary_card = Div(
        Div(
            Div(_classification_ui_code_label(raw_taric_code), cls="vibe-review-field-label"),
            _classification_inline_taric_editor(
                override_form_id,
                job_id,
                idx,
                taric_code,
                taric_measures_url,
                conflict=packet_conflicts.get("taric_code"),
            ),
            cls="vibe-detail-primary-code",
        ),
        Div(
            Div(t("batch.additional_taric_codes_label"), cls="vibe-review-field-label"),
            Div(
                ", ".join(additional_taric_codes),
                cls="vibe-detail-taric-inline-code",
            ),
            cls="mt-3",
        )
        if additional_taric_codes
        else None,
        cls="vibe-detail-domain-card",
    )

    decision_summary_card = Div(
        Div(t("batch.decision_summary_title"), cls="vibe-detail-summary-title"),
        Div(*decision_summary_cells, cls="vibe-detail-summary-grid"),
        id="review-decision-summary",
        cls="vibe-detail-summary-card vibe-detail-domain-card",
    )

    add_details_form = (
        Div(
            P(t("panel.add_details")),
            Textarea(
                name="additional_details",
                placeholder=t("panel.add_details_placeholder"),
                cls="vibe-batch-details-textarea",
                rows="4",
            ),
            Input(
                name="reviewer_candidate_code",
                placeholder=t("batch.reviewer_candidate_taric_placeholder"),
                cls="form-control form-control-sm mt-2",
                style="font-size:13px;",
            ),
            Input(
                name="reviewer_candidate_description",
                placeholder=t("batch.reviewer_candidate_description_placeholder"),
                cls="form-control form-control-sm mt-2",
                style="font-size:13px;",
            ),
            Textarea(
                name="reviewer_candidate_reasoning",
                placeholder=t("batch.reviewer_candidate_reasoning_placeholder"),
                cls="form-control form-control-sm mt-2",
                rows="2",
                style="font-size:13px;",
            ),
            Button(
                I(cls="bi bi-check-circle me-1"),
                t("btn.submit"),
                cls="vibe-batch-action-btn vibe-batch-action-primary mt-3",
                hx_post=f"/batch/item/{job_id}/{idx}/submit-details",
                hx_include=f"#add-details-form-{job_id}-{idx}",
                hx_target="#detail-panel-container",
            ),
            id=f"add-details-form-{job_id}-{idx}",
            cls="vibe-batch-add-details-alert",
        )
        if show_add_details
        and not is_reviewed
        and not is_resolved
        else None
    )

    resolved_card = (
        Div(
            Div(
                I(cls="bi bi-check-circle-fill me-2"),
                Span(t("table.status_success"), cls="fw-semibold"),
                style="color:#166534; font-weight:600;",
            ),
            P(
                t("panel.item_accepted"),
                style="font-size:0.8125rem; color:#64748B; margin:0;",
            ),
            cls="text-center py-3",
            style="background:#DCFCE7; border:1px solid #bbf7d0; border-radius:8px; padding:1rem;",
        )
        if is_resolved
        else None
    )

    classification_tab_content = [
        classification_summary_card,
        _domain_confirmation_panel(job_id, idx, domain_actions.get("classification")),
        _classification_confirmation_panel(job_id, idx, d),
        add_details_form,
        resolved_card,
        RegulatoryReviewPanel(
            job_id,
            idx,
            d,
            approval_guard_fields=approval_guard_fields,
        ),
        make_flush_accordion(
            "Classification evidence",
            classification_evidence_content,
            f"classification-evidence-{job_id}-{idx}",
            initially_open=False,
        )
        if classification_evidence_content
        else None,
        make_flush_accordion(
            t("panel.classification_hierarchy"),
            hierarchy_content,
            f"hierarchy-{job_id}-{idx}",
            initially_open=False,
        )
        if hierarchy_content
        else None,
        make_flush_accordion(
            t("batch.classification_workbench"),
            classification_workbench_content,
            f"classification-workbench-{job_id}-{idx}",
            initially_open=False,
        )
        if classification_workbench_content
        else None,
        Div(
            Div(t("batch.regulatory_measures"), cls="vibe-review-field-label"),
            _regulatory_measure_risk_cards(measure_risks),
            Ul(
                *[
                    Li(
                        _humanize_snake_case_display(warning),
                        style="font-size:13px; color:#854D0E; margin-bottom:0.25rem;",
                    )
                    for warning in regulatory_warnings
                ],
                style="padding-left:1rem; margin-bottom:0.5rem;",
            )
            if regulatory_warnings and not measure_risks
            else P(t("batch.no_regulatory_measures"), cls="vibe-detail-subtitle")
            if not measure_risks
            else None,
            Div(regulatory_citation_cards, style="margin-bottom:0.5rem;")
            if regulatory_citation_cards
            else None,
            A(
                t("batch.open_taric_measures"),
                href=taric_measures_url,
                target="_blank",
                rel="noopener",
                style="font-size:12px; color:#2563EB; font-weight:500;",
            )
            if taric_measures_url and (regulatory_warnings or measure_risks)
            else None,
            cls="vibe-detail-domain-card vibe-classification-regulatory-block",
        ),
    ]

    origin_assumptions_card = Div(
        Div(t("batch.current_assumptions"), cls="vibe-detail-summary-title"),
        Div(
            Div(qual_text, cls=f"vibe-origin-badge {qual_cls}"),
            cls="mb-3",
        )
        if origin_status
        else Div(
            Div(t("origin.no_analysis"), cls="vibe-detail-subtitle"),
            cls="mb-3",
        ),
        Div(
            Div(t("batch.origin_country_label"), cls="vibe-detail-summary-label"),
            Div(origin_country, cls="vibe-detail-summary-value"),
            cls="vibe-detail-kv-row",
        )
        if origin_country and origin_country != "N/A"
        else None,
        Div(
            Div(t("batch.preference_status"), cls="vibe-detail-summary-label"),
            Div(origin_preference or t("batch.not_determined"), cls="vibe-detail-summary-value"),
            cls="vibe-detail-kv-row",
        )
        if origin_preference
        else None,
        Div(
            Div(t("lbl.confidence"), cls="vibe-detail-summary-label"),
            Div(origin_confidence.upper(), cls="vibe-detail-summary-value font-monospace"),
            cls="vibe-detail-kv-row",
        )
        if origin_status
        else None,
        _origin_override_card(
            override_form_id,
            origin_country,
            conflict=packet_conflicts.get("origin_country"),
        ),
        cls="vibe-detail-domain-card",
    )
    origin_synthesis_card = _line_decision_domain_panel(
        line_synthesis,
        title="Origin decision synthesis",
        summary_key="origin_summary",
        domains=("origin", "transport"),
    )

    valuation_summary_card = Div(
        Div(t("batch.draft_valuation"), cls="vibe-detail-summary-title"),
        Div(
            Div(t("panel.invoice_value"), cls="vibe-detail-summary-label"),
            Div(invoice_value_display, cls="vibe-detail-summary-value font-monospace"),
            cls="vibe-detail-kv-row",
        ),
        Div(
            Div(t("panel.final_customs_value"), cls="vibe-detail-summary-label"),
            Div(customs_value_display, cls="vibe-detail-summary-value font-monospace"),
            cls="vibe-detail-kv-row",
        ),
        Div(
            Div(t("panel.duty_rate"), cls="vibe-detail-summary-label"),
            Div(
                duty_rate_display,
                cls=(
                    "vibe-detail-summary-value font-monospace"
                    + (" vibe-valuation-pending" if duty_rate is None else "")
                ),
            ),
            cls=(
                "vibe-detail-kv-row vibe-detail-kv-row-stack"
                if duty_rate is None
                else "vibe-detail-kv-row"
            ),
        ),
        Div(
            Div(t("panel.calc_duty"), cls="vibe-detail-summary-label"),
            Div(
                duty_amount_display,
                cls=(
                    "vibe-detail-summary-value font-monospace"
                    + (" vibe-valuation-pending" if duty_amount is None else "")
                ),
            ),
            cls=(
                "vibe-detail-kv-row vibe-detail-kv-row-stack"
                if duty_amount is None
                else "vibe-detail-kv-row"
            ),
        ),
        _valuation_override_card(
            override_form_id,
            invoice_value=invoice_value,
            duty_rate=duty_rate,
            duty_amount=duty_amount,
            conflicts=packet_conflicts,
        ),
        cls="vibe-draft-valuation-card",
    )
    valuation_synthesis_card = _line_decision_domain_panel(
        line_synthesis,
        title="Valuation decision synthesis",
        summary_key="valuation_summary",
        domains=("valuation",),
    )

    return Div(
        Div(
            Div(
                Div(
                    Div(
                        H5(t("panel.item_details"), cls="vibe-batch-detail-title"),
                        Span(
                            workflow_label,
                            cls=f"batch-review-workflow-chip batch-review-workflow-{workflow_key}",
                        ),
                        render_risk_badge(
                            t("banner.reviewed_badge")
                            if is_reviewed or is_approved
                            else t("banner.ai_draft_badge"),
                            "success" if is_reviewed or is_approved else "info",
                            cls="vibe-batch-finality-chip",
                        ),
                        render_risk_badge(
                            t("banner.needs_reviewer_confirmation"),
                            "warning",
                            cls="vibe-batch-finality-chip",
                        )
                        if not (is_reviewed or is_approved)
                        else None,
                        cls="vibe-detail-header-status-row",
                    ),
                    Div(taric_desc or taric_display, cls="vibe-detail-header-description"),
                    cls="vibe-detail-header-copy",
                ),
                Button(
                    I(cls="bi bi-x"),
                    cls="vibe-batch-detail-close",
                    aria_label=t("batch.close_item_details"),
                    title=t("batch.close_item_details"),
                    hx_get="/batch/item/clear-detail",
                    hx_target="#detail-panel-container",
                    onclick="if (window.closeBatchItemDetails) { window.closeBatchItemDetails(); return false; } window.lastSelectedRowIdx = null; if (window.refreshBatchReviewActiveRow) window.refreshBatchReviewActiveRow();",
                ),
                cls="vibe-batch-detail-header vibe-detail-persistent-header",
            ),
            Div(decision_summary_card, cls="vibe-detail-global-summary"),
            Div(
                _detail_tab_button(
                    job_id,
                    idx,
                    "classification",
                    t("batch.tab_classification"),
                    active=active_tab == "classification",
                ),
                _detail_tab_button(
                    job_id,
                    idx,
                    "origin",
                    t("batch.tab_origin"),
                    active=active_tab == "origin",
                ),
                _detail_tab_button(
                    job_id,
                    idx,
                    "valuation",
                    t("batch.tab_valuation"),
                    active=active_tab == "valuation",
                ),
                role="tablist",
                cls="vibe-detail-tab-nav",
            ),
            Div(
                _manual_override_form_shell(
                    job_id,
                    idx,
                    currency=invoice_currency,
                    active_tab=active_tab,
                ),
                Div(
                    Div(cls="vibe-detail-loading-spinner"),
                    Div(t("batch.recalculating_duty_measures"), cls="vibe-detail-loading-text"),
                    id=f"detail-panel-loading-{job_id}-{idx}",
                    cls="vibe-detail-loading-overlay htmx-indicator",
                    role="status",
                    aria_live="polite",
                ),
                _detail_tab_panel(
                    job_id,
                    idx,
                    "classification",
                    *[content for content in classification_tab_content if content is not None],
                    active=active_tab == "classification",
                ),
                _detail_tab_panel(
                    job_id,
                    idx,
                    "origin",
                    _domain_confirmation_panel(job_id, idx, domain_actions.get("origin")),
                    origin_assumptions_card,
                    origin_synthesis_card,
                    _build_origin_assessment_accordion(job_id, idx, d),
                    active=active_tab == "origin",
                ),
                _detail_tab_panel(
                    job_id,
                    idx,
                    "valuation",
                    _domain_confirmation_panel(job_id, idx, domain_actions.get("valuation")),
                    valuation_summary_card,
                    valuation_synthesis_card,
                    valuation_cascade_review,
                    ProvisionalValuationPanel(job_id, idx, d),
                    active=active_tab == "valuation",
                ),
                Div(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1"),
                        t("table.status_success"),
                        cls="vibe-batch-reviewed-badge",
                    ),
                    cls="mb-3",
                )
                if is_reviewed
                else None,
                cls="vibe-batch-detail-body",
            ),
            Div(
                Div(
                    id=f"detail-inline-action-bar-{job_id}-{idx}",
                    cls="vibe-detail-inline-action-bar-shell",
                ),
                _origin_risk_approval_modal(job_id, idx)
                if origin_risk_ack_required and not is_approved
                else None,
                Div(
                    _detail_cancel_action(),
                    _detail_save_override_actions(job_id, idx),
                    _detail_approve_action(
                        job_id,
                        idx,
                        is_approved=is_approved,
                        approval_blocked=approval_blocked,
                        approval_title=approval_title,
                        active_tab=active_tab,
                        origin_risk_ack_required=origin_risk_ack_required,
                    ),
                    cls="vibe-detail-footer-action-row",
                ),
                _detail_save_override_helper(job_id, idx),
                cls="vibe-batch-detail-action-footer",
            ),
            _packet_conflict_script(job_id, idx),
            _manual_override_script(job_id, idx),
            _detail_action_feedback_script(job_id, idx),
            _detail_tabs_script(job_id, idx),
            id=f"detail-tabs-{job_id}-{idx}",
            cls="vibe-batch-detail-panel",
        ),
        id="detail-panel-container",
        cls="vibe-batch-detail-col",
        hx_swap_oob="true",
    )


def SkeletonRow():
    """Generate a skeleton loader row for pending items."""
    return Tr(
        Td(Div(cls="table-skeleton-checkbox")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-md")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
        Td(Div(cls="table-skeleton-badge")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-sm")),
        Td(Div(cls="table-skeleton-text table-skeleton-text-xs"), cls="text-end"),
        Td(Div(cls="table-skeleton-text table-skeleton-text-xs"), cls="text-end"),
        cls="skeleton-row",
    )


def ConfidencePill(conf, is_skeleton=False):
    """Generate minimal confidence text or skeleton."""
    if is_skeleton:
        return Span(cls="skeleton-badge")
    conf_text = conf.lower() if isinstance(conf, str) else "N/A"
    labels = {
        "manual": t("batch.manual_entry"),
        "confirmed": t("batch.confirmed_entry"),
        "pending": t("batch.workflow_processing"),
    }
    cls = (
        f"batch-review-confidence batch-review-confidence-{conf_text}"
        if conf_text in ["high", "medium", "low", "manual", "confirmed", "pending"]
        else "batch-review-confidence"
    )
    return Span(
        Span(cls="batch-review-confidence-dot"),
        labels.get(conf_text, conf_text.capitalize()),
        cls=cls,
    )


def _build_review_rows(job_id: str, items: list, active_idx: int | None = None) -> list:
    """Build table row elements from items — skeleton for pending, real data for done."""
    rows = []
    for idx, item in enumerate(items):
        d = _item_to_dict(item)
        status = d.get("status", ItemStatus.PENDING)
        if hasattr(status, "value"):
            status = status.value
        elif hasattr(status, "name"):
            status = status.name

        if status in ["pending", ItemStatus.PENDING]:
            rows.append(
                Tr(
                    Td(Input(type="checkbox", cls="form-check-input", disabled=True)),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-lg"),
                        cls="text-truncate",
                        style="max-width: 250px;",
                    ),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-md")),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-lg")),
                    Td(Div(cls="table-skeleton-badge")),
                    Td(Div(cls="table-skeleton-text table-skeleton-text-sm")),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-xs"),
                        cls="text-end",
                    ),
                    Td(
                        Div(cls="table-skeleton-text table-skeleton-text-xs"),
                        cls="text-end",
                    ),
                    cls="skeleton-row",
                )
            )
        else:
            conf = _classification_confidence_state(d)

            is_approved = d.get("approved", False)
            missing_regulatory_fields = _missing_regulatory_review_fields_for_data(d)
            regulatory_status = _regulatory_review_status(d)
            classification_confirmation_missing = _classification_confirmation_missing_for_data(d)
            intermediate_taric_blocked = _is_intermediate_taric_code(d.get("taric_code"))
            is_approved = bool(is_approved) and not intermediate_taric_blocked
            approval_blocked = (
                bool(missing_regulatory_fields)
                or classification_confirmation_missing
                or intermediate_taric_blocked
            )
            approval_guard_title = (
                f"Approval blocked until completed: {_field_labels(missing_regulatory_fields)}"
                if missing_regulatory_fields
                else _classification_confirmation_blocker_text(d)
                if classification_confirmation_missing
                else _intermediate_taric_blocker_text()
                if intermediate_taric_blocked
                else ""
            )

            # Determine row classes based on active/approved state
            row_cls = "review-table-row"
            if active_idx == idx:
                row_cls += " review-table-row-active"
            if is_approved:
                row_cls += " review-table-row-approved"
            if approval_blocked:
                row_cls += " review-table-row-regulatory-blocked"

            # Check if item is resolved (accepted as-is or details submitted)
            is_resolved = d.get("resolution_status") == "resolved"

            # Clarification column - muted when resolved
            clarification_val = d.get("clarification") or d.get("clarification_needed")
            action_badges: list[object] = []
            if is_resolved:
                action_badges.append(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1 text-emerald-600"),
                        Span(t("table.status_success"), cls="text-emerald-700 fw-medium"),
                        cls="d-flex align-items-center gap-1",
                    )
                )
            elif clarification_val:
                action_badges.append(
                    Div(
                        I(cls="bi bi-exclamation-triangle-fill me-1"),
                        Span(t("table.clarification_needed"), cls="fw-medium"),
                        cls="vibe-batch-action-status-badge vibe-batch-action-status-clarification d-flex align-items-center gap-1",
                    )
                )
            if regulatory_status:
                action_badges.append(
                    Div(
                        I(
                            cls=(
                                "bi bi-shield-exclamation me-1"
                                if approval_blocked
                                else "bi bi-shield-check me-1"
                            )
                        ),
                        Span(regulatory_status, cls="fw-medium"),
                        cls=(
                            "vibe-batch-action-status-badge "
                            "vibe-batch-action-status-clarification "
                            "d-flex align-items-center gap-1"
                        ),
                        title=approval_guard_title,
                    )
                )

            if action_badges:
                clarification_cell = Td(
                    Div(
                        *action_badges,
                        cls="d-flex flex-column gap-1",
                    ),
                    cls="text-truncate",
                    style="max-width: 300px;",
                )
            else:
                clarification_cell = Td(
                    "—", cls="text-truncate", style="max-width: 300px;"
                )

            rows.append(
                Tr(
                    Td(
                        Input(
                            type="checkbox",
                            cls="row-approve-checkbox",
                            data_idx=str(idx),
                            checked=is_approved,
                            disabled=approval_blocked,
                            title=approval_guard_title,
                            onclick="event.stopPropagation(); updateApproveButton()",
                        ),
                        style="width:40px; text-align:center; vertical-align:middle;",
                    ),
                    Td(
                        d.get("description", ""),
                        cls="text-truncate",
                        style="max-width: 250px; font-weight: 500;",
                    ),
                    Td(
                        _classification_grid_code_display(d.get("taric_code", "")),
                        style='font-family: "JetBrains Mono", "SF Mono", monospace; color: #4b5563;',
                    ),
                    clarification_cell,
                    Td(ConfidencePill(conf)),
                    Td(d.get("origin_country") or "—"),
                    Td(
                        _source_currency_value_display(
                            d.get("invoice_value"),
                            d.get("currency"),
                        )
                        or "—",
                        cls="text-end",
                    ),
                    Td(
                        (
                            "⚠️ Pending"
                            if d.get("duty_amount") is None
                            else _eur_currency_value_display(d.get("duty_amount")) or "—"
                        ),
                        cls="text-end",
                        style="font-weight: 600; color: #b45309;" if d.get("duty_amount") is None else "font-weight: 600;",
                    ),
                    hx_get=f"/batch/item/{job_id}/{idx}/detail",
                    hx_target="#detail-panel-container",
                    cls=row_cls,
                )
            )
    return rows


def _build_progress_header(
    total: int,
    processed: int,
    is_complete: bool,
    progress_pct: int,
    oob: bool = False,
) -> object:
    """Build the progress header div, optionally marked for OOB swap."""
    if is_complete:
        # H3 heading moves into summary-bar row; collapse this section to a no-op anchor.
        return Div(
            id="review-table-header",
            hx_swap_oob="outerHTML:#review-table-header" if oob else None,
        )

    return Div(
        Div(
            Span(
                t("batch.processing_data_progress").format(
                    processed=processed,
                    total=total,
                ),
                cls="vibe-review-progress-text",
            ),
            Span(f"{progress_pct}%", cls="vibe-review-progress-percent"),
            cls="vibe-review-progress-copy",
        ),
        Div(
            Div(
                cls="vibe-review-progress-fill progress-bar-fill animated",
                style=f"width: {progress_pct}%;",
            ),
            cls="vibe-review-progress-track progress-bar-container",
        ),
        cls="vibe-review-progress-panel",
        id="review-table-header",
        hx_swap_oob="outerHTML:#review-table-header" if oob else None,
    )


def ReviewProgressOob(job_id: str, job) -> tuple:
    """Return OOB fragments that update only the header and tbody — no full page re-render."""
    items = job.items or []
    total = job.total_items or len(items)
    processed = getattr(job, "processed_items", 0) or 0
    is_complete = job.status in {
        JobStatus.AWAITING_REVIEW,
        JobStatus.COMPLETE,
        JobStatus.BLOCKED_BEFORE_DECISION,
    }
    progress_pct = int((processed / max(total, 1)) * 100)

    header = _build_progress_header(
        total, processed, is_complete, progress_pct, oob=True
    )
    tbody = Tbody(
        *_build_review_rows(job_id, items),
        id="review-table-body",
        hx_swap_oob="outerHTML:#review-table-body",
    )

    if is_complete:
        # Stop polling; trigger a clean final load via the review endpoint
        poller = Div(
            id="progress-poller",
            hx_get=f"/batch/review/{job_id}",
            hx_trigger="load",
            hx_target="#batch-view",
            hx_swap="innerHTML",
            style="display:none",
        )
    else:
        poller = Div(
            id="progress-poller",
            hx_get=f"/batch/progress/{job_id}",
            hx_trigger="every 1s",
            hx_swap="outerHTML",
            style="display:none",
        )

    # HTMX 2.0: oobSwap() removes the hx-swap-oob attribute but does NOT remove
    # the element from the primary fragment. wrapping OOB elements in <template>
    # makes HTMX process their OOB swaps and then discard the template entirely
    # before the main swap — preventing header/tbody from being injected at the
    # poller's DOM position on every poll cycle.
    return poller, Template(header, tbody)


def _packet_review_section_tokens(summary: PacketReviewSummary | None) -> list[str]:
    """Return visible packet issue section tokens in display order."""

    if summary is None:
        return []
    return [_status_token(section.section) for section in _packet_review_sections(summary)]


def _packet_section_matches_item(
    section_token: str,
    item_data: dict[str, object],
    row_payload: dict[str, object],
) -> bool:
    """Return whether a packet issue section appears relevant to a row."""

    keywords = _PACKET_SECTION_ITEM_KEYWORDS.get(section_token, ())
    if not keywords:
        return False
    text_parts = [
        item_data.get("description"),
        item_data.get("clarification"),
        item_data.get("clarification_needed"),
        row_payload.get("review_reason_summary"),
        row_payload.get("review_issue_labels"),
        *_string_list(item_data.get("missing_information")),
        *_string_list(item_data.get("classification_missing_information")),
        *_string_list(item_data.get("origin_missing_information")),
        *_string_list(item_data.get("valuation_missing_information")),
        *_string_list(item_data.get("regulatory_warnings")),
    ]
    haystack = " ".join(str(part or "") for part in text_parts).casefold()
    haystack = haystack.replace("_", " ").replace("-", " ")
    return any(keyword.casefold() in haystack for keyword in keywords)


def _packet_review_sections_for_grid_row(
    item: object,
    row_payload: dict[str, object],
    summary: PacketReviewSummary | None,
    *,
    total_rows: int,
) -> list[str]:
    """Return packet issue section tokens that should include this grid row."""

    section_tokens = _packet_review_section_tokens(summary)
    if not section_tokens:
        return []
    if total_rows <= 1:
        return section_tokens
    item_data = _item_to_dict(item)
    matched = [
        token
        for token in section_tokens
        if _packet_section_matches_item(token, item_data, row_payload)
    ]
    if matched:
        return matched
    workflow_key = str(row_payload.get("workflow_key") or "")
    if workflow_key in {"blocked", "needs_review"} or not row_payload.get("approved"):
        return section_tokens
    return []


def _build_review_grid_script(
    job_id: str,
    items: list,
    is_progressive: bool = False,
    packet_review_summary: PacketReviewSummary | None = None,
    customs_decisions_by_line: dict[str, CustomsDecisionTableRow] | None = None,
) -> str:
    """Return the JS that initialises the review AG Grid.

    Shared by ReviewTable and ProgressiveReviewTable so column definitions,
    event handlers, and filter helpers stay in one place.
    """
    row_data: list[dict[str, object]] = []
    result_packet_summary = _result_review_packet_summary(packet_review_summary)
    packet_filter_enabled = bool(
        result_packet_summary and _packet_review_sections(result_packet_summary)
    )
    for idx, item in enumerate(items):
        item_line_id = str(_item_to_dict(item).get("line_id") or "")
        row_data.append(
            review_grid_row_payload(
                idx,
                item,
                customs_decision=(customs_decisions_by_line or {}).get(item_line_id),
                packet_review_summary=result_packet_summary,
                total_rows=len(items),
            )
        )
    row_data_json = json.dumps(row_data)
    grid_i18n = json.dumps(
        {
            "description": t("table.description").upper(),
            "taric": t("table.taric").upper(),
            "status": t("batch.status_header").upper(),
            "confidence": t("lbl.confidence").upper(),
            "origin": t("table.origin").upper(),
            "value": t("breakdown.customs_value").upper(),
            "dutyRate": t("table.duty_rate").upper(),
            "duty": t("table.duty_amount").upper(),
            "confidenceHigh": t("table.high"),
            "confidenceMedium": t("table.medium"),
            "confidenceLow": t("table.low"),
            "manualEntry": t("batch.manual_entry"),
            "confirmedEntry": t("batch.confirmed_entry"),
            "pending": t("batch.workflow_processing"),
            "provisional": t("batch.customs_decision_provisional_short"),
            "approveSelectedHint": t("batch.approve_selected_hint"),
        },
        ensure_ascii=False,
    )
    external_filter_options = ""
    packet_filter_ready_script = ""
    if packet_filter_enabled:
        external_filter_options = """
        isExternalFilterPresent: function() {
            return Boolean(
                window.batchPacketIssueFilterPresent
                && window.batchPacketIssueFilterPresent()
            );
        },
        doesExternalFilterPass: function(node) {
            if (window.batchPacketIssueFilterPass) {
                return window.batchPacketIssueFilterPass(node);
            }
            return true;
        },"""
        packet_filter_ready_script = """
            if (window.syncBatchPacketIssuePills) window.syncBatchPacketIssuePills();
            if (window.__batchPacketIssueFilter && typeof params.api.onFilterChanged === 'function') {
                params.api.onFilterChanged();
            }"""
    return f"""
(function() {{
    function escapeHtml(value) {{
        return String(value || '').replace(/[&<>"']/g, function(ch) {{
            if (ch === '&') return '&amp;';
            if (ch === '<') return '&lt;';
            if (ch === '>') return '&gt;';
            if (ch === '"') return '&quot;';
            if (ch === "'") return '&#39;';
            return ch;
        }});
    }}

    const i18n = {grid_i18n};
    function chip(label, clsName, title) {{
        const titleAttr = title ? ' title="' + escapeHtml(title) + '"' : '';
        return '<span class="' + clsName + '"' + titleAttr + '>' + escapeHtml(label) + '</span>';
    }}

    function isProcessingRow(params) {{
        return Boolean(params && params.data && params.data.workflow_key === 'processing');
    }}

    function skeleton(widthClass) {{
        return '<span class="batch-review-cell-skeleton ' + (widthClass || '') + '"></span>';
    }}

    function updateSelectAllCheckbox(input, api) {{
        if (!input || !api) return;
        let selectable = 0;
        let selected = 0;
        api.forEachNode(function(node) {{
            if (!node.data || node.data.approval_blocked) return;
            selectable += 1;
            if (node.isSelected()) selected += 1;
        }});
        input.checked = selectable > 0 && selected === selectable;
        input.indeterminate = selected > 0 && selected < selectable;
        input.disabled = selectable === 0;
    }}

    function NativeCheckboxHeader() {{}}
    NativeCheckboxHeader.prototype.init = function(params) {{
        this.params = params;
        this.eGui = document.createElement('input');
        this.eGui.type = 'checkbox';
        this.eGui.className = 'batch-review-native-checkbox batch-review-native-checkbox-header';
        this.eGui.setAttribute('aria-label', 'Select all visible rows');
        this.onClick = function(event) {{
            event.stopPropagation();
            const checked = event.currentTarget.checked;
            params.api.forEachNode(function(node) {{
                if (!node.data || node.data.approval_blocked) return;
                node.setSelected(checked);
            }});
            updateSelectAllCheckbox(event.currentTarget, params.api);
        }};
        this.onSelectionChanged = () => updateSelectAllCheckbox(this.eGui, params.api);
        this.eGui.addEventListener('click', this.onClick);
        params.api.addEventListener('selectionChanged', this.onSelectionChanged);
        params.api.addEventListener('modelUpdated', this.onSelectionChanged);
        setTimeout(this.onSelectionChanged, 0);
    }};
    NativeCheckboxHeader.prototype.getGui = function() {{
        return this.eGui;
    }};
    NativeCheckboxHeader.prototype.destroy = function() {{
        if (this.eGui && this.onClick) this.eGui.removeEventListener('click', this.onClick);
        if (this.params && this.onSelectionChanged) {{
            this.params.api.removeEventListener('selectionChanged', this.onSelectionChanged);
            this.params.api.removeEventListener('modelUpdated', this.onSelectionChanged);
        }}
    }};

    function NativeCheckboxRenderer() {{}}
    NativeCheckboxRenderer.prototype.init = function(params) {{
        this.params = params;
        this.eGui = document.createElement('input');
        this.eGui.type = 'checkbox';
        this.eGui.className = 'batch-review-native-checkbox batch-review-native-checkbox-row';
        this.eGui.setAttribute('aria-label', 'Select row');
        this.eGui.title = params.data && params.data.approval_missing ? params.data.approval_missing : '';
        this.syncState = () => {{
            this.eGui.checked = Boolean(params.node && params.node.isSelected());
            this.eGui.disabled = Boolean(params.data && params.data.approval_blocked);
        }};
        this.onClick = function(event) {{
            event.stopPropagation();
            if (event.currentTarget.disabled) return;
            params.node.setSelected(event.currentTarget.checked);
        }};
        this.eGui.addEventListener('click', this.onClick);
        params.api.addEventListener('selectionChanged', this.syncState);
        this.syncState();
    }};
    NativeCheckboxRenderer.prototype.getGui = function() {{
        return this.eGui;
    }};
    NativeCheckboxRenderer.prototype.refresh = function(params) {{
        this.params = params;
        this.syncState();
        return true;
    }};
    NativeCheckboxRenderer.prototype.destroy = function() {{
        if (this.eGui && this.onClick) this.eGui.removeEventListener('click', this.onClick);
        if (this.params && this.syncState) {{
            this.params.api.removeEventListener('selectionChanged', this.syncState);
        }}
    }};

    const columnDefs = [
        {{
            headerName: '',
            field: 'select',
            width: 44,
            minWidth: 44,
            maxWidth: 44,
            headerClass: 'batch-review-select-header',
            cellClass: 'batch-review-select-cell',
            resizable: false,
            sortable: false,
            filter: false,
            suppressMenu: true,
            pinned: 'left',
            headerComponent: NativeCheckboxHeader,
            cellRenderer: NativeCheckboxRenderer
        }},
        {{
            headerName: i18n.description,
            field: 'description',
            flex: 3,
            minWidth: 132,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            tooltipField: 'description',
            cellClass: 'cell-description',
            cellRenderer: function(params) {{
                return '<span class="batch-review-description-inline"><i class="bi bi-eye batch-review-row-detail-icon" aria-hidden="true"></i><span class="batch-review-description-text">' + escapeHtml(params.value || '') + '</span></span>';
            }}
        }},
        {{
            headerName: i18n.taric,
            field: 'taric_code',
            flex: 0.9,
            minWidth: 88,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellClass: 'cell-monospace',
            cellRenderer: function(params) {{
                if (isProcessingRow(params) && !params.value) return skeleton('w-code');
                return escapeHtml(params.value || '');
            }}
        }},
        {{
            headerName: i18n.status,
            field: 'workflow_label',
            flex: 1.5,
            minWidth: 104,
            headerClass: 'batch-review-header-left',
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellClass: 'batch-review-status-cell',
            tooltipValueGetter: function(params) {{
                if (!params.data) return '';
                return params.data.approval_missing || params.data.review_reason_summary || '';
            }},
            cellRenderer: function(params) {{
                const key = params.data && params.data.workflow_key ? params.data.workflow_key : 'ready';
                const tooltip = params.data ? (params.data.approval_missing || params.data.review_reason_summary || '') : '';
                return chip(params.value || '—', 'batch-review-workflow-chip batch-review-workflow-' + key, tooltip);
            }}
        }},
        {{
            headerName: i18n.confidence,
            field: 'classification_confidence',
            flex: 0.8,
            minWidth: 128,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellRenderer: function(params) {{
                if (isProcessingRow(params)) return skeleton('w-confidence');
                const conf = (params.value || 'medium').toLowerCase();
                const labels = {{
                    high: i18n.confidenceHigh,
                    medium: i18n.confidenceMedium,
                    low: i18n.confidenceLow,
                    manual: i18n.manualEntry,
                    confirmed: i18n.confirmedEntry,
                    pending: i18n.pending
                }};
                const confidenceClasses = {{
                    high: 'batch-review-confidence-high',
                    medium: 'batch-review-confidence-medium',
                    low: 'batch-review-confidence-low',
                    manual: 'batch-review-confidence-manual',
                    confirmed: 'batch-review-confidence-confirmed',
                    pending: 'batch-review-confidence-pending'
                }};
                const label = labels[conf] || (conf.charAt(0).toUpperCase() + conf.slice(1));
                const confidenceClass = confidenceClasses[conf] || ('batch-review-confidence-' + conf);
                return '<span class="batch-review-confidence ' + confidenceClass + '"><span class="batch-review-confidence-dot"></span>' + escapeHtml(label) + '</span>';
            }}
        }},
        {{
            headerName: i18n.origin,
            field: 'origin_country',
            flex: 0.6,
            minWidth: 56,
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellRenderer: function(params) {{
                if (isProcessingRow(params) && (!params.value || params.value === '—')) return skeleton('w-origin');
                return escapeHtml(params.value || '—');
            }}
        }},
        {{
            headerName: i18n.value,
            field: 'customs_value_display',
            flex: 0.85,
            minWidth: 160,
            headerClass: 'batch-review-header-right',
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellClass: 'cell-numeric batch-review-value-cell',
            cellRenderer: function(params) {{
                if (isProcessingRow(params) && (!params.value || params.value === '—')) return skeleton('w-money');
                const value = escapeHtml(params.value || '—');
                if (!(params.data && params.data.customs_value_provisional)) return value;
                return value + '<span class="badge text-bg-warning text-dark ms-1">' + escapeHtml(i18n.provisional) + '</span>';
            }}
        }},
        {{
            headerName: i18n.dutyRate,
            field: 'duty_rate_display',
            flex: 0.55,
            minWidth: 96,
            headerClass: 'batch-review-header-right',
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellClass: 'cell-numeric batch-review-duty-rate-cell',
            cellRenderer: function(params) {{
                if (isProcessingRow(params) && (!params.value || params.value === '—')) return skeleton('w-duty');
                const value = escapeHtml(params.value || '—');
                if (!(params.data && params.data.duty_provisional)) return value;
                return '<span title="' + escapeHtml(i18n.provisional) + '">' + value + '</span>';
            }}
        }},
        {{
            headerName: i18n.duty,
            field: 'duty_amount_display',
            flex: 0.75,
            minWidth: 128,
            headerClass: 'batch-review-header-right',
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true,
            cellClass: 'cell-numeric font-weight-semibold batch-review-duty-cell',
            cellRenderer: function(params) {{
                if (isProcessingRow(params) && (!params.value || params.value === '—')) return skeleton('w-duty');
                const value = escapeHtml(params.value || '—');
                if (!(params.data && params.data.duty_provisional)) return value;
                return value + '<span class="badge text-bg-warning text-dark ms-1">' + escapeHtml(i18n.provisional) + '</span>';
            }}
        }}
    ];

    const rowData = {row_data_json};
    function refreshBatchReviewActiveRow(api) {{
        const gridApi = api || window.reviewGridApi;
        if (gridApi && typeof gridApi.redrawRows === 'function') {{
            gridApi.redrawRows();
        }}
    }}
    window.refreshBatchReviewActiveRow = refreshBatchReviewActiveRow;

    function activeBatchDetailTab(index) {{
        const activeInput = document.getElementById('active-tab-{job_id}-' + index);
        if (!activeInput || !activeInput.value) return 'classification';
        return ['classification', 'origin', 'valuation'].includes(activeInput.value)
            ? activeInput.value
            : 'classification';
    }}

    function refreshOpenBatchItemDetails(index) {{
        if (window.lastSelectedRowIdx !== index) return;
        const target = document.getElementById('detail-panel-container');
        if (!target || !window.htmx || typeof window.htmx.ajax !== 'function') return;
        const activeTab = activeBatchDetailTab(index);
        window.htmx.ajax(
            'GET',
            '/batch/item/{job_id}/' + index + '/detail?active_tab=' + encodeURIComponent(activeTab),
            {{
                target: '#detail-panel-container',
                swap: 'outerHTML'
            }}
        );
    }}
    window.refreshOpenBatchItemDetails = refreshOpenBatchItemDetails;

    function autoSizeFinancialColumns(api) {{
        if (!api || typeof api.autoSizeColumns !== 'function') return;
        window.setTimeout(function() {{
            try {{
                api.autoSizeColumns(['customs_value_display', 'duty_rate_display', 'duty_amount_display'], false);
            }} catch (error) {{
                // Older AG Grid builds may not expose column auto-size in the loaded bundle.
            }}
        }}, 0);
    }}

    const gridOptions = {{
        columnDefs: columnDefs,
        rowData: rowData,
        rowHeight: 48,
        headerHeight: 48,
        defaultColDef: {{
            resizable: true,
            sortable: true,
            filter: false,
            suppressMenu: true
        }},
        getRowId: function(params) {{ return params.data.idx.toString(); }},
        enableBrowserTooltips: true,
        tooltipShowDelay: 0,
        tooltipHideDelay: 2000,
        rowSelection: 'multiple',
        suppressRowClickSelection: true,
        rowClassRules: {{
            'batch-review-active-row': function(params) {{
                return Boolean(params.data && window.lastSelectedRowIdx === params.data.idx);
            }},
            'batch-review-row-blocked': function(params) {{
                return Boolean(params.data && params.data.workflow_key === 'blocked');
            }}
        }},
{external_filter_options}
        onRowClicked: function(event) {{
            if (!event.data) return;
            if (event.data.workflow_key === 'processing') return;
            if (window.lastSelectedRowIdx === event.data.idx) {{
                window.lastSelectedRowIdx = null;
                refreshBatchReviewActiveRow(event.api);
                htmx.ajax('GET', '/batch/item/clear-detail', '#detail-panel-container');
            }} else {{
                window.lastSelectedRowIdx = event.data.idx;
                refreshBatchReviewActiveRow(event.api);
                htmx.ajax('GET', '/batch/item/{job_id}/' + event.data.idx + '/detail', '#detail-panel-container');
            }}
        }},
        onSelectionChanged: function(event) {{
            if (event.api) {{
                window.reviewGridApi = event.api;
            }}
            if (event.api && typeof event.api.refreshCells === 'function') {{
                event.api.refreshCells({{ columns: ['select'], force: true }});
            }}
            syncApproveSelectedButton(event.api || window.reviewGridApi);
        }},
        onGridReady: function(params) {{
            window.reviewGridApi = params.api || window.reviewGridApi || null;
            window.lastSelectedRowIdx = null;
            params.api.refreshHeader();
            refreshBatchReviewActiveRow(params.api);
            autoSizeFinancialColumns(params.api);
{packet_filter_ready_script}
        }},
        onFirstDataRendered: function(params) {{
            autoSizeFinancialColumns(params.api);
        }}
    }};

    function syncApproveSelectedButton(api) {{
        const gridApi = api || window.reviewGridApi;
        const selectedRows = gridApi ? gridApi.getSelectedRows().filter(function(row) {{ return !row.approval_blocked; }}) : [];
        const btn = document.getElementById('approve-selected-btn');
        if (btn) {{
            const disabled = selectedRows.length === 0;
            btn.disabled = disabled;
            btn.setAttribute('aria-disabled', disabled ? 'true' : 'false');
            btn.title = disabled ? i18n.approveSelectedHint : '';
        }}
        document.querySelectorAll('input[name="approve_idx"]').forEach(function(el) {{ el.remove(); }});
        selectedRows.forEach(function(row) {{
            const hidden = document.createElement('input');
            hidden.type = 'hidden';
            hidden.name = 'approve_idx';
            hidden.value = row.idx;
            if (btn && btn.parentNode) btn.parentNode.appendChild(hidden);
        }});
    }}

    function updateBatchReviewRow(rowData) {{
        const gridApi = window.reviewGridApi;
        if (!gridApi || !rowData || rowData.idx === undefined || rowData.idx === null) return;
        const rowNode = gridApi.getRowNode(String(rowData.idx));
        if (rowNode) {{
            rowNode.setData(Object.assign({{}}, rowNode.data || {{}}, rowData));
            if (rowData.approved === true && typeof rowNode.setSelected === 'function') {{
                rowNode.setSelected(true);
            }}
            gridApi.flashCells({{ rowNodes: [rowNode] }});
        }} else if (typeof gridApi.applyTransaction === 'function') {{
            const transaction = gridApi.applyTransaction({{ add: [rowData] }});
            if (typeof gridApi.hideOverlay === 'function') gridApi.hideOverlay();
            const addedNode = transaction && Array.isArray(transaction.add)
                ? transaction.add[0]
                : null;
            if (addedNode) gridApi.flashCells({{ rowNodes: [addedNode] }});
        }}
        if (typeof gridApi.refreshCells === 'function') {{
            gridApi.refreshCells({{ force: true }});
        }}
        autoSizeFinancialColumns(gridApi);
        syncApproveSelectedButton(gridApi);
        refreshBatchReviewActiveRow(gridApi);
        refreshOpenBatchItemDetails(rowData.idx);
    }}
    window.updateBatchReviewRow = updateBatchReviewRow;

    function applyBatchReviewRowPayloads(rows) {{
        if (!Array.isArray(rows)) rows = [rows];
        if (!window.reviewGridApi) {{
            window.__pendingBatchReviewRows = (window.__pendingBatchReviewRows || []).concat(rows);
            return;
        }}
        rows.forEach(function(row) {{
            updateBatchReviewRow(row);
        }});
    }}
    window.applyBatchReviewRowPayloads = applyBatchReviewRowPayloads;

    function flushPendingBatchReviewRows() {{
        if (!window.reviewGridApi || !Array.isArray(window.__pendingBatchReviewRows)) return;
        const pendingRows = window.__pendingBatchReviewRows.splice(0);
        if (pendingRows.length) applyBatchReviewRowPayloads(pendingRows);
    }}
    document.addEventListener('batch-review-rows-pending', flushPendingBatchReviewRows);

    function applyBatchReviewPayloadElement() {{
        const payloadEl = document.getElementById('batch-review-row-payloads');
        if (!payloadEl) return;
        const rawPayload = payloadEl.getAttribute('data-rows') || '';
        if (!rawPayload || rawPayload === window.__lastBatchReviewRowPayloadRaw) return;
        window.__lastBatchReviewRowPayloadRaw = rawPayload;
        try {{
            const rows = JSON.parse(rawPayload);
            applyBatchReviewRowPayloads(rows);
        }} catch (error) {{
            console.warn('Invalid batch review row payload', error);
        }}
    }}
    window.applyBatchReviewPayloadElement = applyBatchReviewPayloadElement;
    if (window.__batchReviewPayloadObserver) {{
        window.__batchReviewPayloadObserver.disconnect();
    }}
    window.__batchReviewPayloadObserver = new MutationObserver(function() {{
        applyBatchReviewPayloadElement();
    }});
    if (document.body) {{
        window.__batchReviewPayloadObserver.observe(document.body, {{
            attributes: true,
            childList: true,
            subtree: true,
        }});
    }}
    if (!window.__batchReviewPayloadListenersBound) {{
        window.__batchReviewPayloadListenersBound = true;
        document.addEventListener('htmx:oobAfterSwap', applyBatchReviewPayloadElement);
        document.addEventListener('htmx:afterSwap', applyBatchReviewPayloadElement);
    }}

    function closeBatchItemDetails() {{
        window.lastSelectedRowIdx = null;
        refreshBatchReviewActiveRow(window.reviewGridApi);
        const target = document.getElementById('detail-panel-container');
        if (target && window.htmx && typeof window.htmx.ajax === 'function') {{
            window.htmx.ajax('GET', '/batch/item/clear-detail', '#detail-panel-container');
        }} else if (target) {{
            target.style.display = 'none';
            target.innerHTML = '';
        }}
    }}
    window.closeBatchItemDetails = closeBatchItemDetails;
    if (!window.batchReviewEscCloseBound) {{
        window.batchReviewEscCloseBound = true;
        window.addEventListener('keydown', function(event) {{
            if (event.key === 'Escape') {{
                closeBatchItemDetails();
            }}
        }});
    }}

    const gridDiv = document.getElementById('review-ag-grid');
    if (gridDiv && typeof agGrid !== 'undefined') {{
        if (typeof agGrid.createGrid === 'function') {{
            const createdApi = agGrid.createGrid(gridDiv, gridOptions);
            window.reviewGridApi = createdApi || gridOptions.api || null;
        }} else {{
            new agGrid.Grid(gridDiv, gridOptions);
            window.reviewGridApi = gridOptions.api;
        }}
        flushPendingBatchReviewRows();
        applyBatchReviewPayloadElement();
    }}
}})();
"""


def ReviewSecondaryActions(job_id: str, include_result_exports: bool = False) -> object:
    """Render non-primary review actions in a compact dropdown.

    Args:
        job_id: Batch job identifier used to build export URLs.
        include_result_exports: Whether CSV, Excel, and XML links should be
            included with the audit exports.

    Returns:
        FastHTML dropdown containing secondary export actions.

    Raises:
        None.
    """

    menu_items: list[object] = []
    if include_result_exports:
        menu_items.extend(
            [
                Li(
                    A(
                        I(cls="bi bi-download me-2"),
                        t("results.csv"),
                        cls="dropdown-item batch-review-secondary-item",
                        href=f"/batch/export/{job_id}/csv",
                        download=True,
                    )
                ),
                Li(
                    A(
                        I(cls="bi bi-download me-2"),
                        t("batch.excel"),
                        cls="dropdown-item batch-review-secondary-item",
                        href=f"/batch/export/{job_id}/excel",
                        download=True,
                    )
                ),
            ]
        )
    menu_items.extend(
        [
            Li(
                Span(
                    I(cls="bi bi-shield-check me-2"),
                    t("batch.export_workpaper_notice"),
                    cls="dropdown-item-text batch-review-secondary-note",
                )
            ),
            Li(
                A(
                    I(cls="bi bi-file-earmark-pdf me-2"),
                    t("batch.audit_pack"),
                    cls="dropdown-item batch-review-secondary-item",
                    href=f"/batch/export/{job_id}/audit-pack",
                    download=True,
                )
            ),
            Li(
                A(
                    I(cls="bi bi-braces me-2"),
                    t("batch.audit_json"),
                    cls="dropdown-item batch-review-secondary-item",
                    href=f"/batch/export/{job_id}/audit-pack.json",
                    download=True,
                )
            ),
        ]
    )
    if getattr(get_config(), "feature_xml_export", False):
        menu_items.append(
            Li(
                A(
                    I(cls="bi bi-file-earmark-code me-2"),
                    t("results.xml"),
                    cls="dropdown-item batch-review-secondary-item",
                    href=f"/batch/export/{job_id}/xml/setup",
                )
            )
        )
    elif include_result_exports:
        menu_items.append(
            Li(
                Span(
                    I(cls="bi bi-file-earmark-code me-2"),
                    t("results.xml"),
                    cls="dropdown-item batch-review-secondary-item disabled",
                    aria_disabled="true",
                    title=t("batch.xml_export_roadmap"),
                )
            )
        )

    return Div(
        Button(
            I(cls="bi bi-three-dots-vertical"),
            type="button",
            cls="batch-review-secondary-menu-btn",
            data_bs_toggle="dropdown",
            data_bs_boundary="viewport",
            data_bs_offset="0,8",
            aria_expanded="false",
            aria_label=t("batch.more_review_actions"),
            title=t("batch.more_review_actions"),
        ),
        Ul(
            *menu_items,
            cls="dropdown-menu dropdown-menu-end batch-review-secondary-menu",
        ),
        cls="dropdown batch-review-secondary-actions",
    )


def OriginBulkApplyBanner(job_id: str, idx: int, country: str, count: int) -> object:
    """Render inline action bar for applying one origin country to other rows."""

    target_id = f"detail-inline-action-bar-{job_id}-{idx}"
    if not country or count <= 0:
        return Div(id=target_id, hx_swap_oob="true")
    return Div(
        Div(
            I(cls="bi bi-info-circle"),
            Span(
                t("batch.origin_bulk_apply_prompt").format(country=country, count=count),
                cls="vibe-batch-origin-toast-copy",
            ),
            cls="vibe-batch-origin-toast-message",
        ),
        Div(
            Button(
                t("batch.apply_to_all"),
                cls="vibe-batch-origin-toast-primary",
                hx_post=f"/batch/item/{job_id}/{idx}/origin/apply-all",
                hx_target="#detail-panel-container",
                hx_swap="outerHTML",
            ),
            Button(
                t("btn.cancel"),
                type="button",
                cls="vibe-batch-origin-toast-ghost",
                onclick=(
                    "const bar=this.closest('[id^=\"detail-inline-action-bar-\"]');"
                    "if(bar){bar.innerHTML='';}"
                ),
            ),
            cls="vibe-batch-origin-toast-actions",
        ),
        id=target_id,
        cls="vibe-batch-origin-toast",
        hx_swap_oob="true",
    )


def NoExtractedGoodsState(job_id: str) -> object:
    """Render the completed-batch state when no declarable goods were found.

    Args:
        job_id: Batch job identifier used by export/review routes.

    Returns:
        FastHTML component explaining the blocked review state.
    """
    return Div(
        WorkflowHeader("review"),
        Div(
            Div(
                Div(
                    I(cls="bi bi-exclamation-triangle-fill"),
                    cls="vibe-empty-state-icon",
                ),
                H3(
                    t("batch.empty_goods_title"),
                    cls="h5 font-semibold mb-2 text-slate-900",
                ),
                P(
                    t("batch.empty_goods_body"),
                    cls="text-slate-600 mb-4",
                ),
                Div(
                    Div(
                        I(cls="bi bi-receipt text-primary me-2"),
                        Span(t("batch.empty_goods_commercial_invoice")),
                        cls="vibe-empty-state-step",
                    ),
                    Div(
                        I(cls="bi bi-pencil-square text-primary me-2"),
                        Span(t("batch.empty_goods_review_ocr")),
                        cls="vibe-empty-state-step",
                    ),
                    Div(
                        I(cls="bi bi-truck text-primary me-2"),
                        Span(t("batch.empty_goods_transport_note")),
                        cls="vibe-empty-state-step",
                    ),
                    cls="vibe-empty-state-steps mb-4",
                ),
                Div(
                    A(
                        I(cls="bi bi-arrow-left me-1"),
                        t("batch.empty_goods_start_over"),
                        href="/batch",
                        cls="vibe-batch-export-btn",
                        style="min-width: 192px; min-height: 40px; justify-content: center;",
                    ),
                    Button(
                        I(cls="bi bi-arrow-counterclockwise me-1"),
                        t("batch.empty_goods_back"),
                        cls="vibe-batch-export-btn",
                        hx_get="/batch/ocr/run",
                        hx_target="#batch-view",
                        hx_swap="innerHTML",
                        type="button",
                        style="min-width: 192px; min-height: 40px; justify-content: center;",
                    ),
                    cls="d-flex justify-content-center gap-2 flex-wrap",
                ),
                cls="vibe-empty-state-card",
            ),
            cls="review-table-card animate-in workflow-content",
            id="review-table-container",
        ),
    )


_NO_DECLARABLE_GOODS_ISSUE_CODE = "pre_decision_no_normalized_goods_lines"
_NO_NORMALIZED_LINES_ERROR_FRAGMENT = "no normalized declaration lines"


def _batch_job_issue_ids(job: BatchJob) -> set[str]:
    """Return stable issue identities retained across packet review projections."""

    issue_ids: set[str] = set()
    if job.document_validation_report is not None:
        issue_ids.update(issue.issue_id for issue in job.document_validation_report.issues)
    if job.packet_review_summary is not None:
        issue_ids.update(issue.issue_id for issue in job.packet_review_summary.issues)
    if job.packet_review_queue is not None:
        issue_ids.update(issue.issue_id for issue in job.packet_review_queue.items)
    return issue_ids


def _job_has_canonical_no_declarable_goods_issue(job: BatchJob) -> bool:
    """Return whether the packet explicitly reached the no-goods terminal state."""

    if any(
        stable_packet_review_issue_code(issue_id) == _NO_DECLARABLE_GOODS_ISSUE_CODE
        for issue_id in _batch_job_issue_ids(job)
    ):
        return True

    # Compatibility for persisted jobs created before stable validation issue IDs
    # were checkpointed. Do not infer this state from a zero item count alone.
    return (
        job.status in {JobStatus.ERROR, JobStatus.BLOCKED_BEFORE_DECISION}
        and job.document_bundle is not None
        and not job.items
        and job.total_items == 0
        and _NO_NORMALIZED_LINES_ERROR_FRAGMENT in (job.error or "").casefold()
    )


def _packet_blocker_validation_report(
    job: BatchJob,
) -> DocumentValidationReport | None:
    """Combine document and line-set blockers for the existing issue panel."""

    base_report = job.document_validation_report
    issues = list(base_report.issues) if base_report is not None else []
    known_issue_ids = {issue.issue_id for issue in issues}
    integrity_issues = job.line_set_integrity.issues if job.line_set_integrity else ()
    issues.extend(
        DocumentValidationIssue(
            issue_id=issue.issue_id,
            severity=(
                DocumentValidationSeverity.BLOCKING
                if issue.severity == "blocking"
                else DocumentValidationSeverity.REVIEW_REQUIRED
            ),
            field_key="goods.line_items",
            message=issue.reason,
            suggested_action=issue.reviewer_action,
        )
        for issue in integrity_issues
        if issue.issue_id not in known_issue_ids
    )
    if not issues:
        return None
    blocking_count = sum(
        issue.severity == DocumentValidationSeverity.BLOCKING for issue in issues
    )
    review_count = len(issues) - blocking_count
    return DocumentValidationReport(
        status=(
            DocumentValidationStatus.BLOCKED
            if blocking_count
            else DocumentValidationStatus.REVIEW_REQUIRED
        ),
        issues=issues,
        blocking_issue_count=blocking_count,
        review_issue_count=review_count,
        can_process=blocking_count == 0,
        requires_primary_invoice_confirmation=(
            base_report.requires_primary_invoice_confirmation
            if base_report is not None
            else False
        ),
        document_checklist=(
            base_report.document_checklist
            if base_report is not None
            else PacketDocumentChecklist()
        ),
    )


def _extracted_candidate_count(job: BatchJob) -> int:
    """Return the strongest retained pre-normalization row count."""

    bundle = job.document_bundle
    if bundle is None:
        return 0
    return max(
        len(bundle.goods_candidates),
        len(bundle.invoice_line_extraction.candidates),
    )


def PacketBlockerState(job_id: str, job: BatchJob) -> object:
    """Render the actual review blocker for a zero-decision-row packet."""

    validation_report = _packet_blocker_validation_report(job)
    candidate_count = _extracted_candidate_count(job)
    normalized_count = len(job.normalized_declaration_lines)
    return Div(
        WorkflowHeader("goods", job_id=job_id, job=job),
        Div(
            Div(
                Div(
                    I(cls="bi bi-exclamation-octagon-fill"),
                    cls="vibe-empty-state-icon",
                ),
                H3(
                    t("batch.blocked_packet_title"),
                    cls="h5 font-semibold mb-2 text-slate-900",
                ),
                P(t("batch.blocked_packet_body"), cls="text-slate-600 mb-3"),
                Div(
                    Span(
                        t("batch.blocked_packet_candidate_count").format(
                            count=candidate_count
                        ),
                        cls="vibe-validation-badge review",
                    ),
                    Span(
                        t("batch.blocked_packet_normalized_count").format(
                            count=normalized_count
                        ),
                        cls="vibe-validation-badge blocked",
                    ),
                    cls="d-flex justify-content-center gap-2 flex-wrap mb-4",
                ),
                PacketBlockerResolutionCards(job_id, validation_report),
                Div(
                    A(
                        I(cls="bi bi-arrow-left me-1"),
                        t("batch.empty_goods_start_over"),
                        href="/batch",
                        cls="vibe-batch-export-btn",
                    ),
                    Button(
                        I(cls="bi bi-arrow-counterclockwise me-1"),
                        t("batch.empty_goods_back"),
                        cls="vibe-batch-export-btn",
                        hx_get="/batch/ocr/run",
                        hx_target="#batch-view",
                        hx_swap="innerHTML",
                        type="button",
                    ),
                    cls="d-flex justify-content-center gap-2 flex-wrap mt-4",
                ),
                cls="vibe-empty-state-card vibe-packet-blocker-card",
            ),
            cls="review-table-card animate-in workflow-content",
            id="review-table-container",
        ),
        CustomsDecisionTable(job_id, job),
    )


def PacketBlockerResolutionCards(
    job_id: str,
    validation_report: DocumentValidationReport | None,
) -> object:
    """Route every blocker to the canonical packet-review decision surface."""

    del validation_report

    return Div(
        Div(
            H4(t("batch.blocked_packet_open_review_title"), cls="h6 mb-2"),
            P(
                t("batch.blocked_packet_open_review_body"),
                cls="text-muted small mb-3",
            ),
            A(
                t("batch.blocked_packet_open_review_action"),
                href=f"/batch/packet-review/{job_id}/surface",
                cls="btn btn-primary btn-sm",
            ),
            cls="vibe-packet-blocker-resolution-card",
        ),
        cls="vibe-packet-blocker-resolution-list",
        id="packet-blocker-resolution-cards",
    )


def _packet_blocker_card_title(issue: DocumentValidationIssue) -> str:
    """Return a short, human-readable title for a blocker recovery card."""

    code = stable_packet_review_issue_code(issue.issue_id)
    field_label = review_issue_field_label(issue.field_key)
    if any(token in code for token in ("conflict", "mismatch", "disagreement")):
        return f"{t('batch.blocked_packet_sources_conflict_title')}: {field_label}"
    return f"{t('batch.blocked_packet_review_title')}: {field_label}"


def ReviewTable(
    job_id: str,
    items: list,
    filter_mode: str = "all",
    is_progressive: bool = False,
    total_items: int | None = None,
    processed_items: int | None = None,
    active_idx: int | None = None,
) -> object:
    """Modern version of the review table with inline side panel layout."""
    total = total_items or len(items)
    processed = processed_items or sum(
        1
        for item in items
        if (
            item.get("status")
            if isinstance(item, dict)
            else getattr(item, "status", None)
        )
        in [
            "success",
            "warning",
            "error",
            ItemStatus.SUCCESS,
            ItemStatus.WARNING,
            ItemStatus.ERROR,
        ]
    )
    is_complete = processed >= total and not is_progressive
    progress_pct = int((processed / max(total, 1)) * 100)

    poller = (
        Div(
            id="progress-poller",
            hx_get=f"/batch/progress/{job_id}",
            hx_trigger="every 1s",
            hx_swap="outerHTML",
            style="display:none",
        )
        if is_progressive
        else None
    )

    return Div(
        WorkflowHeader("review"),
        Div(
            _build_progress_header(total, processed, is_complete, progress_pct),
            # Header with progress — replaced inline for initial render only
            Div(id="batch-inline-action-bar", cls="vibe-batch-inline-action-bar-shell"),
            Div(id="batch-review-row-payloads", hidden=True),
            # Main layout: table + detail panel
            Div(
                Div(
                    # Processing card (centered) or summary bar (complete)
                    Div(
                        Div(
                            Div(cls="vibe-processing-spinner"),
                            P(t("batch.processing_documents"), cls="vibe-processing-title"),
                            P(
                                t("batch.processing_progress").format(
                                    processed=processed,
                                    total=total,
                                ),
                                cls="vibe-processing-subtitle",
                            ),
                            Div(
                                Div(cls="vibe-processing-progress-fill", style=f"width: {progress_pct}%"),
                                cls="vibe-processing-progress-track",
                            ),
                            cls="vibe-processing-card-content",
                        ),
                        cls="vibe-processing-card",
                    ) if not is_complete else Div(
                        Div(
                            H3(
                                t("batch.review_extracted").format(total=total),
                                cls="h5 font-semibold mb-0 me-3",
                            ),
                            cls="summary-bar-left",
                        ),
                        Div(
                            Button(
                                I(cls="bi bi-check-all me-1"),
                                t("batch.approve_selected"),
                                id="approve-selected-btn",
                                cls="vibe-approve-selected-btn",
                                disabled=True,
                                aria_disabled="true",
                                title=t("batch.approve_selected_hint"),
                                hx_post=f"/batch/item/{job_id}/approve-selected",
                                hx_target="#batch-review-row-payloads",
                                hx_swap="outerHTML",
                                hx_include="[name='approve_idx']",
                            ),
                            ReviewSecondaryActions(job_id, include_result_exports=True),
                            cls="summary-bar-right",
                        ),
                        cls="summary-bar",
                    ),
                    # AG Grid Table
                    Div(
                        Div(id="review-ag-grid", cls="ag-theme-alpine", style="height: 100%; width: 100%;"),
                        Script(_build_review_grid_script(job_id, items, is_progressive=False)),
                        cls="flex-1 overflow-auto ag-grid-container",
                    ),
                    cls="vibe-batch-table-col",
                ),
                # Detail panel container (inline side panel)
                Div(id="detail-panel-container", style="display:none;"),
                cls="vibe-batch-review-layout",
            ),
            Script("""
                document.body.addEventListener('htmx:afterSwap', function(e) {
                    if (e.detail.target && e.detail.target.id === 'detail-panel-container') {
                        setTimeout(function() {
                            if (window.reviewGridApi) window.reviewGridApi.refreshHeader();
                        }, 50);
                    }
                });
            """),
            cls="review-table-card animate-in workflow-content",
            id="review-table-container",
        ),
        poller,
    )


def _ocr_draft_save_status() -> object:
    """Render the transient draft-save state beside the primary review action."""

    return Div(
        Span(
            t("batch.ocr_draft_autosave_idle"),
            data_ocr_draft_save_label="true",
        ),
        Button(
            t("batch.ocr_draft_autosave_reload"),
            type="button",
            id="ocr-draft-conflict-reload",
            cls="btn btn-sm btn-outline-danger",
            hidden="hidden",
            onclick="window.location.reload()",
        ),
        id="ocr-draft-save-status",
        cls="vibe-ocr-draft-save-status",
        data_ocr_draft_save_state="idle",
        aria_live="polite",
    )


def OcrTextPanel(
    ocr_text: str,
    filename: str = "",
    file_id: int | None = None,
    evidence_bundle: DocumentBundle | None = None,
    triage_result: DocumentTriageResult | None = None,
    page_results: list[OcrPageResult] | None = None,
    validation_report: DocumentValidationReport | None = None,
    file_is_primary: bool = False,
    primary_file_selected_elsewhere: bool = False,
    review_state: dict[int, dict[str, object]] | None = None,
    draft_revision: int | None = None,
) -> object:
    """Render the structured OCR review panel.

    Returned standalone by the document-switch route so the review/editor
    wrapper swaps without re-rendering the PDF panes.
    """

    normalized_text = normalize_ocr_review_text(ocr_text or "")
    initial_review_state = json.dumps(
        {str(key): value for key, value in (review_state or {}).items()},
        sort_keys=True,
        separators=(",", ":"),
    )
    initial_review_state = (
        initial_review_state.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    text_editor_script = f"""
(function() {{
    var expectedRuntimeVersion = {json.dumps(BATCH_OCR_REVIEW_RUNTIME_VERSION)};
    var currentRuntimeVersion = window.__batchOcrReviewRuntimeVersion;
    if (currentRuntimeVersion && currentRuntimeVersion !== expectedRuntimeVersion) {{
        var resumeFileId = {json.dumps(file_id)};
        if (resumeFileId) {{
            window.location.replace('/batch/ocr/review/' + encodeURIComponent(String(resumeFileId)));
        }} else {{
            window.location.reload();
        }}
        return;
    }}
    window.__batchOcrReviewRuntimeVersion = expectedRuntimeVersion;
    var preview = document.getElementById('ocr-markdown-preview');
    var hidden = document.getElementById('ocr-text-hidden');
    var filenameInput = document.getElementById('document-filename');
    var fileIdInput = document.getElementById('document-file-id');
    var draftRevisionInput = document.getElementById('ocr-draft-expected-revision');
    var draftStatus = document.getElementById('ocr-draft-save-status');
    var draftReloadButton = document.getElementById('ocr-draft-conflict-reload');
    var evidenceTimer = null;
    var draftTimer = null;
    var draftSavedTimer = null;
    var draftRequestInFlight = false;
    var draftRequestPromise = null;
    var draftSaveFailed = false;
    var pendingDraftText = null;
    window.__batchOcrDraftSavePromises = window.__batchOcrDraftSavePromises || {{}};
    window.__batchOcrDraftSaveErrors = window.__batchOcrDraftSaveErrors || {{}};
    window.__batchReviewFieldCache = window.__batchReviewFieldCache || {initial_review_state};
    window.__batchVerifyMode = window.__batchVerifyMode || 'side-by-side';
    window.__batchOcrReviewEditorLabels = {{
        description: {json.dumps(t("batch.goods_description"))},
        value: {json.dumps(t("batch.goods_value"))},
        quantity: {json.dumps(t("batch.quantity"))},
        unit: {json.dumps(t("batch.unit"))},
        origin: {json.dumps(t("batch.origin_country_label"))},
        descriptionPlaceholder: {json.dumps(t("batch.goods_description_placeholder"))},
        valuePlaceholder: {json.dumps(t("batch.goods_value_placeholder"))},
        emptyValue: {json.dumps(_LINE_ITEM_EMPTY_MARK)},
        sourceRow: {json.dumps(t("batch.source_row"))},
        remove: {json.dumps(t("batch.remove_line_item"))},
        manualLine: {json.dumps(t("batch.manual_line_item"))}
    }};
    var draftStatusLabels = {{
        idle: {json.dumps(t("batch.ocr_draft_autosave_idle"))},
        saving: {json.dumps(t("batch.ocr_draft_autosave_saving"))},
        saved: {json.dumps(t("batch.ocr_draft_autosave_saved"))},
        conflict: {json.dumps(t("batch.ocr_draft_autosave_conflict"))},
        error: {json.dumps(t("batch.ocr_draft_autosave_failed"))}
    }};

    function currentFileId() {{
        return fileIdInput && fileIdInput.value ? fileIdInput.value : '';
    }}

    function reviewStateInput() {{
        return document.getElementById('field-review-state-json');
    }}

    function draftRevisionsInput() {{
        return document.getElementById('draft-review-revisions-json');
    }}

    function updateDraftRevisionSnapshot(fileId, revision) {{
        var input = draftRevisionsInput();
        if (!input || !fileId) return;
        var revisions = {{}};
        try {{ revisions = JSON.parse(input.value || '{{}}'); }} catch (_error) {{}}
        revisions[String(fileId)] = Number.isInteger(revision) ? revision : null;
        input.value = JSON.stringify(revisions);
    }}

    function syncHiddenText(text) {{
        if (hidden) hidden.value = text || '';
    }}

    function refreshEvidencePanel(text) {{
        clearTimeout(evidenceTimer);
        evidenceTimer = setTimeout(function() {{
            var panel = document.getElementById('document-evidence-panel');
            if (!panel) return;
            window.cacheBatchReviewFields && window.cacheBatchReviewFields();
            var payload = new URLSearchParams();
            payload.set('ocr_text', text || '');
            payload.set('document_filename', filenameInput ? filenameInput.value : '');
            if (fileIdInput && fileIdInput.value) payload.set('document_file_id', fileIdInput.value);
            var typeSelect = panel.querySelector('[name="field_document_type"]');
            var roleSelect = panel.querySelector('[name="field_document_role"]');
            if (typeSelect) payload.set('field_document_type', typeSelect.value || '');
            if (roleSelect) payload.set('field_document_role', roleSelect.value || '');
            fetch('/batch/document-evidence/preview', {{
                method: 'POST',
                headers: {{'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'}},
                body: payload.toString()
            }}).then(function(resp) {{
                if (!resp.ok) throw new Error('Evidence preview failed');
                return resp.text();
            }}).then(function(html) {{
                var current = document.getElementById('document-evidence-panel');
                if (current) current.outerHTML = html;
                window.restoreBatchReviewFields && window.restoreBatchReviewFields(currentFileId());
            }}).catch(function() {{}});
        }}, 350);
    }}

    function persistDraft(text) {{
        clearTimeout(draftTimer);
        draftTimer = setTimeout(function() {{
            if (!fileIdInput || !fileIdInput.value) return;
            if (draftRequestInFlight) {{
                pendingDraftText = text || '';
                setDraftSaveState('saving');
                return;
            }}
            sendDraft(text || '');
        }}, 250);
    }}

    function setDraftSaveState(state) {{
        if (!draftStatus) return;
        clearTimeout(draftSavedTimer);
        draftStatus.setAttribute('data-ocr-draft-save-state', state);
        draftStatus.setAttribute('role', state === 'conflict' || state === 'error' ? 'alert' : 'status');
        var label = draftStatus.querySelector('[data-ocr-draft-save-label]');
        if (label) label.textContent = draftStatusLabels[state] || draftStatusLabels.idle;
        if (draftReloadButton) draftReloadButton.hidden = state !== 'conflict';
        if (state === 'saved') {{
            draftSavedTimer = setTimeout(function() {{
                setDraftSaveState('idle');
            }}, 2000);
        }}
    }}

    function sendDraft(text) {{
        draftRequestInFlight = true;
        draftSaveFailed = false;
        var requestFileId = String(fileIdInput && fileIdInput.value ? fileIdInput.value : '');
        if (requestFileId) window.__batchOcrDraftSaveErrors[requestFileId] = false;
        window.cacheBatchReviewFields && window.cacheBatchReviewFields();
        window.flushBatchReviewState && window.flushBatchReviewState();
        setDraftSaveState('saving');
        var payload = new URLSearchParams();
        payload.set('document_file_id', fileIdInput.value);
        payload.set('ocr_text', text || '');
        payload.set('expected_revision', draftRevisionInput ? draftRevisionInput.value : '');
        var reviewState = reviewStateInput();
        if (reviewState) payload.set('field_review_state_json', reviewState.value || '{{}}');
        draftRequestPromise = fetch('/batch/ocr/draft', {{
            method: 'POST',
            headers: {{'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'}},
            body: payload.toString()
        }}).then(function(resp) {{
            return resp.json().catch(function() {{ return {{}}; }}).then(function(data) {{
                if (resp.status === 409) {{
                    window.__batchOcrDraftConflict = true;
                    if (requestFileId) window.__batchOcrDraftSaveErrors[requestFileId] = true;
                    pendingDraftText = null;
                    setDraftSaveState('conflict');
                    return;
                }}
                if (!resp.ok) throw new Error('OCR draft autosave failed');
                if (draftRevisionInput && Number.isInteger(data.revision)) {{
                    draftRevisionInput.value = String(data.revision);
                }}
                if (Number.isInteger(data.revision)) {{
                    updateDraftRevisionSnapshot(fileIdInput.value, data.revision);
                }}
                window.__batchOcrDraftConflict = false;
                if (requestFileId) window.__batchOcrDraftSaveErrors[requestFileId] = false;
                setDraftSaveState('saved');
            }});
        }}).catch(function() {{
            draftSaveFailed = true;
            if (requestFileId) window.__batchOcrDraftSaveErrors[requestFileId] = true;
            setDraftSaveState('error');
        }}).finally(function() {{
            draftRequestInFlight = false;
            if (pendingDraftText !== null && !window.__batchOcrDraftConflict) {{
                var nextText = pendingDraftText;
                pendingDraftText = null;
                sendDraft(nextText);
            }} else {{
                draftRequestPromise = null;
            }}
        }});
        if (requestFileId) {{
            var trackedRequest = draftRequestPromise;
            window.__batchOcrDraftSavePromises[requestFileId] = trackedRequest;
            trackedRequest.finally(function() {{
                if (window.__batchOcrDraftSavePromises[requestFileId] === trackedRequest) {{
                    delete window.__batchOcrDraftSavePromises[requestFileId];
                }}
            }});
        }}
        return draftRequestPromise;
    }}

    function waitForDraftSaveIdle() {{
        var activeRequest = draftRequestPromise;
        if (!activeRequest) {{
            if (window.__batchOcrDraftConflict || draftSaveFailed) {{
                return Promise.reject(new Error('OCR draft is not ready for final submit'));
            }}
            return Promise.resolve();
        }}
        return activeRequest.then(function() {{
            if (draftRequestPromise && draftRequestPromise !== activeRequest) {{
                return waitForDraftSaveIdle();
            }}
            if (window.__batchOcrDraftConflict || draftSaveFailed) {{
                return Promise.reject(new Error('OCR draft is not ready for final submit'));
            }}
        }});
    }}

    function waitForAllBatchOcrDraftSaves() {{
        var registry = window.__batchOcrDraftSavePromises || {{}};
        var activeEntries = Object.keys(registry).map(function(fileId) {{
            return {{fileId: fileId, promise: registry[fileId]}};
        }}).filter(function(entry) {{ return !!entry.promise; }});
        if (activeEntries.length) {{
            return Promise.all(activeEntries.map(function(entry) {{
                return entry.promise;
            }})).then(function() {{
                activeEntries.forEach(function(entry) {{
                    if (registry[entry.fileId] === entry.promise) {{
                        delete registry[entry.fileId];
                    }}
                }});
                return waitForAllBatchOcrDraftSaves();
            }});
        }}
        var errors = window.__batchOcrDraftSaveErrors || {{}};
        var hasFailure = Object.keys(errors).some(function(fileId) {{ return !!errors[fileId]; }});
        return hasFailure
            ? Promise.reject(new Error('One or more OCR drafts are not ready for final submit'))
            : Promise.resolve();
    }}
    window.refreshBatchDocumentEvidence = refreshEvidencePanel;
    window.syncBatchHiddenText = syncHiddenText;
    window.flushBatchOcrDraftForFinalSubmit = function() {{
        clearTimeout(draftTimer);
        if (draftRequestInFlight) {{
            // The final confirmation POST already carries the current form and
            // review-state cache. Wait for an existing save, but do not enqueue
            // a redundant save that can keep the final-submit gate pending.
            pendingDraftText = null;
            setDraftSaveState('saving');
            return waitForDraftSaveIdle().then(waitForAllBatchOcrDraftSaves);
        }}
        return waitForAllBatchOcrDraftSaves();
    }};

    function renderMd(source) {{
        if (!preview) return;
        if (typeof marked !== 'undefined') {{
            preview.innerHTML = marked.parse(source || '');
        }} else {{
            preview.style.whiteSpace = 'pre-wrap';
            preview.textContent = source || '';
        }}
    }}
    window.renderBatchOcrMarkdown = renderMd;
    window.persistBatchOcrDraft = persistDraft;

    function activeSegmentDetailRoot(panel) {{
        if (!panel) return null;
        return panel.querySelector('[data-segment-detail-panel].active:not([hidden])') || panel;
    }}

    function findReviewField(panel, name) {{
        if (!panel || !name) return null;
        var scope = activeSegmentDetailRoot(panel) || panel;
        return scope.querySelector('[name="' + name + '"]') || panel.querySelector('[name="' + name + '"]');
    }}

    window.syncBatchGoodsSummary = function() {{
        var panel = document.getElementById('document-evidence-panel');
        if (!panel) return;
        var summary = panel.querySelector('[name="field_goods_candidates"]');
        if (!summary) return;
        var scope = activeSegmentDetailRoot(panel);
        var descriptions = Array.prototype.slice.call(
            (scope || panel).querySelectorAll('[data-goods-candidate-input="description"]')
        ).map(function(input) {{
            return (input.value || '').trim();
        }}).filter(Boolean);
        summary.value = descriptions.join('; ');
        window.recalculateBatchTotals && window.recalculateBatchTotals(panel);
        if ((scope || panel).querySelectorAll('[data-goods-candidate-row]').length > 0) {{
            window.setBatchGoodsRemovedAll && window.setBatchGoodsRemovedAll(false);
        }}
    }};

    window.setBatchGoodsRemovedAll = function(value) {{
        var panel = document.getElementById('document-evidence-panel');
        if (!panel) return;
        var marker = panel.querySelector('[name="field_goods_candidates_removed_all"]');
        if (marker) marker.value = value ? 'true' : '';
    }};

    window.setBatchGoodsReviewed = function(value) {{
        var panel = document.getElementById('document-evidence-panel');
        if (!panel) return;
        var marker = panel.querySelector('[name="field_goods_candidates_reviewed"]');
        if (marker) marker.value = value ? 'true' : '';
    }};

    window.applyBatchTotalsAcknowledgement = function(panel) {{
        var root = panel || document.getElementById('document-evidence-panel');
        if (!root) return;
        var input = root.querySelector('[name="field_totals_difference_acknowledged"]');
        if (!input || input.value !== 'true') return;
        var card = input.closest('.vibe-doc-totals-reconciliation');
        var button = card && card.querySelector('.vibe-doc-totals-ack-btn');
        var badge = card && card.querySelector('.vibe-doc-totals-badge');
        var label = button ? (button.getAttribute('data-ack-label') || button.textContent || '') : '';
        if (card) {{
            card.classList.remove('error');
            card.classList.add('acknowledged', 'success');
        }}
        if (badge && label) {{
            badge.textContent = label;
            badge.classList.remove('error');
            badge.classList.add('success');
        }}
        if (button) button.disabled = true;
    }};

    function parseBatchReviewAmount(value) {{
        var text = String(value || '').replace(/\\u00a0/g, ' ').trim();
        if (!text || text === {json.dumps(t("batch.not_detected"))}) return null;
        var match = text.match(/[-+]?\\d[\\d\\s.,]*/);
        if (!match) return null;
        var raw = match[0].replace(/\\s/g, '');
        var lastComma = raw.lastIndexOf(',');
        var lastDot = raw.lastIndexOf('.');
        if (lastComma >= 0 && lastDot >= 0) {{
            if (lastComma > lastDot) {{
                raw = raw.replace(/\\./g, '').replace(',', '.');
            }} else {{
                raw = raw.replace(/,/g, '');
            }}
        }} else if (raw.indexOf(',') >= 0) {{
            var commaFraction = raw.split(',').pop() || '';
            raw = commaFraction.length === 2
                ? raw.replace(/\\./g, '').replace(',', '.')
                : raw.replace(/,/g, '');
        }} else if (raw.indexOf('.') >= 0) {{
            var dotParts = raw.split('.');
            if (
                dotParts.length > 2 &&
                dotParts.slice(1).every(function(part) {{ return part.length === 3; }})
            ) {{
                raw = dotParts.join('');
            }} else if (
                dotParts.length === 2 &&
                dotParts[1].length === 3 &&
                dotParts[0].replace(/^[-+]/, '').length <= 3
            ) {{
                raw = dotParts.join('');
            }}
        }}
        var parsed = Number(raw);
        return Number.isFinite(parsed) ? parsed : null;
    }}

    function amountFromReviewInput(root, name, fallback) {{
        var input = root.querySelector('[name="' + name + '"]');
        if (input) {{
            var parsed = parseBatchReviewAmount(input.value || '');
            if (parsed !== null) return parsed;
            if ((input.value || '').trim()) return null;
        }}
        return parseBatchReviewAmount(fallback || '');
    }}

    function formatBatchReviewMoney(value, currency, missingLabel) {{
        if (value === null || !Number.isFinite(value)) return missingLabel;
        var formatted = value.toLocaleString(undefined, {{
            minimumFractionDigits: 2,
            maximumFractionDigits: 2
        }});
        return (formatted + (currency ? ' ' + currency : '')).trim();
    }}

    function setTotalsValue(card, key, text, missingLabel) {{
        var value = card.querySelector('[data-totals-value="' + key + '"]');
        if (!value) return;
        value.textContent = text;
        if (text === missingLabel) {{
            value.classList.add('missing');
        }} else {{
            value.classList.remove('missing');
        }}
    }}

    window.recalculateBatchTotals = function(panel) {{
        var root = panel || document.getElementById('document-evidence-panel');
        if (!root) return;
        var scope = activeSegmentDetailRoot(root) || root;
        var card = scope.querySelector('.vibe-doc-totals-reconciliation');
        if (!card) return;
        var missingLabel = card.getAttribute('data-label-not-detected') || {json.dumps(t("batch.not_detected"))};
        var currency = card.getAttribute('data-currency') || '';
        var lineTotal = 0;
        scope.querySelectorAll('[data-goods-candidate-input="value"]').forEach(function(input) {{
            var parsed = parseBatchReviewAmount(input.value || '');
            if (parsed !== null) lineTotal += parsed;
        }});
        var goodsValue = amountFromReviewInput(scope, 'field_goods_value', card.getAttribute('data-goods-value') || '');
        var invoiceTotal = amountFromReviewInput(scope, 'field_invoice_total', card.getAttribute('data-invoice-total') || '');
        var freightTotal = amountFromReviewInput(scope, 'field_freight_amount', card.getAttribute('data-freight-total') || '');
        var insuranceTotal = amountFromReviewInput(scope, 'field_insurance_amount', card.getAttribute('data-insurance-total') || '');
        var taxTotal = amountFromReviewInput(scope, 'field_tax_amount', card.getAttribute('data-tax-total') || '');
        var discountTotal = amountFromReviewInput(scope, 'field_discount_amount', card.getAttribute('data-discount-total') || '');
        var difference = null;
        if (goodsValue !== null) {{
            difference = goodsValue - lineTotal;
        }} else if (invoiceTotal !== null) {{
            var hasAdjustments = [freightTotal, insuranceTotal, taxTotal, discountTotal].some(function(value) {{
                return value !== null;
            }});
            var expectedTotal = lineTotal;
            if (hasAdjustments) {{
                expectedTotal = lineTotal + (freightTotal || 0) + (insuranceTotal || 0) + (taxTotal || 0) - (discountTotal || 0);
            }}
            difference = invoiceTotal - expectedTotal;
        }}

        setTotalsValue(card, 'line_total', formatBatchReviewMoney(lineTotal, currency, missingLabel), missingLabel);
        setTotalsValue(card, 'subtotal', formatBatchReviewMoney(goodsValue, currency, missingLabel), missingLabel);
        setTotalsValue(card, 'freight', formatBatchReviewMoney(freightTotal, currency, missingLabel), missingLabel);
        setTotalsValue(card, 'insurance', formatBatchReviewMoney(insuranceTotal, currency, missingLabel), missingLabel);
        setTotalsValue(card, 'tax', formatBatchReviewMoney(taxTotal, currency, missingLabel), missingLabel);
        setTotalsValue(card, 'discount', formatBatchReviewMoney(discountTotal, currency, missingLabel), missingLabel);
        setTotalsValue(card, 'invoice_total', formatBatchReviewMoney(invoiceTotal, currency, missingLabel), missingLabel);
        setTotalsValue(card, 'difference', formatBatchReviewMoney(difference, currency, missingLabel), missingLabel);

        var matches = difference !== null && Math.round(difference * 100) === 0;
        var hasDifference = difference !== null && !matches;
        var statusClass = matches ? 'success' : (hasDifference ? 'error' : 'warning');
        var status = card.querySelector('[data-totals-status]');
        if (status) {{
            status.textContent = matches
                ? (card.getAttribute('data-label-matches') || '')
                : hasDifference
                    ? (card.getAttribute('data-label-difference') || '')
                    : (card.getAttribute('data-label-total-missing') || '');
            status.classList.remove('success', 'error', 'warning');
            status.classList.add(statusClass);
        }}
        card.classList.remove('success', 'error', 'warning', 'acknowledged');
        card.classList.add(statusClass);
        var input = card.querySelector('[name="field_totals_difference_acknowledged"]');
        var button = card.querySelector('.vibe-doc-totals-ack-btn');
        var acknowledged = hasDifference && input && input.value === 'true';
        if (!hasDifference && input) input.value = '';
        if (acknowledged) {{
            var label = button ? (button.getAttribute('data-ack-label') || button.textContent || '') : '';
            card.classList.remove('error', 'warning');
            card.classList.add('acknowledged', 'success');
            if (status && label) {{
                status.textContent = label;
                status.classList.remove('error', 'warning');
                status.classList.add('success');
            }}
        }}
        if (button) {{
            button.disabled = false;
            button.style.display = hasDifference ? '' : 'none';
            if (acknowledged) button.disabled = true;
        }}
    }};

    window.acknowledgeBatchTotalsDifference = function(button) {{
        var card = button && button.closest('.vibe-doc-totals-reconciliation');
        var input = card && card.querySelector('[name="field_totals_difference_acknowledged"]');
        if (input) input.value = 'true';
        window.applyBatchTotalsAcknowledgement(card || document.getElementById('document-evidence-panel'));
        window.cacheBatchReviewFields && window.cacheBatchReviewFields();
        window.setBatchOcrConfirmBusy && window.setBatchOcrConfirmBusy(false);
    }};

    window.renumberBatchOcrGoodsCandidates = function(root) {{
        var panel = document.getElementById('document-evidence-panel');
        if (!panel) return;
        var scope = root || activeSegmentDetailRoot(panel) || panel;
        Array.prototype.slice.call(scope.querySelectorAll('[data-goods-candidate-row]')).forEach(function(row, index) {{
            var next = index + 1;
            var key = 'field_goods_candidate_' + next;
            var badge = row.querySelector('.vibe-doc-evidence-index');
            var description = row.querySelector('[data-goods-candidate-input="description"]');
            var value = row.querySelector('[data-goods-candidate-input="value"]');
            var quantity = row.querySelector('[data-goods-candidate-input="quantity"]');
            var unit = row.querySelector('[data-goods-candidate-input="unit"]');
            var origin = row.querySelector('[data-goods-candidate-input="origin"]');
            var unitPrice = row.querySelector('[data-goods-candidate-input="unit-price"]');
            var packageCount = row.querySelector('[data-goods-candidate-input="package-count"]');
            var packageType = row.querySelector('[data-goods-candidate-input="package-type"]');
            var decision = row.querySelector('[data-goods-candidate-decision]');
            if (badge) badge.textContent = String(next);
            if (description) description.name = key;
            if (value) value.name = key + '_value';
            if (quantity) quantity.name = key + '_quantity';
            if (unit) unit.name = key + '_unit';
            if (origin) origin.name = key + '_origin_country';
            if (unitPrice) unitPrice.name = key + '_unit_price';
            if (packageCount) packageCount.name = key + '_package_count';
            if (packageType) packageType.name = key + '_package_type';
            if (decision) decision.name = key + '_decision';
        }});
        window.syncBatchGoodsSummary && window.syncBatchGoodsSummary();
        window.recalculateBatchTotals && window.recalculateBatchTotals(panel);
    }};

    window.flushBatchReviewState = function() {{
        var input = reviewStateInput();
        if (window.mergeBatchOcrConfirmedIntoReviewCache) {{
            window.mergeBatchOcrConfirmedIntoReviewCache();
        }}
        if (input) input.value = JSON.stringify(window.__batchReviewFieldCache || {{}});
    }};

    window.cacheBatchReviewFields = function() {{
        var fileId = currentFileId();
        var panel = document.getElementById('document-evidence-panel');
        if (!fileId || !panel) return;
        if (window.captureBatchOcrReviewFieldsFromDom) {{
            window.captureBatchOcrReviewFieldsFromDom(fileId);
            return;
        }}
        window.syncBatchGoodsSummary && window.syncBatchGoodsSummary();
        var existing = window.__batchReviewFieldCache[fileId] || {{}};
        var fields = {{}};
        panel.querySelectorAll('[name^="field_"]').forEach(function(input) {{
            if (!input.name || input.name === 'field_review_state_json') return;
            if (input.closest('[data-segment-detail-panel]')) return;
            fields[input.name] = input.value || '';
        }});
        Array.prototype.slice.call(panel.querySelectorAll('[data-segment-detail-panel]')).forEach(function(detail) {{
            var segmentId = detail.getAttribute('data-segment-id') || '';
            if (!segmentId) return;
            detail.querySelectorAll('[name^="field_"]').forEach(function(input) {{
                if (!input.name) return;
                fields['segment_review::' + segmentId + '::' + input.name] = input.value || '';
                if (!detail.hidden && detail.classList.contains('active')) {{
                    fields[input.name] = input.value || '';
                }}
            }});
        }});
        if (
            existing.field_document_review_confirmed === 'true' ||
            (window.__batchOcrConfirmedDocumentIds && window.__batchOcrConfirmedDocumentIds[fileId])
        ) {{
            fields.field_document_review_confirmed = 'true';
        }}
        window.__batchReviewFieldCache[fileId] = fields;
        window.flushBatchReviewState();
    }};

    window.batchOcrActiveReviewHasBlockers = function() {{
        var panel = document.getElementById('document-evidence-panel');
        if (!panel) return false;
        var unresolved = Array.prototype.slice.call(
            panel.querySelectorAll('[data-verification-blocking="true"]')
        ).filter(function(row) {{
            var scope = row.closest('[data-segment-detail-panel]') || panel;
            var controlName = row.getAttribute('data-verification-state-control-name') || '';
            var control = row.matches && row.matches('[data-verification-state-control="true"]')
                ? row
                : controlName
                    ? scope.querySelector('[name="' + controlName + '"]')
                    : null;
            var needsReview = !control || !String(control.value || '').trim();
            row.classList.toggle('review-required', needsReview);
            if (control) control.setAttribute('aria-invalid', needsReview ? 'true' : 'false');
            return needsReview;
        }});
        if (!unresolved.length) return false;
        var firstScope = unresolved[0].closest('[data-segment-detail-panel]') || panel;
        var firstControlName = unresolved[0].getAttribute('data-verification-state-control-name') || '';
        var firstControl = firstControlName ? firstScope.querySelector('[name="' + firstControlName + '"]') : null;
        var pageRange = firstScope.getAttribute && firstScope.getAttribute('data-page-range');
        var page = segmentPageNumbers(pageRange || '')[0];
        var fileId = currentFileId();
        var viewer = window.__pdfViewers && window.__pdfViewers[fileId];
        if (page && viewer && viewer.jumpToPage) viewer.jumpToPage(page);
        else if (page) window.syncBatchDetectedSegmentForPage(fileId, page);
        setTimeout(function() {{
            unresolved[0].scrollIntoView({{ behavior: 'smooth', block: 'center' }});
            if (firstControl) firstControl.focus();
        }}, 0);
        return true;
    }};

    function segmentPageNumbers(value) {{
        var matches = String(value || '').match(/\\d+/g) || [];
        if (!matches.length) return [];
        var nums = matches.map(function(item) {{ return parseInt(item, 10); }}).filter(function(item) {{ return item > 0; }});
        if (String(value || '').indexOf('-') >= 0 && nums.length >= 2) {{
            var start = Math.min(nums[0], nums[1]);
            var end = Math.max(nums[0], nums[1]);
            var expanded = [];
            for (var i = start; i <= end; i++) expanded.push(i);
            return expanded;
        }}
        return nums.filter(function(item, pos) {{ return nums.indexOf(item) === pos; }});
    }}

    function segmentRangeText(nums) {{
        nums = (nums || []).filter(function(item, pos) {{ return item > 0 && nums.indexOf(item) === pos; }}).sort(function(a, b) {{ return a - b; }});
        if (!nums.length) return '';
        var contiguous = nums.every(function(item, idx) {{ return idx === 0 || item === nums[idx - 1] + 1; }});
        if (contiguous && nums.length > 1) return nums[0] + '-' + nums[nums.length - 1];
        return nums.join(', ');
    }}

    function segmentIsIgnored(row) {{
        var ignore = row && row.querySelector('[data-segment-ignore-select]');
        return !!(ignore && String(ignore.value || '').trim());
    }}

    function syncSegmentPrimaryFromRole(row) {{
        if (!row) return;
        var role = row.querySelector('[name$="_role"]');
        var primary = row.querySelector('[name$="_primary"]');
        var type = row.querySelector('[name$="_document_type"]');
        if (!role || !primary) return;
        if (segmentIsIgnored(row)) {{
            primary.value = '';
            return;
        }}
        var isPrimaryRole = role.value === 'primary_goods_invoice';
        if (!isPrimaryRole) {{
            primary.value = '';
            return;
        }}
        if (type && type.value === 'commercial_invoice') {{
            primary.value = 'true';
        }} else {{
            primary.value = '';
        }}
    }}

    function syncSegmentDetailSummaryFromRow(row) {{
        if (!row) return;
        var panel = row.closest('#document-evidence-panel');
        var segmentId = row.getAttribute('data-segment-id') || '';
        if (!panel || !segmentId) return;
        var detail = Array.prototype.slice.call(
            panel.querySelectorAll('[data-segment-detail-panel]')
        ).find(function(candidate) {{
            return candidate.getAttribute('data-segment-id') === segmentId;
        }});
        if (!detail) return;
        var rowType = row.querySelector('[name$="_document_type"]');
        var rowRole = row.querySelector('[name$="_role"]');
        var detailType = detail.querySelector('[name="field_document_type"]');
        var detailRole = detail.querySelector('[name="field_document_role"]');
        if (rowType && detailType) detailType.value = rowType.value || '';
        if (rowRole && detailRole) detailRole.value = rowRole.value || '';
    }}

    function syncSegmentRowFromDetailField(input) {{
        var detail = input && input.closest('[data-segment-detail-panel]');
        var panel = detail && detail.closest('#document-evidence-panel');
        var segmentId = detail && detail.getAttribute('data-segment-id');
        if (!panel || !segmentId) return null;
        var row = Array.prototype.slice.call(
            panel.querySelectorAll('[data-document-segment-row]')
        ).find(function(candidate) {{
            return candidate.getAttribute('data-segment-id') === segmentId;
        }});
        if (!row) return null;
        var suffix = input.name === 'field_document_type' ? '_document_type' : '_role';
        var canonical = row.querySelector('[name$="' + suffix + '"]');
        if (canonical) canonical.value = input.value || '';
        syncSegmentPrimaryFromRole(row);
        syncSegmentDetailSummaryFromRow(row);
        return row;
    }}

    function demoteConflictingAutoPrimary(row) {{
        if (!row || row.getAttribute('data-auto-primary-candidate') !== 'true') return;
        var primary = row.querySelector('[name$="_primary"]');
        if (primary && primary.value === 'true') return;
        var role = row.querySelector('[name$="_role"]');
        if (role && role.value === 'primary_goods_invoice') {{
            role.value = 'supporting_goods_detail';
        }}
        if (primary) primary.value = '';
        row.removeAttribute('data-auto-primary-candidate');
    }}

    function demoteOtherPrimarySelections(selectedRow) {{
        if (!selectedRow) return;
        var panel = selectedRow.closest('#document-evidence-panel');
        Array.prototype.slice.call((panel || document).querySelectorAll('[data-document-segment-row]')).forEach(function(row) {{
            if (row === selectedRow) return;
            var role = row.querySelector('[name$="_role"]');
            var primary = row.querySelector('[name$="_primary"]');
            if (role && role.value === 'primary_goods_invoice') role.value = 'supporting_goods_detail';
            if (primary) primary.value = '';
            syncSegmentDetailSummaryFromRow(row);
        }});
    }}

    function updateSegmentCardPageLabel(row) {{
        if (!row) return;
        var pageInput = row.querySelector('[name$="_page_range"]');
        var range = pageInput ? pageInput.value : row.getAttribute('data-page-range') || '';
        var pages = segmentPageNumbers(range);
        var normalized = segmentRangeText(pages) || range || '1';
        var label = row.querySelector('[data-segment-page-label]');
        var jump = row.querySelector('[data-action="jump-page"]');
        var pageLabelTemplate = {json.dumps(t("batch.segment_pages"))};
        row.setAttribute('data-page-range', normalized);
        row.setAttribute('data-page-start', String(pages[0] || 1));
        if (label) label.textContent = pageLabelTemplate.replace('{{pages}}', normalized);
        if (jump) {{
            jump.setAttribute('data-page', String(pages[0] || 1));
            jump.setAttribute('aria-label', {json.dumps(t("batch.pdf_jump_to_pages"))}.replace('{{pages}}', normalized));
        }}
    }}

    function syncSegmentDetailPanels(panel, activeRow) {{
        if (!panel) return;
        var activeSegmentId = activeRow ? activeRow.getAttribute('data-segment-id') || '' : '';
        var activeRange = activeRow ? activeRow.getAttribute('data-page-range') || '' : '';
        var matched = false;
        Array.prototype.slice.call(panel.querySelectorAll('[data-segment-detail-panel]')).forEach(function(detail) {{
            var sameSegment = !!activeSegmentId && detail.getAttribute('data-segment-id') === activeSegmentId;
            var sameRange = !sameSegment && !!activeRange && detail.getAttribute('data-page-range') === activeRange;
            var isActive = sameSegment || sameRange;
            if (isActive) matched = true;
            detail.hidden = !isActive;
            detail.style.display = isActive ? '' : 'none';
            detail.disabled = !isActive;
            detail.classList.toggle('active', isActive);
        }});
        if (!matched) {{
            Array.prototype.slice.call(panel.querySelectorAll('[data-segment-detail-panel]')).forEach(function(detail) {{
                detail.hidden = true;
                detail.style.display = 'none';
                detail.disabled = true;
                detail.classList.remove('active');
            }});
        }}
        if (matched) {{
            window.syncBatchGoodsSummary && window.syncBatchGoodsSummary();
            window.applyBatchTotalsAcknowledgement && window.applyBatchTotalsAcknowledgement(panel);
        }}
    }}

    window.applyBatchSegmentIgnoreStates = function(panelRoot) {{
        var root = panelRoot || document.getElementById('document-evidence-panel');
        if (!root) return;
        Array.prototype.slice.call(root.querySelectorAll('[data-document-segment-row]')).forEach(function(row) {{
            demoteConflictingAutoPrimary(row);
            syncSegmentPrimaryFromRole(row);
            syncSegmentDetailSummaryFromRow(row);
            var ignored = segmentIsIgnored(row);
            row.classList.toggle('ignored', ignored);
            updateSegmentCardPageLabel(row);
        }});
    }};

    window.renumberBatchDocumentSegments = function() {{
        var panel = document.getElementById('document-evidence-panel');
        if (!panel) return;
        Array.prototype.slice.call(panel.querySelectorAll('[data-document-segment-row]')).forEach(function(row, index) {{
            var next = index + 1;
            row.querySelectorAll('[name^="field_segment_"]').forEach(function(input) {{
                input.name = input.name.replace(/field_segment_\\d+_/, 'field_segment_' + next + '_');
            }});
            updateSegmentCardPageLabel(row);
        }});
        window.applyBatchSegmentIgnoreStates(panel);
    }};

    window.syncBatchDetectedSegmentForPage = function(fileId, pageNum) {{
        var panel = document.getElementById('document-evidence-panel');
        if (!panel) return;
        var page = parseInt(pageNum, 10);
        if (!Number.isFinite(page) || page < 1) return;
        var rows = Array.prototype.slice.call(panel.querySelectorAll('[data-document-segment-row]'));
        var activeRow = null;
        rows.forEach(function(row) {{
            var sameFile = String(row.getAttribute('data-file-id') || '') === String(fileId || currentFileId());
            var pageInput = row.querySelector('[name$="_page_range"]');
            var pages = segmentPageNumbers(pageInput ? pageInput.value : row.getAttribute('data-page-range'));
            var isActive = sameFile && pages.indexOf(page) !== -1;
            row.classList.toggle('active', isActive);
            if (isActive && !activeRow) activeRow = row;
        }});
        syncSegmentDetailPanels(panel, activeRow);
        // Keep page/zoom controls stable. Highlight the matching segment, but do
        // not auto-scroll the review panel on every PDF render.
    }};

    if (!window.__batchSegmentRowClickRegistered) {{
        window.__batchSegmentRowClickRegistered = true;
        document.addEventListener('click', function(e) {{
            var row = e.target && e.target.closest('[data-document-segment-row]');
            if (!row || e.target.closest('button,input,select,textarea,a')) return;
            var fid = parseInt(row.getAttribute('data-file-id') || currentFileId(), 10);
            var page = parseInt(row.getAttribute('data-page-start') || '1', 10);
            if (!Number.isFinite(page) || page < 1) return;
            var viewer = window.__pdfViewers && window.__pdfViewers[fid];
            if (viewer && viewer.jumpToPage) viewer.jumpToPage(page);
            else window.syncBatchDetectedSegmentForPage(fid, page);
        }}, false);
    }}

    window.splitBatchDocumentSegment = function(button) {{
        var row = button && button.closest('[data-document-segment-row]');
        if (!row) return;
        var pageInput = row.querySelector('[name$="_page_range"]');
        var nums = segmentPageNumbers(pageInput ? pageInput.value : '');
        if (nums.length < 2) return;
        var first = [nums[0]];
        var rest = nums.slice(1);
        var clone = row.cloneNode(true);
        if (pageInput) pageInput.value = segmentRangeText(first);
        var clonePageInput = clone.querySelector('[name$="_page_range"]');
        if (clonePageInput) clonePageInput.value = segmentRangeText(rest);
        row.parentNode.insertBefore(clone, row.nextSibling);
        updateSegmentCardPageLabel(row);
        updateSegmentCardPageLabel(clone);
        window.renumberBatchDocumentSegments();
        window.cacheBatchReviewFields && window.cacheBatchReviewFields();
    }};

    window.mergeBatchDocumentSegment = function(button) {{
        var row = button && button.closest('[data-document-segment-row]');
        var previous = row && row.previousElementSibling;
        if (!row || !previous || !previous.matches('[data-document-segment-row]')) return;
        var currentInput = row.querySelector('[name$="_page_range"]');
        var previousInput = previous.querySelector('[name$="_page_range"]');
        var merged = segmentPageNumbers(previousInput ? previousInput.value : '').concat(
            segmentPageNumbers(currentInput ? currentInput.value : '')
        );
        if (previousInput) previousInput.value = segmentRangeText(merged);
        row.remove();
        updateSegmentCardPageLabel(previous);
        window.renumberBatchDocumentSegments();
        window.cacheBatchReviewFields && window.cacheBatchReviewFields();
    }};

    function buildLineInput(name, placeholder, kind, extraClass) {{
        var input = document.createElement('input');
        input.className = 'form-control vibe-doc-line-input' + (extraClass ? ' ' + extraClass : '');
        input.name = name;
        input.placeholder = placeholder || '';
        input.type = 'text';
        input.setAttribute('data-goods-candidate-input', kind);
        return input;
    }}

    function sanitizeDenseLineValue(value) {{
        var text = String(value || '').trim();
        return text.toLowerCase() === 'not detected' ? '' : value;
    }}

    function buildSourceToggle(labels) {{
        var button = document.createElement('button');
        button.className = 'vibe-doc-source-toggle';
        button.type = 'button';
        button.setAttribute('data-toggle-goods-source', 'true');
        button.setAttribute('aria-expanded', 'false');
        button.setAttribute('aria-label', labels.sourceRow || 'Source row');
        button.setAttribute('title', labels.sourceRow || 'Source row');
        button.innerHTML = '<i class="bi bi-card-text" aria-hidden="true"></i>';
        return button;
    }}

    function syncDenseSourceToggle(detail) {{
        var item = detail && detail.closest('[data-goods-candidate-item]');
        var sourceButton = item && item.querySelector('[data-toggle-goods-source]');
        var isOpen = detail && detail.hasAttribute('open');
        if (detail) {{
            detail.style.display = isOpen ? '' : 'none';
            detail.style.height = isOpen ? '' : '0';
            detail.style.overflow = isOpen ? '' : 'hidden';
        }}
        if (sourceButton) {{
            sourceButton.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
        }}
    }}

    function buildDenseItemCell(key, labels, next) {{
        var group = document.createElement('div');
        group.className = 'vibe-doc-line-cell item description';
        var primary = document.createElement('div');
        primary.className = 'vibe-doc-line-primary';
        var index = document.createElement('span');
        index.className = 'vibe-doc-evidence-index';
        index.textContent = String(next);
        primary.appendChild(index);
        primary.appendChild(buildLineInput(key, labels.emptyValue || '—', 'description', ''));
        var warningPlaceholder = document.createElement('span');
        warningPlaceholder.className = 'vibe-doc-line-warning-placeholder';
        warningPlaceholder.setAttribute('aria-hidden', 'true');
        primary.appendChild(warningPlaceholder);
        primary.appendChild(buildSourceToggle(labels));
        primary.appendChild(buildRemoveButton());
        group.appendChild(primary);
        group.appendChild(buildLineInput(key + '_origin_country', labels.emptyValue || '—', 'origin', 'vibe-doc-line-subinput'));
        return group;
    }}

    function buildDenseQtyUnitCell(key, labels) {{
        var group = document.createElement('div');
        group.className = 'vibe-doc-line-cell qty-unit';
        group.appendChild(buildLineInput(key + '_quantity', labels.emptyValue || '—', 'quantity', 'mono'));
        group.appendChild(buildLineInput(key + '_unit', labels.emptyValue || '—', 'unit', 'vibe-doc-line-subinput'));
        return group;
    }}

    function buildDenseTotalCell(key, labels) {{
        var group = document.createElement('div');
        group.className = 'vibe-doc-line-cell amount total';
        group.appendChild(buildLineInput(key + '_value', labels.emptyValue || '—', 'value', 'mono amount'));
        return group;
    }}

    function buildRemoveButton() {{
        var labels = window.__batchOcrReviewEditorLabels || {{}};
        var button = document.createElement('button');
        button.className = 'vibe-doc-remove-line-item';
        button.type = 'button';
        button.setAttribute('data-remove-goods-candidate', 'true');
        button.setAttribute('aria-label', labels.remove || 'Remove line item');
        button.setAttribute('title', labels.remove || 'Remove line item');
        button.innerHTML = '<i class="bi bi-x-lg" aria-hidden="true"></i>';
        return button;
    }}

    window.addBatchOcrGoodsCandidate = function(button) {{
        var panel = document.getElementById('document-evidence-panel');
        if (!panel) return null;
        var scope = (button && button.closest('[data-segment-detail-panel]')) || activeSegmentDetailRoot(panel) || panel;
        var list = scope.querySelector('[data-goods-candidate-list]');
        if (!list) return null;
        var addRow = button ? button.closest('.vibe-doc-add-line-row') : list.querySelector('.vibe-doc-add-line-row');
        if (!addRow) return null;
        var next = list.querySelectorAll('[data-goods-candidate-row]').length + 1;
        var key = 'field_goods_candidate_' + next;
        var labels = window.__batchOcrReviewEditorLabels || {{}};
        var item = document.createElement('div');
        item.className = 'vibe-doc-line-grid-item manual';
        item.setAttribute('data-goods-candidate-item', 'true');
        var row = document.createElement('div');
        row.className = 'vibe-doc-line-grid-row manual';
        row.setAttribute('data-goods-candidate-row', 'true');
        var decision = document.createElement('input');
        decision.type = 'hidden';
        decision.name = key + '_decision';
        decision.value = 'use';
        decision.setAttribute('data-goods-candidate-decision', 'true');
        row.appendChild(buildDenseItemCell(key, labels, next));
        row.appendChild(buildDenseQtyUnitCell(key, labels));
        row.appendChild(buildDenseTotalCell(key, labels));
        row.appendChild(decision);
        var detail = document.createElement('details');
        detail.className = 'vibe-doc-line-source-detail';
        detail.style.display = 'none';
        detail.style.height = '0';
        detail.style.overflow = 'hidden';
        var summary = document.createElement('summary');
        summary.className = 'vibe-doc-line-source-summary';
        summary.innerHTML = '<i class="bi bi-chevron-right"></i><span>' + (labels.manualLine || 'Manual line item') + '</span>';
        var source = document.createElement('div');
        source.className = 'vibe-doc-line-source-text';
        source.textContent = labels.manualLine || 'Manual line item';
        detail.appendChild(summary);
        detail.appendChild(source);
        item.appendChild(row);
        item.appendChild(detail);
        list.insertBefore(item, addRow);
        window.setBatchGoodsReviewed && window.setBatchGoodsReviewed(true);
        window.setBatchGoodsRemovedAll && window.setBatchGoodsRemovedAll(false);
        window.renumberBatchOcrGoodsCandidates && window.renumberBatchOcrGoodsCandidates(scope);
        return item;
    }};

    window.removeBatchOcrGoodsCandidate = function(button) {{
        var item = button && button.closest('[data-goods-candidate-item]');
        if (!item) return;
        var panel = document.getElementById('document-evidence-panel');
        var scope = (button && button.closest('[data-segment-detail-panel]')) || activeSegmentDetailRoot(panel) || panel;
        var focusTarget = (
            item.nextElementSibling && item.nextElementSibling.querySelector('[data-remove-goods-candidate]')
        ) || (
            item.previousElementSibling && item.previousElementSibling.querySelector('[data-remove-goods-candidate]')
        ) || (scope && scope.querySelector('[data-add-goods-candidate]'));
        item.remove();
        var remaining = scope ? scope.querySelectorAll('[data-goods-candidate-row]').length : 0;
        window.setBatchGoodsReviewed && window.setBatchGoodsReviewed(true);
        window.setBatchGoodsRemovedAll && window.setBatchGoodsRemovedAll(remaining === 0);
        window.renumberBatchOcrGoodsCandidates && window.renumberBatchOcrGoodsCandidates(scope);
        window.cacheBatchReviewFields && window.cacheBatchReviewFields();
        if (focusTarget) setTimeout(function() {{ focusTarget.focus(); }}, 0);
    }};

    window.restoreBatchReviewFields = function(fileId) {{
        var id = fileId ? String(fileId) : currentFileId();
        var panel = document.getElementById('document-evidence-panel');
        var fields = id ? window.__batchReviewFieldCache[id] : null;
        if (!panel || !fields) {{
            window.flushBatchReviewState();
            return;
        }}
        var candidateNames = Object.keys(fields).filter(function(name) {{
            return /^field_goods_candidate_\\d+$/.test(name);
        }}).sort(function(left, right) {{
            return Number(left.match(/\\d+$/)[0]) - Number(right.match(/\\d+$/)[0]);
        }});
        var segmentIndexes = Object.keys(fields).map(function(name) {{
            var match = name.match(/^field_segment_(\\d+)_/);
            return match ? Number(match[1]) : 0;
        }}).filter(function(value) {{ return value > 0; }}).sort(function(a, b) {{ return a - b; }});
        if (segmentIndexes.length) {{
            var maxSegmentIndex = segmentIndexes[segmentIndexes.length - 1];
            var segmentList = panel.querySelector('[data-document-segment-list]');
            var lastSegment = segmentList && segmentList.querySelector('[data-document-segment-row]:last-child');
            while (segmentList && lastSegment && segmentList.querySelectorAll('[data-document-segment-row]').length < maxSegmentIndex) {{
                var clone = lastSegment.cloneNode(true);
                segmentList.appendChild(clone);
                lastSegment = clone;
            }}
            window.renumberBatchDocumentSegments && window.renumberBatchDocumentSegments();
        }}
        var reviewedCandidates = fields.field_goods_candidates_reviewed === 'true' ||
            fields.field_goods_candidates_removed_all === 'true';
        if (reviewedCandidates) {{
            var activeScope = activeSegmentDetailRoot(panel) || panel;
            Array.prototype.slice.call(activeScope.querySelectorAll('[data-goods-candidate-item]')).forEach(function(item) {{
                if (item) item.remove();
            }});
        }}
        candidateNames.forEach(function(name) {{
            if (/^field_goods_candidate_\\d+$/.test(name)) {{
                while (!findReviewField(panel, name)) {{
                    if (!window.addBatchOcrGoodsCandidate()) break;
                }}
            }}
        }});
        Object.keys(fields).forEach(function(name) {{
            if (name.indexOf('segment_review::') === 0) return;
            var input = findReviewField(panel, name);
            if (input) {{
                var value = fields[name] || '';
                if (input.hasAttribute('data-goods-candidate-input')) {{
                    value = sanitizeDenseLineValue(value);
                }}
                input.value = value;
            }}
        }});
        Object.keys(fields).forEach(function(cacheKey) {{
            var match = cacheKey.match(/^segment_review::(.+?)::(field_.+)$/);
            if (!match) return;
            var segmentId = match[1];
            var inputName = match[2];
            var detail = Array.prototype.slice.call(
                panel.querySelectorAll('[data-segment-detail-panel]')
            ).find(function(candidate) {{
                return candidate.getAttribute('data-segment-id') === segmentId;
            }});
            var input = detail && detail.querySelector('[name="' + inputName + '"]');
            if (!input) return;
            var value = fields[cacheKey] || '';
            if (input.hasAttribute('data-goods-candidate-input')) {{
                value = sanitizeDenseLineValue(value);
            }}
            input.value = value;
        }});
        window.syncBatchGoodsSummary && window.syncBatchGoodsSummary();
        window.applyBatchSegmentIgnoreStates && window.applyBatchSegmentIgnoreStates(panel);
        window.applyBatchTotalsAcknowledgement && window.applyBatchTotalsAcknowledgement(panel);
        window.recalculateBatchTotals && window.recalculateBatchTotals(panel);
        window.flushBatchReviewState();
    }};

    window.applyBatchVerifyMode = function(mode) {{
        window.__batchVerifyMode = mode === 'doc-only' ? 'doc-only' : 'side-by-side';
        var left = document.getElementById('verification-left');
        var panels = document.getElementById('verification-review-panels');
        if (!left || !panels) return;
        if (window.__batchVerifyMode === 'doc-only') {{
            left.style.removeProperty('display');
            panels.style.setProperty('display', 'none', 'important');
            return;
        }}
        left.style.removeProperty('display');
        panels.style.removeProperty('display');
        panels.classList.remove('text-only');
    }};

    renderMd(hidden ? hidden.value : '');
    window.restoreBatchReviewFields(currentFileId());
    window.applyBatchSegmentIgnoreStates && window.applyBatchSegmentIgnoreStates(document.getElementById('document-evidence-panel'));
    window.applyBatchTotalsAcknowledgement(document.getElementById('document-evidence-panel'));
    window.recalculateBatchTotals(document.getElementById('document-evidence-panel'));
    window.applyBatchVerifyMode(window.__batchVerifyMode);
    var activeFile = currentFileId();
    var activePageInput = activeFile ? document.getElementById('pdf-page-input-' + activeFile) : null;
    if (activePageInput) {{
        window.syncBatchDetectedSegmentForPage(activeFile, activePageInput.value || '1');
    }}

    if (preview) {{
        preview.addEventListener('input', function() {{
            syncHiddenText(preview.innerText);
            refreshEvidencePanel(preview.innerText);
            persistDraft(preview.innerText);
        }});
    }}

    function handleBatchReviewFieldEvent(e) {{
            window.syncImplicitMaterialFieldState && window.syncImplicitMaterialFieldState(e.target);
            if (e.target && e.target.closest('#document-evidence-panel') && e.target.hasAttribute('data-goods-candidate-input')) {{
                window.syncBatchGoodsSummary && window.syncBatchGoodsSummary();
                window.cacheBatchReviewFields && window.cacheBatchReviewFields();
            }}
            if (e.target && e.target.closest('#document-evidence-panel') && e.target.name && e.target.name.indexOf('field_') === 0) {{
                var segmentRow = e.target.closest('[data-document-segment-row]');
                if (
                    !segmentRow &&
                    (e.target.name === 'field_document_role' || e.target.name === 'field_document_type')
                ) {{
                    segmentRow = syncSegmentRowFromDetailField(e.target);
                }}
                if (segmentRow && /_role$|_document_type$|_primary$/.test(e.target.name || '')) {{
                    if (/_role$/.test(e.target.name || '') && e.target.value === 'primary_goods_invoice') {{
                        demoteOtherPrimarySelections(segmentRow);
                    }}
                    syncSegmentPrimaryFromRole(segmentRow);
                    syncSegmentDetailSummaryFromRow(segmentRow);
                }}
                if (e.target.hasAttribute('data-segment-ignore-select')) {{
                    window.applyBatchSegmentIgnoreStates && window.applyBatchSegmentIgnoreStates(e.target.closest('#document-evidence-panel'));
                }}
                window.cacheBatchReviewFields && window.cacheBatchReviewFields();
                var activeHiddenText = document.getElementById('ocr-text-hidden');
                window.persistBatchOcrDraft && window.persistBatchOcrDraft(
                    activeHiddenText ? activeHiddenText.value : ''
                );
                if (e.target.name === 'field_document_type') {{
                    window.refreshBatchDocumentEvidence && window.refreshBatchDocumentEvidence(hidden ? hidden.value : '');
                }}
            }}
    }}

    window.syncImplicitMaterialFieldState = function(input) {{
        if (!input || !input.hasAttribute || !input.hasAttribute('data-implicit-review-field')) return;
        var scope = input.closest('.vibe-doc-summary-field, [data-goods-candidate-row]');
        if (!scope) return;
        var stateControl = scope.querySelector('[data-material-field-state-control="true"]');
        if (!stateControl) return;
        var changed = Array.prototype.slice.call(
            scope.querySelectorAll('[data-implicit-review-field="true"]')
        ).some(function(field) {{
            return String(field.value || '').trim() !== String(field.getAttribute('data-review-original') || '').trim();
        }});
        if (changed) {{
            stateControl.value = 'corrected';
        }} else if (stateControl.value === 'corrected') {{
            stateControl.value = '';
        }}
        var fieldKey = String(input.getAttribute('data-review-field-key') || '');
        if (!fieldKey) return;
        var panel = input.closest('#document-evidence-panel');
        if (!panel) return;
        panel.querySelectorAll('[data-verification-state-control="true"]').forEach(function(control) {{
            if (String(control.getAttribute('data-verification-field-key') || '') !== fieldKey) return;
            if (changed) control.value = 'corrected';
            else if (control.value === 'corrected') control.value = '';
        }});
    }};

    if (!window.__batchOcrReviewEditorBound) {{
        window.__batchOcrReviewEditorBound = true;
        document.addEventListener('input', handleBatchReviewFieldEvent);
        document.addEventListener('change', handleBatchReviewFieldEvent);

        document.addEventListener('toggle', function(e) {{
            if (e.target && e.target.classList && e.target.classList.contains('vibe-doc-line-source-detail')) {{
                syncDenseSourceToggle(e.target);
            }}
        }}, true);

        document.addEventListener('click', function(e) {{
            var removeButton = e.target && e.target.closest('[data-remove-goods-candidate]');
            if (removeButton) {{
                e.preventDefault();
                window.removeBatchOcrGoodsCandidate && window.removeBatchOcrGoodsCandidate(removeButton);
                return;
            }}
            var sourceButton = e.target && e.target.closest('[data-toggle-goods-source]');
            if (sourceButton) {{
                e.preventDefault();
                var item = sourceButton.closest('[data-goods-candidate-item]');
                var detail = item && item.querySelector('.vibe-doc-line-source-detail');
                if (detail) {{
                    detail.toggleAttribute('open');
                    syncDenseSourceToggle(detail);
                }}
                return;
            }}
            var button = e.target && e.target.closest('[data-add-goods-candidate]');
            if (!button) return;
            e.preventDefault();
            var row = window.addBatchOcrGoodsCandidate && window.addBatchOcrGoodsCandidate(button);
            window.cacheBatchReviewFields && window.cacheBatchReviewFields();
            var firstInput = row && row.querySelector('input[type="text"]');
            if (firstInput) firstInput.focus();
        }});
    }}
}})();
"""
    return Div(
        Input(
            type="hidden",
            name="document_filename",
            id="document-filename",
            value=filename,
        ),
        Input(
            type="hidden",
            name="document_file_id",
            id="document-file-id",
            value="" if file_id is None else str(file_id),
        ),
        Input(
            type="hidden",
            name="expected_revision",
            id="ocr-draft-expected-revision",
            value="" if draft_revision is None else str(draft_revision),
        ),
        Textarea(
            normalized_text,
            name="ocr_text",
            id="ocr-text-hidden",
            style="display:none;",
            aria_hidden="true",
        ),
        Textarea(
            initial_review_state,
            name="field_review_state_json",
            id="field-review-state-json",
            style="display:none;",
            aria_hidden="true",
        ),
        Div(
            DocumentEvidencePanel(
                ocr_text,
                filename=filename,
                file_id=file_id,
                evidence_bundle=evidence_bundle,
                triage_result=triage_result,
                page_results=page_results,
                validation_report=validation_report,
                file_is_primary=file_is_primary,
                primary_file_selected_elsewhere=primary_file_selected_elsewhere,
            ),
            Script(text_editor_script),
            cls="verification-right",
            id="verification-right",
        ),
        cls="verification-review-panels",
        id="verification-review-panels",
    )


def _document_role_label(role: DocumentRole) -> str:
    """Return reviewer-facing document role label."""

    labels = {
        DocumentRole.PRIMARY_GOODS_INVOICE: t("batch.doc_role_primary"),
        DocumentRole.SUPPORTING_TRANSPORT: t("batch.doc_role_transport"),
        DocumentRole.SUPPORTING_ORIGIN: t("batch.doc_role_origin"),
        DocumentRole.SUPPORTING_PACKING: t("batch.doc_role_packing"),
        DocumentRole.SUPPORTING_VALUATION: t("batch.doc_role_valuation"),
        DocumentRole.SUPPORTING_GOODS_DETAIL: t("batch.doc_role_goods_detail"),
        DocumentRole.IGNORE: t("batch.doc_role_ignored"),
        DocumentRole.UNKNOWN: t("batch.doc_role_unknown"),
    }
    return labels.get(role, role.value.replace("_", " ").title())


def _document_type_label(document_type: DocumentType) -> str:
    """Return reviewer-facing document type label."""

    labels = {
        DocumentType.COMMERCIAL_INVOICE: t("batch.doc_type_commercial_invoice"),
        DocumentType.FREIGHT_INVOICE: t("batch.doc_type_freight_invoice"),
        DocumentType.SERVICE_INVOICE: t("batch.doc_type_service_invoice"),
        DocumentType.TRANSPORT_DOCUMENT: t("batch.doc_type_transport_document"),
        DocumentType.BILL_OF_LADING: t("batch.doc_type_bill_of_lading"),
        DocumentType.CMR: "CMR",
        DocumentType.AIR_WAYBILL: t("batch.doc_type_air_waybill"),
        DocumentType.PACKING_LIST: t("batch.doc_type_packing_list"),
        DocumentType.BILL_OF_MATERIALS: t("batch.doc_type_bill_of_materials"),
        DocumentType.PROOF_OF_ORIGIN: t("batch.doc_type_proof_of_origin"),
        DocumentType.ATR_MOVEMENT_CERTIFICATE: t("batch.doc_type_atr_movement_certificate"),
        DocumentType.CERTIFICATE_OF_ORIGIN: t("batch.doc_type_certificate_of_origin"),
        DocumentType.NON_MANIPULATION_STATEMENT: t("batch.doc_type_non_manipulation_statement"),
        DocumentType.SUPPLIER_DECLARATION: t("batch.doc_type_supplier_declaration"),
        DocumentType.CUSTOMS_DECLARATION: t("batch.doc_type_customs_declaration"),
        DocumentType.TEMPORARY_STORAGE_DECLARATION: t("batch.doc_type_temporary_storage_declaration"),
        DocumentType.TRANSIT_DECLARATION: t("batch.doc_type_transit_declaration"),
        DocumentType.TRANSIT_ITEM_LIST: t("batch.doc_type_transit_item_list"),
        DocumentType.INSPECTION_CERTIFICATE: t("batch.doc_type_inspection_certificate"),
        DocumentType.PAYMENT_ORDER: t("batch.doc_type_payment_order"),
        DocumentType.CERTIFICATE: t("batch.doc_type_certificate"),
        DocumentType.TECHNICAL_SHEET: t("batch.doc_type_technical_sheet"),
        DocumentType.OTHER: t("batch.doc_type_other"),
        DocumentType.UNKNOWN: t("batch.doc_type_unknown"),
    }
    return labels.get(document_type, document_type.value.replace("_", " ").title())


def _segment_eligibility_labels(segment: DocumentPageSegment) -> list[str]:
    """Return reviewer-facing eligibility labels for a detected segment.

    Args:
        segment: Detected document segment shown in the review panel.

    Returns:
        Short labels explaining how downstream workflows may use the segment.
    """

    labels: list[str] = []
    primary_ineligible_types = {
        DocumentType.SERVICE_INVOICE,
        DocumentType.NOTICE_OF_ARRIVAL,
        DocumentType.DISPATCH_INSTRUCTION,
        DocumentType.HEALTH_CERTIFICATE,
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
        DocumentType.PAYMENT_ORDER,
    }
    if segment.document_type in primary_ineligible_types:
        labels.append(t_strict("batch.segment_eligibility_primary_ineligible"))
    if segment.document_type in {
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
    }:
        labels.append(t_strict("batch.segment_eligibility_transport_customs_support"))
    if segment.document_type in {
        DocumentType.NOTICE_OF_ARRIVAL,
        DocumentType.DISPATCH_INSTRUCTION,
    }:
        labels.append(t_strict("batch.segment_eligibility_transport_support"))
    if segment.document_type == DocumentType.HEALTH_CERTIFICATE:
        labels.append(t_strict("batch.segment_eligibility_regulatory_support"))
    if segment.document_type in {
        DocumentType.SERVICE_INVOICE,
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.PAYMENT_ORDER,
    } or segment.role == DocumentRole.IGNORE:
        labels.append(t_strict("batch.segment_eligibility_valuation_review_only"))
    if (
        segment.document_type == DocumentType.COMMERCIAL_INVOICE
        and segment.role != DocumentRole.PRIMARY_GOODS_INVOICE
    ):
        labels.append(
            t_strict("batch.segment_eligibility_transaction_value_confirmation")
        )
    if segment.needs_human_review:
        labels.append(t_strict("batch.segment_eligibility_reviewer_confirmation"))
    return labels


def _document_type_options(selected: DocumentType | None) -> list[object]:
    """Return document type select options."""

    return [
        Option(
            _document_type_label(document_type),
            value=document_type.value,
            selected=document_type == selected,
        )
        for document_type in DocumentType
        if document_type is not DocumentType.UNKNOWN or selected is DocumentType.UNKNOWN
    ]


def _document_role_options(selected: DocumentRole | None) -> list[object]:
    """Return document role select options."""

    return [
        Option(
            _document_role_label(document_role),
            value=document_role.value,
            selected=document_role == selected,
        )
        for document_role in DocumentRole
        if document_role is not DocumentRole.UNKNOWN or selected is DocumentRole.UNKNOWN
    ]


def _page_range_text(page_range: list[int]) -> str:
    """Return compact page-range text for detected document segments."""

    if not page_range:
        return ""
    if len(page_range) == 1:
        return str(page_range[0])
    if page_range == list(range(page_range[0], page_range[-1] + 1)):
        return f"{page_range[0]}-{page_range[-1]}"
    return ", ".join(str(page) for page in page_range)


def _detected_document_segments(
    *,
    ocr_text: str,
    filename: str,
    file_id: int | None,
    triage_result: DocumentTriageResult | None,
    page_results: list[OcrPageResult] | None = None,
    file_is_primary: bool = False,
    primary_file_selected_elsewhere: bool = False,
) -> list[DocumentPageSegment]:
    """Return reviewer-visible document segments for the active OCR file."""

    if file_id is None or triage_result is None or not triage_result.groups:
        return []
    has_review_override = any(
        getattr(page_result, "source_decision", "") == "review_override"
        or page_result.source == "review_override"
        for page_result in (page_results or [])
    )
    page_texts = (
        [page_result.text for page_result in page_results]
        if page_results and not has_review_override
        else None
    )
    return build_document_page_segments(
        file_id=file_id,
        filename=filename,
        full_text=ocr_text,
        page_texts=page_texts,
        page_results=page_results or [],
        triage_result=triage_result,
        file_is_primary=file_is_primary,
        primary_file_selected_elsewhere=primary_file_selected_elsewhere,
    )


def DetectedDocumentsPanel(
    *,
    ocr_text: str,
    filename: str,
    file_id: int | None,
    triage_result: DocumentTriageResult | None,
    page_results: list[OcrPageResult] | None = None,
    file_is_primary: bool = False,
    primary_file_selected_elsewhere: bool = False,
) -> object | None:
    """Render compact detected-document segment review controls."""

    segments = _detected_document_segments(
        ocr_text=ocr_text,
        filename=filename,
        file_id=file_id,
        triage_result=triage_result,
        page_results=page_results,
        file_is_primary=file_is_primary,
        primary_file_selected_elsewhere=primary_file_selected_elsewhere,
    )
    if not segments:
        return None

    rows = []
    use_uploaded_primary_default = file_is_primary and not any(
        segment.is_primary for segment in segments
    )
    uploaded_primary_default_assigned = False
    for index, segment in enumerate(segments, 1):
        document_type_label = _document_type_label(segment.document_type)
        document_role_label = _document_role_label(segment.role)
        ignored_default = segment.ignored or segment.role == DocumentRole.IGNORE
        uploaded_primary_default = (
            use_uploaded_primary_default
            and not uploaded_primary_default_assigned
            and not ignored_default
            and segment.document_type == DocumentType.COMMERCIAL_INVOICE
            and segment.role == DocumentRole.PRIMARY_GOODS_INVOICE
        )
        primary_default = segment.is_primary or uploaded_primary_default
        if uploaded_primary_default:
            uploaded_primary_default_assigned = True
        active_default = bool(segment.page_range and 1 in segment.page_range)
        confidence_label = f"{round(segment.confidence * 100)}%"
        page_label = _page_range_text(segment.page_range)
        jump_label = t("batch.pdf_jump_to_pages").format(pages=page_label or "1")
        header = Div(
            Div(
                Button(
                    I(cls="bi bi-eye"),
                    Span(
                        t("batch.segment_pages").format(pages=page_label or "1"),
                        data_segment_page_label="true",
                    ),
                    type="button",
                    cls="vibe-segment-page-link",
                    data_action="jump-page",
                    data_file_id="" if file_id is None else str(file_id),
                    data_page=str(segment.page_range[0] if segment.page_range else 1),
                    aria_label=jump_label,
                ),
                cls="vibe-segment-card-header-main",
            ),
            Div(
                Span(confidence_label, cls="vibe-segment-confidence"),
                cls="vibe-segment-card-badges",
            ),
            cls="vibe-segment-card-header",
        )
        classification_controls = Div(
            Div(
                Label(t("batch.evidence_type"), cls="vibe-segment-field-label"),
                Select(
                    *_document_type_options(segment.document_type),
                    name=f"field_segment_{index}_document_type",
                    cls="form-select vibe-segment-select",
                    aria_label=t("batch.evidence_type"),
                ),
                cls="vibe-segment-field",
            ),
            Div(
                Label(t("batch.evidence_role"), cls="vibe-segment-field-label"),
                Select(
                    *_document_role_options(segment.role),
                    name=f"field_segment_{index}_role",
                    cls="form-select vibe-segment-select",
                    aria_label=t("batch.evidence_role"),
                ),
                cls="vibe-segment-field",
            ),
            cls="vibe-segment-classification",
        )
        abstention_note = (
            Div(
                Strong("Automatic type selection withheld"),
                Span(
                    "Choose the document type and role from the source-backed alternatives.",
                    cls="d-block",
                ),
                Ul(
                    *[
                        Li(
                            f"{_document_type_label(candidate.document_type)} / "
                            f"{_document_role_label(candidate.role)} "
                            f"({candidate.confidence:.0%})"
                        )
                        for candidate in segment.candidates[:3]
                    ],
                    cls="mb-0",
                ),
                cls="border rounded p-2 bg-light text-secondary vibe-segment-abstention-note",
                data_triage_abstained="true",
            )
            if segment.abstained
            else None
        )
        generic_confirmation_label = t_strict(
            "batch.segment_eligibility_reviewer_confirmation"
        )
        eligibility_labels = [
            label
            for label in _segment_eligibility_labels(segment)
            if label != generic_confirmation_label
        ]
        eligibility_row = (
            Div(
                *[
                    Span(label, cls="vibe-segment-eligibility-badge")
                    for label in eligibility_labels
                ],
                cls="vibe-segment-eligibility",
            )
            if eligibility_labels
            else None
        )
        footer = Div(
            Div(
                Div(
                    Label(t("batch.status_header"), cls="vibe-segment-field-label"),
                    Select(
                        Option(
                            t("batch.segment_include_option"),
                            value="",
                            selected=not ignored_default,
                        ),
                        Option(
                            t("batch.segment_ignore_option"),
                            value="true",
                            selected=ignored_default,
                        ),
                        name=f"field_segment_{index}_ignore",
                        cls="form-select vibe-segment-select compact",
                        aria_label=t("batch.status_header"),
                        data_segment_ignore_select="true",
                    ),
                    cls="vibe-segment-field",
                ),
                cls="vibe-segment-footer-fields",
            ),
            Div(
                Button(
                    I(cls="bi bi-scissors"),
                    type="button",
                    cls="vibe-segment-icon-btn",
                    aria_label=t("batch.segment_split_action"),
                    title=t("batch.segment_split_action"),
                    onclick="window.splitBatchDocumentSegment&&window.splitBatchDocumentSegment(this)",
                ),
                Button(
                    I(cls="bi bi-arrows-collapse"),
                    type="button",
                    cls="vibe-segment-icon-btn",
                    aria_label=t("batch.segment_merge_action"),
                    title=t("batch.segment_merge_action"),
                    onclick="window.mergeBatchDocumentSegment&&window.mergeBatchDocumentSegment(this)",
                ),
                cls="vibe-segment-actions",
            ),
            cls="vibe-segment-footer",
        )
        rows.append(
            Div(
                Input(
                    type="hidden",
                    name=f"field_segment_{index}_segment_id",
                    value=segment.segment_id,
                ),
                Input(
                    type="hidden",
                    name=f"field_segment_{index}_page_range",
                    value=page_label,
                ),
                Input(
                    type="hidden",
                    name=f"field_segment_{index}_primary",
                    value="true" if primary_default and not ignored_default else "",
                ),
                header,
                Div(
                    classification_controls,
                    abstention_note,
                    eligibility_row,
                    footer,
                    cls="vibe-segment-card-body",
                ),
                cls=(
                    "vibe-segment-row"
                    f"{' active' if active_default else ''}"
                    f"{' ignored' if ignored_default else ''}"
                ),
                data_document_segment_row="true",
                data_segment_id=segment.segment_id,
                data_file_id="" if file_id is None else str(file_id),
                data_page_start=str(segment.page_range[0] if segment.page_range else 1),
                data_page_range=page_label,
                data_segment_type=document_type_label,
                data_segment_role=document_role_label,
                data_auto_primary_candidate=(
                    "true"
                    if primary_file_selected_elsewhere
                    and segment.role == DocumentRole.PRIMARY_GOODS_INVOICE
                    and not segment.is_primary
                    else None
                ),
            )
        )

    return Div(
        Div(
            Div(t("batch.detected_documents"), cls="vibe-doc-evidence-section-title"),
            Span(
                _segment_count_label(len(segments)),
                cls="vibe-segment-count",
            ),
            cls="vibe-segment-header",
        ),
        Div(*rows, cls="vibe-segment-card-list", data_document_segment_list="true"),
        cls="vibe-doc-evidence-section vibe-segment-review",
    )


def _evidence_excerpt(text: str, max_len: int = 140) -> str:
    """Return compact evidence excerpt text."""

    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "..."


def _validation_evidence_summary(
    snippets: Sequence[str],
    *,
    max_items: int = 3,
) -> str:
    """Return a bounded reviewer-facing validation evidence summary."""

    cleaned = [
        _validation_clean_text(_evidence_excerpt(snippet, max_len=80))
        for snippet in snippets
        if snippet.strip()
    ]
    if not cleaned:
        return ""
    visible = cleaned[:max_items]
    if len(cleaned) > max_items:
        visible.append(f"+{len(cleaned) - max_items} more")
    return f"{t('batch.validation_evidence')}: {' | '.join(visible)}"


def _segment_quality_warning_row(warnings: list[str]) -> object | None:
    """Render compact, specific OCR quality warnings for a segment."""

    warning_items = _quality_warning_items(warnings)
    if not warning_items:
        return None
    return Div(
        *[
            Span(
                I(cls="bi bi-exclamation-triangle-fill", aria_hidden="true"),
                Span(warning),
                cls="vibe-segment-quality-warning",
            )
            for warning in warning_items
        ],
        cls="vibe-segment-quality-warnings",
    )


def _split_quality_warning_text(warning: str) -> list[str]:
    """Return separate page-level warning strings from provider/reviewer text."""

    normalized = " ".join(str(warning or "").replace("_", " ").split())
    if not normalized:
        return []
    normalized = re.sub(
        r"(?<!^)(?=Page\s+\d+\s*:)",
        "\n",
        normalized,
        flags=re.IGNORECASE,
    )
    chunks = re.split(r"\n|[;•]+", normalized)
    return [chunk.strip() for chunk in chunks if chunk.strip()]


def _quality_warning_items(warnings: list[str]) -> list[str]:
    """Return deduplicated reviewer-facing OCR quality warning labels."""

    items: list[str] = []
    seen: set[str] = set()
    for warning in warnings:
        for chunk in _split_quality_warning_text(warning):
            label = _quality_warning_display(chunk)
            key = label.casefold()
            if label and key not in seen:
                items.append(label)
                seen.add(key)
    return items


def _quality_warning_display(warning: str) -> str:
    """Return reviewer-facing OCR quality warning text."""

    cleaned = " ".join(str(warning or "").replace("_", " ").split())
    if not cleaned:
        return ""
    normalized = cleaned.casefold()
    prefix_match = re.match(r"^page\s+(?P<page>\d+)\s*:\s*(?P<body>.*)$", cleaned, flags=re.IGNORECASE)
    prefix = (
        t("ocr.page_warning_prefix").format(page=prefix_match.group("page")) + " "
        if prefix_match
        else ""
    )
    body = prefix_match.group("body") if prefix_match else cleaned
    body_normalized = body.casefold()
    if "low text density" in body_normalized:
        return f"{prefix}{t('ocr.quality_low_text_density')}".strip()
    if "low contrast" in body_normalized:
        return f"{prefix}{t('ocr.quality_low_contrast')}".strip()
    if "table fragmented" in body_normalized or "table alignment" in body_normalized:
        return f"{prefix}{t('ocr.quality_table_alignment')}".strip()
    if "deskew" in normalized or "skew detected" in normalized or "possible rotation" in normalized:
        return f"{prefix}{t('ocr.quality_skewed')}".strip()
    return cleaned[:1].upper() + cleaned[1:]


def _segment_scan_quality_label(warnings: list[str]) -> str:
    """Return reviewer-facing scan quality text without provider details."""

    if not warnings:
        return ""
    combined = " ".join(warnings).lower().replace("_", " ")
    if any(token in combined for token in ["ocr empty", "no text", "empty text"]):
        return t("batch.segment_scan_quality_empty")
    if any(
        token in combined
        for token in [
            "low text density",
            "low contrast",
            "garbage text",
            "table fragmented",
            "possible rotation",
            "skew detected",
        ]
    ):
        return t("batch.segment_scan_quality_low")
    return t("batch.segment_scan_quality_review")


def _segment_count_label(count: int) -> str:
    """Return localized segment count with basic singular/plural handling."""

    key = "batch.segment_count_one" if count == 1 else "batch.segment_count_many"
    return t(key).format(count=count)


def _candidate_field_key(index: int) -> str:
    """Return stable form key for a goods candidate confirmation."""

    return f"field_goods_candidate_{index}"


_TECHNICAL_TOKEN_RE = re.compile(
    r"\b(?:[A-HJ-NPR-Z0-9]{17}|[A-Z]{2,}[A-Z0-9-]{4,}|\d{6,}[A-Z0-9-]*)\b"
)


def _candidate_description_nodes(text: str) -> list[object]:
    """Return description fragments with technical identifiers styled as mono.

    Args:
        text: Candidate description text.

    Returns:
        FastHTML nodes with technical identifiers wrapped in monospace spans.
    """

    nodes: list[object] = []
    cursor = 0
    for match in _TECHNICAL_TOKEN_RE.finditer(text or ""):
        if match.start() > cursor:
            nodes.append(text[cursor : match.start()])
        nodes.append(Span(match.group(0), cls="vibe-doc-mono-token"))
        cursor = match.end()
    if cursor < len(text or ""):
        nodes.append((text or "")[cursor:])
    return nodes or [text]


_AMOUNT_TOKEN_RE = re.compile(r"-?\d[\d\s.,]*")


def _fact_text(fact: DeclarationFact | None) -> str:
    """Return reviewer-facing text for a declaration fact."""

    if fact is None or fact.value in (None, ""):
        return ""
    if isinstance(fact.value, dict):
        for key in (
            "parsed_date",
            "raw_date",
            "name",
            "party",
            "amount",
            "value",
            "country",
            "code",
        ):
            value = fact.value.get(key)
            if value not in (None, ""):
                return str(value)
        return ""
    if isinstance(fact.value, list):
        return "; ".join(str(value) for value in fact.value if value not in (None, ""))
    return str(fact.value)


def _fact_excerpt(fact: DeclarationFact | None) -> str:
    """Return compact source evidence for a declaration fact."""

    if fact is None or not fact.anchors:
        return ""
    return _evidence_excerpt(fact.anchors[0].excerpt)


def _normalize_amount_token(token: str) -> str:
    """Normalize a localized OCR amount token to decimal-compatible text."""

    compact = re.sub(r"\s+", "", token or "").strip(".,")
    if "," in compact and "." in compact:
        if compact.rfind(",") > compact.rfind("."):
            return compact.replace(".", "").replace(",", ".")
        return compact.replace(",", "")
    if "," in compact:
        fraction = compact.rsplit(",", 1)[-1]
        if len(fraction) == 2:
            return compact.replace(".", "").replace(",", ".")
        return compact.replace(",", "")
    if "." in compact:
        parts = compact.split(".")
        if len(parts) > 2 and all(len(part) == 3 for part in parts[1:]):
            return "".join(parts)
        if len(parts) == 2:
            before, after = parts
            if len(after) == 3 and 1 <= len(before.lstrip("+-")) <= 3:
                return before + after
    return compact


def _decimal_from_text(value: object) -> Decimal | None:
    """Return a Decimal parsed from OCR text or numeric values."""

    if value in (None, ""):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int | float):
        return Decimal(str(value))
    match = _AMOUNT_TOKEN_RE.search(str(value))
    if not match:
        return None
    try:
        return Decimal(_normalize_amount_token(match.group(0)))
    except InvalidOperation:
        return None


def _amounts_match(left: Decimal, right: Decimal) -> bool:
    """Return whether two amounts match at the displayed cent precision."""

    return abs(left - right) <= Decimal("0.005")


def _is_scaled_amount(small_amount: Decimal, large_amount: Decimal) -> bool:
    """Return whether an OCR numeric amount likely lost a thousands separator."""

    if small_amount == 0 or large_amount <= small_amount:
        return False
    for multiplier in (Decimal("100"), Decimal("1000"), Decimal("10000")):
        if _amounts_match(small_amount * multiplier, large_amount):
            return True
    return False


def _decimal_from_fact(
    fact: DeclarationFact | None,
    *,
    comparable_total: Decimal | None = None,
) -> Decimal | None:
    """Return a display amount from a declaration fact and its source anchors."""

    if fact is None:
        return None
    fact_text = " ".join(
        [
            _review_value_text(fact.value),
            *[_review_value_text(anchor.excerpt) for anchor in fact.anchors],
        ]
    )
    if _measurement_text_without_money(fact_text):
        return None
    value_amount = _decimal_from_text(fact.value)
    anchor_amounts = [
        amount
        for amount in (_decimal_from_text(anchor.excerpt) for anchor in fact.anchors)
        if amount is not None
    ]
    if comparable_total is not None:
        for amount in anchor_amounts:
            if _amounts_match(amount, comparable_total):
                return amount
        if value_amount is not None and _is_scaled_amount(value_amount, comparable_total):
            return comparable_total
    if value_amount is not None:
        for amount in anchor_amounts:
            if _is_scaled_amount(value_amount, amount):
                return amount
        return value_amount
    return anchor_amounts[0] if anchor_amounts else None


def _measurement_text_without_money(value: object) -> bool:
    """Return whether text looks like package/weight evidence, not money."""

    text = _review_value_text(value)
    if not text:
        return False
    return bool(_MEASUREMENT_UNIT_TEXT_RE.search(text)) and not bool(
        _MONEY_CURRENCY_TEXT_RE.search(text)
    )


def _money_text(amount: Decimal | None, currency: str = "") -> str:
    """Return a compact monospace-friendly amount label."""

    if amount is None:
        return ""
    rounded = amount.quantize(Decimal("0.01"))
    suffix = f" {currency}" if currency else ""
    return f"{rounded:,.2f}{suffix}"


_LINE_ITEM_EMPTY_MARK = "—"


def _line_item_cell_value(value: object) -> str:
    """Return display-safe text for dense OCR line-item cells."""

    if value is None:
        return ""
    text = str(value).strip()
    localized_missing = t("batch.not_detected").casefold()
    if text.casefold() in {"", "not detected", localized_missing}:
        return ""
    return text


def _candidate_value_text(candidate: GoodsLineCandidate) -> str:
    """Return the legacy combined amount/currency value field text."""

    amount = _decimal_from_text(candidate.value)
    if amount is None:
        return ""
    return _money_text(amount, _line_item_cell_value(candidate.currency))


def _candidate_token_fingerprint(candidate: GoodsLineCandidate) -> set[str]:
    """Return comparable content tokens for a goods candidate."""

    text = re.sub(r"[|,.;:/\\()\[\]{}_-]+", " ", candidate.description.casefold())
    return {
        token
        for token in re.findall(r"[a-z0-9]{3,}", text)
        if token not in {"cad", "eur", "usd", "amount", "total", "description"}
    }


def _display_goods_candidates(bundle: DocumentBundle) -> list[GoodsLineCandidate]:
    """Return goods candidates de-duplicated for human verification."""

    display_candidates: list[GoodsLineCandidate] = []
    fingerprints: list[tuple[Decimal | None, str, set[str]]] = []
    for candidate in bundle.goods_candidates:
        amount = _decimal_from_text(candidate.value)
        currency = candidate.currency
        tokens = _candidate_token_fingerprint(candidate)
        is_duplicate = False
        for seen_amount, seen_currency, seen_tokens in fingerprints:
            if amount != seen_amount or currency != seen_currency:
                continue
            if not tokens or not seen_tokens:
                continue
            overlap = len(tokens & seen_tokens) / max(len(tokens), len(seen_tokens))
            if overlap >= 0.5:
                is_duplicate = True
                break
        if is_duplicate:
            continue
        display_candidates.append(candidate)
        fingerprints.append((amount, currency, tokens))
    return display_candidates


def _invoice_currency(bundle: DocumentBundle) -> str:
    """Return the best transaction currency detected for the document."""

    currency = _fact_text(bundle.declaration_facts.currencies.transaction_currency)
    goods_currency = ""
    for candidate in bundle.goods_candidates:
        candidate_currency = _line_item_cell_value(candidate.currency).upper()
        if candidate_currency and not _measurement_text_without_money(candidate_currency):
            goods_currency = candidate_currency
            break
    if currency and not _measurement_text_without_money(currency):
        return currency
    if goods_currency:
        return goods_currency
    return ""


def _schema_field_label(spec: ReviewFieldSpec) -> str:
    """Return localized label for a schema field when available."""

    labels = {
        "invoice.invoice_number": t("batch.invoice_number"),
        "invoice.invoice_date": t("batch.invoice_date"),
        "party.seller": t("batch.seller"),
        "party.buyer": t("batch.buyer"),
        "party.exporter": t("batch.exporter"),
        "party.consignee": t("batch.consignee"),
        "currency.transaction_currency": t("batch.currency"),
        "currency.freight_currency": t("batch.currency"),
        "incoterm.code": t("batch.incoterm"),
        "incoterm.named_place": t("batch.incoterm_named_place"),
        "country.origin_country": t("batch.origin_country_label"),
        "country.dispatch_country": t("batch.dispatch_country"),
        "country.destination_country": t("batch.destination_country"),
        "invoice.goods_value": t("batch.goods_value"),
        "invoice.tax_amount": t("batch.tax_vat"),
        "invoice.discount_amount": t("batch.discount"),
        "invoice.total_amount": t("batch.invoice_total"),
        "valuation.freight_amount": t("batch.freight"),
        "valuation.insurance_amount": t("batch.insurance"),
        "origin.proof_type": t("batch.proof_label"),
        "origin.proof_subtype": t("batch.origin_evidence_subtype"),
        "origin.legal_function": t("batch.origin_legal_function"),
        "reference.invoice_number": t("batch.invoice_reference"),
        "reference.transport_reference": t("batch.transport_reference"),
        "transport.route_from": t("batch.route_from"),
        "transport.route_to": t("batch.route_to"),
        "transport.carrier": t("batch.carrier"),
        "transport.vessel_or_vehicle": t("batch.vessel_or_vehicle"),
        "transport.container_number": t("batch.container_number"),
        "package.package_count": t("batch.package_count"),
        "package.gross_weight": t("batch.gross_weight"),
        "package.net_weight": t("batch.net_weight"),
    }
    return labels.get(spec.key, spec.label)


def _schema_field_fact(bundle: DocumentBundle, key: str) -> DeclarationFact | None:
    """Return the declaration fact backing a schema field."""

    facts = bundle.declaration_facts
    match key:
        case "invoice.invoice_number":
            return facts.invoice.invoice_number
        case "invoice.invoice_date":
            return facts.invoice.invoice_date
        case "party.seller":
            return facts.parties.seller
        case "party.buyer":
            return facts.parties.buyer
        case "party.exporter":
            return facts.parties.exporter
        case "party.consignee":
            return facts.parties.consignee
        case "currency.transaction_currency":
            return facts.currencies.transaction_currency
        case "currency.freight_currency":
            return facts.currencies.freight_currency
        case "incoterm.code":
            return facts.incoterms.incoterm
        case "incoterm.named_place":
            return facts.incoterms.named_place
        case "country.origin_country":
            return facts.countries.origin_country
        case "country.dispatch_country":
            return facts.countries.dispatch_country
        case "country.destination_country":
            return facts.countries.destination_country
        case "invoice.goods_value":
            return facts.invoice.goods_value
        case "invoice.tax_amount":
            return facts.invoice.tax_amount
        case "invoice.total_amount":
            return facts.invoice.total_amount
        case "reference.invoice_number":
            return facts.reference_numbers.invoice_number
        case "reference.transport_reference":
            return facts.reference_numbers.transport_reference
        case "transport.container_number":
            return facts.transport.container_number
        case "transport.route_from":
            return facts.transport.route_from
        case "transport.route_to":
            return facts.transport.route_to
        case "transport.carrier":
            return facts.transport.carrier
        case "transport.vessel_or_vehicle":
            return facts.transport.vessel_or_vehicle
        case "package.package_count":
            return facts.packages.package_count
        case "package.gross_weight":
            return facts.packages.gross_weight
        case "package.net_weight":
            return facts.packages.net_weight
        case _:
            return None


def _review_value_is_prompt_noise(key: str, value: str) -> bool:
    """Return whether a field value is only OCR form-label or schema prompt noise."""

    text = " ".join(str(value or "").strip().split())
    if not text:
        return False
    lowered = text.casefold().strip(" :.-")
    if _looks_like_form_label(text):
        return True
    if lowered in {
        "name, address, country",
        "name, full address, country",
        "(name, address, country)",
        "(name, full address, country)",
    }:
        return True
    if key == "reference.transport_reference":
        words = re.findall(r"[a-zA-Z]+", text)
        has_reference_shape = bool(re.search(r"\d", text)) or bool(
            re.search(r"\b(?:bl|b/l|cmr|awb|mrn|t1)\b", lowered)
        )
        if len(words) > 5 and not has_reference_shape:
            return True
    return False


def _schema_field_value(bundle: DocumentBundle, key: str) -> tuple[str, str]:
    """Return display value and source excerpt for a schema field."""

    fact = _schema_field_fact(bundle, key)
    if fact is not None:
        value = _fact_text(fact)
        if _review_value_is_prompt_noise(key, value):
            return "", _fact_excerpt(fact)
        return value, _fact_excerpt(fact)
    alternative = next(
        (candidate for candidate in bundle.declaration_facts.alternatives if candidate.key == key),
        None,
    )
    if alternative is not None:
        value = _fact_text(alternative)
        if _review_value_is_prompt_noise(key, value):
            return "", _fact_excerpt(alternative)
        return value, _fact_excerpt(alternative)
    match key:
        case "valuation.freight_amount":
            if bundle.valuation_evidence.freight_amounts:
                fact = bundle.valuation_evidence.freight_amounts[0]
                excerpt = fact.provenance[0].excerpt if fact.provenance else ""
                return str(fact.value or ""), _evidence_excerpt(excerpt)
        case "valuation.insurance_amount":
            if bundle.valuation_evidence.insurance_amounts:
                fact = bundle.valuation_evidence.insurance_amounts[0]
                excerpt = fact.provenance[0].excerpt if fact.provenance else ""
                return str(fact.value or ""), _evidence_excerpt(excerpt)
        case "origin.proof_type":
            if bundle.origin_evidence.proof_type is not None:
                fact = bundle.origin_evidence.proof_type
                excerpt = fact.provenance[0].excerpt if fact.provenance else ""
                return str(fact.value or ""), _evidence_excerpt(excerpt)
    return "", ""


def _material_field_key(key: str) -> str:
    """Return a stable form-safe key for material field review controls."""

    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", key).strip("_").lower()
    return cleaned or "field"


_REVIEW_SELECT_CLASSES = (
    "bg-white border border-slate-300 text-slate-700 text-sm rounded-md "
    "focus:ring-2 focus:ring-blue-500 focus:border-blue-500 py-1.5 px-2 "
    "form-select vibe-doc-summary-select"
)


def _confidence_label(confidence: float | int | str | None) -> str:
    """Return compact percentage confidence copy from ratio or percent input."""

    if confidence is None:
        return "unknown"
    try:
        numeric = float(str(confidence).strip().rstrip("%"))
    except (TypeError, ValueError):
        return "unknown"
    if numeric > 1:
        numeric = numeric / 100
    return f"{round(max(0.0, min(numeric, 1.0)) * 100)}%"


def _is_low_confidence(confidence: float | int | str | None) -> bool:
    """Return whether a source confidence is below the review-attention threshold."""

    if confidence is None:
        return False
    try:
        numeric = float(str(confidence).strip().rstrip("%"))
    except (TypeError, ValueError):
        return False
    if numeric > 1:
        numeric = numeric / 100
    return numeric < 0.5


def _material_field_review_metadata(
    *,
    field_key: str,
    confidence: float | None,
    source_document: str = "",
    source_excerpt: str = "",
    page_number: int | None = None,
    table_id: str | None = None,
    material: bool = True,
) -> object | None:
    """Render confidence, provenance, and reviewer state for one material field."""

    if not material and confidence is None and not source_excerpt:
        return None
    safe_key = _material_field_key(field_key)
    confidence_text = _confidence_label(confidence)
    return Div(
        Div(
            Span(
                confidence_text,
                cls="vibe-material-field-chip confidence",
                aria_label=f"Source confidence {confidence_text}",
                title=f"Source confidence {confidence_text}",
            ),
            Details(
                Summary(
                    I(cls="bi bi-info-circle", aria_hidden="true"),
                    Span(t("batch.source_details"), cls="visually-hidden"),
                    cls="vibe-material-field-source-summary",
                    title=t("batch.source_details"),
                    aria_label=t("batch.source_details"),
                ),
                Div(_evidence_excerpt(source_excerpt), cls="vibe-material-field-source"),
                cls="vibe-material-field-source-detail",
                data_source_page="" if page_number is None else str(page_number),
                data_source_table=table_id or "",
            )
            if source_excerpt
            else None,
            cls="vibe-material-field-meta",
        ),
        Input(
            type="hidden",
            name=f"field_material_{safe_key}_state",
            value="",
            data_material_field_state_control="true",
        ),
        Input(
            type="hidden",
            name=f"field_material_{safe_key}_confidence",
            value=confidence_text,
        ),
        Input(
            type="hidden",
            name=f"field_material_{safe_key}_source_document",
            value=source_document,
        ),
        Input(
            type="hidden",
            name=f"field_material_{safe_key}_source_page",
            value="" if page_number is None else str(page_number),
        ),
        Input(
            type="hidden",
            name=f"field_material_{safe_key}_source_table",
            value=table_id or "",
        ),
        Input(
            type="hidden",
            name=f"field_material_{safe_key}_source_excerpt",
            value=source_excerpt,
        ),
        cls=(
            "flex items-center justify-between mt-1 vibe-material-field-review"
            + (" vibe-review-low-confidence" if _is_low_confidence(confidence) else "")
        ),
    )


def _schema_field_review_metadata(bundle: DocumentBundle, key: str) -> object | None:
    """Return review metadata for one schema field when source evidence exists."""

    verification = next(
        (
            result
            for batch in bundle.field_verifications
            for result in batch.results
            if result.field_key == key
        ),
        None,
    )
    fact = _schema_field_fact(bundle, key)
    if fact is None:
        fact = next(
            (candidate for candidate in bundle.declaration_facts.alternatives if candidate.key == key),
            None,
        )
    if fact is None and verification is None:
        return None
    anchor = fact.anchors[0] if fact is not None and fact.anchors else None
    verification_source = (
        verification.source_provenance[0]
        if verification is not None and verification.source_provenance
        else None
    )
    confidence_values = [fact.confidence] if fact is not None else []
    if anchor is not None:
        confidence_values.append(anchor.confidence)
    if verification is not None and verification.confidence:
        confidence_values.append(verification.confidence)
    confidence = min(confidence_values) if confidence_values else None
    source_excerpt = (
        anchor.excerpt
        if anchor is not None
        else verification_source.excerpt
        if verification_source is not None
        else ""
    )
    verification_excerpt = (
        str(verification.evidence_excerpt or "").strip()
        if verification is not None
        else ""
    )
    if verification_excerpt and verification_excerpt not in source_excerpt:
        source_excerpt = " · ".join(
            part for part in (source_excerpt, verification_excerpt) if part
        )
    return _material_field_review_metadata(
        field_key=key,
        confidence=confidence,
        source_document=(
            anchor.source_document
            if anchor is not None
            else verification.source_document
            if verification is not None
            else ""
        ),
        source_excerpt=source_excerpt,
        page_number=(
            anchor.page_number
            if anchor is not None
            else verification_source.page_number
            if verification_source is not None
            else verification.page_range[0]
            if verification is not None and verification.page_range
            else None
        ),
        table_id=(
            anchor.table_id
            if anchor is not None
            else verification_source.table_id
            if verification_source is not None
            else None
        ),
        material=(
            fact.material or fact.requires_confirmation
            if fact is not None
            else True
        ),
    )


def _candidate_review_metadata(index: int, candidate: GoodsLineCandidate) -> object | None:
    """Return review metadata for one goods line candidate."""

    provenance: EvidenceProvenance | None = (
        candidate.provenance[0] if candidate.provenance else None
    )
    return _material_field_review_metadata(
        field_key=f"goods_candidate_{index}",
        confidence=candidate.confidence
        if provenance is None
        else min(candidate.confidence, provenance.confidence),
        source_document=provenance.source_document if provenance is not None else "",
        source_excerpt=provenance.excerpt if provenance is not None else "",
        page_number=provenance.page_number if provenance is not None else None,
        table_id=provenance.table_id if provenance is not None else None,
        material=True,
    )


def _summary_field(
    label: str,
    name: str,
    value: str,
    *,
    placeholder: str = "",
    source: str = "",
    mono: bool = False,
    multiline: bool = False,
    review_metadata: object | None = None,
    field_key: str = "",
) -> object:
    """Render one compact editable document summary field."""

    field_control = (
        Textarea(
            value,
            name=name,
            rows=4,
            placeholder=placeholder or t("batch.not_detected"),
            cls="form-control vibe-doc-summary-input vibe-doc-summary-textarea",
            data_ocr_evidence=source,
            data_implicit_review_field="true" if review_metadata is not None else None,
            data_review_original=value if review_metadata is not None else None,
            data_review_field_key=field_key or None,
        )
        if multiline
        else Input(
            type="text",
            name=name,
            value=value,
            placeholder=placeholder or t("batch.not_detected"),
            cls=(
                "form-control vibe-doc-summary-input"
                + (" mono" if mono else "")
            ),
            data_ocr_evidence=source,
            data_implicit_review_field="true" if review_metadata is not None else None,
            data_review_original=value if review_metadata is not None else None,
            data_review_field_key=field_key or None,
        )
    )
    return Div(
        Label(label, cls="vibe-doc-summary-label"),
        field_control,
        review_metadata,
        cls="vibe-doc-summary-field",
    )


def _schema_summary_grid(
    bundle: DocumentBundle,
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
    *,
    include_document_classification: bool = True,
) -> object:
    """Render schema-aware editable high-level fields for the active document."""

    required_or_populated: list[object] = []
    if include_document_classification:
        required_or_populated.extend(
            [
                Div(
                    Span(t("batch.evidence_type"), cls="vibe-doc-summary-label"),
                    Select(
                        *_document_type_options(
                            document.document_type if document else DocumentType.UNKNOWN
                        ),
                        name="field_document_type",
                        cls="form-select vibe-doc-summary-select",
                    ),
                    cls="vibe-doc-summary-field",
                ),
                Div(
                    Span(t("batch.evidence_role"), cls="vibe-doc-summary-label"),
                    Select(
                        *_document_role_options(
                            document.role if document else DocumentRole.UNKNOWN
                        ),
                        name="field_document_role",
                        cls="form-select vibe-doc-summary-select",
                    ),
                    cls="vibe-doc-summary-field",
                ),
            ]
        )
    optional_missing: list[object] = []
    for spec in schema.fields:
        value, source = _schema_field_value(bundle, spec.key)
        verification = next(
            (
                result
                for batch in bundle.field_verifications
                for result in batch.results
                if result.field_key == spec.key
            ),
            None,
        )
        if not value and verification is not None and verification.deterministic_value:
            value = str(verification.deterministic_value)
            source = verification.evidence_excerpt or verification.source_document
        if spec.key == "currency.transaction_currency" and not value:
            value = _invoice_currency(bundle)
        review_metadata = (
            _schema_field_review_metadata(bundle, spec.key)
            if value or verification is not None
            else None
        )
        node = _summary_field(
            _schema_field_label(spec),
            spec.form_field,
            value,
            source=source,
            mono=spec.field_type.value
            in {"money", "currency", "incoterm", "number", "quantity"},
            multiline=spec.key in {"party.seller", "party.buyer"},
            review_metadata=review_metadata,
            field_key=spec.key,
        )
        if spec.required or value:
            required_or_populated.append(node)
        else:
            optional_missing.append(node)

    optional_drawer = Details(
        Summary(
            Span(
                _lucide_svg("plus", cls="vibe-doc-summary-optional-plus"),
                cls="vibe-doc-summary-optional-icon",
                aria_hidden="true",
            ),
            Span(
                t("batch.optional_fields_count").format(count=len(optional_missing))
                if optional_missing
                else t("batch.optional_fields_empty_title"),
                cls="vibe-doc-summary-optional-title",
            ),
            Span(
                I(cls="bi bi-info-circle", aria_hidden="true"),
                cls="vibe-doc-summary-optional-info",
                title=t("batch.optional_fields_hint"),
                aria_label=t("batch.optional_fields_hint"),
                role="img",
                tabindex="0",
            ),
            cls="vibe-doc-summary-optional-summary",
        ),
        Div(*optional_missing, cls="vibe-doc-summary-grid")
        if optional_missing
        else Div(
            t("batch.no_optional_fields_extracted"),
            cls="vibe-doc-summary-optional-empty",
        ),
        cls="vibe-doc-summary-optional-drawer",
    )
    return Div(
        Div(t("batch.invoice_summary"), cls="vibe-doc-evidence-section-title"),
        Div(*required_or_populated, cls="vibe-doc-summary-grid"),
        optional_drawer,
        cls="vibe-doc-summary-section",
    )


def _line_missing_information_label(raw: str) -> str:
    """Return localized reviewer copy for canonical missing-data markers."""

    text = " ".join(str(raw or "").strip().split())
    key = text.casefold().rstrip(".")
    mapping = {
        "commercial_invoice_value": t("batch.line_warning_commercial_invoice_value"),
        "commercial invoice value": t("batch.line_warning_commercial_invoice_value"),
        "commercial invoice value missing": t("batch.line_warning_commercial_invoice_value"),
        "commercial invoice value missing; product detected from transport/freight document": t(
            "batch.line_warning_supporting_goods_value"
        ),
        "review commercial invoice, quantity, and goods value before valuation": t(
            "batch.line_warning_review_invoice_goods_value"
        ),
        "origin_country": t("batch.line_warning_origin_country"),
        "origin country": t("batch.line_warning_origin_country"),
        "goods_value": t("batch.line_warning_goods_value"),
        "goods value": t("batch.line_warning_goods_value"),
        "quantity": t("batch.line_warning_quantity"),
    }
    if key in mapping:
        return mapping[key]
    label = text.replace("_", " ").strip()
    return label[0].upper() + label[1:] if label else t("batch.review_required")


def _line_warning_messages(candidate: GoodsLineCandidate) -> list[str]:
    """Return deduplicated row-level warning messages for one goods line."""

    warnings: list[str] = []
    seen: set[str] = set()
    for missing in candidate.missing_information:
        label = _line_missing_information_label(missing)
        if not label:
            continue
        key = label.casefold()
        if key not in seen:
            warnings.append(label)
            seen.add(key)
    if candidate.requires_confirmation:
        review_label = t("batch.review_required")
        if review_label.casefold() not in seen:
            warnings.append(review_label)
    return warnings


def _line_warning_node(candidate: GoodsLineCandidate) -> object:
    """Render a single tooltip-backed warning indicator for dense line rows."""

    messages = _line_warning_messages(candidate)
    if not messages:
        return Span("", cls="vibe-doc-line-warning-placeholder", aria_hidden="true")
    tooltip = "; ".join(messages)
    return Span(
        I(cls="bi bi-exclamation-triangle-fill", aria_hidden="true"),
        cls="vibe-doc-line-warning-icon",
        data_tooltip=tooltip,
        aria_label=tooltip,
        role="img",
        tabindex="0",
    )


def _line_item_grid_item(index: int, candidate: GoodsLineCandidate) -> object:
    """Render one editable invoice line with expandable OCR evidence."""

    candidate_key = _candidate_field_key(index)
    excerpt = (
        candidate.provenance[0].excerpt if candidate.provenance else candidate.description
    )
    description = _line_item_cell_value(candidate.description)
    quantity = _line_item_cell_value(candidate.quantity)
    unit = _line_item_cell_value(candidate.unit)
    origin_country = _line_item_cell_value(candidate.origin_country)
    value_label = _line_item_cell_value(_candidate_value_text(candidate))
    unit_price = _unit_price_from_candidate(candidate)
    package_count = _candidate_supporting_fact_value(candidate, "goods.package_count")
    package_type = _candidate_supporting_fact_value(candidate, "goods.package_form")
    review_metadata = _candidate_review_metadata(index, candidate)
    return Div(
        Div(
            Div(
                Div(
                    Span(str(index), cls="vibe-doc-evidence-index"),
                    Input(
                        type="text",
                        name=candidate_key,
                        value=description,
                        placeholder=_LINE_ITEM_EMPTY_MARK,
                        cls="form-control vibe-doc-line-input",
                        data_goods_candidate_input="description",
                        data_ocr_evidence=_evidence_excerpt(excerpt),
                        data_implicit_review_field="true" if review_metadata is not None else None,
                        data_review_original=description if review_metadata is not None else None,
                    ),
                    _line_warning_node(candidate),
                    Button(
                        I(cls="bi bi-card-text", aria_hidden="true"),
                        type="button",
                        cls="vibe-doc-source-toggle",
                        data_toggle_goods_source="true",
                        aria_expanded="false",
                        aria_label=t("batch.source_row"),
                        title=t("batch.source_row"),
                    ),
                    Button(
                        I(cls="bi bi-x-lg", aria_hidden="true"),
                        type="button",
                        cls="vibe-doc-remove-line-item",
                        data_remove_goods_candidate="true",
                        aria_label=t("batch.remove_line_item"),
                        title=t("batch.remove_line_item"),
                    ),
                    cls="vibe-doc-line-primary",
                ),
                Input(
                    type="text",
                    name=f"{candidate_key}_origin_country",
                    value=origin_country,
                    placeholder=_LINE_ITEM_EMPTY_MARK,
                    cls="form-control vibe-doc-line-input vibe-doc-line-subinput",
                    data_goods_candidate_input="origin",
                    data_ocr_evidence=_evidence_excerpt(excerpt),
                    data_implicit_review_field="true" if review_metadata is not None else None,
                    data_review_original=origin_country if review_metadata is not None else None,
                ),
                cls="vibe-doc-line-cell item description",
            ),
            Div(
                Input(
                    type="text",
                    name=f"{candidate_key}_quantity",
                    value=quantity,
                    placeholder=_LINE_ITEM_EMPTY_MARK,
                    cls="form-control vibe-doc-line-input mono",
                    data_goods_candidate_input="quantity",
                    data_implicit_review_field="true" if review_metadata is not None else None,
                    data_review_original=quantity if review_metadata is not None else None,
                ),
                Input(
                    type="text",
                    name=f"{candidate_key}_unit",
                    value=unit,
                    placeholder=_LINE_ITEM_EMPTY_MARK,
                    cls="form-control vibe-doc-line-input vibe-doc-line-subinput",
                    data_goods_candidate_input="unit",
                    data_implicit_review_field="true" if review_metadata is not None else None,
                    data_review_original=unit if review_metadata is not None else None,
                ),
                cls="vibe-doc-line-cell qty-unit",
            ),
            Div(
                Input(
                    type="text",
                    name=f"{candidate_key}_value",
                    value=value_label,
                    placeholder=_LINE_ITEM_EMPTY_MARK,
                    cls="form-control vibe-doc-line-input mono amount",
                    data_goods_candidate_input="value",
                    data_implicit_review_field="true" if review_metadata is not None else None,
                    data_review_original=value_label if review_metadata is not None else None,
                ),
                cls="vibe-doc-line-cell amount total",
            ),
            Input(
                type="hidden",
                name=f"{candidate_key}_decision",
                value="use",
                data_goods_candidate_decision="true",
            ),
            Input(
                type="hidden",
                name=f"{candidate_key}_unit_price",
                value=unit_price,
                data_goods_candidate_input="unit-price",
            ),
            Input(
                type="hidden",
                name=f"{candidate_key}_package_count",
                value=package_count,
                data_goods_candidate_input="package-count",
            ),
            Input(
                type="hidden",
                name=f"{candidate_key}_package_type",
                value=package_type,
                data_goods_candidate_input="package-type",
            ),
            review_metadata,
            cls="vibe-doc-line-grid-row",
            data_goods_candidate_row="true",
        ),
        Details(
            Summary(
                I(cls="bi bi-chevron-right"),
                Span(t("batch.source_row")),
                cls="vibe-doc-line-source-summary",
            ),
            Div(
                *_candidate_description_nodes(_evidence_excerpt(excerpt, 220)),
                cls="vibe-doc-line-source-text",
            ),
            cls="vibe-doc-line-source-detail",
            style="display:none;height:0;overflow:hidden;",
        ),
        cls="vibe-doc-line-grid-item",
        data_goods_candidate_item="true",
    )


def _line_items_grid(goods_rows: list[object], raw_text_has_content: bool) -> object:
    """Render the compact editable line-item grid."""

    empty_node = Div(
        t("batch.raw_text_unstructured") if raw_text_has_content else t("batch.no_goods_candidates"),
        cls=(
            "vibe-doc-evidence-empty vibe-doc-evidence-empty-actionable"
            if raw_text_has_content
            else "vibe-doc-evidence-empty"
        ),
    )
    return Div(
        Div(t("batch.line_items"), cls="vibe-doc-evidence-section-title"),
        Div(
            Div(
                Div(t("batch.line_item_header"), cls="vibe-doc-line-header-cell item"),
                Div(t("batch.qty_unit_header"), cls="vibe-doc-line-header-cell qty-unit"),
                Div(t("batch.total_header"), cls="vibe-doc-line-header-cell amount total"),
                cls="vibe-doc-line-grid-header",
            ),
            Div(
                *(goods_rows or [empty_node]),
                Div(
                    Button(
                        t("batch.add_line_item"),
                        type="button",
                        cls="vibe-doc-add-line-item",
                        data_add_goods_candidate="true",
                    ),
                    cls="vibe-doc-add-line-row",
                ),
                data_goods_candidate_list="true",
                cls="vibe-doc-line-grid-body",
            ),
            cls="vibe-doc-line-grid ag-theme-alpine",
        ),
        cls="vibe-doc-evidence-section",
    )


def _specific_value(bundle: DocumentBundle, key: str) -> str:
    """Return a schema value for document-specific summary panels."""

    value, _source = _schema_field_value(bundle, key)
    return value


def _render_review_field(view: ReviewFieldView) -> object:
    """Render a compact field/value block for document-specific panels."""

    display_value = view.value or t("batch.not_detected")
    classes = "vibe-doc-specific-field" + (" missing" if view.missing else "")
    return Div(
        Span(view.label, cls="vibe-doc-specific-label"),
        Span(display_value, cls="vibe-doc-specific-value"),
        Div(
            Span(_confidence_label(view.confidence), cls="vibe-material-field-chip confidence")
            if view.confidence is not None
            else None,
            cls="vibe-doc-specific-field-meta",
        )
        if view.confidence is not None
        else None,
        Details(
            Summary(
                I(cls="bi bi-card-text", aria_hidden="true"),
                Span(t("batch.source_details"), cls="visually-hidden"),
                cls="vibe-material-field-source-summary",
                title=t("batch.source_details"),
                aria_label=t("batch.source_details"),
            ),
            Div(_evidence_excerpt(view.source_excerpt), cls="vibe-material-field-source"),
            cls="vibe-material-field-source-detail",
            data_source_page="" if view.page_number is None else str(view.page_number),
            data_source_table=view.table_id or "",
        )
        if view.source_excerpt
        else None,
        cls=classes,
    )


def _specific_field(label: str, value: str, *, source: str = "") -> object:
    """Render one document-specific display field."""

    return _render_review_field(
        ReviewFieldView(
            label=label,
            value=value,
            missing=not bool(value),
            source_excerpt=source,
        )
    )


def _invoice_number_review_value(value: str, normalized_text: str) -> str:
    """Return invoice number or a visible candidate that requires reviewer confirmation."""

    if value:
        return value
    for line in normalized_text.splitlines():
        if not re.search(r"\binvoice\b|faktura|no\b|number", line, re.IGNORECASE):
            continue
        match = re.search(r"\b[A-Z]{2,}\d{8,}\b", line)
        if match:
            return f"Needs review: {match.group(0)}"
    match = re.search(r"\b[A-Z]{2,}\d{8,}\b", normalized_text)
    return f"Needs review: {match.group(0)}" if match else ""


def _candidate_description_needs_review(description: object) -> bool:
    """Return whether a detected line item is likely only a table/form header."""

    text = " ".join(str(description or "").replace("_", " ").split()).casefold()
    if not text:
        return True
    weak_values = {
        "goods",
        "of goods",
        "description of goods",
        "item no",
        "marks and numbers",
    }
    if text in weak_values:
        return True
    return bool(re.fullmatch(r"(?:\d+\)\s*)?(?:description\s+)?of goods", text))


def _candidate_needs_line_review(candidate: GoodsLineCandidate) -> bool:
    """Return whether a goods row should block balance acknowledgement."""

    has_amount = _decimal_from_text(candidate.value) is not None
    return (
        candidate.requires_confirmation
        or _candidate_description_needs_review(candidate.description)
        or not has_amount
    )


def _line_items_need_review(candidates: list[GoodsLineCandidate]) -> bool:
    """Return whether invoice line items need reviewer repair before totals can pass."""

    return not candidates or any(_candidate_needs_line_review(candidate) for candidate in candidates)


def _first_line_matching(text: str, pattern: str) -> str:
    """Return the first OCR line matching a case-insensitive pattern."""

    regex = re.compile(pattern, re.IGNORECASE)
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and regex.search(stripped):
            return stripped
    return ""


def _unit_price_from_candidate(candidate: GoodsLineCandidate) -> str:
    """Return a unit-price token visible in OCR provenance when present."""

    excerpts = [provenance.excerpt for provenance in candidate.provenance if provenance.excerpt]
    for excerpt in excerpts:
        match = re.search(
            r"\b[A-Z]{3}\s*\d[\d,]*(?:\.\d+)?\s*/\s*[A-Z]{1,5}\b",
            excerpt,
        )
        if match:
            return re.sub(r"\s*/\s*", "/", match.group(0))
    if candidate.unit_price is None:
        return ""
    price = format(Decimal(str(candidate.unit_price)), "f")
    currency = _line_item_cell_value(candidate.currency)
    unit = _line_item_cell_value(candidate.unit)
    return f"{currency} {price}/{unit}".strip(" /")


def _candidate_supporting_fact_value(
    candidate: GoodsLineCandidate,
    key: str,
) -> str:
    """Return a row-scoped supporting fact for reviewer confirmation."""

    fact = next((item for item in candidate.supporting_facts if item.key == key), None)
    return _line_item_cell_value(fact.value if fact is not None else None)


def _reference_from_text(text: str, pattern: str) -> str:
    """Return the first reference matching a compiled OCR pattern."""

    match = re.search(pattern, text, re.IGNORECASE)
    return match.group(0).strip() if match else ""


def _ocr_lines(text: str) -> list[str]:
    """Return non-empty OCR lines with compact whitespace."""

    return [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]


def _looks_like_form_label(value: str) -> bool:
    """Return whether OCR text is a form prompt rather than an extracted value."""

    text = re.sub(r"\s+", " ", value or "").strip(" :.-").casefold()
    if not text:
        return True
    if text.startswith("(") and text.endswith(")"):
        return True
    if text in {"of goods", "of the goods", "the goods"}:
        return True
    label_fragments = (
        "name, full address",
        "country of exportation",
        "country of destination",
        "customs endorsement",
        "place of delivery",
        "place and date of taking over",
        "carrier",
        "marks and numbers",
        "description of goods",
        "net weight",
        "gross weight",
    )
    return any(fragment in text for fragment in label_fragments)


def _value_after_label(
    text: str,
    label_pattern: str,
    *,
    max_lines: int = 2,
    stop_pattern: str = "",
) -> str:
    """Return nearby OCR value text after a visible form label."""

    label_re = re.compile(label_pattern, re.IGNORECASE)
    stop_re = re.compile(stop_pattern, re.IGNORECASE) if stop_pattern else None
    lines = _ocr_lines(text)
    for index, line in enumerate(lines):
        match = label_re.search(line)
        if not match:
            continue
        tail = line[match.end() :].strip(" :.-")
        if tail and not _looks_like_form_label(tail):
            return tail
        values: list[str] = []
        for candidate in lines[index + 1 : index + 1 + max_lines + 2]:
            if label_re.search(candidate):
                break
            if stop_re is not None and stop_re.search(candidate):
                break
            if _looks_like_form_label(candidate):
                continue
            values.append(candidate)
            if len(values) >= max_lines:
                break
        if values:
            return " ".join(values)
    return ""


def _form_value_or_fallback(value: str, fallback: str) -> str:
    """Return a schema value unless it is empty or label-like OCR noise."""

    if value and not _looks_like_form_label(value):
        return value
    return fallback


def _atr_certificate_number_from_text(text: str) -> str:
    """Return an A.TR certificate number from common OCR form layouts."""

    direct_pattern = r"\b(?:ATR|A\.TR|A\.T\.R)[-/]\d[\w/-]*\b"
    for line in _ocr_lines(text):
        direct = re.search(direct_pattern, line, re.IGNORECASE)
        if direct:
            return direct.group(0)
        match = re.search(
            r"\bA\.?\s*T\.?\s*R\.?\s*(?:NO|NUMBER|NR|N[Oº.]?)?\s*[:#-]?\s*"
            r"(?P<number>[A-Z]?\s*\d[\d\s/-]{2,})\b",
            line,
            re.IGNORECASE,
        )
        if match:
            return re.sub(r"\s+", " ", match.group("number")).strip()
    return ""


def _ocr_country_after_label(text: str, label: str) -> str:
    """Return a country value shown under a form country label."""

    return _value_after_label(
        text,
        label,
        max_lines=1,
        stop_pattern=(
            r"^(?:A\.?\s*T\.?\s*R|consignee|exporter|customs|"
            r"country\s+of\s+(?:exportation|destination))\b"
        ),
    )


def _format_weight_text(value: str) -> str:
    """Normalize compact OCR weight tokens for display."""

    match = re.search(
        r"(?P<amount>\d+(?:[.,]\d{3})*(?:[.,]\d{2,3})?)\s*(?P<unit>kg|kgs|mt|t)\b",
        value,
        re.IGNORECASE,
    )
    if not match:
        return value.strip()
    return f"{match.group('amount')} {match.group('unit').upper()}"


def _weight_after_label(text: str, label_pattern: str) -> str:
    """Return a normalized weight value after a net/gross label."""

    value = _value_after_label(
        text,
        label_pattern,
        max_lines=1,
        stop_pattern=r"^(?:net|gross)\s+weight\b",
    )
    if value:
        return _format_weight_text(value)
    for line in _ocr_lines(text):
        if re.search(label_pattern, line, re.IGNORECASE):
            match = re.search(
                r"\d+(?:[.,]\d{3})*(?:[.,]\d{2,3})?\s*(?:kg|kgs|mt|t)\b",
                line,
                re.IGNORECASE,
            )
            if match:
                return _format_weight_text(match.group(0))
    return ""


def _last_weight_from_text(text: str) -> str:
    """Return the last standalone OCR weight token."""

    matches = re.findall(
        r"\d+(?:[.,]\d{3})*(?:[.,]\d{2,3})?\s*(?:kg|kgs|mt|t)\b",
        text,
        flags=re.IGNORECASE,
    )
    return _format_weight_text(matches[-1]) if matches else ""


def _package_count_from_text(text: str) -> str:
    """Return compact package count evidence from OCR text."""

    matches = re.findall(
        r"\b\d+(?:[.,]\d+)?\s*(?:bags?|pallets?|packages?|boxes?|cartons?|colli|kolli)\b",
        text,
        flags=re.IGNORECASE,
    )
    if not matches:
        return ""
    normalized: list[str] = []
    for match in matches[:2]:
        value = re.sub(r"\s+", " ", match).strip().upper()
        if value not in normalized:
            normalized.append(value)
    return " / ".join(normalized)


def _invoice_reference_from_text(text: str) -> str:
    """Return a visible invoice-like reference from OCR text."""

    labelled = _value_after_label(
        text,
        r"\binvoice\s*(?:no\.?|number|#)?\b",
        max_lines=1,
        stop_pattern=r"^(?:date|net|gross|description|goods)\b",
    )
    match = re.search(r"\b[A-Z]{2,}\d{8,}\b", labelled or text)
    return match.group(0) if match else ""


def _product_rows_from_text(text: str) -> list[str]:
    """Return likely goods-description rows from OCR text."""

    rows: list[str] = []
    for line in _ocr_lines(text):
        lowered = line.casefold()
        if "description of goods" in lowered or lowered.startswith("total"):
            continue
        if not any(marker in lowered for marker in ("hostalen", "hdpe", "pipe")):
            continue
        cleaned = re.sub(
            r"\s+\d+(?:[.,]\d+)?\s*(?:mt|kg|kgs|t|tons?)\b.*$",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip(" :-")
        if cleaned and cleaned not in rows:
            rows.append(cleaned)
    return rows


def _commercial_invoice_specific_panel(
    bundle: DocumentBundle,
    document: DocumentRecord | None,
    normalized_text: str,
) -> object:
    """Render commercial-invoice-specific OCR review context."""

    currency = _invoice_currency(bundle)
    invoice_number = _invoice_number_review_value(
        _specific_value(bundle, "invoice.invoice_number"),
        normalized_text,
    )
    incoterm = " ".join(
        part
        for part in (
            _specific_value(bundle, "incoterm.code"),
            _specific_value(bundle, "incoterm.named_place"),
        )
        if part
    )
    line_rows = []
    display_candidates = _display_goods_candidates(bundle)
    line_items_blocked = _line_items_need_review(display_candidates)
    for index, candidate in enumerate(display_candidates, 1):
        quantity = " ".join(
            part
            for part in (
                _line_item_cell_value(candidate.quantity),
                _line_item_cell_value(candidate.unit),
            )
            if part
        )
        unit_price = _unit_price_from_candidate(candidate)
        line_rows.append(
            Div(
                Span(str(index), cls="vibe-doc-specific-line-index"),
                Span(candidate.description, cls="vibe-doc-specific-line-description"),
                Span(quantity or t("batch.not_detected"), cls="vibe-doc-specific-line-quantity"),
                Span("Unit price", cls="vibe-doc-specific-line-label"),
                Span(unit_price or t("batch.not_detected"), cls="vibe-doc-specific-line-unit-price"),
                Span(_candidate_value_text(candidate), cls="vibe-doc-specific-line-amount"),
                _line_warning_node(candidate),
                cls="vibe-doc-specific-line-row",
            )
        )

    is_primary = bool(
        document
        and bundle.primary_goods_document
        and document.filename == bundle.primary_goods_document
    )
    return Div(
        Div("Commercial invoice verification", cls="vibe-doc-specific-title"),
        Div(
            _specific_field("Invoice number", invoice_number),
            _specific_field("Invoice date", _specific_value(bundle, "invoice.invoice_date")),
            _specific_field("Seller", _specific_value(bundle, "party.seller")),
            _specific_field("Buyer", _specific_value(bundle, "party.buyer")),
            _specific_field("Incoterm", incoterm),
            cls="vibe-doc-specific-grid",
        ),
        Div(
            Label("Primary goods invoice", cls="vibe-doc-specific-label"),
            Select(
                Option("Supporting document", value="", selected=not is_primary),
                Option("Primary goods invoice", value="true", selected=is_primary),
                name="field_primary_goods_invoice",
                cls="form-select vibe-doc-summary-select",
            ),
            cls="vibe-doc-specific-field",
        ),
        Div(
            Div("Financial line-item table", cls="vibe-doc-specific-subtitle"),
            Div(
                Div(
                    Span("", cls="vibe-doc-specific-line-spacer", aria_hidden="true"),
                    Span("Description"),
                    Span("Quantity"),
                    Span("Unit price"),
                    Span("Amount"),
                    Span("", cls="vibe-doc-specific-line-spacer", aria_hidden="true"),
                    cls="vibe-doc-specific-line-header",
                ),
                *(line_rows or [Div(t("batch.no_goods_candidates"), cls="vibe-doc-evidence-empty")]),
                cls="vibe-doc-specific-line-table",
            ),
            cls="vibe-doc-specific-lines",
        ),
        Div(
            I(cls="bi bi-exclamation-triangle-fill", aria_hidden="true"),
            Span("Line items need review"),
            cls="vibe-doc-specific-warning error",
            data_line_items_blocked="true",
        )
        if line_items_blocked
        else None,
        Div(
            Span("Balance status", cls="vibe-doc-specific-label"),
            Span(
                "Line items need review before accepting totals."
                if line_items_blocked
                else "Review line total against invoice total below.",
                cls="vibe-doc-specific-value",
            ),
            cls="vibe-doc-specific-field",
        ),
        cls="vibe-doc-specific-panel commercial-invoice",
        data_document_panel="commercial_invoice",
        data_currency=currency,
    )


def _atr_specific_panel(bundle: DocumentBundle, normalized_text: str) -> object:
    """Render A.TR movement-certificate-specific review context."""

    stop_labels = (
        r"^(?:A\.?\s*T\.?\s*R|country\s+of\s+(?:exportation|destination)|"
        r"consignee|exporter|customs)\b"
    )
    certificate_number = _atr_certificate_number_from_text(normalized_text)
    exporter = _form_value_or_fallback(
        _specific_value(bundle, "party.exporter"),
        _value_after_label(normalized_text, r"\bexporter\b", max_lines=1, stop_pattern=stop_labels),
    )
    consignee = _form_value_or_fallback(
        _specific_value(bundle, "party.consignee"),
        _value_after_label(normalized_text, r"\bconsignee\b", max_lines=1, stop_pattern=stop_labels),
    )
    export_country = _form_value_or_fallback(
        _specific_value(bundle, "country.dispatch_country"),
        _ocr_country_after_label(normalized_text, r"\bcountry\s+of\s+exportation\b"),
    )
    destination_country = _form_value_or_fallback(
        _specific_value(bundle, "country.destination_country"),
        _ocr_country_after_label(normalized_text, r"\bcountry\s+of\s+destination\b"),
    )
    return Div(
        Div("A.TR movement certificate", cls="vibe-doc-specific-title"),
        Div(
            _specific_field("Movement certificate number", certificate_number),
            _specific_field("Exporter", exporter),
            _specific_field("Consignee", consignee),
            _specific_field("Export country", export_country),
            _specific_field("Destination country", destination_country),
            _specific_field("Customs endorsement", _first_line_matching(normalized_text, r"customs|stamp|endorsement") or "Stamp/signature area"),
            cls="vibe-doc-specific-grid",
        ),
        Div(
            "A.TR is movement/free-circulation evidence and is not itself country-of-origin proof.",
            cls="vibe-doc-specific-warning",
        ),
        cls="vibe-doc-specific-panel atr",
        data_document_panel="atr_movement_certificate",
    )


def _certificate_origin_specific_panel(bundle: DocumentBundle, normalized_text: str) -> object:
    """Render Certificate of Origin-specific review context."""

    chamber = _first_line_matching(normalized_text, r"chamber|authority|issued by")
    return Div(
        Div("Certificate of Origin", cls="vibe-doc-specific-title"),
        Div(
            _specific_field("Origin country", _specific_value(bundle, "country.origin_country")),
            _specific_field("Exporter", _specific_value(bundle, "party.exporter")),
            _specific_field("Consignee", _specific_value(bundle, "party.consignee")),
            _specific_field("Issuing chamber", chamber),
            _specific_field("Authority stamp", _first_line_matching(normalized_text, r"stamp|seal") or "Stamp/signature area"),
            cls="vibe-doc-specific-grid",
        ),
        Div(
            "Certificate of Origin is non-preferential origin evidence and does not prove preferential origin by itself.",
            cls="vibe-doc-specific-warning",
        ),
        cls="vibe-doc-specific-panel certificate-origin",
        data_document_panel="certificate_of_origin",
    )


def _transport_specific_panel(bundle: DocumentBundle, normalized_text: str = "") -> object:
    """Render transport-document-specific route and equipment context."""

    transport_reference = _form_value_or_fallback(
        _specific_value(bundle, "reference.transport_reference"),
        _reference_from_text(
            normalized_text,
            r"\b(?:MRN|transit\s+reference|movement\s+reference)\s*(?:no\.?|number|#|:)?\s*[A-Z0-9]{8,24}\b",
        ),
    )
    route_from = _form_value_or_fallback(
        _specific_value(bundle, "transport.route_from"),
        _value_after_label(
            normalized_text,
            r"\bplace\s+and\s+date\s+of\s+taking\s+over\b|"
            r"\bplace\s+of\s+taking\s+over\b|port\s+of\s+loading",
            max_lines=2,
            stop_pattern=r"^(?:\d+\s*)?(?:place|carrier|marks|gross|net|weight)\b",
        ),
    )
    route_to = _form_value_or_fallback(
        _specific_value(bundle, "transport.route_to"),
        _value_after_label(
            normalized_text,
            r"\bplace\s+of\s+delivery\b|port\s+of\s+discharge",
            max_lines=1,
            stop_pattern=r"^(?:\d+\s*)?(?:place|carrier|marks|gross|net|weight)\b",
        ),
    )
    carrier = _form_value_or_fallback(
        _specific_value(bundle, "transport.carrier"),
        _value_after_label(
            normalized_text,
            r"\bcarrier\b",
            max_lines=1,
            stop_pattern=r"^(?:\d+\s*)?(?:carrier|reservations|marks|gross|net|weight)\b",
        ),
    )
    vehicle = _form_value_or_fallback(
        _specific_value(bundle, "transport.vessel_or_vehicle"),
        _reference_from_text(normalized_text, r"\b\d{2}\s*[A-Z]{2,3}\s*\d{3,4}\b"),
    )
    container = _specific_value(bundle, "transport.container_number")
    package_count = _form_value_or_fallback(
        _specific_value(bundle, "package.package_count"),
        _package_count_from_text(normalized_text),
    )
    gross_weight = _form_value_or_fallback(
        _specific_value(bundle, "package.gross_weight"),
        _weight_after_label(normalized_text, r"\bgross\s+weight\b") or _last_weight_from_text(normalized_text),
    )
    net_weight = _form_value_or_fallback(
        _specific_value(bundle, "package.net_weight"),
        _weight_after_label(normalized_text, r"\bnet\s+weight\b"),
    )
    route = " -> ".join(
        part
        for part in (
            route_from,
            route_to,
        )
        if part
    )
    equipment = " / ".join(
        part
        for part in (
            vehicle,
            container,
        )
        if part
    )
    packages = " / ".join(
        part
        for part in (
            package_count,
            gross_weight,
            net_weight,
        )
        if part
    )
    goods_summary = _transport_goods_summary(bundle, normalized_text)
    customs_code = _customs_prior_code_from_text(normalized_text)
    return Div(
        Div("Transport route and equipment", cls="vibe-doc-specific-title"),
        Div(
            _specific_field("Transport reference", transport_reference),
            _specific_field("Route", route),
            _specific_field("Carrier", carrier),
            _specific_field("Vehicle / vessel / container", equipment),
            _specific_field("Packages / weights", packages),
            _specific_field("Supporting goods description", goods_summary),
            _specific_field(t("batch.document_hs_cn_code"), customs_code),
            cls="vibe-doc-specific-grid",
        ),
        cls="vibe-doc-specific-panel transport",
        data_document_panel="transport",
    )


def _transport_goods_summary(bundle: DocumentBundle, normalized_text: str) -> str:
    """Return a compact goods description for transport support documents."""

    for candidate in _display_goods_candidates(bundle):
        if not _candidate_description_needs_review(candidate.description):
            return candidate.description
    rows = _product_rows_from_text(normalized_text)
    return rows[0] if rows else ""


def _customs_prior_code_from_text(normalized_text: str) -> str:
    """Return a labelled customs-prior HS/CN/TARIC code from OCR text."""

    match = re.search(
        r"\b(?:HS|CN|TARIC|commodity\s+code|esya\s+kodu|eşya\s+kodu)\s*"
        r"(?:no\.?|code|#|:)?\s*(?P<code>\d(?:[\s.]?\d){5,9})\b",
        normalized_text,
        re.IGNORECASE,
    )
    if not match:
        return ""
    return re.sub(r"\D", "", match.group("code"))


def _packing_specific_panel(bundle: DocumentBundle, normalized_text: str = "") -> object:
    """Render packing-list-specific package and weight context."""

    fallback_rows = _product_rows_from_text(normalized_text)
    goods_rows = [
        Div(candidate.description, cls="vibe-doc-specific-packing-good")
        for candidate in _display_goods_candidates(bundle)
        if not _candidate_description_needs_review(candidate.description)
    ]
    goods_rows.extend(
        Div(row, cls="vibe-doc-specific-packing-good")
        for row in fallback_rows
        if row not in {candidate.description for candidate in _display_goods_candidates(bundle)}
    )
    package_count = _form_value_or_fallback(
        _specific_value(bundle, "package.package_count"),
        _package_count_from_text(normalized_text),
    )
    net_weight = _form_value_or_fallback(
        _specific_value(bundle, "package.net_weight"),
        _weight_after_label(normalized_text, r"\bnet\s+weight\b"),
    )
    gross_weight = _form_value_or_fallback(
        _specific_value(bundle, "package.gross_weight"),
        _weight_after_label(normalized_text, r"\bgross\s+weight\b") or _last_weight_from_text(normalized_text),
    )
    invoice_reference = _form_value_or_fallback(
        _specific_value(bundle, "reference.invoice_number"),
        _invoice_reference_from_text(normalized_text),
    )
    return Div(
        Div("Packing list verification", cls="vibe-doc-specific-title"),
        Div(
            _specific_field("Package count", package_count),
            _specific_field("Net weight", net_weight),
            _specific_field("Gross weight", gross_weight),
            _specific_field("Invoice reference", invoice_reference),
            cls="vibe-doc-specific-grid",
        ),
        Div(
            Div("Goods rows", cls="vibe-doc-specific-subtitle"),
            *(goods_rows or [Div(t("batch.no_goods_candidates"), cls="vibe-doc-evidence-empty")]),
            cls="vibe-doc-specific-goods",
        ),
        cls="vibe-doc-specific-panel packing",
        data_document_panel="packing_list",
    )


def _document_specific_panel(
    bundle: DocumentBundle,
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
    normalized_text: str,
) -> object | None:
    """Return a document-specific verification panel when available."""

    match schema.document_type:
        case DocumentType.COMMERCIAL_INVOICE:
            return _commercial_invoice_specific_panel(bundle, document, normalized_text)
        case DocumentType.ATR_MOVEMENT_CERTIFICATE:
            return _atr_specific_panel(bundle, normalized_text)
        case DocumentType.CERTIFICATE_OF_ORIGIN:
            return _certificate_origin_specific_panel(bundle, normalized_text)
        case (
            DocumentType.TRANSPORT_DOCUMENT
            | DocumentType.BILL_OF_LADING
            | DocumentType.CMR
            | DocumentType.AIR_WAYBILL
            | DocumentType.TRANSIT_DECLARATION
            | DocumentType.TRANSIT_ITEM_LIST
            | DocumentType.FREIGHT_INVOICE
        ):
            return _transport_specific_panel(bundle, normalized_text)
        case DocumentType.PACKING_LIST:
            return _packing_specific_panel(bundle, normalized_text)
        case _:
            return None


def _document_quality_warnings_section(document: DocumentRecord | None) -> object | None:
    """Render document-level OCR quality warnings when available."""

    warning_items = _quality_warning_items(document.quality_warnings) if document else []
    if not warning_items:
        return None
    return Div(
        Div("OCR quality warnings", cls="vibe-doc-evidence-section-title"),
        Div(
            *[
                Span(warning, cls="vibe-segment-quality-warning vibe-warning-chip")
                for warning in warning_items
            ],
            cls="vibe-segment-quality-warning-list",
        ),
        cls="vibe-doc-evidence-section vibe-doc-quality-warning-section",
    )


def _document_specific_hidden_panel(
    bundle: DocumentBundle,
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
    normalized_text: str,
) -> object | None:
    """Retain legacy document-family evidence without showing it by default."""

    panel = _document_specific_panel(bundle, document, schema, normalized_text)
    if panel is None:
        return None
    return Div(
        panel,
        cls="vibe-doc-specific-hidden",
        hidden=True,
        style="display:none;",
        aria_hidden="true",
    )


def _document_detail_sections(
    bundle: DocumentBundle,
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
    normalized_text: str,
    *,
    include_quality_warnings: bool = True,
    include_document_classification: bool = True,
) -> list[object]:
    """Render editable review sections for one active OCR document."""

    raw_text_has_content = bool(normalized_text.strip())
    display_candidates = _display_goods_candidates(bundle)
    goods_rows = [
        _line_item_grid_item(idx, candidate)
        for idx, candidate in enumerate(display_candidates, 1)
    ]
    line_item_document_types = {
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.FREIGHT_INVOICE,
        DocumentType.UNKNOWN,
    }
    show_line_items = bool(
        (
            schema.document_type == DocumentType.COMMERCIAL_INVOICE
            and (schema.line_item_columns or goods_rows)
        )
        or (schema.document_type in line_item_document_types and goods_rows)
    )
    show_totals = schema.document_type == DocumentType.COMMERCIAL_INVOICE

    freight_rows = []
    for fact in bundle.valuation_evidence.freight_amounts[:3]:
        excerpt = fact.provenance[0].excerpt if fact.provenance else ""
        freight_rows.append(
            Div(
                Div(str(fact.value), cls="vibe-doc-evidence-main"),
                Div(_evidence_excerpt(excerpt), cls="vibe-doc-evidence-excerpt"),
                cls="vibe-doc-evidence-row compact",
            )
        )

    origin_context = _origin_context_for_review_document(bundle, document)
    origin_rows = []
    if origin_context.get("claimed_origin_country"):
        origin_rows.append(
            Div(
                Div(
                    f"{t('batch.claimed_origin')}: {origin_context['claimed_origin_country']}",
                    cls="vibe-doc-evidence-main",
                ),
                cls="vibe-doc-evidence-row compact",
            )
        )
    if origin_context.get("country_of_dispatch"):
        origin_rows.append(
            Div(
                Div(
                    f"{t('batch.dispatch_country')}: {origin_context['country_of_dispatch']}",
                    cls="vibe-doc-evidence-main",
                ),
                cls="vibe-doc-evidence-row compact",
            )
        )
    certificates = origin_context.get("origin_certificates")
    if isinstance(certificates, list) and certificates:
        proof_labels = []
        for certificate in certificates:
            if isinstance(certificate, dict) and certificate.get("cert_type"):
                legal_function = str(certificate.get("legal_function") or "").strip()
                cert_type = str(certificate["cert_type"])
                proof_labels.append(
                    f"{cert_type} · {legal_function}" if legal_function else cert_type
                )
            elif certificate:
                proof_labels.append(str(certificate))
        if proof_labels:
            origin_rows.append(
                Div(
                    Div(
                        f"{t('batch.proof_label')}: " + "; ".join(proof_labels),
                        cls="vibe-doc-evidence-main",
                    ),
                    cls="vibe-doc-evidence-row compact",
                )
            )
    bom_components = origin_context.get("bom_components")
    if isinstance(bom_components, list) and bom_components:
        origin_rows.append(
            Div(
                Div(
                    t("batch.bom_detected").format(count=len(bom_components)),
                    cls="vibe-doc-evidence-main",
                ),
                cls="vibe-doc-evidence-row compact",
            )
        )
    direct_transport = origin_context.get("direct_transport_evidence")
    if isinstance(direct_transport, list) and direct_transport:
        origin_rows.append(
            Div(
                Div(t("batch.direct_transport_present"), cls="vibe-doc-evidence-main"),
                Div(_evidence_excerpt(str(direct_transport[0])), cls="vibe-doc-evidence-excerpt"),
                cls="vibe-doc-evidence-row compact",
            )
        )

    issue_rows = _document_review_issue_rows(bundle, document, schema)

    return [
        *_field_verification_state_controls(bundle),
        _document_specific_hidden_panel(bundle, document, schema, normalized_text),
        Div(*issue_rows, cls="vibe-doc-review-notes") if issue_rows else None,
        _schema_summary_grid(
            bundle,
            document,
            schema,
            include_document_classification=include_document_classification,
        ),
        _line_items_grid(goods_rows, raw_text_has_content) if show_line_items else None,
        _totals_reconciliation(bundle) if show_totals else None,
        Div(
            Div(t("batch.freight_evidence"), cls="vibe-doc-evidence-section-title"),
            *(freight_rows or [Div(t("batch.no_freight_values"), cls="vibe-doc-evidence-empty")]),
            cls="vibe-doc-evidence-section",
        ),
        Div(
            Div(t("batch.origin_evidence"), cls="vibe-doc-evidence-section-title"),
            *(origin_rows or [Div(t("batch.no_origin_evidence"), cls="vibe-doc-evidence-empty")]),
            cls="vibe-doc-evidence-section",
        ),
    ]


def _source_reference_matches_segment(
    source_document: str,
    page_numbers: Sequence[int],
    segment: DocumentPageSegment,
) -> bool:
    """Return whether one source reference belongs to the segment."""

    source = str(source_document or "").strip().casefold()
    segment_name = segment.filename.strip().casefold()
    parent_name = segment.parent_filename.strip().casefold()
    pages = {int(page) for page in page_numbers if int(page) > 0}
    segment_pages = set(segment.page_range)
    if source == segment_name:
        return not pages or not segment_pages or bool(pages & segment_pages)
    if source == parent_name:
        return not segment_pages or bool(pages & segment_pages)
    if "#pages=" in source:
        source_parent, _, page_label = source.partition("#pages=")
        source_pages: set[int] = set()
        for part in page_label.split(","):
            tokens = [int(token) for token in re.findall(r"\d+", part)]
            if len(tokens) >= 2 and "-" in part:
                source_pages.update(range(min(tokens[:2]), max(tokens[:2]) + 1))
            elif tokens:
                source_pages.add(tokens[0])
        return (
            source_parent == parent_name
            and (not segment_pages or bool(source_pages & segment_pages))
        )
    return False


def _provenance_matches_segment(
    provenance: Sequence[EvidenceProvenance | DeclarationSourceAnchor],
    segment: DocumentPageSegment,
) -> bool:
    """Return whether structured provenance points at the segment."""

    return any(
        _source_reference_matches_segment(
            anchor.source_document,
            [anchor.page_number] if anchor.page_number is not None else [],
            segment,
        )
        for anchor in provenance
    )


def _project_source_value(value: object, segment: DocumentPageSegment) -> object | None:
    """Project one typed evidence value onto a segment without re-extraction."""

    if isinstance(value, DeclarationFact):
        return value.model_copy(deep=True) if _provenance_matches_segment(value.anchors, segment) else None
    if isinstance(value, EvidenceFact):
        return value.model_copy(deep=True) if _provenance_matches_segment(value.provenance, segment) else None
    if isinstance(value, GoodsLineCandidate):
        return value.model_copy(deep=True) if _provenance_matches_segment(value.provenance, segment) else None
    if isinstance(value, list):
        projected_items = []
        for item in value:
            projected = _project_source_value(item, segment)
            if projected is not None:
                projected_items.append(projected)
        return projected_items
    if isinstance(value, dict):
        return {
            key: projected
            for key, item in value.items()
            if (projected := _project_source_value(item, segment)) is not None
        }
    if not isinstance(value, BaseModel):
        return value

    direct_provenance = getattr(value, "source_provenance", None)
    if not direct_provenance:
        direct_provenance = getattr(value, "provenance", None)
    if direct_provenance and not _provenance_matches_segment(direct_provenance, segment):
        return None

    updates: dict[str, object | None] = {}
    for field_name, field_info in type(value).model_fields.items():
        field_value = getattr(value, field_name)
        projected = _project_source_value(field_value, segment)
        if projected is None and field_value is not None and field_info.is_required():
            return None
        updates[field_name] = projected
    return value.model_copy(deep=True, update=updates)


def _document_matches_segment(
    document: DocumentRecord,
    segment: DocumentPageSegment,
) -> bool:
    """Return whether an authoritative document record represents the segment."""

    if document.segment_id and document.segment_id == segment.segment_id:
        return True
    if document.filename.strip().casefold() == segment.filename.strip().casefold():
        return True
    return (
        document.source_file_id == segment.source_file_id
        and bool(set(document.page_range) & set(segment.page_range))
    )


def _segment_document(
    bundle: DocumentBundle,
    segment: DocumentPageSegment,
) -> DocumentRecord:
    """Return the authoritative document record or a metadata-only fallback."""

    document = next(
        (item for item in bundle.documents if _document_matches_segment(item, segment)),
        None,
    )
    if document is not None:
        return document.model_copy(deep=True)
    return DocumentRecord(
        filename=segment.filename,
        document_type=segment.document_type,
        role=segment.role,
        confidence=segment.confidence,
        source_file_id=segment.source_file_id,
        parent_filename=segment.parent_filename,
        segment_id=segment.segment_id,
        page_range=list(segment.page_range),
        page_source_summary=segment.page_source_summary,
        quality_warnings=list(segment.quality_warnings),
        quality_score=segment.quality_score,
    )


def _verification_result_matches_segment(
    result: FieldVerificationResult,
    segment: DocumentPageSegment,
) -> bool:
    """Return whether a verifier result belongs to the segment."""

    if result.source_provenance:
        return _provenance_matches_segment(result.source_provenance, segment)
    return _source_reference_matches_segment(
        result.source_document,
        result.page_range,
        segment,
    )


def _project_authoritative_segment_bundle(
    bundle: DocumentBundle,
    segment: DocumentPageSegment,
    *,
    only_segment: bool = False,
    include_unscoped_terminal_verification: bool = True,
) -> DocumentBundle:
    """Return a read-only segment projection of the enriched verified bundle."""

    document = _segment_document(bundle, segment)
    projected = bundle.model_copy(
        deep=True,
        update={"documents": [document], "document_links": []},
    )
    projected.primary_goods_document = (
        segment.filename
        if segment.is_primary
        or bundle.primary_goods_document == segment.filename
        else None
    )
    projected.primary_goods_document_id = (
        document.document_id if projected.primary_goods_document else None
    )
    if only_segment:
        return projected

    for field_name in (
        "goods_candidates",
        "merged_goods_candidates",
        "valuation_evidence",
        "origin_evidence",
        "transport_evidence",
        "supporting_evidence_store",
        "prior_customs_outputs",
        "declaration_facts",
    ):
        source_value = getattr(bundle, field_name)
        projected_value = _project_source_value(source_value, segment)
        if projected_value is not None:
            setattr(projected, field_name, projected_value)

    projected.conflicts = [
        conflict.model_copy(deep=True)
        for conflict in bundle.conflicts
        if not conflict.provenance
        or _provenance_matches_segment(conflict.provenance, segment)
    ]
    projected.confirmation_requests = []
    for confirmation in bundle.confirmation_requests:
        projected_evidence = _project_source_value(confirmation.evidence, segment)
        if confirmation.evidence and not projected_evidence:
            continue
        projected.confirmation_requests.append(
            confirmation.model_copy(
                deep=True,
                update={"evidence": projected_evidence or []},
            )
        )

    projected.field_verifications = []
    terminal_messages: set[str] = set()
    for batch in bundle.field_verifications:
        batch_matches = (
            bool(batch.document_id and batch.document_id == document.document_id)
            or _source_reference_matches_segment(batch.filename, [], segment)
        )
        results = [
            result.model_copy(deep=True)
            for result in batch.results
            if _verification_result_matches_segment(result, segment)
            or (
                batch_matches
                and not result.source_document
                and not result.page_range
                and not result.source_provenance
            )
        ]
        if not results and not batch_matches:
            continue
        review_issues = [issue.model_copy(deep=True) for issue in batch.review_issues]
        if not include_unscoped_terminal_verification and not results:
            terminal_messages.update(
                issue.message
                for issue in review_issues
                if issue.field_key == MATERIAL_FIELD_VERIFICATION_ISSUE_KEY
            )
            review_issues = [
                issue
                for issue in review_issues
                if issue.field_key != MATERIAL_FIELD_VERIFICATION_ISSUE_KEY
            ]
        if not results and not review_issues:
            continue
        projected.field_verifications.append(
            batch.model_copy(
                deep=True,
                update={"results": results, "review_issues": review_issues},
            )
        )
    if terminal_messages:
        projected.missing_information = [
            item
            for item in projected.missing_information
            if item not in terminal_messages
        ]
        projected.confirmation_requests = [
            confirmation
            for confirmation in projected.confirmation_requests
            if confirmation.field_key != MATERIAL_FIELD_VERIFICATION_ISSUE_KEY
        ]
    return projected


def _authoritative_bundle_hash(bundle: DocumentBundle) -> str:
    """Return a content fingerprint for the one bundle rendered by the UI."""

    payload = bundle.model_dump_json(exclude_none=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _origin_context_for_review_document(
    bundle: DocumentBundle,
    document: DocumentRecord | None,
) -> dict[str, object]:
    """Return origin context scoped to the active review document."""

    source_documents = _review_document_source_names(document)
    if not source_documents:
        return bundle.origin_supporting_context()
    return bundle.origin_supporting_context_for_documents(source_documents)


def _document_review_issue_rows(
    bundle: DocumentBundle,
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
) -> list[object]:
    """Return issue rows relevant to the active OCR review document."""

    rows: list[object] = []
    for batch in bundle.field_verifications:
        has_terminal_issue = any(
            issue.field_key == MATERIAL_FIELD_VERIFICATION_ISSUE_KEY
            for issue in batch.review_issues
        )
        review_results = (
            [
                FieldVerificationResult(
                    field_key=MATERIAL_FIELD_VERIFICATION_ISSUE_KEY,
                    verdict=FieldVerificationVerdict.NOT_CHECKED,
                    needs_human_review=True,
                    source_document=batch.filename,
                )
            ]
            if has_terminal_issue
            else [
                result
                for result in batch.results
                if result.verdict is not FieldVerificationVerdict.CONFIRMED
            ]
        )
        for result in review_results:
            source = result.source_provenance[0] if result.source_provenance else None
            source_excerpt = result.evidence_excerpt or (
                source.excerpt if source is not None else ""
            )
            rows.append(
                Div(
                    I(cls="bi bi-info-circle me-1", aria_hidden="true"),
                    Div(
                        Div(
                            localize_review_issue("field_verification").consequence,
                            cls="vibe-doc-review-note-copy",
                        ),
                        Div(
                            _evidence_excerpt(source_excerpt),
                            cls="vibe-doc-evidence-excerpt",
                        )
                        if source_excerpt
                        else None,
                    ),
                    cls="vibe-doc-review-note",
                    data_field_verification="true",
                    data_verification_field_key=result.field_key,
                    data_verification_verdict=result.verdict.value,
                )
            )
    for confirmation in bundle.confirmation_requests:
        if str(confirmation.confirmation_id or "").startswith("field-verification-"):
            continue
        if confirmation.field_key == MATERIAL_FIELD_VERIFICATION_ISSUE_KEY:
            continue
        if not _document_confirmation_relevant(confirmation, document, schema):
            continue
        rows.append(
            Div(
                I(cls="bi bi-info-circle me-1", aria_hidden="true"),
                confirmation.question,
                cls="vibe-doc-review-note",
            )
        )
    return rows


def _field_verification_generated_messages(bundle: DocumentBundle) -> set[str]:
    """Return raw verifier prose already represented by localized field metadata."""

    return {
        str(confirmation.question or "").strip()
        for confirmation in bundle.confirmation_requests
        if str(confirmation.confirmation_id or "").startswith("field-verification-")
        and str(confirmation.question or "").strip()
    }


def _reviewable_missing_information(bundle: DocumentBundle) -> list[str]:
    """Return non-verifier missing-information values safe for form submission."""

    verifier_messages = _field_verification_generated_messages(bundle)
    return [
        str(item)
        for item in bundle.missing_information
        if str(item or "").strip() not in verifier_messages
    ]


def _field_verification_state_control(result: FieldVerificationResult) -> object:
    """Retain one verifier result as implicit, auditable review state."""

    blocking = result.verdict is not FieldVerificationVerdict.CONFIRMED
    safe_key = _material_field_key(result.field_key)
    state_control_name = f"field_verification_{safe_key}_state"
    return Input(
        type="hidden",
        name=state_control_name,
        value="" if blocking else "verified",
        data_verification_state_control="true",
        data_verification_blocking=str(blocking).lower(),
        data_verification_field_key=result.field_key,
        data_verification_verdict=result.verdict.value,
    )


def _field_verification_state_controls(bundle: DocumentBundle) -> list[object]:
    """Return hidden verifier controls without duplicating editable field content."""

    controls: list[object] = []
    seen_names: set[str] = set()
    for batch in bundle.field_verifications:
        has_terminal_issue = any(
            issue.field_key == MATERIAL_FIELD_VERIFICATION_ISSUE_KEY
            for issue in batch.review_issues
        )
        results = (
            [
                FieldVerificationResult(
                    field_key=MATERIAL_FIELD_VERIFICATION_ISSUE_KEY,
                    verdict=FieldVerificationVerdict.NOT_CHECKED,
                    needs_human_review=True,
                    source_document=batch.filename,
                )
            ]
            if has_terminal_issue
            else list(batch.results)
        )
        for result in results:
            safe_key = _material_field_key(result.field_key)
            control_name = f"field_verification_{safe_key}_state"
            if control_name in seen_names:
                continue
            seen_names.add(control_name)
            controls.append(_field_verification_state_control(result))
    return controls


def _document_missing_information_relevant(
    missing: object,
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
) -> bool:
    """Return whether a missing-information marker applies to the document."""

    key = str(missing or "").strip().casefold().replace("-", "_").replace(" ", "_")
    if key in {"commercial_invoice_value", "goods_value", "invoice_value"}:
        return _document_can_carry_invoice_value(document, schema)
    return not _document_suppresses_support_exclusion_notes(document, schema)


def _document_confirmation_relevant(
    confirmation: ConfirmationRequest,
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
) -> bool:
    """Return whether a confirmation request belongs in this document panel."""

    confirmation_id = str(getattr(confirmation, "confirmation_id", "") or "")
    if confirmation_id == "confirm_goods_from_supporting_document":
        return _document_is_transport_support(document, schema)
    return not _document_suppresses_support_exclusion_notes(document, schema)


def _document_can_carry_invoice_value(
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
) -> bool:
    """Return whether invoice-value warnings are relevant for this panel."""

    if document is not None and document.role == DocumentRole.PRIMARY_GOODS_INVOICE:
        return True
    return schema.document_type in {
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.FREIGHT_INVOICE,
    }


def _document_is_transport_support(
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
) -> bool:
    """Return whether goods-confirmation warnings fit this document type."""

    if document is not None and document.role == DocumentRole.IGNORE:
        return False
    return schema.document_type in {
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.BILL_OF_LADING,
        DocumentType.CMR,
        DocumentType.AIR_WAYBILL,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
    }


def _document_suppresses_support_exclusion_notes(
    document: DocumentRecord | None,
    schema: DocumentReviewSchema,
) -> bool:
    """Return whether generic bundle exceptions are noise for this panel."""

    if document is not None and document.role == DocumentRole.IGNORE:
        return True
    return schema.document_type in {
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.SERVICE_INVOICE,
        DocumentType.PAYMENT_ORDER,
    }


def _review_document_source_names(document: DocumentRecord | None) -> set[str]:
    """Return source-document names that identify the active review document."""

    if document is None:
        return set()
    names = {
        value
        for value in (
            document.filename,
            document.parent_filename,
        )
        if value
    }
    return names


def SegmentDetailPanels(
    *,
    ocr_text: str,
    filename: str,
    file_id: int | None,
    evidence_bundle: DocumentBundle,
    triage_result: DocumentTriageResult | None,
    page_results: list[OcrPageResult] | None = None,
) -> object | None:
    """Render authoritative per-segment fields switched by the active segment."""

    segments = _detected_document_segments(
        ocr_text=ocr_text,
        filename=filename,
        file_id=file_id,
        triage_result=triage_result,
        page_results=page_results,
    )
    if not segments:
        return None

    panels = []
    active_segment_id = next(
        (segment.segment_id for segment in segments if 1 in segment.page_range),
        segments[0].segment_id,
    )
    only_segment = len(segments) == 1
    for segment in segments:
        active_default = segment.segment_id == active_segment_id
        segment_bundle = _project_authoritative_segment_bundle(
            evidence_bundle,
            segment,
            only_segment=only_segment,
            include_unscoped_terminal_verification=active_default,
        )
        document = segment_bundle.documents[0] if segment_bundle.documents else None
        schema = get_review_schema(segment.document_type)
        page_label = _page_range_text(segment.page_range)
        inactive_attrs = (
            {}
            if active_default
            else {"hidden": True, "disabled": True, "style": "display:none;"}
        )
        panels.append(
            Fieldset(
                *_document_detail_sections(
                    segment_bundle,
                    document,
                    schema,
                    segment.text,
                    include_quality_warnings=False,
                    include_document_classification=False,
                ),
                cls=(
                    "vibe-segment-detail-panel"
                    f"{' active' if active_default else ''}"
                ),
                data_segment_detail_panel="true",
                data_segment_id=segment.segment_id,
                data_page_range=page_label,
                **inactive_attrs,
            )
        )

    return Div(*panels, cls="vibe-segment-detail-panels")


def _totals_value_class(value: str) -> str:
    """Return typography class for a totals reconciliation value."""

    if value.strip().casefold() == t("batch.not_detected").casefold():
        return "vibe-doc-totals-value missing"
    return "vibe-doc-totals-value"


def _totals_reconciliation(bundle: DocumentBundle) -> object:
    """Render invoice totals and deterministic line-sum reconciliation."""

    currency = _invoice_currency(bundle)
    display_candidates = _display_goods_candidates(bundle)
    line_items_blocked = _line_items_need_review(display_candidates)
    line_total = sum(
        (
            _decimal_from_text(candidate.value) or Decimal("0")
            for candidate in display_candidates
        ),
        Decimal("0"),
    )
    invoice_total = _decimal_from_fact(
        bundle.declaration_facts.invoice.total_amount,
        comparable_total=line_total,
    )
    goods_value = _decimal_from_fact(
        bundle.declaration_facts.invoice.goods_value,
        comparable_total=line_total,
    )
    freight_total = (
        sum(
            (
                _decimal_from_text(fact.value) or Decimal("0")
                for fact in bundle.valuation_evidence.freight_amounts
            ),
            Decimal("0"),
        )
        if bundle.valuation_evidence.freight_amounts
        else None
    )
    tax_total = _decimal_from_text(_schema_field_value(bundle, "invoice.tax_amount")[0])
    discount_total = _decimal_from_text(
        _schema_field_value(bundle, "invoice.discount_amount")[0]
    )
    insurance_total = (
        sum(
            (
                _decimal_from_text(fact.value) or Decimal("0")
                for fact in bundle.valuation_evidence.insurance_amounts
            ),
            Decimal("0"),
        )
        if bundle.valuation_evidence.insurance_amounts
        else None
    )
    if goods_value is not None:
        difference = goods_value - line_total
    elif invoice_total is not None:
        has_adjustments = any(
            value is not None
            for value in (tax_total, freight_total, insurance_total, discount_total)
        )
        expected_total = line_total
        if has_adjustments:
            expected_total = (
                line_total
                + (tax_total or Decimal("0"))
                + (freight_total or Decimal("0"))
                + (insurance_total or Decimal("0"))
                - (discount_total or Decimal("0"))
            )
        difference = invoice_total - expected_total
    else:
        difference = None
    matches = difference is not None and difference.quantize(Decimal("0.01")) == Decimal("0.00")
    status_cls = (
        "success"
        if matches and not line_items_blocked
        else ("error" if difference is not None or line_items_blocked else "warning")
    )
    status_label = (
        t("batch.math_matches")
        if matches and not line_items_blocked
        else t("batch.math_difference") if difference is not None else t("batch.total_not_detected")
    )
    if line_items_blocked:
        status_label = "Line items need review"
    can_acknowledge_difference = difference is not None and not matches and not line_items_blocked
    rows = [
        ("line_total", t("batch.line_total"), _money_text(line_total, currency)),
        ("subtotal", t("batch.subtotal"), _money_text(goods_value, currency) if goods_value is not None else t("batch.not_detected")),
        ("freight", t("batch.freight"), _money_text(freight_total, currency) if freight_total is not None else t("batch.not_detected")),
        ("insurance", t("batch.insurance"), _money_text(insurance_total, currency) if insurance_total is not None else t("batch.not_detected")),
        ("tax", t("batch.tax_vat"), _money_text(tax_total, currency) if tax_total is not None else t("batch.not_detected")),
        ("discount", t("batch.discount"), _money_text(discount_total, currency) if discount_total is not None else t("batch.not_detected")),
        ("invoice_total", t("batch.invoice_total"), _money_text(invoice_total, currency) if invoice_total is not None else t("batch.not_detected")),
        ("difference", t("batch.difference"), _money_text(difference, currency) if difference is not None else t("batch.not_detected")),
    ]
    return Div(
        Input(
            type="hidden",
            name="field_totals_difference_acknowledged",
            value="",
            data_totals_ack_input="true",
        ),
        Div(
            Div(t("batch.totals_reconciliation"), cls="vibe-doc-evidence-section-title"),
            Span(
                status_label,
                cls=f"vibe-doc-totals-badge {status_cls}",
                data_totals_status="true",
            )
            if status_cls != "warning"
            else None,
            cls="vibe-doc-totals-header",
        ),
        Div(
            *[
                Div(
                    Span(label, cls="vibe-doc-totals-label"),
                    Span(value, cls=_totals_value_class(value), data_totals_value=key),
                    cls="vibe-doc-totals-row",
                    data_totals_row=key,
                )
                for key, label, value in rows
            ],
            cls="vibe-doc-totals-list",
        ),
        Button(
            t("batch.acknowledge_difference"),
            type="button",
            cls="vibe-doc-totals-ack-btn",
            data_ack_label=t("batch.difference_acknowledged"),
            onclick="window.acknowledgeBatchTotalsDifference && window.acknowledgeBatchTotalsDifference(this)",
            style="" if can_acknowledge_difference else "display:none;",
        ),
        cls=f"vibe-doc-totals-reconciliation {status_cls}",
        data_line_items_blocked=str(line_items_blocked).lower(),
        data_currency=currency,
        data_goods_value="" if goods_value is None else str(goods_value),
        data_invoice_total="" if invoice_total is None else str(invoice_total),
        data_freight_total="" if freight_total is None else str(freight_total),
        data_insurance_total="" if insurance_total is None else str(insurance_total),
        data_tax_total="" if tax_total is None else str(tax_total),
        data_discount_total="" if discount_total is None else str(discount_total),
        data_label_matches=t("batch.math_matches"),
        data_label_difference=t("batch.math_difference"),
        data_label_total_missing=t("batch.total_not_detected"),
        data_label_not_detected=t("batch.not_detected"),
    )


def VerifyContextStrip(
    *,
    active_file: dict[str, object],
    file_index: int,
    total_files: int,
    ocr_text: str,
    oob: bool = False,
) -> object:
    """Render compact persistent verification context across view modes."""

    anomaly_count = len(_ocr_review_flags(ocr_text))
    role_badge_cls = (
        "primary"
        if active_file.get("is_primary")
        else "supporting"
    )
    role_text = (
        t("status.primary")
        if active_file.get("is_primary")
        else t("status.supporting")
    )
    health_cls = "warning" if anomaly_count else "ready"
    health_text = (
        t("ocr.context_anomalies").format(count=anomaly_count)
        if anomaly_count
        else t("ocr.context_ready")
    )
    return Div(
        Div(
            Div(
                Div(t("ocr.context_label"), cls="vibe-verify-context-label"),
                Div(
                    Span(
                        t("ocr.context_counter").format(
                            current=file_index,
                            total=total_files,
                        ),
                        cls="vibe-verify-context-doc-count",
                    ),
                    Span(active_file["filename"], cls="vibe-verify-context-filename"),
                    Span(role_text, cls=f"vibe-verify-context-badge {role_badge_cls}"),
                    cls="d-flex align-items-center gap-2 flex-wrap",
                ),
                cls="d-flex flex-column gap-1",
            ),
            Div(
                Span(health_text, cls=f"vibe-verify-context-health {health_cls}"),
                Span(
                    t("ocr.context_scope").format(count=total_files),
                    cls="vibe-verify-context-note",
                ),
                cls="d-flex align-items-center gap-2 flex-wrap justify-content-end",
            ),
            cls="vibe-verify-context-strip-inner",
        ),
        id="verify-context-strip",
        hx_swap_oob="outerHTML:#verify-context-strip" if oob else None,
        cls="vibe-verify-context-strip",
    )


def _evidence_review_status(bundle: DocumentBundle) -> tuple[str, str, str]:
    """Return status label, Bootstrap-ish class, and icon for evidence review."""

    if bundle.conflicts:
        return t("batch.evidence_status_conflicts"), "danger", "bi-exclamation-octagon-fill"
    if any(
        result.verdict is not FieldVerificationVerdict.CONFIRMED
        for batch in bundle.field_verifications
        for result in batch.results
    ):
        return t("batch.evidence_status_review_required"), "warning", "bi-exclamation-triangle-fill"
    if bundle.confirmation_requests or bundle.missing_information:
        return t("batch.evidence_status_review_required"), "warning", "bi-exclamation-triangle-fill"
    if bundle.goods_candidates:
        return t("batch.evidence_status_ready"), "success", "bi-check-circle-fill"
    if bundle.valuation_evidence.freight_amounts or bundle.declaration_facts.all_facts():
        return t("batch.evidence_status_ready"), "success", "bi-check-circle-fill"
    return t("batch.evidence_status_no_goods"), "secondary", "bi-info-circle-fill"


_OCR_VALIDATION_NOISE_MARKERS = (
    "mistral_ocr",
    "ocr.quality",
    "ocr.routing",
    "ocr_quality",
    "ocr_routing",
    "low contrast",
    "low text density",
    "scanned, mixed, or manual ocr",
)


def _validation_clean_text(text: str) -> str:
    """Return reviewer-facing validation text without raw document paths."""

    cleaned = re.sub(r"#pages?=\d+(?:-\d+)?", "", str(text or ""), flags=re.IGNORECASE)
    cleaned = re.sub(r"\bdocument\.primary_goods_document\b", "", cleaned)
    cleaned = re.sub(r"\bocr\.(?:quality|routing)\b", "", cleaned)
    cleaned = re.sub(r"\s+\|\s+\|", " | ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip(" |")


def _validation_issue_is_ocr_noise(issue: DocumentValidationIssue) -> bool:
    """Return whether a validation issue duplicates Step 2 OCR review work."""

    haystack = " ".join(
        [
            issue.issue_id,
            issue.field_key,
            issue.message,
            issue.document,
            issue.suggested_action,
            *issue.evidence_snippets,
        ]
    ).casefold()
    return any(marker in haystack for marker in _OCR_VALIDATION_NOISE_MARKERS)


def _validation_display_status(
    issues: Sequence[DocumentValidationIssue],
) -> tuple[DocumentValidationStatus, str, str]:
    """Return the status token, localized label, and badge class for visible issues."""

    if not issues:
        return DocumentValidationStatus.PASS, t("batch.validation_status_pass"), "pass"
    if any(issue.severity == DocumentValidationSeverity.BLOCKING for issue in issues):
        return DocumentValidationStatus.BLOCKED, t("batch.validation_status_blocked"), "blocked"
    return (
        DocumentValidationStatus.REVIEW_REQUIRED,
        t("batch.validation_status_review"),
        "review",
    )


def _validation_severity_label(issue: DocumentValidationIssue) -> str:
    """Return localized validation issue severity text."""

    if issue.severity == DocumentValidationSeverity.BLOCKING:
        return t("batch.validation_severity_blocking")
    if issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED:
        return t("batch.validation_severity_review_required")
    return t("batch.validation_severity_info")


def _validation_message_text(issue: DocumentValidationIssue) -> str:
    """Return localized consequence selected only from the stable issue code."""

    return localize_review_issue(issue.issue_id).consequence


def _validation_action_text(issue: DocumentValidationIssue) -> str:
    """Return localized action selected only from the stable issue code."""

    return localize_review_issue(issue.issue_id).action


def _validation_meta_parts(issue: DocumentValidationIssue) -> list[str]:
    """Return localized document, field/row, and source-page context."""

    parts = [
        f"{t_strict('batch.review_issue_document_label')}: "
        f"{review_issue_document_label(_validation_clean_text(issue.document))}",
        f"{t_strict('batch.review_issue_field_label')}: "
        f"{review_issue_field_label(issue.field_key)}",
    ]
    page_label = _page_range_text(issue.page_range)
    if page_label:
        parts.append(
            f"{t_strict('batch.review_issue_pages_label')}: {page_label}"
        )
    return parts


def _review_issue_audit_details(issue_id: str, error_class: str = "") -> object:
    """Render safe technical issue identity away from primary guidance."""

    issue_code = stable_packet_review_issue_code(issue_id)
    return Details(
        Summary(t_strict("batch.review_issue_audit_details")),
        Div(
            f"{t_strict('batch.review_issue_code_label')}: {issue_code}",
            cls="vibe-validation-meta",
        ),
        Div(
            f"{t_strict('batch.review_issue_error_class_label')}: "
            f"{error_class or review_issue_error_class(issue_id)}",
            cls="vibe-validation-meta",
        ),
        cls="vibe-validation-audit",
    )


def ValidationSummaryPanel(
    validation_report: DocumentValidationReport | None,
) -> object | None:
    """Render compact validation status and issues in the OCR review panel."""

    if validation_report is None:
        return None

    visible_issues = [
        issue
        for issue in validation_report.issues
        if not _validation_issue_is_ocr_noise(issue)
    ]
    if not visible_issues:
        return None
    _status, status_label, status_class = _validation_display_status(visible_issues)

    issue_rows = []
    for issue in visible_issues[:8]:
        severity_class = (
            "blocking"
            if issue.severity == DocumentValidationSeverity.BLOCKING
            else "review"
            if issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED
            else "info"
        )
        page_label = _page_range_text(issue.page_range)
        field_key = str(issue.field_key or "").strip()
        validation_attrs = {
            "data_validation_document": _validation_clean_text(issue.document),
            "data_validation_page": page_label,
        }
        if issue.issue_id == "missing_primary_goods_invoice" and field_key:
            validation_attrs["data_validation_field"] = field_key
        meta_parts = _validation_meta_parts(issue)
        suggested_action = _validation_action_text(issue)
        evidence_summary = _validation_evidence_summary(issue.evidence_snippets)
        issue_rows.append(
            Div(
                Span(
                    _validation_severity_label(issue),
                    cls=f"vibe-validation-severity {severity_class}",
                ),
                Div(
                    Div(
                        f"{t_strict('batch.review_issue_consequence_label')}: "
                        f"{_validation_message_text(issue)}",
                        cls="vibe-validation-message",
                    ),
                    Div(
                        " | ".join(part for part in meta_parts if part),
                        cls="vibe-validation-meta",
                    )
                    if any(meta_parts)
                    else None,
                    Div(
                        evidence_summary,
                        cls="vibe-validation-evidence",
                    )
                    if evidence_summary
                    else None,
                    Div(
                        f"{t_strict('batch.review_issue_action_label')}: "
                        f"{suggested_action}",
                        cls="vibe-validation-action",
                    )
                    if suggested_action
                    else None,
                    _review_issue_audit_details(issue.issue_id),
                    cls="vibe-validation-copy",
                ),
                cls="vibe-validation-issue",
                **validation_attrs,
            )
        )

    if len(visible_issues) > len(issue_rows):
        issue_rows.append(
            Div(
                t("batch.validation_more_issues").format(
                    count=len(visible_issues) - len(issue_rows)
                ),
                cls="vibe-validation-more",
            )
        )

    return Div(
        Div(
            Div(t("batch.validation_title"), cls="vibe-doc-evidence-section-title"),
            Span(status_label, cls=f"vibe-validation-badge {status_class}"),
            cls="vibe-validation-header",
        ),
        *(issue_rows or [Div(t("batch.validation_no_issues"), cls="vibe-doc-evidence-empty")]),
        cls="vibe-doc-evidence-section vibe-validation-summary",
    )


def _packet_review_status_badge_class(status_token: str) -> str:
    """Return the existing validation badge class for a packet status."""

    if status_token == PacketReviewStatus.READY.value:
        return "pass"
    if status_token == PacketReviewStatus.BLOCKED.value:
        return "blocked"
    return "review"


def _packet_review_section_label(section: object) -> str:
    """Return reviewer-facing section copy from a packet section token."""

    token = _status_token(section)
    if get_lang() == "bg" and token in _PACKET_SECTION_LABELS_BG:
        return _PACKET_SECTION_LABELS_BG[token]
    label = _humanize_snake_case_display(token)
    return label[:1].upper() + label[1:] if label else ""


def _packet_review_display_section(
    *,
    issue_id: str,
    field_key: str,
    section: PacketReviewIssueSection,
) -> PacketReviewIssueSection:
    """Keep proposed goods confirmations out of the missing-information bucket."""

    if (
        issue_id.strip().casefold().startswith("confirmation_required:")
        and _packet_queue_field_leaf(field_key) == "description"
    ):
        return PacketReviewIssueSection.INVOICE_FACTS
    return section


def _packet_review_severity_class(issue: PacketReviewIssueCard) -> str:
    """Return the existing validation severity class for a packet issue."""

    if issue.severity == DocumentValidationSeverity.BLOCKING:
        return "blocking"
    if issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED:
        return "review"
    return "info"


_RESULT_REVIEW_OCR_NOISE_MARKERS = (
    "ocr.quality",
    "ocr.routing",
    "low text density",
    "low contrast",
    "mistral_ocr",
)

_PACKET_SECTION_LABELS_BG = {
    PacketReviewIssueSection.PRIMARY_INVOICE.value: "Основна фактура",
    PacketReviewIssueSection.INVOICE_FACTS.value: "Данни по фактура",
    PacketReviewIssueSection.PARTIES.value: "Страни / Лица",
    PacketReviewIssueSection.MISSING_INFORMATION.value: "Липсваща информация",
    PacketReviewIssueSection.TOTALS.value: "Суми и тотали",
    PacketReviewIssueSection.ORIGIN.value: "Произход",
    PacketReviewIssueSection.VALUATION.value: "Стойност",
    PacketReviewIssueSection.TRANSPORT.value: "Транспорт",
    PacketReviewIssueSection.PACKING.value: "Опаковка",
    PacketReviewIssueSection.CERTIFICATES.value: "Сертификати",
    PacketReviewIssueSection.OTHER.value: "Други",
}

_PACKET_SECTION_ITEM_KEYWORDS = {
    PacketReviewIssueSection.PRIMARY_INVOICE.value: (
        "primary invoice",
        "commercial invoice",
        "main invoice",
    ),
    PacketReviewIssueSection.INVOICE_FACTS.value: (
        "invoice",
        "invoice number",
        "invoice date",
        "currency",
        "fact",
    ),
    PacketReviewIssueSection.PARTIES.value: (
        "party",
        "parties",
        "seller",
        "buyer",
        "consignee",
        "exporter",
        "importer",
        "manufacturer",
        "страни",
        "лица",
    ),
    PacketReviewIssueSection.MISSING_INFORMATION.value: (
        "missing",
        "required",
        "incomplete",
        "липс",
        "изиск",
    ),
    PacketReviewIssueSection.TOTALS.value: (
        "total",
        "amount",
        "value",
        "valuation",
        "duty",
        "tax",
        "discount",
        "customs value",
        "invoice value",
        "сума",
        "стойност",
        "мито",
    ),
    PacketReviewIssueSection.ORIGIN.value: (
        "origin",
        "country",
        "preference",
        "произход",
    ),
    PacketReviewIssueSection.VALUATION.value: (
        "valuation",
        "incoterm",
        "customs value",
        "freight",
        "insurance",
        "стойност",
    ),
    PacketReviewIssueSection.TRANSPORT.value: (
        "transport",
        "freight",
        "container",
        "shipment",
        "carrier",
        "транспорт",
    ),
    PacketReviewIssueSection.PACKING.value: (
        "package",
        "packing",
        "gross",
        "net weight",
        "опаков",
    ),
    PacketReviewIssueSection.CERTIFICATES.value: (
        "certificate",
        "proof",
        "origin evidence",
        "atr",
        "a.tr",
        "eur.1",
        "eur1",
        "rex",
        "сертификат",
    ),
}

_PACKET_REVIEW_FIELD_LABELS_BG = {
    "document.checklist": "Документ в пакета",
    "document.triage": "Тип документ",
    "invoice.invoice_number": "Номер на фактура",
    "invoice.invoice_date": "Дата на фактура",
    "invoice.goods_value": "Стойност на стоките",
    "invoice.tax_amount": "ДДС / Данъци",
    "invoice.discount_amount": "Отстъпка",
    "invoice.total_amount": "Обща сума по фактура",
    "goods.description": "Описание на стоката",
    "goods.line_value": "Стойност на ред",
    "goods.line.value": "Стойност на ред",
    "party.buyer": "Купувач",
    "party.seller": "Продавач",
    "party.exporter": "Износител",
    "party.consignee": "Получател",
    "party.shipper": "Изпращач",
    "currency.transaction_currency": "Валута",
    "currency.freight_currency": "Валута",
    "incoterm.code": "Incoterm",
    "incoterm.named_place": "Място по Incoterm",
    "country.origin_country": "Държава на произход",
    "country.destination_country": "Държава на местоназначение",
    "country.dispatch_country": "Държава на изпращане",
    "country.manufacturer_country": "Държава на производство",
    "origin.claimed_origin": "Деклариран произход",
    "origin.proof_type": "Доказателство за произход",
    "certificate.goods_rows": "Стоки, обхванати от сертификата",
    "reference.invoice_number": "Референция към фактура",
    "reference.transport_reference": "Транспортна референция",
    "transport.container_number": "Контейнер",
    "package.gross_weight": "Бруто тегло",
    "package.net_weight": "Нетно тегло",
    "package.package_count": "Брой опаковки",
    "valuation.freight_amount": "Транспортни разходи",
    "valuation.insurance_amount": "Застраховка",
    "valuation.customs_value": "Митническа стойност",
}

_PACKET_REVIEW_FIELD_LABELS_EN = {
    "document.checklist": "Packet document",
    "document.triage": "Document type",
    "invoice.invoice_number": "Invoice number",
    "invoice.invoice_date": "Invoice date",
    "invoice.goods_value": "Goods value",
    "invoice.tax_amount": "VAT / taxes",
    "invoice.discount_amount": "Discount",
    "invoice.total_amount": "Invoice total",
    "goods.description": "Goods description",
    "goods.line_value": "Line value",
    "goods.line.value": "Line value",
    "party.buyer": "Buyer",
    "party.seller": "Seller",
    "party.exporter": "Exporter",
    "party.consignee": "Consignee",
    "party.shipper": "Shipper",
    "currency.transaction_currency": "Currency",
    "currency.freight_currency": "Currency",
    "incoterm.code": "Incoterm",
    "incoterm.named_place": "Incoterm named place",
    "country.origin_country": "Country of origin",
    "country.destination_country": "Destination country",
    "country.dispatch_country": "Dispatch country",
    "country.manufacturer_country": "Manufacturing country",
    "origin.claimed_origin": "Claimed origin",
    "origin.proof_type": "Origin proof",
    "certificate.goods_rows": "Goods covered by certificate",
    "reference.invoice_number": "Invoice reference",
    "reference.transport_reference": "Transport reference",
    "transport.container_number": "Container",
    "package.gross_weight": "Gross weight",
    "package.net_weight": "Net weight",
    "package.package_count": "Package count",
    "valuation.freight_amount": "Freight amount",
    "valuation.insurance_amount": "Insurance amount",
    "valuation.customs_value": "Customs value",
}

_PACKET_QUEUE_RESOLVED_STATUSES = {
    "accepted",
    "corrected",
    "rejected",
    "ignored",
    "resolved",
}


def _packet_review_issue_is_ocr_noise(issue: PacketReviewIssueCard) -> bool:
    """Return whether a packet issue is redundant OCR noise for Step 3."""

    if issue.section == PacketReviewIssueSection.OCR_QUALITY:
        return True
    values = [
        issue.issue_id,
        issue.field_key,
        _status_token(issue.section),
        issue.message,
        issue.document,
        issue.suggested_action,
        *issue.evidence_snippets,
    ]
    raw_haystack = " ".join(str(value or "") for value in values).casefold()
    normalized_haystack = raw_haystack.replace("_", " ")
    return any(
        marker in raw_haystack
        or marker.replace("_", " ") in normalized_haystack
        for marker in _RESULT_REVIEW_OCR_NOISE_MARKERS
    )


def _packet_review_queue_item_is_ocr_noise(item: PacketReviewQueueItem) -> bool:
    """Return whether a queue item duplicates the OCR quality review step."""

    values: list[object] = [
        item.issue_id,
        item.source_type,
        item.severity,
        _status_token(item.section),
        item.title,
        item.message,
        item.suggested_action,
        *item.affected_documents,
        *item.field_keys,
        *item.evidence_snippets,
    ]
    for reference in item.source_references:
        values.extend(
            [
                reference.document,
                reference.field_key,
                reference.line_id,
            ]
        )
    raw_haystack = " ".join(str(value or "") for value in values).casefold()
    normalized_haystack = raw_haystack.replace("_", " ")
    return any(
        marker in raw_haystack
        or marker.replace("_", " ") in normalized_haystack
        for marker in _RESULT_REVIEW_OCR_NOISE_MARKERS
    )


def _packet_review_issue_cards(summary: PacketReviewSummary) -> list[PacketReviewIssueCard]:
    """Return deduplicated issue cards from modern or legacy packet summaries."""

    cards = list(summary.issues)
    if not cards:
        for section in summary.issue_sections:
            cards.extend(section.issues)
    cards = [
        card.model_copy(
            update={
                "section": _packet_review_display_section(
                    issue_id=card.issue_id,
                    field_key=card.field_key,
                    section=card.section,
                )
            }
        )
        for card in cards
    ]
    seen: set[tuple[str, str, str, str, tuple[int, ...]]] = set()
    deduped: list[PacketReviewIssueCard] = []
    for card in cards:
        key = packet_review_issue_identity(card)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(card)
    return deduped


def _packet_review_sections_from_cards(
    issue_cards: list[PacketReviewIssueCard],
) -> list[PacketReviewIssueSectionSummary]:
    """Group visible packet issue cards into section summaries."""

    grouped: dict[PacketReviewIssueSection, list[PacketReviewIssueCard]] = {
        section: [] for section in PacketReviewIssueSection
    }
    for issue in issue_cards:
        grouped[issue.section].append(issue)
    return [
        PacketReviewIssueSectionSummary(
            section=section,
            issue_count=len(section_issues),
            issues=section_issues,
        )
        for section in PacketReviewIssueSection
        if section != PacketReviewIssueSection.OCR_QUALITY
        if (section_issues := grouped[section])
    ]


def _result_review_packet_summary(
    summary: PacketReviewSummary | None,
    *,
    resolved_issue_ids: set[str] | None = None,
) -> PacketReviewSummary | None:
    """Return Step 3 issues after OCR noise and resolved actions are pruned."""

    if summary is None:
        return None
    resolved_ids = resolved_issue_ids or set()
    visible_issues = [
        issue
        for issue in _packet_review_issue_cards(summary)
        if not _packet_review_issue_is_ocr_noise(issue)
        and issue.issue_id not in resolved_ids
    ]
    blocking_count = sum(
        issue.severity == DocumentValidationSeverity.BLOCKING
        for issue in visible_issues
    )
    review_count = sum(
        issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED
        for issue in visible_issues
    )
    if blocking_count:
        status = PacketReviewStatus.BLOCKED
        validation_status = DocumentValidationStatus.BLOCKED
    elif review_count or visible_issues:
        status = PacketReviewStatus.NEEDS_REVIEW
        validation_status = DocumentValidationStatus.REVIEW_REQUIRED
    else:
        status = PacketReviewStatus.READY
        validation_status = DocumentValidationStatus.PASS
    return summary.model_copy(
        update={
            "status": status,
            "validation_status": validation_status,
            "can_process": blocking_count == 0,
            "issue_count": len(visible_issues),
            "blocking_issue_count": blocking_count,
            "review_issue_count": review_count,
            "issues": visible_issues,
            "issue_sections": _packet_review_sections_from_cards(visible_issues),
        }
    )


def _effective_packet_review_queue(job: BatchJob) -> ReviewQueue | None:
    """Return the current queue with validation rebuild state applied."""

    return (
        rebuild_review_queue_after_validation(
            job.document_validation_report,
            job.packet_review_queue,
        )
        if job.document_validation_report is not None
        else job.packet_review_queue
    )


def result_review_packet_summary(job: BatchJob) -> PacketReviewSummary | None:
    """Return the reviewer-visible summary for the job's current queue state."""

    queue = _effective_packet_review_queue(job)
    resolved_issue_ids = (
        {
            item.issue_id
            for item in queue.items
            if _status_token(item.status) in _PACKET_QUEUE_RESOLVED_STATUSES
        }
        if queue is not None
        else set()
    )
    return _result_review_packet_summary(
        job.packet_review_summary,
        resolved_issue_ids=resolved_issue_ids,
    )


def _packet_review_issue_card(issue: PacketReviewIssueCard) -> object:
    """Render one packet review issue without exposing raw document text."""

    page_label = _page_range_text(issue.page_range)
    guidance = localize_review_issue(issue.issue_id)
    meta_parts = [
        f"{t_strict('batch.review_issue_document_label')}: "
        f"{review_issue_document_label(issue.document)}",
        f"{t_strict('batch.review_issue_field_label')}: "
        f"{review_issue_field_label(issue.field_key)}",
        f"{t_strict('batch.review_issue_pages_label')}: {page_label}"
        if page_label
        else "",
    ]
    return Div(
        Span(
            _validation_severity_label(
                DocumentValidationIssue(
                    issue_id=issue.issue_id,
                    severity=issue.severity,
                    message="",
                )
            ),
            cls=f"vibe-validation-severity {_packet_review_severity_class(issue)}",
        ),
        Div(
            Div(
                f"{t_strict('batch.review_issue_consequence_label')}: "
                f"{guidance.consequence}",
                cls="vibe-validation-message",
            ),
            Div(
                " | ".join(part for part in meta_parts if part),
                cls="vibe-validation-meta",
            )
            if any(meta_parts)
            else None,
            Div(
                f"{t_strict('batch.review_issue_action_label')}: {guidance.action}",
                cls="vibe-validation-meta",
            ),
            _review_issue_audit_details(
                issue.issue_id,
                review_issue_error_class(issue.issue_id),
            ),
            cls="vibe-validation-copy",
        ),
        cls="vibe-validation-issue",
        data_packet_issue_id=issue.issue_id,
        data_packet_issue_document=issue.document,
        data_packet_issue_pages=page_label,
    )


def _packet_review_sections(
    summary: PacketReviewSummary,
) -> list[PacketReviewIssueSectionSummary]:
    """Return grouped packet issue sections, falling back for legacy payloads."""

    if summary.issue_sections:
        return list(summary.issue_sections)
    if not summary.issues:
        return []
    return [
        PacketReviewIssueSectionSummary(
            section=PacketReviewIssueSection.OTHER,
            issue_count=len(summary.issues),
            issues=list(summary.issues),
        )
    ]


def _packet_review_section_panel(
    section: PacketReviewIssueSectionSummary,
) -> object:
    """Render one packet review section filter pill."""

    section_token = _status_token(section.section)
    return Button(
        Span(
            _packet_review_section_label(section.section),
            cls="vibe-packet-review-section-name",
        ),
        Span(str(section.issue_count), cls="vibe-packet-review-section-count"),
        type="button",
        cls=(
            "vibe-packet-review-pill flex items-center gap-2 px-3 py-1.5 "
            "rounded-full border border-slate-200 bg-white text-sm font-medium "
            "text-slate-700 hover:bg-slate-50 transition-colors"
        ),
        data_packet_filter_section=section_token,
        aria_pressed="false",
        onclick=f"window.toggleBatchPacketIssueFilter && window.toggleBatchPacketIssueFilter({json.dumps(section_token)}, this)",
    )


def _packet_review_filter_script() -> object:
    """Return the packet-summary pill filtering script for the review grid."""

    script = """
(function() {
    if (window.__batchPacketIssueFilterScriptBound) return;
    window.__batchPacketIssueFilterScriptBound = true;
    const packetQueueValueUpdatedMessage = __PACKET_QUEUE_VALUE_UPDATED__;
    const packetQueueResolvedLabel = __PACKET_QUEUE_RESOLVED_LABEL__;

    function setPillState(button, active) {
        if (!button) return;
        ['border-blue-500', 'bg-blue-50', 'text-blue-700'].forEach(function(cls) {
            button.classList.toggle(cls, active);
        });
        ['border-slate-200', 'bg-white', 'text-slate-700'].forEach(function(cls) {
            button.classList.toggle(cls, !active);
        });
        button.classList.toggle('is-active', active);
        button.setAttribute('aria-pressed', active ? 'true' : 'false');
    }

    function syncPacketIssuePills() {
        const activeSection = window.__batchPacketIssueFilter || '';
        document.querySelectorAll('[data-packet-filter-section]').forEach(function(button) {
            setPillState(button, button.getAttribute('data-packet-filter-section') === activeSection);
        });
        syncPacketQueueItems();
    }
    window.syncBatchPacketIssuePills = syncPacketIssuePills;

    function packetQueueCountText(counter, count) {
        const singular = counter.getAttribute('data-packet-queue-count-singular') || '';
        const plural = counter.getAttribute('data-packet-queue-count-plural') || '';
        const fallback = counter.getAttribute('data-packet-queue-count-unit') || 'items';
        const unit = count === 1 && singular ? singular : (plural || fallback);
        return count + ' ' + unit;
    }

    function syncPacketQueueItems() {
        const activeSection = window.__batchPacketIssueFilter || '';
        let visibleCount = 0;
        document.querySelectorAll('[data-packet-queue-card]').forEach(function(card) {
            const cardSection = card.getAttribute('data-packet-queue-section') || '';
            const visible = !activeSection || cardSection === activeSection;
            card.hidden = !visible;
            if (visible) visibleCount += 1;
        });
        document.querySelectorAll('[data-packet-queue-empty]').forEach(function(empty) {
            empty.classList.toggle('d-none', visibleCount !== 0);
        });
        document.querySelectorAll('[data-packet-queue-count]').forEach(function(counter) {
            counter.textContent = packetQueueCountText(counter, visibleCount);
        });
    }
    window.syncBatchPacketQueueItems = syncPacketQueueItems;

    window.toggleBatchPacketIssueFilter = function(section) {
        const nextSection = window.__batchPacketIssueFilter === section ? '' : section;
        window.__batchPacketIssueFilter = nextSection;
        syncPacketIssuePills();
        if (window.reviewGridApi && typeof window.reviewGridApi.onFilterChanged === 'function') {
            window.reviewGridApi.onFilterChanged();
        }
    };

    window.batchPacketIssueFilterPresent = function() {
        return Boolean(window.__batchPacketIssueFilter);
    };

    window.batchPacketIssueFilterPass = function(node) {
        const activeSection = window.__batchPacketIssueFilter || '';
        if (!activeSection) return true;
        const sections = node && node.data && Array.isArray(node.data.packet_review_sections)
            ? node.data.packet_review_sections
            : [];
        return sections.indexOf(activeSection) >= 0;
    };

    function cssEscape(value) {
        if (window.CSS && typeof window.CSS.escape === 'function') {
            return window.CSS.escape(value);
        }
        return String(value || '').replace(/"/g, '\\"');
    }

    function focusPacketQueueField(fieldKey) {
        const field = String(fieldKey || '').trim();
        if (!field) return;
        const root = document.getElementById('detail-panel-container');
        if (!root) return;
        const escaped = cssEscape(field);
        const selector = [
            '[data-packet-conflict-field="' + escaped + '"]',
            '[data-packet-conflict-field-key="' + escaped + '"]',
            '[name="' + escaped + '"]'
        ].join(',');
        const target = root.querySelector(selector);
        if (!target) return;
        const rootRect = root.getBoundingClientRect();
        const targetRect = target.getBoundingClientRect();
        const nextTop = root.scrollTop + targetRect.top - rootRect.top - 80;
        if (typeof root.scrollTo === 'function') {
            root.scrollTo({ top: Math.max(0, nextTop), behavior: 'smooth' });
        }
        target.classList.add('is-packet-triage-focus');
        window.setTimeout(function() {
            target.classList.remove('is-packet-triage-focus');
        }, 1800);
    }

    function scrollPacketDetailIntoView() {
        const target = document.getElementById('detail-panel-container');
        if (!target || typeof target.scrollIntoView !== 'function') return;
        target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    function showPacketQueueToast(message) {
        const text = String(message || '').trim();
        if (!text) return;
        let toast = document.querySelector('[data-packet-queue-toast]');
        if (!toast) {
            toast = document.createElement('div');
            toast.className = 'vibe-packet-queue-toast';
            toast.setAttribute('data-packet-queue-toast', 'true');
            toast.setAttribute('role', 'status');
            document.body.appendChild(toast);
        }
        toast.textContent = text;
        toast.classList.add('is-visible');
        window.clearTimeout(window.__packetQueueToastTimer);
        window.__packetQueueToastTimer = window.setTimeout(function() {
            toast.classList.remove('is-visible');
        }, 2200);
    }

    function markPacketQueueFormPending(form) {
        if (!form) return;
        const card = form.closest('[data-packet-queue-card]');
        const button = form.querySelector('[data-packet-queue-choice-button], [data-packet-queue-manual-save]');
        if (card && button && button.matches('[data-packet-queue-choice-button]')) {
            Array.prototype.slice.call(
                card.querySelectorAll('[data-packet-queue-choice-button]')
            ).forEach(function(candidate) {
                candidate.classList.remove('is-selected');
                candidate.setAttribute('aria-pressed', 'false');
            });
        }
        if (button) {
            button.classList.add('is-selected');
            button.setAttribute('aria-pressed', 'true');
        }
        if (!card) return;
        card.classList.add('is-resolved');
        const badge = card.querySelector('[data-packet-queue-status-badge]');
        if (badge) {
            badge.textContent = packetQueueResolvedLabel;
            badge.className = 'vibe-validation-badge pass bg-green-100 text-green-800';
        }
    }

    window.openBatchPacketQueueItem = function(
        jobId,
        rowIndex,
        activeTab,
        fieldKey,
        documentFileId,
        pageNumber,
        packetSurfaceAvailable
    ) {
        const index = Number(rowIndex);
        const detailTarget = document.getElementById('detail-panel-container');
        if (detailTarget && Number.isFinite(index) && index >= 0) {
            window.lastSelectedRowIdx = index;
            window.activeRowId = String(index);
            const gridApi = window.reviewGridApi;
            if (gridApi) {
                const rowNode = typeof gridApi.getRowNode === 'function'
                    ? gridApi.getRowNode(String(index))
                    : null;
                if (rowNode && typeof rowNode.setSelected === 'function') {
                    rowNode.setSelected(true);
                }
                if (typeof gridApi.ensureIndexVisible === 'function') {
                    gridApi.ensureIndexVisible(index, 'middle');
                }
                if (typeof window.refreshBatchReviewActiveRow === 'function') {
                    window.refreshBatchReviewActiveRow(gridApi);
                }
            }
            if (!window.htmx || typeof window.htmx.ajax !== 'function') return;
            const tab = ['classification', 'origin', 'valuation'].indexOf(activeTab) >= 0
                ? activeTab
                : 'classification';
            window.__pendingPacketQueueFocusField = String(fieldKey || '');
            window.htmx.ajax(
                'GET',
                '/batch/item/' + encodeURIComponent(jobId) + '/' + index + '/detail?active_tab=' + encodeURIComponent(tab),
                { target: '#detail-panel-container', swap: 'outerHTML' }
            );
            scrollPacketDetailIntoView();
            return;
        }
        const hasDocumentFileId = (
            documentFileId !== null &&
            documentFileId !== undefined &&
            String(documentFileId).trim() !== ''
        );
        const fileId = hasDocumentFileId ? Number(documentFileId) : Number.NaN;
        if (!window.htmx || typeof window.htmx.ajax !== 'function') return;
        if (Number.isInteger(fileId) && fileId > 0) {
            window.htmx.ajax(
                'GET',
                '/batch/packet-review/document/' + encodeURIComponent(fileId)
                    + '?page=' + encodeURIComponent(Math.max(1, Number(pageNumber) || 1)),
                { target: '#detail-panel-container', swap: 'outerHTML' }
            );
            scrollPacketDetailIntoView();
            return;
        }
        if (jobId && packetSurfaceAvailable === true) {
            window.htmx.ajax(
                'GET',
                '/batch/packet-review/' + encodeURIComponent(jobId) + '/surface',
                { target: '#packet-review-summary', swap: 'outerHTML' }
            );
        }
    };

    document.body.addEventListener('submit', function(event) {
        const form = event.target && event.target.closest
            ? event.target.closest('[data-packet-queue-action-form]')
            : null;
        if (!form) return;
        markPacketQueueFormPending(form);
    });

    document.body.addEventListener('htmx:afterRequest', function(event) {
        const form = event.detail && event.detail.elt && event.detail.elt.closest
            ? event.detail.elt.closest('[data-packet-queue-action-form]')
            : null;
        if (!form || !(event.detail && event.detail.successful)) return;
        showPacketQueueToast(packetQueueValueUpdatedMessage);
    });

    document.body.addEventListener('htmx:afterSwap', function(event) {
        syncPacketQueueItems();
        if (
            event.detail
            && event.detail.target
            && event.detail.target.id === 'detail-panel-container'
        ) {
            scrollPacketDetailIntoView();
            focusPacketQueueField(window.__pendingPacketQueueFocusField || '');
            window.__pendingPacketQueueFocusField = '';
        }
    });

    syncPacketIssuePills();
})();
"""
    script = script.replace(
        "__PACKET_QUEUE_VALUE_UPDATED__",
        json.dumps(t("batch.packet_queue_value_updated"), ensure_ascii=False),
    ).replace(
        "__PACKET_QUEUE_RESOLVED_LABEL__",
        json.dumps(_queue_item_status_label("resolved"), ensure_ascii=False),
    )
    return Script(script)


def _packet_review_status_label(status_token: str) -> str:
    """Return localized copy for a packet review status token."""

    labels = {
        PacketReviewStatus.READY.value: t("batch.packet_status_ready"),
        PacketReviewStatus.NEEDS_REVIEW.value: t("batch.packet_status_needs_review"),
        PacketReviewStatus.BLOCKED.value: t("batch.packet_status_blocked"),
        "not_checked": t("batch.not_checked"),
    }
    return labels.get(status_token, _humanize_snake_case_display(status_token))


def _packet_review_summary_copy(status_token: str) -> str:
    """Return compact routing copy for the packet review status."""

    if status_token == PacketReviewStatus.READY.value:
        return t("batch.packet_review_ready_copy")
    if status_token == PacketReviewStatus.BLOCKED.value:
        return t("batch.packet_review_blocked_copy")
    return t("batch.packet_review_routed_copy")


def _queue_item_status_label(status: object) -> str:
    """Return compact reviewer-facing queue status copy."""

    token = _status_token(status)
    if get_lang() == "bg":
        labels = {
            "open": "ЗА РЕШАВАНЕ",
            "accepted": "РЕШЕНО",
            "corrected": "РЕШЕНО",
            "rejected": "Отхвърлено",
            "ignored": "Игнорирано",
            "resolved": "РЕШЕНО",
        }
        return labels.get(token, _humanize_snake_case_display(token))
    labels = {
        "open": "To resolve",
        "accepted": "Resolved",
        "corrected": "Resolved",
        "rejected": "Rejected",
        "ignored": "Ignored",
        "resolved": "Resolved",
    }
    return labels.get(token, _humanize_snake_case_display(token))


def _queue_item_status_class(status: object) -> str:
    """Return a validation badge class for a queue item status."""

    token = _status_token(status)
    if token in {"accepted", "corrected", "resolved"}:
        return "pass"
    if token in {"ignored", "rejected"}:
        return "review"
    return "blocked" if token == "open" else "review"


def _packet_review_field_label(field_key: str) -> str:
    """Return a localized reviewer-facing label for a packet field key."""

    normalized = field_key.strip().casefold()
    if not normalized:
        return t("batch.packet_queue_field_fallback")
    package_row_match = re.fullmatch(
        r"package\.rows\[[^\]]+\]\.(?P<attribute>[a-z_]+)",
        normalized,
    )
    if package_row_match is not None:
        normalized = f"package.{package_row_match.group('attribute')}"
    labels = (
        _PACKET_REVIEW_FIELD_LABELS_BG
        if get_lang() == "bg"
        else _PACKET_REVIEW_FIELD_LABELS_EN
    )
    if normalized in labels:
        return labels[normalized]
    if get_lang() == "bg":
        return t_strict("batch.review_issue_field_fallback")
    display_key = normalized.rsplit(".", 1)[-1]
    return _humanize_snake_case_display(display_key) or normalized


def _packet_queue_item_field_label(item: PacketReviewQueueItem) -> str:
    """Return the primary field label for one queue item."""

    if item.field_keys:
        return _packet_review_field_label(item.field_keys[0])
    if item.source_type == "document_checklist":
        return _packet_review_checklist_label(item)
    return t("batch.packet_queue_field_fallback")


def _packet_review_checklist_label(item: PacketReviewQueueItem) -> str:
    """Return a human document label for checklist-derived queue items."""

    haystack = " ".join(
        [item.issue_id, item.title, item.message, *item.affected_documents]
    ).casefold()
    bg = get_lang() == "bg"
    if "origin" in haystack or "certificate" in haystack or "atr" in haystack:
        return "Доказателство за произход" if bg else "Origin proof"
    if "freight" in haystack or "transport" in haystack:
        return "Транспортна фактура" if bg else "Freight invoice"
    if "packing" in haystack:
        return "Опаковъчен лист" if bg else "Packing list"
    if "commercial_invoice" in haystack or "commercial invoice" in haystack:
        return "Търговска фактура" if bg else "Commercial invoice"
    return "Документ в пакета" if bg else "Packet document"


def _packet_queue_source_document(source: str) -> str:
    """Return a document filename/source without page-anchor noise."""

    text = _review_value_text(source)
    text = re.sub(r"#pages?=[^;,\s]+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" |")
    return text


def _packet_queue_source_pages(
    source: str,
    page_range: Sequence[int] | None = None,
) -> str:
    """Return the best source page label for a choice."""

    match = re.search(r"#pages?=([0-9,\-\s]+)", source, flags=re.IGNORECASE)
    if match:
        return re.sub(r"\s+", "", match.group(1))
    return _page_range_text(list(page_range or []))


def _packet_queue_source_kind(source: str) -> str:
    """Return a short localized source kind inferred from a filename."""

    haystack = source.casefold()
    bg = get_lang() == "bg"
    if "certificate" in haystack or "origin" in haystack or "atr" in haystack or "a_tr" in haystack:
        return "Сертификат" if bg else "Certificate"
    if "cmr" in haystack or "freight" in haystack or "transport" in haystack:
        return "Транспортен документ" if bg else "Transport document"
    if "packing" in haystack or "pack" in haystack:
        return "Опаковъчен лист" if bg else "Packing list"
    if "invoice" in haystack or "faktura" in haystack or "factura" in haystack:
        return "Фактура" if bg else "Invoice"
    return "Документ" if bg else "Document"


def _packet_queue_source_label(
    source: str,
    page_range: Sequence[int] | None = None,
) -> str:
    """Return a clean source label with document type and optional page."""

    document = _packet_queue_source_document(source)
    pages = _packet_queue_source_pages(source, page_range)
    kind = _packet_queue_source_kind(document or source)
    if not document:
        return kind
    page_text = (
        f", стр. {pages}" if pages and get_lang() == "bg" else f", p. {pages}" if pages else ""
    )
    return f"{kind} ({document}{page_text})"


def _packet_queue_source_from_choice(choice: PacketConflictChoice) -> str:
    """Return a clean source label for a parsed conflict choice."""

    return _packet_queue_source_label(choice.source)


def _packet_queue_is_conflict_item(item: PacketReviewQueueItem) -> bool:
    """Return whether a queue item should use conflict wording."""

    haystack = " ".join([item.issue_id, item.message]).casefold()
    return "value_disagreement" in haystack or "missing_data_disagreement" in haystack


def _packet_queue_document_choices(
    item: PacketReviewQueueItem,
) -> tuple[PacketConflictChoice, ...]:
    """Return selectable document choices for checklist/triage queue items."""

    choices: list[PacketConflictChoice] = []
    seen: set[str] = set()

    def add(source: str, page_range: Sequence[int] | None = None) -> None:
        source_text = _review_value_text(source)
        if not source_text:
            return
        source_document = _packet_queue_source_document(source_text)
        source_label = _packet_queue_source_label(source_text, page_range)
        key = (
            f"{source_document}|{source_label}"
            if item.source_type == "document_checklist"
            else source_document
        )
        if key in seen:
            return
        seen.add(key)
        choices.append(
            PacketConflictChoice(
                value=source_document,
                source=source_label,
                control_value=source_document,
            )
        )

    for reference in item.source_references:
        add(reference.document, reference.page_range)
    for document in item.affected_documents:
        add(document)
    for snippet in item.evidence_snippets:
        for match in _FILENAME_TOKEN_RE.finditer(snippet):
            add(match.group(0))

    return tuple(choice for choice in choices if choice.value)


def _packet_queue_triage_option_label(value: str) -> str:
    """Return a localized label for a document triage type/role candidate."""

    parts = [part.strip() for part in value.split("/", 1)]
    if len(parts) != 2:
        return value
    document_type, role = parts
    return f"{_packet_queue_triage_token_label(document_type)} / {_packet_queue_triage_token_label(role)}"


def _packet_queue_triage_token_label(token: str) -> str:
    """Return a localized label for a document triage token."""

    bg = get_lang() == "bg"
    labels_bg = {
        "atr_movement_certificate": "A.TR сертификат",
        "certificate_of_origin": "Сертификат за произход",
        "commercial_invoice": "Търговска фактура",
        "packing_list": "Опаковъчен лист",
        "freight_invoice": "Транспортна фактура",
        "cmr": "CMR",
        "supporting_origin": "доказателство за произход",
        "primary_goods_invoice": "основна фактура за стоките",
        "supporting_valuation": "документ за стойност",
        "supporting_transport": "транспортен документ",
        "supporting_packing": "опаковъчен документ",
    }
    labels_en = {
        "atr_movement_certificate": "A.TR movement certificate",
        "certificate_of_origin": "Certificate of origin",
        "commercial_invoice": "Commercial invoice",
        "packing_list": "Packing list",
        "freight_invoice": "Freight invoice",
        "cmr": "CMR",
        "supporting_origin": "origin proof",
        "primary_goods_invoice": "primary goods invoice",
        "supporting_valuation": "valuation support",
        "supporting_transport": "transport support",
        "supporting_packing": "packing support",
    }
    labels = labels_bg if bg else labels_en
    return labels.get(token.strip().casefold(), token.replace("_", " "))


def _packet_queue_triage_choices(
    item: PacketReviewQueueItem,
) -> tuple[PacketConflictChoice, ...]:
    """Return human-readable triage type/role choices from disagreement details."""

    choices: list[PacketConflictChoice] = []
    seen: set[str] = set()
    haystack = " ".join([item.message, *item.evidence_snippets])
    source = item.affected_documents[0] if item.affected_documents else ""
    page_range: Sequence[int] | None = None
    if item.source_references:
        source = item.source_references[0].document or source
        page_range = item.source_references[0].page_range
    if not source:
        return ()

    for match in re.finditer(
        r"\b(?P<document>[a-z][a-z0-9_]+)\s*/\s*(?P<role>[a-z][a-z0-9_]+)\b",
        haystack,
        flags=re.IGNORECASE,
    ):
        document = match.group("document").strip().casefold()
        role = match.group("role").strip().casefold()
        if "unknown" in {document, role}:
            continue
        control_value = f"{document} / {role}"
        if control_value in seen:
            continue
        seen.add(control_value)
        choices.append(
            PacketConflictChoice(
                value=_packet_queue_triage_option_label(control_value),
                source=_packet_queue_source_label(source, page_range),
                control_value=control_value,
            )
        )
    return tuple(choices)


def _packet_queue_evidence_choices(
    item: PacketReviewQueueItem,
) -> tuple[PacketConflictChoice, ...]:
    """Return concise evidence choices when an item has a proposed value."""

    choices: list[PacketConflictChoice] = []
    seen: set[str] = set()
    source = item.affected_documents[0] if item.affected_documents else ""
    if not source and item.source_references:
        source = item.source_references[0].document
    for snippet in item.evidence_snippets[:4]:
        choice = _packet_queue_sanitized_evidence_choice(
            item,
            snippet,
            fallback_source=source,
        )
        if choice is None:
            continue
        key = choice.control_value.casefold()
        if key in seen:
            continue
        seen.add(key)
        choices.append(choice)
    return tuple(choices)


def _packet_queue_field_leaf(field_key: str) -> str:
    """Return the comparable terminal field name for canonical and evidence paths."""

    normalized = field_key.strip().casefold()
    if not normalized:
        return ""
    return re.split(r"[.\]]", normalized)[-1] or normalized.rsplit(".", 1)[-1]


def _packet_queue_reference_pages(
    item: PacketReviewQueueItem,
    document: str,
) -> Sequence[int] | None:
    """Return page provenance for a document cited by an evidence value."""

    document_name = Path(_packet_queue_source_document(document)).name.casefold()
    if not document_name:
        return None
    for reference in item.source_references:
        reference_name = Path(
            _packet_queue_source_document(reference.document)
        ).name.casefold()
        if reference_name == document_name:
            return reference.page_range
    return None


def _packet_queue_country_choice_value(value: str) -> tuple[str, str] | None:
    """Return a canonical country display/control pair from bounded OCR text."""

    chunks = [chunk.strip(" :,.()") for chunk in re.split(r"[/;|\n]", value)]
    candidates = [value.strip(" :,.()"), *chunks]
    for chunk in chunks:
        words = chunk.split()
        candidates.extend(
            " ".join(words[:length])
            for length in range(min(5, len(words)), 0, -1)
        )
    seen: set[str] = set()
    for candidate in candidates:
        key = candidate.casefold()
        if not candidate or key in seen:
            continue
        seen.add(key)
        country = resolve_country_reference(candidate)
        if country is not None:
            return country.name.upper(), country.code
    return None


def _packet_queue_clean_choice_value(
    field_key: str,
    value: str,
) -> tuple[str, str] | None:
    """Return a reviewer-safe display/control pair for one extracted value."""

    clean_value = _review_value_text(value).strip(" \t\r\n;|")
    if not clean_value or len(clean_value) > 120:
        return None
    if _FILENAME_REF_RE.fullmatch(clean_value):
        return None
    if _PACKET_EVIDENCE_REFERENCE_RE.match(clean_value):
        return None

    field_leaf = _packet_queue_field_leaf(field_key)
    if field_leaf in {"origin_country", "country_of_origin"}:
        return _packet_queue_country_choice_value(clean_value)
    if field_leaf in {"package_count", "packages_count", "number_of_packages"}:
        if re.fullmatch(r"\d+(?:[.,]\d+)?", clean_value) is None:
            return None
        control_value = clean_value.replace(",", ".")
        return clean_value, control_value

    control_name = _packet_conflict_control_for_field(field_key)
    control_value = (
        _packet_conflict_control_value(clean_value, control_name)
        if control_name
        else clean_value
    )
    return clean_value, control_value


def _packet_queue_sanitized_evidence_choice(
    item: PacketReviewQueueItem,
    raw_value: str,
    *,
    fallback_source: str,
) -> PacketConflictChoice | None:
    """Separate a raw evidence reference into a clean source and candidate value."""

    value = _review_value_text(raw_value)
    source = _review_value_text(fallback_source)
    evidence_field = ""
    match = _PACKET_EVIDENCE_REFERENCE_RE.match(value)
    if match is not None:
        evidence_field = match.group("field")
        source = match.group("document") + (match.group("page_anchor") or "")
        value = match.group("value")

    target_field = item.field_keys[0] if item.field_keys else evidence_field
    if (
        evidence_field
        and target_field
        and _packet_queue_field_leaf(evidence_field)
        != _packet_queue_field_leaf(target_field)
    ):
        return None
    cleaned = _packet_queue_clean_choice_value(target_field, value)
    if cleaned is None or not source:
        return None
    display_value, control_value = cleaned
    if _packet_review_queue_item_is_ocr_noise(
        item.model_copy(update={"evidence_snippets": [display_value]})
    ):
        return None
    return PacketConflictChoice(
        value=display_value,
        source=_packet_queue_source_label(
            source,
            _packet_queue_reference_pages(item, source),
        ),
        control_value=control_value,
    )


def _packet_queue_item_choices(
    item: PacketReviewQueueItem,
) -> tuple[PacketConflictChoice, ...]:
    """Return the source-backed choices for one triage card."""

    if (
        item.issue_id.startswith("package_row_incomplete:")
        or _packet_queue_requires_primary_invoice_correction(item)
    ):
        return ()

    if item.source_type == "triage_disagreement":
        return _packet_queue_triage_choices(item)

    issue = _packet_issue_card_from_queue_item(item)
    field_key = item.field_keys[0] if item.field_keys else ""
    control_name = _packet_conflict_control_for_field(field_key)
    parsed_choices = (
        _packet_conflict_choices(issue, control_name=control_name)
        if _packet_queue_is_conflict_item(item)
        else ()
    )
    if parsed_choices:
        sanitized_choices: list[PacketConflictChoice] = []
        seen_control_values: set[str] = set()
        for parsed_choice in parsed_choices:
            choice = _packet_queue_sanitized_evidence_choice(
                item,
                parsed_choice.value,
                fallback_source=parsed_choice.source,
            )
            if choice is None:
                continue
            choice_key = choice.control_value.casefold()
            if choice_key in seen_control_values:
                continue
            seen_control_values.add(choice_key)
            sanitized_choices.append(choice)
        if sanitized_choices:
            return tuple(sanitized_choices)

    if item.source_type == "document_checklist":
        return _packet_queue_document_choices(item)

    return _packet_queue_evidence_choices(item)


def _packet_queue_item_title(
    item: PacketReviewQueueItem,
    *,
    has_choices: bool = True,
) -> str:
    """Return the card title without leaking backend identifiers."""

    field_label = _packet_queue_item_field_label(item)
    if _packet_queue_requires_primary_invoice_correction(item):
        return t("batch.packet_queue_primary_invoice_title")
    if _packet_queue_is_invoice_build_failure(item):
        return t("batch.packet_queue_review_title").format(
            field=t("batch.review_issue_goods_rows_field")
        )
    if _packet_queue_is_conflict_item(item):
        return t("batch.packet_queue_conflict_title").format(field=field_label)
    if item.source_type == "document_checklist":
        return t("batch.packet_queue_document_title").format(
            field=_packet_review_checklist_label(item)
        )
    display_section = _packet_review_display_section(
        issue_id=item.issue_id,
        field_key=item.field_keys[0] if item.field_keys else "",
        section=item.section,
    )
    if _status_token(display_section) == PacketReviewIssueSection.MISSING_INFORMATION.value:
        return t("batch.packet_queue_missing_title").format(field=field_label)
    if not has_choices:
        return t("batch.packet_queue_detail_title").format(field=field_label)
    return t("batch.packet_queue_review_title").format(field=field_label)


def _packet_queue_item_body(
    item: PacketReviewQueueItem,
    *,
    has_choices: bool = True,
) -> str:
    """Return concise guidance for a triage card."""

    if _packet_queue_requires_primary_invoice_correction(item):
        return t("batch.packet_queue_primary_invoice_body")
    if _packet_queue_is_invoice_build_failure(item):
        return " ".join(
            (
                t("batch.review_issue_line_extraction_consequence"),
                t("batch.review_issue_line_extraction_action"),
            )
        )
    if _packet_queue_is_conflict_item(item):
        return t("batch.packet_queue_conflict_body")
    if item.source_type == "triage_disagreement":
        return t("batch.packet_queue_triage_body")
    if item.source_type == "document_checklist":
        return t("batch.packet_queue_document_body")
    if not has_choices:
        return t("batch.packet_queue_detail_body")
    return t("batch.packet_queue_review_body")


def _packet_queue_requires_primary_invoice_correction(
    item: PacketReviewQueueItem,
) -> bool:
    """Return whether an item must be corrected in document review, not dismissed."""

    issue_id = item.issue_id.strip().casefold()
    return issue_id.startswith(
        (
            "invalid_primary_selection:",
            "invalid_primary_type:",
            "missing_primary_goods_invoice",
            "primary_invoice_missing_goods_value_table",
        )
    )


def _packet_queue_is_invoice_build_failure(item: PacketReviewQueueItem) -> bool:
    """Return whether finalization stopped while building reviewed goods rows."""

    return (
        item.issue_id == "packet-finalization-failure-invoice_build"
        or "packet.finalization.invoice_build" in item.field_keys
    )


def _packet_queue_target_index(job: BatchJob, item: PacketReviewQueueItem) -> int:
    """Return the review-table row index most likely related to a queue item."""

    line_tokens = [reference.line_id for reference in item.source_references]
    line_tokens.extend(_string_list(item.issue_id))
    for token in line_tokens:
        text = _review_value_text(token).casefold()
        if not text:
            continue
        match = re.search(r"(?:line|item|row|idx)[-_:\s]*(\d+)", text)
        if not match and text.isdigit():
            match = re.match(r"(\d+)", text)
        if not match:
            continue
        number = int(match.group(1))
        for index, line_item in enumerate(job.items):
            if getattr(line_item, "line_number", None) == number:
                return index
        if 0 <= number < len(job.items):
            return number
        if 1 <= number <= len(job.items):
            return number - 1
    if len(job.items) == 1:
        return 0
    return 0 if job.items else -1


def _packet_queue_target_tab(item: PacketReviewQueueItem) -> str:
    """Return the detail-panel tab that should open for a queue item."""

    section = _status_token(item.section)
    fields = " ".join(item.field_keys).casefold()
    if section in {PacketReviewIssueSection.TOTALS.value, PacketReviewIssueSection.VALUATION.value}:
        return "valuation"
    if any(fields.startswith(prefix) for prefix in ("invoice.", "currency.", "incoterm.", "valuation.")):
        return "valuation"
    if section in {
        PacketReviewIssueSection.ORIGIN.value,
        PacketReviewIssueSection.CERTIFICATES.value,
        PacketReviewIssueSection.PARTIES.value,
    }:
        return "origin"
    if any(fields.startswith(prefix) for prefix in ("origin.", "country.", "party.")):
        return "origin"
    return "classification"


def _packet_queue_target_field(item: PacketReviewQueueItem) -> str:
    """Return the primary field key for detail-panel focus."""

    return item.field_keys[0] if item.field_keys else ""


def _packet_queue_target_document_id(
    job: BatchJob,
    item: PacketReviewQueueItem,
) -> int | None:
    """Return the uploaded file id referenced by a packet review item."""

    if job.document_bundle is None:
        return None
    referenced_names = [reference.document for reference in item.source_references]
    referenced_names.extend(item.affected_documents)
    normalized_names = {
        _packet_queue_source_document(name).strip().casefold()
        for name in referenced_names
        if str(name or "").strip()
    }
    for document in job.document_bundle.documents:
        document_names = {
            document.filename.strip().casefold(),
            document.parent_filename.strip().casefold(),
        }
        if normalized_names.isdisjoint(document_names):
            continue
        if document.source_file_id is not None:
            return int(document.source_file_id)
    return None


def _packet_queue_target_page(item: PacketReviewQueueItem) -> int:
    """Return the first cited page for an in-place document preview."""

    for reference in item.source_references:
        if reference.page_range:
            return max(1, int(reference.page_range[0]))
    return 1


def _packet_review_surface_available(job: BatchJob) -> bool:
    """Return whether the job has the reviewed snapshot required by the surface."""

    ledger = job.packet_snapshot_ledger
    return ledger is not None and bool(ledger.snapshots)


def _packet_queue_count_label(count: int) -> str:
    """Return a localized queue item count with correct plural form."""

    singular = t("batch.packet_queue_item_singular")
    plural = t("batch.packet_queue_item_plural")
    return f"{count} {singular if count == 1 else plural}"


def _packet_queue_primary_choice_value(
    choices: Sequence[PacketConflictChoice],
) -> str:
    """Return the best prefill value for a manual packet queue correction."""

    primary_markers = (
        "commercial_invoice",
        "commercial invoice",
        "primary",
        "търговска фактура",
    )
    for choice in choices:
        source = choice.source.casefold()
        if any(marker in source for marker in primary_markers):
            return choice.control_value or choice.value
    return choices[0].control_value or choices[0].value if choices else ""


def _packet_queue_action_inputs(
    item: PacketReviewQueueItem,
    *,
    target_index: int,
    target_field: str,
    action: str,
    corrected_value: str = "",
    source_label: str = "",
    include_corrected_value: bool = True,
) -> list[object]:
    """Return hidden inputs shared by packet queue action forms."""

    controls = [
        Input(type="hidden", name="issue_id", value=item.issue_id),
        Input(type="hidden", name="action", value=action),
        Input(type="hidden", name="row_idx", value=str(target_index) if target_index >= 0 else ""),
        Input(type="hidden", name="field_key", value=target_field),
        Input(type="hidden", name="source_label", value=source_label),
    ]
    if include_corrected_value:
        controls.insert(2, Input(type="hidden", name="corrected_value", value=corrected_value))
    return controls


def _packet_queue_choice_context(
    job: BatchJob,
    item: PacketReviewQueueItem,
    choice: PacketConflictChoice,
    *,
    target_index: int,
    target_field: str,
) -> object:
    """Render one source/value choice as an audited packet queue action."""

    return Form(
        Button(
            Span("", cls="vibe-packet-triage-radio", aria_hidden="true"),
            Span(choice.source, cls="vibe-packet-triage-source-label"),
            Span(choice.value, cls="vibe-packet-triage-source-value"),
            type="submit",
            cls=(
                "vibe-packet-triage-source w-full text-left p-3 mb-2 border "
                "border-slate-200 rounded-md bg-white hover:bg-slate-50 "
                "hover:border-blue-300 transition-colors flex items-start gap-3 "
                "cursor-pointer group"
            ),
            aria_pressed="false",
            data_packet_queue_choice_button="true",
            data_packet_queue_choice_value=choice.control_value,
        ),
        *_packet_queue_action_inputs(
            item,
            target_index=target_index,
            target_field=target_field,
            action="edit",
            corrected_value=choice.control_value,
            source_label=choice.source,
        ),
        hx_post=f"/batch/packet-review/{job.job_id}/queue-action",
        hx_target="#packet-review-summary",
        hx_swap="outerHTML",
        cls="vibe-packet-triage-choice-form",
        data_packet_queue_action_form="true",
        onclick="event.stopPropagation();",
    )


def _packet_queue_manual_override(
    job: BatchJob,
    item: PacketReviewQueueItem,
    choices: Sequence[PacketConflictChoice],
    *,
    target_index: int,
    target_field: str,
) -> object | None:
    """Render the manual override editor for compliance-safe corrections."""

    supports_manual_value = _packet_queue_supports_manual_value(item)
    if not choices and not supports_manual_value:
        return None
    prefill_value = _packet_queue_primary_choice_value(choices) if choices else ""
    return Div(
        Button(
            t("batch.packet_queue_manual_label"),
            type="button",
            cls="vibe-packet-triage-manual-toggle text-slate-600 hover:text-blue-600",
            onclick=(
                "event.stopPropagation();"
                "const wrap=this.closest('[data-packet-queue-manual]');"
                "if(!wrap)return;"
                "this.hidden=true;"
                "const form=wrap.querySelector('[data-packet-queue-manual-form]');"
                "if(form){form.classList.remove('d-none');"
                "const input=form.querySelector('input[name=corrected_value]');"
                "if(input){input.focus();input.select();}}"
            ),
            data_packet_queue_manual_toggle="true",
        )
        if choices
        else None,
        Form(
            Input(
                type="text",
                name="corrected_value",
                value=prefill_value,
                placeholder=t("batch.packet_queue_manual_placeholder"),
                cls="form-control vibe-packet-triage-manual-input",
            ),
            Button(
                t("batch.packet_queue_manual_confirm"),
                type="submit",
                cls="vibe-packet-triage-manual-save",
                data_packet_queue_manual_save="true",
            ),
            *_packet_queue_action_inputs(
                item,
                target_index=target_index,
                target_field=target_field,
                action="edit",
                source_label=t("batch.packet_queue_manual_source"),
                include_corrected_value=False,
            ),
            hx_post=f"/batch/packet-review/{job.job_id}/queue-action",
            hx_target="#packet-review-summary",
            hx_swap="outerHTML",
            cls=(
                "vibe-packet-triage-manual-form d-none"
                if choices
                else "vibe-packet-triage-manual-form"
            ),
            data_packet_queue_action_form="true",
            data_packet_queue_manual_form="true",
            onclick="event.stopPropagation();",
        ),
        cls="vibe-packet-triage-manual",
        data_packet_queue_manual="true",
    )


def _packet_queue_supports_manual_value(item: PacketReviewQueueItem) -> bool:
    """Return whether a queue item targets an editable canonical value."""

    return bool(
        item.field_keys
        and item.field_keys[0].strip().casefold().startswith("package.rows[")
    )


def _packet_review_queue_item_card(
    job: BatchJob,
    item: PacketReviewQueueItem,
    *,
    fallback_document_file_id: int | None = None,
) -> object:
    """Render one actionable packet review queue item."""

    choices = _packet_queue_item_choices(item)
    display_section = _packet_review_display_section(
        issue_id=item.issue_id,
        field_key=item.field_keys[0] if item.field_keys else "",
        section=item.section,
    )
    section_token = _status_token(display_section)
    target_index = _packet_queue_target_index(job, item)
    target_tab = _packet_queue_target_tab(item)
    target_field = _packet_queue_target_field(item)
    target_document_id = _packet_queue_target_document_id(job, item)
    target_page = _packet_queue_target_page(item)
    if target_document_id is None:
        target_document_id = fallback_document_file_id
    packet_surface_available = _packet_review_surface_available(job)
    has_detail_target = (
        target_index >= 0
        or target_document_id is not None
        or packet_surface_available
    )
    detail_call = (
        "window.openBatchPacketQueueItem && "
        f"window.openBatchPacketQueueItem({json.dumps(job.job_id)}, "
        f"{target_index}, {json.dumps(target_tab)}, {json.dumps(target_field)}, "
        f"{json.dumps(target_document_id)}, {target_page}, "
        f"{json.dumps(packet_surface_available)})"
    )
    detail_onclick = detail_call if has_detail_target else None
    detail_keydown = (
        "if(event.key==='Enter'||event.key===' '){event.preventDefault();"
        f"{detail_call};}}"
        if has_detail_target
        else None
    )
    choice_nodes = [
        _packet_queue_choice_context(
            job,
            item,
            choice,
            target_index=target_index,
            target_field=target_field,
        )
        for choice in choices[:4]
    ]
    if target_document_id is not None:
        detail_action = Button(
            Span("→", aria_hidden="true", cls="vibe-packet-triage-cta-arrow"),
            Span(t("batch.packet_queue_open_document"), cls="vibe-packet-triage-cta-text"),
            type="button",
            cls="vibe-packet-triage-cta",
            onclick="event.stopPropagation();",
            hx_get=(
                f"/batch/packet-review/document/{target_document_id}"
                f"?page={target_page}"
            ),
            hx_target="#detail-panel-container",
            hx_swap="outerHTML",
        )
    elif has_detail_target:
        detail_action = Button(
            Span("→", aria_hidden="true", cls="vibe-packet-triage-cta-arrow"),
            Span(t("batch.packet_queue_open_detail"), cls="vibe-packet-triage-cta-text"),
            type="button",
            cls="vibe-packet-triage-cta",
            onclick=f"event.stopPropagation();{detail_call}",
        )
    else:
        detail_action = None
    resolve_action = (
        Form(
            Button(
                t("panel.mark_reviewed"),
                type="submit",
                cls="btn btn-sm btn-outline-primary",
            ),
            *_packet_queue_action_inputs(
                item,
                target_index=target_index,
                target_field=target_field,
                action="resolve_issue",
                include_corrected_value=False,
            ),
            hx_post=f"/batch/packet-review/{job.job_id}/queue-action",
            hx_target="#packet-review-summary",
            hx_swap="outerHTML",
            cls="vibe-packet-triage-resolve-form",
            data_packet_queue_action_form="true",
            onclick="event.stopPropagation();",
        )
        if (
            not choices
            and not _packet_queue_supports_manual_value(item)
            and item.severity != "blocking"
        )
        else None
    )
    return Div(
        Div(
            Div(
                Span(
                    _packet_review_section_label(display_section),
                    cls="vibe-packet-triage-section",
                ),
                Span(
                    _queue_item_status_label(item.status),
                    cls=f"vibe-validation-badge {_queue_item_status_class(item.status)}",
                    data_packet_queue_status_badge="true",
                ),
                cls="vibe-packet-triage-meta-row",
            ),
            Div(
                _packet_queue_item_title(item, has_choices=bool(choices)),
                cls="vibe-packet-triage-title",
            ),
            Div(
                _packet_queue_item_body(item, has_choices=bool(choices)),
                cls="vibe-packet-triage-copy",
            ),
            cls="vibe-packet-triage-header",
        ),
        Div(
            *choice_nodes,
            cls="vibe-packet-triage-sources",
        )
        if choices
        else None,
        _packet_queue_manual_override(
            job,
            item,
            choices,
            target_index=target_index,
            target_field=target_field,
        ),
        resolve_action,
        detail_action,
        cls="vibe-packet-triage-card",
        role="button" if has_detail_target else None,
        tabindex="0" if has_detail_target else None,
        onclick=detail_onclick,
        onkeydown=detail_keydown,
        data_packet_queue_card="true",
        data_packet_queue_issue_id=item.issue_id,
        data_packet_queue_status=item.status,
        data_packet_queue_section=section_token,
        data_packet_queue_row_idx=str(target_index) if target_index >= 0 else "",
        data_packet_queue_field=target_field,
        data_packet_queue_document_file_id=(
            "" if target_document_id is None else str(target_document_id)
        ),
    )


def ConflictTriageCard(
    job: BatchJob,
    item: PacketReviewQueueItem,
    *,
    fallback_document_file_id: int | None = None,
) -> object:
    """Render one reusable source-grounded conflict triage card."""

    return _packet_review_queue_item_card(
        job,
        item,
        fallback_document_file_id=fallback_document_file_id,
    )


def _packet_issue_card_from_queue_item(
    item: PacketReviewQueueItem,
) -> PacketReviewIssueCard:
    """Return a lightweight issue card so existing severity styling is reused."""

    severity = (
        DocumentValidationSeverity.BLOCKING
        if item.severity == "blocking"
        else DocumentValidationSeverity.INFO
        if item.severity == "info"
        else DocumentValidationSeverity.REVIEW_REQUIRED
    )
    first_reference = item.source_references[0] if item.source_references else None
    return PacketReviewIssueCard(
        issue_id=item.issue_id,
        severity=severity,
        field_key=item.field_keys[0] if item.field_keys else "",
        document=(
            item.affected_documents[0]
            if item.affected_documents
            else first_reference.document
            if first_reference is not None
            else ""
        ),
        page_range=list(first_reference.page_range) if first_reference else [],
        message=item.message,
        evidence_snippets=list(item.evidence_snippets),
        suggested_action=item.suggested_action,
        section=item.section,
    )


def PacketReviewQueuePanel(
    job: BatchJob,
    *,
    error: str = "",
    fallback_document_file_id: int | None = None,
) -> object:
    """Render packet review queue item controls for a batch job."""

    queue = _effective_packet_review_queue(job)
    if queue is None or not queue.items:
        return Div(id="packet-review-queue")

    visible_items = [
        item
        for item in queue.items
        if _status_token(item.status) not in _PACKET_QUEUE_RESOLVED_STATUSES
        and not _packet_review_queue_item_is_ocr_noise(item)
    ]
    if not visible_items and not error:
        return Div(id="packet-review-queue")

    return Div(
        Div(
            Div(t("batch.packet_queue_title"), cls="vibe-doc-evidence-section-title"),
            Span(
                _packet_queue_count_label(len(visible_items)),
                cls="vibe-validation-badge review",
                data_packet_queue_count="true",
                data_packet_queue_count_unit=t("batch.packet_queue_items_suffix"),
                data_packet_queue_count_singular=t("batch.packet_queue_item_singular"),
                data_packet_queue_count_plural=t("batch.packet_queue_item_plural"),
            ),
            cls="vibe-validation-header vibe-packet-review-header",
        ),
        Div(error, cls="alert alert-warning py-2 px-3 small")
        if error
        else None,
        *(
            ConflictTriageCard(
                job,
                item,
                fallback_document_file_id=fallback_document_file_id,
            )
            for item in visible_items
        ),
        Div(
            t("batch.packet_queue_filter_empty"),
            cls="vibe-doc-evidence-empty vibe-packet-queue-filter-empty d-none",
            data_packet_queue_empty="true",
        ),
        id="packet-review-queue",
        cls="vibe-doc-evidence-section vibe-packet-review-queue",
        data_packet_review_queue_job_id=job.job_id,
    )


def PacketReviewDocumentPanel(
    file_id: int,
    filename: str,
    *,
    page_number: int = 1,
) -> object:
    """Render one session-owned packet document in the batch detail side sheet."""

    safe_filename = Path(filename).name or t("batch.packet_document_unknown_name")
    stream_url = f"/batch/file/{file_id}/stream"
    extension = Path(safe_filename).suffix.casefold()
    if extension == ".pdf":
        preview = Iframe(
            src=f"{stream_url}#page={max(1, page_number)}",
            title=safe_filename,
            cls="vibe-packet-document-frame",
        )
    elif extension in {".png", ".jpg", ".jpeg"}:
        preview = Img(
            src=stream_url,
            alt=safe_filename,
            cls="vibe-packet-document-image",
        )
    else:
        preview = Div(
            t("batch.packet_document_preview_unavailable"),
            cls="vibe-packet-document-empty",
        )

    return Div(
        Div(
            Div(
                Div(
                    H5(
                        t("batch.packet_document_panel_title"),
                        cls="vibe-batch-detail-title",
                    ),
                    Div(safe_filename, cls="vibe-detail-header-description"),
                    cls="vibe-detail-header-copy",
                ),
                Button(
                    I(cls="bi bi-x"),
                    cls="vibe-batch-detail-close",
                    aria_label=t("batch.close_item_details"),
                    title=t("batch.close_item_details"),
                    hx_get="/batch/item/clear-detail",
                    hx_target="#detail-panel-container",
                    hx_swap="outerHTML",
                ),
                cls="vibe-batch-detail-header vibe-detail-persistent-header",
            ),
            Div(preview, cls="vibe-packet-document-preview"),
            cls="vibe-batch-detail-panel vibe-packet-document-panel",
        ),
        id="detail-panel-container",
        cls="vibe-batch-detail-col",
        hx_swap_oob="true",
        data_packet_document_file_id=str(file_id),
    )


def _packet_review_source_action(
    job: BatchJob,
    *,
    fallback_document_file_id: int | None,
) -> object | None:
    """Return a source-review action only when its destination is available."""

    if _packet_review_surface_available(job):
        target = f"/batch/packet-review/{job.job_id}/surface"
        return A(
            t("batch.packet_review_open_surface"),
            href=target,
            hx_get=target,
            hx_target="#packet-review-summary",
            hx_swap="outerHTML",
            cls="btn btn-outline-primary my-3",
        )
    if fallback_document_file_id is None:
        return None
    target = f"/batch/packet-review/document/{fallback_document_file_id}"
    return Button(
        t("batch.packet_review_open_surface"),
        type="button",
        hx_get=target,
        hx_target="#detail-panel-container",
        hx_swap="outerHTML",
        cls="btn btn-outline-primary my-3",
    )


def _packet_review_approval_action(job: BatchJob) -> object | None:
    """Render the explicit approval handoff when the reviewed revision is ready."""

    ledger = job.packet_snapshot_ledger
    if packet_review_has_unresolved_actions(job):
        return None
    if ledger is None or not ledger.snapshots:
        if job.document_bundle is None:
            return None
        preview = job.model_copy(deep=True)
        preview_ledger, preview_command_log = initialize_packet_review_state(
            packet_id=preview.job_id,
            owner_id=preview.owner_id,
            bundle=preview.document_bundle,
            validation_report=preview.document_validation_report,
            actor_id="pre-snapshot-review-preview",
        )
        preview.packet_snapshot_ledger = preview_ledger
        preview.packet_review_command_log = preview_command_log
        if not build_material_approval_gate(preview).can_approve:
            return None
        expected_revision = 0
    else:
        if ledger.active_approval is not None:
            return A(
                f"{t('batch.packet_workspace_continue_to_decisions')} →",
                href=f"/batch/review/{job.job_id}",
                cls="btn btn-primary",
                data_packet_approval_state="approved",
            )
        gate = build_material_approval_gate(job)
        if not gate.can_approve:
            return None
        snapshot = ledger.current_snapshot
        expected_revision = (
            job.packet_review_command_log.revision
            if job.packet_review_command_log is not None
            else snapshot.command_log_position
        )
    return Form(
        Input(type="hidden", name="expected_revision", value=str(expected_revision)),
        Input(
            type="hidden",
            name="command_type",
            value=ReviewCommandType.APPROVE_DOMAIN.value,
        ),
        Input(type="hidden", name="target_id", value="packet"),
        Input(
            type="hidden",
            name="reason",
            value="Reviewer approved the current packet revision.",
        ),
        Button(
            t("batch.packet_approval_continue_action"),
            type="submit",
            cls="btn btn-primary",
        ),
        hx_post=f"/batch/packet-review/{job.job_id}/commands",
        hx_target="#packet-review-summary",
        hx_swap="outerHTML",
        cls="vibe-packet-summary-primary-action",
        data_packet_approval_action="true",
    )


def packet_review_has_unresolved_actions(job: BatchJob) -> bool:
    """Return whether the user can still see a relevant unanswered review item."""

    queue = _effective_packet_review_queue(job)
    return queue is not None and any(
        _status_token(item.status) not in _PACKET_QUEUE_RESOLVED_STATUSES
        and not _packet_review_queue_item_is_ocr_noise(item)
        for item in queue.items
    )


def PacketReviewSummaryPanel(
    job: BatchJob,
    *,
    show_source_surface: bool = True,
    fallback_document_file_id: int | None = None,
    error: str = "",
) -> object:
    """Render packet status and compact grouped review routing for a batch job.

    Args:
        job: Batch job whose packet review state should be shown.
        show_source_surface: Whether to link to the source-grounded work surface.
        fallback_document_file_id: Linked OCR source used before a review snapshot exists.
        error: Reviewer action error to display above the current queue.

    Returns:
        FastHTML partial with status, counts, and grouped issue routing.
    """

    summary = result_review_packet_summary(job)
    if summary is None:
        return Div(
            Div(
                Div(t("batch.packet_review_title"), cls="vibe-doc-evidence-section-title"),
                Span(
                    _packet_review_status_label("not_checked"),
                    cls="vibe-validation-badge review",
                ),
                cls="vibe-validation-header vibe-packet-review-header",
            ),
            Div(
                t("batch.packet_review_not_checked_copy"),
                cls="vibe-packet-review-lead",
            ),
            _packet_review_source_action(
                job,
                fallback_document_file_id=fallback_document_file_id,
            )
            if show_source_surface
            else None,
            PacketReviewQueuePanel(
                job,
                error=error,
                fallback_document_file_id=fallback_document_file_id,
            ),
            _packet_review_filter_script(),
            id="packet-review-summary",
            cls="vibe-doc-evidence-section vibe-validation-summary vibe-packet-review-summary",
            data_packet_status="not_checked",
            data_packet_review_job_id=job.job_id,
        )

    status_token = _status_token(summary.status)
    source_surface_available = _packet_review_surface_available(job)
    count_badges = [
        Div(
            Span(t("batch.packet_review_issue_count"), cls="vibe-packet-review-count-label"),
            Strong(str(summary.issue_count), cls="vibe-packet-review-count-value"),
            cls="vibe-packet-review-count",
        ),
        Div(
            Span(t("batch.packet_review_blocking_count"), cls="vibe-packet-review-count-label"),
            Strong(str(summary.blocking_issue_count), cls="vibe-packet-review-count-value"),
            cls="vibe-packet-review-count",
        ),
        Div(
            Span(t("batch.packet_review_review_count"), cls="vibe-packet-review-count-label"),
            Strong(str(summary.review_issue_count), cls="vibe-packet-review-count-value"),
            cls="vibe-packet-review-count",
        ),
    ]
    if summary.requires_primary_invoice_confirmation:
        count_badges.append(
            Div(
                I(cls="bi bi-file-earmark-check", aria_hidden="true"),
                Span(t("batch.packet_review_primary_invoice_confirmation")),
                cls="vibe-packet-review-count warning",
            )
        )

    issue_sections = _packet_review_sections(summary)
    section_panels = [
        _packet_review_section_panel(section) for section in issue_sections
    ] or [Div(t("batch.packet_review_no_issues"), cls="vibe-doc-evidence-empty")]

    return Div(
        Div(
            Div(t("batch.packet_review_title"), cls="vibe-doc-evidence-section-title"),
            Div(
                Span(
                    _packet_review_status_label(status_token),
                    cls=f"vibe-validation-badge {_packet_review_status_badge_class(status_token)}",
                ),
                _packet_review_approval_action(job),
                cls="d-flex align-items-center gap-2",
            ),
            cls="vibe-validation-header vibe-packet-review-header",
        ),
        Div(_packet_review_summary_copy(status_token), cls="vibe-packet-review-lead"),
        _packet_review_source_action(
            job,
            fallback_document_file_id=fallback_document_file_id,
        )
        if show_source_surface
        else None,
        Div(*count_badges, cls="vibe-packet-review-counts")
        if not source_surface_available
        else None,
        Div(
            *section_panels,
            cls="flex flex-wrap items-center gap-3 py-4 vibe-packet-review-sections",
        )
        if not source_surface_available
        else None,
        PacketReviewQueuePanel(
            job,
            error=error,
            fallback_document_file_id=fallback_document_file_id,
        )
        if not source_surface_available
        else None,
        _packet_review_filter_script(),
        id="packet-review-summary",
        cls="vibe-doc-evidence-section vibe-validation-summary vibe-packet-review-summary",
        data_packet_status=status_token,
        data_packet_review_job_id=job.job_id,
    )


def DocumentEvidencePanel(
    ocr_text: str,
    filename: str = "",
    file_id: int | None = None,
    evidence_bundle: DocumentBundle | None = None,
    triage_result: DocumentTriageResult | None = None,
    page_results: list[OcrPageResult] | None = None,
    validation_report: DocumentValidationReport | None = None,
    file_is_primary: bool = False,
    primary_file_selected_elsewhere: bool = False,
) -> object:
    """Render compact document-intelligence review before batch processing."""

    normalized_text = normalize_ocr_review_text(ocr_text or "")
    bundle = evidence_bundle or DocumentReconciler().reconcile_text(
        normalized_text,
        filename=filename,
        source_type="ocr_verified",
    )
    document = bundle.documents[0] if bundle.documents else None
    schema = get_review_schema(document.document_type if document else DocumentType.UNKNOWN)
    status_label, status_class, _ = _evidence_review_status(bundle)
    if _ocr_review_flags(ocr_text):
        status_label = t("batch.extraction_needs_review")
        status_class = "warning"
    display_candidates = _display_goods_candidates(bundle)
    origin_context = _origin_context_for_review_document(bundle, document)
    segment_detail_panels = SegmentDetailPanels(
        ocr_text=ocr_text,
        filename=filename,
        file_id=file_id,
        evidence_bundle=bundle,
        triage_result=triage_result,
        page_results=page_results,
    )
    detail_sections = (
        [segment_detail_panels]
        if segment_detail_panels is not None
        else _document_detail_sections(bundle, document, schema, normalized_text)
    )

    hidden_fields = [
        Input(
            type="hidden",
            name="field_goods_candidates",
            value="; ".join(candidate.description for candidate in display_candidates),
        ),
        Input(
            type="hidden",
            name="field_goods_candidates_removed_all",
            value="",
        ),
        Input(
            type="hidden",
            name="field_goods_candidates_reviewed",
            value="",
        ),
        Input(
            type="hidden",
            name="field_missing_document_information",
            value="; ".join(_reviewable_missing_information(bundle)),
        ),
        Input(
            type="hidden",
            name="field_origin_context",
            value=json.dumps(origin_context, ensure_ascii=False),
        ),
    ]

    return Div(
        *hidden_fields,
        Div(
            Div(
                Div(
                    t("batch.evidence_review"),
                    cls="vibe-doc-evidence-title",
                ),
                Span(status_label, cls=f"vibe-doc-evidence-badge {status_class}")
                if status_class != "warning"
                else None,
                cls="d-flex align-items-center justify-content-between",
            ),
            ValidationSummaryPanel(validation_report),
            DetectedDocumentsPanel(
                ocr_text=ocr_text,
                filename=filename,
                file_id=file_id,
                triage_result=triage_result,
                page_results=page_results,
                file_is_primary=file_is_primary,
                primary_file_selected_elsewhere=primary_file_selected_elsewhere,
            ),
            *detail_sections,
            # Review state belongs in the badge and issue cards, not the panel surface.
            cls="vibe-doc-evidence-card",
        ),
        cls="vibe-doc-evidence-panel",
        id="document-evidence-panel",
        data_authoritative_bundle_id=bundle.bundle_id or "unversioned",
        data_authoritative_bundle_hash=_authoritative_bundle_hash(bundle),
        data_authoritative_bundle_version="document-bundle-v1",
    )


def PacketConfirmationPanel(
    *,
    request_key: str,
    review_state_json: str,
    draft_revisions_json: str,
    primary_filename: str,
    role_counts: tuple[tuple[str, int], ...],
    goods_row_count: int,
    warning_domains: tuple[str, ...],
    safe_file_ids: tuple[int, ...],
    failed_file_ids: tuple[int, ...],
    sources_url: str,
) -> object:
    """Render the compact, explicit one-click packet confirmation surface."""

    role_summary = ", ".join(
        f"{role.replace('_', ' ')}: {count}" for role, count in role_counts
    ) or "No resolved document roles"
    warning_summary = ", ".join(warning_domains) if warning_domains else "None"
    failed_summary = (
        f"{len(failed_file_ids)} failed or unusable supporting document(s) remain visible to readiness checks."
        if failed_file_ids
        else None
    )
    return Div(
        Div(
            H3("Packet ready for confirmation", cls="h5 mb-1"),
            P(
                "Confirm the reviewed packet once to create the immutable review snapshot and continue to customs decisions.",
                cls="text-muted mb-0",
            ),
            cls="mb-3",
        ),
        Dl(
            Dt("Primary invoice"),
            Dd(primary_filename),
            Dt("Document roles"),
            Dd(role_summary),
            Dt("Goods rows"),
            Dd(str(goods_row_count)),
            Dt("Warnings by domain"),
            Dd(warning_summary),
            Dt("Snapshot input"),
            Dd("Current document hashes and review revisions are bound to this confirmation."),
            cls="row small mb-3",
        ),
        P(failed_summary, cls="alert alert-warning small") if failed_summary else None,
        Form(
            Input(type="hidden", name="packet_confirmation_requested", value="true"),
            Input(type="hidden", name="packet_confirmation_request_key", value=request_key),
            Input(type="hidden", name="field_review_state_json", value=review_state_json),
            Input(type="hidden", name="draft_review_revisions_json", value=draft_revisions_json),
            Div(
                Button(
                    "Confirm packet and continue",
                    type="submit",
                    cls="vibe-btn-primary",
                    data_safe_document_count=str(len(safe_file_ids)),
                ),
                A("View sources", href=sources_url, cls="btn btn-outline-secondary"),
                cls="d-flex gap-2",
            ),
            hx_post="/batch/process/confirmed",
            hx_target="#batch-view",
            hx_swap="innerHTML",
        ),
        cls="card p-4 m-4 packet-confirmation-panel",
        id="packet-confirmation-panel",
    )


def OcrVerificationPanel(
    active_file_id: int,
    extracted_text: str = "",
    session_id: str = "",
    evidence_bundle: DocumentBundle | None = None,
    triage_result: DocumentTriageResult | None = None,
    page_results: list[OcrPageResult] | None = None,
    validation_report: DocumentValidationReport | None = None,
    warning_message: str | None = None,
    confirmed_file_ids: set[int] | None = None,
    review_state: dict[int, dict[str, object]] | None = None,
    batch_confirmable_file_ids: set[int] | None = None,
    draft_revision: int | None = None,
    draft_revisions: dict[int, int | None] | None = None,
    review_scope: Literal["packet", "document"] = "packet",
) -> object:
    """Side-by-side verification panel with file tabs.

    PDF viewers for ALL files are pre-rendered (hidden) so tab switches are
    instant client-side show/hide — no full panel re-render, no blink.
    OCR text for non-active files is pre-warmed in the background so the
    right-panel HTMX swap is served from cache.
    """
    files = list(get_session_batch_files(session_id or "legacy"))
    if not files:
        return Div("No files to verify")

    # Get the active file
    active_file = next((f for f in files if f["id"] == active_file_id), None)
    if active_file is None:
        return Div("File not found", cls="alert alert-danger")
    display_files = [active_file] if review_scope == "document" else files
    display_active_index = display_files.index(active_file)
    confirmed_ids = set(confirmed_file_ids or set())
    confirmed_ids.update(
        file_id
        for file_id, fields in (review_state or {}).items()
        if str(fields.get("field_document_review_confirmed", "")).strip().casefold()
        in {"1", "true", "yes", "on", "confirmed"}
    )
    active_file_is_primary = bool(active_file.get("is_primary"))
    revision_snapshot = dict(draft_revisions or {})
    revision_snapshot.setdefault(active_file_id, draft_revision)
    revision_snapshot_json = json.dumps(
        {str(file_id): revision for file_id, revision in revision_snapshot.items()},
        sort_keys=True,
        separators=(",", ":"),
    )
    primary_file_selected_elsewhere = any(
        bool(file_record.get("is_primary"))
        and int(file_record.get("id", -1)) != int(active_file.get("id", -1))
        for file_record in files
    )

    # Build one PDF pane per file.  All are rendered into the DOM; non-active panes
    # are hidden via display:none and their PDF.js viewer is lazily initialised on
    # first show, avoiding any network round-trips when the user switches tabs.
    pdf_panes = []
    for f in display_files:
        is_active_pane = f["id"] == active_file_id
        fid = f["id"]
        ext = f["filename"].split(".")[-1].lower()
        pane_cls = "verify-pdf-pane is-active" if is_active_pane else "verify-pdf-pane"

        if ext == "pdf":
            pdf_url = f"/batch/file/{fid}/stream"
            pane = Div(
                Div(
                    Span(f["filename"], cls="pdf-viewer-filename"),
                    Div(
                        Button(
                            _lucide_svg("chevron-left", cls="pdf-toolbar-icon", size=20),
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="prev-page",
                            title=t("batch.pdf_previous_page"),
                        ),
                        Span(t("batch.pdf_page_label"), cls="pdf-page-label"),
                        Input(
                            type="number",
                            value="1",
                            inputmode="numeric",
                            min="1",
                            step="1",
                            pattern="[0-9]*",
                            id=f"pdf-page-input-{fid}",
                            cls="pdf-page-input",
                            data_file_id=str(fid),
                            data_action="jump-page-input",
                            aria_label=t("batch.pdf_go_to_page"),
                        ),
                        Span("/", cls="pdf-page-divider"),
                        Span("—", id=f"pdf-page-count-{fid}", cls="pdf-page-count"),
                        Button(
                            _lucide_svg("chevron-right", cls="pdf-toolbar-icon", size=20),
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="next-page",
                            title=t("batch.pdf_next_page"),
                        ),
                        cls="pdf-viewer-pagination",
                    ),
                    Div(
                        Button(
                            I(cls="bi bi-dash", style="font-size: 0.75rem;"),
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="zoom-out",
                        ),
                        Span("100%", id=f"pdf-zoom-level-{fid}", cls="pdf-zoom-level"),
                        Button(
                            I(cls="bi bi-plus", style="font-size: 0.75rem;"),
                            cls="pdf-zoom-btn",
                            type="button",
                            data_file_id=str(fid),
                            data_action="zoom-in",
                        ),
                        cls="pdf-zoom-controls",
                    ),
                    cls="pdf-viewer-toolbar",
                ),
                Div(
                    Div(
                        I(cls="bi bi-file-earmark-pdf pdf-preview-status-icon", aria_hidden="true"),
                        Span(
                            t("batch.pdf_preview_loading"),
                            id=f"pdf-preview-message-{fid}",
                            cls="pdf-preview-status-message",
                        ),
                        Button(
                            t("batch.pdf_preview_retry"),
                            type="button",
                            cls="btn btn-sm btn-outline-primary pdf-preview-retry",
                            data_file_id=str(fid),
                            data_action="retry-pdf",
                            hidden="hidden",
                        ),
                        id=f"pdf-preview-status-{fid}",
                        cls="pdf-preview-status",
                        role="status",
                        aria_live="polite",
                        data_pdf_preview_state="loading",
                    ),
                    Div(
                        Canvas(id=f"pdf-canvas-{fid}"),
                        id=f"pdf-canvas-inner-{fid}",
                        cls="pdf-canvas-inner",
                    ),
                    cls="pdf-canvas-container",
                    id=f"pdf-canvas-wrapper-{fid}",
                    data_pdf_zoom="1",
                ),
                Script(f"""
// Global viewer registry — survives HTMX swaps, one entry per file_id
if (!window.ensureBatchPdfViewer) {{
window.__pdfViewers = window.__pdfViewers || {{}};

(function() {{
    var fid = {fid};
    var pane = document.getElementById('verify-pdf-pane-' + fid);
    var pdfUrl = pane ? pane.getAttribute('data-pdf-url') : '';
    var previewMessages = {{
        loading: {json.dumps(t("batch.pdf_preview_loading"), ensure_ascii=False)},
        notFound: {json.dumps(t("batch.pdf_preview_not_found"), ensure_ascii=False)},
        unauthorized: {json.dumps(t("batch.pdf_preview_unauthorized"), ensure_ascii=False)},
        corrupt: {json.dumps(t("batch.pdf_preview_corrupt"), ensure_ascii=False)},
        runtime: {json.dumps(t("batch.pdf_preview_runtime_error"), ensure_ascii=False)},
        render: {json.dumps(t("batch.pdf_preview_render_error"), ensure_ascii=False)}
    }};
    var currentPage = 1;
    var pdfDoc = null;
    var loadPromise = null;
    var rendering = false;
    var dpr = window.devicePixelRatio || 1;
    // fitScale: scale that fits page width in the viewer at 100% zoom
    var fitScale = 1.0;
    // zoomFactor: user zoom multiplier (1.0 = fit-to-screen)
    var zoomFactor = 1.0;

    function getScale() {{ return fitScale * zoomFactor; }}

    function setPreviewState(state, message) {{
        var status = document.getElementById('pdf-preview-status-' + fid);
        var messageEl = document.getElementById('pdf-preview-message-' + fid);
        var retry = status && status.querySelector('[data-action="retry-pdf"]');
        var canvasInner = document.getElementById('pdf-canvas-inner-' + fid);
        if (!status) return;
        status.setAttribute('data-pdf-preview-state', state);
        status.hidden = state === 'ready';
        if (messageEl && message) messageEl.textContent = message;
        if (retry) retry.hidden = state !== 'error';
        if (canvasInner) canvasInner.hidden = state !== 'ready';
    }}

    function previewErrorMessage(err) {{
        var status = err && Number(err.status);
        var name = String((err && err.name) || '');
        if (status === 404) return previewMessages.notFound;
        if (status === 401 || status === 403) return previewMessages.unauthorized;
        if (name === 'InvalidPDFException' || name === 'FormatError') return previewMessages.corrupt;
        return previewMessages.render;
    }}

    function viewerSize() {{
        var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
        var pane = document.getElementById('verify-pdf-pane-' + fid);
        var left = document.getElementById('verification-left');
        var width = wrapper && wrapper.clientWidth ? wrapper.clientWidth : 0;
        var height = wrapper && wrapper.clientHeight ? wrapper.clientHeight : 0;
        if (width < 240 && pane && pane.clientWidth) width = Math.max(width, pane.clientWidth);
        if (width < 240 && left && left.clientWidth) width = Math.max(width, left.clientWidth);
        if (height < 240 && pane && pane.clientHeight) height = Math.max(height, pane.clientHeight - 56);
        if (height < 240 && left && left.clientHeight) height = Math.max(height, left.clientHeight - 56);
        if (width < 240) width = 600;
        if (height < 240) height = 800;
        return {{
            width: Math.max(width - 32, 240),
            height: Math.max(height - 32, 320)
        }};
    }}

    function resizeToContainer(renderAfter) {{
        if (!pdfDoc) return Promise.resolve();
        return pdfDoc.getPage(currentPage).then(function(page) {{
            var natural = page.getViewport({{ scale: 1.0 }});
            var size = viewerSize();
            var nextFitScale = size.width / natural.width;
            fitScale = Math.max(nextFitScale, 0.1);
            if (renderAfter) renderPage(currentPage);
        }}).catch(function() {{
            if (renderAfter) renderPage(currentPage);
        }});
    }}

    function updateZoomLabel() {{
        var el = document.getElementById('pdf-zoom-level-' + fid);
        if (el) el.textContent = Math.round(zoomFactor * 100) + '%';
    }}

    function renderPage(num) {{
        if (!pdfDoc) return;
        if (rendering) {{ setTimeout(function() {{ renderPage(num); }}, 50); return; }}
        if (!Number.isFinite(num)) num = 1;
        num = Math.max(1, Math.min(num, pdfDoc.numPages || num));
        currentPage = num;
        rendering = true;
        pdfDoc.getPage(num).then(function(page) {{
            var canvas = document.getElementById('pdf-canvas-' + fid);
            if (!canvas) {{ rendering = false; return; }}
            var ctx = canvas.getContext('2d');
            // Render at display scale x dpr for crisp HiDPI output
            var scale = getScale() * dpr;
            var viewport = page.getViewport({{ scale: scale }});
            canvas.width = viewport.width;
            canvas.height = viewport.height;
            // CSS size = visual size (without dpr factor)
            canvas.style.width  = Math.round(viewport.width  / dpr) + 'px';
            canvas.style.height = Math.round(viewport.height / dpr) + 'px';
            return page.render({{ canvasContext: ctx, viewport: viewport }}).promise.then(function() {{
                rendering = false;
                var inputEl = document.getElementById('pdf-page-input-' + fid);
                if (inputEl) {{
                    inputEl.value = String(num);
                    if (pdfDoc && pdfDoc.numPages) inputEl.max = String(pdfDoc.numPages);
                }}
                if (window.syncBatchDetectedSegmentForPage) {{
                    window.syncBatchDetectedSegmentForPage(fid, num);
                }}
                updateZoomLabel();
                setPreviewState('ready');
            }});
        }}).catch(function(err) {{
            rendering = false;
            setPreviewState('error', previewErrorMessage(err));
        }});
    }}

    function ensurePdfLoaded() {{
        if (pdfDoc) return Promise.resolve(pdfDoc);
        if (loadPromise) return loadPromise;
        setPreviewState('loading', previewMessages.loading);
        if (
            !pane ||
            String(pane.getAttribute('data-pdf-file-id') || '') !== String(fid) ||
            pane.getAttribute('data-pdf-url') !== pdfUrl
        ) {{
            var identityError = new Error(previewMessages.runtime);
            identityError.name = 'PdfIdentityError';
            setPreviewState('error', previewMessages.runtime);
            return Promise.reject(identityError);
        }}
        if (typeof pdfjsLib === 'undefined') {{
            var runtimeError = new Error(previewMessages.runtime);
            runtimeError.name = 'PdfJsRuntimeError';
            setPreviewState('error', previewMessages.runtime);
            return Promise.reject(runtimeError);
        }}
        pdfjsLib.GlobalWorkerOptions.workerSrc =
            'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
        loadPromise = pdfjsLib.getDocument(pdfUrl).promise.then(function(pdf) {{
            pdfDoc = pdf;
            var pageCountEl = document.getElementById('pdf-page-count-' + fid);
            if (pageCountEl) pageCountEl.textContent = pdf.numPages;
            var pageInputEl = document.getElementById('pdf-page-input-' + fid);
            if (pageInputEl) pageInputEl.max = String(pdf.numPages);
            return pdf;
        }}).catch(function(err) {{
            loadPromise = null;
            setPreviewState('error', previewErrorMessage(err));
            throw err;
        }});
        return loadPromise;
    }}

    function initViewer() {{
        return ensurePdfLoaded().then(function() {{
            return resizeToContainer(false).then(function() {{ renderPage(currentPage); }});
        }}).catch(function(err) {{
            setPreviewState('error', previewErrorMessage(err));
            return null;
        }});
    }}

    function retryViewer() {{
        if (pdfDoc && typeof pdfDoc.destroy === 'function') pdfDoc.destroy();
        pdfDoc = null;
        loadPromise = null;
        rendering = false;
        setPreviewState('loading', previewMessages.loading);
        return initViewer();
    }}

    function activateViewer() {{
        window.__pendingPdfActivations = window.__pendingPdfActivations || {{}};
        delete window.__pendingPdfActivations[String(fid)];
        requestAnimationFrame(function() {{ initViewer(); }});
    }}

    // Register this viewer instance
    window.__pdfViewers[fid] = {{
        init:     function() {{ initViewer(); }},
        retry:    function() {{ return retryViewer(); }},
        resizeToContainer: function(renderAfter) {{ resizeToContainer(Boolean(renderAfter)); }},
        zoomIn:   function() {{ zoomFactor = Math.min(+(zoomFactor + 0.10).toFixed(2), 5.0); updateZoomLabel(); resizeToContainer(true); }},
        zoomOut:  function() {{ zoomFactor = Math.max(+(zoomFactor - 0.10).toFixed(2), 0.10); updateZoomLabel(); resizeToContainer(true); }},
        prevPage: function() {{ if (currentPage > 1) {{ currentPage--; renderPage(currentPage); }} }},
        nextPage: function() {{ if (pdfDoc && currentPage < pdfDoc.numPages) {{ currentPage++; renderPage(currentPage); }} }},
        jumpToPage: function(pageNum) {{
            var target = parseInt(pageNum, 10);
            if (!Number.isFinite(target) || target < 1) return;
            currentPage = pdfDoc ? Math.min(target, pdfDoc.numPages) : target;
            if (pdfDoc) renderPage(currentPage);
            else initViewer();
        }}
    }};

    document.addEventListener('batch:pdf-activate', function(event) {{
        var activeFileId = event && event.detail ? event.detail.fileId : '';
        if (String(activeFileId) === String(fid)) activateViewer();
    }});
    if (window.__pendingPdfActivations && window.__pendingPdfActivations[String(fid)]) {{
        activateViewer();
    }} else if (pane && pane.classList.contains('is-active') && pane.getAttribute('aria-hidden') === 'false') {{
        activateViewer();
    }}
}})();

// Single persistent delegation handler — registered once globally.
if (!window.__pdfClickHandlerRegistered) {{
    window.__pdfClickHandlerRegistered = true;
    document.addEventListener('click', function(e) {{
        var btn = e.target.closest('[data-action="zoom-in"],[data-action="zoom-out"],[data-action="prev-page"],[data-action="next-page"],[data-action="jump-page"],[data-action="retry-pdf"]');
        if (!btn) return;
        var fid = parseInt(btn.getAttribute('data-file-id'));
        var viewer = window.__pdfViewers && window.__pdfViewers[fid];
        if (!viewer) return;
        var action = btn.getAttribute('data-action');
        if (action === 'zoom-in') viewer.zoomIn();
        else if (action === 'zoom-out') viewer.zoomOut();
        else if (action === 'prev-page') viewer.prevPage();
        else if (action === 'next-page') viewer.nextPage();
        else if (action === 'jump-page') viewer.jumpToPage(btn.getAttribute('data-page'));
        else if (action === 'retry-pdf') viewer.retry();
    }}, false);
}}

if (!window.__pdfPageInputHandlerRegistered) {{
    window.__pdfPageInputHandlerRegistered = true;
    document.addEventListener('input', function(e) {{
        var input = e.target && e.target.closest('[data-action="jump-page-input"]');
        if (!input) return;
        var clean = String(input.value || '').replace(/[^0-9]/g, '');
        if (input.value !== clean) input.value = clean;
    }}, false);
    document.addEventListener('change', function(e) {{
        var input = e.target && e.target.closest('[data-action="jump-page-input"]');
        if (!input) return;
        var fid = parseInt(input.getAttribute('data-file-id'));
        var viewer = window.__pdfViewers && window.__pdfViewers[fid];
        if (viewer) viewer.jumpToPage(input.value);
    }}, false);
    document.addEventListener('keydown', function(e) {{
        var input = e.target && e.target.closest('[data-action="jump-page-input"]');
        if (!input || e.key !== 'Enter') return;
        e.preventDefault();
        var fid = parseInt(input.getAttribute('data-file-id'));
        var viewer = window.__pdfViewers && window.__pdfViewers[fid];
        if (viewer) viewer.jumpToPage(input.value);
    }}, false);
}}

if (!window.__pdfResizeHandlerRegistered) {{
    window.__pdfResizeHandlerRegistered = true;
    var pdfResizeTimer = null;
    window.addEventListener('resize', function() {{
        clearTimeout(pdfResizeTimer);
        pdfResizeTimer = setTimeout(function() {{
            var activePane = document.querySelector('.verify-pdf-pane.is-active');
            if (!activePane || !activePane.id) return;
            var fid = parseInt(activePane.id.replace('verify-pdf-pane-', ''), 10);
            var viewer = window.__pdfViewers && window.__pdfViewers[fid];
            if (viewer && typeof viewer.resizeToContainer === 'function') viewer.resizeToContainer(true);
        }}, 120);
    }});
}}

// Drag-to-pan — registered once per file-id.
window.__pdfDragHandlers = window.__pdfDragHandlers || {{}};
if (!window.__pdfDragHandlers[{fid}]) {{
    window.__pdfDragHandlers[{fid}] = true;
    (function() {{
        var fid = {fid};
        var innerId = 'pdf-canvas-inner-' + fid;
        var isDragging = false;
        var dragStartX = 0, dragStartY = 0;
        var scrollLeftStart = 0, scrollTopStart = 0;

        document.addEventListener('mousedown', function(e) {{
            var el = e.target.closest('#' + innerId);
            if (!el) return;
            var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
            if (!wrapper) return;
            isDragging = true;
            dragStartX = e.clientX;
            dragStartY = e.clientY;
            scrollLeftStart = wrapper.scrollLeft;
            scrollTopStart = wrapper.scrollTop;
            e.preventDefault();
        }}, false);

        document.addEventListener('mousemove', function(e) {{
            if (!isDragging) return;
            var dx = dragStartX - e.clientX;
            var dy = dragStartY - e.clientY;
            var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
            if (wrapper) {{ wrapper.scrollLeft = scrollLeftStart + dx; wrapper.scrollTop = scrollTopStart + dy; }}
        }}, false);

        document.addEventListener('mouseup', function() {{ isDragging = false; }}, false);
        document.addEventListener('mouseleave', function() {{ isDragging = false; }}, false);
    }})();
}}
}}
"""),
                cls=f"pdf-viewer-wrapper {pane_cls}",
                id=f"verify-pdf-pane-{fid}",
                hidden=None if is_active_pane else "hidden",
                aria_hidden="false" if is_active_pane else "true",
                data_pdf_pane="true",
                data_pdf_file_id=str(fid),
                data_pdf_url=pdf_url,
                data_pdf_message_loading=t("batch.pdf_preview_loading"),
                data_pdf_message_not_found=t("batch.pdf_preview_not_found"),
                data_pdf_message_unauthorized=t("batch.pdf_preview_unauthorized"),
                data_pdf_message_corrupt=t("batch.pdf_preview_corrupt"),
                data_pdf_message_runtime=t("batch.pdf_preview_runtime_error"),
                data_pdf_message_render=t("batch.pdf_preview_render_error"),
            )
        else:
            pane = Div(
                Img(
                    src=f"/batch/file/{fid}/stream",
                    style="max-width: 100%; max-height: 100%; object-fit: contain;",
                ),
                cls=f"d-flex justify-content-center align-items-center h-100 {pane_cls}",
                id=f"verify-pdf-pane-{fid}",
                hidden=None if is_active_pane else "hidden",
                aria_hidden="false" if is_active_pane else "true",
                data_pdf_pane="true",
            )
        pdf_panes.append(pane)

    ocr_text = extracted_text or ""
    confirm_label = t("ocr.confirm_next")
    active_document_label = t("ocr.document_select_option").format(
        current=display_active_index + 1,
        total=len(display_files),
        filename=active_file["filename"],
    )
    incoming_review_state = {
        str(file_id): dict((review_state or {}).get(file_id, {}))
        for file_record in files
        if (file_id := _file_record_value(file_record, "id")) is not None
    }
    packet_identity = [
        {
            "id": _file_record_value(file_record, "id"),
            "evidence_id": _file_record_value(file_record, "evidence_id", ""),
            "created_at": _file_record_value(file_record, "created_at", ""),
            "checksum": _file_record_value(file_record, "checksum_sha256", ""),
        }
        for file_record in files
    ]
    packet_review_key = hashlib.sha256(
        json.dumps(
            [session_id, packet_identity],
            ensure_ascii=True,
            sort_keys=True,
            default=str,
        ).encode("utf-8")
    ).hexdigest()[:20]
    packet_state_script = f"""
(function() {{
    var incomingPacketKey = {json.dumps(packet_review_key)};
    var incomingReviewState = {json.dumps(incoming_review_state, sort_keys=True)};
    if (window.__batchOcrReviewPacketKey !== incomingPacketKey) {{
        window.__batchOcrReviewPacketKey = incomingPacketKey;
        window.__batchReviewFieldCache = incomingReviewState;
        window.__batchOcrConfirmedDocumentIds = {{}};
        return;
    }}
    window.__batchReviewFieldCache = window.__batchReviewFieldCache || {{}};
    Object.keys(incomingReviewState).forEach(function(fileId) {{
        window.__batchReviewFieldCache[fileId] = Object.assign(
            {{}},
            incomingReviewState[fileId] || {{}},
            window.__batchReviewFieldCache[fileId] || {{}}
        );
    }});
}})();
"""

    return Div(
        Script(packet_state_script),
        Form(
            Textarea(
                revision_snapshot_json,
                name="draft_review_revisions_json",
                id="draft-review-revisions-json",
                style="display:none;",
                aria_hidden="true",
            ),
            Div(
                Div(
                    Div(
                        Div(
                            Input(
                                type="hidden",
                                id="vibe-verify-document-input",
                                value=str(active_file["id"]),
                            ),
                            Button(
                                Span(
                                    cls=(
                                        "vibe-document-status-icon confirmed"
                                        if active_file["id"] in confirmed_ids
                                        else "vibe-document-status-icon pending"
                                    ),
                                    id="vibe-verify-document-current-status",
                                    aria_hidden="true",
                                ),
                                Span(
                                    active_document_label,
                                    cls="vibe-verify-document-current",
                                    id="vibe-verify-document-current",
                                ),
                                I(cls="bi bi-chevron-down vibe-verify-document-chevron", aria_hidden="true"),
                                id="vibe-verify-document-trigger",
                                cls="vibe-verify-document-select",
                                type="button",
                                data_bs_toggle="dropdown",
                                aria_expanded="false",
                                aria_label=t("ocr.document_selector_label"),
                            ),
                            Div(
                                *[
                                    Button(
                                        Span(
                                            cls=(
                                                "vibe-document-status-icon confirmed"
                                                if f["id"] in confirmed_ids
                                                else "vibe-document-status-icon pending"
                                            ),
                                            aria_hidden="true",
                                        ),
                                        Span(
                                            (
                                                t("ocr.document_confirmed")
                                                if f["id"] in confirmed_ids
                                                else t("ocr.document_pending")
                                            ),
                                            cls="visually-hidden",
                                            data_status_label="true",
                                        ),
                                        Span(
                                            t("ocr.document_select_option").format(
                                                current=idx + 1,
                                                total=len(display_files),
                                                filename=f["filename"],
                                            ),
                                            cls="vibe-verify-document-option-text",
                                        ),
                                        type="button",
                                        cls=(
                                            "dropdown-item vibe-verify-document-option "
                                            + ("confirmed" if f["id"] in confirmed_ids else "pending")
                                            + (" active" if f["id"] == active_file_id else "")
                                        ),
                                        data_batch_ocr_doc_option="true",
                                        data_file_id=str(f["id"]),
                                        data_index=str(idx + 1),
                                        data_total=str(len(display_files)),
                                        data_filename=f["filename"],
                                        data_upload_primary=(
                                            "true" if bool(f.get("is_primary")) else None
                                        ),
                                        data_label=t("ocr.document_select_option").format(
                                            current=idx + 1,
                                            total=len(display_files),
                                            filename=f["filename"],
                                        ),
                                        data_review_status=(
                                            "confirmed" if f["id"] in confirmed_ids else "pending"
                                        ),
                                        onclick="window.switchVerifyDocumentOption && window.switchVerifyDocumentOption(this)",
                                    )
                                    for idx, f in enumerate(display_files)
                                ],
                                id="vibe-verify-document-menu",
                                cls="dropdown-menu vibe-verify-document-menu",
                                role="menu",
                            ),
                            cls="dropdown vibe-verify-document-dropdown",
                        ),
                        Div(
                            Button(
                                t("ocr.side_by_side"),
                                type="button",
                                cls="seg-btn active",
                                onclick="(function(btn){window.cacheBatchReviewFields&&window.cacheBatchReviewFields();window.__batchVerifyMode='side-by-side';btn.closest('.segmented-control').querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');window.applyBatchVerifyMode&&window.applyBatchVerifyMode('side-by-side');})(this)",
                            ),
                            Button(
                                t("ocr.doc_only"),
                                type="button",
                                cls="seg-btn",
                                onclick="(function(btn){window.cacheBatchReviewFields&&window.cacheBatchReviewFields();window.__batchVerifyMode='doc-only';btn.closest('.segmented-control').querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');window.applyBatchVerifyMode&&window.applyBatchVerifyMode('doc-only');})(this)",
                            ),
                            cls="segmented-control",
                        ),
                        cls="vibe-verify-header-controls",
                    ),
                    Div(
                        _ocr_draft_save_status(),
                        Button(
                            I(cls="bi bi-check-circle me-2", data_batch_ocr_confirm_icon="true"),
                            Span(confirm_label, id="batch-ocr-confirm-text"),
                            id="batch-ocr-confirm-btn",
                            type="button",
                            data_confirm_template=t("ocr.confirm_document"),
                            data_confirm_next_label=t("ocr.confirm_next"),
                            data_complete_label=t("ocr.complete_review"),
                            data_finish_count_template=t("ocr.finish_review_count"),
                            data_pending_label=t("ocr.document_pending"),
                            data_confirmed_label=t("ocr.document_confirmed"),
                            data_approved_label=t("table.approved"),
                            onclick="return window.handleBatchOcrReviewSubmit ? window.handleBatchOcrReviewSubmit(event) : true",
                            cls="vibe-btn-action fw-semibold",
                        ),
                        cls="vibe-verify-action-group",
                    ),
                    Button(
                        I(cls="bi bi-check2-all me-2"),
                        t("ocr.confirm_safe_supporting").format(
                            count=len(batch_confirmable_file_ids or set())
                        ),
                        type="button",
                        cls="btn btn-outline-primary",
                        hx_post="/batch/ocr/confirm-safe-supporting",
                        hx_target="#batch-view",
                        hx_swap="innerHTML",
                        title=t("ocr.confirm_safe_supporting_help"),
                    )
                    if batch_confirmable_file_ids
                    else None,
                    cls="vibe-verify-sticky-header",
                ),
                cls="verification-header",
            ),
            Div(
                I(cls="bi bi-exclamation-circle-fill", aria_hidden="true"),
                Span(id="batch-ocr-submit-error-message"),
                Button(
                    t("ocr.open_role_conflict_document"),
                    type="button",
                    id="batch-ocr-submit-error-open-document",
                    cls="vibe-role-conflict-action",
                    hidden="hidden",
                    onclick="window.openBatchOcrRoleConflictDocument&&window.openBatchOcrRoleConflictDocument()",
                ),
                id="batch-ocr-submit-error",
                cls="alert alert-danger d-flex align-items-center gap-2 mx-4 mt-3 mb-0",
                role="alert",
                aria_live="assertive",
                hidden="hidden",
                data_generic_message=t("ocr.final_submit_error"),
                data_draft_conflict_message=t("ocr.final_submit_draft_conflict"),
                data_role_conflict_message=t("ocr.final_submit_role_conflict"),
                data_role_missing_message=t("ocr.final_submit_primary_missing"),
                data_role_multiple_message=t("ocr.final_submit_primary_multiple"),
                data_role_mismatch_message=t("ocr.final_submit_role_mismatch"),
            ),
            # Split View — left holds all pre-rendered PDF panes; JS shows/hides them
            # instantly on tab click. Only the right (OCR text) panel is swapped via HTMX.
            Div(
                Div(*pdf_panes, cls="verification-left", id="verification-left"),
                OcrTextPanel(
                    ocr_text,
                    filename=active_file["filename"],
                    file_id=active_file["id"],
                    evidence_bundle=evidence_bundle,
                    triage_result=triage_result,
                    page_results=page_results,
                    validation_report=validation_report,
                    file_is_primary=active_file_is_primary,
                    primary_file_selected_elsewhere=primary_file_selected_elsewhere,
                    review_state=review_state,
                    draft_revision=draft_revision,
                ),
                cls="verification-split",
                id="verification-split",
            ),
            hx_post="/batch/process/confirmed",
            hx_target="#batch-view",
            hx_swap="innerHTML",
            onsubmit="return window.handleBatchOcrReviewSubmit ? window.handleBatchOcrReviewSubmit(event) : true",
            cls="verification-container animate-in workflow-content",
            id="verification-container",
        ),
        Script(
            "(function(){"
            f"window.__batchOcrConfirmedDocumentIds={json.dumps({str(fid): True for fid in confirmed_ids})};"
            "if(window.mergeBatchOcrConfirmedIntoReviewCache) window.mergeBatchOcrConfirmedIntoReviewCache();"
            "if(window.syncBatchOcrConfirmedState) window.syncBatchOcrConfirmedState();"
            "})();"
        ),
        Script(
            "requestAnimationFrame(function(){"
            f"if(window.switchVerifyTab) window.switchVerifyTab({active_file['id']}, {display_active_index + 1}, {len(display_files)});"
            "});"
        ),
        cls="batch-verify-fragment",
    )


def _file_record_value(file_record: object, key: str, default: object = None) -> object:
    """Return a value from a batch file row or mapping-like test double."""

    getter = getattr(file_record, "get", None)
    if callable(getter):
        return getter(key, default)
    return getattr(file_record, key, default)


def _file_record_id(file_record: object) -> int | None:
    """Return a batch file ID when it can be parsed."""

    try:
        return int(_file_record_value(file_record, "id"))
    except (TypeError, ValueError):
        return None


def _ocr_progress_file_views(
    files: Sequence[object],
    completed_file_ids: set[int],
    current_file_id: int | None,
    execution_states: dict[int, OcrFileExecutionState] | None = None,
) -> tuple[OcrProgressFileView, ...]:
    """Build file rows for the determinate OCR progress card."""

    active_file_id = current_file_id
    if active_file_id is None:
        for file_record in files:
            file_id = _file_record_id(file_record)
            if file_id is not None and file_id not in completed_file_ids:
                active_file_id = file_id
                break

    views: list[OcrProgressFileView] = []
    for file_record in files:
        file_id = _file_record_id(file_record)
        if file_id is None:
            continue
        filename = str(_file_record_value(file_record, "filename", "") or "")
        execution_state = (execution_states or {}).get(file_id)
        if execution_state is not None:
            state_mapping: dict[OcrExecutionStatus, OcrProgressStatus] = {
                OcrExecutionStatus.QUEUED: "queued",
                OcrExecutionStatus.RUNNING: "processing",
                OcrExecutionStatus.RETRYING: "retrying",
                OcrExecutionStatus.COMPLETED: "completed",
                OcrExecutionStatus.FAILED: "failed",
                OcrExecutionStatus.TIMED_OUT: "timed_out",
            }
            status = state_mapping[execution_state.status]
        elif file_id in completed_file_ids:
            status: OcrProgressStatus = "completed"
        elif file_id == active_file_id:
            status = "processing"
        else:
            status = "queued"
        views.append(
            OcrProgressFileView(
                file_id=file_id,
                filename=filename or f"document-{file_id}",
                status=status,
            )
        )
    return tuple(views)


def _visible_ocr_progress_files(
    file_views: Sequence[OcrProgressFileView],
    *,
    limit: int = 5,
) -> tuple[OcrProgressFileView, ...]:
    """Return a compact progress window that keeps the active file visible."""

    if len(file_views) <= limit:
        return tuple(file_views)
    active_index = next(
        (
            index
            for index, file_view in enumerate(file_views)
            if file_view.status == "processing"
        ),
        min(
            sum(1 for file_view in file_views if file_view.status == "completed"),
            len(file_views) - 1,
        ),
    )
    start = max(0, min(active_index - 2, len(file_views) - limit))
    return tuple(file_views[start : start + limit])


def _ocr_progress_file_row(file_view: OcrProgressFileView) -> object:
    """Render one document row inside the OCR progress card."""

    if file_view.status == "completed":
        marker = I(cls="bi bi-check-lg vibe-ocr-progress-check", aria_hidden="true")
        status_label = t("ocr.progress_status_extracted")
    elif file_view.status == "processing":
        marker = Span(cls="vibe-ocr-progress-mini-spinner", aria_hidden="true")
        status_label = t("ocr.progress_status_scanning")
    elif file_view.status == "retrying":
        marker = I(cls="bi bi-arrow-repeat", aria_hidden="true")
        status_label = t("ocr.progress_status_retrying")
    elif file_view.status == "failed":
        marker = I(cls="bi bi-exclamation-triangle", aria_hidden="true")
        status_label = t("ocr.progress_status_failed")
    elif file_view.status == "timed_out":
        marker = I(cls="bi bi-clock-history", aria_hidden="true")
        status_label = t("ocr.progress_status_timed_out")
    else:
        marker = Span(cls="vibe-ocr-progress-dot", aria_hidden="true")
        status_label = t("ocr.progress_status_queued")

    return Div(
        Div(
            Span(
                marker,
                cls="vibe-ocr-progress-marker",
                data_ocr_progress_marker="true",
            ),
            Span(file_view.filename, cls="vibe-ocr-progress-filename"),
            cls="vibe-ocr-progress-file-main",
        ),
        Span(status_label, cls="vibe-ocr-progress-file-status"),
        cls=f"vibe-ocr-progress-file is-{file_view.status}",
        data_ocr_progress_file_id=str(file_view.file_id),
    )


def OcrLoadingContainer(
    files: Sequence[object] | None = None,
    completed_file_ids: set[int] | None = None,
    current_file_id: int | None = None,
    execution_states: dict[int, OcrFileExecutionState] | None = None,
) -> object:
    """Render the determinate OCR queue loader.

    Args:
        files: Uploaded OCR-supported file rows in processing order.
        completed_file_ids: File IDs already present in the OCR cache.
        current_file_id: File ID currently being processed by the next poll.

    Returns:
        OCR progress fragment plus the out-of-band workflow header update.
    """

    file_views = _ocr_progress_file_views(
        tuple(files or ()),
        completed_file_ids or set(),
        current_file_id,
        execution_states,
    )
    visible_file_views = _visible_ocr_progress_files(file_views)
    total_files = len(file_views)
    completed_count = sum(1 for file_view in file_views if file_view.status == "completed")
    progress_pct = round((completed_count / total_files) * 100) if total_files else 0
    title = (
        t("ocr.progress_title_one").format(total=total_files)
        if total_files == 1
        else t("ocr.progress_title").format(total=total_files)
        if total_files
        else t("ocr.running_short")
    )
    counter = (
        t("ocr.progress_counter").format(completed=completed_count, total=total_files)
        if total_files
        else t("ocr.progress_pending")
    )
    progress_labels_json = json.dumps(
        {
            "queued": t("ocr.progress_status_queued"),
            "running": t("ocr.progress_status_scanning"),
            "retrying": t("ocr.progress_status_retrying"),
            "completed": t("ocr.progress_status_extracted"),
            "failed": t("ocr.progress_status_failed"),
            "timed_out": t("ocr.progress_status_timed_out"),
        }
    )

    return (
        Div(
            Div(
                H2(title, cls="vibe-ocr-progress-title"),
                Div(
                    Span(counter, cls="vibe-ocr-progress-counter", id="ocr-progress-counter"),
                    Span(f"{progress_pct}%", cls="vibe-ocr-progress-percent", id="ocr-progress-percent"),
                    cls="vibe-ocr-progress-meta",
                ),
                Div(
                    Div(cls="vibe-ocr-progress-fill", style=f"width: {progress_pct}%", id="ocr-progress-fill"),
                    cls="vibe-ocr-progress-track",
                    role="progressbar",
                    aria_valuemin="0",
                    aria_valuemax="100",
                    aria_valuenow=str(progress_pct),
                    aria_label=title,
                ),
                Div(
                    *(_ocr_progress_file_row(file_view) for file_view in visible_file_views),
                    cls="vibe-ocr-progress-list",
                )
                if visible_file_views
                else P(t("ocr.running"), cls="vibe-ocr-progress-empty"),
                cls="vibe-ocr-progress-card",
                aria_live="polite",
            ),
            Div(
                Button(
                    t("btn.try_again"),
                    type="button",
                    cls="btn btn-primary",
                    hx_post="/batch/ocr/retry",
                    hx_target="#batch-view",
                    hx_swap="innerHTML",
                ),
                Button(
                    t("ocr.continue_manual_review"),
                    type="button",
                    cls="btn btn-outline-secondary",
                    hx_get="/batch/ocr/run",
                    hx_target="#batch-view",
                    hx_swap="innerHTML",
                ),
                id="ocr-progress-failure-actions",
                cls="d-none justify-content-center gap-2 mt-3",
            ),
            id="upload-progress-container",
            hx_target="#batch-view",
            hx_swap="innerHTML",
            hx_sync="this:drop",
        ),
        Script(
            """
(function() {
    if (window.__batchOcrEventSource) window.__batchOcrEventSource.close();
    var source = new EventSource('/batch/ocr/events');
    window.__batchOcrEventSource = source;
    var labels = __OCR_PROGRESS_LABELS__;
    function uiStatus(status) {
        if (status === 'running') return 'processing';
        return status;
    }
    function syncFileMarker(row, status) {
        var marker = row.querySelector('[data-ocr-progress-marker="true"]');
        if (!marker) return;
        marker.replaceChildren();
        var node = document.createElement(status === 'running' || status === 'queued' ? 'span' : 'i');
        if (status === 'running') node.className = 'vibe-ocr-progress-mini-spinner';
        else if (status === 'completed') node.className = 'bi bi-check-lg vibe-ocr-progress-check';
        else if (status === 'retrying') node.className = 'bi bi-arrow-repeat';
        else if (status === 'failed') node.className = 'bi bi-exclamation-triangle';
        else if (status === 'timed_out') node.className = 'bi bi-clock-history';
        else node.className = 'vibe-ocr-progress-dot';
        node.setAttribute('aria-hidden', 'true');
        marker.appendChild(node);
    }
    source.addEventListener('ocr_progress', function(event) {
        var data = JSON.parse(event.data || '{}');
        var counter = document.getElementById('ocr-progress-counter');
        var percent = document.getElementById('ocr-progress-percent');
        var fill = document.getElementById('ocr-progress-fill');
        if (counter) counter.textContent = String(data.completed || 0) + ' / ' + String(data.total || 0);
        if (percent) percent.textContent = String(data.percent || 0) + '%';
        if (fill) fill.style.width = String(data.percent || 0) + '%';
        (data.files || []).forEach(function(fileState) {
            var row = document.querySelector('[data-ocr-progress-file-id="' + fileState.file_id + '"]');
            if (!row) return;
            row.className = 'vibe-ocr-progress-file is-' + uiStatus(fileState.status);
            syncFileMarker(row, fileState.status);
            var statusLabel = row.querySelector('.vibe-ocr-progress-file-status');
            if (statusLabel) statusLabel.textContent = labels[fileState.status] || fileState.status;
        });
        if (!data.terminal) return;
        source.close();
        if (data.has_failures) {
            var actions = document.getElementById('ocr-progress-failure-actions');
            if (actions) actions.className = 'd-flex justify-content-center gap-2 mt-3';
            return;
        }
        fetch('/batch/ocr/run', {headers: {'HX-Request': 'true'}})
            .then(function(response) { return response.text(); })
            .then(function(html) {
                var target = document.getElementById('batch-view');
                if (target) target.innerHTML = html;
                if (window.htmx && target) window.htmx.process(target);
            });
    });
    source.onerror = function() {
        if (source.readyState === EventSource.CLOSED) source.close();
    };
})();
"""
            .replace("__OCR_PROGRESS_LABELS__", progress_labels_json)
        ),
        Template(WorkflowHeader("verify")),
    )


def UploadProgressContainer(
    job_id,
    progress=0,
    status_text="Starting...",
    completed=False,
    success=False,
    failed=False,
):
    """Vibe-styled processing screen with centered spinner and pulsing progress.

    When success=True: renders a green checkmark (Ticket 3.2) and auto-routes
    to the review table after 600 ms via HTMX load trigger.
    """
    if success:
        # Auto-route to the review table 600 ms after this element is inserted
        poll_attrs = {
            "hx_get": f"/batch/review/{job_id}",
            "hx_trigger": "load delay:600ms",
            "hx_target": "#batch-view",
            "hx_swap": "innerHTML",
        }
    elif not completed:
        poll_attrs = {
            "hx_get": f"/batch/status/{job_id}",
            "hx_trigger": "every 1s",
            "hx_swap": "outerHTML",
        }
    else:
        poll_attrs = {}

    # Icon: spinning circle while in-progress; static terminal icons on completion.
    if success:
        icon = I(cls="bi bi-check-circle-fill vibe-batch-success-icon")
        title = t("status.complete")
        title_style = "color: #166534;"
        fill_cls = "vibe-batch-progress-fill success"
        progress = 100
    elif failed:
        icon = None
        title = t("batch.unexpected_error_title")
        title_style = "color: #0F172A;"
        fill_cls = "vibe-batch-progress-fill error"
        progress = 100
        status_text = t("batch.processing_failed_user_message")
    else:
        icon = Div(cls="vibe-batch-spinner")
        title = t("status.processing_docs")
        title_style = ""
        fill_cls = (
            "vibe-batch-progress-fill animated"
            if not completed
            else "vibe-batch-progress-fill"
        )

    return Div(
        Div(
            icon,
            H3(title, cls="h4 font-semibold mb-2", style=title_style),
            P(status_text, cls="text-slate-500 mb-0"),
            Button(
                t("btn.try_again"),
                type="button",
                cls=(
                    "vibe-batch-error-retry-btn mt-4 bg-blue-600 text-white "
                    "px-4 py-2 rounded-md"
                ),
                onclick="window.location.reload()",
            )
            if failed
            else Div(
                Div(cls=fill_cls, style=f"width: {progress}%"),
                cls="vibe-batch-progress-track",
            ),
            # animate-in intentionally omitted — it re-fires on every poll swap
            # and causes a visible flicker (Ticket 3.1).
            cls=f"vibe-batch-processing-card{' failed' if failed else ''}",
        ),
        id="upload-progress-container",
        **poll_attrs,
    )


def _file_size_label(value: object) -> str:
    """Return a compact file-size label for the queue row.

    Args:
        value: Raw byte count from the batch file row.

    Returns:
        Human-readable file size.
    """

    if value is None or value == "":
        return t("upload.size_pending")
    try:
        size = int(value)
    except (TypeError, ValueError):
        return t("upload.size_pending")
    if size <= 0:
        return t("upload.size_empty")
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def _file_size_class(value: object) -> str:
    """Return the file-size metadata class for queue rows.

    Args:
        value: Raw byte count from the batch file row.

    Returns:
        CSS class for normal, pending, or empty-file size state.
    """

    if value is None or value == "":
        return "file-size file-size-pending"
    try:
        size = int(value)
    except (TypeError, ValueError):
        return "file-size file-size-pending"
    return "file-size file-size-error" if size <= 0 else "file-size"


def _source_type_label(value: object) -> str:
    """Return a user-facing declaration source label.

    Args:
        value: Stored declaration source type.

    Returns:
        Human-readable label for reviewers.
    """

    labels: dict[str, str] = {
        "invoice": t("upload.source_invoice"),
        "packing_list": t("upload.source_packing_list"),
        "transport_document": t("upload.source_transport_document"),
        "certificate": t("upload.source_certificate"),
        "supplier_declaration": t("upload.source_supplier_declaration"),
        "bom": "BOM",
        "catalog_spreadsheet": t("upload.source_catalog"),
        "product_master": t("upload.source_product_master"),
        "other": t("upload.type_not_detected"),
    }
    return labels.get(str(value or "other"), t("upload.type_not_detected"))


def _lineage_json_field(row: object, field_name: str) -> str:
    """Read one display-safe value from stored immutable lineage JSON.

    Args:
        row: Batch file row with optional immutable_lineage_json.
        field_name: Lineage field to extract.

    Returns:
        String value suitable for reviewer-facing metadata.
    """

    raw = row.get("immutable_lineage_json") if hasattr(row, "get") else ""
    if not raw:
        return ""
    try:
        payload = json.loads(str(raw))
    except json.JSONDecodeError:
        return ""
    value = payload.get(field_name)
    return "" if value is None else str(value)


def _captured_at_label(value: str) -> str:
    """Return a compact captured-at label for queue metadata.

    Args:
        value: ISO timestamp from immutable lineage JSON.

    Returns:
        Human-readable captured timestamp.
    """

    return value[:19].replace("T", " ") if value else ""


def FileQueueItem(f):
    """Component for a single file in the queue."""
    icon = get_file_icon(f["filename"])
    is_primary = f["is_primary"]
    source_type = _source_type_label(f.get("source_type"))
    file_id = f["id"]

    badge_cls = "file-badge-primary" if is_primary else "file-badge-supporting"
    badge_text = (
        t("upload.primary_invoice") if is_primary else t("upload.supporting_doc")
    )

    return Div(
        Div(
            Div(I(cls=icon), cls="file-icon"),
            Div(
                Div(f["filename"], cls="file-name"),
                Div(
                    Span(badge_text, cls=f"file-badge {badge_cls} me-2"),
                    Span(source_type, cls="file-badge file-badge-source me-2"),
                    Span(_file_size_label(f.get("size_bytes")), cls=_file_size_class(f.get("size_bytes"))),
                    cls="d-flex align-items-center mt-1",
                ),
            ),
            cls="file-info",
        ),
        Div(
            Div(
                Button(
                    t("upload.set_primary"),
                    cls="file-set-primary-btn",
                    type="button",
                    hx_post=f"/batch/file/{f['id']}/primary",
                    hx_target="#file-queue-list",
                    hx_swap="outerHTML",
                ),
                cls="d-flex align-items-center",
            )
            if not is_primary
            else None,
            Button(
                I(cls="bi bi-x", style="font-size: 1rem;"),
                cls="file-delete-btn",
                type="button",
                hx_delete=f"/batch/file/{file_id}/delete",
                hx_target=f"#file-item-{file_id}",
                hx_swap="delete",
                onclick=(
                    "var row=this.closest('.file-item');"
                    "if(row){row.classList.add('file-item-removing');row.setAttribute('aria-busy','true');}"
                ),
            ),
            cls="file-actions",
        ),
        cls="file-item",
        id=f"file-item-{file_id}",
    )


def BatchOriginControls(trade_direction: str = "import") -> object:
    """Controls for reviewing optional batch preferential origin assumptions."""
    inherited_direction = trade_direction if trade_direction in {"import", "export"} else "import"

    def origin_mode_field(
        *,
        label: str,
        field_id: str,
        name: str,
        manual_placeholder: str,
    ) -> object:
        """Render one always-visible field whose edit state follows origin mode."""

        return Div(
            Label(label, fr=field_id, cls="upload-context-label"),
            P(
                t("batch.origin_field_auto_help"),
                cls="vibe-origin-field-helper",
                data_origin_mode_helper="true",
            ),
            Input(
                type="text",
                id=field_id,
                name=name,
                placeholder=t("batch.origin_auto_placeholder"),
                readonly=True,
                data_origin_mode_field="true",
                data_auto_placeholder=t("batch.origin_auto_placeholder"),
                data_manual_placeholder=manual_placeholder,
                cls="form-control vibe-origin-mode-field",
            ),
            cls="col-md-4",
        )

    preference_options = (
        (t("batch.preference_select"), ""),
        (t("batch.preference_none"), "none"),
        (t("batch.preference_claimed"), "claimed"),
    )
    origin_mode_script = (
        "(function(toggle){"
        "var auto=toggle.checked;"
        "document.querySelectorAll('#batch-regulatory-context-fields [data-origin-mode-field=\"true\"]').forEach(function(field){"
        "if(auto&&field.value){field.dataset.manualValue=field.value;}"
        "field.readOnly=auto;"
        "if(auto){field.value='';field.placeholder=field.dataset.autoPlaceholder;}"
        "else{field.value=field.dataset.manualValue||'';field.placeholder=field.dataset.manualPlaceholder;}"
        "});"
        "document.querySelectorAll('#batch-regulatory-context-fields [data-origin-mode-helper=\"true\"]').forEach(function(helper){"
        f"helper.textContent=auto?{json.dumps(t('batch.origin_field_auto_help'))}:{json.dumps(t('batch.origin_field_manual_help'))};"
        "});"
        "var copy=document.getElementById('batch-origin-auto-copy');"
        "var label=document.getElementById('batch-origin-status-label');"
        f"if(copy){{copy.textContent=auto?{json.dumps(t('batch.origin_auto_copy'))}:{json.dumps(t('batch.origin_manual_copy'))};}}"
        f"if(label){{label.textContent=auto?{json.dumps(t('batch.origin_auto_label'))}:{json.dumps(t('batch.origin_manual_label'))};}}"
        "})(this)"
    )

    return Div(
        Input(type="hidden", name="check_origin", value="true"),
        Div(
            H5(
                t("batch.regulatory_context_title"),
                cls="h6 fw-semibold text-slate-900 mb-1",
            ),
            P(t("batch.regulatory_context_copy"), cls="small text-slate-500 mb-3"),
            Div(
                Div(
                    Span(
                        t("batch.origin_auto_label"),
                        id="batch-origin-status-label",
                        cls="fw-semibold text-slate-900",
                    ),
                    P(
                        t("batch.origin_auto_copy"),
                        id="batch-origin-auto-copy",
                        cls="small text-slate-500 mb-0",
                    ),
                    cls="vibe-batch-origin-toggle-copy",
                ),
                Label(
                    Input(
                        type="checkbox",
                        id="batch-origin-auto-detect",
                        checked=True,
                        role="switch",
                        cls="vibe-origin-switch-input",
                        onchange=origin_mode_script,
                    ),
                    Span(cls="vibe-origin-switch-track"),
                    cls="vibe-origin-switch",
                    title=t("batch.origin_auto_label"),
                ),
                cls="vibe-batch-origin-toggle-row",
            ),
            cls="vibe-batch-origin-toggle-card mb-3",
            id="batch-origin-mode-box",
        ),
        Div(
            Div(
                Div(
                    Label(
                        t("batch.regulatory_effective_date"),
                        fr="regulatory-effective-date",
                        cls="upload-context-label",
                    ),
                    Input(
                        type="date",
                        id="regulatory-effective-date",
                        name="regulatory_effective_date",
                        cls="form-control",
                    ),
                    P(
                        t("batch.regulatory_effective_date_help"),
                        cls="vibe-inherited-helper",
                    ),
                    cls="col-md-4",
                ),
                Div(
                    Label(
                        t("batch.destination_country"),
                        fr="regulatory-destination-country",
                        cls="upload-context-label",
                    ),
                    Input(
                        type="text",
                        id="regulatory-destination-country",
                        name="regulatory_destination_country",
                        placeholder=t("batch.country_code_placeholder"),
                        cls="form-control",
                    ),
                    cls="col-md-4",
                ),
                Div(
                    Label(
                        t("batch.customs_procedure"),
                        fr="regulatory-customs-procedure",
                        cls="upload-context-label",
                    ),
                    Input(
                        type="text",
                        id="regulatory-customs-procedure",
                        name="customs_procedure",
                        placeholder="4000",
                        cls="form-control font-monospace",
                    ),
                    cls="col-md-4",
                ),
                origin_mode_field(
                    label=t("batch.origin_country_label"),
                    field_id="regulatory-origin-country",
                    name="regulatory_origin_country",
                    manual_placeholder=t("batch.origin_country_manual_placeholder"),
                ),
                Div(
                    Label(
                        t("batch.preference_claim"),
                        fr="regulatory-preference-claim-trigger",
                        cls="upload-context-label",
                    ),
                    P(
                        t("batch.preference_field_help"),
                        cls="vibe-origin-field-helper",
                    ),
                    Input(
                        type="hidden",
                        id="regulatory-preference-claim",
                        name="preference_claim",
                        value="",
                    ),
                    Div(
                        Button(
                            Span(
                                t("batch.preference_select"),
                                id="regulatory-preference-claim-label",
                            ),
                            I(cls="bi bi-chevron-down", aria_hidden="true"),
                            id="regulatory-preference-claim-trigger",
                            type="button",
                            cls="vibe-preference-trigger",
                            data_bs_toggle="dropdown",
                            aria_expanded="false",
                        ),
                        Div(
                            *[
                                Button(
                                    label,
                                    type="button",
                                    cls=(
                                        "dropdown-item vibe-preference-option active"
                                        if value == ""
                                        else "dropdown-item vibe-preference-option"
                                    ),
                                    data_preference_value=value,
                                    onclick=(
                                        "var menu=this.closest('.vibe-preference-menu');"
                                        "var wrap=this.closest('.vibe-preference-dropdown');"
                                        "var input=document.getElementById('regulatory-preference-claim');"
                                        "var label=document.getElementById('regulatory-preference-claim-label');"
                                        "if(input){input.value=this.dataset.preferenceValue;}"
                                        "if(label){label.textContent=this.textContent.trim();}"
                                        "if(menu){menu.querySelectorAll('.vibe-preference-option').forEach(function(option){option.classList.remove('active');option.setAttribute('aria-selected','false');});}"
                                        "this.classList.add('active');this.setAttribute('aria-selected','true');"
                                        "if(wrap){wrap.classList.remove('show');}"
                                    ),
                                    aria_selected="true" if value == "" else "false",
                                )
                                for label, value in preference_options
                            ],
                            cls="dropdown-menu vibe-preference-menu",
                            role="listbox",
                        ),
                        cls="dropdown vibe-preference-dropdown",
                    ),
                    cls="col-md-4",
                ),
                origin_mode_field(
                    label=t("batch.agreement_override"),
                    field_id="batch-trade-agreement",
                    name="trade_agreement",
                    manual_placeholder=t("batch.agreement_manual_placeholder"),
                ),
                origin_mode_field(
                    label=t("batch.target_market_override"),
                    field_id="batch-target-market",
                    name="target_market",
                    manual_placeholder=t("batch.target_market_placeholder"),
                ),
                origin_mode_field(
                    label=t("batch.manufacturing_override"),
                    field_id="batch-manufacturing-location",
                    name="manufacturing_location",
                    manual_placeholder=t("batch.manufacturing_placeholder"),
                ),
                Div(
                    Label(t("batch.trade_direction"), cls="upload-context-label"),
                    P(
                        t("batch.inherited_from_session"),
                        cls="vibe-origin-field-helper",
                    ),
                    Input(type="hidden", name="trade_direction", value=inherited_direction),
                    Div(
                        Select(
                            Option(
                                t("batch.trade_import"),
                                value="import",
                                selected=inherited_direction == "import",
                            ),
                            Option(
                                t("batch.trade_export"),
                                value="export",
                                selected=inherited_direction == "export",
                            ),
                            cls="form-select vibe-inherited-control",
                            disabled=True,
                            aria_disabled="true",
                        ),
                        cls="vibe-inherited-control-wrap",
                    ),
                    cls="col-md-4",
                ),
                cls="row g-3 vibe-regulatory-grid",
            ),
            id="batch-regulatory-context-fields",
            cls="vibe-batch-origin-toggle-card mb-3",
        ),
        id="batch-origin-controls",
        cls="mt-3",
    )


def FileQueueSummary(files: list[object], *, oob: bool = False) -> object:
    """Render the uploaded-file count label."""

    return Span(
        t("upload.queue_summary_multiple").format(supporting=len(files) - 1)
        if len(files) > 1
        else t("upload.queue_summary_single"),
        id="file-queue-summary",
        cls="small text-slate-500",
        hx_swap_oob="outerHTML:#file-queue-summary" if oob else None,
    )


def BatchSubmitButton(files: list[object], *, oob: bool = False) -> object:
    """Render the packet start button gated by explicit primary selection."""

    primary_selected = any(bool(_file_record_value(row, "is_primary", False)) for row in files)
    return Button(
        t("upload.start_processing"),
        I(cls="bi bi-arrow-right ms-2"),
        id="batch-submit-btn",
        cls="vibe-btn-primary mt-4 ms-auto",
        style="height: 40px; padding: 8px 16px; font-size: 14px; font-weight: 500; width: auto !important;",
        disabled=not primary_selected,
        title=(
            None
            if primary_selected
            else t("batch.main_commercial_invoice_required")
        ),
        hx_post="/batch/process",
        hx_target="#batch-view",
        hx_include="#batch-context-input, #batch-origin-controls input, #batch-origin-controls select",
        hx_swap_oob="outerHTML:#batch-submit-btn" if oob else None,
    )


def UploadGuidanceCard() -> object:
    """Render a compact upload helper to reduce empty landing space."""

    return Div(
        Div(
            H4(t("upload.guidance_title"), cls="h6 font-semibold mb-1 text-slate-900"),
            P(t("upload.guidance_body"), cls="small text-slate-500 mb-0"),
            cls="mb-3",
        ),
        Div(
            Div(
                I(cls="bi bi-receipt-cutoff"),
                Span(t("upload.guidance_primary")),
                cls="vibe-upload-guidance-step",
            ),
            Div(
                I(cls="bi bi-files"),
                Span(t("upload.guidance_supporting")),
                cls="vibe-upload-guidance-step",
            ),
            Div(
                I(cls="bi bi-search"),
                Span(t("upload.guidance_review")),
                cls="vibe-upload-guidance-step",
            ),
            cls="vibe-upload-guidance-grid",
        ),
        cls="vibe-upload-guidance-card mt-3",
    )


def FileQueueList(session_id: str = "", trade_direction: str = "import"):
    """Component rendering the entire queue of uploaded files."""
    files = list(get_session_batch_files(session_id or "legacy"))
    if not files:
        return Div(id="file-queue-container")

    return Div(
        Div(
            Div(
                Div(
                    H4(t("upload.uploaded_files"), cls="h6 font-bold mb-0 text-slate-900"),
                    FileQueueSummary(files),
                    cls="file-list-header",
                ),
                FileQueueItemsList(session_id=session_id, files=files),
                # Additional context
                Div(
                    Label(t("upload.add_context"), cls="upload-context-label"),
                    Textarea(
                        id="batch-context-input",
                        name="context",
                        placeholder=t("upload.context_placeholder"),
                        cls="upload-context-textarea",
                        defaultValue="",
                    ),
                    BatchOriginControls(trade_direction=trade_direction),
                    Div(
                        BatchSubmitButton(files),
                        cls="d-flex",
                    ),
                    cls="p-4 bg-slate-50/50 border-top mt-0",
                ),
            cls="file-list-card animate-in",
            ),
            cls="mt-0",
        ),
        id="file-queue-container",
    )


def FileQueueItemsList(
    session_id: str = "",
    files: list[object] | None = None,
    oob: bool = False,
    include_submit_oob: bool = False,
) -> object:
    """Render only the uploaded-file rows for low-disruption queue updates."""

    queue_files = files if files is not None else list(get_session_batch_files(session_id or "legacy"))
    return Div(
        *[FileQueueItem(f) for f in queue_files],
        BatchSubmitButton(queue_files, oob=True) if include_submit_oob else None,
        id="file-queue-list",
        hx_swap_oob="outerHTML:#file-queue-list" if oob else None,
    )


def UploadZone():
    """The main Drag & Drop style upload Form."""
    return Form(
        Input(
            type="file",
            name="files",
            id="file-input",
            multiple=True,
            cls="d-none",
            onchange="this.form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }))",
        ),
        Div(
            Div(
                I(cls="bi bi-cloud-upload", style="font-size: 2rem;"),
                cls="upload-icon-wrapper",
            ),
            H3(t("upload.drag_drop"), cls="h5 font-bold mb-2 text-slate-900"),
            P(t("upload.supports_formats"), cls="text-slate-500 small mb-5"),
            Span(
                t("upload.select_files"),
                cls="vibe-btn-primary px-6 py-3",
                style="cursor: pointer;",
                onclick="event.stopPropagation(); document.getElementById('file-input').click()",
            ),
            cls="w-100 p-10 text-center",
        ),
        cls="upload-zone w-100 mb-0",
        style="cursor: pointer;",
        ondrop="""
            event.preventDefault();
            this.classList.remove('dragover');
            const files = event.dataTransfer.files;
            if (!files.length) { return; }
            const input = document.getElementById('file-input');
            input.files = files;
            input.dispatchEvent(new Event('change', { bubbles: true }));
        """,
        ondragover="event.preventDefault(); this.classList.add('dragover');",
        ondragleave="event.preventDefault(); this.classList.remove('dragover');",
        onclick="event.stopPropagation(); document.getElementById('file-input').click()",
        hx_post="/batch/upload",
        hx_encoding="multipart/form-data",
        hx_target="#file-queue-container",
        hx_swap="outerHTML",
    )


def _approved_classification_resume_pending(job: BatchJob) -> bool:
    """Return whether approved results are scheduled but not visible yet."""

    status = getattr(job.status, "value", job.status)
    ledger = job.packet_snapshot_ledger
    return bool(
        status == JobStatus.AWAITING_REVIEW.value
        and ledger is not None
        and ledger.active_approval is not None
        and not job.error
        and job.total_items > len(job.items)
    )


def _classification_grid_display_items(
    job: BatchJob,
    *,
    results_pending: bool,
) -> list[object]:
    """Return result rows, including approved rows awaiting classification."""

    if job.items or not results_pending:
        return list(job.items)
    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        return []
    return [
        {
            "line_id": row.line_id,
            "description": row.description,
            "status": ItemStatus.PENDING.value,
            "classification_confidence": "pending",
            "origin_country": row.origin_country,
            "currency": row.currency,
        }
        for row in ledger.current_snapshot.reviewed_rows[: job.total_items]
    ]


def ProgressiveReviewTable(job_id: str, job: BatchJob) -> object:
    """Render the review table with progressive loading enabled via SSE.

    This immediately renders the table structure with skeleton rows for pending items,
    then uses Server-Sent Events to stream updates as items are processed in real-time.
    """
    total_items = job.total_items
    resume_pending = _approved_classification_resume_pending(job)
    job_is_processing = job.status == JobStatus.PROCESSING
    is_processing = job_is_processing or resume_pending
    items = _classification_grid_display_items(job, results_pending=is_processing)
    if not is_processing and total_items == 0 and not items:
        if _job_has_canonical_no_declarable_goods_issue(job):
            return NoExtractedGoodsState(job_id)
        return PacketBlockerState(job_id, job)

    # Calculate initial progress
    processed_count = job.processed_items
    progress_pct = int((processed_count / max(total_items, 1)) * 100) if total_items > 0 else 0

    # Progress header content
    if is_processing:
        heading_text = t("batch.processing_items")
        progress_header = _build_progress_header(
            total_items,
            processed_count,
            False,
            progress_pct,
        )
    else:
        heading_text = t("batch.review_extracted").format(total=total_items)
        progress_header = _build_progress_header(
            total_items,
            processed_count,
            True,
            progress_pct,
        )

    sse_i18n = json.dumps(
        {
            "issue_low_confidence": t("batch.issue_low_confidence"),
            "issue_regulatory_blocked": t("batch.issue_regulatory_blocked"),
            "issue_missing_origin": t("batch.issue_missing_origin"),
            "issue_missing_valuation": t("batch.issue_missing_valuation"),
            "issue_duty_rate_pending": t("batch.issue_duty_rate_pending"),
            "issue_valuation_assumption_review": t(
                "batch.issue_valuation_assumption_review"
            ),
            "valuation_assumption_unsplit_freight": t(
                "batch.valuation_assumption_unsplit_freight"
            ),
            "reason_clarification": t("batch.review_reason_clarification"),
            "reason_ready": t("batch.review_reason_ready"),
            "reason_approved": t("batch.review_reason_approved"),
            "workflow_approved": t("batch.workflow_approved"),
            "workflow_blocked": t("batch.workflow_blocked"),
            "workflow_needs_review": t("batch.workflow_needs_review"),
            "workflow_ready": t("batch.workflow_ready"),
            "workflow_processing": t("batch.workflow_processing"),
            "processing_progress": t("batch.processing_data_progress"),
            "processing_items": t("batch.processing_items"),
            "stream_recovery": t("batch.stream_recovery"),
            "manufacturer_label": t("batch.manufacturer_label"),
            "additional_taric_code_label": t("batch.additional_taric_code_label"),
            "proof_licence_present_label": t("batch.proof_licence_present_label"),
            "quota_claim_label": t("batch.quota_claim_label"),
            "manual_signoff_label": t("batch.manual_signoff_label"),
            "review_comment_label": t("batch.review_comment_label"),
            "classification_confirmation_label": t("batch.classification_confirmation_label"),
            "intermediate_taric_blocker": t("batch.intermediate_taric_blocker"),
            "regulatory_review_required": t("batch.evidence_status_review_required"),
            "regulatory_review_complete": t("batch.regulatory_review_complete"),
        },
        ensure_ascii=False,
    )

    # SSE-powered progressive loading script
    sse_script = Script(f"""
(function() {{
    const jobId = '{job_id}';
    const isProcessing = {'true' if job_is_processing else 'false'};
    const totalItems = {total_items};
    const sseI18n = {sse_i18n};

    if (!isProcessing) return; // Don't connect if already complete

    let eventSource = null;
    let reconnectAttempts = 0;
    let lastItemCursor = 0;
    let pollingFallbackTimer = null;
    const deliveredItemEventIds = new Set();
    const maxReconnectAttempts = 5;

    function formatTaricDisplay(value) {{
        const text = String(value || '').trim();
        if (!text || /[A-Za-z]/.test(text)) return text;
        const digits = text.replace(/\\D/g, '');
        if (digits.length < 4) return text;
        const displayDigits = digits.length === 10 && digits.endsWith('00')
            ? digits.slice(0, 8)
            : digits;
        const groups = [displayDigits.slice(0, 4)];
        if (displayDigits.length >= 6) groups.push(displayDigits.slice(4, 6));
        if (displayDigits.length >= 8) groups.push(displayDigits.slice(6, 8));
        if (displayDigits.length >= 10) groups.push(displayDigits.slice(8, 10));
        if (displayDigits.length > 10) groups.push(displayDigits.slice(10));
        const suffixIndex = text.indexOf('*');
        return groups.filter(Boolean).join('.') + (suffixIndex >= 0 ? text.slice(suffixIndex) : '');
    }}

    function classificationCodeDisplay(value) {{
        const digits = String(value || '').replace(/\\D/g, '');
        const display = formatTaricDisplay(value);
        if (digits.length === 8) return 'CN ' + display;
        if (digits.length >= 2 && digits.length <= 6) return 'HS ' + display;
        return display;
    }}

    function intermediateTaricBlocked(item) {{
        const digits = String(item.taric_code || '').replace(/\\D/g, '');
        return Boolean(digits) && (digits.length !== 10 || digits.endsWith('0000'));
    }}

    function regulatoryReviewState(item) {{
        const warnings = item.regulatory_warnings || [];
        const ids = item.regulatory_measure_type_ids || [];
        const risks = item.measure_risks || [];
        const warningText = warnings.join(' ').toLowerCase();
        const idSet = new Set(ids.map(function(id) {{ return Number(id); }}));
        const hasRisk = risks.length > 0 || ids.length > 0 || warningText.trim().length > 0;
        if (!hasRisk) return {{ status: '', blocked: false, missing: '' }};

        const missing = [];
        function hasReviewField(risk, fieldNames) {{
            const fields = risk.review_fields || [];
            return fields.some(function(field) {{ return fieldNames.includes(String(field)); }});
        }}
        const addCvd = idSet.has(552) || idSet.has(554) || warningText.includes('anti-dumping') || warningText.includes('countervailing') || warningText.includes('manufacturer-specific') || risks.some(function(risk) {{
            const additionalCode = risk.additional_code || null;
            return risk.risk_category === 'add_cvd' || risk.measure_type_id === 552 || risk.measure_type_id === 554 || hasReviewField(risk, ['manufacturer', 'additional_taric_code', 'additional_code']) || (additionalCode && (additionalCode.required || additionalCode.additional_code || additionalCode.manufacturer_name));
        }});
        const quota = idSet.has(122) || idSet.has(123) || warningText.includes('quota') || risks.some(function(risk) {{
            const quotaInfo = risk.quota || null;
            return risk.risk_category === 'quota' || risk.measure_type_id === 122 || risk.measure_type_id === 123 || hasReviewField(risk, ['quota_claimed', 'quota_claim']) || (quotaInfo && quotaInfo.exposed);
        }});
        const proof = idSet.has(277) || idSet.has(410) || idSet.has(430) || idSet.has(477) || warningText.includes('prohibition') || warningText.includes('restriction') || warningText.includes('licence') || warningText.includes('license') || warningText.includes('proof') || risks.some(function(risk) {{
            const quotaInfo = risk.quota || null;
            const requirement = risk.licence_or_restriction || null;
            return ['restriction', 'licence', 'proof'].includes(risk.risk_category) || [277, 410, 430, 477].includes(risk.measure_type_id) || hasReviewField(risk, ['proof_or_licence_present', 'proof_or_licence', 'proof_or_license']) || (quotaInfo && quotaInfo.licence_required) || (requirement && (requirement.required || requirement.blocking));
        }});
        const manufacturer = item.regulatory_manufacturer || item.manufacturer_name || '';
        const additionalCode = item.regulatory_additional_taric_code || item.additional_taric_code || '';
        const proofValue = item.regulatory_proof_or_licence_present ?? item.proof_or_licence_present;
        const quotaValue = item.regulatory_quota_claimed ?? item.quota_claim;
        const manualSignoff = item.regulatory_manual_signoff || item.manual_signoff_completed;
        const reviewComment = item.regulatory_review_comment || item.manual_signoff_comment || '';
        if (addCvd && !manufacturer.trim()) missing.push(sseI18n.manufacturer_label);
        if (addCvd && !additionalCode.trim()) missing.push(sseI18n.additional_taric_code_label);
        if (proof && proofValue === null) missing.push(sseI18n.proof_licence_present_label);
        if (proof && proofValue === undefined) missing.push(sseI18n.proof_licence_present_label);
        if (quota && quotaValue === null) missing.push(sseI18n.quota_claim_label);
        if (quota && quotaValue === undefined) missing.push(sseI18n.quota_claim_label);
        if (!manualSignoff) missing.push(sseI18n.manual_signoff_label);
        if (!reviewComment.trim()) missing.push(sseI18n.review_comment_label);
        return {{
            status: missing.length ? sseI18n.regulatory_review_required : sseI18n.regulatory_review_complete,
            blocked: missing.length > 0,
            missing: missing.join(', ')
        }};
    }}

    function classificationConfirmationMissing(item) {{
        return Boolean(item.taric_code) && !item.classification_candidate_confirmed;
    }}

    function processingItemStatus(item) {{
        const status = String(item.status || '').toLowerCase().replace(/[-\\s]+/g, '_');
        return status === 'pending' || status === 'processing';
    }}

    function classificationConfidenceState(item) {{
        if (processingItemStatus(item)) return 'pending';
        if (item.user_edited) return 'manual';
        if (item.classification_candidate_confirmed) return 'confirmed';
        return String(item.classification_confidence || 'medium').toLowerCase();
    }}

    function valueMissing(value) {{
        if (value === null || value === undefined) return true;
        const text = String(value).trim().toLowerCase();
        return text === '' || ['none', 'null', 'n/a', 'na', '-', '—'].includes(text);
    }}

    function normalizedMissingText(item) {{
        return (item.missing_information || []).join(' ').toLowerCase().replace(/[_-]+/g, ' ');
    }}

    function dutyRateReviewText(value) {{
        const text = String(value || '').toLowerCase().replace(/[_-]+/g, ' ');
        return ['ad valorem', 'duty amount', 'duty rate', 'duty treatment', 'landed cost', 'manual duty', 'tariff rate'].some(function(marker) {{
            return text.includes(marker);
        }});
    }}

    function valuationAssumptionLabels(item) {{
        const assumptions = Array.isArray(item.valuation_review_required_assumptions)
            ? item.valuation_review_required_assumptions
            : [];
        const labels = [];
        assumptions.forEach(function(raw) {{
            const key = String(raw || '').toLowerCase().replace(/[_-]+/g, ' ');
            const label = key.includes('unsplit freight') || key.includes('freight split')
                ? sseI18n.valuation_assumption_unsplit_freight
                : String(raw || '').replace(/[_-]+/g, ' ').replace(/\\b\\w/g, function(ch) {{ return ch.toUpperCase(); }});
            if (label && !labels.includes(label)) labels.push(label);
        }});
        return labels;
    }}

    function reviewQueueState(item, regulatoryState) {{
        const issues = [];
        const labels = [];
        function addIssue(key, label) {{
            if (!issues.includes(key)) {{
                issues.push(key);
                labels.push(label);
            }}
        }}
        const confidence = classificationConfidenceState(item);
        if (confidence === 'low') addIssue('low_confidence', sseI18n.issue_low_confidence);
        if (classificationConfirmationMissing(item)) addIssue('classification_confirmation', sseI18n.classification_confirmation_label);
        if (intermediateTaricBlocked(item)) addIssue('intermediate_taric', sseI18n.intermediate_taric_blocker);
        if (regulatoryState.blocked) addIssue('blocked_regulatory_risk', sseI18n.issue_regulatory_blocked);
        const missingText = (item.missing_information || []).join(' ').toLowerCase();
        if (
            item.requires_proof_review ||
            item.origin_review_required ||
            missingText.includes('proof') ||
            missingText.includes('certificate') ||
            missingText.includes('origin evidence')
        ) {{
            addIssue('missing_origin_proof', sseI18n.issue_missing_origin);
        }}
        const valuationMethod = String(item.valuation_method_used || '').toLowerCase();
        const valuationFinality = String(item.valuation_finality || '').toLowerCase().replace(/[-\\s]+/g, '_');
        const normalizedMissing = normalizedMissingText(item);
        const valuationContext = Boolean(
            valuationMethod ||
            valuationFinality ||
            item.valuation_cascade_review ||
            normalizedMissing.includes('valuation') ||
            normalizedMissing.includes('invoice amount') ||
            normalizedMissing.includes('invoice value') ||
            normalizedMissing.includes('customs value') ||
            normalizedMissing.includes('currency')
        );
        const missingCoreValue = valuationContext && (
            valueMissing(item.invoice_value) ||
            valueMissing(item.customs_value) ||
            (valueMissing(item.currency) && !valueMissing(item.invoice_value))
        );
        if (
            missingCoreValue ||
            valuationMethod.includes('awaiting') ||
            valuationMethod.includes('missing') ||
            valuationMethod.includes('manual input') ||
            normalizedMissing.includes('valuation') ||
            normalizedMissing.includes('invoice amount') ||
            normalizedMissing.includes('invoice value') ||
            normalizedMissing.includes('customs value') ||
            normalizedMissing.includes('currency')
        ) {{
            addIssue('missing_valuation_data', sseI18n.issue_missing_valuation);
        }}
        const cascadeBlockers = item.valuation_cascade_review && Array.isArray(item.valuation_cascade_review.blocking_reasons)
            ? item.valuation_cascade_review.blocking_reasons
            : [];
        const dutyPending = !valueMissing(item.customs_value)
            && (valueMissing(item.duty_rate) || valueMissing(item.duty_amount))
            && (
                item.duty_treatment_review_required ||
                dutyRateReviewText(normalizedMissing) ||
                cascadeBlockers.some(dutyRateReviewText)
            );
        if (dutyPending) {{
            addIssue('duty_rate_pending', sseI18n.issue_duty_rate_pending);
        }}
        const valuationAssumptions = valuationAssumptionLabels(item);
        if (valuationAssumptions.length) {{
            addIssue('valuation_assumption_review', sseI18n.issue_valuation_assumption_review);
            valuationAssumptions.forEach(function(label) {{
                if (!labels.includes(label)) labels.push(label);
            }});
        }}
        const hasBlockingIssue = issues.some(function(issue) {{
            return ['blocked_regulatory_risk', 'missing_origin_proof', 'missing_valuation_data', 'duty_rate_pending'].includes(issue);
        }});
        const explicitStatus = String(item.approval_status || '').toLowerCase().replace(/[-\\s]+/g, '_');
        const normalizedStatus = explicitStatus === 'reviewed' || explicitStatus === 'prepared'
            ? 'ready'
            : (explicitStatus === 'pending' || explicitStatus === 'processing' ? 'processing' : explicitStatus);
        const approvalStatus = normalizedStatus || (
            intermediateTaricBlocked(item) ? 'blocked' : (item.approved ? 'approved' : (processingItemStatus(item) ? 'processing' : (hasBlockingIssue ? 'blocked' : (issues.length ? 'needs_review' : 'ready'))))
        );
        return {{
            issueKeys: issues,
            issueLabelsArray: labels,
            issueLabels: labels.join(', '),
            approvalStatus: approvalStatus
        }};
    }}

    function workflowState(item, queueState) {{
        const clarification = item.clarification || item.clarification_needed || '';
        if (intermediateTaricBlocked(item)) return {{ key: 'blocked', label: sseI18n.workflow_blocked }};
        if (item.approved) return {{ key: 'approved', label: sseI18n.workflow_approved }};
        if (queueState.approvalStatus === 'processing' || processingItemStatus(item)) return {{ key: 'processing', label: sseI18n.workflow_processing }};
        if (queueState.approvalStatus === 'blocked') return {{ key: 'blocked', label: sseI18n.workflow_blocked }};
        if (queueState.approvalStatus === 'needs_review' || (clarification && item.resolution_status !== 'resolved')) return {{ key: 'needs_review', label: sseI18n.workflow_needs_review }};
        return {{ key: 'ready', label: sseI18n.workflow_ready }};
    }}

    function reviewReasonLabels(item, queueState) {{
        if (queueState.approvalStatus === 'processing' || processingItemStatus(item)) {{
            return [sseI18n.workflow_processing];
        }}
        const reasons = [];
        const clarification = item.clarification || item.clarification_needed || '';
        if (clarification && item.resolution_status !== 'resolved') {{
            reasons.push(sseI18n.reason_clarification);
        }}
        (queueState.issueLabelsArray || []).forEach(function(label) {{
            if (!reasons.includes(label)) reasons.push(label);
        }});
        if (!reasons.length) {{
            reasons.push(item.approved ? sseI18n.reason_approved : sseI18n.reason_ready);
        }}
        return reasons;
    }}

    function pollBatchProgress() {{
        const poller = document.getElementById('progress-poller');
        if (!poller) {{
            if (pollingFallbackTimer) clearInterval(pollingFallbackTimer);
            pollingFallbackTimer = null;
            return;
        }}
        if (!window.htmx || typeof window.htmx.ajax !== 'function') return;
        window.htmx.ajax('GET', `/batch/progress/${{jobId}}`, {{
            target: '#progress-poller',
            swap: 'outerHTML'
        }});
    }}

    function activatePollingFallback() {{
        if (eventSource) eventSource.close();
        const recovery = document.getElementById('batch-stream-recovery');
        if (recovery) {{
            recovery.textContent = sseI18n.stream_recovery;
            recovery.classList.remove('d-none');
        }}
        pollBatchProgress();
        if (!pollingFallbackTimer) {{
            pollingFallbackTimer = window.setInterval(pollBatchProgress, 1000);
        }}
    }}

    function connectSSE() {{
        eventSource = new EventSource(`/batch/stream/${{jobId}}?cursor=${{lastItemCursor}}`);

        eventSource.addEventListener('item', function(e) {{
            const data = JSON.parse(e.data);
            const item = data.item;
            const index = data.index;
            const streamedRow = data.row;
            const cursor = Number(data.cursor || e.lastEventId || (index + 1));
            const eventId = String(e.lastEventId || cursor);
            if (deliveredItemEventIds.has(eventId)) return;
            deliveredItemEventIds.add(eventId);
            if (Number.isFinite(cursor)) lastItemCursor = Math.max(lastItemCursor, cursor);

            const regulatoryState = regulatoryReviewState(item);
            const classificationBlocked = classificationConfirmationMissing(item);
            const queueState = reviewQueueState(item, regulatoryState);
            const workflowStateValue = workflowState(item, queueState);
            const reviewReasons = reviewReasonLabels(item, queueState);
            const intermediateBlocked = intermediateTaricBlocked(item);
            const approvalMissing = queueState.approvalStatus === 'processing'
                ? sseI18n.workflow_processing
                : [regulatoryState.missing, classificationBlocked ? sseI18n.classification_confirmation_label : '', intermediateBlocked ? sseI18n.intermediate_taric_blocker : ''].filter(Boolean).join('; ');
            const fallbackRowData = {{
                select: intermediateBlocked ? false : (item.approved || false),
                description: item.description || '',
                taric_code: classificationCodeDisplay(item.taric_code || ''),
                taric_code_raw: item.taric_code || '',
                clarification: item.resolution_status === 'resolved' ? 'Resolved' : (item.clarification || item.clarification_needed || ''),
                classification_confidence: classificationConfidenceState(item),
                regulatory_review: regulatoryState.status,
                approval_blocked: regulatoryState.blocked || classificationBlocked || intermediateBlocked || queueState.approvalStatus === 'processing',
                approval_missing: approvalMissing,
                review_issue_labels: queueState.issueLabels,
                review_reason_labels: reviewReasons,
                review_reason_summary: reviewReasons.join(' • '),
                workflow_key: workflowStateValue.key,
                workflow_label: workflowStateValue.label,
                origin_country: item.origin_country || '—',
                invoice_value: item.invoice_value,
                currency: item.currency,
                customs_value: item.customs_value,
                invoice_value_display: item.invoice_value_display || '—',
                customs_value_display: item.customs_value_display || '—',
                duty_amount: item.duty_amount,
                duty_amount_display: item.duty_amount_display || '—',
                approved: intermediateBlocked ? false : (item.approved || false),
                idx: index
            }};
            const rowData = streamedRow && typeof streamedRow === 'object' && !Array.isArray(streamedRow)
                ? Object.assign({{}}, streamedRow, {{ idx: index }})
                : fallbackRowData;

            if (window.applyBatchReviewRowPayloads) {{
                window.applyBatchReviewRowPayloads(rowData);
            }} else {{
                window.__pendingBatchReviewRows = (window.__pendingBatchReviewRows || []).concat([rowData]);
            }}
        }});

        eventSource.addEventListener('progress', function(e) {{
            const data = JSON.parse(e.data);
            const processed = data.processed;
            const total = data.total;
            const percent = data.percent || Math.round((processed / total) * 100);
            const etaSeconds = data.eta_seconds;

            // Update progress bar
            const progressFill = document.querySelector('.vibe-review-progress-fill, .progress-bar-fill');
            if (progressFill) {{
                progressFill.style.width = percent + '%';
                progressFill.classList.remove('animated');
            }}

            // Update processing status text
            const statusSpan = document.querySelector('.vibe-review-progress-text, .vibe-header-processing-text');
            if (statusSpan) {{
                statusSpan.textContent = sseI18n.processing_progress
                    .replace('{{processed}}', processed)
                    .replace('{{total}}', total);
            }}
            const progressPercent = document.querySelector('.vibe-review-progress-percent');
            if (progressPercent) {{
                progressPercent.textContent = percent + '%';
            }}

            // Update header count
            const headerTitle = document.querySelector('#review-heading');
            if (headerTitle) {{
                headerTitle.textContent = sseI18n.processing_items;
            }}
        }});

        eventSource.addEventListener('complete', function(e) {{
            eventSource.close();
            if (pollingFallbackTimer) clearInterval(pollingFallbackTimer);
            pollingFallbackTimer = null;
            // Swap just the review table via htmx to show the complete state with export buttons
            htmx.ajax('GET', `/batch/review/${{jobId}}`, {{
                target: '#review-table-container',
                swap: 'outerHTML'
            }});
        }});

        eventSource.addEventListener('error', function(e) {{
            console.error('SSE error:', e);
            eventSource.close();

            // Attempt reconnection with exponential backoff
            if (reconnectAttempts < maxReconnectAttempts) {{
                const delay = Math.min(1000 * Math.pow(2, reconnectAttempts), 10000);
                reconnectAttempts++;
                setTimeout(connectSSE, delay);
            }} else {{
                activatePollingFallback();
            }}
        }});
    }}

    // Start SSE connection
    connectSSE();

    // Cleanup on page unload
    window.addEventListener('beforeunload', function() {{
        if (eventSource) {{
            eventSource.close();
        }}
        if (pollingFallbackTimer) clearInterval(pollingFallbackTimer);
    }});
}})();
""") if job_is_processing else None

    results_poller = (
        Div(
            id="classification-results-poller",
            hx_get=f"/batch/review/{job_id}",
            hx_trigger="every 1s",
            hx_target="#review-table-container",
            hx_swap="outerHTML",
            hidden=True,
        )
        if resume_pending
        else None
    )

    navigation = build_batch_workflow_navigation(job)
    return Div(
        WorkflowHeader(navigation.stage.value, job_id=job_id, job=job),
        progress_header,
        results_poller,
        PacketReviewSummaryPanel(job),
        CustomsDecisionTable(job_id, job),
        Div(id="batch-inline-action-bar", cls="vibe-batch-inline-action-bar-shell"),
        Div(id="batch-review-row-payloads", hidden=True),
        Div(
            t("batch.stream_recovery"),
            id="batch-stream-recovery",
            cls="alert alert-warning d-none mx-3 mt-3 mb-0",
            role="status",
            aria_live="polite",
        ) if is_processing else None,
        Div(
            Div(
                Div(
                    Div(
                        H3(heading_text, cls="h5 font-semibold mb-0 me-3", id="review-heading"),
                        cls="summary-bar-left",
                    ),
                    Div(
                        Button(
                            I(cls="bi bi-check-all me-1"),
                            t("batch.approve_selected"),
                            id="approve-selected-btn",
                            cls="vibe-approve-selected-btn",
                            disabled=True,
                            aria_disabled="true",
                            title=t("batch.approve_selected_hint"),
                            hx_post=f"/batch/item/{job_id}/approve-selected",
                            hx_target="#batch-review-row-payloads",
                            hx_swap="outerHTML",
                            hx_include="[name='approve_idx']",
                        ),
                        ReviewSecondaryActions(job_id),
                        cls="summary-bar-right",
                    ),
                    cls="summary-bar",
                ) if not is_processing else None,
                # AG Grid Table with progressive loading
                Div(
                    Div(id="review-ag-grid", cls="ag-theme-alpine", style="height: 100%; width: 100%;"),
                    Script(
                        _build_review_grid_script(
                            job_id,
                            items,
                            is_progressive=True,
                            packet_review_summary=result_review_packet_summary(job),
                            customs_decisions_by_line=_current_customs_decisions_by_line(job),
                        )
                    ),
                    cls="flex-1 overflow-auto ag-grid-container",
                ),
                cls="vibe-batch-table-col",
            ),
            Div(id="detail-panel-container", style="display:none;"),
            cls="vibe-batch-review-layout",
        ),
        Script("""
            document.body.addEventListener('htmx:afterSwap', function(e) {
                if (e.detail.target && e.detail.target.id === 'detail-panel-container') {
                    setTimeout(function() {
                        if (window.reviewGridApi) window.reviewGridApi.refreshHeader();
                    }, 50);
                }
            });
        """),
        sse_script if sse_script else None,
        cls="review-table-card animate-in workflow-content",
        id="review-table-container",
    )


def render_batch_page(
    session_id: str = "",
    trade_direction: str = "import",
    runtime_readiness: ProductionReadinessReport | None = None,
) -> object:
    """Render the batch entry page with persistent runtime readiness."""

    return Div(
        WorkflowHeader("upload"),
        RuntimeReadinessBanner(runtime_readiness),
        Div(
            Div(
                UploadZone(),
                UploadGuidanceCard(),
                id="upload-section",
            ),
            FileQueueList(session_id=session_id, trade_direction=trade_direction),
            id="batch-view",
            cls="workflow-content",
        ),
        cls="batch-container animate-in",
    )
