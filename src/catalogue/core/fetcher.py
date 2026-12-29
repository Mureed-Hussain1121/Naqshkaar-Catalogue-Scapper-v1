"""Polite HTTP fetcher shared by every adapter.

Features (SKILL.md section 11):
  * identifiable User-Agent
  * minimum delay between requests to the same host (and the site's Crawl-delay if larger)
  * retries with exponential backoff on timeouts, connection errors, 429 and 5xx
  * a store that refuses us (429 or 403) three times in a run ends the run: we back off and never
    look for a way around a block
  * after a refusal the run asks at half the speed, and Retry-After is obeyed, also by the next run
  * one process at a time per store (core/gate.py), with the pause kept between runs
  * robots.txt is fetched once per host and respected (fail-closed if it cannot be read)
  * optional on-disk cache of successful responses, for development (entries expire, so a
    cached page can never quietly stand in for a live one for ever)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from catalogue.core.gate import HostGate
from catalogue.core.logging import event, get_logger

log = get_logger("fetcher")

RETRY_STATUS = {429, 500, 502, 503, 504}
REFUSED_STATUS = {403, 429, 430}  # "you may not", "not so fast", Shopify's "you look suspicious"
REFUSAL_LIMIT = 3  # refusals by one host in one run before the run ends
REFUSAL_PAUSE = 30.0  # seconds, doubled each time, when the store does not say how long to wait
REST = 3600.0  # seconds to leave a store alone after a run it ended, when it does not say how long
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


class RunStopped(StoreBlocked):
    """A person asked for the run to end. What was read is saved, and the next run goes on from here."""


class StoreBusy(StoreBlocked):
    """Another run is asking this store right now."""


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
        gate_dir: Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        stop: Callable[[], bool] | None = None,
        on_request: Callable[[int], None] | None = None,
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
        self._wall = wall
        self._stop, self._on_request = stop, on_request  # asked before, and told of, every request
        self._gate_dir = Path(gate_dir) if gate_dir else None
        self._gates: dict[str, HostGate] = {}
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
        for gate in self._gates.values():
            gate.release()
        self._gates.clear()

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

    def post_json(
        self, url: str, payload: dict[str, Any], *, refused: Callable[[Any], bool] | None = None
    ) -> Any:
        """POST JSON to an API the store offers, with the same rules as for a page. `refused` finds a
        "not so fast" that comes as a normal answer (GraphQL does that); it counts like a 429."""
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        key = f"{url}#{hashlib.sha256(body).hexdigest()}"
        if self.cache_dir and (cached := self._cache_read(key)) is not None:
            event(log, "cache hit", url=url)
            return cached.json()
        if self.respect_robots and not self.is_allowed(url):
            raise RobotsDisallowed(f"robots.txt disallows fetching {url}", url)
        result = self._request(url, body=body, refused=refused)
        try:
            answer = result.json()
        except ValueError as exc:
            raise FetchError(f"{url} did not answer with JSON", url, result.status_code) from exc
        if self.cache_dir and not (isinstance(answer, dict) and answer.get("errors")):
            self._cache_write(key, result)  # GraphQL reports errors with a 200: never keep one
        return answer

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
        except StoreBlocked:
            raise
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
        slower = 2 ** self._refusals.get(urlsplit(origin).netloc, 0)  # it has said "not so fast"
        return max(self.delay_seconds, crawl) * slower

    def _wait_turn(self, url: str) -> None:
        parts = urlsplit(url)
        host = parts.netloc
        origin = f"{parts.scheme}://{parts.netloc}"
        self._enter(host, url)
        last = self._last_request.get(host)
        if last is not None:
            wait = self._delay_for(origin) - (self._clock() - last)
            wait = max(wait, self._hold_until.pop(host, 0.0) - self._clock())
            if wait > 0:
                self._pause(wait, url)
        self._may_go_on(url)
        self._last_request[host] = self._clock()
        if host in self._gates:
            self._gates[host].remember(last_request=self._wall())

    def _may_go_on(self, url: str) -> None:
        if self._stop is not None and self._stop():
            raise RunStopped("stopped by a person", url)

    def _pause(self, seconds: float, url: str) -> None:
        """The pause between two requests is never shorter; it only ends at once when the run is to stop."""
        while self._stop is not None and seconds > 2:
            self._may_go_on(url)
            self._sleep(2)
            seconds -= 2
        self._sleep(seconds)

    def take_store(self, url: str) -> None:
        """Take the store's gate before anything is written down about a run. StoreBusy: another run has it."""
        self._enter(urlsplit(url).netloc, url)

    def _enter(self, host: str, url: str) -> None:
        """Take the store's gate on the first request to it, and carry on where the last run stopped."""
        if self._gate_dir is None or host in self._gates:
            return
        gate = HostGate(self._gate_dir, host)
        if not gate.acquire():
            raise StoreBusy(f"another run is asking {host} now; wait until it has finished", url)
        self._gates[host] = gate
        now = self._wall()
        until = gate.state.get("not_before", 0.0)
        if until > now:
            when = datetime.fromtimestamp(until).strftime("%Y-%m-%d %H:%M")
            raise StoreBlocked(f"{host} asked to be left alone until {when}", url)
        if "last_request" in gate.state:
            self._last_request[host] = self._clock() - max(0.0, now - gate.state["last_request"])
        left = gate.state.get("pause_until", 0.0) - now
        if left > 0:  # a short pause the last run did not sit out: this one does
            self._hold_until[host] = self._clock() + left

    def _leave_alone(self, host: str, seconds: float) -> None:
        if host in self._gates:
            self._gates[host].remember(not_before=self._wall() + seconds)

    def _short_pause(self, host: str, seconds: float) -> float:
        """This run sits it out; written down for the next one, should a person stop this run before it is over."""
        if host in self._gates:
            self._gates[host].remember(pause_until=self._wall() + seconds)
        return seconds

    def _asked_to_wait(self, retry_after: str | None) -> float | None:
        """Retry-After in seconds; it may be a number or a date."""
        if not retry_after:
            return None
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass
        try:
            return max(0.0, parsedate_to_datetime(retry_after).timestamp() - self._wall())
        except (ValueError, TypeError):
            return None

    def _note_api_version(self, url: str, response: httpx.Response) -> None:
        """Which version of its API the store really answers with: an old one it no longer has is replaced silently."""
        said = response.headers.get("x-shopify-api-version", "")
        found = re.fullmatch(r"(20\d\d)-(\d\d)", said.strip())
        host = urlsplit(url).netloc
        if found and host in self._gates:
            version = int(found.group(1)) * 100 + int(found.group(2))
            asked = re.search(
                r"/api/(20\d\d)-(\d\d)/", url
            )  # an answer only says something about what was asked
            ours = int(asked.group(1)) * 100 + int(asked.group(2)) if asked else 0
            self._gates[host].remember(api_version=version, api_asked=ours, api_seen=self._wall())

    def _refused(self, url: str, status: int, retry_after: str | None) -> float:
        """Count a 429/403. Returns how long to stay away, or ends the run (StoreBlocked)."""
        host = urlsplit(url).netloc
        count = self._refusals[host] = self._refusals.get(host, 0) + 1
        asked = self._asked_to_wait(retry_after)
        if count >= REFUSAL_LIMIT or (asked is not None and asked > LONGEST_WAIT):
            why = (
                f"{host} refused {count} request(s) this run (last: HTTP {status})"
                if count >= REFUSAL_LIMIT
                else f"{host} asked us to stay away for {asked:.0f} s (HTTP {status})"
            )
            self._leave_alone(host, max(asked or 0.0, REST if count >= REFUSAL_LIMIT else 0.0))
            raise StoreBlocked(f"{why}; stopping the run", url, status)
        return self._short_pause(
            host, asked if asked is not None else REFUSAL_PAUSE * 2 ** (count - 1)
        )

    def _backoff(
        self, url: str, attempt: int, status: int | None, retry_after: str | None
    ) -> float:
        asked = self._asked_to_wait(retry_after)
        if asked is not None:
            if asked > LONGEST_WAIT:
                host = urlsplit(url).netloc
                self._leave_alone(host, asked)
                raise StoreBlocked(
                    f"{host} asked us to stay away for {asked:.0f} s (HTTP {status}); stopping the run",
                    url,
                    status,
                )
            return self._short_pause(urlsplit(url).netloc, asked)
        return min(self.backoff_max, self.backoff_base * (2**attempt))

    def _request(
        self,
        url: str,
        *,
        raise_for_status: bool = True,
        body: bytes | None = None,
        refused: Callable[[Any], bool] | None = None,
    ) -> FetchResult:
        last_problem = "unknown error"
        last_status: int | None = None
        for attempt in range(self.max_retries + 1):
            self._wait_turn(url)
            retry_after = None
            refusal_pause = None
            if self.max_requests is not None and self.requests_made >= self.max_requests:
                raise StoreBlocked(f"the limit of {self.max_requests} requests is used up", url)
            self.requests_made += 1
            if self._on_request is not None:
                self._on_request(self.requests_made)
            try:
                if body is None:
                    response = self._client.get(url)
                else:
                    response = self._client.post(
                        url,
                        content=body,
                        headers={"Content-Type": "application/json", "Accept": "application/json"},
                    )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_problem = f"{exc.__class__.__name__}: {exc}"
                last_status = None
            else:
                last_status = response.status_code
                self._note_api_version(url, response)
                if last_status == 200 and refused is not None and _says(refused, response):
                    last_status = 429
                if last_status in REFUSED_STATUS and raise_for_status:
                    refusal_pause = self._refused(
                        url, last_status, response.headers.get("retry-after")
                    )
                if last_status not in RETRY_STATUS:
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
                last_problem = f"HTTP {last_status}"
                retry_after = response.headers.get("retry-after")

            if attempt < self.max_retries:
                pause = (
                    refusal_pause
                    if refusal_pause is not None
                    else self._backoff(url, attempt, last_status, retry_after)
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
                self._pause(pause, url)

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


def _says(refused: Callable[[Any], bool], response: httpx.Response) -> bool:
    try:
        return refused(response.json())
    except ValueError:
        return False
