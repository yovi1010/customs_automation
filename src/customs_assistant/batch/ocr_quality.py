"""OCR intake planning and scan preprocessing for batch uploads."""

from __future__ import annotations

import io
import math
import re
from enum import StrEnum
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

try:
    import fitz

    HAS_FITZ = True
except ImportError:
    fitz = None
    HAS_FITZ = False

try:
    import cv2

    HAS_CV2 = True
except ImportError:
    cv2 = None
    HAS_CV2 = False

try:
    from PIL import Image, ImageEnhance, ImageOps

    HAS_PIL = True
except ImportError:
    Image = None
    ImageEnhance = None
    ImageOps = None
    HAS_PIL = False

try:
    import pypdf

    HAS_PYPDF = True
except ImportError:
    pypdf = None
    HAS_PYPDF = False


_WORD_RE = re.compile(r"[\wÀ-ſЀ-ӿͰ-Ͽ]+", re.UNICODE)


class OcrPageKind(StrEnum):
    """Physical/readability kind detected for one OCR page."""

    EMBEDDED_TEXT = "embedded_text"
    SCANNED = "scanned"
    MIXED = "mixed"
    EMPTY = "empty"
    UNSUPPORTED = "unsupported"


class OcrPageQualityIssue(StrEnum):
    """Review-facing OCR quality issue for one page."""

    LOW_TEXT_DENSITY = "low_text_density"
    OCR_EMPTY = "ocr_empty"
    POSSIBLE_ROTATION = "possible_rotation"
    SKEW_DETECTED = "skew_detected"
    LOW_CONTRAST = "low_contrast"
    TABLE_FRAGMENTED = "table_fragmented"
    GARBAGE_TEXT = "garbage_text"
    PROVIDER_FAILURE = "provider_failure"


class OcrSelectedSource(StrEnum):
    """Source selected for page text extraction."""

    EMBEDDED_TEXT = "embedded_text"
    MISTRAL_OCR = "mistral_ocr"
    MANUAL = "manual"
    UNSUPPORTED = "unsupported"


class OcrPageImageMetadata(BaseModel):
    """Rendered or preprocessed page image metadata.

    Args:
        width: Image width in pixels.
        height: Image height in pixels.
        rotation_degrees: Rotation applied or suspected.
        skew_angle_degrees: Detected small skew angle.
        contrast_stddev: Grayscale contrast standard deviation.
        mime_type: Image MIME type.
    """

    width: int = Field(default=0, ge=0)
    height: int = Field(default=0, ge=0)
    rotation_degrees: int = 0
    skew_angle_degrees: float = 0.0
    contrast_stddev: float = Field(default=0.0, ge=0.0)
    mime_type: str = "image/png"


class OcrPagePlan(BaseModel):
    """OCR routing plan for one page.

    Args:
        page_number: One-based page number.
        page_kind: Page content kind.
        embedded_text: Extracted embedded text when available.
        embedded_text_chars: Character count for embedded text.
        embedded_word_count: Word/token count for embedded text.
        selected_source: Source selected for OCR text.
        preprocessing_actions: Planned/known preprocessing actions.
        quality_score: Conservative OCR quality score from 0.0 to 1.0.
        issues: Quality issues requiring review.
        page_width_points: PDF page width in points when known.
        page_height_points: PDF page height in points when known.
        rotation_degrees: PDF rotation metadata.
        image_count: Number of image blocks on the page.
    """

    page_number: int = Field(ge=1)
    page_kind: OcrPageKind
    embedded_text: str = ""
    embedded_text_chars: int = Field(default=0, ge=0)
    embedded_word_count: int = Field(default=0, ge=0)
    selected_source: OcrSelectedSource
    preprocessing_actions: list[str] = Field(default_factory=list)
    quality_score: float = Field(default=0.5, ge=0.0, le=1.0)
    issues: list[OcrPageQualityIssue] = Field(default_factory=list)
    page_width_points: float = Field(default=0.0, ge=0.0)
    page_height_points: float = Field(default=0.0, ge=0.0)
    rotation_degrees: int = 0
    image_count: int = Field(default=0, ge=0)


class OcrPageResult(BaseModel):
    """OCR output and quality metadata for one page.

    Args:
        page_number: One-based page number.
        source: Source that produced the text.
        text: Extracted or manual-review text.
        quality_score: Conservative quality score from 0.0 to 1.0.
        preprocessing_actions: Preprocessing actions applied before OCR.
        issues: Quality issues requiring review.
        image_metadata: Rendered/preprocessed image metadata.
    """

    page_number: int = Field(ge=1)
    source: str = ""
    text: str = ""
    quality_score: float = Field(default=0.5, ge=0.0, le=1.0)
    preprocessing_actions: list[str] = Field(default_factory=list)
    issues: list[OcrPageQualityIssue] = Field(default_factory=list)
    image_metadata: OcrPageImageMetadata | None = None


class OcrRoutingSummary(BaseModel):
    """Aggregate OCR routing counts for a file."""

    embedded_text_pages: int = Field(default=0, ge=0)
    mistral_ocr_pages: int = Field(default=0, ge=0)
    manual_review_pages: int = Field(default=0, ge=0)
    unsupported_pages: int = Field(default=0, ge=0)
    mixed_sources: bool = False


class OcrIntakePlan(BaseModel):
    """Full OCR intake plan for one uploaded file.

    Args:
        file_type: Normalized file type.
        page_plans: Per-page routing plans.
        routing_summary: Aggregate routing counts.
        requires_human_review: Whether conservative policy requires review.
        warnings: File-level review warnings.
    """

    file_type: str = ""
    page_plans: list[OcrPagePlan] = Field(default_factory=list)
    routing_summary: OcrRoutingSummary = Field(default_factory=OcrRoutingSummary)
    requires_human_review: bool = False
    warnings: list[str] = Field(default_factory=list)


class PreprocessedImageResult(BaseModel):
    """Preprocessed image bytes and metadata.

    Args:
        image_bytes: PNG bytes ready for OCR.
        mime_type: MIME type for `image_bytes`.
        preprocessing_actions: Actions applied to the image.
        issues: Quality issues detected during preprocessing.
        metadata: Image metadata after preprocessing.
    """

    image_bytes: bytes
    mime_type: Literal["image/png"] = "image/png"
    preprocessing_actions: list[str] = Field(default_factory=list)
    issues: list[OcrPageQualityIssue] = Field(default_factory=list)
    metadata: OcrPageImageMetadata = Field(default_factory=OcrPageImageMetadata)


class OcrIntakePlanner:
    """Build per-page OCR routing plans for batch uploads."""

    reliable_text_chars: int = 80
    reliable_word_count: int = 12

    def plan_document(
        self,
        content: bytes,
        file_type: str,
        mime_type: str | None = None,
    ) -> OcrIntakePlan:
        """Create a deterministic OCR intake plan.

        Args:
            content: Uploaded file bytes.
            file_type: Normalized file extension.
            mime_type: Stored upload MIME type when available.

        Returns:
            Per-page intake plan with routing summary.

        Raises:
            None. Unsupported or unreadable files produce an unsupported plan.
        """

        normalized_type = file_type.lower().lstrip(".")
        if normalized_type == "pdf":
            return self._plan_pdf(content)
        if normalized_type in {"png", "jpg", "jpeg"} or (mime_type or "").startswith("image/"):
            return self._plan_image(normalized_type or "image")
        plan = OcrIntakePlan(file_type=normalized_type)
        plan.page_plans.append(
            OcrPagePlan(
                page_number=1,
                page_kind=OcrPageKind.UNSUPPORTED,
                selected_source=OcrSelectedSource.UNSUPPORTED,
                quality_score=0.0,
                issues=[OcrPageQualityIssue.OCR_EMPTY],
            )
        )
        plan.routing_summary.unsupported_pages = 1
        plan.requires_human_review = True
        plan.warnings.append(f"Unsupported OCR file type: {normalized_type or 'unknown'}")
        return plan

    def _plan_pdf(self, content: bytes) -> OcrIntakePlan:
        """Plan PDF pages using pypdf text and PyMuPDF page metadata."""

        embedded_texts = self._extract_pypdf_page_texts(content)
        if not HAS_FITZ:
            return self._plan_pdf_without_fitz(embedded_texts)

        page_plans: list[OcrPagePlan] = []
        try:
            assert fitz is not None
            with fitz.open(stream=content, filetype="pdf") as document:
                for index, page in enumerate(document, 1):
                    embedded_text = embedded_texts[index - 1] if index <= len(embedded_texts) else ""
                    page_plans.append(self._plan_pdf_page(index, page, embedded_text))
        except Exception:
            return self._plan_pdf_without_fitz(embedded_texts)

        return self._finalize_plan("pdf", page_plans)

    def _plan_pdf_without_fitz(self, embedded_texts: list[str]) -> OcrIntakePlan:
        """Fallback PDF planning when rendered page metadata is unavailable."""

        page_plans = []
        for index, text in enumerate(embedded_texts or [""], 1):
            text_chars = len(text.strip())
            word_count = len(_WORD_RE.findall(text))
            reliable = self._is_reliable_text(text_chars, word_count)
            issues = [] if reliable else [OcrPageQualityIssue.LOW_TEXT_DENSITY]
            page_plans.append(
                OcrPagePlan(
                    page_number=index,
                    page_kind=OcrPageKind.EMBEDDED_TEXT if reliable else OcrPageKind.SCANNED,
                    embedded_text=text,
                    embedded_text_chars=text_chars,
                    embedded_word_count=word_count,
                    selected_source=OcrSelectedSource.EMBEDDED_TEXT
                    if reliable
                    else OcrSelectedSource.MISTRAL_OCR,
                    quality_score=0.9 if reliable else 0.45,
                    issues=issues,
                )
            )
        return self._finalize_plan("pdf", page_plans)

    def _plan_pdf_page(self, page_number: int, page: object, embedded_text: str) -> OcrPagePlan:
        """Plan one PyMuPDF page."""

        text = embedded_text.strip()
        text_chars = len(text)
        word_count = len(_WORD_RE.findall(text))
        reliable = self._is_reliable_text(text_chars, word_count)
        rotation = int(getattr(page, "rotation", 0) or 0)
        rect = getattr(page, "rect", None)
        width = float(getattr(rect, "width", 0.0) or 0.0)
        height = float(getattr(rect, "height", 0.0) or 0.0)
        image_count = self._page_image_count(page)
        has_rendered_content = bool(text_chars or image_count or self._page_drawings_count(page))
        issues: list[OcrPageQualityIssue] = []
        if rotation % 360:
            issues.append(OcrPageQualityIssue.POSSIBLE_ROTATION)
        if text_chars and not reliable:
            issues.append(OcrPageQualityIssue.LOW_TEXT_DENSITY)

        if reliable and image_count:
            page_kind = OcrPageKind.MIXED
            selected_source = OcrSelectedSource.EMBEDDED_TEXT
            quality_score = 0.82
        elif reliable:
            page_kind = OcrPageKind.EMBEDDED_TEXT
            selected_source = OcrSelectedSource.EMBEDDED_TEXT
            quality_score = 0.93
        elif has_rendered_content:
            page_kind = OcrPageKind.SCANNED
            selected_source = OcrSelectedSource.MISTRAL_OCR
            quality_score = 0.48
            if OcrPageQualityIssue.LOW_TEXT_DENSITY not in issues:
                issues.append(OcrPageQualityIssue.LOW_TEXT_DENSITY)
        else:
            page_kind = OcrPageKind.EMPTY
            selected_source = OcrSelectedSource.MANUAL
            quality_score = 0.0
            issues.append(OcrPageQualityIssue.OCR_EMPTY)

        return OcrPagePlan(
            page_number=page_number,
            page_kind=page_kind,
            embedded_text=embedded_text,
            embedded_text_chars=text_chars,
            embedded_word_count=word_count,
            selected_source=selected_source,
            preprocessing_actions=["render_pdf_page"] if selected_source is OcrSelectedSource.MISTRAL_OCR else [],
            quality_score=quality_score,
            issues=issues,
            page_width_points=width,
            page_height_points=height,
            rotation_degrees=rotation,
            image_count=image_count,
        )

    def _plan_image(self, file_type: str) -> OcrIntakePlan:
        """Plan an uploaded image as one scanned page."""

        return self._finalize_plan(
            file_type,
            [
                OcrPagePlan(
                    page_number=1,
                    page_kind=OcrPageKind.SCANNED,
                    selected_source=OcrSelectedSource.MISTRAL_OCR,
                    preprocessing_actions=["normalize_orientation", "preprocess_image"],
                    quality_score=0.55,
                    issues=[OcrPageQualityIssue.LOW_TEXT_DENSITY],
                )
            ],
        )

    def _extract_pypdf_page_texts(self, content: bytes) -> list[str]:
        """Extract embedded page text using pypdf when available."""

        if not HAS_PYPDF:
            return []
        try:
            assert pypdf is not None
            reader = pypdf.PdfReader(io.BytesIO(content))
            return [page.extract_text() or "" for page in reader.pages]
        except Exception:
            return []

    def _is_reliable_text(self, text_chars: int, word_count: int) -> bool:
        """Return whether embedded text is strong enough to avoid OCR."""

        return text_chars >= self.reliable_text_chars and word_count >= self.reliable_word_count

    def _page_image_count(self, page: object) -> int:
        """Return image count for a PyMuPDF page."""

        try:
            return len(page.get_images(full=True))
        except Exception:
            return 0

    def _page_drawings_count(self, page: object) -> int:
        """Return drawing count for a PyMuPDF page."""

        try:
            return len(page.get_drawings())
        except Exception:
            return 0

    def _finalize_plan(self, file_type: str, page_plans: list[OcrPagePlan]) -> OcrIntakePlan:
        """Build file-level summary and conservative review warnings."""

        summary = OcrRoutingSummary(
            embedded_text_pages=sum(
                1 for plan in page_plans if plan.selected_source is OcrSelectedSource.EMBEDDED_TEXT
            ),
            mistral_ocr_pages=sum(
                1 for plan in page_plans if plan.selected_source is OcrSelectedSource.MISTRAL_OCR
            ),
            manual_review_pages=sum(
                1 for plan in page_plans if plan.selected_source is OcrSelectedSource.MANUAL
            ),
            unsupported_pages=sum(
                1 for plan in page_plans if plan.selected_source is OcrSelectedSource.UNSUPPORTED
            ),
        )
        used_sources = {
            plan.selected_source
            for plan in page_plans
            if plan.selected_source not in {OcrSelectedSource.MANUAL, OcrSelectedSource.UNSUPPORTED}
        }
        summary.mixed_sources = len(used_sources) > 1
        warnings: list[str] = []
        if len(page_plans) > 1:
            warnings.append("Multi-page upload requires document-boundary review.")
        if summary.mistral_ocr_pages:
            warnings.append("Scanned or weak-text pages were routed to Mistral OCR.")
        if summary.mixed_sources:
            warnings.append("File uses mixed embedded-text and OCR routing.")
        if summary.manual_review_pages or summary.unsupported_pages:
            warnings.append("One or more pages require manual review.")
        if any(plan.issues for plan in page_plans):
            warnings.append("Page quality issues were detected.")
        return OcrIntakePlan(
            file_type=file_type,
            page_plans=page_plans,
            routing_summary=summary,
            requires_human_review=bool(warnings),
            warnings=warnings,
        )


class ImagePreprocessor:
    """Normalize and enhance scanned page images for OCR."""

    def preprocess_image(
        self,
        content: bytes,
        mime_type: str | None = None,
    ) -> PreprocessedImageResult:
        """Preprocess image bytes for Mistral OCR.

        Args:
            content: Source image bytes.
            mime_type: Source MIME type.

        Returns:
            PNG image and deterministic quality metadata.

        Raises:
            ValueError: If Pillow cannot read the image.
        """

        if not HAS_PIL:
            return PreprocessedImageResult(
                image_bytes=content,
                preprocessing_actions=["preprocessing_unavailable"],
                issues=[OcrPageQualityIssue.PROVIDER_FAILURE],
                metadata=OcrPageImageMetadata(mime_type=mime_type or "application/octet-stream"),
            )

        assert Image is not None and ImageOps is not None and ImageEnhance is not None
        with Image.open(io.BytesIO(content)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")

        actions = ["normalize_orientation"]
        issues: list[OcrPageQualityIssue] = []
        metadata = OcrPageImageMetadata(width=image.width, height=image.height)

        if image.width > image.height * 1.2:
            issues.append(OcrPageQualityIssue.POSSIBLE_ROTATION)
            actions.append("possible_rotation_detected")
            metadata.rotation_degrees = 90

        if HAS_CV2:
            image, cv_actions, cv_issues, metadata = self._opencv_enhance(image, metadata)
            actions.extend(cv_actions)
            issues.extend(issue for issue in cv_issues if issue not in issues)
        else:
            grayscale = ImageOps.grayscale(image)
            contrast = float(np.asarray(grayscale).std())
            metadata.contrast_stddev = contrast
            if contrast < 35.0:
                image = ImageEnhance.Contrast(image).enhance(1.8)
                actions.append("contrast_normalized")
                issues.append(OcrPageQualityIssue.LOW_CONTRAST)

        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        return PreprocessedImageResult(
            image_bytes=output.getvalue(),
            preprocessing_actions=actions,
            issues=issues,
            metadata=metadata,
        )

    def _opencv_enhance(
        self,
        image: object,
        metadata: OcrPageImageMetadata,
    ) -> tuple[object, list[str], list[OcrPageQualityIssue], OcrPageImageMetadata]:
        """Apply OpenCV grayscale, denoise, contrast, and deskew heuristics."""

        assert cv2 is not None and Image is not None
        actions: list[str] = []
        issues: list[OcrPageQualityIssue] = []
        rgb = np.asarray(image)
        grayscale = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        contrast = float(grayscale.std())
        metadata.contrast_stddev = contrast

        if contrast < 35.0:
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            grayscale = clahe.apply(grayscale)
            actions.append("contrast_normalized")
            issues.append(OcrPageQualityIssue.LOW_CONTRAST)

        if grayscale.size > 50_000:
            grayscale = cv2.fastNlMeansDenoising(grayscale, None, 8, 7, 21)
            actions.append("denoised")

        angle = self._detect_skew_angle(grayscale)
        metadata.skew_angle_degrees = angle
        if 0.8 <= abs(angle) <= 15.0:
            grayscale = self._rotate_grayscale(grayscale, angle)
            actions.append(f"deskewed:{round(angle, 2)}")
            issues.append(OcrPageQualityIssue.SKEW_DETECTED)

        enhanced_rgb = cv2.cvtColor(grayscale, cv2.COLOR_GRAY2RGB)
        enhanced = Image.fromarray(enhanced_rgb)
        metadata.width = int(enhanced.width)
        metadata.height = int(enhanced.height)
        return enhanced, actions, issues, metadata

    def _detect_skew_angle(self, grayscale: np.ndarray) -> float:
        """Estimate small text skew angle from dark pixels."""

        if cv2 is None:
            return 0.0
        try:
            blurred = cv2.GaussianBlur(grayscale, (3, 3), 0)
            threshold = cv2.threshold(
                blurred,
                0,
                255,
                cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU,
            )[1]
            coords = np.column_stack(np.where(threshold > 0))
            if len(coords) < 50:
                return 0.0
            angle = float(cv2.minAreaRect(coords)[-1])
            if angle < -45:
                angle = 90 + angle
            elif angle > 45:
                angle = angle - 90
            if math.isnan(angle):
                return 0.0
            return angle
        except Exception:
            return 0.0

    def _rotate_grayscale(self, grayscale: np.ndarray, angle: float) -> np.ndarray:
        """Rotate grayscale image to compensate detected skew."""

        if cv2 is None:
            return grayscale
        height, width = grayscale.shape[:2]
        matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
        return cv2.warpAffine(
            grayscale,
            matrix,
            (width, height),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REPLICATE,
        )


def render_pdf_page_to_png(
    content: bytes,
    page_number: int,
    *,
    dpi: int = 200,
) -> bytes:
    """Render one one-based PDF page to PNG bytes.

    Args:
        content: PDF bytes.
        page_number: One-based page number to render.
        dpi: Rendering resolution.

    Returns:
        PNG bytes for the requested page.

    Raises:
        RuntimeError: If PyMuPDF is unavailable.
        ValueError: If `page_number` is outside the PDF.
    """

    if not HAS_FITZ:
        raise RuntimeError("pymupdf_not_available")
    assert fitz is not None
    with fitz.open(stream=content, filetype="pdf") as document:
        if page_number < 1 or page_number > len(document):
            raise ValueError(f"PDF page out of range: {page_number}")
        page = document[page_number - 1]
        pixmap = page.get_pixmap(dpi=dpi, alpha=False)
        return bytes(pixmap.tobytes("png"))


def extract_single_pdf_page(content: bytes, page_number: int) -> bytes:
    """Extract one one-based PDF page as a standalone PDF.

    Args:
        content: Source PDF bytes.
        page_number: One-based page number to extract.

    Returns:
        Standalone single-page PDF bytes.

    Raises:
        RuntimeError: If pypdf is unavailable.
        ValueError: If `page_number` is outside the PDF.
    """

    if not HAS_PYPDF:
        raise RuntimeError("pypdf_not_available")
    assert pypdf is not None
    reader = pypdf.PdfReader(io.BytesIO(content))
    if page_number < 1 or page_number > len(reader.pages):
        raise ValueError(f"PDF page out of range: {page_number}")

    writer = pypdf.PdfWriter()
    writer.add_page(reader.pages[page_number - 1])
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()
