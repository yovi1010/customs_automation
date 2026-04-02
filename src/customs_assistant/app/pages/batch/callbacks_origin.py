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


COUNTRY_TO_FTA: dict[str, str] = {
    "united kingdom": "uk_eu",
    "uk": "uk_eu",
    "great britain": "uk_eu",
    "england": "uk_eu",
    "japan": "eu_japan",
    "switzerland": "eu_switzerland",
    "vietnam": "evfta",
    "korea": "eu_korea",
    "south korea": "eu_korea",
    "singapore": "eusfta",
    "turkey": "eu_turkey",
    "norway": "pem_2023",
    "iceland": "pem_2023",
    "liechtenstein": "pem_2023",
    "canada": "ceta",
}

# ── Master Modal Handler ───────────────────────────────────────────────
@app.callback(
    Output("origin-modal-1", "is_open"),
    Output("origin-fta-feedback", "children"),
    Output("origin-modal-2", "is_open"),
    Output("origin-trade-agreement", "value"),
    Output("origin-fta-success-note", "children"),
    Output("origin-fta-success-note", "style"),
    Input("origin-show-modal-trigger", "data"),
    Input("origin-skip-btn", "n_clicks"),
    Input("origin-check-fta-btn", "n_clicks"),
    Input("origin-cancel-btn", "n_clicks"),
    Input("origin-apply-btn", "n_clicks"),
    State("origin-modal-1", "is_open"),
    State("origin-dispatch-country", "value"),
    prevent_initial_call=True,
)
def handle_origin_modals(trigger_data: dict | None, skip_clicks: int | None, check_clicks: int | None, cancel_clicks: int | None, apply_clicks: int | None, is_open1: bool | None, dispatch_country: str | None) -> tuple:
    """Manage opening, closing, and transitions between Modal 1 and Modal 2 based on FTA check."""
    triggered = ctx.triggered_id

    if triggered == "origin-show-modal-trigger":
        if trigger_data:
            return True, "", False, no_update, "", {"display": "none"}
        return no_update, no_update, no_update, no_update, no_update, no_update

    if triggered == "origin-skip-btn":
        return False, "", False, no_update, "", {"display": "none"}

    if triggered == "origin-check-fta-btn":
        country_norm = (dispatch_country or "").strip().lower()
        if not country_norm:
            return True, "Please enter a dispatch country.", False, no_update, "", {"display": "none"}
        
        fta_slug = COUNTRY_TO_FTA.get(country_norm)
        if not fta_slug:
            msg = f"No FTA found for '{dispatch_country}'. Non-preferential origin will apply — no further origin check is needed."
            return True, msg, False, no_update, "", {"display": "none"}
            
        from customs_assistant.origin.rules_data import AGREEMENT_RULES
        agreement_name = AGREEMENT_RULES[fta_slug].agreement_name if fta_slug in AGREEMENT_RULES else fta_slug
        note = f"Goods from {dispatch_country} are covered by {agreement_name}. Checking conditions under this agreement."
        
        return False, "", True, fta_slug, note, {"display": "block"}

    if triggered == "origin-cancel-btn":
        return True, "", False, no_update, "", {"display": "none"}
        
    if triggered == "origin-apply-btn":
        return False, "", False, no_update, "", {"display": "none"}

    return no_update, no_update, no_update, no_update, no_update, no_update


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
    prevent_initial_call=True,
)
def save_origin_config(skip_clicks, apply_clicks, target_market, target_market_custom, trade_agreement):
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
            "trade_agreement": trade_agreement,
            "_ts": apply_clicks,
        }
        logger.info(f"Origin config applied: {config}")
        return config

    return no_update
