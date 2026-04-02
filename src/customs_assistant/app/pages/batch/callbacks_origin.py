"""
Batch callbacks — origin determination modal flow.

Handles the two-modal origin configuration:
  Modal 1: Ask if user wants origin check
  Modal 2: Configure target market, trade agreement, manufacturing location

Flow:
  Non-OCR: batch-submit-btn → Modal 1 → (Skip | Configure → Modal 2 → Apply)
           → origin-config-store updated → processing starts
  OCR:     batch-submit-btn → OCR verification → btn-ocr-confirm
           → Modal 1 → same flow → processing starts
"""

import logging

from dash import html, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app

logger = logging.getLogger(__name__)


# ── Modal 1: open after user clicks Submit (non-OCR) or confirms OCR ───
@app.callback(
    Output("origin-modal-1", "is_open"),
    Input("origin-show-modal-trigger", "data"),
    Input("origin-skip-btn", "n_clicks"),
    Input("origin-configure-btn", "n_clicks"),
    Input("origin-cancel-btn", "n_clicks"),
    State("origin-modal-1", "is_open"),
    prevent_initial_call=True,
)
def toggle_origin_modal_1(trigger_data, skip_clicks, configure_clicks,
                          cancel_clicks, is_open):
    """Open Modal 1 when trigger fires; close on Skip/Yes; re-open on Cancel."""
    triggered = ctx.triggered_id
    if triggered == "origin-show-modal-trigger":
        if trigger_data:
            return True
        return no_update
    if triggered in ("origin-skip-btn", "origin-configure-btn"):
        return False
    if triggered == "origin-cancel-btn":
        return True       # re-open Modal 1 (cancel from Modal 2)
    return no_update


# ── Modal 2: open / close ──────────────────────────────────────────────
@app.callback(
    Output("origin-modal-2", "is_open"),
    Input("origin-configure-btn", "n_clicks"),
    Input("origin-cancel-btn", "n_clicks"),
    Input("origin-apply-btn", "n_clicks"),
    State("origin-modal-2", "is_open"),
    prevent_initial_call=True,
)
def toggle_origin_modal_2(configure_clicks, cancel_clicks, apply_clicks, is_open):
    """Open Modal 2 on 'Yes, configure'; close on Cancel or Apply."""
    triggered = ctx.triggered_id
    if triggered == "origin-configure-btn":
        return True
    if triggered in ("origin-cancel-btn", "origin-apply-btn"):
        return False
    return no_update


# ── Show/hide custom target market input when "Other" is selected ──────
@app.callback(
    Output("origin-target-market-custom-container", "style"),
    Input("origin-target-market", "value"),
    prevent_initial_call=True,
)
def toggle_custom_target_market(value):
    if value == "Other":
        return {"display": "block"}
    return {"display": "none"}


# ── Save origin config to store ────────────────────────────────────────
@app.callback(
    Output("origin-config-store", "data"),
    Input("origin-skip-btn", "n_clicks"),
    Input("origin-apply-btn", "n_clicks"),
    State("origin-target-market", "value"),
    State("origin-target-market-custom", "value"),
    State("origin-trade-agreement", "value"),
    State("origin-manufacturing-location", "value"),
    prevent_initial_call=True,
)
def save_origin_config(skip_clicks, apply_clicks,
                       target_market, target_market_custom,
                       trade_agreement, manufacturing_location):
    """Persist origin config when user clicks Skip or Apply."""
    triggered = ctx.triggered_id

    if triggered == "origin-skip-btn":
        logger.info("Origin check skipped by user")
        return {"check_origin": False, "_ts": skip_clicks}

    if triggered == "origin-apply-btn":
        # Resolve "Other" to the custom text value
        resolved_market = target_market_custom if target_market == "Other" else target_market
        config = {
            "check_origin": True,
            "target_market": resolved_market or "EU",
            "trade_agreement": trade_agreement,          # slug or None
            "manufacturing_location": manufacturing_location or None,
            "_ts": apply_clicks,
        }
        logger.info(f"Origin config applied: {config}")
        return config

    return no_update
