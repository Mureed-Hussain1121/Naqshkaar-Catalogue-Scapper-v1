"""Which products could get a 3D model first: candidates for each group in config/targets.yaml.

Only products with nothing left to check are offered. The dashboard then looks at their pictures and
picks the final list; a group needs more candidates than places, because some pictures will disappoint.
When a group has too few, the report says so and lists what holds the others back; the bar is never
lowered to reach a number.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from catalogue.contract import blocking_reasons
from catalogue.db.models import OWN_STORE, Category, Product, Store
from catalogue.pictures import best, same_file, shortest, shown_by
from catalogue.seed import flatten_categories


@dataclass
class Target:
    product: Product
    store: str
    category: str
    picture_px: int  # of the best usable picture


@dataclass
class Group:
    name: str
    wanted: int
    picked: list[Target] = field(default_factory=list)  # the candidates
    spare: int = 0  # ready, but not offered
    held_back: Counter[str] = field(default_factory=Counter)
    at_least: dict[str, Any] | None = None  # {count, other_than: [categories]}


def pieces(product: Product) -> int:
    """ "King Bed & 2 Side Tables" is a set of three: the dashboard makes a model for each kind of piece. A set whose
    parts have no sizes is held back by the cleaning already (`set_parts_missing`)."""
    return sum(int(part.get("quantity") or 1) for part in product.components or []) or 1


def _set_words(product: Product) -> str:
    return f" (set, {pieces(product)} pieces)" if pieces(product) > 1 else ""


def pick(session: Session, config_dir: Path) -> list[Group]:
    config = yaml.safe_load((config_dir / "targets.yaml").read_text(encoding="utf-8"))
    published = {c["slug"]: c["published"] for c in flatten_categories(config_dir) if c["is_leaf"]}
    rows = session.execute(
        select(Product, Store.slug, Category.slug)
        .join(Store, Store.id == Product.store_id)
        .join(Category, Category.id == Product.category_id)
        .where(Store.slug != OWN_STORE)
        .options(selectinload(Product.images))
        .order_by(Product.id)
    ).all()
    sold = {p.id for p, _, _ in rows if p.is_active}
    showing = shown_by((p.id, p.line_id, i.source_url) for p, _, _ in rows for i in p.images)
    minimum = int(config["minimum_picture_px"])
    groups = []
    for spec in config["groups"]:
        unknown = set(spec["categories"]) - set(published)
        if unknown:
            raise ValueError(f"targets.yaml: unknown categories {', '.join(sorted(unknown))}")
        group = Group(spec["name"], int(spec["count"]), at_least=spec.get("at_least"))
        ready: list[Target] = []
        for product, store, slug in rows:
            if slug not in spec["categories"]:
                continue
            shared = frozenset(
                name
                for i in product.images
                if (name := same_file(i.source_url))
                and (showing[product.line_id or "", name] & sold) - {product.id}
            )
            why = blocking_reasons(
                product,
                category_published=published[slug],
                minimum_picture_px=minimum,
                shared_pictures=shared,
            )
            if why:
                group.held_back.update({r.split(":", 1)[0] for r in why})
                continue
            picture = best(product.images, minimum, shared=shared)[0]
            assert picture is not None  # or it would have been held back
            ready.append(Target(product, store, slug, shortest(picture)))
        # trusted sizes first, then the sharpest picture; the id keeps the choice repeatable
        ready.sort(
            key=lambda t: (t.product.dimension_confidence != "high", -t.picture_px, t.product.id)
        )
        lines: Counter[str] = Counter()
        for target in _over_the_prices(ready):
            line = target.product.line_id or target.product.source_product_id
            room = len(group.picked) < group.wanted + int(config.get("extra", 0))
            if room and lines[line] < int(config["per_line"]):
                lines[line] += 1
                group.picked.append(target)
            else:
                group.spare += 1
        place = {id(t): n for n, t in enumerate(ready)}
        group.picked.sort(key=lambda t: place[id(t)])
        groups.append(group)
    return groups


def _over_the_prices(ready: list[Target]) -> list[Target]:
    """Taken in turn from the cheapest, the middle and the dearest third, each third's best first."""
    by_price = sorted(ready, key=lambda t: (t.product.price, t.product.id))
    third = {id(t): 3 * n // len(by_price) for n, t in enumerate(by_price)}
    turns: defaultdict[int, int] = defaultdict(int)
    order = []
    for n, target in enumerate(ready):
        turns[third[id(target)]] += 1
        order.append((turns[third[id(target)]], n, target))
    return [t for _, _, t in sorted(order, key=lambda x: x[:2])]


def id_lines(groups: list[Group]) -> str:
    """The candidates, one per line: the id first, then its name for whoever reads the file."""
    return "".join(f"{t.product.id}  {t.product.title}\n" for g in groups for t in g.picked)


def as_json(groups: list[Group]) -> dict[str, Any]:
    """For `naqshkaar-dashboard choose`: the groups, their number of places and the candidates."""
    return {
        "version": 1,
        "groups": [
            {
                "name": g.name,
                "count": g.wanted,
                "at_least": g.at_least,
                "candidates": [
                    {"id": t.product.id, "title": t.product.title, "pieces": pieces(t.product)}
                    for t in g.picked
                ],
            }
            for g in groups
        ],
    }


def render(groups: list[Group]) -> str:
    total, wanted = sum(len(g.picked) for g in groups), sum(g.wanted for g in groups)
    out = ["# Target products", "", f"{total} candidates for {wanted} places.", ""]
    for g in groups:
        if len(g.picked) < g.wanted:
            out += [
                f"## {g.name}: {len(g.picked)} of {g.wanted} ({g.wanted - len(g.picked)} short)",
                "",
            ]
        else:
            out += [f"## {g.name}: {len(g.picked)} candidates for {g.wanted} places", ""]
        if g.picked:
            out.append("| id | product | category | W x D x H (cm) | price (PKR) | best picture |")
            out.append("|---|---|---|---|---|---|")
        for t in g.picked:
            p = t.product
            out.append(
                f"| {p.id} | [{p.title.replace('|', '/')}]({p.product_url}){_set_words(p)} | {t.category} | "
                f"{p.width_cm} x {p.depth_cm} x {p.height_cm} | {p.price:,.0f} | {t.picture_px} px |"
            )
        if g.spare:
            out += ["", f"{g.spare} more are ready."]
        if g.held_back:
            why = ", ".join(f"{reason} x{n}" for reason, n in g.held_back.most_common())
            out += ["", f"Held back: {why}."]
        out.append("")
    return "\n".join(out)
