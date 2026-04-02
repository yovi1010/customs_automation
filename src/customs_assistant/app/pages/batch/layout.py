"""
Batch processing workflow layout components.
"""

from dash import html, dcc
import dash_bootstrap_components as dbc

from customs_assistant.app.i18n import t
from customs_assistant.app.components.upload_zone import create_upload_zone, create_batch_progress_section
from customs_assistant.app.components.review_table import create_review_table
from customs_assistant.app.components.detail_panel import create_detail_panel
from customs_assistant.app.components.ocr_verification import (
    create_ocr_verification_panel,
    create_ocr_loading_state
)
from customs_assistant.app.components.origin_modal import create_origin_modals


def create_batch_view():
    """Create the batch processing view."""
    return html.Div([
        # Back button
        dbc.Button([html.I(className="bi bi-arrow-left me-2"), t("chat.back")], id="btn-back-from-batch", color="link", className="mb-3"),
        
        html.H4(t("landing.process_export"), className="mb-3"),
        
        # Upload section (shown initially)
        html.Div(id="upload-section", children=[
            create_upload_zone(),
        ]),
        
        # Progress Section
        create_batch_progress_section(),

        # OCR Loading state
        create_ocr_loading_state(),
        
        # OCR Verification Panel (shown after OCR, before processing)
        create_ocr_verification_panel(),
        
        # Origin determination modals + config store
        create_origin_modals(),
        
        # Review Table Section (Initially hidden until processed)
        html.Div(id="review-section", children=[
            dbc.Row([
                dbc.Col(html.H5(t("results.review_items")), width=True),
                dbc.Col([
                    dbc.Button([html.I(className="bi bi-download me-1"), t("results.csv")], id="btn-export-csv", color="success", size="sm", className="me-2"),
                    dbc.Button([html.I(className="bi bi-file-earmark-excel me-1"), "Excel"], id="btn-export-excel", color="success", size="sm", className="me-2"),
                    dbc.Button([html.I(className="bi bi-download me-1"), t("results.xml")], id="btn-export-xml", color="success", size="sm"),
                ], width="auto"),
            ], className="align-items-center mb-2"),
            
            create_review_table(),
            dcc.Download(id="download-csv"),
            dcc.Download(id="download-excel"),
            dcc.Download(id="download-xml"),
        ], style={"display": "none"}),
        
        create_detail_panel(),
        
        # Store for OCR verification state
        dcc.Store(id="ocr-verification-pending", data=False),
        dcc.Store(id="ocr-pending-invoice-store", data=None),

        # Store for keyboard navigation events
        dcc.Store(id="batch-keyboard-listener", data=None),
    ], id="batch-view", style={"display": "none"}, className="p-3")
