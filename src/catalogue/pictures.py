"""What a store's picture is worth before anyone has looked at it: is it AI-made, is it large enough, does
another colour or size show the same one? Only the address and the stated size are known here; the 3D
dashboard downloads the pictures and judges what is in them.

An AI picture is not a photo of the product: a 3D model made from it shows something nobody sells. It is
only marked, never changed or removed, and a person may still accept it in the dashboard.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Protocol

NAMED, PROBABLE = "named", "probable"
AI_MARKS = (NAMED, PROBABLE)

# The generators' own file names, kept by whoever uploaded the picture: "ChatGPT_Image_Jun_4_2026...",
# "ChatGPTImageJan20_2026...", "Gemini_Generated_Image_a4jgr6..."
_NAMES = re.compile(
    r"chat[\s_-]?gpt|gemini[\s_-]?generated|dall[\s_.-]?e[\s_-]?[23\d]|midjourney|stable[\s_-]?diffusion|"
    r"(?<![a-z])ai[\s_-]generated|generated[\s_-]?(?:by[\s_-]?ai|image)",
    re.I,
)
# Sizes ChatGPT hands out. No camera, scanner or web export lands on 1254 x 1254 by accident; seen in 2026-12
# on 200 of Habitt's main pictures, 31 of them still named "ChatGPT Image".
_SIZES = frozenset({(1254, 1254), (1024, 1024), (1024, 1536), (1086, 1448)})


def ai_mark(url: str, width: int | None, height: int | None) -> str | None:
    """ "named": its file name says so. "probable": its exact size does. None: nothing speaks for it."""
    name = url.split("?", 1)[0].rsplit("/", 1)[-1]
    if _NAMES.search(name):
        return NAMED
    if width and height and tuple(sorted((width, height))) in _SIZES:
        return PROBABLE
    return None


_CDN = re.compile(r"/(?:cdn/shop|s/files/(?:\d+/)+)/?((?:files|products)/[^?#]+)")


def same_file(url: str) -> str:
    """The picture's file, whatever address and version the store serves it under."""
    path = url.split("?", 1)[0]
    found = _CDN.search(path)
    return found.group(1) if found else path


class Picture(Protocol):
    source_url: str
    width_px: int | None
    height_px: int | None
    ai_mark: str | None


def shortest(picture: Picture) -> int:
    return min(picture.width_px or 0, picture.height_px or 0)


def shown_by(pictures: Iterable[tuple[int, str | None, str]]) -> dict[tuple[str, str], set[int]]:
    """(product id, line, address) of every picture -> which products of one line show the same file."""
    out: dict[tuple[str, str], set[int]] = defaultdict(set)
    for product_id, line, url in pictures:
        if line:
            out[line, same_file(url)].add(product_id)
    return out


def best(
    pictures: Iterable[Picture], minimum_px: int, *, shared: frozenset[str] = frozenset()
) -> tuple[Picture | None, str | None]:
    """The sharpest real picture that shows only this product, and why there is none."""
    rows = list(pictures)
    if not rows:
        return None, "no_picture"
    # a store that states no size: the dashboard measures the file
    large = [p for p in rows if shortest(p) >= minimum_px or not (p.width_px and p.height_px)]
    real = [p for p in large if p.ai_mark is None]
    own = [p for p in real if same_file(p.source_url) not in shared]
    if own:
        return max(own, key=shortest), None
    if real:
        return None, "picture_shared"
    return None, "picture_only_ai" if large else "picture_too_small"
