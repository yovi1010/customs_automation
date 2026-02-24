"""
Batch callbacks — OCR verification flow.
"""

import base64
import logging

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.valuation.ingestion import DocumentIngestion
from customs_assistant.valuation.reconciliation import classify_document, DocumentType
from customs_assistant.app.pages.batch._state import batch_processor, logger
from customs_assistant.app.utils.markdown_converter import convert_html_tables_to_markdown


def _run_ocr_for_file(file_data: dict, max_retries: int = 3) -> dict:
    """Run OCR with retry for transient API errors."""
    import tempfile, os, time
    fn, cont = file_data["filename"], file_data["content"]
    _, cont_str = cont.split(',')
    decoded = base64.b64decode(cont_str)
    ext = fn.split('.')[-1].lower() if '.' in fn else "unk"
    res = {"filename": fn, "text": "", "doc_data": cont_str, "file_type": ext,
           "issues": [], "pages": 0, "status": "success", "doc_class": "invoice",
           "transport_data": None}

    last_exception = None
    for attempt in range(max_retries):
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=f".{ext}") as tmp:
                tmp.write(decoded); tp = tmp.name
            try:
                ingestion = DocumentIngestion()
                logger.debug(f"OCR starting for {fn} (type={ext}, size={len(decoded)} bytes)")
                txt, pg = ingestion.ocr_document(tp)
                logger.debug(f"OCR raw output for {fn}: {len(txt)} chars, {pg} pages")
                txt = convert_html_tables_to_markdown(txt)

                # Classify document to route extraction appropriately
                doc_type = classify_document(txt)
                logger.debug(f"Document classified as {doc_type.value} for {fn}")

                if doc_type == DocumentType.TRANSPORT_INVOICE:
                    transport_extracted = ingestion.extract_transport_data(txt)
                    iss = ingestion.validate_transport_extraction(transport_extracted)
                    logger.debug(f"Transport extraction for {fn}: {str(transport_extracted)[:300]}")
                    res.update({
                        "text": txt, "pages": pg, "issues": iss or [],
                        "status": "warning" if iss else "success",
                        "doc_class": "transport_invoice",
                        "transport_data": transport_extracted,
                    })
                else:
                    extracted = ingestion.extract_invoice_data(txt)
                    logger.debug(f"OCR extracted data for {fn}: {str(extracted)[:300]}")
                    iss, _ = ingestion.validate_extraction(extracted, txt)
                    logger.debug(f"OCR validation for {fn}: issues={iss}")
                    res.update({
                        "text": txt, "pages": pg, "issues": iss or [],
                        "status": "warning" if iss else "success",
                        "doc_class": doc_type.value,
                    })
                return res  # Success — return immediately
            finally:
                os.unlink(tp)
        except Exception as e:
            last_exception = e
            error_str = str(e).lower()
            is_transient = any(x in error_str for x in [
                '500', '503', '502', '429', 'rate limit', 'timeout',
                'connection', 'internal_server_error', 'service unavailable',
                'temporarily', 'overloaded', 'capacity'
            ])
            if not is_transient or attempt == max_retries - 1:
                logger.error(f"OCR failed for {fn} (attempt {attempt + 1}/{max_retries}): {e}")
                res.update({"text": f"Error: {e}", "issues": [f"OCR_FAILED: {e}"], "status": "error"})
                return res
            delay = 2 ** attempt
            logger.warning(f"OCR transient error for {fn} (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {delay}s...")
            time.sleep(delay)

    # Should not reach here, but safety net
    res.update({"text": f"Error: {last_exception}", "issues": [f"OCR_FAILED: {last_exception}"], "status": "error"})
    return res


@app.callback(
    Output("upload-section", "style"),
    Output("ocr-loading-container", "style"),
    Output("ocr-process-interval", "disabled"),
    Output("ocr-process-interval", "n_intervals"),
    Output("ocr-verification-panel", "style"),
    Input("batch-submit-btn", "n_clicks"),
    Input("btn-ocr-back", "n_clicks"),
    State("queued-files-store", "data"),
    prevent_initial_call=True,
)
def initiate_ocr_process(submit_clicks, back_clicks, queued_files):
    """Start OCR flow: show loading, hide upload."""
    tid = ctx.triggered_id

    if tid == "btn-ocr-back":
        # Show upload, hide loading, disable interval, hide verification
        return {"display": "block"}, {"display": "none"}, True, 0, {"display": "none"}

    if tid == "batch-submit-btn" and submit_clicks:
        if not queued_files:
            return no_update, no_update, no_update, no_update, no_update

        ocr_ext = ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')
        needing_ocr = [f for f in queued_files if f["filename"].split('.')[-1].lower() in ocr_ext]

        if not needing_ocr:
            return no_update, no_update, no_update, no_update, no_update

        # Hide upload, SHOW loading, ENABLE interval (trigger OCR), hide verification
        return {"display": "none"}, {"display": "block"}, False, 0, {"display": "none"}

    return no_update, no_update, no_update, no_update, no_update


@app.callback(
    Output("ocr-all-results", "data"),
    Output("ocr-current-file-idx", "data"),
    Output("ocr-file-tabs", "children"),
    Output("ocr-file-tabs", "active_tab"),
    Output("ocr-file-counter", "children"),
    Output("ocr-verify-filename", "children"),
    Output("ocr-document-viewer", "children"),
    Output("ocr-text-editor", "value"),
    Output("ocr-raw-text", "data"),
    Output("ocr-document-data", "data"),
    Output("ocr-file-type", "data"),
    Output("ocr-char-count", "children"),
    Output("ocr-validation-warnings", "children"),
    Output("ocr-verification-panel", "style", allow_duplicate=True),
    Output("ocr-loading-container", "style", allow_duplicate=True),
    Output("ocr-process-interval", "disabled", allow_duplicate=True),
    Input("ocr-process-interval", "n_intervals"),
    Input("btn-ocr-back", "n_clicks"),
    State("queued-files-store", "data"),
    prevent_initial_call=True,
)
def execute_ocr_process(n_intervals, back_clicks, queued_files):
    """Run OCR and show results."""
    tid = ctx.triggered_id
    if tid == "btn-ocr-back":
         # Clear data
         return ([], 0, [], "tab-0", "0/0", "", no_update, "", "", None, "", "", html.Div(),
                 {"display": "none"}, {"display": "none"}, True)

    if not queued_files:
        return (no_update,) * 16

    ocr_ext = ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')
    needing_ocr = [f for f in queued_files if f["filename"].split('.')[-1].lower() in ocr_ext]

    if not needing_ocr:
        return (no_update,) * 16

    # Track which files are primary for validation filtering
    primary_filenames = {f["filename"] for f in queued_files if f.get("is_primary")}
    results = []
    for f in needing_ocr:
        r = _run_ocr_for_file(f)
        # Only show validation warnings (MISSING_CURRENCY, MISSING_INCOTERM etc.) for primary docs
        # Supporting docs won't have these fields and that's expected
        if f["filename"] not in primary_filenames:
            r["issues"] = [i for i in r.get("issues", []) if not i.startswith("MISSING_")]
        results.append(r)

    from customs_assistant.app.components.ocr_verification import create_validation_warning
    tabs = [dbc.Tab(label=r["filename"][:20], tab_id=f"tab-{i}") for i, r in enumerate(results)]
    r0 = results[0]; ext0 = r0["file_type"]; cont0 = r0["doc_data"]
    doc_prev = html.Iframe(src=f"data:application/pdf;base64,{cont0}", style={"width": "100%", "height": "100%"}) if ext0 == 'pdf' else html.Img(src=f"data:image/{ext0};base64,{cont0}", style={"maxWidth": "100%"})

    return (
        results, 0, tabs, "tab-0", f"1/{len(results)}", r0["filename"], doc_prev, r0["text"], r0["text"], cont0, ext0, f"{len(r0['text'])} chars",
        create_validation_warning(r0["issues"]) if r0["issues"] else html.Div(),
        {"display": "block"}, {"display": "none"}, True
    )


@app.callback(
    Output("ocr-current-file-idx", "data", allow_duplicate=True),
    Output("ocr-file-counter", "children", allow_duplicate=True),
    Output("ocr-verify-filename", "children", allow_duplicate=True),
    Output("ocr-document-viewer", "children", allow_duplicate=True),
    Output("ocr-text-editor", "value", allow_duplicate=True),
    Output("ocr-raw-text", "data", allow_duplicate=True),
    Output("ocr-document-data", "data", allow_duplicate=True),
    Output("ocr-file-type", "data", allow_duplicate=True),
    Output("ocr-char-count", "children", allow_duplicate=True),
    Output("ocr-validation-warnings", "children", allow_duplicate=True),
    Output("ocr-all-results", "data", allow_duplicate=True),
    Input("ocr-file-tabs", "active_tab"),
    State("ocr-all-results", "data"),
    State("ocr-text-editor", "value"),
    State("ocr-current-file-idx", "data"),
    prevent_initial_call=True,
)
def handle_tab_switch(active_tab, all_results, current_text, current_idx):
    """Switch file tab."""
    if not active_tab or not all_results: return (no_update,) * 11
    idx = int(active_tab.replace("tab-", ""))
    if current_idx is not None: all_results[current_idx]["text"] = current_text
    r = all_results[idx]; ext = r["file_type"]; cont = r["doc_data"]
    doc_prev = html.Iframe(src=f"data:application/pdf;base64,{cont}", style={"width": "100%", "height": "100%"}) if ext == 'pdf' else html.Img(src=f"data:image/{ext};base64,{cont}", style={"maxWidth": "100%"})
    from customs_assistant.app.components.ocr_verification import create_validation_warning
    return (idx, f"{idx + 1}/{len(all_results)}", r["filename"], doc_prev, r["text"], r["text"], cont, ext, f"{len(r['text'])} chars", create_validation_warning(r["issues"]) if r["issues"] else html.Div(), all_results)


@app.callback(
    Output("ocr-verification-panel", "style", allow_duplicate=True),
    Output("ocr-verification-pending", "data", allow_duplicate=True),
    Output("ocr-pending-invoice-store", "data"),
    Output("origin-show-modal-trigger", "data", allow_duplicate=True),
    Output("upload-progress-container", "style", allow_duplicate=True),
    Output("batch-status-text", "children", allow_duplicate=True),
    Input("btn-ocr-confirm", "n_clicks"),
    State("ocr-text-editor", "value"),
    State("ocr-all-results", "data"),
    State("ocr-current-file-idx", "data"),
    State("queued-files-store", "data"),
    State("batch-context-input", "value"),
    prevent_initial_call=True,
)
def handle_ocr_confirm(cfm, txt, res, idx, qf, ctx_text):
    """Confirm OCR text, stash invoice data, and open origin modal."""
    if not cfm or not res:
        return no_update, no_update, no_update, no_update, no_update, no_update
    if idx is not None:
        res[idx]["text"] = txt

    # Build context from verified OCR text
    context = "=== Verified Docs ===\n" + "\n".join(
        [f"--- {r['filename']} ---\n{r['text']}" for r in res]
    ) + (f"\n=== User Notes ===\n{ctx_text}" if ctx_text else "")

    r0 = res[0]
    # Collect transport data from any document classified as a transport invoice
    transport_data = None
    for r in res:
        if r.get("doc_class") == "transport_invoice" and r.get("transport_data"):
            transport_data = r["transport_data"]
            break

    # Stash everything needed to create the invoice later (after origin config)
    pending = {
        "filename": r0["filename"],
        "file_type": r0["file_type"],
        "doc_data": r0["doc_data"],
        "context": context,
        "num_docs": len(res),
        "transport_data": transport_data,
    }

    # Hide OCR panel, mark OCR as pending, open origin modal
    return (
        {"display": "none"},   # hide OCR panel
        True,                  # mark OCR pending (so non-OCR processing skips)
        pending,               # stash invoice data
        cfm,                   # trigger origin modal (truthy + changes each click)
        {"display": "block"},  # show progress container
        "Preparing classification..."
    )


@app.callback(
    Output("batch-job-id", "data", allow_duplicate=True),
    Output("batch-poll-interval", "disabled", allow_duplicate=True),
    Output("upload-progress-container", "style", allow_duplicate=True),
    Output("batch-status-text", "children", allow_duplicate=True),
    Output("batch-progress", "value", allow_duplicate=True),
    Output("batch-progress", "label", allow_duplicate=True),
    Output("upload-filename", "children", allow_duplicate=True),
    Output("review-section", "style", allow_duplicate=True),
    Output("ocr-verification-pending", "data", allow_duplicate=True),
    Input("origin-skip-btn", "n_clicks"),
    Input("origin-apply-btn", "n_clicks"),
    State("origin-target-market", "value"),
    State("origin-target-market-custom", "value"),
    State("origin-trade-agreement", "value"),
    State("origin-manufacturing-location", "value"),
    State("ocr-pending-invoice-store", "data"),
    State("ocr-verification-pending", "data"),
    State("lang-store", "data"),
    prevent_initial_call=True,
)
def handle_ocr_process_after_origin(skip_clicks, apply_clicks,
                                    target_market, target_market_custom,
                                    trade_agreement, manufacturing_location,
                                    pending_invoice, ocr_pending, language):
    """After origin config is saved, process the OCR-verified invoice."""
    if not pending_invoice or not ocr_pending:
        return (no_update,) * 9

    # Build origin config inline (same pattern as non-OCR path)
    triggered = ctx.triggered_id
    if triggered == "origin-skip-btn":
        origin_config = {"check_origin": False}
    else:
        resolved_market = target_market_custom if target_market == "Other" else target_market
        origin_config = {
            "check_origin": True,
            "target_market": resolved_market or "EU",
            "trade_agreement": trade_agreement,
            "manufacturing_location": manufacturing_location or None,
        }

    decoded = base64.b64decode(pending_invoice["doc_data"])
    invoice = UploadedInvoice(
        filename=pending_invoice["filename"],
        file_type=pending_invoice["file_type"],
        raw_content=decoded,
        additional_context=pending_invoice.get("context"),
        ocr_verified=True,
        transport_data=pending_invoice.get("transport_data"),
    )
    jid = batch_processor.submit_job(
        invoice,
        origin_config=origin_config,
        language=language or "bg"
    )
    num_docs = pending_invoice.get("num_docs", 1)
    return (
        jid, False, {"display": "block"},
        f"Processing {num_docs} docs", 0, "0%",
        f"{num_docs} docs",
        {"display": "none"},
        False,  # clear OCR pending flag
    )


@app.callback(Output("ocr-char-count", "children", allow_duplicate=True), Input("ocr-text-editor", "value"), prevent_initial_call=True)
def update_ocr_char_count(t): return f"{len(t or '')} chars"


@app.callback(Output("ocr-document-col", "style"), Output("ocr-text-col", "style"), Output("ocr-document-col", "md"), Output("ocr-text-col", "md"), Input("ocr-view-mode", "value"), prevent_initial_call=True)
def toggle_ocr_view_mode(m):
    if m == "document": return {}, {"display": "none"}, 12, 0
    if m == "text": return {"display": "none"}, {}, 0, 12
    return {}, {}, 6, 6
