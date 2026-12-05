"""Polite, cached HTTP client for one-time catalog snapshots.

- obeys robots.txt (per host), about 1 request per second per host with jitter
- retries 429/5xx with backoff
- stops a shop on bot protection (Cloudflare challenge / block). It never tries to get around it.
- caches every response on disk (data/snapshots/raw/<shop>/), so re-runs and parser fixes cost the shop nothing
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

USER_AGENT = "Mozilla/5.0 (compatible; MandatiHackathonSnapshot/0.1; one-time read-only catalog snapshot)"
CHALLENGE_MARKERS = ("Just a moment...", "Attention Required! | Cloudflare", "cf-chl-", "challenge-platform/h/")


class Blocked(Exception):
    """The site answered with bot protection. Stop collecting from it."""


class Disallowed(Exception):
    """robots.txt disallows this URL."""


class PoliteClient:
    def __init__(self, shop: str, cache_dir: Path, *, interval: float = 1.0, offline: bool = False):
        self.shop = shop
        self.cache = cache_dir / shop
        self.cache.mkdir(parents=True, exist_ok=True)
        self.interval = interval
        self.offline = offline  # only use the cache
        self.http = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True)
        self._robots: dict[str, RobotFileParser] = {}
        self._last: dict[str, float] = {}
        self.stats = {"network": 0, "cache": 0}

    # ---------------- robots / pacing ----------------
    def _robot(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self._robots:
            rp = RobotFileParser()
            try:
                self._pace(host)
                r = self.http.get(f"{host}/robots.txt")
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except httpx.HTTPError:
                rp.parse([])
            self._robots[host] = rp
        return self._robots[host]

    def _pace(self, host: str) -> None:
        wait = self._last.get(host, 0) + self.interval + random.uniform(0, 0.4) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.monotonic()

    # ---------------- fetch ----------------
    def get(self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
            validate: Any = None) -> str:
        """GET with cache. `validate(body)` must not raise for the body to be cached and returned."""
        full = f"{url}?{urlencode(params)}" if params else url
        key = hashlib.sha1((full + json.dumps(headers or {}, sort_keys=True)).encode()).hexdigest()
        path = self.cache / f"{key}.txt"
        if path.exists():
            self.stats["cache"] += 1
            return path.read_text(encoding="utf-8")
        if self.offline:
            raise FileNotFoundError(f"not cached (offline): {full}")
        if not self._robot(full).can_fetch(USER_AGENT, full):
            raise Disallowed(full)
        host = "{0.scheme}://{0.netloc}".format(urlsplit(full))
        for attempt in range(4):
            self._pace(host)
            try:
                r = self.http.get(full, headers=headers or {})
            except httpx.HTTPError:
                time.sleep(2 ** attempt)
                continue
            self.stats["network"] += 1
            body = r.text
            if r.headers.get("cf-mitigated") == "challenge" or (
                    r.status_code in (403, 429, 503) and any(m in body for m in CHALLENGE_MARKERS)):
                raise Blocked(f"{self.shop}: bot protection at {full} (HTTP {r.status_code}); stopping, not bypassing")
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise httpx.HTTPStatusError(f"HTTP {r.status_code} for {full}", request=r.request, response=r)
            if validate:
                validate(body)  # raises -> not cached
            path.write_text(body, encoding="utf-8")
            return body
        raise RuntimeError(f"giving up after retries: {full}")

    def get_json(self, url: str, **kw: Any) -> Any:
        return json.loads(self.get(url, validate=json.loads, **kw))

    def final_url(self, url: str) -> str:
        """Where a URL redirects to (cached)."""
        key = hashlib.sha1(("final:" + url).encode()).hexdigest()
        path = self.cache / f"{key}.url"
        if path.exists():
            return path.read_text(encoding="utf-8")
        if self.offline:
            raise FileNotFoundError(f"not cached (offline): {url}")
        if not self._robot(url).can_fetch(USER_AGENT, url):
            raise Disallowed(url)
        self._pace("{0.scheme}://{0.netloc}".format(urlsplit(url)))
        r = self.http.get(url)  # some servers only redirect GET, not HEAD
        if r.headers.get("cf-mitigated") == "challenge":
            raise Blocked(f"{self.shop}: bot protection at {url}; stopping, not bypassing")
        self.stats["network"] += 1
        final = str(r.url).split("?")[0]
        path.write_text(final, encoding="utf-8")
        return final
