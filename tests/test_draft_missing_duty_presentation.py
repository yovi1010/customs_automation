"""Unavailable duty stays local to its field with a working manual editor."""

import pytest
from fasthtml.common import to_xml
from lxml import html

from app.i18n import t
from app.pages.batch_flow.draft import _duty_cell
from customs_assistant.batch.models import ProcessedLineItem


@pytest.mark.parametrize("failed", [True, False])
def test_missing_duty_explains_failure_and_keeps_manual_editor(failed):
    item = ProcessedLineItem(line_number=1, description="Synthetic item", taric_code="3917219000",
        duty_rate=None, duty_lookup_failed=failed, duty_lookup_error_code="taric_soap_server_fault" if failed else None)
    page = str(to_xml(_duty_cell("synthetic", item)))
    root = html.fromstring(page)
    assert 'flow-duty-unavailable' in root.get('class').split()
    assert t("flow.duty_rate_unavailable") in root.text_content()
    assert [s.text_content() for s in root.xpath('.//summary')] == [t("flow.manual_duty_enter")]
    assert (t("flow.draft_duty_service_fault") in page) is failed
    assert t("flow.duty_estimate_details") not in page
    assert root.xpath('.//form')[0].get('hx-post') == '/batch/flow/synthetic/line/1/override'
    assert {node.get('value') for node in root.xpath('.//input[@name="kind"]')} == {'duty', 'duty_retry'}


@pytest.mark.parametrize("rate,manual", [(0.0, None), (6.5, None), (0.0, 0.0), (6.5, 6.5)])
def test_available_and_manual_rates_keep_their_details(rate, manual):
    item = ProcessedLineItem(line_number=1, description="Synthetic item", duty_rate=rate,
                             duty_rate_override=manual)
    page = str(to_xml(_duty_cell("synthetic", item)))
    assert 'flow-duty-unavailable' not in html.fromstring(page).get('class').split()
    assert t("flow.duty_rate_unavailable") not in page
    assert t("flow.duty_estimate_details") in page
    assert f'{rate:g}%' in page
