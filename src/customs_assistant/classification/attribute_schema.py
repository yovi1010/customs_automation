"""Chapter-specific product attribute schemas for classification."""

from enum import StrEnum

from pydantic import BaseModel, Field, field_validator


class AttributeRequirement(StrEnum):
    """Requirement level for a classification attribute."""

    REQUIRED = "required"
    CONDITIONAL = "conditional"
    HELPFUL = "helpful"


class AttributeValueKind(StrEnum):
    """Expected value shape for a classification attribute."""

    BOOLEAN = "boolean"
    CATEGORY = "category"
    DECIMAL = "decimal"
    INTEGER = "integer"
    PERCENTAGE = "percentage"
    TEXT = "text"


class ClassificationAttribute(BaseModel):
    """A product attribute needed to resolve a classification decision.

    Args:
        key: Stable machine-readable attribute identifier.
        label: Human-readable label for the attribute.
        value_kind: Expected value shape.
        requirement: Whether the attribute is required, conditional, or helpful.
        prompt: Short collection prompt that can be shown to operators or LLMs.
        examples: Example values for operator guidance.
        applies_when: Optional condition explaining when the attribute matters.

    Returns:
        ClassificationAttribute: Validated attribute definition.

    Raises:
        pydantic.ValidationError: If required fields are missing or invalid.
    """

    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    value_kind: AttributeValueKind
    requirement: AttributeRequirement = AttributeRequirement.REQUIRED
    prompt: str = Field(min_length=1)
    examples: tuple[str, ...] = Field(default_factory=tuple)
    applies_when: str | None = None


class ChapterAttributeSchema(BaseModel):
    """Attribute schema for one TARIC chapter or chapter group.

    Args:
        schema_id: Stable schema identifier.
        title: Human-readable schema title.
        chapters: TARIC chapters covered by the schema.
        category: Broad product category covered by the schema.
        attributes: Attributes to collect for reliable classification.
        notes: Optional collection guidance.

    Returns:
        ChapterAttributeSchema: Validated chapter attribute schema.

    Raises:
        pydantic.ValidationError: If chapters or attributes are invalid.
    """

    schema_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    chapters: tuple[str, ...] = Field(min_length=1)
    category: str = Field(min_length=1)
    attributes: tuple[ClassificationAttribute, ...] = Field(min_length=1)
    notes: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("chapters")
    @classmethod
    def _validate_chapters(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Validate that chapter identifiers are normalized two-digit codes.

        Args:
            value: Chapter values supplied to the schema.

        Returns:
            Tuple of normalized chapter codes.

        Raises:
            ValueError: If any chapter is outside the TARIC 01-97 range.
        """
        normalized: list[str] = []
        for chapter in value:
            digits = chapter.strip()
            if not digits.isdigit():
                raise ValueError("chapter must contain only digits")
            normalized_chapter = digits.zfill(2)
            if not 1 <= int(normalized_chapter) <= 97:
                raise ValueError("chapter must be between 01 and 97")
            normalized.append(normalized_chapter)
        return tuple(normalized)


class ChapterAttributeSchemaMatch(BaseModel):
    """Resolved schema for a requested chapter.

    Args:
        chapter: Requested chapter as a two-digit code.
        attribute_schema: Attribute schema selected for the chapter.
        is_fallback: Whether the generic fallback schema was used.

    Returns:
        ChapterAttributeSchemaMatch: Validated schema match.

    Raises:
        pydantic.ValidationError: If match data is invalid.
    """

    chapter: str = Field(pattern=r"^\d{2}$")
    attribute_schema: ChapterAttributeSchema
    is_fallback: bool = False


def _attr(
    key: str,
    label: str,
    value_kind: AttributeValueKind,
    prompt: str,
    *,
    requirement: AttributeRequirement = AttributeRequirement.REQUIRED,
    examples: tuple[str, ...] = (),
    applies_when: str | None = None,
) -> ClassificationAttribute:
    """Create a reusable attribute definition.

    Args:
        key: Stable machine-readable attribute identifier.
        label: Human-readable label.
        value_kind: Expected value shape.
        prompt: Collection prompt.
        requirement: Requirement level.
        examples: Example values.
        applies_when: Optional applicability condition.

    Returns:
        Validated classification attribute.

    Raises:
        pydantic.ValidationError: If the attribute is invalid.
    """
    return ClassificationAttribute(
        key=key,
        label=label,
        value_kind=value_kind,
        requirement=requirement,
        prompt=prompt,
        examples=examples,
        applies_when=applies_when,
    )


GENERIC_SCHEMA = ChapterAttributeSchema(
    schema_id="generic-product",
    title="Generic product classification attributes",
    chapters=tuple(f"{chapter:02d}" for chapter in range(1, 98)),
    category="generic",
    attributes=(
        _attr(
            "primary_material",
            "Primary material",
            AttributeValueKind.TEXT,
            "What material or substance gives the product its essential character?",
            examples=("cotton", "stainless steel", "polypropylene"),
        ),
        _attr(
            "function",
            "Function",
            AttributeValueKind.TEXT,
            "What does the product do or what is it used for?",
            examples=("retail garment", "industrial pump", "food preparation"),
        ),
        _attr(
            "composition",
            "Composition",
            AttributeValueKind.TEXT,
            "List the material or ingredient composition, including percentages when known.",
            requirement=AttributeRequirement.CONDITIONAL,
            examples=("80% cotton / 20% polyester", "sugar 12%, cocoa 30%"),
        ),
        _attr(
            "condition_or_processing",
            "Condition or processing",
            AttributeValueKind.TEXT,
            "Describe whether the goods are fresh, frozen, prepared, assembled, unfinished, or otherwise processed.",
            requirement=AttributeRequirement.CONDITIONAL,
            examples=("frozen", "unassembled", "roasted", "sterile packed"),
        ),
        _attr(
            "packaging",
            "Packaging",
            AttributeValueKind.TEXT,
            "How are the goods packed or presented for import?",
            requirement=AttributeRequirement.HELPFUL,
            examples=("retail pack", "bulk cartons", "bottles of 750 ml"),
        ),
    ),
    notes=("Use this fallback when no chapter-specific schema has been curated yet.",),
)


CURATED_CHAPTER_SCHEMAS: tuple[ChapterAttributeSchema, ...] = (
    ChapterAttributeSchema(
        schema_id="food-live-animal-products",
        title="Live animals and animal products",
        chapters=("01", "02", "03", "04", "05"),
        category="food",
        attributes=(
            _attr("species", "Species", AttributeValueKind.TEXT, "What animal species does the product come from?"),
            _attr(
                "cut_or_form",
                "Cut or form",
                AttributeValueKind.TEXT,
                "What cut, form, or anatomical part is being imported?",
                examples=("boneless cuts", "whole fish", "milk powder"),
            ),
            _attr(
                "condition",
                "Condition",
                AttributeValueKind.CATEGORY,
                "Is the product live, fresh, chilled, frozen, dried, salted, smoked, or otherwise preserved?",
            ),
            _attr(
                "processing",
                "Processing",
                AttributeValueKind.TEXT,
                "Describe any cooking, curing, preparation, or preservation beyond simple chilling or freezing.",
                requirement=AttributeRequirement.CONDITIONAL,
            ),
            _attr(
                "packaging",
                "Packaging",
                AttributeValueKind.TEXT,
                "Is it bulk, retail packed, in carcasses, portions, or other packaging?",
                requirement=AttributeRequirement.HELPFUL,
            ),
        ),
    ),
    ChapterAttributeSchema(
        schema_id="prepared-food-beverages-tobacco",
        title="Prepared foods, beverages, alcohol, and tobacco",
        chapters=("16", "17", "18", "19", "20", "21", "22", "24"),
        category="food",
        attributes=(
            _attr(
                "ingredient_composition",
                "Ingredient composition",
                AttributeValueKind.TEXT,
                "What are the ingredients and percentages?",
            ),
            _attr(
                "preparation_method",
                "Preparation method",
                AttributeValueKind.TEXT,
                "How was the product prepared, preserved, cooked, fermented, or concentrated?",
            ),
            _attr(
                "alcohol_strength",
                "Alcohol strength",
                AttributeValueKind.PERCENTAGE,
                "What is the alcoholic strength by volume?",
                requirement=AttributeRequirement.CONDITIONAL,
                examples=("0.0%", "5.2% vol", "40% vol"),
                applies_when="Required for beverages or alcohol-containing preparations.",
            ),
            _attr(
                "sugar_or_cocoa_content",
                "Sugar or cocoa content",
                AttributeValueKind.PERCENTAGE,
                "What is the sugar, cocoa, milk fat, or dry extract content when relevant?",
                requirement=AttributeRequirement.CONDITIONAL,
            ),
            _attr(
                "packaging",
                "Packaging",
                AttributeValueKind.TEXT,
                "State pack size, retail presentation, and container type.",
            ),
        ),
    ),
    ChapterAttributeSchema(
        schema_id="chemicals-pharma-cosmetics",
        title="Chemicals, pharmaceuticals, and cosmetics",
        chapters=("28", "29", "30", "31", "32", "33", "34", "35", "36", "37", "38"),
        category="chemicals",
        attributes=(
            _attr(
                "chemical_identity",
                "Chemical identity",
                AttributeValueKind.TEXT,
                "What is the chemical name, CAS number, or active ingredient?",
            ),
            _attr(
                "purity",
                "Purity or concentration",
                AttributeValueKind.PERCENTAGE,
                "What is the purity, concentration, or active substance strength?",
            ),
            _attr(
                "form",
                "Form",
                AttributeValueKind.TEXT,
                "What is the physical form or dosage form?",
                examples=("powder", "tablet", "solution"),
            ),
            _attr(
                "intended_use",
                "Intended use",
                AttributeValueKind.TEXT,
                "What is the intended use or regulated function?",
            ),
            _attr(
                "retail_or_measured_dose",
                "Retail or measured dose",
                AttributeValueKind.BOOLEAN,
                "Is it put up for retail sale, measured doses, or therapeutic/prophylactic use?",
                requirement=AttributeRequirement.CONDITIONAL,
            ),
        ),
    ),
    ChapterAttributeSchema(
        schema_id="plastics-rubber-leather-paper",
        title="Plastics, rubber, leather, wood, and paper articles",
        chapters=("39", "40", "41", "42", "44", "48", "49"),
        category="material-articles",
        attributes=(
            _attr(
                "material", "Material", AttributeValueKind.TEXT, "What is the exact material or polymer/base substance?"
            ),
            _attr("article_form", "Article form", AttributeValueKind.TEXT, "What is the product form or article type?"),
            _attr(
                "manufacturing_process",
                "Manufacturing process",
                AttributeValueKind.TEXT,
                "How was it made or processed?",
                requirement=AttributeRequirement.HELPFUL,
            ),
            _attr(
                "dimensions",
                "Dimensions",
                AttributeValueKind.TEXT,
                "Provide dimensions, thickness, or sheet/roll format when relevant.",
                requirement=AttributeRequirement.CONDITIONAL,
            ),
            _attr("intended_use", "Intended use", AttributeValueKind.TEXT, "What is the intended use?"),
        ),
    ),
    ChapterAttributeSchema(
        schema_id="textiles-apparel-footwear",
        title="Textiles, apparel, and footwear",
        chapters=(
            "50",
            "51",
            "52",
            "53",
            "54",
            "55",
            "56",
            "57",
            "58",
            "59",
            "60",
            "61",
            "62",
            "63",
            "64",
            "65",
        ),
        category="textiles",
        attributes=(
            _attr(
                "fiber_composition",
                "Fiber composition",
                AttributeValueKind.TEXT,
                "What is the fiber or material composition by percentage?",
            ),
            _attr(
                "construction",
                "Construction",
                AttributeValueKind.CATEGORY,
                "Is the item woven, knitted, crocheted, nonwoven, felt, coated, or laminated?",
            ),
            _attr(
                "garment_type",
                "Garment or article type",
                AttributeValueKind.TEXT,
                "What garment, textile article, or footwear type is it?",
            ),
            _attr(
                "gender_size",
                "Gender and size",
                AttributeValueKind.TEXT,
                "State gender/age presentation and size where relevant.",
                requirement=AttributeRequirement.CONDITIONAL,
                examples=("men's size L", "girls' size 8", "infant"),
                applies_when="Relevant for apparel and footwear chapters.",
            ),
            _attr(
                "intended_use",
                "Intended use",
                AttributeValueKind.TEXT,
                "Is it apparel, industrial textile, household linen, footwear, or accessory?",
            ),
        ),
    ),
    ChapterAttributeSchema(
        schema_id="base-metals-tools",
        title="Base metals and metal articles",
        chapters=("72", "73", "74", "75", "76", "78", "79", "80", "81", "82", "83"),
        category="metals",
        attributes=(
            _attr(
                "metal_composition",
                "Metal composition",
                AttributeValueKind.TEXT,
                "What is the base metal, alloy, and composition?",
            ),
            _attr(
                "article_form",
                "Article form",
                AttributeValueKind.TEXT,
                "What form is imported?",
                examples=("sheet", "pipe", "bolt", "hand tool"),
            ),
            _attr(
                "dimensions",
                "Dimensions",
                AttributeValueKind.TEXT,
                "Provide dimensions, gauge, diameter, or thickness.",
                requirement=AttributeRequirement.CONDITIONAL,
            ),
            _attr("function", "Function", AttributeValueKind.TEXT, "What is the article designed to do?"),
            _attr(
                "processing",
                "Processing",
                AttributeValueKind.TEXT,
                "Describe coating, plating, forging, casting, or further working.",
                requirement=AttributeRequirement.HELPFUL,
            ),
        ),
    ),
    ChapterAttributeSchema(
        schema_id="machinery-electrical-transport",
        title="Machinery, electrical equipment, and transport goods",
        chapters=("84", "85", "86", "87", "88", "89"),
        category="machinery",
        attributes=(
            _attr(
                "function",
                "Function",
                AttributeValueKind.TEXT,
                "What is the machine, equipment, vehicle, or part designed to do?",
            ),
            _attr(
                "power_rating",
                "Power rating",
                AttributeValueKind.TEXT,
                "State electrical power, voltage, engine size, output, or capacity when relevant.",
                requirement=AttributeRequirement.CONDITIONAL,
                examples=("230 V / 1.2 kW", "2.0 L engine", "500 kg/hour"),
            ),
            _attr(
                "standalone_or_part",
                "Standalone or part",
                AttributeValueKind.CATEGORY,
                "Is it a complete item, incomplete item, accessory, spare part, or component?",
            ),
            _attr(
                "technical_specs",
                "Technical specifications",
                AttributeValueKind.TEXT,
                "Provide decisive technical specifications.",
            ),
            _attr("intended_use", "Intended use", AttributeValueKind.TEXT, "Where and how will the item be used?"),
        ),
    ),
    ChapterAttributeSchema(
        schema_id="instruments-furniture-toys-misc",
        title="Instruments, furniture, toys, and miscellaneous articles",
        chapters=("90", "91", "92", "94", "95", "96", "97"),
        category="finished-articles",
        attributes=(
            _attr("function", "Function", AttributeValueKind.TEXT, "What is the article's principal function?"),
            _attr(
                "material",
                "Material",
                AttributeValueKind.TEXT,
                "What materials give the article its essential character?",
            ),
            _attr(
                "technical_or_regulated_features",
                "Technical or regulated features",
                AttributeValueKind.TEXT,
                "List optical, measuring, medical, lighting, toy, sport, or collectible features.",
                requirement=AttributeRequirement.CONDITIONAL,
            ),
            _attr(
                "user_or_setting",
                "User or setting",
                AttributeValueKind.TEXT,
                "Who uses it and in what setting?",
                requirement=AttributeRequirement.HELPFUL,
            ),
            _attr(
                "packaging",
                "Packaging",
                AttributeValueKind.TEXT,
                "How is it packed or presented?",
                requirement=AttributeRequirement.HELPFUL,
            ),
        ),
    ),
)


class AttributeSchemaRegistry:
    """Lookup service for classification attribute schemas.

    Args:
        schemas: Optional curated schema collection to use instead of defaults.
        fallback_schema: Optional fallback schema to use for uncatalogued chapters.

    Raises:
        ValueError: If duplicate curated coverage is configured for a chapter.
    """

    def __init__(
        self,
        schemas: tuple[ChapterAttributeSchema, ...] = CURATED_CHAPTER_SCHEMAS,
        fallback_schema: ChapterAttributeSchema = GENERIC_SCHEMA,
    ) -> None:
        """Initialize chapter schema lookup indexes.

        Args:
            schemas: Curated chapter schemas.
            fallback_schema: Generic schema used when no curated schema exists.

        Raises:
            ValueError: If two curated schemas cover the same chapter.
        """
        self._fallback_schema = fallback_schema
        self._schemas_by_chapter: dict[str, ChapterAttributeSchema] = {}
        for schema in schemas:
            for chapter in schema.chapters:
                if chapter in self._schemas_by_chapter:
                    raise ValueError(f"duplicate schema for chapter {chapter}")
                self._schemas_by_chapter[chapter] = schema

    def get_schema_for_chapter(self, chapter_or_code: str) -> ChapterAttributeSchemaMatch:
        """Return the best attribute schema for a TARIC chapter or code.

        Args:
            chapter_or_code: Chapter, heading, CN, or TARIC code.

        Returns:
            Matched chapter schema and fallback indicator.

        Raises:
            ValueError: If the input does not contain a valid chapter.
        """
        chapter = normalize_chapter(chapter_or_code)
        schema = self._schemas_by_chapter.get(chapter)
        if schema is None:
            return ChapterAttributeSchemaMatch(
                chapter=chapter,
                attribute_schema=self._fallback_schema,
                is_fallback=True,
            )
        return ChapterAttributeSchemaMatch(chapter=chapter, attribute_schema=schema)

    def get_schemas_for_chapters(
        self, chapters_or_codes: list[str] | tuple[str, ...]
    ) -> tuple[ChapterAttributeSchemaMatch, ...]:
        """Return de-duplicated schema matches for multiple chapters or codes.

        Args:
            chapters_or_codes: Chapters, headings, CN codes, or TARIC codes.

        Returns:
            Tuple of schema matches in input order with duplicate chapters removed.

        Raises:
            ValueError: If any input does not contain a valid chapter.
        """
        seen: set[str] = set()
        matches: list[ChapterAttributeSchemaMatch] = []
        for chapter_or_code in chapters_or_codes:
            match = self.get_schema_for_chapter(chapter_or_code)
            if match.chapter in seen:
                continue
            seen.add(match.chapter)
            matches.append(match)
        return tuple(matches)

    def format_schema_context(self, chapters_or_codes: list[str] | tuple[str, ...]) -> str:
        """Format chapter schemas for inclusion in classification context.

        Args:
            chapters_or_codes: Chapters, headings, CN codes, or TARIC codes.

        Returns:
            Markdown checklist of attributes to collect, or an empty string.

        Raises:
            ValueError: If any input does not contain a valid chapter.
        """
        matches = self.get_schemas_for_chapters(chapters_or_codes)
        if not matches:
            return ""

        lines = ["# Product Attribute Checklist"]
        for match in matches:
            fallback_label = " (generic fallback)" if match.is_fallback else ""
            lines.append(f"## Chapter {match.chapter}: {match.attribute_schema.title}{fallback_label}")
            for attribute in match.attribute_schema.attributes:
                applies_when = f" Applies when: {attribute.applies_when}" if attribute.applies_when else ""
                examples = f" Examples: {', '.join(attribute.examples)}." if attribute.examples else ""
                lines.append(
                    "- "
                    f"{attribute.label} [{attribute.requirement.value}, {attribute.value_kind.value}]: "
                    f"{attribute.prompt}{applies_when}{examples}"
                )
            if match.attribute_schema.notes:
                lines.append("Notes: " + " ".join(match.attribute_schema.notes))
        return "\n".join(lines)


def normalize_chapter(chapter_or_code: str) -> str:
    """Normalize a chapter, heading, CN, or TARIC code to a two-digit chapter.

    Args:
        chapter_or_code: Chapter, heading, CN code, or TARIC code.

    Returns:
        Two-digit TARIC chapter code.

    Raises:
        ValueError: If the value does not contain a valid chapter.
    """
    digits = "".join(character for character in chapter_or_code if character.isdigit())
    if len(digits) < 1:
        raise ValueError("chapter or code must contain digits")

    chapter = digits[:2] if len(digits) > 1 else digits.zfill(2)
    if not 1 <= int(chapter) <= 97:
        raise ValueError("chapter must be between 01 and 97")
    return chapter
