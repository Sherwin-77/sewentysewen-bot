from __future__ import annotations

import asyncio
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING, Sequence
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup

if TYPE_CHECKING:
    from utils.user_agent import UserAgentManager

LOFTIA_CODEX_BASE_URL = "https://loftiacodex.com"
ASTRO_SCRIPT_SELECTOR = 'script[src^="/_astro/"]'
ES_IMPORT_RE = re.compile(r'from\s*["\'](\./[^"\']+\.js)["\']')
DEFAULT_REQUEST_TIMEOUT = 15.0


@dataclass(frozen=True, slots=True)
class TagScanTarget:
    """Target page URL and keyword to locate inside Astro module scripts."""

    label: str
    page_url: str
    keyword: str


@dataclass(frozen=True, slots=True)
class TagScanResult:
    """Matching script URLs found for a given :class:`TagScanTarget`."""

    target: TagScanTarget
    matches: tuple[str, ...]


DEFAULT_TAG_TARGETS: tuple[TagScanTarget, ...] = (
    TagScanTarget(
        label="Hunt",
        page_url=f"{LOFTIA_CODEX_BASE_URL}/",
        keyword="data-hunt-where",
    ),
    TagScanTarget(
        label="Bins",
        page_url=f"{LOFTIA_CODEX_BASE_URL}/bins",
        keyword="data-bin",
    ),
    TagScanTarget(
        label="Chests",
        page_url=f"{LOFTIA_CODEX_BASE_URL}/chests",
        keyword="SpawnGroups.KeysAndChests.DistrictDaily",
    ),
)


async def _fetch_text(
    session: aiohttp.ClientSession,
    url: str,
    *,
    ua_manager: UserAgentManager | None = None,
    timeout: aiohttp.ClientTimeout | None = None,
) -> str:
    request_cm = (
        ua_manager.get(session, url, timeout=timeout)
        if ua_manager is not None
        else session.get(url, timeout=timeout)
    )
    async with request_cm as response:
        response.raise_for_status()
        return await response.text()


async def find_scripts_containing(
    session: aiohttp.ClientSession,
    page_url: str,
    keyword: str,
    *,
    ua_manager: UserAgentManager | None = None,
    timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT,
) -> list[str]:
    """Crawl Astro module scripts referenced by ``page_url`` and return URLs containing ``keyword``."""
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    html = await _fetch_text(session, page_url, ua_manager=ua_manager, timeout=timeout)
    soup = BeautifulSoup(html, "html.parser")

    visited: set[str] = set()
    matches: list[str] = []

    async def check_js(js_url: str) -> None:
        if js_url in visited:
            return
        visited.add(js_url)

        code = await _fetch_text(session, js_url, ua_manager=ua_manager, timeout=timeout)
        if keyword in code:
            matches.append(js_url)

        # Follow static ES module imports
        for imp in ES_IMPORT_RE.findall(code):
            await check_js(urljoin(js_url, imp))

    for tag in soup.select(ASTRO_SCRIPT_SELECTOR):
        src = tag.get("src")
        if isinstance(src, str) and src:
            await check_js(urljoin(page_url, src))

    return matches


async def scan_tag_targets(
    targets: Sequence[TagScanTarget] = DEFAULT_TAG_TARGETS,
    *,
    session: aiohttp.ClientSession | None = None,
    ua_manager: UserAgentManager | None = None,
    timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT,
) -> list[TagScanResult]:
    """Concurrently scan one or more :class:`TagScanTarget` definitions."""
    owns_session = session is None or session.closed
    active_session = (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout_seconds))
        if owns_session
        else session
    )
    assert active_session is not None

    try:
        matched_lists = await asyncio.gather(
            *(
                find_scripts_containing(
                    active_session,
                    target.page_url,
                    target.keyword,
                    ua_manager=ua_manager,
                    timeout_seconds=timeout_seconds,
                )
                for target in targets
            )
        )
    finally:
        if owns_session:
            await active_session.close()

    return [
        TagScanResult(target=target, matches=tuple(matches))
        for target, matches in zip(targets, matched_lists, strict=True)
    ]


async def main() -> None:
    results = await scan_tag_targets()
    for result in results:
        print(f"{result.target.label}:", list(result.matches))


if __name__ == "__main__":
    asyncio.run(main())
