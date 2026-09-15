"""Document-specific extraction routing and truthful scan status regressions."""
from types import SimpleNamespace

import pytest
from fasthtml.common import to_xml
from app.pages.batch_flow.scan import ScanDocumentRow, ScanView, _doc_row
from app.routes.batch_flow_resolution import changed_scan_type_overrides
from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentRecord, DocumentType


def test_explicit_retry_includes_unchanged_type_but_never_unknown():
    bundle = DocumentBundle(documents=[DocumentRecord(document_id='sds', document_type=DocumentType.SAFETY_DATA_SHEET),
                                     DocumentRecord(document_id='unknown', document_type=DocumentType.UNKNOWN)])
    assert changed_scan_type_overrides(bundle, {}, retry_document_ids=('sds',)) == {'sds':'safety_data_sheet'}
    assert changed_scan_type_overrides(bundle, {}, retry_document_ids=('unknown',)) == {}
    assert changed_scan_type_overrides(bundle, {}) == {}


def test_other_keeps_only_the_document_type_control():
    row=ScanDocumentRow(filename='unfamiliar.pdf', file_id=2, document_id='doc', status='done', type_value='other')
    html=to_xml(_doc_row(ScanView(phase='ready_diffs', job_id='job'),row))
    assert 'flow-check' not in html
    assert 'flow-evidence-status' not in html
    assert 'Type identified' not in html
    assert 'Определен вид' not in html


def test_recognized_document_keeps_type_control_without_secondary_retry_copy():
    row=ScanDocumentRow(filename='technical.pdf', file_id=2, document_id='doc', status='done', type_value='safety_data_sheet')
    html=to_xml(_doc_row(ScanView(phase='ready_diffs', job_id='job', review_revision=7),row))
    assert 'reextract_document_id' not in html
    assert 'flow-evidence-status' not in html
    assert 'Type identified' not in html
    assert 'Определен вид' not in html


@pytest.mark.parametrize('kind,role', [('safety_data_sheet','supporting_goods_detail'),('tir_carnet','supporting_transport')])
def test_supported_document_uses_own_schema(kind,role):
    from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
    from app.main import _document_type_from_review_value
    parsed=_document_type_from_review_value(kind)
    assert parsed.value == kind
    assert get_review_schema(parsed).role.value == role

@pytest.mark.parametrize('status,fields,expected', [
    ('complete', [], 'empty'), ('failed', [], 'failed'),
    ('complete', [('goods.material_family', 'mineral')], 'extracted'),
    ('complete', [('reference.number', 'REF')], 'empty'),
])
def test_sds_status_requires_relevant_evidence(status,fields,expected):
    from app.pages.batch_flow.scan import _document_evidence_status
    from customs_assistant.batch.document_intelligence.models import SchemaExtractionResult, SchemaFieldValue
    row=ScanDocumentRow(filename='technical.pdf', document_id='doc', type_value='safety_data_sheet')
    result=SchemaExtractionResult(document_id='doc',document_type=DocumentType.SAFETY_DATA_SHEET,
        fields=[SchemaFieldValue(key=k,value=v) for k,v in fields]).model_copy(update={"status":status})
    assert _document_evidence_status(row,SimpleNamespace(schema_extraction_results=[result])) == expected


def test_explicit_retry_requires_current_revision_and_records_audit(monkeypatch):
    import app.main as app_main
    import app.pages.batch_flow.routes as routes
    from starlette.testclient import TestClient
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.batch.models import BatchJob, JobStatus
    from app.routes.batch_flow_resolution import ensure_job_packet_review_state
    from tests.batch_session_scope import bind_job_to_client
    processor=BatchProcessor()
    monkeypatch.setattr(app_main,'batch_processor',processor)
    job=BatchJob(job_id='supporting-retry', owner_id='owner',status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=DocumentBundle(documents=[DocumentRecord(document_id='file-2',source_file_id=2,
            filename='technical.pdf',document_type=DocumentType.SAFETY_DATA_SHEET)]))
    started=[]
    monkeypatch.setattr(routes,'_changed_file_ids_missing_ocr',lambda *args: False)
    monkeypatch.setattr(routes,'_hx_stay_on_scan_root',lambda *args,**kwargs: 'scan')
    monkeypatch.setattr(routes,'threading',SimpleNamespace(Thread=lambda **kwargs:SimpleNamespace(start=lambda:started.append(kwargs))))
    with TestClient(app_main.app) as client:
        job=bind_job_to_client(client,job)
        processor.jobs[job.job_id]=job
        ensure_job_packet_review_state(job)
        revision=job.packet_review_command_log.revision
        url=f'/batch/flow/{job.job_id}/scan/continue'
        client.post(url,data={'reextract_document_id':'file-2','expected_revision':str(revision-1)})
        assert not started
        client.post(url,data={'reextract_document_id':'file-2','expected_revision':str(revision)})
        assert started
        assert started[0]['args'][-1] == ('file-2',)
        assert any(c.reason=='flow_explicit_document_reextract' for c in job.packet_review_command_log.commands)
    routes._scan_reextract_state.pop(job.job_id,None)

@pytest.mark.parametrize('kind', list(DocumentType))
def test_every_supported_enum_type_survives_triage_coercion(kind):
    from customs_assistant.batch.document_intelligence.triage import DocumentTriageClassifier
    assert DocumentTriageClassifier._coerce_document_type(kind.value) is kind


def test_reextraction_archives_old_review_state_without_reapplying_it():
    from app.routes.batch_flow_resolution import ensure_job_packet_review_state, replace_packet_review_snapshot_preserving_reclassify
    from customs_assistant.batch.models import BatchJob
    job=BatchJob(job_id='archive-synthetic',owner_id='owner',document_bundle=DocumentBundle())
    ensure_job_packet_review_state(job)
    old=job.packet_snapshot_ledger.model_dump()
    replace_packet_review_snapshot_preserving_reclassify(job)
    assert job.packet_review_history[0].ledger.model_dump() == old
    assert job.packet_review_history[0].ledger is not job.packet_snapshot_ledger
    restored=BatchJob.model_validate_json(job.model_dump_json())
    assert len(restored.packet_review_history) == 1

@pytest.mark.parametrize('phase,reextracting', [('ocr',False),('ready_types',False),('finalizing',False),('deciding',False),('ready_diffs',True)])
def test_scan_does_not_assess_evidence_before_extraction_finishes(phase,reextracting):
    row=ScanDocumentRow(filename='invoice.pdf',file_id=2,document_id='doc',status='done',type_value='commercial_invoice')
    html=to_xml(_doc_row(ScanView(phase=phase,job_id='job',reextracting=reextracting),row))
    assert 'flow-evidence-status' not in html
    assert 'reextract_document_id' not in html
    assert 'invoice.pdf' in html
