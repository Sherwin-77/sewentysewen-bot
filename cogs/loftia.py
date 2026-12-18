from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlparse

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from discord.utils import MISSING

from codex.loftia import (
    BINS_URL,
    CHESTS_URL,
    LOFTIA_CODEX_URL,
    ContributionBinInfo,
    ContributionSectionInfo,
    DailyChestInfo,
    DailyChestsInfo,
    LoftTopic,
    LoftiaCodexClient,
    TreasureHuntInfo,
)
from codex.tag import (
    DEFAULT_TAG_TARGETS,
    TagScanResult,
    TagScanTarget,
    scan_tag_targets,
)
from utils.component import (
    DropdownLayoutView,
    DropdownOption,
    LayoutBlock,
    LayoutPage,
    SectionBlock,
    TextBlock,
    paginate_layout_blocks,
)
from utils.embed import chunk_lines, embed_char_count
from utils.logger import get_logger
from utils.pagination import EmbedPaginator

if TYPE_CHECKING:
    from bot import SewentyBot, SewentyContext

MAX_EMBED_FIELDS = 25
MAX_EMBED_TOTAL_CHARS = 5500


class Loftia(commands.Cog):
    """Loftia Codex events, daily chests, and contribution bin tracker."""

    def __init__(self, bot: SewentyBot) -> None:
        self.bot = bot
        self.logger = get_logger("cogs.loftia")
        self.codex = LoftiaCodexClient(
            ua_manager=bot.ua_manager,
            session_getter=lambda: bot.session,
            logger=self.logger,
        )

    # region Treasure Hunt

    @staticmethod
    def _format_treasure_hunt_value(hunt: TreasureHuntInfo) -> str:
        if hunt["live"]:
            end_time = discord.utils.format_dt(hunt["end_at"], style="t")
            end_rel = discord.utils.format_dt(hunt["end_at"], style="R")
            next_time = discord.utils.format_dt(hunt["next_start_at"], style="t")
            next_rel = discord.utils.format_dt(hunt["next_start_at"], style="R")
            time_lines = [
                f"Status: **On now** — ends {end_time} ({end_rel})",
                f"Next: {next_time} ({next_rel}) — **{hunt['next_where']}**",
            ]
        else:
            start_time = discord.utils.format_dt(hunt["start_at"], style="t")
            start_rel = discord.utils.format_dt(hunt["start_at"], style="R")
            time_lines = [f"Next: {start_time} ({start_rel})"]

        return "\n".join(
            [
                f"Location: **{hunt['where']}**",
                *time_lines,
                f"URL: [Loftia Codex Map]({hunt['map_url']})",
            ]
        )

    def _build_hunt_pages(self, hunt: TreasureHuntInfo) -> list[LayoutPage]:
        return paginate_layout_blocks(
            header="## Treasure Hunt",
            blocks=[TextBlock(self._format_treasure_hunt_value(hunt))],
        )

    # endregion

    # region Daily Chests

    @staticmethod
    def _format_chest_description(chest: DailyChestInfo) -> str:
        x, y = chest["coords"]
        return "\n".join(
            [
                f"### {chest['district']} — {chest['place']}",
                f"Chest: **[{chest['chest_name']}]({chest['spot_url']})**",
                f"Coords: `{x}, {y}` • Key: **{chest['key_qty']}x {chest['key_name']}**",
                f"[District Map]({chest['map_url']}) • [Chest Info]({chest['spot_url']})",
            ]
        )

    @staticmethod
    def _build_chests_overview_lines(chests_info: DailyChestsInfo) -> list[str]:
        reset_rel = discord.utils.format_dt(chests_info["refresh_at"], style="R")
        lines: list[str] = [f"Source: [Loftia Codex Chests]({CHESTS_URL})"]
        if chests_info["summary"]:
            lines.append(f"Summary: **{chests_info['summary']}** • resets {reset_rel}")
        else:
            lines.append(f"Resets: {reset_rel}")

        for chest in chests_info["chests"]:
            lines.append(
                f"• **{chest['district']}** — [{chest['chest_name']}]({chest['spot_url']}) ({chest['place']})"
            )

        lines.append("\nUse the dropdown menu below for full chest details.")
        return lines

    def _build_chests_pages(self, chests_info: DailyChestsInfo) -> list[LayoutPage]:
        reset_time = discord.utils.format_dt(chests_info["refresh_at"], style="t")
        reset_rel = discord.utils.format_dt(chests_info["refresh_at"], style="R")
        chests = chests_info["chests"]

        summary_line = (
            f"**{chests_info['summary']}**" if chests_info["summary"] else "Daily district chest spawns."
        )
        header = "\n".join(
            [
                f"## [Daily Chests — {chests_info['date']}]({CHESTS_URL})",
                summary_line,
                f"Resets: {reset_time} ({reset_rel})",
            ]
        )

        blocks: list[LayoutBlock] = [
            SectionBlock(
                content=self._format_chest_description(chest),
                image_url=chest["image_url"],
                image_description=chest["chest_name"],
            )
            for chest in chests
        ]
        accent_color = (
            discord.Color.gold()
            if any(chest["golden"] for chest in chests)
            else discord.Color.blurple()
        )
        return paginate_layout_blocks(
            header=header,
            blocks=blocks,
            accent_color=accent_color,
            empty_fallback="No daily chest data found.",
        )

    # endregion

    # region Contribution Bins

    @staticmethod
    def _format_bin_header(bin_info: ContributionBinInfo) -> str:
        level_part = f" ({bin_info['level']})" if bin_info["level"] else ""
        return f"{bin_info['name']}{level_part} • {bin_info['reward_sols']} Sols"

    @staticmethod
    def _format_bin_lines(bin_info: ContributionBinInfo) -> list[str]:
        reset_time = discord.utils.format_dt(bin_info["refresh_at"], style="t")
        reset_rel = discord.utils.format_dt(bin_info["refresh_at"], style="R")
        lines = [f"Resets: {reset_time} ({reset_rel})"]

        if not bin_info["items"]:
            lines.append("• No active items listed.")
            return lines

        for item in bin_info["items"]:
            item_line = f"• **{item['qty']}x {item['name']}**"
            if item["source"]:
                item_line += f" — {', '.join(item['source'])}"
            lines.append(item_line)
            if item["ingredients"]:
                lines.append(f"  ↳ Ingredients: {', '.join(item['ingredients'])}")

        return lines

    def _build_bins_overview_lines(self, sections: list[ContributionSectionInfo]) -> list[str]:
        lines: list[str] = [f"Source: [Loftia Codex Bins]({BINS_URL})"]
        for section in sections:
            lines.append(f"\n**{section['effort']}**")
            for bin_info in section["bins"]:
                reset_rel = discord.utils.format_dt(bin_info["refresh_at"], style="R")
                header = self._format_bin_header(bin_info)
                lines.append(
                    f"• **{header}** — {len(bin_info['items'])} item(s) • resets {reset_rel}"
                )
        lines.append("\nUse the dropdown menu below for full item details.")
        return lines

    def _build_section_pages(self, section: ContributionSectionInfo) -> list[LayoutPage]:
        blocks: list[LayoutBlock] = [
            TextBlock(
                "\n".join([f"### {self._format_bin_header(bin_info)}", *self._format_bin_lines(bin_info)])
            )
            for bin_info in section["bins"]
        ]
        return paginate_layout_blocks(
            header=f"## [Contribution Bins — {section['effort']}]({BINS_URL})",
            blocks=blocks,
            empty_fallback="No data available.",
        )

    # endregion

    # region Overview & Options

    def _build_overview_pages(
        self,
        hunt: TreasureHuntInfo,
        chests: DailyChestsInfo | None,
        sections: list[ContributionSectionInfo] | None,
        bins_error: str | None = None,
    ) -> list[LayoutPage]:
        blocks: list[LayoutBlock] = [
            TextBlock(f"### Treasure Hunt\n{self._format_treasure_hunt_value(hunt)}"),
        ]

        if chests and chests["chests"]:
            chest_body = "\n".join(self._build_chests_overview_lines(chests))
        else:
            chest_body = "No daily chest data found."
        blocks.append(TextBlock(f"### Daily Chests\n{chest_body}"))

        if bins_error is not None:
            bins_body = bins_error
        elif sections:
            bins_body = "\n".join(self._build_bins_overview_lines(sections))
        else:
            bins_body = "No contribution bin data found."
        blocks.append(TextBlock(f"### Contribution Bins\n{bins_body}"))

        return paginate_layout_blocks(header="## Loftia Info", blocks=blocks)

    def _build_loft_options(
        self,
        topic: LoftTopic,
        hunt: TreasureHuntInfo | None,
        chests: DailyChestsInfo | None,
        sections: list[ContributionSectionInfo] | None,
        bins_error: str | None = None,
    ) -> list[DropdownOption[list[LayoutPage]]]:
        options: list[DropdownOption[list[LayoutPage]]] = []

        if topic in ("all", "hunt") and hunt is not None:
            options.append(
                DropdownOption(
                    label="Overview" if topic == "all" else "Treasure Hunt",
                    value="overview",
                    description=(
                        "Treasure Hunt, Daily Chests & Contribution Bins summary"
                        if topic == "all"
                        else "Current and upcoming Treasure Hunt schedule"
                    ),
                    data=(
                        self._build_overview_pages(hunt, chests, sections, bins_error=bins_error)
                        if topic == "all"
                        else self._build_hunt_pages(hunt)
                    ),
                    default=True,
                )
            )

        if topic in ("all", "chests") and chests is not None:
            options.append(
                DropdownOption(
                    label="Daily Chests",
                    value="chests",
                    description=chests["summary"] or f"{len(chests['chests'])} daily chest(s)",
                    data=self._build_chests_pages(chests),
                    default=(topic == "chests"),
                )
            )

        if topic in ("all", "bins") and sections:
            for idx, section in enumerate(sections):
                bin_names = ", ".join(bin_info["name"] for bin_info in section["bins"])
                options.append(
                    DropdownOption(
                        label=section["effort"],
                        value=f"section:{idx}",
                        description=f"{len(section['bins'])} bin(s): {bin_names}",
                        data=self._build_section_pages(section),
                        default=(topic == "bins" and idx == 0),
                    )
                )

        return options

    # endregion

    # region Tag Scanner

    @staticmethod
    def _resolve_tag_page_url(page_url: str) -> str | None:
        raw = page_url.strip()
        if not raw:
            return None
        if raw.startswith("/"):
            return urljoin(f"{LOFTIA_CODEX_URL}/", raw)
        parsed = urlparse(raw)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return raw
        return None

    @staticmethod
    def _format_tag_result_lines(result: TagScanResult) -> list[str]:
        lines = [f"Page: {result.target.page_url}"]
        if not result.matches:
            lines.append("• No matching scripts found.")
            return lines

        for script_url in result.matches:
            script_name = urlparse(script_url).path.rsplit("/", 1)[-1] or script_url
            lines.append(f"• [`{script_name}`]({script_url})")
        return lines

    def _build_tag_scan_embeds(
        self,
        ctx: SewentyContext,
        results: list[TagScanResult],
        *,
        embed_url: str,
    ) -> list[discord.Embed]:
        pages: list[discord.Embed] = []
        base_title = "Loftia Codex Tag Scan"

        def new_embed(is_continuation: bool = False) -> discord.Embed:
            title = f"{base_title} (cont.)" if is_continuation else base_title
            embed = ctx.make_embed(title=title)
            embed.url = embed_url
            return embed

        current = new_embed()
        for result in results:
            header = f"{result.target.label} (`{result.target.keyword}`)"
            chunks = chunk_lines(
                self._format_tag_result_lines(result),
                empty_fallback="No matching scripts found.",
            )
            for idx, chunk in enumerate(chunks):
                field_name = header if idx == 0 else f"{result.target.label} (cont.)"
                projected_chars = embed_char_count(current) + len(field_name) + len(chunk)
                if current.fields and (
                    len(current.fields) >= MAX_EMBED_FIELDS
                    or projected_chars > MAX_EMBED_TOTAL_CHARS
                ):
                    pages.append(current)
                    current = new_embed(is_continuation=True)
                current.add_field(name=field_name, value=chunk, inline=False)

        if current.fields or not pages:
            pages.append(current)
        return pages

    # endregion

    # region Commands

    @commands.hybrid_command(
        name="loft",
        description="Show Loftia Treasure Hunt, Daily Chests, and Contribution Bin info.",
    )
    @app_commands.describe(topic="Which Loftia info to display (all, hunt, bins, or chests).")
    @commands.cooldown(1, 5.0, commands.BucketType.user)
    async def loft(self, ctx: SewentyContext, topic: LoftTopic = "all") -> None:
        """Display Loftia Treasure Hunt, Daily Chests, and Contribution Bin details."""
        await ctx.defer()

        hunt = self.codex.get_treasure_hunt() if topic in ("all", "hunt") else None
        chests = self.codex.get_daily_chests() if topic in ("all", "chests") else None
        sections: list[ContributionSectionInfo] | None = None
        bins_error: str | None = None

        if topic in ("all", "bins"):
            try:
                sections = await self.codex.get_contribution_bins()
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                self.logger.exception("Failed to load Loftia contribution bins: %s", exc)
                if topic == "bins":
                    await ctx.error(
                        "Could not fetch contribution bin data right now. Please try again later."
                    )
                    return
                bins_error = "Could not load contribution bin data right now."

        options = self._build_loft_options(
            topic,
            hunt,
            chests,
            sections,
            bins_error=bins_error,
        )
        if not options:
            await ctx.error("No Loftia information is currently available.")
            return

        view = DropdownLayoutView(
            options,
            placeholder="Select Loftia details to view...",
            author_id=ctx.author.id,
            restrict_to_author=False,
            ctx=ctx,
        )
        await view.start(ctx)

    @commands.hybrid_command(
        name="lofttag",
        aliases=["lofttags", "codextag"],
        description="Scan Loftia Codex Astro scripts for target tags.",
    )
    @commands.is_owner()
    @app_commands.describe(
        keyword="Tag or keyword to search for (defaults to Hunt, Bins, and Chests tags).",
        page_url="Loftia Codex page URL or path to scan when a keyword is provided.",
    )
    async def lofttag(
        self,
        ctx: SewentyContext,
        keyword: str | None = None,
        page_url: str = LOFTIA_CODEX_URL,
    ) -> None:
        """Owner-only command to locate Astro bundle scripts containing Loftia tags."""
        if keyword is not None:
            cleaned_keyword = keyword.strip()
            if not cleaned_keyword:
                await ctx.error("Keyword cannot be empty.")
                return

            resolved_url = self._resolve_tag_page_url(page_url)
            if resolved_url is None:
                await ctx.error("Please provide a valid `http(s)` URL or a path starting with `/`.")
                return

            targets: tuple[TagScanTarget, ...] = (
                TagScanTarget(
                    label="Custom Tag",
                    page_url=resolved_url,
                    keyword=cleaned_keyword,
                ),
            )
            embed_url = resolved_url
        else:
            targets = DEFAULT_TAG_TARGETS
            embed_url = LOFTIA_CODEX_URL

        await ctx.defer()

        session = (
            self.bot.session
            if self.bot.session is not MISSING and not self.bot.session.closed
            else None
        )
        try:
            results = await scan_tag_targets(
                targets,
                session=session,
                ua_manager=self.bot.ua_manager,
            )
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            self.logger.exception("Failed to scan Loftia Codex scripts: %s", exc)
            await ctx.error("Could not scan Loftia Codex scripts right now. Please try again later.")
            return

        embeds = self._build_tag_scan_embeds(ctx, results, embed_url=embed_url)
        if len(embeds) == 1:
            await ctx.send(embed=embeds[0])
            return

        paginator = EmbedPaginator(embeds, ctx=ctx, restrict_to_author=True)
        await paginator.start(ctx)

    # endregion


async def setup(bot: SewentyBot) -> None:
    await bot.add_cog(Loftia(bot))
