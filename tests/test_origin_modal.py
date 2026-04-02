import pytest
from dash import no_update

# Import the function to test
from customs_assistant.app.pages.batch.callbacks_origin import handle_origin_modals

def test_handle_origin_modals_check_fta_success():
    # Setup mock context
    import dash
    class MockContext:
        triggered_id = "origin-check-fta-btn"
    dash.ctx = MockContext()

    # Call with a valid country that maps to an FTA
    res = handle_origin_modals(
        trigger_data=None, 
        skip_clicks=None, 
        check_clicks=1, 
        cancel_clicks=None, 
        apply_clicks=None, 
        is_open1=True, 
        dispatch_country="Japan"
    )

    # Returns: False, "", True, fta_slug, note, {"display": "block"}
    assert res[0] is False, "Modal 1 should close"
    assert res[2] is True, "Modal 2 should open"
    assert res[3] == "eu_japan", "FTA slug should match"
    assert res[5] == {"display": "block"}, "Success note should be visible"

def test_handle_origin_modals_check_fta_not_found():
    # Setup mock context
    import dash
    class MockContext:
        triggered_id = "origin-check-fta-btn"
    dash.ctx = MockContext()

    # Call with an unknown country
    res = handle_origin_modals(
        trigger_data=None, 
        skip_clicks=None, 
        check_clicks=1, 
        cancel_clicks=None, 
        apply_clicks=None, 
        is_open1=True, 
        dispatch_country="Unknownland"
    )

    # Returns: True, msg, False, no_update, "", {"display": "none"}
    assert res[0] is True, "Modal 1 should stay open"
    assert "No FTA found" in res[1], "Feedback message should exist"
    assert res[2] is False, "Modal 2 should not open"

def test_handle_origin_modals_skip():
    import dash
    class MockContext:
        triggered_id = "origin-skip-btn"
    dash.ctx = MockContext()

    res = handle_origin_modals(
        trigger_data=None, 
        skip_clicks=1, 
        check_clicks=None, 
        cancel_clicks=None, 
        apply_clicks=None, 
        is_open1=True, 
        dispatch_country=None
    )

    # Returns: False, "", False, no_update, "", {"display": "none"}
    assert res[0] is False, "Modal 1 should close"
    assert res[2] is False, "Modal 2 should stay closed"
