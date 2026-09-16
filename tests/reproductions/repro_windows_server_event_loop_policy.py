"""Reproduce Windows server startup using the crash-prone proactor loop."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.main
import uvicorn


def main() -> None:
    """Assert the server import configures Windows for selector-based sockets."""

    if sys.platform != "win32":
        return
    policy_name = type(asyncio.get_event_loop_policy()).__name__
    assert policy_name == "WindowsSelectorEventLoopPolicy", policy_name
    config = uvicorn.Config(app.main.app, loop=app.main._uvicorn_loop_setup())
    factory = config.get_loop_factory()
    loop = factory()
    try:
        assert isinstance(loop, asyncio.SelectorEventLoop), type(loop).__name__
    finally:
        loop.close()


if __name__ == "__main__":
    main()
