"""Run replay, shadow-live, or protected-live packet evaluation."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if "--verbose-logs" not in sys.argv:
    logging.disable(logging.CRITICAL)

from tests.regression.packet_runner import (  # noqa: E402
    LIVE_LLM_REGRESSION_ENV_VAR,
    PacketLiveEvaluationReport,
    PacketRunMode,
    assert_packet_snapshot_matches,
    live_failure_payload,
    load_expected_snapshot,
    run_packet_regression,
)

DEFAULT_PACKET_IDS = ("SET_5", "SET_6", "SET_7", "SET_8", "SET_9")


async def _run(args: argparse.Namespace) -> int:
    mode = _resolved_mode(args)
    live_mode = mode is not PacketRunMode.REPLAY
    if live_mode and os.getenv(LIVE_LLM_REGRESSION_ENV_VAR) != "1":
        raise SystemExit(
            f"Live packet verification requires {LIVE_LLM_REGRESSION_ENV_VAR}=1."
        )
    if live_mode and not args.raw_map_dir:
        raise SystemExit("Live packet verification requires --raw-map-dir.")

    fixture_root = Path(args.fixture_root)
    summaries: list[dict[str, object]] = []
    can_promote = True
    for packet_id in args.packet:
        packet_dir = fixture_root / packet_id
        raw_path_map = (
            Path(args.raw_map_dir) / f"{packet_id}.json"
            if live_mode
            else None
        )
        result = await run_packet_regression(
            packet_dir,
            mode=mode,
            raw_path_map=raw_path_map,
        )
        if mode is PacketRunMode.REPLAY:
            expected = load_expected_snapshot(packet_dir)
            assert_packet_snapshot_matches(result.snapshot, expected)
            summaries.append(
                {
                    "packet_id": packet_id,
                    "job_status": result.snapshot.get("job_status"),
                    "line_count": len(result.snapshot.get("normalized_declaration_lines", [])),
                    "selected_taric": [
                        item.get("taric_code")
                        for item in result.snapshot.get("selected_taric", [])
                    ],
                    "blocking_issue_count": _blocking_issue_count(result.snapshot),
                }
            )
            continue
        if result.live_report is None:
            raise RuntimeError("live packet run did not return a protected report")
        summaries.append(result.live_report.model_dump(mode="json"))
        can_promote = can_promote and result.live_report.can_promote
        if args.report_output_dir:
            _write_live_report(args.report_output_dir, result.live_report)

    print(
        json.dumps(
            {
                "mode": mode.value,
                "packets": summaries,
            },
            indent=2,
            sort_keys=True,
        )
    )
    if mode is PacketRunMode.PROTECTED_LIVE and not can_promote:
        return 1
    return 0


def _resolved_mode(args: argparse.Namespace) -> PacketRunMode:
    """Resolve the deprecated --live alias without accepting ambiguity."""

    mode = PacketRunMode(args.mode)
    if args.live and mode is not PacketRunMode.REPLAY:
        raise SystemExit("--live cannot be combined with a non-replay --mode")
    return PacketRunMode.PROTECTED_LIVE if args.live else mode


def _write_live_report(
    output_dir: str,
    report: PacketLiveEvaluationReport,
) -> None:
    """Write one content-free report only outside the repository worktree."""

    directory = Path(output_dir).expanduser().resolve()
    if directory == ROOT or ROOT in directory.parents:
        raise ValueError("live report output must remain outside the Git worktree")
    directory.mkdir(parents=True, exist_ok=True)
    packet_ref = report.packet_ref
    run_id = report.run_id
    path = directory / f"{packet_ref}-{run_id}.packet-live-report.json"
    path.write_text(
        report.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )


def _blocking_issue_count(snapshot: dict[str, object]) -> int:
    issues = snapshot.get("blocking_review_issues")
    if not isinstance(issues, dict):
        return 0
    return sum(len(value) for value in issues.values() if isinstance(value, list))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fixture-root",
        default="tests/fixtures/packets",
        help="Directory containing SET_5 through SET_9 fixture folders.",
    )
    parser.add_argument(
        "--packet",
        action="append",
        choices=DEFAULT_PACKET_IDS,
        default=[],
        help="Packet id to run. Defaults to all SET_5 through SET_9.",
    )
    parser.add_argument(
        "--mode",
        choices=[mode.value for mode in PacketRunMode],
        default=PacketRunMode.REPLAY.value,
        help="Run saved replay, non-promoting shadow live, or protected live.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Deprecated alias for --mode protected-live.",
    )
    parser.add_argument(
        "--raw-map-dir",
        help="External directory containing one <PACKET_ID>.json live map per packet.",
    )
    parser.add_argument(
        "--report-output-dir",
        help="Optional external directory for content-free live reports.",
    )
    parser.add_argument(
        "--verbose-logs",
        action="store_true",
        help="Keep application INFO/WARNING logs enabled.",
    )
    args = parser.parse_args()
    if not args.packet:
        args.packet = list(DEFAULT_PACKET_IDS)
    try:
        return asyncio.run(_run(args))
    except Exception as exc:
        mode = _resolved_mode(args)
        if mode is PacketRunMode.REPLAY:
            raise
        print(json.dumps(live_failure_payload(mode, exc), sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
