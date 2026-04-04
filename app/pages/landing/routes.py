from fasthtml.common import *
from app.i18n import t

def render_landing():
    """
    Recreates the Dash landing page selection view.
    Pattern: Translates dbc.Row/Col/Card to standard Bootstrap Div structures.
    """
    return Div(
        Div(
            H2(t("landing.what_needed"), cls="text-center mb-4 mt-4"),
            
            # Row container with gutter spacing and centering
            Div(
                # Column 1: Chat/Investigation Mode
                Div(
                    Div(
                        Div(
                            Div("💬", style="font-size: 3rem", cls="text-center mb-3"),
                            H4(t("landing.investigate"), cls="text-center"),
                            P(
                                t("landing.complex_items"),
                                Br(),
                                t("landing.interactive"),
                                Br(),
                                t("landing.attach_images"),
                                cls="text-muted text-center"
                            ),
                            # Navigation link styled as a button
                            A(t("landing.start_investigation"), 
                              href="/chat", 
                              cls="btn btn-primary w-100 mt-3", 
                              id="btn-mode-chat"),
                            cls="card-body d-flex flex-column"
                        ),
                        cls="card h-100 mode-card"
                    ),
                    cls="col-md-5"
                ),
                
                # Column 2: Batch Processing Mode
                Div(
                    Div(
                        Div(
                            Div("📦", style="font-size: 3rem", cls="text-center mb-3"),
                            H4(t("landing.process_export"), cls="text-center"),
                            P(
                                t("landing.upload_ocr"),
                                Br(),
                                t("landing.classify_all"),
                                Br(),
                                t("landing.review_export"),
                                cls="text-muted text-center"
                            ),
                            # Navigation link styled as a button
                            A(t("landing.process_files"), 
                              href="/batch", 
                              cls="btn btn-primary w-100 mt-3", 
                              id="btn-mode-batch"),
                            cls="card-body d-flex flex-column"
                        ),
                        cls="card h-100 mode-card"
                    ),
                    cls="col-md-5"
                ),
                
                cls="row justify-content-center g-4"
            ),
            style="max-width: 800px; margin: 0 auto;"
        ),
        id="landing-page", 
        cls="py-5"
    )
