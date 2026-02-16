import re
import html.parser
from typing import List

class TableParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: List[List[str]] = []
        self.current_row: List[str] = []
        self.in_cell = False
        self.current_cell_content = []

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.current_row = []
        elif tag in ('td', 'th'):
            self.in_cell = True
            self.current_cell_content = []

    def handle_endtag(self, tag):
        if tag == 'tr':
            self.rows.append(self.current_row)
        elif tag in ('td', 'th'):
            self.in_cell = False
            # Normalize whitespace: replace newlines/tabs with space, collapse multiple spaces
            content = "".join(self.current_cell_content)
            clean_content = " ".join(content.split())
            # Escape pipes to avoid breaking markdown table structure
            clean_content = clean_content.replace("|", r"\|")
            self.current_row.append(clean_content)

    def handle_data(self, data):
        if self.in_cell:
            self.current_cell_content.append(data)

def _convert_single_table(html_content: str) -> str:
    parser = TableParser()
    parser.feed(html_content)

    if not parser.rows:
        return html_content # Fallback if parsing fails or empty

    markdown_lines = []

    # Calculate max number of columns in any row
    # This prevents data loss if header is shorter than body (ragged table)
    num_cols = max(len(row) for row in parser.rows)

    # Get first row (header or first data row)
    header_row = parser.rows[0]
    padded_header = header_row + [""] * (num_cols - len(header_row))

    # Build header
    markdown_lines.append("| " + " | ".join(padded_header) + " |")

    # Build separator
    markdown_lines.append("| " + " | ".join(["---"] * num_cols) + " |")

    # Build body
    for row in parser.rows[1:]:
        # Pad row if too short
        padded_row = row + [""] * (num_cols - len(row))
        markdown_lines.append("| " + " | ".join(padded_row) + " |")

    return "\n" + "\n".join(markdown_lines) + "\n"

def convert_html_tables_to_markdown(text: str) -> str:
    """
    Converts HTML tables in the text to Markdown format.
    Handles standard <table> structures output by OCR.
    """
    if not text:
        return ""

    def replacement(match):
        table_html = match.group(0)
        try:
            return _convert_single_table(table_html)
        except Exception:
            return table_html

    # Use regex to identify tables.
    # Note: simple regex does not handle nested tables, but sufficient for OCR output.
    return re.sub(r'<table[^>]*>.*?</table>', replacement, text, flags=re.DOTALL | re.IGNORECASE)
