from __future__ import annotations

import argparse
import asyncio
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import random
from typing import Any, AsyncGenerator, AsyncIterator, Iterable, Literal, Mapping, Sequence

import aiohttp
from yarl import URL

from utils.logger import get_logger

# region Constants & Parsing Helpers

USER_AGENTS_API_URL = "https://useragents.me/api"

COMMON_CATEGORIES: tuple[str, ...] = ("desktop", "mobile", "tablet", "bot")
DEFAULT_COMMON_CATEGORIES: tuple[str, ...] = ("desktop", "mobile", "tablet")
LATEST_PLATFORMS: tuple[str, ...] = (
    "windows_desktop",
    "mac_desktop",
    "linux_desktop",
    "iphone",
    "ipad",
    "android_mobile",
    "android_tablet",
)

DEFAULT_CACHE_PATH = Path(__file__).resolve().parent.parent / ".cache" / "useragents.json"
DEFAULT_CACHE_TTL = timedelta(days=1)
DEFAULT_REQUEST_TIMEOUT = 15.0

FALLBACK_USER_AGENTS: tuple[str, ...] = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
)

SectionName = Literal["common", "latest", "all"]

logger = get_logger("utils.user_agent")


def _parse_iso_date(value: Any) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_entry(item: Any) -> UserAgentEntry | None:
    if not isinstance(item, Mapping):
        return None
    ua = item.get("useragent")
    if not isinstance(ua, str) or not ua.strip():
        return None

    raw_freq = item.get("frequency")
    frequency = float(raw_freq) if isinstance(raw_freq, (int, float)) and raw_freq > 0 else None
    os_name = item.get("os") if isinstance(item.get("os"), str) else None
    browser = item.get("browser") if isinstance(item.get("browser"), str) else None
    return UserAgentEntry(
        useragent=ua.strip(),
        frequency=frequency,
        os=os_name,
        browser=browser,
    )


def _parse_entries(raw_section: Mapping[str, Any] | None, keys: Iterable[str]) -> dict[str, tuple[UserAgentEntry, ...]]:
    """Extract normalized ``UserAgentEntry`` tuples from a ``common`` or ``latest`` mapping."""
    if not isinstance(raw_section, Mapping):
        return {}

    parsed: dict[str, tuple[UserAgentEntry, ...]] = {}
    for key in keys:
        bucket = raw_section.get(key)
        if not isinstance(bucket, Mapping):
            continue
        raw_items = bucket.get("data")
        if not isinstance(raw_items, list):
            continue

        entries = [entry for item in raw_items if (entry := _parse_entry(item)) is not None]
        if entries:
            parsed[key] = tuple(entries)
    return parsed


# endregion


# region Data Models


@dataclass(frozen=True, slots=True)
class UserAgentEntry:
    """Single user-agent record from the useragents.me API."""

    useragent: str
    frequency: float | None = None
    os: str | None = None
    browser: str | None = None


@dataclass(frozen=True, slots=True)
class UserAgentDataset:
    """Parsed weekly user-agent dataset from ``https://useragents.me/api``."""

    period_start: date | None
    period_end: date | None
    common: dict[str, tuple[UserAgentEntry, ...]]
    latest: dict[str, tuple[UserAgentEntry, ...]]
    fetched_at: datetime

    @classmethod
    def from_api_payload(
        cls,
        payload: Mapping[str, Any],
        *,
        fetched_at: datetime | None = None,
    ) -> UserAgentDataset:
        """Build a dataset from either the raw API payload or a cached wrapper."""
        response = payload.get("response") if isinstance(payload.get("response"), Mapping) else payload
        if not isinstance(response, Mapping):
            raise ValueError("Invalid useragents.me API payload: expected 'response' mapping.")

        period = response.get("period")
        period_start = _parse_iso_date(period.get("start")) if isinstance(period, Mapping) else None
        period_end = _parse_iso_date(period.get("end")) if isinstance(period, Mapping) else None

        common_raw = response.get("common")
        latest_raw = response.get("latest")

        common_keys = tuple(dict.fromkeys((*COMMON_CATEGORIES, *(common_raw.keys() if isinstance(common_raw, Mapping) else ()))))
        latest_keys = tuple(dict.fromkeys((*LATEST_PLATFORMS, *(latest_raw.keys() if isinstance(latest_raw, Mapping) else ()))))

        common = _parse_entries(common_raw if isinstance(common_raw, Mapping) else None, common_keys)
        latest = _parse_entries(latest_raw if isinstance(latest_raw, Mapping) else None, latest_keys)

        resolved_fetched_at = (
            fetched_at
            or _parse_iso_datetime(payload.get("fetched_at"))
            or datetime.now(timezone.utc)
        )

        if not common and not latest:
            raise ValueError("useragents.me API payload contained no user-agent entries.")

        return cls(
            period_start=period_start,
            period_end=period_end,
            common=common,
            latest=latest,
            fetched_at=resolved_fetched_at,
        )

    def is_stale(
        self,
        *,
        now: datetime | None = None,
        cache_ttl: timedelta | None = DEFAULT_CACHE_TTL,
    ) -> bool:
        """Return ``True`` when the weekly period has ended or ``cache_ttl`` has elapsed."""
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)

        if self.period_end is not None and current.date() > self.period_end:
            return True

        if cache_ttl is not None and (current - self.fetched_at) >= cache_ttl:
            return True

        return False

    def collect_entries(
        self,
        *,
        section: SectionName = "common",
        categories: Iterable[str] | None = None,
        platforms: Iterable[str] | None = None,
        include_bots: bool = False,
    ) -> list[UserAgentEntry]:
        """Collect candidate entries filtered by section, common category, and latest platform."""
        entries: list[UserAgentEntry] = []

        if section in ("common", "all"):
            if categories is not None:
                selected_categories = tuple(categories)
            elif include_bots:
                selected_categories = tuple(self.common.keys())
            else:
                selected_categories = tuple(
                    key for key in self.common if key != "bot" and (key in DEFAULT_COMMON_CATEGORIES or key not in COMMON_CATEGORIES)
                )

            for category in selected_categories:
                entries.extend(self.common.get(category, ()))

        if section in ("latest", "all"):
            selected_platforms = tuple(platforms) if platforms is not None else tuple(self.latest.keys())
            for platform in selected_platforms:
                entries.extend(self.latest.get(platform, ()))

        return entries


# endregion


# region UserAgentManager


class UserAgentManager:
    """Caches weekly user-agent data from useragents.me and randomizes it for ``aiohttp`` requests."""

    def __init__(
        self,
        *,
        api_url: str = USER_AGENTS_API_URL,
        cache_path: str | Path | None = DEFAULT_CACHE_PATH,
        cache_ttl: timedelta | float | None = DEFAULT_CACHE_TTL,
        default_section: SectionName = "common",
        default_categories: Sequence[str] | None = None,
        default_platforms: Sequence[str] | None = None,
        include_bots: bool = False,
        weighted: bool = True,
        timeout: float = DEFAULT_REQUEST_TIMEOUT,
        fallback_user_agents: Sequence[str] = FALLBACK_USER_AGENTS,
    ) -> None:
        self.api_url: str = api_url
        self.cache_path: Path | None = Path(cache_path) if cache_path is not None else None
        if isinstance(cache_ttl, (int, float)):
            self.cache_ttl: timedelta | None = timedelta(seconds=float(cache_ttl))
        else:
            self.cache_ttl = cache_ttl

        self.default_section: SectionName = default_section
        self.default_categories: tuple[str, ...] | None = (
            tuple(default_categories) if default_categories is not None else None
        )
        self.default_platforms: tuple[str, ...] | None = (
            tuple(default_platforms) if default_platforms is not None else None
        )
        self.include_bots: bool = include_bots
        self.weighted: bool = weighted
        self.timeout: float = timeout
        self.fallback_user_agents: tuple[str, ...] = tuple(fallback_user_agents) or FALLBACK_USER_AGENTS

        self._dataset: UserAgentDataset | None = None
        self._lock: asyncio.Lock = asyncio.Lock()

    @property
    def dataset(self) -> UserAgentDataset | None:
        """Currently loaded in-memory dataset, if any."""
        return self._dataset

    def _load_from_disk(self) -> UserAgentDataset | None:
        if self.cache_path is None or not self.cache_path.is_file():
            return None

        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                return None
            return UserAgentDataset.from_api_payload(raw)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Failed to read user-agent cache %s: %s", self.cache_path, exc)
            return None

    def _save_to_disk(self, payload: Mapping[str, Any], fetched_at: datetime) -> None:
        if self.cache_path is None:
            return

        response_data = payload.get("response") if isinstance(payload.get("response"), Mapping) else payload
        serialized = {
            "fetched_at": fetched_at.astimezone(timezone.utc).isoformat(),
            "response": response_data,
        }
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(serialized, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("Failed to write user-agent cache %s: %s", self.cache_path, exc)

    async def _fetch_api(self, session: aiohttp.ClientSession | None = None) -> UserAgentDataset:
        headers = {
            "Accept": "application/json",
            "User-Agent": self.fallback_user_agents[0],
        }
        client_timeout = aiohttp.ClientTimeout(total=self.timeout)

        owns_session = session is None
        active_session = session or aiohttp.ClientSession(timeout=client_timeout)
        try:
            async with active_session.get(
                self.api_url,
                headers=headers,
                timeout=client_timeout,
            ) as resp:
                resp.raise_for_status()
                payload = await resp.json(content_type=None)
        finally:
            if owns_session:
                await active_session.close()

        if not isinstance(payload, Mapping):
            raise ValueError("Expected JSON object from useragents.me API.")

        fetched_at = datetime.now(timezone.utc)
        dataset = UserAgentDataset.from_api_payload(payload, fetched_at=fetched_at)
        self._save_to_disk(payload, fetched_at)
        logger.debug(
            "Fetched user agents from %s (period %s..%s)",
            self.api_url,
            dataset.period_start,
            dataset.period_end,
        )
        return dataset

    async def ensure_loaded(
        self,
        *,
        session: aiohttp.ClientSession | None = None,
        force_refresh: bool = False,
    ) -> UserAgentDataset | None:
        """Return a cached dataset, fetching from the API if missing, stale, or forced."""
        if not force_refresh and self._dataset is not None and not self._dataset.is_stale(cache_ttl=self.cache_ttl):
            return self._dataset

        async with self._lock:
            if not force_refresh and self._dataset is not None and not self._dataset.is_stale(cache_ttl=self.cache_ttl):
                return self._dataset

            if not force_refresh and self._dataset is None:
                disk_dataset = self._load_from_disk()
                if disk_dataset is not None:
                    self._dataset = disk_dataset
                    if not disk_dataset.is_stale(cache_ttl=self.cache_ttl):
                        return self._dataset

            try:
                self._dataset = await self._fetch_api(session=session)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                logger.warning("Failed to refresh user agents from %s: %s", self.api_url, exc)
                if self._dataset is None:
                    self._dataset = self._load_from_disk()

            return self._dataset

    def pick_from_dataset(
        self,
        dataset: UserAgentDataset | None,
        *,
        section: SectionName | None = None,
        categories: Iterable[str] | None = None,
        platforms: Iterable[str] | None = None,
        include_bots: bool | None = None,
        weighted: bool | None = None,
    ) -> str:
        """Synchronously pick a randomized user-agent string from ``dataset`` or fallbacks."""
        if dataset is None:
            return random.choice(self.fallback_user_agents)

        entries = dataset.collect_entries(
            section=section or self.default_section,
            categories=categories if categories is not None else self.default_categories,
            platforms=platforms if platforms is not None else self.default_platforms,
            include_bots=self.include_bots if include_bots is None else include_bots,
        )
        if not entries:
            return random.choice(self.fallback_user_agents)

        use_weights = self.weighted if weighted is None else weighted
        if use_weights:
            weights = [entry.frequency or 0.0 for entry in entries]
            if any(weight > 0 for weight in weights):
                positive_weights = [weight if weight > 0 else 1.0 for weight in weights]
                return random.choices(entries, weights=positive_weights, k=1)[0].useragent

        return random.choice(entries).useragent

    async def get_user_agent(
        self,
        *,
        session: aiohttp.ClientSession | None = None,
        section: SectionName | None = None,
        categories: Iterable[str] | None = None,
        platforms: Iterable[str] | None = None,
        include_bots: bool | None = None,
        weighted: bool | None = None,
        force_refresh: bool = False,
    ) -> str:
        """Ensure the cache is loaded and return a randomized user-agent string."""
        dataset = await self.ensure_loaded(session=session, force_refresh=force_refresh)
        return self.pick_from_dataset(
            dataset,
            section=section,
            categories=categories,
            platforms=platforms,
            include_bots=include_bots,
            weighted=weighted,
        )

    async def build_headers(
        self,
        headers: Mapping[str, str] | None = None,
        *,
        session: aiohttp.ClientSession | None = None,
        override: bool = False,
        section: SectionName | None = None,
        categories: Iterable[str] | None = None,
        platforms: Iterable[str] | None = None,
        include_bots: bool | None = None,
        weighted: bool | None = None,
    ) -> dict[str, str]:
        """Return a headers dict populated with a randomized ``User-Agent``."""
        merged = dict(headers) if headers is not None else {}
        has_ua = any(key.lower() == "user-agent" for key in merged)
        if override or not has_ua:
            merged["User-Agent"] = await self.get_user_agent(
                session=session,
                section=section,
                categories=categories,
                platforms=platforms,
                include_bots=include_bots,
                weighted=weighted,
            )
        return merged

    @asynccontextmanager
    async def request(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: str | URL,
        *,
        section: SectionName | None = None,
        categories: Iterable[str] | None = None,
        platforms: Iterable[str] | None = None,
        include_bots: bool | None = None,
        weighted: bool | None = None,
        override_user_agent: bool = False,
        **kwargs: Any,
    ) -> AsyncGenerator[aiohttp.ClientResponse, None]:
        """Execute ``session.request`` with a randomized ``User-Agent`` header."""
        headers = await self.build_headers(
            kwargs.pop("headers", None),
            session=session,
            override=override_user_agent,
            section=section,
            categories=categories,
            platforms=platforms,
            include_bots=include_bots,
            weighted=weighted,
        )
        async with session.request(method, url, headers=headers, **kwargs) as response:
            yield response

    def get(
        self,
        session: aiohttp.ClientSession,
        url: str | URL,
        **kwargs: Any,
    ) -> AbstractAsyncContextManager[aiohttp.ClientResponse]:
        """Convenience wrapper around :meth:`request` for HTTP GET requests."""
        return self.request(session, "GET", url, **kwargs)

    def create_trace_config(
        self,
        *,
        section: SectionName | None = None,
        categories: Iterable[str] | None = None,
        platforms: Iterable[str] | None = None,
        include_bots: bool | None = None,
        weighted: bool | None = None,
        override: bool = True,
    ) -> aiohttp.TraceConfig:
        """Create an ``aiohttp.TraceConfig`` that randomizes ``User-Agent`` on every request."""
        trace_config = aiohttp.TraceConfig()

        async def _on_request_start(
            session: aiohttp.ClientSession,
            _context: Any,
            params: aiohttp.TraceRequestStartParams,
        ) -> None:
            if str(params.url) == self.api_url:
                return
            if not override and "User-Agent" in params.headers:
                return
            params.headers["User-Agent"] = await self.get_user_agent(
                session=session,
                section=section,
                categories=categories,
                platforms=platforms,
                include_bots=include_bots,
                weighted=weighted,
            )

        trace_config.on_request_start.append(_on_request_start)
        return trace_config

    def create_session(
        self,
        *,
        section: SectionName | None = None,
        categories: Iterable[str] | None = None,
        platforms: Iterable[str] | None = None,
        include_bots: bool | None = None,
        weighted: bool | None = None,
        override: bool = True,
        trace_configs: Sequence[aiohttp.TraceConfig] = (),
        **session_kwargs: Any,
    ) -> aiohttp.ClientSession:
        """Create an ``aiohttp.ClientSession`` preconfigured to randomize ``User-Agent`` per request."""
        ua_trace = self.create_trace_config(
            section=section,
            categories=categories,
            platforms=platforms,
            include_bots=include_bots,
            weighted=weighted,
            override=override,
        )
        return aiohttp.ClientSession(
            trace_configs=[*trace_configs, ua_trace],
            **session_kwargs,
        )


# endregion


# region Module Helpers & CLI


_default_manager = UserAgentManager()


async def get_random_user_agent(
    *,
    session: aiohttp.ClientSession | None = None,
    section: SectionName = "common",
    categories: Iterable[str] | None = None,
    platforms: Iterable[str] | None = None,
    include_bots: bool = False,
    weighted: bool = True,
    force_refresh: bool = False,
) -> str:
    """Fetch/load cached user agents and return one randomized string."""
    return await _default_manager.get_user_agent(
        session=session,
        section=section,
        categories=categories,
        platforms=platforms,
        include_bots=include_bots,
        weighted=weighted,
        force_refresh=force_refresh,
    )


async def _main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Fetch/cache user agents from useragents.me and run an optional aiohttp test request.",
    )
    parser.add_argument(
        "--section",
        choices=("common", "latest", "all"),
        default="common",
        help="Dataset section to randomize from.",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Force refreshing the cached user-agent dataset from the API.",
    )
    parser.add_argument(
        "--url",
        default=None,
        help="Optional URL to request with aiohttp using a randomized User-Agent.",
    )
    args = parser.parse_args(argv)

    manager = UserAgentManager(default_section=args.section)
    async with manager.create_session() as session:
        dataset = await manager.ensure_loaded(session=session, force_refresh=args.refresh)
        ua = await manager.get_user_agent(session=session)
        if dataset is not None:
            print(f"Period: {dataset.period_start} .. {dataset.period_end}")
            print(
                f"Common groups: {list(dataset.common.keys())} | "
                f"Latest platforms: {list(dataset.latest.keys())}"
            )
        print(f"Selected User-Agent: {ua}")

        if args.url:
            async with manager.get(session, args.url) as response:
                print(f"GET {args.url} -> HTTP {response.status}")


if __name__ == "__main__":
    asyncio.run(_main())


# endregion
