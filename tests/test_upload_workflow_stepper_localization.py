"""Regression coverage for localized batch workflow steps."""

from fasthtml.common import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import WorkflowHeader


def test_upload_workflow_stepper_uses_bulgarian_labels() -> None:
    """The Bulgarian upload flow must not expose English step names."""

    set_lang("bg")
    html = to_xml(WorkflowHeader("upload"))

    assert "Документи" in html
    assert "Проверка" in html
    assert "Класификация и Стойност" in html
    assert "Декларация" in html
    assert "Documents" not in html
    assert "Verification" not in html


def test_upload_workflow_stepper_keeps_english_labels_in_english() -> None:
    """The English locale should retain the established step labels."""

    set_lang("en")
    html = to_xml(WorkflowHeader("upload"))

    assert "Documents" in html
    assert "Verification" in html
    assert "Classification &amp; Value" in html
    assert "Declaration" in html
