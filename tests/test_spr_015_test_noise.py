"""Regression tests for SPR-015 test-suite noise cleanup."""

from __future__ import annotations

import contextlib
import gc
import io
import logging
import warnings

from customs_assistant.batch.chunked_extractor import ChunkedExtractor
from customs_assistant.batch.models import ChunkResult, InvoiceHeader
from customs_assistant.classification.classifier import TARICClassifier


class _Closable:
    """Closeable test double."""

    def __init__(self) -> None:
        """Initialize the test double."""
        self.closed = False

    def close(self) -> None:
        """Record that the test double was closed."""
        self.closed = True


def test_classifier_destructor_cleanup_is_quiet_when_streams_are_closed() -> None:
    """Classifier finalization must not emit logging tracebacks after pytest closes streams."""
    logger = logging.getLogger("customs_assistant.classification.classifier")
    closed_stream = io.StringIO()
    handler = logging.StreamHandler(closed_stream)
    old_raise_exceptions = logging.raiseExceptions
    old_level = logger.level
    old_propagate = logger.propagate

    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logging.raiseExceptions = True
    closed_stream.close()

    bti_search = _Closable()
    ecj_search = _Closable()

    try:
        classifier = TARICClassifier.__new__(TARICClassifier)
        classifier.bti_search = bti_search
        classifier.ecj_search = ecj_search
        classifier.llm = None

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            classifier.__del__()
            del classifier
            gc.collect()

        assert stderr.getvalue() == ""
        assert bti_search.closed
        assert ecj_search.closed
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate
        logging.raiseExceptions = old_raise_exceptions


def test_invoice_header_model_fields_access_is_warning_free() -> None:
    """Header completeness scoring must use class-level Pydantic field metadata."""
    header = InvoiceHeader(invoice_number="INV-001", currency="EUR")
    extractor = ChunkedExtractor.__new__(ChunkedExtractor)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert header.completeness_score() == 2
        assert extractor._pick_best_header([ChunkResult(chunk_index=0, header=header)]) == header

    assert [warning for warning in caught if "model_fields" in str(warning.message)] == []
