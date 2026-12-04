"""
Choice dialogs shown by an agent (permissions, questions, plan approval...) and their answers.

The dialog is read from the visible terminal screen, which is the only source that has the
options exactly as the agent shows them. Claude's transcript adds context the screen cuts off
(the whole command, the diff, the plan).

Verified against Claude Code 2.1 (tests/fixtures/claude_dialogs):
- Numbered options submit when their digit is pressed. In a multi-select list the digit
  toggles the option instead, and Tab moves on to the next question (or to the review).
- Questions with previews ("n to add notes") only move the cursor with a digit: Enter submits.
- Permission dialogs ("Tab to amend") take instructions on any option: cursor there, Tab, text.
- "Type something" and "Tell Claude what to change" become a text field when chosen.
- The trust dialog has no numbers: arrows and Enter.
- Keys sent together are partly lost, so the caller sends them one at a time.
"""

import json
import re
from dataclasses import dataclass, field

from shepherd.utils import norm_hash
from shepherd.wa_format import markdown_to_whatsapp

CURSOR_CHARS = "❯›▶"
RULE_CHARS = set("─━▔")
TAB_MARKS = "☐☒✔"

_OPTION_RE = re.compile(rf"^(\s*)([{CURSOR_CHARS}]\s*)?(\d{{1,2}})\.\s+(\S.*)$")
_CHECKBOX_RE = re.compile(r"^\[([ ✔✓xX])\]\s*(.*)$")
_PREVIEW_SPLIT_RE = re.compile(r"\s{3,}[│┌└├┐┘┤]")
_TEXT_LABEL_RE = re.compile(r"^(type something\.?|tell claude what to change|no, and tell claude.*)$", re.I)

KIND_TITLES = {
    "permission": "🔐 *[Permiso]*",
    "question": "❓ *[Pregunta]*",
    "plan": "📋 *[Plan]*",
    "review": "📝 *[Revisa tus respuestas]*",
    "trust": "🛡️ *[Confiar en la carpeta]*",
    "generic": "⚠️ *[Aprobación pendiente]*",
}

# Claude's own option labels, as shown on WhatsApp. Matching always uses the original label.
LABELS_ES = {
    "type something.": "Escribir otra respuesta",
    "type something": "Escribir otra respuesta",
    "chat about this": "Hablarlo en el chat",
    "submit answers": "Enviar respuestas",
    "cancel": "Cancelar",
}

YES_WORDS = {"si", "sí", "yes", "y", "ok", "okay", "dale", "claro", "acepto", "aprobar", "approve"}
NO_WORDS = {"no", "n", "nope", "rechazar", "reject", "deny"}
NUMBER_WORDS = {
    "uno": 1, "una": 1, "one": 1, "primera": 1, "primero": 1, "first": 1,
    "dos": 2, "two": 2, "segunda": 2, "segundo": 2, "second": 2,
    "tres": 3, "three": 3, "tercera": 3, "tercero": 3, "third": 3,
    "cuatro": 4, "four": 4, "cuarta": 4, "cuarto": 4, "fourth": 4,
    "cinco": 5, "five": 5, "seis": 6, "six": 6, "siete": 7, "seven": 7,
    "ocho": 8, "eight": 8, "nueve": 9, "nine": 9,
}
# Footers only a choice dialog shows. Without one (or a question's tabs) a numbered list
# on screen is just part of an answer.
DIALOG_HINTS = ("esc to cancel", "enter to select", "enter to confirm", "ctrl+g to edit", "to approve with this feedback")

_FILLER_RE = re.compile(r"^(la |el |the )?(opci[oó]n|option|n[uú]mero|number)?\s*", re.I)


@dataclass
class Option:
    number: int
    label: str
    description: str = ""
    checked: bool | None = None  # None: not a checkbox
    numbered: bool = True  # False: chosen with the arrows only

    @property
    def shown_label(self) -> str:
        return LABELS_ES.get(self.label.lower(), self.label)

    @property
    def takes_text(self) -> bool:
        return bool(_TEXT_LABEL_RE.match(self.label))


@dataclass
class Dialog:
    kind: str
    body: str
    options: list[Option]
    cursor: int | None
    footer: str = ""
    tabs: list[str] = field(default_factory=list)

    @property
    def multi_select(self) -> bool:
        return any(o.checked is not None for o in self.options)

    @property
    def amend_with_tab(self) -> bool:
        return "tab to amend" in self.footer.lower()

    @property
    def digit_submits(self) -> bool:
        return "add notes" not in self.footer.lower()

    def option(self, number: int) -> Option | None:
        return next((o for o in self.options if o.number == number), None)

    def text_option(self) -> Option | None:
        """Option that free text goes to when no number is given."""
        if self.kind == "permission":
            return next((o for o in self.options if o.label.lower().startswith("no")), None)
        return next((o for o in self.options if o.takes_text), None)

    def signature(self) -> str:
        """Identity of the dialog; cursor moves and checkbox toggles do not change it."""
        labels = "|".join(o.label for o in self.options)
        return norm_hash(f"{self.kind}\n{self.body}\n{labels}")


@dataclass
class Answer:
    choices: list[int]
    text: str = ""


def _is_rule(stripped: str) -> bool:
    return len(stripped) >= 10 and stripped[:10] and set(stripped[:10]) <= RULE_CHARS


def _is_tab_header(stripped: str) -> bool:
    return bool(stripped) and (stripped.startswith("←") or (stripped[0] in TAB_MARKS and not stripped.startswith("✔ ")))


def _parse_tabs(stripped: str) -> list[str]:
    inner = stripped.strip("←→ ")
    return [t.strip() for t in re.findall(rf"[{TAB_MARKS}]\s+(.+?)(?=\s{{2,}}[{TAB_MARKS}]|$)", inner)]


def _clean_label(text: str) -> str:
    return _PREVIEW_SPLIT_RE.split(text, maxsplit=1)[0].strip()


def _numbered_options(lines: list[str]) -> tuple[list[Option], int, int, int | None]:
    """The last run of options numbered 1..n: (options, first line, last line, cursor)."""
    found = []  # (line index, indent, has cursor, number, label)
    for i, line in enumerate(lines):
        m = _OPTION_RE.match(line)
        if m:
            found.append((i, len(m.group(1)), bool(m.group(2)), int(m.group(3)), _clean_label(m.group(4))))
    if not found:
        return [], -1, -1, None

    # Walk back from the last numbered line while the numbers count down to 1
    run = [found[-1]]
    for item in reversed(found[:-1]):
        if item[3] == run[-1][3] - 1 and run[-1][0] - item[0] <= 6:
            run.append(item)
            if item[3] == 1:
                break
    run.reverse()
    if run[0][3] != 1 or len(run) < 2:
        return [], -1, -1, None

    options, cursor = [], None
    for idx, (i, indent, has_cursor, number, label) in enumerate(run):
        checked = None
        box = _CHECKBOX_RE.match(label)
        if box:
            checked = box.group(1) != " "
            label = box.group(2).strip()
        # Description / wrapped lines sit just below the option, slightly indented
        label_col = lines[i].index(f"{number}.") + len(f"{number}.") + 1
        end = run[idx + 1][0] if idx + 1 < len(run) else min(len(lines), i + 4)
        desc = []
        for line in lines[i + 1:end]:
            stripped = line.strip()
            col = len(line) - len(line.lstrip())
            if not stripped or _is_rule(stripped) or stripped in ("Next", "Submit"):
                if desc:
                    break
                continue
            if not (label_col <= col <= label_col + 6) or stripped[0] in "│┌└├":
                break
            if "shift+tab" in stripped:  # a desktop shortcut, not part of the choice
                continue
            desc.append(_clean_label(stripped))
        if has_cursor:
            cursor = number
        options.append(Option(number, label, " ".join(desc), checked))
    return options, run[0][0], run[-1][0], cursor


def _unnumbered_options(lines: list[str]) -> tuple[list[Option], int, int, int | None]:
    """Options without numbers (trust dialog): the cursor line and its aligned neighbours."""
    for i in range(len(lines) - 1, -1, -1):
        m = re.match(rf"^(\s*)[{CURSOR_CHARS}]\s+(\S.*)$", lines[i])
        if not m:
            continue
        col = lines[i].index(m.group(2))
        start = end = i
        while start > 0 and lines[start - 1].strip() and len(lines[start - 1]) - len(lines[start - 1].lstrip()) == col:
            start -= 1
        while end + 1 < len(lines) and lines[end + 1].strip() and len(lines[end + 1]) - len(lines[end + 1].lstrip()) == col:
            end += 1
        if start == end:
            return [], -1, -1, None
        options = []
        for n, line in enumerate(lines[start:end + 1], start=1):
            options.append(Option(n, line.strip().lstrip(CURSOR_CHARS).strip(), numbered=False))
        return options, start, end, i - start + 1
    return [], -1, -1, None


def parse_dialog(screen: str) -> Dialog | None:
    """Reads the choice dialog at the bottom of a terminal screen, or None if there is none."""
    lines = [l.rstrip() for l in (screen or "").splitlines()]
    options, first, last, cursor = _numbered_options(lines)
    if not options:
        options, first, last, cursor = _unnumbered_options(lines)
    if not options:
        return None

    # "Chat about this" without a number (questions with previews) is still a choice
    for line in lines[last + 1:]:
        if line.strip().startswith(("Enter to", "Esc to")):
            break
        if line.strip() == "Chat about this":
            options.append(Option(len(options) + 1, "Chat about this", numbered=False))
            break

    footer = " · ".join(
        l.strip() for l in lines[last + 1:]
        if l.strip() and not _is_rule(l.strip()) and l.strip() != "Chat about this"
        and not re.match(r"^\s*(\d+\.\s|[↑↓])", l) and not l.startswith(" " * 6)
    )

    # The dialog starts below the last full-width rule above the options
    start = 0
    for i in range(first - 1, -1, -1):
        if _is_rule(lines[i].strip()):
            start = i + 1
            break
    tabs: list[str] = []
    body_lines: list[str] = []
    for line in lines[start:first]:
        stripped = line.strip()
        if _is_tab_header(stripped):
            tabs = _parse_tabs(stripped)
            continue
        if stripped.startswith("Tip:") or stripped in ("Security guide", "Review your answers"):
            continue
        if stripped and set(stripped) <= {"╌"}:
            stripped = ""
        body_lines.append(stripped)
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(body_lines)).strip()

    tail = " ".join(lines[last + 1:last + 12]).lower()
    is_review = "review your answers" in " ".join(lines[start:first]).lower()
    if not (tabs or is_review or any(h in tail for h in DIALOG_HINTS)):
        return None

    labels = " ".join(o.label.lower() for o in options)
    low = body.lower()
    if is_review:
        kind = "review"
    elif "trust this folder" in labels:
        kind = "trust"
    elif "ready to execute" in low or "tell claude what to change" in labels:
        kind = "plan"
    elif "tab to amend" in footer.lower() or low.endswith("?") and low.splitlines()[-1].startswith("do you want"):
        kind = "permission"
    elif tabs or "type something" in labels or "chat about this" in labels or "add notes" in footer.lower():
        kind = "question"
    else:
        kind = "generic"
    if kind == "permission":
        # Permission options have no descriptions: an indented line is a long label wrapped
        for o in options:
            if o.description:
                o.label, o.description = f"{o.label} {o.description}", ""
    return Dialog(kind, body, options, cursor, footer, tabs)


# Header a permission dialog shows for each tool, to tell its tool call apart from another one
_PERMISSION_HEADERS = {
    "Bash": ("bash command", "this command requires approval"),
    "Edit": ("edit file", "make this edit"),
    "MultiEdit": ("edit file", "make this edit"),
    "Write": ("create file", "want to create", "overwrite"),
    "NotebookEdit": ("notebook",),
}


def tool_matches(dialog: Dialog, tool_use: dict | None) -> bool:
    """Whether a pending tool call is the one the dialog asks about."""
    if not tool_use:
        return False
    name = tool_use.get("name") or ""
    if dialog.kind == "plan":
        return name == "ExitPlanMode"
    if dialog.kind in ("question", "review"):
        return name == "AskUserQuestion"
    if dialog.kind != "permission" or name in ("ExitPlanMode", "AskUserQuestion"):
        return False
    hints = _PERMISSION_HEADERS.get(name)
    body = dialog.body.lower()
    return not hints or any(h in body for h in hints)


def _tool_screen_key(tool_use: dict) -> str:
    """Text of a tool call that its permission dialog shows: the command or the file name."""
    args = tool_use.get("input") or {}
    if tool_use.get("name") == "Bash":
        return (args.get("command") or "").strip().splitlines()[0][:40] if args.get("command") else ""
    path = args.get("file_path") or args.get("notebook_path") or ""
    return path.rsplit("/", 1)[-1]


def pick_tool_use(dialog: Dialog, pending: list[dict]) -> dict | None:
    """The pending tool call the dialog is about; with several alike, the one whose text is on screen."""
    candidates = [t for t in pending if tool_matches(dialog, t)]
    if len(candidates) > 1:
        shown = [t for t in candidates if _tool_screen_key(t) and _tool_screen_key(t) in dialog.body]
        candidates = shown or candidates
    return candidates[0] if candidates else None


def _truncate(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "\n…"


def describe_tool_use(tool_use: dict | None) -> str:
    """What a pending tool call will do, from the transcript (not cut off like the screen)."""
    if not tool_use:
        return ""
    name = tool_use.get("name") or ""
    args = tool_use.get("input") or {}
    if name == "Bash":
        desc = args.get("description") or ""
        return f"{desc}\n```\n{_truncate(args.get('command') or '', 1500)}\n```".strip()
    if name == "Edit":
        old = "\n".join(f"- {l}" for l in (args.get("old_string") or "").splitlines())
        new = "\n".join(f"+ {l}" for l in (args.get("new_string") or "").splitlines())
        return f"`{args.get('file_path')}`\n```\n{_truncate(old + chr(10) + new, 1500)}\n```"
    if name == "Write":
        return f"`{args.get('file_path')}`\n```\n{_truncate(args.get('content') or '', 1500)}\n```"
    if name == "ExitPlanMode":
        return (args.get("plan") or "").strip()
    if name == "AskUserQuestion":
        return ""  # the screen shows the question and its options in full
    if name in ("WebFetch", "WebSearch"):
        return f"{name}: {args.get('url') or args.get('query') or ''}".strip()
    return f"{name}\n```\n{_truncate(json.dumps(args, ensure_ascii=False, indent=1), 1200)}\n```"


def _current_question(dialog: Dialog, tool_use: dict | None) -> tuple[int, int, dict]:
    """(position, count, question) of the AskUserQuestion question on screen; position 0 if unknown."""
    questions = ((tool_use or {}).get("input") or {}).get("questions") or []
    for i, q in enumerate(questions, start=1):
        if (q.get("question") or "").strip() and q["question"].strip() in dialog.body:
            return i, len(questions), q
    return 0, len(questions), {}


def format_dialog(dialog: Dialog, tool_use: dict | None = None) -> str:
    """WhatsApp message for a dialog: what is asked, the numbered options and how to answer."""
    title = KIND_TITLES.get(dialog.kind, KIND_TITLES["generic"])
    position, count, question = _current_question(dialog, tool_use)
    previews = {o.get("label"): o.get("preview") for o in question.get("options") or [] if o.get("preview")}
    if dialog.kind == "question":
        title = f"❓ *[Pregunta{f' {position}/{count}' if position and count > 1 else ''}]*"

    body_lines = [l for l in dialog.body.splitlines()]
    context = describe_tool_use(tool_use)
    if dialog.kind == "plan":
        context = markdown_to_whatsapp(context)  # the plan is Markdown
    if context and dialog.kind in ("permission", "plan"):
        # Header ("Bash command") and question from the screen, the details from the transcript
        non_empty = [l for l in body_lines if l.strip()]
        header = non_empty[0] if dialog.kind == "permission" and non_empty else ""
        question = non_empty[-1] if non_empty else ""
        parts = [p for p in (header, context, f"*{question}*" if question else "") if p]
        text = "\n\n".join(parts) if dialog.kind == "plan" else "\n".join(parts)
    else:
        non_empty = [l for l in body_lines if l.strip()]
        if non_empty and non_empty[-1].rstrip().endswith("?"):
            body_lines[len(body_lines) - 1 - body_lines[::-1].index(non_empty[-1])] = f"*{non_empty[-1]}*"
        text = "\n".join(body_lines).strip()

    lines = [title, text, ""]
    for o in dialog.options:
        mark = "" if o.checked is None else ("☑ " if o.checked else "☐ ")
        lines.append(f"*{o.number}.* {mark}{o.shown_label}")
        if o.description:
            lines.append(f"      _{o.description}_")
        if previews.get(o.label):
            lines.append(f"```\n{_truncate(previews[o.label], 800)}\n```")
    lines.append("")
    lines.append(answer_hint(dialog))
    return "\n".join(lines).strip()


def answer_hint(dialog: Dialog) -> str:
    if dialog.multi_select:
        hint = "Responde con los números que elijas, p. ej. `1 3`"
    else:
        hint = "Responde con el número"
    text_option = dialog.text_option()
    if dialog.amend_with_tab:
        hint += f". Para añadir instrucciones: `{text_option.number if text_option else 1} <texto>`"
    elif text_option and not dialog.multi_select:
        hint += f", o escribe tu respuesta para usar la *{text_option.number}*"
    return f"_{hint}. `/keys esc` cancela._"


def _number_word(text: str) -> int | None:
    t = _FILLER_RE.sub("", text.lower().strip(" .,!¡¿?")).strip(" .,!¡¿?")
    if t.isdigit():
        return int(t)
    return NUMBER_WORDS.get(t)


def parse_answer(text: str, dialog: Dialog) -> Answer | str:
    """Answer to a dialog, or an error message to show the user."""
    t = " ".join((text or "").split())
    if not t:
        return "Respuesta vacía."
    n_opts = len(dialog.options)

    def check(numbers: list[int]) -> str | None:
        bad = [n for n in numbers if not dialog.option(n)]
        return f"No hay opción {bad[0]} (1-{n_opts})." if bad else None

    if dialog.multi_select:
        text_option = dialog.text_option()
        m = re.fullmatch(r"(\d{1,2}(?:\s*(?:,|y|and|\s)\s*\d{1,2})*)(?:\s*[:.-]?\s+(\D.*))?", t, re.I)
        if m:
            numbers = sorted({int(n) for n in re.findall(r"\d+", m.group(1))})
            extra = (m.group(2) or "").strip()
            if error := check(numbers):
                return error
            if text_option and (text_option.number in numbers) != bool(extra):
                return f"La opción {text_option.number} necesita tu texto, después de los números: `1 {text_option.number} <texto>`."
            if extra and not text_option:
                return "Responde solo con los números."
            return Answer(numbers, extra)
        if text_option and not re.match(r"\d", t):
            return Answer([text_option.number], t)

    m = re.fullmatch(r"(\d{1,2})(?:\s*[.):,-]?\s+(.+))?", t)
    if m:
        number, extra = int(m.group(1)), (m.group(2) or "").strip()
        if error := check([number]):
            return error
        option = dialog.option(number)
        if extra and not (dialog.amend_with_tab or option.takes_text):
            return f"La opción {number} no lleva texto. Responde solo `{number}`."
        if not extra and option.takes_text:
            return f"La opción {number} necesita tu texto: `{number} <texto>`."
        return Answer([number], extra)

    word = _number_word(t)
    if word is not None:
        return check([word]) or Answer([word])

    plain = t.lower().strip(" .,!¡¿?")
    if plain in YES_WORDS or plain in NO_WORDS:
        want = "yes" if plain in YES_WORDS else "no"
        exact = [o for o in dialog.options if o.label.lower().rstrip(".") == want]
        starts = [o for o in dialog.options if o.label.lower().startswith(want)]
        match = exact or (starts if len(starts) == 1 else [])
        if match:
            return Answer([match[0].number])
        return f"\"{t}\" es ambiguo aquí: responde con el número de la opción."

    option = dialog.text_option()
    if option and not dialog.multi_select:
        if option.label.lower() == "no":
            # "no, use b.txt" rejects with "use b.txt"
            t = re.sub(r"^no\b[\s,.:;-]*", "", t, flags=re.I) or t
        return Answer([option.number], t)
    return "Responde con el número de la opción."


def answer_label(dialog: Dialog, answer: Answer) -> str:
    options = [dialog.option(n) for n in answer.choices]
    if answer.text and any(o.takes_text for o in options):
        return ", ".join(answer.text if o.takes_text else o.shown_label for o in options)
    labels = ", ".join(o.shown_label for o in options)
    return f"{labels}: {answer.text}" if answer.text else labels


def plan_answer_keys(dialog: Dialog, answer: Answer, agent_kind: str | None) -> list[tuple[str, str]]:
    """Steps that answer the dialog: ("key", name) to press or ("text", s) to type."""

    def arrows_to(number: int) -> list[tuple[str, str]]:
        delta = number - (dialog.cursor or 1)
        return [("key", "down" if delta > 0 else "up")] * abs(delta)

    if dialog.multi_select:
        steps = []
        for o in dialog.options:
            if o.checked is None or o.takes_text:
                continue
            if (o.number in answer.choices) != o.checked:
                steps.append(("key", str(o.number)))
        if answer.text:
            # Typing on the "Type something" row fills and checks it; digits do not move the cursor
            # From the text field Tab only reaches the Submit/Next row, where Enter moves on
            text_number = dialog.text_option().number
            return steps + [*arrows_to(text_number), ("text", answer.text), ("key", "tab"), ("key", "enter")]
        return steps + [("key", "tab")]

    number = answer.choices[0]
    option = dialog.option(number)
    claude = agent_kind == "claude"

    if answer.text:
        if dialog.amend_with_tab:
            return [*arrows_to(number), ("key", "tab"), ("text", answer.text), ("key", "enter")]
        if claude and option.numbered:
            return [("key", str(number)), ("text", answer.text), ("key", "enter")]
        return [*arrows_to(number), ("text", answer.text), ("key", "enter")]

    if claude and option.numbered and dialog.digit_submits and not option.takes_text:
        return [("key", str(number))]
    if dialog.cursor is None:
        return [("key", str(number)), ("key", "enter")]
    return [*arrows_to(number), ("key", "enter")]
