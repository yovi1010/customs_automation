import re

from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    REQUIRED_LANGUAGE_CODES,
    REQUIRED_LINE_ITEM_HEADERS,
    REQUIRED_PARTY_ROLES,
    REQUIRED_TOP_LEVEL_GROUPS,
    SIGNAL_DICTIONARIES,
    compile_alias_pattern,
    group_aliases,
    line_item_aliases,
    match_trade_token,
    party_aliases,
)


def test_every_supported_language_pack_has_required_groups() -> None:
    """Every supported language pack should expose the same logical keys."""

    assert set(SIGNAL_DICTIONARIES) == set(REQUIRED_LANGUAGE_CODES)
    for code, pack in SIGNAL_DICTIONARIES.items():
        assert pack.language == code
        for group in REQUIRED_TOP_LEVEL_GROUPS:
            assert getattr(pack, group), f"{code}.{group} is empty"
        for role in REQUIRED_PARTY_ROLES:
            assert getattr(pack.party_labels, role), f"{code}.party_labels.{role} is empty"
        for header in REQUIRED_LINE_ITEM_HEADERS:
            assert getattr(pack.line_item_headers, header), f"{code}.line_item_headers.{header} is empty"


def test_bulgarian_synonyms_compile_into_safe_regex_fragments() -> None:
    """Bulgarian invoice and line labels should compile and match safely."""

    invoice_pattern = compile_alias_pattern(group_aliases(["bg"], "invoice_heading"))
    assert invoice_pattern.search("Фактура")
    assert invoice_pattern.search("Търговска фактура")

    description_pattern = compile_alias_pattern(line_item_aliases(["bg"], "description"))
    assert description_pattern.search("Описание: Пресни портокали")
    assert description_pattern.search("Описание на стоката")

    for alias in group_aliases(["bg"], "cmr_signals"):
        re.compile(compile_alias_pattern([alias]).pattern)


def test_no_empty_dictionary_groups_from_helpers() -> None:
    """Shared helpers should not return empty groups for supported packs."""

    for code in REQUIRED_LANGUAGE_CODES:
        for group in REQUIRED_TOP_LEVEL_GROUPS:
            assert group_aliases([code], group)
        for role in REQUIRED_PARTY_ROLES:
            assert party_aliases([code], role)
        for header in REQUIRED_LINE_ITEM_HEADERS:
            assert line_item_aliases([code], header)


def test_short_trade_tokens_do_not_match_inside_longer_words() -> None:
    """Shared token helper should protect short aliases from substring hits."""

    assert match_trade_token("CMR consignment note", ["cmr"]) is not None
    assert match_trade_token("C.M.R. consignment note", ["cmr"]) is not None
    assert match_trade_token("bombay routing", ["bom"]) is None
    assert match_trade_token("embolic materials", ["bom"]) is None
    assert match_trade_token("CMRO reference", ["cmr"]) is None
    assert match_trade_token("awesome awb-like text", ["awb"]) is None
