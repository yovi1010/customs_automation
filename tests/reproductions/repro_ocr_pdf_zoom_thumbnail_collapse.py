"""Reproduce OCR PDF viewer collapse after zoom/switching.

The failure mode is a PDF pane measuring itself while sibling panes are still
participating in layout.  The viewer then keeps a tiny fit scale, so zooming
or switching leaves the PDF rendered as a thumbnail.
"""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import OcrVerificationPanel


def _fake_files() -> list[dict[str, object]]:
    return [
        {"id": 101, "filename": "A_TR.pdf", "is_primary": False},
        {"id": 102, "filename": "commercial_invoice.pdf", "is_primary": True},
        {"id": 103, "filename": "packing_list.pdf", "is_primary": False},
    ]


def main() -> None:
    set_lang("en")
    batch_routes.get_session_batch_files = lambda _session_id: _fake_files()

    html = to_xml(
        OcrVerificationPanel(
            active_file_id=101,
            extracted_text="A.TR MOVEMENT CERTIFICATE",
            session_id="ocr-pdf-collapse",
        )
    )
    route_source = (ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py").read_text(
        encoding="utf-8"
    )
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert 'hidden="hidden" aria-hidden="true" data-pdf-pane="true" id="verify-pdf-pane-102"' in html
    assert "requestAnimationFrame(function() {{ initViewer(); }});" not in route_source
    assert "resizeToContainer" in route_source
    assert "retry:    function() {{ return retryViewer(); }}," in route_source
    assert "document.addEventListener('batch:pdf-activate'" in route_source
    assert "new CustomEvent('batch:pdf-activate'" in main_source


if __name__ == "__main__":
    main()
    print("OCR PDF zoom collapse reproduction passed.")
