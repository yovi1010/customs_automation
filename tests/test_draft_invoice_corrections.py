"""Manual amounts are authoritative draft inputs without discarding evidence."""

from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.batch import draft_valuation as valuation
from customs_assistant.batch.models import ProcessedLineItem
from tests.test_draft_valuation_estimate import quote

DAY = date(2026, 9, 11)


def make_item(**kwargs):
    return ProcessedLineItem(
        line_number=1, description="Synthetic product", invoice_value=19600,
        currency="USD", taric_code="3401209000", origin_country="TR",
        net_mass="22000", gross_mass="22440", package_count="22",
        draft_valuation_state=valuation.DraftValuationState(quote=quote()), **kwargs,
    )


def test_manual_usd_wins_without_erasing_tariff_origin_or_source():
    item = make_item()
    valuation.apply_draft_invoice_amount(item, Decimal("19800"), "invoice", DAY, reviewer="reviewer")
    view = valuation.build_draft_valuation(item, DAY)
    assert view.invoice_amount == Decimal("19800")
    assert view.base_eur == Decimal("17820")
    assert item.invoice_value == 19600  # Original source remains available for audit.
    assert (item.taric_code, item.origin_country, item.gross_mass, item.package_count) == ("3401209000", "TR", "22440", "22")
    assert item.draft_valuation_override_records[-1].reviewer_identity == "reviewer"
    assert item.customs_value is None  # Correcting an estimate does not approve filing.


def test_manual_eur_updates_source_currency_with_known_rate():
    item = make_item()
    valuation.apply_draft_invoice_amount(item, Decimal("18000"), "eur", DAY, reviewer="reviewer")
    view = valuation.build_draft_valuation(item, DAY)
    assert view.invoice_amount == Decimal("20000")
    assert view.base_eur == Decimal("18000")


def test_manual_eur_saves_without_fx_and_survives_quote_retry():
    item = make_item()
    item.draft_valuation_state = None
    valuation.apply_draft_invoice_amount(item, Decimal("18000"), "eur", DAY, reviewer="reviewer")
    view = valuation.build_draft_valuation(item, DAY)
    assert view.base_eur == view.total_eur == Decimal("18000")
    assert view.needs_rate and view.rate is None
    item.draft_valuation_state.quote = quote()
    assert valuation.build_draft_valuation(item, DAY).invoice_amount == Decimal("20000")
    assert valuation.build_draft_valuation(item, DAY).base_eur == Decimal("18000")


def test_new_usd_edit_replaces_prior_manual_eur():
    item = make_item()
    valuation.apply_draft_invoice_amount(item, Decimal("18000"), "eur", DAY, reviewer="reviewer")
    valuation.apply_draft_invoice_amount(item, Decimal("19800"), "invoice", DAY, reviewer="reviewer")
    assert valuation.build_draft_valuation(item, DAY).base_eur == Decimal("17820")


@pytest.mark.parametrize("amount", ["-1", "NaN", "Infinity", "10000000000000000000"])
def test_invalid_manual_amount_is_atomic(amount):
    item = make_item()
    before = item.model_dump()
    with pytest.raises(ValueError):
        valuation.apply_draft_invoice_amount(item, Decimal(amount), "invoice", DAY, reviewer="reviewer")
    assert item.model_dump() == before


def test_header_allocation_and_line_edits_share_one_total():
    items = [make_item(), make_item()]
    items[0].invoice_value = 100
    items[1].invoice_value = 200
    amounts = valuation.allocate_draft_invoice_total(items, Decimal("400"), DAY)
    assert amounts == [Decimal("133.33"), Decimal("266.67")]
    for item, amount in zip(items, amounts):
        valuation.apply_draft_invoice_amount(item, amount, "invoice", DAY, reviewer="reviewer")
    assert valuation.draft_invoice_total(items, DAY) == Decimal("400")
    valuation.apply_draft_invoice_amount(items[1], Decimal("300"), "invoice", DAY, reviewer="reviewer")
    assert valuation.draft_invoice_total(items, DAY) == Decimal("433.33")


def test_header_preserves_separately_invoiced_charges():
    item = make_item()
    valuation.apply_draft_invoice_amount(item, Decimal("19800"), "invoice", DAY, reviewer="reviewer")
    assert valuation.draft_invoice_header_total([item], DAY, Decimal("19700")) == Decimal("19900")


def test_stale_worksheet_result_does_not_cancel_manual_correction():
    from customs_assistant.core.models import ValuationCascadeReview, ValuationInput, ValuationResult
    from customs_assistant.valuation.declaration_worksheet import (
        DeclarationValuationCurrencyConversion,
        DeclarationValuationLineWorksheet,
    )

    item = make_item()
    item.declaration_valuation_worksheet = DeclarationValuationLineWorksheet(
        line_id='synthetic', description='Synthetic product',
        valuation_input=ValuationInput(base_price=19600, currency='USD', invoice_date=DAY,
                                      additions={'transport_to_border': 100}),
        valuation_result=ValuationResult(transaction_value=17640, customs_value=17730, currency='EUR',
                                        valuation_method='Article 70'),
        cascade_review=ValuationCascadeReview(),
        currency_conversion=DeclarationValuationCurrencyConversion(source_currency='USD', invoice_date=DAY, exchange_rate=Decimal('0.9')),
    )
    valuation.apply_draft_invoice_amount(item, Decimal('19800'), 'invoice', DAY, reviewer='reviewer')
    view = valuation.build_draft_valuation(item, DAY)
    assert view.base_eur == Decimal('17820')
    assert view.total_eur == Decimal('17910')
    assert view.is_estimate


def test_eur_invoice_and_zero_override():
    item = make_item()
    item.currency = 'EUR'
    valuation.apply_draft_invoice_amount(item, Decimal('0'), 'invoice', DAY, reviewer='reviewer')
    view = valuation.build_draft_valuation(item, DAY)
    assert view.invoice_amount == view.base_eur == view.total_eur == Decimal('0')


def test_mixed_currencies_are_not_summed_as_one_currency():
    items = [make_item(), make_item()]
    items[1].currency = 'EUR'
    assert valuation.draft_invoice_total(items, DAY) is None
    with pytest.raises(ValueError):
        valuation.allocate_draft_invoice_total(items, Decimal('100'), DAY)


@pytest.mark.parametrize('basis', ['invoice', 'eur'])
@pytest.mark.parametrize('explicit_duty', [None, 15.0])
def test_background_refresh_does_not_restore_invalidated_filing_values(basis, explicit_duty):
    from customs_assistant.batch.orchestration import _preserve_manual_draft_overrides

    prior = make_item(source_line_id='synthetic-row', customs_value=100, duty_amount=10,
                      duty_amount_override=explicit_duty)
    worker_result = prior.model_copy(deep=True)
    valuation.apply_draft_invoice_amount(prior, Decimal('200'), basis, DAY, reviewer='reviewer')
    merged = _preserve_manual_draft_overrides([prior], [worker_result])[0]
    assert merged.customs_value is None
    assert merged.duty_amount == explicit_duty
    assert merged.taric_code == prior.taric_code
    assert merged.origin_country == prior.origin_country



def test_saved_amount_correction_survives_decision_freshness_check():
    from customs_assistant.batch.models import BatchJob
    from tests.test_flow_revised_draft_refresh import _completed_draft_with_review_state

    job = _completed_draft_with_review_state()
    job.items[0].taric_code = '3401209000'
    job.items[0].origin_country = 'TR'
    job.items[0].invoice_value = 19600
    job.items[0].currency = 'USD'
    approval = job.packet_snapshot_ledger.active_approval
    job.decision_output_snapshot_id = approval.snapshot_id
    job.decision_output_snapshot_sha256 = approval.snapshot_sha256
    valuation.apply_draft_invoice_amount(job.items[0], Decimal('19800'), 'invoice', DAY, reviewer='reviewer')
    restored = BatchJob.model_validate_json(job.model_dump_json())
    restored.ensure_decision_outputs_current()
    assert restored.items[0].taric_code == '3401209000'
    assert restored.items[0].origin_country == 'TR'
    assert valuation.build_draft_valuation(restored.items[0], DAY).invoice_amount == 19800
    assert not restored.decision_outputs_stale


@pytest.mark.parametrize('durable', [True, False])
def test_multi_line_save_is_atomic_and_rejects_later_edits(tmp_path, durable):
    from customs_assistant.batch.models import BatchJob
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor

    repo = BatchJobRepository(tmp_path / 'jobs.sqlite') if durable else None
    processor = BatchProcessor(job_repository=repo)
    processor.job_repository = repo
    job = BatchJob(job_id='synthetic-values', owner_id='reviewer', items=[make_item(), make_item()])
    job.items[1].line_number = 2
    if repo is not None:
        repo.save(job)
    else:
        processor.jobs[job.job_id] = job
    original = job.model_copy(deep=True)
    updated = job.model_copy(deep=True)
    for item in updated.items:
        valuation.apply_draft_invoice_amount(item, Decimal('19800'), 'invoice', DAY, reviewer='reviewer')
    assert processor.save_authorized_draft_values(updated, expected_job=original)
    assert not processor.save_authorized_draft_values(original, expected_job=original)
    saved = repo[job.job_id] if repo is not None else processor.jobs[job.job_id]
    assert [valuation.build_draft_valuation(item, DAY).invoice_amount for item in saved.items] == [Decimal('19800')]*2
    assert [item.taric_code for item in saved.items] == ['3401209000']*2
