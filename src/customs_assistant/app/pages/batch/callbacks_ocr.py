"""
Batch callbacks — OCR verification flow.
"""

import asyncio
import base64
import logging

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.valuation.ingestion import DocumentIngestion
from customs_assistant.valuation.reconciliation import classify_document, classify_pages, _recheck_invoice, DocumentType
from customs_assistant.app.pages.batch._state import batch_processor, logger
from customs_assistant.app.utils.markdown_converter import convert_html_tables_to_markdown


async def _run_ocr_for_file(file_data: dict, max_retries: int = 3) -> dict:
    """Run OCR with retry for transient API errors.

    For multi-page documents (e.g. a PDF with 4 pages), classifies each page
    individually to detect mixed-content documents (e.g. commercial invoice +
    transport invoice in a single file).  Only the commercial-invoice pages are
    sent to the invoice extraction pipeline; transport-invoice pages are routed
    to the transport extraction pipeline.
    """
    import tempfile, os
    fn, cont = file_data["filename"], file_data["content"]
    _, cont_str = cont.split(',')
    decoded = base64.b64decode(cont_str)
    ext = fn.split('.')[-1].lower() if '.' in fn else "unk"
    res = {"filename": fn, "text": "", "doc_data": cont_str, "file_type": ext,
           "issues": [], "pages": 0, "status": "success", "doc_class": "invoice",
           "transport_data": None, "cmr_data": None, "insurance_data": None,
           "origin_cert_data": None, "supporting_docs": []}

    last_exception = None
    for attempt in range(max_retries):
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=f".{ext}") as tmp:
                tmp.write(decoded); tp = tmp.name
            try:
                ingestion = DocumentIngestion()
                logger.debug(f"OCR starting for {fn} (type={ext}, size={len(decoded)} bytes)")
                full_txt, pg, per_page = await ingestion.ocr_document(tp)
                logger.debug(f"OCR raw output for {fn}: {len(full_txt)} chars, {pg} pages")

                # Convert HTML tables in each page's markdown
                per_page = [convert_html_tables_to_markdown(p) for p in per_page]
                full_txt = convert_html_tables_to_markdown(full_txt)

                # --- Page-level classification ---
                if len(per_page) > 1:
                    groups = await classify_pages(per_page)
                else:
                    # Single page — classify the whole thing (no need for per-page overhead)
                    doc_type = await asyncio.to_thread(classify_document, full_txt)
                    groups = [(doc_type, [0], full_txt)]
                    logger.debug(f"Document classified as {doc_type.value} for {fn}")

                # Separate page groups by type
                invoice_parts = []
                transport_parts = []
                packing_parts = []
                cmr_parts = []
                bol_parts = []
                awb_parts = []
                origin_cert_parts = []
                cert_origin_parts = []
                phyto_parts = []
                insurance_parts = []
                other_parts = []
                all_issues = []

                for doc_type, page_indices, group_md in groups:
                    page_desc = f"pages {[i+1 for i in page_indices]}"
                    logger.debug(f"{fn} {page_desc}: classified as {doc_type.value}")

                    if doc_type == DocumentType.INVOICE:
                        invoice_parts.append(group_md)

                    elif doc_type == DocumentType.TRANSPORT_INVOICE:
                        transport_extracted = await ingestion.extract_transport_data(group_md)
                        t_iss, _ = ingestion.validate_transport_extraction(
                            transport_extracted, group_md
                        )
                        logger.debug(
                            f"Transport extraction for {fn} {page_desc}: "
                            f"{str(transport_extracted)[:300]}"
                        )
                        transport_parts.append(transport_extracted)
                        if t_iss:
                            all_issues.extend(t_iss)

                    elif doc_type == DocumentType.CMR:
                        cmr_extracted = await ingestion.extract_cmr_data(group_md)
                        logger.debug(f"CMR extraction for {fn} {page_desc}: {str(cmr_extracted)[:300]}")
                        cmr_parts.append(cmr_extracted)

                    elif doc_type == DocumentType.BILL_OF_LADING:
                        bol_extracted = await ingestion.extract_bill_of_lading_data(group_md)
                        logger.debug(f"B/L extraction for {fn} {page_desc}: {str(bol_extracted)[:300]}")
                        bol_parts.append(bol_extracted)

                    elif doc_type == DocumentType.AIR_WAYBILL:
                        awb_extracted = await ingestion.extract_air_waybill_data(group_md)
                        logger.debug(f"AWB extraction for {fn} {page_desc}: {str(awb_extracted)[:300]}")
                        awb_parts.append(awb_extracted)

                    elif doc_type == DocumentType.ORIGIN_CERTIFICATE:
                        origin_extracted = await ingestion.extract_origin_certificate_data(group_md)
                        logger.debug(f"Origin cert extraction for {fn} {page_desc}: {str(origin_extracted)[:300]}")
                        origin_cert_parts.append(origin_extracted)

                    elif doc_type == DocumentType.CERTIFICATE_OF_ORIGIN:
                        co_extracted = await ingestion.extract_certificate_of_origin_data(group_md)
                        logger.debug(f"Cert of Origin extraction for {fn} {page_desc}: {str(co_extracted)[:300]}")
                        cert_origin_parts.append(co_extracted)

                    elif doc_type == DocumentType.PHYTOSANITARY:
                        phyto_extracted = await ingestion.extract_phytosanitary_data(group_md)
                        logger.debug(f"Phyto cert extraction for {fn} {page_desc}: {str(phyto_extracted)[:300]}")
                        phyto_parts.append(phyto_extracted)

                    elif doc_type == DocumentType.INSURANCE_CERTIFICATE:
                        insurance_extracted = await ingestion.extract_insurance_data(group_md)
                        logger.debug(f"Insurance extraction for {fn} {page_desc}: {str(insurance_extracted)[:300]}")
                        insurance_parts.append(insurance_extracted)

                    elif doc_type == DocumentType.PACKING_LIST:
                        packing_parts.append(group_md)

                    elif doc_type in (DocumentType.OTHER, DocumentType.UNKNOWN):
                        other_extracted = await ingestion.extract_document_by_type(
                            doc_type.value, group_md
                        )
                        logger.debug(f"Other/unknown doc for {fn} {page_desc}: {str(other_extracted)[:300]}")
                        other_parts.append(other_extracted)
                        all_issues.append(
                            f"UNRECOGNIZED_DOC: {page_desc} classified as {doc_type.value} — "
                            f"review manually"
                        )

                # --- Extract and validate the commercial invoice pages ---
                if invoice_parts:
                    invoice_md = "\n\n".join(invoice_parts)
                    extracted = await ingestion.extract_invoice_data(invoice_md)
                    logger.debug(f"OCR extracted data for {fn}: {str(extracted)[:300]}")

                    inv_iss, _ = ingestion.validate_extraction(extracted, invoice_md)

                    # Suppress warnings when supporting docs provide the data
                    if transport_parts:
                        inv_iss = [i for i in inv_iss if not i.startswith("MISSING_FREIGHT")]
                    if insurance_parts:
                        inv_iss = [i for i in inv_iss if not i.startswith("MISSING_INSURANCE")]
                    all_issues.extend(inv_iss)
                    logger.debug(f"OCR validation for {fn}: issues={all_issues}")

                # --- Cross-validate CMR EU entry point vs transport invoice ---
                if cmr_parts and transport_parts:
                    cmr_eu = cmr_parts[0].get("eu_entry_point", "")
                    transport_eu = transport_parts[0].get("euEntryPoint", "")
                    if cmr_eu and transport_eu and cmr_eu.lower() != transport_eu.lower():
                        all_issues.append(
                            f"EU_ENTRY_MISMATCH: CMR says '{cmr_eu}' but "
                            f"transport invoice says '{transport_eu}' — verify"
                        )
                        logger.warning(f"EU entry point mismatch for {fn}: CMR={cmr_eu}, transport={transport_eu}")

                # Determine primary doc_class for downstream routing
                if invoice_parts:
                    primary_class = "invoice"
                elif transport_parts:
                    primary_class = "transport_invoice"
                elif packing_parts:
                    primary_class = "packing_list"
                else:
                    primary_class = "unknown"

                # Collect supporting docs for downstream use
                supporting_docs = []
                for parts, dtype in [
                    (cmr_parts, "cmr"), (bol_parts, "bill_of_lading"),
                    (awb_parts, "air_waybill"), (origin_cert_parts, "origin_certificate"),
                    (cert_origin_parts, "certificate_of_origin"),
                    (phyto_parts, "phytosanitary"), (other_parts, "other"),
                ]:
                    for p in parts:
                        supporting_docs.append({"type": dtype, "data": p})

                invoice_text = "\n\n".join(invoice_parts) if invoice_parts else ""
                res.update({
                    "text": full_txt,
                    "invoice_text": invoice_text,
                    "pages": pg,
                    "issues": all_issues,
                    "status": "warning" if all_issues else "success",
                    "doc_class": primary_class,
                    "transport_data": transport_parts[0] if transport_parts else None,
                    "cmr_data": cmr_parts[0] if cmr_parts else None,
                    "insurance_data": insurance_parts[0] if insurance_parts else None,
                    "origin_cert_data": (origin_cert_parts[0] if origin_cert_parts
                                         else cert_origin_parts[0] if cert_origin_parts
                                         else None),
                    "supporting_docs": supporting_docs,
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
            await asyncio.sleep(delay)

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
async def execute_ocr_process(n_intervals, back_clicks, queued_files):
    """Run OCR and show results.  Document preview is handled by the
    clientside callback listening to ocr-document-data / ocr-file-type."""
    tid = ctx.triggered_id
    if tid == "btn-ocr-back":
         # Clear data
         return ([], 0, [], "tab-0", "0/0", "", "", "", None, "", "", html.Div(),
                 {"display": "none"}, {"display": "none"}, True)

    if not queued_files:
        return (no_update,) * 15

    ocr_ext = ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')
    needing_ocr = [f for f in queued_files if f["filename"].split('.')[-1].lower() in ocr_ext]

    if not needing_ocr:
        return (no_update,) * 15

    # Track which files are primary for validation filtering
    primary_filenames = {f["filename"] for f in queued_files if f.get("is_primary")}

    # Process files in parallel
    results = await asyncio.gather(*[_run_ocr_for_file(f) for f in needing_ocr])

    for i, r in enumerate(results):
        fn = needing_ocr[i]["filename"]
        # Only show validation warnings (MISSING_CURRENCY, MISSING_INCOTERM etc.) for primary docs
        # Supporting docs won't have these fields and that's expected
        if fn not in primary_filenames:
            r["issues"] = [issue for issue in r.get("issues", []) if not issue.startswith("MISSING_")]

    # --- Batch-level recheck: if multiple files classified as "invoice",
    # run second-pass verification on each to catch freight invoices ---
    invoice_indices = [i for i, r in enumerate(results) if r.get("doc_class") == "invoice"]
    if len(invoice_indices) > 1:
        logger.info(f"Batch recheck: {len(invoice_indices)} files classified as invoice — running second pass")
        for idx in invoice_indices:
            r = results[idx]
            # Use invoice-only text (excludes transport/CMR pages from multi-page PDFs)
            recheck_text = r.get("invoice_text") or r["text"]
            rechecked = await asyncio.to_thread(_recheck_invoice, recheck_text)
            if rechecked != DocumentType.INVOICE:
                old_class = r["doc_class"]
                r["doc_class"] = rechecked.value
                logger.info(f"Batch recheck: {r['filename']} reclassified {old_class} → {rechecked.value}")
                if rechecked == DocumentType.TRANSPORT_INVOICE:
                    # Extract transport data from the reclassified document
                    ingestion = DocumentIngestion()
                    transport_extracted = await ingestion.extract_transport_data(recheck_text)
                    t_iss, _ = ingestion.validate_transport_extraction(transport_extracted, recheck_text)
                    r["transport_data"] = transport_extracted
                    r["issues"] = [iss for iss in r.get("issues", []) if not iss.startswith("MISSING_FREIGHT")]
                    r["issues"].extend(t_iss)
                    logger.debug(f"Batch recheck: extracted transport data for {r['filename']}")
                elif rechecked == DocumentType.OTHER:
                    # DISCARD — remove from goods pipeline context
                    r["text"] = ""           # Clear text so it can't leak into item extraction
                    r["invoice_text"] = ""   # Clear invoice text
                    r["issues"] = [f"DISCARDED: {r['filename']} identified as EU-internal/irrelevant document"]
                    logger.info(f"Batch recheck: {r['filename']} discarded (EU-internal document)")

    from customs_assistant.app.components.ocr_verification import create_validation_warning
    tabs = [dbc.Tab(label=r["filename"][:20], tab_id=f"tab-{i}") for i, r in enumerate(results)]
    r0 = results[0]; ext0 = r0["file_type"]; cont0 = r0["doc_data"]

    return (
        results, 0, tabs, "tab-0", f"1/{len(results)}", r0["filename"],
        r0["text"], r0["text"], cont0, ext0, f"{len(r0['text'])} chars",
        create_validation_warning(r0["issues"]) if r0["issues"] else html.Div(),
        {"display": "block"}, {"display": "none"}, True
    )


@app.callback(
    Output("ocr-current-file-idx", "data", allow_duplicate=True),
    Output("ocr-file-counter", "children", allow_duplicate=True),
    Output("ocr-verify-filename", "children", allow_duplicate=True),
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
    """Switch file tab.  Document preview is handled by the clientside
    callback listening to ocr-document-data / ocr-file-type."""
    if not active_tab or not all_results: return (no_update,) * 10
    idx = int(active_tab.replace("tab-", ""))
    if current_idx is not None: all_results[current_idx]["text"] = current_text
    r = all_results[idx]; ext = r["file_type"]; cont = r["doc_data"]
    from customs_assistant.app.components.ocr_verification import create_validation_warning
    return (idx, f"{idx + 1}/{len(all_results)}", r["filename"], r["text"], r["text"], cont, ext, f"{len(r['text'])} chars", create_validation_warning(r["issues"]) if r["issues"] else html.Div(), all_results)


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

    # Build two context strings:
    # 1. context_for_items: goods-only (excludes transport/other) → item extraction
    # 2. context_full: all docs → extract_supporting_context (needs transport text for freight split)
    user_notes = f"\n=== User Notes ===\n{ctx_text}" if ctx_text else ""
    goods_docs = [r for r in res if r.get("doc_class") not in ("transport_invoice", "other")]
    context_for_items = "=== Verified Docs ===\n" + "\n".join(
        [f"--- {r['filename']} ---\n{r['text']}" for r in (goods_docs or res)]
    ) + user_notes
    context_full = "=== Verified Docs ===\n" + "\n".join(
        [f"--- {r['filename']} ---\n{r['text']}" for r in res]
    ) + user_notes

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
        "context": context_for_items,
        "context_full": context_full,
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
        supporting_docs_context=pending_invoice.get("context_full"),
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


# ---------------------------------------------------------------------------
# Clientside callback: render PDF / image preview using Blob URLs.
# This avoids the ~2 MB data-URL size limit that breaks large multi-page PDFs.
# ---------------------------------------------------------------------------
app.clientside_callback(
    """
    function(docData, fileType) {
        var placeholder = document.getElementById('ocr-placeholder');
        var iframe      = document.getElementById('ocr-pdf-iframe');
        var img         = document.getElementById('ocr-img-viewer');

        if (!docData || !fileType) {
            // No data yet — show placeholder
            if (placeholder) placeholder.style.display = '';
            if (iframe) iframe.style.display = 'none';
            if (img) img.style.display = 'none';
            return window.dash_clientside.no_update;
        }

        if (fileType === 'pdf') {
            // Decode base64 → Blob → Blob URL (no size limit)
            var binary = atob(docData);
            var bytes  = new Uint8Array(binary.length);
            for (var i = 0; i < binary.length; i++) {
                bytes[i] = binary.charCodeAt(i);
            }
            var blob = new Blob([bytes], {type: 'application/pdf'});

            // Revoke previous Blob URL to prevent memory leaks
            if (iframe && iframe.src && iframe.src.startsWith('blob:')) {
                URL.revokeObjectURL(iframe.src);
            }

            var blobUrl = URL.createObjectURL(blob);
            if (iframe) {
                iframe.src = blobUrl;
                iframe.style.display = '';
            }
            if (img) img.style.display = 'none';
            if (placeholder) placeholder.style.display = 'none';
        } else {
            // Image types — data URL is fine for images (small)
            var mimeType = 'image/' + fileType;
            if (img) {
                img.src = 'data:' + mimeType + ';base64,' + docData;
                img.style.display = '';
            }
            if (iframe) iframe.style.display = 'none';
            if (placeholder) placeholder.style.display = 'none';
        }
        return window.dash_clientside.no_update;
    }
    """,
    Output("ocr-preview-dummy", "data"),  # dummy output (clientside must have one)
    Input("ocr-document-data", "data"),
    Input("ocr-file-type", "data"),
    prevent_initial_call=True,
)
