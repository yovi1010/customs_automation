import json
import re
from pathlib import Path

from fasthtml.common import *

from app.i18n import t


def get_taric_url(taric_code, lang="en"):
    """Build a link to the EU TARIC measures page for a given code."""
    clean = "".join(filter(str.isdigit, taric_code))
    return f"https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp?Taric={clean}&Lang={lang}&GoodsText=&Domain=TARIC&MeasType=&StartPub=&EndPub=&MeasExpr=&DatePicker="


def _render_markdown(text):
    """Convert markdown text to HTML for display in assistant bubbles."""
    if not text:
        return ""
    html = text
    html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html)
    html = re.sub(r"\*(.+?)\*", r"<em>\1</em>", html)
    html = re.sub(r"^- (.+)$", r"<li>\1</li>", html, flags=re.MULTILINE)
    html = re.sub(
        r"(<li>.*?</li>(\s*<li>.*?</li>)*)", r"<ul>\1</ul>", html, flags=re.DOTALL
    )
    html = re.sub(r"\n{2,}", "</p><p>", html)
    html = html.replace("\n", "<br>")
    html = f"<p>{html}</p>" if not html.startswith("<") else html
    return html


def _parse_reasoning(reasoning_data):
    """Parse reasoning data into structured FastHTML elements.

    Accepts either:
    - A dict (full classification data) — preferred, can access confidence_reasoning
    - A string (legacy JSON string) — backward compatibility

    Priority:
    1. Extract confidence_reasoning and render as human-readable body text (Ideal State)
    2. Fall back to reasoning/reasoning_text/explanation fields
    3. If data cannot be parsed, display formatted key-value list (Fallback UI)
       - Keys: Slate-900 Bold (#0F172A, 600 weight)
       - Values: Slate-700 Regular (#334155, 400 weight)
    """
    # Handle dict input (preferred path)
    if isinstance(reasoning_data, dict):
        data = reasoning_data
    # Handle string input (legacy — attempt JSON parse)
    elif isinstance(reasoning_data, str):
        if not reasoning_data:
            return P("No reasoning provided.", cls="text-muted fst-italic")
        try:
            data = json.loads(reasoning_data)
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
        except (json.JSONDecodeError, ValueError):
            # Not JSON — render as styled body text
            return Div(
                NotStr(_render_markdown(reasoning_data)), cls="vibe-reasoning-text"
            )
    else:
        return P("No reasoning provided.", cls="text-muted fst-italic")

    # At this point, data is a dict

    # Build structured view from known JSON keys
    elements = []

    # PRIORITY 1: confidence_reasoning → render as primary body text (Ideal State per Ticket 3)
    confidence_reasoning = data.get("confidence_reasoning")
    if confidence_reasoning:
        elements.append(
            Div(
                NotStr(_render_markdown(str(confidence_reasoning))),
                cls="vibe-reasoning-body",
            ),
        )

    # PRIORITY 2: Fallback to reasoning/reasoning_text/explanation if no confidence_reasoning
    if not confidence_reasoning:
        reasoning_body = (
            data.get("reasoning")
            or data.get("reasoning_text")
            or data.get("explanation")
        )
        if reasoning_body:
            elements.append(
                Div(
                    NotStr(_render_markdown(str(reasoning_body))),
                    cls="vibe-reasoning-body",
                )
            )

    # Secondary fields: taric_code → monospace styled
    taric_code = data.get("taric_code") or data.get("taric_code_formatted")
    if taric_code:
        elements.append(
            Div(
                Span(str(taric_code), cls="vibe-reasoning-code"),
                cls="vibe-reasoning-field",
            )
        )

    # description → body text
    description = data.get("description")
    if description:
        elements.append(
            Div(
                Span(str(description), cls="vibe-reasoning-body"),
                cls="vibe-reasoning-field",
            )
        )

    # confidence → semantic badge
    confidence = data.get("confidence")
    if confidence:
        conf_val = str(confidence).lower()
        conf_cls = "vibe-conf-low"
        if conf_val == "high":
            conf_cls = "vibe-conf-high"
        elif conf_val == "medium":
            conf_cls = "vibe-conf-medium"
        elements.append(
            Div(
                Span(str(confidence).upper(), cls=f"vibe-reasoning-badge {conf_cls}"),
                cls="vibe-reasoning-field",
            )
        )

    # Fallback UI: Any remaining unknown keys → key/value rows
    # Keys in Slate-900 Bold, Values in Slate-700 Regular
    # Exclude fields that have their own accordions or are complex structures
    known_keys = {
        "taric_code",
        "taric_code_formatted",
        "description",
        "reasoning",
        "reasoning_text",
        "explanation",
        "confidence",
        "confidence_reasoning",
        # Fields with their own accordions/sections
        "alternatives",
        "bti_references",
        "ecj_rulings",
        "legal_notes_used",  # Has its own accordion
        # Complex nested structures not suitable for simple key-value display
        "needs_clarification",
        "clarification_question",
        "clarification_reason",
        "best_guess_code",
        "best_guess_description",
    }
    for key, value in data.items():
        if key not in known_keys and value:
            elements.append(
                Div(
                    Span(f"{key}: ", cls="vibe-reasoning-fallback-label"),
                    Span(str(value), cls="vibe-reasoning-fallback-value"),
                    cls="vibe-reasoning-fallback-row",
                )
            )

    if not elements:
        # No structured content found — render raw data as fallback
        raw_str = str(reasoning_data)
        return Div(NotStr(_render_markdown(raw_str)), cls="vibe-reasoning-text")

    return Div(*elements, cls="vibe-reasoning-structured")


# --- Customs Hierarchy JSON Lookup ---
_hierarchy_data = None


def _find_hierarchy_json() -> Path | None:
    """
    Locate customs_hierarchy.json robustly across three scenarios:
      1. Normal project run   — file is under src/customs_assistant/data/
      2. Git worktree run     — worktree has a .git *file* pointing at the
                                common .git dir in the main project root
      3. Installed package    — data is bundled inside the installed package
    """
    _rel = (
        Path("src")
        / "customs_assistant"
        / "data"
        / "hs_notes"
        / "customs_hierarchy.json"
    )

    # Walk up the directory tree from this source file
    cursor = Path(__file__).resolve().parent
    for _ in range(10):
        candidate = cursor / _rel
        if candidate.exists():
            return candidate

        # If there's a .git FILE (not dir) here, this is a git worktree.
        # Parse the gitdir to reach the main project root.
        git_entry = cursor / ".git"
        if git_entry.is_file():
            try:
                content = git_entry.read_text(encoding="utf-8").strip()
                if content.startswith("gitdir:"):
                    gitdir_str = content[len("gitdir:") :].strip()
                    gitdir = Path(gitdir_str)
                    if not gitdir.is_absolute():
                        gitdir = (cursor / gitdir).resolve()
                    # gitdir is  <main>/.git/worktrees/<branch-name>
                    # parents[2] is the main project root
                    if len(gitdir.parents) >= 3:
                        main_root = gitdir.parents[2]
                        candidate = main_root / _rel
                        if candidate.exists():
                            return candidate
            except Exception:
                pass

        cursor = cursor.parent

    return None


def _load_hierarchy():
    global _hierarchy_data
    if _hierarchy_data is not None:
        return _hierarchy_data
    try:
        hier_path = _find_hierarchy_json()
        if hier_path:
            with open(hier_path, encoding="utf-8") as f:
                _hierarchy_data = json.load(f)
        else:
            _hierarchy_data = []
    except Exception:
        _hierarchy_data = []
    return _hierarchy_data


def _get_hierarchy_descriptions(clean_taric):
    """
    Look up human-readable descriptions for each level of a TARIC code.
    Returns dict with keys: 'chapter', 'heading', 'subheading'.

    The JSON contains duplicate chapter entries (one with notes, one without)
    and some entries have 0 headings.  We scan ALL matches and prefer the one
    that actually contains heading data.
    """
    descs = {}
    try:
        data = _load_hierarchy()
        chapter_int = str(int(clean_taric[:2]))  # "04" -> "4", "44" -> "44"
        chapter_padded = clean_taric[:2]  # "44"
        heading_code = clean_taric[:4]  # e.g. "4415"
        sub_code = f"{clean_taric[:4]}.{clean_taric[4:6]}"  # e.g. "4415.20"

        # Collect all chapter candidates (may be duplicated with different completeness)
        candidates = []
        for section in data:
            for chapter in section.get("chapters", []):
                ch_num = str(chapter.get("number", ""))
                if ch_num in (chapter_int, chapter_padded):
                    candidates.append(chapter)

        # Prefer the candidate that has the most headings (richest data)
        candidates.sort(key=lambda c: len(c.get("headings", [])), reverse=True)

        for chapter in candidates:
            raw_title = chapter.get("title", "").strip()
            # Strip appended legal notes: everything from " Notes." / " Note." onwards
            for _sep in (" Notes.", " Note.", "\n"):
                if _sep in raw_title:
                    raw_title = raw_title.split(_sep)[0].strip()
                    break
            if raw_title and "chapter" not in descs:
                descs["chapter"] = raw_title

            for heading in chapter.get("headings", []):
                if heading.get("code", "") == heading_code:
                    descs["heading"] = heading.get("description", "").rstrip(".")
                    for sub in heading.get("subheadings", []):
                        if sub.get("code", "") == sub_code:
                            descs["subheading"] = (
                                sub.get("description", "")
                                .strip()
                                .lstrip("- ")
                                .rstrip(".")
                            )
                            break
                    break  # found the heading we need

            if "heading" in descs:
                break  # no need to check further candidates
    except Exception:
        pass
    return descs


# Phase 1: Simple Database for Session-based chat history
db = database("data/chat_history.db")
messages = db.t.messages

# Ensure table exists and has all columns
if messages not in db.t:
    messages.create(
        id=int,
        role=str,
        content=str,
        timestamp=str,
        data=str,
        image_base64=str,
        module=str,
        session_id=str,
        pk="id",
    )
else:
    cols = [c.name for c in messages.columns]
    if "data" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN data TEXT")
    if "image_base64" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN image_base64 TEXT")
    if "module" not in cols:
        db.execute(
            "ALTER TABLE messages ADD COLUMN module TEXT DEFAULT 'classification'"
        )
    if "session_id" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN session_id TEXT")
        db.execute("UPDATE messages SET session_id = 'legacy' WHERE session_id IS NULL")


def get_session_messages(session_id: str):
    """Return all messages for a given session, ordered by id."""
    return messages.rows_where("session_id = ?", [session_id], order_by="id")


def get_session_module_messages(session_id: str, module: str):
    """Return messages for a session filtered by module, ordered by id."""
    return messages.rows_where(
        "session_id = ? AND module = ?", [session_id, module], order_by="id"
    )

_TAB_WELCOME_COPY = {
    "classification": (
        "Let's classify your product.",
        "I'll find the correct TARIC / CN code based on your description.",
        "What are you looking to classify?",
    ),
    "origin": (
        "Let's determine the preferential origin.",
        "I'll check if your product qualifies for reduced or zero duties under applicable trade agreements.",
        "What product would you like to check origin for?",
    ),
    "valuation": (
        "Let's calculate the customs value and duties.",
        "I'll compute the customs value using EU UCC methods (Articles 70-74).",
        "Please describe your product or provide a TARIC code and invoice value.",
    ),
}


def WelcomeCard(tab: str = "classification", oob: bool = False):
    """Tab-aware welcome message rendered in the left chat panel."""
    title, body, prompt = _TAB_WELCOME_COPY.get(
        tab, _TAB_WELCOME_COPY["classification"]
    )

    card = Div(
        Div(I(cls="bi bi-box-seam"), cls="vibe-avatar"),
        Div(
            P(f"👋 {title}", cls="font-semibold text-slate-900 mb-2"),
            P(
                t("chat.describe_product"),
                cls="text-slate-600 mb-3",
            ),
            P(prompt, cls="font-medium text-slate-900"),
            P(
                t("chat.ask_describe"),
                cls="text-xs text-slate-500 mt-1 italic",
            ),
            cls="vibe-welcome-card",
        ),
        cls="vibe-msg animate-in",
        id="welcome-card",
    )

    if oob:
        # Wrap in a container with OOB swap to prevent duplicate rendering
        return Div(card, hx_swap_oob="true", style="display:none;")
    return card


def ChatHistoryContent(module: str = "classification", session_id: str = ""):
    """Render full chat area content (welcome card + messages) for a given module and session."""
    if session_id:
        module_msgs = list(get_session_module_messages(session_id, module))
    else:
        module_msgs = [
            m
            for m in messages()
            if (m.get("module") or "classification") == module
            and m.get("content") != "welcome"
        ]
    module_msgs = [m for m in module_msgs if m.get("content") != "welcome"]
    return Div(
        WelcomeCard(module),
        *[ChatMessage(m) for m in module_msgs],
        id="chat-area",
        cls="vibe-chat-area",
    )


def ChatMessage(msg):
    """Component to render a single message bubble following Vibe UI."""
    is_user = msg["role"] == "user"
    is_welcome = msg["content"] == "welcome"
    data = None
    if msg.get("data"):
        try:
            data = json.loads(msg["data"])
        except:
            pass

    avatar_icon = "bi-person" if is_user else "bi-box-seam"

    if is_welcome:
        return WelcomeCard()

    if is_user:
        return Div(
            Div(msg["content"], cls="vibe-bubble vibe-user-bubble animate-in"),
            Div(I(cls="bi bi-person"), cls="vibe-avatar"),
            cls="vibe-msg vibe-msg-user animate-in slide-in-from-right-4",
            id=f"msg-{msg['id']}",
        )

    # Bot Message - Check if it's a classification result
    if data and data.get("classification"):
        c = data["classification"]
        taric = c.get("taric_code_formatted") or c.get("taric_code")
        desc = c.get("description")

        # Classification Card - Ticket 5.1: Flattened structure
        card = Div(
            Div(I(cls="bi bi-box-seam"), cls="vibe-avatar"),
            Div(
                Div(
                    I(cls="bi bi-check-circle-fill text-success me-2"),
                    Span(t("msg.classification_complete"), cls="font-medium text-slate-900"),
                    cls="flex items-center gap-2 mb-2",
                ),
                P(
                    t("msg.suggested_classification"),
                    cls="vibe-classification-intro mb-3",
                ),
                Div(
                    Span(taric, cls="vibe-taric-code-text"),
                    Div(desc, cls="vibe-taric-chat-desc"),
                    Button(
                        t("btn.view_details"),
                        cls="vibe-details-btn",
                        onclick="event.preventDefault(); htmx.ajax('GET', '/chat/tabs/classification', {target: '#results-panel', swap: 'innerHTML'}); document.querySelectorAll('.vibe-tab-btn').forEach(b => b.classList.remove('active')); document.querySelector('[onclick*=\\'/chat/tabs/classification\\']').classList.add('active');",
                    ),
                    cls="vibe-taric-chat-card",
                ),
            ),
            cls="vibe-msg animate-in slide-in-from-left-4 mb-2",
            id=f"msg-{msg['id']}",
        )

        # Follow-up prompt bubble if present
        prompt = data.get("input_prompt")
        if prompt:
            prompt_bubble = Div(
                Div(I(cls="bi bi-box-seam"), cls="vibe-avatar"),
                Div(prompt, cls="vibe-bubble vibe-assistant-bubble animate-in"),
                cls="vibe-msg animate-in slide-in-from-left-4",
            )
            return card, prompt_bubble

        return card

    # Default Bot Message — render markdown for rich formatting
    return Div(
        Div(I(cls="bi bi-box-seam"), cls="vibe-avatar"),
        Div(
            NotStr(_render_markdown(msg["content"])),
            cls="vibe-bubble vibe-assistant-bubble animate-in",
        ),
        cls="vibe-msg animate-in slide-in-from-left-4",
        id=f"msg-{msg['id']}",
    )


def ChatLoading(msg_id):
    """Component to render a loading state for the assistant."""
    # Return tuple: main bubble + OOB panel update (not nested!)
    bubble = Div(
        Div(I(cls="bi bi-box-seam"), cls="vibe-avatar"),
        Div(
            Span(
                Span(cls="vibe-analyzing-dot"),
                Span(cls="vibe-analyzing-dot"),
                Span(cls="vibe-analyzing-dot"),
                cls="vibe-analyzing-dots",
            ),
            t("chat.analyzing"),
            cls="vibe-analyzing-bubble",
        ),
        cls="vibe-msg animate-in",
        id=f"msg-{msg_id}",
        hx_get=f"/chat/process/{msg_id}",
        hx_trigger="load",
        hx_swap="outerHTML",
    )

    oob_panel = Div(
        LoadingState(),
        id="result-content",
        cls="vibe-panel-content",
        hx_swap_oob="true",
    )

    return bubble, oob_panel


_TAB_PLACEHOLDERS = {
    "classification": "Describe the product to classify or drop a file...",
    "origin": "Describe the product or provide a TARIC code to check its origin...",
    "valuation": "Describe the product or provide an invoice value to calculate duties...",
}


def TabButton(label, icon_cls, active=False, url=None, target=None, swap=None):
    """
    Tab button with onclick handler for carryover prompt logic.
    Note: url/target/swap are used by JS via onclick, NOT as HTMX attributes.
    Using non-hx_ parameter names to prevent FastHTML from adding them as hx-* attributes.
    """
    cls = "vibe-tab-btn"
    if active:
        cls += " active"
    # Derive tab key from url (e.g. "/chat/tabs/classification" → "classification")
    tab_key = url.split("/")[-1] if url else "classification"
    placeholder = _TAB_PLACEHOLDERS.get(tab_key, _TAB_PLACEHOLDERS["classification"])
    return Button(
        I(cls=f"bi {icon_cls}"),
        label,
        cls=cls,
        onclick=f"vibeTabClick(event, this, '{tab_key}', '{url}', '{target}', '{swap}', '{t('chat.placeholder')}')",
    )


def CarryoverInlinePrompt(tab: str, taric: str, desc: str = ""):
    """Inline prompt shown in the results panel when switching tabs with existing classification data."""
    tab_labels = {"origin": t("tabs.origin"), "valuation": t("tabs.valuation")}
    tab_label = tab_labels.get(tab, tab)

    return Div(
        Div(
            Div(
                Div(
                    I(
                        cls="bi bi-arrow-left-right",
                        style="font-size: 1.25rem; color: var(--vibe-blue-600);",
                    ),
                    Div(
                        P(
                            t("panel.carryover_title"),
                            cls="vibe-inline-prompt-title mb-1",
                        ),
                        Div(
                            t("panel.active_classification"),
                            Span(taric, cls="vibe-inline-taric-pill"),
                            Span(f" — {desc}" if desc else "", cls="text-slate-500"),
                            cls="vibe-inline-meta",
                        ),
                        P(
                            t("panel.carryover_body").format(tab_label=tab_label),
                            cls="vibe-inline-body mb-4",
                        ),
                    ),
                    style="display: flex; gap: 0.75rem; align-items: flex-start;",
                ),
                Div(
                    Button(
                        t("btn.use_taric"),
                        cls="vibe-inline-btn vibe-inline-btn-primary",
                        onclick="vibeInlineUseExisting()",
                        type="button",
                    ),
                    Button(
                        t("btn.start_fresh"),
                        cls="vibe-inline-btn vibe-inline-btn-secondary",
                        onclick="vibeInlineStartFresh()",
                        type="button",
                    ),
                    cls="vibe-inline-actions",
                ),
                cls="vibe-inline-prompt",
            ),
            id="carryover-prompt-box",
            cls="vibe-inline-prompt-box",
        ),
        id="carryover-prompt",
        cls="vibe-inline-prompt-container",
    )


def LoadingState():
    """Skeleton loader that mimics the shape of the final classification result card."""
    return Div(
        # Header line — mimics "Classification Complete"
        Div(
            cls="vibe-skeleton-bar vibe-skeleton-bar-sm",
            style="width: 55%; margin-bottom: 0.75rem;",
        ),
        # Intro text line
        Div(
            cls="vibe-skeleton-bar vibe-skeleton-bar-xs",
            style="width: 80%; margin-bottom: 1.25rem;",
        ),
        # TARIC code pill placeholder
        Div(
            Div(
                cls="vibe-skeleton-bar vibe-skeleton-bar-lg",
                style="width: 40%; margin-bottom: 0.5rem;",
            ),
            Div(cls="vibe-skeleton-bar vibe-skeleton-bar-xs", style="width: 65%;"),
            cls="vibe-skeleton-pill",
        ),
        cls="vibe-skeleton-container",
    )


def Accordion(title, content, id, icon=None):
    # Ticket 10: unified card style matching CollapsibleSection
    # Ticket 12: optional SVG icon replaces native emoji; outline/box-shadow reset removes blue focus border
    # Ticket 2: flush accordion — no outer border, 1px bottom divider between items, white background
    toggle_js = (
        f"var b=document.getElementById('{id}');"
        f"var i=this.querySelector('i');"
        f"if(b.style.display==='none'){{b.style.display='';i.classList.replace('bi-chevron-down','bi-chevron-up');}}"
        f"else{{b.style.display='none';i.classList.replace('bi-chevron-up','bi-chevron-down');}}"
    )
    title_el = (
        Div(
            icon,
            Span(title, style="font-size:14px; font-weight:600; color:#0F172A;"),
            style="display:flex; align-items:center; gap:0.5rem;",
        )
        if icon
        else Span(title, style="font-size:14px; font-weight:600; color:#0F172A;")
    )
    return Div(
        Button(
            title_el,
            I(
                cls="bi bi-chevron-down",
                style="font-size:0.75rem; color:#64748B; flex-shrink:0;",
            ),
            type="button",
            onclick=toggle_js,
            cls="vibe-accordion-header",
            style=(
                "width:100%; display:flex; justify-content:space-between; align-items:center;"
                "padding:0.75rem 1rem; background:transparent;"
                "border:none; cursor:pointer;"
                "outline:none; box-shadow:none;"
            ),
        ),
        Div(content, id=id, cls="vibe-accordion-content", style="display:none; background:#FFFFFF; max-width:100%; overflow-wrap:break-word;"),
        cls="vibe-accordion-item",
        style="background:#FFFFFF; border:none; border-radius:0; border-bottom:1px solid #E2E8F0;",
    )


def HierarchyItem(label, description=None, is_last=False):
    """Component to render a level in the classification hierarchy."""
    line_color = "#93c5fd" if is_last else "#CBD5E1"
    line_style = f"width: 1.5rem; height: 1px; margin-top: 0.6rem; flex-shrink: 0; background-color: {line_color};"

    # Ticket 6: Explicit inline styles — Tailwind classes aren't loaded, only Bootstrap 5
    if is_last:
        label_style = "font-size:0.875rem; font-weight:600; color:#1d4ed8;"
    else:
        label_style = "font-size:0.875rem; font-weight:600; color:#1E293B;"

    desc_el = (
        Span(
            f" — {description}",
            style="color:#64748B; font-weight:400; font-size:0.875rem;",
        )
        if description
        else None
    )

    box_style = "padding:0.125rem 0.375rem;"
    if is_last:
        box_style += " background:#eff6ff; border-radius:4px;"

    return Div(
        Div(style=line_style),
        Div(Span(label, style=label_style), desc_el, style=box_style),
        style="display: flex; align-items: flex-start; gap: 1rem;",
    )


def CollapsibleSection(title, content_id, content, initially_open=True):
    """A collapsible card section with a header toggle."""
    chevron = "bi-chevron-up" if initially_open else "bi-chevron-down"
    body_style = "" if initially_open else "display:none;"
    toggle_js = (
        f"var b=document.getElementById('{content_id}');"
        f"var i=this.querySelector('i');"
        f"if(b.style.display==='none'){{b.style.display='';i.classList.replace('bi-chevron-down','bi-chevron-up');}}"
        f"else{{b.style.display='none';i.classList.replace('bi-chevron-up','bi-chevron-down');}}"
    )
    return Div(
        Button(
            Span(title, style="font-size:0.8125rem; font-weight:600; color:#1E293B;"),
            I(cls=f"bi {chevron}", style="font-size:0.75rem; color:#94A3B8;"),
            type="button",
            onclick=toggle_js,
            style=(
                "width:100%; display:flex; justify-content:space-between; align-items:center;"
                "padding:0.75rem 1rem; background:#FFFFFF;"
                "border:none; border-bottom:1px solid #E2E8F0; cursor:pointer;"
                "outline:none; box-shadow:none;"
            ),
        ),
        Div(content, id=content_id, style=body_style),
        style="background:#FFFFFF; border:1px solid #E2E8F0; border-radius:8px; overflow:hidden; margin-bottom:1rem;",
    )


def ErrorState(error_message: str, correlation_id: str = ""):
    """Component to show a friendly error state in the results panel.

    Args:
        error_message: Already-sanitized user-facing message.
        correlation_id: Short ID the user can quote when reporting the issue.
    """
    correlation_block = None
    if correlation_id:
        correlation_block = Div(
            P(
                Span("Error code: ", cls="text-xs text-red-800 uppercase mb-1 text-start"),
                Span(correlation_id, cls="text-xs font-monospace fw-bold text-red-900"),
                cls="text-start mb-2",
            ),
            cls="mb-4 w-100",
        )

    return Div(
        Div(
            I(
                cls="bi bi-exclamation-triangle-fill text-red-500 mb-4",
                style="font-size: 3rem;",
            ),
            H3("Something went wrong", cls="fw-bold text-slate-900 mb-2"),
            P(
                error_message,
                cls="text-slate-600 mb-4",
            ),
            correlation_block,
            Button(
                "Try Again", cls="vibe-details-btn", onclick="window.location.reload()"
            ),
            cls="d-flex flex-column align-items-center text-center p-5 bg-white rounded-4 border border-slate-200 shadow-sm",
        ),
        id="result-content",
        cls="vibe-panel-content p-8 animate-in fade-in",
    )


def LineageDetails(lineage: dict, title: str, content_id: str):
    """Render expandable decision lineage details.

    Args:
        lineage: Serialized result dictionary with lineage fields.
        title: Section title.
        content_id: Unique DOM id for the collapsible body.

    Returns:
        FastHTML component containing lineage rows.
    """
    fields = [
        ("Decision ID", lineage.get("decision_id", "")),
        ("Model Provider", lineage.get("model_provider", "")),
        ("Model ID", lineage.get("model_id", "")),
        ("Prompt SHA", lineage.get("prompt_sha", "")),
        ("TARIC Version", lineage.get("taric_version", "")),
        ("Agreement Version", lineage.get("agreement_version", "")),
        ("Decided At", str(lineage.get("decided_at", ""))[:19]),
        ("Correlation ID", lineage.get("correlation_id", "")),
    ]
    rows = [
        Div(
            Span(label, cls="text-xs text-slate-500"),
            Span(value, cls="text-xs font-monospace text-slate-800 text-break"),
            style="display:grid; grid-template-columns: 136px 1fr; gap:16px; padding:8px 0; border-bottom:1px solid #E2E8F0;",
        )
        for label, value in fields
        if value
    ]
    if not rows:
        return None
    return CollapsibleSection(
        title,
        content_id,
        Div(*rows, style="padding:8px 16px 16px 16px;"),
        initially_open=False,
    )


def _as_list(value):
    """Return a list for optional scalar/list values."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _origin_get(data, origin, key, default=None):
    """Read origin panel fields from current or locally compatible contracts."""
    if key in origin:
        return origin.get(key, default)
    flow = data.get("origin_flow") or data.get("flow_result") or {}
    if isinstance(flow, dict) and key in flow:
        return flow.get(key, default)
    return data.get(key, default)


def _OriginBanner(title, body, icon_cls="bi-info-circle", tone="info"):
    """Render a compact origin status banner."""
    tones = {
        "info": ("#EFF6FF", "#BFDBFE", "#1E40AF"),
        "success": ("#DCFCE7", "#BBF7D0", "#166534"),
        "warning": ("#FEF9C3", "#FDE68A", "#854D0E"),
        "error": ("#FEE2E2", "#FECACA", "#991B1B"),
    }
    bg, border, fg = tones.get(tone, tones["info"])
    return Div(
        Div(
            I(cls=f"bi {icon_cls}", style=f"color:{fg}; font-size:1rem;"),
            Div(
                Div(title, style=f"font-weight:600; color:{fg}; font-size:0.875rem;"),
                Div(body, style="color:#334155; font-size:0.875rem; line-height:1.5;"),
                style="min-width:0;",
            ),
            style="display:flex; gap:0.75rem; align-items:flex-start;",
        ),
        style=(
            f"background:{bg}; border:1px solid {border}; border-radius:8px; "
            "padding:0.75rem 1rem; margin-bottom:1rem;"
        ),
    )


def _render_origin_banners(data, origin):
    """Build optional proof, transport, missing-info, and coverage banners."""
    banners = []

    proof = _origin_get(data, origin, "proof_of_origin")
    accepted_proofs = _origin_get(data, origin, "accepted_proofs", [])
    if isinstance(proof, dict):
        accepted_proofs = proof.get("accepted_proofs") or accepted_proofs
        recommended = proof.get("recommended_proof")
        notes = proof.get("notes")
        proof_parts = []
        if accepted_proofs:
            proof_parts.append(f"Accepted: {', '.join(map(str, accepted_proofs))}.")
        if recommended:
            proof_parts.append(f"Recommended: {recommended}.")
        if notes:
            proof_parts.append(str(notes))
        if proof_parts:
            banners.append(
                _OriginBanner(
                    "Proof of origin",
                    " ".join(proof_parts),
                    icon_cls="bi-file-earmark-check",
                    tone="info",
                )
            )
    elif accepted_proofs:
        banners.append(
            _OriginBanner(
                "Proof of origin",
                f"Accepted: {', '.join(map(str, accepted_proofs))}.",
                icon_cls="bi-file-earmark-check",
                tone="info",
            )
        )

    direct_transport = _origin_get(data, origin, "direct_transport")
    transport_note = _origin_get(data, origin, "direct_transport_note")
    if direct_transport is not None or transport_note:
        if isinstance(direct_transport, dict):
            transport_value = direct_transport.get("status") or direct_transport.get("value")
            transport_note = transport_note or direct_transport.get("note") or direct_transport.get("explanation")
        else:
            transport_value = direct_transport
        if transport_value is True:
            title, tone, icon = "Direct transport confirmed", "success", "bi-truck"
            body = transport_note or "Goods are indicated as transported directly or under customs control."
        elif transport_value is False:
            title, tone, icon = "Direct transport not confirmed", "warning", "bi-exclamation-triangle"
            body = transport_note or "Preferential treatment may require evidence of non-manipulation or customs control during transit."
        else:
            title, tone, icon = "Direct transport", "info", "bi-truck"
            body = str(transport_note or transport_value)
        banners.append(_OriginBanner(title, body, icon_cls=icon, tone=tone))

    missing = _origin_get(data, origin, "missing_information", [])
    missing_items = [str(item) for item in _as_list(missing) if item]
    if missing_items:
        banners.append(
            _OriginBanner(
                "Missing information",
                "; ".join(missing_items),
                icon_cls="bi-list-check",
                tone="warning",
            )
        )

    coverage = (
        _origin_get(data, origin, "coverage")
        or _origin_get(data, origin, "coverage_banner")
        or _origin_get(data, origin, "coverage_warning")
    )
    coverage_gaps = _origin_get(data, origin, "coverage_gaps", [])
    coverage_warnings = _origin_get(data, origin, "coverage_warnings", [])
    coverage_parts = [str(coverage)] if coverage else []
    coverage_parts.extend(str(item) for item in _as_list(coverage_gaps) if item)
    coverage_parts.extend(str(item) for item in _as_list(coverage_warnings) if item)
    if coverage_parts:
        banners.append(
            _OriginBanner(
                "Document coverage",
                "; ".join(coverage_parts),
                icon_cls="bi-shield-check",
                tone="warning",
            )
        )

    return banners


def _render_origin_citations(origin):
    """Render citations from article, rule, or source-style origin fields."""
    citation_rows = []

    for article in _as_list(origin.get("relevant_articles")):
        if not isinstance(article, dict):
            continue
        title = article.get("title") or article.get("article_number") or "Article"
        agreement = article.get("agreement")
        excerpt = article.get("excerpt")
        citation_rows.append(
            Div(
                Div(
                    f"{agreement + ' · ' if agreement else ''}{title}",
                    style="font-weight:600; color:#0F172A; font-size:0.875rem;",
                ),
                P(excerpt, cls="small text-muted mb-0") if excerpt else None,
                style="padding:0.75rem 0; border-bottom:1px solid #E2E8F0;",
            )
        )

    for rule in _as_list(origin.get("applicable_rules")):
        if not isinstance(rule, dict):
            continue
        label = rule.get("article_ref") or rule.get("hs_range") or "Rule of origin"
        agreement = rule.get("agreement")
        rule_text = rule.get("rule_text")
        citation_rows.append(
            Div(
                Div(
                    f"{agreement + ' · ' if agreement else ''}{label}",
                    style="font-weight:600; color:#0F172A; font-size:0.875rem;",
                ),
                P(rule_text, cls="small text-muted mb-0") if rule_text else None,
                style="padding:0.75rem 0; border-bottom:1px solid #E2E8F0;",
            )
        )

    for citation in _as_list(origin.get("citations") or origin.get("sources")):
        if isinstance(citation, str):
            citation_rows.append(P(citation, cls="small text-slate-700 mb-2"))
            continue
        if not isinstance(citation, dict):
            continue
        label = citation.get("title") or citation.get("label") or citation.get("source") or "Citation"
        url = citation.get("url")
        excerpt = citation.get("excerpt") or citation.get("text")
        title_el = A(label, href=url, target="_blank", rel="noopener", cls="text-blue-700") if url else Span(label)
        citation_rows.append(
            Div(
                Div(title_el, style="font-weight:600; font-size:0.875rem;"),
                P(excerpt, cls="small text-muted mb-0") if excerpt else None,
                style="padding:0.75rem 0; border-bottom:1px solid #E2E8F0;",
            )
        )

    if not citation_rows:
        return None

    return CollapsibleSection(
        "Legal citations",
        "sec-origin-citations",
        Div(*citation_rows, style="padding:0 1rem;"),
        initially_open=False,
    )


def _render_non_preferential_result(result):
    """Render the Art. 60 non-preferential origin companion result."""
    if not isinstance(result, dict):
        return None

    country_name = result.get("origin_country_name") or "Undetermined"
    country_code = result.get("origin_country")
    confidence = str(result.get("confidence") or "unknown").upper()
    rule = result.get("rule_applied") or "UCC Art. 60"
    explanation = result.get("explanation") or result.get("processing_assessment")
    assessment = result.get("confidence_reasoning")

    return Div(
        H6("Non-preferential origin", cls="font-semibold text-sm mb-2"),
        Div(
            Div(
                Span(country_name, style="font-weight:600; color:#0F172A;"),
                Span(f" ({country_code})" if country_code else "", cls="text-muted"),
                style="font-size:0.9375rem;",
            ),
            Span(confidence, cls="vibe-reasoning-badge vibe-conf-medium"),
            style="display:flex; justify-content:space-between; align-items:center; gap:1rem;",
        ),
        P(rule, cls="small text-muted mb-2"),
        P(explanation, cls="text-slate-700 mb-2") if explanation else None,
        P(assessment, cls="small text-muted mb-0") if assessment else None,
        style="background:#FFFFFF; border:1px solid #E2E8F0; border-radius:8px; padding:1rem; margin-bottom:1rem;",
    )


def _render_regulatory_warning_blocks(data, result, taric_code, section_id):
    """Render surfaced TARIC regulatory warnings and source links."""
    warning_rows = []
    warning_labels = []
    taric_url = get_taric_url(taric_code) if taric_code else ""

    for warning in _as_list(result.get("regulatory_warnings")):
        if not isinstance(warning, dict):
            continue
        label = warning.get("label") or f"Measure type {warning.get('measure_type_id', 'unknown')}"
        oj_ref = warning.get("regulation_oj_ref")
        manufacturer_required = bool(warning.get("manufacturer_required"))
        additional_code_required = bool(warning.get("additional_code_required"))
        additional_code = warning.get("additional_code")
        quota_order_number = warning.get("quota_order_number")
        licence_required = bool(warning.get("licence_required"))
        document_code = warning.get("document_code")
        document_description = warning.get("document_description")
        severity = str(warning.get("severity") or "warning")
        warning_labels.append(label)
        header = (
            A(label, href=taric_url, target="_blank", rel="noopener", cls="text-blue-700")
            if taric_url
            else Span(label)
        )
        details = []
        if oj_ref:
            details.append(f"OJ reference: {oj_ref}")
        if manufacturer_required:
            details.append("Manufacturer-specific review is required before declaration.")
        if additional_code_required:
            if additional_code:
                details.append(f"Additional TARIC code to verify: {additional_code}.")
            else:
                details.append("Additional TARIC/manufacturer code must be verified.")
        if quota_order_number:
            details.append(f"Quota order number: {quota_order_number}.")
        if licence_required:
            proof_text = document_description or "licence/proof document"
            details.append(f"Check required {proof_text}.")
        if document_code:
            details.append(f"Document code: {document_code}.")
        if severity == "blocked":
            details.append("Do not release without manual customs signoff.")
        warning_rows.append(
            Div(
                Div(header, style="font-weight:600; font-size:0.875rem; color:#0F172A;"),
                P(" ".join(details), cls="small text-muted mb-0") if details else None,
                style="padding:0.75rem 0; border-bottom:1px solid #E2E8F0;",
            )
        )

    if not warning_rows:
        return None, None

    summary = Div(
        Div(
            I(cls="bi bi-exclamation-triangle-fill", style="color:#854D0E; font-size:0.875rem;"),
            Span("Regulatory measures flagged", style="font-weight:600; color:#854D0E; font-size:0.875rem;"),
            cls="d-flex align-items-center gap-2 mb-2",
        ),
        P("; ".join(dict.fromkeys(warning_labels)), cls="small mb-0", style="color:#854D0E;"),
        cls="mt-4 p-3",
        style="background:#FEF9C3; border:1px solid #FDE68A; border-radius:8px;",
    )

    section = CollapsibleSection(
        "Regulatory measures",
        section_id,
        Div(*warning_rows, style="padding:0 1rem;"),
        initially_open=False,
    )
    return summary, section


def _render_valuation_regulatory_warnings(data, valuation):
    """Render valuation-time TARIC regulatory warnings and source links."""
    taric_code = (
        valuation.get("taric_code")
        or (data.get("classification") or {}).get("taric_code")
        or (data.get("item") or {}).get("taric_code")
        or ""
    )
    return _render_regulatory_warning_blocks(
        data,
        valuation,
        taric_code,
        "sec-valuation-regulatory",
    )


def _render_classification_regulatory_warnings(data, classification):
    """Render classification-time TARIC regulatory warnings and review hints."""
    taric_code = classification.get("taric_code") or (data.get("item") or {}).get("taric_code") or ""
    return _render_regulatory_warning_blocks(
        data,
        classification,
        taric_code,
        "sec-classification-regulatory",
    )


def FeedbackWidget(decision_id: str, decision_type: str):
    """Render a thumbs-up/down feedback widget with optional comment field.

    Args:
        decision_id: Stable decision identifier produced by the decision lineage layer.
        decision_type: One of 'classification', 'origin', 'valuation'.
    """
    if not decision_id:
        return None

    widget_id = f"fb-{decision_id.replace('.', '-')}-{decision_type}"
    return Div(
        Div(
            Span("Was this useful?", style="font-size:0.8125rem; font-weight:600; color:#334155; margin-right:0.5rem;"),
            Button(
                I(cls="bi bi-hand-thumbs-up-fill"),
                type="button",
                cls="vibe-feedback-btn vibe-feedback-up",
                style="background:none; border:1px solid #E2E8F0; border-radius:6px; padding:4px 10px; cursor:pointer; color:#64748B; margin-right:4px; transition:all 0.15s;",
                onclick=(
                    f"vibeFeedback('{decision_id}','{decision_type}','up','{widget_id}')"
                ),
                title="Thumbs up — this was useful",
            ),
            Button(
                I(cls="bi bi-hand-thumbs-down-fill"),
                type="button",
                cls="vibe-feedback-btn vibe-feedback-down",
                style="background:none; border:1px solid #E2E8F0; border-radius:6px; padding:4px 10px; cursor:pointer; color:#64748B; margin-right:8px; transition:all 0.15s;",
                onclick=(
                    f"vibeFeedback('{decision_id}','{decision_type}','down','{widget_id}')"
                ),
                title="Thumbs down — this was not useful",
            ),
            id=f"{widget_id}-buttons",
            style="display:flex; align-items:center;",
        ),
        Div(
            Input(
                type="text",
                name="comment",
                placeholder="Optional comment...",
                id=f"{widget_id}-comment",
                style="flex:1; min-width:0; border:1px solid #E2E8F0; border-radius:6px; padding:6px 10px; font-size:0.8125rem; color:#334155;",
            ),
            Button(
                "Submit",
                type="button",
                cls="btn btn-sm btn-outline-secondary",
                style="margin-left:8px; font-size:0.75rem;",
                onclick=(
                    f"vibeFeedback('{decision_id}','{decision_type}',"
                    f"document.getElementById('{widget_id}-sentiment').value,"
                    f"'{widget_id}')"
                ),
            ),
            id=f"{widget_id}-comment-area",
            style="display:none; margin-top:8px;",
        ),
        Input(type="hidden", id=f"{widget_id}-sentiment", value=""),
        Div(
            id=f"{widget_id}-thanks",
            style="display:none; font-size:0.8125rem; color:#166534; font-weight:500;",
        ),
        id=widget_id,
        style="border-top:1px solid #E2E8F0; padding:12px 0 0 0; margin-top:12px;",
    )


def ClassificationState(data):
    c = data.get("classification", {})
    ecj_rulings = data.get("ecj_rulings", [])
    bti_refs = c.get("bti_references", [])

    taric = c.get("taric_code_formatted") or c.get("taric_code", "N/A")
    desc = c.get("description", "N/A")
    reasoning = c.get("reasoning", "")
    confidence = c.get("confidence", "low")

    model_id = c.get("model_id", "") or ""
    taric_version = c.get("taric_version", "") or ""
    decision_id = c.get("decision_id", "")
    decided_at_raw = c.get("decided_at", "") or ""
    decided_at = str(decided_at_raw)[:19] if decided_at_raw else ""

    # Standardize confidence label (handle Enum or string)
    conf_val = getattr(confidence, "value", str(confidence)).lower()
    confidence_label = conf_val.upper()
    conf_cls = "vibe-conf-high"
    conf_icon = "bi-check-circle-fill"
    if confidence_label == "MEDIUM":
        conf_cls = "vibe-conf-medium"
        conf_icon = "bi-exclamation-circle-fill"
    elif confidence_label == "LOW":
        conf_cls = "vibe-conf-low"
        conf_icon = "bi-x-circle-fill"

    alternatives = c.get("alternatives", [])

    # Build hierarchy with descriptions from JSON
    clean_taric = "".join(filter(str.isdigit, taric))
    if len(clean_taric) >= 8:
        hier_descs = _get_hierarchy_descriptions(clean_taric)
        hierarchy_items = [
            HierarchyItem(
                f"Chapter {clean_taric[:2]}",
                description=hier_descs.get("chapter"),
                is_last=False,
            ),
            HierarchyItem(
                f"Heading {clean_taric[:2]}.{clean_taric[2:4]}",
                description=hier_descs.get("heading"),
                is_last=False,
            ),
            HierarchyItem(
                f"Subheading {clean_taric[:4]}.{clean_taric[4:6]}",
                description=hier_descs.get("subheading"),
                is_last=False,
            ),
            HierarchyItem(
                f"CN Code {clean_taric[:4]}.{clean_taric[4:6]}.{clean_taric[6:8]}",
                description=desc,
                is_last=len(clean_taric) < 10,
            ),
        ]
        if len(clean_taric) >= 10:
            hierarchy_items.append(
                HierarchyItem(f"TARIC {taric}", description=desc, is_last=True)
            )
    else:
        hierarchy_items = [HierarchyItem("Awaiting full code...", is_last=True)]

    taric_url = get_taric_url(taric)

    # Accordions (ECJ + BTI)
    accordions = []
    if ecj_rulings:
        ecj_content = Div(
            *[
                Div(
                    A(
                        f"{r.get('case_number')} — {r.get('title')}",
                        href=r.get("url", "#"),
                        target="_blank",
                        cls="text-blue-600 font-bold d-block mb-1",
                    ),
                    P(r.get("summary"), cls="text-sm text-slate-600 mb-2"),
                    Div(
                        f"Relevance: {r.get('relevance')}",
                        cls="text-xs font-semibold text-slate-500 bg-slate-100 px-2.5 py-1 rounded-md inline-block",
                    ),
                    cls="mb-4 pb-3 border-bottom last:border-0",
                )
                for r in ecj_rulings[:5]
            ],
            cls="p-4",
        )
        accordions.append(
            Accordion(
                f"{t('results.legal_precedents_ecj')} — {len(ecj_rulings)}",
                ecj_content,
                "acc-ecj",
                icon=NotStr(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#64748B" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0;"><path d="m16 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z"/><path d="m2 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z"/><path d="M7 21H17"/><path d="M12 3v18"/><path d="M3 7h2c2 0 4-1 4-1s2 1 4 1h2"/></svg>'
                ),
            )
        )

    if bti_refs:
        bti_content = Div(
            *[
                Div(
                    A(
                        r.get("bti_reference"),
                        href="#",
                        cls="text-blue-600 font-bold d-block mb-1",
                    ),
                    Div(
                        Span(
                            f"🏳 {r.get('issuing_country', 'N/A')}",
                            cls="text-xs text-slate-500 me-3",
                        )
                        if r.get("issuing_country")
                        else None,
                        Span("Code: ", cls="text-xs text-slate-500"),
                        Span(
                            r.get("nomenclature_code", ""),
                            cls="text-xs font-monospace fw-bold text-slate-700",
                        ),
                        cls="mb-2",
                    ),
                    P(
                        r.get("description_of_goods", "")[:200],
                        cls="text-sm text-slate-600 mb-2",
                    ),
                    P(
                        Strong("Justification: "),
                        r.get("classification_justification", "N/A")[:300],
                        cls="text-xs text-slate-500 fst-italic mb-2",
                    )
                    if r.get("classification_justification")
                    else None,
                    cls="mb-4 pb-3 border-bottom last:border-0",
                )
                for r in bti_refs
            ],
            cls="p-4",
        )
        accordions.append(
            Accordion(
                f"{t('results.bti_decisions')} — {len(bti_refs)}",
                bti_content,
                "acc-bti",
                icon=NotStr(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#64748B" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0;"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/><line x1="10" y1="9" x2="8" y2="9"/></svg>'
                ),
            )
        )

    # Reasoning body — uses structured parser for JSON, styled body text otherwise
    # Pass full classification dict so parser can extract confidence_reasoning (Ticket 3)
    reasoning_body = Div(_parse_reasoning(c), cls="p-4")

    # Hierarchy body
    hierarchy_body = Div(
        *hierarchy_items,
        style="padding: 1rem 1rem 1.25rem 1.25rem; border-left: 2px solid #E2E8F0; margin-left: 1rem; display: flex; flex-direction: column; gap: 0.75rem;",
    )

    # Alternatives body
    def _alt_item(alt, is_last):
        border = "" if is_last else "border-bottom:1px solid #E2E8F0;"
        return Div(
            Span(
                alt.get("code"),
                style="font-family:monospace; font-weight:700; display:block; margin-bottom:0.25rem; color:#1E293B;",
            ),
            P(
                alt.get("description"),
                style="font-size:0.875rem; color:#475569; margin-bottom:0.5rem;",
            ),
            Div(
                I(
                    cls="bi bi-x-circle-fill me-2",
                    style="color:#DC2626; font-size:0.875rem; flex-shrink:0;",
                ),
                Span(
                    alt.get("reason_rejected"),
                    style="font-size:0.75rem; color:#64748B; font-style:italic;",
                ),
                style="display:flex; align-items:flex-start;",
            ),
            style=f"padding:1rem 1.25rem; {border}",
        )

    alternatives_body = Div(
        *[
            _alt_item(alt, i == len(alternatives) - 1)
            for i, alt in enumerate(alternatives)
        ]
        if alternatives
        else [
            P(
                "No alternatives recorded.",
                style="padding:1rem 1.25rem; font-size:0.875rem; color:#94A3B8; font-style:italic;",
            )
        ]
    )

    # Show provisional banner when confidence is not High
    provisional_banner = None
    if confidence_label != "HIGH":
        needs_clarification = c.get("needs_clarification", False)
        if needs_clarification:
            banner_suffix = t("msg.refine_classification")
        else:
            banner_suffix = t("msg.low_confidence")
        provisional_banner = Div(
            I(cls="bi bi-exclamation-triangle-fill me-2"),
            Span(t("results.provisional_match"), cls="vibe-provisional-banner-title"),
            Span(
                banner_suffix,
                cls="vibe-provisional-banner-text",
            ),
            cls="vibe-provisional-banner",
        )

    regulatory_summary, regulatory_section = _render_classification_regulatory_warnings(data, c)

    return Div(
        Div(
            # TARIC code card
            Div(
                Span(taric, cls="vibe-taric-code-text"),
                Div(
                    A(
                        I(cls="bi bi-box-arrow-up-right"),
                        href=taric_url,
                        target="_blank",
                        cls="vibe-taric-ext-link",
                        title="View on EU TARIC database",
                    ),
                    Button(
                        I(cls="bi bi-clipboard"),
                        type="button",
                        cls="vibe-taric-copy-btn",
                        title="Copy TARIC code",
                        onclick=f"vibeCopyTaric(this, '{taric}')",
                    ),
                    cls="vibe-taric-actions",
                ),
                cls="vibe-taric-card",
            ),
            # Provisional banner — positioned below TARIC code, above description
            provisional_banner,
            regulatory_summary,
            # Description text — Ticket 9: own block, aligns to container left edge
            P(desc, cls="vibe-taric-description"),
            # Confidence badge — Ticket 9: own block, 16px below description via CSS
            Div(
                I(cls=f"bi {conf_icon}"),
                f"{confidence_label} CONFIDENCE",
                cls=f"vibe-conf-pill {conf_cls}",
            ),
            # Collapsible: Classification Reasoning
            CollapsibleSection(
                t("results.classification_reasoning"), "sec-reasoning", reasoning_body
            )
            if reasoning
            else None,
            # Collapsible: Classification Hierarchy
            CollapsibleSection(
                t("panel.classification_hierarchy"), "sec-hierarchy", hierarchy_body
            ),
            regulatory_section,
            # Collapsible: Alternatives Considered
            CollapsibleSection(
                t("results.alternatives"), "sec-alternatives", alternatives_body
            )
            if alternatives
            else None,
            # ECJ / BTI accordions
            Div(*accordions, cls="vibe-accordion") if accordions else None,
            Div(
                Span(
                    f"{model_id} · TARIC {taric_version} · {decided_at}" if model_id or taric_version or decided_at else "",
                    cls="vibe-lineage-footer-text",
                ),
                cls="vibe-lineage-footer",
            ) if model_id or taric_version else None,
            LineageDetails(c, "Decision Lineage", "sec-classification-lineage"),
            FeedbackWidget(decision_id=decision_id, decision_type="classification"),
            cls="vibe-result-inner animate-in",
        ),
        cls="vibe-panel-content",
        id="result-content",
        data_taric_code=taric,
        data_taric_desc=desc,
    )


def OriginState(data):
    o = data.get("origin")
    if not o:
        return Div(
            P("Origin analysis not yet performed.", cls="text-muted p-8"),
            id="result-content",
        )

    model_id = o.get("model_id", "") or ""
    taric_version = o.get("taric_version", "") or ""
    decision_id = o.get("decision_id", "")
    decided_at_raw = o.get("decided_at", "") or ""
    decided_at = str(decided_at_raw)[:19] if decided_at_raw else ""
    banners = _render_origin_banners(data, o)
    citations = _render_origin_citations(o)
    non_preferential_result = (
        _origin_get(data, o, "non_preferential_result")
        or _origin_get(data, o, "non_preferential")
    )
    non_pref_panel = _render_non_preferential_result(non_preferential_result)

    # ORIG-002: Render tri-state status badge.
    # "status" is the canonical field; fall back to legacy qualifies_preferential for
    # any serialized results that predate the schema change.
    status = o.get('status')
    if status == 'likely_qualifies':
        qual_text, qual_cls = t("status.likely_qualifies"), "vibe-origin-qualifies"
    elif status == 'likely_does_not_qualify':
        qual_text, qual_cls = t("status.likely_not_qualifies"), "vibe-origin-not-qualifies"
    elif status == 'requires_more_info':
        qual_text, qual_cls = t("status.requires_info"), "vibe-origin-unknown"
    else:
        # Legacy fallback for pre-ORIG-002 serialised results
        qual = o.get('qualifies_preferential')
        if qual is True:
            qual_text, qual_cls = t("status.qualifies_preference"), "vibe-origin-qualifies"
        elif qual is False:
            qual_text, qual_cls = t("status.does_not_qualify"), "vibe-origin-not-qualifies"
        else:
            qual_text, qual_cls = t("status.unknown_insufficient"), "vibe-origin-unknown"

    return Div(
        Div(
            P(t("panel.origin_pref_analysis"), cls="vibe-section-header"),
            Div(
                Div(Div(qual_text, cls=f"vibe-origin-badge {qual_cls}"), cls="mb-4"),
                P(
                    o.get("explanation", "No explanation provided."),
                    cls="text-slate-700 mb-4",
                ),
                *banners,
                Div(
                    H6(t("results.applicable_rules"), cls="font-semibold text-sm mb-2"),
                    *[
                        Div(
                            P(
                                f"Agreement: {r.get('agreement')}",
                                cls="small fw-bold mb-1",
                            ),
                            P(r.get("rule_text"), cls="small text-muted"),
                            cls="border-start border-3 border-blue-400 ps-3 mb-3",
                        )
                        for r in o.get("applicable_rules", [])
                    ],
                    cls="mb-4",
                )
                if o.get("applicable_rules")
                else None,
                non_pref_panel,
                citations,
                Div(
                    Span(
                        f"{model_id} · TARIC {taric_version} · {decided_at}" if model_id or taric_version or decided_at else "",
                        cls="vibe-lineage-footer-text",
                    ),
                    cls="vibe-lineage-footer",
                ) if model_id or taric_version else None,
                LineageDetails(o, "Decision Lineage", "sec-origin-lineage"),
                FeedbackWidget(
                    decision_id=decision_id,
                    decision_type="origin",
                ),
                cls="vibe-result-inner animate-in",
            ),
        ),
        id="result-content",
        cls="vibe-panel-content",
    )


def ValuationState(data):
    v = data.get("valuation")
    if not v:
        return Div(
            P("Valuation result not yet available.", cls="text-muted p-8"),
            id="result-content",
        )

    model_id = v.get("model_id", "") or ""
    taric_version = v.get("taric_version", "") or ""
    decision_id = v.get("decision_id", "")
    decided_at_raw = v.get("decided_at", "") or ""
    decided_at = str(decided_at_raw)[:19] if decided_at_raw else ""

    breakdown = v.get("breakdown", {})
    steps = breakdown.get("steps", [])
    regulatory_summary, regulatory_section = _render_valuation_regulatory_warnings(data, v)

    return Div(
        Div(
            P(t("panel.customs_value_assessment"), cls="vibe-section-header"),
            Div(
                Div(
                    Div(
                        Div(t("panel.valuation_method_label"), cls="vibe-valuation-label"),
                        Div(
                            v.get("valuation_method", "N/A"), cls="vibe-valuation-value"
                        ),
                        cls="vibe-valuation-card",
                    ),
                    Div(
                        Div(t("panel.final_customs_value"), cls="vibe-valuation-label"),
                        Div(
                            f"€{v.get('customs_value', 0):,.2f}",
                            cls="vibe-valuation-value text-blue-600",
                        ),
                        cls="vibe-valuation-card",
                    ),
                    cls="vibe-valuation-grid",
                ),
                Hr(),
                H6(
                    t("panel.audit_trail"),
                    cls="font-semibold text-slate-800 mb-3",
                ),
                Table(
                    Thead(
                        Tr(
                            Th(t("lbl.description")),
                            Th(t("table.status")),
                            Th("Amount (EUR)"),
                            cls="text-slate-500 small uppercase",
                        )
                    ),
                    Tbody(
                        *[
                            Tr(
                                Td(s.get("label"), cls="small"),
                                Td(
                                    Span(
                                        s.get("category"),
                                        cls=f"badge bg-{'blue-100 text-blue-700' if s.get('category') == 'addition' else 'slate-100 text-slate-700'}",
                                    )
                                ),
                                Td(
                                    f"€{s.get('eur_amount', 0):,.2f}",
                                    cls="text-end font-monospace",
                                ),
                            )
                            for s in steps
                        ]
                    ),
                    cls="table table-sm",
                )
                if steps
                else P("No calculation steps recorded.", cls="text-muted small italic"),
                regulatory_summary,
                Div(
                    Div(
                        (f"Duty Rate: {v.get('duty_rate'):.2f}%"
                         if v.get('duty_rate') is not None
                         else "⚠️ Duty Rate: Pending — Duty Rate Unavailable"),
                        cls="text-sm font-semibold text-slate-700",
                    ),
                    Div(
                        (f"Estimated Duty: €{v.get('duty_amount'):,.2f}"
                         if v.get('duty_amount') is not None
                         else "⚠️ Duty Amount: Pending — Duty Rate Unavailable"),
                        cls="text-sm font-bold text-green-800" if v.get('duty_amount') is not None else "text-sm font-bold text-amber-700",
                    ),
                    cls=(
                        "mt-6 p-4 bg-green-50 border border-green-200 rounded-lg flex justify-between items-center"
                        if v.get('duty_rate') is not None
                        else "mt-6 p-4 bg-amber-50 border border-amber-200 rounded-lg flex justify-between items-center"
                    ),
                ),
                regulatory_section,
                Div(
                    Span(
                        f"{model_id} · TARIC {taric_version} · {decided_at}" if model_id or taric_version or decided_at else "",
                        cls="vibe-lineage-footer-text",
                    ),
                    cls="vibe-lineage-footer",
                ) if model_id or taric_version else None,
                LineageDetails(v, "Decision Lineage", "sec-valuation-lineage"),
                FeedbackWidget(
                    decision_id=decision_id,
                    decision_type="valuation",
                ),
                cls="vibe-result-inner animate-in",
            ),
        ),
        id="result-content",
        cls="vibe-panel-content",
    )


def ClassificationContent():
    """Default content for Classification tab."""
    return Div(
        # Empty state by default
        Div(
            P(
                "Use the chat on the left to describe your product. The classification results will appear here.",
                cls="text-slate-600 mb-4",
            ),
            P("Click an example to try:", cls="text-sm text-slate-500 mb-3"),
            Div(
                A(
                    "Wooden Pallets",
                    I(cls="bi bi-arrow-up-right", style="font-size:0.7rem;"),
                    cls="vibe-example-btn",
                    href="#",
                    onclick="event.preventDefault(); vibeSubmitSuggestion('Дървени палети за транспорт, плоски');",
                ),
                A(
                    "T-shirt",
                    I(cls="bi bi-arrow-up-right", style="font-size:0.7rem;"),
                    cls="vibe-example-btn",
                    href="#",
                    onclick="event.preventDefault(); vibeSubmitSuggestion('Cotton T-shirt');",
                ),
                A(
                    "Battery",
                    I(cls="bi bi-arrow-up-right", style="font-size:0.7rem;"),
                    cls="vibe-example-btn",
                    href="#",
                    onclick="event.preventDefault(); vibeSubmitSuggestion('Lithium-ion battery for laptop');",
                ),
                cls="vibe-example-list",
            ),
            cls="vibe-empty-state animate-in fade-in",
        ),
        cls="vibe-panel-content",
        id="result-content",
    )


def render_chat_page(session_id: str = ""):
    """Complete Chat View Layout using Vibe UI."""
    if session_id:
        history = list(get_session_module_messages(session_id, "classification"))
    else:
        history = [
            m
            for m in messages()
            if (m.get("module") or "classification") == "classification"
            and m.get("content") != "welcome"
        ]
    history = [m for m in history if m.get("content") != "welcome"]

    return Div(
        # Split View
        Div(
            # Left: Chat Panel
            Div(
                # Chat Header
                Div(
                    Div(
                        H3(t("landing.investigate"), cls="vibe-panel-title"),
                        Div(
                            Span(cls="vibe-status-dot"),
                            t("status.session_active"),
                            cls="vibe-session-status",
                        ),
                        cls="d-flex align-items-center gap-3",
                    ),
                    cls="vibe-panel-header",
                ),
                # Messages Area
                Div(
                    WelcomeCard("classification"),
                    *[ChatMessage(m) for m in history],
                    id="chat-area",
                    cls="vibe-chat-area",
                ),
                # Input Area
                Div(
                    # Attachment preview bar (hidden when empty)
                    Div(
                        id="attachment-preview",
                        cls="vibe-attachment-preview",
                        style="display:none;",
                    ),
                    # Max-attachment error toast (hidden by default)
                    Div(
                        id="attachment-error",
                        cls="vibe-attachment-error",
                        style="display:none;",
                    ),
                    Div(
                        # Hidden File Input — accepts images only, multiple, no auto-upload
                        Input(
                            type="file",
                            id="chat-file-input",
                            name="files",
                            accept="image/*",
                            multiple=True,
                            style="display: none;",
                            onchange="vibeAddFiles(this.files)",
                        ),
                        # Image Upload Button
                        Button(
                            I(cls="bi bi-image"),
                            cls="vibe-input-action",
                            onclick="document.getElementById('chat-file-input').click()",
                            type="button",
                        ),
                        # Active tab tracker (hidden — submitted with each message)
                        Input(
                            type="hidden",
                            id="active-tab",
                            name="active_tab",
                            value="classification",
                        ),
                        # Text Input
                        Input(
                            id="user-input",
                            name="content",
                            placeholder=t("chat.placeholder"),
                            cls="vibe-input",
                            data_awaiting_msg=t("chat.awaiting_selection"),
                            hx_on_keydown="if(event.key=='Enter'){ document.getElementById('send-trigger').click(); event.preventDefault(); }",
                        ),
                        # Send Button — JS handles multipart submission
                        Button(
                            I(cls="bi bi-send-fill"),
                            id="send-trigger",
                            cls="vibe-send-btn",
                            type="button",
                            onclick="vibeSendMessage()",
                        ),
                        cls="vibe-input-wrapper",
                        id="chat-input-wrapper",
                        # Drag & Drop Events — attach instead of auto-upload
                        hx_on_dragover="event.preventDefault(); this.classList.add('dragover')",
                        hx_on_dragleave="this.classList.remove('dragover')",
                        hx_on_drop="""
                            event.preventDefault();
                            this.classList.remove('dragover');
                            vibeAddFiles(event.dataTransfer.files);
                        """,
                    ),
                    cls="vibe-input-container",
                ),
                cls="vibe-panel",
            ),
            # Right: Results Panel
            Div(
                Div(
                    # Tabs Bar
                    Div(
                        Div(
                            TabButton(
                                t("tabs.classification"),
                                "bi-box",
                                active=True,
                                url="/chat/tabs/classification",
                                target="#results-panel",
                                swap="innerHTML",
                            ),
                            TabButton(
                                t("tabs.origin"),
                                "bi-globe",
                                url="/chat/tabs/origin",
                                target="#results-panel",
                                swap="innerHTML",
                            ),
                            TabButton(
                                t("tabs.valuation"),
                                "bi-currency-euro",
                                url="/chat/tabs/valuation",
                                target="#results-panel",
                                swap="innerHTML",
                            ),
                            cls="vibe-tabs-list",
                            id="tabs-container",
                        ),
                        A(
                            I(cls="bi bi-download me-1"),
                            t("btn.export"),
                            cls="vibe-export-btn",
                            href="/chat/export",
                            download="customs_audit_trail.json",
                            title="Export Audit Trail",
                        ),
                        cls="vibe-tabs-bar",
                    ),
                    # Inline carryover prompt (shown when switching tabs with existing classification)
                    Div(id="inline-prompt-container"),
                    ClassificationContent(),
                    cls="vibe-panel-inner",
                ),
                id="results-panel",
                cls="vibe-panel",
            ),
            cls="vibe-split-view",
        ),
        # Inject translated strings for JS components
        Script(
            NotStr(
                f"window._vibeTabPlaceholders = {{"
                f"classification: {t('chat.placeholder')!r},"
                f"origin: {t('chat.placeholder_origin')!r},"
                f"valuation: {t('chat.placeholder_valuation')!r}"
                f"}};"
            )
        ),
        # Auto-scroll + attachment management + inline prompt JS
        Script(
            NotStr("""
            // ---- Attachment State ----
            window._vibeAttachments = [];

            function vibeAddFiles(fileList) {
                var maxCount = 5;
                var errEl = document.getElementById('attachment-error');
                for (var i = 0; i < fileList.length; i++) {
                    if (!fileList[i].type.startsWith('image/')) continue;
                    if (window._vibeAttachments.length >= maxCount) {
                        errEl.textContent = 'Maximum number of images is ' + maxCount + '.';
                        errEl.style.display = '';
                        break;
                    }
                    window._vibeAttachments.push(fileList[i]);
                }
                var fileInput = document.getElementById('chat-file-input');
                if (fileInput) fileInput.value = '';
                vibeRenderAttachments();
            }

            function vibeRemoveFile(index) {
                window._vibeAttachments.splice(index, 1);
                var errEl = document.getElementById('attachment-error');
                if (errEl && window._vibeAttachments.length <= 5) errEl.style.display = 'none';
                vibeRenderAttachments();
            }

            function vibeRenderAttachments() {
                var container = document.getElementById('attachment-preview');
                if (!container) return;
                container.innerHTML = '';
                if (window._vibeAttachments.length === 0) {
                    container.style.display = 'none';
                    return;
                }
                container.style.display = '';
                window._vibeAttachments.forEach(function(file, idx) {
                    var thumb = document.createElement('div');
                    thumb.className = 'vibe-attachment-thumb';
                    var img = document.createElement('img');
                    img.src = URL.createObjectURL(file);
                    img.className = 'vibe-attachment-img';
                    img.onload = function() { URL.revokeObjectURL(img.src); };
                    var close = document.createElement('button');
                    close.className = 'vibe-attachment-remove';
                    close.innerHTML = '&times;';
                    close.type = 'button';
                    close.onclick = (function(i) { return function() { vibeRemoveFile(i); }; })(idx);
                    var label = document.createElement('span');
                    label.className = 'vibe-attachment-name';
                    label.textContent = file.name.length > 18 ? file.name.substring(0, 15) + '...' : file.name;
                    thumb.appendChild(img);
                    thumb.appendChild(close);
                    thumb.appendChild(label);
                    container.appendChild(thumb);
                });
            }

            function vibeSendMessage() {
                var input = document.getElementById('user-input');
                var activeTab = document.getElementById('active-tab');
                var content = (input ? input.value : '').trim();
                var hasFiles = window._vibeAttachments && window._vibeAttachments.length > 0;
                if (!content && !hasFiles) return;

                var tab = activeTab ? activeTab.value : 'classification';
                var formData = new FormData();
                formData.append('content', content || ' ');
                formData.append('active_tab', tab);
                window._vibeAttachments.forEach(function(file) {
                    formData.append('images', file, file.name);
                });

                // Clear input and attachments immediately
                if (input) input.value = '';
                window._vibeAttachments = [];
                vibeRenderAttachments();

                // Immediately show skeleton loader in the right panel
                vibeShowSkeleton();

                fetch('/chat/message', { method: 'POST', body: formData })
                    .then(function(r) { return r.text(); })
                    .then(function(html) {
                        var chatArea = document.getElementById('chat-area');
                        var tmp = document.createElement('div');
                        tmp.innerHTML = html;

                        // Separate OOB elements (hx-swap-oob is the HTML attr FastHTML emits)
                        var inlineContent = [];
                        for (var i = 0; i < tmp.childNodes.length; i++) {
                            var node = tmp.childNodes[i];
                            if (node.nodeType === 1 && node.hasAttribute && node.hasAttribute('hx-swap-oob')) {
                                // OOB element — swap directly into its target
                                var targetId = node.getAttribute('id');
                                if (targetId) {
                                    var target = document.getElementById(targetId);
                                    if (target) {
                                        target.outerHTML = node.outerHTML;
                                    }
                                }
                            } else {
                                inlineContent.push(node);
                            }
                        }

                        // Append inline content (chat bubbles) to chat area
                        inlineContent.forEach(function(node) {
                            chatArea.appendChild(node);
                        });
                        chatArea.scrollTop = chatArea.scrollHeight;
                        htmx.process(chatArea);
                    });
            }

            // Show skeleton loader in the right panel immediately
            function vibeShowSkeleton() {
                var panel = document.getElementById('result-content');
                if (!panel) return;
                panel.innerHTML = '<div class="vibe-skeleton-container">'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-sm" style="width: 55%; margin-bottom: 0.75rem;"></div>'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-xs" style="width: 80%; margin-bottom: 1.25rem;"></div>'
                    + '<div class="vibe-skeleton-pill">'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-lg" style="width: 40%; margin-bottom: 0.5rem;"></div>'
                    + '<div class="vibe-skeleton-bar vibe-skeleton-bar-xs" style="width: 65%;"></div>'
                    + '</div>'
                    + '</div>';
            }

            // Submit a suggestion pill exactly as if the user typed it and hit send.
            function vibeSubmitSuggestion(content) {
                var input = document.getElementById('user-input');
                if (input) input.value = content;
                vibeSendMessage();
            }

            // ---- Auto-scroll ----
            document.addEventListener('htmx:afterSwap', function(evt) {
                if (evt.detail.target.id === 'chat-area' || evt.detail.target.closest && evt.detail.target.closest('#chat-area')) {
                    var chatArea = document.getElementById('chat-area');
                    if (chatArea) chatArea.scrollTop = chatArea.scrollHeight;
                }
            });
            (function() {
                var chatArea = document.getElementById('chat-area');
                if (chatArea) chatArea.scrollTop = chatArea.scrollHeight;
            })();

            // ---- Inline Carryover Prompt ----
            function vibeTabClick(event, btn, tabKey, hxGet, hxTarget, hxSwap, placeholder) {
                event.preventDefault();
                event.stopPropagation();

                console.log('[vibeTabClick] tabKey:', tabKey, 'hxGet:', hxGet, 'hxTarget:', hxTarget, 'hxSwap:', hxSwap);
                console.log('[vibeTabClick] _vibeClassificationReady:', window._vibeClassificationReady);

                // Update active state immediately
                document.querySelectorAll('.vibe-tab-btn').forEach(function(b) { b.classList.remove('active'); });
                btn.classList.add('active');

                var inp = document.getElementById('active-tab');
                if (inp) inp.value = tabKey;
                var userInp = document.getElementById('user-input');
                if (userInp) userInp.placeholder = placeholder;

                // Read classification data from the result panel's data attributes
                var taricCode = null, taricDesc = '';
                var rc = document.getElementById('result-content');
                if (rc) {
                    taricCode = rc.dataset.taricCode || rc.getAttribute('data-taric-code');
                    taricDesc = rc.dataset.taricDesc || rc.getAttribute('data-taric-desc') || '';
                    console.log('[vibeTabClick] Found TARIC from #result-content:', taricCode, 'desc:', taricDesc);
                } else {
                    console.log('[vibeTabClick] No #result-content element found');
                }

                // Only intercept if a live classification was produced in this page session.
                var needsPrompt = window._vibeClassificationReady && taricCode && tabKey !== 'classification';
                console.log('[vibeTabClick] needsPrompt:', needsPrompt);
                if (needsPrompt) {
                    // Disable chat input while prompt is active
                    var chatInput = document.getElementById('user-input');
                    var sendBtn = document.getElementById('send-trigger');
                    if (chatInput) {
                        chatInput.disabled = true;
                        chatInput.placeholder = chatInput.dataset.awaitingMsg || 'Awaiting selection...';
                    }
                    if (sendBtn) sendBtn.disabled = true;

                    // Store data globally for button handlers (HTMX swap will replace container)
                    window._vibeCarryoverData = {
                        destinationTab: tabKey,
                        hxGet: hxGet,
                        hxTarget: hxTarget,
                        hxSwap: hxSwap || 'innerHTML',
                        taricCode: taricCode
                    };

                    // Fetch and show inline prompt via HTMX
                    htmx.ajax('GET', '/chat/carryover-prompt?tab=' + tabKey + '&taric=' + encodeURIComponent(taricCode) + '&desc=' + encodeURIComponent(taricDesc || ''), {
                        target: '#inline-prompt-container',
                        swap: 'innerHTML'
                    });
                } else {
                    console.log('[vibeTabClick] Loading tab content via HTMX:', hxGet);
                    htmx.ajax('GET', hxGet, { target: hxTarget, swap: hxSwap || 'innerHTML' });
                }

                // Always refresh left chat area with this module's stored history
                htmx.ajax('GET', '/chat/history?module=' + tabKey, { target: '#chat-area', swap: 'innerHTML' });
            }

            function vibeInlineUseExisting() {
                var data = window._vibeCarryoverData;
                if (!data) return;
                var tabKey = data.destinationTab;
                var taricCode = data.taricCode;

                // Update hidden input so the AI is scoped to the destination tab
                var inp = document.getElementById('active-tab');
                if (inp) inp.value = tabKey;

                var contentMap = {
                    origin: 'Check preferential origin for TARIC code ' + taricCode,
                    valuation: 'Calculate customs value for TARIC code ' + taricCode
                };
                var content = contentMap[tabKey];
                if (content) {
                    // Show skeleton loader in right panel immediately
                    vibeShowSkeleton();

                    // Post the carry-over message
                    htmx.ajax('POST', '/chat/message?content=' + encodeURIComponent(content) + '&active_tab=' + tabKey, {
                        target: '#chat-area',
                        swap: 'beforeend'
                    });
                    // Add system context message
                    var systemMsg = 'System: ' + (tabKey === 'origin' ? 'Origin' : 'Valuation') + ' analysis started for ' + taricCode;
                    var chatArea = document.getElementById('chat-area');
                    if (chatArea) {
                        var msgDiv = document.createElement('div');
                        msgDiv.className = 'chat-system-message';
                        msgDiv.textContent = systemMsg;
                        chatArea.appendChild(msgDiv);
                        chatArea.scrollTop = chatArea.scrollHeight;
                    }
                }
                // Load the destination tab content into the right panel
                htmx.ajax('GET', data.hxGet, { target: data.hxTarget, swap: data.hxSwap || 'innerHTML' });
                vibeInlinePromptClose();
            }

            function vibeInlineStartFresh() {
                var data = window._vibeCarryoverData;
                if (!data) return;
                var tabKey = data.destinationTab;
                // Clear this module's history in DB and refresh left chat area with welcome card
                htmx.ajax('POST', '/chat/start-fresh?module=' + tabKey, { target: '#chat-area', swap: 'innerHTML' });
                // Load fresh tab content in right panel
                htmx.ajax('GET', data.hxGet, { target: data.hxTarget, swap: data.hxSwap || 'innerHTML' });
                vibeInlinePromptClose();
            }

            function vibeInlinePromptClose() {
                document.getElementById('inline-prompt-container').innerHTML = '';
                var chatInput = document.getElementById('user-input');
                var sendBtn = document.getElementById('send-trigger');
                if (chatInput) {
                    chatInput.disabled = false;
                    var tabKey = document.getElementById('active-tab').value || 'classification';
                    var placeholders = window._vibeTabPlaceholders || {};
                    chatInput.placeholder = placeholders[tabKey] || placeholders.classification || '';
                }
                if (sendBtn) sendBtn.disabled = false;
            }

            function vibeCopyTaric(btn, text) {
                navigator.clipboard.writeText(text).then(function() {
                    var icon = btn.querySelector('i');
                    icon.className = 'bi bi-check2';
                    btn.classList.add('copied');
                    setTimeout(function() {
                        icon.className = 'bi bi-clipboard';
                        btn.classList.remove('copied');
                    }, 1500);
                });
            }

            function vibeFeedback(decisionId, decisionType, sentiment, widgetId) {
                var commentEl = document.getElementById(widgetId + '-comment');
                var comment = commentEl ? commentEl.value : '';
                var sentimentInput = document.getElementById(widgetId + '-sentiment');
                if (sentimentInput) sentimentInput.value = sentiment;

                var body = 'decision_id=' + encodeURIComponent(decisionId)
                    + '&decision_type=' + encodeURIComponent(decisionType)
                    + '&sentiment=' + encodeURIComponent(sentiment)
                    + '&comment=' + encodeURIComponent(comment);

                fetch('/feedback', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                    body: body
                }).then(function(r) {
                    if (r.ok) {
                        var btns = document.getElementById(widgetId + '-buttons');
                        var thanks = document.getElementById(widgetId + '-thanks');
                        var cArea = document.getElementById(widgetId + '-comment-area');
                        if (btns) btns.style.display = 'none';
                        if (cArea) cArea.style.display = 'none';
                        if (thanks) {
                            thanks.textContent = sentiment === 'up'
                                ? 'Thanks for the feedback!'
                                : 'Thanks — we will improve this.';
                            thanks.style.display = 'block';
                        }
                    }
                });

                /* Highlight the clicked button */
                var upBtn = btns ? btns.querySelector('.vibe-feedback-up') : null;
                var downBtn = btns ? btns.querySelector('.vibe-feedback-down') : null;
                if (sentiment === 'up' && upBtn) {
                    upBtn.style.color = '#166534';
                    upBtn.style.borderColor = '#166534';
                    upBtn.style.background = '#DCFCE7';
                } else if (sentiment === 'down') {
                    if (downBtn) {
                        downBtn.style.color = '#991B1B';
                        downBtn.style.borderColor = '#991B1B';
                        downBtn.style.background = '#FEE2E2';
                    }
                    /* Expand comment area when thumbs-down */
                    var ca = document.getElementById(widgetId + '-comment-area');
                    if (ca) ca.style.display = 'flex';
                }
            }
        """)
        ),
        cls="vibe-container",
        id="chat-view",
    )
