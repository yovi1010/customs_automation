"""Reproduce Python 3.13 event-loop failures in legacy sync Origin tests."""

from __future__ import annotations

import asyncio

import pytest


async def _prime_event_loop_policy() -> None:
    """Prime asyncio so legacy get_event_loop() calls reproduce Python 3.13 behavior.

    Returns:
        None.

    Raises:
        RuntimeError: If the event loop cannot be created.
    """

    await asyncio.sleep(0)


def main() -> int:
    """Run the narrow tests that exposed the missing current event loop.

    Returns:
        The pytest process exit code.

    Raises:
        OSError: If the Python executable cannot start pytest.
    """

    asyncio.run(_prime_event_loop_policy())
    return pytest.main(
        [
            "tests/test_orig_002_schema_and_prompt.py::TestGenerateAnswerPrompt::test_prompt_contains_wholly_obtained_step",
            "tests/test_orig_003_eu_turkey_routing.py::TestEuTurkeyQueryRouting::test_customs_union_bypass_no_llm",
        ]
    )


if __name__ == "__main__":
    raise SystemExit(main())
