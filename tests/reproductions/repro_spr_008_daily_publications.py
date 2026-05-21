"""Reproduce SPR-008 TARIC daily-publication table parsing."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


HTML = """
<table class="ecl-table ecl-table--zebra table-result">
  <tbody class="ecl-table__body">
    <tr class="ecl-table__row">
      <td class="ecl-table__cell" data-ecl-table-header="Publication date">
        2026-05-20 19:15
      </td>
      <td class="ecl-table__cell" data-ecl-table-header="Publication file">
        TARIC_20260520_1915.zip
      </td>
      <td class="ecl-table__cell">
        <a href="https://ec.europa.eu/taxation_customs/dds2/taric/taric_management.jsp?publicationDate=2026-05-20 19:15&amp;message=extract">Download</a>
      </td>
    </tr>
  </tbody>
</table>
"""


def main() -> int:
    """Run the reproduction.

    Returns:
        Process exit code.
    """

    from tools.content_ingest.bronze.fetch_taric_daily_publications import (
        parse_daily_publications,
    )

    publications = parse_daily_publications(
        HTML,
        listing_url="https://ec.europa.eu/taxation_customs/dds2/taric/daily_publications.jsp?Lang=en",
    )
    assert len(publications) == 1
    publication = publications[0]
    assert publication.publication_date == "2026-05-20 19:15"
    assert publication.publication_file == "TARIC_20260520_1915.zip"
    assert "publicationDate=2026-05-20%2019%3A15" in publication.download_url
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
