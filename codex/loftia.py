"""
Implementation of Codex loftia
Quick Rule of Thumb After a Game Patch
- If Treasure Hunt mismatches → inspect the new <script type="module" src="/_astro/..."> right below <section class="today-band"> on the homepage.
- If Contribution Bins mismatches → inspect the script imported by the /bins module script.
- If Daily Chests mismatches → inspect the data module imported by the /chests module script.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import math
from pathlib import Path
import struct
import time
from typing import Any, Callable, Literal, Mapping, Sequence, TypedDict

import aiohttp
from bs4 import BeautifulSoup, Tag
from discord.utils import MISSING

from utils.logger import get_logger
from utils.user_agent import UserAgentManager


# region Shared Constants & Helpers

LOFTIA_CODEX_URL = "https://loftiacodex.com"

MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS

LoftTopic = Literal["all", "hunt", "bins", "chests"]


def _resolve_now_ms(now_ms: int | None) -> int:
    """Return the given epoch millisecond timestamp or current wall-clock time."""
    return int(time.time() * 1000) if now_ms is None else now_ms


def _utc_from_ms(epoch_ms: int) -> datetime:
    """Convert epoch milliseconds to a timezone-aware UTC datetime."""
    return datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc)


# endregion


# region Unreal PRNG

MASK32 = 0xFFFFFFFF
UE_EPOCH_OFFSET_MS = 62_135_596_800_000  # ms from 0001-01-01 to 1970-01-01


def _build_crc_table() -> tuple[int, ...]:
    table: list[int] = []
    for i in range(256):
        r = i
        for _ in range(8):
            r = (0xEDB88320 ^ (r >> 1)) if (r & 1) else (r >> 1)
        table.append(r & MASK32)
    return tuple(table)


CRC_TABLE = _build_crc_table()


def _str_crc32(text: str) -> int:
    """Unreal FCrc::StrCrc32 over UTF-32 code points."""
    crc = MASK32
    for ch in text:
        cp = ord(ch)
        for _ in range(4):
            crc = (crc >> 8) ^ CRC_TABLE[(crc ^ cp) & 0xFF]
            cp >>= 8
    return (crc ^ MASK32) & MASK32


def _hash_mix(t: int, e: int) -> int:
    """Unreal-compatible 32-bit hash mix."""
    t &= MASK32
    e &= MASK32
    r = 2654435769  # 0x9E3779B9

    for shift1, shift2, shift3 in ((13, 8, 13), (12, 16, 5), (3, 10, 15)):
        t = (t - e) & MASK32 if shift1 == 13 else (t - e - r) & MASK32
        t = (t ^ (e >> shift1)) & MASK32
        r = (r - t - e) & MASK32
        r = (r ^ (t << shift2)) & MASK32
        e = (e - r - t) & MASK32
        e = (e ^ (r >> shift3)) & MASK32
    return e


def _fround(value: float) -> float:
    """Round a float to IEEE 754 float32, matching JS Math.fround."""
    return struct.unpack(">f", struct.pack(">f", value))[0]


def _random_fraction(seed: int) -> float:
    """FRandomStream::GetFraction()."""
    e = ((seed & MASK32) * 196314165 + 907633515) & MASK32
    bits = (e >> 9) | 0x3F800000  # 1065353216 == 1.0f
    return struct.unpack(">f", struct.pack(">I", bits))[0] - 1.0


# endregion


# region Treasure Hunt

TREASURE_HUNT_OFFSET_MINUTES = 30
TREASURE_HUNT_DURATION_MS = 5 * MINUTE_MS


class ZoneEntry(TypedDict):
    zone: str
    district: str
    slug: str
    href: str


class HuntWindow(TypedDict):
    start_ms: int
    end_ms: int
    live: bool


class TreasureHuntInfo(TypedDict):
    where: str
    live: bool
    start_at: datetime
    end_at: datetime
    next_start_at: datetime
    next_where: str
    map_url: str


TREASURE_HUNT_ZONES: list[ZoneEntry] = [
    {
        "zone": "Historical Quarter",
        "district": "Gridfall",
        "slug": "gridfall",
        "href": "/map/gridfall?p=-7376,9874",
    },
    {
        "zone": "The Grove",
        "district": "Hanging Gardens",
        "slug": "hanging-gardens",
        "href": "/map/hanging-gardens?p=-3909,-27496",
    },
    {
        "zone": "The Hills",
        "district": "Loftia City",
        "slug": "loftia-city",
        "href": "/map/loftia-city?p=5658,-10525",
    },
]


def _get_hunt_window(now_ms: int, offset_minutes: int) -> HuntWindow:
    """Calculate the active or upcoming hourly event window in epoch milliseconds."""
    offset_ms = offset_minutes * MINUTE_MS
    start = math.floor((now_ms - offset_ms) / HOUR_MS) * HOUR_MS + offset_ms
    if now_ms >= start + TREASURE_HUNT_DURATION_MS:
        start += HOUR_MS
    return {
        "start_ms": start,
        "end_ms": start + TREASURE_HUNT_DURATION_MS,
        "live": now_ms >= start,
    }


def _resolve_treasure_hunt(now_ms: int) -> TreasureHuntInfo:
    """Compute schedule and location details for the current or next treasure hunt."""
    window = _get_hunt_window(now_ms, TREASURE_HUNT_OFFSET_MINUTES)
    start_at = _utc_from_ms(window["start_ms"])
    end_at = _utc_from_ms(window["end_ms"])
    next_start_at = _utc_from_ms(window["start_ms"] + HOUR_MS)

    zone = TREASURE_HUNT_ZONES[start_at.hour % len(TREASURE_HUNT_ZONES)]
    next_zone = TREASURE_HUNT_ZONES[next_start_at.hour % len(TREASURE_HUNT_ZONES)]

    return {
        "where": f"{zone['zone']}, {zone['district']}",
        "live": window["live"],
        "start_at": start_at,
        "end_at": end_at,
        "next_start_at": next_start_at,
        "next_where": f"{next_zone['zone']}, {next_zone['district']}",
        "map_url": f"{LOFTIA_CODEX_URL}{zone['href']}",
    }


# endregion


# region Daily Chests

CHESTS_URL = f"{LOFTIA_CODEX_URL}/chests"
CHEST_SPAWN_GROUP = "SpawnGroups.KeysAndChests.DistrictDaily"


class DailyChestInfo(TypedDict):
    district: str
    district_slug: str
    place: str
    chest_name: str
    chest_slug: str
    golden: bool
    event: bool
    key_name: str
    key_qty: int
    coords: tuple[int, int]
    map_url: str
    spot_url: str
    image_url: str
    refresh_at: datetime


class DailyChestsInfo(TypedDict):
    date: str
    summary: str
    refresh_at: datetime
    chests: list[DailyChestInfo]


@dataclass(frozen=True, slots=True)
class ChestPoint:
    x: int
    y: int
    place: str


@dataclass(frozen=True, slots=True)
class ChestKind:
    tag: str
    golden: bool
    event: bool
    name: str
    slug: str
    image: str
    key_name: str
    key_qty: int


@dataclass(frozen=True, slots=True)
class DistrictChestDef:
    slug: str
    name: str
    map_name: str
    points: tuple[ChestPoint, ...]
    kinds: tuple[ChestKind, ...]
    candidates: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class _ChestKindSpec:
    tag_suffix: str
    name: str
    slug_prefix: str
    slug_suffix: str
    image_file: str
    golden: bool = False
    key_name: str = "Chest Key"
    key_qty: int = 3


_HOLIDAY_CHEST = ChestKind(
    tag="ItemConfig.ForageSpot.TreasureHunt.Event.Holidays2026",
    golden=False,
    event=True,
    name="Holiday Chest",
    slug="holiday-chest-th-chest-event-holidays",
    image="/models/spots/holiday-chest-th-chest-event-holidays.webp",
    key_name="Chest Key",
    key_qty=3,
)

_STANDARD_CHEST_SPECS: tuple[_ChestKindSpec, ...] = (
    _ChestKindSpec(
        tag_suffix="Chest_Hat",
        name="Treasure Chest - Hats",
        slug_prefix="treasure-chest-hats-th-chest",
        slug_suffix="hats",
        image_file="treasure-chest-hats-th-chest-hg-hats.webp",
    ),
    _ChestKindSpec(
        tag_suffix="Chest_LowerBody",
        name="Treasure Chest - Pants",
        slug_prefix="treasure-chest-pants-th-chest",
        slug_suffix="lower",
        image_file="treasure-chest-pants-th-chest-hg-lower.webp",
    ),
    _ChestKindSpec(
        tag_suffix="Chest_Shoes",
        name="Treasure Chest - Shoes",
        slug_prefix="treasure-chest-shoes-th-chest",
        slug_suffix="shoes",
        image_file="treasure-chest-shoes-th-chest-hg-shoes.webp",
    ),
    _ChestKindSpec(
        tag_suffix="Chest_UpperBody",
        name="Treasure Chest - Shirts",
        slug_prefix="treasure-chest-shirts-th-chest",
        slug_suffix="upper",
        image_file="treasure-chest-shirts-th-chest-hg-upper.webp",
    ),
    _ChestKindSpec(
        tag_suffix="GoldenChest",
        name="Golden Treasure Chest",
        slug_prefix="golden-treasure-chest-th-chest",
        slug_suffix="golden",
        image_file="golden-treasure-chest-th-chest-hg-golden.webp",
        golden=True,
        key_name="Golden Chest Key",
        key_qty=1,
    ),
)

_DEFAULT_CHEST_CANDIDATES: tuple[tuple[int, int], ...] = tuple(
    (point_idx, kind_idx) for point_idx in range(4) for kind_idx in range(6)
)


def _build_district_chest_kinds(tag_code: str, slug_code: str) -> tuple[ChestKind, ...]:
    """Build the ordered chest kind tuple for a district from shared definitions."""
    standard = tuple(
        ChestKind(
            tag=f"ItemConfig.ForageSpot.TreasureHunt.{tag_code}.{spec.tag_suffix}",
            golden=spec.golden,
            event=False,
            name=spec.name,
            slug=f"{spec.slug_prefix}-{slug_code}-{spec.slug_suffix}",
            image=f"/models/spots/{spec.image_file}",
            key_name=spec.key_name,
            key_qty=spec.key_qty,
        )
        for spec in _STANDARD_CHEST_SPECS
    )
    return (_HOLIDAY_CHEST, *standard)


DAILY_CHEST_DISTRICTS: tuple[DistrictChestDef, ...] = (
    DistrictChestDef(
        slug="loftia-city",
        name="Loftia City",
        map_name="Maps.LoftiaCity",
        points=(
            ChestPoint(2715, -11462, "Airtram Station"),
            ChestPoint(-10003, 2948, "Scrap Quarter"),
            ChestPoint(18965, -8589, "The Hills"),
            ChestPoint(11317, 629, "Global Village"),
        ),
        kinds=_build_district_chest_kinds("LC", "lc"),
        candidates=_DEFAULT_CHEST_CANDIDATES,
    ),
    DistrictChestDef(
        slug="hanging-gardens",
        name="Hanging Gardens",
        map_name="Maps.HangingGardens",
        points=(
            ChestPoint(-15879, -8321, "Bamboo Forest"),
            ChestPoint(-3131, -11116, "Central Lake"),
            ChestPoint(8891, 10183, "The Overgrowth"),
            ChestPoint(-22790, 12698, "Secret Lake"),
        ),
        kinds=_build_district_chest_kinds("HG", "hg"),
        candidates=_DEFAULT_CHEST_CANDIDATES,
    ),
    DistrictChestDef(
        slug="gridfall",
        name="The Gridfall",
        map_name="Maps.SalvagingDistrict",
        points=(
            ChestPoint(11072, -796, "Neon Alley"),
            ChestPoint(-19369, -609, "Concrete Jungle"),
            ChestPoint(229, 207, "Patchwork Plaza"),
            ChestPoint(965, 10143, "Historical Quarter"),
        ),
        kinds=_build_district_chest_kinds("SD", "sd"),
        candidates=_DEFAULT_CHEST_CANDIDATES,
    ),
)

_NUMBER_WORDS = ("No", "One", "Two", "Three", "Four", "Five")


def _next_utc_midnight(dt: datetime) -> datetime:
    utc_dt = dt.astimezone(timezone.utc)
    return datetime(utc_dt.year, utc_dt.month, utc_dt.day, tzinfo=timezone.utc) + timedelta(days=1)


def _pick_district_chest(
    district: DistrictChestDef,
    utc_date: str,
    spawn_group: str = CHEST_SPAWN_GROUP,
) -> tuple[int, int] | None:
    """Select today's (point_index, kind_index) for a district using Unreal FRandomStream."""
    count = len(district.candidates)
    if not count:
        return None

    seed_str = f"{utc_date}|{spawn_group}|{district.map_name}|GLOBAL"
    frac = _random_fraction(_str_crc32(seed_str))
    choice_idx = math.trunc(_fround(frac * count))
    return district.candidates[min(choice_idx, count - 1)]


def _chest_count_word(count: int) -> str:
    return _NUMBER_WORDS[count] if count < len(_NUMBER_WORDS) else str(count)


def _format_chests_summary(kinds: Sequence[ChestKind]) -> str:
    """Format the daily chest summary matching Loftia Codex's headline text."""
    if not kinds:
        return ""

    gold_count = sum(1 for kind in kinds if kind.golden)
    holiday_count = sum(1 for kind in kinds if kind.event)
    purple_count = len(kinds) - gold_count - holiday_count

    if holiday_count:
        parts = [
            (count, label)
            for count, label in ((holiday_count, "holiday"), (gold_count, "gold"), (purple_count, "purple"))
            if count
        ]
        formatted = [
            f"{_chest_count_word(count).lower() if idx else _chest_count_word(count)} {label}"
            for idx, (count, label) in enumerate(parts)
        ]
        last_count = parts[-1][0]
        joined = f"{', '.join(formatted[:-1])} and {formatted[-1]}" if len(formatted) > 1 else formatted[0]
        return f"{joined} chest{'' if last_count == 1 else 's'} today"

    if gold_count == 0:
        return f"{_chest_count_word(purple_count)} purple chest{'' if purple_count == 1 else 's'} today"
    if purple_count == 0:
        return f"{_chest_count_word(gold_count).upper()} GOLDEN CHEST{'' if gold_count == 1 else 'S'} TODAY!!!"
    return (
        f"{_chest_count_word(gold_count)} gold and "
        f"{_chest_count_word(purple_count).lower()} purple chest{'' if purple_count == 1 else 's'} today"
    )


def _resolve_daily_chests(now_ms: int) -> DailyChestsInfo:
    """Compute today's chest kind and spawn location for each district (resets 00:00 UTC)."""
    now_utc = _utc_from_ms(now_ms)
    utc_date = now_utc.strftime("%Y-%m-%d")
    refresh_at = _next_utc_midnight(now_utc)

    chests: list[DailyChestInfo] = []
    picked_kinds: list[ChestKind] = []

    for district in DAILY_CHEST_DISTRICTS:
        picked = _pick_district_chest(district, utc_date)
        if picked is None:
            continue
        point_idx, kind_idx = picked
        point = district.points[point_idx]
        kind = district.kinds[kind_idx]
        picked_kinds.append(kind)
        chests.append(
            {
                "district": district.name,
                "district_slug": district.slug,
                "place": point.place,
                "chest_name": kind.name,
                "chest_slug": kind.slug,
                "golden": kind.golden,
                "event": kind.event,
                "key_name": kind.key_name,
                "key_qty": kind.key_qty,
                "coords": (point.x, point.y),
                "map_url": f"{LOFTIA_CODEX_URL}/map/{district.slug}",
                "spot_url": f"{LOFTIA_CODEX_URL}/spots/{kind.slug}",
                "image_url": f"{LOFTIA_CODEX_URL}{kind.image}",
                "refresh_at": refresh_at,
            }
        )

    return {
        "date": utc_date,
        "summary": _format_chests_summary(picked_kinds),
        "refresh_at": refresh_at,
        "chests": chests,
    }


# endregion


# region Contribution Bins

BINS_URL = f"{LOFTIA_CODEX_URL}/bins"
RESET_TZ_HOURS = -3  # daily bin reset at 03:00 UTC

BINS_CACHE_PATH = Path(__file__).resolve().parent.parent / ".cache" / "loftia_bins.json"
BINS_CACHE_TTL = timedelta(days=1)
BINS_REQUEST_TIMEOUT = 15.0


class BinItem(TypedDict):
    name: str
    qty: int
    source: list[str]
    ingredients: list[str]


class ContributionBinInfo(TypedDict):
    name: str
    level: str
    reward_sols: int
    refresh_at: datetime
    items: list[BinItem]


class ContributionSectionInfo(TypedDict):
    effort: str
    bins: list[ContributionBinInfo]


def _parse_utc_iso(value: Any, *, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing '{field_name}' in bins cache.")
    parsed = datetime.fromisoformat(value.strip())
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_cached_item(item: Mapping[str, Any]) -> BinItem:
    return {
        "name": str(item["name"]),
        "qty": int(item.get("qty", 1)),
        "source": [str(s) for s in item.get("source", ())],
        "ingredients": [str(i) for i in item.get("ingredients", ())],
    }


def _parse_int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class CachedBin:
    """Cached static definition for a single contribution bin."""

    bin_id: str
    name: str
    level: str
    reward_sols: int
    refresh_time_hours: int
    possible_bundle_ids: tuple[str, ...]
    bundles: dict[str, list[BinItem]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.bin_id,
            "name": self.name,
            "level": self.level,
            "reward_sols": self.reward_sols,
            "refresh_time_hours": self.refresh_time_hours,
            "possible_bundle_ids": list(self.possible_bundle_ids),
            "bundles": self.bundles,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> CachedBin:
        bundles_raw = raw.get("bundles")
        bundles: dict[str, list[BinItem]] = {}
        if isinstance(bundles_raw, Mapping):
            for bundle_id, items_raw in bundles_raw.items():
                if isinstance(bundle_id, str) and isinstance(items_raw, list):
                    bundles[bundle_id] = [
                        _parse_cached_item(item) for item in items_raw if isinstance(item, Mapping)
                    ]

        return cls(
            bin_id=str(raw["id"]),
            name=str(raw["name"]),
            level=str(raw.get("level", "")),
            reward_sols=int(raw.get("reward_sols", 0)),
            refresh_time_hours=int(raw["refresh_time_hours"]),
            possible_bundle_ids=tuple(str(b) for b in raw.get("possible_bundle_ids", ())),
            bundles=bundles,
        )


@dataclass(frozen=True, slots=True)
class CachedSection:
    """Cached effort section containing contribution bin definitions."""

    effort: str
    bins: tuple[CachedBin, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "effort": self.effort,
            "bins": [bin_def.to_dict() for bin_def in self.bins],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> CachedSection:
        bins_raw = raw.get("bins")
        if not isinstance(bins_raw, list):
            raise ValueError("Invalid cached section: expected 'bins' list.")
        return cls(
            effort=str(raw["effort"]),
            bins=tuple(CachedBin.from_dict(item) for item in bins_raw),
        )


@dataclass(frozen=True, slots=True)
class BinsCache:
    """Cached Loftia Codex contribution bins catalog with validation metadata."""

    fetched_at: datetime
    sections: tuple[CachedSection, ...]
    etag: str | None = None
    last_modified: str | None = None

    def is_stale(self, *, now: datetime | None = None, ttl: timedelta = BINS_CACHE_TTL) -> bool:
        if not self.sections:
            return True
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return (current - self.fetched_at) >= ttl

    def to_dict(self) -> dict[str, Any]:
        return {
            "fetched_at": self.fetched_at.astimezone(timezone.utc).isoformat(),
            "etag": self.etag,
            "last_modified": self.last_modified,
            "sections": [section.to_dict() for section in self.sections],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> BinsCache:
        fetched_at = _parse_utc_iso(raw.get("fetched_at"), field_name="fetched_at")
        sections_raw = raw.get("sections")
        if not isinstance(sections_raw, list):
            raise ValueError("Invalid bins cache: expected 'sections' list.")

        etag = raw.get("etag")
        last_modified = raw.get("last_modified")
        return cls(
            fetched_at=fetched_at,
            sections=tuple(CachedSection.from_dict(item) for item in sections_raw),
            etag=etag if isinstance(etag, str) and etag else None,
            last_modified=last_modified if isinstance(last_modified, str) and last_modified else None,
        )


def _period_index(now_ms: int, refresh_hours: int, tz_hours: int = RESET_TZ_HOURS) -> int:
    """Compute the reset period index for a given refresh cadence."""
    hours = (now_ms + UE_EPOCH_OFFSET_MS) / HOUR_MS + tz_hours
    return math.floor(hours / refresh_hours)


def _pick_bin_bundle(
    bin_def: CachedBin,
    now_ms: int,
    tz_hours: int = RESET_TZ_HOURS,
) -> tuple[str | None, int]:
    """Select the active bundle ID and next reset timestamp (epoch ms) for a bin."""
    refresh_hours = bin_def.refresh_time_hours
    idx = _period_index(now_ms, refresh_hours, tz_hours)
    refresh_at_ms = ((idx + 1) * refresh_hours - tz_hours) * HOUR_MS - UE_EPOCH_OFFSET_MS

    bundle_ids = sorted(bin_def.possible_bundle_ids, key=str.lower)
    if not bundle_ids:
        return None, refresh_at_ms

    frac = _random_fraction(_hash_mix(idx, _str_crc32(bin_def.bin_id)))
    choice_idx = min(int(frac * len(bundle_ids)), len(bundle_ids) - 1)
    return bundle_ids[choice_idx], refresh_at_ms


def _parse_bin_items(ul: Tag) -> list[BinItem]:
    items: list[BinItem] = []
    for row in ul.select("li.row"):
        name_el = row.select_one(".row-name")
        qty_el = row.select_one(".row-qty text")
        ingredients: list[str] = []
        for part in row.select(".row-from .row-part"):
            combined = " ".join(
                text for text in (str(part.get("title") or "").strip(), part.get_text(strip=True)) if text
            )
            if combined:
                ingredients.append(combined)

        items.append(
            {
                "name": name_el.get_text(strip=True) if name_el else "Unknown Item",
                "qty": _parse_int(qty_el.get_text(strip=True), default=1) if qty_el else 1,
                "source": [text for anchor in row.select(".row-from a") if (text := anchor.get_text(strip=True))],
                "ingredients": ingredients,
            }
        )
    return items


def _parse_bin_element(bin_el: Tag) -> CachedBin | None:
    raw_data = bin_el.get("data-bin")
    if not isinstance(raw_data, str):
        return None
    bin_data = json.loads(raw_data)

    bundles: dict[str, list[BinItem]] = {}
    for ul in bin_el.select("ul.bin-list[data-bundle]"):
        bundle_id = ul.get("data-bundle")
        if isinstance(bundle_id, str) and bundle_id:
            bundles[bundle_id] = _parse_bin_items(ul)

    name_el = bin_el.select_one(".bin-name")
    level_el = bin_el.select_one(".bin-lv")
    possible_ids = tuple(
        str(entry["id"])
        for entry in bin_data.get("possible_bundles", ())
        if isinstance(entry, Mapping) and "id" in entry
    )
    return CachedBin(
        bin_id=str(bin_data["id"]),
        name=name_el.get_text(strip=True) if name_el else "Unknown Bin",
        level=level_el.get_text(strip=True) if level_el else "",
        reward_sols=_parse_int(bin_el.get("data-reward"), default=0),
        refresh_time_hours=int(bin_data["refresh_time_hours"]),
        possible_bundle_ids=possible_ids,
        bundles=bundles,
    )


def _parse_bins_html(html: str) -> tuple[CachedSection, ...]:
    """Parse all contribution bin sections, bin metadata, and bundle lists from HTML."""
    soup = BeautifulSoup(html, "html.parser")
    sections: list[CachedSection] = []

    for place in soup.select("section.place"):
        h2_el = place.select_one("h2")
        effort = h2_el.get_text(strip=True) if h2_el else "Contribution Bins"
        bins_out = [
            parsed for bin_el in place.select("article.bin[data-bin]") if (parsed := _parse_bin_element(bin_el))
        ]
        if bins_out:
            sections.append(CachedSection(effort=effort, bins=tuple(bins_out)))

    return tuple(sections)


def _resolve_contribution_sections(catalog: BinsCache, now_ms: int) -> list[ContributionSectionInfo]:
    """Resolve active contribution bin items and reset timestamps from a cached catalog."""
    results: list[ContributionSectionInfo] = []
    for section in catalog.sections:
        bins_out: list[ContributionBinInfo] = []
        for bin_def in section.bins:
            bundle_id, refresh_at_ms = _pick_bin_bundle(bin_def, now_ms)
            items = bin_def.bundles.get(bundle_id, []) if bundle_id else []
            bins_out.append(
                {
                    "name": bin_def.name,
                    "level": bin_def.level,
                    "reward_sols": bin_def.reward_sols,
                    "refresh_at": _utc_from_ms(refresh_at_ms),
                    "items": [_parse_cached_item(item) for item in items],
                }
            )
        results.append({"effort": section.effort, "bins": bins_out})
    return results


# endregion


# region Codex Client


class LoftiaCodexClient:
    """Data client for Loftia Codex Treasure Hunt schedules, Daily Chests, and Contribution Bins."""

    def __init__(
        self,
        *,
        ua_manager: UserAgentManager | None = None,
        session_getter: Callable[[], aiohttp.ClientSession] | None = None,
        cache_path: Path = BINS_CACHE_PATH,
        cache_ttl: timedelta = BINS_CACHE_TTL,
        logger: logging.Logger | None = None,
    ) -> None:
        self.ua_manager: UserAgentManager | None = ua_manager
        self._session_getter = session_getter
        self.cache_path: Path = cache_path
        self.cache_ttl: timedelta = cache_ttl
        self.logger: logging.Logger = logger or get_logger("codex.loftia")
        self._bins_cache: BinsCache | None = None
        self._bins_lock: asyncio.Lock = asyncio.Lock()

    # region Treasure Hunt

    @staticmethod
    def _get_window(now_ms: int, offset_minutes: int) -> HuntWindow:
        """Calculate the active or upcoming hourly event window in epoch milliseconds."""
        return _get_hunt_window(now_ms, offset_minutes)

    def get_treasure_hunt(self, now_ms: int | None = None) -> TreasureHuntInfo:
        """Return schedule and location details for the current or next treasure hunt."""
        return _resolve_treasure_hunt(_resolve_now_ms(now_ms))

    # endregion

    # region Daily Chests

    def get_daily_chests(self, now_ms: int | None = None) -> DailyChestsInfo:
        """Return today's chest kind and spawn location for each district (resets 00:00 UTC)."""
        return _resolve_daily_chests(_resolve_now_ms(now_ms))

    # endregion

    # region Contribution Bins

    def _load_bins_cache_from_disk(self) -> BinsCache | None:
        if not self.cache_path.is_file():
            return None
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                return None
            return BinsCache.from_dict(raw)
        except (OSError, json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
            self.logger.warning("Failed to read Loftia bins cache %s: %s", self.cache_path, exc)
            return None

    def _save_bins_cache_to_disk(self, cache: BinsCache) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(cache.to_dict(), indent=2), encoding="utf-8")
        except OSError as exc:
            self.logger.warning("Failed to write Loftia bins cache %s: %s", self.cache_path, exc)

    def _resolve_session(self, timeout: aiohttp.ClientTimeout) -> tuple[aiohttp.ClientSession, bool]:
        shared = self._session_getter() if self._session_getter is not None else MISSING
        if shared is not MISSING and not shared.closed:
            return shared, False
        return aiohttp.ClientSession(timeout=timeout), True

    async def _fetch_bins_cache(self, existing: BinsCache | None = None) -> BinsCache:
        """Fetch and parse the contribution bins page, revalidating with HTTP headers if available."""
        headers: dict[str, str] = {"Accept": "text/html,application/xhtml+xml"}
        if existing is not None:
            if existing.etag:
                headers["If-None-Match"] = existing.etag
            if existing.last_modified:
                headers["If-Modified-Since"] = existing.last_modified

        timeout = aiohttp.ClientTimeout(total=BINS_REQUEST_TIMEOUT)
        session, owns_session = self._resolve_session(timeout)
        request_cm = (
            self.ua_manager.get(session, BINS_URL, headers=headers, timeout=timeout)
            if self.ua_manager is not None
            else session.get(BINS_URL, headers=headers, timeout=timeout)
        )

        try:
            async with request_cm as resp:
                now = datetime.now(timezone.utc)
                if resp.status == 304 and existing is not None and existing.sections:
                    refreshed = BinsCache(
                        fetched_at=now,
                        sections=existing.sections,
                        etag=resp.headers.get("ETag") or existing.etag,
                        last_modified=resp.headers.get("Last-Modified") or existing.last_modified,
                    )
                    self._save_bins_cache_to_disk(refreshed)
                    self.logger.debug("Validated Loftia bins cache via 304 Not Modified")
                    return refreshed

                resp.raise_for_status()
                html = await resp.text()
                etag = resp.headers.get("ETag")
                last_modified = resp.headers.get("Last-Modified")
        finally:
            if owns_session:
                await session.close()

        sections = _parse_bins_html(html)
        if not sections:
            raise ValueError("Loftia bins page contained no contribution bin sections.")

        cache = BinsCache(
            fetched_at=now,
            sections=sections,
            etag=etag,
            last_modified=last_modified,
        )
        self._save_bins_cache_to_disk(cache)
        self.logger.debug("Fetched and cached %d Loftia contribution bin sections", len(sections))
        return cache

    async def ensure_bins_catalog(self, *, force_refresh: bool = False) -> BinsCache:
        """Return a cached contribution bin catalog, revalidating once per day."""
        if not force_refresh and self._bins_cache is not None and not self._bins_cache.is_stale(ttl=self.cache_ttl):
            return self._bins_cache

        async with self._bins_lock:
            if not force_refresh and self._bins_cache is not None and not self._bins_cache.is_stale(ttl=self.cache_ttl):
                return self._bins_cache

            if self._bins_cache is None:
                self._bins_cache = self._load_bins_cache_from_disk()
                if not force_refresh and self._bins_cache is not None and not self._bins_cache.is_stale(ttl=self.cache_ttl):
                    return self._bins_cache

            try:
                self._bins_cache = await self._fetch_bins_cache(existing=self._bins_cache)
                return self._bins_cache
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                self.logger.warning("Failed to refresh Loftia bins from %s: %s", BINS_URL, exc)
                if self._bins_cache is not None and self._bins_cache.sections:
                    return self._bins_cache
                raise

    async def get_contribution_bins(
        self,
        *,
        now_ms: int | None = None,
        force_refresh: bool = False,
    ) -> list[ContributionSectionInfo]:
        """Resolve active contribution bin items and reset timestamps from the cached catalog."""
        catalog = await self.ensure_bins_catalog(force_refresh=force_refresh)
        return _resolve_contribution_sections(catalog, _resolve_now_ms(now_ms))

    # endregion


# endregion
