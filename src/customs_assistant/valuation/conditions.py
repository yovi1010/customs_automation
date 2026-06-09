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

ASSISTS_QUESTION_BG = (
    "Предоставил ли е купувачът материали, инструменти, матрици, форми или "
    "подобни assists на продавача безплатно или на намалена цена за използване "
    "при производството на внасяните стоки? (МКС чл. 71(1)(b)(ii))\n\n"
    "Ако да, посочете и общата стойност на тези assists в EUR."
)

ROYALTIES_QUESTION_BG = (
    "Има ли роялти или лицензионни такси, свързани с внасяните стоки, които "
    "купувачът трябва да плати пряко или косвено като условие за продажбата? "
    "(МКС чл. 71(1)(c))\n\n"
    "Бележка: Добавят се само роялти, които са условие за продажбата. Роялти, "
    "платени за право на препродажба в ЕС, не са облагаеми."
)

RELATED_PARTY_QUESTION_BG = (
    "Свързани лица ли са купувачът и продавачът (напр. дружество майка/дъщерно "
    "дружество, обща собственост, припокриване на управители или директори)? "
    "(МКС чл. 70(3)(a))\n\n"
    "Ако **да**, посочете и дали цената **не е повлияна** от тази връзка, например "
    "чрез изследване за трансферно ценообразуване, условия на независими страни "
    "или потвърждение, че цената отразява нормални пазарни условия.\n\n"
    "Ако цената **е** повлияна, Метод A (договорна стойност) ще бъде блокиран "
    "и системата ще премине към Метод B/C/D/E."
)


def assists_question(language: str | None = None) -> str:
    """Return the assists checkpoint question in the requested language.

    Args:
        language: Optional UI language code.

    Returns:
        Localized assists question.

    Raises:
        None.
    """

    return ASSISTS_QUESTION_BG if (language or "").lower() == "bg" else ASSISTS_QUESTION


def royalties_question(language: str | None = None) -> str:
    """Return the royalties checkpoint question in the requested language.

    Args:
        language: Optional UI language code.

    Returns:
        Localized royalties question.

    Raises:
        None.
    """

    return ROYALTIES_QUESTION_BG if (language or "").lower() == "bg" else ROYALTIES_QUESTION


def related_party_question(language: str | None = None) -> str:
    """Return the related-party checkpoint question in the requested language.

    Args:
        language: Optional UI language code.

    Returns:
        Localized related-party question.

    Raises:
        None.
    """

    return RELATED_PARTY_QUESTION_BG if (language or "").lower() == "bg" else RELATED_PARTY_QUESTION
