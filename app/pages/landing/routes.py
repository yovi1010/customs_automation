from fasthtml.common import *

from app.i18n import t


def render_landing():
    """
    Achieves pixel-perfect parity with the React landing page template.
    """
    return Div(
        Style("""
            .landing-page-vibe {
                font-family: 'Inter', system-ui, sans-serif !important;
                background-color: #f8fafc !important;
                min-height: calc(100vh - 56px);
                display: flex;
                flex-direction: column;
                align-items: center;
                justify-content: center;
                padding: 2rem;
            }
            .landing-title { 
                font-size: 2.25rem !important; 
                font-weight: 700 !important; 
                color: #0f172a !important; 
                letter-spacing: -0.025em !important;
                margin-bottom: 1rem !important;
            }
            .landing-subtitle {
                font-size: 1.125rem !important;
                color: #64748b !important;
                max-width: 32rem !important;
                margin: 0 auto 3rem auto !important;
                line-height: 1.6 !important;
                text-align: center;
            }
            .mode-card {
                position: relative;
                background: white;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                padding: 2rem !important;
                transition: all 0.3s ease;
                display: flex;
                flex-direction: column;
                align-items: center;
                text-align: center;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
                overflow: hidden;
                cursor: pointer;
                text-decoration: none;
            }
            .mode-card:hover {
                transform: translateY(-4px);
                box-shadow: 0 10px 15px -3px rgba(0, 0, 0, 0.1);
            }
            .investigate-card:hover { border-color: #93c5fd; }
            .batch-card:hover { border-color: #bbf7d0; }
            
            .hover-gradient {
                position: absolute;
                inset: 0;
                opacity: 0;
                transition: opacity 0.3s;
                pointer-events: none;
            }
            .investigate-card:hover .hover-gradient {
                background: linear-gradient(to bottom, rgba(239, 246, 255, 0.5), transparent);
                opacity: 1;
            }
            .batch-card:hover .hover-gradient {
                background: linear-gradient(to bottom, rgba(220, 252, 231, 0.5), transparent);
                opacity: 1;
            }
            
            .icon-box {
                width: 4rem;
                height: 4rem;
                border-radius: 8px;
                display: flex; 
                align-items: center; 
                justify-content: center; 
                font-size: 2rem; 
                margin-bottom: 1.5rem; 
                transition: all 0.3s;
                z-index: 10;
            }
            .investigate-card:hover .icon-box { transform: scale(1.1); background-color: #dbeafe; }
            .batch-card:hover .icon-box { transform: scale(1.1); background-color: #bbf7d0; }
            
            .investigate-icon { background-color: #eff6ff; color: #2563EB; }
            .batch-icon { background-color: #DCFCE7; color: #166534; }
            
            .mode-card h2 { font-size: 1.5rem; font-weight: 600; color: #0f172a; margin-bottom: 0.75rem; z-index: 10; }
            
            .mode-feature-list {
                list-style: none !important;
                padding: 0 !important;
                margin: 0 0 2rem 0 !important;
                color: #64748b !important;
                font-size: 0.875rem !important;
                line-height: 1.5rem !important;
                z-index: 10;
            }
            
            .mode-btn {
                width: 100% !important;
                padding: 0.75rem 0 !important;
                background-color: #2563EB !important;
                color: white !important;
                border-radius: 6px !important;
                font-weight: 500 !important;
                transition: background-color 0.3s ease !important;
                display: flex !important;
                align-items: center !important;
                justify-content: center !important;
                gap: 0.5rem !important;
                z-index: 10;
                border: none;
            }
            .investigate-card:hover .mode-btn { background-color: #1d4ed8 !important; }
            .batch-card:hover .mode-btn { background-color: #1d4ed8 !important; }
            
            .mode-btn i { transition: transform 0.2s ease; }
            .mode-btn:hover i { transform: translateX(4px); }
        """),
        # Main Header
        Div(
            H1(t("landing.what_needed"), cls="landing-title"),
            P(t("landing.select_workflow"), cls="landing-subtitle"),
            cls="text-center",
        ),
        # Mode Selections
        Div(
            # Investigate Card
            A(
                Div(cls="hover-gradient"),
                Div(I(cls="bi bi-chat-square-dots"), cls="icon-box investigate-icon"),
                H2(t("landing.investigate")),
                Ul(
                    Li(t("landing.complex_items")),
                    Li(t("landing.interactive")),
                    Li(t("landing.attach_images")),
                    cls="mode-feature-list",
                ),
                Div(
                    t("landing.start_investigation"),
                    I(cls="bi bi-arrow-right"),
                    cls="mode-btn",
                ),
                href="/chat",
                cls="mode-card investigate-card",
            ),
            # Process & Export Card
            A(
                Div(cls="hover-gradient"),
                Div(I(cls="bi bi-file-earmark-spreadsheet"), cls="icon-box batch-icon"),
                H2(t("landing.process_export")),
                Ul(
                    Li(t("landing.upload_ocr")),
                    Li(t("landing.classify_all")),
                    Li(t("landing.review_export")),
                    cls="mode-feature-list",
                ),
                Div(
                    t("landing.process_files"),
                    I(cls="bi bi-arrow-right"),
                    cls="mode-btn",
                ),
                href="/batch",
                cls="mode-card batch-card",
            ),
            A(
                Div(cls="hover-gradient"),
                Div(I(cls="bi bi-kanban"), cls="icon-box", style="background-color:#eff6ff; color:#2563EB;"),
                H2("Sprint board"),
                Ul(
                    Li("Track sprint tasks in one place"),
                    Li("Move tickets across statuses"),
                    Li("Keep the plan inside the repo UI"),
                    cls="mode-feature-list",
                ),
                Div(
                    "Open sprint board",
                    I(cls="bi bi-arrow-right"),
                    cls="mode-btn",
                ),
                href="/sprint",
                cls="mode-card",
                style="border-color:#cbd5e1;",
            ),
            cls="d-grid gap-4 w-100 px-3",
            style="grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); max-width: 800px; margin: 0 auto;",
        ),
        # System Limitations Banner (Ticket 6)
        # Muted palette: Ghost White (#F8FAFC) background, 1px Slate-200 border, Slate-700 text
        Div(
            Div(
                I(
                    cls="bi bi-info-circle",
                    style="color:#64748B; font-size:1rem; margin-right:0.75rem; flex-shrink:0;",
                ),
                Span(
                    t("landing.system_limitations_note"),
                    style="font-size:0.875rem; color:#334155; line-height:1.5;",
                ),
                cls="d-flex align-items-start",
                style="max-width: 800px; margin: 0 auto;",
            ),
            cls="w-100 px-3 mt-5",
            style=(
                "background-color: #F8FAFC; "
                "border: 1px solid #E2E8F0; "
                "border-radius: 8px; "
                "padding: 1rem 1.25rem;"
            ),
        ),
        cls="landing-page-vibe",
        id="landing-page",
    )
