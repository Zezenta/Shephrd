"""
WhatsApp formatting (what Shepherd writes) to the formatting of Telegram and Discord.

Shepherd turns the agents' Markdown into WhatsApp formatting first (shepherd/wa_format.py),
so this only has to map *bold*, _italic_, ~strike~, `code` and ``` blocks ```.
"""

import html
import re

_FENCE_RE = re.compile(r"```\n?(.*?)```", re.S)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])")
_ITALIC_RE = re.compile(r"(?<![\w_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w_])")
_STRIKE_RE = re.compile(r"(?<![\w~])~(?=[^\s~])(.+?)(?<=[^\s~])~(?![\w~])")
_SLOT_RE = re.compile("(\\d+)")


def _convert(text: str, block, code, bold, italic, strike, plain=lambda s: s) -> str:
    """Applies the given wrappers outside code, which is kept as it is."""
    slots: list[str] = []

    def keep(value: str) -> str:
        slots.append(value)
        return f"{len(slots) - 1}"

    text = _FENCE_RE.sub(lambda m: keep(block(m.group(1).rstrip("\n"))), text or "")
    text = _INLINE_CODE_RE.sub(lambda m: keep(code(m.group(1))), text)
    text = plain(text)
    text = _BOLD_RE.sub(lambda m: bold(m.group(1)), text)
    text = _ITALIC_RE.sub(lambda m: italic(m.group(1)), text)
    text = _STRIKE_RE.sub(lambda m: strike(m.group(1)), text)
    while _SLOT_RE.search(text):
        text = _SLOT_RE.sub(lambda m: slots[int(m.group(1))], text)
    return text


def whatsapp_to_telegram_html(text: str) -> str:
    """For Telegram's parse_mode=HTML."""
    esc = lambda s: html.escape(s, quote=False)  # noqa: E731
    return _convert(
        text,
        block=lambda s: f"<pre>{esc(s)}</pre>",
        code=lambda s: f"<code>{esc(s)}</code>",
        bold=lambda s: f"<b>{s}</b>",
        italic=lambda s: f"<i>{s}</i>",
        strike=lambda s: f"<s>{s}</s>",
        plain=esc,
    )


def whatsapp_to_discord(text: str) -> str:
    """Discord's Markdown: **bold**, *italic*, ~~strike~~."""
    return _convert(
        text,
        block=lambda s: f"```\n{s}\n```",
        code=lambda s: f"`{s}`",
        bold=lambda s: f"**{s}**",
        italic=lambda s: f"*{s}*",
        strike=lambda s: f"~~{s}~~",
    )
