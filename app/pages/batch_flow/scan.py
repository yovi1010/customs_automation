"""Screen 2 — document list while the packet is read and classified.

The narration is a deterministic projection of pipeline state (OCR execution
states, packet finalization stage, document bundle triage, comparison matrix)
into bilingual log lines. Field-level mismatches belong on the diffs screen.
Classification is shown per uploaded file, not per page segment.
"""

from __future__ import annotations

import ast
import json
import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from urllib.parse import quote

from fasthtml.common import (
    H1,
    H2,
    H3,
    A,
    Button,
    Div,
    Iframe,
    Li,
    Ol,
    Option,
    P,
    Script,
    Select,
    Span,
    Strong,
)

from app.i18n import get_lang, t
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_banner,
    flow_busy_overlay,
    flow_footer,
    flow_meta_bar,
    flow_packet_label,
    flow_click_only_attrs,
    flow_progress_bar,
    flow_root_guard_attrs,
    flow_scan_panel_swap_attrs,
    flow_scan_panel_sync_attrs,
    flow_step_request_attrs,
    flow_stepper,
    flow_styles,
)
from customs_assistant.batch.document_intelligence.primary_pinning import (
    filenames_match_upload,
)

ScanPhase = str  # "ocr" | "ready_types" | "finalizing" | "deciding" | "ready_diffs" | "ready_draft" | "blocked_ocr" | "blocked"

_TERMINAL_PHASES: frozenset[str] = frozenset(
    {"ready_types", "ready_diffs", "ready_draft", "blocked_ocr", "blocked"}
)

_OCR_DONE = frozenset({"completed"})
_OCR_FAILED = frozenset({"failed", "timed_out"})
_OCR_RUNNING = frozenset({"running", "retrying"})

FLOW_SCAN_TYPE_VALUES: tuple[str, ...] = (
    "commercial_invoice",
    "proforma_invoice",
    "freight_invoice",
    "service_invoice",
    "packing_list",
    "cmr",
    "bill_of_lading",
    "notice_of_arrival",
    "insurance_certificate",
    "atr_movement_certificate",
    "certificate_of_origin",
    "certificate_of_analysis",
    "certificate_of_quality",
    "health_certificate",
    "inspection_certificate",
    "customs_declaration",
    "transit_declaration",
    "transit_item_list",
    "other",
    "unknown",
)

# Keep the familiar ordering, but never demote a supported backend type merely
# because a new schema was added after this screen was built.
from customs_assistant.batch.document_intelligence.models import DocumentType

FLOW_SCAN_TYPE_VALUES = tuple(dict.fromkeys((
    *FLOW_SCAN_TYPE_VALUES[:-2],
    *(kind.value for kind in DocumentType if kind.value not in {"other", "unknown"}),
    "other", "unknown",
)))
CLASSIFIED_SCAN_TYPES: frozenset[str] = frozenset(FLOW_SCAN_TYPE_VALUES) - {"unknown"}

ScanFact = tuple[str, str, str]  # field_key, label, value

CORE_FACT_KEYS: tuple[str, ...] = (
    "invoice.invoice_number",
    "invoice.invoice_date",
    "party.seller",
    "party.buyer",
    "country.origin_country",
)
_CORE_LABEL_KEYS: dict[str, str] = {
    "invoice.invoice_number": "flow.scan_core_invoice_number",
    "invoice.invoice_date": "flow.scan_core_invoice_date",
    "party.seller": "flow.scan_core_seller",
    "party.buyer": "flow.scan_core_buyer",
    "country.origin_country": "flow.scan_core_origin",
}
_WAIT_LAYOUT_PHASES: frozenset[str] = frozenset(
    {"finalizing", "deciding", "ready_diffs", "ready_draft"}
)
_GOODS_DESCRIPTION_MAX = 120
_SPECIFIC_SKELETON_COUNT = 3
_BUNDLE_KEY_ALIASES: dict[str, str] = {
    "incoterm.incoterm": "incoterm.code",
    "invoice.goods_value": "invoice.total_amount",
}
_BUNDLE_SPECIFIC_KEYS: frozenset[str] = frozenset(
    {
        "goods.description",
        "transport.mode",
        "transport.vessel_or_vehicle",
        "incoterm.code",
        "invoice.total_amount",
        "currency.transaction_currency",
        "package.gross_weight",
        "package.net_weight",
        "package.package_count",
    }
)
_SPECIFIC_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "goods.description": "Goods description",
        "transport.mode": "Transport mode",
        "transport.vessel_or_vehicle": "Vehicle / vessel identifier",
        "incoterm.code": "Delivery terms (Incoterms)",
        "invoice.total_amount": "Invoice value",
        "currency.transaction_currency": "Currency",
        "package.gross_weight": "Gross weight",
        "package.net_weight": "Net weight",
        "package.package_count": "Packages",
    },
    "bg": {
        "goods.description": "Описание на стоките",
        "transport.mode": "Вид транспорт",
        "transport.vessel_or_vehicle": "Превозно средство (номер)",
        "incoterm.code": "Условия на доставка (Инкотермс)",
        "invoice.total_amount": "Стойност на фактурата",
        "currency.transaction_currency": "Валута",
        "package.gross_weight": "Бруто тегло",
        "package.net_weight": "Нето тегло",
        "package.package_count": "Колети",
    },
}

# Filename tokens used only as a display hint until packet triage assigns a type.
_FILENAME_TYPE_HINTS: tuple[tuple[str, str], ...] = (
    ("certificate_of_analysis", "certificate_of_analysis"),
    ("certificate_of_quality", "certificate_of_quality"),
    ("certificate_of_origin", "certificate_of_origin"),
    ("certificat_origin", "certificate_of_origin"),
    ("health_certificate", "health_certificate"),
    ("inspection_certificate", "inspection_certificate"),
    ("notice_of_arrival", "notice_of_arrival"),
    ("commercial_invoice", "commercial_invoice"),
    ("packing_list", "packing_list"),
    ("bill_of_landing", "bill_of_lading"),
    ("bill_of_lading", "bill_of_lading"),
    ("proforma", "proforma_invoice"),
    ("insurance_certificate", "insurance_certificate"),
    ("a_tr", "atr_movement_certificate"),
    ("atr", "atr_movement_certificate"),
    ("cmr", "cmr"),
    ("service_invoice", "service_invoice"),
    ("custom_import_inv", "service_invoice"),
    ("insurance", "insurance_certificate"),
    ("noa", "notice_of_arrival"),
)


@dataclass(frozen=True)
class ScanLogLine:
    """Retained for compatibility; the v3 scan screen no longer narrates a log."""

    text: str
    tag: str
    tone: str = "ok"
    pending: bool = False


@dataclass(frozen=True)
class ScanDocumentRow:
    """One uploaded file on the scan list."""

    filename: str
    file_id: int | None = None
    document_id: str = ""
    type_value: str = ""
    type_label: str = ""
    status: str = "pending"
    is_primary: bool = False
    is_unknown: bool = False
    icon_label: str = "PDF"
    badge_label: str = ""
    badge_tone: str = "muted"
    evidence_status: str = "not_checked"


@dataclass(frozen=True)
class ScanView:
    """Deterministic scan-screen projection consumed by the renderer."""

    phase: ScanPhase
    documents: tuple[ScanDocumentRow, ...] = ()
    log_lines: tuple[ScanLogLine, ...] = ()
    facts: tuple[ScanFact, ...] = ()
    job_id: str = ""
    error_message: str = ""
    block_stage: str = ""
    diff_count: int = 0
    missing_count: int = 0
    match_count: int = 0
    unknown_count: int = 0
    failed_files: tuple[str, ...] = ()
    done_count: int = 0
    total_count: int = 0
    reextracting: bool = False
    finalization_stage: str = ""
    finalization_percent: int = 0
    finalization_message: str = ""
    review_revision: int = 0

    @property
    def terminal(self) -> bool:
        """Whether polling can stop."""

        if self.reextracting:
            return False
        return self.phase in _TERMINAL_PHASES


_SEGMENT_FILENAME_RE = re.compile(r"^(?P<name>.+)#pages=(?P<pages>.+)$")


def document_type_label(document_type: str) -> str:
    """Return a localized document-type label with a humanized fallback."""

    key = f"flow.doctype.{document_type}"
    label = t(key)
    return document_type.replace("_", " ").capitalize() if label == key else label


def source_filename(name: str) -> str:
    """Return the uploaded filename, stripping page-segment suffixes."""

    raw = str(name or "").strip()
    match = _SEGMENT_FILENAME_RE.match(raw)
    return match.group("name") if match else raw


def _parse_ocr_entry(entry: tuple[object, ...]) -> tuple[int | None, str, str, bool]:
    """Normalize OCR tuples to ``(file_id, filename, status, is_primary)``.

    Production routes pass ``(file_id, filename, status, is_primary)``. Tests
    still use the legacy ``(filename, status, is_primary)`` shape.
    """

    if len(entry) >= 4:
        file_id, name, status, is_primary = entry[0], entry[1], entry[2], entry[3]
        parsed_id: int | None
        if isinstance(file_id, int):
            parsed_id = file_id
        elif file_id is None or str(file_id).strip() == "":
            parsed_id = None
        else:
            try:
                parsed_id = int(file_id)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                parsed_id = None
        return parsed_id, str(name or ""), str(status or ""), bool(is_primary)
    if len(entry) == 3:
        name, status, is_primary = entry
        return None, str(name or ""), str(status or ""), bool(is_primary)
    raise ValueError("ocr file entry must have 3 or 4 items")


def _ocr_row_status(status: str) -> str:
    if status in _OCR_DONE:
        return "done"
    if status in _OCR_FAILED:
        return "failed"
    if status in _OCR_RUNNING:
        return "processing"
    return "pending"


def _icon_label(filename: str) -> str:
    lower = filename.casefold()
    if lower.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        return "IMG"
    if lower.endswith((".xls", ".xlsx", ".csv")):
        return "XLS"
    return "PDF"


def _filename_type_hint(filename: str) -> str:
    """Return a display type guessed from the upload name, or empty."""

    stem = re.sub(
        r"[^a-z0-9]+",
        "_",
        source_filename(filename).rsplit(".", 1)[0].casefold(),
    ).strip("_")
    if not stem:
        return ""
    parts = set(stem.split("_"))
    for token, doc_type in _FILENAME_TYPE_HINTS:
        token_parts = token.split("_")
        if stem == token or token in parts or all(part in parts for part in token_parts):
            return doc_type
    return ""


def merge_filename_type_hints(
    bundle: object | None,
    explicit: dict[str, str],
) -> dict[str, str]:
    """Fill unknown bundle types from a stable filename hint.

    Triage is instructed not to classify by filename. When OCR is thin the
    stored type stays ``unknown`` even for ``certificat_origin.pdf``. Scan and
    Diffs treat that filename as a certificate of origin until the reviewer
    picks something else.
    """

    merged = dict(explicit)
    if bundle is None:
        return merged
    for record in getattr(bundle, "documents", ()) or ():
        document_id = str(getattr(record, "document_id", "") or "")
        if not document_id or str(merged.get(document_id) or "").strip():
            continue
        current = str(
            getattr(getattr(record, "document_type", None), "value", "") or ""
        )
        if current not in {"", "unknown"}:
            continue
        filename = source_filename(
            str(
                getattr(record, "parent_filename", "")
                or getattr(record, "filename", "")
                or ""
            )
        )
        hinted = _filename_type_hint(filename)
        if hinted:
            merged[document_id] = hinted
    return merged


def scan_completed_files_have_types(view: ScanView) -> bool:
    """Return whether every OCR-complete file has a classified type."""

    return all(
        row.type_value in CLASSIFIED_SCAN_TYPES
        for row in view.documents
        if row.status == "done"
    )


def _with_type_value(row: ScanDocumentRow, overlay: str) -> ScanDocumentRow:
    type_value = str(overlay or "").strip()
    if not type_value:
        return row
    is_unknown = type_value == "unknown"
    if row.is_primary:
        badge_label, badge_tone = t("flow.scan_badge_primary"), "info"
    elif is_unknown:
        badge_label, badge_tone = t("flow.scan_badge_unknown"), "warn"
    else:
        badge_label, badge_tone = t("flow.scan_badge_supporting"), "muted"
    return replace(
        row,
        type_value=type_value,
        type_label=document_type_label(type_value),
        is_unknown=is_unknown,
        badge_label=badge_label,
        badge_tone=badge_tone,
    )


def _apply_type_override(
    row: ScanDocumentRow,
    overrides: dict[str, str],
) -> ScanDocumentRow:
    return _with_type_value(row, str(overrides.get(row.document_id, "") or ""))


def humanize_fact_value(value: object) -> str:
    """Return a reviewer-facing value without leaking parser dictionaries.

    Invoice dates often arrive as ``{raw_date, parsed_date, ...}``. Prefer the
    printed ``raw_date`` when present.
    """

    if value is None:
        return ""
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            value = model_dump(mode="python")
        except TypeError:
            value = model_dump()
    if isinstance(value, Mapping):
        for key in (
            "raw_date",
            "parsed_date",
            "name",
            "country",
            "code",
            "display_value",
            "value",
            "text",
        ):
            candidate = value.get(key)
            if candidate not in (None, "", False):
                return humanize_fact_value(candidate)
        return ""
    if isinstance(value, (list, tuple)):
        parts = [humanize_fact_value(item) for item in value]
        return "; ".join(part for part in parts if part)
    text = str(value).strip()
    if text in {"None", "none"}:
        return ""
    if text.startswith("{") and "raw_date" in text:
        try:
            parsed = ast.literal_eval(text)
        except (SyntaxError, ValueError):
            return text
        if isinstance(parsed, Mapping):
            return humanize_fact_value(parsed)
    return text


def _scan_suggested_value(field_item: object) -> str:
    """Return the primary-ranked draft suggestion for one checklist field."""

    selected = humanize_fact_value(getattr(field_item, "selected_value", ""))
    if selected:
        return selected
    agreed = humanize_fact_value(getattr(field_item, "agreed_value", ""))
    if agreed:
        return agreed
    suggested_id = str(getattr(field_item, "suggested_option_id", "") or "")
    for option in getattr(field_item, "options", ()) or ():
        option_id = str(getattr(option, "option_id", "") or "")
        if getattr(option, "suggested", False) or (suggested_id and option_id == suggested_id):
            return humanize_fact_value(getattr(option, "value_text", ""))
    return ""


def _truncate_fact_value(value: str) -> str:
    text = value.strip()
    if len(text) <= _GOODS_DESCRIPTION_MAX:
        return text
    return f"{text[: _GOODS_DESCRIPTION_MAX - 1].rstrip()}…"


def _invoice_date_from_job(job: object | None) -> str:
    """Return a real invoice date from the bundle when one already exists."""

    if job is None:
        return ""
    bundle = getattr(job, "document_bundle", None)
    facts = getattr(bundle, "declaration_facts", None)
    invoice = getattr(facts, "invoice", None)
    date_fact = getattr(invoice, "invoice_date", None)
    if date_fact is None:
        return ""
    value = getattr(date_fact, "value", date_fact)
    return humanize_fact_value(value)


def _declaration_fact_map(facts: object | None) -> dict[str, tuple[str, str]]:
    """Return display field key → (label, value) from one declaration-fact bundle."""

    if facts is None:
        return {}
    all_facts = getattr(facts, "all_facts", None)
    if not callable(all_facts):
        return {}
    entries: dict[str, tuple[str, str]] = {}
    for fact in all_facts():
        raw_key = str(getattr(fact, "key", "") or "").strip()
        if not raw_key:
            continue
        field_key = _BUNDLE_KEY_ALIASES.get(raw_key, raw_key)
        if field_key in entries:
            continue
        value = humanize_fact_value(getattr(fact, "value", None))
        if not value or "adress" in value.casefold():
            continue
        if field_key == "goods.description":
            value = _truncate_fact_value(value)
        label = str(getattr(fact, "label", "") or "").strip()
        entries[field_key] = (label, value)
    return entries


def _bundle_fact_map(job: object | None) -> dict[str, tuple[str, str]]:
    """Return display field key → (label, value) from the attached job bundle."""

    if job is None:
        return {}
    facts = getattr(getattr(job, "document_bundle", None), "declaration_facts", None)
    return _declaration_fact_map(facts)


def _preview_fact_map(preview_bundles: tuple[object, ...] = ()) -> dict[str, tuple[str, str]]:
    """Merge OCR/finalization preview bundles; first non-empty key wins."""

    merged: dict[str, tuple[str, str]] = {}
    for bundle in preview_bundles:
        facts = getattr(bundle, "declaration_facts", None)
        for field_key, entry in _declaration_fact_map(facts).items():
            merged.setdefault(field_key, entry)
    return merged


def _project_finalization(job: object | None) -> tuple[str, int, str]:
    """Copy packet-finalization fields onto the scan view without I/O."""

    if job is None:
        return "", 0, ""
    finalization = getattr(job, "packet_finalization", None)
    if finalization is None:
        return "", 0, ""
    stage_obj = getattr(finalization, "stage", "")
    stage = str(getattr(stage_obj, "value", stage_obj) or "")
    try:
        percent = int(getattr(finalization, "percent", 0) or 0)
    except (TypeError, ValueError):
        percent = 0
    percent = max(0, min(100, percent))
    message = str(getattr(finalization, "safe_message", "") or "").strip()
    return stage, percent, message


def _specific_label(field_key: str, lang: str, fallback: str = "") -> str:
    labels = _SPECIFIC_LABELS.get(lang) or _SPECIFIC_LABELS["en"]
    return str(labels.get(field_key) or fallback or "")


def _collect_scan_facts(
    matrix: object | None,
    job: object | None,
    lang: str,
    preview_bundles: tuple[object, ...] = (),
) -> tuple[ScanFact, ...]:
    """Project valued comparison-matrix and in-progress bundle facts for display."""

    collected: list[ScanFact] = []
    seen: set[str] = set()
    bundle_map = {**_preview_fact_map(preview_bundles), **_bundle_fact_map(job)}
    if matrix is not None:
        for field_item in getattr(matrix, "fields", ()) or ():
            value = _scan_suggested_value(field_item)
            field_key = str(getattr(field_item, "field_key", "") or "")
            if not value:
                value = bundle_map.get(field_key, ("", ""))[1]
            if not value or "adress" in value.casefold():
                continue
            if not field_key or field_key in seen:
                continue
            label = str(
                getattr(field_item, "label_bg" if lang == "bg" else "label_en", "") or ""
            )
            if not label:
                continue
            if field_key == "goods.description":
                value = _truncate_fact_value(value)
            collected.append((field_key, label, value))
            seen.add(field_key)
    for field_key, (label, value) in bundle_map.items():
        if field_key in seen or not value:
            continue
        if field_key in _CORE_LABEL_KEYS:
            collected.append((field_key, t(_CORE_LABEL_KEYS[field_key]), value))
            seen.add(field_key)
            continue
        if field_key not in _BUNDLE_SPECIFIC_KEYS:
            continue
        display_label = label or _specific_label(field_key, lang)
        if not display_label:
            continue
        collected.append((field_key, display_label, value))
        seen.add(field_key)
    invoice_date = _invoice_date_from_job(job)
    if not invoice_date:
        invoice_date = bundle_map.get("invoice.invoice_date", ("", ""))[1]
    if invoice_date and "invoice.invoice_date" not in seen:
        collected.append(
            ("invoice.invoice_date", t("flow.scan_core_invoice_date"), invoice_date)
        )
    return tuple(collected)


def split_scan_facts(
    facts: tuple[ScanFact, ...],
) -> tuple[tuple[ScanFact, ...], tuple[ScanFact, ...]]:
    """Split projected facts into five core slots and valued specifics.

    Core rows always exist; an empty value means the renderer should show a
    skeleton. Specifics omit empty field names.
    """

    by_key = {key: (key, label, value) for key, label, value in facts}
    core = tuple(
        by_key.get(key, (key, t(_CORE_LABEL_KEYS[key]), ""))
        for key in CORE_FACT_KEYS
    )
    specifics = tuple(
        (key, label, value)
        for key, label, value in facts
        if key not in CORE_FACT_KEYS and value
    )
    return core, specifics


def _filled_fact_count(facts: tuple[ScanFact, ...]) -> int:
    return sum(1 for _key, _label, value in facts if str(value).strip())


def _uses_wait_layout(view: ScanView) -> bool:
    return view.phase in _WAIT_LAYOUT_PHASES


def _wait_current_chip(view: ScanView) -> int:
    """Return the pulsing stage index (0–3), or 4 when every chip is done."""

    if view.reextracting:
        return 1
    if view.phase in {"ready_diffs", "ready_draft"}:
        return 4
    stage = view.finalization_stage
    if view.phase == "deciding" and stage in {"", "complete"}:
        return 3
    if stage in {"validation", "invoice_build", "complete"}:
        return 3
    if stage == "reconciliation":
        return 2
    return 1


def _wait_bar_percent(view: ScanView) -> int:
    if view.reextracting:
        return 25  # Types are confirmed; the previous completed run is being refreshed.
    percent = max(0, min(100, int(view.finalization_percent or 0)))
    if view.phase in {"ready_diffs", "ready_draft"}:
        return 100
    if view.phase == "deciding" and (
        view.finalization_stage == "complete" or percent >= 100
    ):
        return 100
    return percent


def _classification_restarts(bundle: object) -> tuple[tuple[str, str, str], ...]:
    """Return one (filename, from_type, to_type) line per classification restart."""

    restarts: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for record in getattr(bundle, "documents", ()) or ():
        filename = source_filename(
            str(getattr(record, "parent_filename", "") or "")
            or str(getattr(record, "filename", "") or "")
        )
        if not filename or filename in seen:
            continue
        previous = ""
        for provenance in getattr(record, "provenance", ()) or ():
            if str(getattr(provenance, "source_type", "") or "") == (
                "deterministic_type_before_override"
            ):
                previous = str(getattr(provenance, "excerpt", "") or "").strip()
                break
        current = _record_type_value(record)
        if previous and current and previous != current:
            seen.add(filename)
            restarts.append((filename, previous, current))
    return tuple(restarts)


def _record_file_key(record: object) -> str:
    source_file_id = getattr(record, "source_file_id", None)
    if isinstance(source_file_id, int):
        return f"file:{source_file_id}"
    parent = str(getattr(record, "parent_filename", "") or "").strip()
    filename = str(getattr(record, "filename", "") or "").strip()
    return parent or source_filename(filename) or filename


def _record_display_filename(record: object) -> str:
    filename = source_filename(str(getattr(record, "filename", "") or "").strip())
    if filename:
        return filename
    parent = str(getattr(record, "parent_filename", "") or "").strip()
    return source_filename(parent) or parent


def _classified_overlay_for_row(
    row: ScanDocumentRow,
    classified: tuple[ScanDocumentRow, ...],
) -> ScanDocumentRow | None:
    """Return the classified row for one OCR upload, if any."""

    if row.file_id is not None:
        matched = next(
            (item for item in classified if item.file_id == row.file_id),
            None,
        )
        if matched is not None:
            return matched
    return next(
        (
            item
            for item in classified
            if filenames_match_upload(item.filename, row.filename)
        ),
        None,
    )


def _record_type_value(record: object) -> str:
    return str(getattr(getattr(record, "document_type", None), "value", "unknown") or "unknown")


def _record_role_value(record: object) -> str:
    return str(getattr(getattr(record, "role", None), "value", "") or "")


def aggregate_scan_documents(
    records: object,
    *,
    primary_filename: str = "",
) -> tuple[ScanDocumentRow, ...]:
    """Collapse page segments into one reviewer-facing row per uploaded file.

    The majority document type wins. The upload-radio filename is the only
    primary badge. Mixed page types stay one row.
    """

    primary_key = source_filename(primary_filename)
    grouped: dict[str, list[object]] = defaultdict(list)
    for record in records or ():
        key = _record_file_key(record)
        if not key:
            continue
        grouped[key].append(record)

    rows: list[ScanDocumentRow] = []
    for _group_key, group in grouped.items():
        filename = _record_display_filename(group[0])
        roles = [_record_role_value(item) for item in group]
        types = [_record_type_value(item) for item in group]
        counts = Counter(types)
        doc_type = counts.most_common(1)[0][0] if counts else "unknown"
        if counts:
            top_count = counts[doc_type]
            tied_types = {value for value, count in counts.items() if count == top_count}
            if {
                "transit_declaration",
                "transit_item_list",
            }.issubset(tied_types):
                doc_type = "transit_declaration"
        is_user_primary = bool(primary_key) and filenames_match_upload(
            filename, primary_key
        )
        if is_user_primary:
            role = "primary_goods_invoice"
        elif all(item in {"", "unknown"} for item in roles):
            role = "unknown"
        else:
            role = "supporting"
        type_label = document_type_label(doc_type)
        is_unknown = role == "unknown" or doc_type == "unknown"
        if role == "primary_goods_invoice":
            badge_label, badge_tone = t("flow.scan_badge_primary"), "info"
        elif is_unknown:
            badge_label, badge_tone = t("flow.scan_badge_unknown"), "warn"
        else:
            badge_label, badge_tone = t("flow.scan_badge_supporting"), "muted"
        majority = [item for item in group if _record_type_value(item) == doc_type] or group
        document_id = str(getattr(majority[0], "document_id", "") or "")
        source_file_id = getattr(majority[0], "source_file_id", None)
        rows.append(
            ScanDocumentRow(
                filename=filename,
                file_id=source_file_id if isinstance(source_file_id, int) else None,
                document_id=document_id,
                type_value=doc_type,
                type_label=type_label,
                status="done",
                is_primary=is_user_primary,
                is_unknown=is_unknown,
                icon_label=_icon_label(filename),
                badge_label=badge_label,
                badge_tone=badge_tone,
            )
        )
    return tuple(rows)


def blocked_stage_for_job(job: object) -> str:
    """Return the localized blocked-copy key suffix for a failed finalization."""

    finalization = getattr(job, "packet_finalization", None)
    status = getattr(getattr(finalization, "status", None), "value", "") or ""
    if status == "timed_out":
        return "timeout"
    stage = getattr(getattr(finalization, "stage", None), "value", "") or ""
    known = {"triage", "reconciliation", "validation", "invoice_build"}
    return stage if stage in known else "generic"


def build_scan_view(
    *,
    ocr_files: tuple[tuple[object, ...], ...],
    job: object | None,
    matrix: object | None,
    unknown_documents: tuple[str, ...] = (),
    type_overrides: dict[str, str] | None = None,
    file_type_overrides: dict[int, str] | None = None,
    reextracting: bool = False,
    error_message: str = "",
    reserved_job_id: str = "",
    preview_bundles: tuple[object, ...] = (),
) -> ScanView:
    """Project pipeline state into the scan-screen view model.

    Args:
        ocr_files: Tuples of (file_id, filename, ocr_status, is_primary) or
            the legacy (filename, ocr_status, is_primary).
        job: The reserved ``BatchJob`` once finalization started, else None.
        matrix: ``PacketComparisonMatrix`` once a bundle exists, else None.
        unknown_documents: Filenames still treated as unknown after overlays.
        type_overrides: document_id → reviewer type from ``RECLASSIFY_DOCUMENT``.
        file_type_overrides: upload file_id → reviewer or hinted type before
            the packet job exists.
        reextracting: True while Scan continue is applying reviewer type
            changes. Filename hints alone must not set this.
        error_message: Reviewer-facing error from a failed type apply.
        reserved_job_id: Session job id when the job object is not visible yet.
            Keeps Scan on the wait phase so a stale poll cannot flash types.
        preview_bundles: In-progress OCR/finalization bundles used to fill the
            extracted panel before ``job.document_bundle`` is attached.

    Returns:
        Deterministic ``ScanView`` with document rows and phase.
    """

    overrides = type_overrides or {}
    saved_bundle = getattr(job, "document_bundle", None)
    if saved_bundle is not None and not error_message:
        latest_runs = {trace.document_id: trace for trace in getattr(saved_bundle, "extraction_run_traces", ())}
        if any(trace.terminal_status.value == "failed" for trace in latest_runs.values()):
            error_message = t("flow.scan_partial_extraction")
    file_overrides = file_type_overrides or {}
    parsed = tuple(_parse_ocr_entry(entry) for entry in ocr_files)
    lang = get_lang()
    lines: list[ScanLogLine] = []
    facts: tuple[ScanFact, ...] = ()
    finalization_stage, finalization_percent, finalization_message = (
        _project_finalization(job)
    )

    failed_files = tuple(name for _, name, status, _ in parsed if status in _OCR_FAILED)
    ocr_terminal = bool(parsed) and all(
        status in _OCR_DONE | _OCR_FAILED for _, _, status, _ in parsed
    )
    user_primary = next(
        (name for _, name, _, is_primary in parsed if is_primary),
        "",
    )
    ocr_rows: list[ScanDocumentRow] = []
    for file_id, name, status, is_primary in parsed:
        hinted_type = _filename_type_hint(name)
        ocr_rows.append(
            ScanDocumentRow(
                filename=name,
                file_id=file_id,
                type_value=hinted_type,
                type_label=document_type_label(hinted_type) if hinted_type else "",
                status=_ocr_row_status(status),
                is_primary=is_primary,
                icon_label=_icon_label(name),
                badge_label=(
                    t("flow.scan_badge_primary")
                    if is_primary
                    else t("flow.scan_badge_supporting")
                ),
                badge_tone="info" if is_primary else "muted",
            )
        )

    required_ocr_failure = any(
        status in _OCR_FAILED
        and (
            is_primary
            or _filename_type_hint(name) in {"commercial_invoice", "proforma_invoice"}
        )
        for _, name, status, is_primary in parsed
    )
    if required_ocr_failure and ocr_terminal:
        done_count = sum(1 for row in ocr_rows if row.status in {"done", "failed"})
        return ScanView(
            phase="blocked_ocr",
            documents=tuple(ocr_rows),
            failed_files=failed_files,
            done_count=done_count,
            total_count=len(ocr_rows),
        )

    documents = list(ocr_rows)
    job_id = ""
    bundle = None
    if job is not None:
        job_id = str(getattr(job, "job_id", "") or "")
        bundle = getattr(job, "document_bundle", None)
        if not user_primary and bundle is not None:
            user_primary = str(getattr(bundle, "primary_goods_document", "") or "")
        if bundle is not None:
            classified = aggregate_scan_documents(
                getattr(bundle, "documents", ()) or (),
                primary_filename=user_primary,
            )
            merged: list[ScanDocumentRow] = []
            seen_ids: set[int] = set()
            seen_names: set[str] = set()
            for row in documents:
                overlay = _classified_overlay_for_row(row, classified)
                if overlay is None:
                    merged.append(row)
                    continue
                if overlay.file_id is not None:
                    seen_ids.add(overlay.file_id)
                seen_names.add(source_filename(overlay.filename).casefold())
                combined = replace(
                    overlay,
                    file_id=row.file_id if row.file_id is not None else overlay.file_id,
                    status=overlay.status if row.status == "pending" else row.status,
                    is_primary=row.is_primary or overlay.is_primary,
                    icon_label=row.icon_label or overlay.icon_label,
                    filename=row.filename or overlay.filename,
                )
                if combined.is_primary:
                    combined = replace(
                        combined,
                        badge_label=t("flow.scan_badge_primary"),
                        badge_tone="info",
                        is_unknown=False,
                    )
                merged.append(_apply_type_override(combined, overrides))
            for overlay in classified:
                if overlay.file_id is not None and overlay.file_id in seen_ids:
                    continue
                if source_filename(overlay.filename).casefold() in seen_names:
                    continue
                merged.append(_apply_type_override(overlay, overrides))
            documents = merged
            for restart_name, from_type, to_type in _classification_restarts(bundle):
                lines.append(
                    ScanLogLine(
                        text=t("flow.scan_type_restart").format(
                            filename=restart_name,
                            from_type=document_type_label(from_type),
                            to_type=document_type_label(to_type),
                        ),
                        tag=t("flow.scan_tag_triage"),
                        tone="ok",
                    )
                )

    if not job_id:
        job_id = str(reserved_job_id or "").strip()

    if bundle is not None:
        documents = [replace(row, evidence_status=_document_evidence_status(row, bundle)) for row in documents]

    unknown_keys = {source_filename(name) for name in unknown_documents}
    for index, row in enumerate(documents):
        if source_filename(row.filename) in unknown_keys and not (
            row.document_id and overrides.get(row.document_id) not in {"", "unknown", None}
        ):
            documents[index] = replace(
                row,
                is_unknown=True,
                type_value=row.type_value or "unknown",
                type_label=row.type_label or document_type_label("unknown"),
                badge_label=t("flow.scan_badge_unknown"),
                badge_tone="warn",
            )
    for filename in unknown_documents:
        display = source_filename(filename)
        if not any(source_filename(row.filename) == display for row in documents):
            documents.append(
                ScanDocumentRow(
                    filename=display,
                    type_value="unknown",
                    type_label=document_type_label("unknown"),
                    status="done",
                    is_unknown=True,
                    icon_label=_icon_label(display),
                    badge_label=t("flow.scan_badge_unknown"),
                    badge_tone="warn",
                )
            )

    for index, row in enumerate(documents):
        if row.type_value not in {"", "unknown"}:
            continue
        hinted = _filename_type_hint(row.filename)
        if not hinted:
            continue
        documents[index] = replace(
            row,
            type_value=hinted,
            type_label=document_type_label(hinted),
            is_unknown=False,
            badge_label=(
                t("flow.scan_badge_primary")
                if row.is_primary
                else t("flow.scan_badge_supporting")
            ),
            badge_tone="info" if row.is_primary else "muted",
        )

    for index, row in enumerate(documents):
        if row.file_id is None:
            continue
        overlay = str(file_overrides.get(row.file_id, "") or "").strip()
        if overlay:
            documents[index] = _with_type_value(row, overlay)
        elif row.status == "done" and row.type_value in {"", "unknown"}:
            documents[index] = _with_type_value(row, "unknown")

    diff_count = missing_count = match_count = 0
    required_missing = 0
    if matrix is not None and getattr(matrix, "fields", None):
        diff_count = int(getattr(matrix, "mismatch_count", 0))
        missing_count = int(getattr(matrix, "missing_count", 0))
        match_count = int(getattr(matrix, "match_count", 0))
        required_missing = sum(
            1
            for field_item in getattr(matrix, "fields", ())
            if str(getattr(field_item, "status", "") or "") == "missing"
            and getattr(field_item, "required", True)
        )
    facts = _collect_scan_facts(matrix, job, lang, preview_bundles)

    has_open_diffs = (
        bool(diff_count) or bool(required_missing) or bool(unknown_documents)
    )
    if matrix is not None and hasattr(matrix, "question_fields"):
        diff_count = len(matrix.question_fields)
        has_open_diffs = bool(matrix.question_fields)
    status_value = getattr(getattr(job, "status", None), "value", "") if job else ""
    bundle_ready = job is not None and getattr(job, "document_bundle", None) is not None
    unknown_count = sum(1 for row in documents if row.is_unknown)
    done_count = sum(1 for row in documents if row.status in {"done", "failed"})

    if (
        job is not None
        and status_value == "blocked_before_decision"
        and bundle_ready
    ):
        done_count = sum(1 for row in documents if row.status in {"done", "failed"})
        return ScanView(
            phase="ready_diffs" if has_open_diffs else "ready_draft",
            log_lines=tuple(lines),
            documents=tuple(documents),
            facts=facts,
            job_id=job_id,
            review_revision=getattr(getattr(job, "packet_review_command_log", None), "revision", 0),
            error_message=error_message,
            diff_count=diff_count,
            missing_count=missing_count,
            match_count=match_count,
            unknown_count=unknown_count,
            failed_files=failed_files,
            done_count=done_count,
            total_count=len(documents),
            reextracting=reextracting,
            finalization_stage=finalization_stage,
            finalization_percent=finalization_percent,
            finalization_message=finalization_message,
        )
    if job is not None and status_value == "blocked_before_decision":
        return ScanView(
            phase="blocked",
            log_lines=tuple(lines),
            documents=tuple(documents),
            facts=facts,
            job_id=job_id,
            review_revision=getattr(getattr(job, "packet_review_command_log", None), "revision", 0),
            block_stage=blocked_stage_for_job(job),
            unknown_count=unknown_count,
            failed_files=failed_files,
            done_count=sum(1 for row in documents if row.status in {"done", "failed"}),
            total_count=len(documents),
            reextracting=reextracting,
            finalization_stage=finalization_stage,
            finalization_percent=finalization_percent,
            finalization_message=finalization_message,
        )

    if not ocr_terminal:
        phase: ScanPhase = "ocr"
    elif job is None:
        phase = "finalizing" if job_id else "ready_types"
    elif getattr(job, "document_bundle", None) is None or matrix is None:
        phase = "finalizing"
    elif status_value in {"awaiting_review", "complete"}:
        phase = "ready_diffs" if has_open_diffs else "ready_draft"
    else:
        phase = "deciding"

    done_count = sum(1 for row in documents if row.status in {"done", "failed"})
    return ScanView(
        phase=phase,
        log_lines=tuple(lines),
        documents=tuple(documents),
        facts=facts,
        job_id=job_id,
        review_revision=getattr(getattr(job, "packet_review_command_log", None), "revision", 0),
        error_message=error_message,
        diff_count=diff_count,
        missing_count=missing_count,
        match_count=match_count,
        unknown_count=unknown_count,
        failed_files=failed_files,
        done_count=done_count,
        total_count=len(documents),
        reextracting=reextracting,
        finalization_stage=finalization_stage,
        finalization_percent=finalization_percent,
        finalization_message=finalization_message,
    )


def scan_type_field_name(*, file_id: int | None = None, document_id: str = "") -> str:
    """Return the unique Scan type field name for one uploaded file."""

    if file_id is not None:
        return f"document_type_{file_id}"
    token = str(document_id or "").strip()
    if token:
        return f"document_type_{token}"
    return "document_type"


def _type_select(view: ScanView, row: ScanDocumentRow) -> object:
    tone = "warn" if row.is_unknown or row.type_value == "unknown" else (
        "info" if row.is_primary else "muted"
    )
    options: list[object] = []
    selected_type = row.type_value or "unknown"
    for value in FLOW_SCAN_TYPE_VALUES:
        option_attrs: dict[str, object] = {"value": value}
        if value == selected_type:
            option_attrs["selected"] = True
        options.append(Option(document_type_label(value), **option_attrs))
    field_name = scan_type_field_name(file_id=row.file_id, document_id=row.document_id)
    attrs: dict[str, object] = {
        "name": field_name,
        "id": field_name,
        "cls": f"flow-type-select is-{tone}",
        "autocomplete": "off",
        # The response replaces the entire panel. Keep another dropdown (or
        # Continue) from making a choice that hx-sync would drop mid-save.
        "hx_disabled_elt": "#flow-scan-panel select, #flow-scan-panel button",
    }
    type_busy = view.reextracting or view.phase in {"finalizing", "deciding"}
    if type_busy or row.file_id is None:
        attrs["disabled"] = True
    elif view.job_id and row.document_id:
        attrs.update(
            {
                "hx_post": (
                    f"/batch/flow/{view.job_id}/document/{row.document_id}/type"
                ),
                "hx_trigger": "change",
                "hx_include": "this",
                **flow_scan_panel_swap_attrs(),
                **flow_scan_panel_sync_attrs(),
            }
        )
    else:
        attrs.update(
            {
                "hx_post": f"/batch/flow/file/{row.file_id}/type",
                "hx_trigger": "change",
                "hx_include": "this",
                **flow_scan_panel_swap_attrs(),
                **flow_scan_panel_sync_attrs(),
            }
        )
    return Select(*options, **attrs)


def _document_evidence_status(row: ScanDocumentRow, bundle: object) -> str:
    """Report extraction presence, never downstream admission or legal validity."""
    if row.type_value in {"other", "unknown", ""}:
        return "review_only"
    results = [result for result in getattr(bundle, "schema_extraction_results", ())
               if row.document_id and result.document_id == row.document_id]
    if not results:
        return "not_checked"
    result = max(results, key=lambda item: item.decided_at)
    if result.document_type.value != row.type_value:
        return "not_checked"
    if str(getattr(result.status, "value", result.status)) in {"failed", "timed_out"}:
        return "failed"
    prefixes = ("goods.",) if row.type_value == "safety_data_sheet" else ("reference.", "transport.", "package.") if row.type_value == "tir_carnet" else ("",)
    present = any(field.key.startswith(prefixes) and field.value not in (None, "") for field in result.fields)
    if row.type_value == "safety_data_sheet":
        present = present or any(any(getattr(line, key, None) for key in
            ("material_family", "product_form", "polymer_type", "grade_or_application", "description")) for line in result.line_items)
    else:
        present = present or bool(result.line_items)
    return "extracted" if present else "empty"


def _doc_row(view: ScanView, row: ScanDocumentRow) -> object:
    """Render one uploaded file on the scan list."""

    hint = (
        Div(t("flow.scan_preview"), cls="flow-doc-hint")
        if row.status == "done" and row.file_id is not None
        else None
    )
    filename_attrs: dict[str, object] = {
        "cls": "flow-doc-file",
        "type": "button",
    }
    if row.file_id is not None:
        filename_attrs.update(
            {
                "hx_get": f"/batch/flow/file/{row.file_id}/preview",
                "hx_target": "#flow-modal",
                "hx_swap": "innerHTML",
                "hx_trigger": "click, keyup[key=='Enter']",
                "title": t("flow.scan_preview"),
            }
        )
    file_cell = Button(
        Span(row.icon_label, cls="flow-doc-icon", aria_hidden="true"),
        Div(Div(row.filename, cls="flow-doc-name"), hint),
        **filename_attrs,
    )
    classified = bool(str(row.type_value or "").strip())
    if row.status == "pending":
        aside = Div(
            Div(cls="flow-skel flow-skel-lg", aria_hidden="true"),
            Span(t("flow.scan_waiting"), cls="visually-hidden"),
            cls="flow-doc-aside",
        )
    elif row.status == "processing":
        aside = Div(
            Div(
                Span(cls="flow-spinner"),
                t("flow.scan_processing"),
                cls="flow-doc-state is-processing",
            ),
            cls="flow-doc-aside",
        )
    elif row.status == "done" and row.file_id is None and not classified:
        aside = Div(
            Div(
                Span(cls="flow-spinner"),
                t("flow.scan_classifying"),
                cls="flow-doc-state is-processing",
            ),
            cls="flow-doc-aside",
        )
    elif row.status == "failed":
        aside = Div(
            flow_badge(t("flow.ocrfail_failed_badge"), "err"),
            cls="flow-doc-aside",
        )
    else:
        aside = Div(
            _type_select(view, row),
            cls="flow-doc-aside",
        )
    return Div(file_cell, aside, cls="flow-doc-row")



def _scan_compared_hint(view: ScanView) -> str:
    total = view.diff_count + view.missing_count + view.match_count
    message = t("flow.scan_compared").format(
        total=total,
        matches=view.match_count,
        diffs=view.diff_count,
        missing=view.missing_count,
    )
    if view.unknown_count:
        return f"{message} {t('flow.scan_summary_unknown').format(count=view.unknown_count)}"
    return message


def _scan_fact_row(label: str, value: str, *, labeled: bool) -> object:
    """Render one extracted-fact row or an unlabeled skeleton."""

    if not labeled:
        return Div(
            Div(cls="flow-skel is-label", aria_hidden="true"),
            Div(cls="flow-skel is-value", aria_hidden="true"),
            cls="flow-fact-row is-anon",
        )
    if not str(value).strip():
        return Div(
            Span(label, cls="k"),
            Div(cls="flow-skel is-value", aria_hidden="true"),
            cls="flow-fact-row",
        )
    return Div(
        Span(label, cls="k"),
        Span(value, cls="v"),
        cls="flow-fact-row",
    )


def _scan_extracted_panel(view: ScanView) -> object:
    """Render core skeletons plus valued shipment specifics."""

    core, specifics = split_scan_facts(view.facts)
    filled = _filled_fact_count(view.facts)
    core_rows = tuple(
        _scan_fact_row(label, value, labeled=True) for _key, label, value in core
    )
    if specifics:
        spec_rows: tuple[object, ...] = tuple(
            _scan_fact_row(label, value, labeled=True)
            for _key, label, value in specifics
        )
    else:
        spec_rows = tuple(
            _scan_fact_row("", "", labeled=False)
            for _ in range(_SPECIFIC_SKELETON_COUNT)
        )
    compare = None
    if view.diff_count or view.missing_count:
        compare = Div(_scan_compared_hint(view), cls="flow-compare-note")
    return Div(
        Div(
            H3(t("flow.scan_extracted")),
            Span(
                t("flow.scan_facts_count").format(count=filled),
                cls="flow-muted",
                style="font-size:12px;font-weight:500",
            ),
            cls="flow-card-h",
        ),
        Div(t("flow.scan_core_heading"), cls="flow-bucket-h"),
        Div(*core_rows, cls="flow-bucket"),
        Div(t("flow.scan_specifics_heading"), cls="flow-bucket-h is-split"),
        Div(*spec_rows, cls="flow-bucket"),
        compare,
        cls="flow-card flow-extracted-card",
    )


def _scan_wait_documents_card(view: ScanView) -> object:
    waiting = view.reextracting or view.phase in {"finalizing", "deciding"}
    lock_note = (
        Div(t("flow.scan_types_locked"), cls="lock-note") if waiting else None
    )
    badge = (
        flow_badge(t("flow.scan_ready"), "ok")
        if not waiting
        else flow_badge(t("flow.scan_docs_count").format(total=view.total_count), "info")
    )
    return Div(
        Div(
            Div(H3(t("flow.scan_list_title")), lock_note),
            badge,
            cls="flow-card-h",
        ),
        Div(*(_doc_row(view, row) for row in view.documents)),
        cls="flow-card",
    )


def _scan_wait_stages(view: ScanView) -> object:
    current = _wait_current_chip(view)
    labels = (
        t("flow.scan_stage_types_done"),
        t("flow.scan_stage_extract"),
        t("flow.scan_stage_reconcile"),
        t("flow.scan_stage_diffs"),
    )
    items: list[object] = []
    for index, label in enumerate(labels):
        if current >= 4 or index < current:
            state = "is-done"
            kicker = t("flow.scan_stage_done")
        elif index == current:
            state = "is-current"
            kicker = t("flow.scan_stage_now")
        else:
            state = ""
            kicker = t("flow.scan_stage_next")
        items.append(
            Li(
                Div(kicker, cls="k"),
                Div(label, cls="v"),
                cls=f"stage-item {state}".strip(),
            )
        )
    return Ol(*items, cls="flow-wait-stages")


def _scan_wait_status_line(view: ScanView) -> str:
    if view.reextracting:
        return t("flow.scan_reextracting")
    if view.phase == "deciding":
        return t("flow.scan_deciding")
    if view.phase == "finalizing":
        return t("flow.scan_finalizing")
    return t("flow.scan_extracted")


def _scan_wait_status_card(view: ScanView) -> object:
    """One live region for wait progress. Spinner lives here only."""

    waiting = view.reextracting or view.phase in {"finalizing", "deciding"}
    strong = _scan_wait_status_line(view)
    micro = "" if view.reextracting else view.finalization_message or strong
    filled = _filled_fact_count(view.facts)
    percent = _wait_bar_percent(view)
    if waiting:
        now = Div(
            Span(cls="flow-spinner", aria_hidden="true"),
            Div(
                Strong(strong),
                Span(micro, cls="flow-micro") if micro else None,
            ),
            cls="flow-wait-now",
        )
    else:
        now = Div(
            Div(Strong(t("flow.scan_extracted"))),
            cls="flow-wait-now is-done",
        )
    return Div(
        Div(
            Div(
                now,
                Div(
                    Span(t("flow.scan_facts_count").format(count=filled)),
                    Span(
                        t("flow.scan_docs_count").format(total=view.total_count),
                        cls="flow-wait-count-sub",
                    ),
                    cls="flow-wait-count",
                ),
                cls="flow-wait-top",
            ),
            Div(
                Div(cls="flow-progress-fill", style=f"width:{percent}%"),
                cls="flow-progress",
                role="progressbar",
                aria_valuemin="0",
                aria_valuemax="100",
                aria_valuenow=str(percent),
            ),
            _scan_wait_stages(view),
            cls="flow-wait-status",
        ),
        cls="flow-card",
        aria_live="polite",
    )


def _scan_wait_body(view: ScanView) -> object:
    waiting = view.phase in {"finalizing", "deciding"}
    title = t("flow.scan_title_extracting") if waiting else t("flow.scan_title_done")
    lead = t("flow.scan_lead_extracting") if waiting else t("flow.scan_lead_done")
    tip = P(t("flow.scan_preview_tip"), cls="flow-tip") if waiting else None
    note = flow_banner(view.error_message, "err") if view.error_message else None
    return Div(
        H1(title),
        P(lead, cls="flow-lead"),
        tip,
        note,
        Button(t("flow.scan_retry_analysis"), hx_post="/batch/flow/analyze", hx_target="#flow-root",
               hx_swap="innerHTML", cls="flow-btn flow-btn-secondary") if view.error_message else None,
        _scan_wait_status_card(view),
        Div(
            _scan_wait_documents_card(view),
            _scan_extracted_panel(view),
            cls="flow-wait-grid",
        ),
        cls="flow-stage",
        style="padding-bottom:0",
    )


def _blocked_banner(view: ScanView) -> object:
    """Render a localized blocked-state explanation with a next step."""

    stage = view.block_stage or "generic"
    return flow_banner(
        Div(
            Div(
                t(f"flow.blocked_{stage}_title"),
                style="font-weight:700;margin-bottom:8px",
            ),
            P(t(f"flow.blocked_{stage}_body"), style="margin:0 0 8px"),
            P(t(f"flow.blocked_{stage}_next"), style="margin:0"),
        ),
        "err",
        )


def _scan_footer(view: ScanView) -> object:
    """Render footer actions for the current scan phase."""

    back = A(
        t("flow.scan_back"),
        href="/batch/flow",
        cls="flow-btn flow-btn-secondary",
        style="text-decoration:none",
    )
    if view.phase == "blocked":
        return flow_footer(
            Span(
                t(f"flow.blocked_{view.block_stage or 'generic'}_next"),
                cls="flow-hint",
            ),
            Div(cls="flow-spacer"),
            Button(
                t("flow.scan_retry_analysis"),
                cls="flow-btn flow-btn-primary",
                hx_post="/batch/flow/analyze",
                hx_target="#flow-analyze-error",
                hx_swap="innerHTML",
                **flow_step_request_attrs(),
            ),
            A(
                t("flow.scan_back_to_upload"),
                href="/batch/flow",
                cls="flow-btn flow-btn-secondary",
                style="text-decoration:none",
            ),
        )
    if view.phase == "ready_types":
        types_ready = view.phase in {"ready_diffs", "ready_draft"} or scan_completed_files_have_types(view)
        continue_btn = Button(
            t("flow.scan_confirm_types"),
            cls="flow-btn flow-btn-primary",
            type="button",
            hx_post="/batch/flow/scan/confirm",
            hx_include="#flow-scan-panel select[name^='document_type_']",
            **flow_click_only_attrs(),
            **flow_scan_panel_swap_attrs(),
            **flow_step_request_attrs(),
            **flow_scan_panel_sync_attrs(),
        )
        retry = (
            Button(
                t("flow.ocrfail_retry"),
                cls="flow-btn flow-btn-secondary",
                hx_post="/batch/flow/ocr/retry",
                hx_target="#flow-scan-panel",
                hx_swap="outerHTML",
                **flow_step_request_attrs(),
            )
            if view.failed_files
            else None
        )
        return flow_footer(
            Span(
                t("flow.scan_confirm_hint")
                if types_ready
                else t("flow.scan_confirm_incomplete"),
                cls="flow-hint",
            ),
            Div(cls="flow-spacer"),
            retry,
            back,
            continue_btn,
        )
    if view.phase == "ready_diffs" and view.job_id:
        continue_btn: object
        if view.reextracting:
            continue_btn = Button(
                t("flow.scan_to_diffs"),
                cls="flow-btn flow-btn-primary",
                type="button",
                disabled=True,
            )
        else:
            continue_btn = Button(
                t("flow.scan_to_diffs"),
                cls="flow-btn flow-btn-primary",
                type="button",
                hx_post=f"/batch/flow/{view.job_id}/scan/continue",
                hx_vals='{"next": "diffs"}',
                hx_include="#flow-scan-panel select[name^='document_type_']",
                hx_target="#flow-root",
                hx_swap="outerHTML",
                **flow_click_only_attrs(),
                **flow_step_request_attrs(),
                **flow_scan_panel_sync_attrs(),
            )
        return flow_footer(
            Span(_scan_compared_hint(view), cls="flow-hint"),
            Div(cls="flow-spacer"),
            back,
            continue_btn,
        )
    if view.phase == "ready_draft" and view.job_id:
        retry = (
            Button(
                t("flow.ocrfail_retry"),
                cls="flow-btn flow-btn-secondary",
                hx_post="/batch/flow/ocr/retry",
                hx_target="#flow-scan-panel",
                hx_swap="outerHTML",
                **flow_step_request_attrs(),
            )
            if view.failed_files
            else None
        )
        continue_btn = (
            Button(
                t("flow.scan_to_draft"),
                cls="flow-btn flow-btn-primary",
                type="button",
                disabled=True,
            )
            if view.reextracting
            else Button(
                t("flow.scan_to_draft"),
                cls="flow-btn flow-btn-primary",
                type="button",
                hx_post=f"/batch/flow/{view.job_id}/scan/continue",
                hx_vals=json.dumps({"next": "draft", "expected_revision": view.review_revision}),
                hx_include="#flow-scan-panel select[name^='document_type_']",
                hx_target="#flow-root",
                hx_swap="outerHTML",
                **flow_click_only_attrs(),
                **flow_step_request_attrs(),
                **flow_scan_panel_sync_attrs(),
            )
        )
        return flow_footer(
            Span(t("flow.scan_footer_hint"), cls="flow-hint"),
            Div(cls="flow-spacer"),
            retry,
            back,
            continue_btn,
        )
    next_label = (
        t("flow.scan_to_draft") if view.phase == "ready_draft" else t("flow.scan_to_diffs")
    )
    if view.phase in {"finalizing", "deciding"}:
        return flow_footer(
            Span(t("flow.scan_wait_cta"), cls="flow-hint"),
            Div(cls="flow-spacer"),
            back,
        )
    hint = (
        t("flow.scan_running_hint")
        if not view.terminal
        else t("flow.scan_footer_hint")
    )
    return flow_footer(
        Span(hint, cls="flow-hint"),
        Div(cls="flow-spacer"),
        back,
        Button(next_label, cls="flow-btn flow-btn-primary", type="button", disabled=True),
    )


def _render_ocr_blocked(view: ScanView) -> object:
    """Offer recovery when any uploaded document could not be read."""

    failed = ", ".join(view.failed_files) or t("flow.ocrfail_failed_badge")
    primary_failed = any(row.is_primary and row.status == "failed" for row in view.documents)
    rows = []
    for row in view.documents:
        badge = (
            flow_badge(t("flow.ocrfail_failed_badge"), "err")
            if row.status == "failed"
            else flow_badge(t("flow.ocrfail_ok_badge"), "ok")
        )
        rows.append(
            Div(
                Div(
                    Div(row.filename, style="font-weight:600;color:#0F172A"),
                    Div(row.type_label, cls="flow-muted"),
                    style="flex:1",
                ),
                badge,
                cls="flow-file-row",
            )
        )
    return Div(
        Div(
            H1(t("flow.ocrfail_title" if primary_failed else "flow.ocrfail_packet_title")),
            P(t("flow.ocrfail_packet_lead"), cls="flow-lead"),
            flow_banner(t("flow.ocrfail_packet_banner").format(files=failed), "err"),
            Div(*rows, cls="flow-card") if rows else None,
            cls="flow-stage",
            style="padding-top:0",
        ),
        flow_footer(
            Span(t("flow.ocrfail_packet_hint"), cls="flow-hint"),
            Div(cls="flow-spacer"),
            Button(
                t("flow.ocrfail_retry"),
                cls="flow-btn flow-btn-secondary",
                hx_post="/batch/flow/ocr/retry",
                hx_target="#flow-scan-panel",
                hx_swap="outerHTML",
                **flow_step_request_attrs(),
            ),
            A(
                t("flow.ocrfail_packet_back"),
                href="/batch/flow",
                cls="flow-btn flow-btn-primary",
                style="text-decoration:none",
            ),
        ),
        id="flow-scan-panel",
        **flow_root_guard_attrs(),
    )


def _scan_list_poll_href(job_id: str = "") -> str:
    """Return the Scan poll URL, carrying a job id so wait cannot flash types."""

    token = str(job_id or "").strip()
    if not token:
        return "/batch/flow/scan/list"
    return f"/batch/flow/scan/list?job_id={quote(token, safe='')}"


def _scan_poller(view: ScanView) -> object | None:
    """Poll from a sibling with no buttons so Continue cannot inherit every 1.2s."""

    if view.terminal:
        return None
    return Div(
        id="flow-scan-poller",
        style="display:none",
        aria_hidden="true",
        hx_get=_scan_list_poll_href(view.job_id),
        hx_trigger="every 1.2s",
        hx_sync="this:replace",
        **flow_scan_panel_swap_attrs(),
    )


def render_scan_list_panel(view: ScanView) -> object:
    """Render the polling scan panel (document list + footer CTA).

    Args:
        view: Current scan projection.

    Returns:
        FastHTML div with id ``flow-scan-panel``; keeps polling until the
        view is terminal.
    """

    if view.phase == "blocked_ocr":
        return _render_ocr_blocked(view)

    panel_children: list[object]
    if _uses_wait_layout(view):
        panel_children = [_scan_wait_body(view), _scan_footer(view)]
    else:
        header_meta: object
        if view.phase in {"ready_diffs", "ready_draft"}:
            header_meta = flow_badge(t("flow.scan_ready"), "ok")
        else:
            header_meta = Span(
                f"{view.done_count} / {view.total_count}",
                cls="flow-muted",
                style="font-size:12px;font-weight:500",
            )

        note = None
        if view.error_message:
            note = flow_banner(view.error_message, "err")
        elif view.phase == "blocked":
            note = _blocked_banner(view)

        done = view.phase in {"ready_diffs", "ready_draft", "ready_types"}
        title = t("flow.scan_title_done") if done else t("flow.scan_title")
        if view.phase == "ready_types":
            lead = t("flow.scan_lead_types")
            progress = None
        elif done:
            lead = t("flow.scan_lead_done")
            progress = None
        elif not view.terminal:
            lead = t("flow.scan_progress").format(
                done=view.done_count, total=view.total_count
            )
            progress = flow_progress_bar(done=view.done_count, total=view.total_count)
        else:
            lead = t("flow.scan_lead")
            progress = None

        panel_children = [
            Div(
                H1(title),
                P(lead, cls="flow-lead"),
                progress,
                note,
                Div(
                    Div(
                        Div(
                            H3(t("flow.scan_list_title")),
                            header_meta,
                            cls="flow-card-h",
                        ),
                        Div(*(_doc_row(view, row) for row in view.documents)),
                        cls="flow-card",
                    ),
                    cls="flow-scan-wrap",
                ),
                cls="flow-stage",
                style="padding-bottom:0",
            ),
            _scan_footer(view),
        ]

    return Div(
        _scan_poller(view),
        *panel_children,
        id="flow-scan-panel",
        **flow_root_guard_attrs(),
    )


def render_scan_log_panel(view: ScanView) -> object:
    """Alias for the v3 list panel so existing poll routes keep working."""

    return render_scan_list_panel(view)


def render_document_preview(
    file_id: int,
    filename: str,
    mime_type: str = "",
    page: int = 1,
) -> object:
    """Render the source-document viewer modal.

    Args:
        file_id: Session-owned batch file id.
        filename: Display name.
        mime_type: Stored MIME type, used to pick img vs iframe.

    Returns:
        Overlay HTML. Zoom is client-side; no fields are extracted.
    """

    stream = f"/batch/file/{file_id}/stream"
    is_image = mime_type.startswith("image/") or filename.lower().endswith(
        (".png", ".jpg", ".jpeg", ".webp", ".gif")
    )
    frame = (
        Div(
            id="flow-preview-frame",
            data_zoom="1",
            cls="flow-preview-frame",
            style=f"background-image:url('{stream}');background-size:contain;background-repeat:no-repeat;background-position:top center;height:100%;",
        )
        if is_image
        else Iframe(
            src=f"{stream}#page={max(1, page)}&view=FitH",
            title=filename or t("flow.scan_preview_title"),
            cls="flow-preview-frame",
            id="flow-preview-frame",
            data_zoom="1",
            style="border:0;height:100%;width:100%;",
        )
    )
    zoom_script = Script(
        """
        window.flowPreviewZoom = function(delta) {
          var frame = document.getElementById('flow-preview-frame');
          var label = document.getElementById('flow-preview-zoom');
          if (!frame) return;
          var current = parseFloat(frame.getAttribute('data-zoom') || '1');
          var next = Math.round((current + delta) * 100) / 100;
          if (next < 0.75) next = 0.75;
          if (next > 1.75) next = 1.75;
          frame.setAttribute('data-zoom', String(next));
          frame.style.transform = 'scale(' + next + ')';
          if (label) label.textContent = Math.round(next * 100) + '%';
        };
        """
    )
    return Div(
        Div(
            Div(
                H2(filename or t("flow.scan_preview_title")),
                Div(
                    Button(
                        "−",
                        type="button",
                        cls="flow-btn flow-btn-secondary",
                        onclick="flowPreviewZoom(-0.25)",
                    ),
                    Span("100%", id="flow-preview-zoom", cls="flow-viewer-zoom"),
                    Button(
                        "+",
                        type="button",
                        cls="flow-btn flow-btn-secondary",
                        onclick="flowPreviewZoom(0.25)",
                    ),
                    Button(
                        t("flow.scan_preview_close"),
                        cls="flow-btn flow-btn-secondary",
                        hx_get="/batch/flow/modal/close",
                        hx_target="#flow-modal",
                        hx_swap="innerHTML",
                    ),
                    cls="flow-viewer-tools",
                ),
                cls="flow-viewer-h",
            ),
            Div(frame, cls="flow-viewer-b"),
            zoom_script,
            cls="flow-viewer",
        ),
        cls="flow-modal-back flow-preview-back",
        onclick="if(event.target===this) this.remove()",
    )


def render_flow_scan_page(view: ScanView) -> object:
    """Render the full scan screen shell (screen 2).

    Args:
        view: Initial scan projection (usually phase ``ocr``).

    Returns:
        FastHTML element tree with the polling panel.
    """

    return Div(
        flow_styles(),
        flow_meta_bar(packet_label=flow_packet_label(job_id=view.job_id)),
        flow_stepper("scan", skip_diffs=view.phase == "ready_draft"),
        render_scan_log_panel(view),
        Div(id="flow-analyze-error"),
        Div(id="flow-modal"),
        flow_busy_overlay(),
        id="flow-root",
        **flow_root_guard_attrs(),
    )
