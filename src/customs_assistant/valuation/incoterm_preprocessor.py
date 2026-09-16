"""
Incoterm Preprocessor
Enriches valuation input based on Incoterms logic.
"""

from decimal import Decimal
from typing import Literal

from customs_assistant.valuation.eu_locations import is_eu_location
from customs_assistant.valuation.models import ValuationInput


def _has_direct_freight_addition(input_data: ValuationInput) -> bool:
    """Return whether freight is already present as a direct Article 71 addition."""

    return input_data.additions.transport_to_border > 0


def _has_direct_insurance_addition(input_data: ValuationInput) -> bool:
    """Return whether insurance is already present as a direct Article 71 addition."""

    return input_data.additions.insurance > 0


_MISSING_INSURANCE_NO_ESTIMATE_CODE = "insurance_cost_missing_no_estimate"


def incoterm_cost_treatment(
    incoterm: str | None, named_place: str | None, cost: Literal["transport", "insurance"],
) -> Literal["included", "additional", "review_required"]:
    """Describe expected border-cost coverage without inventing route evidence."""
    code = (incoterm or "").strip().upper()
    if code in {"CFR", "CPT", "CIF", "CIP", "DAP", "DPU", "DDP"}:
        if not named_place or not is_eu_location(named_place):
            return "review_required"
        if cost == "transport" or code in {"CIF", "CIP"}:
            return "included"
        return "additional" if code in {"CFR", "CPT"} else "review_required"
    if code in {"EXW", "FCA", "FAS", "FOB"}:
        if cost == "transport" and code == "FCA" and named_place and is_eu_location(named_place):
            return "included"
        return "additional"
    return "review_required"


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
        - Adds blockers if freight cost is missing for EXW, FOB, FCA, FAS.
        - Adds blockers for CIF/CIP with non-EU or unknown named place when
          border freight is not evidenced.
        """
        if not input_data.incoterm:
            return input_data

        incoterm = input_data.incoterm.strip().upper()
        self._handle_incoterms_version(input_data, incoterm)

        if incoterm in ["EXW", "FOB", "FCA", "FAS"]:
            if incoterm == "FCA" and input_data.incoterm_named_place and is_eu_location(input_data.incoterm_named_place):
                input_data.warnings.append(
                    f"FCA names an EU location ({input_data.incoterm_named_place}); "
                    "border freight is treated as included up to the named place unless contrary evidence is provided."
                )
                self._handle_insurance(input_data)
                return input_data

            # Add freight to EU border if provided
            if input_data.freight_to_eu_border is not None:
                input_data.additions.transport_to_border += input_data.freight_to_eu_border
            elif _has_direct_freight_addition(input_data):
                pass
            else:
                self._add_blocker(
                    input_data,
                    f"Freight cost required for {incoterm} but not provided",
                    "freight_to_eu_border",
                )

            # Add insurance
            self._handle_insurance(input_data)

        elif incoterm in ["CFR", "CPT"]:
            # Carriage is paid only to the named destination, which may not
            # cover the remaining journey to the EU border.
            if incoterm_cost_treatment(incoterm, input_data.incoterm_named_place, "transport") != "included":
                if not input_data.incoterm_named_place:
                    self._add_blocker(input_data, "Confirm the named carriage destination and remaining EU-border route.", "incoterm_named_place")
                elif input_data.freight_to_eu_border is not None:
                    input_data.additions.transport_to_border += input_data.freight_to_eu_border
                elif not _has_direct_freight_addition(input_data):
                    self._add_blocker(input_data, "Confirm and allocate freight from the named destination to the EU border.", "freight_to_eu_border")
            self._handle_insurance(input_data)

        elif incoterm in ["CIF", "CIP"]:
            # CIF/CIP with non-EU named place: treat like CFR/CPT
            named_place = input_data.incoterm_named_place
            if named_place:
                if not is_eu_location(named_place):
                    # Named place is outside EU — freight from the named place to
                    # the EU border must be evidenced before final valuation.
                    input_data.warnings.append(
                        f"CIF/CIP names a non-EU location ({named_place}). "
                        f"Freight and/or insurance from {named_place} to the EU border must be added to the customs value."
                    )
                    if input_data.freight_to_eu_border is not None:
                        input_data.additions.transport_to_border += input_data.freight_to_eu_border
                    elif _has_direct_freight_addition(input_data):
                        pass
                    else:
                        self._add_blocker(
                            input_data,
                            f"Freight from the non-EU {incoterm} named place ({named_place}) to the EU border is required.",
                            "freight_to_eu_border",
                        )
                    self._handle_insurance(input_data)
            else:
                # Named place is unknown/null
                self._add_blocker(
                    input_data,
                    "CIF/CIP term detected but named place could not be determined. "
                    "Confirm the named place and whether freight/insurance cover delivery to the EU border.",
                    "incoterm_named_place",
                )

        if incoterm == "DDP" and input_data.deductions.eu_duties_taxes <= 0:
            reverse_inputs_missing = input_data.ddp_price_includes_import_vat is None or (
                input_data.ddp_price_includes_import_vat is True and input_data.import_vat_rate is None
            )
            input_data.ddp_deduction_pending = reverse_inputs_missing
            if reverse_inputs_missing:
                input_data.warnings.append(
                    "DDP term detected. Invoice price likely includes EU duties and taxes. "
                    "These MUST be deducted per Art. 72(e) to avoid overpaying duties."
                )
            else:
                input_data.warnings.append(
                    "DDP term detected. Reverse duty/VAT calculation inputs are present "
                    "and will be used to exclude destination duties and taxes."
                )

        # For any incoterm: if intra-EU freight is known, record it as a deduction
        # This applies when the base price includes delivery beyond the EU entry point
        # (e.g. DDP, DAP, or when a transport invoice split has been detected)
        if input_data.freight_internal_eu is not None and input_data.freight_internal_eu > 0:
            input_data.deductions.transport_internal_eu += input_data.freight_internal_eu

        return input_data

    def _add_blocker(self, input_data: ValuationInput, message: str, field_key: str) -> None:
        """Record a structured calculation blocker on valuation input.

        Args:
            input_data: Valuation input to annotate.
            message: Reviewer-facing blocker message.
            field_key: Stable missing fact key.

        Returns:
            None.
        """

        if message not in input_data.warnings:
            input_data.warnings.append(message)
        if field_key not in input_data.calculation_blockers:
            input_data.calculation_blockers.append(field_key)
        input_data.requires_human_review = True

    def _handle_incoterms_version(self, input_data: ValuationInput, incoterm: str) -> None:
        """Record Incoterms version review requirements.

        Args:
            input_data: Valuation input to update.
            incoterm: Normalized Incoterm code.

        Returns:
            None.
        """

        version = input_data.incoterms_version
        if version is None:
            if incoterm in {"CIP", "DPU", "DAT"}:
                input_data.incoterms_version_review_required = True
                input_data.requires_human_review = True
                input_data.warnings.append(
                    f"Incoterms version is missing for {incoterm}. Confirm 2010 vs 2020 treatment before filing."
                )
            return

        if incoterm == "DPU" and version == "2010":
            input_data.incoterms_version_review_required = True
            input_data.requires_human_review = True
            input_data.warnings.append(
                "DPU is an Incoterms 2020 term. A 2010 contract may have intended DAT; confirm named-place treatment."
            )
        if incoterm == "DAT" and version == "2020":
            input_data.incoterms_version_review_required = True
            input_data.requires_human_review = True
            input_data.warnings.append(
                "DAT was replaced by DPU in Incoterms 2020. Confirm whether the contract uses legacy 2010 wording."
            )
        if incoterm == "CIP" and version == "2020":
            input_data.warnings.append(
                "CIP under Incoterms 2020 carries higher default insurance cover than 2010; verify actual premium evidence."
            )

    def _handle_insurance(self, input_data: ValuationInput):
        """Handle insurance addition or estimation."""
        if input_data.insurance_cost is not None:
            input_data.additions.insurance += input_data.insurance_cost
        elif _has_direct_insurance_addition(input_data):
            return
        elif not input_data.allow_insurance_estimate:
            warning = (
                f"{_MISSING_INSURANCE_NO_ESTIMATE_CODE}: Actual insurance cost is missing; "
                "no fallback percentage was added to the declaration customs value."
            )
            if warning not in input_data.warnings:
                input_data.warnings.append(warning)
            if _MISSING_INSURANCE_NO_ESTIMATE_CODE not in input_data.review_required_assumptions:
                input_data.review_required_assumptions.append(_MISSING_INSURANCE_NO_ESTIMATE_CODE)
            input_data.requires_human_review = True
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
