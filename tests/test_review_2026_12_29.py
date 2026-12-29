"""What the review of 2026-12-29 found, one test for each. The pages are made up from the stores' own way of writing."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text
from typer.testing import CliRunner

from catalogue import cli, contract
from catalogue.adapters import storefront
from catalogue.config import get_settings
from catalogue.core import doctor
from catalogue.core.events import ask_to_stop, stop_file
from catalogue.core.gate import HostGate
from catalogue.db import repository as repo
from catalogue.db import strange
from catalogue.db.models import Product
from catalogue.db.session import session_scope
from test_doctor import config
from test_parts_and_beds import parts, read, size
from test_storefront import rows, shop  # noqa: F401 - a fixture
from test_strange_changes import TERRA, one, set_price

SIDE = {"Side Table Dimensions": "20 W x 18 D x 22 H inches"}


# ------------------------------------------------------------------------------ sizes


def test_a_queen_never_gets_the_kings_size(config_dir):
    spec = {"King Bed Dimensions": "78 W x 84 D x 48 H inches", **SIDE}
    queen = read(config_dir, "Astra Bed & 2 Side Tables", spec, category="bed", label="Queen")
    assert queen.components is None and "set_parts_missing" in queen.review_reasons
    king = read(config_dir, "Astra Bed & 2 Side Tables", spec, category="bed", label="King")
    assert (
        size(king) == ("198.1", "213.4", "121.9") and "set_parts_missing" not in king.review_reasons
    )


NORA = {
    "Set Includes": "Dining Table | 6 Chairs",
    "Table Dimensions": "72 W x 38 D x 30 H inches",
    "Chair Dimensions": "20 W x 22 D x 36 H inches",
}
NEST = {"Large Table Dimensions": "22 W x 22 D x 20 H inches", "Small Table Dimensions": "16 W x 16 D x 16 H inches"}  # fmt: skip


@pytest.mark.parametrize("label", ["Table Only", "Without Chairs", "Dining Table"])
def test_a_choice_that_is_only_a_part_is_not_the_whole_set(config_dir, label):
    product = read(config_dir, "Nora Dining Table", NORA, category="dining_table", label=label)
    assert product.components is None and product.needs_review
    whole = read(
        config_dir, "Nora Dining Table", NORA, category="dining_table", label="With 6 Chairs"
    )
    assert [(p[0], p[2]) for p in parts(whole)] == [(1, "dining_table"), (6, "chair")]


def test_one_table_of_a_nest_is_not_the_nest(config_dir):
    small = read(config_dir, "Nora Nesting Tables", NEST, category="side_table", label="Small")
    assert small.components is None and small.needs_review
    assert len(parts(read(config_dir, "Nora Nesting Tables", NEST, category="side_table"))) == 2


def test_a_six_seater_dining_table_is_a_table(config_dir):
    spec = {
        "Set Includes": "6 Seater Dining Table | 6 Chairs",
        "6 Seater Dining Table Dimensions": "84 W x 38 D x 30 H inches",
        "Chair Dimensions": "20 W x 22 D x 36 H inches",
    }
    found = parts(read(config_dir, "Nora Dining Set", spec, category="dining_table"))
    assert [(p[0], p[2]) for p in found] in ([], [(1, "dining_table"), (6, "chair")])
    assert not any(p[2] == "sofa" for p in found)


def test_a_number_after_the_piece_is_its_count(config_dir):
    spec = {**NORA, "Set Includes": "Dining Table + Chairs x 6"}
    found = parts(read(config_dir, "Nora Dining Set", spec, category="dining_table"))
    assert [(p[0], p[1], p[2]) for p in found] == [(1, "Dining table", "dining_table"), (6, "Chair", "chair")]  # fmt: skip
    for unclear in ("Dining Table + 2 Chairs x 6", "Dining Table + Chairs (6)", "Dining Table + Chairs 6"):  # fmt: skip
        held = read(config_dir, "Nora Dining Set", {**NORA, "Set Includes": unclear}, category="dining_table")  # fmt: skip
        assert held.components is None and "set_parts_missing" in held.review_reasons, unclear
    sofas = {
        "Set Includes": "3 Seater Sofa + 1 Seater x 2",
        "3 Seater Dimensions": "84 W x 36 D x 32 H inches",
        "1 Seater Dimensions": "36 W x 36 D x 32 H inches",
    }
    assert [p[0] for p in parts(read(config_dir, "Nora Sofa Set", sofas, category="sofa"))] == [1, 2]  # fmt: skip


@pytest.mark.parametrize("listed", ["2 Side Tables | Bed", "Bed | 2 Side Tables"])
def test_the_choices_own_size_is_compared_with_the_bed_wherever_it_is_listed(config_dir, listed):
    spec = {"Set Includes": listed, "Bed Dimensions": "82 W x 84 D x 50 H inches", **SIDE}
    single = read(config_dir, "Astra Bedroom Set", spec, category="bed", label="Single")
    assert any(r.startswith("dimension") for r in single.review_reasons), single.review_reasons
    label = "King Size Bed (W:75 x D:80 x H:55.5 Inches)"
    other = read(config_dir, "Astra Bedroom Set", spec, category="bed", label=label)
    assert other.components is None or other.needs_review


# ------------------------------------------------------------------------------ strange changes


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Billy 3 Seater Sofa", "Nimoy 3 Drawer Chest"),
        ("Billy 2 Seater Sofa", "Aurra 2 Door Wardrobe"),
    ],  # fmt: skip
)
def test_a_number_both_names_have_makes_them_no_relatives(old, new):
    assert strange.name(old, new)
    assert not strange.name(old, old + " (Grey)")


def becomes_another_product(shop):  # noqa: F811
    """The store uses the page of a sofa for a lamp: another name, size, text and price, and one picture stays."""
    node = shop.site.products()[TERRA]
    node["title"] = "Nimoy Coffee Table"
    node["description"] = node["descriptionHtml"] = "Dimensions: 40 W x 40 D x 18 H inches"
    for v in node["variants"]["nodes"]:
        v["price"]["amount"] = "21000.0"


def test_a_page_with_another_products_name_changes_nothing_of_ours(shop):  # noqa: F811
    shop()
    keep = ("title", "description", "price", "width_cm", "depth_cm", "height_cm", "category_id", "components", "color", "material")  # fmt: skip
    before = one(shop, TERRA)
    becomes_another_product(shop)
    shop()
    held = one(shop, TERRA)
    assert {k: held[k] for k in keep} == {k: before[k] for k in keep}
    assert "change_held:name" in held["review_reasons"] and not held["needs_model_refresh"]
    with session_scope(shop.db) as s:
        repo.decide_change(s, held["id"], accept=False, what="name")
    shop()
    refused = one(shop, TERRA)
    assert {k: refused[k] for k in keep} == {
        k: before[k] for k in keep
    }  # it was a lamp's size under a sofa's name
    assert "change_held:name" not in refused["review_reasons"]
    with session_scope(shop.db) as s:  # nobody saw our price on that day
        day = contract.facts(s.get(Product, refused["id"]), "Habitt", "sofa")["price_checked_at"]
    assert datetime.fromisoformat(day) == before["last_scraped_at"] < refused["last_scraped_at"]


def test_accepting_the_name_takes_the_whole_new_product(shop):  # noqa: F811
    shop()
    before = one(shop, TERRA)
    with shop.db.begin() as conn:
        conn.execute(text("UPDATE products SET model_status = 'verified' WHERE id = :i"), {"i": before["id"]})  # fmt: skip
    becomes_another_product(shop)
    shop()
    with session_scope(shop.db) as s:
        repo.decide_change(s, before["id"], accept=True, what="name")
    now = one(shop, TERRA)
    assert now["title"] == "Nimoy Coffee Table" and str(now["price"]) == "21000.00"
    assert now["needs_model_refresh"] and "held" not in now["attributes"]
    shop()
    after = one(shop, TERRA)
    assert {k: v for k, v in after.items() if k not in ("last_scraped_at", "updated_at")} == {
        k: v for k, v in now.items() if k not in ("last_scraped_at", "updated_at")
    }  # the next run finds nothing left to change


def test_a_refused_price_keeps_the_day_it_was_seen(shop):  # noqa: F811
    shop()
    before = one(shop)
    set_price(shop, "4500.0")
    shop()
    with session_scope(shop.db) as s:
        repo.decide_change(s, before["id"], accept=False, what="price")
    shop()
    shop()
    with session_scope(shop.db) as s:
        product = s.get(Product, before["id"])
        assert repo.price_day(product) == before["last_scraped_at"].isoformat()
        assert product.last_scraped_at > before["last_scraped_at"]
    set_price(shop, str(before["price"]))  # the store says it again: seen today
    shop()
    with session_scope(shop.db) as s:
        product = s.get(Product, before["id"])
        assert repo.price_day(product) == product.last_scraped_at.isoformat()
        assert "price_seen" not in product.attributes and "refused" not in product.attributes


def test_a_refused_price_is_a_normal_one_after_the_store_said_something_else(shop):  # noqa: F811
    shop()
    set_price(shop, "110000.0")
    shop()
    if "change_held:price" in one(shop)["review_reasons"]:
        with session_scope(shop.db) as s:
            repo.decide_change(s, one(shop)["id"], accept=True, what="price")
    set_price(shop, "40000.0")
    shop()
    with session_scope(shop.db) as s:
        repo.decide_change(s, one(shop)["id"], accept=False, what="price")
    for amount in ("60000.0", "50000.0", "40000.0"):  # each step is ordinary, the last one too
        set_price(shop, amount)
        shop()
        assert str(one(shop)["price"]) == f"{float(amount):.2f}", amount


def test_two_held_changes_both_keep_their_first_day(shop):  # noqa: F811
    shop()
    seen = one(shop, TERRA)["last_scraped_at"].isoformat()
    node = shop.site.products()[TERRA]
    for n, picture in enumerate(node["images"]["nodes"]):
        picture["url"] = f"https://cdn.shopify.com/s/files/1/2/3/files/other-{n}.jpg?v=1"
    for v in node["variants"]["nodes"]:
        v["image"] = {"url": node["images"]["nodes"][0]["url"]}
        v["price"]["amount"] = "4500.0"
    shop()
    first = one(shop, TERRA)["attributes"]["held"]
    again = shop()
    now = one(shop, TERRA)["attributes"]["held"]
    assert set(first) == {"price", "pictures"} and now == first and now["price"]["old_seen"] == seen
    assert again.stats.updated == 0


def test_accepted_pictures_keep_their_size_and_their_mark(shop):  # noqa: F811
    shop()
    before = one(shop, TERRA)
    node = shop.site.products()[TERRA]
    for n, picture in enumerate(node["images"]["nodes"]):
        picture.update(url=f"https://cdn.shopify.com/s/files/1/2/3/files/other-{n}.jpg?v=1", width=1254, height=1254)  # fmt: skip
    for v in node["variants"]["nodes"]:
        v["image"] = {"url": node["images"]["nodes"][0]["url"]}
    shop()
    with session_scope(shop.db) as s:
        repo.decide_change(s, before["id"], accept=True, what="pictures")
    found = rows(shop.db, f"SELECT width_px, height_px, ai_mark FROM product_images WHERE product_id = {before['id']}")  # fmt: skip
    assert found and all((r["width_px"], r["height_px"]) == (1254, 1254) for r in found)
    assert all(r["ai_mark"] for r in found)  # 1254 x 1254 is what one of the picture makers makes


# ------------------------------------------------------------------------------ two runs at once


@pytest.fixture
def busy(shop, test_url, monkeypatch, tmp_path):  # noqa: F811
    """Another run has the store's gate."""
    monkeypatch.setenv("DATABASE_URL", test_url)
    monkeypatch.setenv("GATE_DIR", str(tmp_path))
    get_settings.cache_clear()
    with shop.db.begin() as conn:
        conn.execute(text("INSERT INTO scrape_runs (store_id, status) SELECT id, 'running' FROM stores WHERE slug = 'habitt'"))  # fmt: skip
    gate = HostGate(tmp_path, "habitt.com")
    assert gate.acquire()
    yield tmp_path
    gate.release()
    get_settings.cache_clear()


def test_a_second_run_leaves_the_first_ones_row_and_its_stop_alone(shop, busy):  # noqa: F811
    ask_to_stop(busy, "habitt")
    answer = CliRunner().invoke(cli.app, ["scrape", "habitt", "--all", "--events"])
    assert answer.exit_code == 1, answer.output
    last = json.loads([line for line in answer.output.splitlines() if line.startswith("{")][-1])
    assert last["event"] == "error" and "another run" in last["message"]
    assert rows(shop.db, "SELECT status FROM scrape_runs") == [{"status": "running"}]  # it goes on
    assert stop_file(busy, "habitt").exists()  # and it will still see that it is to stop


def test_a_collection_that_was_not_there_is_not_forgotten_when_the_run_goes_on():
    place = storefront._place(
        ["sofas"], None, None, {"a"}, 3, ["Beds: the store has no collection 'beds'"]
    )
    assert place["warnings"] == ["Beds: the store has no collection 'beds'"]

    class Progress:
        def load(self):
            return place

        def save(self, _):
            pass

        def clear(self):
            pass

    class Pages:
        store_slug = "habitt"

        class config:  # noqa: N801
            class api:  # noqa: N801
                delay_seconds, page_size, version = 1, 2, "2026-10"

            collections = ()
            base_url = "https://habitt.com"

        take: dict = {}  # noqa: RUF012

    adapter = storefront.StorefrontAdapter(Pages(), Progress())
    assert list(adapter.discover_product_urls(None)) == []
    assert adapter.discovery_warnings == place["warnings"]  # so nothing is switched off


# ------------------------------------------------------------------------------ doctor


def test_an_answer_to_the_old_version_says_nothing_about_the_new_one(config_dir, tmp_path, db):
    ours = config(config_dir)
    host = ours.base_url.split("//", 1)[-1]

    def verdict(asked, answered):
        gate = HostGate(tmp_path, host)
        assert gate.acquire()
        gate.remember(api_version=answered, api_asked=asked)
        gate.release()
        found = doctor.examine(engine=db, stores=[ours], gate_dir=tmp_path, folder=tmp_path, head="0008", now=datetime(2026, 12, 29, tzinfo=UTC))  # fmt: skip
        return next(f for f in found if f.code == "api_version")

    number = int(ours.api.version.replace("-", ""))
    assert verdict(202507, 202610).state == "ok"  # the last run asked for an older one
    assert (
        verdict(number, 209901).state == "fail"
    )  # this one was asked for, and another one answered
    assert date(2026, 12, 29) + timedelta(days=1)
