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
from typing import Optional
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
    REX = "REX"                             # Registered Exporter System
    FORM_A = "Form A"                       # GSP certificate
    ATR = "A.TR"                            # Customs Union movement certificate


# ============================================================================
# Agreement Rules Model
# ============================================================================

class ToleranceRule(BaseModel):
    """De minimis / tolerance thresholds."""
    general_percent: float = Field(description="General tolerance % of ex-works price")
    textile_percent: Optional[float] = Field(default=None, description="Textile-specific tolerance %")
    weight_based: bool = Field(default=False, description="Whether tolerance can be weight-based")
    notes: str = Field(default="")


class CumulationRule(BaseModel):
    """Cumulation provisions for an agreement."""
    cumulation_type: CumulationType
    partner_countries: list[str] = Field(default_factory=list)
    diagonal_zone: Optional[str] = Field(default=None, description="E.g., 'PEM zone', 'SAP'")
    requires_supplier_declaration: bool = Field(default=True)
    notes: str = Field(default="")


class ProofRequirements(BaseModel):
    """Proof of origin requirements."""
    accepted_proofs: list[ProofOfOriginType]
    approved_exporter_threshold_eur: Optional[int] = Field(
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
    tolerance: ToleranceRule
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
        tolerance=ToleranceRule(
            general_percent=10.0,
            textile_percent=8.0,  # Weight-based for textiles
            weight_based=True,
            notes="10% of ex-works price for non-textile products. For textiles (Chapters 50-63), 8% of weight of the product."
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
        tolerance=ToleranceRule(
            general_percent=10.0,
            textile_percent=8.0,
            weight_based=True,
            notes="10% of ex-works price. For textiles, 8% of weight. For fishery products (Chapter 03), based on weight."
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
        tolerance=ToleranceRule(
            general_percent=10.0,
            textile_percent=10.0,  # CETA uses value for textiles too
            weight_based=False,
            notes="10% of transaction value of the product. Special rules apply for agricultural and fishery products."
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
        tolerance=ToleranceRule(
            general_percent=10.0,
            textile_percent=8.0,
            weight_based=True,
            notes="10% of ex-works price. For textiles (Chapter 50-63), 8% by weight."
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.ORIGIN_DECLARATION,
                ProofOfOriginType.STATEMENT_ON_INVOICE
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=True,
            notes="Self-certification using origin statement. Approved exporter (REX) required above 6000 EUR threshold."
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
        tolerance=ToleranceRule(
            general_percent=10.0,
            textile_percent=8.0,
            weight_based=True,
            notes="Standard PEM tolerance rules apply."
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
        tolerance=ToleranceRule(
            general_percent=10.0,
            textile_percent=10.0,
            weight_based=True,
            notes="10% of ex-works price. For textiles, specific tolerances apply (usually by weight)."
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
        tolerance=ToleranceRule(
            general_percent=10.0,
            textile_percent=10.0,
            weight_based=False,
            notes="10% of ex-works price. For textiles, see product specific rules (often weight based)."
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
        tolerance=ToleranceRule(
            general_percent=10.0,
            textile_percent=10.0,
            weight_based=False,
            notes="10% of ex-works price."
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
        tolerance=ToleranceRule(
            general_percent=0.0,
            textile_percent=0.0,
            weight_based=False,
            notes="Not applicable for Customs Union goods (free circulation). For preferential origin products, PEM rules apply."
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

    "gsp": AgreementRules(
        agreement_slug="gsp",
        agreement_name="Generalised Scheme of Preferences (GSP)",
        cumulation=CumulationRule(
            cumulation_type=CumulationType.FULL,
            partner_countries=["GSP Beneficiary Countries", "EU", "Norway", "Switzerland", "Turkey"],
            diagonal_zone="GSP Regional Groups",
            requires_supplier_declaration=True,
            notes="Bilateral, Regional, Extended cumulation available. Cumulation with Norway, Switzerland, Turkey."
        ),
        tolerance=ToleranceRule(
            general_percent=15.0,
            textile_percent=15.0,
            weight_based=True,
            notes="15% of ex-works price for industrial products (except textiles). 15% by weight for agricultural products."
        ),
        proof_requirements=ProofRequirements(
            accepted_proofs=[
                ProofOfOriginType.REX,
                ProofOfOriginType.FORM_A
            ],
            approved_exporter_threshold_eur=6000,
            rex_applicable=True,
            notes="Statement on Origin (REX) is the primary proof. Form A transition period ended."
        ),
        insufficient_operations=STANDARD_INSUFFICIENT_OPERATIONS,
        special_provisions=[
            "Product graduating mechanism",
            "Special Incentive Arrangement (GSP+)",
        ]
    ),
}


# ============================================================================
# Lookup Functions
# ============================================================================

def get_agreement_rules(agreement_slug: str) -> Optional[AgreementRules]:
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


def get_tolerance_summary(agreement_slug: str) -> str:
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
