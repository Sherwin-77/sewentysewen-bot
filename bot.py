from __future__ import annotations

from datetime import datetime, timedelta
from os import getenv
from pathlib import Path
from typing import Any, Iterable

import aiohttp
import discord
from discord.ext import commands
from discord.utils import MISSING

from utils.embed import make_embed as _build_embed
from utils.help import SewentyHelpCommand
from utils.logger import get_logger
from utils.user_agent import UserAgentManager

# region Helpers & Custom Context

DEFAULT_COGS_DIR = Path(__file__).resolve().parent / "cogs"

_STATIC_ERROR_MESSAGES: tuple[tuple[type[commands.CommandError], str, str], ...] = (
    (
        commands.MaxConcurrencyReached,
        "Command Busy",
        "This command is already running at maximum concurrency. Please wait a moment.",
    ),
    (commands.DisabledCommand, "Error", "This command is currently disabled."),
    (commands.NoPrivateMessage, "Error", "This command can only be used inside a server."),
    (commands.PrivateMessageOnly, "Error", "This command can only be used in direct messages."),
    (commands.NotOwner, "Error", "Only the bot owner can run this command."),
    (commands.CheckFailure, "Error", "You do not meet the requirements to run this command."),
)


def _format_permissions(permissions: Iterable[str]) -> str:
    """Convert permission identifiers into readable title-cased names."""
    return ", ".join(perm.replace("_", " ").title() for perm in permissions)


class SewentyContext(commands.Context["SewentyBot"]):
    """Custom command context providing consistent embed helpers."""

    def __init__(self, **attrs: Any) -> None:
        super().__init__(**attrs)
        self.handled: bool = False

    def make_embed(
        self,
        *,
        title: str | None = None,
        description: str | None = None,
        color: discord.Color | int = discord.Color.blurple(),
    ) -> discord.Embed:
        return _build_embed(
            bot_user=self.bot.user,
            title=title,
            description=description,
            color=color,
        )

    async def send_embed(
        self,
        *,
        title: str | None = None,
        description: str | None = None,
        color: discord.Color | int = discord.Color.blurple(),
        ephemeral: bool = False,
        **kwargs: Any,
    ) -> discord.Message:
        embed = self.make_embed(title=title, description=description, color=color)
        if self.interaction is not None:
            return await self.send(embed=embed, ephemeral=ephemeral, **kwargs)
        return await self.send(embed=embed, **kwargs)

    async def success(
        self, description: str, *, title: str = "Success", **kwargs: Any
    ) -> discord.Message:
        return await self.send_embed(
            title=title, description=description, color=discord.Color.green(), **kwargs
        )

    async def error(
        self,
        description: str,
        *,
        title: str = "Error",
        ephemeral: bool = True,
        **kwargs: Any,
    ) -> discord.Message:
        return await self.send_embed(
            title=title,
            description=description,
            color=discord.Color.red(),
            ephemeral=ephemeral,
            **kwargs,
        )

    async def info(
        self, description: str, *, title: str | None = None, **kwargs: Any
    ) -> discord.Message:
        return await self.send_embed(
            title=title,
            description=description,
            color=discord.Color.blurple(),
            **kwargs,
        )


# endregion


class SewentyBot(commands.Bot):
    """Customized :class:`commands.Bot` subclass with help, prefix, cooldown, logging, and lifecycle support."""

    # region Initialization & Configuration

    def __init__(
        self,
        *,
        default_prefixes: Iterable[str] | str | None = None,
        allow_mention_prefix: bool = True,
        global_cooldown: tuple[float, float] | None = MISSING,
        bypass_owner_cooldown: bool = True,
        cogs_dir: str | Path | None = DEFAULT_COGS_DIR,
        load_jishaku: bool = True,
        sync_commands_on_startup: bool = False,
        **options: Any,
    ) -> None:
        self.logger = get_logger("bot")
        self.start_time: datetime = discord.utils.utcnow()
        self.session: aiohttp.ClientSession = MISSING
        self.ua_manager: UserAgentManager = UserAgentManager()
        self._ready_once: bool = False

        self.default_prefixes: list[str] = self._parse_prefixes(default_prefixes)
        self.allow_mention_prefix: bool = allow_mention_prefix

        self.bypass_owner_cooldown: bool = bypass_owner_cooldown
        self.global_cooldown: commands.CooldownMapping[discord.Message] | None = None
        cooldown_spec = self._resolve_cooldown_spec(global_cooldown)
        if cooldown_spec is not None:
            rate, per = cooldown_spec
            self.set_global_cooldown(rate, per)

        self.cogs_dir: Path | None = Path(cogs_dir) if cogs_dir is not None else None
        self.load_jishaku: bool = load_jishaku
        self.sync_commands_on_startup: bool = sync_commands_on_startup

        options.setdefault("intents", self.default_intents())
        options.setdefault("member_cache_flags", discord.MemberCacheFlags.none())
        options.setdefault("allowed_mentions", self.default_allowed_mentions())
        options.setdefault("case_insensitive", True)
        options.setdefault("strip_after_prefix", True)
        options.setdefault(
            "activity",
            discord.Activity(
                type=discord.ActivityType.listening,
                name=f"Eeping",
            ),
        )

        self._explicit_owner_config: bool = (
            "owner_id" in options or "owner_ids" in options
        )

        if "help_command" not in options:
            options["help_command"] = SewentyHelpCommand()

        command_prefix = options.pop("command_prefix", self.resolve_prefix)
        super().__init__(command_prefix=command_prefix, **options)

        self.add_check(self._global_cooldown_check, call_once=True)

    @staticmethod
    def default_intents() -> discord.Intents:
        intents = discord.Intents.all()
        # Nothing reads member lists or statuses, and caching them costs the most memory.
        intents.members = False
        intents.presences = False
        return intents

    @staticmethod
    def default_allowed_mentions() -> discord.AllowedMentions:
        return discord.AllowedMentions(
            everyone=False, roles=False, users=True, replied_user=False
        )

    @staticmethod
    def _parse_prefixes(prefixes: Iterable[str] | str | None) -> list[str]:
        if prefixes is None:
            raw = getenv("BOT_PREFIX", "s!")
            parsed = [p.strip() for p in raw.split(",") if p.strip()]
        elif isinstance(prefixes, str):
            parsed = [prefixes] if prefixes else []
        else:
            parsed = [str(p) for p in prefixes if str(p)]

        if not parsed:
            return ["!"]
        # Sort longest prefixes first so longer prefixes (e.g. "!?") match before shorter ones ("!").
        return sorted(dict.fromkeys(parsed), key=len, reverse=True)

    @staticmethod
    def _parse_owner_ids() -> set[int]:
        raw = getenv("BOT_OWNER_IDS", "")
        owner_ids: set[int] = set()
        for item in raw.split(","):
            item = item.strip()
            if item.isdigit():
                owner_ids.add(int(item))
        return owner_ids

    @staticmethod
    def _resolve_cooldown_spec(
        global_cooldown: tuple[float, float] | None,
    ) -> tuple[float, float] | None:
        if global_cooldown is not MISSING:
            return global_cooldown

        raw_rate = getenv("BOT_COOLDOWN_RATE", "3")
        raw_per = getenv("BOT_COOLDOWN_PER", "5.0")
        try:
            rate = float(raw_rate)
            per = float(raw_per)
        except ValueError:
            return (3.0, 5.0)

        if rate <= 0 or per <= 0:
            return None
        return (rate, per)

    # endregion

    # region Prefix & Global Cooldown

    @property
    def uptime(self) -> timedelta:
        """Elapsed time since the bot instance was initialized or started."""
        return discord.utils.utcnow() - self.start_time

    def set_global_cooldown(
        self,
        rate: float | None,
        per: float | None,
        bucket: commands.BucketType = commands.BucketType.user,
    ) -> None:
        """Configure or disable the global command cooldown."""
        if rate is None or per is None or rate <= 0 or per <= 0:
            self.global_cooldown = None
            return
        self.global_cooldown = commands.CooldownMapping.from_cooldown(rate, per, bucket)

    async def get_display_prefixes(self, message: discord.Message) -> list[str]:
        """Return human-readable text prefixes applicable to a message."""
        return list(self.default_prefixes)


    async def resolve_prefix(
        self, bot: commands.Bot, message: discord.Message
    ) -> list[str]:
        """Dynamic prefix callable supporting per-guild prefixes and bot mentions."""
        prefixes = await self.get_display_prefixes(message)
        if self.allow_mention_prefix:
            return commands.when_mentioned_or(*prefixes)(bot, message)
        return prefixes

    async def _global_cooldown_check(self, ctx: commands.Context[Any]) -> bool:
        """Enforce global command rate limiting once per actual command invocation."""
        if self.global_cooldown is None:
            return True

        if self.bypass_owner_cooldown and await self.is_owner(ctx.author):
            return True

        bucket = self.global_cooldown.get_bucket(ctx.message)
        if bucket is None:
            return True

        retry_after = bucket.update_rate_limit()
        if retry_after:
            raise commands.CommandOnCooldown(
                bucket, retry_after, self.global_cooldown.type
            )
        return True

    # endregion

    # region Extensions & Owner Resolution

    async def get_context(
        self,
        origin: discord.Message | discord.Interaction[Any],
        /,
        *,
        cls: type[commands.Context[Any]] | None = None,
    ) -> Any:
        return await super().get_context(origin, cls=cls or SewentyContext)

    async def load_default_extensions(self) -> None:
        """Load built-in tooling (jishaku) and all cog modules under :attr:`cogs_dir`."""
        if self.load_jishaku:
            try:
                await self.load_extension("jishaku")
                self.logger.info("Loaded extension: jishaku")
            except commands.ExtensionAlreadyLoaded:
                pass
            except commands.ExtensionError as exc:
                self.logger.warning("Could not load jishaku: %s", exc)

        if self.cogs_dir is None or not self.cogs_dir.is_dir():
            return

        package_name = self.cogs_dir.name
        for file_path in sorted(self.cogs_dir.glob("*.py")):
            if file_path.name.startswith("_"):
                continue
            ext_name = f"{package_name}.{file_path.stem}"
            try:
                await self.load_extension(ext_name)
                self.logger.info("Loaded extension: %s", ext_name)
            except commands.ExtensionError:
                self.logger.exception("Failed to load extension: %s", ext_name)

    async def _resolve_owner_ids(self) -> None:
        """Populate ``owner_ids`` from Discord application info first, then ``BOT_OWNER_IDS``."""
        if self._explicit_owner_config:
            return

        owner_ids: set[int] = set()
        app = self.application
        if app is None:
            try:
                app = await self.application_info()
            except discord.HTTPException as exc:
                self.logger.warning(
                    "Failed to fetch application info for owner IDs: %s", exc
                )

        if app is not None:
            if app.team is not None:
                # If the bot is part of a team, add all team admins and developers as owners.
                owner_ids.update(
                    member.id
                    for member in app.team.members
                    if member.role
                    in (
                        discord.TeamMemberRole.admin,
                        discord.TeamMemberRole.developer,
                    )
                )
            elif app.owner is not None:
                # Otherwise, add single app owner.
                owner_ids.add(app.owner.id)

        env_owners = self._parse_owner_ids()
        if env_owners:
            owner_ids.update(env_owners)

        if owner_ids:
            self.owner_id = None
            self.owner_ids = owner_ids

    async def is_owner(self, user: discord.abc.User, /) -> bool:
        if not self._explicit_owner_config and not self.owner_id and not self.owner_ids:
            await self._resolve_owner_ids()
        return await super().is_owner(user)

    # endregion

    # region Lifecycle & Events

    async def setup_hook(self) -> None:
        self.start_time = discord.utils.utcnow()
        self.session = aiohttp.ClientSession()
        await self._resolve_owner_ids()
        await self.load_default_extensions()

    async def close(self) -> None:
        if self.session is not MISSING and not self.session.closed:
            await self.session.close()
        await super().close()

    async def on_ready(self) -> None:
        if self.user is None:
            return

        if not self._ready_once:
            self._ready_once = True
            self.logger.info(
                "Logged in as %s (ID: %s) | Guilds: %d | Latency: %.0fms | Default prefix(es): %s",
                self.user,
                self.user.id,
                len(self.guilds),
                self.latency * 1000,
                ", ".join(self.default_prefixes),
            )
        else:
            self.logger.info(
                "Reconnected as %s (ID: %s) | Guilds: %d",
                self.user,
                self.user.id,
                len(self.guilds),
            )

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return

        if self.user is not None and self.allow_mention_prefix:
            content = message.content.strip()
            if content in (f"<@{self.user.id}>", f"<@!{self.user.id}>"):
                prefixes = await self.get_display_prefixes(message)
                prefix_list = ", ".join(f"`{p}`" for p in prefixes)
                primary = prefixes[0]
                await message.channel.send(
                    f"My prefix here is {prefix_list}. Use `{primary}help` to see available commands."
                )
                return

            if content.lower() == "hi":
                await message.channel.send("Bye")

        await self.process_commands(message)

    async def on_command(self, ctx: commands.Context[Any]) -> None:
        location = f"guild {ctx.guild.id}" if ctx.guild is not None else "DM"
        command_name = (
            ctx.command.qualified_name if ctx.command is not None else "unknown"
        )
        self.logger.debug(
            "Command '%s' invoked by %s (%s) in %s",
            command_name,
            ctx.author,
            ctx.author.id,
            location,
        )

    # endregion

    # region Error Handling

    async def on_command_error(
        self, ctx: commands.Context[Any], error: commands.CommandError
    ) -> None:
        if getattr(ctx, "handled", False):
            return
        if ctx.command is not None and ctx.command.has_error_handler():
            return
        if ctx.cog is not None and ctx.cog.has_error_handler():
            return

        if (
            isinstance(error, (commands.CommandInvokeError, commands.HybridCommandError))
            and error.original is not None
        ):
            original = error.original
        else:
            original = error

        if isinstance(original, commands.CommandNotFound):
            return

        if isinstance(original, commands.CommandOnCooldown):
            retry_at = discord.utils.utcnow() + timedelta(seconds=original.retry_after)
            retry = discord.utils.format_dt(retry_at, style="R")
            await self._dispatch_error_message(
                ctx, f"You are on cooldown. Try again {retry}.", title="Slow Down"
            )
            return

        if isinstance(original, commands.MissingPermissions):
            perms = _format_permissions(original.missing_permissions)
            await self._dispatch_error_message(
                ctx, f"You need the following permission(s): **{perms}**."
            )
            return

        if isinstance(original, commands.BotMissingPermissions):
            perms = _format_permissions(original.missing_permissions)
            await self._dispatch_error_message(
                ctx, f"I am missing the following permission(s) to run that: **{perms}**."
            )
            return

        if isinstance(
            original,
            (
                commands.MissingRequiredArgument,
                commands.BadArgument,
                commands.BadUnionArgument,
                commands.TooManyArguments,
                commands.UserInputError,
            ),
        ):
            usage = (
                f"\nUsage: `{ctx.clean_prefix}{ctx.command.qualified_name} {ctx.command.signature}`".rstrip()
                if ctx.command is not None
                else ""
            )
            await self._dispatch_error_message(ctx, f"{original}{usage}", title="Invalid Usage")
            return

        for exc_type, title, message in _STATIC_ERROR_MESSAGES:
            if isinstance(original, exc_type):
                await self._dispatch_error_message(ctx, message, title=title)
                return

        command_name = ctx.command.qualified_name if ctx.command is not None else "unknown"
        self.logger.error(
            "Unhandled error in command '%s': %s",
            command_name,
            original,
            exc_info=(type(original), original, original.__traceback__),
        )
        await self._dispatch_error_message(
            ctx,
            "An unexpected error occurred while running this command.",
            title="Unexpected Error",
        )

    async def _dispatch_error_message(
        self,
        ctx: commands.Context[Any],
        message: str,
        *,
        title: str = "Error",
    ) -> None:
        try:
            if isinstance(ctx, SewentyContext):
                await ctx.error(message, title=title)
            else:
                embed = _build_embed(
                    bot_user=self.user,
                    title=title,
                    description=message,
                    color=discord.Color.red(),
                )
                await ctx.send(embed=embed)
        except discord.HTTPException as exc:
            self.logger.warning("Failed to send command error response: %s", exc)

    # endregion
