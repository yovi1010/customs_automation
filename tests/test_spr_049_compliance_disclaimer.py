"""Tests for SPR-049 compliance responsibility messaging."""

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.components.banner import RESPONSIBILITY_NOTICE_BODY, responsibility_notice
from app.pages.batch.fasthtml_routes import render_batch_page
from app.pages.chat.fasthtml_routes import render_chat_page
from app.pages.landing.routes import render_landing
from app.pages.sprint.routes import SPRINT_TASKS, SprintStatus


def test_responsibility_notice_states_advisory_draft_and_human_owner() -> None:
    """The shared notice should state the customs responsibility model clearly."""

    set_lang("en")
    html = to_xml(responsibility_notice())

    assert "AI draft only" in html
    assert "advisory drafts for human review" in html
    assert "declarant or customs broker remains responsible" in html
    assert "before any customs submission" in html


def test_responsibility_notice_is_hidden_from_workspace_entry_points() -> None:
    """Chat and Batch reclaim workspace height while keeping the shared component available."""

    assert RESPONSIBILITY_NOTICE_BODY not in to_xml(render_chat_page(session_id=""))
    assert RESPONSIBILITY_NOTICE_BODY not in to_xml(render_batch_page(session_id="spr-049"))

    assert RESPONSIBILITY_NOTICE_BODY not in to_xml(render_landing())


def test_spr_049_ticket_is_done_on_master() -> None:
    """The sprint board should reflect the merged SPR-049 state."""

    task = next(task for task in SPRINT_TASKS if task.ticket_id == "SPR-049")

    assert task.status is SprintStatus.DONE
    assert task.branch == "master"
    assert "reusable advisory-draft responsibility notice" in task.notes
