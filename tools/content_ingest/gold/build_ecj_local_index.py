"""Build or inspect the local ECJ customs precedent index."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from customs_assistant.classification.ecj_local_search import ECJLocalSearch


async def build_ecj_local_index(
    *,
    data_dir: str | Path | None = None,
    limit: int | None = None,
    stats_only: bool = False,
) -> dict[str, object]:
    """Build or inspect the ECJ local index.

    Args:
        data_dir: Optional ECJ index directory.
        limit: Optional case limit for smoke builds.
        stats_only: Return current stats without network/API calls.

    Returns:
        Index build or stats summary.
    """

    searcher = ECJLocalSearch(data_dir=Path(data_dir) if data_dir is not None else None)
    if stats_only:
        return searcher.get_stats()
    added = await searcher.build_index(limit=limit)
    stats = searcher.get_stats()
    return {"added_cases": added, **stats}


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Build or inspect the local ECJ index")
    parser.add_argument("--data-dir", help="Directory where ECJ index artifacts live")
    parser.add_argument("--limit", type=int, help="Limit number of cases for smoke builds")
    parser.add_argument("--stats-only", action="store_true", help="Inspect artifacts without network/API calls")
    args = parser.parse_args()
    result = await build_ecj_local_index(
        data_dir=args.data_dir,
        limit=args.limit,
        stats_only=args.stats_only,
    )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(_main())
