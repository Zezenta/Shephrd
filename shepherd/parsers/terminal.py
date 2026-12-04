"""
Terminal output parser and sanitizers for CLI unwrapped outputs.
"""

import re


def is_terminal_still_working(raw_output: str) -> bool:
    """Returns True if the terminal output shows active tools, thinking, or spinners."""
    lines = [l.strip() for l in raw_output.splitlines() if l.strip()]
    if not lines:
        return False
    bottom = lines[-8:]
    for line in bottom:
        if line.startswith("○ "):
            return True
        if any(0x2800 <= ord(c) <= 0x28FF for c in line[:3]):
            return True
        if "Working..." in line or "working..." in line:
            return True
    return False


def is_terminal_idle_prompt(raw_output: str) -> bool:
    """Returns True if the terminal is showing an idle interactive prompt waiting for user input."""
    lines = [l.strip() for l in raw_output.splitlines() if l.strip()]
    if not lines:
        return False
    bottom = lines[-6:]
    has_prompt = any(line in (">", "›") or line.startswith("> ") or line.startswith("› ") for line in bottom)
    is_working = is_terminal_still_working(raw_output)
    return has_prompt and not is_working


def extract_desktop_prompt(raw_output: str) -> str | None:
    """Extracts the user prompt line from recent terminal unwrapped output."""
    lines = [l.strip() for l in raw_output.splitlines() if l.strip()]
    for line in reversed(lines):
        if line.startswith("› ") or line.startswith("> "):
            clean = line[2:].strip()
            if clean and not clean.startswith("Ask") and not clean.startswith("gemini"):
                return clean
    return None


def extract_question_dialog(raw_output: str) -> str:
    """The end of a screen showing a dialog Shepherd cannot parse, without the box rules."""
    lines = [
        l.strip() for l in strip_terminal_escapes(raw_output or "").splitlines()
        if l.strip() and not set(l.strip()) <= set("─━▔╌")
    ]
    return "\n".join(lines[-15:]) if lines else "Agent is waiting for input."


def strip_terminal_escapes(text: str) -> str:
    """Strips OSC 8 hyperlinks and residual ANSI escape control codes."""
    # Strip OSC 8 hyperlinks: \x1b]8;;url\x1b\ ... \x1b]8;;\x1b\
    text = re.sub(r"\x1b\]8;;[^\x1b]*\x1b\\", "", text)
    text = re.sub(r"\x1b\]8;;\x1b\\", "", text)
    # Strip CSI escape sequences
    text = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", text)
    return text


def extract_latest_response(raw_output: str) -> str:
    """Extracts the agent response summary from completion output, skipping intermediate steps/thoughts."""
    raw_output = strip_terminal_escapes(raw_output)
    lines = raw_output.splitlines()
    clean_lines = []
    in_prompt = False
    in_thought = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            if in_prompt:
                in_prompt = False
            clean_lines.append("")
            continue

        # Check prompt marker: start of new turn
        if stripped.startswith("> ") or stripped.startswith("› "):
            if len(stripped) > 2:
                clean_lines = []
                in_prompt = True
                in_thought = False
                continue

        if stripped in (">", "›"):
            in_prompt = False
            continue

        # Skip multi-line user prompt continuation
        if in_prompt:
            if (
                stripped.startswith("▸")
                or stripped.startswith("● ")
                or stripped.startswith("○ ")
                or stripped.startswith("─")
            ):
                in_prompt = False
            else:
                continue

        # Thought headers
        if (
            stripped.startswith("▸")
            or stripped.startswith("Thought for")
            or stripped.startswith("Thinking Process:")
        ):
            in_thought = True
            continue

        # Skip thought accordions / folded preview artifacts like "plan ...", "...)", "potential fai...", "re...)"
        if (
            re.match(r"^[a-zA-Z0-9_\-\s]+\.\.\.\)?$", stripped)
            or re.match(r"^\.{2,}\)?$", stripped)
            or re.match(r"^[a-zA-Z0-9_\-\s]+\.\.\.\s*\)$", stripped)
            or stripped.endswith("...)")
            or stripped in ("...)", "... )", "...")
        ):
            continue

        # If inside thought block, skip unformatted descriptions
        if in_thought:
            if (
                stripped.startswith("● ")
                or stripped.startswith("○ ")
                or stripped.startswith("─")
                or stripped.startswith("━")
                or stripped.startswith("###")
                or stripped.startswith("##")
                or stripped.startswith("# ")
                or stripped.startswith("•")
                or stripped.startswith("1.")
                or stripped.startswith("**")
            ):
                in_thought = False
            else:
                continue

        # Skip separator lines
        if stripped.startswith("─") or stripped.startswith("━") or stripped.startswith("="):
            continue

        # Skip tool execution lines and expanded tool markers
        if any(stripped.startswith(p) for p in ("● ", "○ ", "✔ ", "✖ ", "ℹ ")):
            continue
        if "(ctrl+o to expand)" in stripped or "(ctrl+o" in stripped:
            continue

        # Skip braille spinners and loader characters
        if any(0x2800 <= ord(c) <= 0x28FF for c in stripped[:3]):
            continue

        # Skip CLI tips, shortcuts, footers
        if (
            stripped.startswith("└")
            or stripped.startswith("Tip:")
            or stripped.startswith("esc to cancel")
            or stripped.startswith("? for shortcuts")
            or stripped.startswith("Ask Codex")
            or stripped.startswith("Gemini ")
            or stripped.startswith("Claude ")
            or ("tokens" in stripped and "Thought for" in stripped)
        ):
            continue

        clean_lines.append(line)

    trimmed = "\n".join(clean_lines).strip()
    return trimmed if trimmed else ""


# --- Answers read from the screen, for agents without a log Shepherd can read ---

_BORDER_CHARS = "┃│║╹╻▏▕▌▐"
_CHROME_CHARS = set(_BORDER_CHARS + "▀▄█■─━═╭╮╰╯┌┐└┘├┤┬┴┼╌╍▔▁╴╶ \t")
_FOOTER_RE = re.compile(
    r"(ctrl\+\w|shift\+tab|alt\+\w|esc to |enter to |tok/s|tokens?\b.*\d|\d+(\.\d+)?k \(\d+%\)|\(\d+%\)\s*$)",
    re.I,
)
_THOUGHT_RE = re.compile(r"^[+\-▸▾›>]?\s*\d+\s+thoughts?$|^thinking\b", re.I)


def _content_lines(text: str) -> list[str]:
    return [l for l in strip_terminal_escapes(text or "").splitlines()]


def _is_chrome(stripped: str) -> bool:
    return not stripped or set(stripped) <= _CHROME_CHARS


def _is_content(line: str) -> bool:
    """A line of conversation: not a border, box, status bar or key hint."""
    stripped = line.strip()
    return bool(stripped) and not _is_chrome(stripped) and not stripped.startswith(tuple(_BORDER_CHARS)) \
        and not _FOOTER_RE.search(stripped)


def _anchor_index(lines: list[str], before: str) -> int | None:
    """Index of the last conversation line the screen already showed when the turn started."""
    old = [l.strip() for l in _content_lines(before) if _is_content(l)]
    new = [(i, l.strip()) for i, l in enumerate(lines) if _is_content(l)]
    texts = [t for _, t in new]
    for size in (3, 2, 1):
        tail = old[-size:]
        if len(tail) < size:
            continue
        for k in range(len(texts) - size, -1, -1):
            if texts[k:k + size] == tail:
                return new[k + size - 1][0]
    return None


def extract_screen_answer(raw_output: str, prompt: str | None = None, before: str | None = None) -> str:
    """The answer an agent wrote on screen during its last turn, without the UI around it.

    `before` is the screen when the turn started and `prompt` the text sent, when known.
    """
    lines = _content_lines(raw_output)
    start = 0
    anchor = _anchor_index(lines, before) if before else None
    if anchor is not None:
        start = anchor + 1
    key = next((l.strip() for l in (prompt or "").splitlines() if l.strip()), "")[:40]
    if key:
        hits = [i for i in range(start, len(lines)) if key in lines[i]]
        if hits:
            start = hits[-1] + 1
    elif anchor is None:
        # Nothing to measure against: the classic parser cuts at the last prompt it recognizes
        lines = extract_latest_response(raw_output).splitlines()
        start = 0

    out: list[str] = []
    for line in lines[start:]:
        s = line.rstrip()
        bordered = s.lstrip().startswith(tuple(_BORDER_CHARS))
        stripped = s.strip().strip(_BORDER_CHARS).strip()
        if bordered and any(l.strip() for l in out):
            break  # the next box (input field, next prompt) starts after the answer
        if bordered or (_is_chrome(stripped) and stripped):
            continue
        if not any(l.strip() for l in out) and stripped.startswith(("> ", "› ", "❯ ")):
            continue  # the prompt itself, echoed by the agent
        if not stripped:
            out.append("")
            continue
        if _FOOTER_RE.search(stripped) or _THOUGHT_RE.match(stripped):
            continue
        out.append(s)

    body = [l for l in out]
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    indent = min((len(l) - len(l.lstrip()) for l in body if l.strip()), default=0)
    text = "\n".join(l[indent:] for l in body)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
