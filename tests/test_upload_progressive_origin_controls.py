"""Regression coverage for progressive origin controls on the upload screen."""

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import BatchOriginControls


def test_auto_origin_mode_hides_only_document_derived_fields() -> None:
    """Automatic mode should leave defaults visible and derived inputs concealed."""

    set_lang("bg")
    html = to_xml(BatchOriginControls(trade_direction="import"))

    assert html.count('data-origin-manual-field="true" hidden') == 4
    assert 'name="preference_claim"' in html
    assert 'name="trade_direction"' in html
    assert 'name="regulatory_effective_date"' in html
    assert 'name="regulatory_destination_country"' in html
    assert 'name="customs_procedure"' in html


def test_origin_toggle_reveals_blank_editable_manual_fields() -> None:
    """Turning automatic extraction off should reveal and unlock manual inputs."""

    set_lang("en")
    html = to_xml(BatchOriginControls())

    assert "wrapper.hidden=auto" in html
    assert "field.readOnly=auto" in html
    assert "field.dataset.manualValue" in html
    assert 'aria-controls="batch-regulatory-context-fields"' in html
