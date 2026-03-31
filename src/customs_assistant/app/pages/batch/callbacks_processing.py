"""
Batch callbacks — submit job & poll status.
"""

import base64
import logging

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.app.i18n import t
from customs_assistant.app.pages.batch._state import batch_processor, logger
from customs_assistant.app.pages.batch.callbacks_upload import _extract_text_from_supporting_doc


def _build_origin_config(triggered_id, target_market, target_market_custom,
                         trade_agreement, manufacturing_location):
    """Build origin config dict from modal field values.

    Computed inline so we don't depend on the Store being updated first
    (Dash fires parallel callbacks with the *pre-update* State snapshot).
    """
    if triggered_id == "origin-skip-btn":
        return {"check_origin": False}
    # "origin-apply-btn"
    resolved_market = target_market_custom if target_market == "Other" else target_market
    return {
        "check_origin": True,
        "target_market": resolved_market or "EU",
        "trade_agreement": trade_agreement,
        "manufacturing_location": manufacturing_location or None,
    }


# ── Step 1: When user clicks Submit, show origin modal (non-OCR only) ──
@app.callback(
    Output("origin-show-modal-trigger", "data"),
    Output("file-queue-container", "style", allow_duplicate=True),
    Output("context-section", "style", allow_duplicate=True),
    Output("submit-section", "style", allow_duplicate=True),
    Input("batch-submit-btn", "n_clicks"),
    State("queued-files-store", "data"),
    prevent_initial_call=True,
)
def handle_submit_show_origin_modal(n_clicks, queued_files):
    """Intercept submit: hide upload UI and trigger origin modal.

    For files needing OCR, callbacks_ocr handles the flow first.
    """
    if not n_clicks or not queued_files:
        return no_update, no_update, no_update, no_update

    primary_file = next((f for f in queued_files if f.get("is_primary")), queued_files[0])
    ext = primary_file["filename"].split('.')[-1].lower() if '.' in primary_file["filename"] else "txt"
    needs_ocr = ext in ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')

    hide = {"display": "none"}

    if needs_ocr:
        # Hide upload UI but defer modal trigger to callbacks_ocr.py
        return no_update, hide, hide, hide

    return n_clicks, hide, hide, hide


# ── Step 2: Skip / Apply directly trigger non-OCR processing ───────────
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
    State("queued-files-store", "data"),
    State("batch-context-input", "value"),
    State("ocr-pending-invoice-store", "data"),
    State("ocr-verification-pending", "data"),
    State("lang-store", "data"),
    prevent_initial_call=True,
)
def handle_batch_processing_after_origin(skip_clicks: int | None, apply_clicks: int | None,
                                         target_market: str | None, target_market_custom: str | None,
                                         trade_agreement: str | None, manufacturing_location: str | None,
                                         queued_files: list[dict] | None, context_text: str | None,
                                         ocr_pending_data: dict | None, ocr_verification_pending: bool | None, language: str | None):
    """Start processing after user clicks Skip or Apply on origin modal.

    Handles both OCR and non-OCR paths.
    """
    if not queued_files:
        return (no_update,) * 9

    # Build origin config inline (don't rely on Store being updated yet)
    origin_config = _build_origin_config(
        ctx.triggered_id, target_market, target_market_custom,
        trade_agreement, manufacturing_location
    )

    if ocr_verification_pending and ocr_pending_data:
        # OCR path - process the stashed OCR invoice
        filename = ocr_pending_data["filename"]
        logger.info(f"Batch submit (OCR): primary={filename}, origin={origin_config}")

        decoded = base64.b64decode(ocr_pending_data["doc_data"])
        invoice = UploadedInvoice(
            filename=filename,
            file_type=ocr_pending_data["file_type"],
            raw_content=decoded,
            additional_context=ocr_pending_data.get("context"),
            supporting_docs_context=ocr_pending_data.get("context_full"),
            ocr_verified=True,
            transport_data=ocr_pending_data.get("transport_data"),
        )
        status_msg = f"Processing {ocr_pending_data.get('num_docs', 1)} docs"

    else:
        # Non-OCR path
        primary_file = next((f for f in queued_files if f.get("is_primary")), queued_files[0])
        supporting_files = [f for f in queued_files if f["index"] != primary_file["index"]]

        filename = primary_file["filename"]
        contents = primary_file["content"]
        ext = filename.split('.')[-1].lower() if '.' in filename else "txt"

        if ext in ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp'):
            return (no_update,) * 9

        logger.info(f"Batch submit (direct): primary={filename}, origin={origin_config}")
        _, content_string = contents.split(',')
        decoded = base64.b64decode(content_string)
        file_type = "xlsx" if ext in ["xls", "xlsx"] else ext

        combined_context_parts = []
        if context_text:
            combined_context_parts.append(f"=== User Notes ===\n{context_text}")
        if supporting_files:
            combined_context_parts.append("\n=== Supporting Documents ===")
            for sf in supporting_files:
                combined_context_parts.append(_extract_text_from_supporting_doc(sf["content"], sf["filename"]))

        combined_context = "\n".join(combined_context_parts) if combined_context_parts else None

        invoice = UploadedInvoice(
            filename=filename,
            file_type=file_type,
            raw_content=decoded,
            additional_context=combined_context
        )

        status_msg = f"Processing: {filename}"
        if supporting_files:
            status_msg += f" (with {len(supporting_files)} supporting doc(s))"

    # Submit job for both paths
    job_id = batch_processor.submit_job(
        invoice,
        origin_config=origin_config,
        language=language or "bg"
    )

    return (
        job_id, False, {"display": "block"}, t("results.starting"),
        0, "0%", status_msg,
        {"display": "none"}, False
    )


@app.callback(
    Output("batch-progress", "value", allow_duplicate=True),
    Output("batch-progress", "label", allow_duplicate=True),
    Output("batch-status-text", "children", allow_duplicate=True),
    Output("batch-poll-interval", "disabled", allow_duplicate=True),
    Output("review-section", "style"),
    Output("batch-review-table", "rowData"),
    Output("full-row-data", "data", allow_duplicate=True),
    Output("progress-spinner", "style", allow_duplicate=True),
    Output("batch-progress", "striped", allow_duplicate=True),
    Output("batch-progress", "animated", allow_duplicate=True),
    Output("batch-progress", "color", allow_duplicate=True),
    Input("batch-poll-interval", "n_intervals"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    State("current-filter", "data"),
    prevent_initial_call=True,
)
def poll_batch_status(n, job_id, current_rows, current_filter):
    """Poll for batch status."""
    if not job_id:
        return (no_update,) * 11

    job = batch_processor.get_job(job_id)
    if not job:
        return (no_update,) * 11

    progress = (job.processed_items / job.total_items) * 100 if job.total_items > 0 else 0
    label = f"{int(progress)}%"

    items_data = []
    for item in job.items:
        d = item.model_dump() if hasattr(item, "model_dump") else item.dict()
        if d.get("classification_confidence"):
            d["classification_confidence"] = d["classification_confidence"].value if hasattr(d["classification_confidence"], "value") else d["classification_confidence"]
        if d.get("origin_confidence"):
            d["origin_confidence"] = d["origin_confidence"].value if hasattr(d["origin_confidence"], "value") else d["origin_confidence"]
        items_data.append(d)

    show_table = len(items_data) > 0
    table_style = {"display": "block"} if show_table else no_update

    # Apply current filter so polling doesn't overwrite a user's active filter
    if current_filter and current_filter != "all":
        if current_filter == "high":
            display_data = [r for r in items_data if r.get("classification_confidence") == "high"]
        elif current_filter == "medium":
            display_data = [r for r in items_data if r.get("classification_confidence") == "medium"]
        elif current_filter == "low":
            display_data = [r for r in items_data if r.get("classification_confidence") == "low"]
        elif current_filter == "needs-edit":
            display_data = [r for r in items_data if r.get("clarification_needed")]
        else:
            display_data = items_data
    else:
        display_data = items_data

    if job.status == "complete":
        return 100, "✓ Complete", t("results.processing_complete"), True, table_style, display_data, items_data, {"display": "none"}, False, False, "success"
    if job.status == "error":
        return 100, "Error", f"❌ {t('results.error')} {job.error}", True, table_style, display_data, items_data, {"display": "none"}, False, False, "danger"

    completed = len([i for i in job.items if i.status.value != "pending"])
    if job.total_items == 0:
        status_text = f"{t('results.extracting_items')}..."
    else:
        status_text = f"{t('results.processing_line')} {completed + 1}/{job.total_items}..."
    return progress, label, status_text, False, table_style, display_data, items_data, no_update, no_update, no_update, no_update
