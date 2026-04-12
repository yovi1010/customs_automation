from fasthtml.common import *
from app.i18n import t
from customs_assistant.batch.models import (
    BatchJob,
    ProcessedLineItem,
    ItemStatus,
    ConfidenceLevel,
)
import json
import re
from html.parser import HTMLParser as _HTMLParser


# ── OCR table helpers ──────────────────────────────────────────────────────────

class _TableParser(_HTMLParser):
    """Minimal HTML table parser that extracts headers + rows."""

    def __init__(self):
        super().__init__()
        self.tables: list[dict] = []
        self._table: dict | None = None
        self._row: list[str] | None = None
        self._cell: list[str] = []
        self._in_cell = False
        self._in_thead = False
        self._row_has_th = False

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._table = {"headers": [], "rows": []}
        elif tag == "thead":
            self._in_thead = True
        elif tag == "tbody":
            self._in_thead = False
        elif tag == "tr":
            self._row = []
            self._row_has_th = False
        elif tag in ("th", "td"):
            self._in_cell = True
            self._cell = []
            if tag == "th":
                self._row_has_th = True

    def handle_endtag(self, tag):
        if tag == "table":
            if self._table is not None:
                self.tables.append(self._table)
            self._table = None
        elif tag == "thead":
            self._in_thead = False
        elif tag == "tr":
            if self._table is not None and self._row is not None:
                if self._in_thead or self._row_has_th:
                    self._table["headers"] = self._row
                else:
                    self._table["rows"].append(self._row)
            self._row = None
        elif tag in ("th", "td"):
            if self._row is not None:
                self._row.append("".join(self._cell).strip())
            self._in_cell = False

    def handle_data(self, data):
        if self._in_cell:
            self._cell.append(data)


def _has_html_table(text: str) -> bool:
    return "<table" in text.lower()


def _parse_html_tables(text: str) -> list[dict]:
    parser = _TableParser()
    parser.feed(text)
    return parser.tables


def _split_text_by_table(text: str) -> tuple[str, str, str]:
    """
    Split text into Header (before first table), 
    Tables (all tables and content between them), 
    and Footer (after last table).
    """
    if not text:
        return "", "", ""
        
    # Find the first table start (either HTML tag or comment marker)
    first_table_match = re.search(r"(?:<!--\s*TABLE[\s\S]*?-->|<table)", text, flags=re.IGNORECASE)
    if not first_table_match:
        return text, "", ""
    
    header = text[:first_table_match.start()].strip()
    
    # Find the last table end
    last_table_end_match = list(re.finditer(r"(?:<!--\s*END TABLE\s*-->|</table>)", text, flags=re.IGNORECASE))
    if not last_table_end_match:
        # If no end tag, everything after start is "tables"
        return header, text[first_table_match.start():], ""
    
    last_end = last_table_end_match[-1].end()
    tables = text[first_table_match.start():last_end].strip()
    footer = text[last_end:].strip()
    
    return header, tables, footer


def _strip_html_tables(text: str) -> str:
    """Remove all <table>…</table> blocks and table comment markers, leaving only non-table text."""
    # 1. Remove HTML comments marking tables (e.g., <!-- TABLE: tbl-0 -->) and their content
    text = re.sub(r"<!--\s*TABLE[\s\S]*?END TABLE\s*-->", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<!--\s*TABLE[\s\S]*?-->", "", text, flags=re.IGNORECASE)
    # 2. Remove the HTML table elements themselves
    text = re.sub(r"<table[\s\S]*?</table>", "", text, flags=re.IGNORECASE)
    return text.strip()


def _parse_header_fields(text: str) -> list[tuple[str, str]]:
    """
    Extract header fields from the header portion of extracted text.
    Groups contact/address fields under SELLER and BUYER sections and
    captures company names and addresses that appear without colons.
    """
    lines = text.splitlines()

    # Detect SELLER / BUYER sections
    in_seller = False
    in_buyer = False
    current_block: list[str] = []
    fields: list[tuple[str, str]] = []
    
    # Store text that doesn't fit into any specific category
    unmatched_lines: list[str] = []

    # Accumulators for entity name + address
    seller_name_parts: list[str] = []
    seller_addr_parts: list[str] = []
    buyer_name_parts: list[str] = []
    buyer_addr_parts: list[str] = []

    def flush_block(is_seller: bool, is_general: bool = False):
        nonlocal current_block, seller_name_parts, seller_addr_parts, buyer_name_parts, buyer_addr_parts, unmatched_lines
        if not current_block:
            return
        
        if is_general:
            # Lines before any section detected, or between sections
            for line in current_block:
                line_stripped = line.strip()
                if not line_stripped:
                    continue
                if ":" in line_stripped:
                    key, _, value = line_stripped.partition(":")
                    fields.append((key.strip(), value.strip()))
                else:
                    unmatched_lines.append(line_stripped)
            current_block = []
            return

        name_parts = seller_name_parts if is_seller else buyer_name_parts
        addr_parts = seller_addr_parts if is_seller else buyer_addr_parts

        # First non-empty non-key:value line = company name
        for line in current_block:
            line_stripped = line.strip()
            if not line_stripped:
                continue
            if ":" in line_stripped:
                break  # contact info follows
            if not name_parts:
                name_parts.append(line_stripped)
            elif not addr_parts:
                addr_parts.append(line_stripped)
            else:
                addr_parts.append(line_stripped)

        # Remaining lines: Key: Value = contact metadata, others = unmatched
        for line in current_block:
            line_stripped = line.strip()
            if not line_stripped:
                continue
            if ":" in line_stripped:
                key, _, value = line_stripped.partition(":")
                key = key.strip()
                value = value.strip()
                if key and value and len(key) < 50:
                    prefix = "Seller" if is_seller else "Buyer"
                    # Label ambiguous fields with prefix
                    ambiguous = {"Contact", "Tel", "Telefon", "Fax", "Email", "E-mail",
                                 "Bulstat", "EIK", "VAT", "ID", "Address"}
                    label = f"{prefix} {key}" if key in ambiguous else key
                    fields.append((label, value))
                else:
                    unmatched_lines.append(line_stripped)
            elif line_stripped not in name_parts and line_stripped not in addr_parts:
                unmatched_lines.append(line_stripped)

        current_block = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        upper = line.upper()
        
        # Section transitions
        is_seller_start = (upper.startswith("SELLER") and (not upper.endswith(":") or ":" in upper))
        is_buyer_start = (upper.startswith("BUYER") and (not upper.endswith(":") or ":" in upper))
        
        if is_seller_start:
            flush_block(False, is_general=(not in_seller and not in_buyer))
            in_seller = True
            in_buyer = False
            continue
        if is_buyer_start:
            flush_block(True, is_general=(not in_seller and not in_buyer))
            in_seller = False
            in_buyer = True
            continue
            
        # Generic key:value pairs (only if not currently inside a block)
        if ":" in line and not in_seller and not in_buyer:
            key, _, value = line.partition(":")
            key = key.strip()
            value = value.strip()
            if key and value and len(key) < 50:
                fields.append((key, value))
            else:
                current_block.append(line)
        else:
            # Collect lines for the current seller/buyer block
            current_block.append(line)

    # Flush the last block
    if in_seller:
        flush_block(True)
    elif in_buyer:
        flush_block(False)
    else:
        flush_block(False, is_general=True)

    # Add collected names and addresses as explicit fields
    if seller_name_parts:
        fields.insert(0, ("Seller Name", " ".join(seller_name_parts)))
    if seller_addr_parts:
        fields.insert(1, ("Seller Address", ", ".join(seller_addr_parts)))
    if buyer_name_parts:
        # Insert after any existing buyer fields or at the end
        fields.append(("Buyer Name", " ".join(buyer_name_parts)))
    if buyer_addr_parts:
        fields.append(("Buyer Address", ", ".join(buyer_addr_parts)))
        
    # Append any unmatched text as a final field
    if unmatched_lines:
        fields.append(("Additional Info", "\n".join(unmatched_lines)))

    return fields


def _render_document_footer(text: str) -> FT | None:
    """Render footer portion of the document (totals, notes)."""
    if not text:
        return None
        
    return Div(
        Div(
            Span(
                I(cls="bi bi-info-circle me-2"),
                "DOCUMENT FOOTER & TOTALS",
                cls="fw-bold small text-slate-500",
            ),
            cls="ocr-summary-header",
        ),
        Div(
            Textarea(
                text,
                name="field_footer_text",
                cls="ocr-summary-textarea",
                rows=max(4, text.count("\n") + 1),
            ),
            cls="ocr-summary-field-full mt-2",
        ),
        cls="ocr-summary-section border-top",
    )


def _render_document_summary(fields: list[tuple[str, str]]) -> FT | None:
    """Render document-level key-value pairs as an editable 2-column CSS grid."""
    if not fields:
        return None

    summary_fields = []
    additional_text_field = None

    for key, value in fields:
        input_name = f"field_{re.sub(r'[^a-z0-9]', '_', key.lower())}"
        if key == "Additional Text" or "\n" in value or len(value) > 100:
            additional_text_field = Div(
                Label(key.upper(), cls="ocr-summary-label"),
                Textarea(
                    value,
                    name=input_name,
                    cls="ocr-summary-textarea",
                    rows=max(3, value.count("\n") + 1),
                ),
                cls="ocr-summary-field-full",
            )
        else:
            summary_fields.append(
                Div(
                    Label(key.upper(), cls="ocr-summary-label"),
                    Input(
                        value=value,
                        name=input_name,
                        cls="ocr-summary-input",
                    ),
                    cls="ocr-summary-field",
                )
            )

    return Div(
        Div(
            Span(
                I(cls="bi bi-card-text me-2"),
                "DOCUMENT SUMMARY",
                cls="fw-bold small text-slate-500",
            ),
            cls="ocr-summary-header",
        ),
        Div(*summary_fields, cls="ocr-summary-grid"),
        additional_text_field if additional_text_field else None,
        cls="ocr-summary-section",
    )


def _render_ag_grid(tables: list[dict], raw_text: str) -> FT:
    """Render a single AG Grid for all OCR tabular data, filling the parent container."""
    # Merge all tables into one grid: collect the superset of column headers
    all_headers: list[str] = []
    for table in tables:
        headers = table.get("headers", [])
        if not headers and table.get("rows"):
            headers = [f"Col {j + 1}" for j in range(len(table["rows"][0]))]
        for h in headers:
            if h not in all_headers:
                all_headers.append(h)

    all_rows: list[dict] = []
    for table in tables:
        headers = table.get("headers", [])
        if not headers and table.get("rows"):
            headers = [f"Col {j + 1}" for j in range(len(table["rows"][0]))]
        for row in table.get("rows", []):
            padded = row + [""] * max(0, len(headers) - len(row))
            all_rows.append(dict(zip(headers, padded)))

    col_defs = [
        {"field": h, "editable": True, "resizable": True, "sortable": True, "flex": 1}
        for h in all_headers
    ]

    grid_id = "ocr-ag-grid"

    return Div(
        Div(id=grid_id, cls="ag-theme-alpine", style="width:100%;"),
        Textarea(
            raw_text,
            name="ocr_text",
            style="display:none;",
            aria_hidden="true",
        ),
        Script(f"""
(function(){{
    var colDefs={json.dumps(col_defs)};
    var rowData={json.dumps(all_rows)};
    var hiddenTA=document.querySelector('textarea[name="ocr_text"]');
    var gridApi=null;
    var gridOptions={{
        columnDefs:colDefs,
        rowData:rowData,
        domLayout: 'autoHeight',
        rowHeight:40,
        headerHeight:40,
        defaultColDef:{{editable:true,resizable:true,sortable:true,flex:1}},

        onGridReady:function(params){{
            gridApi=params.api;
            params.api.sizeColumnsToFit();
        }},
        onCellValueChanged:function(params){{
            var allRows=[];
            params.api.forEachNode(function(node){{allRows.push(node.data);}});
            if(hiddenTA)hiddenTA.value=JSON.stringify(allRows);
        }}
    }};
    var el=document.getElementById('{grid_id}');
    if(el&&typeof agGrid!=='undefined'){{
        agGrid.createGrid(el,gridOptions);
        window.addEventListener('resize',function(){{
            if(gridApi)gridApi.sizeColumnsToFit();
        }});
    }}
}})();
"""),
        cls="ocr-ag-grid-wrapper",
    )


# Bootstrap Helper Components
Card = lambda *c, **kwargs: Div(
    *c,
    cls=f"card {kwargs.get('cls', '')}",
    **{k: v for k, v in kwargs.items() if k != "cls"},
)
CardHeader = lambda *c, **kwargs: Div(
    *c,
    cls=f"card-header {kwargs.get('cls', '')}",
    **{k: v for k, v in kwargs.items() if k != "cls"},
)
CardBody = lambda *c, **kwargs: Div(
    *c,
    cls=f"card-body {kwargs.get('cls', '')}",
    **{k: v for k, v in kwargs.items() if k != "cls"},
)

# Database for batch files
db = database("data/batch_files.db")
batch_files = db.t.batch_files
if batch_files not in db.t:
    batch_files.create(id=int, filename=str, content=bytes, is_primary=bool, pk="id")


def WorkflowHeader(active_step="upload"):
    steps = [
        ("upload", "Upload Docs"),
        ("verify", "OCR Verify"),
        ("review", "Result Review"),
    ]
    step_elements = []
    for i, (key, label) in enumerate(steps):
        is_active = key == active_step
        dot_cls = "vibe-step-dot-active" if is_active else "vibe-step-dot-pending"
        text_cls = "vibe-step-text-active" if is_active else "vibe-step-text-pending"

        step_elements.append(
            Div(
                Span(str(i + 1), cls=f"vibe-step-num {dot_cls}"),
                Span(label, cls=f"vibe-step-label {text_cls}"),
                cls="d-flex align-items-center gap-2",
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
            cls="me-5",
        ),
        Div(*step_elements, cls="vibe-stepper"),
        id="workflow-header",
        hx_swap_oob="true",
        cls="d-flex align-items-center mb-8",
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


def ConfidenceSummary(items):
    high = sum(
        1
        for i in items
        if getattr(i, "classification_confidence", None) == "high"
        or (isinstance(i, dict) and i.get("classification_confidence") == "high")
    )
    medium = sum(
        1
        for i in items
        if getattr(i, "classification_confidence", None) == "medium"
        or (isinstance(i, dict) and i.get("classification_confidence") == "medium")
    )
    low = sum(
        1
        for i in items
        if getattr(i, "classification_confidence", None) == "low"
        or (isinstance(i, dict) and i.get("classification_confidence") == "low")
    )
    total = len(items)

    return Div(
        Div(
            Span(
                I(cls="bi bi-check-circle me-1"),
                f"HIGH {high}",
                cls="summary-badge summary-high",
            ),
            Span(
                I(cls="bi bi-exclamation-triangle me-1"),
                f"MEDIUM {medium}",
                cls="summary-badge summary-medium",
            ),
            Span(
                I(cls="bi bi-x-circle me-1"),
                f"LOW {low}",
                cls="summary-badge summary-low",
            ),
            Span(f"NEEDS EDIT {total}", cls="summary-badge summary-edit"),
            cls="d-flex gap-2 flex-wrap",
        ),
        cls="d-flex align-items-center gap-3",
    )


def ItemDetailPanel(job_id: str, idx: int, item) -> object:
    """Inline side panel for batch item details (replaces Bootstrap offcanvas)."""
    d = (
        item
        if isinstance(item, dict)
        else (item.model_dump() if hasattr(item, "model_dump") else item.dict())
    )

    # Determine confidence
    conf = d.get("classification_confidence", "medium")
    if hasattr(conf, "name"):
        conf = conf.name.lower()
    elif hasattr(conf, "value"):
        conf = conf.value.lower()

    # TARIC code formatting
    taric_code = d.get("taric_code", "N/A")
    taric_desc = d.get("description", "")

    # Build classification hierarchy
    hierarchy_items = []
    if taric_code and len(taric_code) >= 10:
        # Extract chapter, heading, subheading, CN code
        chapter = taric_code[:2]
        heading = taric_code[:4]
        subheading = taric_code[:6]
        cn_code = taric_code[:8]

        hierarchy_items = [
            ("Chapter", chapter, f"Chapter {chapter}"),
            ("Heading", heading, f"Heading {heading}"),
            ("Subheading", subheading, f"Subheading {subheading}"),
            ("CN Code", cn_code, f"CN Code {cn_code}"),
            ("TARIC Code", taric_code, f"TARIC Code {taric_code}"),
        ]

    # Clarification alert
    needs_clarification = conf in ("low", "medium")
    clarification_text = d.get(
        "clarification", d.get("clarification_needed", "Item requires review.")
    )

    # Valuation data
    invoice_value = d.get("invoice_value", 0)
    duty_rate = d.get("duty_rate", 0)
    duty_amount = d.get("duty_amount", 0)
    origin_country = d.get("origin_country", "N/A")

    # Reviewed status
    is_reviewed = d.get("status") == "reviewed" or d.get("reviewed_at") is not None

    return Div(
        Div(
            Div(
                H5(f"Item Details", cls="vibe-batch-detail-title"),
                Button(
                    I(cls="bi bi-x"),
                    cls="vibe-batch-detail-close",
                    hx_get="/batch/item/clear-detail",
                    hx_target="#detail-panel-container",
                ),
                cls="vibe-batch-detail-header",
            ),
            Div(
                # TARIC Hero
                Div(
                    Div(
                        Div(taric_code, cls="vibe-hero-text"),
                        Div(taric_desc, cls="text-sm text-slate-600 mt-1"),
                        cls="vibe-hero-box",
                    ),
                    cls="mb-4",
                )
                if taric_code != "N/A"
                else None,
                # Confidence Pill
                Div(
                    Div(
                        Span(
                            I(cls="bi bi-shield-check me-1"),
                            f"{conf.upper()} Confidence",
                            cls=f"vibe-conf-pill vibe-conf-{conf}",
                        ),
                        cls="mb-3",
                    )
                    if not is_reviewed
                    else None
                ),
                # Clarification Alert with Actions
                Div(
                    Div(
                        P(clarification_text, cls="mb-3"),
                        Div(
                            Button(
                                I(cls="bi bi-check-circle me-1"),
                                "Accept as-is",
                                cls="vibe-batch-action-btn vibe-batch-action-secondary",
                                hx_post=f"/batch/item/{job_id}/{idx}/accept",
                                hx_target="#detail-panel-container",
                            ),
                            Button(
                                I(cls="bi bi-plus-circle me-1"),
                                "Add Details",
                                cls="vibe-batch-action-btn vibe-batch-action-primary",
                            ),
                            cls="vibe-batch-clarification-actions",
                        ),
                        cls="vibe-batch-clarification-alert",
                    )
                    if needs_clarification and not is_reviewed
                    else None
                ),
                # Classification Hierarchy
                Div(
                    Div(
                        "Classification Hierarchy",
                        cls="vibe-batch-detail-section-title",
                    ),
                    Div(
                        *[
                            Div(
                                Div(level, cls="text-xs text-slate-500"),
                                Div(
                                    code,
                                    cls="text-sm font-mono font-semibold text-slate-900",
                                ),
                                Div(desc, cls="text-xs text-slate-600 mt-1"),
                                cls="mb-3 pl-4 border-l-2 border-slate-200",
                            )
                            for level, code, desc in hierarchy_items
                        ],
                        cls="vibe-batch-hierarchy",
                    ),
                    cls="vibe-batch-detail-section",
                )
                if hierarchy_items
                else None,
                # Valuation Summary
                Div(
                    Div("Valuation & Duty", cls="vibe-batch-detail-section-title"),
                    Div(
                        Div(
                            Div("Invoice Value", cls="vibe-batch-val-label"),
                            Div(f"€ {invoice_value}", cls="vibe-batch-val-value"),
                            cls="vibe-batch-val-row",
                        ),
                        Div(
                            Div("Duty Rate", cls="vibe-batch-val-label"),
                            Div(f"{duty_rate}%", cls="vibe-batch-val-value"),
                            cls="vibe-batch-val-row",
                        ),
                        Div(
                            Div("Duty Amount", cls="vibe-batch-val-label"),
                            Div(f"€ {duty_amount}", cls="vibe-batch-val-value"),
                            cls="vibe-batch-val-row",
                        ),
                        Div(
                            Div("Origin Country", cls="vibe-batch-val-label"),
                            Div(origin_country, cls="vibe-batch-val-value"),
                            cls="vibe-batch-val-row",
                        ),
                        cls="mt-2",
                    ),
                    cls="vibe-batch-detail-section",
                ),
                # Reviewed Badge
                Div(
                    Div(
                        I(cls="bi bi-check-circle-fill me-1"),
                        "Reviewed",
                        cls="vibe-batch-reviewed-badge",
                    ),
                    cls="mb-3",
                )
                if is_reviewed
                else None,
                # Actions
                Div(
                    Button(
                        I(cls="bi bi-check-circle me-1"),
                        "Mark as Reviewed",
                        cls="vibe-batch-action-btn vibe-batch-action-primary w-100",
                        hx_post=f"/batch/item/{job_id}/{idx}/review",
                        hx_target="#detail-panel-container",
                    )
                    if not is_reviewed
                    else None,
                    cls="mt-4",
                ),
                cls="vibe-batch-detail-body",
            ),
            cls="vibe-batch-detail-panel",
        ),
        id="detail-panel-container",
        hx_swap_oob="true",
    )


def ReviewTable(job_id: str, items: list, filter_mode: str = "all") -> object:
    """Modern version of the review table with inline side panel layout."""

    def ConfidencePill(conf):
        cls = (
            f"conf-pill conf-{conf}"
            if conf in ["high", "medium", "low"]
            else "badge bg-secondary"
        )
        return Span(conf.upper(), cls=cls)

    if not items:
        return Div()

    rows = []
    for idx, item in enumerate(items):
        d = (
            item
            if isinstance(item, dict)
            else (item.model_dump() if hasattr(item, "model_dump") else item.dict())
        )
        conf = d.get("classification_confidence", "medium")
        if hasattr(conf, "name"):
            conf = conf.name.lower()
        elif hasattr(conf, "value"):
            conf = conf.value.lower()

        rows.append(
            Tr(
                Td(Input(type="checkbox", cls="form-check-input")),
                Td(
                    d.get("description", ""),
                    cls="text-truncate",
                    style="max-width: 250px; font-weight: 500;",
                ),
                Td(
                    d.get("taric_code", ""),
                    style="font-family: monospace; color: #4b5563;",
                ),
                Td(
                    d.get("clarification", "No clarification needed"),
                    cls="text-amber-600 text-truncate",
                    style="max-width: 300px; color: #d97706; font-size: 0.75rem;",
                ),
                Td(ConfidencePill(conf)),
                Td(d.get("origin_country") or "—"),
                Td(str(d.get("invoice_value") or "—"), cls="text-end"),
                Td(
                    str(d.get("duty_amount") or "—"),
                    cls="text-end",
                    style="font-weight: 600;",
                ),
                hx_get=f"/batch/item/{job_id}/{idx}/detail",
                hx_target="#detail-panel-container",
                style="cursor: pointer;",
            )
        )

    return Div(
        WorkflowHeader("review"),
        Div(
            Div(
                Div(
                    H3(f"{len(items)} docs processed", cls="h5 font-semibold mb-1"),
                    Div(
                        Span(
                            I(cls="bi bi-check-circle me-1"),
                            "Processing Complete!",
                            cls="text-emerald-600 fw-medium small",
                        )
                    ),
                    cls="mb-3 d-flex justify-content-between align-items-center",
                ),
                Div(
                    Div(cls="progress-bar-fill w-100", style="height: 8px;"),
                    cls="progress-bar-container w-100 mb-0",
                ),
                cls="p-4 border-bottom bg-slate-50/50",
            ),
            # Main layout: table + detail panel
            Div(
                Div(
                    # Summary header with export buttons
                    Div(
                        Div(
                            Span("Summary:", cls="small fw-bold text-slate-700 me-2"),
                            ConfidenceSummary(items),
                            cls="d-flex align-items-center",
                        ),
                        Div(
                            A(
                                I(cls="bi bi-download me-1"),
                                "CSV",
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/csv",
                                download=True,
                            ),
                            A(
                                I(cls="bi bi-download me-1"),
                                "Excel",
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/excel",
                                download=True,
                            ),
                            A(
                                I(cls="bi bi-download me-1"),
                                "XML",
                                cls="vibe-batch-export-btn",
                                href=f"/batch/export/{job_id}/xml",
                                download=True,
                            ),
                            cls="d-flex gap-2",
                        ),
                        cls="d-flex justify-content-between align-items-center px-4 py-3 border-bottom",
                    ),
                    # Table
                    Div(
                        Table(
                            Thead(
                                Tr(
                                    Th(
                                        Input(type="checkbox", cls="form-check-input"),
                                        cls="w-10",
                                    ),
                                    Th("Description"),
                                    Th("TARIC"),
                                    Th("Clarification Needed"),
                                    Th("Conf."),
                                    Th("Origin"),
                                    Th("Value", cls="text-end"),
                                    Th("Duty €", cls="text-end"),
                                )
                            ),
                            Tbody(*rows),
                            cls="review-table",
                        ),
                        cls="flex-1 overflow-auto",
                    ),
                    cls="vibe-batch-table-col",
                ),
                # Detail panel container (inline side panel)
                Div(id="detail-panel-container", cls="vibe-batch-detail-col"),
                cls="vibe-batch-review-layout",
            ),
            cls="review-table-card animate-in",
        ),
    )


def OcrVerificationPanel(active_file_id: int, extracted_text: str = "") -> object:
    """Modern version of the side-by-side verification panel with file tabs."""
    files = list(batch_files())
    if not files:
        return Div("No files to verify")

    # Build file tabs
    tabs = []
    for f in files:
        is_active = f["id"] == active_file_id
        badge_cls = (
            "vibe-verify-tab-badge primary"
            if f["is_primary"]
            else "vibe-verify-tab-badge supporting"
        )
        badge_text = "Primary" if f["is_primary"] else "Supporting"

        tabs.append(
            Button(
                Span(f["filename"]),
                Span(badge_text, cls=badge_cls),
                cls=f"vibe-verify-tab{' active' if is_active else ''}",
                hx_get=f"/batch/verify/{f['id']}",
                hx_target="#batch-view",
            )
        )

    # Get the active file
    active_file = next((f for f in files if f["id"] == active_file_id), files[0])
    ext = active_file["filename"].split(".")[-1].lower()

    # Document view
    if ext == "pdf":
        pdf_url = f"/batch/file/{active_file['id']}/stream"
        file_id = active_file["id"]
        document_view = Div(
            Div(
                Span(active_file["filename"], cls="pdf-viewer-filename"),
                Div(
                    Span("1", id=f"pdf-page-num-{file_id}"),
                    Span(" / ", cls="text-slate-400 mx-1"),
                    Span("—", id=f"pdf-page-count-{file_id}"),
                    cls="pdf-viewer-pagination",
                ),
                Div(
                    Button(
                        "−",
                        cls="pdf-zoom-btn",
                        type="button",
                        data_file_id=str(file_id),
                        data_action="zoom-out",
                    ),
                    Span("100%", id=f"pdf-zoom-level-{file_id}", cls="pdf-zoom-level"),
                    Button(
                        "+",
                        cls="pdf-zoom-btn",
                        type="button",
                        data_file_id=str(file_id),
                        data_action="zoom-in",
                    ),
                    cls="pdf-zoom-controls",
                ),
                cls="pdf-viewer-toolbar",
            ),
            Div(
                Div(
                    Canvas(id=f"pdf-canvas-{file_id}"),
                    id=f"pdf-canvas-inner-{file_id}",
                ),
                cls="pdf-canvas-container",
                id=f"pdf-canvas-wrapper-{file_id}",
                data_pdf_zoom="1",
            ),
            Script(f"""
// Global viewer registry — survives HTMX swaps, one entry per file_id
window.__pdfViewers = window.__pdfViewers || {{}};

(function() {{
    var fid = {file_id};
    var pdfUrl = '{pdf_url}';
    var displayScale = 1.0;   // CSS scale applied to canvas inner wrapper
    var renderScale = 2.0;     // Fixed high-res pdf.js render scale
    var currentPage = 1;
    var pdfDoc = null;
    var rendering = false;

    // Drag-to-pan state
    var isDragging = false;
    var dragStartX = 0, dragStartY = 0;
    var scrollLeftStart = 0, scrollTopStart = 0;

    var inner = null;   // set after first render

    function updateZoomLabel() {{
        var el = document.getElementById('pdf-zoom-level-' + fid);
        if (el) el.textContent = Math.round(displayScale * 100) + '%';
    }}

    function applyCssZoom() {{
        if (!inner) return;
        inner.style.transform = 'scale(' + displayScale + ')';
        inner.style.transformOrigin = 'top center';
        inner.style.whiteSpace = 'nowrap';
        updateZoomLabel();
    }}

    function renderPage(num) {{
        if (!pdfDoc) return;
        if (rendering) {{ setTimeout(function() {{ renderPage(num); }}, 50); return; }}
        rendering = true;
        pdfDoc.getPage(num).then(function(page) {{
            var canvas = document.getElementById('pdf-canvas-' + fid);
            if (!canvas) {{ rendering = false; return; }}
            var ctx = canvas.getContext('2d');
            var viewport = page.getViewport({{ scale: renderScale }});
            canvas.height = viewport.height;
            canvas.width = viewport.width;
            page.render({{ canvasContext: ctx, viewport: viewport }}).promise.then(function() {{
                rendering = false;
                var numEl = document.getElementById('pdf-page-num-' + fid);
                if (numEl) numEl.textContent = num;
                // Cache inner ref and apply initial zoom after first render
                inner = document.getElementById('pdf-canvas-inner-' + fid);
                applyCssZoom();
            }}).catch(function() {{ rendering = false; }});
        }}).catch(function() {{ rendering = false; }});
    }}

    function initViewer() {{
        if (typeof pdfjsLib === 'undefined') {{ setTimeout(initViewer, 100); return; }}
        pdfjsLib.GlobalWorkerOptions.workerSrc =
            'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
        pdfjsLib.getDocument(pdfUrl).promise.then(function(pdf) {{
            pdfDoc = pdf;
            var pageCountEl = document.getElementById('pdf-page-count-' + fid);
            if (pageCountEl) pageCountEl.textContent = pdf.numPages;
            pdf.getPage(1).then(function(page) {{
                var wrapper = document.getElementById('pdf-canvas-wrapper-' + fid);
                var containerWidth = (wrapper && wrapper.clientWidth > 0) ? wrapper.clientWidth - 32 : 600;
                var naturalViewport = page.getViewport({{ scale: 1.0 }});
                displayScale = Math.max(containerWidth / naturalViewport.width, 0.5);
                renderPage(1);
            }}).catch(function() {{ renderPage(1); }});
        }}).catch(function(err) {{ console.error('PDF.js error:', err); }});
    }}

    // Register this viewer instance
    window.__pdfViewers[fid] = {{
        zoomIn: function() {{ displayScale = Math.min(displayScale + 0.25, 4.0); applyCssZoom(); }},
        zoomOut: function() {{ displayScale = Math.max(displayScale - 0.25, 0.25); applyCssZoom(); }}
    }};

    initViewer();
}})();

// Single persistent delegation handler — attached once on document, survives HTMX swaps
document.addEventListener('click', function(e) {{
    var btn = e.target.closest('[data-action="zoom-in"],[data-action="zoom-out"]');
    if (!btn) return;
    var fid = parseInt(btn.getAttribute('data-file-id'));
    var viewer = window.__pdfViewers && window.__pdfViewers[fid];
    if (!viewer) return;
    if (btn.getAttribute('data-action') === 'zoom-in') viewer.zoomIn(); else viewer.zoomOut();
}}, false);

// Drag-to-pan — lives outside the first closure so it works after HTMX swaps too
(function() {{
    var fid = {file_id};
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
"""),
            cls="pdf-viewer-wrapper",
        )
    else:
        document_view = Div(
            Img(
                src=f"/batch/file/{active_file['id']}/stream",
                style="max-width: 100%; max-height: 100%; object-fit: contain;",
            ),
            cls="d-flex justify-content-center align-items-center h-100",
        )

    # Split text into segments for structured view
    header_text, table_text, footer_text = _split_text_by_table(extracted_text or "")
    has_tables = bool(table_text)

    return Div(
        WorkflowHeader("verify"),
        Div(
            Div(
                Div(
                    H3("Verify Documents", cls="h5 font-semibold mb-0"),
                    Span(
                        f"{files.index(active_file) + 1}/{len(files)}",
                        cls="badge bg-indigo-100 text-primary ms-2 fw-bold",
                    ),
                    cls="d-flex align-items-center",
                ),
                Button(
                    I(cls="bi bi-check-circle me-2"),
                    "Confirm & Process",
                    hx_post=f"/batch/process/confirmed",
                    hx_target="#batch-view",
                    hx_include="[name='ocr_text'], [name^='field_']",
                    cls="vibe-btn-action fw-semibold",
                ),
                cls="verification-header",
            ),
            # File tabs
            Div(*tabs, cls="vibe-verify-tabs"),
            # Toolbar
            Div(
                Div(
                    Button(
                        "Side by Side",
                        cls="seg-btn active",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');document.getElementById('verification-left').style.display='';document.getElementById('verification-right').style.display=''})(this)",
                    ),
                    Button(
                        "Document Only",
                        cls="seg-btn",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');document.getElementById('verification-left').style.display='';document.getElementById('verification-right').style.display='none'})(this)",
                    ),
                    Button(
                        "Text Only",
                        cls="seg-btn",
                        onclick="(function(btn){document.querySelectorAll('.seg-btn').forEach(function(b){b.classList.remove('active')});btn.classList.add('active');document.getElementById('verification-left').style.display='none';document.getElementById('verification-right').style.display=''})(this)",
                    ),
                    cls="segmented-control",
                ),
                Div(
                    Button(
                        "Structured View",
                        cls=f"seg-btn{' active' if has_tables else ''}",
                        onclick="(function(btn){document.getElementById('structured-view').style.display='';document.getElementById('raw-view').style.display='none';btn.parentNode.querySelectorAll('.seg-btn').forEach(b=>b.classList.remove('active'));btn.classList.add('active')})(this)",
                    ),
                    Button(
                        "Raw Markdown",
                        cls=f"seg-btn{' active' if not has_tables else ''}",
                        onclick="(function(btn){document.getElementById('structured-view').style.display='none';document.getElementById('raw-view').style.display='';btn.parentNode.querySelectorAll('.seg-btn').forEach(b=>b.classList.remove('active'));btn.classList.add('active')})(this)",
                    ),
                    cls="segmented-control ms-4",
                ),
                Div(
                    Span(
                        I(cls="bi bi-check-circle-fill me-1"),
                        "OCR Complete",
                        cls="badge bg-emerald-100 text-emerald-700",
                    ),
                    cls="ms-auto",
                ),
                cls="verification-toolbar",
            ),
            # Split View
            Div(
                Div(document_view, cls="verification-left", id="verification-left"),
                Div(
                    Div(
                        Span(
                            I(cls="bi bi-file-text me-2"),
                            "EXTRACTED TEXT",
                            cls="fw-bold small text-slate-500",
                        ),
                        Span("EDITABLE", cls="badge bg-indigo-100 text-primary small"),
                        cls="extracted-text-header",
                    ),
                    # Structured View
                    Div(
                        _render_document_summary(
                            _parse_header_fields(header_text)
                        ),
                        Div(
                            Div(
                                Span(
                                    I(cls="bi bi-table me-2"),
                                    "LINE ITEMS",
                                    cls="fw-bold small text-slate-500",
                                ),
                                cls="ocr-grid-subheader",
                            ),
                            _render_ag_grid(
                                _parse_html_tables(table_text),
                                extracted_text or "",
                            ),
                            cls="ocr-grid-section",
                        ),
                        _render_document_footer(footer_text),
                        id="structured-view",
                        style="display: flex; flex-direction: column; flex: 1;" if has_tables else "display: none; flex-direction: column; flex: 1;",
                    ),
                    # Raw View
                    Div(
                        Textarea(
                            extracted_text or "Loading extracted text...",
                            name="ocr_text_raw",
                            cls="extracted-text-area",
                            oninput="document.querySelector('textarea[name=\"ocr_text\"]').value = this.value"
                        ),
                        id="raw-view",
                        style="display: flex; flex-direction: column; flex: 1;" if not has_tables else "display: none; flex-direction: column; flex: 1;",
                    ),
                    cls="verification-right",
                    id="verification-right",
                ),
                cls="verification-split",
            ),
            cls="verification-container animate-in",
        ),
        id="batch-view",
    )


def OcrLoadingContainer():
    """Loading container shown before OCR processing starts."""
    return Div(
        Div(
            Div(cls="vibe-batch-spinner"),
            H3("Running OCR...", cls="h4 font-semibold mb-2"),
            P("Extracting text from documents", cls="text-slate-500 mb-5"),
            Div(
                Div(cls="vibe-batch-progress-fill animated", style="width: 30%"),
                cls="vibe-batch-progress-track",
            ),
            # animate-in omitted — same flicker fix as UploadProgressContainer
            cls="vibe-batch-processing-card",
        ),
        id="upload-progress-container",
        hx_get="/batch/ocr/run",
        hx_trigger="every 1s",
        hx_swap="outerHTML",
    )


def UploadProgressContainer(
    job_id, progress=0, status_text="Starting...", completed=False, success=False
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

    # Icon: spinning circle while in-progress; static checkmark on success
    if success:
        icon = I(cls="bi bi-check-circle-fill vibe-batch-success-icon")
        title = "Complete!"
        title_style = "color: #166534;"
        fill_cls = "vibe-batch-progress-fill success"
        progress = 100
    else:
        icon = Div(cls="vibe-batch-spinner")
        title = "Processing documents..."
        title_style = ""
        fill_cls = "vibe-batch-progress-fill animated" if not completed else "vibe-batch-progress-fill"

    return Div(
        Div(
            icon,
            H3(title, cls="h4 font-semibold mb-2", style=title_style),
            P(status_text, cls="text-slate-500 mb-5"),
            Div(
                Div(cls=fill_cls, style=f"width: {progress}%"),
                cls="vibe-batch-progress-track",
            ),
            # animate-in intentionally omitted — it re-fires on every poll swap
            # and causes a visible flicker (Ticket 3.1).
            cls="vibe-batch-processing-card",
        ),
        id="upload-progress-container",
        **poll_attrs,
    )


def FileQueueItem(f):
    """Component for a single file in the queue."""
    icon = get_file_icon(f["filename"])
    is_primary = f["is_primary"]

    badge_cls = "file-badge-primary" if is_primary else "file-badge-supporting"
    badge_text = (
        t("upload.primary_invoice") if is_primary else t("upload.supporting_doc")
    )

    return Div(
        Div(
            Div(I(cls=icon), cls="file-icon"),
            Div(
                Div(f["filename"], cls="fw-medium text-slate-900 small"),
                Div(
                    Span(badge_text, cls=f"file-badge {badge_cls} me-2"),
                    Span("2.4 MB", cls="text-muted small"),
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
                    hx_target="#file-queue-container",
                    hx_swap="outerHTML",
                ),
                cls="d-flex align-items-center",
            ) if not is_primary else None,
            Button(
                I(cls="bi bi-x", style="font-size: 1rem;"),
                cls="file-delete-btn",
                type="button",
                hx_delete=f"/batch/file/{f['id']}/delete",
                hx_target="#file-queue-container",
                hx_swap="outerHTML",
            ),
            cls="d-flex align-items-center",
        ),
        cls="file-item",
        id=f"file-item-{f['id']}",
    )


def FileQueueList():
    """Component rendering the entire queue of uploaded files."""
    files = list(batch_files())
    submit_disabled = len(files) == 0

    if not files:
        return Div(id="file-queue-container")

    return Div(
        Div(
            Div(
                Div(
                    H4("Uploaded Files", cls="h6 font-bold mb-0 text-slate-900"),
                    Span(
                        f"1 invoice + {len(files) - 1} supporting doc(s)"
                        if len(files) > 1
                        else "1 invoice",
                        cls="small text-slate-500",
                    ),
                    cls="file-list-header",
                ),
                Div(*[FileQueueItem(f) for f in files], id="file-queue-list"),
                # Additional context
                Div(
                    Label(
                        t("upload.add_context"), cls="upload-context-label"
                    ),
                    Textarea(
                        id="batch-context-input",
                        name="context",
                        placeholder="Add any specific instructions or context for these documents...",
                        cls="upload-context-textarea",
                        defaultValue="This is additional text plus multiple documents for extra usage",
                    ),
                    Div(
                        Button(
                            t("upload.start_processing"),
                            I(cls="bi bi-arrow-right ms-2"),
                            id="batch-submit-btn",
                            cls="vibe-btn-primary mt-4 ms-auto",
                            style="padding: 1rem 2.5rem; font-size: 1.125rem; width: auto !important;",
                            disabled=submit_disabled,
                            hx_post="/batch/process",
                            hx_target="#batch-view",
                        ),
                        cls="d-flex",
                    ),
                    cls="p-4 bg-slate-50/50 border-top mt-0",
                ),
                cls="file-list-card animate-in",
            ),
            cls="mt-4",
        ),
        id="file-queue-container",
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
                "Select Files",
                cls="vibe-btn-primary px-6 py-3",
                style="cursor: pointer;",
                onclick="event.stopPropagation(); document.getElementById('file-input').click()",
            ),
            cls="w-100 p-10 text-center",
        ),
        cls="upload-zone w-100 mb-0",
        style="cursor: pointer;",
        ondrop="event.preventDefault(); const files = event.dataTransfer.files; const input = document.getElementById('file-input'); input.files = files; input.dispatchEvent(new Event('change'));",
        ondragover="event.preventDefault(); this.classList.add('dragover');",
        ondragleave="event.preventDefault(); this.classList.remove('dragover');",
        onclick="event.stopPropagation(); document.getElementById('file-input').click()",
        hx_post="/batch/upload",
        hx_encoding="multipart/form-data",
        hx_target="#file-queue-container",
        hx_swap="outerHTML",
    )


def render_batch_page():
    return Div(
        WorkflowHeader("upload"),
        Div(Div(UploadZone(), id="upload-section"), FileQueueList(), id="batch-view"),
        cls="batch-container animate-in",
    )
