"""Read the registered bank's published USD selling rate without using billing credentials."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
import re

import httpx

URL = "https://murc-kawasesouba.jp/fx/index.php"
POLICY = "mufg_jpy_tts"
JST = timezone(timedelta(hours=9))
# The bank does not publish a new quotation at midnight or on non-business days.
BANK_QUOTE_MAX_AGE_DAYS = 4

def published_quote_valid(day: date, now: datetime) -> bool:
    return 0 <= (now.astimezone(JST).date() - day).days < BANK_QUOTE_MAX_AGE_DAYS



@dataclass(frozen=True)
class BankQuote:
    day: date
    tts: Decimal

    @property
    def observed_at(self) -> datetime:
        # The publication gives a date, not a timestamp. Never extend its validity by reading it again.
        return datetime.combine(self.day, time.min, JST)


def parse_quote(document: str, now: datetime) -> BankQuote:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(document, "html.parser")
    headings = [tag.get_text(" ", strip=True) for tag in soup.find_all("h2")]
    if not any("三菱UFJ銀行公表の対顧客外国為替相場" in h for h in headings):
        raise ValueError("bank_quote_unavailable")
    dates = [match for h in headings if (match := re.match(r"^(\d{4})年(\d{1,2})月(\d{1,2})日現在", h))]
    if len(dates) != 1:
        raise ValueError("bank_quote_unavailable")
    day = date(*map(int, dates[0].groups()))
    if not published_quote_valid(day, now):
        raise ValueError("stale_fx")
    rates = []
    for table in soup.find_all("table"):
        rows = [[cell.get_text(" ", strip=True) for cell in tr.find_all(["td", "th"], recursive=False)]
                for tr in table.find_all("tr")]
        if not rows or rows[0][:5] != ["Currency", "通貨名", "略称 Code", "TTS", "TTB"]:
            continue
        for row in rows[1:]:
            if len(row) >= 5 and row[:3] == ["US Dollar", "米ドル", "USD"]:
                if not all(re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6})?", v) for v in row[3:5]):
                    raise ValueError("bank_quote_unavailable")
                sell, buy = map(Decimal, row[3:5])
                if not sell >= buy > 0:
                    raise ValueError("bank_quote_unavailable")
                rates.append(sell)
    if len(rates) != 1:
        raise ValueError("bank_quote_unavailable")
    return BankQuote(day, rates[0])


def read_quote() -> BankQuote:
    try:
        with httpx.stream("GET", URL, timeout=8, follow_redirects=False) as response:
            response.raise_for_status()
            data = bytearray()
            for part in response.iter_bytes(chunk_size=8192):
                data.extend(part)
                if len(data) > 160_000:
                    raise ValueError("bank_quote_unavailable")
        return parse_quote(data.decode("cp932"), datetime.now(timezone.utc))
    except (httpx.HTTPError, UnicodeError) as exc:
        raise ValueError("bank_quote_unavailable") from exc


def apply_quote(payload: dict, quote: BankQuote, now: datetime) -> dict:
    if not published_quote_valid(quote.day, now):
        raise ValueError("stale_fx")
    bound = (Decimal("0.95") / quote.tts).quantize(Decimal("0.0000000001"), rounding=ROUND_DOWN)
    updated = []
    for bucket in payload["buckets"]:
        if bucket["currency"] == "USD":
            updated.append(bucket)
            continue
        if bucket["currency"] != "JPY" or bucket.get("fx_source") != "bank_quote":
            raise ValueError("invalid_fx_source")
        prior = datetime.fromisoformat(bucket["fx_observed_at"])
        if prior.tzinfo is None or prior > now or quote.day < prior.astimezone(JST).date():
            raise ValueError("stale_fx")
        same_day = quote.day == prior.astimezone(JST).date()
        updated.append({**bucket, "usd_per_unit_lower_bound": str(
            min(Decimal(str(bucket["usd_per_unit_lower_bound"])), bound) if same_day else bound),
            "fx_observed_at": (prior if same_day else quote.observed_at).isoformat()})
    return {**payload, "buckets": updated, "bank_quote": {
        "source_url": URL, "publication_date": quote.day.isoformat(), "usd_tts_jpy": str(quote.tts)}}
