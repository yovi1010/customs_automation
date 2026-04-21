"""
Incoterm Preprocessor
Enriches valuation input based on Incoterms logic.
"""

from decimal import Decimal

from customs_assistant.valuation.models import ValuationInput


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
        - Estimates insurance if not provided (0.3% of base price).
        - Adds warnings if freight cost is missing for FOB, FCA, FAS.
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

        # CIF, CIP, DAP, DPU, DDP: No standard additions needed for freight/insurance
        # (either included or deductions handled separately via 'deductions' field)
        #
        # Note on CIP:
        # CIP (Carriage and Insurance Paid To) includes insurance coverage provided by the seller.
        # Under UCC Article 71(1)(e), the cost of insurance up to the place of entry is part of the customs value.
        # Since this cost is already included in the CIP price, no further insurance addition is required
        # unless the buyer has purchased supplementary insurance (handled via specific additions if applicable).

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
