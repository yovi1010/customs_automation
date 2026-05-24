"""Tests for embedding provider startup behavior."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_origin_hybrid_retriever_import_does_not_eagerly_import_openai() -> None:
    """Importing the origin retriever should not load OpenAI with embeddings disabled."""

    root_dir = Path(__file__).resolve().parents[1]
    reproduction_script = (
        root_dir / "tests" / "reproductions" / "repro_origin_lazy_openai_import.py"
    )
    env = os.environ.copy()
    env["CUSTOMS_EMBEDDING_PROVIDER"] = "disabled"
    env["PYTHONIOENCODING"] = "utf-8"

    result = subprocess.run(
        [sys.executable, str(reproduction_script)],
        capture_output=True,
        text=True,
        cwd=root_dir,
        env=env,
        timeout=15,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS:" in result.stdout
