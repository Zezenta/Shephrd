"""
Markdown (as agents write it) to WhatsApp formatting.

WhatsApp knows *bold*, _italic_, ~strike~, `code`, ``` blocks ```, "- " lists and "> " quotes.
Code is never changed, and a lone `*` (as in `2 * 3`) is left alone.
"""

import re

_FENCE_RE = re.compile(r"^(\s*)(```+|~~~+)\s*([\w+#.-]*)\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_RULE_RE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_BULLET_RE = re.compile(r"^(\s*)[*+](\s+)")
_INLINE_CODE_RE = re.compile(r"(`+)(.+?)\1")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_BOLD_ITALIC_RE = re.compile(r"\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*")
_BOLD_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_ITALIC_RE = re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])")
_STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_EMPHASIS_RE = re.compile(r"\*\*\*|\*\*|~~")

# Private-use characters stand in for spans that later rules must not touch
_SLOT = "{}"
_SLOT_RE = re.compile("(\\d+)")
_BOLD_OPEN, _BOLD_CLOSE = "", ""


def _plain(text: str) -> str:
    """Cell or heading text without Markdown marks."""
    text = _INLINE_CODE_RE.sub(lambda m: m.group(2), text)
    text = _LINK_RE.sub(lambda m: m.group(1), text)
    text = _ITALIC_RE.sub(lambda m: m.group(1), _EMPHASIS_RE.sub("", text))
    return text.strip()


def _inline(line: str) -> str:
    slots: list[str] = []

    def keep(value: str) -> str:
        slots.append(value)
        return _SLOT.format(len(slots) - 1)

    line = _INLINE_CODE_RE.sub(lambda m: keep(m.group(0)), line)
    line = _IMAGE_RE.sub(lambda m: keep(m.group(2)), line)
    line = _LINK_RE.sub(
        lambda m: keep(m.group(2) if m.group(1) in (m.group(2), m.group(2).split("://", 1)[-1])
                       else f"{m.group(1)} ({m.group(2)})"),
        line,
    )
    line = _BOLD_ITALIC_RE.sub(lambda m: f"{_BOLD_OPEN}_{m.group(1)}_{_BOLD_CLOSE}", line)
    line = _BOLD_RE.sub(lambda m: f"{_BOLD_OPEN}{m.group(1)}{_BOLD_CLOSE}", line)
    line = _ITALIC_RE.sub(lambda m: f"_{m.group(1)}_", line)
    line = _STRIKE_RE.sub(lambda m: f"~{m.group(1)}~", line)
    line = line.replace(_BOLD_OPEN, "*").replace(_BOLD_CLOSE, "*")
    while _SLOT_RE.search(line):
        line = _SLOT_RE.sub(lambda m: slots[int(m.group(1))], line)
    return line


def _cells(row: str) -> list[str]:
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    return [_plain(c.replace("\\|", "|")) for c in re.split(r"(?<!\\)\|", row)]


def _table(rows: list[str]) -> list[str]:
    """A Markdown table as a monospace block, so its columns line up."""
    cells = [_cells(r) for i, r in enumerate(rows) if i != 1]
    width = max(len(r) for r in cells)
    cells = [r + [""] * (width - len(r)) for r in cells]
    sizes = [max(len(r[i]) for r in cells) for i in range(width)]

    def fmt(r: list[str]) -> str:
        return "  ".join(c.ljust(sizes[i]) for i, c in enumerate(r)).rstrip()

    return ["```", fmt(cells[0]), "  ".join("-" * s for s in sizes), *map(fmt, cells[1:]), "```"]


def markdown_to_whatsapp(text: str) -> str:
    if not text:
        return text
    lines = text.split("\n")
    out: list[str] = []
    fence: str | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _FENCE_RE.match(line)
        if fence:
            if m and m.group(2)[0] == fence[0] and len(m.group(2)) >= len(fence) and not m.group(3):
                fence = None
                out.append(f"{m.group(1)}```")
            else:
                out.append(line)
            i += 1
            continue
        if m:
            # WhatsApp would show the language name as text
            fence = m.group(2)
            out.append(f"{m.group(1)}```")
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1]) and "|" in lines[i + 1]:
            end = i + 2
            while end < len(lines) and "|" in lines[end] and lines[end].strip():
                end += 1
            out.extend(_table(lines[i:end]))
            i = end
            continue
        if heading := _HEADING_RE.match(line):
            out.append(f"*{_plain(heading.group(1))}*" if heading.group(1) else "")
        elif _RULE_RE.match(line):
            out.append("──────────")
        else:
            out.append(_inline(_BULLET_RE.sub(r"\1-\2", line)))
        i += 1
    if fence:  # an unclosed block stays a block
        out.append("```")
    return "\n".join(out)
