"""Read a posting's salary text into numbers, where it gives numbers.

    parse("USD 120000-150000 per year")  ->  {"min": 120000, "max": 150000, "currency": "USD", "period": "year"}

Amounts are compared only as yearly figures, only when the posting states a period, and only
when its currency is the user's. There is no currency conversion.
"""
from __future__ import annotations

import re

SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY", "zł": "PLN", "R$": "BRL",
           "C$": "CAD", "CA$": "CAD", "A$": "AUD", "AU$": "AUD", "S$": "SGD", "US$": "USD"}
CODES = {"USD", "EUR", "GBP", "INR", "CAD", "AUD", "CHF", "SEK", "NOK", "DKK", "PLN", "SGD", "JPY", "BRL", "MXN",
         "NZD", "ZAR", "AED", "ILS", "CZK", "HUF", "RON", "TRY", "HKD", "CNY", "KRW", "PHP", "IDR", "MYR", "THB"}
PERIODS = {"year": ("year", "yr", "annum", "annual", "annually", "yearly", "p.a", "pa"),
           "month": ("month", "mo", "monthly"), "week": ("week", "wk", "weekly"),
           "day": ("day", "daily"), "hour": ("hour", "hr", "hourly")}
PER_YEAR = {"year": 1, "month": 12, "week": 52, "day": 260, "hour": 2080}

_NUMBER = re.compile(r"(\d{1,3}(?:[,.\s'’]\d{3})+|\d+(?:\.\d+)?)\s*([kKmM])?(?![a-zA-Z0-9])")
_SYMBOL = re.compile("|".join(re.escape(s) for s in sorted(SYMBOLS, key=len, reverse=True)))
_PERIOD = re.compile(r"(?:per|/|a|an|each)\s*(" + "|".join(w.replace(".", r"\.") for words in PERIODS.values()
                                                          for w in words) + r")\b|\b(annual|annually|yearly|monthly|"
                     r"weekly|daily|hourly|p\.a\.?)(?![a-z])", re.I)


def _amount(digits: str, suffix: str | None) -> float:
    if re.fullmatch(r"\d{1,3}(?:[,.\s'’]\d{3})+", digits):
        value = float(re.sub(r"[,.\s'’]", "", digits))        # 120,000 / 70.000 / 85 000 / 110'000
    else:
        value = float(digits)
    return value * {"k": 1e3, "m": 1e6}.get((suffix or "").lower(), 1)


def parse(text) -> dict | None:
    """{min, max, currency, period} from salary text, or None when it holds no amount."""
    if not text or not isinstance(text, str):
        return None
    numbers = [_amount(d, s) for d, s in _NUMBER.findall(text)]
    numbers = [n for n in numbers if n > 0]
    if not numbers:
        return None
    low, high = numbers[0], numbers[1] if len(numbers) > 1 else numbers[0]
    if high < low:
        low, high = high, low
    elif low < 1000 <= high and re.search(r"\d\s*[-–—]|to", text) and high / max(low, 1) >= 100:
        low *= 1000                         # "120-150k" read as 120 and 150000
    code = next((c for c in re.findall(r"\b[A-Z]{3}\b", text) if c in CODES), None)
    if code is None:
        symbol = _SYMBOL.search(text)
        code = SYMBOLS[symbol.group(0)] if symbol else None
    period = None
    found = _PERIOD.search(text)
    if found:
        word = (found.group(1) or found.group(2)).lower().rstrip(".")
        period = next((name for name, words in PERIODS.items() if word in words or word.rstrip(".") in words), None)
    as_int = lambda n: int(n) if float(n).is_integer() else n
    return {"min": as_int(low), "max": as_int(high), "currency": code, "period": period}


def yearly(amount, period: str | None) -> float | None:
    """The amount as a yearly figure, or None when the period is not stated."""
    if amount is None or period not in PER_YEAR:
        return None
    return amount * PER_YEAR[period]


def below_expectation(parsed: dict | None, wanted: dict | None) -> bool:
    """True when the top of the posting's range, per year, is under what the user expects.

    Only when both state a period and the currencies are the same; otherwise nothing is concluded.
    """
    if not parsed or not wanted or not wanted.get("expected") or not wanted.get("currency"):
        return False
    if parsed.get("currency") != wanted["currency"]:
        return False
    top = yearly(parsed.get("max"), parsed.get("period"))
    expected = yearly(wanted["expected"], wanted.get("period") or "year")
    return top is not None and expected is not None and top < expected
