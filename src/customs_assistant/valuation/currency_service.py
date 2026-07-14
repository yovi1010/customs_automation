import asyncio
import datetime
import logging
import sqlite3
import threading
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

import defusedxml.ElementTree as ET
import httpx
from pydantic import BaseModel, Field, model_validator

from customs_assistant.core.config import ECBConfig, get_ecb_config
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.money import MoneyAmount

logger = logging.getLogger(__name__)


class ExchangeRate(BaseModel):
    currency: str
    rate: Decimal
    reference_date: datetime.date
    fetched_at: datetime.datetime = Field(default_factory=datetime.datetime.now)


class CustomsExchangeRateQuote(BaseModel):
    """Auditable declaration-grade currency quote.

    The rate is expressed as declaration-currency units per one transaction-
    currency unit. Conversion retains full ``Decimal`` precision; rounding is
    applied only when a declaration amount is requested.
    """

    transaction_currency: str
    declaration_currency: str
    requested_customs_date: datetime.date
    customs_reference_date: datetime.date
    observed_source_date: datetime.date | None = None
    rate: Decimal | None = Field(default=None, gt=0)
    source: str = ""
    status: Literal["available", "needs_review", "not_available"]
    reason: str = ""

    @model_validator(mode="after")
    def validate_availability(self) -> "CustomsExchangeRateQuote":
        """Require a rate and observed date only for an available quote."""

        self.transaction_currency = self.transaction_currency.strip().upper()
        self.declaration_currency = self.declaration_currency.strip().upper()
        if self.status == "available" and (
            self.rate is None or self.observed_source_date is None
        ):
            raise ValueError("an available customs exchange-rate quote requires rate and source date")
        if self.status == "not_available" and self.rate is not None:
            raise ValueError("an unavailable customs exchange-rate quote cannot carry an applicable rate")
        return self

    def convert(self, amount: MoneyAmount) -> MoneyAmount:
        """Convert a currency-labelled amount without intermediate rounding."""

        source_currency = (amount.currency or "").strip().upper()
        if not source_currency:
            raise ValueError("source money amount requires an explicit currency")
        if source_currency != self.transaction_currency:
            raise ValueError(
                "money currency does not match the customs exchange-rate quote"
            )
        if self.status != "available" or self.rate is None:
            raise ValueError("customs exchange-rate quote is not available for conversion")
        return MoneyAmount(
            amount=amount.amount * self.rate,
            currency=self.declaration_currency,
            original_text=amount.original_text,
        )

    def declaration_amount(self, amount: MoneyAmount) -> Decimal:
        """Return a two-decimal declaration output using ``ROUND_HALF_UP``."""

        currency = (amount.currency or "").strip().upper()
        if currency != self.declaration_currency:
            raise ValueError("money currency does not match the declaration currency")
        return amount.amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class UnsupportedCurrencyError(Exception):
    pass


class CurrencyService:
    def __init__(
        self, config: ECBConfig | None = None, db_path: str | None = None
    ):
        self.config = config or get_ecb_config()
        self.db_path = db_path or self.config.db_path
        self._lock = threading.RLock()
        # check_same_thread=False is required to share connection across threads,
        # but access must be serialized via lock.
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._init_db()

    def _init_db(self):
        with self._lock:
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS rates (
                    currency TEXT,
                    rate TEXT,
                    reference_date DATE,
                    source_date DATE,
                    fetched_at TIMESTAMP,
                    PRIMARY KEY (currency, reference_date)
                )
            """)
            columns = {
                row[1]
                for row in self._conn.execute("PRAGMA table_info(rates)").fetchall()
            }
            if "source_date" not in columns:
                self._conn.execute("ALTER TABLE rates ADD COLUMN source_date DATE")
            self._conn.commit()

    def close(self):
        """Close the database connection."""
        with self._lock:
            if self._conn:
                self._conn.close()
                self._conn = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def _get_penultimate_wednesday(self, date: datetime.date) -> datetime.date:
        """
        Calculate the penultimate Wednesday of the previous month.
        """
        # First day of current month
        first_day_of_current_month = date.replace(day=1)
        # Last day of previous month
        last_day_of_prev_month = first_day_of_current_month - datetime.timedelta(days=1)

        # Find all Wednesdays in prev month
        # Iterate backwards from last day
        wednesdays = []
        curr = last_day_of_prev_month
        while curr.month == last_day_of_prev_month.month:
            if curr.weekday() == 2:  # Wednesday is 2
                wednesdays.append(curr)
            curr -= datetime.timedelta(days=1)

        # wednesdays is list of Wednesdays in reverse order (latest first)
        # We need the penultimate (second to last in date order, so second in this list)
        if len(wednesdays) >= 2:
            return wednesdays[1]
        elif len(wednesdays) == 1:
            # Should practically not happen for valid months
            return wednesdays[0]
        else:
            raise ValueError(
                f"No Wednesdays found in {last_day_of_prev_month.strftime('%B %Y')}"
            )

    async def get_rate(self, currency: str, invoice_date: datetime.date) -> Decimal:
        """
        Get the exchange rate for the given currency and invoice date,
        using the customs rule: penultimate Wednesday of the previous month.
        """
        if currency == "EUR":
            return Decimal("1.0")

        ref_date = self._get_penultimate_wednesday(invoice_date)

        # Check cache
        cached = self._get_cached_rate(currency, ref_date)
        if cached:
            return cached

        # Fetch from ECB
        try:
            rate, fetched_date = await self._fetch_from_ecb(currency, ref_date)

            if fetched_date != ref_date:
                logger.info(
                    f"Rate for {currency} on {ref_date} not strictly found. "
                    f"Using fallback rate from {fetched_date} (Standard Customs Rule)."
                )

            self._cache_rate(currency, rate, ref_date, source_date=fetched_date)
            return rate
        except Exception as e:
            log_safe_event(
                logger,
                logging.ERROR,
                "valuation.currency_rate_fetch_failed",
                content=f"{currency}|{ref_date}",
                error=e,
            )

            # Fallback to last known rate
            fallback = self._get_latest_cached_before(currency, ref_date)
            if fallback:
                fallback_rate, fallback_date = fallback
                logger.warning(
                    f"Using fallback rate for {currency} from {fallback_date} "
                    f"instead of {ref_date}"
                )
                return fallback_rate

            raise UnsupportedCurrencyError(
                f"Could not fetch rate for {currency} on {ref_date} and no fallback available."
            ) from e

    def _get_cached_rate(self, currency: str, date: datetime.date) -> Decimal | None:
        with self._lock:
            cursor = self._conn.execute(
                "SELECT rate FROM rates WHERE currency = ? AND reference_date = ?",
                (currency, date.isoformat()),
            )
            row = cursor.fetchone()
        if row:
            return Decimal(row[0])
        return None

    def _get_latest_cached_before(
        self, currency: str, date: datetime.date
    ) -> tuple[Decimal, datetime.date] | None:
        with self._lock:
            cursor = self._conn.execute(
                "SELECT rate, reference_date FROM rates WHERE currency = ? AND reference_date < ? ORDER BY reference_date DESC LIMIT 1",
                (currency, date.isoformat()),
            )
            row = cursor.fetchone()
        if row:
            return Decimal(row[0]), datetime.date.fromisoformat(row[1])
        return None

    def _get_cached_observation(
        self,
        currency: str,
        date: datetime.date,
    ) -> tuple[Decimal, datetime.date] | None:
        """Return an exact-reference cached rate with its observed source date."""

        with self._lock:
            cursor = self._conn.execute(
                "SELECT rate, source_date FROM rates WHERE currency = ? AND reference_date = ?",
                (currency, date.isoformat()),
            )
            row = cursor.fetchone()
        if not row:
            return None
        source_date = datetime.date.fromisoformat(row[1]) if row[1] else date
        return Decimal(row[0]), source_date

    def _cache_rate(
        self,
        currency: str,
        rate: Decimal,
        date: datetime.date,
        *,
        source_date: datetime.date | None = None,
    ):
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO rates "
                "(currency, rate, reference_date, source_date, fetched_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    currency,
                    str(rate),
                    date.isoformat(),
                    (source_date or date).isoformat(),
                    datetime.datetime.now().isoformat(),
                ),
            )

    async def get_customs_exchange_rate_quote(
        self,
        transaction_currency: str,
        customs_date: datetime.date,
        *,
        declaration_currency: str = "EUR",
    ) -> CustomsExchangeRateQuote:
        """Return a strict historical quote without arbitrary stale fallback.

        Only EUR and BGN declaration outputs are supported by this customs
        boundary. Provider failure becomes an explicit unavailable quote.
        """

        source_currency = transaction_currency.strip().upper()
        target_currency = declaration_currency.strip().upper()
        reference_date = self._get_penultimate_wednesday(customs_date)
        if not source_currency:
            return CustomsExchangeRateQuote(
                transaction_currency="UNKNOWN",
                declaration_currency=target_currency or "EUR",
                requested_customs_date=customs_date,
                customs_reference_date=reference_date,
                status="not_available",
                reason="Transaction currency is missing.",
            )
        if target_currency not in {"EUR", "BGN"}:
            return CustomsExchangeRateQuote(
                transaction_currency=source_currency,
                declaration_currency=target_currency,
                requested_customs_date=customs_date,
                customs_reference_date=reference_date,
                status="not_available",
                reason="Declaration currency is not supported by the strict customs quote.",
            )
        if source_currency == target_currency:
            return CustomsExchangeRateQuote(
                transaction_currency=source_currency,
                declaration_currency=target_currency,
                requested_customs_date=customs_date,
                customs_reference_date=reference_date,
                observed_source_date=reference_date,
                rate=Decimal("1"),
                source="Currency identity",
                status="available",
            )

        source_per_eur: Decimal
        observed_date = reference_date
        source_label = ""
        if source_currency == "EUR":
            source_per_eur = Decimal("1")
            source_label = "EUR base currency"
        elif source_currency == "BGN":
            source_per_eur = Decimal("1.95583")
            source_label = "Bulgarian National Bank fixed EUR/BGN rate"
        else:
            observation = self._get_cached_observation(source_currency, reference_date)
            if observation is None:
                try:
                    observation = await self._fetch_from_ecb(source_currency, reference_date)
                except Exception as exc:
                    logger.warning(
                        "Strict customs exchange rate unavailable for %s on %s: %s",
                        source_currency,
                        reference_date,
                        type(exc).__name__,
                    )
                    return CustomsExchangeRateQuote(
                        transaction_currency=source_currency,
                        declaration_currency=target_currency,
                        requested_customs_date=customs_date,
                        customs_reference_date=reference_date,
                        status="not_available",
                        reason="Exact-reference customs exchange-rate retrieval failed; stale cache was not used.",
                    )
                self._cache_rate(
                    source_currency,
                    observation[0],
                    reference_date,
                    source_date=observation[1],
                )
            source_per_eur, observed_date = observation
            if observed_date > reference_date or (reference_date - observed_date).days > 7:
                candidate_target_per_eur = (
                    Decimal("1") if target_currency == "EUR" else Decimal("1.95583")
                )
                return CustomsExchangeRateQuote(
                    transaction_currency=source_currency,
                    declaration_currency=target_currency,
                    requested_customs_date=customs_date,
                    customs_reference_date=reference_date,
                    observed_source_date=observed_date,
                    rate=(candidate_target_per_eur / source_per_eur),
                    source="ECB SDMX historical observation",
                    status="needs_review",
                    reason="Observed ECB date is outside the accepted reference-date window.",
                )
            source_label = "ECB SDMX historical observation"

        target_per_eur = Decimal("1") if target_currency == "EUR" else Decimal("1.95583")
        direct_rate = target_per_eur / source_per_eur
        target_label = (
            ""
            if target_currency == "EUR"
            else "; Bulgarian National Bank fixed EUR/BGN conversion"
        )
        return CustomsExchangeRateQuote(
            transaction_currency=source_currency,
            declaration_currency=target_currency,
            requested_customs_date=customs_date,
            customs_reference_date=reference_date,
            observed_source_date=observed_date,
            rate=direct_rate,
            source=f"{source_label}{target_label}",
            status="available",
        )

    async def _fetch_from_ecb(
        self, currency: str, date: datetime.date
    ) -> tuple[Decimal, datetime.date]:
        # SDMX URL
        # Fetch a reasonable range ending on date to find the most recent published rate
        start_date = date - datetime.timedelta(days=30)
        url = self.config.api_url.format(currency=currency)
        params = {
            "startPeriod": start_date.isoformat(),
            "endPeriod": date.isoformat(),
            "detail": "dataonly",
        }

        max_retries = 3
        last_exception = None

        for attempt in range(max_retries):
            try:
                async with httpx.AsyncClient() as client:
                    response = await client.get(url, params=params, timeout=10)

                if response.status_code == 404:
                    raise UnsupportedCurrencyError(
                        f"Currency {currency} not found in ECB data"
                    )

                if response.status_code == 502:
                    logger.warning(
                        f"502 Bad Gateway from ECB (attempt {attempt+1}/{max_retries}). Retrying..."
                    )
                    await asyncio.sleep(1 * (2**attempt))
                    if attempt == max_retries - 1:
                        response.raise_for_status()  # Will raise 502 error
                    continue

                response.raise_for_status()
                break  # Success

            except (httpx.TimeoutException, httpx.NetworkError) as e:
                last_exception = e
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "valuation.ecb_network_error",
                    error=e,
                    metrics={"attempt": attempt + 1, "max_retries": max_retries},
                )
                if attempt < max_retries - 1:
                    await asyncio.sleep(1 * (2**attempt))
                else:
                    raise last_exception
            except Exception as e:
                # If it's the UnsupportedCurrencyError, re-raise immediately
                if isinstance(e, UnsupportedCurrencyError):
                    raise
                # Other HTTP errors
                raise e
        else:
            # If loop finished without breaking
            if last_exception:
                raise last_exception
            # Fallback if somehow loop exits without exception (e.g. 502 flow without explicit raise)
            raise ValueError(
                f"Failed to fetch rate for {currency} after {max_retries} attempts"
            )

        # Parse XML
        try:
            root = ET.fromstring(response.content)
            observations = []

            # SDMX 2.1 generic data format: Obs elements contain child elements
            # <generic:Obs>
            #   <generic:ObsDimension value="2025-12-22"/>
            #   <generic:ObsValue value="1.6168"/>
            # </generic:Obs>
            for elem in root.iter():
                tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
                if tag == "Obs":
                    obs_date = None
                    obs_val = None
                    for child in elem:
                        child_tag = (
                            child.tag.split("}")[-1] if "}" in child.tag else child.tag
                        )
                        if child_tag == "ObsDimension":
                            obs_date = child.attrib.get("value")
                        elif child_tag == "ObsValue":
                            obs_val = child.attrib.get("value")
                    if obs_date and obs_val:
                        observations.append((obs_date, obs_val))

            if not observations:
                raise ValueError(f"No rate data found in response for {currency}")

            # Sort by date
            observations.sort(key=lambda x: x[0])

            # Return the closest rate on or before target date
            best_date_str, best_rate = observations[-1]
            return Decimal(best_rate), datetime.date.fromisoformat(best_date_str)

        except ET.ParseError as e:
            raise ValueError("Failed to parse ECB response") from e

    async def to_eur(
        self, amount: Decimal, currency: str, invoice_date: datetime.date
    ) -> Decimal:
        """
        Convert the amount to EUR using the applicable exchange rate.
        """
        if currency == "EUR":
            return amount

        rate = await self.get_rate(currency, invoice_date)

        # ECB rates are quantity of foreign currency per 1 EUR.
        # e.g., 1 EUR = 1.10 USD.
        # So to get EUR from USD: Amount / Rate
        if rate == 0:
            raise ValueError(f"Exchange rate for {currency} is zero, cannot divide.")

        return amount / rate

    async def convert(
        self, amount: Decimal, from_currency: str, to_currency: str, date: datetime.date
    ) -> Decimal:
        """
        Convert an amount from one currency to another using ECB rates.
        Cross-rates via EUR are used.
        """
        if from_currency == to_currency:
            return amount

        # Convert to EUR first
        amount_eur = await self.to_eur(amount, from_currency, date)
        # If target is EUR, we are done
        if to_currency == "EUR":
            return amount_eur

        # Convert EUR to target currency
        # Rate is Target/EUR, so: EUR * Rate = Target
        target_rate = await self.get_rate(to_currency, date)
        return amount_eur * target_rate
