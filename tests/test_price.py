from decimal import Decimal

import pytest

from catalogue.cleaning.price import detect_currency, extract_amounts, parse_price


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Rs. 45,999", "45999.00"),
        ("Rs.45999/-", "45999.00"),
        ("PKR 45,999.00", "45999.00"),
        ("₨ 12,500", "12500.00"),
        ("45999", "45999.00"),
        (45999, "45999.00"),
        (45999.5, "45999.50"),
        ("1,29,999", "129999.00"),  # Pakistani/Indian digit grouping
        ("1,234,567.89", "1234567.89"),
        ("45.999", "45999.00"),  # dot used as thousands separator
        ("1.234.567", "1234567.00"),
        ("1.234,56", "1234.56"),  # European style
        ("45,99", "45.99"),  # decimal comma
        ("0.5", "0.50"),
        ("  Rs 3,500  ", "3500.00"),
        ("$ 199.99", "199.99"),
    ],
)
def test_parse_price(raw, expected):
    assert parse_price(raw) == Decimal(expected)


@pytest.mark.parametrize("raw", [None, "", "Call for price", "N/A", "Rs."])
def test_parse_price_returns_none_when_there_is_no_number(raw):
    assert parse_price(raw) is None


def test_several_amounts_returns_lowest_and_extract_amounts_shows_them_all():
    raw = "Rs. 59,999 Rs. 45,999"
    assert parse_price(raw) == Decimal("45999.00")
    assert extract_amounts(raw) == [Decimal("59999.00"), Decimal("45999.00")]
    assert extract_amounts("10,000 - 15,000") == [Decimal("10000.00"), Decimal("15000.00")]


@pytest.mark.parametrize(
    "sources,expected",
    [
        (("PKR", None), "PKR"),
        (("usd",), "USD"),
        ((None, "Rs. 100"), "PKR"),
        ((None, "₨ 100"), "PKR"),
        ((None, "$ 100"), "USD"),
        ((None, "€ 100"), "EUR"),
        ((None, "100"), "PKR"),  # default
        (("Rupees", "100"), "PKR"),
        (("garbage123", "AED 50"), "AED"),
    ],
)
def test_detect_currency(sources, expected):
    assert detect_currency(*sources) == expected


def test_detect_currency_custom_default():
    assert detect_currency(None, "100", default="USD") == "USD"
