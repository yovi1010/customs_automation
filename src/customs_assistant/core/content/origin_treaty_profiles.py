"""Parser-profile helpers for treaty-origin source captures."""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Literal, TypeAlias
from xml.etree import ElementTree

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from pathlib import Path

OriginTreatyParserProfile: TypeAlias = Literal["generic", "pem", "ceta", "uk-eu", "eu-japan"]
_PsrRowMode: TypeAlias = Literal["three_column", "two_column", "uk_eu_nested"]

_TEXT_BLOCK_CLASSES = frozenset(
    {"oj-ti-art", "oj-sti-art", "oj-normal", "oj-ti-grseq-1"}
)


class TreatyParserProfileConfig(BaseModel):
    """Treaty parser defaults for a known source family.

    Args:
        profile: CLI-facing parser profile name.
        slug: Canonical agreement slug.
        display_name: Human-readable agreement name.
        parties: Agreement parties.
        effective_from: Agreement validity start date.
        source_title: Source-document title for citations.
        aliases: Alternative aliases for agreement resolution.
        psr_source_citation: Human-readable PSR annex citation prefix.
        psr_row_mode: Table-row parser strategy.
        table_markers: Optional text markers that identify PSR tables.
    """

    profile: OriginTreatyParserProfile
    slug: str
    display_name: str
    parties: list[str] = Field(default_factory=list)
    effective_from: str | None = None
    source_title: str
    aliases: tuple[str, ...] = ()
    psr_source_citation: str
    psr_row_mode: _PsrRowMode
    table_markers: tuple[str, ...] = ()


@dataclass
class _OpenTextBlock:
    tag: str
    classes: tuple[str, ...]
    element_id: str | None
    text_parts: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _HtmlTextBlock:
    tag: str
    classes: tuple[str, ...]
    element_id: str | None
    text: str


@dataclass(frozen=True)
class _HtmlTableRow:
    cells: tuple[str, ...]
    citation_anchor: str | None


@dataclass(frozen=True)
class _HtmlTable:
    rows: tuple[_HtmlTableRow, ...]


@dataclass(frozen=True)
class _ParsedTreatySource:
    text_blocks: list[_HtmlTextBlock]
    tables: list[_HtmlTable]


class _OriginTreatyHtmlParser(HTMLParser):
    """Minimal HTML parser for EUR-Lex-style article blocks and PSR tables."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text_blocks: list[_HtmlTextBlock] = []
        self.tables: list[_HtmlTable] = []
        self._open_blocks: list[_OpenTextBlock] = []
        self._table_depth = 0
        self._current_table_rows: list[_HtmlTableRow] | None = None
        self._current_row_cells: list[str] | None = None
        self._current_row_anchor: str | None = None
        self._current_cell_parts: list[str] | None = None

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        """Handle an opening HTML tag.

        Args:
            tag: Lowercase tag name supplied by ``HTMLParser``.
            attrs: HTML attributes for this tag.
        """

        attributes = {key.lower(): value or "" for key, value in attrs}
        classes = _split_classes(attributes.get("class", ""))
        element_id = attributes.get("id") or None

        if _TEXT_BLOCK_CLASSES.intersection(classes):
            self._open_blocks.append(
                _OpenTextBlock(tag=tag, classes=classes, element_id=element_id)
            )

        if tag == "br":
            self._append_text(" ")
            return

        if tag == "table":
            self._table_depth += 1
            if self._table_depth == 1:
                self._current_table_rows = []
            return

        if self._table_depth <= 0:
            return

        if tag == "tr":
            self._current_row_cells = []
            self._current_row_anchor = element_id
            return

        if tag in {"td", "th"} and self._current_row_cells is not None:
            self._current_cell_parts = []

    def handle_endtag(self, tag: str) -> None:
        """Handle a closing HTML tag.

        Args:
            tag: Lowercase tag name supplied by ``HTMLParser``.
        """

        if tag in {"td", "th"} and self._current_cell_parts is not None:
            if self._current_row_cells is not None:
                self._current_row_cells.append(_clean_inline(self._current_cell_parts))
            self._current_cell_parts = None

        if tag == "tr" and self._current_row_cells is not None:
            if self._current_table_rows is not None and any(self._current_row_cells):
                self._current_table_rows.append(
                    _HtmlTableRow(
                        cells=tuple(self._current_row_cells),
                        citation_anchor=self._current_row_anchor,
                    )
                )
            self._current_row_cells = None
            self._current_row_anchor = None

        if tag == "table" and self._table_depth > 0:
            if self._table_depth == 1 and self._current_table_rows is not None:
                self.tables.append(_HtmlTable(rows=tuple(self._current_table_rows)))
                self._current_table_rows = None
            self._table_depth -= 1

        for index in range(len(self._open_blocks) - 1, -1, -1):
            block = self._open_blocks[index]
            if block.tag != tag:
                continue
            self._open_blocks.pop(index)
            text = _clean_inline(block.text_parts)
            if text:
                self.text_blocks.append(
                    _HtmlTextBlock(
                        tag=block.tag,
                        classes=block.classes,
                        element_id=block.element_id,
                        text=text,
                    )
                )
            break

    def handle_data(self, data: str) -> None:
        """Handle text data.

        Args:
            data: Text content between tags.
        """

        self._append_text(data)

    def _append_text(self, data: str) -> None:
        for block in self._open_blocks:
            block.text_parts.append(data)
        if self._current_cell_parts is not None:
            self._current_cell_parts.append(data)


PARSER_PROFILE_CONFIGS: dict[str, TreatyParserProfileConfig] = {
    "pem": TreatyParserProfileConfig(
        profile="pem",
        slug="pem_2023",
        display_name="PEM Convention (2023 Transitional Rules)",
        parties=["EU", "PEM Contracting Parties"],
        effective_from="2024-01-01",
        source_title="PEM Convention rules of origin",
        aliases=(
            "pem",
            "pem convention",
            "pem 2023",
            "pan-euro-med",
            "pan-euro-mediterranean",
        ),
        psr_source_citation="PEM Appendix I, Annex II",
        psr_row_mode="three_column",
    ),
    "ceta": TreatyParserProfileConfig(
        profile="ceta",
        slug="ceta",
        display_name="CETA (EU-Canada)",
        parties=["EU", "Canada"],
        effective_from="2017-09-21",
        source_title="CETA Protocol on rules of origin",
        aliases=("ceta", "canada", "canadian", "eu-canada"),
        psr_source_citation="CETA Annex 5-A",
        psr_row_mode="two_column",
        table_markers=("harmonized system", "harmonised system"),
    ),
    "uk-eu": TreatyParserProfileConfig(
        profile="uk-eu",
        slug="uk_eu",
        display_name="EU-UK Trade and Cooperation Agreement",
        parties=["EU", "United Kingdom"],
        effective_from="2021-01-01",
        source_title="EU-UK TCA Protocol on rules of origin",
        aliases=("uk", "united kingdom", "britain", "tca", "uk-eu", "eu-uk"),
        psr_source_citation="EU-UK TCA Annex ORIG-2",
        psr_row_mode="uk_eu_nested",
        table_markers=("harmonised system", "harmonized system"),
    ),
    "eu-japan": TreatyParserProfileConfig(
        profile="eu-japan",
        slug="eu_japan",
        display_name="EU-Japan Economic Partnership Agreement",
        parties=["EU", "Japan"],
        effective_from="2019-02-01",
        source_title="EU-Japan EPA Chapter 3 and Annex 3-B",
        aliases=("japan", "japanese", "eu-japan", "jefta", "epa"),
        psr_source_citation="EU-Japan EPA Annex 3-B",
        psr_row_mode="two_column",
    ),
}


def parser_profile_choices() -> tuple[str, ...]:
    """Return supported parser profile names for CLI validation.

    Returns:
        Tuple of supported profile choices.
    """

    return ("generic", *PARSER_PROFILE_CONFIGS.keys())


def normalize_origin_treaty_parser_profile(
    value: str | None,
) -> OriginTreatyParserProfile | None:
    """Normalize a parser profile value.

    Args:
        value: CLI or caller supplied profile value.

    Returns:
        Normalized profile, or ``None`` for the generic parser.

    Raises:
        ValueError: If the supplied value is not a supported profile.
    """

    if value is None:
        return None
    normalized = value.strip().lower().replace("_", "-")
    if normalized in {"", "generic", "auto"}:
        return None
    if normalized not in PARSER_PROFILE_CONFIGS:
        choices = ", ".join(parser_profile_choices())
        raise ValueError(f"unsupported origin treaty parser profile {value!r}; choose one of: {choices}")
    return normalized  # type: ignore[return-value]


def parse_origin_treaty_profile_records(
    path: Path,
    parser_profile: OriginTreatyParserProfile,
) -> list[dict[str, object]]:
    """Parse a treaty source file using a known agreement profile.

    Args:
        path: Offline treaty source path.
        parser_profile: Known parser profile to apply.

    Returns:
        Extraction records compatible with ``normalize_extracted_origin_treaties``.

    Raises:
        ValueError: If the parser profile is generic or unknown.
    """

    normalized_profile = normalize_origin_treaty_parser_profile(parser_profile)
    if normalized_profile is None:
        raise ValueError("generic parser profile does not use profile extraction")

    config = PARSER_PROFILE_CONFIGS[normalized_profile]
    source = _parse_profile_source(path)

    records: list[dict[str, object]] = [_metadata_record(path, config)]
    article_records, core_rule_records = _article_records(source.text_blocks, config)
    records.extend(article_records)
    records.extend(_psr_records(source.tables, config))
    records.extend(core_rule_records)
    return records


def _parse_profile_source(path: Path) -> _ParsedTreatySource:
    if path.suffix.lower() == ".zip":
        return _parse_formex_texts(_read_zip_xml_texts(path))

    text = path.read_text(encoding="utf-8")
    if _looks_like_formex_xml(text):
        return _parse_formex_texts([text])

    parser = _OriginTreatyHtmlParser()
    parser.feed(text)
    return _ParsedTreatySource(
        text_blocks=parser.text_blocks,
        tables=parser.tables,
    )


def _read_zip_xml_texts(path: Path) -> list[str]:
    texts: list[str] = []
    with zipfile.ZipFile(path) as archive:
        xml_names = sorted(
            name
            for name in archive.namelist()
            if name.lower().endswith(".xml")
        )
        for name in xml_names:
            texts.append(archive.read(name).decode("utf-8", errors="replace"))
    return texts


def _looks_like_formex_xml(text: str) -> bool:
    stripped = text.lstrip()[:1000]
    return (
        stripped.startswith("<?xml")
        and ("<DOC" in stripped or "<ARTICLE" in text[:10000] or "<TBL" in text[:10000])
    )


def _parse_formex_texts(xml_texts: list[str]) -> _ParsedTreatySource:
    text_blocks: list[_HtmlTextBlock] = []
    tables: list[_HtmlTable] = []
    for text in xml_texts:
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError:
            continue
        text_blocks.extend(_formex_article_blocks(root))
        tables.extend(_formex_tables(root))
    return _ParsedTreatySource(text_blocks=text_blocks, tables=tables)


def _formex_article_blocks(root: ElementTree.Element) -> list[_HtmlTextBlock]:
    blocks: list[_HtmlTextBlock] = []
    for article in root.iter():
        if _formex_tag(article) != "ARTICLE":
            continue
        article_number = _formex_first_child_text(article, "TI.ART")
        if not article_number:
            continue
        title = _formex_first_child_text(article, "STI.ART")
        element_id = _formex_identifier(article)
        blocks.append(
            _HtmlTextBlock(
                tag="article",
                classes=("oj-ti-art",),
                element_id=element_id,
                text=article_number,
            )
        )
        if title:
            blocks.append(
                _HtmlTextBlock(
                    tag="title",
                    classes=("oj-sti-art",),
                    element_id=element_id,
                    text=title,
                )
            )
        body_parts = [
            text
            for child in article
            if _formex_tag(child) not in {"TI.ART", "STI.ART"}
            if (text := _formex_text(child))
        ]
        if body_parts:
            blocks.append(
                _HtmlTextBlock(
                    tag="p",
                    classes=("oj-normal",),
                    element_id=element_id,
                    text=" ".join(body_parts),
                )
            )
    return blocks


def _formex_tables(root: ElementTree.Element) -> list[_HtmlTable]:
    tables: list[_HtmlTable] = []
    for table in root.iter():
        if _formex_tag(table) != "TBL":
            continue
        rows: list[_HtmlTableRow] = []
        for row in table.iter():
            if _formex_tag(row) != "ROW":
                continue
            cells = tuple(
                _formex_text(cell) or ""
                for cell in row
                if _formex_tag(cell) == "CELL"
            )
            if any(cells):
                rows.append(
                    _HtmlTableRow(
                        cells=cells,
                        citation_anchor=_formex_identifier(row),
                    )
                )
        if rows:
            tables.append(_HtmlTable(rows=tuple(rows)))
    return tables


def _formex_first_child_text(
    element: ElementTree.Element,
    tag_name: str,
) -> str | None:
    for child in element:
        if _formex_tag(child) == tag_name:
            return _formex_text(child)
    return None


def _formex_text(element: ElementTree.Element) -> str | None:
    return _clean_text(" ".join(element.itertext()))


def _formex_identifier(element: ElementTree.Element) -> str | None:
    return element.attrib.get("IDENTIFIER") or element.attrib.get("ID")


def _formex_tag(element: ElementTree.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _metadata_record(
    path: Path,
    config: TreatyParserProfileConfig,
) -> dict[str, object]:
    return {
        "record_type": "agreement",
        "slug": config.slug,
        "display_name": config.display_name,
        "parties": list(config.parties),
        "scheme_type": "preferential",
        "effective_from": config.effective_from,
        "aliases": list(config.aliases),
        "source": {
            "url_or_path": str(path),
            "title": config.source_title,
            "jurisdiction": "EU",
            "language": "en",
        },
    }


def _article_records(
    blocks: list[_HtmlTextBlock],
    config: TreatyParserProfileConfig,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    articles: list[dict[str, object]] = []
    core_rules: list[dict[str, object]] = []
    for index, block in enumerate(blocks):
        if "oj-ti-art" not in block.classes:
            continue
        title = ""
        paragraphs: list[str] = []
        for next_block in blocks[index + 1 :]:
            if "oj-ti-art" in next_block.classes or "oj-ti-grseq-1" in next_block.classes:
                break
            if "oj-sti-art" in next_block.classes and not title:
                title = next_block.text
                continue
            if "oj-normal" in next_block.classes:
                paragraphs.append(next_block.text)
        body = "\n".join(paragraphs).strip()
        if not body:
            continue
        article_number = block.text
        citation_anchor = block.element_id or _slugify(f"{config.slug}-{article_number}")
        articles.append(
            {
                "record_type": "article",
                "agreement_slug": config.slug,
                "article_number": article_number,
                "title": title,
                "text": body,
                "citation_anchor": citation_anchor,
            }
        )
        core_rule_type = _profile_core_rule_type(title, body)
        if core_rule_type is not None:
            core_rules.append(
                {
                    "record_type": "core_rule",
                    "agreement_slug": config.slug,
                    "category": core_rule_type,
                    "title": title or article_number,
                    "text": body,
                    "citation_anchor": citation_anchor,
                }
            )
    return articles, core_rules


def _psr_records(
    tables: list[_HtmlTable],
    config: TreatyParserProfileConfig,
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for table in tables:
        if not _table_matches_profile(table, config):
            continue
        if config.psr_row_mode == "uk_eu_nested":
            records.extend(_uk_eu_nested_psr_records(table, config, start_index=len(records) + 1))
            continue
        for row in table.rows:
            cells = _non_empty_cells(row.cells)
            if not cells or _is_header_row(cells):
                continue
            code = cells[0]
            if not _looks_like_hs_range(code):
                continue
            description = cells[1] if len(cells) > 2 and config.psr_row_mode == "three_column" else None
            if len(cells) > 3 and config.psr_row_mode == "three_column":
                rule = " OR ".join(cell for cell in cells[2:] if cell and cell != "-")
            else:
                rule = cells[-1]
            record = _psr_record(
                config=config,
                code=code,
                description=description,
                rule=rule,
                citation_anchor=row.citation_anchor,
                index=len(records) + 1,
            )
            if record is not None:
                records.append(record)
    return records


def _uk_eu_nested_psr_records(
    table: _HtmlTable,
    config: TreatyParserProfileConfig,
    start_index: int,
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    current_code = ""
    current_anchor: str | None = None
    current_rules: list[str] = []

    def flush_current() -> None:
        if not current_code or not current_rules:
            return
        record = _psr_record(
            config=config,
            code=current_code,
            description=None,
            rule=" | ".join(current_rules),
            citation_anchor=current_anchor,
            index=start_index + len(records),
        )
        if record is not None:
            records.append(record)

    for row in table.rows:
        cells = _non_empty_cells(row.cells)
        if len(cells) < 2 or _is_header_row(cells):
            continue
        first_cell = cells[0]
        if _looks_like_hs_range(first_cell):
            flush_current()
            current_code = first_cell
            current_anchor = row.citation_anchor
            current_rules = _rule_cells(cells[1:])
            continue
        if current_code and first_cell.startswith(("—", "-", "\u2013", "\u2014")):
            current_rules.extend(_rule_cells(cells[1:]))
    flush_current()
    return records


def _psr_record(
    config: TreatyParserProfileConfig,
    code: str,
    description: str | None,
    rule: str,
    citation_anchor: str | None,
    index: int,
) -> dict[str, object] | None:
    cleaned_rule = _clean_text(rule)
    if not cleaned_rule:
        return None
    return {
        "record_type": "psr",
        "agreement_slug": config.slug,
        "hs_range": code,
        "description": _clean_text(description),
        "rule_text": cleaned_rule,
        "source_citation": f"{config.psr_source_citation}, row {code}",
        "citation_anchor": citation_anchor or _slugify(f"{config.slug}-{code}-{index}"),
    }


def _table_matches_profile(
    table: _HtmlTable,
    config: TreatyParserProfileConfig,
) -> bool:
    if not config.table_markers:
        return True
    table_text = " ".join(" ".join(row.cells) for row in table.rows).lower()
    return any(marker in table_text for marker in config.table_markers)


def _profile_core_rule_type(title: str, text: str) -> str | None:
    haystack = re.sub(r"[^a-z0-9]+", "_", f"{title} {text[:500]}".lower()).strip("_")
    if "proof" in haystack or "statement_on_origin" in haystack or "certificate" in haystack:
        return "proof_requirements"
    if "direct_transport" in haystack or "non_alteration" in haystack or "non_manipulation" in haystack:
        return "direct_transport"
    if "insufficient" in haystack or "minimal_operations" in haystack:
        return "insufficient_operations"
    if "cumulation" in haystack or "accumulation" in haystack:
        return "cumulation"
    if "tolerance" in haystack or "de_minimis" in haystack:
        return "tolerance"
    return None


def _looks_like_hs_range(value: str) -> bool:
    text = value.strip()
    return bool(re.match(r"(?i)^(?:ex\s+)?(?:cn\s+|hs\s+)?(?:chapter\s+)?\d{1,4}(?:[\s.\-\u2013\u2014]|\b)", text))


def _is_header_row(cells: list[str]) -> bool:
    first = cells[0].strip().lower()
    return first in {"", "(1)", "heading", "hs heading", "harmonized system", "harmonised system"}


def _rule_cells(cells: list[str]) -> list[str]:
    return [_cleaned for cell in cells if (_cleaned := _clean_text(cell)) and _cleaned not in {"-", "—"}]


def _non_empty_cells(cells: tuple[str, ...]) -> list[str]:
    return [cell for cell in (_clean_text(cell) for cell in cells) if cell]


def _split_classes(value: str) -> tuple[str, ...]:
    return tuple(part for part in re.split(r"\s+", value.strip()) if part)


def _clean_inline(parts: list[str]) -> str:
    return _clean_text(" ".join(parts)) or ""


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(str(value).replace("\xa0", " ").split()).strip()
    return cleaned or None


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "origin-treaty"
