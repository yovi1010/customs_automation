"""Reproduce June 2026 batch-flow UX feedback regressions."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.pages.batch import fasthtml_routes as batch_routes
from app.pages.batch.fasthtml_routes import (
    DocumentEvidencePanel,
    ItemDetailPanel,
    OcrTextPanel,
    ProgressiveReviewTable,
)
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentRecord,
    DocumentReviewSchema,
    DocumentRole,
    DocumentType,
    ReviewFieldSpec,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.classification.classifier import CLASSIFICATION_PROMPT_TEMPLATE


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _vehicle_item() -> dict[str, object]:
    return {
        "line_number": 1,
        "description": "Ford Fusion 2017 Accidented Vehicle for Export",
        "taric_code": "8703239000",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "missing_information": [
            "Partner country",
            "Country of origin",
            "country_of_origin",
        ],
        "classification_workbench": {
            "confidence": "medium",
            "confidence_explanation": {
                "source": "model",
                "calibrated_meaning": "**Средна увереност**.",
                "explanation": "Проверете типа на превозното средство.",
                "downgrade_reasons": ["Partner country", "country_of_origin"],
            },
            "gir_reasoning": "GIR 1 places the vehicle in heading 8703.",
            "legal_notes": ["Chapter 87 Note 1#Chapter 87 Note 3"],
            "ecj_references": [
                "62006CJ0486: Judgment of the Court.#Reference for a preliminary ruling.#Case C-486/06."
            ],
            "candidates": [
                {
                    "rank": 1,
                    "taric_code": "8703239000",
                    "description": "Passenger vehicle.",
                    "source": "model_primary",
                    "reasoning": "Selected under GIR 1.",
                    "ecj_references": [
                        "62006CJ0486: Judgment of the Court.#Reference for a preliminary ruling.#Case C-486/06."
                    ],
                    "selected": True,
                },
                {
                    "rank": 2,
                    "taric_code": "8704310000",
                    "description": "Goods transport vehicle.",
                    "source": "model_alternative",
                    "reasoning": "Rejected because the vehicle is described as a passenger vehicle, not a goods transport vehicle.",
                    "selected": False,
                }
            ],
        },
    }


def _legal_context_is_readable() -> None:
    set_lang("bg")
    html = to_xml(ItemDetailPanel("feedback", 0, _vehicle_item()))

    _assert("Класификация" in html, "detail tab is not localized")
    _assert("Classification" not in html, "English detail tab leaked into Bulgarian UI")
    _assert("BTI/ECJ доказателства" in html, "selected candidate legal evidence is missing")
    _assert("#Reference" not in html, "hashed ECJ evidence is still glued together")
    _assert("vibe-legal-context-list" in html, "legal context does not use readable list styling")
    _assert("Партньорска държава" in html, "missing-info label is not localized")
    _assert("country_of_origin" not in html, "raw snake_case reviewer label leaked")
    _assert("Покажи още" in html or "Покажи по-малко" in html, "show-more control is not localized")


def _processing_progress_is_macroscopic() -> None:
    set_lang("bg")
    job = BatchJob(
        job_id="feedback-processing",
        status=JobStatus.PROCESSING,
        total_items=4,
        processed_items=2,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Ford Fusion",
                invoice_value=2100.0,
                currency="CAD",
                status=ItemStatus.PENDING,
            )
        ],
    )

    html = to_xml(ProgressiveReviewTable("feedback-processing", job))
    _assert("Обработват се данни: 2 от 4 артикула..." in html, "progress copy is too small/ambiguous")
    _assert("vibe-review-progress-panel" in html, "global review progress panel is missing")
    _assert("vibe-review-progress-fill" in html, "global review progress bar is missing")


def _ocr_review_affordances_are_stable() -> None:
    set_lang("bg")
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    _assert(
        ".vibe-doc-summary-optional-drawer[open] .vibe-doc-summary-optional-summary::after"
        in css,
        "optional drawer chevron is not controlled independently",
    )
    _assert(
        ".vibe-doc-summary-optional-summary::marker" in css,
        "native optional drawer marker is not suppressed",
    )
    warning_html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\nSeller</b>: Example\n| # | Description | Qty | Total |\n| 1 | Widget | 1 | 100.00 |",
            filename="inv_1.pdf",
        )
    )
    _assert("bi-exclamation-triangle-fill" in warning_html, "OCR warning lacks a warning icon")
    _assert("border: 1px solid #FDE047" in css, "OCR warning does not use the warning palette")

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="empty.pdf",
                document_type=DocumentType.UNKNOWN,
                role=DocumentRole.UNKNOWN,
            )
        ]
    )
    schema = DocumentReviewSchema(
        document_type=DocumentType.UNKNOWN,
        role=DocumentRole.UNKNOWN,
        title="No optional fields",
        fields=[],
    )
    optional_html = to_xml(batch_routes._schema_summary_grid(bundle, bundle.documents[0], schema))
    _assert("Няма извлечени допълнителни данни" in optional_html, "optional fields drawer disappears")

    optional_schema = DocumentReviewSchema(
        document_type=DocumentType.TRANSPORT_DOCUMENT,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        title="Transport context",
        fields=[
            ReviewFieldSpec(
                key="transport.route_from",
                label="Route from",
                form_field="field_route_from",
            ),
            ReviewFieldSpec(
                key="transport.route_to",
                label="Route to",
                form_field="field_route_to",
            ),
        ],
    )
    optional_drawer_html = to_xml(batch_routes._schema_summary_grid(bundle, bundle.documents[0], optional_schema))
    _assert(
        "Допълнителни данни (Произход, Застраховка...)" in optional_drawer_html,
        "optional drawer label does not explain supporting context",
    )
    _assert("field_route_from" in optional_drawer_html, "optional fields are not retained in the drawer")
    _assert(
        'class="vibe-doc-summary-optional-drawer"' in optional_drawer_html,
        "optional drawer lacks its own stable class",
    )
    _assert(
        "vibe-doc-line-source-detail vibe-doc-summary-optional-drawer" not in optional_drawer_html,
        "optional drawer still reuses line-source detail behavior",
    )
    _assert("bi-info-circle" in optional_drawer_html, "optional drawer lacks a purpose hint")

    panel_html = to_xml(OcrTextPanel("COMMERCIAL INVOICE\nSeller: Example", filename="inv_1.pdf"))
    _assert("Виж OCR източника" not in panel_html, "OCR source drawer appears in the validation panel")
    _assert("vibe-ocr-source-drawer" not in panel_html, "OCR source drawer chrome still renders")
    _assert('name="ocr_text"' in panel_html, "hidden OCR text field was removed from the validation form")


def _classification_prompt_is_domain_scoped() -> None:
    _assert(
        "Evaluate classification confidence ONLY" in CLASSIFICATION_PROMPT_TEMPLATE,
        "classification confidence prompt is not scoped away from origin/valuation",
    )
    _assert(
        "Do not mention partner country, country of origin, origin, valuation" in CLASSIFICATION_PROMPT_TEMPLATE,
        "classification prompt does not prohibit origin/valuation leakage",
    )


def main() -> int:
    checks = [
        ("legal context readability", _legal_context_is_readable),
        ("processing progress", _processing_progress_is_macroscopic),
        ("OCR review affordances", _ocr_review_affordances_are_stable),
        ("classification prompt scoping", _classification_prompt_is_domain_scoped),
    ]
    failures = 0
    for label, check in checks:
        try:
            check()
        except AssertionError as exc:
            failures += 1
            print(f"FAIL: {label}: {exc}")
        else:
            print(f"PASS: {label}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
