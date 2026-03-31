"""
Batch callbacks — file upload queue & context.
"""

import base64
import logging

from dash import html, dcc, Input, Output, State, no_update, ctx, ALL
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.app.pages.batch._state import batch_processor, logger


@app.callback(
    Output("queued-files-store", "data"),
    Output("file-queue-container", "style"),
    Output("file-queue-list", "children"),
    Output("file-queue-count", "children"),
    Output("context-section", "style"),
    Output("submit-section", "style"),
    Output("batch-submit-btn", "disabled"),
    Input("batch-upload", "contents"),
    Input({"type": "remove-file-btn", "index": ALL}, "n_clicks"),
    Input({"type": "set-primary-btn", "index": ALL}, "n_clicks"),
    State("batch-upload", "filename"),
    State("queued-files-store", "data"),
    prevent_initial_call=True,
)
def handle_file_queue(contents: list[str] | str | None, remove_clicks: list[int] | None, primary_clicks: list[int] | None, filenames: list[str] | str | None, current_queue: list[dict] | None):
    """Handle multi-file upload queue with add/remove and primary selection."""
    from customs_assistant.app.components.upload_zone import create_file_queue_item
    
    triggered_id = ctx.triggered_id
    current_queue = current_queue or []
    
    # Handle remove button clicks
    if isinstance(triggered_id, dict) and triggered_id.get("type") == "remove-file-btn":
        idx = triggered_id["index"]
        removed_was_primary = any(f["index"] == idx and f.get("is_primary") for f in current_queue)
        current_queue = [f for f in current_queue if f["index"] != idx]
        if removed_was_primary and current_queue:
            current_queue[0]["is_primary"] = True
    
    # Handle set-primary button clicks
    elif isinstance(triggered_id, dict) and triggered_id.get("type") == "set-primary-btn":
        idx = triggered_id["index"]
        for f in current_queue:
            f["is_primary"] = (f["index"] == idx)
    
    # Handle new file uploads
    elif contents:
        if not isinstance(contents, list):
            contents = [contents]
            filenames = [filenames]
        
        max_idx = max([f["index"] for f in current_queue], default=-1)
        has_primary = any(f.get("is_primary") for f in current_queue)
        
        # Add deduplication by filename before building the upload list
        for i, (content, fname) in enumerate(zip(contents, filenames)):
            if any(f["filename"] == fname for f in current_queue):
                continue
            ext = fname.split('.')[-1].lower()
            is_image = ext in ['png', 'jpg', 'jpeg', 'gif', 'webp']
            is_primary = (not has_primary and i == 0 and len(current_queue) == 0)
            current_queue.append({
                "index": max_idx + 1 + i,
                "filename": fname,
                "content": content,
                "preview": content if is_image else None,
                "is_primary": is_primary
            })
            if is_primary:
                has_primary = True
    
    if current_queue and not any(f.get("is_primary") for f in current_queue):
        current_queue[0]["is_primary"] = True
    
    queue_items = [
        create_file_queue_item(f["filename"], f["index"], f.get("is_primary", False), f.get("preview"))
        for f in current_queue
    ]
    
    primary_count = sum(1 for f in current_queue if f.get("is_primary"))
    supporting_count = len(current_queue) - primary_count
    if supporting_count > 0:
        count_text = f"1 invoice + {supporting_count} supporting doc(s)"
    else:
        count_text = f"{len(current_queue)} file(s) ready"
    
    has_files = len(current_queue) > 0
    visible = {"display": "block"} if has_files else {"display": "none"}
    
    return (
        current_queue,
        visible,
        queue_items,
        count_text,
        visible,
        visible,
        not has_files
    )


@app.callback(
    Output("context-char-count", "children"),
    Input("batch-context-input", "value"),
    prevent_initial_call=True,
)
def update_char_count(value):
    """Update character count for context input."""
    count = len(value or "")
    return f"{count} / 2000 characters"


def _extract_text_from_supporting_doc(content: str, filename: str) -> str:
    """Extract text content from supporting document for context."""
    try:
        if ',' in content:
            _, content_string = content.split(',')
            decoded = base64.b64decode(content_string)
        else:
            decoded = base64.b64decode(content)
        
        ext = filename.split('.')[-1].lower()
        
        if ext in ['csv', 'txt']:
            return f"\n--- {filename} ---\n{decoded.decode('utf-8', errors='ignore')[:3000]}"
        
        if ext == 'pdf':
            try:
                import pypdf
                import io
                reader = pypdf.PdfReader(io.BytesIO(decoded))
                text = ""
                for page in reader.pages[:5]:
                    text += page.extract_text() or ""
                if text.strip():
                    return f"\n--- {filename} ---\n{text[:3000]}"
            except Exception:
                pass
        
        if ext in ['png', 'jpg', 'jpeg', 'gif', 'webp']:
            return f"\n--- {filename} ---\n[Image document - will be processed via OCR]"
        
        if ext in ['xlsx', 'xls']:
            try:
                import pandas as pd
                import io
                df = pd.read_excel(io.BytesIO(decoded), nrows=50)
                return f"\n--- {filename} ---\n{df.to_string()[:3000]}"
            except Exception:
                pass
        
        return f"\n--- {filename} ---\n[Unable to extract text]"
    except Exception as e:
        logger.warning(f"Failed to extract text from {filename}: {e}")
        return f"\n--- {filename} ---\n[Extraction failed]"
