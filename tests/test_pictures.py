"""Which picture counts: real, large enough, and of this colour and size only."""

from dataclasses import dataclass
from decimal import Decimal as D

import pytest
from sqlalchemy import select, text

from catalogue import targets
from catalogue.db import repository as repo
from catalogue.db.models import ProductImage
from catalogue.db.session import session_scope
from catalogue.pictures import ai_mark, best, same_file
from catalogue.schema import CleanProduct
from catalogue.seed import run_seed

CDN = "https://cdn.shopify.com/s/files/1/0001/files/"


@pytest.mark.parametrize(
    ("name", "size", "mark"),
    [
        (
            "ChatGPT_Image_Jun_4_2026_12_35_58_PM.png?v=1",
            (1254, 1254),
            "named",
        ),  # all live in 2026-12
        ("ChatGPTImageJan20_2026_02_35_35PM.png", (1024, 1024), "named"),
        ("Gemini_Generated_Image_a4jgr6a4jgr6a4jg.png", (1200, 1200), "named"),
        ("ModernNavyTuftedSofaLivingRoom.png", (1254, 1254), "probable"),
        ("a.png", (1024, 1536), "probable"),
        ("a.png", (1536, 1024), "probable"),
        ("17_e60470b2.jpg", (1200, 1200), None),
        ("a.jpg", (1254, 1255), None),
        ("a.jpg", (None, None), None),
        ("chair_ai_2.jpg", (1200, 1200), None),  # letters that only look like it
        ("a.jpg?note=ChatGPT", (1200, 1200), None),
        ("Regenerated_Leather.jpg", (1200, 1200), None),
    ],
)
def test_an_ai_picture_is_known_by_its_name_or_its_exact_size(name, size, mark):
    assert ai_mark(CDN + name, *size) == mark


@dataclass
class Pic:
    source_url: str
    width_px: int | None
    height_px: int | None
    ai_mark: str | None = None


def test_the_best_real_picture_counts_whatever_the_main_one_is():
    small, ai = Pic("a", 700, 920), Pic("b", 1254, 1254, "probable")
    good, better = Pic("c", 1000, 1500), Pic("d", 1200, 1200)
    assert best([small, ai, good, better], 1000) == (better, None)
    assert best([small, ai, good], 1000) == (good, None)  # 1000 is enough
    assert best([small, Pic("c", 999, 1500)], 1000) == (None, "picture_too_small")
    assert best([small, ai], 1000) == (None, "picture_only_ai")
    assert best([good, ai], 1000, shared=frozenset({"c"})) == (None, "picture_shared")
    assert best([], 1000) == (None, "no_picture")


def test_one_file_under_two_addresses_is_one_picture():
    assert same_file("https://habitt.com/cdn/shop/files/a.jpg?v=1") == same_file(CDN + "a.jpg?v=2")
    assert same_file(CDN + "a.jpg") != same_file(CDN + "b.jpg")


@pytest.fixture
def shelf(db, config_dir):
    with session_scope(db) as s:
        run_seed(s, config_dir)

    def add(
        n,
        *,
        title="Sofa",
        price=1000,
        line=None,
        width=200,
        components=None,
        images=None,
        category="sofa",
    ):
        clean = CleanProduct(
            store_slug="habitt", source_product_id=f"p{n}", source_url=f"https://habitt.com/products/p{n}",
            product_url=f"https://habitt.com/products/p{n}", title=title, price=D(price), in_stock=True,
            category_slug=category, placement_type="floor", width_cm=D(width), depth_cm=D(90), height_cm=D(80),
            dimension_source="scraped_spec", dimension_confidence="high", line_id=line, components=components,
            image_urls=list(images or {f"{CDN}{n}.jpg": (1200, 1200)}),
            image_sizes=images or {f"{CDN}{n}.jpg": (1200, 1200)},
        )  # fmt: skip
        with session_scope(db) as s:
            store_id = repo.get_store(s, "habitt").id
            return repo.save_product(s, store_id, clean, repo.category_ids(s), 20).product_id

    add.db = db
    return add


def sofas(shelf, config_dir):
    with session_scope(shelf.db) as s:
        group = targets.pick(s, config_dir)[0]
        s.expunge_all()
        return group


def test_the_mark_is_saved_with_the_picture_and_kept_up_to_date(shelf):
    shelf(1, images={f"{CDN}a.png": (1254, 1254), f"{CDN}b.jpg": (1200, 1200)})
    with session_scope(shelf.db) as s:
        rows = s.scalars(select(ProductImage).order_by(ProductImage.position)).all()
        assert [r.ai_mark for r in rows] == ["probable", None]
    shelf(
        1, images={f"{CDN}a.png": (2000, 2000), f"{CDN}b.jpg": (1200, 1200)}
    )  # the store replaced the file
    with session_scope(shelf.db) as s:
        assert (
            s.scalar(select(ProductImage.ai_mark).order_by(ProductImage.position).limit(1)) is None
        )


def test_a_product_with_an_ai_main_picture_and_a_real_one_is_offered(shelf, config_dir):
    both = shelf(1, images={f"{CDN}a.png": (1254, 1254), f"{CDN}b.jpg": (1200, 1200)})
    shelf(2, images={f"{CDN}c.png": (1254, 1254)})
    group = sofas(shelf, config_dir)
    assert [(t.product.id, t.picture_px) for t in group.picked] == [(both, 1200)]
    assert group.held_back["picture_only_ai"] == 1


def test_two_sizes_that_share_their_picture_are_both_held(shelf, config_dir):
    """Live in 2026-12: the Anniston sofa for one and for two showed one photo."""
    same = {f"{CDN}anniston.jpg?v=1": (3500, 3500)}
    first = shelf(1, line="habitt:9", width=89, images=same)
    shelf(2, line="habitt:9", width=165, images=same)
    third = shelf(3, line="habitt:9", width=220, images=same | {f"{CDN}own.jpg": (1100, 1100)})
    elsewhere = shelf(4, line="habitt:7", images={f"{CDN}other.jpg": (1200, 1200)})
    group = sofas(shelf, config_dir)
    assert group.held_back["picture_shared"] == 2
    assert {t.product.id: t.picture_px for t in group.picked} == {third: 1100, elsewhere: 1200}
    with shelf.db.begin() as conn:  # the store sells only one of them now: the picture is its own
        conn.execute(
            text("UPDATE products SET is_active = false WHERE source_product_id IN ('p2', 'p3')")
        )
    assert first in {t.product.id for t in sofas(shelf, config_dir).picked}


def test_a_set_is_offered_and_says_how_many_pieces_it_has(shelf, config_dir):
    part = {"category": "sofa", "width": "200", "depth": "90", "height": "80"}
    sofa_set = shelf(
        1,
        components=[
            {"name": "Sofa", "quantity": 1, **part},
            {"name": "Stool", "quantity": 4, **part},
        ],
    )
    pair = shelf(2, components=[{"name": "Chair", "quantity": 2, **part}])
    one = shelf(3, components=[{"name": "Sofa", "quantity": 1, **part}])
    group = sofas(shelf, config_dir)
    assert {
        c["id"]: c["pieces"] for g in targets.as_json([group])["groups"] for c in g["candidates"]
    } == {sofa_set: 5, pair: 2, one: 1}
    assert "(set, 5 pieces)" in targets.render([group]) and "(set, 1" not in targets.render([group])


def test_more_candidates_than_places_are_offered_from_every_price(shelf, config_dir):
    for n in range(1, 31):  # the cheaper the sharper
        shelf(n, price=n * 1000, images={f"{CDN}{n}.jpg": (2000 - n, 2000 - n)})
    group = sofas(shelf, config_dir)
    assert (len(group.picked), group.spare) == (20, 10)
    prices = [t.product.price / 1000 for t in group.picked]
    assert [sum(lo < p <= lo + 10 for p in prices) for lo in (0, 10, 20)] == [7, 7, 6]
    file = targets.as_json([group])
    assert file["version"] == 1 and file["groups"][0]["count"] == 10
    assert [c["id"] for c in file["groups"][0]["candidates"]] == [
        t.product.id for t in group.picked
    ]


def test_the_command_writes_the_file_the_dashboard_reads(cli_db, tmp_path):
    import json

    from typer.testing import CliRunner

    from catalogue.cli import app

    target = tmp_path / "candidates.json"
    done = CliRunner().invoke(
        app, ["targets", "--candidates", str(target), "--output", str(tmp_path / "t.md")]
    )
    assert done.exit_code == 0, done.output
    groups = json.loads(target.read_text(encoding="utf-8"))["groups"]
    assert {g["name"]: g["count"] for g in groups}["Beds"] == 10
    assert next(g for g in groups if g["name"] == "Beds")["at_least"] == {
        "count": 3,
        "other_than": ["bed_king"],
    }
