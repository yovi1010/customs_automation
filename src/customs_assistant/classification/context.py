"""
Context retrieval for classification.
Loads relevant HS and CN notes based on likely chapters.
"""

import json
import logging
import re
from pathlib import Path

from customs_assistant.classification.attribute_schema import AttributeSchemaRegistry, normalize_chapter
from customs_assistant.core.config import get_classification_config, get_config
from customs_assistant.core.llm_providers import BaseLLMProvider, get_llm_provider
from customs_assistant.core.log_safety import log_safe_event

logger = logging.getLogger(__name__)


NO_CHAPTER_IDENTIFIED_MARKER = (
    "NO CHAPTER IDENTIFIED — no HS chapter could be determined from the description. "
    "Classify from first principles using the Section notes below, state which chapter "
    "you selected and why, and set confidence no higher than medium."
)


class ClassificationContextText(str):
    """Legal-context prompt text carrying chapter-selection diagnostics.

    The value behaves exactly like ``str`` (callers and tests that treat the
    context as plain text keep working) while exposing which chapters were
    requested, rendered, or omitted by the budget, and how chapters were chosen.

    Attributes:
        chapters: Ranked chapter numbers requested for the prompt.
        included_chapters: Chapters whose notes are present in the text.
        omitted_chapters: Chapters dropped because the budget was exhausted.
        chapter_source: ``"llm"``, ``"keywords"``, or ``"none"``.
    """

    chapters: list[str]
    included_chapters: list[str]
    omitted_chapters: list[str]
    chapter_source: str

    def __new__(
        cls,
        text: str,
        *,
        chapters: list[str] | None = None,
        included_chapters: list[str] | None = None,
        omitted_chapters: list[str] | None = None,
        chapter_source: str = "unknown",
    ) -> "ClassificationContextText":
        instance = super().__new__(cls, text)
        instance.chapters = list(chapters or [])
        instance.included_chapters = list(included_chapters or [])
        instance.omitted_chapters = list(omitted_chapters or [])
        instance.chapter_source = chapter_source
        return instance


def _longest_text(values: list[object]) -> str:
    """Return the longest non-empty string among candidate values."""

    texts = [str(value) for value in values if isinstance(value, str) and value.strip()]
    if not texts:
        return ""
    return max(texts, key=len)


def _shortest_text(values: list[object]) -> str:
    """Return the shortest non-empty string among candidate values."""

    texts = [str(value).strip() for value in values if isinstance(value, str) and value.strip()]
    if not texts:
        return ""
    return min(texts, key=len)


def _subheading_key(sub: dict) -> str:
    """Normalize a subheading code (``8401.10`` and ``840110`` are the same)."""

    return re.sub(r"[^0-9]", "", str(sub.get("code", "")))


def _dedupe_subheadings(subheadings: list[object]) -> list[dict]:
    """Drop repeated subheadings, preferring the description without list dashes."""

    merged: dict[str, dict] = {}
    order: list[str] = []
    for index, sub in enumerate(subheadings):
        if not isinstance(sub, dict):
            continue
        key = _subheading_key(sub) or f"__anon_{index}"
        description = str(sub.get("description", "") or "").strip()
        clean_description = description.lstrip("- ").strip()
        if key not in merged:
            merged[key] = {**sub, "description": clean_description}
            order.append(key)
            continue
        if len(clean_description) > len(merged[key].get("description", "")):
            merged[key]["description"] = clean_description
    return [merged[key] for key in order]


def _merge_headings(heading_groups: list[list[object]]) -> list[dict]:
    """Merge heading fragments by 4-digit code, preserving first-seen order."""

    merged: dict[str, dict] = {}
    order: list[str] = []
    for headings in heading_groups:
        for heading in headings:
            if not isinstance(heading, dict):
                continue
            code = str(heading.get("code", "")).strip()
            key = code or f"__anon_{len(order)}"
            if key not in merged:
                merged[key] = dict(heading)
                order.append(key)
                continue
            existing = merged[key]
            for field in ("description", "explanatory_notes"):
                existing[field] = _longest_text([existing.get(field), heading.get(field)])
            existing["subheadings"] = (existing.get("subheadings") or []) + (
                heading.get("subheadings") or []
            )
    for heading in merged.values():
        heading["subheadings"] = _dedupe_subheadings(heading.get("subheadings") or [])
    return [merged[key] for key in order]


def _merge_chapters(chapters: list[object]) -> tuple[list[dict], int]:
    """Merge chapter fragments that share a chapter number.

    Args:
        chapters: Raw chapter records, possibly split into several fragments
            that each carry only legal notes, explanatory notes, or headings.

    Returns:
        Tuple of merged chapters in first-seen order and the number of
        duplicate fragments that were folded away.
    """

    grouped: dict[str, list[dict]] = {}
    order: list[str] = []
    for chapter in chapters:
        if not isinstance(chapter, dict):
            continue
        number = str(chapter.get("number", "")).strip()
        if not number:
            continue
        key = number.zfill(2)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(chapter)

    merged: list[dict] = []
    duplicates = 0
    for key in order:
        fragments = grouped[key]
        duplicates += max(0, len(fragments) - 1)
        merged.append(
            {
                "number": key,
                "title": _shortest_text([fragment.get("title") for fragment in fragments]),
                "legal_notes": _longest_text([fragment.get("legal_notes") for fragment in fragments]),
                "explanatory_notes": _longest_text(
                    [fragment.get("explanatory_notes") for fragment in fragments]
                ),
                "headings": _merge_headings(
                    [
                        fragment.get("headings") or []
                        for fragment in fragments
                        if isinstance(fragment.get("headings"), list)
                    ]
                ),
            }
        )
    return merged, duplicates


def normalize_hs_hierarchy(records: object) -> list[dict]:
    """Merge split and duplicated HS hierarchy records into one record per section.

    The shipped ``customs_hierarchy.json`` stores each Section as several
    fragments: one record carries ``legal_notes`` with ``chapters=[]``, a
    sibling carries ``chapters`` with empty notes, and chapters themselves are
    repeated as fragments that hold only legal notes, only explanatory notes,
    or only headings. Retrieval that expects one complete record per section
    (``get_relevant_section_notes``, ``get_chapter_context``) would otherwise
    miss section notes entirely and emit every chapter two to four times.

    Args:
        records: Raw parsed JSON hierarchy.

    Returns:
        Normalized list with one record per ``roman_id`` and one chapter per
        number. Records without ``roman_id`` are passed through unchanged.
    """

    if not isinstance(records, list):
        return []

    grouped_sections: dict[str, list[dict]] = {}
    section_order: list[str] = []
    passthrough: list[dict] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        roman_id = str(record.get("roman_id", "")).strip()
        if not roman_id:
            passthrough.append(record)
            continue
        if roman_id not in grouped_sections:
            grouped_sections[roman_id] = []
            section_order.append(roman_id)
        grouped_sections[roman_id].append(record)

    normalized: list[dict] = []
    sections_merged = 0
    chapters_deduplicated = 0
    for roman_id in section_order:
        fragments = grouped_sections[roman_id]
        sections_merged += max(0, len(fragments) - 1)
        raw_chapters: list[object] = []
        for fragment in fragments:
            chapters = fragment.get("chapters")
            if isinstance(chapters, list):
                raw_chapters.extend(chapters)
        merged_chapters, duplicates = _merge_chapters(raw_chapters)
        chapters_deduplicated += duplicates
        normalized.append(
            {
                "roman_id": roman_id,
                "title": _shortest_text([fragment.get("title") for fragment in fragments]),
                "legal_notes": _longest_text([fragment.get("legal_notes") for fragment in fragments]),
                "explanatory_notes": _longest_text(
                    [fragment.get("explanatory_notes") for fragment in fragments]
                ),
                "chapters": merged_chapters,
            }
        )
    if sections_merged or chapters_deduplicated:
        logger.info(
            "Normalized HS hierarchy fragments",
            extra={
                "sections_merged": sections_merged,
                "chapters_deduplicated": chapters_deduplicated,
                "section_count": len(normalized),
            },
        )
    return normalized + passthrough


class ContextEngine:
    """
    Retrieves relevant legal and explanatory notes for classification.
    Uses hierarchical retrieval - only loads notes for relevant chapters.
    """

    def __init__(
        self,
        data_path: str | None = None,
        llm_provider: BaseLLMProvider | None = None,
    ) -> None:
        """Initialize context data and the optional shared LLM provider.

        Args:
            data_path: Optional classification data directory.
            llm_provider: Provider shared with the parent classifier.
        """
        self._llm_provider = llm_provider
        if data_path:
            self.data_path = Path(data_path)
        else:
            # Default: look in package data or parent directories
            self.data_path = self._find_data_path()

        self.hs_data: dict = {}
        self.cn_data: dict = {}
        self.attribute_schema_registry = AttributeSchemaRegistry()
        self._load_data()

    def _find_data_path(self) -> Path:
        """Find the data directory."""
        # Try several locations
        candidates = [
            Path(__file__).parent.parent / "data",
            Path(__file__).parent.parent.parent.parent / "data",
            Path("data"),
            Path("harmonized-customs/Classifier_v2_OPUS_4_5"),
        ]
        for p in candidates:
            if p.exists():
                return p
        return Path("data")  # Default

    def _load_data(self):
        """Load HS and CN notes from JSON files."""
        # Load HS explanatory notes
        hs_path = self.data_path / "hs_notes" / "customs_hierarchy.json"
        if not hs_path.exists():
            # Try alternate location
            hs_path = self.data_path / "HS_expl_notes" / "parser" / "customs_hierarchy.json"

        if hs_path.exists():
            with open(hs_path, encoding="utf-8") as f:
                raw_hs_data = json.load(f)
            self.hs_data = normalize_hs_hierarchy(raw_hs_data)
            logger.info(f"Loaded HS notes from {hs_path}")
        else:
            logger.warning(f"HS notes not found at {hs_path}")

        # Load CN explanatory notes
        cn_path = self.data_path / "cn_notes" / "cn_notes_parsed.json"
        if not cn_path.exists():
            cn_path = self.data_path / "CN_expl_notes" / "cn_notes_parsed.json"

        if cn_path.exists():
            with open(cn_path, encoding="utf-8") as f:
                self.cn_data = json.load(f)
            logger.info(f"Loaded CN notes from {cn_path}")
        else:
            logger.warning(f"CN notes not found at {cn_path}")

    def get_section_notes(self) -> str:
        """Get all section-level legal notes (always relevant)."""
        if not self.hs_data:
            return ""

        notes = []
        for section in self.hs_data:
            if isinstance(section, dict) and "roman_id" in section:
                roman_id = section.get("roman_id", "")
                title = section.get("title", "")
                legal = section.get("legal_notes", "")
                if legal:
                    notes.append(f"Section {roman_id} ({title}):\n{legal}")

        return "\n\n".join(notes)

    def _get_section_notes_with_truncation_check(self, max_length: int = 8000) -> tuple[str, list[str]]:
        """
        Get section notes with truncation handling.

        Args:
            max_length: Maximum character limit for section notes

        Returns:
            Tuple of (formatted notes string, list of truncation warnings)
        """
        if not self.hs_data:
            return "", []

        notes = []
        truncation_warnings = []
        total_length = 0

        for section in self.hs_data:
            if not isinstance(section, dict) or "roman_id" not in section:
                continue

            roman_id = section.get("roman_id", "")
            title = section.get("title", "")
            legal = section.get("legal_notes", "")

            if not legal:
                continue

            section_text = f"Section {roman_id} ({title}):\n{legal}"

            # Check if adding this section would exceed the limit
            potential_total = total_length + len(section_text) + 2  # +2 for \n\n separator

            if potential_total > max_length:
                # Truncate this section's notes
                remaining_chars = max_length - total_length
                if remaining_chars > 50:  # Only include if we have meaningful content
                    truncated_text = section_text[:remaining_chars]
                    notes.append(truncated_text)
                    truncation_warnings.append(roman_id)
                    logger.warning(
                        f"Section {roman_id} legal notes truncated due to {max_length} char limit. "
                        f"Original length: {len(section_text)} chars"
                    )
                break  # Stop adding more sections
            else:
                notes.append(section_text)
                total_length += len(section_text) + 2

        result = "\n\n".join(notes)
        return result, truncation_warnings

    def get_relevant_section_notes(
        self,
        chapter_numbers: list[str],
        max_length: int | None = None,
    ) -> tuple[str, list[str]]:
        """Get section notes only for sections containing requested chapters.

        Args:
            chapter_numbers: Candidate HS chapter numbers.
            max_length: Optional maximum character limit for selected section notes.

        Returns:
            Tuple of formatted section notes and section IDs truncated by the limit.

        Raises:
            None.
        """

        if not self.hs_data:
            return "", []

        target_chapters: set[str] = set()
        for chapter in chapter_numbers:
            try:
                target_chapters.add(normalize_chapter(str(chapter)))
            except ValueError:
                continue
        if not target_chapters:
            return "", []

        notes: list[str] = []
        included_sections: list[str] = []
        truncation_warnings: list[str] = []
        total_length = 0
        max_chars = max_length if max_length is not None else get_config().classification_relevant_section_notes_max_chars

        for section in self.hs_data:
            if not isinstance(section, dict) or "roman_id" not in section:
                continue
            section_chapters = {
                str(chapter.get("number", "")).zfill(2)
                for chapter in section.get("chapters", [])
                if isinstance(chapter, dict)
            }
            if not (section_chapters & target_chapters):
                continue

            roman_id = section.get("roman_id", "")
            title = section.get("title", "")
            legal = section.get("legal_notes", "")
            if not legal:
                continue

            section_text = f"Section {roman_id} ({title}):\n{legal}"
            potential_total = total_length + len(section_text) + 2
            if potential_total > max_chars:
                remaining_chars = max_chars - total_length
                if remaining_chars > 50:
                    notes.append(section_text[:remaining_chars])
                    truncation_warnings.append(str(roman_id))
                    included_sections.append(str(roman_id))
                    logger.warning(
                        "Relevant section %s legal notes truncated due to %s char limit. Original length: %s chars",
                        roman_id,
                        max_chars,
                        len(section_text),
                    )
                break

            notes.append(section_text)
            included_sections.append(str(roman_id))
            total_length += len(section_text) + 2

        logger.info(
            "Selected relevant classification section notes",
            extra={
                "included_sections": included_sections,
                "requested_chapters": sorted(target_chapters),
                "truncated_sections": truncation_warnings,
                "fallback_mode": "relevant_sections",
            },
        )
        return "\n\n".join(notes), truncation_warnings

    def _chapter_lookup(self) -> dict[str, dict]:
        """Index chapters by zero-padded number (first occurrence wins)."""

        lookup: dict[str, dict] = {}
        for item in self.hs_data:
            if not isinstance(item, dict):
                continue
            if "chapters" in item:
                chapters_to_check = item.get("chapters", [])
            elif "number" in item:
                chapters_to_check = [item]
            else:
                continue
            for chapter in chapters_to_check:
                if not isinstance(chapter, dict):
                    continue
                chapter_num = str(chapter.get("number", "")).zfill(2)
                lookup.setdefault(chapter_num, chapter)
        return lookup

    @staticmethod
    def _cut_at_sentence(text: str, max_chars: int) -> str:
        """Cut text at the last sentence boundary before ``max_chars``."""

        if len(text) <= max_chars:
            return text
        marker = " […]"
        limit = max(0, max_chars - len(marker))
        window = text[:limit]
        boundary = max(window.rfind(". "), window.rfind(".\n"), window.rfind("; "))
        if boundary < limit // 2:
            boundary = limit
        else:
            boundary += 1
        return window[:boundary].rstrip() + marker

    def _render_chapter(
        self,
        chapter_num: str,
        chapter: dict,
        heading_note_max_chars: int,
        include_subheadings: bool = True,
    ) -> str:
        """Render one chapter's legal notes, explanatory notes and headings."""

        part = [f"## Chapter {chapter_num}: {chapter.get('title', '')}"]
        if chapter.get("legal_notes"):
            part.append(f"\n### Legal Notes\n{chapter['legal_notes']}")
        if chapter.get("explanatory_notes"):
            part.append(f"\n### Explanatory Notes\n{chapter['explanatory_notes']}")
        headings = chapter.get("headings", [])
        if headings:
            part.append("\n### Headings")
            for heading in headings:
                if not isinstance(heading, dict):
                    continue
                code = heading.get("code", "")
                desc = heading.get("description", "")
                expl = heading.get("explanatory_notes", "")
                part.append(f"\n**{code}** - {desc}")
                if expl and heading_note_max_chars > 0:
                    part.append(self._cut_at_sentence(str(expl), heading_note_max_chars))
                if not include_subheadings:
                    continue
                for sub in heading.get("subheadings", []):
                    if isinstance(sub, dict):
                        part.append(f"  - {sub.get('code', '')}: {sub.get('description', '')}")
        return "\n".join(part)

    def get_chapter_context_with_report(
        self,
        chapter_numbers: list[str],
        max_length: int | None = None,
        heading_note_max_chars: int | None = None,
    ) -> tuple[str, list[str], list[str]]:
        """Render HS notes for chapters in the requested (ranked) order under a budget.

        Chapters are emitted in the order given, so the caller's top-ranked
        chapter is never starved by a later, larger one. When the budget cannot
        hold a chapter, the first chapter is truncated with a visible marker and
        subsequent chapters are omitted with an explicit in-prompt marker.

        Args:
            chapter_numbers: Chapter codes ranked most to least likely.
            max_length: Total character budget; ``None`` means unlimited.
            heading_note_max_chars: Per-heading explanatory-note cut.

        Returns:
            Tuple of rendered context, chapter numbers that were included, and
            chapter numbers omitted because the budget was exhausted.
        """

        if not self.hs_data:
            return "", [], []

        if heading_note_max_chars is None:
            heading_note_max_chars = get_config().classification_heading_note_max_chars

        lookup = self._chapter_lookup()
        requested: list[str] = []
        for chapter in chapter_numbers:
            try:
                normalized = normalize_chapter(str(chapter))
            except ValueError:
                normalized = str(chapter).zfill(2)
            if normalized not in requested:
                requested.append(normalized)

        separator = "\n\n---\n\n"
        available = [(num, lookup[num]) for num in requested if num in lookup]
        if not available:
            return "", [], []

        # Graceful degradation: shrink per-heading explanatory notes before
        # dropping whole chapters, so every ranked chapter keeps its legal notes
        # and heading list. Levels are tried in order until the total fits.
        levels: list[tuple[int, bool]] = [(heading_note_max_chars, True)]
        for level in (600, 300, 0):
            if level < heading_note_max_chars:
                levels.append((level, True))
        levels.append((0, False))  # legal notes + 4-digit headings only
        def _abbreviation_notice(level: int, include_subs: bool) -> str:
            if (level, include_subs) == levels[0]:
                return ""
            if not include_subs:
                detail = "; legal notes and 4-digit heading titles only"
            elif level:
                detail = f" to {level} chars"
            else:
                detail = "; heading and subheading titles only"
            return "[HEADING EXPLANATORY NOTES ABBREVIATED" + detail + " to fit the legal-context budget]"

        notice = ""
        rendered_by_chapter: dict[str, str] = {}
        for level, include_subs in levels:
            rendered_by_chapter = {
                num: self._render_chapter(num, chapter, level, include_subheadings=include_subs)
                for num, chapter in available
            }
            notice = _abbreviation_notice(level, include_subs)
            blocks = ([notice] if notice else []) + list(rendered_by_chapter.values())
            total = sum(len(text) for text in blocks) + len(separator) * (len(blocks) - 1)
            if max_length is None or total <= max_length:
                break

        parts: list[str] = []
        included: list[str] = []
        omitted: list[str] = []
        used = 0
        if notice:
            parts.append(notice)
            used += len(notice)
            logger.info(
                "Chapter heading explanatory notes abbreviated",
                extra={"heading_note_chars": level, "chapters": requested},
            )

        for chapter_num, _chapter in available:
            rendered = rendered_by_chapter[chapter_num]
            cost = len(rendered) + (len(separator) if parts else 0)
            if max_length is None or used + cost <= max_length:
                parts.append(rendered)
                included.append(chapter_num)
                used += cost
                continue
            if not included:
                remaining = max(0, max_length - used - (len(separator) if parts else 0))
                marker = f"\n\n[CHAPTER {chapter_num} NOTES TRUNCATED at {remaining} chars — budget exhausted]"
                cut = self._cut_at_sentence(rendered, max(0, remaining - len(marker)))
                parts.append(cut + marker)
                included.append(chapter_num)
                used += len(cut) + len(marker) + (len(separator) if len(parts) > 1 else 0)
                logger.warning(
                    "Chapter %s legal context truncated due to %s char limit. Original length: %s chars",
                    chapter_num,
                    max_length,
                    len(rendered),
                )
                continue
            omitted.append(chapter_num)

        if omitted:
            parts.append(
                "[CHAPTER NOTES OMITTED: "
                + ", ".join(omitted)
                + " — budget exhausted; verify these chapters' legal notes manually]"
            )
            logger.warning(
                "Chapter legal context omitted chapters %s due to %s char limit",
                omitted,
                max_length,
            )
        return separator.join(parts), included, omitted

    def get_chapter_context(self, chapter_numbers: list[str], max_length: int | None = None) -> str:
        """Render HS notes for chapters in ranked order (see ``get_chapter_context_with_report``).

        Args:
            chapter_numbers: Chapter codes ranked most to least likely.
            max_length: Total character budget; ``None`` means unlimited.

        Returns:
            Formatted context string with legal and explanatory notes.
        """

        context, _, _ = self.get_chapter_context_with_report(chapter_numbers, max_length=max_length)
        return context

    def get_cn_context(self, hs_code_prefix: str) -> str:
        """
        Get CN explanatory notes for a specific HS code prefix.

        Args:
            hs_code_prefix: 4 or 6 digit HS code prefix

        Returns:
            CN notes for codes matching that prefix
        """
        if not self.cn_data:
            return ""

        notes = []
        prefix = hs_code_prefix.replace(".", "")

        # CN data might be keyed by code or in a list
        if isinstance(self.cn_data, dict):
            for code, note_text in self.cn_data.items():
                if code.startswith(prefix):
                    notes.extend(self._render_cn_note(code, note_text))
        elif isinstance(self.cn_data, list):
            for item in self.cn_data:
                if isinstance(item, dict):
                    code = item.get("code", "")
                    if code.startswith(prefix):
                        notes.append(f"**{code}**: {item.get('text', item.get('notes', ''))}")

        return "\n".join(notes)

    @staticmethod
    def _render_cn_note(code: str, note_text: object) -> list[str]:
        """Render one CN note entry as prompt lines (no Python reprs)."""

        if isinstance(note_text, str):
            return [f"**{code}**: {note_text}"]
        if isinstance(note_text, list):
            lines: list[str] = []
            for entry in note_text:
                if isinstance(entry, dict):
                    codes = str(entry.get("codes") or entry.get("code") or code).strip()
                    note = str(entry.get("note") or entry.get("text") or "").strip()
                    if note:
                        lines.append(f"**{codes}**: {note}")
                elif isinstance(entry, str) and entry.strip():
                    lines.append(f"**{code}**: {entry.strip()}")
            return lines
        if isinstance(note_text, dict):
            note = str(note_text.get("note") or note_text.get("text") or "").strip()
            return [f"**{code}**: {note}"] if note else []
        return [f"**{code}**: {note_text}"]

    def get_cn_notes_for_headings(
        self,
        headings: list[str],
        max_chars: int | None = None,
        max_headings: int = 3,
    ) -> str:
        """Render heading-level CN explanatory notes for candidate headings under a cap.

        Args:
            headings: Candidate 4-digit headings (longer codes are cut to 4 digits),
                ranked most to least likely.
            max_chars: Total character budget; defaults to
                ``classification_cn_notes_max_chars``.
            max_headings: Maximum headings rendered.

        Returns:
            A ``# CN Explanatory Notes (candidate headings)`` block or ``""`` when
            no notes exist for any heading.
        """

        if max_chars is None:
            max_chars = get_config().classification_cn_notes_max_chars

        seen: list[str] = []
        for heading in headings:
            digits = re.sub(r"[^0-9]", "", str(heading))[:4]
            if len(digits) == 4 and digits not in seen:
                seen.append(digits)
        seen = seen[:max_headings]

        blocks: list[str] = []
        used = 0
        omitted: list[str] = []
        for heading in seen:
            block = self.get_cn_refinement_context(heading)
            if not block:
                continue
            if used + len(block) > max_chars:
                remaining = max_chars - used
                if not blocks and remaining > 200:
                    blocks.append(self._cut_at_sentence(block, remaining))
                    used += remaining
                else:
                    omitted.append(heading)
                continue
            blocks.append(block)
            used += len(block)

        if not blocks:
            return ""
        if omitted:
            blocks.append(f"[CN NOTES OMITTED for headings {', '.join(omitted)} — budget exhausted]")
        return "# CN Explanatory Notes (candidate headings)\n" + "\n\n".join(blocks)

    async def identify_chapters_via_llm(
        self, description: str, material: str | None = None, intended_use: str | None = None
    ) -> list[str] | None:
        """
        Use LLM to identify the most likely HS chapters for a product.

        Args:
            description: Product description
            material: Material of the product
            intended_use: Intended use of the product

        Returns:
            List of 2-digit chapter codes, or None if the call fails.
        """
        config = get_classification_config()
        provider = self._llm_provider or get_llm_provider(config)

        prompt = f"""You are a customs classification expert. Given this product description,
return ONLY a JSON object with the 3-5 most likely HS chapters (2-digit codes).
Do not explain. Example: {{"chapters": ["39", "73", "84"]}}

Product: {description}
Material: {material or "Not specified"}
Use: {intended_use or "Not specified"}"""

        try:
            # JSON object mode requires an object root; retain legacy array
            # compatibility below for older providers and cached adapters.
            result = await provider.generate_json(
                prompt=prompt,
                system='You are a customs classification expert. Return only a JSON object with a "chapters" array of 2-digit HS chapters.',
                temperature=0.0,
                max_tokens=128,
            )

            if isinstance(result, dict):
                result = result.get("chapters")
            if isinstance(result, list):
                chapters = []
                for candidate in result:
                    try:
                        chapter = normalize_chapter(str(candidate))
                    except ValueError:
                        continue
                    if chapter not in chapters:
                        chapters.append(chapter)
                return chapters[:5] if chapters else None

            return None
        except Exception as e:
            log_safe_event(logger, logging.ERROR, "classification.chapter_llm_failed", error=e)
            return None

    def identify_likely_chapters(self, description: str) -> list[str]:
        """
        Quick heuristic to identify likely chapters from item description.
        Uses keyword matching - no LLM call needed.

        Args:
            description: Item description

        Returns:
            List of 2-digit chapter codes
        """
        description_lower = description.lower()

        # Keyword to chapter mapping (most common cases)
        chapter_keywords = {
            "01": ["live animal", "horse", "cattle", "pig", "sheep", "goat", "poultry"],
            "02": ["meat", "beef", "pork", "lamb", "chicken", "frozen", "fresh meat", "offal"],
            "03": ["fish", "seafood", "crustacean", "shrimp", "salmon", "tuna", "lobster"],
            "04": ["dairy", "milk", "cheese", "butter", "egg", "honey", "yogurt"],
            "05": ["animal product", "hair", "bone", "horn", "ivory", "feather"],
            "06": ["plant", "flower", "bulb", "tree", "shrub", "cutting"],
            "07": ["vegetable", "potato", "tomato", "onion", "carrot", "frozen vegetable"],
            "08": ["fruit", "nut", "citrus", "apple", "banana", "grape", "melon"],
            "09": ["coffee", "tea", "spice", "pepper", "cinnamon", "ginger"],
            "10": ["cereal", "wheat", "rice", "barley", "oat", "maize", "corn"],
            "11": ["flour", "starch", "malt", "gluten"],
            "12": ["seed", "oil seed", "soybean", "sunflower seed"],
            "13": ["lac", "gum", "resin", "vegetable sap", "pectin"],
            "14": ["plaiting material", "bamboo", "rattan", "reed", "rush", "straw"],
            "15": ["fat", "oil", "olive oil", "palm oil", "margarine"],
            "16": ["prepared meat", "sausage", "ham", "prepared fish"],
            "17": ["sugar", "confectionery", "candy", "chocolate"],
            "18": ["cocoa", "chocolate"],
            "19": ["pastry", "bread", "biscuit", "pasta", "cereal preparation"],
            "20": ["preserved vegetable", "preserved fruit", "jam", "juice"],
            "21": ["sauce", "soup", "food preparation", "yeast"],
            "22": ["beverage", "wine", "beer", "spirit", "water", "alcohol"],
            "23": ["residue", "food waste", "animal feed", "bran", "oil cake"],
            "24": ["tobacco", "cigar", "cigarette", "smoking"],
            "25": ["salt", "sulphur", "earth", "stone", "plaster", "lime", "cement", "sand", "gravel"],
            "26": ["ore", "slag", "ash"],
            "27": ["petroleum", "oil", "fuel", "coal", "gas"],
            "28": ["chemical", "inorganic"],
            "29": ["organic chemical"],
            "30": ["pharmaceutical", "medicine", "drug", "vaccine"],
            "31": ["fertilizer", "fertiliser", "nitrogen", "phosphate", "potash"],
            "32": ["tanning", "dye", "pigment", "paint", "varnish", "ink", "putty"],
            "33": ["essential oil", "perfume", "cosmetic", "toiletry", "fragrance", "shampoo", "soap"],
            "34": ["soap", "wax", "candle", "polish", "detergent", "lubricant"],
            "35": ["glue", "adhesive", "enzyme", "albuminoid", "casein", "gelatin"],
            "36": ["explosive", "match", "pyrotechnic", "firework"],
            "37": ["photographic", "film", "photographic plate"],
            "38": ["chemical product"],
            "39": ["plastic", "polymer", "resin"],
            "40": ["rubber", "tire"],
            "41": ["leather", "hide", "skin"],
            "42": ["bag", "luggage", "handbag", "wallet", "leather article"],
            "43": ["furskin", "fur", "artificial fur"],
            "44": ["wood", "timber", "plywood", "furniture wood"],
            "45": ["cork", "natural cork"],
            "46": ["basketware", "wickerwork", "plait"],
            "47": ["wood pulp", "cellulose", "recovered paper"],
            "48": ["paper", "cardboard", "paperboard"],
            "49": ["book", "newspaper", "printed"],
            "50": ["silk"],
            "51": ["wool", "animal hair"],
            "52": ["cotton"],
            "53": ["textile fiber", "flax", "hemp", "jute"],
            "54": ["synthetic fiber", "polyester", "nylon"],
            "55": ["staple fiber"],
            "56": ["wadding", "felt", "nonwoven", "twine", "cordage", "rope", "net"],
            "57": ["carpet", "rug", "floor covering"],
            "58": ["tapestry", "lace", "embroidery", "ribbon"],
            "59": ["coated fabric", "impregnated textile", "textile hose", "conveyor belt"],
            "60": ["knitted fabric", "crocheted fabric"],
            "61": ["knitted", "crocheted", "clothing", "apparel", "t-shirt", "sweater"],
            "62": ["woven", "clothing", "suit", "jacket", "trouser", "shirt", "dress"],
            "63": ["textile article", "bedding", "curtain", "towel"],
            "64": ["footwear", "shoe", "boot", "sandal"],
            "65": ["headgear", "hat", "cap"],
            "66": ["umbrella", "parasol", "walking stick"],
            "67": ["feather", "artificial flower", "human hair article"],
            "68": ["stone article", "asbestos", "mica", "concrete article", "marble", "granite"],
            "69": ["ceramic", "porcelain", "tile"],
            "70": ["glass", "glassware"],
            "71": ["jewelry", "gold", "silver", "precious", "gem", "diamond"],
            "72": ["iron", "steel"],
            "73": ["iron article", "steel article", "screw", "bolt", "pipe"],
            "74": ["copper"],
            "75": ["nickel"],
            "76": ["aluminum", "aluminium"],
            "78": ["lead"],
            "79": ["zinc"],
            "80": ["tin"],
            "81": ["tungsten", "molybdenum", "tantalum", "magnesium", "cobalt", "bismuth", "titanium", "zirconium"],
            "82": ["tool", "knife", "blade", "hand tool"],
            "83": ["metal fitting", "lock", "key"],
            "84": ["machinery", "machine", "pump", "engine", "computer", "printer"],
            "85": ["electrical", "electronic", "phone", "television", "cable", "battery"],
            "86": ["railway", "locomotive", "train"],
            "87": ["vehicle", "car", "truck", "motorcycle", "bicycle", "auto"],
            "88": ["aircraft", "airplane", "helicopter", "drone"],
            "89": ["ship", "boat", "vessel"],
            "90": ["optical", "camera", "medical instrument", "measuring"],
            "91": ["clock", "watch"],
            "92": ["musical instrument"],
            "94": ["furniture", "mattress", "lamp", "lighting", "chair", "table"],
            "95": ["toy", "game", "sport", "exercise equipment"],
            "96": ["miscellaneous", "pen", "brush", "button"],
            "97": ["art", "painting", "sculpture", "antique", "collectable", "collection piece"],
        }

        matched_chapters = []
        for chapter, keywords in chapter_keywords.items():
            for keyword in keywords:
                # Whole-word matching: "ink" must not match "verzinkt", "art" must
                # not match "parts", "pen" must not match "Pumpen".
                if re.search(
                    rf"(?<![a-z0-9]){re.escape(keyword)}(?:e?s)?(?![a-z0-9])",
                    description_lower,
                ):
                    if chapter not in matched_chapters:
                        matched_chapters.append(chapter)
                    break

        # No default catch-all: an empty result lets the caller fall back to
        # broad Section notes and mark chapter identification as not checked.
        return matched_chapters[:5]  # Limit to 5 chapters max

    async def get_classification_context(
        self, description: str, material: str | None = None, intended_use: str | None = None
    ) -> str:
        """
        Get complete context for classification.
        Combines section notes + relevant chapter HS notes + CN notes.

        Args:
            description: Item description
            material: Material of the product
            intended_use: Intended use of the product

        Returns:
            Complete context string for LLM classification
        """
        # 1. Try LLM-based identification first
        chapters = await self.identify_chapters_via_llm(description, material, intended_use)
        chapter_source = "llm"

        # 2. Fallback to keyword-based identification if LLM fails
        if chapters is None:
            chapters = self.identify_likely_chapters(description)
            chapter_source = "keywords" if chapters else "none"
            logger.info(f"LLM chapter identification failed, fell back to keywords. Chapters: {chapters}")
        elif not chapters:
            chapter_source = "none"
            logger.info("LLM chapter identification returned no chapters")
        else:
            logger.info(f"LLM identified likely chapters: {chapters}")

        config = get_config()

        # Build context
        parts = []

        # Section-level notes for the candidate chapters first. Broad all-section
        # fallback is reserved for cases where no chapter could be identified.
        section_notes_text, truncation_warnings = self.get_relevant_section_notes(
            chapters,
            max_length=config.classification_relevant_section_notes_max_chars,
        )
        if not chapters:
            parts.append(NO_CHAPTER_IDENTIFIED_MARKER)
            section_notes_text, truncation_warnings = self._get_section_notes_with_truncation_check(
                max_length=config.classification_relevant_section_notes_max_chars,
            )
            logger.info(
                "Selected broad classification section notes fallback",
                extra={"fallback_mode": "broad_sections"},
            )
        if section_notes_text:
            parts.append("# Section Legal Notes (Exclusions)\n" + section_notes_text)

        # Append truncation warning if any sections were truncated
        if truncation_warnings:
            warning_msg = (
                "\n\n⚠️ LEGAL NOTES TRUNCATED — not all section notes could be included. Verify exclusions manually."
            )
            if parts:
                parts[-1] += warning_msg
            else:
                parts.append(warning_msg)

        # Chapter-specific HS notes in ranked order under the chapter budget.
        chapter_context, included_chapters, omitted_chapters = self.get_chapter_context_with_report(
            chapters,
            max_length=config.classification_chapter_context_max_chars,
        )
        if chapter_context:
            parts.append("# HS Explanatory Notes\n" + chapter_context)

        attribute_schema_context = self.attribute_schema_registry.format_schema_context(chapters)
        if attribute_schema_context:
            parts.append(attribute_schema_context)

        # Heading-level CN notes are appended by the classifier for candidate
        # headings it already knows (document-supplied codes); see
        # ``get_cn_refinement_context``.

        context = "\n\n---\n\n".join(parts)
        if len(context) > config.classification_legal_context_max_chars:
            logger.warning(
                "Classification legal context truncated due to %s char limit. Original length: %s chars",
                config.classification_legal_context_max_chars,
                len(context),
            )
            context = (
                context[: config.classification_legal_context_max_chars]
                + "\n\nWARNING: CLASSIFICATION LEGAL CONTEXT TRUNCATED."
            )
        return ClassificationContextText(
            context,
            chapters=list(chapters),
            included_chapters=included_chapters,
            omitted_chapters=omitted_chapters,
            chapter_source=chapter_source,
        )

    def get_cn_refinement_context(self, hs_code_6: str) -> str:
        """
        Get CN notes for refining 6-digit to 8-digit code.

        Args:
            hs_code_6: 6-digit HS code

        Returns:
            CN notes context for 6→8 digit refinement
        """
        cn_context = self.get_cn_context(hs_code_6[:4])  # Get all for the heading
        if cn_context:
            return f"# CN Explanatory Notes for {hs_code_6[:4]}\n{cn_context}"
        return ""
