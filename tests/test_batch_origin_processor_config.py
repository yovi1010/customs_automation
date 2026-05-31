"""Regression coverage for batch origin processor engine wiring."""

from __future__ import annotations

import customs_assistant.core.services.origin_service as origin_service
from customs_assistant.batch.classification import BatchClassifier


class DummyOriginEngine:
    """Minimal engine stub for batch processor construction tests."""

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs


def test_batch_origin_processor_uses_app_configured_engine(monkeypatch) -> None:
    """Batch origin setup should not read removed legacy db/chroma config fields."""

    monkeypatch.setattr(origin_service, "OriginEngine", DummyOriginEngine)

    processor = BatchClassifier()._get_origin_processor()

    assert isinstance(processor.service.engine, DummyOriginEngine)
    assert processor.service.engine.args == ()
    assert processor.service.engine.kwargs == {}
