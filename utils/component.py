from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable, Generic, Iterable, Sequence, TypeVar

import discord
from discord.ext import commands

from .embed import DEFAULT_EMBED_COLOR, make_embed as _build_embed

# region Constants & Option Model

T = TypeVar("T")

DEFAULT_COMPONENT_COLOR = DEFAULT_EMBED_COLOR

MAX_SELECT_OPTIONS = 25
MAX_SELECT_LABEL_CHARS = 100
MAX_SELECT_VALUE_CHARS = 100
MAX_SELECT_DESCRIPTION_CHARS = 100
MAX_SELECT_PLACEHOLDER_CHARS = 150


def _truncate(text: str, limit: int) -> str:
    """Clamp text to Discord's component character limit."""
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return f"{text[: limit - 3]}..."


@dataclass(frozen=True, slots=True)
class DropdownOption(Generic[T]):
    """Option definition pairing Discord select metadata with an optional payload."""

    label: str
    value: str | None = None
    description: str | None = None
    emoji: str | discord.Emoji | discord.PartialEmoji | None = None
    data: T | None = None
    default: bool = False

    @property
    def resolved_value(self) -> str:
        """Return the effective option value clamped to Discord's length limit."""
        raw = self.value if self.value is not None else self.label
        return _truncate(raw, MAX_SELECT_VALUE_CHARS)

    def to_select_option(self, *, default: bool | None = None) -> discord.SelectOption:
        """Convert this entry into a :class:`discord.SelectOption`."""
        return discord.SelectOption(
            label=_truncate(self.label, MAX_SELECT_LABEL_CHARS),
            value=self.resolved_value,
            description=(
                _truncate(self.description, MAX_SELECT_DESCRIPTION_CHARS)
                if self.description
                else None
            ),
            emoji=self.emoji,
            default=self.default if default is None else default,
        )


# endregion


# region BaseView


class BaseView(discord.ui.View):
    """Reusable base :class:`discord.ui.View` with authorization, timeout, and embed helpers."""

    def __init__(
        self,
        *,
        timeout: float | None = 180.0,
        author_id: int | None = None,
        allowed_user_ids: Iterable[int] | None = None,
        restrict_to_author: bool = True,
        title: str | None = None,
        description: str | None = None,
        embed_color: discord.Color | int = DEFAULT_COMPONENT_COLOR,
        delete_on_timeout: bool = False,
        ctx: commands.Context[Any] | None = None,
    ) -> None:
        super().__init__(timeout=timeout)

        self.ctx: commands.Context[Any] | None = ctx
        self.message: discord.Message | None = None

        self.restrict_to_author: bool = restrict_to_author
        self.allowed_user_ids: set[int] = set(allowed_user_ids) if allowed_user_ids is not None else set()
        if author_id is not None:
            self.allowed_user_ids.add(author_id)
        if self.restrict_to_author and not self.allowed_user_ids and ctx is not None:
            self.allowed_user_ids.add(ctx.author.id)

        self.title: str | None = title
        self.description: str | None = description
        self.embed_color: discord.Color | int = embed_color
        self.delete_on_timeout: bool = delete_on_timeout
        self._lock: asyncio.Lock = asyncio.Lock()

    def make_embed(
        self,
        *,
        title: str | None = None,
        description: str | None = None,
        color: discord.Color | int | None = None,
    ) -> discord.Embed:
        """Create a consistently styled embed using this view's defaults."""
        bot_user = self.ctx.bot.user if self.ctx is not None else None
        return _build_embed(
            bot_user=bot_user,
            title=title if title is not None else self.title,
            description=description,
            color=color if color is not None else self.embed_color,
        )

    def _register_destination_author(
        self,
        destination: commands.Context[Any] | discord.Interaction[Any] | discord.abc.Messageable,
    ) -> None:
        if not self.restrict_to_author or self.allowed_user_ids:
            return
        if isinstance(destination, commands.Context):
            self.allowed_user_ids.add(destination.author.id)
        elif isinstance(destination, discord.Interaction):
            self.allowed_user_ids.add(destination.user.id)

    async def send_response(
        self,
        destination: commands.Context[Any] | discord.Interaction[Any] | discord.abc.Messageable,
        *,
        ephemeral: bool = False,
        **kwargs: Any,
    ) -> discord.Message | None:
        """Send an initial message to a context, interaction, or channel and store ``self.message``."""
        self._register_destination_author(destination)

        if isinstance(destination, discord.Interaction):
            if destination.response.is_done():
                self.message = await destination.followup.send(ephemeral=ephemeral, wait=True, **kwargs)
            else:
                await destination.response.send_message(ephemeral=ephemeral, **kwargs)
                self.message = await destination.original_response()
        elif isinstance(destination, commands.Context):
            if destination.interaction is not None:
                self.message = await destination.send(ephemeral=ephemeral, **kwargs)
            else:
                self.message = await destination.send(**kwargs)
        else:
            self.message = await destination.send(**kwargs)

        return self.message

    async def update_message(
        self,
        interaction: discord.Interaction[Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Edit the active message through an interaction or stored message reference."""
        if interaction is not None:
            if interaction.response.is_done():
                await interaction.edit_original_response(**kwargs)
            else:
                await interaction.response.edit_message(**kwargs)
        elif self.message is not None:
            await self.message.edit(**kwargs)

    async def stop_view(
        self,
        interaction: discord.Interaction[Any] | None = None,
        *,
        remove_view: bool = False,
    ) -> None:
        """Stop listening for interactions and disable or remove the view components."""
        self.stop()
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True  # type: ignore[attr-defined]

        view_arg: discord.ui.View | None = None if remove_view else self
        try:
            await self.update_message(interaction, view=view_arg)
        except discord.HTTPException:
            pass

    async def on_unauthorized(self, interaction: discord.Interaction[Any]) -> None:
        """Handle interactions from users who are not permitted to control this view."""
        message = "Only the command author can use these controls."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    async def interaction_check(self, interaction: discord.Interaction[Any]) -> bool:
        if not self.restrict_to_author or not self.allowed_user_ids:
            return True
        if interaction.user.id in self.allowed_user_ids:
            return True
        await self.on_unauthorized(interaction)
        return False

    async def on_timeout(self) -> None:
        if self.delete_on_timeout and self.message is not None:
            try:
                await self.message.delete()
            except discord.HTTPException:
                pass
            return

        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True  # type: ignore[attr-defined]

        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


# endregion


# region DropdownView


class DropdownView(BaseView, Generic[T]):
    """Reusable, inheritable dropdown view backed by :class:`discord.ui.Select`.

    Can be used directly with :class:`DropdownOption` entries (whose ``data`` can be a
    :class:`discord.Embed`, sequence of embeds, or any value), or subclassed to customize
    option loading, selection rendering, and interaction handling.
    """

    def __init__(
        self,
        options: Iterable[DropdownOption[T] | discord.SelectOption] = (),
        *,
        placeholder: str = "Select an option...",
        min_values: int = 1,
        max_values: int = 1,
        default_value: str | None = None,
        auto_select_first: bool = True,
        mark_selected_default: bool = True,
        hide_controls_if_single_option: bool = True,
        show_stop_button: bool = False,
        select_row: int = 0,
        stop_row: int = 1,
        stop_style: discord.ButtonStyle = discord.ButtonStyle.danger,
        stop_emoji: str | discord.Emoji | discord.PartialEmoji | None = "⏹️",
        empty_message: str = "Nothing to display.",
        option_renderer: Callable[[DropdownOption[T]], discord.Embed | Sequence[discord.Embed]] | None = None,
        timeout: float | None = 180.0,
        author_id: int | None = None,
        allowed_user_ids: Iterable[int] | None = None,
        restrict_to_author: bool = True,
        title: str | None = None,
        description: str | None = None,
        embed_color: discord.Color | int = DEFAULT_COMPONENT_COLOR,
        delete_on_timeout: bool = False,
        ctx: commands.Context[Any] | None = None,
    ) -> None:
        if min_values < 0:
            raise ValueError("min_values must be at least 0.")
        if max_values < 1:
            raise ValueError("max_values must be at least 1.")
        if min_values > max_values:
            raise ValueError("min_values cannot exceed max_values.")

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

        self.options: list[DropdownOption[T]] = self._normalize_options(options)
        self.placeholder: str = _truncate(placeholder, MAX_SELECT_PLACEHOLDER_CHARS)
        self.min_values: int = min_values
        self.max_values: int = max_values
        self.default_value: str | None = default_value
        self.auto_select_first: bool = auto_select_first
        self.mark_selected_default: bool = mark_selected_default
        self.hide_controls_if_single_option: bool = hide_controls_if_single_option
        self.show_stop_button: bool = show_stop_button
        self.empty_message: str = empty_message
        self._option_renderer: Callable[[DropdownOption[T]], discord.Embed | Sequence[discord.Embed]] | None = (
            option_renderer
        )
        self.selected_values: list[str] = self._resolve_initial_values(self.options, initial_value=default_value)

        self.select_menu.placeholder = self.placeholder
        self.select_menu.row = select_row
        self.stop_button.style = stop_style
        self.stop_button.emoji = stop_emoji

        if not self.show_stop_button:
            self.remove_item(self.stop_button)
        else:
            self.stop_button.row = stop_row

        self.update_controls(self.options)

    @staticmethod
    def _normalize_options(
        options: Iterable[DropdownOption[T] | discord.SelectOption],
    ) -> list[DropdownOption[T]]:
        normalized: list[DropdownOption[T]] = []
        seen_values: set[str] = set()

        for opt in options:
            if isinstance(opt, DropdownOption):
                entry = opt
            elif isinstance(opt, discord.SelectOption):
                entry = DropdownOption(
                    label=opt.label,
                    value=opt.value,
                    description=opt.description,
                    emoji=opt.emoji,
                    default=opt.default,
                )
            else:
                raise TypeError(f"Expected DropdownOption or discord.SelectOption, got {type(opt).__name__}.")

            resolved = entry.resolved_value
            if resolved in seen_values:
                raise ValueError(f"Duplicate dropdown option value: {resolved!r}")
            seen_values.add(resolved)
            normalized.append(entry)

        if len(normalized) > MAX_SELECT_OPTIONS:
            raise ValueError(f"Discord select menus support at most {MAX_SELECT_OPTIONS} options.")

        return normalized

    def _resolve_initial_values(
        self,
        options: Sequence[DropdownOption[T]],
        *,
        initial_value: str | None = None,
    ) -> list[str]:
        if not options:
            return []

        valid_values = {opt.resolved_value for opt in options}
        if initial_value is not None and initial_value in valid_values:
            return [initial_value]

        explicit_defaults = [opt.resolved_value for opt in options if opt.default]
        if explicit_defaults:
            return explicit_defaults[: self.max_values]

        if self.auto_select_first:
            return [options[0].resolved_value]

        return []

    async def get_options(self) -> Sequence[DropdownOption[T]]:
        """Return available dropdown options. Override for dynamic or lazy option sources."""
        return self.options

    def set_options(
        self,
        options: Iterable[DropdownOption[T] | discord.SelectOption],
        *,
        selected_values: Sequence[str] | None = None,
    ) -> None:
        """Replace current dropdown options and synchronize control state."""
        self.options = self._normalize_options(options)
        if selected_values is not None:
            valid = {opt.resolved_value for opt in self.options}
            self.selected_values = [val for val in selected_values if val in valid][: self.max_values]
        else:
            self.selected_values = self._resolve_initial_values(self.options, initial_value=self.default_value)
        self.update_controls(self.options)

    def get_selected_options(
        self,
        options: Sequence[DropdownOption[T]] | None = None,
    ) -> list[DropdownOption[T]]:
        """Return the :class:`DropdownOption` objects matching ``self.selected_values``."""
        pool = self.options if options is None else options
        by_value = {opt.resolved_value: opt for opt in pool}
        return [by_value[val] for val in self.selected_values if val in by_value]

    def update_controls(self, options: Sequence[DropdownOption[T]] | None = None) -> None:
        """Synchronize ``select_menu`` options, min/max bounds, and default markers."""
        pool = self.options if options is None else options
        if not pool:
            self.select_menu.options = []
            self.select_menu.disabled = True
            return

        selected_set = set(self.selected_values)
        self.select_menu.options = [
            opt.to_select_option(default=(opt.resolved_value in selected_set) if self.mark_selected_default else None)
            for opt in pool
        ]
        count = len(pool)
        clamped_max = min(self.max_values, count)
        clamped_min = min(self.min_values, clamped_max)
        self.select_menu.min_values = clamped_min
        self.select_menu.max_values = clamped_max
        self.select_menu.disabled = False

    def should_attach_view(self, options: Sequence[DropdownOption[T]] | None = None) -> bool:
        """Return whether the interactive view should be attached when starting."""
        pool = self.options if options is None else options
        if not pool and not self.show_stop_button:
            return False
        if len(pool) <= 1 and self.hide_controls_if_single_option and not self.show_stop_button:
            return False
        return True

    async def format_empty(self) -> discord.Embed:
        """Build the embed shown when there are no options or no selection."""
        return self.make_embed(description=self.empty_message)

    async def format_option(
        self,
        option: DropdownOption[T],
    ) -> discord.Embed | Sequence[discord.Embed]:
        """Build embed(s) for a single selected option. Override in subclasses for custom rendering."""
        if self._option_renderer is not None:
            return await discord.utils.maybe_coroutine(self._option_renderer, option)

        if isinstance(option.data, discord.Embed):
            return option.data.copy()

        if isinstance(option.data, Sequence) and not isinstance(option.data, (str, bytes)):
            embeds = [item.copy() for item in option.data if isinstance(item, discord.Embed)]
            if embeds:
                return embeds

        body = str(option.data) if option.data is not None else (option.description or self.empty_message)
        if self.description:
            body = f"{self.description}\n\n{body}" if body else self.description
        return self.make_embed(title=option.label, description=body)

    async def format_multi_selection(
        self,
        options: Sequence[DropdownOption[T]],
    ) -> discord.Embed | Sequence[discord.Embed]:
        """Build embed(s) when multiple options are selected. Override in subclasses if needed."""
        if len(options) == 1:
            return await discord.utils.maybe_coroutine(self.format_option, options[0])

        lines = [
            f"• **{opt.label}**" + (f" — {opt.description}" if opt.description else "")
            for opt in options
        ]
        return self.make_embed(description="\n".join(lines))

    @staticmethod
    def _embed_kwargs(rendered: discord.Embed | Sequence[discord.Embed]) -> dict[str, Any]:
        if isinstance(rendered, discord.Embed):
            return {"embed": rendered}
        embed_list = list(rendered)[:10]
        if len(embed_list) == 1:
            return {"embed": embed_list[0]}
        return {"embeds": embed_list}

    async def render_selection(
        self,
        selected_values: Sequence[str],
        options: Sequence[DropdownOption[T]] | None = None,
    ) -> dict[str, Any]:
        """Return message keyword arguments (embed/embeds and view) for the current selection."""
        pool = self.options if options is None else options
        by_value = {opt.resolved_value: opt for opt in pool}
        selected_options = [by_value[val] for val in selected_values if val in by_value]

        if not selected_options:
            rendered: discord.Embed | Sequence[discord.Embed] = await discord.utils.maybe_coroutine(self.format_empty)
        elif len(selected_options) == 1:
            rendered = await discord.utils.maybe_coroutine(self.format_option, selected_options[0])
        else:
            rendered = await discord.utils.maybe_coroutine(self.format_multi_selection, selected_options)

        kwargs = self._embed_kwargs(rendered)
        kwargs["view"] = self
        return kwargs

    async def select_value(
        self,
        value: str | Sequence[str],
        interaction: discord.Interaction[Any] | None = None,
    ) -> None:
        """Programmatically select option value(s) and update the displayed message."""
        async with self._lock:
            options = list(await discord.utils.maybe_coroutine(self.get_options))
            self.options = options
            valid = {opt.resolved_value for opt in options}

            requested = [value] if isinstance(value, str) else list(value)
            self.selected_values = [val for val in requested if val in valid][: self.max_values]
            self.update_controls(options)
            kwargs = await self.render_selection(self.selected_values, options)
            await self.update_message(interaction, **kwargs)

    async def on_select(
        self,
        interaction: discord.Interaction[Any],
        selected_values: list[str],
    ) -> None:
        """Handle dropdown selection changes. Override to add custom side effects."""
        await self.select_value(selected_values, interaction=interaction)

    async def start(
        self,
        destination: commands.Context[Any] | discord.Interaction[Any] | discord.abc.Messageable,
        *,
        ephemeral: bool = False,
        initial_value: str | None = None,
    ) -> discord.Message | None:
        """Send the initial message with the dropdown view to a context, interaction, or channel."""
        options = list(await discord.utils.maybe_coroutine(self.get_options))
        self.options = options
        self.selected_values = self._resolve_initial_values(
            options,
            initial_value=initial_value if initial_value is not None else self.default_value,
        )
        self.update_controls(options)
        kwargs = await self.render_selection(self.selected_values, options)

        if not self.should_attach_view(options):
            kwargs.pop("view", None)
            self.stop()
        elif not options:
            # Discord rejects sending a View containing a Select with 0 options.
            self.remove_item(self.select_menu)

        return await self.send_response(destination, ephemeral=ephemeral, **kwargs)

    @discord.ui.select(placeholder="Select an option...", row=0)
    async def select_menu(
        self,
        interaction: discord.Interaction[Any],
        select: discord.ui.Select[Any],
    ) -> None:
        await self.on_select(interaction, list(select.values))

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, row=1)
    async def stop_button(
        self,
        interaction: discord.Interaction[Any],
        button: discord.ui.Button[Any],
    ) -> None:
        await self.stop_view(interaction)


# endregion
