from fasthtml.common import *
from app.i18n import t


def get_taric_url(taric_code, lang="en"):
    """Build a link to the EU TARIC measures page for a given code."""
    clean = "".join(filter(str.isdigit, taric_code))
    return f"https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp?Taric={clean}&Lang={lang}&GoodsText=&Domain=TARIC&MeasType=&StartPub=&EndPub=&MeasExpr=&DatePicker="


def _render_markdown(text):
    """Convert markdown text to HTML for display in assistant bubbles."""
    import re
    if not text:
        return ""
    # Simple markdown-to-html: bold, italic, lists, line breaks
    html = text
    html = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', html)
    html = re.sub(r'\*(.+?)\*', r'<em>\1</em>', html)
    html = re.sub(r'^- (.+)$', r'<li>\1</li>', html, flags=re.MULTILINE)
    html = re.sub(r'(<li>.*?</li>(\s*<li>.*?</li>)*)', r'<ul>\1</ul>', html, flags=re.DOTALL)
    html = re.sub(r'\n{2,}', '</p><p>', html)
    html = html.replace('\n', '<br>')
    html = f'<p>{html}</p>' if not html.startswith('<') else html
    return html

# Phase 1: Simple Database for Session-based chat history
db = database('data/chat_history.db')
messages = db.t.messages
    
# Ensure table exists and has all columns
if messages not in db.t:
    messages.create(
        id=int, 
        role=str, 
        content=str, 
        timestamp=str,
        data=str,         # JSON string for structured data
        image_base64=str, # For multi-modal input processing
        pk='id'
    )
else:
    # Manual migration for existing database
    cols = [c.name for c in messages.columns]
    if 'data' not in cols:
        db.execute('ALTER TABLE messages ADD COLUMN data TEXT')
    if 'image_base64' not in cols:
        db.execute('ALTER TABLE messages ADD COLUMN image_base64 TEXT')
# Mock some data if the table is empty
if not list(messages()):
    messages.insert(role="assistant", content="welcome", timestamp="19:00:00")

def ChatMessage(msg):
    """Component to render a single message bubble following Vibe UI."""
    import json
    is_user = msg['role'] == "user"
    is_welcome = msg['content'] == "welcome"
    data = None
    if msg.get('data'):
        try:
            data = json.loads(msg['data'])
        except:
            pass
    
    avatar_icon = "bi-person" if is_user else "bi-box-seam"
    
    if is_welcome:
        return Div(
            Div(I(cls="bi bi-box-seam"), cls="vibe-avatar"),
            Div(
                P("👋 Welcome to Customs Assistant!", cls="font-semibold text-slate-900 mb-2 flex items-center gap-2"),
                P("I'll help you with:", cls="mb-2"),
                Ul(
                    Li(Strong("Classification"), " - Find the correct TARIC code"),
                    Li(Strong("Origin"), " - Check preferential treatment"),
                    Li(Strong("Valuation"), " - Calculate customs value"),
                    cls="space-y-1 mb-4 text-slate-600 ml-5"
                ),
                P("What product would you like to classify?", cls="font-medium text-slate-900"),
                P("Describe it in detail (material, function, intended use) or upload an image.", cls="text-xs text-slate-500 mt-1 italic"),
                cls="vibe-welcome-card"
            ),
            cls="vibe-msg animate-in",
            id=f"msg-{msg['id']}"
        )

    if is_user:
        return Div(
            Div(msg['content'], cls="vibe-bubble vibe-user-bubble animate-in"),
            cls="vibe-msg vibe-msg-user animate-in slide-in-from-right-4",
            id=f"msg-{msg['id']}"
        )

    # Bot Message - Check if it's a classification result
    if data and data.get('classification'):
        c = data['classification']
        taric = c.get('taric_code_formatted') or c.get('taric_code')
        desc = c.get('description')
        
        # Classification Card
        card = Div(
            Div(I(cls="bi bi-box-seam"), cls="vibe-avatar"),
            Div(
                Div(
                    I(cls="bi bi-check-circle-fill text-success me-2"),
                    Span("Classification Complete", cls="font-medium text-slate-900"),
                    cls="flex items-center gap-2 mb-2"
                ),
                P("Based on your description, here is the suggested classification:", cls="text-slate-600 mb-3"),
                Div(
                    Div(
                        Div(taric, cls="vibe-taric-text"),
                        Div(desc, cls="text-xs text-indigo-600 mt-0.5"),
                    ),
                    Button("View Details →", cls="vibe-details-btn",
                           hx_get=f"/chat/tabs/classification", 
                           hx_target="#result-content",
                           onclick="""document.querySelectorAll('.vibe-tab-btn').forEach(b => b.classList.remove('active')); 
                                     document.querySelector('[hx-get=\"/chat/tabs/classification\"]').classList.add('active');"""),
                    cls="vibe-taric-pill"
                ),
                cls="vibe-classification-card"
            ),
            cls="vibe-msg animate-in slide-in-from-left-4 mb-2",
            id=f"msg-{msg['id']}"
        )
        
        # Follow-up prompt bubble if present
        prompt = data.get('input_prompt')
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
        Div(NotStr(_render_markdown(msg['content'])), cls="vibe-bubble vibe-assistant-bubble animate-in"),
        cls="vibe-msg animate-in slide-in-from-left-4",
        id=f"msg-{msg['id']}"
    )

def ChatLoading(msg_id):
    """Component to render a loading state for the assistant."""
    loading_right = Div(LoadingState(), id="result-content", hx_swap_oob="true")
    
    return Div(
        Div(I(cls="bi bi-box-seam"), cls="vibe-avatar"),
        Div(
            I(cls="bi bi-arrow-repeat animate-spin"),
            "Analyzing request...",
            cls="vibe-analyzing-bubble"
        ),
        loading_right,
        cls="vibe-msg animate-in",
        id=f"msg-{msg_id}",
        hx_get=f"/chat/process/{msg_id}",
        hx_trigger="load",
        hx_swap="outerHTML"
    )

def TabButton(label, icon_cls, active=False, hx_get=None, hx_target=None):
    cls = "vibe-tab-btn"
    if active: cls += " active"
    return Button(
        I(cls=f"bi {icon_cls}"),
        label,
        cls=cls,
        hx_get=hx_get,
        hx_target=hx_target,
        hx_swap="innerHTML",
        onclick="""
            document.querySelectorAll('.vibe-tab-btn').forEach(b => b.classList.remove('active'));
            this.classList.add('active');
        """
    )

def LoadingState():
    return Div(
        Div(
            # Status Received
            Div(
                Div(I(cls="bi bi-check"), cls="vibe-step-icon vibe-step-completed"),
                Span("Status Received", cls="vibe-step-text-completed text-sm"),
                cls="vibe-step"
            ),
            # Status Analyzing
            Div(
                I(cls="bi bi-arrow-repeat animate-spin vibe-step-active"),
                Span("Status Analyzing", cls="vibe-step-text-active text-sm"),
                cls="vibe-step"
            ),
            # Status Classifying
            Div(
                Div(cls="vibe-step-icon vibe-step-pending"),
                Span("Status Classifying", cls="vibe-step-text-pending text-sm"),
                cls="vibe-step"
            ),
            # Status Searching
            Div(
                Div(cls="vibe-step-icon vibe-step-pending"),
                Span("Status Searching", cls="vibe-step-text-pending text-sm"),
                cls="vibe-step"
            ),
            cls="p-8 m-6 border border-slate-200 rounded-2xl bg-white shadow-sm animate-in fade-in"
        ),
        id="result-content"
    )

def Accordion(title, content, id):
    return Div(
        H2(
            Button(
                Span(title),
                I(cls="bi bi-chevron-down"),
                cls="vibe-accordion-header",
                type="button",
                onclick=f"document.getElementById('{id}').classList.toggle('d-none'); this.querySelector('i').classList.toggle('bi-chevron-down'); this.querySelector('i').classList.toggle('bi-chevron-up');"
            )
        ),
        Div(content, id=id, cls="vibe-accordion-content d-none"),
        cls="vibe-accordion-item"
    )

def HierarchyItem(level, is_last=False):
    """Component to render a level in the classification hierarchy."""
    line_style = "width: 1.5rem; height: 1px; margin-top: 0.625rem; flex-shrink: 0;"
    line_style += "background-color: #a5b4fc;" if is_last else "background-color: #e2e8f0;"
    
    text_cls = "text-sm py-1 px-2 rounded "
    if is_last:
        text_cls += "bg-indigo-50 text-indigo-700 font-medium border border-indigo-100"
    else:
        text_cls += "text-slate-600"
        
    return Div(
        Div(style=line_style),
        Div(level, cls=text_cls),
        cls="flex items-start gap-4 relative",
        style="display: flex; align-items: flex-start; gap: 1rem; position: relative;"
    )

def ErrorState(error_message):
    """Component to show a friendly error state in the results panel."""
    return Div(
        Div(
            I(cls="bi bi-exclamation-triangle-fill text-rose-500 mb-4", style="font-size: 3rem;"),
            H3("Something went wrong", cls="fw-bold text-slate-900 mb-2"),
            P("We encountered an error while processing your request.", cls="text-slate-600 mb-4"),
            Div(
                P(Strong("Technical Details:"), cls="text-xs text-rose-700 uppercase mb-1 text-start"),
                Div(error_message, cls="p-3 bg-rose-50 border border-rose-100 rounded-lg text-xs text-rose-800 font-monospace text-start"),
                cls="mb-6 w-100"
            ),
            Button("Try Again", cls="vibe-details-btn", onclick="window.location.reload()"),
            cls="d-flex flex-column align-items-center text-center p-5 bg-white rounded-4 border border-slate-200 shadow-sm"
        ),
        id="result-content",
        cls="p-8 animate-in fade-in"
    )

def ClassificationState(data):
    c = data.get('classification', {})
    ecj_rulings = data.get('ecj_rulings', [])
    bti_refs = c.get('bti_references', [])
    
    taric = c.get('taric_code_formatted') or c.get('taric_code', 'N/A')
    desc = c.get('description', 'N/A')
    reasoning = c.get('reasoning', '')
    confidence = c.get('confidence', 'low')
    
    # Standardize confidence label (handle Enum or string)
    conf_val = getattr(confidence, 'value', str(confidence)).lower()
    confidence_label = conf_val.upper()
    conf_cls = "vibe-conf-high"
    conf_icon = "bi-check-circle-fill"
    if confidence_label == "MEDIUM":
        conf_cls = "vibe-conf-medium"
        conf_icon = "bi-exclamation-circle-fill"
    elif confidence_label == "LOW":
        conf_cls = "vibe-conf-low"
        conf_icon = "bi-x-circle-fill"

    alternatives = c.get('alternatives', [])
    
    # Hierarchy logic - Use clean numeric string for slicing, with description context
    clean_taric = "".join(filter(str.isdigit, taric))
    if len(clean_taric) >= 8:
        hierarchy = [
            f"Chapter {clean_taric[:2]}",
            f"Heading {clean_taric[:2]}.{clean_taric[2:4]}",
            f"Subheading {clean_taric[:4]}.{clean_taric[4:6]}",
            f"CN Code {clean_taric[:4]}.{clean_taric[4:6]}.{clean_taric[6:8]}",
        ]
        # Add full TARIC level if 10 digits
        if len(clean_taric) >= 10:
            hierarchy.append(f"TARIC {taric} — {desc}")
    else:
        hierarchy = ["Awaiting full code..."]

    # Build TARIC URL for EU database link
    taric_url = get_taric_url(taric)

    # Accordions (ECJ + BTI inside Classification tab)
    accordions = []
    if ecj_rulings:
        ecj_items = ecj_rulings[:5]  # Cap at 5
        ecj_content = Div(
            *[Div(
                A(f"{r.get('case_number')} — {r.get('title')}", href=r.get('url', '#'), target="_blank", cls="text-indigo-600 font-bold d-block mb-1"),
                P(r.get('summary'), cls="text-sm text-slate-600 mb-2"),
                Div(f"Relevance: {r.get('relevance')}", cls="text-xs font-semibold text-slate-500 bg-slate-100 px-2.5 py-1 rounded-md inline-block"),
                cls="mb-4 pb-3 border-bottom last:border-0"
            ) for r in ecj_items],
            cls="pt-2"
        )
        accordions.append(Accordion(f"⚖️ Legal Precedents (ECJ) — {len(ecj_rulings)} Available", ecj_content, "acc-ecj"))

    if bti_refs:
        bti_content = Div(
            *[Div(
                A(r.get('bti_reference'), href="#", cls="text-indigo-600 font-bold d-block mb-1"),
                Div(
                    Span(f"🏳 {r.get('issuing_country', 'N/A')}", cls="text-xs text-slate-500 me-3") if r.get('issuing_country') else None,
                    Span(f"Code: ", cls="text-xs text-slate-500"),
                    Span(r.get('nomenclature_code', ''), cls="text-xs font-monospace fw-bold text-slate-700"),
                    cls="mb-2"
                ),
                P(r.get('description_of_goods', '')[:200], cls="text-sm text-slate-600 mb-2"),
                P(
                    Strong("Justification: "), r.get('classification_justification', 'N/A')[:300],
                    cls="text-xs text-slate-500 fst-italic mb-2"
                ) if r.get('classification_justification') else None,
                cls="mb-4 pb-3 border-bottom last:border-0"
            ) for r in bti_refs],
            cls="pt-2"
        )
        accordions.append(Accordion(f"📋 BTI Decisions — {len(bti_refs)} Found", bti_content, "acc-bti"))

    return Div(
        Div(
            # Header — TARIC code as clickable link to EU database
            Div(
                Div(
                    A(taric, href=taric_url, target="_blank", cls="vibe-hero-text", 
                      title="View on EU TARIC database", style="text-decoration: none; color: inherit;"),
                    Div(
                        I(cls="bi bi-box-arrow-up-right", style="font-size: 0.75rem;"),
                        cls="text-indigo-400 ms-2", style="font-size: 0.7rem;"
                    ),
                    cls="vibe-hero-box", style="cursor: pointer;"
                ),
                cls="mb-4"
            ),
            Div(
                P(desc, cls="text-slate-700 fw-bold fs-4 mb-2"),
                Div(
                    I(cls=f"bi {conf_icon}"),
                    f"{confidence_label} CONFIDENCE",
                    cls=f"vibe-conf-pill {conf_cls}"
                ),
                cls="mb-4"
            ),
            
            # Reasoning Section
            Div(
                Div(Span("Classification Reasoning", cls="fw-bold text-sm text-slate-800"), cls="bg-slate-50 px-4 py-3 border-bottom"),
                Div(
                    NotStr(_render_markdown(reasoning)) if reasoning else P("No reasoning provided.", cls="text-muted fst-italic"),
                    cls="p-4 text-sm text-slate-700 leading-relaxed"
                ),
                cls="border border-slate-200 rounded-2xl overflow-hidden mb-6 bg-white shadow-sm"
            ) if reasoning else None,
            
            # Hierarchy
            Div(
                Div(Span("Classification Hierarchy", cls="fw-bold text-sm text-slate-800"), cls="bg-slate-50 px-4 py-3 border-bottom"),
                Div(
                    *[HierarchyItem(h, is_last=(i == len(hierarchy)-1)) for i, h in enumerate(hierarchy)],
                    cls="p-5 space-y-3 relative ml-2",
                    style="border-left: 2px solid #e2e8f0; margin-left: 1.5rem;"
                ),
                cls="border border-slate-200 rounded-2xl overflow-hidden mb-6 bg-white shadow-sm"
            ),
            
            # Alternatives
            Div(
                Div(Span("Alternatives Considered", cls="fw-bold text-sm text-slate-800"), cls="bg-slate-50 px-4 py-3 border-bottom"),
                Div(
                    *[Div(
                        Div(
                            Div(
                                Span(alt.get('code'), cls="font-monospace text-rose-600 fw-bold d-block mb-1"),
                                P(alt.get('description'), cls="text-sm text-slate-700 mb-1"),
                                P(
                                    I(cls="bi bi-x-lg me-1.5 shrink-0 mt-0.5"), 
                                    alt.get('reason_rejected'), 
                                    cls="text-xs text-rose-700 bg-rose-50 p-2 rounded-lg fst-italic d-flex align-items-start"
                                ),
                                cls="p-4 border-bottom border-rose-100 last:border-0"
                            ),
                            cls="bg-rose-50 bg-opacity-30"
                        )
                    ) for alt in alternatives] if alternatives else P("No alternatives recorded.", cls="p-4 text-sm text-muted fst-italic"),
                    cls="bg-rose-50 bg-opacity-30"
                ),
                cls="border border-slate-200 rounded-2xl overflow-hidden bg-white shadow-sm mb-6"
            ) if alternatives else None,

            # Accordions for ECJ/BTI (collapsible inside Classification tab)
            Div(*accordions, cls="vibe-accordion") if accordions else None,
            
            cls="p-8 animate-in slide-in-from-right-4"
        ),
        cls="vibe-panel-content",
        id="result-content"
    )

def OriginState(data):
    o = data.get('origin')
    if not o:
        return Div(
            P("Origin analysis not yet performed.", cls="text-muted p-8"),
            id="result-content"
        )
    
    # Handle qualifies_preferential: True / False / None (UNKNOWN)
    qual = o.get('qualifies_preferential')
    if qual is True:
        qual_text, qual_cls = "✓ QUALIFIES FOR PREFERENCE", "vibe-origin-qualifies"
    elif qual is False:
        qual_text, qual_cls = "✗ DOES NOT QUALIFY", "vibe-origin-not-qualifies"
    else:
        qual_text, qual_cls = "? UNKNOWN — Insufficient data", "vibe-origin-unknown"
    
    return Div(
        Div(
            P("Preferential Origin Analysis", cls="vibe-section-header"),
            Div(
                # Prominent status badge
                Div(
                    Div(qual_text, cls=f"vibe-origin-badge {qual_cls}"),
                    cls="mb-4"
                ),
                P(o.get('explanation', 'No explanation provided.'), cls="text-slate-700 mb-4"),
                Div(
                    H6("Applicable Rules", cls="font-semibold text-sm mb-2"),
                    *[Div(
                        P(f"Agreement: {r.get('agreement')}", cls="small fw-bold mb-1"),
                        P(r.get('rule_text'), cls="small text-muted"),
                        cls="border-start border-3 border-indigo-400 ps-3 mb-3"
                    ) for r in o.get('applicable_rules', [])],
                    cls="mb-4"
                ) if o.get('applicable_rules') else None,
                cls="p-8 animate-in slide-in-from-right-4"
            )
        ),
        id="result-content"
    )

def ValuationState(data):
    v = data.get('valuation')
    if not v:
        return Div(
            P("Valuation result not yet available.", cls="text-muted p-8"),
            id="result-content"
        )
    
    breakdown = v.get('breakdown', {})
    steps = breakdown.get('steps', [])

    return Div(
        Div(
            P("Customs Value Assessment", cls="vibe-section-header"),
            Div(
                Div(
                    Div(
                        Div("Valuation Method", cls="vibe-valuation-label"),
                        Div(v.get('valuation_method', 'N/A'), cls="vibe-valuation-value"),
                        cls="vibe-valuation-card"
                    ),
                    Div(
                        Div("Final Customs Value (EUR)", cls="vibe-valuation-label"),
                        Div(f"€{v.get('customs_value', 0):,.2f}", cls="vibe-valuation-value text-indigo-600"),
                        cls="vibe-valuation-card"
                    ),
                    cls="vibe-valuation-grid"
                ),
                Hr(),
                H6("Audit Trail: Calculation Steps", cls="font-semibold text-slate-800 mb-3"),
                Table(
                    Thead(Tr(Th("Description"), Th("Type"), Th("Amount (EUR)"), cls="text-slate-500 small uppercase")),
                    Tbody(
                        *[Tr(
                            Td(s.get('label'), cls="small"),
                            Td(Badge(s.get('category'), cls=f"bg-{ 'indigo-100 text-indigo-700' if s.get('category') == 'addition' else 'slate-100 text-slate-700' }")),
                            Td(f"€{s.get('eur_amount', 0):,.2f}", cls="text-end font-monospace")
                        ) for s in steps]
                    ),
                    cls="table table-sm"
                ) if steps else P("No calculation steps recorded.", cls="text-muted small italic"),
                
                Div(
                    Div(f"Duty Rate: {v.get('duty_rate', 0)}%", cls="text-sm font-semibold text-slate-700"),
                    Div(f"Estimated Duty: €{v.get('duty_amount', 0):,.2f}", cls="text-sm font-bold text-emerald-600"),
                    cls="mt-6 p-4 bg-emerald-50 border border-emerald-100 rounded-xl flex justify-between items-center"
                ),
                cls="p-8 animate-in slide-in-from-right-4"
            )
        ),
        id="result-content"
    )

def ClassificationContent():
    """Default content for Classification tab."""
    return Div(
        # Empty state by default
        Div(
            P("Describe a product to classify it.", cls="text-slate-600 mb-4"),
            P("Click an example to try:", cls="text-sm text-slate-500 mb-3"),
            Div(
                A("Wooden Pallets", cls="vibe-example-btn", hx_post="/chat/message?content=Дървени палети за транспорт, плоски", hx_target="#chat-area", hx_swap="beforeend"),
                A("T-shirt", cls="vibe-example-btn", hx_post="/chat/message?content=Cotton T-shirt", hx_target="#chat-area", hx_swap="beforeend"),
                A("Battery", cls="vibe-example-btn", hx_post="/chat/message?content=Lithium-ion battery for laptop", hx_target="#chat-area", hx_swap="beforeend"),
                cls="vibe-example-list"
            ),
            cls="vibe-empty-state animate-in fade-in"
        ),
        cls="vibe-panel-content",
        id="result-content"
    )

def render_chat_page():
    """Complete Chat View Layout using Vibe UI."""
    history = messages()
    
    return Div(
        # Top Bar
        Div(
            A(I(cls="bi bi-arrow-left"), "Back", href="/", cls="vibe-back-btn"),
            Div(
                Span(cls="vibe-status-dot"),
                "Session Active",
                cls="vibe-session-status"
            ),
            cls="vibe-top-bar"
        ),
        
        # Split View
        Div(
            # Left: Chat Panel
            Div(
                # Chat Header
                Div(
                    H3("Investigation", cls="vibe-panel-title"),
                    Button(I(cls="bi bi-arrow-clockwise"), "New", cls="vibe-new-btn", hx_post="/session/clear", hx_target="body"),
                    cls="vibe-panel-header"
                ),
                # Messages Area
                Div(
                    *[ChatMessage(m) for m in history],
                    id="chat-area",
                    cls="vibe-chat-area"
                ),
                # Input Area
                Div(
                    Div(
                        # Hidden File Input for Drag & Drop / Image Button
                        Input(type="file", id="chat-file-input", name="file", style="display: none;", 
                              hx_post="/chat/upload", hx_target="#chat-area", hx_swap="beforeend",
                              hx_on_change="this.form.requestSubmit()"),
                        
                        # Image Upload Button
                        Button(I(cls="bi bi-image"), cls="vibe-input-action", 
                               onclick="document.getElementById('chat-file-input').click()",
                               type="button"),
                        
                        # Text Input
                        Input(
                            id="user-input",
                            name="content",
                            placeholder="Describe the product to classify or drop a file...",
                            cls="vibe-input",
                            hx_on_keydown="if(event.key=='Enter'){ document.getElementById('send-trigger').click(); event.preventDefault(); }"
                        ),
                        
                        # Send Button
                        Button(
                            I(cls="bi bi-send-fill"),
                            id="send-trigger",
                            cls="vibe-send-btn",
                            hx_post="/chat/message",
                            hx_target="#chat-area",
                            hx_swap="beforeend",
                            hx_include="#user-input",
                            onclick="setTimeout(() => { document.getElementById('user-input').value = '' }, 10)"
                        ),
                        cls="vibe-input-wrapper",
                        id="chat-input-wrapper",
                        # Drag & Drop Events
                        hx_on_dragover="event.preventDefault(); this.classList.add('dragover')",
                        hx_on_dragleave="this.classList.remove('dragover')",
                        hx_on_drop="""
                            event.preventDefault(); 
                            this.classList.remove('dragover');
                            const files = event.dataTransfer.files;
                            if(files.length > 0) {
                                const fileInput = document.getElementById('chat-file-input');
                                fileInput.files = files;
                                // Trigger formal htmx request via the hidden input
                                htmx.trigger(fileInput, 'change');
                            }
                        """
                    ),
                    cls="vibe-input-container"
                ),
                cls="vibe-panel"
            ),
            
            # Right: Results Panel
            Div(
                Div(
                    # Tabs Bar
                    Div(
                        Div(
                            TabButton("Classification", "bi-box", active=True, hx_get="/chat/tabs/classification", hx_target="#result-content"),
                            TabButton("Origin", "bi-globe", hx_get="/chat/tabs/origin", hx_target="#result-content"),
                            TabButton("Customs Value", "bi-currency-euro", hx_get="/chat/tabs/valuation", hx_target="#result-content"),
                            cls="vibe-tabs-list",
                            id="tabs-container"
                        ),
                        A(
                            I(cls="bi bi-download me-1"),
                            "Export Audit Trail", 
                            cls="vibe-export-btn",
                            href="/chat/export",
                            download="customs_audit_trail.json"
                        ),
                        cls="vibe-tabs-bar"
                    ),
                    ClassificationContent(),
                    cls="vibe-panel-inner"
                ),
                id="results-panel",
                cls="vibe-panel"
            ),
            cls="vibe-split-view"
        ),
        # Auto-scroll script
        Script(NotStr("""
            document.addEventListener('htmx:afterSwap', function(evt) {
                if (evt.detail.target.id === 'chat-area' || evt.detail.target.closest && evt.detail.target.closest('#chat-area')) {
                    var chatArea = document.getElementById('chat-area');
                    if (chatArea) chatArea.scrollTop = chatArea.scrollHeight;
                }
            });
            // Also scroll on load
            (function() {
                var chatArea = document.getElementById('chat-area');
                if (chatArea) chatArea.scrollTop = chatArea.scrollHeight;
            })();
        """)),
        cls="vibe-container",
        id="chat-view"
    )

