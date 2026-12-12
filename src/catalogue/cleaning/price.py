"""Price parsing: messy strings such as 'Rs. 45,999.00' -> Decimal('45999.00')."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_NUMBER_TOKEN = re.compile(r"\d[\d.,]*\d|\d")

# (regex, ISO code); first match wins
_CURRENCY_MARKERS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bpkr\b|(?<![a-z])rs(?![a-z])|₨|rupee", re.I), "PKR"),
    (re.compile(r"\busd\b|\$", re.I), "USD"),
    (re.compile(r"\baed\b|dirham", re.I), "AED"),
    (re.compile(r"\beur\b|€", re.I), "EUR"),
    (re.compile(r"\bgbp\b|£", re.I), "GBP"),
    (re.compile(r"\binr\b|₹", re.I), "INR"),
]


def _parse_number_token(token: str) -> Decimal | None:
    has_comma, has_dot = "," in token, "." in token
    if has_comma and has_dot:
        if token.rfind(",") > token.rfind("."):  # European style 1.234,56
            token = token.replace(".", "").replace(",", ".")
        else:  # 1,234.56
            token = token.replace(",", "")
    elif has_comma:
        parts = token.split(",")
        if len(parts) == 2 and 1 <= len(parts[1]) <= 2:  # '45,99' -> decimal comma
            token = parts[0] + "." + parts[1]
        else:  # '45,999' or Pakistani grouping '1,29,999'
            token = token.replace(",", "")
    elif has_dot:
        parts = token.split(".")
        if len(parts) > 2:  # '1.234.567'
            token = token.replace(".", "")
        elif len(parts[1]) == 3 and 1 <= len(parts[0]) <= 3 and parts[0] != "0":
            token = parts[0] + parts[1]  # '45.999' is thousands: nobody prices in 3 decimals
    try:
        return Decimal(token)
    except InvalidOperation:
        return None


def extract_amounts(raw: object) -> list[Decimal]:
    """Every price-like number in the string, in order, rounded to 2 decimals."""
    if raw is None:
        return []
    amounts = []
    for token in _NUMBER_TOKEN.findall(str(raw)):
        value = _parse_number_token(token)
        if value is not None:
            amounts.append(value.quantize(Decimal("0.01")))
    return amounts


def parse_price(raw: object) -> Decimal | None:
    """The price in `raw`. If several amounts are present (a range, or sale plus original
    price in one string) the LOWEST is returned; use `extract_amounts` to detect that case."""
    amounts = extract_amounts(raw)
    return min(amounts) if amounts else None


def detect_currency(*sources: object, default: str = "PKR") -> str:
    """ISO currency code from a currency field or from symbols/words in the price text."""
    for source in sources:
        if source is None:
            continue
        text = str(source).strip()
        if re.fullmatch(r"[A-Za-z]{3}", text):
            return text.upper()
    for source in sources:
        if source is None:
            continue
        for pattern, code in _CURRENCY_MARKERS:
            if pattern.search(str(source)):
                return code
    return default
