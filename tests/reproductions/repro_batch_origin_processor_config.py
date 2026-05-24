"""Reproduce the batch origin processor config bridge failure."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

import customs_assistant.batch.classification as batch_classification
from customs_assistant.batch.classification import BatchClassifier


class DummyOriginEngine:
    """Minimal engine stub for exercising batch processor wiring."""

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs


def main() -> int:
    original_engine = batch_classification.OriginEngine
    batch_classification.OriginEngine = DummyOriginEngine
    try:
        processor = BatchClassifier()._get_origin_processor()
    except AttributeError as exc:
        print(f"FAIL: stale origin config bridge still accesses removed attributes: {exc}")
        return 1
    finally:
        batch_classification.OriginEngine = original_engine

    engine = processor.engine
    if not isinstance(engine, DummyOriginEngine):
        print("FAIL: batch origin processor did not use the stubbed engine")
        return 1
    if engine.args or engine.kwargs:
        print(f"FAIL: batch origin processor still passed legacy engine args: {engine.kwargs!r}")
        return 1

    print("PASS: batch origin processor uses OriginEngine() without legacy config attrs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
