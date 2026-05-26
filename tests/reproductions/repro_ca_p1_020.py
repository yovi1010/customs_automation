"""Reproduce CA-P1-020 primary-selection telemetry gap."""

from __future__ import annotations

import logging

from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentReconciler,
)


class _Capture(logging.Handler):
    """Capture log records for the reproduction.

    Args:
        None.

    Returns:
        None.

    Raises:
        None.
    """

    def __init__(self) -> None:
        """Initialize the in-memory log capture.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """

        super().__init__(level=logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Store a log record.

        Args:
            record: Log record emitted by the reconciler.

        Returns:
            None.

        Raises:
            None.
        """

        self.records.append(record)


def main() -> None:
    """Run the telemetry reproduction.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If primary-selection telemetry is absent.
    """

    logger = logging.getLogger("customs_assistant.batch.document_intelligence")
    capture = _Capture()
    logger.addHandler(capture)
    logger.setLevel(logging.INFO)
    try:
        DocumentReconciler().reconcile_documents(
            [
                DocumentInput(
                    filename="commercial_invoice.pdf",
                    text="Commercial Invoice\nProduct Widgets\nGoods value 100.00 EUR",
                    is_primary=True,
                ),
                DocumentInput(
                    filename="packing_list.pdf",
                    text="Packing List\nProduct Widgets\nGross Weight: 10 kg",
                ),
            ]
        )
    finally:
        logger.removeHandler(capture)

    events = {getattr(record, "event", "") for record in capture.records}
    assert "primary_selected_single_ci" in events


if __name__ == "__main__":
    main()
