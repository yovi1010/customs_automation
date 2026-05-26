"""Reproduce CA-P1-012 missing separate TARIC additional-code contract."""

from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, TaricAdditionalCode


def main() -> None:
    """Fail until additional TARIC codes are modeled separately from nomenclature codes."""

    additional = TaricAdditionalCode(
        code="A999",
        type="add_cvd",
        measure_id="552",
        description="Exporter-specific anti-dumping additional code",
        required=True,
        conditions=["Manufacturer/exporter must be confirmed"],
    )
    result = ClassificationResult(
        taric_code="7318150000",
        taric_code_formatted="7318.15.00.00",
        description="Threaded fasteners",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="GIR 1 supports heading 7318.",
        additional_codes=[additional],
    )
    if result.taric_code != "7318150000":
        raise AssertionError("10-digit nomenclature code was not kept separate")
    if result.additional_codes[0].code != "A999":
        raise AssertionError("Additional TARIC code was not preserved separately")


if __name__ == "__main__":
    main()
