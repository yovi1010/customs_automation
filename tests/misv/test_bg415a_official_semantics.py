from __future__ import annotations

from datetime import UTC, datetime

import pytest

from customs_assistant.misv.bg415a.export_state import generate_bg415a_lrn
from customs_assistant.misv.bg415a.models import Bg415ADraftDeclaration
from customs_assistant.misv.bg415a.readiness import evaluate_bg415a_readiness
from tests.misv.test_bg415a_models import _synthetic_declaration_payload

VALID_LRN = "260000000008312H900001"


def _official_declaration() -> Bg415ADraftDeclaration:
    payload = _synthetic_declaration_payload()
    payload["message_header"].update(
        {
            "sender": "TRA.APP",
            "sender_code": "BG000000008312",
            "recipient": "MISV.BG",
            "recipient_code": "BG005800",
            "interchange_control_reference": "26000123456789",
            "message_id": "26000123456789",
        }
    )
    payload["DECHEA"].update(
        {
            "declaration_code": "H1",
            "declaration_type": "IM",
            "lrn": VALID_LRN,
        }
    )
    return Bg415ADraftDeclaration.model_validate(payload)


def test_official_h1_header_semantics_have_no_header_blockers() -> None:
    readiness = evaluate_bg415a_readiness(declaration=_official_declaration())
    blocked_ids = {issue.issue_id for issue in readiness.blocking_issues}

    assert "bg415a_readiness_invalid_lrn_rbg007" not in blocked_ids
    assert "bg415a_readiness_invalid_declaration_code_rbg031" not in blocked_ids
    assert "bg415a_readiness_invalid_declaration_type_rbg033" not in blocked_ids
    assert "bg415a_readiness_invalid_sender" not in blocked_ids
    assert "bg415a_readiness_invalid_recipient" not in blocked_ids
    assert "bg415a_readiness_recipient_code_lodging_office_mismatch_rbg095" not in blocked_ids
    assert "bg415a_readiness_interchange_reference_message_id_mismatch" not in blocked_ids


@pytest.mark.parametrize(
    ("section", "field", "value", "issue_id"),
    (
        ("dechea", "declaration_code", "IM", "bg415a_readiness_invalid_declaration_code_rbg031"),
        ("dechea", "declaration_type", "H1", "bg415a_readiness_invalid_declaration_type_rbg033"),
        ("dechea", "lrn", "SYN-BG415A-LRN-001", "bg415a_readiness_invalid_lrn_rbg007"),
        ("message_header", "sender", "SYN-SENDER", "bg415a_readiness_invalid_sender"),
        ("message_header", "recipient", "SYN-RECIPIENT", "bg415a_readiness_invalid_recipient"),
        (
            "message_header",
            "recipient_code",
            "BG009999",
            "bg415a_readiness_recipient_code_lodging_office_mismatch_rbg095",
        ),
        (
            "message_header",
            "interchange_control_reference",
            "DIFFERENT",
            "bg415a_readiness_interchange_reference_message_id_mismatch",
        ),
    ),
)
def test_official_header_semantic_defects_block_export(
    section: str, field: str, value: str, issue_id: str
) -> None:
    declaration = _official_declaration()
    component = getattr(declaration, section)
    changed = declaration.model_copy(update={section: component.model_copy(update={field: value})})

    readiness = evaluate_bg415a_readiness(declaration=changed)

    assert issue_id in {issue.issue_id for issue in readiness.blocking_issues}


def test_lrn_is_not_generated_without_a_durable_unique_allocator() -> None:
    generated_at = datetime(2026, 7, 15, tzinfo=UTC)

    assert generate_bg415a_lrn("job-42", generated_at=generated_at) is None
    assert (
        generate_bg415a_lrn(
            "job-42", generated_at=generated_at, operator_identifier="BGDECLTIN001"
        )
        is None
    )
    assert (
        generate_bg415a_lrn(
            "job-60",
            generated_at=generated_at,
            operator_identifier="BG8312",
            b2b=True,
        )
        is None
    )
    assert (
        generate_bg415a_lrn(
            "job-358",
            generated_at=generated_at,
            operator_identifier="BG8312",
            b2b=True,
        )
        is None
    )
