"""Valuation conditions: assists, royalties, and related-party checks.

UCC Article 71(1) specifies additions to the customs value that must be
included if they are not already in the price actually paid:

- Art. 71(1)(a): Commissions and brokerage fees (except buying commissions)
- Art. 71(1)(b)(ii): Assists (materials, tools, dies, etc. supplied by buyer)
- Art. 71(1)(c): Royalties and licence fees related to the goods
- Art. 71(1)(d): Subsequent proceeds accruing to the seller

This module provides prompt templates for the three condition questions.

MVP scope (MVP-207):
- Three structured yes/no questions before completing valuation.
- Answers recorded in audit trail via ``ValuationCondition`` model.
- If assists have non-zero value → added to ``Additions.assists``.
- If royalties are condition of sale → added to ``Additions.royalties``.
- If related party AND unjustified → ``MethodAApplicable=False``.
"""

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
    "common ownership, officer/director overlap)? "
    "(UCC Art. 70(3)(a))\n\n"
    "If **yes**, please also state whether the price was **not influenced** "
    "by the relationship — for example, mention a transfer pricing study, "
    "arm's length terms, or that the price reflects normal market conditions.\n\n"
    "If the price **was** influenced, Method A (Transaction Value) will be "
    "blocked and the system will fall through to Method B/C/D/E."
)
