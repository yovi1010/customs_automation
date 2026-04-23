"""
Incoterm Preprocessor
Enriches valuation input based on Incoterms logic.
"""

from decimal import Decimal
from typing import Set

from customs_assistant.valuation.models import ValuationInput

EU_PORTS: Set[str] = {
    "rotterdam",
    "hamburg",
    "antwerp",
    "bremerhaven",
    "valencia",
    "algeciras",
    "barcelona",
    "genoa",
    "la spezia",
    "gioia tauro",
    "piraeus",
    "thessaloniki",
    "le havre",
    "marseille",
    "dunkirk",
    "amsterdam",
    "vlissingen",
    "zeebrugge",
    "ghent",
    "bristol",
    "southampton",
    "felixstowe",
    "london gateway",
    "dublin",
    "cork",
    "gothenburg",
    "stockholm",
    "helsinki",
    "tallinn",
    "riga",
    "klaipeda",
    "gdansk",
    "gdynia",
    "szczecin",
    "swinoujscie",
    "constanta",
    "varna",
    "burgas",
    "koper",
    "trieste",
    "rijeka",
    "split",
    "malaga",
    "bilbao",
    "sines",
    "leixoes",
    "lisbon",
    "saint-petersburg",
    "novorossiysk",
}

EU_AIRPORTS: Set[str] = {
    "amsterdam schiphol",
    "schiphol",
    "frankfurt",
    "frankfurt airport",
    "paris charles de gaulle",
    "charles de gaulle",
    "paris orly",
    "orly",
    "munich",
    "munich airport",
    "madrid barajas",
    "barajas",
    "barcelona el prat",
    "el prat",
    "rome fiumicino",
    "fiumicino",
    "milan malpensa",
    "malpensa",
    "brussels",
    "brussels airport",
    "vienna",
    "vienna airport",
    "zurich",
    "zurich airport",
    "copenhagen",
    "copenhagen airport",
    "stockholm arlanda",
    "arlanda",
    "oslo gardermoen",
    "gardermoen",
    "helsinki vantaa",
    "vantaa",
    "dublin",
    "dublin airport",
    "lisbon airport",
    "porto",
    "porto airport",
    "athens",
    "athens airport",
    "warsaw chopin",
    "chopin",
    "prague vaclav havel",
    "vaclav havel",
    "budapest",
    "budapest airport",
    "bucharest otopeni",
    "otopeni",
    "sofia",
    "sofia airport",
    "berlin brandenburg",
    "brandenburg",
    "hamburg airport",
    "dusseldorf",
    "dusseldorf airport",
    "cologne bonn",
    "bonn",
    "manchester",
    "manchester airport",
    "london heathrow",
    "heathrow",
    "london gatwick",
    "gatwick",
    "london stansted",
    "stansted",
    "london luton",
    "luton",
    "birmingham",
    "birmingham airport",
    "malta",
    "malta airport",
    "larnaca",
    "paphos",
}


def _is_eu_location(place: str) -> bool:
    """
    Check if a named place is within the EU (port or airport).

    Args:
        place: The named place to check (e.g., "Rotterdam", "Singapore", "Chicago O'Hare")

    Returns:
        True if the place is identified as an EU location, False otherwise.
    """
    place_lower = place.lower().strip()
    if place_lower in EU_PORTS or place_lower in EU_AIRPORTS:
        return True
    for port in EU_PORTS:
        if port in place_lower:
            return True
    for airport in EU_AIRPORTS:
        if airport in place_lower:
            return True
    return False


class IncotermPreprocessor:
    """
    Enriches valuation input with Incoterm-based adjustments.
    """

    def __init__(self, default_insurance_rate: float = 0.003):
        """
        Initialize the preprocessor.

        Args:
            default_insurance_rate: Rate for insurance estimation when not provided
                                    (default: 0.003 = 0.3% per WCO guidance)
        """
        self.default_insurance_rate = Decimal(str(default_insurance_rate))

    def enrich(self, input_data: ValuationInput) -> ValuationInput:
        """
        Enrich valuation input based on Incoterm rules.

        - Adds freight and insurance for EXW, FOB, FCA, FAS.
        - Adds insurance for CFR, CPT.
        - For CIF/CIP: checks if named place is outside EU; if so, treats like CFR/CPT
          and requires freight/insurance from named place to EU border.
        - Estimates insurance if not provided (0.3% of base price).
        - Adds warnings if freight cost is missing for FOB, FCA, FAS.
        - Adds warnings for CIF/CIP with non-EU named place or unknown named place.
        """
        if not input_data.incoterm:
            return input_data

        incoterm = input_data.incoterm.upper()

        if incoterm in ["EXW", "FOB", "FCA", "FAS"]:
            # Add freight to EU border if provided
            if input_data.freight_to_eu_border is not None:
                input_data.additions.transport_to_border += input_data.freight_to_eu_border
            else:
                input_data.warnings.append(f"Freight cost required for {incoterm} but not provided")

            # Add insurance
            self._handle_insurance(input_data)

        elif incoterm in ["CFR", "CPT"]:
            # Add insurance only (freight included in base price)
            self._handle_insurance(input_data)

        elif incoterm in ["CIF", "CIP"]:
            # CIF/CIP with non-EU named place: treat like CFR/CPT
            named_place = input_data.incoterm_named_place
            if named_place:
                if not _is_eu_location(named_place):
                    # Named place is outside EU - freight/insurance from named place to EU border not included
                    if input_data.freight_to_eu_border is not None:
                        input_data.additions.transport_to_border += input_data.freight_to_eu_border
                    else:
                        input_data.warnings.append(
                            f"CIF/CIP names a non-EU location ({named_place}). "
                            f"Freight and/or insurance from {named_place} to the EU border must be added to the customs value."
                        )
                    self._handle_insurance(input_data)
            else:
                # Named place is unknown/null
                input_data.warnings.append(
                    "CIF/CIP term detected but named place could not be determined. "
                    "Verify that freight and insurance cover delivery to the EU border."
                )

        if incoterm == "DDP" and input_data.deductions.eu_duties_taxes <= 0:
            input_data.ddp_deduction_pending = True
            input_data.warnings.append(
                "DDP term detected. Invoice price likely includes EU duties and taxes. "
                "These MUST be deducted per Art. 72(e) to avoid overpaying duties."
            )

        # For any incoterm: if intra-EU freight is known, record it as a deduction
        # This applies when the base price includes delivery beyond the EU entry point
        # (e.g. DDP, DAP, or when a transport invoice split has been detected)
        if input_data.freight_internal_eu is not None and input_data.freight_internal_eu > 0:
            input_data.deductions.transport_internal_eu += input_data.freight_internal_eu

        return input_data

    def _handle_insurance(self, input_data: ValuationInput):
        """Handle insurance addition or estimation."""
        if input_data.insurance_cost is not None:
            input_data.additions.insurance += input_data.insurance_cost
        else:
            # Estimate insurance on (base price + freight) per UCC IR Article 142
            freight = input_data.additions.transport_to_border or Decimal(0)
            estimated_insurance = (input_data.base_price + freight) * self.default_insurance_rate

            # Round to 2 decimal places
            estimated_insurance = round(estimated_insurance, 2)

            input_data.additions.insurance += estimated_insurance
            input_data.insurance_estimated = True
            rate_pct = float(self.default_insurance_rate * 100)
            input_data.warnings.append(
                f"Warning: Actual insurance cost is missing. A fallback rate of {rate_pct:.2g}% was applied. "
                "Customs authorities require actual premium costs and may reject standard "
                "percentages during an audit."
            )
