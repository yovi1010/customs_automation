"""Screen 4 — draft declaration with TARIC/origin/valuation side sheets."""

from __future__ import annotations

import json
import math
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fasthtml.common import (
    H1,
    H2,
    A,
    Button,
    Col,
    Colgroup,
    Details,
    Div,
    Form,
    Input,
    Li,
    Label,
    P,
    Script,
    Span,
    Strong,
    Summary,
    Table,
    Tbody,
    Td,
    Th,
    Thead,
    Tr,
    Ul,
)

from app.i18n import t, t_strict
from app.review_issue_localization import localize_review_issue, review_issue_document_label
from customs_assistant.batch.draft_valuation import build_draft_valuation, draft_invoice_header_total, draft_invoice_basis
from app.pages.batch_flow.duty_panel import render_duty_estimate
from app.pages.batch_flow.scan import source_filename
from app.pages.batch_flow.source_review import source_action, source_revision
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_banner,
    flow_busy_overlay,
    flow_footer,
    flow_meta_bar,
    flow_packet_label,
    flow_processing_banner,
    flow_stepper,
    flow_styles,
    source_card,
    taric_code_html,
)
from customs_assistant.batch.duty_estimate import build_duty_estimate
from customs_assistant.batch.duty_treatment import (
    EU_ORIGIN_NO_IMPORT_DUTY,
    EU_TR_CUSTOMS_UNION_ATR,
)
from customs_assistant.batch.origin_precedence import effective_origin
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
from customs_assistant.core.countries import normalize_country_code

_TYPED_ORIGIN_REASONS = frozenset(
    {
        "diff_resolution_value_pick",
        "flow_draft_manual_override",
    }
)
_LOOKUP_MISSING_NEEDLE = "did not return an ad valorem"


def _matrix_field(matrix: object, field_key: str) -> object | None:
    for field_item in getattr(matrix, "fields", ()) or ():
        if getattr(field_item, "field_key", "") == field_key:
            return field_item
    return None


def _matrix_value(matrix: object, field_key: str) -> str:
    field_item = _matrix_field(matrix, field_key)
    if field_item is None:
        return ""
    return str(
        getattr(field_item, "selected_value", "")
        or getattr(field_item, "agreed_value", "")
        or (
            getattr(field_item, "sources")[0].value_text
            if getattr(field_item, "sources", None)
            else ""
        )
    )


def _reviewed_value(reviewed_values: dict[str, str], field_key: str) -> str:
    return str(reviewed_values.get(field_key) or "")


def _usable_origin(raw: object) -> str:
    text = str(raw or "").strip()
    if not text or text in {"—", "=", "-"} or text.casefold() in {"n/a", "na"}:
        return ""
    code = normalize_country_code(text)
    if code:
        return code
    compact = "".join(ch for ch in text if ch.isalpha())
    if len(compact) == 2:
        return compact.upper()
    return text


def _amount_with_currency(currency: str, amount: str) -> str:
    """Join currency and amount without repeating a code already in the amount."""

    text = str(amount or "").strip()
    code = str(currency or "").strip()
    if not text:
        return code
    if code and code.casefold() in text.casefold():
        return text
    if code:
        return f"{code} {text}".strip()
    return text


def _display_value(
    matrix: object,
    reviewed_values: dict[str, str],
    field_key: str,
) -> str:
    return _reviewed_value(reviewed_values, field_key) or _matrix_value(matrix, field_key)


def _normalize_compare(text: str, *, origin: bool) -> str:
    if origin:
        return _usable_origin(text)
    return " ".join(str(text or "").casefold().split())


def _matching_sources(
    field_item: object | None,
    displayed: str,
    *,
    origin: bool,
) -> list[object]:
    if field_item is None or not str(displayed or "").strip():
        return []
    target = _normalize_compare(displayed, origin=origin)
    if not target:
        return []
    matched: list[object] = []
    for source in getattr(field_item, "sources", None) or ():
        value = str(getattr(source, "value_text", "") or "")
        compared = _normalize_compare(value, origin=origin)
        if not compared:
            continue
        if origin:
            if compared == target:
                matched.append(source)
            continue
        if target in compared or compared in target:
            matched.append(source)
    return matched


def _document_chip_meta(filename: str) -> str:
    """Return a short chip label for the document a value was extracted from."""

    short = source_filename(filename).replace("\\", "/").rsplit("/", 1)[-1].strip()
    folded = short.casefold()
    tokens = {part for part in re.split(r"[^a-z0-9а-я]+", folded) if part}
    if tokens & {"pack", "packing", "colli"} or "packing" in folded or "опаков" in folded:
        return t("flow.draft_chip_packing_meta")
    if tokens & {"cmr", "waybill"}:
        return t("flow.draft_chip_from_cmr")
    if tokens & {"invoice", "faktura", "facture", "fakt"} or "invoice" in folded:
        return t("flow.draft_chip_origin_meta")
    if short:
        return t("flow.draft_chip_from_document").format(source=short)
    return t("flow.draft_chip_origin_meta")


def _command_targets_origin(command: object) -> bool:
    target = str(
        getattr(command, "target_id", "") or getattr(command, "field_key", "") or ""
    )
    return target == "country.origin_country" or target.endswith(".origin_country")


def _origin_is_user_typed(
    *,
    job: object | None,
    item: object,
    matrix: object,
    reviewed_values: dict[str, str],
    displayed: str,
) -> bool:
    displayed_origin = _usable_origin(displayed)
    if not displayed_origin:
        return False
    for record in getattr(item, "origin_override_records", ()) or ():
        if str(getattr(record, "reason", "") or "") in _TYPED_ORIGIN_REASONS:
            return True
    field = _matrix_field(matrix, "country.origin_country")
    if _matching_sources(field, displayed, origin=True):
        return False
    if job is not None:
        state = getattr(job, "review_state", None)
        log = getattr(state, "command_log", None) or ()
        for command in log:
            reason = str(getattr(command, "reason", "") or "")
            if reason not in _TYPED_ORIGIN_REASONS or not _command_targets_origin(command):
                continue
            after = str(getattr(command, "after_value", "") or "")
            if not after or _usable_origin(after) == displayed_origin:
                return True
    reviewed = _usable_origin(reviewed_values.get("country.origin_country", ""))
    if reviewed != displayed_origin:
        return False
    status = str(getattr(field, "status", "") or "") if field is not None else ""
    return status != "match"


def _field_chip_meta(
    *,
    field_key: str,
    displayed: str,
    matrix: object,
    reviewed_values: dict[str, str],
    job: object | None,
    item: object,
    fallback_extracted: bool = False,
) -> str:
    text = str(displayed or "").strip()
    if not text or text == "—":
        return ""
    origin = field_key == "country.origin_country"
    if origin and _origin_is_user_typed(
        job=job,
        item=item,
        matrix=matrix,
        reviewed_values=reviewed_values,
        displayed=text,
    ):
        return t("flow.draft_chip_origin_typed")
    field = _matrix_field(matrix, field_key)
    matching = _matching_sources(field, text, origin=origin)
    if matching:
        return _document_chip_meta(str(getattr(matching[0], "source_document", "") or ""))
    sources = list(getattr(field, "sources", None) or []) if field is not None else []
    if sources:
        return _document_chip_meta(str(getattr(sources[0], "source_document", "") or ""))
    if origin or fallback_extracted:
        return t("flow.draft_chip_origin_meta")
    return ""


def _measure_chip(
    job_id: str,
    field_key: str,
    value: str,
    meta: str,
) -> object:
    return Div(
        _draft_input(
            job_id,
            field_key,
            value,
            extra_cls="flow-mono flow-measure-value",
        ),
        Span(meta or "\u00a0", cls="flow-chip-meta"),
        cls="flow-cell-chip flow-measure-chip",
    )


def _weight_display(value: str) -> str:
    """Normalize unambiguous mass tokens while retaining source precision."""
    from customs_assistant.core.observations import ExactCustomsNumber
    from customs_assistant.core.measurement_units import to_kg

    token = re.sub(r"\s*kgs?\s*$", "", value, flags=re.I).strip()
    mass_unit = re.search(r"\s*(mt|tonnes?|tons?|t|g|lbs?)\s*$", token, flags=re.I)
    unit = mass_unit.group(1) if mass_unit else "kg"
    if mass_unit:
        token = token[:mass_unit.start()].strip()
    try:
        number = ExactCustomsNumber.parse(token, locale=None)
        if number.value is not None and number.value.is_finite() and not number.requires_review:
            kilograms = to_kg(number.value, unit)
            if kilograms is None:
                return value
            places = max(2, number.scale or 0)
            return f"{kilograms:,.{places}f}".replace(",", " ").replace(".", ",")
    except ValueError:
        pass
    return value if mass_unit else token


def _line_measure_chip(
    job_id: str,
    line_number: int,
    field: str,
    value: str,
    meta: str,
    *,
    item: object | None = None,
    job: object | None = None,
) -> object:
    actions = _row_source_actions(job, item, field) if job is not None and item is not None else []
    return Div(
        _goods_input(
            job_id,
            line_number,
            field,
            value,
            extra_cls="flow-mono flow-measure-value",
            display_value=_weight_display(value) if field in {"net_mass", "gross_mass"} else None,
            item=item, job=job,
        ),
        Span(meta or "\u00a0", cls="flow-chip-meta"),
        *actions,
        cls="flow-cell-chip flow-measure-chip",
    )


def _row_source_actions(job: object, item: object, field: str) -> list[object]:
    """Expose only source anchors whose field path supports this displayed row value."""
    aliases = {
        "description": {"description", "goods.description", "line.description"},
        "quantity": {"quantity", "goods.quantity", "line.quantity"},
        "package_count": {"package_count", "packages", "package.package_count", "goods.package_count"},
        "net_mass": {"net_mass", "weight.net", "goods.net_mass", "goods.net_weight", "package.net_weight"},
        "gross_mass": {"gross_mass", "weight.gross", "goods.gross_mass", "goods.gross_weight", "package.gross_weight"},
        "customs_value": {"goods.value", "goods.line_value", "invoice_value", "valuation.invoice_value", "valuation.base_price", "customs_value"},
    }.get(field, {field})
    revision = source_revision(job)
    result: list[object] = []
    for source in getattr(item, "source_provenance", ()) or ():
        field_path = str(getattr(source, "field_path", "") or "").casefold()
        if field_path in aliases:
            action = source_action(str(getattr(job, "job_id", "")), revision, field_path, source, compact=True)
            if field == "customs_value" and field_path != "customs_value":
                action = Span(action, Span(t("flow.invoice_value_source_note"), cls="d-block small text-muted"))
            result.append(action)
    return result


def _line_measure_meta(item: object, displayed: str) -> str:
    if not str(displayed or "").strip():
        return ""
    refs = list(getattr(item, "source_provenance", None) or [])
    if refs:
        source = str(getattr(refs[0], "source_document", "") or "")
        if source:
            return _document_chip_meta(source)
    return t("flow.draft_chip_origin_meta")


def _skeleton_cell() -> object:
    """Render a non-interactive placeholder for a recalculating table value."""

    return Span(
        cls="flow-skeleton-cell",
        aria_hidden="true",
    )


def _money(value: object) -> str:
    try:
        amount = Decimal(str(value))
        if not amount.is_finite():
            return "—"
        return format(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ",.2f").replace(",", " ")
    except (TypeError, ValueError, InvalidOperation):
        return "—"


def _as_decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _rate_text(rate: object) -> str:
    amount = _as_decimal(rate)
    if amount is None:
        return ""
    text = format(amount.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _line_valuation_worksheet(item: object, worksheet: object | None) -> object | None:
    line_ws = getattr(item, "declaration_valuation_worksheet", None)
    if line_ws is not None:
        return line_ws
    lines = list(getattr(worksheet, "lines", None) or ())
    line_id = str(getattr(item, "line_id", "") or "")
    if line_id:
        for candidate in lines:
            if str(getattr(candidate, "line_id", "") or "") == line_id:
                return candidate
    if len(lines) == 1:
        return lines[0]
    return None


def _customs_display_currency(item: object, *, worksheet: object | None = None) -> str:
    line_ws = _line_valuation_worksheet(item, worksheet)
    result = getattr(line_ws, "valuation_result", None)
    currency = str(getattr(result, "currency", "") or "").strip().upper()
    if currency:
        return currency
    conversion = getattr(line_ws, "currency_conversion", None)
    target = str(getattr(conversion, "target_currency", "") or "").strip().upper()
    if target:
        return target
    return str(getattr(item, "currency", "") or "EUR").strip().upper() or "EUR"


def _draft_input(
    job_id: str,
    field_key: str,
    value: str,
    *,
    extra_cls: str = "",
    placeholder: str = "",
    input_id: str = "",
    **attrs: object,
) -> object:
    """Plain text input that persists on blur without swapping the draft body."""

    kwargs: dict[str, object] = {
        "cls": f"flow-text {extra_cls}".strip(),
        "name": "value",
        "value": value or "",
        "hx_post": f"/batch/flow/{job_id}/draft/field",
        "hx_trigger": "change, blur",
        "hx_vals": f'{{"field_key": "{field_key}"}}',
        "hx_target": "#flow-draft-save-status",
        "hx_swap": "innerHTML",
        "hx_include": "this",
        "data_original": value or "",
        "data_field_key": field_key,
    }
    if placeholder:
        kwargs["placeholder"] = placeholder
    if input_id:
        kwargs["id"] = input_id
    kwargs.update(attrs)
    return Input(**kwargs)


def _goods_input(
    job_id: str,
    line_number: int,
    field: str,
    value: str,
    *,
    extra_cls: str = "",
    display_value: str | None = None,
    item: object | None = None,
    job: object | None = None,
) -> object:
    import json
    payload = {"field": field}
    if item is not None and job is not None:
        payload.update(source_row_id=getattr(item, "source_line_id", ""),
                       expected_revision=getattr(getattr(job, "packet_review_command_log", None), "revision", 0))
    return Input(
        cls=f"flow-text {extra_cls} {'is-missing' if not str(value or '').strip() else ''}".strip(),
        name="value",
        value=(value if display_value is None else display_value) or "",
        placeholder=t("flow.decl_status_missing") if not str(value or "").strip() else None,
        aria_label=t({"description": "flow.draft_col_description", "package_count": "flow.draft_col_packages",
                      "net_mass": "flow.draft_col_net", "gross_mass": "flow.draft_col_gross",
                      "line_value": "flow.draft_col_value"}.get(field, "flow.source_compare")),
        data_original=(value if display_value is None else display_value) or "",
        data_raw_value=value or "",
        hx_on__config_request=("if(this.value===this.dataset.original) event.detail.parameters.value=this.dataset.rawValue" if display_value is not None else None),
        hx_post=f"/batch/flow/{job_id}/line/{line_number}/goods",
        hx_trigger="change",
        hx_vals=json.dumps(payload),
        hx_target="#flow-draft-save-status",
        hx_swap="innerHTML",
        hx_include="this",
    )


def _kv_input(
    job_id: str,
    label: str,
    field_key: str,
    value: str,
    extra: object = None,
    *,
    extra_cls: str = "",
    placeholder: str = "",
) -> object:
    label_el = (
        Div(Span(label), extra, cls="k") if extra is not None else Div(label, cls="k")
    )
    return Div(
        label_el,
        _draft_input(
            job_id,
            field_key,
            value,
            extra_cls=extra_cls,
            placeholder=placeholder,
        ),
        cls="flow-kv-field",
    )


def _short_party(name: str, limit: int = 28) -> str:
    text = " ".join(str(name or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _item_country_code(items: list[object], attr: str) -> str:
    for item in items:
        raw = str(getattr(item, attr, "") or "").strip().upper()
        if raw and raw not in {"—", "-", "=", "N/A", "NA"}:
            return raw
    return ""


def _join_dot(*parts: str) -> str:
    return " · ".join(part for part in parts if str(part or "").strip())


def _sheet_field(
    label: str,
    control: object,
    *,
    hint: str = "",
    extra: object = None,
) -> object:
    label_el = (
        Div(Span(label), extra, cls="flow-label")
        if extra is not None
        else Div(label, cls="flow-label")
    )
    return Div(
        label_el,
        control,
        P(hint, cls="flow-muted", style="margin:4px 0 0;font-size:12px") if hint else None,
        cls="flow-sheet-field flow-kv-field",
    )


def _readonly_field(label: str, value: str) -> object:
    text = str(value or "").strip()
    return Div(
        Div(label, cls="flow-label"),
        P(
            text or t("flow.draft_not_found"),
            cls="" if text else "flow-muted",
            style="margin:4px 0 0",
        ),
        cls="flow-sheet-field",
    )


def _strip_tile(
    *,
    kind: str,
    label: str,
    line: str,
    sub: object,
    tile_id: str,
    line_id: str,
    sub_id: str,
    extra_cls: str = "",
    line_attrs: dict[str, str] | None = None,
    sub_attrs: dict[str, str] | None = None,
) -> object:
    return Button(
        Div(label, cls="flow-label"),
        Div(line or "—", id=line_id, cls="flow-strip-line", **(line_attrs or {})),
        Div(sub if sub is not None else "", id=sub_id, cls="flow-strip-sub", **(sub_attrs or {})),
        type="button",
        id=tile_id,
        cls=f"flow-strip-col {extra_cls}".strip(),
        data_open=kind,
    )


def _header_sheet(
    *,
    kind: str,
    badge: str,
    title: str,
    preview: str,
    body: list[object],
    save_label: str,
    stat: str = "",
    stat_empty: str = "",
) -> object:
    return Div(
        Div(
            Div(
                Div(badge, cls="flow-label"),
                Button(
                    "✕",
                    type="button",
                    cls="flow-btn flow-btn-ghost flow-header-close",
                    title=t("flow.scan_preview_close"),
                    style="margin-left:auto;padding:4px 8px",
                ),
                style="display:flex;align-items:center;gap:8px",
            ),
            H2(title, style="margin:4px 0 0"),
            Div(
                stat,
                id=f"flow-header-{kind}-stat",
                cls="flow-muted",
                style="margin-top:4px",
                data_empty=stat_empty,
            )
            if stat or stat_empty
            else None,
            cls="flow-sheet-h",
        ),
        Div(
            P(preview, cls="flow-muted", style="margin:0 0 16px") if preview else None,
            *body,
            cls="flow-sheet-b",
        ),
        Div(
            Button(
                t("flow.sheet_cancel"),
                type="button",
                cls="flow-btn flow-btn-secondary flow-header-close",
            ),
            Button(
                save_label,
                type="button",
                cls="flow-btn flow-btn-primary flow-header-save",
                data_header_save=kind,
            ),
            cls="flow-sheet-f",
        ),
        id=f"flow-header-{kind}",
        cls="flow-header-sheet",
        data_header_kind=kind,
    )


def _why_bullets(text: str, limit: int = 3) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = [
        chunk.strip(" \t-•*")
        for chunk in raw.replace("\r\n", "\n").split("\n")
        if chunk.strip(" \t-•*")
    ]
    if len(parts) == 1:
        sentences = [
            piece.strip()
            for piece in parts[0].replace("? ", "?\n").replace("! ", "!\n").replace(". ", ".\n").split("\n")
            if piece.strip()
        ]
        if len(sentences) > 1:
            parts = sentences
    return parts[:limit]


def _taric_digits(item: object) -> str:
    return "".join(ch for ch in str(getattr(item, "taric_code", "") or "") if ch.isdigit())[:10]


_FLOW_DRAFT_SCRIPT = """
(function () {
  if (window.__flowDraftBound) return;
  window.__flowDraftBound = true;
  var origin = { x: window.innerWidth / 2, y: window.innerHeight / 2 };
  function qs(sel, root) { return (root || document).querySelector(sel); }
  function qsa(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function markDirtyInputs(root) {
    qsa(".flow-cell-in", root).forEach(function (el) {
      var orig = el.getAttribute("data-original") || "";
      el.classList.toggle("is-dirty", el.value !== orig);
    });
  }
  function closeHeaderSheets() {
    qsa(".flow-header-sheet.is-open").forEach(function (el) { el.classList.remove("is-open"); });
    qsa(".flow-strip-col.is-open").forEach(function (el) { el.classList.remove("is-open"); });
  }
  function reducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }
  function animateFromClick(panel) {
    if (!panel || reducedMotion() || !panel.animate) return;
    var rect = panel.getBoundingClientRect();
    var dx = origin.x - (rect.left + rect.width / 2);
    var dy = origin.y - (rect.top + rect.height / 2);
    panel.style.transform = "translate(-50%, -50%)";
    var anim = panel.animate(
      [
        { transform: "translate(calc(-50% + " + dx + "px), calc(-50% + " + dy + "px)) scale(0.08)", opacity: 0.4 },
        { transform: "translate(-50%, -50%) scale(1)", opacity: 1 }
      ],
      { duration: 260, easing: "cubic-bezier(.2,.7,.2,1)", fill: "none" }
    );
    if (anim.playState === "paused") anim.finish();
  }
  function setOffice(code) {
    var value = (code || "").trim();
    var filled = value.length > 0;
    var sheet = qs("#flow-office-sheet");
    var tile = qs("#flow-tile-office");
    var line = qs("#flow-sum-office-line");
    var stat = qs("#flow-header-office-stat");
    var exportBtn = qs("#flow-export-xml");
    if (sheet && sheet.value !== value) sheet.value = value;
    if (sheet) sheet.classList.toggle("is-blocking", !filled);
    if (tile) tile.classList.toggle("is-missing", !filled);
    if (line) {
      line.textContent = filled ? value.toUpperCase() : (line.getAttribute("data-empty") || "");
    }
    if (stat) stat.textContent = filled ? value.toUpperCase() : (stat.getAttribute("data-empty") || "");
    if (exportBtn) {
      exportBtn.classList.add("flow-btn-primary");
      exportBtn.classList.remove("flow-btn-secondary");
    }
  }
  document.addEventListener("click", function (e) {
    var target = e.target;
    if (!target || !target.closest) return;
    var chip = target.closest(".flow-cell-chip, .flow-strip-col");
    if (chip) origin = { x: e.clientX, y: e.clientY };
    var tile = target.closest("#flow-draft-body .flow-strip-col");
    if (tile) {
      e.preventDefault();
      var kind = tile.getAttribute("data-open");
      var sheet = qs("#flow-header-" + kind);
      var already = tile.classList.contains("is-open");
      closeHeaderSheets();
      if (!already && sheet) {
        tile.classList.add("is-open");
        sheet.classList.add("is-open");
        if (kind === "office") {
          var field = qs("#flow-office-sheet");
          if (field) field.focus();
        }
        animateFromClick(sheet);
      }
      return;
    }
    if (target.closest(".flow-header-close")) {
      closeHeaderSheets();
      return;
    }
    if (target.id === "flow-scrim") closeHeaderSheets();
  }, true);
  document.addEventListener("input", function (e) {
    var el = e.target;
    if (!el || !el.classList) return;
    if (el.classList.contains("flow-cell-in")) {
      var orig = el.getAttribute("data-original") || "";
      el.classList.toggle("is-dirty", el.value !== orig);
    }
    if (el.id === "flow-office-sheet") setOffice(el.value);
  });
  document.addEventListener("change", function (e) {
    var el = e.target;
    if (el && el.id === "flow-office-sheet") setOffice(el.value);
  });
  document.addEventListener("click", function (e) {
    var btn = e.target && e.target.closest && e.target.closest(".flow-header-save");
    if (!btn) return;
    var kind = btn.getAttribute("data-header-save");
    var tile = qs("#flow-tile-" + kind);
    if (tile) tile.classList.add("is-dirty");
    if (kind === "ship") {
      var proc = qs("#flow-f-procedure");
      var inc = qs("#flow-f-incoterm");
      var inv = qs("#flow-f-invoice");
      var cmr = qs("#flow-f-transport");
      var line = qs("#flow-sum-ship-line");
      var sub = qs("#flow-sum-ship-sub");
      if (line) line.textContent = [proc && proc.value, inc && inc.value].filter(Boolean).join(" · ") || "—";
      if (sub) sub.textContent = [inv && inv.value, cmr && cmr.value].filter(Boolean).join(" · ");
    }
    if (kind === "parties") {
      var seller = qs("#flow-f-seller");
      var buyer = qs("#flow-f-buyer");
      var decl = qs("#flow-f-declarant");
      var lineP = qs("#flow-sum-parties-line");
      var subP = qs("#flow-sum-parties-sub");
      function shortName(v) {
        v = (v || "").replace(/\\s+/g, " ").trim();
        return v.length > 28 ? v.slice(0, 27) + "…" : v;
      }
      if (lineP) lineP.textContent = [shortName(seller && seller.value), shortName(buyer && buyer.value)].filter(Boolean).join(" → ") || "—";
      if (subP) {
        var dir = subP.getAttribute("data-dir") || "";
        var missing = subP.getAttribute("data-decl-missing") || "";
        var d = decl && decl.value.trim();
        subP.textContent = [dir, d || missing].filter(Boolean).join(" · ");
      }
    }
    if (kind === "totals") {
      var cur = qs("#flow-f-currency");
      var amt = qs("#flow-f-amount");
      var ins = qs("#flow-f-insurance");
      var lineT = qs("#flow-sum-totals-line");
      var subT = qs("#flow-sum-totals-sub");
      if (lineT) {
        var code = (cur && cur.value) || "";
        var amount = (amt && amt.value) || "";
        if (amount && code && amount.toUpperCase().indexOf(code.toUpperCase()) !== -1) {
          lineT.textContent = amount;
        } else {
          lineT.textContent = [code, amount].filter(Boolean).join(" ") || "—";
        }
      }
      if (subT) {
        var missingI = subT.getAttribute("data-missing") || "";
        subT.textContent = (ins && ins.value.trim()) ? ins.value : missingI;
      }
    }
    if (kind === "office") {
      var field = qs("#flow-office-sheet");
      setOffice(field ? field.value : "");
    }
    closeHeaderSheets();
  });
  document.addEventListener("click", function (e) {
    var toggle = e.target && e.target.closest && e.target.closest("#flow-taric-toggle");
    if (!toggle) return;
    var box = qs("#flow-taric-change");
    if (box) box.classList.toggle("flow-hidden");
  });
  document.body.addEventListener("htmx:afterSwap", function (e) {
    var tgt = e.detail && e.detail.target;
    if (!tgt) return;
    if (tgt.id === "flow-sheet" && tgt.classList.contains("is-open")) animateFromClick(tgt);
    if (tgt.id === "flow-draft-body") markDirtyInputs(tgt);
  });
  markDirtyInputs(document);
})();
"""


def render_flow_draft_pending(
    job_id: str,
    error_message: str = "",
    *,
    blocked: bool = False,
    skip_diffs: bool = False,
) -> object:
    """Render the polling placeholder, or a parked error with no spinner."""

    if blocked:
        back_href = "/batch/flow/scan" if skip_diffs else f"/batch/flow/{job_id}/diffs"
        back_label = (
            t("flow.draft_back_scan") if skip_diffs else t("flow.draft_back_diffs")
        )
        hint = (
            t("flow.draft_blocked_hint_scan")
            if skip_diffs
            else t("flow.draft_blocked_hint")
        )
        return Div(
            Div(
                flow_banner(error_message or t("flow.draft_blocked"), "err"),
                cls="flow-stage is-wide",
                style="padding-top:0",
            ),
            flow_footer(
                Span(hint, cls="flow-hint"),
                Div(cls="flow-spacer"),
                A(
                    back_label,
                    href=back_href,
                    cls="flow-btn flow-btn-primary",
                    style="text-decoration:none",
                ),
            ),
            id="flow-draft-body",
        )
    banner = flow_banner(error_message, "err") if error_message else None
    return Div(
        Div(
            Div(
                Span(cls="flow-spinner flow-spinner-xl", aria_hidden="true"),
                Div(t("flow.draft_pending"), cls="flow-busy-title"),
                banner,
                cls="flow-busy-inner",
            ),
            cls="flow-stage is-wide flow-pending",
            style="padding-top:0",
        ),
        id="flow-draft-body",
        hx_get=f"/batch/flow/{job_id}/draft/body",
        hx_trigger="every 1.5s",
        hx_target="#flow-draft-body",
        hx_swap="outerHTML",
    )


def _duty_percent_display(item: object) -> str:
    if getattr(item, "duty_review_reason", None):
        return ""
    duty_rate = getattr(item, "duty_rate", None)
    if duty_rate is None or not math.isfinite(float(duty_rate)) or float(duty_rate) < 0:
        return ""
    return f"{float(duty_rate):g}"


def _duty_taric_lookup_failed(item: object) -> bool:
    """Return whether duty is empty because official TARIC lookup failed."""

    if getattr(item, "duty_lookup_failed", False):
        return True
    snapshot = getattr(item, "duty_taric_snapshot", None)
    if getattr(snapshot, "status", "") == "lookup_failed":
        return True
    if getattr(item, "duty_review_reason", None):
        return bool(getattr(item, "duty_lookup_failed", False))
    missing = {
        str(value).casefold()
        for value in getattr(item, "missing_information", ()) or ()
        if value
    }
    if "taric_duty" in missing:
        return True
    blobs: list[str] = []
    for warning in getattr(item, "regulatory_warnings", ()) or ():
        blobs.append(str(warning))
    treatment = getattr(item, "duty_treatment_result", None)
    for note in getattr(treatment, "notes", ()) or ():
        blobs.append(str(note))
    text = " ".join(blobs).casefold()
    needles = (
        "retry taric",
        "declarability_check_unavailable",
        "temporarily unavailable",
        "lookup was unavailable",
        "taric_degraded",
        "taric timed out",
    )
    return any(needle in text for needle in needles)


def _current_duty_snapshot(item: object, job: object | None) -> DeclarationTaricEnrichment | None:
    """Reject failed or stale lookup snapshots before displaying rates."""
    if getattr(job, "decision_outputs_stale", False) or _duty_taric_lookup_failed(item):
        return None
    snapshot = getattr(item, "duty_taric_snapshot", None)
    if snapshot is None:
        snapshot = next((entry for entry in getattr(job, "declaration_taric_enrichments", ())
                         if entry.line_id == getattr(item, "line_id", None)), None)
    if not isinstance(snapshot, DeclarationTaricEnrichment):
        return None
    if (snapshot.taric_code != _taric_digits(item)
            or snapshot.origin_country != getattr(item, "origin_country", None)):
        return None
    current_context = getattr(job, "regulatory_context", None)
    if current_context is not None and (
        current_context.effective_date != snapshot.regulatory_context.effective_date
        or current_context.destination_country != snapshot.regulatory_context.destination_country
        or current_context.customs_procedure != snapshot.regulatory_context.customs_procedure
        or current_context.preference != snapshot.regulatory_context.preference
    ):
        return None
    return snapshot


def _duty_estimate_panel(item: object, job: object | None) -> object | None:
    snapshot = _current_duty_snapshot(item, job)
    if snapshot is None:
        return None
    current_context = getattr(job, "regulatory_context", None)
    worksheet = getattr(job, "declaration_valuation_worksheet", None)
    currency = _customs_display_currency(item, worksheet=worksheet)
    if not getattr(item, "currency", None) and _line_valuation_worksheet(item, worksheet) is None:
        currency = ""
    quantity = getattr(item, "quantity", None)
    unit = str(getattr(item, "unit", "") or "")
    net = str(getattr(item, "net_mass", "") or "").strip()
    net_mass = Decimal(net) if re.fullmatch(r"\d+(?:\.\d+)?", net) else None
    view = build_draft_valuation(item, getattr(current_context, "effective_date", None), line_worksheet=_line_valuation_worksheet(item, worksheet))
    value, currency = view.total_eur, "EUR"
    estimate = build_duty_estimate(snapshot, customs_value=value, currency=currency,
                                   quantity=quantity, quantity_unit=unit, net_mass=net_mass)
    return render_duty_estimate(estimate, snapshot, value)


def _duty_cell(job_id: str, item: object, *, job: object | None = None) -> object:
    line_number = int(getattr(item, "line_number", 0) or 0)
    meta: object | None = None
    basis = str(getattr(item, "duty_treatment_basis", "") or "")
    manual = getattr(item, "duty_rate_override", None)
    percent = f"{manual:g}" if manual is not None else "" if getattr(job, "decision_outputs_stale", False) else _duty_percent_display(item)
    failed = not percent and _duty_taric_lookup_failed(item)
    breakdown = str(getattr(item, "duty_breakdown", "") or "")
    if basis == EU_ORIGIN_NO_IMPORT_DUTY:
        meta = t("flow.draft_duty_eu_exempt")
    elif basis == EU_TR_CUSTOMS_UNION_ATR:
        meta = t("flow.draft_duty_atr_hint")
    elif failed:
        evaluation = getattr(getattr(item, "duty_taric_snapshot", None), "duty_measure_evaluation", None)
        error_code = getattr(item, "duty_lookup_error_code", None) or getattr(evaluation, "lookup_error_code", None)
        key = {
            "taric_access_denied": "flow.draft_duty_access_denied",
            "taric_soap_client_fault": "flow.draft_duty_request_rejected",
            "taric_soap_server_fault": "flow.draft_duty_service_fault",
        }.get(error_code, "flow.draft_duty_taric_unavailable")
        meta = t(key)
    elif not percent and _LOOKUP_MISSING_NEEDLE in breakdown.casefold():
        meta = t("flow.draft_duty_no_rate")
    digits = _taric_digits(item)
    retry = None
    review_reason = getattr(item, "duty_review_reason", None)
    if review_reason and not failed:
        meta = review_reason
        context = getattr(job, "regulatory_context", None)
        if context is not None and not (
            getattr(context, "customs_procedure", None)
            or getattr(job, "customs_procedure", None)
        ):
            meta = t("flow.draft_duty_procedure_missing")
    if len(digits) == 10 and (failed or (not percent and not review_reason)):
        retry = Form(
            Input(type="hidden", name="value", value=digits),
            Input(type="hidden", name="kind", value="duty_retry"),
            Button(t("flow.draft_duty_retry"), type="submit", cls="flow-duty-retry"),
            hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
            hx_target="#flow-draft-body",
            hx_swap="outerHTML",
        )
    if not percent:
        context = getattr(job, "regulatory_context", None)
        if getattr(job, "decision_outputs_stale", False):
            meta = t("flow.duty_rate_stale")
        elif not meta and context is not None:
            missing = [key for key in ("effective_date", "destination_country", "customs_procedure", "preference") if not getattr(context, key, None)]
            if not effective_origin(item).country:
                missing.insert(0, "origin_country")
            if missing:
                meta = t("flow.duty_missing_inputs") + ": " + ", ".join(t("flow.duty_input_" + key) for key in missing)
        if not meta:
            meta = t("flow.duty_no_checked_lookup")
    warn = failed or not percent
    meta_row = Div(Span(t("flow.draft_lookup_failed"), cls="flow-chip-meta"), retry) if failed else retry or Span(
        meta or (t("flow.draft_duty_not_checked") if warn else t("flow.draft_duty_orientative")),
        cls="flow-chip-meta",
        title=str(meta or ""),
    )
    editor = Form(
        Label(t("flow.manual_duty_percent"), fr=f"flow-manual-duty-{line_number}"),
        Input(id=f"flow-manual-duty-{line_number}", cls="flow-text flow-mono flow-duty-rate", name="value",
              value=percent, placeholder="0", inputmode="decimal", required=True),
        Input(type="hidden", name="kind", value="duty"),
        Input(type="hidden", name="refresh_draft", value="1"),
        Button(t("flow.decl_save"), type="submit", cls="flow-btn flow-btn-secondary"),
        P(t("flow.manual_duty_xml_note"), cls="flow-muted"),
        hx_post=f"/batch/flow/{job_id}/line/{line_number}/override", hx_target="#flow-draft-body", hx_swap="outerHTML",
        cls="flow-stack",
    )
    estimate_panel = _duty_estimate_panel(item, job)
    rate_available = bool(percent)
    headline = f"{percent}%" if percent else t("flow.duty_rate_unavailable")
    if manual is not None:
        headline += " · " + t("flow.manual_duty_label")
    if not percent and (snapshot := _current_duty_snapshot(item, job)) is not None:
        estimate = build_duty_estimate(snapshot, customs_value=None, currency="EUR")
        if estimate.standard_rate is not None:
            headline = f"{estimate.standard_rate:g}% · {t('flow.duty_estimate_standard')}"
            rate_available = True
    if not rate_available and (len(digits) != 10 or getattr(item, "duty_lookup_error_code", None) == "taric_code_not_declarable"):
        meta = t("flow.duty_declarable_code_required")
        retry = None
    return Div(
        Div(headline, cls="flow-mono" if rate_available else "flow-duty-status", style="font-weight:600"),
        P(str(meta or t("flow.duty_no_checked_lookup")), cls="flow-chip-meta") if not rate_available else None,
        retry if not rate_available else None,
        Div(str(meta or t("flow.draft_duty_not_checked")), cls="flow-muted") if rate_available and (not percent or review_reason) else None,
        Details(Summary(t("flow.duty_estimate_details")), estimate_panel, meta_row, cls="mt-2 small") if rate_available else None,
        Details(Summary(t("flow.manual_duty_enter")), editor, cls="mt-2 small"),
        cls="flow-cell-chip" + (" flow-duty-unavailable" if not rate_available else ""),
        style="white-space:normal;align-items:stretch",
    )


def _line_row(
    job_id: str,
    item: object,
    *,
    matrix: object,
    reviewed_values: dict[str, str],
    job: object | None = None,
    worksheet: object | None = None,
    calculating: bool = False,
) -> object:
    line_number = int(getattr(item, "line_number", 0) or 0)
    quantity = getattr(item, "quantity", None)
    unit = getattr(item, "unit", "") or ""
    quantity_text = f"{quantity:g} {unit}".strip() if quantity is not None else ""
    packet_default = _usable_origin(
        _display_value(matrix, reviewed_values, "country.origin_country")
    )
    origin = effective_origin(item, packet_default=packet_default).country or "—"
    view = build_draft_valuation(item, getattr(getattr(job, "regulatory_context", None), "effective_date", None),
                                line_worksheet=_line_valuation_worksheet(item, worksheet))
    customs_value = view.total_eur
    currency = "EUR"
    packages = str(getattr(item, "package_count", "") or "").strip()
    net = str(getattr(item, "net_mass", "") or "").strip()
    net_display = net or quantity_text
    gross = str(getattr(item, "gross_mass", "") or "").strip()
    origin_meta = _field_chip_meta(
        field_key="country.origin_country",
        displayed=origin,
        matrix=matrix,
        reviewed_values=reviewed_values,
        job=job,
        item=item,
    )
    packages_meta = _line_measure_meta(item, packages)
    net_meta = _line_measure_meta(item, net_display)
    gross_meta = _line_measure_meta(item, gross)
    confirmed = bool(getattr(item, "classification_candidate_confirmed", False))
    taric_chip_cls = "flow-cell-chip" + (" is-seen" if confirmed else "")
    description = str(getattr(item, "description", "") or "")
    return Tr(
        Td(str(line_number)),
        Td(
            Div(
            _goods_input(
                job_id,
                line_number,
                "description",
                description,
                extra_cls="flow-cell-in", item=item, job=job,
            ),
            *(_row_source_actions(job, item, "description") if job is not None else []),
            cls="flow-row-source-value",
            )
        ),
        Td(
            _line_measure_chip(job_id, line_number, "package_count", packages, packages_meta, item=item, job=job),
            cls="flow-num",
        ),
        Td(
            _line_measure_chip(job_id, line_number, "net_mass", net_display, net_meta, item=item, job=job),
            cls="flow-num",
        ),
        Td(
            _line_measure_chip(job_id, line_number, "gross_mass", gross, gross_meta, item=item, job=job),
            cls="flow-num",
        ),
        Td(
            _skeleton_cell() if calculating else Button(
                Span(taric_code_html(getattr(item, "taric_code", None)), cls="flow-chip-code"),
                Span(
                    t("flow.taric_document_code") if getattr(job, "decision_outputs_stale", False) and not getattr(item, "classification_reasoning", None) else t("flow.draft_chip_suggestion")
                    if not confirmed
                    else t("flow.draft_chip_accepted"),
                    cls="flow-chip-meta",
                ),
                type="button",
                cls=taric_chip_cls,
                hx_target="#flow-sheet",
                hx_swap="outerHTML",
                hx_get=f"/batch/flow/{job_id}/sheet/taric/{line_number}",
            )
        ),
        Td(
            Button(
                Span(origin, cls="flow-chip-code"),
                Span(origin_meta or "\u00a0", cls="flow-chip-meta"),
                type="button",
                cls="flow-cell-chip",
                hx_target="#flow-sheet",
                hx_swap="outerHTML",
                hx_get=f"/batch/flow/{job_id}/sheet/origin/{line_number}",
            )
        ),
        Td(
            _skeleton_cell() if calculating else Div(
                Button(
                    Span(f"{currency} {_money(customs_value)}", cls="flow-chip-code"),
                    Span(t("flow.draft_value_unavailable") if customs_value is None else t("flow.draft_cost_review_label") if view.cost_review_required else t("flow.draft_estimate") if view.is_estimate else t("flow.draft_chip_article_70"), cls="flow-chip-meta"),
                    type="button",
                    cls="flow-cell-chip",
                    hx_target="#flow-sheet",
                    hx_swap="outerHTML",
                    hx_get=f"/batch/flow/{job_id}/sheet/value/{line_number}",
                ),
                *(_row_source_actions(job, item, "customs_value") if job is not None else []),
                P(
                    t("flow.draft_missing_inputs") + ": " + ", ".join(
                        t("flow.draft_input_" + name) for name in view.missing_inputs
                    ),
                    cls="flow-muted",
                    role="status",
                ) if view.missing_inputs else None,
            )
        ),
        Td(_skeleton_cell() if calculating else _duty_cell(job_id, item, job=job), cls="flow-num"),
    )


def _mentions_atr(text: str) -> bool:
    compact = str(text or "").casefold().replace(" ", "")
    return "a.tr" in compact or "a_tr" in compact or "atr_movement" in compact


def packet_has_atr_evidence(
    *,
    items: list[object] | tuple[object, ...] = (),
    document_types: tuple[str, ...] = (),
    filenames: tuple[str, ...] = (),
) -> bool:
    """Return whether the packet includes A.TR free-circulation evidence."""

    if any(str(dtype or "").strip() == "atr_movement_certificate" for dtype in document_types):
        return True
    if any(_mentions_atr(name) for name in filenames):
        return True
    return any(
        _mentions_atr(str(getattr(item, "proof_of_origin", "") or ""))
        for item in items
    )


def packet_has_atr_evidence_from_job(job: object) -> bool:
    """Inspect a batch job's documents and line proofs for A.TR."""

    types: list[str] = []
    names: list[str] = []
    bundle = getattr(job, "document_bundle", None)
    for doc in getattr(bundle, "documents", ()) or ():
        types.append(str(getattr(getattr(doc, "document_type", None), "value", "") or ""))
        names.append(
            str(
                getattr(doc, "filename", "")
                or getattr(doc, "parent_filename", "")
                or ""
            )
        )
    return packet_has_atr_evidence(
        items=tuple(getattr(job, "items", ()) or ()),
        document_types=tuple(types),
        filenames=tuple(names),
    )


def render_flow_draft_body(
    job_id: str,
    *,
    items: list[object],
    matrix: object,
    worksheet: object | None,
    flagged: bool,
    lodging_office: str,
    reviewed_values: dict[str, str] | None = None,
    diffs_seen: bool = False,
    show_atr_note: bool = False,
    job: object | None = None,
    refresh_state: str = "fresh",
    auto_quote: bool = True,
    origin_explicitly_unknown: bool = False,
) -> object:
    """Render the draft body: summary cards, line table, footer.

    Args:
        job_id: Batch job identifier.
        items: Processed line items from the decision pipeline.
        matrix: Comparison matrix with reviewer-resolved values.
        worksheet: ``DeclarationValuationWorksheet`` or None.
        flagged: Whether the reviewer proceeded with flagged differences.
        lodging_office: Currently configured lodging customs office.
        reviewed_values: Overlay of ``CORRECT_FACT`` values.
        diffs_seen: Whether the diffs screen ran for this job.
        show_atr_note: Unused. A.TR copy stays on the origin sheet.
        job: Batch job when origin provenance should inspect the command log.
        refresh_state: Current input/output freshness for visible old results.
        origin_explicitly_unknown: Whether packet-default origin remains absent by review.

    Returns:
        FastHTML div with id ``flow-draft-body``.
    """

    values = reviewed_values or {}
    office_filled = bool((lodging_office or "").strip())
    banners: list[object] = []
    if refresh_state == "refreshing":
        banners.append(flow_processing_banner(
            t("flow.draft_recalculating_title"),
            t("flow.draft_recalculating_subtitle"),
        ))
    elif refresh_state == "failed":
        review_only = str(getattr(job, "error", "") or "") == (
            "Some customs decision checks require review. Completed results are preserved."
        )
        banners.append(flow_banner(
            t("flow.draft_checks_pending" if review_only else "flow.draft_refresh_failed"),
            "warn" if review_only else "err",
        ))
        if review_only:
            banners.append(
                A(t("flow.source_compare"), href="#flow-source-review",
                  onclick="document.getElementById('flow-source-review').open = true",
                  cls="flow-btn flow-btn-secondary", style="margin-bottom:12px")
            )
        integrity = getattr(job, "line_set_integrity", None)
        if any(issue.severity == "blocking" for issue in getattr(integrity, "issues", ())):
            banners.append(flow_banner(t("flow.draft_rows_need_review"), "err"))
    elif refresh_state == "stale":
        banners.append(flow_banner(t("flow.draft_refresh_stale"), "warn"))
    if origin_explicitly_unknown:
        banners.append(flow_banner(t("flow.draft_origin_unknown"), "warn"))
    seen_failures: set[tuple[str, str, str | None, int | None]] = set()
    for failure in getattr(job, "domain_failures", ()) or ():
        if str(failure.domain) == "taric_enrichment":
            continue  # Unavailable duty is presented in its line's field.
        provider = getattr(failure, "provider", None)
        identity = (str(failure.domain), failure.code, provider, getattr(failure, "http_status", None))
        if identity in seen_failures:
            continue
        seen_failures.add(identity)
        if provider:
            message_key = "flow.provider_spending_cap" if failure.code.endswith(".spending_cap_exceeded") else "flow.provider_failure"
            domain_key = {
                "classification": "flow.provider_domain_classification",
                "origin": "flow.provider_domain_origin",
                "valuation": "flow.provider_domain_valuation",
            }.get(str(failure.domain), "flow.provider_domain_calculation")
            banners.append(flow_banner(Div(
                P(t_strict(message_key)),
                Span(f"{t_strict(domain_key)} · {provider} · HTTP {failure.http_status}", cls="flow-hint"),
            ), "warn"))
        else:
            message_key = {
                "taric_enrichment": "flow.taric_lookup_failed",
                "classification": "flow.classification_check_failed",
                "origin": "flow.origin_check_failed",
                "valuation": "flow.valuation_check_failed",
            }.get(str(failure.domain), "flow.domain_failure")
            banners.append(flow_banner(t_strict(message_key), "warn"))
    from app.pages.batch_flow.packet_issues import dispute_issues
    if job is not None and (dispute_issues(job) or getattr(matrix, "question_fields", ())):
        banners.append(flow_banner(Div(P(t("flow.packet_open_issues")),
            A(t("flow.packet_open_diffs"), href=f"/batch/flow/{job_id}/diffs", cls="flow-btn flow-btn-secondary")), "warn"))

    shipment = getattr(worksheet, "shipment", None)
    freight = getattr(shipment, "freight_to_eu_border", None) if shipment else None
    insurance = getattr(shipment, "insurance_cost", None) if shipment else None
    invoice_total = _display_value(matrix, values, "invoice.total_amount")
    currency = _display_value(matrix, values, "currency.transaction_currency") or "EUR"
    if any(getattr(getattr(item, "draft_valuation_state", None), "invoice_currency", None) for item in items):
        from customs_assistant.core.observations import ExactCustomsNumber
        try:
            source_total = ExactCustomsNumber.parse(invoice_total.upper().replace(currency.upper(), "").strip(), locale=None).value
        except ValueError:
            source_total = None
        manual_total = draft_invoice_header_total(items, getattr(getattr(job, "regulatory_context", None), "effective_date", None), source_total)
        if manual_total is not None:
            invoice_total = format(manual_total, ".2f")
            currency = str(items[0].currency or currency)
    freight_text = _display_value(matrix, values, "valuation.freight_amount")
    if not freight_text and freight is not None:
        freight_text = f"{currency} {_money(freight)}"
    insurance_text = _display_value(matrix, values, "valuation.insurance_amount")
    insurance_missing = not insurance_text and insurance is None
    if not insurance_text and insurance is not None:
        insurance_text = f"{currency} {_money(insurance)}"

    seller_chip = None
    if diffs_seen:
        seller_chip = flow_badge(
            t("flow.draft_chip_unconfirmed_name") if flagged else t("flow.draft_chip_from_atr"),
            "warn" if flagged else "ok",
        )

    procedure = _reviewed_value(values, "flow.procedure") or t("flow.nav_procedure")
    invoice_ref = _reviewed_value(values, "flow.invoice_ref") or _display_value(
        matrix, values, "invoice.invoice_number"
    )
    declarant = _reviewed_value(values, "flow.declarant")
    incoterm = _display_value(matrix, values, "incoterm.code")
    transport = _display_value(matrix, values, "transport.vessel_or_vehicle") or _display_value(
        matrix, values, "transport.mode"
    )
    seller = _display_value(matrix, values, "party.seller")
    buyer = _display_value(matrix, values, "party.buyer")
    dispatch = _item_country_code(items, "dispatch_country")
    destination = _item_country_code(items, "destination_country")
    if dispatch and destination:
        direction = f"{dispatch} → {destination}"
    elif dispatch:
        direction = f"{dispatch} → —"
    elif destination:
        direction = f"— → {destination}"
    else:
        direction = ""
    ship_line = _join_dot(procedure, incoterm) or "—"
    ship_sub = _join_dot(invoice_ref, transport)
    parties_line = " → ".join(
        part for part in (_short_party(seller), _short_party(buyer)) if part
    ) or "—"
    parties_sub = _join_dot(
        direction,
        declarant or t("flow.draft_declarant_missing"),
    )
    totals_line = _amount_with_currency(currency, invoice_total) if invoice_total else currency
    totals_sub = (
        insurance_text
        if insurance_text
        else t("flow.draft_insurance_missing")
    )
    office_line = lodging_office.strip() if office_filled else t("flow.draft_office_missing")

    strip = Div(
        _strip_tile(
            kind="ship",
            label=t("flow.draft_card_shipment"),
            line=ship_line,
            sub=ship_sub,
            tile_id="flow-tile-ship",
            line_id="flow-sum-ship-line",
            sub_id="flow-sum-ship-sub",
        ),
        _strip_tile(
            kind="parties",
            label=t("flow.draft_card_parties"),
            line=parties_line,
            sub=parties_sub,
            tile_id="flow-tile-parties",
            line_id="flow-sum-parties-line",
            sub_id="flow-sum-parties-sub",
            sub_attrs={
                "data-dir": direction,
                "data-decl-missing": t("flow.draft_declarant_missing"),
            },
        ),
        _strip_tile(
            kind="totals",
            label=t("flow.draft_card_values"),
            line=totals_line,
            sub=totals_sub,
            tile_id="flow-tile-totals",
            line_id="flow-sum-totals-line",
            sub_id="flow-sum-totals-sub",
            sub_attrs={"data-missing": t("flow.draft_insurance_missing")},
        ),
        _strip_tile(
            kind="office",
            label=t("flow.draft_office"),
            line=office_line,
            sub=t("flow.draft_office_xml_required"),
            tile_id="flow-tile-office",
            line_id="flow-sum-office-line",
            sub_id="flow-sum-office-sub",
            extra_cls="" if office_filled else "is-missing",
            line_attrs={"data-empty": t("flow.draft_office_missing")},
        ),
        cls="flow-card flow-strip",
    )

    header_sheets = [
        _header_sheet(
            kind="ship",
            badge=t("flow.draft_sheet_from_packet"),
            title=t("flow.draft_card_shipment"),
            preview=t("flow.draft_ship_preview"),
            stat=_join_dot(procedure, incoterm),
            save_label=t("flow.draft_save_ship"),
            body=[
                _sheet_field(
                    t("flow.draft_procedure"),
                    _draft_input(
                        job_id,
                        "flow.procedure",
                        procedure,
                        extra_cls="flow-mono",
                        input_id="flow-f-procedure",
                    ),
                ),
                _sheet_field(
                    t("flow.draft_incoterm"),
                    _draft_input(
                        job_id,
                        "incoterm.code",
                        incoterm,
                        extra_cls="flow-mono",
                        input_id="flow-f-incoterm",
                    ),
                    hint=t("flow.draft_incoterm_hint"),
                ),
                _sheet_field(
                    t("flow.draft_invoice_ref"),
                    _draft_input(
                        job_id,
                        "flow.invoice_ref",
                        invoice_ref,
                        extra_cls="flow-mono",
                        input_id="flow-f-invoice",
                    ),
                ),
                _sheet_field(
                    t("flow.draft_transport"),
                    _draft_input(
                        job_id,
                        "transport.vessel_or_vehicle",
                        transport,
                        extra_cls="flow-mono",
                        input_id="flow-f-transport",
                    ),
                    hint=t("flow.draft_transport_hint"),
                ),
                Div(
                    _readonly_field(t("flow.draft_dispatch"), dispatch),
                    _readonly_field(t("flow.draft_destination"), destination),
                    cls="flow-sheet-pair",
                ),
            ],
        ),
        _header_sheet(
            kind="parties",
            badge=t("flow.draft_sheet_parties_badge"),
            title=t("flow.draft_card_parties"),
            preview=t("flow.draft_parties_preview"),
            stat=direction or "—",
            save_label=t("flow.draft_save_parties"),
            body=[
                _sheet_field(
                    t("flow.draft_exporter"),
                    _draft_input(
                        job_id,
                        "party.seller",
                        seller,
                        input_id="flow-f-seller",
                    ),
                    extra=seller_chip,
                    hint=t("flow.draft_hint_from_invoice"),
                ),
                _sheet_field(
                    t("flow.draft_importer"),
                    _draft_input(
                        job_id,
                        "party.buyer",
                        buyer,
                        input_id="flow-f-buyer",
                    ),
                ),
                _sheet_field(
                    t("flow.draft_declarant"),
                    _draft_input(
                        job_id,
                        "flow.declarant",
                        declarant,
                        input_id="flow-f-declarant",
                        placeholder=t("flow.draft_declarant_placeholder"),
                    ),
                    hint=t("flow.draft_declarant_hint"),
                ),
            ],
        ),
        _header_sheet(
            kind="totals",
            badge=t("flow.draft_sheet_totals_badge"),
            title=t("flow.draft_sheet_totals_title"),
            preview=t("flow.draft_totals_preview"),
            stat=totals_line,
            save_label=t("flow.draft_save_totals"),
            body=[
                Div(
                    _sheet_field(
                        t("flow.draft_currency"),
                        _draft_input(
                            job_id,
                            "currency.transaction_currency",
                            currency,
                            extra_cls="flow-mono",
                            input_id="flow-f-currency",
                        ),
                    ),
                    _sheet_field(
                        t("flow.draft_invoice_value"),
                        _draft_input(
                            job_id,
                            "invoice.total_amount",
                            invoice_total,
                            extra_cls="flow-mono",
                            input_id="flow-f-amount",
                            hx_trigger="change",
                            hx_vals=json.dumps({"field_key": "invoice.total_amount", "valuation_basis": draft_invoice_basis(items, getattr(getattr(job, "regulatory_context", None), "effective_date", None))}),
                        ),
                        hint=t("flow.draft_invoice_allocation") if len(items) > 1 else "",
                    ),
                    cls="flow-sheet-pair",
                ),
                _sheet_field(
                    t("flow.draft_freight"),
                    _draft_input(
                        job_id,
                        "valuation.freight_amount",
                        freight_text,
                        extra_cls="flow-mono",
                        input_id="flow-f-freight",
                        placeholder=t("flow.draft_not_found"),
                    ),
                ),
                _sheet_field(
                    t("flow.draft_insurance"),
                    _draft_input(
                        job_id,
                        "valuation.insurance_amount",
                        insurance_text,
                        extra_cls="flow-mono",
                        input_id="flow-f-insurance",
                        placeholder=t("flow.draft_insurance_missing"),
                    ),
                    extra=flow_badge(t("flow.draft_insurance_missing"), "warn")
                    if insurance_missing
                    else None,
                    hint=t("flow.draft_insurance_hint"),
                ),
            ],
        ),
        _header_sheet(
            kind="office",
            badge=t("flow.draft_sheet_office_badge"),
            title=t("flow.draft_office"),
            preview=t("flow.draft_office_preview"),
            stat=lodging_office.strip() if office_filled else t("flow.draft_office_missing"),
            stat_empty=t("flow.draft_office_missing"),
            save_label=t("flow.draft_save_office"),
            body=[
                _sheet_field(
                    t("flow.draft_office"),
                    _draft_input(
                        job_id,
                        "lodging_office",
                        lodging_office,
                        extra_cls="flow-mono" + ("" if office_filled else " is-blocking"),
                        placeholder=t("flow.draft_office_placeholder"),
                        input_id="flow-office-sheet",
                    ),
                    hint=t("flow.draft_office_hint"),
                ),
            ],
        ),
    ]

    table = Div(
        Div(
            Span(cls="bi bi-info-circle", aria_hidden="true"),
            Span(t("flow.draft_provisional_table_hint" if job is not None and not job.items else "flow.draft_table_hint")),
            cls="flow-table-toolbar",
            role="note",
        ),
        Table(
            Colgroup(
                Col(cls="flow-col-row"),
                Col(cls="flow-col-desc"),
                Col(cls="flow-col-qty"),
                Col(cls="flow-col-kg"),
                Col(cls="flow-col-kg"),
                Col(cls="flow-col-chip"),
                Col(cls="flow-col-chip"),
                Col(cls="flow-col-chip"),
                Col(cls="flow-col-chip"),
            ),
            Thead(
                Tr(
                    Th(t("flow.draft_col_line")),
                    Th(t("flow.draft_col_description")),
                    Th(t("flow.draft_col_packages"), cls="flow-num"),
                    Th(t("flow.draft_col_net"), cls="flow-num"),
                    Th(t("flow.draft_col_gross"), cls="flow-num"),
                    Th("TARIC"),
                    Th(t("flow.draft_col_origin")),
                    Th(t("flow.draft_col_value"), cls="flow-num"),
                    Th(t("flow.draft_col_duty"), cls="flow-num"),
                )
            ),
            Tbody(
                *(
                    _line_row(
                        job_id,
                        item,
                        matrix=matrix,
                        reviewed_values=values,
                        job=job,
                        worksheet=worksheet,
                        calculating=refresh_state == "refreshing",
                    ) if job is None or job.items else Tr(
                        Td(item.line_number),
                        Td(Div(_goods_input(job_id, item.line_number, "description", item.description, item=item, job=job),
                           *_row_source_actions(job, item, "description"),
                           Details(Summary(t("flow.source_compare")),
                               *[Div(Label(label), _goods_input(job_id, item.line_number, field, str(value or ""), item=item, job=job))
                                 for field, label, value in (
                                     ("quantity", t("batch.review_issue_quantity_field"), item.quantity),
                                     ("unit", t("flow.packet_unit_label"), item.unit),
                                     ("line_value", t("batch.review_issue_goods_value_field"), item.invoice_value),
                                     ("currency", t("flow.packet_currency_label"), item.currency))]), cls="flow-edit-cell")),
                        *(Td(Div(_goods_input(job_id, item.line_number, field, str(getattr(item, field, "") or ""), item=item, job=job),
                             *_row_source_actions(job, item, field), cls="flow-edit-cell"))
                          for field in ("package_count", "net_mass", "gross_mass")),
                        Td(_skeleton_cell() if refresh_state == "refreshing" else "—"), Td(item.origin_country or "—"),
                        Td(Div(_goods_input(job_id, item.line_number, "line_value", str(item.invoice_value) if item.invoice_value is not None else "",
                                        item=item, job=job), Span(item.currency or "", cls="flow-muted"),
                           *_row_source_actions(job, item, "customs_value"), cls="flow-edit-cell")),
                        Td(_skeleton_cell() if refresh_state == "refreshing" else t("flow.draft_duty_not_checked")),
                    )
                    for item in items
                )
            ),
            cls="flow-data",
        ),
        cls="flow-card flow-table-card",
    )

    back_href = f"/batch/flow/{job_id}/diffs" if diffs_seen else "/batch/flow/scan"
    back_label = t("flow.draft_back_diffs") if diffs_seen else t("flow.draft_back_scan")
    export_label = t("flow.draft_export_calculating" if refresh_state == "refreshing" else "flow.draft_export_xml")
    approved = bool(job and job.packet_snapshot_ledger and job.packet_snapshot_ledger.active_approval)
    revision = job.packet_review_command_log.revision if job and job.packet_review_command_log else 0
    needs_calculation = refresh_state in {"failed", "stale", "unavailable"}
    from customs_assistant.batch.provisional_decision import preview_review_digest
    review_digest = preview_review_digest(job) if job else ""
    footer = flow_footer(
        Span(t("flow.draft_footer_hint"), cls="flow-hint"),
        Span(id="flow-draft-save-status", cls="flow-hint"),
        Div(cls="flow-spacer"),
        Button(t("flow.draft_refresh_retry" if refresh_state == "failed" else "flow.draft_recalculate"),
            hx_vals={"expected_revision": revision},
            hx_post=f"/batch/flow/{job_id}/draft/" + ("refresh" if approved else "preview"),
            hx_target="#flow-draft-body", hx_swap="outerHTML", hx_disabled_elt="this",
            cls="flow-btn flow-btn-secondary") if needs_calculation else None,
        Span(t("flow.draft_review_confirmed"), cls="flow-hint") if approved else
        Button(t("flow.draft_review_calculate"), disabled=refresh_state != "provisional",
            hx_vals={"expected_revision": revision, "preview_digest": review_digest},
            hx_post=f"/batch/flow/{job_id}/draft/calculate", hx_target="#flow-draft-body", hx_swap="outerHTML",
            hx_disabled_elt="this", cls="flow-btn flow-btn-primary"),
        Button(export_label, id="flow-export-xml", disabled=refresh_state == "refreshing",
            cls="flow-btn flow-btn-secondary",
            hx_get=f"/batch/flow/{job_id}/export/modal", hx_target="#flow-modal", hx_swap="innerHTML"),
    )

    refresh_poll = (
        {
            "hx_get": f"/batch/flow/{job_id}/draft/body" + (f"?known_state={refresh_state}" if refresh_state != "refreshing" else ""),
            "hx_trigger": "every 1.5s",
            "hx_target": "#flow-draft-body",
            "hx_swap": "outerHTML",
        }
        if refresh_state == "refreshing"
        else {}
    )
    from app.pages.batch_flow.source_review import render_draft_source_review

    need_quote = auto_quote and job is not None and bool(job.items) and refresh_state != "refreshing" and any(
        (v := build_draft_valuation(i, getattr(getattr(job, "regulatory_context", None), "effective_date", None))).needs_rate
        and bool(v.invoice_currency) and not v.rate_attempted and v.customs_date is not None and v.invoice_amount is not None
        for i in items
    )
    return Div(
        Div(
            A(back_label, href=back_href, cls="flow-hint"),
            H1(t("flow.draft_title")),
            Form(Label(t("batch.regulatory_effective_date"), fr="draft-declaration-date"),
                Input(type="date", name="value", id="draft-declaration-date",
                      value=str(job.regulatory_context.effective_date or ""), required=True,
                      cls="form-control", style="max-width:220px", disabled=refresh_state == "refreshing"),
                Input(type="hidden", name="expected_revision", value=revision),
                hx_post=f"/batch/flow/{job_id}/draft/date", hx_trigger="change", hx_target="#flow-draft-body", hx_swap="outerHTML",
                cls="mb-3") if job else None,
            Div(t("flow.draft_preview_notice"), cls="alert alert-info", role="status") if refresh_state == "provisional" else None,
            Div(t("flow.draft_rate_wait"), hx_post=f"/batch/flow/{job_id}/draft/exchange-rates", hx_trigger="load", hx_target="#flow-draft-body", hx_swap="outerHTML", role="status") if need_quote else None,
            *banners,
            strip,
            *header_sheets,
            table,
            render_draft_source_review(job_id, matrix, job, reviewed_values) if hasattr(matrix, "repair_fields") else None,
            cls="flow-stage is-wide",
            style="padding-top:0",
        ),
        footer,
        id="flow-draft-body",
        aria_busy="true" if refresh_state == "refreshing" else "false",
        **refresh_poll,
    )


def render_flow_draft_page(
    job_id: str,
    body: object,
    *,
    skip_diffs: bool = False,
) -> object:
    """Render the full draft screen shell (screen 4)."""

    return Div(
        flow_styles(),
        Script(_FLOW_DRAFT_SCRIPT),
        flow_meta_bar(packet_label=flow_packet_label(job_id=job_id)),
        flow_stepper("draft", skip_diffs=skip_diffs),
        body,
        Div(
            id="flow-scrim",
            cls="flow-scrim",
            hx_get="/batch/flow/sheet/close",
            hx_target="#flow-sheet",
            hx_swap="outerHTML",
        ),
        Div(id="flow-sheet", cls="flow-sheet"),
        Div(id="flow-modal"),
        flow_busy_overlay(),
        id="flow-root",
    )


def render_draft_save_status() -> object:
    """Tiny HTMX fragment confirming an inline save without re-rendering."""

    return Span(t("flow.draft_save_ok"), cls="flow-hint")


def _short_snippet(text: str, limit: int = 160) -> str:
    raw = " ".join(str(text or "").split())
    if not raw:
        return ""
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1].rstrip() + "…"


def _sheet_accordion(title: str, *children: object) -> object:
    return Details(
        Summary(title),
        Div(*children, style="padding-top:8px"),
        cls="flow-sheet-acc",
    )


def _workbench_validator_notes(workbench: object | None) -> list[str]:
    if workbench is None:
        return []
    notes: list[str] = []
    for action in list(getattr(workbench, "review_actions", ()) or ()):
        text = str(
            getattr(action, "reason", "")
            or getattr(action, "label", "")
            or getattr(action, "message", "")
            or getattr(action, "action_id", "")
        ).strip()
        if text:
            notes.append(text)
    return notes


def _sheet_shell(
    *,
    badge: str,
    title: str,
    stats: object,
    snippet: str,
    body: list[object],
    form_id: str | None = None,
    footer: list[object] | None = None,
) -> object:
    """Render the centered decision sheet: badge, stats, snippet, accordions, actions."""

    close_btn = Button(
        "✕",
        type="button",
        cls="flow-btn flow-btn-ghost",
        title=t("flow.scan_preview_close"),
        hx_get="/batch/flow/sheet/close",
        hx_target="#flow-sheet",
        hx_swap="outerHTML",
        style="margin-left:auto;padding:4px 8px",
    )
    footer_els = footer
    if footer_els is None:
        footer_els = [
            Button(
                t("flow.sheet_dismiss"),
                type="button",
                cls="flow-btn flow-btn-secondary",
                hx_get="/batch/flow/sheet/close",
                hx_target="#flow-sheet",
                hx_swap="outerHTML",
            ),
            Button(
                t("flow.sheet_close"),
                type="submit",
                form=form_id,
                cls="flow-btn flow-btn-primary",
            ),
        ]
    return Div(
        Div(
            Div(
                Div(badge, cls="flow-label"),
                close_btn,
                style="display:flex;align-items:center;gap:8px",
            ),
            H2(title, style="margin:4px 0 0"),
            cls="flow-sheet-h",
        ),
        Div(
            stats,
            P(snippet, cls="flow-muted", style="margin:8px 0 0") if snippet else None,
            *body,
            cls="flow-sheet-b",
        ),
        Div(*footer_els, cls="flow-sheet-f"),
        id="flow-sheet",
        cls="flow-sheet is-open flow-sheet-centered",
    )


def render_closed_sheet(*, oob: bool = False) -> object:
    """Render the empty (closed) side sheet placeholder."""

    return Div(id="flow-sheet", cls="flow-sheet", **({"hx_swap_oob": "outerHTML"} if oob else {}))


def render_taric_sheet(
    job_id: str,
    item: object,
    *,
    workbench: object | None = None,
    definitions: dict[str, str] | None = None,
    historical: bool = False,
    job: object | None = None,
) -> object:
    """Render the TARIC suggestion side sheet for one line.

    Args:
        job_id: Batch job identifier.
        item: ``ProcessedLineItem`` for the line.
        workbench: Optional classification workbench with candidates.

    Returns:
        FastHTML side-sheet element.
    """

    line_number = int(getattr(item, "line_number", 0) or 0)
    accept_form_id = f"flow-sheet-form-taric-accept-{line_number}"
    change_form_id = f"flow-sheet-form-taric-{line_number}"
    description = str(getattr(item, "taric_description", "") or "")
    reasoning = str(getattr(item, "classification_reasoning", "") or "")
    alternatives = list(getattr(item, "alternatives", ()) or ())
    validator_notes = _workbench_validator_notes(workbench)
    code = str(getattr(item, "taric_code", "") or "")
    candidates = list(getattr(workbench, "candidates", ()) or ())
    comparison = getattr(getattr(workbench, "candidate_comparison", None), "evidence_comparison", None)
    verified_codes = {c.code for c in comparison.official_candidates if c.declarable} if comparison is not None else None
    selected = next((c for c in candidates if str(getattr(c, "taric_code", "")) == code), None)
    if not code:
        selected_candidates = [c for c in candidates if getattr(c, "selected", False)]
        selected = selected_candidates[0] if len(selected_candidates) == 1 else None
        code = str(getattr(selected, "taric_code", "") or "")
    description = description or str(getattr(selected, "description", "") or "")
    reasoning = reasoning or str(getattr(workbench, "gir_reasoning", "") or getattr(selected, "gir_reasoning", "") or getattr(selected, "reasoning", "") or "")
    digits = "".join(ch for ch in code if ch.isdigit())
    definitions = definitions or {}
    alternatives.extend(c for c in candidates if str(getattr(c, "taric_code", "")) != code)

    def definition_block(candidate_code: str, fallback: str = "") -> object:
        exact = definitions.get(candidate_code)
        return Div(
            P(exact or t("flow.taric_definition_missing")),
            P(t("flow.taric_recorded_description") + ": " + fallback, cls="flow-muted") if not exact and fallback else None,
        )

    alt_blocks: list[object] = []
    seen = {digits}
    for alternative in alternatives:
        alt_code = str(getattr(alternative, "code", "") or getattr(alternative, "taric_code", "") or "")
        if not alt_code or alt_code in seen or (verified_codes is not None and alt_code not in verified_codes):
            continue
        seen.add(alt_code)
        if len(alt_blocks) >= 3:
            break
        alt_blocks.append(
            Div(
                Div(
                    taric_code_html(alt_code, size="is-muted") if len(alt_code) == 10 else Span(alt_code, cls="flow-mono"),
                    flow_badge(t("flow.sheet_taric_rejected") if getattr(alternative, "reason_rejected", "") or getattr(alternative, "rejection_reason", "") else t("flow.taric_considered"), "muted"),
                    cls="flow-candidate-row",
                ),
                definition_block(alt_code, str(getattr(alternative, "description", "") or "")),
                Div(str(getattr(alternative, "reason_rejected", "") or getattr(alternative, "rejection_reason", "") or getattr(alternative, "reasoning", "") or t("flow.taric_reason_missing")), cls="flow-candidate-reason"),
                cls="flow-candidate",
            )
        )

    why_items = _why_bullets(reasoning)
    body: list[object] = [Div(id="flow-taric-error", role="alert")]
    if job is not None:
        revision = source_revision(job)
        citations = [
            source for source in getattr(item, "source_provenance", ()) or ()
            if str(getattr(source, "field_path", "") or "").casefold().startswith("classification.")
        ]
        if citations:
            body.append(_sheet_accordion(
                t("flow.taric_evidence_documents"),
                *(source_action(job_id, revision, str(getattr(source, "field_path", "classification.evidence")), source)
                  for source in citations),
                *(source_card(t("flow.taric_evidence_documents"), str(getattr(source, "excerpt", "") or getattr(source, "source_document", "source")))
                  for source in citations),
            ))
    if historical:
        body.append(flow_banner(t("flow.taric_previous_analysis"), "warn"))
    comparison = getattr(getattr(workbench, "candidate_comparison", None), "evidence_comparison", None)
    if comparison is not None:
        if getattr(getattr(workbench, "candidate_comparison", None), "selection_decision_source", None) == "reviewer_manual_override":
            body.append(P(t("flow.comparison_before_manual_override"), cls="flow-muted"))
        official = {candidate.code: candidate for candidate in comparison.official_candidates}
        facts = {fact.reference: fact for fact in comparison.facts}
        rows = []
        shown_assessments = [row for row in comparison.candidates if row.code == code]
        shown_assessments += [row for row in comparison.candidates if row.code != code][:3]
        for assessment in shown_assessments:
            definition = official.get(assessment.code)
            refs = list(dict.fromkeys(assessment.supporting_fact_refs + assessment.conflicting_fact_refs))
            rows.append(Div(
                Strong(assessment.code), Span(" · " + t("flow.comparison_" + assessment.status)),
                P(definition.description if definition else t("flow.taric_definition_missing")),
                P(assessment.decisive_requirement), P(assessment.explanation),
                *(P(f"{ref}: {facts[ref].value} · {facts[ref].source_document}") for ref in refs if ref in facts),
                *(P(question) for question in assessment.missing_information),
                *(P(t("flow.comparison_inference") + ": " + inference) for inference in assessment.inferences),
                cls="flow-candidate",
            ))
        body.append(_sheet_accordion(t("flow.comparison_candidates"), *rows, *(P(q) for q in comparison.questions)))
        body.append(_sheet_accordion(t("flow.comparison_coverage"),
            *(Div(Strong(c.source_document), P(t("flow.coverage_" + c.status)), P(t("flow.coverage_reason_" + c.reason) if c.reason else ""), P(t("flow.comparison_review_source")) if c.review_action else None) for c in comparison.coverage),
            *(P(t("flow.comparison_failure_" + failure)) for failure in comparison.failures),
        ))
    else:
        body.append(P(t("flow.comparison_not_checked"), cls="flow-muted"))
    confidence_reasoning = str(getattr(workbench, "confidence_reasoning", "") or getattr(item, "confidence_reasoning", "") or "")
    if confidence_reasoning:
        body.append(_sheet_accordion(t("flow.taric_confidence_reasoning"), P(confidence_reasoning)))
    legal_notes = list(getattr(workbench, "legal_notes", ()) or getattr(item, "legal_notes", ()) or ())
    if legal_notes:
        body.append(_sheet_accordion(t("flow.taric_legal_notes"), *(P(str(note)) for note in legal_notes)))
    for field, label in (("bti_references", "flow.taric_bti_references"), ("ecj_references", "flow.taric_ecj_references")):
        references = list(getattr(workbench, field, ()) or ())
        if references:
            body.append(_sheet_accordion(t(label), *(P(str(reference)) for reference in references)))
    if digits:
        body.append(_sheet_accordion(t("flow.taric_hierarchy"), *(
            Div(Span(f"{label} · {digits[:length]}", cls="flow-mono"), definition_block(digits[:length], description if length == 10 else ""), cls="flow-candidate")
            for length, label in ((2, "HS2"), (4, "HS4"), (6, "HS6"), (8, "CN8"), (10, "TARIC10")) if len(digits) >= length
        )))
    else:
        body.append(P(t("flow.taric_code_missing")))
    if reasoning:
        body.append(_sheet_accordion(t("flow.sheet_taric_why"), P(reasoning, style="white-space:pre-wrap")))
    if why_items:
        body.append(
            Div(
                Div(t("flow.sheet_taric_why"), cls="flow-label", style="margin-bottom:8px"),
                Ul(*(Li(item) for item in why_items), cls="flow-why"),
            )
        )
    if alt_blocks:
        body.append(_sheet_accordion(t("flow.sheet_taric_alternatives"), *alt_blocks))
    if validator_notes:
        body.append(
            _sheet_accordion(
                t("flow.sheet_technical"),
                *(P(note, cls="flow-muted") for note in validator_notes),
            )
        )
    body.append(
        Form(
            Input(type="hidden", name="value", value=digits or code),
            Input(type="hidden", name="kind", value="taric"),
            id=accept_form_id,
            hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
            hx_target="#flow-draft-body",
            hx_swap="outerHTML",
        )
    )
    body.append(
        Div(
            Form(
                Div(t("flow.sheet_taric_yours"), cls="flow-label", style="margin:0 0 8px"),
                Input(
                    cls="flow-text flow-mono",
                    name="value",
                    value=code,
                    pattern="[0-9]{10}", required=True, inputmode="numeric",
                    aria_describedby="flow-taric-format",
                ),
                Input(type="hidden", name="kind", value="taric"),
                P(t("flow.error_invalid_taric"), id="flow-taric-format", cls="flow-muted"),
                P(t("flow.sheet_taric_manual_note"), cls="flow-muted", style="margin-top:8px"),
                Button(t("flow.sheet_taric_save"), type="submit", cls="flow-btn flow-btn-primary"),
                id=change_form_id,
                hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
                hx_target="#flow-draft-body",
                hx_swap="outerHTML",
            ),
            id="flow-taric-change",
            cls="flow-hidden",
        )
    )
    grouped = " ".join((digits[0:4], digits[4:6], digits[6:8], digits[8:10])) if len(digits) == 10 else (code or "—")
    footer = [
        Button(
            t("flow.sheet_taric_change"),
            type="button",
            id="flow-taric-toggle",
            cls="flow-btn flow-btn-secondary",
        ),
        Button(
            t("flow.sheet_apply_taric_accept").format(code=grouped),
            type="submit",
            form=accept_form_id,
            disabled=historical or len(digits) != 10,
            cls="flow-btn flow-btn-primary",
        ),
    ]
    return _sheet_shell(
        badge=t("flow.sheet_taric_badge"),
        title=t("flow.sheet_taric_title"),
        stats=Div(
            taric_code_html(code, size="is-lg") if len(digits) == 10 else Span(code or "—", cls="flow-mono"),
            style="margin-bottom:8px",
        ),
        snippet=_short_snippet(description),
        body=body,
        form_id=change_form_id,
        footer=footer,
    )


def render_origin_sheet(
    job_id: str,
    item: object,
    *,
    job: object | None = None,
    dispatch_country: str | None = None,
    packet_default: str | None = None,
) -> object:
    """Render the origin dossier side sheet (origin vs proof vs dispatch)."""

    line_number = int(getattr(item, "line_number", 0) or 0)
    origin = effective_origin(item, packet_default=packet_default).country or "—"
    form_id = f"flow-sheet-form-origin-{line_number}"
    reasoning = str(getattr(item, "origin_reasoning", "") or "")
    evidence = list(getattr(item, "origin_evidence", ()) or ())
    rule_citations = list(getattr(item, "origin_citations", ()) or ())
    proof = getattr(item, "proof_of_origin", None)
    resolved_dispatch = _origin_sheet_dispatch_country(
        item,
        job=job,
        dispatch_country=dispatch_country,
    )
    show_atr_warning = _origin_sheet_has_atr(item, job=job)

    details: list[object] = []
    recommendation = getattr(item, "origin_recommendation", None)
    if recommendation is not None:
        details.append(Div(
            Strong(t("flow.origin_advisory_title")),
            P(recommendation.reason),
            P(t("flow.origin_advisory_status") + ": " + recommendation.status),
            *(P(reason, cls="flow-banner flow-banner-warn") for reason in
              getattr(item, "origin_recommendation_review_reasons", ()) or ()),
            *(source_card(t("flow.sheet_origin_evidence"), citation) for citation in
              (*recommendation.observation_citations, *recommendation.rule_citations)),
            *(P(value) for value in recommendation.missing_evidence),
            cls="flow-card flow-pad",
        ))
    if reasoning:
        details.append(P(reasoning))
    for citation in rule_citations:
        details.append(source_card(t("flow.sheet_origin_rule_citation"), str(citation)))
    for entry in evidence[:4]:
        details.append(source_card(t("flow.sheet_origin_evidence"), str(entry)))
    if proof:
        details.append(Div(t("flow.sheet_origin_proof"), cls="flow-label"))
        details.append(P(str(proof)))

    body: list[object] = []
    if show_atr_warning:
        body.append(flow_banner(t("flow.sheet_origin_atr_warning"), "warn"))
    body.append(
        Div(
            Div(
                Div(t("flow.sheet_origin_country"), cls="flow-label"),
                Span(origin, cls="flow-mono"),
                cls="flow-fact",
            ),
            Div(
                Div(t("flow.dispatch_country"), cls="flow-label"),
                Span(
                    resolved_dispatch or t("flow.sheet_origin_dispatch_missing"),
                    cls="flow-mono" if resolved_dispatch else "flow-muted",
                ),
                cls="flow-fact",
            ),
            Div(
                Div(t("flow.sheet_origin_status"), cls="flow-label"),
                Span(str(getattr(item, "origin_flow_status", None) or "not_checked"), cls="flow-mono"),
                cls="flow-fact",
            ),
            cls="flow-facts",
        )
    )
    if details:
        body.append(_sheet_accordion(t("flow.sheet_origin_evidence"), *details))
    body.append(
        Form(
            Div(t("flow.sheet_origin_change"), cls="flow-label", style="margin:16px 0 8px"),
            Input(cls="flow-text", name="value", value=origin if origin != "—" else "", maxlength="2",
                  aria_label=t("flow.sheet_origin_change")),
            Input(type="hidden", name="kind", value="origin"),
            Div(id="flow-origin-error", role="alert"),
            id=form_id,
            hx_disabled_elt=f"button[form='{form_id}']",
            hx_post=f"/batch/flow/{job_id}/line/{line_number}/override",
            hx_target="#flow-draft-body",
            hx_swap="outerHTML",
        )
    )
    footer = [
        Button(
            t("flow.sheet_dismiss"),
            type="button",
            cls="flow-btn flow-btn-secondary",
            hx_get="/batch/flow/sheet/close",
            hx_target="#flow-sheet",
            hx_swap="outerHTML",
        ),
        Button(
            t("flow.sheet_apply_origin_refresh"),
            type="submit",
            form=form_id,
            cls="flow-btn flow-btn-primary",
        ),
    ]
    return _sheet_shell(
        badge=t("flow.sheet_origin_badge"),
        title=t("flow.sheet_origin_title"),
        stats=Div(origin, style="font-size:20px;font-weight:700;color:#0F172A"),
        snippet=_short_snippet(reasoning),
        body=body,
        form_id=form_id,
        footer=footer,
    )


def _origin_sheet_dispatch_country(
    item: object,
    *,
    job: object | None,
    dispatch_country: str | None,
) -> str | None:
    if dispatch_country:
        return str(dispatch_country).strip().upper() or None
    bundle = getattr(job, "document_bundle", None) if job is not None else None
    if bundle is None:
        stored = getattr(item, "dispatch_country", None)
        return str(stored).strip().upper() if stored else None
    from customs_assistant.batch.decision_pipeline import duty_lookup_context

    dispatch, _proofs = duty_lookup_context(bundle=bundle)
    return dispatch


def _origin_sheet_has_atr(item: object, *, job: object | None) -> bool:
    if packet_has_atr_evidence(items=(item,)):
        return True
    if job is None:
        return False
    return packet_has_atr_evidence_from_job(job)


def render_value_sheet(
    job_id: str, item: object, *, worksheet: object | None = None, job: object | None = None,
    target: str = "#flow-draft-body",
) -> object:
    """Show editable additional costs and an exact invoice-based EUR estimate."""
    from customs_assistant.batch.draft_valuation import draft_valuation_basis
    line_number = int(getattr(item, "line_number", 0) or 0)
    form_id = f"flow-sheet-form-value-{line_number}"
    view = build_draft_valuation(item, getattr(getattr(job, "regulatory_context", None), "effective_date", None),
                                line_worksheet=_line_valuation_worksheet(item, worksheet))
    def row(label: str, value: str) -> object:
        return Div(Span(label), Span(value, cls="flow-mono"), cls="flow-ledger-row")
    def cost(name: str, label: str) -> object:
        amount = getattr(view, f"{name}_eur")
        display_amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        needs_review = name in view.cost_review_required
        state = getattr(item, "draft_valuation_state", None)
        confirmation = state.confirmations.get(name) if state else None
        return Div(
            row(label, ""),
            P(t("flow.draft_cost_treatment_" + view.cost_treatments[name]), cls="flow-muted", style="font-size:12px;margin:4px 0"),
            Input(name=f"{name}_eur", type="number", min="0", step="0.01", value=format(display_amount, ".2f"),
                  cls="flow-text flow-mono", aria_label=label, data_cost_input=name),
            P(t("flow.draft_cost_default"), cls="flow-muted", style="font-size:12px", data_cost_hint="true")
                if name in view.unconfirmed_costs and view.cost_treatments[name] != "included" else None,
            Div(
                Label(Input(type="checkbox", name=f"confirm_{name}", required=needs_review, disabled=not needs_review),
                      " ", t("flow.draft_cost_confirm_scope"), style="font-size:12px"),
                Label(t("flow.draft_cost_reason"),
                      Input(name=f"{name}_reason", value=confirmation.reason if confirmation else "", cls="flow-text",
                            minlength="3", maxlength="500", required=needs_review, disabled=not needs_review,
                            aria_label=f"{label} — {t('flow.draft_cost_reason')}"), style="display:block;margin-top:8px;font-size:12px"),
                hidden=not needs_review, data_cost_confirmation=name, style="margin-top:8px",
            ),
            data_cost=name, data_original_amount=str(display_amount), data_computed_amount=str(amount), data_needs_review="1" if needs_review else "0",
        )
    base = view.base_eur
    preview = r"""var f=this;
    var source=f.elements.invoice_amount, eur=f.elements.invoice_eur, rate=Number(f.dataset.rate);
    if(event.target===source){
      f.elements.amount_basis.value='invoice';
      eur.value=source.value!==''&&rate>0?(Number(source.value)*rate).toFixed(2):'';
    }
    if(event.target===eur){
      f.elements.amount_basis.value='eur';
      if(eur.value!==''&&rate>0)source.value=(Number(eur.value)/rate).toFixed(2);
    }
    f.querySelectorAll('[data-cost]').forEach(function(c){
      var input=c.querySelector('[data-cost-input]'), group=c.querySelector('[data-cost-confirmation]');
      var changed=Number(input.value)!==Number(c.dataset.originalAmount), required=changed||c.dataset.needsReview==='1';
      if(event.target===input) group.querySelector('[type=checkbox]').checked=false;
      group.hidden=!required;
      group.querySelectorAll('input').forEach(function(i){i.disabled=!required;i.required=required;});
      var hint=c.querySelector('[data-cost-hint]');if(hint)hint.hidden=Number(input.value||0)!==0;
    });
    function cost(n){var c=f.querySelector('[data-cost="'+n+'"]'),v=Number(c.querySelector('[data-cost-input]').value||0);return v===Number(c.dataset.originalAmount)?Number(c.dataset.computedAmount):v;}
    var edited=!!f.elements.amount_basis.value;
    var invoiceBase=edited?(eur.value!==''?Number(eur.value):NaN):Number(f.dataset.base);
    var a=Number(f.transport_eur.value||0),b=Number(f.insurance_eur.value||0),total=invoiceBase+Number(f.dataset.other)+cost('transport')+cost('insurance');
    var valid=(edited?eur.value!=='':f.dataset.hasBase==='1')&&Number.isFinite(total)&&a>=0&&b>=0;
    var display=valid?'EUR '+total.toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g,' '):'EUR —';
    f.closest('#flow-sheet').querySelectorAll('[data-draft-total]').forEach(function(el){el.textContent=display;});
    var r=f.querySelector('[data-draft-rounding]'),delta=valid&&!edited?Number((Number(total.toFixed(2))-Number(f.dataset.displayedBase)-a-b).toFixed(2)):0;
    r.hidden=delta===0;r.querySelector('span:last-child').textContent=(delta>0?'+':'−')+' EUR '+Math.abs(delta).toFixed(2);"""
    freight_source = ""
    if job is not None and getattr(job, "document_bundle", None) is not None:
        from app.routes.batch_flow_resolution import comparison_matrix_for_job

        ledger = getattr(job, "packet_snapshot_ledger", None)
        reviewed_values = dict(ledger.current_snapshot.reviewed_values) if ledger is not None and ledger.snapshots else {}
        freight_source = _display_value(comparison_matrix_for_job(job), reviewed_values, "valuation.freight_amount")
        facts = getattr(job.document_bundle, "declaration_facts", None)
        freight_currency = getattr(getattr(getattr(facts, "currencies", None), "freight_currency", None), "value", "")
        if freight_source and freight_currency:
            freight_source = _amount_with_currency(str(freight_currency), freight_source)
    form = Form(
        Input(type="hidden", name="kind", value="value_components"),
        Input(type="hidden", name="valuation_basis", value=draft_valuation_basis(item, view.customs_date)),
        Input(type="hidden", name="amount_basis", value=""),
        row(t("flow.draft_incoterm_basis"), " · ".join(filter(None, (view.incoterm, view.named_place))) or "—"),
        P(t("flow.draft_cost_scope_unknown"), cls="flow-banner flow-banner-warn") if "review_required" in view.cost_treatments.values() else None,
        P(t("flow.draft_cost_reconfirm"), cls="flow-banner flow-banner-warn") if view.cost_review_required else None,
        P(
            t("flow.draft_missing_inputs") + ": " + ", ".join(
                t("flow.draft_input_" + name) for name in view.missing_inputs
            ),
            cls="flow-banner flow-banner-warn",
            role="status",
        ) if view.missing_inputs else None,
        P(t("flow.draft_ddp_scope"), cls="flow-banner flow-banner-warn") if view.incoterm == "DDP" else None,
        Label(f"{t('flow.sheet_value_invoice')} ({view.invoice_currency})",
              Input(name="invoice_amount", type="number", min="0", step="0.01",
                    value=format(view.invoice_amount, ".2f") if view.invoice_amount is not None else "",
                    cls="flow-text flow-mono", aria_label=f"{t('flow.sheet_value_invoice')} ({view.invoice_currency})"),
              style="display:block"),
        row(t("flow.draft_rate_date"), str(view.customs_date or "—")),
        row(f"{view.invoice_currency} → EUR @ {_rate_text(view.rate) if view.rate is not None else '—'}", view.rate_source),
        Label(t("flow.sheet_value_invoice_eur"),
              Input(name="invoice_eur", type="number", min="0", step="0.01",
                    value=format(base, ".2f") if base is not None else "",
                    cls="flow-text flow-mono", aria_label=t("flow.sheet_value_invoice_eur")), style="display:block"),
        P(t("flow.draft_invoice_manual_hint"), cls="flow-muted", style="font-size:12px"),
        Div(row(t("flow.draft_freight_source"), freight_source),
            P(t("flow.draft_freight_source_note"), cls="flow-muted", style="font-size:12px")) if freight_source else None,
        cost("transport", t("flow.draft_transport_additional")),
        cost("insurance", t("flow.draft_insurance_additional")),
        *[row(t("flow.draft_adjustment_" + entry.key), f"{'+' if entry.amount_eur > 0 else '−'} EUR {_money(abs(entry.amount_eur))}") for entry in view.adjustments],
        Div(row(t("flow.draft_rounding"), f"{'+' if view.rounding_eur > 0 else '−'} EUR {_money(abs(view.rounding_eur))}"),
            data_draft_rounding="true", hidden=not view.rounding_eur),
        Div(Span(t("flow.sheet_value_total")), Span(f"EUR {_money(view.total_eur)}", data_draft_total="true", cls="flow-mono"), cls="flow-ledger-row is-total", role="status", aria_live="polite"),
        P(t("flow.draft_cost_note"), cls="flow-muted", style="font-size:12px"),
        P(t("flow.draft_fx_manual_hint"), cls="flow-muted", style="font-size:12px") if view.needs_rate else None,
        Button(t("flow.draft_fx_retry"), type="button", cls="flow-btn flow-btn-secondary", hx_post=f"/batch/flow/{job_id}/draft/exchange-rates", hx_vals=json.dumps({"line_number": line_number}), hx_target=target, hx_swap="outerHTML") if view.needs_rate else None,
        Div(id="flow-value-error", role="alert"),
        id=form_id, oninput=preview, data_has_base="1" if base is not None else "0",
        data_base=str(base or 0), data_rate=str(view.rate or ""), data_other=str(view.other_adjustments_eur),
        data_displayed_base=str(sum((part.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) for part in
                                    [base or Decimal("0"), *(entry.amount_eur for entry in view.adjustments)]), Decimal("0"))),
        hx_post=f"/batch/flow/{job_id}/line/{line_number}/override", hx_target=target, hx_swap="outerHTML",
    )
    return _sheet_shell(
        badge=t("flow.draft_estimate") if view.is_estimate else t("flow.sheet_value_badge"), title=t("flow.sheet_value_title"),
        stats=Div(f"EUR {_money(view.total_eur)}", data_draft_total="true", style="font-size:20px;font-weight:700"),
        snippet=_short_snippet(t("flow.sheet_value_note_fx")), body=[form], form_id=form_id,
        footer=[Button(t("flow.sheet_dismiss"), type="button", cls="flow-btn flow-btn-secondary", hx_get="/batch/flow/sheet/close", hx_target="#flow-sheet", hx_swap="outerHTML"),
                Button(t("flow.sheet_apply"), type="submit", form=form_id, cls="flow-btn flow-btn-primary")],
    )
