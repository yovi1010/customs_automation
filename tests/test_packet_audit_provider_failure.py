"""Provider availability must remain distinguishable from document problems."""

from customs_assistant.batch.decision_pipeline import _domain_failure_from_exception, _is_expected_domain_failure
from customs_assistant.batch.domain_failures import DecisionDomain
from customs_assistant.batch.models import BatchJob


class ClientError(Exception):
    __module__ = "google.genai.errors"
    code = 429


def test_provider_429_is_a_safe_retryable_domain_failure():
    error = ClientError("SECRET document and provider payload")
    assert _is_expected_domain_failure(error)
    failure = _domain_failure_from_exception(BatchJob(job_id="synthetic"), domain=DecisionDomain.CLASSIFICATION,
                                            error=error, affected_line_ids=["line-1"])
    assert failure.code == "classification.rate_limited"
    assert failure.retryable
    assert failure.provider == "google"
    assert failure.http_status == 429
    assert "SECRET" not in failure.model_dump_json()
    assert "availability" in failure.safe_message.lower()


def test_programming_error_is_not_masked_as_provider_failure():
    assert not _is_expected_domain_failure(TypeError("bad implementation"))


def test_draft_explains_provider_failure_above_candidate_results():
    from fasthtml.common import to_xml
    from app.pages.batch_flow.draft import render_flow_draft_body
    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.document_intelligence.packet_comparison import build_packet_comparison_matrix

    job = BatchJob(job_id="synthetic")
    job.domain_failures = [_domain_failure_from_exception(job, domain=DecisionDomain.CLASSIFICATION,
                                                         error=ClientError("SECRET"), affected_line_ids=[])]
    page = str(to_xml(render_flow_draft_body(job.job_id, items=[], matrix=build_packet_comparison_matrix(DocumentBundle()),
                                           worksheet=None, flagged=False, lodging_office="", job=job)))
    assert "HTTP 429" in page
    from app.i18n import t_strict
    assert t_strict("flow.provider_failure") in page
    assert "SECRET" not in page


def test_monthly_spending_cap_is_not_a_temporary_rate_limit():
    from customs_assistant.core.utils import _is_retryable

    error = ClientError("429 Your project has exceeded its monthly spending cap. SECRET")
    failure = _domain_failure_from_exception(BatchJob(job_id="synthetic"), domain=DecisionDomain.CLASSIFICATION,
                                            error=error, affected_line_ids=[])
    assert failure.code == "classification.spending_cap_exceeded"
    assert not failure.retryable
    assert not _is_retryable(error, set())
    assert "monthly spending cap" in failure.safe_message
    assert "SECRET" not in failure.model_dump_json()


def test_draft_omits_single_source_warning_wall_and_keeps_safe_provider_failure():
    from fasthtml.common import to_xml
    from app.i18n import get_lang, set_lang, t_strict
    from app.pages.batch_flow.draft import render_flow_draft_body
    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.document_intelligence.packet_comparison import build_packet_comparison_matrix
    from customs_assistant.batch.document_intelligence.review_summary import PacketReviewSummary, PacketReviewIssueCard

    tokens = ["explicit_primary_selection", "triage_requires_human_review", "seller_buyer", "goods_lines"]
    job = BatchJob(job_id="synthetic", packet_review_summary=PacketReviewSummary(issues=[PacketReviewIssueCard(
        issue_id="invalid_primary_selection:synthetic", severity="blocking", field_key="document.primary_goods_document",
        message="The selected upload is not an eligible invoice.", evidence_snippets=tokens,
        suggested_action="INTERNAL ACTION", section="primary_invoice",
        document="synthetic-invoice.pdf", page_range=[2, 3],
    )]))
    job.domain_failures = [_domain_failure_from_exception(job, domain=DecisionDomain.CLASSIFICATION,
        error=ClientError("Your project has exceeded its monthly spending cap. SECRET"), affected_line_ids=[])]
    original_lang = get_lang()
    try:
        for lang in ("bg", "en"):
            set_lang(lang)
            page = str(to_xml(render_flow_draft_body(job.job_id, items=[], matrix=build_packet_comparison_matrix(DocumentBundle()),
                worksheet=None, flagged=False, lodging_office="", job=job)))
            assert t_strict("batch.review_issue_primary_selection_consequence") not in page
            assert t_strict("batch.review_issue_primary_selection_action") not in page
            assert t_strict("flow.provider_spending_cap") in page
            assert "HTTP 429" in page
            assert job.packet_review_summary.issues[0].document == "synthetic-invoice.pdf"
            assert job.packet_review_summary.issues[0].page_range == [2, 3]
            assert all(token not in page for token in tokens)
            assert "INTERNAL ACTION" not in page
            assert "SECRET" not in page
    finally:
        set_lang(original_lang)


def test_draft_omits_top_level_taric_lookup_failure_banner():
    from fasthtml.common import to_xml
    from app.i18n import t_strict
    from app.pages.batch_flow.draft import render_flow_draft_body
    from customs_assistant.batch.domain_failures import DomainFailureOutcome
    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.document_intelligence.packet_comparison import build_packet_comparison_matrix

    job = BatchJob(job_id="synthetic")
    failure = DomainFailureOutcome(domain=DecisionDomain.TARIC_ENRICHMENT,
        code="taric_enrichment.provider_unavailable", retryable=True, safe_message="backend message",
        stage="decision_pipeline.taric_enrichment", affected_line_ids=["line-1"])
    job.domain_failures = [failure, failure.model_copy(update={"affected_line_ids": ["line-2"]})]
    page = str(to_xml(render_flow_draft_body(job.job_id, items=[], matrix=build_packet_comparison_matrix(DocumentBundle()),
        worksheet=None, flagged=False, lodging_office="", job=job)))
    assert t_strict("flow.taric_lookup_failed") not in page
    assert t_strict("flow.domain_failure") not in page
    assert len(job.domain_failures) == 2
