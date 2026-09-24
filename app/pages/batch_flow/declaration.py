"""Full BG415A field-catalog view with per-field readiness and export gate."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from customs_assistant.batch.models import BatchJob

from fasthtml.common import (
    H1,
    H2,
    A,
    Button,
    Details,
    Div,
    Form,
    Input,
    P,
    Span,
    Summary,
)

from app.i18n import t
from app.pages.batch_flow.ui import (
    flow_badge,
    flow_banner,
    flow_busy_overlay,
    flow_footer,
    flow_meta_bar,
    flow_packet_label,
    flow_stepper,
    flow_styles,
)

# XML catalog path -> merge_bg415a_state_values form key for reviewer edits.
EDITABLE_XML_PATHS: dict[str, str] = {
    "BG415A/Sender": "sender",
    "BG415A/SenderCode": "sender_code",
    "BG415A/Recipient": "recipient",
    "BG415A/RecipientCode": "recipient_code",
    "BG415A/TestIndicator": "test_indicator",
    "BG415A/MessageId": "message_id",
    "BG415A/DECHEA/Lrn": "lrn",
    "BG415A/DECHEA/DeclarationCode": "declaration_code",
    "BG415A/DECHEA/DeclarationType": "declaration_type",
    "BG415A/DECHEA/AddDeclarationType": "additional_declaration_type",
    "BG415A/DECHEA/InvoiceCurrency": "invoice_currency",
    "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode": "lodging_office_code",
    "BG415A/CUSDEC/DECLARANT/TIN": "declarant_tin",
    "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN": "importer_tin",
    "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/Name": "importer_name",
    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/requestedProcedure": "requested_procedure",
    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/previousProcedure": "previous_procedure",
    (
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/AdditionalProcedure/"
        "additionalProcedure"
    ): "additional_procedures",
}

_SECTION_PREFIXES: tuple[tuple[str, str], ...] = (
    ("BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM", "flow.decl_section_gooditem"),
    ("BG415A/CUSDEC/GOODSSHIPMENT", "flow.decl_section_shipment"),
    ("BG415A/CUSDEC/LODGINGOFFICE", "flow.decl_section_office"),
    ("BG415A/CUSDEC/DECLARANT", "flow.decl_section_declarant"),
    ("BG415A/CUSDEC", "flow.decl_section_cusdec"),
    ("BG415A/DECHEA", "flow.decl_section_dechea"),
    ("BG415A", "flow.decl_section_message"),
)

FieldStatus = str  # packet, user, generated, template, classification, profile, missing, optional_empty


@dataclass(frozen=True)
class DeclarationFieldView:
    """One catalog field with value, provenance status, and edit key."""

    xml_path: str
    display_name: str
    value: str
    status: FieldStatus
    required: bool
    form_key: str | None
    format_type: str | None = None
    source_label: str | None = None
    source_links: tuple[tuple[str, str], ...] = ()


def state_form_values(state: object) -> dict[str, str]:
    """Reconstruct the full form mapping expected by ``merge_bg415a_state_values``.

    The merge helper treats absent keys as cleared values, so single-field
    edits must be overlaid on the complete current mapping.

    Args:
        state: ``Bg415AExportJobState`` for the job.

    Returns:
        Flat form-style mapping mirroring the current state.
    """

    profile = state.reviewer_profile
    template = state.procedure_template
    values: dict[str, str] = {
        "profile_id": profile.profile_id,
        "profile_label": profile.label,
        "sender": profile.sender or "",
        "sender_code": profile.sender_code or "",
        "recipient": profile.recipient or "",
        "recipient_code": profile.recipient_code or "",
        "test_indicator": profile.test_indicator or "",
        "lodging_office_code": state.lodging_office_code
        or profile.lodging_office_code
        or "",
        "lodging_office_country": state.lodging_office_country
        or profile.lodging_office_country
        or "",
        "declaration_code": template.declaration_code,
        "declaration_type": template.declaration_type,
        "additional_declaration_type": template.additional_declaration_type,
        "requested_procedure": template.requested_procedure,
        "previous_procedure": template.previous_procedure,
        "additional_procedures": " ".join(template.additional_procedures),
        "lrn": state.lrn or "",
        "message_id": state.message_id or "",
        "invoice_currency": state.invoice_currency or "",
        "delivery_incoterm": state.delivery_incoterm or "",
        "delivery_place": state.delivery_place or "",
        "delivery_country": state.delivery_country or "",
        "transport_mode": state.transport_mode or "",
        "transport_reference": state.transport_reference or "",
    }
    if state.acknowledgement_recorded:
        values["acknowledge_review"] = "true"
    for prefix, party in (
        ("declarant", profile.declarant),
        ("importer", profile.importer),
        ("exporter", profile.exporter),
        ("representative", profile.representative),
    ):
        values[f"{prefix}_name"] = party.name or ""
        values[f"{prefix}_tin"] = party.tin or ""
        values[f"{prefix}_eori"] = party.eori or ""
        values[f"{prefix}_country"] = party.country or ""
        values[f"{prefix}_address"] = party.address or ""
    return values


def xml_path_values(xml_bytes: bytes | None, *, individual_fields: bool = False) -> dict[str, str]:
    """Extract catalog paths and indexed goods-item paths from draft XML.

    Args:
        xml_bytes: Serialized BG415A draft XML, or None when mapping failed.

    Returns:
        Catalog paths rooted at ``BG415A``, including the non-element CUSDEC
        group. Goods items also have one-based indexed paths; unindexed aliases
        retain the first available item value. Additional procedures are joined.
    """

    if not xml_bytes:
        return {}
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return {}

    values: dict[str, str] = {}

    def _strip(tag: str) -> str:
        return tag.split("}", 1)[-1]

    if individual_fields:
        def indexed_walk(element: ET.Element, path: str) -> None:
            if not len(element):
                values[path] = (element.text or "").strip()
            counts: dict[str, int] = {}
            for child in element:
                tag = _strip(child.tag)
                counts[tag] = counts.get(tag, 0) + 1
                siblings = [sibling for sibling in element if _strip(sibling.tag) == tag]
                part = f"{tag}[{counts[tag]}]" if len(siblings) > 1 or tag == "GOODITEM" else tag
                prefix = path + "/CUSDEC" if path == "BG415A" and tag in {"GOODSSHIPMENT", "DECLARANT", "EXPORTER", "REPRESENTATIVE", "LODGINGOFFICE"} else path
                indexed_walk(child, f"{prefix}/{part}")
        indexed_walk(root, _strip(root.tag))
        return values

    item_number = 0

    def walk(element: ET.Element, path: str) -> None:
        nonlocal item_number
        tag = _strip(element.tag)
        if tag == "GOODITEM":
            item_number += 1
            path = f"{path}[{item_number}]"
        text = (element.text or "").strip()
        if text:
            separator = " " if tag == "additionalProcedure" else "; "
            repeated_document = "/SupportingDocument/" in path or "/TransportDocument/" in path
            values[path] = separator.join(filter(None, (values.get(path), text))) if tag == "additionalProcedure" or repeated_document else text
            # Keep the historical first-item lookup for existing callers.
            values.setdefault(re.sub(r"GOODITEM\[\d+\]", "GOODITEM", path), text)
        for child in element:
            child_tag = _strip(child.tag)
            prefix = path
            if path == "BG415A" and child_tag in {
                "GOODSSHIPMENT",
                "DECLARANT",
                "EXPORTER",
                "REPRESENTATIVE",
                "LODGINGOFFICE",
            }:
                prefix += "/CUSDEC"
            walk(child, f"{prefix}/{child_tag}")

    walk(root, _strip(root.tag))
    return values


def build_declaration_field_views(
    catalog: tuple[object, ...],
    *,
    xml_values: dict[str, str],
    field_sources: dict[str, object],
    reviewer_edited_paths: frozenset[str] = frozenset(),
) -> list[tuple[str, list[DeclarationFieldView]]]:
    """Build ordered sections, preserving every goods item in the current draft."""
    from customs_assistant.misv.bg415a.declaration_edits import normalize_declaration_path
    grouped: dict[str, list[DeclarationFieldView]] = {}
    children: dict[str, list[str]] = {}
    for concrete in xml_values:
        parts = concrete.split("/")
        for depth, part in enumerate(parts):
            siblings = children.setdefault("/".join(parts[:depth]), [])
            if part not in siblings:
                siblings.append(part)
    for entry in catalog:
        path = str(getattr(entry, "xml_path", ""))
        matches = [""]
        for part in path.split("/"):
            expanded = []
            for prefix in matches:
                occurrences = [name for name in children.get(prefix, ()) if normalize_declaration_path(name) == part]
                if any("[" in name for name in occurrences):
                    occurrences = [name for name in occurrences if "[" in name]
                expanded.extend((prefix + "/" if prefix else "") + name for name in occurrences or [part])
            matches = expanded
        for concrete in matches or [path]:
            values = {path: xml_values[concrete]} if concrete in xml_values else {}
            sections = _build_declaration_field_views(
                (entry,), xml_values=values, field_sources={**field_sources, **({path: field_sources[concrete]} if concrete in field_sources else {})},
                reviewer_edited_paths=frozenset({path}) if concrete in reviewer_edited_paths else frozenset(),
            )
            for key, views in sections:
                match = re.search(r"GOODITEM\[(\d+)\]", concrete)
                section_key = f"{key}:{match.group(1)}" if match else key
                grouped.setdefault(section_key, []).extend(replace(view, xml_path=concrete) for view in views)
    return list(grouped.items())


def add_declaration_review_context(
    sections: list[tuple[str, list[DeclarationFieldView]]], job: BatchJob,
) -> list[tuple[str, list[DeclarationFieldView]]]:
    """Expose known context without writing estimates or ambiguous roles to XML."""
    from customs_assistant.batch.draft_valuation import build_draft_valuation
    from customs_assistant.misv.bg415a.job_adapter import effective_document_bundle_for_job

    result = [(key, list(views)) for key, views in sections]
    bundle = effective_document_bundle_for_job(job)
    # Resolve only sources already linked to this packet. Preview routes perform
    # the normal session ownership check; no arbitrary file path is accepted.
    documents = bundle.documents if bundle else []
    for _, views in result:
        for index, view in enumerate(views):
            links: list[tuple[str, str]] = []
            for reference in (view.source_label or "").split(" · "):
                matches = [doc for doc in documents if any(
                    reference == name or reference.startswith(name + "#")
                    for name in (doc.filename, doc.document_id, doc.segment_id) if name)]
                if len(matches) != 1:
                    continue
                doc = matches[0]
                page_match = re.search(r"#pages=(\d+)", reference)
                page = int(page_match[1]) if page_match else (doc.page_range[0] if doc.page_range else 1)
                if doc.page_range and page not in doc.page_range:
                    continue
                if doc.source_file_id:
                    links.append((f"{doc.filename.split('#pages=')[0]} · {page}", f"/batch/flow/file/{doc.source_file_id}/preview?page={page}"))
            if links:
                views[index] = replace(view, source_links=tuple(dict.fromkeys(links)), source_label=None)
    facts = getattr(bundle, "declaration_facts", None)
    extra: list[DeclarationFieldView] = []
    for group, field, label in (
        ("invoice", "invoice_date", "flow.decl_invoice_date"),
        ("transport", "vessel_or_vehicle", "flow.decl_vehicle_evidence"),
    ):
        fact = getattr(getattr(facts, group, None), field, None)
        value = getattr(fact, "value", None)
        if field == "invoice_date" and isinstance(value, dict):
            value = (value.get("parsed_date") if value.get("status") == "parsed"
                     and not value.get("requires_confirmation") else value.get("raw_date"))
        if isinstance(value, str) and value.strip():
            extra.append(DeclarationFieldView(
                xml_path=f"packet.{group}.{field}", display_name=t(label), value=value,
                status="packet", required=False, form_key=f"packet.{group}.{field}",
                source_label=t("flow.decl_context_only"),
            ))
    if extra:
        shipment = next((views for key, views in result if key == "flow.decl_section_shipment"), None)
        if shipment is None:
            result.append(("flow.decl_section_shipment", extra))
        else:
            shipment.extend(extra)
    date = getattr(job.regulatory_context, "effective_date", None)
    # The XML builder uses current processed item order, including item identity.
    for number, item in enumerate((item for item in job.items if item is not None), start=1):
        view = build_draft_valuation(item, date)
        if view.total_eur is None:
            continue
        group = next((views for key, views in result if key == f"flow.decl_section_gooditem:{number}"), None)
        if group is not None:
            group.append(DeclarationFieldView(
                xml_path=f"draft.items[{number}].valuation", display_name=t("flow.decl_value_estimate"),
                value=f"EUR {view.total_eur:,.2f}", status="estimate", required=False, form_key=f"value_sheet:{item.line_number}",
                source_label=t("flow.decl_estimate_only"),
            ))
    return result


def _build_declaration_field_views(
    catalog: tuple[object, ...],
    *,
    xml_values: dict[str, str],
    field_sources: dict[str, object],
    reviewer_edited_paths: frozenset[str] = frozenset(),
) -> list[tuple[str, list[DeclarationFieldView]]]:
    """Group catalog fields into ordered sections with values and statuses.

    Args:
        catalog: BG415A field catalog entries.
        xml_values: Mapped draft XML values per path.
        field_sources: ``Bg415AFieldSourceRecord`` per path from the job.
        reviewer_edited_paths: Paths saved by the reviewer in this job.

    Returns:
        Ordered (section title key, field views) pairs.
    """

    sections: dict[str, list[DeclarationFieldView]] = {}
    order: list[str] = []
    for entry in catalog:
        kind = getattr(entry, "kind", "element")
        if kind in {"message", "xsd_group"}:
            continue
        xml_path = str(getattr(entry, "xml_path", ""))
        record = field_sources.get(xml_path)
        record_value = str(getattr(record, "value", "") or "") if record else ""
        record_category = str(getattr(record, "source_category", "") or "")
        value = xml_values.get(xml_path, record_value)
        required = bool(getattr(entry, "workbook_required", False) or getattr(entry, "xsd_required", False))
        if getattr(entry, "draft_status", "supported") == "out_of_scope":
            required = False
        if xml_path in reviewer_edited_paths and value:
            status: FieldStatus = "user"
        elif record_category == "reviewer_input" and value:
            status = "user"
        elif (value and record_category in {"generated", "procedure_template"}) or (
            value
            and (
                xml_path in {"BG415A/preparationDateAndTime", "BG415A/MessageType", "BG415A/DECHEA/TotalNumberOfItems"}
                or xml_path.endswith("/GoodsItemNo")
            )
        ):
            status = "generated"
        elif value and (
            "/Procedure/" in xml_path
            or xml_path
            in {
                "BG415A/TestIndicator",
                "BG415A/DECHEA/DeclarationCode",
                "BG415A/DECHEA/DeclarationType",
                "BG415A/DECHEA/AddDeclarationType",
            }
        ):
            status = "template"
        elif value and "/CommodityCode/" in xml_path:
            status = "classification"
        elif value and record_category == "profile":
            status = "profile"
        elif value:
            status = "packet"
        elif required:
            status = "missing"
        else:
            status = "optional_empty"
        section_key = next(
            (title_key for prefix, title_key in _SECTION_PREFIXES if xml_path.startswith(prefix)),
            "flow.decl_section_message",
        )
        if section_key not in sections:
            sections[section_key] = []
            order.append(section_key)
        sections[section_key].append(
            DeclarationFieldView(
                xml_path=xml_path,
                display_name=str(getattr(entry, "display_name", xml_path)),
                value=value,
                status=status,
                required=required,
                form_key=EDITABLE_XML_PATHS.get(xml_path, xml_path),
                format_type=getattr(entry, "format_type", None),
                source_label=" · ".join(getattr(record, "source_references", ()) or ()) or None,
            )
        )
    return [(key, sections[key]) for key in order]


def _status_badge(view: DeclarationFieldView) -> object:
    if view.status == "estimate":
        return flow_badge(t("flow.draft_estimate"), "warn")
    if view.status == "user":
        return flow_badge(t("flow.decl_status_user"), "info")
    if view.status in {"generated", "template", "classification", "profile"}:
        return flow_badge(t(f"flow.decl_status_{view.status}"), "muted")
    if view.status == "packet":
        return flow_badge(t("flow.decl_status_packet"), "ok")
    if view.status == "missing":
        return flow_badge(t("flow.decl_status_missing"), "err")
    return flow_badge(t("flow.decl_status_empty"), "muted")


def _field_row(job_id: str, view: DeclarationFieldView) -> object:
    if view.form_key and view.form_key.startswith("value_sheet:"):
        value_cell: object = Button(view.value, cls="flow-btn flow-btn-secondary",
            hx_get=f"/batch/flow/{job_id}/sheet/value/{view.form_key.split(':')[1]}",
            hx_target="#flow-sheet", hx_swap="outerHTML")
    elif view.form_key:
        value_cell = Form(
            Input(
                cls="flow-text is-missing" if view.status == "missing" else "flow-text",
                name="value",
                value=view.value,
                placeholder=view.format_type or "",
            ),
            Input(type="hidden", name="xml_path", value=view.xml_path),
            Button(
                t("flow.decl_save"),
                type="submit",
                cls="flow-btn flow-btn-secondary",
            ),
            style="display:flex;gap:8px",
            hx_post=f"/batch/flow/{job_id}/declaration/field",
            hx_target="#flow-decl-body",
            hx_swap="outerHTML",
        )
    else:
        value_cell = Span(
            view.value or "—",
            cls="flow-mono" if view.value else "flow-muted",
        )
    return Div(
        Div(
            Div(view.display_name, style="font-weight:600;color:#0F172A"),
            Div(*(A(label, href=url, hx_get=url, hx_target="#flow-modal", cls="flow-decl-source") for label, url in view.source_links), cls="flow-decl-sources")
            if view.source_links else Div(view.source_label or view.xml_path, cls="flow-muted flow-mono", style="font-size:11px"),
            Div(t("flow.decl_shared_procedure"), cls="flow-muted")
            if view.form_key and "/Procedure/" in view.xml_path and "[" not in view.xml_path
            else None,
        ),
        value_cell,
        _status_badge(view),
        cls="flow-field-row",
    )


def render_declaration_body(
    job_id: str,
    sections: list[tuple[str, list[DeclarationFieldView]]],
    *,
    missing_required: int,
) -> object:
    """Render the declaration field sections partial."""

    banner = (
        flow_banner(
            t("flow.decl_missing_banner").format(count=missing_required),
            "warn",
        )
        if missing_required
        else flow_banner(t("flow.decl_ready_banner"), "ok")
    )
    children: list[object] = [Div(id="flow-decl-error", role="alert"), banner]
    for section_key, views in sections:
        children.append(
            Div(
                Div(
                    t(section_key.split(":")[0]) + (" " + section_key.split(":")[1] if ":" in section_key else ""),
                    cls="flow-label",
                    style="margin-bottom:4px",
                ),
                *(_field_row(job_id, view) for view in views),
                cls="flow-card flow-pad",
            )
        )
    return Div(*children, cls="flow-stack", id="flow-decl-body")


def render_flow_declaration_page(
    job_id: str,
    body: object,
) -> object:
    """Render the full-declaration screen shell."""

    return Div(
        flow_styles(),
        flow_meta_bar(packet_label=flow_packet_label(job_id=job_id)),
        flow_stepper("draft"),
        Div(
            H1(t("flow.decl_title")),
            P(t("flow.decl_lead"), cls="flow-lead"),
            body,
            cls="flow-stage",
        ),
        flow_footer(
            Span(t("flow.decl_footer_hint"), cls="flow-hint"),
            Div(cls="flow-spacer"),
            A(
                t("flow.decl_back_to_draft"),
                href=f"/batch/flow/{job_id}/draft",
                cls="flow-btn flow-btn-secondary",
                style="text-decoration:none",
            ),
            Button(
                t("flow.draft_export_xml"),
                cls="flow-btn flow-btn-primary",
                hx_get=f"/batch/flow/{job_id}/export/modal",
                hx_target="#flow-modal",
                hx_swap="innerHTML",
            ),
        ),
        Div(id="flow-modal"),
        Div(id="flow-sheet", cls="flow-sheet"),
        flow_busy_overlay(),
        id="flow-root",
    )


def render_export_modal(
    job_id: str,
    *,
    can_download: bool,
    missing_labels: tuple[str, ...],
    has_warnings: bool,
    lodging_office_missing: bool,
    filename_hint: str,
    lodging_office_code: str = "",
) -> object:
    """Render the Draft export modal with XML and Excel always downloadable.

    Readiness gaps are shown as a warning. They do not hide the download
    buttons. ``can_download`` and ``lodging_office_missing`` are retained for
    callers; they no longer gate the files.

    Args:
        job_id: Batch job identifier.
        can_download: Unused; downloads stay available when draft lines exist.
        missing_labels: Readiness issues shown as a non-blocking warning list.
        has_warnings: Whether packet warnings remain in the review copy.
        lodging_office_missing: Unused lodging-office gate flag.
        filename_hint: Expected draft XML filename.
        lodging_office_code: Currently persisted lodging office, if any.

    Returns:
        FastHTML modal element for the ``#flow-modal`` target.
    """

    del can_download, lodging_office_missing, lodging_office_code
    details = None
    if missing_labels:
        details = Details(
            Summary(t("flow.export_technical_details"), cls="flow-label"),
            Div(
                *(
                    Div(flow_badge(label, "warn"), style="margin-bottom:6px")
                    for label in missing_labels[:8]
                ),
                style="margin:8px 0",
            ),
            cls="flow-details",
            style="margin-top:12px",
        )
    return Div(
        Div(
            H2(t("flow.export_title")),
            P(t("flow.export_lead")),
            flow_banner(t("flow.export_incomplete_banner"), "warn"),
            P(t("flow.export_warnings_note"), cls="flow-muted") if has_warnings else None,
            details,
            Div(
                Div(t("flow.export_file_label"), cls="k"),
                Div(filename_hint, cls="flow-mono"),
                cls="flow-kv",
            ),
            P(t("flow.export_unsigned_note"), cls="flow-muted", style="margin-top:8px"),
            Div(
                Button(
                    t("flow.export_cancel"),
                    cls="flow-btn flow-btn-secondary",
                    hx_get="/batch/flow/modal/close",
                    hx_target="#flow-modal",
                    hx_swap="innerHTML",
                ),
                A(
                    t("flow.draft_excel"),
                    href=f"/batch/export/{job_id}/excel",
                    cls="flow-btn flow-btn-secondary",
                    style="text-decoration:none",
                ),
                A(
                    t("flow.export_download_xml"),
                    href=f"/batch/flow/{job_id}/export/xml",
                    cls="flow-btn flow-btn-primary",
                    style="text-decoration:none",
                ),
                style="display:flex;gap:8px;justify-content:flex-end;margin-top:16px",
            ),
            P(
                A(
                    t("flow.export_open_declaration"),
                    href=f"/batch/flow/{job_id}/declaration",
                    cls="flow-link",
                ),
                cls="flow-muted",
                style="margin-top:12px;text-align:right",
            ),
            cls="flow-modal",
        ),
        cls="flow-modal-back",
    )
