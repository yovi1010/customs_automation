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
                border-radius: 1rem;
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
            .investigate-card:hover { border-color: #a5b4fc; }
            .batch-card:hover { border-color: #6ee7b7; }
            
            .hover-gradient {
                position: absolute;
                inset: 0;
                opacity: 0;
                transition: opacity 0.3s;
                pointer-events: none;
            }
            .investigate-card:hover .hover-gradient { 
                background: linear-gradient(to bottom, rgba(238, 242, 255, 0.5), transparent);
                opacity: 1;
            }
            .batch-card:hover .hover-gradient { 
                background: linear-gradient(to bottom, rgba(236, 253, 245, 0.5), transparent);
                opacity: 1;
            }
            
            .icon-box { 
                width: 4rem; 
                height: 4rem; 
                border-radius: 1rem; 
                display: flex; 
                align-items: center; 
                justify-content: center; 
                font-size: 2rem; 
                margin-bottom: 1.5rem; 
                transition: all 0.3s;
                z-index: 10;
            }
            .investigate-card:hover .icon-box { transform: scale(1.1); background-color: #e0e7ff; }
            .batch-card:hover .icon-box { transform: scale(1.1); background-color: #d1fae5; }
            
            .investigate-icon { background-color: #eff6ff; color: #4f46e5; }
            .batch-icon { background-color: #ecfdf5; color: #059669; }
            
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
                background-color: #0f172a !important;
                color: white !important;
                border-radius: 0.75rem !important;
                font-weight: 500 !important;
                transition: background-color 0.3s ease !important;
                display: flex !important;
                align-items: center !important;
                justify-content: center !important;
                gap: 0.5rem !important;
                z-index: 10;
                border: none;
            }
            .investigate-card:hover .mode-btn { background-color: #4f46e5 !important; }
            .batch-card:hover .mode-btn { background-color: #10b981 !important; }
            
            .mode-btn i { transition: transform 0.2s ease; }
            .mode-btn:hover i { transform: translateX(4px); }
        """),
        
        # Main Header
        Div(
            H1(t("landing.what_needed"), cls="landing-title"),
            P(t("landing.select_workflow"), cls="landing-subtitle"),
            cls="text-center"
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
                    cls="mode-feature-list"
                ),
                Div(
                    t("landing.start_investigation"),
                    I(cls="bi bi-arrow-right"),
                    cls="mode-btn"
                ),
                href="/chat",
                cls="mode-card investigate-card"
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
                    cls="mode-feature-list"
                ),
                Div(
                    t("landing.process_files"),
                    I(cls="bi bi-arrow-right"),
                    cls="mode-btn"
                ),
                href="/batch",
                cls="mode-card batch-card"
            ),
            
            cls="d-grid gap-4 w-100 px-3",
            style="grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); max-width: 800px; margin: 0 auto;"
        ),
        
        cls="landing-page-vibe",
        id="landing-page"
    )
