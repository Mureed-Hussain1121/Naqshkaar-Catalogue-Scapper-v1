"""Fetcher tests use httpx.MockTransport and a fake clock: no network, no real waiting."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from catalogue.core.fetcher import Fetcher, FetchError, RobotsDisallowed, StoreBlocked

UA = "Naqshkaar-Catalogue-Bot/1.0 (contact: team@example.com)"


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


def make(handler, **kwargs):
    clock = Clock()
    kwargs.setdefault("delay_seconds", 0)
    kwargs.setdefault("respect_robots", False)
    fetcher = Fetcher(
        user_agent=UA,
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        clock=clock.now,
        **kwargs,
    )
    return fetcher, clock


def ok(request):
    return httpx.Response(200, text="<html>hello</html>")


def test_sends_user_agent_and_returns_text():
    seen = {}

    def handler(request):
        seen["ua"] = request.headers["user-agent"]
        return httpx.Response(
            200, text="héllo", headers={"content-type": "text/html; charset=utf-8"}
        )

    fetcher, _ = make(handler)
    result = fetcher.get("https://shop.test/p/1")
    assert seen["ua"] == UA
    assert result.text == "héllo" and result.status_code == 200 and not result.from_cache


def test_get_json():
    fetcher, _ = make(lambda r: httpx.Response(200, json={"a": 1}))
    assert fetcher.get_json("https://shop.test/api") == {"a": 1}


@pytest.mark.parametrize(
    "url", ["ftp://shop.test/x", "file:///etc/passwd", "shop.test/x", "javascript:1"]
)
def test_rejects_non_http_urls(url):
    fetcher, _ = make(ok)
    with pytest.raises(FetchError):
        fetcher.get(url)


def test_404_raises_without_retrying():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(404)

    fetcher, clock = make(handler)
    with pytest.raises(FetchError) as exc:
        fetcher.get("https://shop.test/missing")
    assert exc.value.status_code == 404 and len(calls) == 1 and clock.sleeps == []


def test_retries_503_then_succeeds_with_exponential_backoff():
    responses = iter([503, 503, 200])
    fetcher, clock = make(lambda r: httpx.Response(next(responses), text="ok"), backoff_base=1.0)
    assert fetcher.get("https://shop.test/p").status_code == 200
    assert clock.sleeps == [1.0, 2.0]


def test_gives_up_after_max_retries():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(500)

    fetcher, _ = make(handler, max_retries=2)
    with pytest.raises(FetchError, match="Giving up"):
        fetcher.get("https://shop.test/p")
    assert len(calls) == 3  # first try + 2 retries


def test_429_honours_retry_after():
    responses = iter(
        [httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200, text="ok")]
    )
    fetcher, clock = make(lambda r: next(responses))
    fetcher.get("https://shop.test/p")
    assert clock.sleeps == [7.0]


def test_timeout_is_retried():
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ConnectTimeout("slow", request=request)
        return httpx.Response(200, text="ok")

    fetcher, _ = make(handler)
    assert fetcher.get("https://shop.test/p").text == "ok" and state["n"] == 2


def test_delay_between_requests_to_same_host_only():
    fetcher, clock = make(ok, delay_seconds=2.0)
    fetcher.get("https://a.test/1")
    assert clock.sleeps == []  # first request never waits
    fetcher.get("https://a.test/2")
    assert clock.sleeps == [2.0]
    fetcher.get("https://b.test/1")  # a different host has its own timer
    assert clock.sleeps == [2.0]


# ---------- robots.txt ----------


def robots_site(robots_status=200, robots_body="", page_status=200):
    log = []

    def handler(request):
        log.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(robots_status, text=robots_body)
        return httpx.Response(page_status, text="page")

    return handler, log


def test_robots_disallow_blocks_fetch_without_requesting_the_page():
    handler, log = robots_site(robots_body="User-agent: *\nDisallow: /private/\n")
    fetcher, _ = make(handler, respect_robots=True)
    with pytest.raises(RobotsDisallowed):
        fetcher.get("https://shop.test/private/secret")
    assert "/private/secret" not in log
    assert fetcher.get("https://shop.test/public/page").text == "page"


def test_robots_is_fetched_once_per_host():
    handler, log = robots_site(robots_body="User-agent: *\nAllow: /\n")
    fetcher, _ = make(handler, respect_robots=True)
    for i in range(3):
        fetcher.get(f"https://shop.test/p/{i}")
    assert log.count("/robots.txt") == 1


def test_our_own_user_agent_section_is_used():
    body = "User-agent: Naqshkaar-Catalogue-Bot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
    handler, _ = robots_site(robots_body=body)
    fetcher, _ = make(handler, respect_robots=True)
    with pytest.raises(RobotsDisallowed):
        fetcher.get("https://shop.test/anything")


def test_missing_robots_means_allowed():
    handler, _ = robots_site(robots_status=404)
    fetcher, _ = make(handler, respect_robots=True)
    assert fetcher.get("https://shop.test/p").text == "page"


def test_robots_server_error_fails_closed():
    handler, _ = robots_site(robots_status=500)
    fetcher, _ = make(handler, respect_robots=True, max_retries=1)
    with pytest.raises(FetchError, match="robots"):
        fetcher.get("https://shop.test/p")


def test_robots_403_means_disallow_all():
    handler, _ = robots_site(robots_status=403)
    fetcher, _ = make(handler, respect_robots=True)
    with pytest.raises(RobotsDisallowed):
        fetcher.get("https://shop.test/p")


def test_crawl_delay_larger_than_configured_delay_wins():
    handler, _ = robots_site(robots_body="User-agent: *\nCrawl-delay: 5\n")
    fetcher, clock = make(handler, respect_robots=True, delay_seconds=1.0)
    fetcher.get("https://shop.test/p1")
    fetcher.get("https://shop.test/p2")
    assert max(clock.sleeps) == pytest.approx(5.0)


def test_robots_info_reports_sitemaps_and_delay():
    body = (
        "User-agent: *\nCrawl-delay: 3\nDisallow: /cart\nSitemap: https://shop.test/sitemap.xml\n"
    )
    handler, _ = robots_site(robots_body=body)
    fetcher, _ = make(handler, respect_robots=True)
    info = fetcher.robots_info("https://shop.test/products")
    assert info == {
        "allowed": True,
        "crawl_delay": 3.0,
        "sitemaps": ["https://shop.test/sitemap.xml"],
    }
    assert fetcher.robots_info("https://shop.test/cart")["allowed"] is False


# ---------- disk cache ----------


def test_cache_avoids_second_request_and_survives_new_instance(tmp_path):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, text="cached body")

    first, _ = make(handler, cache_dir=tmp_path)
    assert first.get("https://shop.test/p").from_cache is False
    again = first.get("https://shop.test/p")
    assert again.from_cache and again.text == "cached body" and len(calls) == 1

    second, _ = make(handler, cache_dir=tmp_path)  # a brand-new Fetcher reads the same cache
    assert second.get("https://shop.test/p").from_cache and len(calls) == 1


def test_refresh_bypasses_cache(tmp_path):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, text=f"v{len(calls)}")

    fetcher, _ = make(handler, cache_dir=tmp_path)
    assert fetcher.get("https://shop.test/p").text == "v1"
    assert fetcher.get("https://shop.test/p", refresh=True).text == "v2"
    assert fetcher.get("https://shop.test/p").text == "v2"  # cache was refreshed


def test_errors_are_not_cached(tmp_path):
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        return httpx.Response(404 if state["n"] == 1 else 200, text="now fine")

    fetcher, _ = make(handler, cache_dir=tmp_path)
    with pytest.raises(FetchError):
        fetcher.get("https://shop.test/p")
    assert fetcher.get("https://shop.test/p").text == "now fine"


def test_cache_hit_needs_no_robots_or_delay(tmp_path):
    handler, log = robots_site(robots_body="User-agent: *\nAllow: /\n")
    fetcher, clock = make(handler, respect_robots=True, delay_seconds=2.0, cache_dir=tmp_path)
    fetcher.get("https://shop.test/p")
    before = (len(log), list(clock.sleeps))
    fetcher.get("https://shop.test/p")
    assert (len(log), clock.sleeps) == before


def _age_cache_entry(cache_dir, seconds):
    meta = next(cache_dir.glob("*.json"))
    data = json.loads(meta.read_text(encoding="utf-8"))
    data["fetched_at"] = (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()
    meta.write_text(json.dumps(data), encoding="utf-8")
    return meta


def test_an_expired_cache_entry_is_fetched_again(tmp_path):
    """A cached page must never quietly stand in for the live one for ever."""
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, text=f"v{len(calls)}")

    fetcher, _ = make(handler, cache_dir=tmp_path, cache_max_age_seconds=60)
    assert fetcher.get("https://shop.test/p").text == "v1"
    _age_cache_entry(tmp_path, 59)
    assert fetcher.get("https://shop.test/p").from_cache  # still young enough
    _age_cache_entry(tmp_path, 61)
    result = fetcher.get("https://shop.test/p")
    assert (result.text, result.from_cache, len(calls)) == ("v2", False, 2)


def test_a_cache_entry_with_an_unreadable_date_is_a_miss_not_a_crash(tmp_path):
    def handler(request):
        return httpx.Response(200, text="live")

    fetcher, _ = make(handler, cache_dir=tmp_path)
    fetcher.get("https://shop.test/p")
    meta = next(tmp_path.glob("*.json"))
    data = json.loads(meta.read_text(encoding="utf-8"))
    for broken in ("yesterday", "2026-01-01T00:00:00"):  # not a date; a date without a timezone
        data["fetched_at"] = broken
        meta.write_text(json.dumps(data), encoding="utf-8")
        assert fetcher.get("https://shop.test/p").from_cache is False


# ---------- a store that refuses us ----------


def test_three_refusals_end_the_run_and_nothing_more_is_requested():
    asked = []

    def handler(request):
        asked.append(request.url.path)
        return httpx.Response(429)

    fetcher, clock = make(handler)
    with pytest.raises(StoreBlocked, match="refused 3 request"):
        fetcher.get("https://shop.test/a")
    assert len(asked) == 3  # not the usual four attempts
    assert [s for s in clock.sleeps if s >= 30] == [30.0, 60.0]


def test_403_is_not_retried_but_counts_and_makes_the_next_request_wait():
    fetcher, clock = make(lambda request: httpx.Response(403))
    for _ in range(2):
        with pytest.raises(FetchError) as caught:
            fetcher.get("https://shop.test/a")
        assert not isinstance(caught.value, StoreBlocked)
    assert max(clock.sleeps) >= 29
    with pytest.raises(StoreBlocked):
        fetcher.get("https://shop.test/b")


def test_a_store_that_asks_for_a_long_pause_gets_one():
    fetcher, _ = make(lambda request: httpx.Response(429, headers={"retry-after": "3600"}))
    with pytest.raises(StoreBlocked, match="stay away for 3600 s"):
        fetcher.get("https://shop.test/a")


def test_a_request_limit_ends_the_run():
    asked = []

    def handler(request):
        asked.append(1)
        return httpx.Response(200, text="ok")

    fetcher, _ = make(handler, max_requests=2)
    fetcher.get("https://shop.test/a")
    fetcher.get("https://shop.test/b")
    with pytest.raises(StoreBlocked, match="limit of 2 requests"):
        fetcher.get("https://shop.test/c")
    assert len(asked) == 2
