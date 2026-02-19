"""
Batch callbacks — export CSV/XML, audit trail.
"""

import logging

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.batch.export import generate_csv, generate_excel
from customs_assistant.app.pages.batch._state import batch_processor, logger
from customs_assistant.app._state import assistant


@app.callback(
    Output("download-excel", "data"),
    Input("btn-export-excel", "n_clicks"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def export_results_excel(n_clicks, job_id):
    """Export results to Excel."""
    if not job_id: return no_update
    job = batch_processor.get_job(job_id)
    if not job: return no_update
    excel_bytes = generate_excel(job.items)
    return dcc.send_bytes(excel_bytes, f"batch_export_{job_id}.xlsx")


@app.callback(
    Output("download-xml", "data"),
    Input("btn-export-xml", "n_clicks"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def export_results_xml(n_clicks, job_id):
    """Export results to XML."""
    if not job_id: return no_update
    job = batch_processor.get_job(job_id)
    if not job: return no_update
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<CustomsDeclaration>']
    for item in job.items:
        lines.extend(['  <Item>', f'    <LineNumber>{item.line_number}</LineNumber>', f'    <Description>{item.description or ""}</Description>', f'    <TaricCode>{item.taric_code or ""}</TaricCode>', f'    <Confidence>{item.classification_confidence.value if item.classification_confidence else ""}</Confidence>', f'    <Origin>{item.origin_country or ""}</Origin>', f'    <CustomsValue>{item.customs_value or ""}</CustomsValue>', f'    <DutyRate>{item.duty_rate or ""}</DutyRate>', '  </Item>'])
    lines.append('</CustomsDeclaration>')
    return dcc.send_string('\n'.join(lines), f"batch_export_{job_id}.xml")


@app.callback(
    Output("download-audit", "data"),
    Input("export-audit-btn", "n_clicks"),
    State("session-id", "data"),
    prevent_initial_call=True
)
def export_audit_trail_callback(n_clicks, session_id):
    """Export audit trail for the current chat session."""
    if not n_clicks or not session_id:
        return no_update
    
    session = assistant.get_session(session_id)
    if not session or not session.classification:
        return no_update
    
    # Construct legal context for the exporter
    from customs_assistant.core.models import LegalContext
    legal_context = LegalContext(
        bti_decisions=session.classification.bti_references,
        ecj_rulings=session.ecj_rulings,
        gir_rules_applied=session.classification.legal_notes_used,
        audit_summary=session.classification.reasoning
    )
    
    from customs_assistant.export.audit_trail import AuditTrailExporter
    md_content = AuditTrailExporter.to_markdown(
        classification=session.classification,
        legal_context=legal_context
    )
    
    filename = f"audit_trail_{session.classification.taric_code}_{session_id[:8]}.md"
    return dcc.send_string(md_content, filename)


@app.callback(
    Output("export-validation-modal", "is_open"),
    Output("export-checklist-content", "children"),
    Output("download-csv", "data", allow_duplicate=True),
    Input("btn-export-csv", "n_clicks"),
    State("batch-review-table", "rowData"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def show_export_validation(n_clicks, row_data, job_id):
    """Check for issues before export."""
    if not n_clicks or not row_data or not job_id: return False, no_update, no_update
    low = sum(1 for r in row_data if r.get("classification_confidence") == "low")
    unk = sum(1 for r in row_data if r.get("origin_country") in [None, "", "UNKNOWN"])
    if low == 0 and unk == 0:
        job = batch_processor.get_job(job_id)
        if not job:
            # Handle missing job (e.g. session expired)
            return True, html.Div([html.Span("⚠️ ", className="me-2"), "Export failed: Job data not found. Please re-upload."], className="text-danger"), no_update
        return (False, no_update, dcc.send_string(generate_csv(job.items), f"export_{job_id}.csv"))

    checklist = html.Div([html.Div([html.Span("✅ "), f"{len(row_data) - low} items ready"], className="mb-2"), html.Div([html.Span("⚠️ "), f"{low} LOW confidence"], className="mb-2 text-warning") if low > 0 else None, html.Div([html.Span("🚫 "), f"{unk} UNKNOWN origin"], className="mb-2 text-danger") if unk > 0 else None])
    return True, checklist, no_update


@app.callback(
    Output("download-csv", "data", allow_duplicate=True),
    Output("export-validation-modal", "is_open", allow_duplicate=True),
    Input("btn-export-all-flagged", "n_clicks"),
    Input("btn-export-filtered", "n_clicks"),
    Input("btn-export-cancel", "n_clicks"),
    State("batch-job-id", "data"),
    State("export-confirm-reviewed", "value"),
    prevent_initial_call=True,
)
def handle_export_decision(ex_all, ex_filt, cancel, job_id, confirmed):
    """Handle decision."""
    tid = ctx.triggered_id
    if tid == "btn-export-cancel": return no_update, False
    if not job_id: return no_update, False
    job = batch_processor.get_job(job_id)
    if not job: 
        # Ideally we would show an error, but this callback only outputs download data and modal state.
        # Closing the modal is the safest fallback to avoid stuck state.
        return no_update, False
    items = job.items if tid == "btn-export-all-flagged" else [i for i in job.items if i.classification_confidence and i.classification_confidence.value in ["high", "medium"]]
    csv = generate_csv(items)
    return dcc.send_string(csv, f"export_{job_id}.csv"), False
