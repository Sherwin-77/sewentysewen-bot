from __future__ import annotations

import math
from typing import Any, Callable, Generic, Iterable, Sequence, TypeVar

import discord
from discord.ext import commands

from .component import BaseView, DEFAULT_COMPONENT_COLOR

T = TypeVar("T")

DEFAULT_PAGINATOR_COLOR = DEFAULT_COMPONENT_COLOR


class EmbedPaginator(BaseView, Generic[T]):
    """Reusable, inheritable embed paginator with start, previous, next, and end controls.

    Can be used directly with a sequence of :class:`discord.Embed` objects or arbitrary items
    (chunked by ``per_page``), or subclassed to customize page rendering, data fetching,
    authorization, and extra UI components.
    """

    # region Initialization & Page Data

    def __init__(
        self,
        entries: Sequence[T] | Iterable[T] = (),
        *,
        per_page: int = 1,
        timeout: float | None = 180.0,
        author_id: int | None = None,
        allowed_user_ids: Iterable[int] | None = None,
        restrict_to_author: bool = True,
        title: str | None = None,
        description: str | None = None,
        embed_color: discord.Color | int = DEFAULT_PAGINATOR_COLOR,
        empty_message: str = "Nothing to display.",
        item_formatter: Callable[[T], str] | None = None,
        show_page_indicator: bool = True,
        show_page_footer: bool = True,
        hide_footer_on_single_page: bool = True,
        show_stop_button: bool = False,
        hide_controls_if_single_page: bool = True,
        wrap_around: bool = False,
        delete_on_timeout: bool = False,
        ctx: commands.Context[Any] | None = None,
        nav_style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        stop_style: discord.ButtonStyle = discord.ButtonStyle.danger,
        first_emoji: str | discord.Emoji | discord.PartialEmoji | None = "⏮️",
        prev_emoji: str | discord.Emoji | discord.PartialEmoji | None = "◀️",
        next_emoji: str | discord.Emoji | discord.PartialEmoji | None = "▶️",
        last_emoji: str | discord.Emoji | discord.PartialEmoji | None = "⏭️",
        stop_emoji: str | discord.Emoji | discord.PartialEmoji | None = "⏹️",
    ) -> None:
        if per_page < 1:
            raise ValueError("per_page must be at least 1.")

        super().__init__(
            timeout=timeout,
            author_id=author_id,
            allowed_user_ids=allowed_user_ids,
            restrict_to_author=restrict_to_author,
            title=title,
            description=description,
            embed_color=embed_color,
            delete_on_timeout=delete_on_timeout,
            ctx=ctx,
        )

        self.entries: Sequence[T] = entries if isinstance(entries, Sequence) else tuple(entries)
        self.per_page: int = per_page
        self.current_page: int = 0
        self.empty_message: str = empty_message
        self._item_formatter: Callable[[T], str] | None = item_formatter

        self.show_page_indicator: bool = show_page_indicator
        self.show_page_footer: bool = show_page_footer
        self.hide_footer_on_single_page: bool = hide_footer_on_single_page
        self.show_stop_button: bool = show_stop_button
        self.hide_controls_if_single_page: bool = hide_controls_if_single_page
        self.wrap_around: bool = wrap_around

        for button, emoji in (
            (self.first_page, first_emoji),
            (self.previous_page, prev_emoji),
            (self.next_page, next_emoji),
            (self.last_page, last_emoji),
        ):
            button.style = nav_style
            button.emoji = emoji

        self.stop_button.style = stop_style
        self.stop_button.emoji = stop_emoji

        if not self.show_page_indicator:
            self.remove_item(self.page_indicator)

        if not self.show_stop_button:
            self.remove_item(self.stop_button)
        else:
            self.stop_button.row = 0 if not self.show_page_indicator else 1

        self.update_controls()

    def get_total_pages(self) -> int:
        """Return the total number of pages. Override for dynamic or lazy data sources."""
        if not self.entries:
            return 1
        return math.ceil(len(self.entries) / self.per_page)

    @property
    def total_pages(self) -> int:
        """Total page count, guaranteed to be at least 1."""
        return max(1, self.get_total_pages())

    async def get_page_items(self, page_index: int) -> Sequence[T]:
        """Return the entries for the given 0-based ``page_index``."""
        start = page_index * self.per_page
        return self.entries[start : start + self.per_page]

    # endregion

    # region Rendering

    def format_item(self, item: T) -> str:
        """Convert a single entry into a line of text for the default embed layout."""
        if self._item_formatter is not None:
            return self._item_formatter(item)
        return str(item)

    def apply_page_footer(self, embed: discord.Embed, page_index: int, total_pages: int) -> discord.Embed:
        """Append ``Page X / Y`` to the embed footer unless disabled or single-page."""
        if not self.show_page_footer:
            return embed
        if self.hide_footer_on_single_page and total_pages <= 1:
            return embed

        page_label = f"Page {page_index + 1} / {total_pages}"
        existing_text = embed.footer.text
        icon_url = embed.footer.icon_url

        if existing_text:
            if page_label not in existing_text:
                embed.set_footer(text=f"{existing_text} • {page_label}", icon_url=icon_url)
        else:
            embed.set_footer(text=page_label, icon_url=icon_url)
        return embed

    async def format_empty_page(self) -> discord.Embed:
        """Build the embed shown when there are no entries to paginate."""
        return self.make_embed(description=self.empty_message)

    async def format_page(
        self,
        items: Sequence[T],
        page_index: int,
        total_pages: int,
    ) -> discord.Embed:
        """Build the :class:`discord.Embed` for a page.

        Override this in subclasses (sync or async) to render custom embeds from ``items``.
        """
        if self.per_page == 1 and len(items) == 1 and isinstance(items[0], discord.Embed):
            # Copy pre-built embeds so repeated navigation never mutates caller-owned objects.
            return items[0].copy()

        body = "\n".join(self.format_item(item) for item in items)
        if self.description:
            body = f"{self.description}\n\n{body}" if body else self.description
        return self.make_embed(description=body)

    async def render_page(self, page_index: int) -> discord.Embed:
        """Resolve items for ``page_index``, format the embed, and apply the page footer."""
        items = await discord.utils.maybe_coroutine(self.get_page_items, page_index)
        total = self.total_pages
        if not items:
            embed = await discord.utils.maybe_coroutine(self.format_empty_page)
        else:
            embed = await discord.utils.maybe_coroutine(self.format_page, items, page_index, total)
        return self.apply_page_footer(embed, page_index, total)

    async def get_page_kwargs(self, page_index: int) -> dict[str, Any]:
        """Return keyword arguments passed to ``send`` or ``edit`` for a page."""
        return {"embed": await self.render_page(page_index), "view": self}

    # endregion

    # region Navigation & Lifecycle

    def should_attach_view(self) -> bool:
        """Return whether the interactive view should be attached when starting."""
        return not (self.total_pages <= 1 and self.hide_controls_if_single_page and not self.show_stop_button)

    def update_controls(self) -> None:
        """Synchronize navigation button disabled states and the page indicator label."""
        total = self.total_pages
        single_page = total <= 1
        at_start = self.current_page <= 0
        at_end = self.current_page >= total - 1

        self.first_page.disabled = single_page or at_start
        self.previous_page.disabled = single_page or (not self.wrap_around and at_start)
        self.next_page.disabled = single_page or (not self.wrap_around and at_end)
        self.last_page.disabled = single_page or at_end

        self.page_indicator.label = f"{self.current_page + 1} / {total}"
        self.page_indicator.disabled = True

    async def go_to_page(
        self,
        page_index: int,
        interaction: discord.Interaction[Any] | None = None,
    ) -> None:
        """Navigate to ``page_index`` and update the displayed message."""
        async with self._lock:
            total = self.total_pages
            if self.wrap_around and total > 1:
                target = page_index % total
            else:
                target = max(0, min(page_index, total - 1))

            self.current_page = target
            self.update_controls()
            kwargs = await self.get_page_kwargs(self.current_page)
            await self.update_message(interaction, **kwargs)

    async def start(
        self,
        destination: commands.Context[Any] | discord.Interaction[Any] | discord.abc.Messageable,
        *,
        ephemeral: bool = False,
        initial_page: int = 0,
    ) -> discord.Message | None:
        """Send the initial paginated message to a context, interaction, or channel."""
        self._register_destination_author(destination)

        self.current_page = max(0, min(initial_page, self.total_pages - 1))
        self.update_controls()
        kwargs = await self.get_page_kwargs(self.current_page)

        if not self.should_attach_view():
            kwargs.pop("view", None)
            self.stop()

        return await self.send_response(destination, ephemeral=ephemeral, **kwargs)

    async def stop_pagination(
        self,
        interaction: discord.Interaction[Any] | None = None,
        *,
        remove_view: bool = False,
    ) -> None:
        """Stop listening for interactions and disable or remove the view controls."""
        await self.stop_view(interaction, remove_view=remove_view)

    async def on_unauthorized(self, interaction: discord.Interaction[Any]) -> None:
        """Handle clicks from users who are not permitted to control this paginator."""
        message = "Only the command author can use these pagination controls."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    # endregion

    # region UI Controls

    @discord.ui.button(emoji="⏮️", style=discord.ButtonStyle.secondary, row=0)
    async def first_page(self, interaction: discord.Interaction[Any], button: discord.ui.Button[Any]) -> None:
        await self.go_to_page(0, interaction)

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary, row=0)
    async def previous_page(self, interaction: discord.Interaction[Any], button: discord.ui.Button[Any]) -> None:
        await self.go_to_page(self.current_page - 1, interaction)

    @discord.ui.button(label="1 / 1", style=discord.ButtonStyle.secondary, disabled=True, row=0)
    async def page_indicator(self, interaction: discord.Interaction[Any], button: discord.ui.Button[Any]) -> None:
        pass

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary, row=0)
    async def next_page(self, interaction: discord.Interaction[Any], button: discord.ui.Button[Any]) -> None:
        await self.go_to_page(self.current_page + 1, interaction)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, row=0)
    async def last_page(self, interaction: discord.Interaction[Any], button: discord.ui.Button[Any]) -> None:
        await self.go_to_page(self.total_pages - 1, interaction)

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, row=1)
    async def stop_button(self, interaction: discord.Interaction[Any], button: discord.ui.Button[Any]) -> None:
        await self.stop_pagination(interaction)

    # endregion
