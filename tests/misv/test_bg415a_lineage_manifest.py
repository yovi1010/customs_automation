import hashlib

import pytest

from customs_assistant.misv.bg415a.export_service import _build_bg415a_draft_export
from customs_assistant.misv.bg415a.snapshot_export import (
    CommandEvidence,
    DeclarationFieldLineage,
    DraftDeclarationSnapshot,
    build_bg415a_field_source_map,
    build_xml_lineage_manifest,
)
from tests.misv.test_bg415a_snapshot_gate import _draft


def test_unknown_observation_link_blocks_snapshot():
    draft = _draft()
    bad = draft.lineage[0].model_copy(update={"observation_ids": ("invented",)})
    rebuilt = DraftDeclarationSnapshot.build(
        **draft.model_dump(exclude={"content_sha256", "lineage"}), lineage=(bad, *draft.lineage[1:])
    )
    assert any("Unknown evidence" in error for error in rebuilt.gate_errors())


@pytest.mark.parametrize("field_name", ("system_evidence_ids", "derived_line_evidence_ids"))
def test_unknown_system_or_derived_identity_blocks_snapshot(field_name: str) -> None:
    draft = _draft()
    bad = draft.lineage[0].model_copy(update={field_name: ("invented",)})
    rebuilt = DraftDeclarationSnapshot.build(
        **draft.model_dump(exclude={"content_sha256", "lineage"}),
        lineage=(bad, *draft.lineage[1:]),
    )

    assert any("Unknown evidence" in error for error in rebuilt.gate_errors())


def test_every_emitted_leaf_has_indexed_lineage():
    draft = _draft()
    assert len(draft.lineage) > 10
    assert "obs-product" in draft.evidence_index.identities.observation_ids
    assert all(item.observation_ids or item.reviewer_command_ids or item.domain_result_ids for item in draft.lineage)
    goods = [item for item in draft.lineage if "/GOODITEM[" in item.xml_path]
    assert {item.line_id for item in goods} == {line.line_id for line in draft.normalized_lines}


def test_blanket_self_referential_lineage_is_rejected():
    with pytest.raises(ValueError, match="blanket"):
        DeclarationFieldLineage(
            xml_path="BG415A/DECHEA/Lrn",
            declaration_field="BG415A/DECHEA/Lrn",
            observation_ids=("obs-product",),
            value_sha256=hashlib.sha256(b"value").hexdigest(),
        )


def test_stale_setup_value_digest_is_rejected() -> None:
    draft = _draft()
    stale = CommandEvidence(
        command_id="stale-setup-lrn",
        target_id="bg415a.setup.lrn",
        actor_id="reviewer",
        value_sha256=hashlib.sha256(b"OLD-LRN").hexdigest(),
    )
    evidence = draft.evidence_index.model_copy(
        update={
            "commands": (*draft.evidence_index.commands, stale),
            "identities": draft.evidence_index.identities.model_copy(
                update={
                    "reviewer_command_ids": (*draft.evidence_index.identities.reviewer_command_ids, stale.command_id)
                }
            ),
        }
    )
    rendered = _build_bg415a_draft_export(
        batch_id=draft.packet_id,
        lines=draft.normalized_lines,
        metadata_profile_data=draft.metadata_profile_data,
        mapping_context=draft.mapping_context,
        acknowledge_review=True,
    )
    assert rendered.xml_bytes
    source_map = build_bg415a_field_source_map(
        rendered.xml_bytes,
        evidence_index=evidence,
        line_ids=tuple(line.line_id for line in draft.normalized_lines),
    )
    with pytest.raises(ValueError, match="setup command value differs"):
        build_xml_lineage_manifest(rendered.xml_bytes, evidence_index=evidence, field_source_map=source_map)
