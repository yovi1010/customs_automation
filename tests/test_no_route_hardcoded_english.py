"""Localized surface checks for audited chat and batch UI strings."""

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import FileQueueItem, ItemDetailPanel
from app.pages.chat.fasthtml_routes import render_chat_page
from customs_assistant.batch.models import ItemStatus, ProcessedLineItem


def test_chat_attachment_and_mobile_results_copy_are_localized_in_bulgarian() -> None:
    """Route-local English should not leak into audited chat controls."""

    set_lang("bg")
    html = to_xml(render_chat_page(session_id=""))

    assert "Attach evidence" not in html
    assert "View Results" not in html
    assert "Прикачи доказателство" in html
    assert "Виж резултатите" in html


def test_batch_upload_unknown_type_is_localized_in_bulgarian() -> None:
    """Unknown document type should not fall back to English or Other Evidence."""

    set_lang("bg")
    html = to_xml(
        FileQueueItem(
            {
                "id": 1,
                "filename": "invoice.pdf",
                "is_primary": True,
                "source_type": None,
                "size_bytes": 1024,
            }
        )
    )

    assert "Other Evidence" not in html
    assert "Type not detected" not in html
    assert "Типът не е разпознат" in html


def test_batch_detail_ready_and_finality_copy_are_localized_in_bulgarian() -> None:
    """Audited batch detail status copy should honor the active locale."""

    set_lang("bg")
    html = to_xml(
        ItemDetailPanel(
            "job-bg",
            0,
            ProcessedLineItem(
                line_number=1,
                description="Лаптоп",
                taric_code="8517130010",
                classification_candidate_confirmed=True,
                status=ItemStatus.SUCCESS,
            ),
        )
    )

    assert "Ready for reviewer verification" not in html
    assert "AI draft" not in html
    assert "Готово за проверка от експерт" in html
    assert "AI чернова" in html
