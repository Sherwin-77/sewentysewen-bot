from __future__ import annotations

from typing import Sequence

import discord

DEFAULT_EMBED_COLOR = discord.Color.blurple()
MAX_EMBED_FIELD_CHARS = 1024


def make_embed(
    *,
    bot_user: discord.abc.User | None = None,
    title: str | None = None,
    description: str | None = None,
    color: discord.Color | int = DEFAULT_EMBED_COLOR,
) -> discord.Embed:
    """Create a consistently styled embed with bot footer branding."""
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )
    if bot_user is not None:
        embed.set_footer(
            text=bot_user.display_name,
            icon_url=bot_user.display_avatar.url,
        )
    return embed


def chunk_lines(
    lines: Sequence[str],
    max_chars: int = MAX_EMBED_FIELD_CHARS,
    *,
    empty_fallback: str | None = None,
) -> list[str]:
    """Split lines into chunks that each fit within Discord's embed field limit."""
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for line in lines:
        if len(line) <= max_chars:
            safe_line = line
        elif max_chars <= 3:
            safe_line = line[:max_chars]
        else:
            safe_line = f"{line[: max_chars - 3]}..."

        added_len = len(safe_line) + (1 if current else 0)
        if current and current_len + added_len > max_chars:
            chunks.append("\n".join(current))
            current = [safe_line]
            current_len = len(safe_line)
        else:
            current.append(safe_line)
            current_len += added_len

    if current:
        chunks.append("\n".join(current))

    if not chunks and empty_fallback is not None:
        return [empty_fallback]
    return chunks


def embed_char_count(embed: discord.Embed) -> int:
    """Estimate total character count of an embed against Discord's 6000-char limit."""
    total = len(embed.title or "") + len(embed.description or "")
    if embed.footer.text:
        total += len(embed.footer.text)
    if embed.author.name:
        total += len(embed.author.name)
    for field in embed.fields:
        total += len(field.name or "") + len(field.value or "")
    return total
