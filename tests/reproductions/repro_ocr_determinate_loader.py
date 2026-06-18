"""Reproduce the multi-document OCR loader UX regression."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import OcrLoadingContainer  # noqa: E402


def _files() -> list[dict[str, object]]:
    """Return a representative five-PDF OCR queue."""

    return [
        {"id": 1, "filename": "invoice_january.pdf", "is_primary": True},
        {"id": 2, "filename": "packing_list_02.pdf", "is_primary": False},
        {"id": 3, "filename": "CMR_transport.pdf", "is_primary": False},
        {"id": 4, "filename": "commercial_inv_4.pdf", "is_primary": False},
        {"id": 5, "filename": "customs_dec_5.pdf", "is_primary": False},
    ]


def main() -> int:
    """Assert OCR loading uses a determinate, document-aware progress card."""

    set_lang("bg")
    html = to_xml(
        OcrLoadingContainer(
            files=_files(),
            completed_file_ids={1, 2},
            current_file_id=3,
        )
    )

    assert "Обработка на 5 документа" in html  # noqa: RUF001
    assert "2 от 5 завършени" in html  # noqa: RUF001
    assert "40%" in html
    assert "invoice_january.pdf" in html
    assert "Извлечен" in html  # noqa: RUF001
    assert "CMR_transport.pdf" in html
    assert "Сканиране" in html  # noqa: RUF001
    assert "customs_dec_5.pdf" in html
    assert "В опашката" in html  # noqa: RUF001
    assert "vibe-batch-spinner" not in html
    assert "vibe-ocr-progress-fill" in html
    print("OCR determinate loader reproduction passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
