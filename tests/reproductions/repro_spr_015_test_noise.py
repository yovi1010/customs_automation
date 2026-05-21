"""Reproduce SPR-015 test-suite noise.

Run this file directly. It fails when classifier cleanup writes logging
tracebacks after a stream has been closed, or when Pydantic emits deprecation
warnings for instance-level ``model_fields`` access.
"""

from __future__ import annotations

import contextlib
import gc
import io
import logging
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (ROOT, SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from customs_assistant.batch.chunked_extractor import ChunkedExtractor  # noqa: E402
from customs_assistant.batch.models import ChunkResult, InvoiceHeader  # noqa: E402
from customs_assistant.classification.classifier import TARICClassifier  # noqa: E402


class _Closable:
    """Minimal closeable dependency for destructor reproduction."""

    def close(self) -> None:
        """Close the fake dependency.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """


def _capture_classifier_destructor_noise() -> str:
    """Capture stderr emitted by classifier cleanup logging.

    Args:
        None.

    Returns:
        Captured stderr content.

    Raises:
        None.
    """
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

    try:
        classifier = TARICClassifier.__new__(TARICClassifier)
        classifier.bti_search = _Closable()
        classifier.ecj_search = _Closable()
        classifier.llm = None

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            classifier.__del__()
            del classifier
            gc.collect()
        return stderr.getvalue()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate
        logging.raiseExceptions = old_raise_exceptions


def _capture_model_fields_warnings() -> list[str]:
    """Capture Pydantic deprecation warnings from model field counting.

    Args:
        None.

    Returns:
        Warning messages emitted during the check.

    Raises:
        None.
    """
    header = InvoiceHeader(invoice_number="INV-001", currency="EUR")
    extractor = ChunkedExtractor.__new__(ChunkedExtractor)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        header.completeness_score()
        extractor._pick_best_header([ChunkResult(chunk_index=0, header=header)])

    return [str(warning.message) for warning in caught if "model_fields" in str(warning.message)]


def main() -> int:
    """Run the reproduction.

    Args:
        None.

    Returns:
        Process exit code.

    Raises:
        None.
    """
    destructor_noise = _capture_classifier_destructor_noise()
    model_fields_warnings = _capture_model_fields_warnings()

    if destructor_noise or model_fields_warnings:
        print("SPR-015 noise reproduced.")
        if destructor_noise:
            print("Destructor logging noise:")
            print(destructor_noise.strip())
        if model_fields_warnings:
            print("Pydantic model_fields warnings:")
            for warning in model_fields_warnings:
                print(f"- {warning}")
        return 1

    print("SPR-015 noise not reproduced.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
