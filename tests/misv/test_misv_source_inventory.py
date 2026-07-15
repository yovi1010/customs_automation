from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from customs_assistant.misv.release_manifest import (
    ArtifactAvailability,
    MisvArtifactRecord,
    MisvSourceInventoryMember,
    evaluate_release_promotion,
    load_misv_release_manifest,
    load_misv_source_inventory,
    misv_source_inventory_sha256,
    verify_misv_release_manifest,
)
from tests.misv.test_misv_release_manifest import _promotion_evidence

RELEASE_ROOT = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "customs_assistant"
    / "misv"
    / "schemas"
    / "misv_5_07"
)


@pytest.mark.parametrize(
    "member_path",
    [
        "../BG415A.xsd",
        "C:/BG415A.xsd",
        "C:BG415A.xsd",
        "//server/share/BG415A.xsd",
        "dir\\BG415A.xsd",
        "dir//BG415A.xsd",
    ],
)
def test_artifact_source_inventory_paths_must_be_normalized(member_path: str) -> None:
    with pytest.raises(ValueError, match="normalized archive-relative"):
        MisvArtifactRecord(
            artifact_id="bg415a-xsd",
            relative_path="BG415A.xsd",
            availability=ArtifactAvailability.AVAILABLE,
            sha256="0" * 64,
            source_status="inspected",
            source_inventory_member_path=member_path,
        )


@pytest.mark.parametrize(
    "member_path",
    [
        "../BG415A.xsd",
        "C:/BG415A.xsd",
        "C:BG415A.xsd",
        "//server/share/BG415A.xsd",
        "dir\\BG415A.xsd",
        "dir//BG415A.xsd",
    ],
)
def test_source_inventory_member_paths_must_be_normalized(member_path: str) -> None:
    with pytest.raises(ValueError, match="normalized archive-relative"):
        MisvSourceInventoryMember(
            path=member_path,
            sha256="0" * 64,
            size_bytes=1,
        )


def test_official_misv_source_inventory_is_complete_and_content_addressed() -> None:
    inventory = load_misv_source_inventory(RELEASE_ROOT / "source_inventory.json")

    assert inventory.archive_sha256 == "a713123055d398c16e5306cfa85e8f2b14ded3871a5ed43ba60ce288388f5e0e"
    assert inventory.member_count == 49
    assert inventory.xsd_member_count == 44
    assert len(inventory.members) == 49
    assert sum(member.path.casefold().endswith(".xsd") for member in inventory.members) == 44
    by_path = {member.path: member for member in inventory.members}
    assert by_path["EO_Messages_5.07.xlsx"].sha256 == (
        "9787cc9332edc443bd6b390c5433f9c6b8d33dbdc28c08c73af18347a4d9fcf1"
    )
    assert by_path["MISV_XSDs_v.5.07/BG415A.xsd"].sha256 == (
        "1f06c07baa36b8a5d07b6df92d9cfb0c2ab2f9cace81b43b7303edd3fdb18e44"
    )
    assert misv_source_inventory_sha256(inventory)


def test_owner_attested_release_date_is_not_promoted_as_effective_date() -> None:
    manifest = load_misv_release_manifest(RELEASE_ROOT / "release_manifest.json")
    inventory = load_misv_source_inventory(RELEASE_ROOT / "source_inventory.json")

    assert manifest.authority_status == "owner_attested_official"
    assert manifest.release_date == date(2026, 5, 29)
    assert manifest.effective_date is None
    assert manifest.effective_date_status == "not_checked"
    assert manifest.source_inventory_sha256 == misv_source_inventory_sha256(inventory)
    fingerprinted = {
        artifact.artifact_id: artifact
        for artifact in manifest.artifacts
        if artifact.availability is ArtifactAvailability.FINGERPRINTED_UNRETAINED
    }
    assert fingerprinted["business-rules-workbook"].sha256 == (
        "9787cc9332edc443bd6b390c5433f9c6b8d33dbdc28c08c73af18347a4d9fcf1"
    )

    decision = evaluate_release_promotion(manifest, _promotion_evidence(manifest))
    assert decision.can_activate is False
    assert {"effective_date", "authority", "retention", "specialist"} <= set(
        decision.failed_gates
    )


def test_source_inventory_tampering_is_detected_at_runtime(tmp_path: Path) -> None:
    copied = tmp_path / "misv_5_07"
    shutil.copytree(RELEASE_ROOT, copied)
    manifest = load_misv_release_manifest(copied / "release_manifest.json")
    inventory_path = copied / "source_inventory.json"
    payload = json.loads(inventory_path.read_text(encoding="utf-8"))
    payload["members"][0]["sha256"] = "0" * 64
    inventory_path.write_text(json.dumps(payload), encoding="utf-8")

    result = verify_misv_release_manifest(manifest, artifact_root=copied)

    assert result.valid is False
    assert {issue.code for issue in result.issues} >= {
        "checksum_mismatch",
        "source_inventory_mismatch",
    }
