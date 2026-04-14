#!/usr/bin/env python3
"""Apply all ORIG-005 changes in one script"""

# ========== rules_data.py ==========
with open('src/customs_assistant/origin/rules_data.py', 'r', encoding='utf-8') as f:
    content = f.read()

# Add ChapterToleranceRule and ToleranceRules classes
old = '''class ToleranceRule(BaseModel):
    """De minimis / tolerance thresholds."""
    general_percent: float = Field(description="General tolerance % of ex-works price")
    textile_percent: Optional[float] = Field(default=None, description="Textile-specific tolerance %")
    weight_based: bool = Field(default=False, description="Whether tolerance can be weight-based")
    notes: str = Field(default="")


class CumulationRule(BaseModel):'''

new = '''class ToleranceRule(BaseModel):
    """De minimis / tolerance thresholds.

    Deprecated: Use ToleranceRules with chapter-specific rules instead.
    """
    general_percent: float = Field(description="General tolerance % of ex-works price")
    textile_percent: Optional[float] = Field(default=None, description="Textile-specific tolerance %")
    weight_based: bool = Field(default=False, description="Whether tolerance can be weight-based")
    notes: str = Field(default="")


class ChapterToleranceRule(BaseModel):
    """A single tolerance rule for specific HS chapters."""
    chapters: list[str] = Field(
        description="List of chapter ranges (e.g., ['01-24'], ['50-63'])"
    )
    type: str = Field(
        description="Calculation basis: 'value_exw' (ex-works price) or 'weight'"
    )
    value: float = Field(description="Tolerance percentage")
    notes: str = Field(default="", description="Regulatory reference or additional notes")


class ToleranceRules(BaseModel):
    """Complete tolerance rules for an agreement with chapter-specific rules."""
    rules: list[ChapterToleranceRule] = Field(
        description="List of chapter-specific tolerance rules"
    )
    notes: str = Field(default="", description="General notes applicable to all rules")

    def get_rule_for_chapter(self, chapter: int) -> Optional[ChapterToleranceRule]:
        """Get the applicable tolerance rule for a given HS chapter (2-digit)."""
        for rule in self.rules:
            for chapter_range in rule.chapters:
                if self._chapter_in_range(chapter, chapter_range):
                    return rule
        return None

    def _chapter_in_range(self, chapter: int, range_str: str) -> bool:
        """Check if chapter number falls within a range string like '01-24' or '50-63'."""
        if '-' in range_str:
            parts = range_str.split('-')
            if len(parts) == 2:
                try:
                    start = int(parts[0])
                    end = int(parts[1])
                    return start <= chapter <= end
                except ValueError:
                    return False
        else:
            try:
                return chapter == int(range_str)
            except ValueError:
                return False
        return False


class CumulationRule(BaseModel):'''
content = content.replace(old, new)

# Update AgreementRules
old = '''class AgreementRules(BaseModel):
    """Complete origin rules for a trade agreement."""
    agreement_slug: str
    agreement_name: str
    cumulation: CumulationRule
    tolerance: ToleranceRule
    proof_requirements: ProofRequirements'''

new = '''class AgreementRules(BaseModel):
    """Complete origin rules for a trade agreement."""
    agreement_slug: str
    agreement_name: str
    cumulation: CumulationRule
    tolerance: ToleranceRules = Field(
        description="Chapter-specific tolerance rules"
    )
    proof_requirements: ProofRequirements'''
content = content.replace(old, new)

# Update all agreement tolerances
replacements = [
    # PEM 2023
    ('tolerance=ToleranceRule(\n            general_percent=10.0,\n            textile_percent=8.0,  # Weight-based for textiles\n            weight_based=True,\n            notes="10% of ex-works price for non-textile products. For textiles (Chapters 50-63), 8% of weight of the product."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0, notes="GSP/EBA — Reg. 2015/2446 Art. 44"),\n                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0, notes="Textile materials"),\n                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),\n            ],\n            notes="PEM Convention transitional rules"\n        ),'),
    # UK-EU
    ('tolerance=ToleranceRule(\n            general_percent=10.0,\n            textile_percent=8.0,\n            weight_based=True,\n            notes="10% of ex-works price. For textiles, 8% of weight. For fishery products (Chapter 03), based on weight."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=10.0, notes="Agricultural and fishery products"),\n                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0, notes="Textile materials"),\n                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),\n            ],\n            notes="UK-EU TCA tolerance rules"\n        ),'),
    # CETA
    ('tolerance=ToleranceRule(\n            general_percent=10.0,\n            textile_percent=10.0,  # CETA uses value for textiles too\n            weight_based=False,\n            notes="10% of transaction value of the product. Special rules apply for agricultural and fishery products."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-97"], type="value_exw", value=10.0, notes="All products — value-based tolerance"),\n            ],\n            notes="CETA tolerance rules — uniform 10% value-based"\n        ),'),
    # EU-Japan
    ('tolerance=ToleranceRule(\n            general_percent=10.0,\n            textile_percent=8.0,\n            weight_based=True,\n            notes="10% of ex-works price. For textiles (Chapter 50-63), 8% by weight."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=10.0, notes="Agricultural products"),\n                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0, notes="Textile materials"),\n                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),\n            ],\n            notes="EU-Japan EPA tolerance rules"\n        ),'),
    # EU-Switzerland
    ('tolerance=ToleranceRule(\n            general_percent=10.0,\n            textile_percent=8.0,\n            weight_based=True,\n            notes="Standard PEM tolerance rules apply."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0, notes="GSP/EBA — Reg. 2015/2446 Art. 44"),\n                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0, notes="Textile materials"),\n                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),\n            ],\n            notes="PEM Convention rules (same as PEM 2023)"\n        ),'),
    # EVFTA
    ('tolerance=ToleranceRule(\n            general_percent=10.0,\n            textile_percent=10.0,\n            weight_based=True,\n            notes="10% of ex-works price. For textiles, specific tolerances apply (usually by weight)."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=10.0, notes="Agricultural products"),\n                ChapterToleranceRule(chapters=["50-63"], type="weight", value=10.0, notes="Textile materials"),\n                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),\n            ],\n            notes="EVFTA tolerance rules"\n        ),'),
    # EU-Korea
    ('tolerance=ToleranceRule(\n            general_percent=10.0,\n            textile_percent=10.0,\n            weight_based=False,\n            notes="10% of ex-works price. For textiles, see product specific rules (often weight based)."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=10.0, notes="Agricultural products"),\n                ChapterToleranceRule(chapters=["50-63"], type="value_exw", value=10.0, notes="Textile materials — value-based"),\n                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),\n            ],\n            notes="EU-Korea FTA tolerance rules"\n        ),'),
    # EU-Singapore
    ('tolerance=ToleranceRule(\n            general_percent=10.0,\n            textile_percent=10.0,\n            weight_based=False,\n            notes="10% of ex-works price."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-97"], type="value_exw", value=10.0, notes="All products — uniform tolerance"),\n            ],\n            notes="EU-Singapore FTA tolerance rules"\n        ),'),
    # EU-Turkey
    ('tolerance=ToleranceRule(\n            general_percent=0.0,\n            textile_percent=0.0,\n            weight_based=False,\n            notes="Not applicable for Customs Union goods (free circulation). For preferential origin products, PEM rules apply."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=0.0, notes="Agricultural products — PEM rules apply"),\n                ChapterToleranceRule(chapters=["50-63"], type="weight", value=0.0, notes="Textile products — PEM rules apply"),\n                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=0.0, notes="Industrial goods — free circulation, no tolerance needed"),\n            ],\n            notes="Customs Union: 0% for industrial goods (free circulation). PEM rules apply for agricultural/ECSC products."\n        ),'),
    # GSP
    ('tolerance=ToleranceRule(\n            general_percent=15.0,\n            textile_percent=15.0,\n            weight_based=True,\n            notes="15% of ex-works price for industrial products (except textiles). 15% by weight for agricultural products."\n        ),',
     'tolerance=ToleranceRules(\n            rules=[\n                ChapterToleranceRule(chapters=["01-97"], type="value_exw", value=15.0, notes="All products — uniform 15% tolerance"),\n            ],\n            notes="GSP tolerance rules — Reg. 2015/2446 Art. 44"\n        ),'),
]

for old, new in replacements:
    content = content.replace(old, new)

# Update get_tolerance_summary
old_func = '''def get_tolerance_summary(agreement_slug: str) -> str:
    """Get human-readable tolerance summary for an agreement."""
    rules = AGREEMENT_RULES.get(agreement_slug)
    if not rules:
        return "Agreement not found."

    tol = rules.tolerance
    summary = f"General tolerance: {tol.general_percent}% of ex-works price."
    if tol.textile_percent and tol.textile_percent != tol.general_percent:
        basis = "by weight" if tol.weight_based else "by value"
        summary += f" Textiles: {tol.textile_percent}% {basis}."
    if tol.notes:
        summary += f" Note: {tol.notes}"
    return summary'''

new_func = '''def get_tolerance_summary(agreement_slug: str, chapter: Optional[int] = None) -> str:
    """Get human-readable tolerance summary for an agreement.

    Args:
        agreement_slug: The agreement to get tolerance summary for
        chapter: Optional HS chapter (2-digit) to get specific rule for
    """
    rules = AGREEMENT_RULES.get(agreement_slug)
    if not rules:
        return "Agreement not found."

    tol = rules.tolerance

    if chapter is not None:
        # Get chapter-specific rule
        rule = tol.get_rule_for_chapter(chapter)
        if rule:
            basis = "by weight" if rule.type == "weight" else "of ex-works price"
            summary = f"Tolerance for Chapter {chapter}: {rule.value}% {basis}."
            if rule.notes:
                summary += f" ({rule.notes})"
            return summary
        return f"No specific tolerance rule found for Chapter {chapter}."

    # Show all rules
    summary_parts = []
    for rule in tol.rules:
        for ch_range in rule.chapters:
            basis = "by weight" if rule.type == "weight" else "of ex-works price"
            summary_parts.append(f"Ch. {ch_range}: {rule.value}% {basis}")

    summary = f"Tolerances: {', '.join(summary_parts)}."
    if tol.notes:
        summary += f" Note: {tol.notes}"
    return summary'''
content = content.replace(old_func, new_func)

with open('src/customs_assistant/origin/rules_data.py', 'w', encoding='utf-8') as f:
    f.write(content)
print("rules_data.py updated")

# ========== models.py ==========
with open('src/customs_assistant/core/models.py', 'r', encoding='utf-8') as f:
    content = f.read()

old = '''class ToleranceInfo(BaseModel):
    """De minimis / tolerance information."""
    general_percent: float
    textile_percent: Optional[float] = None
    applies_to_product: bool = Field(default=True, description="Whether tolerance is applicable to this product")
    notes: str = ""'''

new = '''class ChapterToleranceInfo(BaseModel):
    """Chapter-specific tolerance rule information."""
    chapters: list[str] = Field(description="List of chapter ranges (e.g., ['01-24'], ['50-63'])")
    type: str = Field(description="Calculation basis: 'value_exw' (ex-works price) or 'weight'")
    value: float = Field(description="Tolerance percentage")
    notes: str = Field(default="", description="Regulatory reference or additional notes")


class ToleranceInfo(BaseModel):
    """De minimis / tolerance information with chapter-specific rules."""
    general_percent: float = Field(default=0.0, description="Deprecated: use rules instead")
    textile_percent: Optional[float] = Field(default=None, description="Deprecated: use rules instead")
    applies_to_product: bool = Field(default=True, description="Whether tolerance is applicable to this product")
    notes: str = ""
    rules: list[ChapterToleranceInfo] = Field(default_factory=list, description="Chapter-specific tolerance rules")
    applicable_rule: Optional[ChapterToleranceInfo] = Field(default=None, description="The specific rule applicable to this product's HS chapter")'''
content = content.replace(old, new)

with open('src/customs_assistant/core/models.py', 'w', encoding='utf-8') as f:
    f.write(content)
print("models.py updated")

# ========== engine.py ==========
with open('src/customs_assistant/origin/engine.py', 'r', encoding='utf-8') as f:
    content = f.read()

# Update imports
old = '''from customs_assistant.core.models import (
    OriginResult, HSRuleSource, ArticleSource, ConfidenceLevel,
    CumulationInfo, ToleranceInfo, ProofOfOriginInfo
)
from customs_assistant.origin.rules_data import (
    get_agreement_rules, CumulationType, ProofOfOriginType
)'''

new = '''from customs_assistant.core.models import (
    OriginResult, HSRuleSource, ArticleSource, ConfidenceLevel,
    CumulationInfo, ToleranceInfo, ProofOfOriginInfo, ChapterToleranceInfo
)
from customs_assistant.origin.rules_data import (
    get_agreement_rules, CumulationType, ProofOfOriginType, ChapterToleranceRule, ToleranceRules
)'''
content = content.replace(old, new)

# Add _get_hs_chapter method
old = '''    def _is_textile_product(self, hs_code: str) -> bool:
        """Check if HS code is in textile chapters (50-63)."""
        if not hs_code:
            return False
        heading = hs_code.replace('.', '')[:2]
        try:
            chapter = int(heading)
            return 50 <= chapter <= 63
        except ValueError:
            return False

    def _recommend_proof(self, proof_req, is_textile: bool, agreement: str) -> str:'''

new = '''    def _is_textile_product(self, hs_code: str) -> bool:
        """Check if HS code is in textile chapters (50-63)."""
        if not hs_code:
            return False
        heading = hs_code.replace('.', '')[:2]
        try:
            chapter = int(heading)
            return 50 <= chapter <= 63
        except ValueError:
            return False

    def _get_hs_chapter(self, hs_code: str) -> Optional[int]:
        """Extract 2-digit HS chapter from HS code."""
        if not hs_code:
            return None
        heading = hs_code.replace('.', '')[:2]
        try:
            return int(heading)
        except ValueError:
            return None

    def _recommend_proof(self, proof_req, is_textile: bool, agreement: str) -> str:'''
content = content.replace(old, new)

# Update tolerance info creation
old = '''            # Tolerance info
            tol = agreement_rules.tolerance
            is_textile = self._is_textile_product(hs_code)
            tolerance_info = ToleranceInfo(
                general_percent=tol.general_percent,
                textile_percent=tol.textile_percent,
                applies_to_product=True,
                notes=f"{'Textile rules apply (weight-based)' if is_textile and tol.weight_based else 'Value-based tolerance'}. {tol.notes}"
            )'''

new = '''            # Tolerance info with chapter-specific rules
            tol = agreement_rules.tolerance
            hs_chapter = self._get_hs_chapter(hs_code)
            is_textile = self._is_textile_product(hs_code)

            # Get chapter-specific rule if HS code is available
            applicable_rule = None
            rules_list = []
            if hs_chapter is not None:
                chapter_rule = tol.get_rule_for_chapter(hs_chapter)
                if chapter_rule:
                    applicable_rule = ChapterToleranceInfo(
                        chapters=chapter_rule.chapters,
                        type=chapter_rule.type,
                        value=chapter_rule.value,
                        notes=chapter_rule.notes
                    )

            # Convert all rules to ChapterToleranceInfo
            for rule in tol.rules:
                rules_list.append(ChapterToleranceInfo(
                    chapters=rule.chapters,
                    type=rule.type,
                    value=rule.value,
                    notes=rule.notes
                ))

            # Build notes based on applicable rule
            if applicable_rule:
                basis = "weight-based" if applicable_rule.type == "weight" else "value-based"
                notes_text = f"Chapter {hs_chapter}: {applicable_rule.value}% {basis} tolerance. {tol.notes}"
            else:
                notes_text = f"{'Textile rules apply (weight-based)' if is_textile else 'Value-based tolerance'}. {tol.notes}"

            tolerance_info = ToleranceInfo(
                general_percent=0.0,  # Deprecated
                textile_percent=None,  # Deprecated
                applies_to_product=True,
                notes=notes_text,
                rules=rules_list,
                applicable_rule=applicable_rule
            )'''
content = content.replace(old, new)

# Update _build_context tolerance section
old = '''        if agreement_rules:
            parts.append("## Tolerance (De Minimis) Rules\\n")
            tol = agreement_rules.tolerance
            is_textile = self._is_textile_product(hs_code)
            if is_textile and tol.textile_percent:
                basis = "weight-based" if tol.weight_based else "value-based"
                parts.append(
                    f"**Applicable tolerance:** {tol.textile_percent}% "
                    f"(textile product, {basis})\\n"
                )
            else:
                parts.append(
                    f"**Applicable tolerance:** {tol.general_percent}% of ex-works price\\n"
                )
            parts.append(f"**Note:** {tol.notes}\\n")'''

new = '''        if agreement_rules:
            parts.append("## Tolerance (De Minimis) Rules\\n")
            tol = agreement_rules.tolerance
            hs_chapter = self._get_hs_chapter(hs_code)

            # Get chapter-specific rule
            if hs_chapter is not None:
                chapter_rule = tol.get_rule_for_chapter(hs_chapter)
                if chapter_rule:
                    basis = "by weight" if chapter_rule.type == "weight" else "of ex-works price"
                    parts.append(
                        f"**Applicable tolerance for Chapter {hs_chapter}:** {chapter_rule.value}% {basis}\\n"
                    )
                    if chapter_rule.notes:
                        parts.append(f"**Note:** {chapter_rule.notes}\\n")
                else:
                    parts.append(f"No specific tolerance rule found for Chapter {hs_chapter}.\\n")
                    parts.append(f"**General note:** {tol.notes}\\n")
            else:
                # Show all tolerance rules
                for rule in tol.rules:
                    for ch_range in rule.chapters:
                        basis = "by weight" if rule.type == "weight" else "of ex-works price"
                        parts.append(f"- Ch. {ch_range}: {rule.value}% {basis}\\n")
                parts.append(f"**General note:** {tol.notes}\\n")'''
content = content.replace(old, new)

with open('src/customs_assistant/origin/engine.py', 'w', encoding='utf-8') as f:
    f.write(content)
print("engine.py updated")

print("\nAll changes applied!")
