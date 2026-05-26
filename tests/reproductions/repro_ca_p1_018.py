"""Reproduce CA-P1-018: citations need legal weight and corpus metadata."""

import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from fasthtml.core import to_xml

from app.pages.shared.citations import SourceCitationCard, render_source_citation_card
from customs_assistant.core.models import Citation


def main() -> None:
    """Run the legal-weight citation reproduction."""

    citation = Citation(
        source_type="ucc_regulation",
        title="Union Customs Code Article 70",
        citation="Article 70",
        legal_weight="binding_law",
        corpus_version="taric-2026-05-01",
        retrieved_at=datetime(2026, 5, 1, 12, 0),
        valid_from=date(2016, 5, 1),
    )
    assert citation.legal_weight == "binding_law"
    html = to_xml(
        render_source_citation_card(
            SourceCitationCard(
                source_family=citation.source_type,
                title=citation.title,
                citation_anchor=citation.citation,
                legal_weight=citation.legal_weight,
                corpus_version=citation.corpus_version,
                retrieved_at=citation.retrieved_at,
                valid_from=citation.valid_from,
            )
        )
    ).lower()
    assert "binding law" in html
    assert "corpus version" in html
    assert "2026-05-01" in html


if __name__ == "__main__":
    main()
