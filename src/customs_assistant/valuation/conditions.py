"""Valuation conditions: assists, royalties, and related-party checks.

UCC Article 71(1) specifies additions to the customs value that must be
included if they are not already in the price actually paid:

- Art. 71(1)(a): Commissions and brokerage fees (except buying commissions)
- Art. 71(1)(b)(ii): Assists (materials, tools, dies, etc. supplied by buyer)
- Art. 71(1)(c): Royalties and licence fees related to the goods
- Art. 71(1)(d): Subsequent proceeds accruing to the seller

This module provides:

- ``ValuationCondition``: Pydantic model for each condition's answer.
- ``AssistsValue``: Structured representation of assists data.
- Prompt templates for the three condition questions.

MVP scope (MVP-207):
- Three structured yes/no questions before completing valuation.
- Answers recorded in audit trail via ``ValuationStep``.
- If assists have non-zero value → added to ``Additions.assists``.
- If royalties are condition of sale → added to ``Additions.royalties``.
- If related party AND unjustified → ``MethodAApplicable=False``.
- No circumstances-of-sale or transfer-pricing analysis yet (deferred).
"""

from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field


class ValuationCondition(BaseModel):
    """A single valuation condition check (Art. 71 UCC).

    Records the user's answer to one of the three condition questions,
    along with the monetary value (if applicable) and an optional note
    for the audit trail.
    """

    condition_type: str = Field(
        ...,
        description="One of 'assists', 'royalties', or 'related_party'",
    )
    applies: bool = Field(
        ...,
        description="Whether this condition applies to the transaction",
    )
    value: Optional[Decimal] = Field(
        default=None,
        description="Monetary value (EUR) if applicable. None for related_party.",
    )
    note: str = Field(
        default="",
        description="Optional explanation or justification for the audit trail",
    )


ASSISTS_QUESTION = (
    "Did the buyer provide any materials, tools, dies, moulds, or similar items "
    "(assists) to the seller free of charge or at reduced cost for use in the "
    "production of the imported goods? (UCC Art. 71(1)(b)(ii))\n\n"
    "If yes, please also specify the total value of those assists in EUR."
)

ROYALTIES_QUESTION = (
    "Are there any royalties or licence fees related to the imported goods that "
    "the buyer must pay, either directly or indirectly, as a condition of sale? "
    "(UCC Art. 71(1)(c))\n\n"
    "Note: Only royalties that are a condition of the sale must be added. "
    "Royalties paid for the right to resell in the EU are NOT dutiable."
)

RELATED_PARTY_QUESTION = (
    "Are the buyer and seller related parties (e.g., parent/subsidiary, "
    "common ownership, officer/director overlap)?\n\n"
    "Related-party transactions require verification that the price was not "
    "influenced by the relationship (UCC Art. 70(3)(a)).  If you answer "
    "\"yes\" but cannot justify that the price is acceptable, Method A "
    "(Transaction Value) will be blocked and the system will fall through "
    "to Method B/C/D/E."
)