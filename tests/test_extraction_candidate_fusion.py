"""EXTRACT-005 deterministic invoice-candidate fusion tests."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
    exclude_proven_non_goods_candidates,
    fuse_invoice_line_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION,
    ExtractionRowInventoryItem,
    GoodsLineCandidate,
    InvoiceLineCandidateBatch,
    InvoiceLineCandidateFusionResult,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import ExactCustomsNumber

_DOCUMENT_ID = "doc-fusion-1"
_SEGMENT_ID = "segment-invoice-1"


def test_unique_printed_row_disambiguates_repeated_schema_proposals() -> None:
    """Header-table coordinates must not multiply one uniquely printed goods row."""
    excerpt = "Synthetic polymer grade Z | 4 PCS | EUR 5.00 | EUR 20.00"
    candidates = [_candidate("Synthetic polymer grade Z", row_number=row, quantity=Decimal(4),
                             unit_price=Decimal(5), value=Decimal(20), table_id=table)
                  for row, table in [(1, "header-form"), (6, "header-form"), (47, "split-form")]]
    for candidate in candidates:
        candidate.provenance[0].excerpt = excerpt
    batches = [_batch("schema_agent", "schema", candidates[:2]),
               _batch("deterministic", "split_form", candidates[2:])]
    unique = fuse_invoice_line_candidates(batches, document_id=_DOCUMENT_ID, segment_id=_SEGMENT_ID,
                                         source_text="Invoice header\n" + excerpt + "\nTotal EUR 20.00")
    assert len(unique.candidates) == 1
    repeated = fuse_invoice_line_candidates(batches, document_id=_DOCUMENT_ID, segment_id=_SEGMENT_ID,
                                           source_text=excerpt + "\n" + excerpt)
    assert len(repeated.candidates) >= 2
    unknown = fuse_invoice_line_candidates(batches, document_id=_DOCUMENT_ID, segment_id=_SEGMENT_ID)
    assert len(unknown.candidates) >= 2


def test_partial_layout_and_two_agent_rows_fuse_to_two_source_rows() -> None:
    """A partial layout observation must enrich, not duplicate, its agent row."""

    result = _fuse(
        [
            _batch(
                "layout",
                "layout_schema_line_items",
                [
                    _candidate(
                        "Polymer grade A",
                        row_number=1,
                        quantity=None,
                        unit_price=None,
                        value=Decimal("10.00"),
                    )
                ],
            ),
            _batch(
                "schema_agent",
                "schema_agent",
                [
                    _candidate(
                        "Polymer grade A",
                        row_number=1,
                        quantity=Decimal("2"),
                        unit_price=Decimal("5.00"),
                        value=Decimal("10.00"),
                    ),
                    _candidate(
                        "Polymer grade B",
                        row_number=2,
                        quantity=Decimal("3"),
                        unit_price=Decimal("7.00"),
                        value=Decimal("21.00"),
                    ),
                ],
            ),
        ]
    )

    assert [candidate.description for candidate in result.candidates] == [
        "Polymer grade A",
        "Polymer grade B",
    ]
    assert len(result.candidates) == 2
    first = result.candidates[0]
    assert first.exact_quantity is not None
    assert first.exact_quantity.value == Decimal("2")
    assert first.exact_unit_price is not None
    assert first.exact_unit_price.value == Decimal("5.00")
    assert first.exact_unit_price.raw_token == "5.00"
    assert first.exact_value is not None
    assert first.exact_value.value == Decimal("10.00")
    assert first.exact_value.raw_token == "10.00"
    assert any(
        diagnostic.action == "merged"
        and diagnostic.input_candidate_ids
        and diagnostic.output_candidate_ids
        for diagnostic in result.merge_diagnostics
    )


def test_proven_credit_row_candidate_is_removed_before_fusion() -> None:
    """An excluded credit row cannot re-enter the goods candidate set."""

    adjustment_candidate = _candidate(
        "Credit note",
        row_number=3,
        quantity=None,
        unit_price=None,
        value=Decimal("-118.80"),
    )
    adjustment_candidate.observation_ids = ["obs-credit-row"]
    inventory = ExtractionRowInventoryItem(
        source_row_id="source-row-credit",
        source_sequence=3,
        source_observation_ids=("obs-credit-row",),
        disposition="excluded",
        reason_codes=("credit_row",),
        disposition_proof_origin="deterministic_source_semantics",
        disposition_proof_version=DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION,
    )
    source_batch = _batch(
        "layout",
        "layout_schema_line_items",
        [adjustment_candidate],
    )
    legacy_fusion = fuse_invoice_line_candidates(
        [source_batch],
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
    )
    assert len(legacy_fusion.candidates) == 1

    filtered = exclude_proven_non_goods_candidates(
        [source_batch],
        [inventory],
    )

    assert filtered[0].candidates == []
    assert inventory.disposition == "excluded"
    assert inventory.reason_codes == ("credit_row",)


def test_identical_descriptions_on_different_source_rows_remain_distinct() -> None:
    """Description equality cannot collapse two positioned invoice rows."""

    result = _fuse(
        [
            _batch(
                "layout",
                "layout_schema_line_items",
                [
                    _candidate(
                        "Soap noodles",
                        row_number=1,
                        quantity=Decimal("10"),
                        unit_price=Decimal("1.00"),
                        value=Decimal("10.00"),
                    ),
                    _candidate(
                        "Soap noodles",
                        row_number=2,
                        quantity=Decimal("10"),
                        unit_price=Decimal("1.00"),
                        value=Decimal("10.00"),
                    ),
                ],
            )
        ]
    )

    assert len(result.candidates) == 2
    assert [candidate.description for candidate in result.candidates] == [
        "Soap noodles",
        "Soap noodles",
    ]
    assert len({candidate.candidate_id for candidate in result.candidates}) == 2


def test_identical_positioned_rows_across_pages_and_tables_remain_distinct() -> None:
    """Secondary material equality cannot override conflicting source scope."""

    common = {
        "description": "Soap noodles",
        "row_number": 1,
        "quantity": Decimal("10"),
        "unit_price": Decimal("1.00"),
        "value": Decimal("10.00"),
    }
    result = _fuse(
        [
            _batch(
                "layout",
                "layout_schema_line_items",
                [_candidate(**common, page_number=1, table_id="table-a")],
            ),
            _batch(
                "schema_agent",
                "schema_agent",
                [_candidate(**common, page_number=1, table_id="table-b")],
            ),
            _batch(
                "deterministic",
                "html_ocr_table",
                [_candidate(**common, page_number=2, table_id="table-a")],
            ),
        ]
    )

    assert len(result.candidates) == 3
    assert len({candidate.candidate_id for candidate in result.candidates}) == 3
    assert not result.candidate_alternatives


def test_unpositioned_material_pairing_respects_document_page_and_table_scope() -> None:
    """Material equality cannot bridge contradictory non-row source scope."""

    document_rows = []
    for source_kind, strategy_name, source_document_id in (
        ("layout", "layout_schema_line_items", "doc-a"),
        ("schema_agent", "schema_agent", "doc-b"),
    ):
        document_rows.append(
            _batch(
                source_kind,
                strategy_name,
                [
                    GoodsLineCandidate(
                        description="Same unpositioned goods",
                        value=10.0,
                        currency="EUR",
                        provenance=[
                            EvidenceProvenance(
                                source_document_id=source_document_id,
                            )
                        ],
                    )
                ],
            )
        )
    by_document = _fuse(document_rows)
    assert len(by_document.candidates) == 2

    page_rows = []
    for source_kind, strategy_name, page_number, table_id in (
        ("layout", "layout_schema_line_items", 1, "table-a"),
        ("schema_agent", "schema_agent", 2, "table-a"),
        ("deterministic", "plain_row", 1, "table-b"),
    ):
        page_rows.append(
            _batch(
                source_kind,
                strategy_name,
                [
                    GoodsLineCandidate(
                        description="Same page-level goods",
                        value=10.0,
                        currency="EUR",
                        provenance=[
                            EvidenceProvenance(
                                source_document_id="doc-shared",
                                page_number=page_number,
                                table_id=table_id,
                            )
                        ],
                    )
                ],
            )
        )
    by_page_and_table = _fuse(page_rows)
    assert len(by_page_and_table.candidates) == 3


def test_explicit_alias_rejects_contradictory_document_and_page_scope() -> None:
    """A stale alias cannot override primary physical source identity."""

    candidates = [
        _candidate(
            "Aliased goods",
            row_number=1,
            quantity=Decimal("1"),
            unit_price=Decimal("10.00"),
            value=Decimal("10.00"),
            page_number=1,
        )
        for _ in range(3)
    ]
    candidates[0].provenance[0].source_document_id = "doc-a"
    candidates[1].provenance[0].source_document_id = "doc-b"
    candidates[2].provenance[0].source_document_id = "doc-a"
    candidates[2].provenance[0].page_id = "page-2"
    candidates[2].provenance[0].page_number = 2
    result = _fuse(
        [
            _batch(
                "layout",
                "layout_schema_line_items",
                [candidates[0]],
                aliases=["shared-stale-alias"],
            ),
            _batch(
                "schema_agent",
                "schema_agent",
                [candidates[1]],
                aliases=["shared-stale-alias"],
            ),
            _batch(
                "deterministic",
                "plain_row",
                [candidates[2]],
                aliases=["shared-stale-alias"],
            ),
        ]
    )

    assert len(result.candidates) == 3


def test_explicit_alias_rejects_mixed_id_and_filename_contradiction() -> None:
    """Mixed identity representations cannot bypass document scope checks."""

    left = _candidate(
        "Aliased goods",
        row_number=1,
        quantity=Decimal("1"),
        unit_price=Decimal("10.00"),
        value=Decimal("10.00"),
    )
    right = left.model_copy(deep=True)
    left.provenance[0].source_document_id = "doc-a"
    left.provenance[0].source_document = "a.pdf"
    right.provenance[0].source_document_id = ""
    right.provenance[0].source_document = "b.pdf"

    result = _fuse(
        [
            _batch(
                "layout",
                "layout_schema_line_items",
                [left],
                aliases=["mixed-stale-alias"],
            ),
            _batch(
                "schema_agent",
                "schema_agent",
                [right],
                aliases=["mixed-stale-alias"],
            ),
        ]
    )

    assert len(result.candidates) == 2


def test_similar_descriptions_on_distinct_rows_are_not_fuzzy_merged() -> None:
    """Near-matching descriptions cannot replace physical row identity."""

    result = _fuse(
        [
            _batch(
                "schema_agent",
                "schema_agent",
                [
                    _candidate(
                        "Soap noodles grade A",
                        row_number=1,
                        quantity=Decimal("10"),
                        unit_price=Decimal("1.00"),
                        value=Decimal("10.00"),
                    ),
                    _candidate(
                        "Soap noodles grade B",
                        row_number=2,
                        quantity=Decimal("10"),
                        unit_price=Decimal("1.00"),
                        value=Decimal("10.00"),
                    ),
                ],
            )
        ]
    )

    assert [candidate.description for candidate in result.candidates] == [
        "Soap noodles grade A",
        "Soap noodles grade B",
    ]


def test_same_source_material_conflict_keeps_selected_and_review_alternative() -> None:
    """An agent conflict must remain visible and never overwrite layout silently."""

    result = _fuse(
        [
            _batch(
                "layout",
                "layout_schema_line_items",
                [
                    _candidate(
                        "Copper fittings",
                        row_number=1,
                        quantity=Decimal("2"),
                        unit_price=Decimal("5.00"),
                        value=Decimal("10.00"),
                    )
                ],
            ),
            _batch(
                "schema_agent",
                "schema_agent",
                [
                    _candidate(
                        "Copper fittings",
                        row_number=1,
                        quantity=Decimal("3"),
                        unit_price=Decimal("5.00"),
                        value=Decimal("15.00"),
                    )
                ],
            ),
        ]
    )

    assert len(result.candidates) == 1
    selected = result.candidates[0]
    assert selected.exact_quantity is not None
    assert selected.exact_quantity.value == Decimal("2")
    assert selected.exact_value is not None
    assert selected.exact_value.value == Decimal("10.00")
    assert selected.requires_confirmation is True
    assert len(result.candidate_alternatives) == 1
    alternative = result.candidate_alternatives[0]
    assert alternative.alternative_id
    assert alternative.selected_candidate_id == selected.candidate_id
    assert alternative.input_candidate_id
    assert alternative.candidate.requires_confirmation is True
    assert alternative.candidate.exact_quantity is not None
    assert alternative.candidate.exact_quantity.value == Decimal("3")
    assert alternative.candidate.exact_value is not None
    assert alternative.candidate.exact_value.value == Decimal("15.00")
    assert set(alternative.conflicting_fields) == {"quantity", "value"}
    assert alternative.reason_code == "candidate_material_conflict"
    diagnostic = next(
        item
        for item in result.merge_diagnostics
        if item.action == "unresolved_conflict"
    )
    assert diagnostic.input_candidate_ids
    assert diagnostic.output_candidate_ids
    assert set(diagnostic.conflict_fields) == {"quantity", "value"}
    assert "candidate_material_conflict" in result.unresolved_gap_codes


def test_late_complementary_merge_updates_alternative_conflict_fields() -> None:
    """Alternatives describe every conflict against the final selected row."""

    selected = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=None,
        unit_price=None,
        value=Decimal("10.00"),
    )
    early_alternative = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=Decimal("3"),
        unit_price=None,
        value=Decimal("15.00"),
    )
    late_merge = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=Decimal("2"),
        unit_price=None,
        value=Decimal("10.00"),
    )

    result = _fuse(
        [
            _batch("layout", "layout_schema_line_items", [selected]),
            _batch("schema_agent", "a_alt", [early_alternative]),
            _batch("schema_agent", "z_merge", [late_merge]),
        ]
    )

    assert result.candidates[0].exact_quantity is not None
    assert result.candidates[0].exact_quantity.value == Decimal("2")
    assert result.candidate_alternatives[0].conflicting_fields == (
        "quantity",
        "value",
    )
    diagnostic = next(
        item
        for item in result.merge_diagnostics
        if item.action == "unresolved_conflict"
    )
    assert diagnostic.conflict_fields == ("quantity", "value")
    assert len(diagnostic.input_candidate_ids) == 3


def test_equivalent_same_source_proposals_are_deduped_with_linked_ids() -> None:
    """Equivalent representations of one source row retain an audit decision."""

    candidate = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=Decimal("2"),
        unit_price=Decimal("5.00"),
        value=Decimal("10.00"),
    )
    result = _fuse(
        [
            _batch("layout", "layout_schema_line_items", [candidate]),
            _batch("schema_agent", "schema_agent", [candidate]),
        ]
    )

    assert len(result.candidates) == 1
    diagnostic = next(
        item for item in result.merge_diagnostics if item.action == "deduped"
    )
    assert len(diagnostic.input_candidate_ids) == 2
    assert diagnostic.output_candidate_ids == (
        result.candidates[0].candidate_id,
    )
    assert diagnostic.fusion_policy_version == result.fusion_policy_version


def test_equal_economic_numbers_with_different_scale_are_not_conflicts() -> None:
    """Printed precision metadata cannot create a false economic disagreement."""

    deterministic = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=Decimal("2.00"),
        unit_price=Decimal("5.00"),
        value=Decimal("10.00"),
    )
    layout = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=Decimal("2.0"),
        unit_price=Decimal("5.0"),
        value=Decimal("10.0"),
    )
    assert layout.exact_unit_price is not None
    assert layout.exact_value is not None
    layout.exact_unit_price = layout.exact_unit_price.model_copy(
        update={"currency": None}
    )
    layout.exact_value = layout.exact_value.model_copy(update={"currency": None})

    result = _fuse(
        [
            _batch("deterministic", "html_ocr_table", [deterministic]),
            _batch("layout", "layout_schema_line_items", [layout]),
        ]
    )

    assert len(result.candidates) == 1
    assert not result.candidate_alternatives
    assert "candidate_material_conflict" not in result.unresolved_gap_codes
    assert any(
        diagnostic.action == "deduped"
        for diagnostic in result.merge_diagnostics
    )


def test_exact_number_currency_disagreement_is_a_material_conflict() -> None:
    """Exact-number currency cannot be ignored when row currency is blank."""

    eur = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=Decimal("2"),
        unit_price=Decimal("5.00"),
        value=Decimal("10.00"),
    )
    usd = eur.model_copy(deep=True)
    eur.currency = ""
    usd.currency = ""
    assert eur.exact_unit_price is not None
    assert eur.exact_value is not None
    assert usd.exact_unit_price is not None
    assert usd.exact_value is not None
    eur.exact_unit_price = eur.exact_unit_price.model_copy(
        update={"currency": "EUR"}
    )
    eur.exact_value = eur.exact_value.model_copy(update={"currency": "EUR"})
    usd.exact_unit_price = usd.exact_unit_price.model_copy(
        update={"currency": "USD"}
    )
    usd.exact_value = usd.exact_value.model_copy(update={"currency": "USD"})

    result = _fuse(
        [
            _batch("layout", "layout_schema_line_items", [eur]),
            _batch("schema_agent", "schema_agent", [usd]),
        ]
    )

    assert len(result.candidates) == 1
    assert len(result.candidate_alternatives) == 1
    assert result.candidate_alternatives[0].conflicting_fields == ("currency",)


def test_quantity_currency_metadata_is_not_monetary_currency_evidence() -> None:
    """Malformed legacy quantity metadata cannot invent a row currency."""

    left = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=Decimal("2"),
        unit_price=Decimal("5.00"),
        value=Decimal("10.00"),
    )
    right = left.model_copy(deep=True)
    left.currency = ""
    right.currency = ""
    assert left.exact_quantity is not None
    assert right.exact_quantity is not None
    assert left.exact_unit_price is not None
    assert right.exact_unit_price is not None
    assert left.exact_value is not None
    assert right.exact_value is not None
    left.exact_quantity = left.exact_quantity.model_copy(
        update={"currency": "EUR"}
    )
    right.exact_quantity = right.exact_quantity.model_copy(
        update={"currency": "USD"}
    )
    for candidate in (left, right):
        candidate.exact_unit_price = candidate.exact_unit_price.model_copy(
            update={"currency": None}
        )
        candidate.exact_value = candidate.exact_value.model_copy(
            update={"currency": None}
        )

    result = _fuse(
        [
            _batch("layout", "layout_schema_line_items", [left]),
            _batch("schema_agent", "schema_agent", [right]),
        ]
    )

    assert not result.candidate_alternatives


def test_persisted_raw_inputs_replay_without_new_fusion_decisions() -> None:
    """Canonical replay must reproduce equivalent and conflicting decisions."""

    for schema_value in (Decimal("10.00"), Decimal("11.00")):
        layout = _candidate(
            "Replay goods",
            row_number=1,
            quantity=Decimal("2"),
            unit_price=Decimal("5.00"),
            value=Decimal("10.00"),
        )
        schema = _candidate(
            "Replay goods",
            row_number=1,
            quantity=Decimal("2"),
            unit_price=Decimal("5.00"),
            value=schema_value,
        )
        initial = _fuse(
            [
                _batch("layout", "layout_schema_line_items", [layout]),
                _batch("schema_agent", "schema_agent", [schema]),
            ]
        )
        replay = _fuse(
            [
                InvoiceLineCandidateBatch(
                    source_kind=item.source_kind,
                    strategy_name=item.strategy_name,
                    candidates=[item.candidate.model_copy(deep=True)],
                    candidate_identity_aliases=[
                        item.source_identity_alias_id
                    ],
                )
                for item in initial.fusion_inputs
            ]
        )

        assert replay.model_dump(mode="json") == initial.model_dump(mode="json")


def test_metric_ton_decimal_quantity_duplicate_is_reconciled() -> None:
    """A schema 1000x quantity parse must not create a second invoice row."""

    result = _fuse(
        [
            _batch(
                "deterministic",
                "html_ocr_table",
                [
                    _candidate(
                        "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                        row_number=4,
                        quantity=Decimal("23.375"),
                        unit="MT",
                        unit_price=Decimal("1100.00"),
                        value=Decimal("25712.50"),
                    )
                ],
            ),
            _batch(
                "schema_agent",
                "schema_agent",
                [
                    _candidate(
                        "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                        row_number=44,
                        quantity=Decimal("23375"),
                        unit="MT",
                        unit_price=Decimal("1100.00"),
                        value=Decimal("25712.50"),
                    )
                ],
            ),
        ]
    )

    assert len(result.candidates) == 1
    assert result.candidates[0].exact_quantity is not None
    assert result.candidates[0].exact_quantity.value == Decimal("23.375")
    assert not result.candidate_alternatives
    assert any(diagnostic.action == "deduped" for diagnostic in result.merge_diagnostics)


def test_same_printed_row_with_different_parser_tables_is_fused() -> None:
    """Schema and split-form representations retain one row and a merge audit."""
    first = _candidate("Synthetic resin", row_number=6, quantity=Decimal("12.5"),
                       unit="MT", unit_price=Decimal("100"), value=Decimal("1250"))
    first.provenance[0].excerpt = "Synthetic resin | 12.5 MT | 1250 EUR"
    second = first.model_copy(deep=True)
    second.provenance[0].table_id = "split-form-invoice-lines"
    second.provenance[0].row_number = None
    second.provenance[0].line_number = 47
    second.provenance[0].cell_ids = []
    batches = [_batch("schema_agent", "schema_agent", [first]),
               _batch("deterministic", "label_value_split_form", [second])]
    result = _fuse(batches)
    assert len(result.candidates) == 1
    assert any(d.action == "deduped" for d in result.merge_diagnostics)
    assert result == _fuse(list(reversed(batches)))


def test_unpositioned_duplicate_input_ids_receive_unique_output_ids() -> None:
    """Untrusted proposal IDs cannot create duplicate selected-row identity."""

    result = _fuse(
        [
            _batch(
                "schema_agent",
                "schema_agent",
                [
                    GoodsLineCandidate(
                        candidate_id="candidate-untrusted-duplicate",
                        description="Unpositioned goods A",
                    ),
                    GoodsLineCandidate(
                        candidate_id="candidate-untrusted-duplicate",
                        description="Unpositioned goods B",
                    ),
                ],
            )
        ]
    )

    selected_ids = [candidate.candidate_id for candidate in result.candidates]
    assert len(selected_ids) == 2
    assert len(set(selected_ids)) == 2
    assert {
        output_id
        for item in result.fusion_inputs
        for output_id in item.output_candidate_ids
    } == set(selected_ids)


def test_fusion_output_and_diagnostics_are_order_invariant() -> None:
    """Strategy and candidate arrival order must not affect persisted fusion."""

    layout_rows = [
        _candidate(
            "Goods A",
            row_number=1,
            quantity=Decimal("2"),
            unit_price=Decimal("5.00"),
            value=Decimal("10.00"),
        ),
        _candidate(
            "Goods B",
            row_number=2,
            quantity=Decimal("3"),
            unit_price=Decimal("7.00"),
            value=Decimal("21.00"),
        ),
    ]
    agent_rows = [
        _candidate(
            "Goods A",
            row_number=1,
            quantity=Decimal("2"),
            unit_price=Decimal("5.00"),
            value=Decimal("10.00"),
        ),
        _candidate(
            "Goods B",
            row_number=2,
            quantity=Decimal("3"),
            unit_price=Decimal("7.00"),
            value=Decimal("21.00"),
        ),
    ]
    forward = _fuse(
        [
            _batch("layout", "layout_schema_line_items", layout_rows),
            _batch("schema_agent", "schema_agent", agent_rows),
        ]
    )
    shuffled = _fuse(
        [
            _batch("schema_agent", "schema_agent", list(reversed(agent_rows))),
            _batch("layout", "layout_schema_line_items", list(reversed(layout_rows))),
        ]
    )

    assert forward.model_dump(mode="json") == shuffled.model_dump(mode="json")


def test_explicit_alias_fusion_is_order_invariant_and_records_replacement() -> None:
    """Representation aliases remain stable under shuffled batch arrival."""

    prior_ids = [
        "candidate-aaaaaaaaaaaaaaaaaaaaaaaa",
        "candidate-bbbbbbbbbbbbbbbbbbbbbbbb",
    ]
    deterministic_rows = [
        _candidate(
            "Goods A",
            row_number=1,
            quantity=Decimal("2"),
            unit_price=Decimal("5.00"),
            value=Decimal("10.00"),
            table_id="text-lines",
        ),
        _candidate(
            "Goods B",
            row_number=2,
            quantity=Decimal("3"),
            unit_price=Decimal("7.00"),
            value=Decimal("21.00"),
            table_id="text-lines",
        ),
    ]
    for candidate, candidate_id in zip(
        deterministic_rows,
        prior_ids,
        strict=True,
    ):
        candidate.candidate_id = candidate_id
    layout_rows = [
        _candidate(
            "Goods A",
            row_number=11,
            quantity=Decimal("2"),
            unit_price=Decimal("5.00"),
            value=Decimal("10.00"),
            table_id="layout-lines",
        ),
        _candidate(
            "Goods B",
            row_number=12,
            quantity=Decimal("3"),
            unit_price=Decimal("7.00"),
            value=Decimal("21.00"),
            table_id="layout-lines",
        ),
    ]
    forward = _fuse(
        [
            _batch(
                "deterministic",
                "html_ocr_table",
                deterministic_rows,
                aliases=prior_ids,
            ),
            _batch(
                "layout",
                "layout_schema_line_items",
                layout_rows,
                aliases=prior_ids,
            ),
        ]
    )
    shuffled = _fuse(
        [
            _batch(
                "layout",
                "layout_schema_line_items",
                list(reversed(layout_rows)),
                aliases=list(reversed(prior_ids)),
            ),
            _batch(
                "deterministic",
                "html_ocr_table",
                list(reversed(deterministic_rows)),
                aliases=list(reversed(prior_ids)),
            ),
        ]
    )

    assert forward.model_dump(mode="json") == shuffled.model_dump(mode="json")
    replacements = [
        diagnostic
        for diagnostic in forward.merge_diagnostics
        if diagnostic.action == "replaced"
    ]
    assert len(replacements) == 2
    assert all(item.input_candidate_ids for item in replacements)
    assert all(item.output_candidate_ids for item in replacements)


def test_reviewer_proposal_has_explicit_precedence_and_keeps_conflict() -> None:
    """A human proposal wins explicitly while the prior value stays reviewable."""

    deterministic = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=Decimal("2"),
        unit_price=Decimal("5.00"),
        value=Decimal("10.00"),
    )
    reviewer = _candidate(
        "Copper fittings",
        row_number=1,
        quantity=Decimal("3"),
        unit_price=Decimal("5.00"),
        value=Decimal("15.00"),
    )
    result = _fuse(
        [
            _batch("deterministic", "html_ocr_table", [deterministic]),
            _batch("reviewer", "reviewer_correction", [reviewer]),
        ]
    )

    assert result.candidates[0].strategy_name == "reviewer_correction"
    assert result.candidates[0].exact_quantity is not None
    assert result.candidates[0].exact_quantity.value == Decimal("3")
    assert len(result.candidate_alternatives) == 1
    assert result.candidate_alternatives[0].candidate.exact_quantity is not None
    assert (
        result.candidate_alternatives[0].candidate.exact_quantity.value
        == Decimal("2")
    )


def test_failed_strategy_does_not_erase_other_strategy_candidates() -> None:
    """A failed agent batch remains diagnostic while layout rows survive."""

    result = _fuse(
        [
            _batch(
                "schema_agent",
                "schema_agent",
                [],
                status="failed",
                reason="provider_failed",
            ),
            _batch(
                "layout",
                "layout_schema_line_items",
                [
                    _candidate(
                        "Recovered goods",
                        row_number=1,
                        quantity=Decimal("4"),
                        unit_price=Decimal("2.50"),
                        value=Decimal("10.00"),
                    )
                ],
            ),
        ]
    )

    assert [candidate.description for candidate in result.candidates] == [
        "Recovered goods"
    ]
    assert list(result.failed_strategy_names) == ["schema_agent"]
    assert "strategy_failed:schema_agent" in result.unresolved_gap_codes


def test_fusion_requires_authoritative_coverage_recomputation() -> None:
    """Fusion returns candidates but cannot declare extraction completeness."""

    result = _fuse(
        [
            _batch(
                "layout",
                "layout_schema_line_items",
                [
                    _candidate(
                        "Complete-looking goods",
                        row_number=1,
                        quantity=Decimal("1"),
                        unit_price=Decimal("10.00"),
                        value=Decimal("10.00"),
                    )
                ],
            )
        ]
    )

    assert result.coverage_recompute_required is True
    assert result.fusion_policy_version


def _fuse(
    batches: list[InvoiceLineCandidateBatch],
) -> InvoiceLineCandidateFusionResult:
    """Fuse synthetic batches through the public EXTRACT-005 seam."""

    return fuse_invoice_line_candidates(
        batches,
        document_id=_DOCUMENT_ID,
        segment_id=_SEGMENT_ID,
    )


def _batch(
    source_kind: str,
    strategy_name: str,
    candidates: list[GoodsLineCandidate],
    *,
    status: str = "available",
    reason: str = "",
    aliases: list[str] | None = None,
) -> InvoiceLineCandidateBatch:
    """Build one sanitized fusion input batch."""

    return InvoiceLineCandidateBatch(
        source_kind=source_kind,
        strategy_name=strategy_name,
        candidates=[candidate.model_copy(deep=True) for candidate in candidates],
        candidate_identity_aliases=list(aliases or []),
        status=status,
        reason=reason,
    )


def _candidate(
    description: str,
    *,
    row_number: int,
    quantity: Decimal | None,
    unit_price: Decimal | None,
    value: Decimal | None,
    unit: str = "PCS",
    page_number: int = 1,
    table_id: str = "invoice-lines",
) -> GoodsLineCandidate:
    """Build a positioned invoice-row candidate with exact material numbers."""

    return GoodsLineCandidate(
        description=description,
        quantity=float(quantity) if quantity is not None else None,
        exact_quantity=_exact(quantity),
        unit=unit,
        unit_price=float(unit_price) if unit_price is not None else None,
        exact_unit_price=_exact(unit_price, currency="EUR"),
        value=float(value) if value is not None else None,
        exact_value=_exact(value, currency="EUR"),
        currency="EUR",
        confidence=0.94,
        provenance=[
            EvidenceProvenance(
                source_document="synthetic_invoice.pdf",
                source_document_id=_DOCUMENT_ID,
                source_segment_id=_SEGMENT_ID,
                source_type="synthetic",
                field_path="goods.description",
                page_id=f"page-{page_number}",
                page_number=page_number,
                table_id=table_id,
                row_number=row_number,
                line_number=row_number + 10,
                cell_ids=[f"r{row_number}-description", f"r{row_number}-amount"],
                confidence=0.94,
            )
        ],
    )


def _exact(
    value: Decimal | None,
    *,
    currency: str | None = None,
) -> ExactCustomsNumber | None:
    """Build one exact synthetic number while retaining printed scale."""

    if value is None:
        return None
    return ExactCustomsNumber.parse(
        format(value, "f"),
        locale="en",
        currency=currency,
    )
