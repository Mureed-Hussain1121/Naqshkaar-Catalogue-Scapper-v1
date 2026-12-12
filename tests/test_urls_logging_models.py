import io
import json
import logging

import pytest
from pydantic import ValidationError

from catalogue.core.logging import configure_logging, event, get_logger, redact, register_secret
from catalogue.core.urls import canonical_url, stable_id_from_url
from catalogue.schema import CleanProduct, RawProduct


def test_canonical_url_removes_noise_but_keeps_variants():
    assert (
        canonical_url("HTTPS://Shop.Test/p/Sofa/?utm_source=x&b=2&a=1&fbclid=z#reviews")
        == "https://shop.test/p/Sofa?a=1&b=2"
    )
    assert canonical_url("https://shop.test/") == "https://shop.test/"
    assert canonical_url("https://shop.test/p?variant=1") != canonical_url(
        "https://shop.test/p?variant=2"
    )


def test_stable_id_is_stable_and_ignores_tracking():
    a = stable_id_from_url("https://shop.test/p/sofa?utm_campaign=1")
    b = stable_id_from_url("https://SHOP.test/p/sofa/")
    assert a == b and len(a) == 16
    assert a != stable_id_from_url("https://shop.test/p/chair")


def test_redact_masks_credentials_and_keys():
    assert redact("postgresql://user:hunter2@host/db") == "postgresql://user:***@host/db"
    assert "abc123" not in redact("api_secret=abc123 and password: abc123")
    assert redact("nothing secret here") == "nothing secret here"


def test_registered_secrets_are_masked_everywhere():
    register_secret("SuperSecretValue")
    assert redact("the value SuperSecretValue leaked") == "the value *** leaked"


def test_logger_formats_fields_and_redacts_them():
    stream = io.StringIO()
    configure_logging("INFO", stream=stream)
    event(get_logger("test"), "fetching", url="https://shop.test/p", token="token=abcd1234")
    event(get_logger("test"), "debug only", level=logging.DEBUG)
    out = stream.getvalue()
    assert "fetching" in out and "url=https://shop.test/p" in out
    assert "abcd1234" not in out and "debug only" not in out


def test_raw_product_rejects_unknown_fields_and_defaults_are_empty():
    with pytest.raises(ValidationError):
        RawProduct(store_slug="s", source_url="https://x.test", pricee_raw="typo")
    raw = RawProduct(store_slug="s", source_url="https://x.test")
    assert raw.image_urls == [] and raw.spec_table == {} and raw.category_path == []


def test_clean_product_serialises_to_json():
    product = CleanProduct(
        store_slug="s",
        source_product_id="1",
        source_url="https://x.test/p",
        product_url="https://x.test/p",
        title="T",
        price="45999.00",
    )
    data = json.loads(product.model_dump_json())
    assert (
        data["price"] == "45999.00" and data["currency"] == "PKR" and data["needs_review"] is False
    )
