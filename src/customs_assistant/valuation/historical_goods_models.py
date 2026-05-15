from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal


@dataclass
class HistoricalGoodRecord:
    """Represents a historical import record."""
    taric_code: str
    description: str
    country_of_origin: str
    physical_characteristics: str | None = None
    quality_grade: str | None = None
    brand_reputation: str | None = None
    export_date: date = field(default_factory=date.today)
    commercial_level: str | None = None
    quantity: Decimal = Decimal("0")
    unit: str = "kg"
    customs_value_eur: Decimal = Decimal("0")
    valuation_method_used: str = "Method 1"
    source: str = "manual"
    commercially_interchangeable: bool = False
    created_at: datetime = field(default_factory=datetime.now)
    id: str | None = None
    unit_normalization_warning: str | None = None

@dataclass
class IdenticalGoodsCriteria:
    """Criteria for finding identical goods (Method B)."""
    taric_code: str
    export_date_start: date
    export_date_end: date
    quantity: Decimal
    unit: str
    country_of_origin: str | None = None
    commercial_level: str | None = None

@dataclass
class SimilarGoodsCriteria:
    """Criteria for finding similar goods (Method C)."""
    taric_code: str  # Will use first 4 digits for HS chapter matching
    export_date_start: date
    export_date_end: date
    quantity: Decimal
    unit: str
    country_of_origin: str | None = None
    commercial_level: str | None = None
    commercially_interchangeable: bool = True

@dataclass
class MethodBResult:
    """Result for Method B search."""
    matched_record: HistoricalGoodRecord
    adjusted_value_eur: Decimal
    quantity_mismatch_warning: str | None = None
    unit_normalization_warning: str | None = None
    method: str = "Method B - Identical Goods"

@dataclass
class MethodCResult:
    """Result for Method C search."""
    matched_record: HistoricalGoodRecord
    adjusted_value_eur: Decimal
    quantity_mismatch_warning: str | None = None
    unit_normalization_warning: str | None = None
    method: str = "Method C - Similar Goods"

