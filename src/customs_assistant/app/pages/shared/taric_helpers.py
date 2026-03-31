"""
TARIC code helpers - hierarchy lookup and URL generation.
"""

import json
import logging
from dash import html, dcc
import dash_bootstrap_components as dbc

from customs_assistant.classification.context import ContextEngine
from customs_assistant.valuation.duty_service import TARIC_CACHE_DIR

logger = logging.getLogger(__name__)

# Singleton context engine for hierarchy lookup
_context_engine = None


def get_context_engine():
    """Get or create the context engine singleton."""
    global _context_engine
    if _context_engine is None:
        _context_engine = ContextEngine()
    return _context_engine


def get_taric_url(taric_code: str, lang: str = "en") -> str:
    """
    Generate EU TARIC database URL for a given code.
    
    Args:
        taric_code: 10-digit TARIC code (may contain dots)
        lang: Language code ('en' or 'bg')
    
    Returns:
        URL to EU TARIC measures page
    """
    # Remove any dots or spaces from the code
    code_clean = taric_code.replace(".", "").replace(" ", "")
    
    # Map language codes to TARIC lang parameter
    lang_map = {"en": "en", "bg": "bg"}
    taric_lang = lang_map.get(lang, "en")
    
    return f"https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp?Taric={code_clean}&Lang={taric_lang}"


def _find_description_recursive(data: dict, target_code: str) -> str:
    """Recursively find description for a code in the TARIC cache tree."""
    if not isinstance(data, dict):
        return ""

    name = str(data.get("name", "")).replace(" ", "").split("_")[0]
    # Pad target_code with zeros to 10 digits for comparison with TARIC 10-digit format
    padded_target = target_code + "0" * (10 - len(target_code))
    
    if name == padded_target:
        desc = data.get("description", "")
        if desc:
            return desc

    # Check children
    children = data.get("children", [])
    if isinstance(children, list):
        for child in children:
            child_name = str(child.get("name", "")).replace(" ", "").split("_")[0]
            # Optimization: only recurse if target_code is a prefix or child_name is a prefix
            if target_code.startswith(child_name[:len(target_code)]) or child_name.startswith(target_code):
                 result = _find_description_recursive(child, target_code)
                 if result:
                     return result

    return ""


def get_taric_hierarchy(taric_code: str, lang: str = "en") -> list[dict]:
    """
    Get the classification hierarchy for a TARIC code.
    
    Returns list of dicts with 'level', 'code', 'description' for:
    - Chapter (2 digits)
    - Heading (4 digits)
    - Subheading (6 digits)
    - CN code (8 digits)
    - TARIC code (10 digits)
    
    Args:
        taric_code: 10-digit TARIC code (may contain dots)
        lang: Language code ('en' or 'bg')
    
    Returns:
        List of hierarchy levels with code and description
    """
    code_clean = taric_code.replace(".", "").replace(" ", "")
    
    # Ensure we have at least 10 digits
    code_clean = code_clean.ljust(10, "0")
    
    hierarchy = []
    engine = get_context_engine()
    
    # Extract code levels
    chapter_code = code_clean[:2]
    heading_code = code_clean[:4]
    subheading_code = code_clean[:6]
    cn_code = code_clean[:8]
    full_code = code_clean[:10]
    
    # Look up descriptions from HS data
    chapter_desc = ""
    heading_desc = ""
    subheading_desc = ""
    
    # Try localized cache first
    cache_path = TARIC_CACHE_DIR / f"{chapter_code}_{lang}.json"
    localized_data = None

    if cache_path.exists():
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                localized_data = json.load(f)

            # Look up descriptions from localized_data
            if localized_data:
                # Assuming root is the chapter
                if localized_data.get("name") == chapter_code:
                    chapter_desc = localized_data.get("description", "")

                # If root wasn't chapter (e.g. list), traverse
                if not chapter_desc:
                    chapter_desc = _find_description_recursive(localized_data, chapter_code)

                heading_desc = _find_description_recursive(localized_data, heading_code)
                subheading_desc = _find_description_recursive(localized_data, subheading_code)

        except Exception as e:
            logger.error(f"Error reading localized TARIC cache: {e}")
            localized_data = None

    # Fallback to English HS data if descriptions missing
    if (not chapter_desc or not heading_desc or not subheading_desc) and engine.hs_data:
        # Collect all chapters from sections and root level
        all_chapters = []
        for item in engine.hs_data:
            if not isinstance(item, dict):
                continue
            if "chapters" in item:
                all_chapters.extend(item.get("chapters", []))
            elif "number" in item:
                all_chapters.append(item)

        for chapter in all_chapters:
            if not isinstance(chapter, dict):
                continue
            
            ch_num = str(chapter.get("number", "")).zfill(2)
            if ch_num == chapter_code:
                if not chapter_desc:
                    chapter_desc = chapter.get("title", "")
                
                # Look for heading
                for heading in chapter.get("headings", []):
                    if not isinstance(heading, dict):
                        continue
                    
                    h_code = str(heading.get("code", "")).replace(".", "")
                    if h_code.startswith(heading_code):
                        if not heading_desc:
                            heading_desc = heading.get("description", "")
                        
                        # Look for subheading
                        for sub in heading.get("subheadings", []):
                            if not isinstance(sub, dict):
                                continue
                            
                            s_code = str(sub.get("code", "")).replace(".", "")
                            if s_code.startswith(subheading_code):
                                if not subheading_desc:
                                    subheading_desc = sub.get("description", "")
                                # Don't break here, keep searching other subheadings if needed
                                # (though usually only one matches)
                # Keep searching other chapters for this chapter_code in case one has headings and another has decs
    

    if not chapter_desc:
        logger.warning(f"Missing description for chapter {chapter_code}")
    if not heading_desc:
        logger.warning(f"Missing description for heading {heading_code}")
    if not subheading_desc:
        logger.warning(f"Missing description for subheading {subheading_code}")

    # Build hierarchy list
    hierarchy.append({
        "level": "Chapter",
        "code": chapter_code,
        "code_formatted": chapter_code,
        "description": chapter_desc or f"(description unavailable for {chapter_code})",
    })
    
    hierarchy.append({
        "level": "Heading",
        "code": heading_code,
        "code_formatted": f"{heading_code[:2]}.{heading_code[2:]}",
        "description": heading_desc or f"(description unavailable for {heading_code})",
    })
    
    hierarchy.append({
        "level": "Subheading",
        "code": subheading_code,
        "code_formatted": f"{subheading_code[:4]}.{subheading_code[4:]}",
        "description": subheading_desc or f"(description unavailable for {subheading_code})",
    })
    
    cn_label = "КН Code" if lang == "bg" else "CN Code"

    # Only add CN if different from subheading
    if cn_code[6:8] != "00":
        hierarchy.append({
            "level": cn_label,
            "code": cn_code,
            "code_formatted": f"{cn_code[:4]}.{cn_code[4:6]}.{cn_code[6:8]}",
            "description": f"CN {cn_code}",
        })
    
    # Only add TARIC if different from CN
    if full_code[8:10] != "00":
        hierarchy.append({
            "level": "TARIC",
            "code": full_code,
            "code_formatted": f"{full_code[:4]}.{full_code[4:6]}.{full_code[6:8]}.{full_code[8:10]}",
            "description": f"TARIC {full_code}",
        })
    
    return hierarchy


def render_taric_hierarchy_accordion(taric_code: str, lang: str = "en") -> html.Div:
    """
    Render a collapsible accordion showing the TARIC code hierarchy.
    
    Args:
        taric_code: 10-digit TARIC code
        lang: Language code ('en' or 'bg')
    
    Returns:
        Dash Bootstrap accordion component
    """
    hierarchy = get_taric_hierarchy(taric_code, lang)
    
    if not hierarchy:
        return html.Div()
    
    cn_label = "КН Code" if lang == "bg" else "CN Code"

    # Build accordion items
    items = []
    for i, level in enumerate(hierarchy):
        # Determine icon based on level
        level_icons = {
            "Chapter": "bi-folder",
            "Heading": "bi-folder2",
            "Subheading": "bi-file-earmark",
            "CN Code": "bi-file-earmark-code",
            cn_label: "bi-file-earmark-code",
            "TARIC": "bi-file-earmark-check",
        }
        icon = level_icons.get(level["level"], "bi-dot")
        
        items.append(
            dbc.AccordionItem(
                html.Div([
                    html.Code(level["code_formatted"], className="me-2"),
                    html.Span(level["description"], className="text-muted"),
                ]),
                title=html.Span([
                    html.I(className=f"bi {icon} me-2"),
                    f"{level['level']}: {level['code_formatted']}",
                ]),
                item_id=f"hierarchy-{i}",
            )
        )
    
    return html.Div([
        html.H6([
            html.I(className="bi bi-diagram-3 me-2"),
            "Classification Hierarchy"
        ], className="mb-3"),
        dbc.Accordion(
            items,
            start_collapsed=True,
            flush=True,
            always_open=True,
            className="hierarchy-accordion",
        ),
    ], className="hierarchy-section mt-4")


def render_taric_code_link(taric_code: str, taric_code_formatted: str, lang: str = "en") -> html.Div:
    """
    Render the TARIC code with a visible button to open the EU database.
    
    Args:
        taric_code: Raw 10-digit TARIC code
        taric_code_formatted: Display-formatted code (with dots)
        lang: Language code for URL
    
    Returns:
        Dash HTML div with code and linked button
    """
    url = get_taric_url(taric_code, lang)
    from customs_assistant.app.i18n import t
    
    return html.Div([
        html.Div(
            taric_code_formatted,
            className="result-hero-code",
            title="TARIC Code",
        ),
        dbc.Button(
            t("results.open_in_taric", lang=lang),
            href=url,
            target="_blank",
            outline=True,
            color="primary",
            size="sm",
            className="mt-2 mb-3 d-inline-block",
        ),
    ], className="d-flex flex-column align-items-start")


def render_alternatives(alternatives: list, lang: str = "en") -> html.Div:
    """
    Render the alternative codes section.

    Args:
        alternatives: List of Alternative objects or dicts
        lang: Language code

    Returns:
        Dash HTML component or None
    """
    if not alternatives:
        return None

    from customs_assistant.app.i18n import t

    items = []
    for alt in alternatives:
        # Handle both object and dict
        code = getattr(alt, "code", alt.get("code") if isinstance(alt, dict) else "")
        desc = getattr(alt, "description", alt.get("description") if isinstance(alt, dict) else "")
        reason = getattr(alt, "reason_rejected", alt.get("reason_rejected") if isinstance(alt, dict) else "")

        items.append(
            html.Div([
                html.Div([
                    html.Code(code, className="fw-bold me-2"),
                    html.Span(desc, className="small text-muted")
                ], className="mb-1"),
                html.Div([
                    html.I(className="bi bi-x-circle text-danger me-2", style={"fontSize": "0.8rem"}),
                    html.Span(reason, className="small fst-italic")
                ], className="ps-3 border-start border-danger")
            ], className="mb-3 p-2 bg-light rounded")
        )

    return html.Div([
        html.H6([html.I(className="bi bi-shuffle me-2"), t("results.alternatives", lang=lang)]),
        html.Div(items)
    ], className="alternatives-section mt-4")


def render_classification_details(classification_result, lang: str = "en") -> html.Div:
    """
    Render the full classification details including hierarchy, confidence, and reasoning.

    Args:
        classification_result: The classification object from the assistant response or a dict.
        lang: Language code ('en' or 'bg')

    Returns:
        Dash HTML component with full details.
    """
    if not classification_result:
        return html.Div()

    c = classification_result
    # Handle both object and dict access
    def get_attr(obj, attr, default=None):
        if isinstance(obj, dict):
            return obj.get(attr, default)
        return getattr(obj, attr, default)

    confidence_val = get_attr(c, "confidence")
    if not confidence_val:
        confidence_val = "low" # Default

    # Handle enum
    confidence_level = (confidence_val.value if hasattr(confidence_val, "value") else str(confidence_val)).lower()

    confidence_icons = {"high": "✓", "medium": "!", "low": "✗"}

    taric_code = get_attr(c, "taric_code")
    taric_code_formatted = get_attr(c, "taric_code_formatted")
    if not taric_code_formatted and taric_code:
        taric_code_formatted = f"{taric_code[:4]}.{taric_code[4:6]}.{taric_code[6:8]}.{taric_code[8:10]}"

    description = get_attr(c, "description") or get_attr(c, "taric_description")
    reasoning_raw = get_attr(c, "reasoning") or get_attr(c, "classification_reasoning")
    alternatives = get_attr(c, "alternatives") or []

    # Clean up reasoning if it's JSON or truncated
    def clean_reasoning(text):
        if not text:
            return ""
        if isinstance(text, dict):
            return text.get("reasoning", text.get("text", str(text)))
        if not isinstance(text, str):
            return str(text)
            
        text = text.strip()
        if text.startswith("{"):
            try:
                import json as py_json
                data = py_json.loads(text)
                if isinstance(data, dict):
                    return data.get("reasoning", data.get("text", text))
            except Exception:
                # Handle truncated JSON
                import re as py_re
                # Try to extract content between "reasoning": "..."
                match = py_re.search(r'"reasoning":\s*"([^"]+)"', text)
                if match:
                    return match.group(1)
                # Fallback: remove common JSON artifacts
                return py_re.sub(r'[{"}\]]', '', text).strip()
        return text

    reasoning = clean_reasoning(reasoning_raw)

    # Get the raw TARIC code (remove formatting)
    taric_code_raw = taric_code if taric_code else (taric_code_formatted.replace(".", "") if taric_code_formatted else "")

    from customs_assistant.app.i18n import t

    return html.Div([
        # TARIC code with hyperlink to EU database
        render_taric_code_link(taric_code_raw, taric_code_formatted or taric_code_raw, lang) if taric_code_raw else html.Div(),
        html.P(description, className="text-muted mb-3", style={"fontSize": "1rem"}) if description else None,
        html.Div([
            html.Span([
                html.Span(confidence_icons.get(confidence_level, "•"), className="me-1"),
                f"{confidence_level.upper()} CONFIDENCE"
            ], className=f"confidence-hero {confidence_level}")
        ], className="mb-4"),

        # Collapsible classification hierarchy tree
        render_taric_hierarchy_accordion(taric_code_raw, lang=lang) if taric_code_raw else None,

        # Alternatives
        render_alternatives(alternatives, lang=lang),

        # Reasoning
        html.Div([
            html.H6([html.I(className="bi bi-lightbulb me-2"), t("results.classification_reasoning", lang=lang)]),
            dcc.Markdown(reasoning or "", className="mb-0"),
        ], className="reasoning-card mt-4") if reasoning else None,
    ])
