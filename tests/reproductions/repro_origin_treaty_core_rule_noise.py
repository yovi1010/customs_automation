"""Reproduce noisy origin treaty core-rule classification."""

from pathlib import Path

from customs_assistant.core.content.origin_treaties import (
    classify_core_rule_type,
    normalize_extracted_origin_treaties,
)


def test_core_rule_classifier_ignores_generic_non_origin_terms() -> None:
    """Generic legal text should not be classified as origin core rules."""

    assert (
        classify_core_rule_type(
            None,
            "Technical certificates",
            "The authority shall issue cryptographic material for tachograph certificate policy.",
        )
        == "other"
    )
    assert (
        classify_core_rule_type(
            None,
            "Small arms",
            "The Parties recognise the excessive accumulation of small arms.",
        )
        == "other"
    )
    assert (
        classify_core_rule_type(
            None,
            "Supplementary information",
            "The authority may request information if the file is insufficient.",
        )
        == "other"
    )
    assert (
        classify_core_rule_type(
            None,
            "Customs enforcement",
            "Goods under customs control may be detained by the customs authority.",
        )
        == "other"
    )


def test_uk_eu_profile_excludes_non_origin_articles_from_core_rules(
    tmp_path: Path,
) -> None:
    """Full EU-UK source captures should not turn unrelated articles into core rules."""

    source = tmp_path / "uk-eu-noisy.html"
    source.write_text(
        """
        <!doctype html>
        <html><body>
          <p class="oj-ti-art" id="transport-noise">Article 8</p>
          <p class="oj-sti-art">Proof of compliance</p>
          <p class="oj-normal">Vehicles covered by it shall carry proof of compliance.</p>

          <p class="oj-ti-art" id="cumulation-noise">Article 347</p>
          <p class="oj-sti-art">Small arms and light weapons</p>
          <p class="oj-normal">The Parties recognise the excessive accumulation of small arms.</p>

          <p class="oj-ti-art" id="uk-proof">Article 54</p>
          <p class="oj-sti-art">Claim for preferential tariff treatment</p>
          <p class="oj-normal">A claim shall be based on a statement on origin or importer's knowledge.</p>

          <p class="oj-ti-art" id="uk-transport">Article 53</p>
          <p class="oj-sti-art">Non-alteration</p>
          <p class="oj-normal">The originating product shall not be altered in a third country.</p>
        </body></html>
        """,
        encoding="utf-8",
    )

    result = normalize_extracted_origin_treaties(
        [source],
        corpus_version="repro-origin-treaty-noise",
        parser_profile="uk-eu",
    )

    treaty = result.records[0]
    titles_by_type = {
        rule.rule_type: rule.title
        for rule in treaty.core_rules
        if rule.rule_type in {"proof_requirements", "direct_transport", "cumulation"}
    }

    assert titles_by_type["proof_requirements"] == "Claim for preferential tariff treatment"
    assert titles_by_type["direct_transport"] == "Non-alteration"
    assert "cumulation" not in titles_by_type
    assert all(rule.citation_anchor != "transport-noise" for rule in treaty.core_rules)
    assert all(rule.citation_anchor != "cumulation-noise" for rule in treaty.core_rules)
