from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable, Generic, Iterable, Sequence, TypeVar

import discord
from discord.ext import commands
from discord.utils import MISSING

from .embed import DEFAULT_EMBED_COLOR, chunk_lines, make_embed as _build_embed

# region Constants & Models

T = TypeVar("T")

DEFAULT_COMPONENT_COLOR = DEFAULT_EMBED_COLOR

MAX_SELECT_OPTIONS = 25
MAX_SELECT_LABEL_CHARS = 100
MAX_SELECT_VALUE_CHARS = 100
MAX_SELECT_DESCRIPTION_CHARS = 100
MAX_SELECT_PLACEHOLDER_CHARS = 150

MAX_LAYOUT_CHARS = 3500
MAX_LAYOUT_BODY_COMPONENTS = 28
MAX_TEXT_BLOCK_CHARS = 3000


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


@dataclass(frozen=True, slots=True)
class TextBlock:
    """Markdown text block rendered as a :class:`discord.ui.TextDisplay` inside a container."""

    content: str


@dataclass(frozen=True, slots=True)
class SectionBlock:
    """Text + thumbnail pair rendered as a :class:`discord.ui.Section` inside a container."""

    content: str
    image_url: str
    image_description: str | None = None
    spoiler: bool = False


LayoutBlock = TextBlock | SectionBlock


@dataclass(frozen=True, slots=True)
class LayoutPage:
    """A single rendered page inside a Components v2 :class:`discord.ui.Container`."""

    header: str | None = None
    blocks: tuple[LayoutBlock, ...] = ()
    accent_color: discord.Color | int = DEFAULT_COMPONENT_COLOR


def paginate_layout_blocks(
    *,
    header: str | None = None,
    blocks: Sequence[LayoutBlock],
    accent_color: discord.Color | int = DEFAULT_COMPONENT_COLOR,
    empty_fallback: str = "No data available.",
    max_chars: int = MAX_LAYOUT_CHARS,
    max_body_components: int = MAX_LAYOUT_BODY_COMPONENTS,
    max_text_block_chars: int = MAX_TEXT_BLOCK_CHARS,
) -> list[LayoutPage]:
    """Pack text and image-section blocks into pages within Discord LayoutView limits."""
    expanded: list[LayoutBlock] = []
    for block in blocks:
        if isinstance(block, TextBlock) and len(block.content) > max_text_block_chars:
            for chunk in chunk_lines(block.content.splitlines(), max_chars=max_text_block_chars):
                expanded.append(TextBlock(chunk))
        else:
            expanded.append(block)

    if not expanded:
        return [
            LayoutPage(
                header=header,
                blocks=(TextBlock(empty_fallback),),
                accent_color=accent_color,
            )
        ]

    pages: list[LayoutPage] = []
    current_blocks: list[LayoutBlock] = []
    current_header = header
    current_chars = len(current_header) if current_header else 0
    current_components = 0

    for block in expanded:
        sep_cost = 1 if current_blocks else 0
        block_components = 3 if isinstance(block, SectionBlock) else 1
        block_chars = len(block.content)

        if current_blocks and (
            current_chars + block_chars > max_chars
            or current_components + sep_cost + block_components > max_body_components
        ):
            pages.append(
                LayoutPage(
                    header=current_header,
                    blocks=tuple(current_blocks),
                    accent_color=accent_color,
                )
            )
            if header:
                first_line, *rest = header.split("\n", 1)
                current_header = f"{first_line} (cont.)\n{rest[0]}" if rest else f"{first_line} (cont.)"
            else:
                current_header = None
            current_blocks = [block]
            current_chars = (len(current_header) if current_header else 0) + block_chars
            current_components = block_components
        else:
            current_blocks.append(block)
            current_chars += block_chars
            current_components += sep_cost + block_components

    if current_blocks:
        pages.append(
            LayoutPage(
                header=current_header,
                blocks=tuple(current_blocks),
                accent_color=accent_color,
            )
        )

    return pages


def populate_layout_container(
    container: discord.ui.Container[Any],
    page: LayoutPage,
    *,
    separator_spacing: discord.SeparatorSpacing = discord.SeparatorSpacing.small,
) -> None:
    """Replace a container's children with the header and blocks from ``page``."""
    container.clear_items()
    container.accent_color = page.accent_color

    if page.header:
        container.add_item(discord.ui.TextDisplay(page.header))
        if page.blocks:
            container.add_item(discord.ui.Separator(spacing=separator_spacing))

    for idx, block in enumerate(page.blocks):
        if idx > 0:
            container.add_item(discord.ui.Separator(spacing=separator_spacing))
        if isinstance(block, SectionBlock):
            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(block.content),
                    accessory=discord.ui.Thumbnail(
                        block.image_url,
                        description=block.image_description,
                        spoiler=block.spoiler,
                    ),
                )
            )
        else:
            container.add_item(discord.ui.TextDisplay(block.content))


# endregion


# region Callback Items


class CallbackButton(discord.ui.Button[Any]):
    """Reusable button delegating clicks to a supplied sync or async callback."""

    def __init__(
        self,
        handler: Callable[[discord.Interaction[Any]], Any],
        *,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        label: str | None = None,
        disabled: bool = False,
        custom_id: str | None = None,
        url: str | None = None,
        emoji: str | discord.Emoji | discord.PartialEmoji | None = None,
        row: int | None = None,
        id: int | None = None,
    ) -> None:
        super().__init__(
            style=style,
            label=label,
            disabled=disabled,
            custom_id=custom_id,
            url=url,
            emoji=emoji,
            row=row,
            id=id,
        )
        self._handler = handler

    async def callback(self, interaction: discord.Interaction[Any]) -> None:
        await discord.utils.maybe_coroutine(self._handler, interaction)


class CallbackSelect(discord.ui.Select[Any]):
    """Reusable string select delegating value changes to a supplied sync or async callback."""

    def __init__(
        self,
        handler: Callable[[discord.Interaction[Any], list[str]], Any],
        *,
        custom_id: str = MISSING,
        placeholder: str | None = None,
        min_values: int = 1,
        max_values: int = 1,
        options: list[discord.SelectOption] = MISSING,
        disabled: bool = False,
        row: int | None = None,
        id: int | None = None,
    ) -> None:
        super().__init__(
            custom_id=custom_id,
            placeholder=placeholder,
            min_values=min_values,
            max_values=max_values,
            options=options,
            disabled=disabled,
            row=row,
            id=id,
        )
        self._handler = handler

    async def callback(self, interaction: discord.Interaction[Any]) -> None:
        await discord.utils.maybe_coroutine(self._handler, interaction, list(self.values))


# endregion


# region Base Views


class _ViewLifecycleMixin:
    """Shared authorization, messaging, locking, and timeout handling for v1 and v2 views."""

    ctx: commands.Context[Any] | None
    message: discord.Message | None
    restrict_to_author: bool
    allowed_user_ids: set[int]
    delete_on_timeout: bool
    _lock: asyncio.Lock

    def _init_lifecycle(
        self,
        *,
        author_id: int | None = None,
        allowed_user_ids: Iterable[int] | None = None,
        restrict_to_author: bool = True,
        delete_on_timeout: bool = False,
        ctx: commands.Context[Any] | None = None,
    ) -> None:
        self.ctx = ctx
        self.message = None
        self.restrict_to_author = restrict_to_author
        self.allowed_user_ids = set(allowed_user_ids) if allowed_user_ids is not None else set()
        if author_id is not None:
            self.allowed_user_ids.add(author_id)
        if self.restrict_to_author and not self.allowed_user_ids and ctx is not None:
            self.allowed_user_ids.add(ctx.author.id)
        self.delete_on_timeout = delete_on_timeout
        self._lock = asyncio.Lock()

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

    def _disable_items(self) -> None:
        """Disable all interactive child items, including nested items inside containers/rows."""
        walk = getattr(self, "walk_children", None)
        children = walk() if callable(walk) else getattr(self, "children", ())
        for child in children:
            if hasattr(child, "disabled"):
                child.disabled = True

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
        self.stop()  # type: ignore[attr-defined]
        self._disable_items()

        is_layout = getattr(self, "_is_layout", lambda: False)()
        view_arg = None if (remove_view and not is_layout) else self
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
        async with self._lock:
            if self.delete_on_timeout and self.message is not None:
                try:
                    await self.message.delete()
                except discord.HTTPException:
                    pass
                return

            self._disable_items()

            if self.message is not None:
                try:
                    await self.message.edit(view=self)  # type: ignore[arg-type]
                except discord.HTTPException:
                    pass


class BaseView(_ViewLifecycleMixin, discord.ui.View):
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
        self._init_lifecycle(
            author_id=author_id,
            allowed_user_ids=allowed_user_ids,
            restrict_to_author=restrict_to_author,
            delete_on_timeout=delete_on_timeout,
            ctx=ctx,
        )
        self.title: str | None = title
        self.description: str | None = description
        self.embed_color: discord.Color | int = embed_color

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


class BaseLayoutView(_ViewLifecycleMixin, discord.ui.LayoutView):
    """Reusable base :class:`discord.ui.LayoutView` with authorization, timeout, and messaging."""

    def __init__(
        self,
        *,
        timeout: float | None = 180.0,
        author_id: int | None = None,
        allowed_user_ids: Iterable[int] | None = None,
        restrict_to_author: bool = True,
        delete_on_timeout: bool = False,
        ctx: commands.Context[Any] | None = None,
    ) -> None:
        super().__init__(timeout=timeout)
        self._init_lifecycle(
            author_id=author_id,
            allowed_user_ids=allowed_user_ids,
            restrict_to_author=restrict_to_author,
            delete_on_timeout=delete_on_timeout,
            ctx=ctx,
        )

    async def start(
        self,
        destination: commands.Context[Any] | discord.Interaction[Any] | discord.abc.Messageable,
        *,
        ephemeral: bool = False,
    ) -> discord.Message | None:
        """Send this Components v2 layout view and record ``self.message``."""
        return await self.send_response(destination, ephemeral=ephemeral, view=self)


# endregion


# region Dropdown Mixin & Views


class _DropdownMixin(Generic[T]):
    """Shared option normalization, selection state, and select synchronization."""

    options: list[DropdownOption[T]]
    placeholder: str
    min_values: int
    max_values: int
    default_value: str | None
    auto_select_first: bool
    mark_selected_default: bool
    hide_controls_if_single_option: bool
    show_stop_button: bool
    empty_message: str
    selected_values: list[str]

    def _init_dropdown_state(
        self,
        options: Iterable[DropdownOption[T] | discord.SelectOption],
        *,
        placeholder: str,
        min_values: int,
        max_values: int,
        default_value: str | None,
        auto_select_first: bool,
        mark_selected_default: bool,
        hide_controls_if_single_option: bool,
        show_stop_button: bool,
        empty_message: str,
    ) -> None:
        if min_values < 0:
            raise ValueError("min_values must be at least 0.")
        if max_values < 1:
            raise ValueError("max_values must be at least 1.")
        if min_values > max_values:
            raise ValueError("min_values cannot exceed max_values.")

        self.options = self._normalize_options(options)
        self.placeholder = _truncate(placeholder, MAX_SELECT_PLACEHOLDER_CHARS)
        self.min_values = min_values
        self.max_values = max_values
        self.default_value = default_value
        self.auto_select_first = auto_select_first
        self.mark_selected_default = mark_selected_default
        self.hide_controls_if_single_option = hide_controls_if_single_option
        self.show_stop_button = show_stop_button
        self.empty_message = empty_message
        self.selected_values = self._resolve_initial_values(self.options, initial_value=default_value)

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

    def get_selected_options(
        self,
        options: Sequence[DropdownOption[T]] | None = None,
    ) -> list[DropdownOption[T]]:
        """Return the :class:`DropdownOption` objects matching ``self.selected_values``."""
        pool = self.options if options is None else options
        by_value = {opt.resolved_value: opt for opt in pool}
        return [by_value[val] for val in self.selected_values if val in by_value]

    def _sync_select_menu(
        self,
        select_menu: discord.ui.Select[Any],
        options: Sequence[DropdownOption[T]] | None = None,
    ) -> None:
        pool = self.options if options is None else options
        if not pool:
            select_menu.options = []
            select_menu.disabled = True
            return

        selected_set = set(self.selected_values)
        select_menu.options = [
            opt.to_select_option(
                default=(opt.resolved_value in selected_set) if self.mark_selected_default else None
            )
            for opt in pool
        ]
        count = len(pool)
        clamped_max = min(self.max_values, count)
        clamped_min = min(self.min_values, clamped_max)
        select_menu.min_values = clamped_min
        select_menu.max_values = clamped_max
        select_menu.disabled = False

    def _has_dropdown_controls(self, options: Sequence[DropdownOption[T]] | None = None) -> bool:
        pool = self.options if options is None else options
        if not pool:
            return False
        if len(pool) <= 1 and self.hide_controls_if_single_option:
            return False
        return True

    def _apply_selected_values(
        self,
        value: str | Sequence[str],
        options: Sequence[DropdownOption[T]],
    ) -> None:
        valid = {opt.resolved_value for opt in options}
        requested = [value] if isinstance(value, str) else list(value)
        self.selected_values = [val for val in requested if val in valid][: self.max_values]


class DropdownView(BaseView, _DropdownMixin[T]):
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
        self._init_dropdown_state(
            options,
            placeholder=placeholder,
            min_values=min_values,
            max_values=max_values,
            default_value=default_value,
            auto_select_first=auto_select_first,
            mark_selected_default=mark_selected_default,
            hide_controls_if_single_option=hide_controls_if_single_option,
            show_stop_button=show_stop_button,
            empty_message=empty_message,
        )
        self._option_renderer: Callable[[DropdownOption[T]], discord.Embed | Sequence[discord.Embed]] | None = (
            option_renderer
        )

        self.select_menu.placeholder = self.placeholder
        self.select_menu.row = select_row
        self.stop_button.style = stop_style
        self.stop_button.emoji = stop_emoji

        if not self.show_stop_button:
            self.remove_item(self.stop_button)
        else:
            self.stop_button.row = stop_row

        self.update_controls(self.options)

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

    def update_controls(self, options: Sequence[DropdownOption[T]] | None = None) -> None:
        """Synchronize ``select_menu`` options, min/max bounds, and default markers."""
        self._sync_select_menu(self.select_menu, options)

    def should_attach_view(self, options: Sequence[DropdownOption[T]] | None = None) -> bool:
        """Return whether the interactive view should be attached when starting."""
        return self._has_dropdown_controls(options) or self.show_stop_button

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
            self._apply_selected_values(value, options)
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


class DropdownLayoutView(BaseLayoutView, _DropdownMixin[T]):
    """Reusable Components v2 :class:`discord.ui.LayoutView` with a container, dropdown, and pagination.

    Each :class:`DropdownOption` ``data`` may be a :class:`LayoutPage`, sequence of
    :class:`LayoutPage` objects, :class:`TextBlock` / :class:`SectionBlock`, sequence of blocks,
    plain string, or custom value rendered via ``option_renderer`` / :meth:`format_option`.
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
        hide_pagination_if_single_page: bool = True,
        show_page_indicator: bool = True,
        show_first_last_buttons: bool = False,
        show_stop_button: bool = False,
        empty_message: str = "Nothing to display.",
        accent_color: discord.Color | int = DEFAULT_COMPONENT_COLOR,
        option_renderer: Callable[[DropdownOption[T]], LayoutPage | Sequence[LayoutPage]] | None = None,
        nav_style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        stop_style: discord.ButtonStyle = discord.ButtonStyle.danger,
        first_emoji: str | discord.Emoji | discord.PartialEmoji | None = "⏮️",
        prev_emoji: str | discord.Emoji | discord.PartialEmoji | None = "◀️",
        next_emoji: str | discord.Emoji | discord.PartialEmoji | None = "▶️",
        last_emoji: str | discord.Emoji | discord.PartialEmoji | None = "⏭️",
        stop_emoji: str | discord.Emoji | discord.PartialEmoji | None = "⏹️",
        timeout: float | None = 180.0,
        author_id: int | None = None,
        allowed_user_ids: Iterable[int] | None = None,
        restrict_to_author: bool = True,
        delete_on_timeout: bool = False,
        ctx: commands.Context[Any] | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout,
            author_id=author_id,
            allowed_user_ids=allowed_user_ids,
            restrict_to_author=restrict_to_author,
            delete_on_timeout=delete_on_timeout,
            ctx=ctx,
        )
        self._base_timeout: float | None = timeout
        self._init_dropdown_state(
            options,
            placeholder=placeholder,
            min_values=min_values,
            max_values=max_values,
            default_value=default_value,
            auto_select_first=auto_select_first,
            mark_selected_default=mark_selected_default,
            hide_controls_if_single_option=hide_controls_if_single_option,
            show_stop_button=show_stop_button,
            empty_message=empty_message,
        )
        self.hide_pagination_if_single_page: bool = hide_pagination_if_single_page
        self.show_page_indicator: bool = show_page_indicator
        self.show_first_last_buttons: bool = show_first_last_buttons
        self.accent_color: discord.Color | int = accent_color
        self._option_renderer: Callable[[DropdownOption[T]], LayoutPage | Sequence[LayoutPage]] | None = (
            option_renderer
        )
        self.current_page: int = 0
        self._pages: list[LayoutPage] = []

        self.container: discord.ui.Container[Any] = discord.ui.Container(accent_color=accent_color)
        self.select_menu = CallbackSelect(self.on_select, placeholder=self.placeholder)
        self.first_page_button = CallbackButton(self._on_first_page, style=nav_style, emoji=first_emoji)
        self.prev_page_button = CallbackButton(self._on_prev_page, style=nav_style, emoji=prev_emoji)
        self.page_indicator = CallbackButton(
            self._on_page_indicator,
            style=nav_style,
            label="1 / 1",
            disabled=True,
        )
        self.next_page_button = CallbackButton(self._on_next_page, style=nav_style, emoji=next_emoji)
        self.last_page_button = CallbackButton(self._on_last_page, style=nav_style, emoji=last_emoji)
        self.stop_button = CallbackButton(self._on_stop, style=stop_style, emoji=stop_emoji)

        self._pages = self._sync_pages_from_data(self.options)
        self._sync_layout(self.options, self._pages)

    @staticmethod
    def _coerce_pages(
        rendered: LayoutPage | Sequence[LayoutPage],
        fallback_page: LayoutPage,
    ) -> list[LayoutPage]:
        if isinstance(rendered, LayoutPage):
            return [rendered]
        pages = [item for item in rendered if isinstance(item, LayoutPage)]
        return pages if pages else [fallback_page]

    def _empty_page(self) -> LayoutPage:
        return LayoutPage(blocks=(TextBlock(self.empty_message),), accent_color=self.accent_color)

    def _data_to_pages(self, option: DropdownOption[T]) -> list[LayoutPage] | None:
        data = option.data
        if isinstance(data, LayoutPage):
            return [data]
        if isinstance(data, (TextBlock, SectionBlock)):
            return [
                LayoutPage(
                    header=f"## {option.label}",
                    blocks=(data,),
                    accent_color=self.accent_color,
                )
            ]
        if isinstance(data, Sequence) and not isinstance(data, (str, bytes)):
            if data and all(isinstance(item, LayoutPage) for item in data):
                return list(data)  # type: ignore[arg-type]
            blocks = [item for item in data if isinstance(item, (TextBlock, SectionBlock))]
            if blocks:
                return paginate_layout_blocks(
                    header=f"## {option.label}",
                    blocks=blocks,
                    accent_color=self.accent_color,
                    empty_fallback=self.empty_message,
                )
        return None

    def _sync_pages_from_data(self, options: Sequence[DropdownOption[T]]) -> list[LayoutPage]:
        selected = self.get_selected_options(options)
        if not selected:
            return [self._empty_page()]
        if len(selected) == 1:
            pages = self._data_to_pages(selected[0])
            if pages is not None:
                return pages
            body = (
                str(selected[0].data)
                if selected[0].data is not None
                else (selected[0].description or self.empty_message)
            )
            return paginate_layout_blocks(
                header=f"## {selected[0].label}",
                blocks=[TextBlock(body)],
                accent_color=self.accent_color,
                empty_fallback=self.empty_message,
            )
        lines = [
            f"• **{opt.label}**" + (f" — {opt.description}" if opt.description else "")
            for opt in selected
        ]
        return paginate_layout_blocks(
            blocks=[TextBlock("\n".join(lines))],
            accent_color=self.accent_color,
            empty_fallback=self.empty_message,
        )

    async def format_empty(self) -> LayoutPage:
        """Build the page shown when there are no options or no selection."""
        return self._empty_page()

    async def format_option(
        self,
        option: DropdownOption[T],
    ) -> LayoutPage | Sequence[LayoutPage]:
        """Build page(s) for a single selected option. Override in subclasses for custom layouts."""
        if self._option_renderer is not None:
            return await discord.utils.maybe_coroutine(self._option_renderer, option)

        pages = self._data_to_pages(option)
        if pages is not None:
            return pages

        body = str(option.data) if option.data is not None else (option.description or self.empty_message)
        return paginate_layout_blocks(
            header=f"## {option.label}",
            blocks=[TextBlock(body)],
            accent_color=self.accent_color,
            empty_fallback=self.empty_message,
        )

    async def format_multi_selection(
        self,
        options: Sequence[DropdownOption[T]],
    ) -> LayoutPage | Sequence[LayoutPage]:
        """Build page(s) when multiple options are selected. Override in subclasses if needed."""
        if len(options) == 1:
            return await discord.utils.maybe_coroutine(self.format_option, options[0])

        lines = [
            f"• **{opt.label}**" + (f" — {opt.description}" if opt.description else "")
            for opt in options
        ]
        return paginate_layout_blocks(
            blocks=[TextBlock("\n".join(lines))],
            accent_color=self.accent_color,
            empty_fallback=self.empty_message,
        )

    async def _resolve_pages(
        self,
        options: Sequence[DropdownOption[T]],
    ) -> list[LayoutPage]:
        selected_options = self.get_selected_options(options)
        empty_page = await discord.utils.maybe_coroutine(self.format_empty)
        if not selected_options:
            return [empty_page]
        if len(selected_options) == 1:
            rendered = await discord.utils.maybe_coroutine(self.format_option, selected_options[0])
        else:
            rendered = await discord.utils.maybe_coroutine(self.format_multi_selection, selected_options)
        return self._coerce_pages(rendered, empty_page)

    def _is_multipage(
        self,
        options: Sequence[DropdownOption[T]],
        current_pages: Sequence[LayoutPage],
    ) -> bool:
        if not self.hide_pagination_if_single_page:
            return True
        if len(current_pages) > 1:
            return True
        return any(
            isinstance(opt.data, Sequence)
            and not isinstance(opt.data, (str, bytes))
            and len(opt.data) > 1
            and all(isinstance(item, LayoutPage) for item in opt.data)
            for opt in options
        )

    def _sync_layout(
        self,
        options: Sequence[DropdownOption[T]],
        pages: Sequence[LayoutPage],
        *,
        disable_controls: bool = False,
    ) -> None:
        total_pages = max(1, len(pages))
        self.current_page = max(0, min(self.current_page, total_pages - 1))

        if pages:
            populate_layout_container(self.container, pages[self.current_page])

        show_dropdown = self._has_dropdown_controls(options)
        show_pagination = self._is_multipage(options, pages)
        show_stop = self.show_stop_button

        if show_dropdown:
            self._sync_select_menu(self.select_menu, options)
            if disable_controls:
                self.select_menu.disabled = True

        single_page = total_pages <= 1
        at_start = self.current_page <= 0
        at_end = self.current_page >= total_pages - 1

        self.first_page_button.disabled = disable_controls or single_page or at_start
        self.prev_page_button.disabled = disable_controls or single_page or at_start
        self.next_page_button.disabled = disable_controls or single_page or at_end
        self.last_page_button.disabled = disable_controls or single_page or at_end
        self.page_indicator.label = f"{self.current_page + 1} / {total_pages}"
        self.page_indicator.disabled = True
        self.stop_button.disabled = disable_controls

        self.clear_items()
        self.add_item(self.container)

        if show_dropdown:
            self.add_item(discord.ui.ActionRow(self.select_menu))

        nav_items: list[discord.ui.Item[Any]] = []
        if show_pagination:
            if self.show_first_last_buttons:
                nav_items.append(self.first_page_button)
            nav_items.append(self.prev_page_button)
            if self.show_page_indicator:
                nav_items.append(self.page_indicator)
            nav_items.append(self.next_page_button)
            if self.show_first_last_buttons:
                nav_items.append(self.last_page_button)

        stop_row: discord.ui.ActionRow[Any] | None = None
        if show_stop:
            if nav_items and len(nav_items) < 5:
                nav_items.append(self.stop_button)
            else:
                stop_row = discord.ui.ActionRow(self.stop_button)

        if nav_items:
            self.add_item(discord.ui.ActionRow(*nav_items))
        if stop_row is not None:
            self.add_item(stop_row)

        has_controls = show_dropdown or show_pagination or show_stop
        self.timeout = self._base_timeout if has_controls else None

    def set_options(
        self,
        options: Iterable[DropdownOption[T] | discord.SelectOption],
        *,
        selected_values: Sequence[str] | None = None,
    ) -> None:
        """Replace current dropdown options and synchronize container and controls."""
        self.options = self._normalize_options(options)
        if selected_values is not None:
            valid = {opt.resolved_value for opt in self.options}
            self.selected_values = [val for val in selected_values if val in valid][: self.max_values]
        else:
            self.selected_values = self._resolve_initial_values(self.options, initial_value=self.default_value)
        self.current_page = 0
        self._pages = self._sync_pages_from_data(self.options)
        self._sync_layout(self.options, self._pages)

    async def select_value(
        self,
        value: str | Sequence[str],
        interaction: discord.Interaction[Any] | None = None,
    ) -> None:
        """Programmatically select option value(s), reset to page 1, and update the message."""
        async with self._lock:
            options = list(await discord.utils.maybe_coroutine(self.get_options))
            self.options = options
            self._apply_selected_values(value, options)
            self.current_page = 0
            self._pages = await self._resolve_pages(options)
            self._sync_layout(options, self._pages)
            await self.update_message(interaction, view=self)

    async def go_to_page(
        self,
        page_index: int,
        interaction: discord.Interaction[Any] | None = None,
    ) -> None:
        """Navigate to ``page_index`` within the active selection and update the message."""
        async with self._lock:
            if not self._pages:
                self._pages = await self._resolve_pages(self.options)
            self.current_page = max(0, min(page_index, max(1, len(self._pages)) - 1))
            self._sync_layout(self.options, self._pages)
            await self.update_message(interaction, view=self)

    async def on_select(
        self,
        interaction: discord.Interaction[Any],
        selected_values: list[str],
    ) -> None:
        """Handle dropdown selection changes. Override to add custom side effects."""
        await self.select_value(selected_values, interaction=interaction)

    async def _on_first_page(self, interaction: discord.Interaction[Any]) -> None:
        await self.go_to_page(0, interaction)

    async def _on_prev_page(self, interaction: discord.Interaction[Any]) -> None:
        await self.go_to_page(self.current_page - 1, interaction)

    async def _on_page_indicator(self, interaction: discord.Interaction[Any]) -> None:
        pass

    async def _on_next_page(self, interaction: discord.Interaction[Any]) -> None:
        await self.go_to_page(self.current_page + 1, interaction)

    async def _on_last_page(self, interaction: discord.Interaction[Any]) -> None:
        await self.go_to_page(max(0, len(self._pages) - 1), interaction)

    async def _on_stop(self, interaction: discord.Interaction[Any]) -> None:
        async with self._lock:
            await self.stop_view(interaction)

    async def start(
        self,
        destination: commands.Context[Any] | discord.Interaction[Any] | discord.abc.Messageable,
        *,
        ephemeral: bool = False,
        initial_value: str | None = None,
    ) -> discord.Message | None:
        """Send the initial Components v2 layout message to a context, interaction, or channel."""
        options = list(await discord.utils.maybe_coroutine(self.get_options))
        self.options = options
        self.selected_values = self._resolve_initial_values(
            options,
            initial_value=initial_value if initial_value is not None else self.default_value,
        )
        self.current_page = 0
        self._pages = await self._resolve_pages(options)
        self._sync_layout(options, self._pages)

        if not self.is_dispatchable():
            self.stop()

        return await self.send_response(destination, ephemeral=ephemeral, view=self)


class PaginatedLayoutView(DropdownLayoutView[Sequence[LayoutPage]]):
    """Reusable paginated Components v2 :class:`discord.ui.LayoutView` without a dropdown."""

    def __init__(
        self,
        pages: Sequence[LayoutPage],
        *,
        initial_page: int = 0,
        **kwargs: Any,
    ) -> None:
        page_tuple = tuple(pages)
        option = DropdownOption(label="Pages", value="pages", data=page_tuple)
        kwargs.setdefault("hide_controls_if_single_option", True)
        super().__init__([option], **kwargs)
        if page_tuple and initial_page != 0:
            self.current_page = max(0, min(initial_page, len(page_tuple) - 1))
            self._sync_layout(self.options, self._pages)


# endregion
