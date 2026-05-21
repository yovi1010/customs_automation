"""FastHTML sprint tracker page."""

import hmac
import os
from enum import StrEnum

from fasthtml.common import *
from pydantic import BaseModel, Field


class SprintStatus(StrEnum):
    """Sprint workflow states shown on the board."""

    BLOCKED = "Blocked"
    BACKLOG = "Backlog"
    READY = "Ready"
    IN_PROGRESS = "In Progress"
    REVIEW = "Review"
    DONE = "Done"


class SprintTask(BaseModel):
    """A single sprint ticket displayed on the tracker board."""

    ticket_id: str = Field(description="Stable sprint ticket identifier.")
    title: str = Field(description="Short ticket title.")
    status: SprintStatus = Field(description="Current sprint status.")
    owner: str = Field(default="Codex", description="Ticket owner or assignee.")
    description: str = Field(default="", description="Implementation scope or acceptance criteria.")
    notes: str = Field(default="", description="Short implementation note.")
    branch: str = Field(default="", description="Associated branch or PR hint.")


SPRINT_TITLE = "Sprint Tracker"
SPRINT_GOAL = "Keep one clear view of what we are building, what is blocked, and what is done."
SPRINT_SESSION_KEY = "sprint_owner_auth"

SPRINT_TASKS: list[SprintTask] = [
    SprintTask(
        ticket_id="SPR-001",
        title="Create the HTML sprint tracker page",
        status=SprintStatus.DONE,
        owner="Codex",
        description="Add a repo-owned FastHTML board that can act as the current sprint memory.",
        notes="Rendered as a FastHTML page instead of a markdown note.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-002",
        title="Expose the tracker at /sprint",
        status=SprintStatus.DONE,
        owner="Codex",
        description="Register a first-class route so the tracker is reachable from the running app.",
        notes="Adds a route so the board is easy to open from the app.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-003",
        title="Add status updates for each ticket",
        status=SprintStatus.DONE,
        owner="Codex",
        description="Show tickets by workflow lane and keep progress counters visible.",
        notes="Track Blocked, Backlog, Ready, In Progress, Review, and Done.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-004",
        title="Link the tracker from the landing page",
        status=SprintStatus.DONE,
        owner="Codex",
        description="Make the board discoverable from the home screen.",
        notes="Make the board discoverable from the home screen.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-005",
        title="Persist sprint tickets outside source code",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description="Move ticket data into a JSON/SQLite store if we need app-editable shared memory.",
        notes="Optional follow-up after the static in-repo tracker proves useful.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-006",
        title="Load full TARIC baseline database export",
        status=SprintStatus.REVIEW,
        owner="Codex",
        description=(
            "Accept the complete TARIC Excel database package and parse all baseline tables into "
            "a normalized local staging state."
        ),
        notes="Full baseline XLSX folders now stage into normalized table-level JSON with diagnostics.",
        branch="ticket-SPR-006",
    ),
    SprintTask(
        ticket_id="SPR-007",
        title="Join TARIC baseline relationship tables",
        status=SprintStatus.READY,
        owner="Codex",
        description=(
            "Connect duties, measure conditions, measure footnotes, legal basis, geographical "
            "areas, additional-code descriptions, certificates, declarable codes, and nomenclature."
        ),
        notes="Builds on the XLSX package parser already added for daily ZIPs.",
        branch="codex/taric-baseline-replay",
    ),
    SprintTask(
        ticket_id="SPR-008",
        title="Create TARIC daily delta downloader",
        status=SprintStatus.BLOCKED,
        owner="Codex",
        description=(
            "Scrape or query the official raw-data folder, detect new daily ZIPs, download them, "
            "and store immutable bronze artifacts with timestamps and checksums."
        ),
        notes="Needs the official folder URL or browser entry point used for the TARIC daily ZIPs.",
        branch="codex/taric-delta-downloader",
    ),
    SprintTask(
        ticket_id="SPR-009",
        title="Replay TARIC baseline plus deltas",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Apply TARIC publication actions in order so INSERT, UPDATE, and delete-like rows "
            "produce one current normalized TARIC state."
        ),
        notes="Daily ZIPs are patches, not standalone corpora.",
        branch="codex/taric-delta-replay",
    ),
    SprintTask(
        ticket_id="SPR-010",
        title="Rebuild production content from TARIC state",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Emit official_measures.json, rebuild content.db, refresh manifest counts, and "
            "generate diagnostics from the normalized TARIC baseline plus replayed deltas."
        ),
        notes="This is the point where TARIC coverage becomes authoritative in runtime.",
        branch="codex/taric-production-content",
    ),
    SprintTask(
        ticket_id="SPR-011",
        title="Build optional Origin vector index",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Choose OpenAI or Ollama embeddings, generate the Chroma sidecar index, update "
            "manifest vector metadata, and verify runtime fallback when vectors are absent."
        ),
        notes="SQLite exact plus FTS already works; vector search remains optional.",
        branch="codex/origin-vector-index",
    ),
    SprintTask(
        ticket_id="SPR-012",
        title="Expand official origin treaty coverage",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Add official-source ingestion for remaining agreements such as EU-Korea, "
            "Switzerland/EFTA, Turkey, Singapore, Vietnam, and GSP variants."
        ),
        notes="Priority treaties PEM 2023, CETA, EU-Japan, and UK-EU are already ingested.",
        branch="codex/origin-treaty-expansion",
    ),
    SprintTask(
        ticket_id="SPR-013",
        title="Triage UK-EU duplicate PSR warnings",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Decide how original TCA rules and Annex 3 update rows should coexist, then "
            "suppress or resolve expected duplicate range diagnostics without losing citations."
        ),
        notes="Current warnings are non-blocking but noisy.",
        branch="codex/origin-psr-quality",
    ),
    SprintTask(
        ticket_id="SPR-014",
        title="Manual Chat and Batch regulatory smoke test",
        status=SprintStatus.READY,
        owner="Codex",
        description=(
            "Run representative product and document flows to verify origin citations, TARIC "
            "warnings, coverage banners, exports, and audit lineage in the UI."
        ),
        notes="Automated tests pass, but real workflow wording still needs a human pass.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-015",
        title="Clean test-suite noise",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Remove classifier destructor logging errors after pytest closes streams and address "
            "Pydantic deprecation warnings around model_fields access."
        ),
        notes="Not blocking, but it makes future test runs harder to read.",
        branch="codex/test-noise-cleanup",
    ),
]


def sprint_owner_password() -> str:
    """Return the configured sprint owner password.

    Returns:
        The dedicated sprint password, falling back to the admin password when
        a dedicated value is not configured.
    """

    return os.getenv("CUSTOMS_SPRINT_PASSWORD") or os.getenv("CUSTOMS_ADMIN_PASSWORD", "")


def sprint_is_authorized(session: object) -> bool:
    """Return whether the current session may view the sprint board.

    Args:
        session: FastHTML/Starlette session mapping.

    Returns:
        ``True`` when the session has sprint-owner or existing admin auth.
    """

    if not isinstance(session, dict):
        return False
    return bool(session.get(SPRINT_SESSION_KEY) or session.get("admin_auth"))


def verify_sprint_password(password: object) -> bool:
    """Validate a submitted sprint-board password.

    Args:
        password: Password value from a submitted form.

    Returns:
        ``True`` when a password is configured and the submitted value matches.
    """

    configured = sprint_owner_password()
    if not configured or not isinstance(password, str):
        return False
    return hmac.compare_digest(password, configured)


def render_sprint_login(*, invalid: bool = False) -> object:
    """Render the owner-only sprint-board login form.

    Args:
        invalid: Whether to show an invalid-password message.

    Returns:
        A FastHTML element tree for the password gate.
    """

    return Div(
        Style(
            """
            .sprint-login-shell {
                background: #F8FAFC;
                min-height: calc(100vh - 56px);
                padding: 24px;
                display: flex;
                align-items: flex-start;
                justify-content: center;
                font-family: Inter, Segoe UI, Roboto, sans-serif;
            }
            .sprint-login-panel {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 24px;
                margin-top: 48px;
                width: 100%;
                max-width: 480px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
            }
            .sprint-login-title {
                font-size: 20px;
                font-weight: 700;
                color: #0F172A;
                margin-bottom: 8px;
            }
            .sprint-login-copy {
                color: #475569;
                font-size: 14px;
                line-height: 1.5;
                margin-bottom: 16px;
            }
            """
        ),
        Div(
            H1("Owner sprint board", cls="sprint-login-title"),
            P("Enter the owner password to view repository planning tickets.", cls="sprint-login-copy"),
            Form(
                Input(
                    type="password",
                    name="password",
                    placeholder="Owner password",
                    cls="form-control mb-3",
                    autocomplete="current-password",
                ),
                Button("Open board", type="submit", cls="btn btn-primary"),
                *(
                    [
                        P(
                            "Invalid password. Try again.",
                            cls="text-danger small mt-3 mb-0",
                        )
                    ]
                    if invalid
                    else []
                ),
                hx_post="/sprint/login",
                hx_target="#sprint-owner-content",
                hx_swap="outerHTML",
            ),
            id="sprint-owner-content",
            cls="sprint-login-panel",
        ),
        cls="sprint-login-shell",
    )


def _status_class(status: SprintStatus) -> str:
    """Return a Bootstrap-compatible badge class for a sprint status."""

    if status is SprintStatus.BLOCKED:
        return "danger"
    if status is SprintStatus.DONE:
        return "success"
    if status is SprintStatus.REVIEW:
        return "warning"
    if status is SprintStatus.IN_PROGRESS:
        return "primary"
    if status is SprintStatus.READY:
        return "info"
    return "secondary"


def _group_tasks(tasks: list[SprintTask]) -> dict[SprintStatus, list[SprintTask]]:
    """Group tasks by sprint status for board rendering."""

    grouped: dict[SprintStatus, list[SprintTask]] = {status: [] for status in SprintStatus}
    for task in tasks:
        grouped[task.status].append(task)
    return grouped


def _progress_percent(tasks: list[SprintTask]) -> int:
    """Compute the completed percentage for the sprint."""

    if not tasks:
        return 0
    done_count = sum(1 for task in tasks if task.status is SprintStatus.DONE)
    return round((done_count / len(tasks)) * 100)


def _task_card(task: SprintTask):
    """Render a single sprint task card."""

    return Div(
        Div(
            Span(task.ticket_id, cls="sprint-ticket"),
            Span(task.status.value, cls=f"badge text-bg-{_status_class(task.status)}"),
            cls="d-flex justify-content-between align-items-center gap-2 mb-2",
        ),
        H3(task.title, cls="sprint-card-title"),
        *([P(task.description, cls="sprint-card-description")] if task.description else []),
        P(task.notes, cls="sprint-card-notes"),
        Div(
            Span("Owner", cls="sprint-meta-label"),
            Span(task.owner, cls="sprint-meta-value"),
            cls="sprint-meta-row",
        ),
        Div(
            Span("Branch", cls="sprint-meta-label"),
            Span(task.branch or "TBD", cls="sprint-meta-value sprint-mono"),
            cls="sprint-meta-row",
        ),
        cls="sprint-task-card",
    )


def render_sprint_page() -> object:
    """Render the sprint tracker page.

    Returns:
        A FastHTML element tree representing the sprint board page.
    """

    grouped = _group_tasks(SPRINT_TASKS)
    progress = _progress_percent(SPRINT_TASKS)

    return Div(
        Style(
            """
            .sprint-shell {
                background: #F8FAFC;
                min-height: calc(100vh - 56px);
                padding: 24px;
                font-family: Inter, Segoe UI, Roboto, sans-serif;
                color: #0F172A;
            }
            .sprint-hero {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 24px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
            }
            .sprint-title {
                font-size: 24px;
                font-weight: 700;
                letter-spacing: -0.02em;
                margin-bottom: 8px;
            }
            .sprint-subtitle {
                color: #64748B;
                font-size: 14px;
                line-height: 1.6;
                margin: 0;
                max-width: 52rem;
            }
            .sprint-stat {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 16px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
                min-height: 100%;
            }
            .sprint-stat-label {
                font-size: 12px;
                text-transform: uppercase;
                letter-spacing: 0.04em;
                color: #64748B;
                margin-bottom: 8px;
            }
            .sprint-stat-value {
                font-size: 24px;
                font-weight: 700;
                color: #0F172A;
                margin: 0;
            }
            .sprint-progress {
                height: 8px;
                border-radius: 999px;
                background: #E2E8F0;
                overflow: hidden;
            }
            .sprint-progress-bar {
                height: 100%;
                background: #2563EB;
            }
            .sprint-column {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 16px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
                min-height: 100%;
            }
            .sprint-column h2 {
                font-size: 16px;
                font-weight: 600;
                margin-bottom: 16px;
                color: #0F172A;
            }
            .sprint-column-count {
                color: #64748B;
                font-size: 12px;
                margin-left: 8px;
                font-weight: 500;
            }
            .sprint-task-card {
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 16px;
                background: #F8FAFC;
            }
            .sprint-task-card + .sprint-task-card {
                margin-top: 16px;
            }
            .sprint-ticket {
                font-family: JetBrains Mono, SF Mono, monospace;
                font-size: 12px;
                font-weight: 600;
                color: #2563EB;
                background: #EFF6FF;
                border: 1px solid #BFDBFE;
                border-radius: 999px;
                padding: 4px 8px;
            }
            .sprint-card-title {
                font-size: 14px;
                font-weight: 600;
                color: #0F172A;
                margin-bottom: 8px;
                line-height: 1.4;
            }
            .sprint-card-notes {
                font-size: 14px;
                color: #334155;
                line-height: 1.5;
                margin-bottom: 16px;
            }
            .sprint-card-description {
                font-size: 13px;
                color: #475569;
                line-height: 1.5;
                margin-bottom: 8px;
            }
            .sprint-meta-row {
                display: flex;
                justify-content: space-between;
                gap: 16px;
                padding-top: 8px;
                border-top: 1px solid #E2E8F0;
                font-size: 12px;
            }
            .sprint-meta-label {
                color: #64748B;
                text-transform: uppercase;
                letter-spacing: 0.04em;
                font-weight: 600;
            }
            .sprint-meta-value {
                color: #0F172A;
                text-align: right;
            }
            .sprint-mono {
                font-family: JetBrains Mono, SF Mono, monospace;
                word-break: break-all;
            }
            .sprint-board-grid {
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
                gap: 16px;
            }
            @media (max-width: 768px) {
                .sprint-shell {
                    padding: 16px;
                }
                .sprint-hero {
                    padding: 16px;
                }
            }
            """
        ),
        Div(
            Div(
                H1(SPRINT_TITLE, cls="sprint-title"),
                P(SPRINT_GOAL, cls="sprint-subtitle"),
                cls="col-12 col-lg-8",
            ),
            Div(
                Div(
                    Div("Sprint progress", cls="sprint-stat-label"),
                    P(f"{progress}%", cls="sprint-stat-value"),
                    Div(
                        Div(cls="sprint-progress-bar", style=f"width: {progress}%"),
                        cls="sprint-progress mt-2",
                    ),
                ),
                cls="sprint-stat",
            ),
            cls="row g-3 align-items-stretch sprint-hero",
        ),
        Div(
            Div(
                Div("Sprint size", cls="sprint-stat-label"),
                P(str(len(SPRINT_TASKS)), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            Div(
                Div("Done", cls="sprint-stat-label"),
                P(str(len(grouped[SprintStatus.DONE])), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            Div(
                Div("In progress", cls="sprint-stat-label"),
                P(str(len(grouped[SprintStatus.IN_PROGRESS])), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            Div(
                Div("Ready", cls="sprint-stat-label"),
                P(str(len(grouped[SprintStatus.READY])), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            Div(
                Div("Blocked", cls="sprint-stat-label"),
                P(str(len(grouped[SprintStatus.BLOCKED])), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            cls="row g-3 mt-4",
        ),
        Div(
            *[
                Div(
                    H2(
                        status.value,
                        Span(str(len(grouped[status])), cls="sprint-column-count"),
                    ),
                    *[_task_card(task) for task in grouped[status]] or [
                        Div(
                            P(
                                "No tickets in this lane yet.",
                                cls="text-secondary mb-0",
                            ),
                            cls="sprint-task-card",
                        )
                    ],
                    cls="sprint-column",
                )
                for status in (
                    SprintStatus.BLOCKED,
                    SprintStatus.BACKLOG,
                    SprintStatus.READY,
                    SprintStatus.IN_PROGRESS,
                    SprintStatus.REVIEW,
                    SprintStatus.DONE,
                )
            ],
            cls="sprint-board-grid mt-4",
        ),
        cls="sprint-shell",
    )
