from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping, Sequence

import discord
from discord.ext import commands

from .embed import chunk_lines
from .pagination import EmbedPaginator

if TYPE_CHECKING:
    from bot import SewentyBot

# region Models & Helpers

DEFAULT_HELP_COLOR = discord.Color.blurple()
ERROR_HELP_COLOR = discord.Color.red()


@dataclass(frozen=True)
class HelpPage:
    """Data container representing a single paginated help embed."""

    title: str
    description: str | None = None
    fields: Sequence[tuple[str, str, bool]] = ()


def _format_cooldown(command: commands.Command[Any, ..., Any]) -> str | None:
    """Return a human-readable cooldown summary for a command, if configured."""
    cooldown = command.cooldown
    if cooldown is None:
        return None

    bucket_type = command._buckets.type
    scope = bucket_type.name if isinstance(bucket_type, commands.BucketType) else "custom"
    rate = int(cooldown.rate) if float(cooldown.rate).is_integer() else cooldown.rate
    per = int(cooldown.per) if float(cooldown.per).is_integer() else cooldown.per
    unit = "use" if rate == 1 else "uses"
    return f"{rate} {unit} / {per}s ({scope})"


# endregion


# region Help Paginator


class HelpPaginator(EmbedPaginator[HelpPage]):
    """Paginated embed view tailored for :class:`SewentyHelpCommand`."""

    def __init__(
        self,
        pages: Sequence[HelpPage],
        *,
        help_command: SewentyHelpCommand,
        timeout: float | None = 180.0,
        **kwargs: Any,
    ) -> None:
        self.help_command = help_command
        super().__init__(
            pages,
            per_page=1,
            timeout=timeout,
            author_id=help_command.context.author.id,
            embed_color=help_command.embed_color,
            ctx=help_command.context,
            **kwargs,
        )

    async def format_page(
        self,
        items: Sequence[HelpPage],
        page_index: int,
        total_pages: int,
    ) -> discord.Embed:
        page = items[0]
        embed = self.help_command._build_embed(title=page.title, description=page.description)
        for name, value, inline in page.fields:
            embed.add_field(name=name, value=value, inline=inline)
        return embed


# endregion


# region Help Command


class SewentyHelpCommand(commands.HelpCommand):
    """Custom paginated embed-based help command inheriting :class:`commands.HelpCommand`."""

    def __init__(
        self,
        *,
        embed_color: discord.Color | int = DEFAULT_HELP_COLOR,
        error_color: discord.Color | int = ERROR_HELP_COLOR,
        fields_per_page: int = 5,
        commands_per_page: int = 10,
        max_page_chars: int = 3800,
        paginator_timeout: float | None = 180.0,
        **options: Any,
    ) -> None:
        command_attrs = options.pop("command_attrs", {})
        command_attrs.setdefault("name", "help")
        command_attrs.setdefault("aliases", ["h", "commands"])
        command_attrs.setdefault("help", "Shows help for the bot, a category, or a command.")
        command_attrs.setdefault(
            "cooldown",
            commands.CooldownMapping.from_cooldown(2, 5.0, commands.BucketType.user),
        )

        super().__init__(command_attrs=command_attrs, **options)
        self.embed_color = embed_color
        self.error_color = error_color
        self.fields_per_page = max(1, min(fields_per_page, 25))
        self.commands_per_page = max(1, commands_per_page)
        self.max_page_chars = max(1024, max_page_chars)
        self.paginator_timeout = paginator_timeout

    def _build_embed(
        self,
        *,
        title: str,
        description: str | None = None,
        color: discord.Color | int | None = None,
    ) -> discord.Embed:
        ctx = self.context
        embed = discord.Embed(
            title=title,
            description=description,
            color=color if color is not None else self.embed_color,
            timestamp=discord.utils.utcnow(),
        )
        bot_user = ctx.bot.user
        if bot_user is not None:
            embed.set_author(name=bot_user.display_name, icon_url=bot_user.display_avatar.url)

        prefix = ctx.clean_prefix
        embed.set_footer(
            text=f"Requested by {ctx.author.display_name} • Use {prefix}help <command|category> for details",
            icon_url=ctx.author.display_avatar.url,
        )
        return embed

    def _format_command_line(self, command: commands.Command[Any, ..., Any]) -> str:
        prefix = self.context.clean_prefix
        desc = command.short_doc or "No description."
        suffix = " *(group)*" if isinstance(command, commands.Group) else ""
        return f"`{prefix}{command.qualified_name}`{suffix} — {desc}"

    def _build_chunked_fields(self, name: str, lines: Sequence[str]) -> list[tuple[str, str, bool]]:
        chunks = chunk_lines(lines, max_chars=1024)
        return [
            (name if idx == 0 else f"{name} (cont.)", chunk, False)
            for idx, chunk in enumerate(chunks)
        ]

    def _pack_fields_into_pages(
        self,
        *,
        title: str,
        description: str | None,
        fields: Sequence[tuple[str, str, bool]],
        max_fields: int | None = None,
    ) -> list[HelpPage]:
        if not fields:
            return [HelpPage(title=title, description=description, fields=())]

        field_limit = min(max_fields if max_fields is not None else self.fields_per_page, 25)
        base_chars = len(title) + len(description or "")

        pages: list[HelpPage] = []
        current_fields: list[tuple[str, str, bool]] = []
        current_chars = base_chars

        for field in fields:
            field_chars = len(field[0]) + len(field[1])
            would_exceed_fields = len(current_fields) >= field_limit
            would_exceed_chars = current_fields and (current_chars + field_chars > self.max_page_chars)

            if would_exceed_fields or would_exceed_chars:
                pages.append(HelpPage(title=title, description=description, fields=current_fields))
                current_fields = [field]
                current_chars = base_chars + field_chars
            else:
                current_fields.append(field)
                current_chars += field_chars

        if current_fields:
            pages.append(HelpPage(title=title, description=description, fields=current_fields))

        return pages

    def _build_command_batch_pages(
        self,
        *,
        title: str,
        description: str,
        field_label: str,
        commands_list: Sequence[commands.Command[Any, ..., Any]],
        empty_message: str,
        leading_fields: Sequence[tuple[str, str, bool]] = (),
        max_fields: int | None = None,
    ) -> list[HelpPage]:
        if not commands_list:
            return [
                HelpPage(
                    title=title,
                    description=description,
                    fields=[*leading_fields, (field_label, empty_message, False)],
                )
            ]

        pages: list[HelpPage] = []
        heading = f"{field_label} ({len(commands_list)})"
        for start in range(0, len(commands_list), self.commands_per_page):
            batch = commands_list[start : start + self.commands_per_page]
            lines = [self._format_command_line(cmd) for cmd in batch]
            cmd_fields = self._build_chunked_fields(heading, lines)
            pages.extend(
                self._pack_fields_into_pages(
                    title=title,
                    description=description,
                    fields=[*leading_fields, *cmd_fields],
                    max_fields=max_fields,
                )
            )
        return pages

    async def _send_pages(self, pages: Sequence[HelpPage]) -> None:
        paginator = HelpPaginator(
            pages,
            help_command=self,
            timeout=self.paginator_timeout,
        )
        await paginator.start(self.get_destination())

    async def send_bot_help(
        self,
        mapping: Mapping[commands.Cog | None, list[commands.Command[Any, ..., Any]]],
        /,
    ) -> None:
        bot: SewentyBot = self.context.bot  # type: ignore[assignment]
        prefix = self.context.clean_prefix

        intro_lines: list[str] = []
        if bot.description:
            intro_lines.append(bot.description)
        if hasattr(bot, "get_display_prefixes"):
            prefixes = await bot.get_display_prefixes(self.context.message)
            formatted_prefixes = ", ".join(f"`{p}`" for p in prefixes)
            intro_lines.append(f"**Prefixes:** {formatted_prefixes} (or mention me)")
        else:
            intro_lines.append(f"**Prefix:** `{prefix}`")

        description = "\n".join(intro_lines)
        fields: list[tuple[str, str, bool]] = []

        for cog, cog_commands in mapping.items():
            filtered = await self.filter_commands(cog_commands, sort=True)
            if not filtered:
                continue

            category_name = cog.qualified_name if cog is not None else "General"
            lines = [self._format_command_line(cmd) for cmd in filtered]
            fields.extend(self._build_chunked_fields(category_name, lines))

        if not fields:
            fields.append(("Commands", "No commands available to you here.", False))

        pages = self._pack_fields_into_pages(
            title="Command Help",
            description=description,
            fields=fields,
        )
        await self._send_pages(pages)

    async def send_cog_help(self, cog: commands.Cog, /) -> None:
        filtered = await self.filter_commands(cog.get_commands(), sort=True)
        pages = self._build_command_batch_pages(
            title=f"Category: {cog.qualified_name}",
            description=cog.description or "No category description provided.",
            field_label="Commands",
            commands_list=filtered,
            empty_message="No accessible commands in this category.",
        )
        await self._send_pages(pages)

    async def send_group_help(self, group: commands.Group[Any, ..., Any], /) -> None:
        signature = self.get_command_signature(group).strip()
        description = group.help or group.short_doc or "No description provided."
        full_description = f"```text\n{signature}\n```\n{description}"

        meta_fields: list[tuple[str, str, bool]] = []
        if group.aliases:
            meta_fields.append(("Aliases", ", ".join(f"`{a}`" for a in group.aliases), True))

        cooldown_text = _format_cooldown(group)
        if cooldown_text:
            meta_fields.append(("Cooldown", cooldown_text, True))

        filtered_subs = await self.filter_commands(group.commands, sort=True)
        pages = self._build_command_batch_pages(
            title=f"Group: {group.qualified_name}",
            description=full_description,
            field_label="Subcommands",
            commands_list=filtered_subs,
            empty_message="No accessible subcommands.",
            leading_fields=meta_fields,
            max_fields=max(self.fields_per_page, len(meta_fields) + 2) if filtered_subs else None,
        )
        await self._send_pages(pages)

    async def send_command_help(self, command: commands.Command[Any, ..., Any], /) -> None:
        signature = self.get_command_signature(command).strip()
        description = command.help or command.short_doc or "No description provided."
        embed = self._build_embed(
            title=f"Command: {command.qualified_name}",
            description=f"```text\n{signature}\n```\n{description}",
        )

        if command.aliases:
            embed.add_field(name="Aliases", value=", ".join(f"`{a}`" for a in command.aliases), inline=True)

        cooldown_text = _format_cooldown(command)
        if cooldown_text:
            embed.add_field(name="Cooldown", value=cooldown_text, inline=True)

        if command.cog is not None:
            embed.add_field(name="Category", value=command.cog.qualified_name, inline=True)

        await self.get_destination().send(embed=embed)

    async def command_not_found(self, string: str, /) -> str:
        return f"No command or category named `{string}` was found."

    async def subcommand_not_found(self, command: commands.Command[Any, ..., Any], string: str, /) -> str:
        if isinstance(command, commands.Group) and len(command.all_commands) > 0:
            return f"Command `{command.qualified_name}` has no subcommand named `{string}`."
        return f"Command `{command.qualified_name}` has no subcommands."

    async def send_error_message(self, error: str, /) -> None:
        embed = self._build_embed(title="Help Error", description=error, color=self.error_color)
        await self.get_destination().send(embed=embed)


# endregion
