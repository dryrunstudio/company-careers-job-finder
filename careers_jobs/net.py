"""HTTP for the tool: one honest bot name, robots.txt obeyed, a polite gap between requests to the same host."""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from protego import Protego

from . import __version__

USER_AGENT = f"Mozilla/5.0 (compatible; CompanyCareersJobFinder/{__version__}; +https://apify.com/dryrunstudio)"
ROBOTS_AGENT = "CompanyCareersJobFinder"
MIN_GAP = 0.25            # seconds between two requests to the same host, at least
MAX_CRAWL_DELAY = 10.0    # a robots.txt that asks for more than this is honoured at this value; the run would stall
_CHARSET_RE = re.compile(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9_\-]+)", re.I)
BLOCK_MARKERS = ("just a moment...", "attention required", "cf-chl-", "challenge-platform", "captcha-delivery",
                 "px-captcha", "access denied", "request unsuccessful. incapsula", "verify you are human")
CHALLENGE_MARKERS = ("<title>just a moment...</title>", "verify you are human", "px-captcha", "captcha-delivery",
                     "cf-chl-", "challenge-platform")


@dataclass
class Page:
    url: str
    status: int = 0
    text: str = ""
    error: str = ""           # "robots", "timeout", "no connection", "certificate problem", "too large", ...
    blocked: bool = False

    @property
    def ok(self) -> bool:
        return not self.error and not self.blocked and 200 <= self.status < 300

    def json(self):
        return json.loads(self.text)


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def _decode(raw: bytes, header_charset: str | None) -> str:
    names = [header_charset] if header_charset else []
    match = _CHARSET_RE.search(raw[:4096])
    if match:
        names.append(match.group(1).decode("ascii", "ignore"))
    for name in names + ["utf-8"]:
        try:
            return raw.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def looks_blocked(status: int, text: str) -> bool:
    head = text[:6000].lower()
    if status in (403, 406, 429):
        return True
    if status in (401, 503) and any(mark in head for mark in BLOCK_MARKERS):
        return True
    return len(text) < 30_000 and any(mark in head for mark in CHALLENGE_MARKERS)


class Net:
    """One shared client. `get` checks robots.txt (when asked to), waits its turn for the host, then fetches."""

    def __init__(self, respect_robots: bool = True, timeout: float = 25.0, concurrency: int = 10) -> None:
        self.respect_robots = respect_robots
        self.client = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en,*;q=0.5"},
            timeout=httpx.Timeout(timeout, connect=8.0),
            limits=httpx.Limits(max_connections=max(10, concurrency * 3), max_keepalive_connections=20),
            follow_redirects=True, max_redirects=6)
        self._robots: dict[str, Protego | None] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._next_slot: dict[str, float] = {}

    async def close(self) -> None:
        await self.client.aclose()

    async def _rules(self, origin: str) -> Protego | None:
        lock = self._robots_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin not in self._robots:
                await self._wait_turn(origin, MIN_GAP)
                page = await self._fetch(origin + "/robots.txt", 500_000, "text/plain,*/*;q=0.5", True)
                usable = page.status == 200 and not page.error and "<html" not in page.text[:500].lower()
                # A missing or unreadable robots.txt means no rules, as product 1 and RFC 9309 (for 4xx) read it.
                self._robots[origin] = Protego.parse(page.text) if usable else None
        return self._robots[origin]

    async def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        rules = await self._rules(origin_of(url))
        return True if rules is None else rules.can_fetch(url, ROBOTS_AGENT)

    async def _gap(self, origin: str) -> float:
        rules = self._robots.get(origin)
        delay = None
        if rules is not None:
            try:
                delay = rules.crawl_delay(ROBOTS_AGENT)
            except Exception:
                delay = None
        return min(MAX_CRAWL_DELAY, max(MIN_GAP, float(delay or 0)))

    async def _wait_turn(self, origin: str, gap: float) -> None:
        lock = self._host_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            wait = self._next_slot.get(origin, 0.0) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_slot[origin] = time.monotonic() + gap

    async def get(self, url: str, *, max_bytes: int = 8_000_000, accept: str = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                  check_robots: bool = True, truncate: bool | None = None) -> Page:
        """`truncate`: past `max_bytes`, keep what was read (web pages) instead of failing (feeds). Pages by default."""
        truncate = (accept.startswith("text/html")) if truncate is None else truncate
        if check_robots and not await self.allowed(url):
            return Page(url, error="robots")
        origin = origin_of(url)
        if check_robots and self.respect_robots:
            await self._rules(origin)          # known before the gap is read, so a Crawl-delay counts from the start
        for attempt in range(2):
            await self._wait_turn(origin, await self._gap(origin))
            page = await self._fetch(url, max_bytes, accept, truncate)
            if page.status == 429 and attempt == 0:
                await asyncio.sleep(5)            # one polite retry after a "slow down"
                continue
            break
        if check_robots and page.url and origin_of(page.url) != origin and not await self.allowed(page.url):
            return Page(page.url, page.status, error="robots")     # redirected somewhere that asks us to stay out
        return page

    async def _fetch(self, url: str, max_bytes: int, accept: str, truncate: bool = False) -> Page:
        try:
            async with self.client.stream("GET", url, headers={"Accept": accept}) as response:
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > max_bytes:
                        if not truncate:
                            return Page(str(response.url), response.status_code, error="too large")
                        break
                text = _decode(b"".join(chunks), response.charset_encoding)
                return Page(str(response.url), response.status_code, text,
                            blocked=looks_blocked(response.status_code, text))
        except httpx.TimeoutException:
            return Page(url, error="timeout")
        except httpx.TooManyRedirects:
            return Page(url, error="too many redirects")
        except httpx.HTTPError as exc:
            return Page(url, error="certificate problem" if "certificate" in str(exc).lower() else "no connection")
        except Exception as exc:          # a broken server must never stop the whole run
            return Page(url, error=type(exc).__name__)
