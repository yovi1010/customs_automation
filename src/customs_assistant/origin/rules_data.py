"""
Trade Agreement Origin Rules Data

Contains structured data for:
- Cumulation rules (bilateral, diagonal, full)
- Tolerance/de minimis thresholds
- Proof of origin types
- Insufficient operations

This is reference data used by the OriginEngine to provide
customs-correct assessments.
"""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

# ============================================================================
# Enums
# ============================================================================

class CumulationType(str, Enum):
    """Types of cumulation permitted under trade agreements."""
    BILATERAL = "bilateral"      # Only materials from the 2 parties
    DIAGONAL = "diagonal"        # Materials from multiple FTA partners
    FULL = "full"               # All processing in partner countries counts
    NONE = "none"               # No cumulation permitted


class ProofOfOriginType(str, Enum):
    """Types of proof of origin documents."""
    EUR1 = "EUR.1"                          # Movement certificate
    EUR_MED = "EUR-MED"                     # For PEM with cumulation info
    STATEMENT_ON_INVOICE = "statement_on_invoice"  # Exporter's declaration
    ORIGIN_DECLARATION = "origin_declaration"      # For approved exporters
    IMPORTERS_KNOWLEDGE = "importers_knowledge"    # Importer-held origin records
    REX = "REX"                             # Registered Exporter System
    FORM_A = "Form A"                       # GSP certificate
    ATR = "A.TR"                            # Customs Union movement certificate


# ============================================================================
# Agreement Rules Model
# ============================================================================

class ToleranceRule(BaseModel):
    """De minimis / tolerance thresholds.

    Deprecated: Use ToleranceRules with chapter-specific rules instead.
    """
    general_percent: float = Field(description="General tolerance % of ex-works price")
    textile_percent: float | None = Field(default=None, description="Textile-specific tolerance %")
    weight_based: bool = Field(default=False, description="Whether tolerance can be weight-based")
    notes: str = Field(default="")


class ChapterToleranceRule(BaseModel):
    """A single tolerance rule for specific HS chapters."""
    chapters: list[str] = Field(
        description="List of chapter ranges (e.g., ['01-24'], ['50-63'])"
    )
    type: Literal["value_exw", "weight"] = Field(
        description="Calculation basis: 'value_exw' (ex-works price) or 'weight'"
    )
    value: float = Field(description="Tolerance percentage")
    notes: str = Field(default="", description="Regulatory reference or additional notes")
    rule_text: str = Field(
        default="",
        description="Raw or normalized agreement tolerance text for audit output",
    )
    agricultural_chapters_permitted: bool = Field(
        default=False,
        description="Whether this rule explicitly permits tolerance for HS chapters 1-24",
    )
    restriction: Literal["none", "same_heading_only"] = Field(
        default="none",
        description="Additional restriction that must be satisfied before tolerance applies",
    )


class ToleranceRules(BaseModel):
    """Complete tolerance rules for an agreement with chapter-specific rules."""
    rules: list[ChapterToleranceRule] = Field(
        description="List of chapter-specific tolerance rules"
    )
    notes: str = Field(default="", description="General notes applicable to all rules")

    def get_rule_for_chapter(self, chapter: int) -> ChapterToleranceRule | None:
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


def format_tolerance_rule_text(rule: ChapterToleranceRule) -> str:
    """Return audit-ready text for a chapter tolerance rule.

    Args:
        rule: Structured chapter tolerance rule.

    Returns:
        Raw rule text when configured, otherwise normalized text preserving
        chapter range, basis, threshold, notes, and restrictions.

    Raises:
        ValueError: If the rule model contains invalid data.
    """

    if rule.rule_text.strip():
        return rule.rule_text.strip()
    basis = "by weight" if rule.type == "weight" else "of ex-works price"
    chapter_text = ", ".join(rule.chapters)
    restriction = "" if rule.restriction == "none" else f"; restriction: {rule.restriction.replace('_', ' ')}"
    note = "" if not rule.notes else f"; {rule.notes}"
    return f"Chapters {chapter_text}: {rule.value}% {basis}{restriction}{note}"


class CumulationRule(BaseModel):
    """Cumulation provisions for an agreement."""
    cumulation_type: CumulationType
    partner_countries: list[str] = Field(default_factory=list)
    diagonal_zone: str | None = Field(default=None, description="E.g., 'PEM zone', 'SAP'")
    requires_supplier_declaration: bool = Field(default=True)
    notes: str = Field(default="")


class ProofRequirements(BaseModel):
    """Proof of origin requirements."""
    accepted_proofs: list[ProofOfOriginType]
    approved_exporter_threshold_eur: int | None = Field(
        default=6000,
        description="Value threshold above which approved exporter status needed"
    )
    rex_applicable: bool = Field(default=False)
    notes: str = Field(default="")


class AgreementRules(BaseModel):
    """Complete origin rules for a trade agreement."""
    agreement_slug: str
    agreement_name: str
    cumulation: CumulationRule
    tolerance: ToleranceRules = Field(
        description="Chapter-specific tolerance rules"
    )
    proof_requirements: ProofRequirements
    insufficient_operations: list[str] = Field(default_factory=list)
    special_provisions: list[str] = Field(default_factory=list)


# ============================================================================
# Insufficient Operations (Common across most agreements per WCO Kyoto)
# ============================================================================

STANDARD_INSUFFICIENT_OPERATIONS = [
    "Preserving operations during transport and storage (ventilation, spreading out, drying, chilling, placing in salt, sulphur dioxide or other aqueous solutions, removal of damaged parts)",
    "Simple operations consisting of removal of dust, sifting, screening, sorting, classifying, matching, washing, painting, cutting up",
    "Changes of packaging; breaking up and assembly of packages; simple placing in bottles, cans, flasks, bags, cases, boxes, fixing on cards or boards",
    "Affixing or printing marks, labels, logos and other distinguishing signs on products or their packaging",
    "Simple mixing of products, whether or not of different kinds",
    "Simple assembly of parts of articles to constitute a complete article or disassembly of products into parts",
    "Slaughter of animals",
    "A combination of two or more of the above operations",
]


# ============================================================================
# Agreement-Specific Rules Data
# ============================================================================

AGREEMENT_RULES: dict[str, AgreementRules] = {

    "pem_2023": AgreementRules(
        agreement_slug="pem_2023",
        agreement_name="PEM Convention (2023 Transitional Rules)",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.DIAGONAL,
            partner_countries=[
                "EU", "EFTA (Switzerland, Norway, Iceland, Liechtenstein)",
                "Turkey", "Albania", "Bosnia and Herzegovina", "North Macedonia",
                "Montenegro", "Serbia", "Kosovo", "Moldova", "Georgia", "Ukraine",
                "Faroe Islands", "Egypt", "Israel", "Jordan", "Lebanon", "Morocco",
                "Palestine", "Tunisia", "Algeria"
            ],
            diagonal_zone="Pan-Euro-Mediterranean zone",
            requires_supplier_declaration=True,
            notes="Transitional rules allow bilateral cumulation with diagonal possible when all parties apply same rules. Full cumulation available for EEA."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0, notes="GSP/EBA — Reg. 2015/2446 Art. 44", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0, notes="Textile materials"),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),
            ],
            notes="PEM Convention transitional rules"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.EUR1,
                ProofOfOriginType.EUR_MED,
                ProofOfOriginType.STATEMENT_ON_INVOICE
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=False,
            notes="EUR-MED required when diagonal cumulation is claimed or for products to be further processed in another PEM country."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS + [
            "Husking, partial or total bleaching, polishing, and glazing of cereals and rice",
            "Operations to colour or flavour sugar or form sugar lumps; partial or total milling of crystal sugar",
            "Peeling, stoning and shelling, of fruits, nuts and vegetables",
        ],
        special_provisions=[
            "Duty drawback prohibition may apply for certain uses",
            "Accounting segregation allowed for fungible materials",
            "Returnable packaging not counted in origin assessment",
        ]
    ),

    # ORIG-007: PEM Original Convention rules. Both pem_original and pem_2023
    # are legally valid and run in parallel — parties choose which to apply.
    # Key differences from pem_2023: bilateral cumulation (no diagonal), EUR.1 only
    # (no EUR-MED — that requires diagonal cumulation).
    "pem_original": AgreementRules(
        agreement_slug="pem_original",
        agreement_name="PEM Convention (Original)",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.BILATERAL,
            partner_countries=[
                "EU", "EFTA (Switzerland, Norway, Iceland, Liechtenstein)",
                "Turkey", "Albania", "Bosnia and Herzegovina", "North Macedonia",
                "Montenegro", "Serbia", "Kosovo", "Moldova", "Georgia", "Ukraine",
                "Faroe Islands", "Egypt", "Israel", "Jordan", "Lebanon", "Morocco",
                "Palestine", "Tunisia", "Algeria"
            ],
            diagonal_zone=None,
            requires_supplier_declaration=True,
            notes="Original PEM Convention: bilateral cumulation only. Diagonal cumulation NOT available under original rules."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0, notes="GSP/EBA — Reg. 2015/2446 Art. 44", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0, notes="Textile materials"),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),
            ],
            notes="PEM Convention original rules (same tolerance thresholds as 2023 transitional)"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.EUR1,
                ProofOfOriginType.STATEMENT_ON_INVOICE
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=False,
            notes="EUR.1 is the primary proof. No EUR-MED available — diagonal cumulation not permitted under original rules."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS + [
            "Husking, partial or total bleaching, polishing, and glazing of cereals and rice",
            "Operations to colour or flavour sugar or form sugar lumps; partial or total milling of crystal sugar",
            "Peeling, stoning and shelling, of fruits, nuts and vegetables",
        ],
        special_provisions=[
            "Original PEM Convention rules — bilateral cumulation only",
            "Duty drawback prohibition may apply for certain uses",
            "Accounting segregation allowed for fungible materials",
            "Parallel rules with PEM 2023 Transitional — verify which rule set trading partner uses",
        ]
    ),

    "uk_eu": AgreementRules(
        agreement_slug="uk_eu",
        agreement_name="EU-UK Trade and Cooperation Agreement",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.BILATERAL,
            partner_countries=["EU", "United Kingdom"],
            diagonal_zone=None,
            requires_supplier_declaration=True,
            notes="Bilateral cumulation only. Extended cumulation possible for certain products if both parties have FTAs with same third country (not yet implemented)."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(
                    chapters=["01-24"],
                    type="value_exw",
                    value=10.0,
                    notes="Agricultural and fishery products; same-heading restriction applies where the tolerance is used to rescue a failed PSR.",
                    agricultural_chapters_permitted=True,
                    restriction="same_heading_only",
                    rule_text="Chapter 1-24 agricultural and fishery tolerance: 10% of ex-works price; same-heading restriction applies to non-conforming materials.",
                ),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0, notes="Textile materials"),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),
            ],
            notes="UK-EU TCA tolerance rules"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.STATEMENT_ON_INVOICE,
                ProofOfOriginType.ORIGIN_DECLARATION
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=True,
            notes="Self-certification system. Exporter must include origin statement with REX number (if >6000 EUR) or without (if <6000 EUR)."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "No duty drawback prohibition",
            "Product-specific rules include MaxNOM (maximum non-originating materials)",
            "Accounting segregation permitted for fungible materials and energy",
            "Full cumulation provisions for certain products may apply",
        ]
    ),

    "ceta": AgreementRules(
        agreement_slug="ceta",
        agreement_name="EU-Canada Comprehensive Economic and Trade Agreement",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.BILATERAL,
            partner_countries=["EU", "Canada"],
            diagonal_zone=None,
            requires_supplier_declaration=True,
            notes="Bilateral cumulation. Materials originating in one Party used in production in other Party treated as originating."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=10.0, notes="Agricultural products explicitly covered by CETA tolerance", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General non-textile products — value-based tolerance"),
            ],
            notes="CETA tolerance rules — textile chapters 50-63 require textile-specific tolerance review"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.ORIGIN_DECLARATION,
                ProofOfOriginType.STATEMENT_ON_INVOICE
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=True,
            notes="Self-certification by approved exporters (REX). Importers may also claim based on importer's knowledge."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "No duty drawback prohibition",
            "Tariff-rate quotas (TRQs) for certain agricultural products",
            "Special automotive rules (regional value content requirements)",
            "Importer's knowledge provision allows claiming without exporter statement",
        ]
    ),

    "eu_japan": AgreementRules(
        agreement_slug="eu_japan",
        agreement_name="EU-Japan Economic Partnership Agreement",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.BILATERAL,
            partner_countries=["EU", "Japan"],
            diagonal_zone=None,
            requires_supplier_declaration=True,
            notes="Bilateral cumulation. Extended cumulation may be negotiated in future."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=10.0, notes="Agricultural products", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0, notes="Textile materials"),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),
            ],
            notes="EU-Japan EPA tolerance rules"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.ORIGIN_DECLARATION,
                ProofOfOriginType.STATEMENT_ON_INVOICE,
                ProofOfOriginType.IMPORTERS_KNOWLEDGE,
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=True,
            notes="Self-certification using an origin statement, or a claim based on importer's knowledge. Approved exporter (REX) required above 6000 EUR threshold."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "No duty drawback prohibition",
            "Special rules for motor vehicles and parts",
            "Tolerance applies per non-originating material, not aggregate",
        ]
    ),

    "eu_switzerland": AgreementRules(
        agreement_slug="eu_switzerland",
        agreement_name="EU-Switzerland Free Trade Agreement (via PEM)",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.DIAGONAL,
            partner_countries=[
                "EU", "Switzerland", "Liechtenstein", "Norway", "Iceland", "Turkey"
            ],
            diagonal_zone="Pan-Euro-Mediterranean zone",
            requires_supplier_declaration=True,
            notes="Full PEM diagonal cumulation. Switzerland applies PEM Convention rules."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0, notes="GSP/EBA — Reg. 2015/2446 Art. 44", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=8.0, notes="Textile materials"),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),
            ],
            notes="PEM Convention rules (same as PEM 2023)"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.EUR1,
                ProofOfOriginType.EUR_MED,
                ProofOfOriginType.STATEMENT_ON_INVOICE
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=False,
            notes="EUR.1 or EUR-MED for formal claims. Invoice declaration for approved exporters or consignments under 6000 EUR."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "Agricultural products largely excluded from FTA",
            "Protocol 3 of EU-Switzerland FTA incorporates PEM rules",
        ]
    ),

    # --- GSP Scheme Differentiation (ORIG-006) ---

    "gsp_standard": AgreementRules(
        agreement_slug="gsp_standard",
        agreement_name="Generalised Scheme of Preferences (GSP) - Standard",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.FULL,
            partner_countries=["EU", "GSP Beneficiary Countries"],
            diagonal_zone="GSP Regional Cumulation Groups",
            requires_supplier_declaration=True,
            notes="Regional cumulation only. Materials from Norway, Switzerland, Turkey may qualify under extended cumulation if arrangements exist."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0, notes="Agricultural products explicitly covered — Reg. 2015/2446 Art. 44", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=15.0, notes="General non-textile products — Reg. 2015/2446 Art. 44"),
            ],
            notes="GSP Standard tolerance rules — textile chapters 50-63 require textile-specific tolerance review"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.REX,
                ProofOfOriginType.FORM_A
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=True,
            notes="Statement on Origin (REX) is primary proof. Form A transition period has ended in most cases."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "Product graduating mechanism applies — competitive sectors may be excluded",
            "Regional cumulation within defined GSP regional groups (ASEAN, CACM, Andean, etc.)",
            "No extended cumulation with non-GSP countries (unless specific arrangement)",
        ]
    ),

    "gsp_plus": AgreementRules(
        agreement_slug="gsp_plus",
        agreement_name="Generalised Scheme of Preferences (GSP) - Special Incentive Arrangement (GSP+)",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.FULL,
            partner_countries=["EU", "GSP+ Beneficiary Countries"],
            diagonal_zone="GSP Regional Cumulation Groups + Extended",
            requires_supplier_declaration=True,
            notes="Regional cumulation + Extended cumulation available with countries meeting origin criteria. Applies to Vulnerable Developing Countries (VLRs) that have ratified and implemented international conventions."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0, notes="Agricultural products explicitly covered — Reg. 2015/2446 Art. 44", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=15.0, notes="General non-textile products — Reg. 2015/2446 Art. 44"),
            ],
            notes="GSP+ tolerance rules — textile chapters 50-63 require textile-specific tolerance review"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.REX,
                ProofOfOriginType.FORM_A
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=True,
            notes="Statement on Origin (REX) is primary proof. Form A in limited transitional cases."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            " duty-free, quota-free access for all products except arms and ammunition",
            "Must ratify and effectively implement 27 international conventions",
            "Subject to enhanced monitoring and potential temporary withdrawal",
            "Extended cumulation possible with countries meeting origin criteria",
        ]
    ),

    "gsp_eba": AgreementRules(
        agreement_slug="gsp_eba",
        agreement_name="Generalised Scheme of Preferences (GSP) - Everything But Arms (EBA)",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.FULL,
            partner_countries=["EU", "LDC Beneficiary Countries"],
            diagonal_zone="EBA Regional Cumulation",
            requires_supplier_declaration=True,
            notes="Regional cumulation only for Least Developed Countries. No extended cumulation. Full duty-free, quota-free access except arms."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=15.0, notes="Agricultural products explicitly covered — Reg. 2015/2446 Art. 44", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=15.0, notes="General non-textile products — Reg. 2015/2446 Art. 44"),
            ],
            notes="EBA tolerance rules — textile chapters 50-63 require textile-specific tolerance review"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.REX,
                ProofOfOriginType.FORM_A
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=True,
            notes="Statement on Origin (REX) is primary proof. Form A may still be accepted in certain cases."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            " duty-free, quota-free access for ALL products except arms and ammunition",
            "Only for Least Developed Countries (LDCs) as defined by UN/OECD DAC",
            "Simplified origin procedures available for low-value consignments",
            "Regional cumulation among EBA beneficiaries and with standard GSP countries in same region",
        ]
    ),

    # --- New Agreements (CUST-007) ---

    "evfta": AgreementRules(
        agreement_slug="evfta",
        agreement_name="EU-Vietnam Free Trade Agreement",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.BILATERAL,
            partner_countries=["EU", "Vietnam"],
            diagonal_zone=None,
            requires_supplier_declaration=True,
            notes="Bilateral cumulation. Extended cumulation with South Korea for fabrics. Regional cumulation with ASEAN for certain fishery products (squid, octopus)."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=10.0, notes="Agricultural products", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=10.0, notes="Textile materials"),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),
            ],
            notes="EVFTA tolerance rules"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.STATEMENT_ON_INVOICE,
                ProofOfOriginType.ORIGIN_DECLARATION,
                ProofOfOriginType.EUR1
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=True,
            notes="EU exporters: REX system. Vietnam exporters: EUR.1 certificates."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "No duty drawback prohibition",
            "Accounting segregation permitted",
        ]
    ),

    "eu_korea": AgreementRules(
        agreement_slug="eu_korea",
        agreement_name="EU-South Korea Free Trade Agreement",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.BILATERAL,
            partner_countries=["EU", "South Korea"],
            diagonal_zone=None,
            requires_supplier_declaration=True,
            notes="Bilateral cumulation."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=10.0, notes="Agricultural products", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General manufactured goods"),
            ],
            notes="EU-Korea FTA tolerance rules — textile chapters 50-63 require textile-specific tolerance review"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.ORIGIN_DECLARATION
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=False,
            notes="Origin declaration by Approved Exporter required for consignments > 6000 EUR."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "Duty drawback allowed",
        ]
    ),

    "eusfta": AgreementRules(
        agreement_slug="eusfta",
        agreement_name="EU-Singapore Free Trade Agreement",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.BILATERAL,
            partner_countries=["EU", "Singapore"],
            diagonal_zone=None,
            requires_supplier_declaration=True,
            notes="Bilateral cumulation. ASEAN cumulation for certain materials."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=10.0, notes="Agricultural products explicitly covered", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=10.0, notes="General non-textile products"),
            ],
            notes="EU-Singapore FTA tolerance rules — textile chapters 50-63 require textile-specific tolerance review"
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.ORIGIN_DECLARATION
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=False,
            notes="Origin declaration by Approved Exporter required for consignments > 6000 EUR."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "Specific rules for Asian food products",
        ]
    ),

    "eu_turkey": AgreementRules(
        agreement_slug="eu_turkey",
        agreement_name="EU-Turkey Customs Union",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.DIAGONAL,
            partner_countries=["EU", "Turkey", "Pan-Euro-Mediterranean Countries"],
            diagonal_zone="Pan-Euro-Mediterranean zone",
            requires_supplier_declaration=True,
            notes="Customs Union for industrial goods (free circulation). Diagonal cumulation under PEM for agri/coal/steel products."
        ),
        tolerance=ToleranceRules(
            rules=[
                ChapterToleranceRule(chapters=["01-24"], type="value_exw", value=0.0, notes="Agricultural products — PEM rules apply", agricultural_chapters_permitted=True),
                ChapterToleranceRule(chapters=["50-63"], type="weight", value=0.0, notes="Textile products — PEM rules apply"),
                ChapterToleranceRule(chapters=["25-49", "64-97"], type="value_exw", value=0.0, notes="Industrial goods — free circulation, no tolerance needed"),
            ],
            notes="Customs Union: 0% for industrial goods (free circulation). PEM rules apply for agricultural/ECSC products."
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.ATR,
                ProofOfOriginType.EUR1,
                ProofOfOriginType.EUR_MED
            ],
            approved_exporter_threshold_eur=None,
            rex_applicable=False,
            notes="A.TR Movement Certificate for goods in free circulation (Customs Union). EUR.1/EUR-MED for agricultural, coal, and steel products."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "Customs Union covers industrial goods and processed agricultural products",
            "Does not cover primary agricultural products, coal, and steel (covered by separate FTA)",
        ]
    ),
}


# ============================================================================
# Lookup Functions
# ============================================================================

def get_agreement_rules(agreement_slug: str) -> AgreementRules | None:
    """Get rules for a specific agreement."""
    return AGREEMENT_RULES.get(agreement_slug)


def get_all_agreement_slugs() -> list[str]:
    """Get list of all supported agreement slugs."""
    return list(AGREEMENT_RULES.keys())


def get_cumulation_summary(agreement_slug: str) -> str:
    """Get human-readable cumulation summary for an agreement."""
    rules = AGREEMENT_RULES.get(agreement_slug)
    if not rules:
        return "Agreement not found."

    cum = rules.cumulation
    if cum.cumulation_type == CumulationType.BILATERAL:
        return f"Bilateral cumulation between {' and '.join(cum.partner_countries)}."
    elif cum.cumulation_type == CumulationType.DIAGONAL:
        return f"Diagonal cumulation within {cum.diagonal_zone}. Partners: {', '.join(cum.partner_countries[:5])}{'...' if len(cum.partner_countries) > 5 else ''}."
    elif cum.cumulation_type == CumulationType.FULL:
        return f"Full cumulation available with {', '.join(cum.partner_countries)}."
    return "No cumulation permitted."


def get_tolerance_summary(agreement_slug: str, chapter: int | None = None) -> str:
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
    return summary


def get_proof_summary(agreement_slug: str) -> str:
    """Get human-readable proof of origin summary for an agreement."""
    rules = AGREEMENT_RULES.get(agreement_slug)
    if not rules:
        return "Agreement not found."

    proof = rules.proof_requirements
    proofs_str = ", ".join([p.value for p in proof.accepted_proofs])
    summary = f"Accepted proofs: {proofs_str}."
    if proof.approved_exporter_threshold_eur:
        summary += f" Approved exporter/REX required above EUR {proof.approved_exporter_threshold_eur}."
    return summary


# ORIG-007: PEM Original and 2023 Transitional rules run in parallel.
# When either slug is used, context about the other must be injected.
PEM_PARALLEL_SLUGS = frozenset({"pem_original", "pem_2023"})

PEM_PARALLEL_WARNING = (
    "Both Original PEM and 2023 Transitional rules are legally valid. "
    "Assessing under {requested_rule}. "
    "Warning: Supply chain partners may use the other rule set — verify compatibility."
)
