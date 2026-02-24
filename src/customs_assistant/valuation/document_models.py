"""
Pydantic models for extracting structured data from customs document types.
Each model corresponds to a DocumentType and defines the fields that the
LLM extraction pipeline should populate.
"""

from typing import Optional
from pydantic import BaseModel, Field


# ============================================================================
# 1. CMR — Road Consignment Note
# ============================================================================

class CMRExtraction(BaseModel):
    """Extracted data from a CMR (road consignment note)."""
    sender_name: str = ""               # Box 1
    sender_country: str = ""
    carrier_name: str = ""              # Box 16
    carrier_country: str = ""
    consignee_name: str = ""            # Box 2
    consignee_country: str = ""
    place_of_loading: str = ""          # Box 4
    place_of_delivery: str = ""         # Box 3
    border_crossing_points: list[str] = Field(default_factory=list)  # Box 21
    goods_description: str = ""         # Box 6
    number_of_packages: int = 0         # Box 8
    gross_weight_kg: float = 0.0        # Box 11
    cmr_number: str = ""
    date_of_issue: str = ""             # YYYY-MM-DD
    vehicle_registration: str = ""      # Box 18
    # Derived: EU entry point (first border crossing into EU territory)
    eu_entry_point: str = ""
    eu_entry_country: str = ""


# ============================================================================
# 2. Bill of Lading — Sea Freight
# ============================================================================

class BillOfLadingExtraction(BaseModel):
    """Extracted data from a Bill of Lading (B/L)."""
    bl_number: str = ""
    shipper: str = ""
    consignee: str = ""
    notify_party: str = ""
    port_of_loading: str = ""
    port_of_discharge: str = ""         # This is typically the EU entry port
    place_of_delivery: str = ""         # Final destination (may be inland)
    vessel_name: str = ""
    voyage_number: str = ""
    container_numbers: list[str] = Field(default_factory=list)
    seal_numbers: list[str] = Field(default_factory=list)
    goods_description: str = ""
    gross_weight_kg: float = 0.0
    number_of_packages: int = 0
    date_of_issue: str = ""             # YYYY-MM-DD
    freight_payable_at: str = ""        # "ORIGIN" or "DESTINATION"
    declared_value_for_customs: Optional[float] = None
    # Derived
    eu_entry_port: str = ""
    eu_entry_country: str = ""


# ============================================================================
# 3. Air Waybill — Air Freight
# ============================================================================

class AirWaybillExtraction(BaseModel):
    """Extracted data from an Air Waybill (AWB)."""
    awb_number: str = ""                # 11-digit IATA number
    shipper: str = ""
    consignee: str = ""
    airport_of_departure: str = ""
    airport_of_destination: str = ""    # Typically the EU entry airport
    carrier: str = ""
    flight_date: str = ""               # YYYY-MM-DD
    goods_description: str = ""
    gross_weight_kg: float = 0.0
    chargeable_weight_kg: float = 0.0
    number_of_pieces: int = 0
    declared_value_for_customs: Optional[float] = None
    declared_value_currency: str = ""
    date_of_issue: str = ""             # YYYY-MM-DD
    # Derived
    eu_entry_airport: str = ""
    eu_entry_country: str = ""


# ============================================================================
# 4. EUR.1 / Form A / REX — Preferential Origin Certificate
# ============================================================================

class OriginCertificateExtraction(BaseModel):
    """Extracted data from a preferential origin certificate."""
    certificate_type: str = ""          # "EUR.1", "FORM_A", "REX", "EUR-MED"
    certificate_number: str = ""
    exporter_name: str = ""
    exporter_country: str = ""
    consignee_name: str = ""
    consignee_country: str = ""
    country_of_origin: str = ""
    destination_country: str = ""
    goods_description: str = ""
    hs_codes: list[str] = Field(default_factory=list)
    issuing_authority: str = ""
    date_of_issue: str = ""             # YYYY-MM-DD
    validity_end_date: str = ""         # YYYY-MM-DD
    trade_agreement: str = ""           # e.g. "EU-Turkey Customs Union"


# ============================================================================
# 5. Certificate of Origin — Non-preferential
# ============================================================================

class CertificateOfOriginExtraction(BaseModel):
    """Extracted data from a non-preferential certificate of origin."""
    certificate_number: str = ""
    exporter_name: str = ""
    exporter_country: str = ""
    consignee_name: str = ""
    consignee_country: str = ""
    country_of_origin: str = ""
    goods_description: str = ""
    issuing_authority: str = ""         # Typically a Chamber of Commerce
    date_of_issue: str = ""             # YYYY-MM-DD


# ============================================================================
# 6. Phytosanitary / Health Certificate
# ============================================================================

class PhytosanitaryExtraction(BaseModel):
    """Extracted data from a phytosanitary or health certificate."""
    certificate_type: str = ""          # "PHYTOSANITARY", "HEALTH", "VETERINARY"
    certificate_number: str = ""
    issuing_authority: str = ""
    issuing_country: str = ""
    country_of_origin: str = ""
    place_of_origin: str = ""
    goods_description: str = ""
    botanical_name: str = ""            # For phytosanitary
    quantity: str = ""                  # e.g. "1200 boxes"
    treatment_applied: str = ""         # e.g. "Cold treatment"
    date_of_issue: str = ""             # YYYY-MM-DD
    date_of_inspection: str = ""        # YYYY-MM-DD
    port_of_entry: str = ""
    expiry_date: str = ""               # YYYY-MM-DD


# ============================================================================
# 7. Certificate of Insurance
# ============================================================================

class InsuranceCertificateExtraction(BaseModel):
    """Extracted data from a cargo/transport insurance certificate."""
    policy_number: str = ""
    insurer_name: str = ""
    insured_party: str = ""
    coverage_amount: float = 0.0
    coverage_currency: str = ""
    premium_amount: float = 0.0         # This feeds into customs value
    premium_currency: str = ""
    voyage_from: str = ""
    voyage_to: str = ""
    goods_description: str = ""
    risks_covered: str = ""             # e.g. "All Risks", "ICC(A)"
    date_of_issue: str = ""             # YYYY-MM-DD
    # Derived: does the coverage extend beyond EU entry?
    covers_intra_eu: bool = False       # If True, premium may need splitting


# ============================================================================
# 8. OTHER — Catch-all
# ============================================================================

class OtherDocumentExtraction(BaseModel):
    """Minimal extraction for unrecognized document types."""
    document_title: str = ""
    raw_text_summary: str = ""          # First ~500 chars of content
    possible_type: str = ""             # LLM's best guess if any
