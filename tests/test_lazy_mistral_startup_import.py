"""Regression tests for startup-safe optional Mistral imports."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]


def test_startup_imports_do_not_load_mistral_sdk() -> None:
    """Assert startup-safe modules do not import the Mistral SDK."""

    script = textwrap.dedent(
        """
        import builtins
        import importlib
        import sys
        from pathlib import Path

        root_dir = Path.cwd()
        src_dir = root_dir / "src"
        for path in (str(root_dir), str(src_dir)):
            if path not in sys.path:
                sys.path.insert(0, path)

        real_import = builtins.__import__

        def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "mistralai" or name.startswith("mistralai."):
                raise AssertionError(f"startup import attempted to load {name}")
            return real_import(name, globals, locals, fromlist, level)

        for module_name in list(sys.modules):
            if module_name in {"app", "customs_assistant", "mistralai"}:
                sys.modules.pop(module_name, None)
                continue
            if module_name.startswith(("app.", "customs_assistant.", "mistralai.")):
                sys.modules.pop(module_name, None)

        builtins.__import__ = guarded_import
        try:
            importlib.import_module("app.errors")
            importlib.import_module("customs_assistant.valuation.ingestion")
            importlib.import_module("customs_assistant.valuation.reconciliation")
            importlib.import_module("customs_assistant.batch.ocr")
        finally:
            builtins.__import__ = real_import
        """
    )
    result: subprocess.CompletedProcess[str] = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
