from dash import html, dcc, Output, Input, State
import dash_bootstrap_components as dbc
from customs_assistant.app.app_factory import app
from customs_assistant.app.pages.batch.layout import create_batch_view

# Mocking i18n
import customs_assistant.app.i18n
customs_assistant.app.i18n.t = lambda *args, **kwargs: args[0]

app.layout = html.Div([
    create_batch_view()
], style={"display": "block"})

@app.callback(
    Output("review-section", "style"),
    Output("batch-review-table", "rowData"),
    Output("upload-section", "style"),
    Output("batch-view", "style"),
    Input("btn-back-from-batch", "n_clicks"),
)
def show_table(n):
    # Mock data to show table
    mock_data = [
        {
            "line_number": 1,
            "description": "Test item 1",
            "taric_code": "0101210000",
            "classification_confidence": "high",
            "clarification_needed": "",
            "origin_country": "US",
            "preference_eligible": False,
            "invoice_value": 100.0,
            "duty_rate": 5.0,
            "duty_amount": 5.0,
            "status": "success"
        },
        {
            "line_number": 2,
            "description": "Test item 2",
            "taric_code": "8471300000",
            "classification_confidence": "medium",
            "clarification_needed": "What is the memory capacity?",
            "origin_country": "CN",
            "preference_eligible": False,
            "invoice_value": 500.0,
            "duty_rate": 0.0,
            "duty_amount": 0.0,
            "status": "warning"
        }
    ]
    return {"display": "block"}, mock_data, {"display": "none"}, {"display": "block"}

if __name__ == "__main__":
    app.run(debug=False, port=8050)
