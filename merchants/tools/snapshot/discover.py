"""API discovery with Playwright (Edge): open pages like a visitor, scroll, and log every JSON XHR/fetch the
page makes, with a short sample of each response. Output: data/snapshots/<shop>-endpoints.json."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

PAGES = {
    "zoommer": ["https://zoommer.ge/", "https://zoommer.ge/samzareulo-c495"],
    "dressup": ["https://dressup.ge/en/", "https://dressup.ge/en/8-mens-clothing"],
    "extra": ["https://extra.ge/", "https://extra.ge/catalog/eleqtro-chaidani/1766"],
}
NOISE = ("google", "doubleclick", "clarity", "pinterest", "reddit", "klaviyo", "nr-data", "facebook", "tiktok",
         "widgera", "creativecdn", "cdn-cgi", "sst.")


async def _discover(shop: str, out_dir: Path) -> Path:
    from playwright.async_api import async_playwright  # dev-only dependency: uv run --with playwright

    found: dict[str, dict] = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="msedge")
        page = await (await browser.new_context(locale="ka-GE")).new_page()

        async def on_response(r):
            if any(n in r.url for n in NOISE) or r.request.resource_type not in ("xhr", "fetch"):
                return
            if "json" not in r.headers.get("content-type", ""):
                return
            try:
                body = await r.text()
            except Exception:
                body = ""
            found.setdefault(r.url.split("?")[0], {"method": r.request.method, "example": r.url, "status": r.status,
                                                    "sample": body[:600]})
        page.on("response", on_response)
        for url in PAGES[shop]:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            for _ in range(4):
                await page.mouse.wheel(0, 2500)
                await page.wait_for_timeout(1000)
            title = await page.title()
            if "Cloudflare" in title or "Just a moment" in title:
                raise RuntimeError(f"{shop}: bot protection page ({title}); stopping, not bypassing")
        await browser.close()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{shop}-endpoints.json"
    path.write_text(json.dumps(found, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def discover(shop: str, out_dir: Path) -> Path:
    return asyncio.run(_discover(shop, out_dir))
