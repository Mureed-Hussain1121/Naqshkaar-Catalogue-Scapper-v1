"""A store's Storefront API made from recorded products, served through httpx.MockTransport."""

import copy
import json
import re
from pathlib import Path

import httpx

from catalogue.core.fetcher import Fetcher

FIXTURES = Path(__file__).parent / "fixtures" / "storefront"


def recorded(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeStorefront:
    """collections: handle -> products. Answers lists (with cursors) and products by name.

    script    answers to give first, one per request: an httpx.Response or a dict
    per_page  at most this many products in one answer, whatever is asked for"""

    def __init__(self, collections, per_page=250):
        self.collections, self.per_page = copy.deepcopy(collections), per_page
        self.script = []
        self.asked = []  # the variables of every API request
        self.robots = "User-agent: *\nDisallow: /cart\n"

    def products(self):
        return {p["handle"]: p for nodes in self.collections.values() for p in nodes}

    def __call__(self, request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=self.robots)
        assert request.method == "POST", f"a page was asked for: {request.url}"
        assert re.fullmatch(r"/api/20\d\d-\d\d/graphql\.json", request.url.path)
        assert not [h for h in request.headers if "token" in h.lower()]
        variables = json.loads(request.content)["variables"]
        self.asked.append(variables)
        if self.script:
            answer = self.script.pop(0)
            if answer is not None:
                return (
                    answer
                    if isinstance(answer, httpx.Response)
                    else httpx.Response(200, json=answer)
                )
        if "first" in variables:
            return httpx.Response(200, json={"data": {"collection": self._list(variables)}})
        names = {k: v for k, v in variables.items() if k not in ("pictures", "variants")}
        keys = {"p": names["handle"]} if "handle" in names else names
        data = {
            k: self._cut(self.products().get(h), variables["variants"]) for k, h in keys.items()
        }
        return httpx.Response(200, json={"data": data})

    def _list(self, variables):
        nodes = self.collections.get(variables["handle"])
        if nodes is None:
            return None
        start = int(variables["after"] or 0)
        end = start + min(variables["first"], self.per_page)
        more = end < len(nodes)
        return {
            "products": {
                "pageInfo": {"hasNextPage": more, "endCursor": str(end)},
                "nodes": [self._cut(n, variables["variants"]) for n in nodes[start:end]],
            }
        }

    @staticmethod
    def _cut(node, variants):
        if node is None:
            return None
        node = copy.deepcopy(node)
        every = node["variants"]["nodes"]
        node["variants"] = {
            "nodes": every[:variants],
            "pageInfo": {"hasNextPage": len(every) > variants},
        }
        return node


def make_fetcher(site, **options):
    sleeps = []
    fetcher = Fetcher(
        user_agent="Naqshkaar-Test/1.0",
        delay_seconds=0,
        transport=httpx.MockTransport(site),
        sleep=sleeps.append,
        **options,
    )
    fetcher.sleeps = sleeps
    return fetcher
