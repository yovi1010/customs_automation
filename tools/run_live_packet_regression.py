"""Run SET_5 to SET_9 packet regression fixtures for manual verification.

Offline mode uses committed OCR/LLM snapshots. Live mode is deliberately gated
with LIVE_LLM_REGRESSION=1 and still requires fixture manifests to point to
local raw documents that are not committed to the repository.
"""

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
    logging.disable(logging.WARNING)

from tests.regression.packet_runner import (
    LIVE_LLM_REGRESSION_ENV_VAR,
    assert_packet_snapshot_matches,
    load_expected_snapshot,
    run_packet_regression,
)

DEFAULT_PACKET_IDS = ("SET_5", "SET_6", "SET_7", "SET_8", "SET_9")


async def _run(args: argparse.Namespace) -> int:
    if args.live and os.getenv(LIVE_LLM_REGRESSION_ENV_VAR) != "1":
        raise SystemExit(
            f"Live packet verification requires {LIVE_LLM_REGRESSION_ENV_VAR}=1."
        )

    fixture_root = Path(args.fixture_root)
    summaries: list[dict[str, object]] = []
    for packet_id in args.packet:
        packet_dir = fixture_root / packet_id
        result = await run_packet_regression(
            packet_dir,
            live_provider_mode=args.live,
        )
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

    print(
        json.dumps(
            {
                "mode": "live_provider_gated" if args.live else "offline_snapshot",
                "packets": summaries,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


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
        "--live",
        action="store_true",
        help="Require live-provider gating and local raw-document manifest paths.",
    )
    parser.add_argument(
        "--verbose-logs",
        action="store_true",
        help="Keep application INFO/WARNING logs enabled.",
    )
    args = parser.parse_args()
    if not args.packet:
        args.packet = list(DEFAULT_PACKET_IDS)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
