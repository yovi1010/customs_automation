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

OriginTreatyParserProfile: TypeAlias = Literal[
    "generic",
    "pem",
    "ceta",
    "uk-eu",
    "eu-japan",
    "eu-korea",
    "eu-switzerland",
    "eu-turkey",
    "eu-singapore",
    "eu-vietnam",
    "gsp-standard",
    "gsp-plus",
    "gsp-eba",
]
_PsrRowMode: TypeAlias = Literal["three_column", "two_column", "uk_eu_nested"]

_TEXT_BLOCK_CLASSES = frozenset(
    {"oj-ti-art", "oj-sti-art", "oj-normal", "oj-ti-grseq-1"}
)
_PSR_RULE_HEADER_MARKERS = (
    "product specific rule",
    "product-specific rule",
    "sufficient production",
    "working or processing",
)
_RULE_TEXT_MARKERS = (
    "wholly obtained",
    "change from",
    "change to",
    "manufacture",
    "manufacturing",
    "production",
    "produced",
    "process",
    "processing",
    "cth",
    "ctsh",
    "cc",
    "maxnom",
    "rvc",
    "value of non-originating",
    "weaving",
    "spinning",
    "knitting",
    "cutting",
    "dyeing",
    "printing",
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
        article_number_patterns: Optional regex patterns for in-scope articles.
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
    article_number_patterns: tuple[str, ...] = ()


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
        article_number_patterns=(
            r"(?i)^article\s+orig[.\s]\d+\b",
            r"(?i)^article\s+(?:3[7-9]|[4-5]\d|6[0-8])\b",
        ),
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
        table_markers=(
            "column 2 product specific rule of origin",
            "product-specific rule",
        ),
        article_number_patterns=(r"(?i)^article\s+3\.\d+\b",),
    ),
    "eu-korea": TreatyParserProfileConfig(
        profile="eu-korea",
        slug="eu_korea",
        display_name="EU-South Korea Free Trade Agreement",
        parties=["EU", "South Korea"],
        effective_from="2011-07-01",
        source_title="EU-Korea FTA Protocol on rules of origin",
        aliases=("eu-korea", "korea", "south korea", "korea fta", "eu-kr"),
        psr_source_citation="EU-Korea FTA Annex II",
        psr_row_mode="two_column",
        table_markers=("harmonised system", "harmonized system", "hs heading"),
    ),
    "eu-switzerland": TreatyParserProfileConfig(
        profile="eu-switzerland",
        slug="eu_switzerland",
        display_name="EU-Switzerland/EFTA Rules of Origin",
        parties=["EU", "Switzerland", "EFTA"],
        effective_from="2016-02-01",
        source_title="EU-Switzerland Protocol 3 and PEM rules of origin",
        aliases=(
            "switzerland",
            "swiss",
            "norway",
            "iceland",
            "liechtenstein",
            "efta",
        ),
        psr_source_citation="EU-Switzerland Protocol 3 / PEM Appendix I, Annex II",
        psr_row_mode="three_column",
    ),
    "eu-turkey": TreatyParserProfileConfig(
        profile="eu-turkey",
        slug="eu_turkey",
        display_name="EU-Turkey Customs Union and Origin Regimes",
        parties=["EU", "Turkey"],
        effective_from="1996-01-01",
        source_title="EU-Turkey customs union and preferential-origin implementing provisions",
        aliases=("eu-turkey", "turkey", "turkiye", "customs union", "atr", "a.tr"),
        psr_source_citation="EU-Turkey origin protocol / implementing decision",
        psr_row_mode="three_column",
    ),
    "eu-singapore": TreatyParserProfileConfig(
        profile="eu-singapore",
        slug="eusfta",
        display_name="EU-Singapore Free Trade Agreement",
        parties=["EU", "Singapore"],
        effective_from="2019-11-21",
        source_title="EU-Singapore FTA Protocol 1 on rules of origin",
        aliases=("eusfta", "eu-singapore", "singapore", "eu-sg"),
        psr_source_citation="EU-Singapore FTA Protocol 1, Annex B",
        psr_row_mode="two_column",
        table_markers=("harmonised system", "harmonized system", "product specific rule"),
    ),
    "eu-vietnam": TreatyParserProfileConfig(
        profile="eu-vietnam",
        slug="evfta",
        display_name="EU-Vietnam Free Trade Agreement",
        parties=["EU", "Vietnam"],
        effective_from="2020-08-01",
        source_title="EU-Vietnam FTA Protocol 1 on rules of origin",
        aliases=("evfta", "eu-vietnam", "vietnam", "eu-vn"),
        psr_source_citation="EU-Vietnam FTA Protocol 1, Annex II",
        psr_row_mode="two_column",
        table_markers=("harmonised system", "harmonized system", "product specific rule"),
    ),
    "gsp-standard": TreatyParserProfileConfig(
        profile="gsp-standard",
        slug="gsp_standard",
        display_name="Generalised Scheme of Preferences (GSP) - Standard",
        parties=["EU", "GSP beneficiary countries"],
        effective_from="2014-01-01",
        source_title="EU GSP standard arrangement and UCC GSP rules of origin",
        aliases=(
            "gsp",
            "gsp standard",
            "standard gsp",
            "generalised scheme of preferences",
            "generalized scheme of preferences",
        ),
        psr_source_citation="UCC Delegated Regulation Annex 22-03",
        psr_row_mode="two_column",
        table_markers=("annex 22-03", "working or processing", "originating status"),
    ),
    "gsp-plus": TreatyParserProfileConfig(
        profile="gsp-plus",
        slug="gsp_plus",
        display_name="Generalised Scheme of Preferences (GSP+) - Special Incentive Arrangement",
        parties=["EU", "GSP+ beneficiary countries"],
        effective_from="2014-01-01",
        source_title="EU GSP+ arrangement and UCC GSP rules of origin",
        aliases=("gsp+", "gsp-plus", "gsp plus", "special incentive arrangement"),
        psr_source_citation="UCC Delegated Regulation Annex 22-03",
        psr_row_mode="two_column",
        table_markers=("annex 22-03", "working or processing", "originating status"),
    ),
    "gsp-eba": TreatyParserProfileConfig(
        profile="gsp-eba",
        slug="gsp_eba",
        display_name="Everything But Arms (EBA) - Least Developed Countries",
        parties=["EU", "Least developed countries"],
        effective_from="2014-01-01",
        source_title="EU EBA arrangement and UCC GSP rules of origin",
        aliases=("eba", "everything but arms", "ldc", "least developed countries"),
        psr_source_citation="UCC Delegated Regulation Annex 22-03",
        psr_row_mode="two_column",
        table_markers=("annex 22-03", "working or processing", "originating status"),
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
        article_number = block.text
        if not _article_matches_profile(article_number, config):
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
        rule_column_index = _table_rule_column_index(table, config)
        if config.psr_row_mode == "uk_eu_nested":
            records.extend(_uk_eu_nested_psr_records(table, config, start_index=len(records) + 1))
            continue
        for row in table.rows:
            cells = _non_empty_cells(row.cells)
            if not cells or _is_header_row(cells):
                continue
            code = _clean_hs_range_cell(cells[0])
            if not _looks_like_hs_range(code):
                continue
            if rule_column_index >= len(cells):
                continue
            description = (
                cells[1]
                if len(cells) > 2 and rule_column_index != 1
                else None
            )
            if (
                config.psr_row_mode == "three_column"
                and rule_column_index < len(cells) - 1
            ):
                rule = " OR ".join(
                    cell
                    for cell in cells[rule_column_index:]
                    if cell and cell != "-"
                )
            else:
                rule = cells[rule_column_index]
            if _is_section_description_row(code, rule):
                continue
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
    return _deduplicate_psr_records(records)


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
        code = _clean_hs_range_cell(first_cell)
        if _looks_like_hs_range(code):
            flush_current()
            current_code = code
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


def _article_matches_profile(
    article_number: str,
    config: TreatyParserProfileConfig,
) -> bool:
    if not config.article_number_patterns:
        return True
    return any(
        re.match(pattern, article_number.strip())
        for pattern in config.article_number_patterns
    )


def _table_rule_column_index(
    table: _HtmlTable,
    config: TreatyParserProfileConfig,
) -> int:
    for row in table.rows[:5]:
        cells = _non_empty_cells(row.cells)
        for index, cell in enumerate(cells):
            normalized = cell.lower()
            if any(marker in normalized for marker in _PSR_RULE_HEADER_MARKERS):
                return index
    if config.psr_row_mode == "three_column":
        return 2
    return 1


def _profile_core_rule_type(title: str, text: str) -> str | None:
    haystack = re.sub(r"[^a-z0-9]+", "_", f"{title} {text[:500]}".lower()).strip("_")
    if _profile_origin_proof_signal(haystack):
        return "proof_requirements"
    if _profile_direct_transport_signal(haystack):
        return "direct_transport"
    if _profile_insufficient_operations_signal(haystack):
        return "insufficient_operations"
    if _profile_has_normalized_token(haystack, "cumulation"):
        return "cumulation"
    if "tolerance" in haystack or "de_minimis" in haystack:
        return "tolerance"
    return None


def _profile_origin_proof_signal(normalized: str) -> bool:
    proof_terms = (
        "proof_of_origin",
        "statement_on_origin",
        "origin_declaration",
        "certificate_of_origin",
        "movement_certificate",
        "importer_s_knowledge",
        "importer_knowledge",
        "claim_for_preferential_tariff_treatment",
        "eur_1",
        "eur_med",
        "rex",
    )
    if any(term in normalized for term in proof_terms):
        return True
    if "proof" in normalized and (
        "origin" in normalized or "preferential" in normalized
    ):
        return True
    return "certificate" in normalized and "origin" in normalized


def _profile_has_normalized_token(normalized: str, token: str) -> bool:
    return bool(re.search(rf"(?:^|_){re.escape(token)}(?:_|$)", normalized))


def _profile_direct_transport_signal(normalized: str) -> bool:
    direct_terms = (
        "direct_transport",
        "transported_directly",
        "non_alteration",
        "non_manipulation",
        "transport_through_a_third_country",
        "transport_through_a_non_party",
        "proof_related_to_transport",
        "not_be_altered",
        "not_be_transformed",
        "altered_in_a_third_country",
    )
    if any(term in normalized for term in direct_terms):
        return True
    return "customs_control" in normalized and (
        "transport" in normalized
        or "third_country" in normalized
        or "non_alteration" in normalized
    )


def _profile_insufficient_operations_signal(normalized: str) -> bool:
    return any(
        term in normalized
        for term in (
            "insufficient_operations",
            "minimal_operations",
            "insufficient_production",
            "insufficient_working",
            "insufficient_processing",
            "operations_are_insufficient",
            "only_insufficient",
        )
    )


def _looks_like_hs_range(value: str) -> bool:
    text = value.strip()
    if re.match(r"^\d{1,2}\.\d{1,2}\.\d{4}$", text):
        return False
    return bool(re.match(r"(?i)^(?:ex\s+)?(?:cn\s+|hs\s+)?(?:chapter\s+)?\d{1,4}(?:[\s.\-\u2013\u2014]|\b)", text))


def _clean_hs_range_cell(value: str) -> str:
    cleaned = value.strip()
    cleaned = re.sub(r"\s*\(\s*\d+\s*\)\s*$", "", cleaned)
    cleaned = re.sub(r"\s*\[\s*\d+\s*\]\s*$", "", cleaned)
    return cleaned.strip()


def _is_header_row(cells: list[str]) -> bool:
    first = cells[0].strip().lower()
    return first in {"", "(1)", "heading", "hs heading", "harmonized system", "harmonised system"}


def _rule_cells(cells: list[str]) -> list[str]:
    return [_cleaned for cell in cells if (_cleaned := _clean_text(cell)) and _cleaned not in {"-", "—"}]


def _is_section_description_row(code: str, rule: str) -> bool:
    if not re.match(r"(?i)^chapter\s+\d{1,2}$", code.strip()):
        return False
    return not _looks_like_rule_text(rule)


def _looks_like_rule_text(value: str) -> bool:
    normalized = re.sub(r"[^a-z0-9%]+", " ", value.lower()).strip()
    return any(marker in normalized for marker in _RULE_TEXT_MARKERS)


def _deduplicate_psr_records(
    records: list[dict[str, object]],
) -> list[dict[str, object]]:
    merged_by_range: dict[str, dict[str, object]] = {}
    ordered_keys: list[str] = []
    for record in records:
        key = _canonical_psr_range_key(str(record.get("hs_range", "")))
        if key not in merged_by_range:
            merged_by_range[key] = dict(record)
            ordered_keys.append(key)
            continue
        _merge_duplicate_psr_record(merged_by_range[key], record)
    return [merged_by_range[key] for key in ordered_keys]


def _merge_duplicate_psr_record(
    existing: dict[str, object],
    duplicate: dict[str, object],
) -> None:
    existing_rule = _clean_text(str(existing.get("rule_text", ""))) or ""
    duplicate_rule = _clean_text(str(duplicate.get("rule_text", ""))) or ""
    if duplicate_rule and duplicate_rule not in _split_rule_alternatives(existing_rule):
        existing["rule_text"] = f"{existing_rule} | {duplicate_rule}" if existing_rule else duplicate_rule

    if existing.get("description") is None and duplicate.get("description") is not None:
        existing["description"] = duplicate["description"]

    existing_citation = _clean_text(str(existing.get("source_citation", ""))) or ""
    duplicate_citation = _clean_text(str(duplicate.get("source_citation", ""))) or ""
    if duplicate_citation and duplicate_citation not in _split_citations(existing_citation):
        existing["source_citation"] = (
            f"{existing_citation}; {duplicate_citation}"
            if existing_citation
            else duplicate_citation
        )


def _split_rule_alternatives(value: str) -> set[str]:
    return {
        alternative.strip()
        for alternative in value.split(" | ")
        if alternative.strip()
    }


def _split_citations(value: str) -> set[str]:
    return {
        citation.strip()
        for citation in value.split("; ")
        if citation.strip()
    }


def _canonical_psr_range_key(value: str) -> str:
    text = " ".join(value.strip().lower().split())
    is_ex = bool(re.match(r"^ex\b", text))
    text = re.sub(r"^ex\b\.?\s*", "", text).strip()
    text = re.sub(r"^(?:cn|hs)\b\.?\s*", "", text).strip()
    chapter_match = re.match(r"^chapter\s+(\d{1,2})$", text)
    if chapter_match:
        prefix = "ex " if is_ex else ""
        return f"{prefix}chapter {chapter_match.group(1).zfill(2)}"

    endpoints = re.split(
        r"\s*(?:-|to|through|\u2013|\u2014)\s*",
        text,
        maxsplit=1,
    )
    start = _canonical_range_endpoint(endpoints[0])
    if len(endpoints) == 2:
        end = _canonical_range_endpoint(endpoints[1], peer=start)
        canonical = f"{start}-{end}" if start and end else start or end
    else:
        canonical = start
    return f"ex {canonical}" if is_ex and canonical else canonical


def _canonical_range_endpoint(endpoint: str, peer: str | None = None) -> str:
    digits = re.sub(r"\D", "", endpoint or "")
    if not digits:
        return ""
    if peer and len(digits) < len(peer):
        return f"{peer[: len(peer) - len(digits)]}{digits}"
    if len(digits) == 1:
        return digits.zfill(2)
    return digits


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
