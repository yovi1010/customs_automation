"""Golden packet regression tests for the batch workflow."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.regression.packet_runner import (
    assert_packet_snapshot_matches,
    load_expected_snapshot,
    run_packet_regression,
)

PACKET_FIXTURE_ROOT = Path(__file__).parents[1] / "fixtures" / "packets"


async def _assert_packet_expected(packet_id: str) -> None:
    packet_dir = PACKET_FIXTURE_ROOT / packet_id
    result = await run_packet_regression(packet_dir)
    assert_packet_snapshot_matches(result.snapshot, load_expected_snapshot(packet_dir))


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set5_pvc_expected_outcome() -> None:
    """SET_5 PVC packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_5")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set6_soap_noodles_expected_outcome() -> None:
    """SET_6 soap noodles packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_6")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set7_eps_expected_outcome() -> None:
    """SET_7 EPS packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_7")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set8_phosphoric_acid_expected_outcome() -> None:
    """SET_8 phosphoric acid packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_8")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set9_perlite_expected_outcome() -> None:
    """SET_9 perlite packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_9")
