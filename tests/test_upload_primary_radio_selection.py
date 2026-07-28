"""Regression coverage for primary-invoice radio selection on upload."""

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import FileQueueItem


def _row(*, file_id: int, primary: bool) -> str:
    return to_xml(
        FileQueueItem(
            {
                "id": file_id,
                "filename": f"invoice-{file_id}.pdf",
                "is_primary": primary,
                "size_bytes": 2048,
                "source_type": "invoice" if primary else "other",
            }
        )
    )


def test_file_rows_use_one_primary_invoice_radio_group() -> None:
    set_lang("bg")
    supporting = _row(file_id=11, primary=False)
    primary = _row(file_id=12, primary=True)

    assert 'type="radio" name="primary_invoice_selection"' in supporting
    assert 'type="radio" name="primary_invoice_selection"' in primary
    assert 'hx-post="/batch/file/11/primary"' in supporting
    assert 'hx-trigger="change"' in supporting
    assert "Задай като основен" not in supporting
    assert 'value="12" checked' in primary


def test_selected_primary_row_has_clear_visual_state_and_badge() -> None:
    set_lang("bg")
    primary = _row(file_id=12, primary=True)
    supporting = _row(file_id=11, primary=False)

    assert 'class="file-item file-item-primary"' in primary
    assert "Основна фактура" in primary
    assert 'class="file-name-row"' in primary
    assert "file-item-primary" not in supporting
