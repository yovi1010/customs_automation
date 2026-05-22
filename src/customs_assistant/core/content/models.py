"""Pydantic models for the regulatory content runtime bundle."""

from datetime import date, datetime
from typing import Literal, TypeAlias

from pydantic import BaseModel, Field

ContentMetadataValue: TypeAlias = str | int | float | bool | None | list[object] | dict[str, object]


class ContentManifest(BaseModel):
    """Manifest for a built regulatory content bundle.

    Args:
        corpus_version: Human-readable content corpus version.
        build_timestamp: UTC timestamp when the bundle was built.
        source_checksums: Mapping of source names to SHA-256 checksums.
        schema_version: SQLite schema version for the bundle.
        db_path: Optional path to the runtime SQLite database.
        content_db_schema_version: Explicit runtime DB schema version.
        origin_chunk_count: Number of indexed origin content chunks.
        origin_fts_count: Number of SQLite FTS origin chunk rows.
        origin_vector_index_path: Optional local vector index path.
        origin_vector_index_checksum: Optional checksum for the vector index manifest.
        origin_vector_index_version: Optional vector index version label.
        source_document_count: Number of source documents loaded into the bundle.
        nomenclature_node_count: Number of loaded nomenclature nodes.
        explanatory_note_count: Number of loaded explanatory notes.
        taric_measure_count: Number of loaded TARIC measure rows.
        trade_agreement_count: Number of loaded trade agreement rows.
        row_counts: Runtime SQLite row counts captured at build time.
    """

    corpus_version: str
    build_timestamp: datetime
    source_checksums: dict[str, str] = Field(default_factory=dict)
    schema_version: str = "1"
    db_path: str | None = None
    content_db_schema_version: str | None = None
    origin_chunk_count: int = 0
    origin_fts_count: int = 0
    origin_vector_index_path: str | None = None
    origin_vector_index_checksum: str | None = None
    origin_vector_index_version: str | None = None
    source_document_count: int = 0
    nomenclature_node_count: int = 0
    explanatory_note_count: int = 0
    taric_measure_count: int = 0
    trade_agreement_count: int = 0
    row_counts: dict[str, int] = Field(default_factory=dict)


class AgreementCoverage(BaseModel):
    """Coverage status for a trade agreement in the bundle.

    Args:
        agreement_slug: Canonical agreement slug.
        status: Content coverage status.
        missing_categories: Content categories that are absent or incomplete.
    """

    agreement_slug: str
    status: Literal["full", "partial", "metadata-only", "missing"]
    missing_categories: list[str] = Field(default_factory=list)


class NomenclatureContext(BaseModel):
    """Structured context for an HS/CN/TARIC nomenclature node.

    Args:
        code: HS, CN, or TARIC code.
        level: Nomenclature level such as HS2, HS4, CN8, or TARIC10.
        parent_code: Parent code, when known.
        description: Official description.
        valid_from: First validity date, when known.
        valid_to: Final validity date, when known.
        declarable: Whether the node can be declared.
    """

    code: str
    level: str
    parent_code: str | None = None
    description: str = ""
    valid_from: date | None = None
    valid_to: date | None = None
    declarable: bool = False


class ExplanatoryNote(BaseModel):
    """HS/CN explanatory note linked to a code range.

    Args:
        note_type: Note family, for example HS or CN.
        code_start: First code covered by the note.
        code_end: Last code covered by the note, if it is a range.
        text: Explanatory note text.
        source_document_id: Source document row ID.
        citation_anchor: Stable citation anchor within the source.
    """

    note_type: str
    code_start: str
    code_end: str | None = None
    text: str
    source_document_id: int | None = None
    citation_anchor: str | None = None


class TaricMeasureRecord(BaseModel):
    """Regulatory measure linked to an HS/CN/TARIC code.

    Args:
        code: TARIC or CN code covered by the measure.
        goods_description: Official goods nomenclature description.
        goods_level: Nomenclature level such as CN8 or TARIC10.
        goods_parent_code: Parent goods nomenclature code.
        declarable: Whether the measure's goods code is declarable.
        measure_type: Human-readable measure type label.
        measure_type_id: TARIC measure type ID when known.
        origin_country: Origin country scope when known.
        additional_code: TARIC additional code when required.
        valid_from: First validity date, when known.
        valid_to: Final validity date, when known.
        duty_expression: Raw duty expression text, when available.
        regulation_oj_ref: OJ reference extracted from the source text.
        description: Measure text or note excerpt.
        manufacturer_required: Whether ADD/CVD manufacturer details are required.
        quota_order_number: TARIC quota order number, when applicable.
        document_code: TARIC document or certificate code, when applicable.
        document_type_code: TARIC document type code, when applicable.
        licence_required: Whether the measure requires a licence document.
        geographical_area_id: TARIC geographical area or country code.
        geographical_area_description: Human-readable area or country label.
        additional_code_description: Human-readable additional code or manufacturer label.
        regulation_id: TARIC regulation identifier.
        regulation_url: Source URL for the regulation, when known.
        source_document_id: Source document row ID.
        metadata: Structured source-specific metadata.
    """

    code: str
    goods_description: str | None = None
    goods_level: str | None = None
    goods_parent_code: str | None = None
    declarable: bool | None = None
    measure_type: str
    measure_type_id: int | None = None
    origin_country: str | None = None
    additional_code: str | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    duty_expression: str | None = None
    regulation_oj_ref: str | None = None
    description: str | None = None
    manufacturer_required: bool = False
    quota_order_number: str | None = None
    document_code: str | None = None
    document_type_code: str | None = None
    licence_required: bool = False
    geographical_area_id: str | None = None
    geographical_area_description: str | None = None
    additional_code_description: str | None = None
    regulation_id: str | None = None
    regulation_url: str | None = None
    source_document_id: int | None = None
    metadata: dict[str, ContentMetadataValue] = Field(default_factory=dict)


class AgreementArticle(BaseModel):
    """Trade agreement article returned by the content repository.

    Args:
        agreement_slug: Canonical agreement slug.
        article_number: Article number or section identifier.
        title: Article title.
        text: Article text.
        source_document_id: Source document row ID.
        source_url_or_path: URL or local path of the source.
        citation_anchor: Stable citation anchor within the source.
    """

    agreement_slug: str
    article_number: str
    title: str
    text: str
    source_document_id: int | None = None
    source_url_or_path: str | None = None
    citation_anchor: str | None = None


class OriginContentChunk(BaseModel):
    """Searchable origin treaty content chunk.

    Args:
        chunk_id: Stable chunk identifier.
        agreement_slug: Canonical agreement slug.
        content_type: Chunk family, for example article or core_rule.
        title: Human-readable chunk title.
        text: Chunk text.
        source_document_id: Source document row ID.
        source_url_or_path: URL or local path of the source.
        citation_anchor: Stable citation anchor within the source.
        checksum: SHA-256 checksum of the chunk text.
        score: Optional retrieval score where higher is better.
        metadata: Structured chunk metadata.
    """

    chunk_id: str
    agreement_slug: str
    content_type: str
    title: str | None = None
    text: str
    source_document_id: int | None = None
    source_url_or_path: str | None = None
    citation_anchor: str | None = None
    checksum: str
    score: float | None = None
    metadata: dict[str, ContentMetadataValue] = Field(default_factory=dict)


class ContentOriginRule(BaseModel):
    """Product-specific rule of origin from the content bundle.

    Args:
        agreement_slug: Canonical agreement slug.
        hs_range: HS/CN range covered by the rule.
        rule_text: Product-specific rule text.
        is_ex_rule: Whether the row is an ``ex`` rule.
        valid_from: First validity date, when known.
        valid_to: Final validity date, when known.
        source_document_id: Source document row ID.
        source_citation: Human-readable source citation.
    """

    agreement_slug: str
    hs_range: str
    rule_text: str
    is_ex_rule: bool = False
    valid_from: date | None = None
    valid_to: date | None = None
    source_document_id: int | None = None
    source_citation: str | None = None


class OriginCoreRules(BaseModel):
    """Core origin rules for an agreement.

    Args:
        agreement_slug: Canonical agreement slug.
        insufficient_operations: Text of insufficient operations rules.
        cumulation: Text of cumulation provisions.
        proof_requirements: Text of proof requirements.
        direct_transport: Text of direct transport or non-alteration requirements.
    """

    agreement_slug: str
    insufficient_operations: str | None = None
    cumulation: str | None = None
    proof_requirements: str | None = None
    direct_transport: str | None = None
