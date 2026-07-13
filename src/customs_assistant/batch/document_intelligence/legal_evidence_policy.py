"""Fail-closed policy for documents that disclaim legal evidentiary use."""

from __future__ import annotations

import re

_LEGAL_EVIDENCE_CONTEXT_RE = re.compile(
    r"\b(?:"
    r"certificat(?:e|ion)(?:\s+of\s+origin)?|"
    r"proof\s+of\s+origin|"
    r"origin\s+(?:certificate|declaration|statement|form)|"
    r"supplier\s+declaration|"
    r"movement\s+certificate|"
    r"a\.?\s*t\.?\s*r\.?|"
    r"eur[.\s-]*(?:1|med)|"
    r"statement\s+on\s+origin|"
    r"rex"
    r")\b",
    re.IGNORECASE,
)
_EXPLICIT_DISCLAIMER_RE = re.compile(
    r"\b(?:"
    r"does\s+not\s+certif(?:y|ies)|"
    r"not\s+(?:an?\s+)?(?:valid\s+)?(?:certificate|declaration|statement|proof)|"
    r"not\s+(?:evidence|proof)\s+of\s+(?:the\s+)?(?:shipment|origin)|"
    r"guidance\s+only|"
    r"for\s+(?:guidance|reference|illustrative|training)\s+purposes?\s+only"
    r")\b",
    re.IGNORECASE,
)
_GUIDANCE_OR_INSTRUCTION_RE = re.compile(
    r"\b(?:"
    r"rules\s+to\s+be\s+observed\s+when\s+completing|"
    r"rules\s+of\s+origin\s+(?:guidance|instructions?)|"
    r"guidance\s+notes?|"
    r"instructions?\s+for\s+(?:completion|filling)|"
    r"completion\s+instructions?|"
    r"how\s+to\s+complete|"
    r"explanatory\s+notes?|"
    r"this\s+page\s+explains"
    r")\b",
    re.IGNORECASE,
)
_NON_LIVE_FORM_RE = re.compile(
    r"\b(?:sample|specimen|example|template|blank)\s+"
    r"(?:(?:copy|form)\s+)?(?:of\s+(?:an?\s+)?)?"
    r"(?:certificate|declaration|statement|proof|form)\b|"
    r"\b(?:certificate|declaration|statement|proof|form)\s+"
    r"(?:sample|specimen|example|template|blank)\b",
    re.IGNORECASE,
)


def legal_evidence_hard_negative_reason(text: str) -> str | None:
    """Return the matched hard-negative reason for legal-evidence triage.

    The policy intentionally requires legal-document context so ordinary uses
    of words such as ``example`` or ``template`` do not downgrade goods data.
    """

    if not text or _LEGAL_EVIDENCE_CONTEXT_RE.search(text) is None:
        return None
    if _EXPLICIT_DISCLAIMER_RE.search(text) is not None:
        return "explicit_legal_evidence_disclaimer"
    if _GUIDANCE_OR_INSTRUCTION_RE.search(text) is not None:
        return "legal_evidence_guidance_or_instructions"
    if _NON_LIVE_FORM_RE.search(text) is not None:
        return "sample_specimen_example_or_template"
    return None


def is_legal_evidence_hard_negative(text: str) -> bool:
    """Return whether text must be barred from positive evidence roles."""

    return legal_evidence_hard_negative_reason(text) is not None
