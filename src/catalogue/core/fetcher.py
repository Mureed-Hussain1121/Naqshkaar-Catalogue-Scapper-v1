"""Polite HTTP fetcher shared by every adapter.

Features (SKILL.md section 11):
  * identifiable User-Agent
  * minimum delay between requests to the same host (and the site's Crawl-delay if larger)
  * retries with exponential backoff on timeouts, connection errors, 429 and 5xx
  * a store that refuses us (429 or 403) three times in a run ends the run: we back off and never
    look for a way around a block
  * robots.txt is fetched once per host and respected (fail-closed if it cannot be read)
  * optional on-disk cache of successful responses, for development (entries expire, so a
    cached page can never quietly stand in for a live one for ever)
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from catalogue.core.logging import event, get_logger

log = get_logger("fetcher")

RETRY_STATUS = {429, 500, 502, 503, 504}
REFUSED_STATUS = {403, 429}  # "you may not" and "not so fast"
REFUSAL_LIMIT = 3  # refusals by one host in one run before the run ends
REFUSAL_PAUSE = 30.0  # seconds, doubled each time, when the store does not say how long to wait
LONGEST_WAIT = 120.0  # a store that asks for a longer pause gets one: the run ends
DEFAULT_ACCEPT = "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"


class FetchError(Exception):
    """A request failed for good (after retries, or with a non-retryable status)."""

    def __init__(self, message: str, url: str, status_code: int | None = None):
        super().__init__(message)
        self.url = url
        self.status_code = status_code


class RobotsDisallowed(FetchError):
    """robots.txt does not allow us to fetch this URL."""


class RobotsUnavailable(FetchError):
    """robots.txt could not be read (network down or server error), so we must not scrape."""


class StoreBlocked(FetchError):
    """The store refused us too often. The whole run must stop: no retry, no way around it."""


@dataclass
class FetchResult:
    url: str  # final URL (after redirects)
    status_code: int
    content: bytes
    encoding: str = "utf-8"
    headers: dict[str, str] = field(default_factory=dict)
    from_cache: bool = False

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


@dataclass
class _Robots:
    parser: RobotFileParser
    crawl_delay: float | None
    sitemaps: list[str]


class Fetcher:
    def __init__(
        self,
        *,
        user_agent: str,
        delay_seconds: float = 2.0,
        timeout: float = 30.0,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        backoff_max: float = 60.0,
        respect_robots: bool = True,
        max_requests: int | None = None,
        cache_dir: Path | None = None,
        cache_max_age_seconds: float | None = 86_400.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.user_agent = user_agent
        self.delay_seconds = delay_seconds
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.respect_robots = respect_robots
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.cache_max_age_seconds = cache_max_age_seconds
        self._sleep = sleep
        self._clock = clock
        self._last_request: dict[str, float] = {}
        self.max_requests = max_requests  # the run ends here, whatever is left to visit
        self.requests_made = 0
        self._refusals: dict[str, int] = {}
        self._hold_until: dict[str, float] = {}
        self._robots: dict[str, _Robots] = {}
        self._client = httpx.Client(
            headers={
                "User-Agent": user_agent,
                "Accept": DEFAULT_ACCEPT,
                "Accept-Language": "en",
            },
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    # ---------- lifecycle ----------

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Fetcher:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------- public API ----------

    def get(self, url: str, *, refresh: bool = False) -> FetchResult:
        """Fetch `url`. Uses the disk cache when enabled (unless refresh=True)."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise FetchError(f"Only http(s) URLs can be fetched: {url!r}", url)

        if self.cache_dir and not refresh:
            cached = self._cache_read(url)
            if cached is not None:
                event(log, "cache hit", url=url)
                return cached

        if self.respect_robots and not self.is_allowed(url):
            raise RobotsDisallowed(f"robots.txt disallows fetching {url}", url)

        result = self._request(url)
        if self.cache_dir and result.status_code == 200:
            self._cache_write(url, result)
        return result

    def get_json(self, url: str, *, refresh: bool = False) -> Any:
        return self.get(url, refresh=refresh).json()

    def is_allowed(self, url: str) -> bool:
        """True if robots.txt allows our User-Agent to fetch `url`."""
        robots = self._robots_for(url)
        return robots.parser.can_fetch(self.user_agent, url)

    def robots_info(self, url: str) -> dict[str, Any]:
        """Summary of a site's robots.txt for our User-Agent (used for store recon)."""
        robots = self._robots_for(url)
        return {
            "allowed": robots.parser.can_fetch(self.user_agent, url),
            "crawl_delay": robots.crawl_delay,
            "sitemaps": list(robots.sitemaps),
        }

    # ---------- robots.txt ----------

    def _robots_for(self, url: str) -> _Robots:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        cached = self._robots.get(origin)
        if cached is not None:
            return cached

        robots_url = f"{origin}/robots.txt"
        parser = RobotFileParser()
        try:
            response = self._request(robots_url, raise_for_status=False)
        except FetchError as exc:
            raise RobotsUnavailable(
                f"Could not read {robots_url} ({exc}); refusing to scrape without robots.txt",
                robots_url,
                exc.status_code,
            ) from exc

        if response.status_code == 200:
            parser.parse(response.text.splitlines())
        elif response.status_code in (401, 403):
            parser.parse(["User-agent: *", "Disallow: /"])  # access denied: treat as disallow-all
        elif 400 <= response.status_code < 500:
            parser.parse([])  # no robots.txt (404 etc.): everything allowed
        else:
            raise RobotsUnavailable(
                f"{robots_url} returned {response.status_code}; refusing to scrape",
                robots_url,
                response.status_code,
            )

        crawl_delay = parser.crawl_delay(self.user_agent)
        robots = _Robots(
            parser=parser,
            crawl_delay=float(crawl_delay) if crawl_delay is not None else None,
            sitemaps=list(parser.site_maps() or []),
        )
        self._robots[origin] = robots
        event(
            log,
            "robots.txt read",
            origin=origin,
            status=response.status_code,
            crawl_delay=robots.crawl_delay,
            sitemaps=len(robots.sitemaps),
        )
        return robots

    # ---------- requests, delay and retries ----------

    def _delay_for(self, origin: str) -> float:
        robots = self._robots.get(origin)
        crawl = robots.crawl_delay if robots and robots.crawl_delay else 0.0
        return max(self.delay_seconds, crawl)

    def _wait_turn(self, url: str) -> None:
        parts = urlsplit(url)
        host = parts.netloc
        origin = f"{parts.scheme}://{parts.netloc}"
        last = self._last_request.get(host)
        if last is not None:
            wait = self._delay_for(origin) - (self._clock() - last)
            wait = max(wait, self._hold_until.pop(host, 0.0) - self._clock())
            if wait > 0:
                self._sleep(wait)
        self._last_request[host] = self._clock()

    def _refused(self, url: str, status: int, retry_after: str | None) -> float:
        """Count a 429/403. Returns how long to stay away, or ends the run (StoreBlocked)."""
        host = urlsplit(url).netloc
        count = self._refusals[host] = self._refusals.get(host, 0) + 1
        try:
            asked = float(retry_after) if retry_after else None
        except ValueError:
            asked = None  # an HTTP date: use our own pause
        if count >= REFUSAL_LIMIT or (asked is not None and asked > LONGEST_WAIT):
            why = (
                f"{host} refused {count} request(s) this run (last: HTTP {status})"
                if count >= REFUSAL_LIMIT
                else f"{host} asked us to stay away for {asked:.0f} s (HTTP {status})"
            )
            raise StoreBlocked(f"{why}; stopping the run", url, status)
        return asked if asked is not None else REFUSAL_PAUSE * 2 ** (count - 1)

    def _backoff(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 120.0)
            except ValueError:
                pass
        return min(self.backoff_max, self.backoff_base * (2**attempt))

    def _request(self, url: str, *, raise_for_status: bool = True) -> FetchResult:
        last_problem = "unknown error"
        last_status: int | None = None
        for attempt in range(self.max_retries + 1):
            self._wait_turn(url)
            retry_after = None
            refusal_pause = None
            if self.max_requests is not None and self.requests_made >= self.max_requests:
                raise StoreBlocked(f"the limit of {self.max_requests} requests is used up", url)
            self.requests_made += 1
            try:
                response = self._client.get(url)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_problem = f"{exc.__class__.__name__}: {exc}"
                last_status = None
            else:
                last_status = response.status_code
                if response.status_code in REFUSED_STATUS and raise_for_status:
                    refusal_pause = self._refused(
                        url, response.status_code, response.headers.get("retry-after")
                    )
                if response.status_code not in RETRY_STATUS:
                    if refusal_pause is not None:  # 403: this page is closed; the next one waits
                        self._hold_until[urlsplit(url).netloc] = self._clock() + refusal_pause
                    if raise_for_status and response.status_code >= 400:
                        raise FetchError(
                            f"HTTP {response.status_code} for {url}", url, response.status_code
                        )
                    return FetchResult(
                        url=str(response.url),
                        status_code=response.status_code,
                        content=response.content,
                        encoding=response.encoding or "utf-8",
                        headers={k.lower(): v for k, v in response.headers.items()},
                    )
                last_problem = f"HTTP {response.status_code}"
                retry_after = response.headers.get("retry-after")

            if attempt < self.max_retries:
                pause = (
                    refusal_pause
                    if refusal_pause is not None
                    else self._backoff(attempt, retry_after)
                )
                event(
                    log,
                    "retrying",
                    level=logging.WARNING,
                    url=url,
                    attempt=attempt + 1,
                    problem=last_problem,
                    wait_seconds=round(pause, 2),
                )
                self._sleep(pause)

        raise FetchError(
            f"Giving up on {url} after {self.max_retries + 1} attempts ({last_problem})",
            url,
            last_status,
        )

    # ---------- disk cache ----------

    def _cache_paths(self, url: str) -> tuple[Path, Path]:
        assert self.cache_dir is not None
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{key}.json", self.cache_dir / f"{key}.body"

    def _cache_read(self, url: str) -> FetchResult | None:
        meta_path, body_path = self._cache_paths(url)
        if not (meta_path.exists() and body_path.exists()):
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if self.cache_max_age_seconds is not None and meta.get("fetched_at"):
                age = (
                    datetime.now(UTC) - datetime.fromisoformat(meta["fetched_at"])
                ).total_seconds()
                if age > self.cache_max_age_seconds:
                    return None  # too old to stand in for the live page
            return FetchResult(
                url=meta["final_url"],
                status_code=meta["status_code"],
                content=body_path.read_bytes(),
                encoding=meta.get("encoding", "utf-8"),
                headers=meta.get("headers", {}),
                from_cache=True,
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None  # unreadable cache entry: treat as a miss

    def _cache_write(self, url: str, result: FetchResult) -> None:
        assert self.cache_dir is not None
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        meta_path, body_path = self._cache_paths(url)
        body_path.write_bytes(result.content)
        meta_path.write_text(
            json.dumps(
                {
                    "url": url,
                    "final_url": result.url,
                    "status_code": result.status_code,
                    "encoding": result.encoding,
                    "headers": result.headers,
                    "fetched_at": datetime.now(UTC).isoformat(),
                }
            ),
            encoding="utf-8",
        )
