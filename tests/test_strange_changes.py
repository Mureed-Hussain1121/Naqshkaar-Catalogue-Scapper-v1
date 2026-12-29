"""Changes that cannot be right wait for a person: a price, a name, all pictures."""

from decimal import Decimal

import pytest
from sqlalchemy import text
from typer.testing import CliRunner

from catalogue.cli import app
from catalogue.db import repository as repo
from catalogue.db import strange
from catalogue.db.session import session_scope
from test_storefront import SOFAS, rows, shop  # noqa: F401 - a fixture


@pytest.mark.parametrize(
    ("old", "new", "held"),
    [
        ("45000", "18000", False),  # exactly 60 % less
        ("45000", "17999", True),
        ("45000", "72000", False),  # exactly 60 % more
        ("45000", "72001", True),
        ("700", "500", False),
        ("700", "499", True),  # below Rs 500, though the step is small
        ("450", "430", False),  # it always was that cheap
        ("45000", "4500", True),  # a digit is missing
        ("45000", "45000", False),
    ],
)
def test_which_price_is_strange(old, new, held):
    assert strange.price(Decimal(old), Decimal(new)) is held


def test_a_first_price_is_never_strange():
    assert not strange.price(None, Decimal(5)) and not strange.price(Decimal(5000), None)


@pytest.mark.parametrize(
    ("old", "new", "held"),
    [
        ("Billy 2 Seater Sofa", "Billy 2 Seater Sofa (Grey)", False),
        ("Billy Sofa", "Bily Sofa", False),  # a typing mistake put right
        ("Slate Single Bed", "Slate Single Bed With Storage", False),
        ("Billy 2 Seater Sofa", "Nimoy Coffee Table", True),
        ("Harold King Size Bed", "Aurra King Size Bed", True),  # another line of the same kind
        ("Dining Table", "Dining Table 4 Seater", False),
    ],
)
def test_which_name_is_another_products(old, new, held):
    assert strange.name(old, new) is held


def test_which_pictures_are_strange():
    assert strange.pictures({"a", "b"}, {"c", "d"})
    assert not strange.pictures({"a", "b"}, {"b", "c"}) and not strange.pictures({"a"}, {"c"})
    assert not strange.pictures({"a", "b"}, set())  # none at all is another problem


# ---------------------------------------------------------------- in a run


def one(shop, handle="billy-2-seater-sofa-1"):
    return next(r for r in rows(shop.db) if r["source_product_id"].startswith(handle))


def set_price(shop, amount, handle="billy-2-seater-sofa-1"):
    for v in shop.site.products()[handle]["variants"]["nodes"]:
        v["price"]["amount"] = amount


def test_a_strange_price_is_held_shown_and_accepted(shop):
    shop()
    before = one(shop)
    set_price(shop, "4500.0")
    result = shop()
    held = one(shop)
    assert (
        held["price"] == before["price"]
        and "change_held:price" in held["review_reasons"]
        and held["needs_review"]
    )
    kept = held["attributes"]["held"]["price"]
    assert (Decimal(kept["old"]), Decimal(kept["new"])) == (before["price"], Decimal(4500))
    assert (
        kept["old_seen"] == before["last_scraped_at"].isoformat()
    )  # the old price keeps the day it was seen
    assert result.stats.held == 4 and "4 product(s) have a change that waits" in " ".join(
        result.notes
    )
    shop()  # the store says the same again: nothing new
    assert one(shop)["attributes"]["held"]["price"] == kept
    with session_scope(shop.db) as s:
        repo.decide_change(s, held["id"], accept=True)
    now = one(shop)
    assert now["price"] == 4500 and "held" not in now["attributes"]
    assert now["review_reasons"] == before["review_reasons"]  # what was asked about before still is
    shop()
    assert one(shop)["price"] == 4500 and one(shop)["review_reasons"] == before["review_reasons"]


def test_a_refused_price_is_not_asked_about_again_until_the_store_says_something_else(shop):
    shop()
    before, reasons = one(shop)["price"], one(shop)["review_reasons"]
    set_price(shop, "4500.0")
    shop()
    with session_scope(shop.db) as s:
        repo.decide_change(s, one(shop)["id"], accept=False, what="price")
    shop()
    assert one(shop)["price"] == before and one(shop)["review_reasons"] == reasons
    set_price(shop, "4600.0")
    shop()
    assert "change_held:price" in one(shop)["review_reasons"]
    set_price(shop, str(before))  # put right by the store
    shop()
    assert (
        one(shop)["price"] == before
        and one(shop)["review_reasons"] == reasons
        and "held" not in one(shop)["attributes"]
    )


def test_everything_else_is_still_taken_over(shop):
    shop()
    set_price(shop, "4500.0")
    for v in shop.site.products()["billy-2-seater-sofa-1"]["variants"]["nodes"]:
        v["availableForSale"] = False
    shop()
    assert one(shop)["in_stock"] is False


TERRA = "terra-seat-2-seater-sofa"  # two pictures, no colours


def test_another_name_and_other_pictures_wait_too(shop):
    shop()
    before = one(shop, TERRA)
    node = shop.site.products()[TERRA]
    node["title"] = "Nimoy Coffee Table"
    for n, picture in enumerate(node["images"]["nodes"]):
        picture["url"] = f"https://cdn.shopify.com/s/files/1/2/3/files/other-{n}.jpg?v=1"
    for v in node["variants"]["nodes"]:
        v["image"] = {"url": node["images"]["nodes"][0]["url"]}
    pictures = rows(
        shop.db,
        f"SELECT source_url FROM product_images WHERE product_id = {before['id']} ORDER BY position",
    )
    shop()
    held = one(shop, TERRA)
    assert held["title"] == before["title"]
    assert {"change_held:name", "change_held:pictures"} <= set(held["review_reasons"])
    assert (
        rows(
            shop.db,
            f"SELECT source_url FROM product_images WHERE product_id = {before['id']} ORDER BY position",
        )
        == pictures
    )
    with session_scope(shop.db) as s:
        repo.decide_change(s, before["id"], accept=True, what="pictures")
    now = rows(
        shop.db,
        f"SELECT source_url FROM product_images WHERE product_id = {before['id']} ORDER BY position",
    )
    assert now and all("other-" in r["source_url"] for r in now)
    assert one(shop, TERRA)["review_reasons"].count("change_held:name") == 1  # the name still waits
    shop()
    assert (
        one(shop, TERRA)["title"] == before["title"]
        and "change_held:pictures" not in one(shop, TERRA)["review_reasons"]
    )


def test_cleaning_again_holds_nothing_new_and_lets_nothing_go(shop):
    from catalogue.core.runner import reclean_store

    shop()
    set_price(shop, "4500.0")
    shop()
    held = one(shop)
    reclean_store(engine=shop.db, store_slug="habitt", ctx=shop.ctx, max_images=6)
    assert (
        one(shop)["attributes"]["held"] == held["attributes"]["held"]
        and one(shop)["price"] == held["price"]
    )


def test_the_commands(shop, test_url, monkeypatch):
    from catalogue.config import get_settings

    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()
    shop()
    set_price(shop, "4500.0")
    shop()
    held = [r["id"] for r in rows(shop.db) if "change_held:price" in r["review_reasons"]]
    cli = CliRunner()
    assert "price" in cli.invoke(app, ["accept-change", str(held[0])]).output
    assert cli.invoke(app, ["refuse-change", str(held[1]), "--what", "price"]).exit_code == 0
    twice = cli.invoke(app, ["accept-change", str(held[0])])
    assert twice.exit_code == 2 and cli.invoke(app, ["accept-change", "99999"]).exit_code == 2


# ---------------------------------------------------------------- the store "own"


def test_products_a_person_added_are_never_read_changed_or_switched_off(
    shop, test_url, monkeypatch
):
    from catalogue.config import get_settings

    shop()
    with shop.db.begin() as conn:
        conn.execute(
            text("INSERT INTO stores (slug, name, base_url) VALUES ('own', 'Added by us', '')")
        )
        own = conn.execute(text(
            "INSERT INTO products (store_id, source_product_id, source_url, title, price, product_url, category_id, needs_review, review_reasons) "
            "SELECT s.id, 'own-1', 'own:1', 'Our lamp', 900, 'https://shop.test/lamp', c.id, true, '{x}' FROM stores s, categories c "
            "WHERE s.slug = 'own' AND c.slug = 'sofa' RETURNING id")).scalar_one()  # fmt: skip
    before = next(r for r in rows(shop.db) if r["id"] == own)
    shop()
    assert next(r for r in rows(shop.db) if r["id"] == own) == before
    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()
    cli = CliRunner()
    for command in (
        ["set-dimensions", str(own), "-w", "10", "-d", "10", "-H", "10"],
        ["set-category", str(own), "armchair"],
        ["accept-change", str(own)],
    ):
        done = cli.invoke(app, command)
        assert done.exit_code == 2 and "dashboard" in done.output, done.output
    assert cli.invoke(app, ["reclean", "own"]).exit_code == 2
    assert "Our lamp" not in cli.invoke(app, ["list-needs-review", "--limit", "500"]).output
    assert next(r for r in rows(shop.db) if r["id"] == own) == before
    assert SOFAS


def test_a_store_that_loses_nearly_everything_at_once_is_not_believed(shop, monkeypatch):
    """`--known` asks for our products by name. An answer without most of them is a fault of the store's, not a sale."""
    from catalogue.core import runner
    from catalogue.core.known import KnownProducts
    from test_storefront import api

    shop()
    everything = list(shop.site.collections[SOFAS])
    monkeypatch.setattr(runner, "MANY_GONE", 2)
    shop.site.collections[SOFAS] = everything[:1]
    result = shop(KnownProducts(api(shop.config_dir), shop.db))
    assert result.status == "suspect" and "4 of 5 pages are gone" in " ".join(result.notes)
    assert all(r["is_active"] for r in rows(shop.db))
    shop.site.collections[SOFAS] = everything[:4]  # one is really gone
    result = shop(KnownProducts(api(shop.config_dir), shop.db))
    assert result.status == "success" and any(not r["is_active"] for r in rows(shop.db))
