"""
Service to fetch duty rates from the EU TARIC database.
"""

import asyncio
import html
import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from urllib.parse import urljoin, urlparse

import defusedxml.ElementTree as ET
import httpx
from defusedxml.common import DefusedXmlException

from customs_assistant.core.config import get_config
from customs_assistant.core.content.repository import (
    ContentBundleNotFoundError,
    ContentRepository,
)
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.duty_expression import DutyExpression, DutyType, parse_all_duty_expressions
from customs_assistant.core.localization import taric_web_language
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import (
    RegulatoryWarning,
    TaricConditionEvidence,
    TaricMeasureRisk,
)

TaricConditionEvidenceInput = Mapping[str, bool] | Sequence[TaricConditionEvidence]
from customs_assistant.core.taric_risk_matrix import (
    ADD_CVD_MEASURE_TYPES,
    QUOTA_MEASURE_TYPES,
    RESTRICTION_MEASURE_TYPES,
    TaricMeasureRiskMatrixInput,
    evaluate_taric_measure_risk,
)

logger = logging.getLogger(__name__)


# Measure type IDs that require regulatory warnings (MVP-203)
ADD_MEASURE_TYPES = ADD_CVD_MEASURE_TYPES
PROHIBITION_MEASURE_TYPES = RESTRICTION_MEASURE_TYPES
REGULATORY_MEASURE_TYPES = ADD_MEASURE_TYPES | QUOTA_MEASURE_TYPES | PROHIBITION_MEASURE_TYPES
CUSTOMS_UNION_DUTY_MEASURE_TYPES = {106}
THIRD_COUNTRY_DUTY_MEASURE_TYPES = {103}
PREFERENCE_DUTY_MEASURE_TYPES = {104, 140, 141, 142, 143}
SUSPENSION_DUTY_MEASURE_TYPES = {112, 117, 118, 119}
QUOTA_DUTY_MEASURE_TYPES = QUOTA_MEASURE_TYPES | {115, 120, 121}
TRADE_REMEDY_DUTY_MEASURE_TYPES = ADD_CVD_MEASURE_TYPES

MEASURE_TYPE_LABELS: dict[int, str] = {
    552: "Anti-dumping duty",
    554: "Countervailing duty",
    122: "Tariff-rate quota",
    123: "Tariff-rate quota",
    277: "Prohibition/restriction",
    410: "Prohibition/restriction",
    430: "Prohibition/restriction",
    477: "Prohibition/restriction",
}

TARIC_WEB_URL_TEMPLATE = "https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp?Lang={language}&Taric={code}"
TARIC_DECLARABILITY_DEGRADED_WARNING_CODE = "taric_degraded"
TARIC_DECLARABILITY_PARSE_WARNING_CODE = "taric_parse_error"
TARIC_DECLARABILITY_RESPONSE_SNIPPET_CHARS = 240


def _safe_taric_response_snippet(text: str) -> str:
    """Return a bounded, whitespace-normalized TARIC response excerpt."""

    snippet = re.sub(r"\s+", " ", text).strip()
    if len(snippet) > TARIC_DECLARABILITY_RESPONSE_SNIPPET_CHARS:
        return f"{snippet[:TARIC_DECLARABILITY_RESPONSE_SNIPPET_CHARS]}..."
    return snippet


def build_taric_web_url(taric_code: str, language: str | None = None) -> str:
    """Build a user-facing EU TARIC measures URL.

    Args:
        taric_code: TARIC, CN, or HS code digits.
        language: Optional UI language code.

    Returns:
        DDS2 TARIC measures URL using a supported language parameter.

    Raises:
        None.
    """

    return TARIC_WEB_URL_TEMPLATE.format(
        language=taric_web_language(language),
        code=taric_code,
    )


@dataclass
class TaricLookupFallback:
    """Fallback metadata for a non-fatal live TARIC SOAP lookup failure."""

    lookup: "TaricLookupKind"
    reason: "TaricFallbackReason"
    attempts: int
    status_code: int | None = None
    message: str = ""
    source: str = "live_taric_soap"


class TaricLookupKind(StrEnum):
    """TARIC SOAP lookup families that can fall back safely."""

    REGULATORY_WARNINGS = "regulatory_warnings"
    DUTY_EXPRESSION = "duty_expression"


class DeclarabilityStatus(StrEnum):
    """Availability status for a TARIC declarability check."""

    AVAILABLE = "available"
    DEGRADED = "degraded"
    PARSE_ERROR = "parse_error"
    INVALID_INPUT = "invalid_input"


class TaricFallbackReason(StrEnum):
    """Typed reasons a TARIC SOAP lookup used fallback behavior."""

    HTTP_5XX = "http_5xx"
    HTTP_ERROR = "http_error"
    REQUEST_ERROR = "request_error"
    ACCESS_DENIED = "taric_access_denied"
    SOAP_CLIENT_FAULT = "taric_soap_client_fault"
    SOAP_SERVER_FAULT = "taric_soap_server_fault"


class TaricDutyLookupOutcome(StrEnum):
    """Stable outcome labels for duty lookup audit and telemetry."""

    PRECONDITION_FAILURE = "precondition_failure"
    UPSTREAM_FAILURE = "upstream_failure"
    NO_MEASURE = "no_measure"
    CONDITIONAL_MEASURE = "conditional_measure"
    SUCCESSFUL_DETERMINATION = "successful_determination"


class TaricDutyMeasureKind(StrEnum):
    """Legal role of a duty-bearing TARIC measure."""

    BASE_DUTY = "base_duty"
    PREFERENCE = "preference"
    CUSTOMS_UNION = "customs_union"
    QUOTA = "quota"
    SUSPENSION = "suspension"
    TRADE_REMEDY = "trade_remedy"
    OTHER_DUTY = "other_duty"


@dataclass(frozen=True)
class DeclarabilityCheckResult:
    """Structured result for a TARIC declarability check.

    Args:
        taric_code: Normalized TARIC code that was checked.
        is_declarable: ``True`` or ``False`` when TARIC responded cleanly,
            otherwise ``None`` when the check is degraded or unparseable.
        status: Availability status for the check.
        error: Safe technical error summary without raw request payloads.
        warning: User/reviewer-facing degraded-mode warning.
        warning_code: Stable warning identifier for UI and diagnostics.
        status_code: HTTP status code when available.
        source: Source system used for the check.
        response_snippet: Bounded response excerpt for debug diagnostics.

    Returns:
        A structured declarability check result.

    Raises:
        None.
    """

    taric_code: str
    is_declarable: bool | None
    status: DeclarabilityStatus
    error: str | None = None
    warning: str | None = None
    warning_code: str | None = None
    status_code: int | None = None
    source: str = "live_taric_soap"
    response_snippet: str | None = None

    @property
    def degraded(self) -> bool:
        """Return whether the result represents unavailable official confirmation."""

        return self.status in {
            DeclarabilityStatus.DEGRADED,
            DeclarabilityStatus.PARSE_ERROR,
        }


@dataclass(frozen=True)
class _TaricWarningsLookupResult:
    """Internal regulatory-warning lookup result with fallback metadata."""

    warnings: list[RegulatoryWarning] = field(default_factory=list)
    fallbacks: list[TaricLookupFallback] = field(default_factory=list)


@dataclass(frozen=True)
class _TaricDutyExpressionLookupResult:
    """Internal duty-expression lookup result with fallback metadata."""

    duty_expression: DutyExpression | None = None
    fallbacks: list[TaricLookupFallback] = field(default_factory=list)


class _TaricHttpResponse(Protocol):
    """Minimal response protocol used by TARIC SOAP helpers and tests."""

    status_code: int
    text: str


@dataclass
class DutyResult:
    """Result of a duty rate query including regulatory warnings."""

    rate: float | None = None
    warnings: list[RegulatoryWarning] = field(default_factory=list)
    measure_risks: list[TaricMeasureRisk] = field(default_factory=list)
    duty_expression: DutyExpression | None = None
    selected_measure: "TaricDutyMeasure | None" = None
    measure_evaluation: "TaricDutyMeasureEvaluation | None" = None
    base_rate: float | None = None
    effective_rate: float | None = None
    reviewer_questions: list[str] = field(default_factory=list)
    rate_is_final: bool = False
    lookup_outcome: TaricDutyLookupOutcome | None = None
    lookup_error_code: str | None = None
    fallbacks: list[TaricLookupFallback] = field(default_factory=list)
    source: str = ""
    source_version: str = ""
    source_retrieved_at: datetime | None = None


@dataclass(frozen=True)
class TaricDutyMeasure:
    """Parsed TARIC duty measure returned by the official measure service."""

    measure_type_id: int | None = None
    description: str | None = None
    duty_expression: str | None = None
    duty_rate: float | None = None
    requires_manual_calculation: bool = False
    regulation_id: str | None = None
    regulation_role_type: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    trade_movement_code: str | None = None
    footnotes: tuple[str, ...] = ()
    conditions: tuple[str, ...] = ()
    quota_order_number: str | None = None
    additional_code: str | None = None

    @property
    def is_customs_union_duty(self) -> bool:
        """Return whether this measure is an official customs-union duty."""

        description = (self.description or "").casefold()
        return (
            self.measure_type_id in CUSTOMS_UNION_DUTY_MEASURE_TYPES
            or "customs union duty" in description
        )

    @property
    def kind(self) -> TaricDutyMeasureKind:
        """Return the legal treatment family used by the selection engine."""

        return _duty_measure_kind(self)


@dataclass(frozen=True)
class TaricDutyMeasureEvaluation:
    """Order-independent audit result for all duty-bearing TARIC measures."""

    measures: tuple[TaricDutyMeasure, ...] = ()
    base_measure: TaricDutyMeasure | None = None
    candidate_measure: TaricDutyMeasure | None = None
    effective_measure: TaricDutyMeasure | None = None
    applicable_treatments: tuple[TaricDutyMeasure, ...] = ()
    conditional_measures: tuple[TaricDutyMeasure, ...] = ()
    excluded_measures: tuple[TaricDutyMeasure, ...] = ()
    trade_remedy_measures: tuple[TaricDutyMeasure, ...] = ()
    condition_evidence: tuple[TaricConditionEvidence, ...] = ()
    reviewer_questions: tuple[str, ...] = ()
    is_final: bool = False
    lookup_outcome: TaricDutyLookupOutcome = TaricDutyLookupOutcome.NO_MEASURE
    lookup_error_code: str | None = None

    @property
    def base_rate(self) -> float | None:
        """Return the third-country/base ad-valorem rate when available."""

        return self.base_measure.duty_rate if self.base_measure is not None else None

    @property
    def effective_rate(self) -> float | None:
        """Return the final effective ad-valorem rate when determined."""

        if not self.is_final or self.effective_measure is None:
            return None
        return self.effective_measure.duty_rate


# TARIC SOAP API Endpoint
TARIC_API_URL = "https://ec.europa.eu/taxation_customs/dds2/taric/services/goods"
_TARIC_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _taric_soap_headers() -> dict[str, str]:
    """Return headers that ask TARIC for SOAP XML rather than an HTML gateway."""

    return {
        "Content-Type": "text/xml;charset=UTF-8",
        "SOAPAction": '""',
        "Accept": "text/xml, application/soap+xml, */*",
        "User-Agent": "Mozilla/5.0 (compatible; CustomsAssistant/1.0)",
    }


def _is_taric_login_gateway(url: str) -> bool:
    """Return whether a redirect is a login/HTML gateway rather than SOAP."""

    parsed = urlparse(url)
    host = (parsed.hostname or "").casefold()
    path = (parsed.path or "").casefold()
    if host.startswith("ecas.") or host.startswith("cas."):
        return True
    return "/cas/" in path or "/login" in path


def _is_taric_html_gateway_url(url: str) -> bool:
    """Return whether a redirect points at an HTML/maintenance page."""

    path = (urlparse(url).path or "").casefold()
    return path.endswith((".html", ".htm")) or "maintenance" in path


def _is_taric_soap_xml_body(text: str) -> bool:
    """Return whether a TARIC HTTP body looks like SOAP measures/nomenclature XML."""

    snippet = (text or "")[:1200].casefold()
    if "<html" in snippet or "<!doctype html" in snippet:
        return False
    return any(
        token in snippet
        for token in ("soapenv", "soap:envelope", "goodsmeas", "goodsdescr", "<measure")
    )


def _taric_response_fault(response: object) -> TaricFallbackReason | None:
    """Classify gateway/SOAP failures without retaining sensitive response details."""
    text = getattr(response, "text", "") or ""
    if "<html" in text[:1200].casefold() and "access denied" in text.casefold():
        return TaricFallbackReason.ACCESS_DENIED
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError, DefusedXmlException):
        return None
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "Fault":
            continue
        codes = [
            (child.text or "").strip().rsplit(":", 1)[-1].casefold()
            for child in element.iter()
            if child.tag.rsplit("}", 1)[-1] in {"faultcode", "Value"}
        ]
        if any(code in {"client", "sender"} for code in codes):
            return TaricFallbackReason.SOAP_CLIENT_FAULT
        return TaricFallbackReason.SOAP_SERVER_FAULT
    return None


def _taric_fault_retryable(fault: TaricFallbackReason | None) -> bool:
    return fault not in {TaricFallbackReason.ACCESS_DENIED, TaricFallbackReason.SOAP_CLIENT_FAULT}


def _is_successful_taric_soap_response(response: object) -> bool:
    """Return whether a TARIC HTTP response is 200 SOAP XML, not HTML."""

    status = getattr(response, "status_code", None)
    text = getattr(response, "text", "") or ""
    return status == 200 and _is_taric_soap_xml_body(text) and _taric_response_fault(response) is None


def _is_allowed_taric_redirect(url: str) -> bool:
    """Return whether a SOAP redirect stays on the official TARIC host."""

    parsed = urlparse(url)
    host = (parsed.hostname or "").casefold()
    path = (parsed.path or "").casefold()
    if parsed.scheme != "https" or not host or _is_taric_login_gateway(url):
        return False
    if _is_taric_html_gateway_url(url):
        return False
    official_host = (
        host == "ec.europa.eu"
        or host.endswith(".ec.europa.eu")
        or host == "europa.eu"
        or host.endswith(".europa.eu")
    )
    if not official_host:
        return False
    return "taric" in path or "/taxation_customs/" in path


def _redirect_location_url(response: _TaricHttpResponse, fallback_url: str) -> str | None:
    """Return the absolute redirect URL from a SOAP response, if present."""

    header_map = getattr(response, "headers", None) or {}
    location = header_map.get("location") or header_map.get("Location")
    if not location:
        return None
    base_url = str(getattr(response, "url", "") or fallback_url)
    return urljoin(base_url, str(location))


def _is_retryable_taric_status(status_code: int) -> bool:
    """Return whether a TARIC HTTP status should be retried.

    3xx is handled inside ``_post_taric_soap`` (POST-follow / trailing slash).
    Retrying the same 302 after that only delays the empty-rate fallback.
    """

    return status_code >= 500


async def _post_taric_soap(
    client: httpx.AsyncClient,
    *,
    content: str,
    headers: Mapping[str, str],
    timeout: float,
    url: str = TARIC_API_URL,
) -> httpx.Response:
    """POST one TARIC SOAP envelope, following an in-host redirect with POST.

    EU TARIC sometimes answers 302 instead of SOAP XML. httpx would turn that
    into GET, which cannot carry the envelope, so this helper repeats POST.
    Login/HTML gateways are not followed. A trailing-slash URL is tried once
    when the first POST still redirects.
    """

    request_headers = dict(headers)
    candidate_urls = [url]
    if not str(url).endswith("/"):
        candidate_urls.append(f"{url}/")

    last_response: httpx.Response | None = None
    for candidate in candidate_urls:
        response = await client.post(
            candidate, content=content, headers=request_headers, timeout=timeout
        )
        last_response = response
        if response.status_code not in _TARIC_REDIRECT_STATUSES:
            return response
        next_url = _redirect_location_url(response, candidate)
        if next_url and _is_allowed_taric_redirect(next_url):
            logger.warning(
                "TARIC SOAP HTTP %s; retrying POST to redirect target",
                response.status_code,
            )
            followed = await client.post(
                next_url, content=content, headers=request_headers, timeout=timeout
            )
            last_response = followed
            if followed.status_code not in _TARIC_REDIRECT_STATUSES:
                return followed
            continue
        if next_url:
            parsed = urlparse(next_url)
            logger.warning(
                "TARIC SOAP HTTP %s redirect target rejected host=%s path=%s",
                response.status_code,
                parsed.hostname or "",
                parsed.path or "",
            )
    if last_response is None:
        raise RuntimeError("TARIC SOAP POST did not produce a response.")
    return last_response


# Path to cached TARIC data - try multiple locations
def _find_taric_cache():
    """Find the TARIC cache directory, checking multiple possible locations."""
    _taric_root = Path(__file__).parent.parent.parent.parent.parent
    candidates = [
        # Relative to this file (e2e structure)
        _taric_root / "harmonized-customs" / "taric_cache",
        _taric_root / "Other" / "harmonized-customs" / "taric_cache",
        # Relative to cwd
        Path.cwd() / "harmonized-customs" / "taric_cache",
        Path.cwd().parent / "harmonized-customs" / "taric_cache",
        Path.cwd().parent / "Other" / "harmonized-customs" / "taric_cache",
        # Absolute fallback for common dev setup
        Path.home() / "customs_automation" / "harmonized-customs" / "taric_cache",
    ]
    for path in candidates:
        if path.exists():
            logger.info(f"Found TARIC cache at: {path}")
            return path
    logger.debug(f"TARIC cache not found in any of: {[str(p) for p in candidates]}")
    return candidates[0]  # Return first candidate even if not found


TARIC_CACHE_DIR = _find_taric_cache()


class TaricDutyService:
    """
    Fetches duty rates from the EU TARIC SOAP API.
    """

    def __init__(self) -> None:
        self._content_repository: ContentRepository | None = None
        self._content_repository_checked = False

    async def get_duty_rate(
        self,
        taric_code: str,
        origin_country: str,
        reference_date: date | str | None = None,
        condition_evidence: TaricConditionEvidenceInput | None = None,
    ) -> float | None:
        """
        Fetch the applicable duty rate for a TARIC code and origin country.
        """
        evaluation = await self.get_duty_measure_evaluation(
            taric_code,
            origin_country,
            reference_date=reference_date,
            condition_evidence=condition_evidence,
        )
        if evaluation is None:
            return None
        selected_measure = evaluation.effective_measure
        if selected_measure is None:
            selected_measure = evaluation.candidate_measure
            if selected_measure is None or not selected_measure.requires_manual_calculation:
                return None
        if selected_measure.duty_rate is not None:
            return selected_measure.duty_rate
        if selected_measure.requires_manual_calculation:
            return -1.0
        return None

    async def get_selected_duty_measure(
        self,
        taric_code: str,
        origin_country: str,
        reference_date: date | str | None = None,
        condition_evidence: TaricConditionEvidenceInput | None = None,
    ) -> TaricDutyMeasure | None:
        """Fetch and select the applicable official TARIC duty measure.

        Args:
            taric_code: 10-digit TARIC code.
            origin_country: ISO 3166-1 alpha-2 country or accepted alias.
            reference_date: Optional TARIC reference date. Defaults to today.
            condition_evidence: Explicit evidence for conditional duty measures.

        Returns:
            The selected duty measure, or ``None`` if no rate can be confirmed.
        """

        evaluation = await self.get_duty_measure_evaluation(
            taric_code,
            origin_country,
            reference_date=reference_date,
            condition_evidence=condition_evidence,
        )
        return evaluation.effective_measure if evaluation is not None else None

    async def get_duty_measure_evaluation(
        self,
        taric_code: str,
        origin_country: str,
        reference_date: date | str | None = None,
        condition_evidence: TaricConditionEvidenceInput | None = None,
    ) -> TaricDutyMeasureEvaluation | None:
        """Fetch and evaluate the complete official TARIC duty measure set.

        Args:
            taric_code: Exact declarable 10-digit TARIC code.
            origin_country: ISO 3166-1 alpha-2 country or accepted alias.
            reference_date: Legal effective date. Defaults to today.
            condition_evidence: Explicit evidence for conditional measures.

        Returns:
            Full order-independent evaluation, including a typed failure outcome.
        """

        if len(taric_code) != 10 or not taric_code.isdigit():
            log_safe_event(
                logger,
                logging.WARNING,
                "taric.duty_lookup_invalid_code",
                content=taric_code,
            )
            return _failed_duty_measure_evaluation(
                TaricDutyLookupOutcome.PRECONDITION_FAILURE,
                error_code="taric_code_not_declarable",
                reviewer_question="Confirm an exact declarable 10-digit TARIC code.",
            )

        # 1. Validate if code is declarable (leaf node)
        declarability = await self.check_declarable_status(
            taric_code,
            reference_date=reference_date,
        )
        if declarability.is_declarable is not True:
            if declarability.degraded:
                logger.warning(
                    "TARIC declarability check degraded; continuing to duty "
                    "measure lookup. status=%s warning_code=%s",
                    declarability.status.value,
                    declarability.warning_code,
                )
            else:
                logger.warning(
                    "TARIC code is not declarable; duty measure lookup skipped. "
                    "taric_code=%s code_length=%s",
                    taric_code,
                    len(taric_code),
                )
                return _failed_duty_measure_evaluation(
                    TaricDutyLookupOutcome.PRECONDITION_FAILURE,
                    error_code="taric_code_not_declarable",
                    reviewer_question="Confirm an exact declarable 10-digit TARIC code.",
                )

        normalized_country = normalize_country_code(origin_country) or origin_country
        soap_body = self._build_soap_request_measures(
            taric_code,
            normalized_country,
            reference_date=reference_date,
        )

        # Retry logic for 502/server issues
        max_retries = 3
        headers = _taric_soap_headers()

        async with httpx.AsyncClient(follow_redirects=False) as client:
            for attempt in range(max_retries):
                try:
                    response = await _post_taric_soap(
                        client,
                        content=soap_body,
                        headers=headers,
                        timeout=15,
                    )

                    if not _is_successful_taric_soap_response(response):
                        fault = _taric_response_fault(response)
                        if (
                            _taric_fault_retryable(fault)
                            and response.status_code != 200
                            and _is_retryable_taric_status(response.status_code)
                            and attempt < max_retries - 1
                        ):
                            logger.warning(
                                "TARIC duty measures HTTP %s (attempt %s/%s). Retrying...",
                                response.status_code,
                                attempt + 1,
                                max_retries,
                            )
                            await asyncio.sleep(1)
                            continue
                        logger.error(
                            "TARIC duty measure lookup failed after %s attempts: HTTP %s",
                            attempt + 1,
                            response.status_code,
                        )
                        return _failed_duty_measure_evaluation(
                            TaricDutyLookupOutcome.UPSTREAM_FAILURE,
                            error_code=fault.value if fault else "duty_measure_retry_exhausted",
                            reviewer_question=(
                                "The TARIC gateway denied access; the duty rate is unknown. Check service access before retrying."
                                if fault == TaricFallbackReason.ACCESS_DENIED else
                                "TARIC rejected the SOAP request; check the service contract before retrying."
                                if fault == TaricFallbackReason.SOAP_CLIENT_FAULT else
                                "Retry the official TARIC duty measure lookup before relying on duty status."
                            ),
                        )

                    measures = self._parse_duty_measures(response.text)
                    return self.evaluate_duty_measures(
                        measures,
                        origin_country=normalized_country,
                        reference_date=reference_date,
                        condition_evidence=condition_evidence,
                    )

                except Exception as e:
                    if attempt == max_retries - 1:
                        logger.error(
                            "TARIC duty measure lookup failed after %s attempts: %s",
                            max_retries,
                            e.__class__.__name__,
                        )
                        return _failed_duty_measure_evaluation(
                            TaricDutyLookupOutcome.UPSTREAM_FAILURE,
                            error_code="duty_measure_retry_exhausted",
                            reviewer_question=(
                                "Retry the official TARIC duty measure lookup before relying on duty status."
                            ),
                        )
                    await asyncio.sleep(1)

        return _failed_duty_measure_evaluation(
            TaricDutyLookupOutcome.UPSTREAM_FAILURE,
            error_code="duty_measure_retry_exhausted",
            reviewer_question=(
                "Retry the official TARIC duty measure lookup before relying on duty status."
            ),
        )

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
        condition_evidence: TaricConditionEvidenceInput | None = None,
    ) -> DutyResult:
        """
        Fetch the applicable duty rate, duty expression, and regulatory warnings.

        Args:
            taric_code: 10-digit TARIC code.
            origin_country: ISO 3166-1 alpha-2 country code.
            language: Optional UI language for user-facing TARIC source links.
            reference_date: Optional TARIC reference date. Defaults to today.
            condition_evidence: Explicit evidence for conditional duty measures.

        Returns:
            DutyResult with rate, duty_expression, and warnings fields.
        """
        selected_measure: TaricDutyMeasure | None = None
        measure_evaluation: TaricDutyMeasureEvaluation | None = None
        if self._uses_default_lookup_method("get_duty_rate"):
            measure_evaluation = await self.get_duty_measure_evaluation(
                taric_code,
                origin_country,
                reference_date=reference_date,
                condition_evidence=condition_evidence,
            )
            selected_measure = (
                measure_evaluation.effective_measure
                if measure_evaluation is not None
                else None
            )
            if measure_evaluation is None:
                rate: float | None = None
            elif measure_evaluation.effective_measure is not None:
                rate = measure_evaluation.effective_rate
            elif (
                measure_evaluation.candidate_measure is not None
                and measure_evaluation.candidate_measure.requires_manual_calculation
            ):
                selected_measure = measure_evaluation.candidate_measure
                rate = -1.0
            else:
                rate = None
        else:
            rate = await self.get_duty_rate(
                taric_code,
                origin_country,
                reference_date=reference_date,
            )

        warnings: list[RegulatoryWarning] = []
        duty_expression: DutyExpression | None = None
        fallbacks: list[TaricLookupFallback] = []

        supplemental_lookup_allowed = (
            len(taric_code) == 10
            and taric_code.isdigit()
            and (
                measure_evaluation is None
                or measure_evaluation.lookup_outcome
                not in {
                    TaricDutyLookupOutcome.PRECONDITION_FAILURE,
                    TaricDutyLookupOutcome.UPSTREAM_FAILURE,
                }
            )
        )
        if supplemental_lookup_allowed:
            try:
                if self._uses_default_lookup_method("_fetch_regulatory_warnings"):
                    warnings_result = await self._fetch_regulatory_warnings_with_fallbacks(
                        taric_code,
                        origin_country,
                        language,
                        reference_date=reference_date,
                    )
                    warnings = warnings_result.warnings
                    fallbacks.extend(warnings_result.fallbacks)
                else:
                    warnings = await self._fetch_regulatory_warnings(
                        taric_code,
                        origin_country,
                        language,
                        reference_date=reference_date,
                    )
            except Exception as e:
                logger.warning(
                    "Failed to fetch regulatory warnings: %s",
                    e.__class__.__name__,
                )
                fallbacks.append(
                    TaricLookupFallback(
                        lookup=TaricLookupKind.REGULATORY_WARNINGS,
                        reason=TaricFallbackReason.REQUEST_ERROR,
                        attempts=1,
                        message=e.__class__.__name__,
                    )
                )

            try:
                if self._uses_default_lookup_method("_fetch_duty_expression"):
                    expression_result = await self._fetch_duty_expression_with_fallbacks(
                        taric_code,
                        origin_country,
                        reference_date=reference_date,
                    )
                    duty_expression = expression_result.duty_expression
                    fallbacks.extend(expression_result.fallbacks)
                else:
                    duty_expression = await self._fetch_duty_expression(
                        taric_code,
                        origin_country,
                        reference_date=reference_date,
                    )
            except Exception as e:
                logger.warning(
                    "Failed to fetch duty expression: %s",
                    e.__class__.__name__,
                )
                fallbacks.append(
                    TaricLookupFallback(
                        lookup=TaricLookupKind.DUTY_EXPRESSION,
                        reason=TaricFallbackReason.REQUEST_ERROR,
                        attempts=1,
                        message=e.__class__.__name__,
                    )
                )

        lookup_error_code = measure_evaluation.lookup_error_code if measure_evaluation is not None else None
        if not lookup_error_code and fallbacks:
            fault_reasons = {
                TaricFallbackReason.ACCESS_DENIED,
                TaricFallbackReason.SOAP_CLIENT_FAULT,
                TaricFallbackReason.SOAP_SERVER_FAULT,
            }
            lookup_error_code = (
                fallbacks[0].reason.value
                if fallbacks[0].reason in fault_reasons else "supplemental_lookup_failed"
            )

        return DutyResult(
            rate=rate,
            warnings=warnings,
            measure_risks=_warnings_to_measure_risks(warnings, code=taric_code),
            duty_expression=duty_expression,
            selected_measure=selected_measure,
            measure_evaluation=measure_evaluation,
            base_rate=measure_evaluation.base_rate if measure_evaluation is not None else None,
            effective_rate=(
                measure_evaluation.effective_rate
                if measure_evaluation is not None
                else rate
            ),
            reviewer_questions=(
                list(measure_evaluation.reviewer_questions)
                if measure_evaluation is not None
                else []
            ),
            rate_is_final=(
                measure_evaluation.is_final
                if measure_evaluation is not None
                else rate is not None
            ),
            lookup_outcome=(
                TaricDutyLookupOutcome.UPSTREAM_FAILURE
                if fallbacks
                else (
                    measure_evaluation.lookup_outcome
                    if measure_evaluation is not None
                    else (
                        TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
                        if rate is not None and rate >= 0
                        else TaricDutyLookupOutcome.NO_MEASURE
                    )
                )
            ),
            lookup_error_code=lookup_error_code,
            fallbacks=fallbacks,
            source="eu_taric_soap",
            source_version=get_config().taric_version,
            source_retrieved_at=datetime.now(UTC),
        )

    async def get_regulatory_warnings(
        self,
        taric_code: str,
        origin_country: str = "",
        language: str | None = None,
        reference_date: date | str | None = None,
    ) -> list[RegulatoryWarning]:
        """Fetch structured regulatory warnings for a TARIC code.

        Args:
            taric_code: TARIC code to check.
            origin_country: Optional ISO 3166-1 alpha-2 origin country.
            language: Optional UI language for user-facing TARIC source links.

        Returns:
            List of structured regulatory warnings.
        """

        if not taric_code or len(taric_code) < 8:
            return []
        return await self._fetch_regulatory_warnings(
            taric_code,
            origin_country,
            language,
            reference_date=reference_date,
        )

    async def get_taric_measure_risks(
        self,
        taric_code: str,
        origin_country: str = "",
        language: str | None = None,
        reference_date: date | str | None = None,
    ) -> list[TaricMeasureRisk]:
        """Fetch declaration-facing TARIC measure risks for a code.

        Args:
            taric_code: TARIC, CN, or HS code to check.
            origin_country: Optional ISO 3166-1 alpha-2 origin country.
            language: Optional UI language for user-facing TARIC source links.

        Returns:
            Structured TARIC risk contracts derived from official/content measures.
        """

        warnings = await self.get_regulatory_warnings(
            taric_code,
            origin_country,
            language,
            reference_date=reference_date,
        )
        return _warnings_to_measure_risks(warnings, code=taric_code)

    async def _fetch_regulatory_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
    ) -> list[RegulatoryWarning]:
        """Fetch regulatory warnings without exposing fallback metadata.

        Args:
            taric_code: 10-digit TARIC code.
            origin_country: ISO 3166-1 alpha-2 country code.
            language: Optional UI language for source links.

        Returns:
            Structured regulatory warnings. Live TARIC failures return an empty
            list so classification and valuation decisions continue.
        """

        result = await self._fetch_regulatory_warnings_with_fallbacks(
            taric_code,
            origin_country,
            language,
            reference_date=reference_date,
        )
        return result.warnings

    async def _fetch_regulatory_warnings_with_fallbacks(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
    ) -> _TaricWarningsLookupResult:
        """
        Scan TARIC measures for anti-dumping, quota, and prohibition types.

        Args:
            taric_code: 10-digit TARIC code.
            origin_country: ISO 3166-1 alpha-2 country code.
            language: Optional UI language for source links.

        Returns:
            List of RegulatoryWarning for any flagged measure types. Empty
            content results fall through to live TARIC because the MVP bundle
            may contain only a partial official-measure slice.
        """
        content_warnings = self._fetch_content_regulatory_warnings(
            taric_code,
            origin_country,
            language,
            reference_date=reference_date,
        )
        if content_warnings:
            return _TaricWarningsLookupResult(warnings=content_warnings)

        soap_body = self._build_soap_request_measures(
            taric_code,
            origin_country,
            reference_date=reference_date,
        )
        headers = _taric_soap_headers()

        response, fallback = await self._post_taric_measures_with_retry(
            lookup=TaricLookupKind.REGULATORY_WARNINGS,
            soap_body=soap_body,
            headers=headers,
        )
        if response is None:
            return _TaricWarningsLookupResult(
                warnings=[],
                fallbacks=[fallback] if fallback is not None else [],
            )
        return _TaricWarningsLookupResult(warnings=self._parse_regulatory_warnings(response.text))

    def _fetch_content_regulatory_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
    ) -> list[RegulatoryWarning] | None:
        """Resolve regulatory warnings from the packaged content bundle.

        Args:
            taric_code: 10-digit TARIC code.
            origin_country: ISO 3166-1 alpha-2 country code.
            language: Optional UI language for source links.

        Returns:
            List of warnings when the content bundle is available, otherwise
            ``None`` so the caller may fall back to live TARIC lookups. An
            empty list means the bundle was present but had no matching
            measure.
        """

        repo = self._get_content_repository()
        if repo is None:
            return None

        measures = repo.get_taric_measures(
            taric_code,
            origin_country=origin_country,
            reference_date=_coerce_reference_date(reference_date),
        )
        warnings: list[RegulatoryWarning] = []
        seen: set[tuple[int | None, str, str | None, str | None, str | None, str | None]] = set()
        for measure in measures:
            measure_type_id = _resolve_measure_type_id(measure.measure_type_id, measure.measure_type)
            label = measure.measure_type or (
                MEASURE_TYPE_LABELS.get(measure_type_id, f"Measure type {measure_type_id}")
                if measure_type_id is not None
                else "Regulatory measure"
            )
            key = (
                measure_type_id,
                label,
                measure.regulation_oj_ref,
                measure.origin_country,
                measure.additional_code,
                measure.quota_order_number,
            )
            if key in seen:
                continue
            seen.add(key)
            warning = _build_regulatory_warning(
                measure_type_id=measure_type_id or 0,
                label=label,
                regulation_oj_ref=measure.regulation_oj_ref,
                manufacturer_required=measure.manufacturer_required or (measure_type_id in ADD_MEASURE_TYPES),
                origin_country=measure.origin_country,
                additional_code=measure.additional_code,
                valid_from=measure.valid_from,
                valid_to=measure.valid_to,
                duty_expression=measure.duty_expression,
                quota_order_number=measure.quota_order_number,
                document_code=measure.document_code,
                document_type_code=measure.document_type_code,
                licence_required=measure.licence_required,
                metadata=measure.metadata,
                source_url=measure.regulation_url or build_taric_web_url(taric_code, language),
            )
            if _should_surface_regulatory_warning(warning):
                warnings.append(warning)

        return warnings

    def _get_content_repository(self) -> ContentRepository | None:
        """Return the configured content repository when available."""

        if self._content_repository_checked:
            return self._content_repository

        self._content_repository_checked = True
        config = get_config()
        try:
            self._content_repository = ContentRepository(
                config.regulatory_content_db_path,
                config.regulatory_content_manifest_path,
            )
        except ContentBundleNotFoundError:
            logger.info("Regulatory content bundle not available for duty warnings")
            self._content_repository = None
        return self._content_repository

    async def _fetch_duty_expression(
        self,
        taric_code: str,
        origin_country: str,
        reference_date: date | str | None = None,
    ) -> DutyExpression | None:
        """Fetch a duty expression without exposing fallback metadata.

        Args:
            taric_code: 10-digit TARIC code.
            origin_country: ISO 3166-1 alpha-2 country code.

        Returns:
            Specific or compound duty expression when present.
        """

        result = await self._fetch_duty_expression_with_fallbacks(
            taric_code,
            origin_country,
            reference_date=reference_date,
        )
        return result.duty_expression

    def _uses_default_lookup_method(self, method_name: str) -> bool:
        """Return whether a legacy lookup hook still uses the default method.

        Args:
            method_name: Private lookup method name.

        Returns:
            True when the instance/class has not overridden or monkeypatched
            the named method.
        """

        if method_name in self.__dict__:
            return False
        return getattr(type(self), method_name, None) is getattr(TaricDutyService, method_name)

    async def _fetch_duty_expression_with_fallbacks(
        self,
        taric_code: str,
        origin_country: str,
        reference_date: date | str | None = None,
    ) -> _TaricDutyExpressionLookupResult:
        """Fetch and parse specific/compound duty expressions from TARIC.

        Performs a SOAP request for measures and parses measure_components
        to extract structured DutyExpression data.  Returns None if only
        ad valorem duties are found or if the request fails.
        """
        soap_body = self._build_soap_request_measures(
            taric_code,
            origin_country,
            reference_date=reference_date,
        )
        headers = _taric_soap_headers()

        response, fallback = await self._post_taric_measures_with_retry(
            lookup=TaricLookupKind.DUTY_EXPRESSION,
            soap_body=soap_body,
            headers=headers,
        )
        if response is None:
            return _TaricDutyExpressionLookupResult(
                fallbacks=[fallback] if fallback is not None else [],
            )

        try:
            expressions = parse_all_duty_expressions(response.text)
        except Exception as e:
            log_safe_event(logger, logging.WARNING, "taric.duty_expression_parse_failed", error=e)
            return _TaricDutyExpressionLookupResult()

        if not expressions:
            return _TaricDutyExpressionLookupResult()

        for expr in expressions:
            if expr.duty_type in (DutyType.SPECIFIC, DutyType.COMPOUND):
                return _TaricDutyExpressionLookupResult(duty_expression=expr)

        return _TaricDutyExpressionLookupResult()

    async def _post_taric_measures_with_retry(
        self,
        *,
        lookup: TaricLookupKind,
        soap_body: str,
        headers: dict[str, str],
    ) -> tuple[_TaricHttpResponse | None, TaricLookupFallback | None]:
        """POST one TARIC measures request with bounded retry and fallback metadata.

        Args:
            lookup: Lookup family using the measures endpoint.
            soap_body: XML request body.
            headers: HTTP headers for TARIC SOAP.

        Returns:
            Tuple of successful response and fallback metadata. The response is
            ``None`` when fallback behavior was used.
        """

        config = get_config()
        max_attempts = max(1, config.taric_soap_retry_attempts)
        timeout_seconds = max(1.0, config.taric_soap_timeout_seconds)
        backoff_seconds = max(0.0, config.taric_soap_retry_backoff_seconds)
        last_status: int | None = None
        last_message = ""

        async with httpx.AsyncClient(follow_redirects=False) as client:
            for attempt in range(1, max_attempts + 1):
                try:
                    response = await _post_taric_soap(
                        client,
                        content=soap_body,
                        headers=headers,
                        timeout=timeout_seconds,
                    )
                except httpx.HTTPError as exc:
                    last_message = exc.__class__.__name__
                    if attempt < max_attempts:
                        logger.warning(
                            "TARIC SOAP %s request failed (attempt %s/%s); retrying fallback-safe lookup: %s",
                            lookup.value,
                            attempt,
                            max_attempts,
                            exc.__class__.__name__,
                        )
                        await asyncio.sleep(backoff_seconds * attempt)
                        continue
                    logger.warning(
                        "TARIC SOAP %s falling back after request error (%s attempt(s)): %s",
                        lookup.value,
                        max_attempts,
                        exc.__class__.__name__,
                    )
                    return None, TaricLookupFallback(
                        lookup=lookup,
                        reason=TaricFallbackReason.REQUEST_ERROR,
                        attempts=attempt,
                        message=last_message,
                    )

                last_status = response.status_code
                if _is_successful_taric_soap_response(response):
                    return response, None

                fault = _taric_response_fault(response)
                if _taric_fault_retryable(fault) and _is_retryable_taric_status(response.status_code) and attempt < max_attempts:
                    logger.warning(
                        "TARIC SOAP %s returned HTTP %s (attempt %s/%s); retrying fallback-safe lookup",
                        lookup.value,
                        response.status_code,
                        attempt,
                        max_attempts,
                    )
                    await asyncio.sleep(backoff_seconds * attempt)
                    continue

                reason = fault or (
                    TaricFallbackReason.HTTP_5XX
                    if response.status_code >= 500
                    else TaricFallbackReason.HTTP_ERROR
                )
                logger.warning(
                    "TARIC SOAP %s falling back after HTTP %s (%s attempt(s))",
                    lookup.value,
                    response.status_code,
                    attempt,
                )
                return None, TaricLookupFallback(
                    lookup=lookup,
                    reason=reason,
                    attempts=attempt,
                    status_code=response.status_code,
                    message=fault.value if fault else f"HTTP {response.status_code}",
                )

        return None, TaricLookupFallback(
            lookup=lookup,
            reason=TaricFallbackReason.HTTP_ERROR,
            attempts=max_attempts,
            status_code=last_status,
            message=last_message or "TARIC SOAP lookup did not return a response.",
        )

    @staticmethod
    def _parse_regulatory_warnings(xml_content: str) -> list[RegulatoryWarning]:
        """Parse SOAP measures response and extract regulatory warnings.

        Scans for measure blocks with type IDs matching ADD/CVD, quotas,
        and prohibitions.

        Args:
            xml_content: Raw SOAP XML response body.

        Returns:
            List of RegulatoryWarning for any flagged measure types.
        """
        warnings: list[RegulatoryWarning] = []
        seen_keys: set[tuple[int, str | None, str | None, str | None, str | None]] = set()

        try:
            root = ET.fromstring(xml_content)
        except ET.ParseError:
            logger.warning("Malformed XML in regulatory warnings parse")
            return []

        for measure in root.iter():
            if measure.tag.endswith("measure"):
                measure_type_id = _find_int(measure, "measureTypeId")
                if measure_type_id is None:
                    continue

                oj_ref = _find_text(measure, "regulationOjRef") or _find_text(measure, "measureOjRef")
                origin_country = _find_text(measure, "countryCode") or _find_text(measure, "geographicalAreaId")
                additional_code = (
                    _find_text(measure, "additionalCode")
                    or _find_text(measure, "additionalCodeId")
                    or _find_text(measure, "additional_code")
                )
                valid_from = _find_text(measure, "validityStartDate") or _find_text(measure, "valid_from")
                valid_to = _find_text(measure, "validityEndDate") or _find_text(measure, "valid_to")
                duty_expression = _find_text(measure, "dutyRate") or _find_text(measure, "duty_rate")
                quota_order_number = _find_text(measure, "quotaOrderNumber") or _find_text(
                    measure, "quota_order_number"
                )
                document_type_code = (
                    _find_text(measure, "documentTypeCode")
                    or _find_text(measure, "certificateTypeCode")
                    or _find_text(measure, "document_type_code")
                )
                document_code = (
                    _find_text(measure, "documentCode")
                    or _find_text(measure, "certificateCode")
                    or _find_text(measure, "document_code")
                )
                key = (measure_type_id, additional_code, quota_order_number, document_code, oj_ref)
                if key in seen_keys:
                    continue
                seen_keys.add(key)

                label = MEASURE_TYPE_LABELS.get(measure_type_id, f"Measure type {measure_type_id}")
                metadata = {
                    "description": _find_text(measure, "description") or _find_text(measure, "measureDescription"),
                    "origin_country": origin_country,
                    "additional_code_type_id": _find_text(measure, "additionalCodeTypeId")
                    or _find_text(measure, "additional_code_type_id"),
                    "additional_code_description": _find_text(measure, "additionalCodeDescription")
                    or _find_text(measure, "additional_code_description"),
                    "duty_expression": duty_expression,
                    "quota_order_number": quota_order_number,
                    "document_code": document_code,
                    "document_type_code": document_type_code,
                    "document_description": _find_text(measure, "certificateDescription")
                    or _find_text(measure, "documentDescription"),
                    "licence_required": bool(document_code and measure_type_id in QUOTA_MEASURE_TYPES),
                }

                warning = _build_regulatory_warning(
                    measure_type_id=measure_type_id,
                    label=label,
                    regulation_oj_ref=oj_ref,
                    origin_country=origin_country,
                    additional_code=additional_code,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    duty_expression=duty_expression,
                    quota_order_number=quota_order_number,
                    document_code=document_code,
                    document_type_code=document_type_code,
                    licence_required=bool(
                        measure_type_id in PROHIBITION_MEASURE_TYPES
                        or (document_code and measure_type_id in QUOTA_MEASURE_TYPES)
                    ),
                    metadata=metadata,
                )
                if _should_surface_regulatory_warning(warning):
                    warnings.append(warning)

        return warnings

    async def check_declarable_status(
        self,
        taric_code: str,
        reference_date: date | str | None = None,
    ) -> DeclarabilityCheckResult:
        """Check TARIC declarability with degraded-mode diagnostics.

        Args:
            taric_code: TARIC code to verify. Non-digits are stripped before
                validation.

        Returns:
            DeclarabilityCheckResult with official ``is_declarable`` when the
            SOAP service is available, or degraded/parse metadata when it is
            not safe to decide.

        Raises:
            None. Network, HTTP, and XML errors are returned as structured
            degraded results.
        """

        check_code = "".join(character for character in taric_code if character.isdigit())
        if len(check_code) != 10:
            warning = "TARIC declarability check requires an exact 10-digit code."
            log_safe_event(
                logger,
                logging.WARNING,
                "taric.declarability_invalid_input",
                content=taric_code,
                metrics={"digit_count": len(check_code)},
            )
            return DeclarabilityCheckResult(
                taric_code=check_code,
                is_declarable=False,
                status=DeclarabilityStatus.INVALID_INPUT,
                error="invalid_taric_code",
                warning=warning,
                warning_code="invalid_taric_code",
            )

        lookup_date = _coerce_reference_date(reference_date).isoformat()
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Header/>
   <soapenv:Body>
      <goo:goodsDescrForWs>
         <goo:goodsCode>{check_code}</goo:goodsCode>
         <goo:languageCode>en</goo:languageCode>
         <goo:referenceDate>{lookup_date}</goo:referenceDate>
      </goo:goodsDescrForWs>
   </soapenv:Body>
</soapenv:Envelope>
"""
        headers = _taric_soap_headers()
        config = get_config()
        max_attempts = max(1, config.taric_soap_retry_attempts)
        timeout_seconds = max(1.0, config.taric_soap_timeout_seconds)
        backoff_seconds = max(0.0, config.taric_soap_retry_backoff_seconds)
        response: httpx.Response | None = None

        async with httpx.AsyncClient(follow_redirects=False) as client:
            for attempt in range(1, max_attempts + 1):
                try:
                    response = await _post_taric_soap(
                        client,
                        content=xml,
                        headers=headers,
                        timeout=timeout_seconds,
                    )
                except httpx.HTTPError as exc:
                    error = f"{exc.__class__.__name__}: {exc}"
                    warning = "TARIC declarability check is temporarily unavailable."
                    if attempt < max_attempts:
                        logger.warning(
                            "TARIC declarability request failed "
                            "(attempt %s/%s); retrying: %s",
                            attempt,
                            max_attempts,
                            exc.__class__.__name__,
                        )
                        await asyncio.sleep(backoff_seconds * attempt)
                        continue
                    log_safe_event(
                        logger,
                        logging.WARNING,
                        "taric.declarability_request_failed",
                        content=check_code,
                        error=exc,
                    )
                    return DeclarabilityCheckResult(
                        taric_code=check_code,
                        is_declarable=None,
                        status=DeclarabilityStatus.DEGRADED,
                        error=error,
                        warning=warning,
                        warning_code=TARIC_DECLARABILITY_DEGRADED_WARNING_CODE,
                    )
                except Exception as exc:
                    error = f"{exc.__class__.__name__}: {exc}"
                    warning = "TARIC declarability check failed unexpectedly."
                    log_safe_event(
                        logger,
                        logging.WARNING,
                        "taric.declarability_unexpected_failure",
                        content=check_code,
                        error=exc,
                    )
                    return DeclarabilityCheckResult(
                        taric_code=check_code,
                        is_declarable=None,
                        status=DeclarabilityStatus.DEGRADED,
                        error=error,
                        warning=warning,
                        warning_code=TARIC_DECLARABILITY_DEGRADED_WARNING_CODE,
                    )

                if _is_successful_taric_soap_response(response):
                    break

                fault = _taric_response_fault(response)
                snippet = fault.value if fault else _safe_taric_response_snippet(response.text)
                error = fault.value if fault else f"HTTP {response.status_code}"
                warning = "TARIC declarability check is temporarily unavailable."
                if _taric_fault_retryable(fault) and _is_retryable_taric_status(response.status_code) and attempt < max_attempts:
                    logger.warning(
                        "TARIC declarability returned HTTP %s "
                        "(attempt %s/%s); retrying",
                        response.status_code,
                        attempt,
                        max_attempts,
                    )
                    await asyncio.sleep(backoff_seconds * attempt)
                    continue
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "taric.declarability_http_error",
                    content=response.text,
                    metrics={"status_code": response.status_code},
                )
                return DeclarabilityCheckResult(
                    taric_code=check_code,
                    is_declarable=None,
                    status=DeclarabilityStatus.DEGRADED,
                    error=error,
                    warning=warning,
                    warning_code=TARIC_DECLARABILITY_DEGRADED_WARNING_CODE,
                    status_code=response.status_code,
                    response_snippet=snippet or None,
                )

        if response is None or not _is_successful_taric_soap_response(response):
            warning = "TARIC declarability check is temporarily unavailable."
            return DeclarabilityCheckResult(
                taric_code=check_code,
                is_declarable=None,
                status=DeclarabilityStatus.DEGRADED,
                error="declarability_check_unavailable",
                warning=warning,
                warning_code=TARIC_DECLARABILITY_DEGRADED_WARNING_CODE,
            )

        try:
            is_declarable = self._extract_declarable_from_xml(response.text)
        except ET.ParseError as exc:
            snippet = _safe_taric_response_snippet(response.text)
            warning = "TARIC declarability response could not be parsed."
            log_safe_event(
                logger,
                logging.WARNING,
                "taric.declarability_response_parse_failed",
                content=response.text,
                error=exc,
                metrics={"status_code": response.status_code},
            )
            return DeclarabilityCheckResult(
                taric_code=check_code,
                is_declarable=None,
                status=DeclarabilityStatus.PARSE_ERROR,
                error=f"{exc.__class__.__name__}: {exc}",
                warning=warning,
                warning_code=TARIC_DECLARABILITY_PARSE_WARNING_CODE,
                status_code=response.status_code,
                response_snippet=snippet or None,
            )

        return DeclarabilityCheckResult(
            taric_code=check_code,
            is_declarable=is_declarable,
            status=DeclarabilityStatus.AVAILABLE,
            status_code=response.status_code,
        )

    async def check_declarable(self, taric_code: str) -> bool:
        """
        Check if the TARIC code is declarable (leaf node) using goodsDescrForWs.

        Uses namespace-tolerant XML parsing via defusedxml to avoid silent
        breakage when DG TAXUD changes namespace prefixes.

        Returns:
            True if the code is declarable, False otherwise. Fails closed on
            any parse or network error.
        """
        result = await self.check_declarable_status(taric_code)
        return (
            result.status is DeclarabilityStatus.AVAILABLE
            and result.is_declarable is True
        )

    @staticmethod
    def _extract_declarable_from_xml(xml_content: str) -> bool:
        """Parse SOAP XML and return whether ``<declarable>`` is true.

        Args:
            xml_content: Raw SOAP response body.

        Returns:
            True when the response contains ``declarable=true``; False for
            explicit false or missing declarable tags.

        Raises:
            xml.etree.ElementTree.ParseError: If the XML response is malformed.
        """

        root = ET.fromstring(xml_content)
        for elem in root.iter():
            tag_local = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
            if tag_local == "declarable" and (elem.text or "").strip().lower() == "true":
                return True
        return False

    @staticmethod
    def _parse_declarable(xml_content: str) -> bool:
        """Parse SOAP XML and check for declarable=true using namespace-tolerant XPath.

        Args:
            xml_content: Raw SOAP response body.

        Returns:
            True if a ``<declarable>`` element with text ``true`` is found,
            False otherwise (including on parse failure — fail closed).
        """
        try:
            return TaricDutyService._extract_declarable_from_xml(xml_content)
        except ET.ParseError:
            log_safe_event(
                logger,
                logging.WARNING,
                "taric.declarability_response_parse_failed_closed",
                content=xml_content,
            )
            return False

    async def check_exists(self, taric_code: str) -> bool:
        """
        Check if the TARIC code exists in the database by checking for measures.
        Using goodsMeasForWs is more reliable than goodsDescrForWs for validation.
        """
        check_code = "".join(character for character in taric_code if character.isdigit())
        if len(check_code) != 10:
            log_safe_event(
                logger,
                logging.WARNING,
                "taric.existence_invalid_input",
                content=taric_code,
                metrics={"digit_count": len(check_code)},
            )
            return False

        # We need a valid country context for measures, usually generic 'US' or 'CN' works to see if code is valid
        origin_country = "US"
        soap_body = self._build_soap_request_measures(check_code, origin_country)

        headers = _taric_soap_headers()

        try:
            async with httpx.AsyncClient(follow_redirects=False) as client:
                response = await _post_taric_soap(
                    client,
                    content=soap_body,
                    headers=headers,
                    timeout=10,
                )

            if response.status_code != 200:
                # 500 often means code doesn't exist or is invalid hierarchy
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "taric.existence_request_failed",
                    content=check_code,
                    metrics={"http_status": response.status_code},
                )
                return False

            # If response contains 'measure', it definitively exists
            if "measure" in response.text or "validity_start_date" in response.text:
                return True

            # If explicit fault
            if "faultstring" in response.text:
                return False

            # If empty but 200 OK, it might exist but have no measures for US?
            # But usually leaf nodes have *some* measures (VAT, Third Country Duty).
            # If no measures found, it might be an intermediate node (heading) which IS NOT queryable via this EP.
            return False

        except Exception as e:
            log_safe_event(logger, logging.ERROR, "taric.existence_check_failed", error=e)
            return False

    def _build_soap_request_measures(
        self,
        taric_code: str,
        origin_country: str,
        reference_date: date | str | None = None,
    ) -> str:
        """Construct the SOAP XML request body for Measures."""
        lookup_date = _coerce_reference_date(reference_date).isoformat()

        # Elements based on WSDL ref="ns0:goodsCode" etc.
        # Using standard SOAP 1.1 envelope.
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Header/>
   <soapenv:Body>
      <goo:goodsMeasForWs>
         <goo:goodsCode>{taric_code}</goo:goodsCode>
         <goo:countryCode>{origin_country}</goo:countryCode>
         <goo:referenceDate>{lookup_date}</goo:referenceDate>
         <goo:tradeMovement>I</goo:tradeMovement>
      </goo:goodsMeasForWs>
   </soapenv:Body>
</soapenv:Envelope>
"""
        return xml.strip()

    def _parse_duty_rate(
        self,
        xml_content: str,
        origin_country: str | None = None,
    ) -> float | None:
        """
        Parse the SOAP response to find the applicable duty rate.

        Returns:
            float: The ad valorem duty rate as a percentage (e.g. 12.0 for 12%).
            -1.0:  A duty exists but its format is specific/compound (e.g. "203.3 EUR/100 kg").
                   The caller should flag this for manual review rather than defaulting to 0%.
            None:  No duty rate could be found or parsed.
        """
        try:
            evaluation = self.evaluate_duty_measures(
                self._parse_duty_measures(xml_content),
                origin_country=origin_country,
            )
        except Exception as e:
            log_safe_event(logger, logging.ERROR, "taric.measure_xml_parse_failed", error=e)
            return None
        selected = evaluation.effective_measure
        if selected is None:
            selected = evaluation.candidate_measure
            if selected is None or not selected.requires_manual_calculation:
                return None
        if selected is None:
            return None
        if selected.duty_rate is not None:
            return selected.duty_rate
        if selected.requires_manual_calculation:
            logger.info(
                "Specific (non-%%) duty detected: '%s' — returning sentinel -1.0 "
                "for manual review flag.",
                selected.duty_expression,
            )
            return -1.0
        return None

    def _parse_selected_duty_measure(
        self,
        xml_content: str,
        origin_country: str | None = None,
    ) -> TaricDutyMeasure | None:
        """Parse SOAP XML and select the applicable duty measure.

        Args:
            xml_content: Raw TARIC SOAP XML response.
            origin_country: Country submitted to TARIC, used for
                country-specific measure prioritisation.

        Returns:
            Selected duty measure, or ``None`` when no duty measure is present.
        """

        try:
            measures = self._parse_duty_measures(xml_content)
        except Exception as e:
            log_safe_event(logger, logging.ERROR, "taric.children_xml_parse_failed", error=e)
            return None

        return self._select_duty_measure(measures, origin_country=origin_country)

    def _parse_duty_measures(self, xml_content: str) -> list[TaricDutyMeasure]:
        """Parse all duty-bearing measures from a TARIC SOAP response."""

        root = ET.fromstring(xml_content)
        measures: list[TaricDutyMeasure] = []
        for measure in root.iter():
            if not measure.tag.endswith("measure"):
                continue
            duty_expression = _find_text(measure, "duty_rate") or _find_text(measure, "dutyRate")
            if not duty_expression:
                continue
            duty_rate = _parse_ad_valorem_rate(duty_expression)
            requires_manual_calculation = duty_rate is None and bool(re.search(r"\d", duty_expression))
            if duty_rate is None and not requires_manual_calculation:
                continue
            measures.append(
                TaricDutyMeasure(
                    measure_type_id=(
                        _find_int(measure, "measure_type")
                        or _find_int(measure, "measureType")
                        or _find_int(measure, "measureTypeId")
                    ),
                    description=(
                        _find_text(measure, "description")
                        or _find_text(measure, "measureDescription")
                    ),
                    duty_expression=duty_expression.strip(),
                    duty_rate=duty_rate,
                    requires_manual_calculation=requires_manual_calculation,
                    regulation_id=(
                        _find_text(measure, "regulation_id")
                        or _find_text(measure, "regulationId")
                        or _find_text(measure, "regulationOjRef")
                        or _find_text(measure, "measureOjRef")
                    ),
                    regulation_role_type=(
                        _find_text(measure, "regulation_role_type")
                        or _find_text(measure, "regulationRoleType")
                    ),
                    valid_from=(
                        _find_text(measure, "validity_start_date")
                        or _find_text(measure, "validityStartDate")
                        or _find_text(measure, "valid_from")
                    ),
                    valid_to=(
                        _find_text(measure, "validity_end_date")
                        or _find_text(measure, "validityEndDate")
                        or _find_text(measure, "valid_to")
                    ),
                    trade_movement_code=(
                        _find_text(measure, "trade_movement_code")
                        or _find_text(measure, "tradeMovementCode")
                    ),
                    footnotes=_find_all_text(
                        measure,
                        "footnote",
                        "footnoteCode",
                        "footnoteDescription",
                    ),
                    conditions=_find_all_text(
                        measure,
                        "condition",
                        "conditionCode",
                        "conditionDescription",
                    ),
                    quota_order_number=(
                        _find_text(measure, "quota_order_number")
                        or _find_text(measure, "quotaOrderNumber")
                    ),
                    additional_code=(
                        _find_text(measure, "additional_code")
                        or _find_text(measure, "additionalCode")
                    ),
                )
            )
        return measures

    def evaluate_duty_measures(
        self,
        measures: list[TaricDutyMeasure],
        *,
        origin_country: str | None = None,
        reference_date: date | str | None = None,
        condition_evidence: TaricConditionEvidenceInput | None = None,
    ) -> TaricDutyMeasureEvaluation:
        """Evaluate all duty measures without relying on provider ordering.

        Args:
            measures: Parsed duty-bearing measures from one TARIC response.
            origin_country: Country context submitted to TARIC.
            reference_date: Legal effective date for measure validity.
            condition_evidence: Explicit condition keys mapped to satisfied/failed.

        Returns:
            Full measure-set audit with base/effective rates and reviewer questions.
        """

        lookup_date = _coerce_reference_date(reference_date)
        typed_condition_evidence, evidence = _normalize_taric_condition_evidence(
            condition_evidence
        )
        ordered = tuple(sorted(measures, key=_duty_measure_sort_key))
        in_scope: list[TaricDutyMeasure] = []
        excluded: list[TaricDutyMeasure] = []
        for measure in ordered:
            if not _measure_is_valid_on(
                measure, lookup_date
            ) or not _measure_is_import_scope(measure):
                excluded.append(measure)
                continue
            in_scope.append(measure)

        base_candidates = [
            measure
            for measure in in_scope
            if measure.kind
            in {TaricDutyMeasureKind.BASE_DUTY, TaricDutyMeasureKind.OTHER_DUTY}
        ]
        base_measure = min(base_candidates, key=_base_measure_sort_key) if base_candidates else None
        applicable_treatments: list[TaricDutyMeasure] = []
        conditional_measures: list[TaricDutyMeasure] = []
        trade_remedies: list[TaricDutyMeasure] = []
        reviewer_questions: list[str] = []

        for measure in in_scope:
            if measure.kind is TaricDutyMeasureKind.TRADE_REMEDY:
                trade_remedies.append(measure)
            if measure.kind not in {
                TaricDutyMeasureKind.PREFERENCE,
                TaricDutyMeasureKind.CUSTOMS_UNION,
                TaricDutyMeasureKind.QUOTA,
                TaricDutyMeasureKind.SUSPENSION,
                TaricDutyMeasureKind.TRADE_REMEDY,
            }:
                continue
            required_conditions = _required_measure_conditions(measure)
            if any(evidence.get(condition) is False for condition in required_conditions):
                excluded.append(measure)
                continue
            missing_conditions = [
                condition for condition in required_conditions if condition not in evidence
            ]
            if missing_conditions:
                conditional_measures.append(measure)
                reviewer_questions.extend(
                    _condition_reviewer_question(measure, condition)
                    for condition in missing_conditions
                )
                continue
            if measure.kind is not TaricDutyMeasureKind.TRADE_REMEDY:
                applicable_treatments.append(measure)

        effective_candidates = [
            measure
            for measure in [base_measure, *applicable_treatments]
            if measure is not None
        ]
        selected = (
            min(effective_candidates, key=_effective_measure_sort_key)
            if effective_candidates
            else None
        )
        unresolved_rate_conditions = [
            measure
            for measure in conditional_measures
            if _conditional_measure_can_change_outcome(measure, selected)
        ]
        if selected is None:
            reviewer_questions.append("Confirm an applicable TARIC base or treatment measure.")
        if selected is not None and selected.requires_manual_calculation:
            reviewer_questions.append(
                "Calculate the selected specific or compound TARIC duty expression manually."
            )
        is_final = bool(
            selected is not None
            and not unresolved_rate_conditions
            and not selected.requires_manual_calculation
        )
        if is_final:
            lookup_outcome = TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION
        elif conditional_measures or (
            selected is not None and selected.requires_manual_calculation
        ):
            lookup_outcome = TaricDutyLookupOutcome.CONDITIONAL_MEASURE
        else:
            lookup_outcome = TaricDutyLookupOutcome.NO_MEASURE
        return TaricDutyMeasureEvaluation(
            measures=ordered,
            base_measure=base_measure,
            candidate_measure=selected,
            effective_measure=selected if is_final else None,
            applicable_treatments=tuple(
                sorted(applicable_treatments, key=_duty_measure_sort_key)
            ),
            conditional_measures=tuple(
                sorted(conditional_measures, key=_duty_measure_sort_key)
            ),
            excluded_measures=tuple(sorted(set(excluded), key=_duty_measure_sort_key)),
            trade_remedy_measures=tuple(
                sorted(trade_remedies, key=_duty_measure_sort_key)
            ),
            condition_evidence=typed_condition_evidence,
            reviewer_questions=tuple(dict.fromkeys(reviewer_questions)),
            is_final=is_final,
            lookup_outcome=lookup_outcome,
        )

    def _select_duty_measure(
        self,
        measures: list[TaricDutyMeasure],
        *,
        origin_country: str | None = None,
    ) -> TaricDutyMeasure | None:
        """Select the applicable measure from parsed TARIC duty measures."""

        evaluation = self.evaluate_duty_measures(
            measures,
            origin_country=origin_country,
        )
        return evaluation.effective_measure

    async def get_valid_children(
        self,
        prefix: str,
        max_results: int = 10,
        language: str | None = None,
        include_ancestor_descriptions: bool = False,
        validate_declarability: bool = False,
        reference_date: date | str | None = None,
    ) -> list[tuple[str, str]]:
        """
        Get valid 10-digit TARIC codes under a given prefix from the local cache.

        Args:
            prefix: TARIC code prefix (e.g., "330210" for heading 3302.10)
            max_results: Maximum number of codes to return
            language: Optional UI language for user-facing descriptions.
            include_ancestor_descriptions: Include parent nomenclature text in
                each child description for deterministic consistency checks.
            validate_declarability: When true, confirm each candidate through the
                live TARIC declarability service. The default stays local-only so
                UI classification flows are not blocked by network availability.
            reference_date: Legal effective date for the nomenclature lookup.

        Returns:
            List of local leaf 10-digit TARIC codes under the prefix.
        """
        lookup_date = _coerce_reference_date(reference_date)
        if reference_date is not None and lookup_date != date.today():
            logger.warning(
                "Date-specific nomenclature is unavailable in the current-only TARIC cache "
                "for prefix %s on %s",
                prefix,
                lookup_date.isoformat(),
            )
            return []

        chapter = prefix[:2]
        language_code = taric_web_language(language)
        cache_file = TARIC_CACHE_DIR / f"{chapter}_{language_code}.json"
        if not cache_file.exists() and language_code != "en":
            cache_file = TARIC_CACHE_DIR / f"{chapter}_en.json"

        if not cache_file.exists():
            logger.warning(f"No cache file found for chapter {chapter}")
            return []

        try:
            # Running file I/O in thread to avoid blocking loop
            def read_json():
                with open(cache_file, encoding="utf-8") as f:
                    return json.load(f)

            data = await asyncio.to_thread(read_json)

            # Find all 10-digit codes starting with prefix
            valid_codes: list[tuple[str, str]] = []
            self._extract_codes_recursive(
                data,
                prefix,
                valid_codes,
                include_ancestor_descriptions=include_ancestor_descriptions,
            )

            if not validate_declarability:
                return valid_codes[:max_results]

            candidates = valid_codes[
                : max_results * 2
            ]  # Check more to account for invalid ones

            # Parallelize validation using gather
            semaphore = asyncio.Semaphore(4)

            async def validate(item):
                code = item[0]
                async with semaphore:
                    result = await self.check_declarable_status(code, reference_date=lookup_date)
                if result.status is not DeclarabilityStatus.AVAILABLE or result.is_declarable is None:
                    raise RuntimeError("Candidate declarability is unavailable")
                if len(code) == 10 and result.status is DeclarabilityStatus.AVAILABLE and result.is_declarable is True:
                    return item
                return None

            tasks = [validate(item) for item in candidates]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            if any(isinstance(result, BaseException) for result in results):
                raise RuntimeError("Candidate declarability is unavailable")

            validated = [res for res in results if res is not None]

            return validated[:max_results]

        except Exception as e:
            log_safe_event(logger, logging.ERROR, "taric.cache_read_failed", error=e)
            return []

    def _extract_codes_recursive(
        self,
        node: dict,
        prefix: str,
        results: list[tuple[str, str]],
        *,
        include_ancestor_descriptions: bool = False,
        ancestor_descriptions: list[str] | None = None,
    ):
        """Recursively extract codes from TARIC JSON tree."""
        ancestors = ancestor_descriptions or []
        if isinstance(node, dict):
            name = node.get("name", "")
            description = self._clean_cache_description(node.get("description", ""))
            children = node.get("children", [])
            next_ancestors = ancestors
            if description:
                next_ancestors = [*ancestors, description]

            # Only consider 10-digit codes that are leaf nodes (no children or children are only metadata)
            # A code is a leaf if it has empty children OR only has metadata nodes (with _6, _7 suffixes)
            is_leaf = not children or all(
                isinstance(c, dict) and "_" in c.get("name", "") for c in children
            )

            if len(name) == 10 and name.isdigit() and is_leaf:
                # Check if code matches prefix (allow for different prefix lengths)
                prefix_clean = prefix if len(prefix) <= 8 else prefix.rstrip("0")
                existing_codes = [r[0] for r in results] if results else []
                if name.startswith(prefix_clean) and name not in existing_codes:
                    desc = description.strip().rstrip(":").strip()
                    if include_ancestor_descriptions:
                        desc = self._join_description_path(next_ancestors)
                    results.append((name, desc))

            # Recurse into children
            for child in children:
                self._extract_codes_recursive(
                    child,
                    prefix,
                    results,
                    include_ancestor_descriptions=include_ancestor_descriptions,
                    ancestor_descriptions=next_ancestors,
                )
        elif isinstance(node, list):
            for item in node:
                self._extract_codes_recursive(
                    item,
                    prefix,
                    results,
                    include_ancestor_descriptions=include_ancestor_descriptions,
                    ancestor_descriptions=ancestors,
                )

    @staticmethod
    def _clean_cache_description(value: object) -> str:
        """Return plain text for a TARIC cache description."""

        text = str(value or "")
        text = re.sub(r"<\s*sup\s*>\s*3\s*<\s*/\s*sup\s*>", "3", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", " ", text)
        text = html.unescape(text)
        return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip().rstrip(":").strip()

    @staticmethod
    def _join_description_path(descriptions: list[str]) -> str:
        """Join ancestor descriptions while removing adjacent duplicates."""

        parts: list[str] = []
        for description in descriptions:
            cleaned = description.strip().rstrip(":").strip()
            if not cleaned or (parts and parts[-1] == cleaned):
                continue
            parts.append(cleaned)
        return ": ".join(parts)


def _failed_duty_measure_evaluation(
    outcome: TaricDutyLookupOutcome,
    *,
    error_code: str,
    reviewer_question: str,
) -> TaricDutyMeasureEvaluation:
    """Build a redacted failure evaluation without provider payload details."""

    return TaricDutyMeasureEvaluation(
        reviewer_questions=(reviewer_question,),
        lookup_outcome=outcome,
        lookup_error_code=error_code,
    )


def _duty_measure_kind(measure: TaricDutyMeasure) -> TaricDutyMeasureKind:
    """Classify a duty measure into a stable legal treatment family."""

    measure_type_id = measure.measure_type_id
    description = (measure.description or "").casefold()
    if measure_type_id in TRADE_REMEDY_DUTY_MEASURE_TYPES or any(
        token in description for token in ("anti-dumping", "countervailing")
    ):
        return TaricDutyMeasureKind.TRADE_REMEDY
    if measure_type_id in CUSTOMS_UNION_DUTY_MEASURE_TYPES or "customs union" in description:
        return TaricDutyMeasureKind.CUSTOMS_UNION
    if measure_type_id in SUSPENSION_DUTY_MEASURE_TYPES or "suspension" in description:
        return TaricDutyMeasureKind.SUSPENSION
    if measure_type_id in QUOTA_DUTY_MEASURE_TYPES or "quota" in description:
        return TaricDutyMeasureKind.QUOTA
    if measure_type_id in PREFERENCE_DUTY_MEASURE_TYPES or any(
        token in description for token in ("tariff preference", "preferential duty")
    ):
        return TaricDutyMeasureKind.PREFERENCE
    if measure_type_id in THIRD_COUNTRY_DUTY_MEASURE_TYPES or "third country duty" in description:
        return TaricDutyMeasureKind.BASE_DUTY
    return TaricDutyMeasureKind.OTHER_DUTY


def _duty_measure_sort_key(measure: TaricDutyMeasure) -> tuple[object, ...]:
    """Return a deterministic key independent of provider response order."""

    return (
        measure.kind.value,
        measure.measure_type_id if measure.measure_type_id is not None else 9999,
        measure.duty_rate if measure.duty_rate is not None else float("inf"),
        measure.regulation_id or "",
        measure.valid_from or "",
        measure.valid_to or "",
        measure.description or "",
        measure.duty_expression or "",
        measure.conditions,
        measure.footnotes,
    )


def _base_measure_sort_key(measure: TaricDutyMeasure) -> tuple[object, ...]:
    """Prioritize the explicit third-country measure over unknown duties."""

    return (
        0 if measure.kind is TaricDutyMeasureKind.BASE_DUTY else 1,
        *_duty_measure_sort_key(measure),
    )


def _effective_measure_sort_key(measure: TaricDutyMeasure) -> tuple[object, ...]:
    """Select the lowest applicable rate with deterministic legal tie-breaks."""

    kind_priority = {
        TaricDutyMeasureKind.CUSTOMS_UNION: 0,
        TaricDutyMeasureKind.PREFERENCE: 1,
        TaricDutyMeasureKind.SUSPENSION: 2,
        TaricDutyMeasureKind.QUOTA: 3,
        TaricDutyMeasureKind.BASE_DUTY: 4,
        TaricDutyMeasureKind.OTHER_DUTY: 5,
    }
    return (
        1 if measure.requires_manual_calculation else 0,
        measure.duty_rate if measure.duty_rate is not None else float("inf"),
        kind_priority.get(measure.kind, 9),
        *_duty_measure_sort_key(measure),
    )


def _required_measure_conditions(measure: TaricDutyMeasure) -> tuple[str, ...]:
    """Return explicit or conservative implicit evidence conditions."""

    if measure.conditions:
        return measure.conditions
    if measure.kind is TaricDutyMeasureKind.PREFERENCE:
        return ("preference_proof",)
    if measure.kind is TaricDutyMeasureKind.QUOTA:
        return ("quota_eligibility",)
    if measure.kind is TaricDutyMeasureKind.SUSPENSION:
        return ("suspension_eligibility",)
    return ()


def _normalize_taric_condition_evidence(
    condition_evidence: TaricConditionEvidenceInput | None,
) -> tuple[tuple[TaricConditionEvidence, ...], dict[str, bool]]:
    """Normalize legacy booleans and typed review evidence for evaluation."""

    if condition_evidence is None:
        return (), {}
    if isinstance(condition_evidence, Mapping):
        typed = tuple(
            TaricConditionEvidence(
                condition_key=condition,
                status="satisfied" if satisfied else "not_satisfied",
                reason="Explicit legacy condition determination.",
                determination_source="reviewer",
                reviewer_confirmed=True,
            )
            for condition, satisfied in sorted(condition_evidence.items())
        )
    else:
        typed = tuple(condition_evidence)
    resolved: dict[str, bool] = {}
    for item in typed:
        if item.status == "satisfied":
            resolved[item.condition_key] = True
        elif item.status == "not_satisfied":
            resolved[item.condition_key] = False
    return typed, resolved


def _condition_reviewer_question(measure: TaricDutyMeasure, condition: str) -> str:
    """Build a stable reviewer question for missing condition evidence."""

    label = (measure.description or measure.kind.value).strip().lower()
    return f"Confirm TARIC condition '{condition}' for {label}."


def _conditional_measure_can_change_outcome(
    measure: TaricDutyMeasure,
    selected: TaricDutyMeasure | None,
) -> bool:
    """Return whether unresolved evidence can change the payable duty outcome."""

    if measure.kind is TaricDutyMeasureKind.TRADE_REMEDY:
        return True
    if selected is None or measure.requires_manual_calculation:
        return True
    return measure.duty_rate != selected.duty_rate


def _measure_is_import_scope(measure: TaricDutyMeasure) -> bool:
    """Return whether a measure is applicable to import movement."""

    movement = (measure.trade_movement_code or "I").strip().upper()
    return movement in {"", "I", "IMPORT"}


def _measure_is_valid_on(measure: TaricDutyMeasure, lookup_date: date) -> bool:
    """Return whether the measure validity interval covers the lookup date."""

    valid_from = _parse_measure_date(measure.valid_from)
    valid_to = _parse_measure_date(measure.valid_to)
    if valid_from is not None and lookup_date < valid_from:
        return False
    return not (valid_to is not None and lookup_date > valid_to)


def _parse_measure_date(value: str | None) -> date | None:
    """Parse common TARIC validity date representations."""

    text = (value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _resolve_measure_type_id(value: int | None, label: str | None) -> int | None:
    """Resolve a numeric TARIC measure type from explicit IDs or labels."""

    if value is not None:
        return value

    label_lower = (label or "").lower()
    if not label_lower:
        return None
    for measure_type_id, known_label in MEASURE_TYPE_LABELS.items():
        if known_label.lower() == label_lower or known_label.lower() in label_lower:
            return measure_type_id
    return None


def _coerce_reference_date(value: date | str | None) -> date:
    """Return a TARIC reference date from a date/string value."""

    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        text = value.strip()
        for pattern in ("%Y-%m-%d", "%Y%m%d", "%d-%m-%Y", "%d/%m/%Y"):
            try:
                return datetime.strptime(text, pattern).date()
            except ValueError:
                continue
    return date.today()


def _parse_ad_valorem_rate(value: str | None) -> float | None:
    """Parse an ad-valorem percentage from a TARIC duty expression."""

    if not value:
        return None
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*%", value)
    if not match:
        return None
    return float(match.group(1).replace(",", "."))


def _warnings_to_measure_risks(
    warnings: list[RegulatoryWarning],
    *,
    code: str | None = None,
) -> list[TaricMeasureRisk]:
    """Convert regulatory warnings into structured declaration risks.

    Args:
        warnings: Legacy warning records from TARIC XML or content bundle.

    Returns:
        Deduplicated declaration-facing risk contracts.
    """

    risks: list[TaricMeasureRisk] = []
    seen: set[
        tuple[
            int | None,
            str,
            str | None,
            str | None,
            str | None,
            str | None,
            str | None,
        ]
    ] = set()
    for warning in warnings:
        risk = warning.to_measure_risk()
        if code and risk.code is None:
            risk.code = code
        key = (
            risk.measure_type_id,
            risk.label,
            risk.regulation_oj_ref,
            risk.origin_country,
            risk.additional_code.additional_code if risk.additional_code else None,
            risk.quota.order_number if risk.quota else None,
            risk.licence_or_restriction.document_code
            if risk.licence_or_restriction
            else None,
        )
        if key in seen:
            continue
        seen.add(key)
        risks.append(risk)
    return risks


def _build_regulatory_warning(
    *,
    measure_type_id: int,
    label: str,
    regulation_oj_ref: str | None = None,
    manufacturer_required: bool | None = None,
    origin_country: str | None = None,
    additional_code: str | None = None,
    metadata: dict[str, object] | None = None,
    valid_from: str | None = None,
    valid_to: str | None = None,
    duty_expression: str | None = None,
    quota_order_number: str | None = None,
    document_code: str | None = None,
    document_type_code: str | None = None,
    document_description: str | None = None,
    licence_required: bool | None = None,
    source_url: str | None = None,
) -> RegulatoryWarning:
    """Build a structured regulatory warning from TARIC measure metadata."""

    metadata = metadata or {}
    description = _metadata_text(metadata, "description")
    origin_country = origin_country or _metadata_text(metadata, "origin_country", "geographical_area_id")
    duty_expression = duty_expression or _metadata_text(metadata, "duty_expression", "dutyExpression")
    quota_order_number = quota_order_number or _metadata_text(metadata, "quota_order_number", "quotaOrderNumber")
    if not quota_order_number:
        quota_order_number = _extract_quota_order_number(description)
    document_code = document_code or _metadata_text(metadata, "document_code", "certificateCode", "documentCode")
    document_type_code = document_type_code or _metadata_text(
        metadata,
        "document_type_code",
        "certificateTypeCode",
        "documentTypeCode",
    )
    document_description = document_description or _metadata_text(
        metadata,
        "document_description",
        "certificateDescription",
        "documentDescription",
    )
    if not document_description:
        document_description = _infer_document_description(description)
    if not document_code:
        document_code = _extract_document_code(description)

    resolved_manufacturer_required = (
        manufacturer_required
        if manufacturer_required is not None
        else measure_type_id in ADD_MEASURE_TYPES
    )
    resolved_licence_required = (
        licence_required
        if licence_required is not None
        else _requires_licence(measure_type_id, description, document_description)
    )
    risk_decision = evaluate_taric_measure_risk(
        TaricMeasureRiskMatrixInput(
            measure_type_id=measure_type_id,
            label=label,
            description=description,
            additional_code=additional_code,
            manufacturer_required=resolved_manufacturer_required,
            quota_order_number=quota_order_number,
            document_type_code=document_type_code,
            document_code=document_code,
            document_description=document_description,
            licence_required=resolved_licence_required,
            proof_required=bool(document_code or document_type_code),
        )
    )
    review_fields = _review_fields_for_warning(
        risk_category=risk_decision.risk_category,
        manufacturer_required=resolved_manufacturer_required,
        additional_code_required=risk_decision.additional_code_required,
        licence_required=risk_decision.licence_required or risk_decision.proof_required,
        manual_signoff_required=risk_decision.manual_signoff_required,
    )

    return RegulatoryWarning(
        measure_type_id=measure_type_id,
        label=label,
        regulation_oj_ref=regulation_oj_ref,
        manufacturer_required=risk_decision.manufacturer_required,
        risk_category=risk_decision.risk_category,
        severity=risk_decision.severity,
        additional_code_required=risk_decision.additional_code_required,
        origin_country=origin_country,
        additional_code=additional_code,
        valid_from=_warning_date(valid_from),
        valid_to=_warning_date(valid_to),
        duty_expression=duty_expression,
        quota_order_number=quota_order_number,
        licence_required=risk_decision.licence_required,
        document_code=document_code,
        document_type_code=document_type_code,
        document_description=document_description,
        manual_signoff_required=risk_decision.manual_signoff_required,
        review_fields=review_fields,
        source_url=source_url,
        summary=description,
        metadata={
            key: value
            for key, value in metadata.items()
            if isinstance(value, str | int | float | bool) or value is None
        }
        | {
            "risk_rationale": risk_decision.rationale,
            "risk_controls": ", ".join(risk_decision.controls),
            "quota_claim_required": risk_decision.quota_claim_required,
            "proof_required": risk_decision.proof_required,
        },
    )


def _metadata_text(metadata: dict[str, object], *keys: str) -> str | None:
    """Return the first non-empty string-like metadata value for the keys."""

    for key in keys:
        value = metadata.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text and text.lower() != "none":
            return text
    return None


def _should_surface_regulatory_warning(warning: RegulatoryWarning) -> bool:
    """Return whether a matrix-classified warning needs declaration review."""

    return bool(
        warning.risk_category != "other"
        or warning.review_fields
        or warning.additional_code_required
        or warning.quota_order_number
        or warning.licence_required
        or warning.document_code
        or warning.document_type_code
        or warning.manual_signoff_required
    )


def _warning_date(value: str | None) -> date | str | None:
    """Return an ISO date as ``date`` while preserving non-ISO source text."""

    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return value


def _risk_category_for_measure(measure_type_id: int, description: str | None) -> str:
    """Classify TARIC measure IDs into user-facing risk buckets."""

    text = (description or "").lower()
    if measure_type_id in ADD_MEASURE_TYPES:
        return "add_cvd"
    if measure_type_id in QUOTA_MEASURE_TYPES or "quota" in text:
        return "quota"
    if measure_type_id in PROHIBITION_MEASURE_TYPES:
        if "licence" in text or "license" in text or "certificate" in text:
            return "licence"
        return "restriction"
    return "other"


def _severity_for_measure(risk_category: str, description: str | None) -> str:
    """Map a risk bucket and source text to a compact severity."""

    text = (description or "").lower()
    if risk_category == "restriction" and "prohibition" in text:
        return "blocked"
    if risk_category in {"add_cvd", "quota", "restriction", "licence"}:
        return "review_required"
    return "warning"


def _requires_licence(
    measure_type_id: int,
    description: str | None,
    document_description: str | None,
) -> bool:
    """Return whether a licence/proof check should be requested."""

    text = f"{description or ''} {document_description or ''}".lower()
    licence_tokens = (
        "licence",
        "license",
        "certificate",
        "authorisation",
        "authorization",
        "proof",
        "presentation of",
    )
    return measure_type_id in PROHIBITION_MEASURE_TYPES or any(token in text for token in licence_tokens)


def _review_fields_for_warning(
    *,
    risk_category: str,
    manufacturer_required: bool,
    additional_code_required: bool,
    licence_required: bool,
    manual_signoff_required: bool,
) -> list[str]:
    """Build stable field keys that the UI/export can use for review capture."""

    fields: list[str] = []
    if manufacturer_required:
        fields.append("manufacturer")
    if additional_code_required:
        fields.append("additional_taric_code")
    if risk_category == "quota":
        fields.append("quota_claim")
    if licence_required:
        fields.append("proof_or_licence")
    if manual_signoff_required:
        fields.append("manual_signoff")
    return list(dict.fromkeys(fields))


def _extract_quota_order_number(text: str | None) -> str | None:
    """Extract a TARIC quota order number from free text when present."""

    if not text:
        return None
    patterns = (
        r"\border\s+(?:number|no\.?)\s*[:#-]?\s*(\d{2}\.\d{4})",
        r"\bquota\s+(?:order\s+)?(?:number|no\.?)?\s*[:#-]?\s*(\d{2}\.\d{4})",
        r"\b(09\.\d{4})\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _extract_document_code(text: str | None) -> str | None:
    """Extract common TARIC document/certificate code shapes from text."""

    if not text:
        return None
    match = re.search(r"\b([A-Z]\d{3})\b", text)
    return match.group(1) if match else None


def _infer_document_description(text: str | None) -> str | None:
    """Infer a short licence/proof description from local TARIC note text."""

    if not text:
        return None
    text_lower = text.lower()
    if "import licence" in text_lower or "import license" in text_lower:
        return "Import licence"
    if "export licence" in text_lower or "export license" in text_lower:
        return "Export licence"
    if "certificate" in text_lower:
        return "Certificate/proof document"
    if "presentation of" in text_lower:
        return "Document presentation required"
    return None


def _find_text(node, tag_name: str) -> str | None:
    """Find text content of a child element by tag name suffix (namespace-tolerant)."""
    for elem in node.iter():
        if elem.tag.endswith(tag_name) and elem.text:
            return elem.text.strip()
    return None


def _find_all_text(node, *tag_names: str) -> tuple[str, ...]:
    """Find and deduplicate all namespace-tolerant child text values."""

    values: list[str] = []
    for elem in node.iter():
        if not elem.text or not any(elem.tag.endswith(tag_name) for tag_name in tag_names):
            continue
        value = elem.text.strip()
        if value and value not in values:
            values.append(value)
    return tuple(values)


def _find_int(node, tag_name: str) -> int | None:
    """Find an integer-valued child element by tag name suffix."""
    text = _find_text(node, tag_name)
    if text is not None:
        try:
            return int(text)
        except (ValueError, TypeError):
            pass
    return None
