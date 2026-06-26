"""Regression tests for Huzur SET_4 OCR document handling."""

from __future__ import annotations

from tests.reproductions.repro_huzur_set4_document_regressions import main


def test_huzur_set4_document_regressions() -> None:
    """Commercial invoice, CMR, e-Fatura, and packing list OCR stay usable."""

    main()
