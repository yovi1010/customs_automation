"""Tests for MVP-103: session secret startup guard."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "platform,has_loop_factory,expected",
    [("win32", False, "asyncio"), ("win32", True, "selector"), ("linux", True, "auto")],
)
def test_uvicorn_loop_setup_supports_both_config_apis(monkeypatch, platform, has_loop_factory, expected) -> None:
    """Select the supported startup API without changing the socket policy."""
    import asyncio
    from types import SimpleNamespace

    import app.main as app_main
    import uvicorn

    config = SimpleNamespace(get_loop_factory=lambda: None) if has_loop_factory else SimpleNamespace()
    monkeypatch.setattr(uvicorn, "Config", config)
    monkeypatch.setattr(app_main.sys, "platform", platform)

    assert app_main._uvicorn_loop_setup() == (asyncio.SelectorEventLoop if expected == "selector" else expected)


def test_demo_env_aborts_without_session_secret():
    """CUSTOMS_ENV=demo must abort when SESSION_SECRET is unset."""
    env = os.environ.copy()
    env.pop("SESSION_SECRET", None)
    env["CUSTOMS_ENV"] = "demo"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        capture_output=True,
        text=True,
        env=env,
        cwd=os.path.dirname(os.path.dirname(__file__)),
        timeout=10,
    )
    assert result.returncode != 0, "Expected non-zero exit code for missing SESSION_SECRET in demo"
    output = result.stdout + result.stderr
    assert "SESSION_SECRET" in output


def test_prod_env_aborts_without_session_secret():
    """CUSTOMS_ENV=prod must abort when SESSION_SECRET is unset."""
    env = os.environ.copy()
    env.pop("SESSION_SECRET", None)
    env["CUSTOMS_ENV"] = "prod"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        capture_output=True,
        text=True,
        env=env,
        cwd=os.path.dirname(os.path.dirname(__file__)),
        timeout=10,
    )
    assert result.returncode != 0


def test_dev_env_allows_fallback():
    """CUSTOMS_ENV=dev should NOT abort when SESSION_SECRET is unset."""
    env = os.environ.copy()
    env.pop("SESSION_SECRET", None)
    env["CUSTOMS_ENV"] = "dev"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-c", "import app.main; print('OK')"],
        capture_output=True,
        text=True,
        env=env,
        cwd=os.path.dirname(os.path.dirname(__file__)),
        timeout=15,
    )
    # Dev env should start (may still fail on other imports, but NOT on session secret)
    # The key assertion: no fatal exit code from session-secret check
    assert result.returncode in (0, 1), f"Unexpected exit code {result.returncode}"
    if result.returncode != 0:
        output = result.stdout + result.stderr
        assert "SESSION_SECRET is not set" not in output


def test_windows_uvicorn_uses_selector_event_loop():
    """Windows Uvicorn startup should avoid proactor socket-abort crashes."""
    if sys.platform != "win32":
        return

    env = os.environ.copy()
    env.pop("SESSION_SECRET", None)
    env["CUSTOMS_ENV"] = "dev"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import asyncio, app.main, uvicorn; "
                "print(type(asyncio.get_event_loop_policy()).__name__); "
                "config = uvicorn.Config(app.main.app, loop=app.main._uvicorn_loop_setup()); "
                "factory = config.get_loop_factory() if hasattr(config, 'get_loop_factory') "
                "else (config.setup_event_loop() or asyncio.new_event_loop); "
                "loop = factory(); "
                "print(type(loop).__name__); "
                "loop.close()"
            ),
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=os.path.dirname(os.path.dirname(__file__)),
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "WindowsSelectorEventLoopPolicy" in result.stdout
    assert "_WindowsSelectorEventLoop" in result.stdout
