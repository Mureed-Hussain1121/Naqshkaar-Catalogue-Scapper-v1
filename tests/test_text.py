import pytest

from catalogue.cleaning.text import (
    cap,
    clean_text,
    clean_title,
    normalize_urls,
    parse_availability,
)


def test_clean_text_strips_html_keeps_paragraphs():
    out = clean_text("<p>Comfy <b>sofa</b>.</p><p>Two&nbsp;seats &amp; more</p><br>Line")
    assert out == "Comfy sofa.\n\nTwo seats & more\n\nLine"


def test_clean_text_removes_scripts_and_styles():
    assert clean_text("<style>p{}</style><script>alert(1)</script><p>Hi</p>") == "Hi"


def test_clean_text_whitespace_and_invisible_characters():
    assert clean_text("  a \u200b  b\t\tc \n\n\n\n d  ") == "a b c\n\nd"


def test_clean_text_not_html_when_only_comparison_signs():
    assert clean_text("5 < 6 and 7 > 3") == "5 < 6 and 7 > 3"


@pytest.mark.parametrize("value", [None, "", "   ", "<p> </p>", "\u200b"])
def test_clean_text_empty_becomes_none(value):
    assert clean_text(value) is None


def test_clean_text_max_len():
    assert len(clean_text("x" * 100, max_len=10)) == 10


def test_clean_title_is_single_line_and_trimmed():
    assert clean_title("  Elena \n 3 Seater\t<b>Sofa</b> ") == "Elena 3 Seater Sofa"


def test_clean_title_cuts_long_titles_at_a_word_boundary():
    title = clean_title("word " * 100)
    assert len(title) <= 250 and title.endswith("…") and not title.endswith(" …")


def test_cap():
    assert cap(None, 5) is None and cap("abcdefgh", 5) == "abcde"


def test_normalize_urls_makes_absolute_filters_and_dedupes():
    urls = [
        "//cdn.test/a.jpg",
        "/b.jpg",
        "data:image/png;base64,AAA",
        "https://x.test/b.jpg#zoom",
        "ftp://x.test/c.jpg",
        "",
        "  https://x.test/d.jpg  ",
        "javascript:void(0)",
    ]
    assert normalize_urls(urls, base="https://x.test/p/1") == [
        "https://cdn.test/a.jpg",
        "https://x.test/b.jpg",
        "https://x.test/d.jpg",
    ]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://schema.org/InStock", True),
        ("InStock", True),
        ("In Stock", True),
        ("Available", True),
        ("LimitedAvailability", True),
        ("https://schema.org/OutOfStock", False),
        ("Out of stock", False),
        ("SoldOut", False),
        ("Unavailable", False),
        ("Not available", False),
        ("Discontinued", False),
        ("PreOrder", None),
        ("Backorder", None),
        ("", None),
        (None, None),
        ("whatever", None),
    ],
)
def test_parse_availability(raw, expected):
    assert parse_availability(raw) is expected
