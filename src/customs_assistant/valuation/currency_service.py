import datetime
import logging
import sqlite3
import xml.etree.ElementTree as ET
from decimal import Decimal
from typing import Optional, Tuple

import requests
from pydantic import BaseModel, Field

from customs_assistant.core.config import ECBConfig, get_ecb_config

logger = logging.getLogger(__name__)

class ExchangeRate(BaseModel):
    currency: str
    rate: Decimal
    reference_date: datetime.date
    fetched_at: datetime.datetime = Field(default_factory=datetime.datetime.now)

class UnsupportedCurrencyError(Exception):
    pass

class CurrencyService:
    def __init__(self, config: Optional[ECBConfig] = None, db_path: Optional[str] = None):
        self.config = config or get_ecb_config()
        self.db_path = db_path or self.config.db_path
        self._init_db()

    def _init_db(self):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS rates (
                    currency TEXT,
                    rate TEXT,
                    reference_date DATE,
                    fetched_at TIMESTAMP,
                    PRIMARY KEY (currency, reference_date)
                )
            """)
        finally:
            conn.close()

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
            if curr.weekday() == 2: # Wednesday is 2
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
            raise ValueError(f"No Wednesdays found in {last_day_of_prev_month.strftime('%B %Y')}")

    def get_rate(self, currency: str, invoice_date: datetime.date) -> Decimal:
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
        # Fetch from ECB
        try:
            rate, fetched_date = self._fetch_from_ecb(currency, ref_date)
            
            if fetched_date != ref_date:
                logger.info(
                    f"Rate for {currency} on {ref_date} not strictly found. "
                    f"Using fallback rate from {fetched_date} (Standard Customs Rule)."
                )
            
            self._cache_rate(currency, rate, ref_date)
            return rate
        except Exception as e:
            logger.error(f"Failed to fetch rate for {currency} on {ref_date}: {e}")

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

    def _get_cached_rate(self, currency: str, date: datetime.date) -> Optional[Decimal]:
        conn = sqlite3.connect(self.db_path)
        try:
            cursor = conn.execute(
                "SELECT rate FROM rates WHERE currency = ? AND reference_date = ?",
                (currency, date.isoformat())
            )
            row = cursor.fetchone()
            if row:
                return Decimal(row[0])
        finally:
            conn.close()
        return None

    def _get_latest_cached_before(self, currency: str, date: datetime.date) -> Optional[Tuple[Decimal, datetime.date]]:
        conn = sqlite3.connect(self.db_path)
        try:
            cursor = conn.execute(
                "SELECT rate, reference_date FROM rates WHERE currency = ? AND reference_date < ? ORDER BY reference_date DESC LIMIT 1",
                (currency, date.isoformat())
            )
            row = cursor.fetchone()
            if row:
                return Decimal(row[0]), datetime.date.fromisoformat(row[1])
        finally:
            conn.close()
        return None

    def _cache_rate(self, currency: str, rate: Decimal, date: datetime.date):
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO rates (currency, rate, reference_date, fetched_at) VALUES (?, ?, ?, ?)",
                    (currency, str(rate), date.isoformat(), datetime.datetime.now().isoformat())
                )
        finally:
            conn.close()

    def _fetch_from_ecb(self, currency: str, date: datetime.date) -> Tuple[Decimal, datetime.date]:
        # SDMX URL
        # Fetch a reasonable range ending on date to find the most recent published rate
        start_date = date - datetime.timedelta(days=30)
        url = self.config.api_url.format(currency=currency)
        params = {
            "startPeriod": start_date.isoformat(),
            "endPeriod": date.isoformat(),
            "detail": "dataonly"
        }

        response = requests.get(url, params=params, timeout=10)
        if response.status_code == 404:
             raise UnsupportedCurrencyError(f"Currency {currency} not found in ECB data")
        response.raise_for_status()

        # Parse XML
        try:
            root = ET.fromstring(response.content)
            observations = []

            # Generic traversal to find Obs elements with TIME_PERIOD and OBS_VALUE
            # SDMX 2.1 generic data structure
            for elem in root.iter():
                # We look for elements that have both attributes
                if 'TIME_PERIOD' in elem.attrib and 'OBS_VALUE' in elem.attrib:
                    obs_date = elem.attrib['TIME_PERIOD']
                    obs_val = elem.attrib['OBS_VALUE']
                    observations.append((obs_date, obs_val))

            if not observations:
                raise ValueError(f"No rate data found in response for {currency}")

            # Sort by date
            observations.sort(key=lambda x: x[0])

            # Return the last one (closest to our target date, <= date)
            # Return the last one (closest to our target date, <= date)
            best_date_str, best_rate = observations[-1]
            return Decimal(best_rate), datetime.date.fromisoformat(best_date_str)

        except ET.ParseError as e:
            raise ValueError("Failed to parse ECB response") from e

    def to_eur(self, amount: Decimal, currency: str, invoice_date: datetime.date) -> Decimal:
        """
        Convert the amount to EUR using the applicable exchange rate.
        """
        if currency == "EUR":
            return amount

        rate = self.get_rate(currency, invoice_date)

        # ECB rates are quantity of foreign currency per 1 EUR.
        # e.g., 1 EUR = 1.10 USD.
        # So to get EUR from USD: Amount / Rate
        if rate == 0:
            raise ValueError(f"Exchange rate for {currency} is zero, cannot divide.")

        return amount / rate

    def convert(self, amount: Decimal, from_currency: str, to_currency: str, date: datetime.date) -> Decimal:
        """
        Convert an amount from one currency to another using ECB rates.
        Cross-rates via EUR are used.
        """
        if from_currency == to_currency:
            return amount

        # Convert to EUR first
        amount_eur = self.to_eur(amount, from_currency, date)
        
        # If target is EUR, we are done
        if to_currency == "EUR":
            return amount_eur
            
        # Convert EUR to target currency
        # Rate is Target/EUR, so: EUR * Rate = Target
        target_rate = self.get_rate(to_currency, date)
        return amount_eur * target_rate
