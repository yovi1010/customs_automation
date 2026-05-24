"""Reproduce eager OpenAI imports during origin retriever startup."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"

for path in (str(ROOT_DIR), str(SRC_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

os.environ["CUSTOMS_EMBEDDING_PROVIDER"] = "disabled"

for module_name in list(sys.modules):
    if module_name == "openai" or module_name.startswith("openai."):
        sys.modules.pop(module_name, None)

import customs_assistant.origin.hybrid_retriever  # noqa: F401

if any(
    module_name == "openai" or module_name.startswith("openai.")
    for module_name in sys.modules
):
    raise SystemExit(
        "FAIL: importing customs_assistant.origin.hybrid_retriever imported openai "
        "even though embeddings are disabled."
    )

print("PASS: importing customs_assistant.origin.hybrid_retriever did not import openai.")
