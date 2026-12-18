"""Untrusted posting text → cleaned text + a verdict, before anything reads it.

Posting text is third-party input that ends up in a prompt. This guard is our
own, written after a security read of ai-job-search's posting_guard
(https://github.com/ai-job-search-dev/ai-job-search at 256237903e11, MIT,
Mads Lorentzen) found its tag regex runs for minutes on 100 KB of unclosed
tags. Nothing is vendored; the behaviour it aims for is theirs: removal is the
defense, flagging is for the owner.

What it does:
  * hidden HTML (display:none, visibility:hidden, opacity:0, font-size:0,
    color:transparent, clip, off-screen offsets, a zero-size clipped box, the
    `hidden` attribute, aria-hidden), comments and script/style/noscript/svg/
    template blocks are removed from the text; what they held is still scanned;
  * zero-width, bidi, soft-hyphen, BOM, Unicode tag and variation-selector
    characters are removed; runs that spell text are decoded and scanned;
  * instruction-shaped lines are flagged, never deleted;
  * words that mix Latin with Cyrillic or Greek letters are flagged.

It advises and never blocks. Every pass is a single left-to-right scan with
str.find and index arithmetic (no regex over markup, no backtracking), so
hostile input costs time proportional to its size.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, replace
from typing import Optional
from urllib.parse import urlsplit

from src.job_hunt.models import Posting

LINE_MAX = 200
SCAN_MAX = 5000  # characters of one line the instruction patterns look at

_ZERO_WIDTH = "​‌‍⁠⁡⁢⁣⁤"
_BIDI = "‎‏‪‫‬‭‮⁦⁧⁨⁩"
_BIDI_TAMPER = "‭‮⁦⁧⁨⁩"  # overrides and isolates
_FORMAT = "­  "
_BOM = "﻿"
ZERO_WIDTH_AND_TAG_CHARS = frozenset(_ZERO_WIDTH + _BIDI + _FORMAT + _BOM)

# The England, Scotland and Wales flag emoji are the one legitimate use of tag characters.
_FLAG_BASE = "\U0001F3F4"
_FLAG_CANCEL = "\U000E007F"
_RGI_FLAGS = tuple(
    _FLAG_BASE + "".join(chr(0xE0000 + ord(c)) for c in "gb" + sub) + _FLAG_CANCEL
    for sub in ("eng", "sct", "wls")
)


def _is_tag_char(ch: str) -> bool:
    return "\U000E0000" <= ch <= "\U000E007F"


def _is_variation(ch: str) -> bool:
    return "︀" <= ch <= "️" or "\U000E0100" <= ch <= "\U000E01EF"


_VOID = frozenset("br img input meta link hr wbr source area base col embed param track".split())
_BLOCK = frozenset(
    "p div li ul ol h1 h2 h3 h4 h5 h6 tr br section article header footer table thead tbody blockquote pre dd dt "
    "dl nav main aside figure form fieldset legend address hr td th option".split())
_IMPLIED_END = frozenset("p li dd dt tr td th option".split())
_CLOSES_P = _BLOCK - {"br"}
_RAW_TEXT = ("script", "style", "noscript", "svg", "template")
_RAW_CLOSE = {name: re.compile(rf"</{name}\s*>", re.I) for name in _RAW_TEXT}

_ZERO_VALUE = re.compile(r"0(?:\.0+)?(?:px|pt|em|rem|%)?")
_OFFSCREEN = re.compile(r"-\d{4,}px")


# --- text helpers ------------------------------------------------------------------

def _fold(text: str) -> str:
    """Collapse whitespace: one space inside a line, at most one blank line between lines."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    blank = False
    for line in text.split("\n"):
        line = " ".join(line.split())
        if line:
            out.append(line)
            blank = False
        elif out and not blank:
            out.append("")
            blank = True
    return "\n".join(out).strip()


def _strip_css_comments(css: str) -> str:
    out: list[str] = []
    i = 0
    while True:
        a = css.find("/*", i)
        if a == -1:
            out.append(css[i:])
            return "".join(out)
        out.append(css[i:a])
        b = css.find("*/", a + 2)
        if b == -1:
            return "".join(out)  # an unterminated comment runs to the end, as in a browser
        i = b + 2


def _style_hides(style: str) -> bool:
    """The style attribute read as a browser reads it: entities decoded, CSS comments gone."""
    collapsed = clipped = False
    for decl in _strip_css_comments(html.unescape(style)).split(";"):
        prop, sep, value = decl.partition(":")
        if not sep:
            continue
        prop = prop.strip().lower()
        value = value.replace("!important", "").strip().lower()
        if prop == "display" and value == "none":
            return True
        if prop == "visibility" and value == "hidden":
            return True
        if prop == "opacity":
            try:
                if float(value) == 0:
                    return True
            except ValueError:
                pass
        if prop == "font-size" and _ZERO_VALUE.fullmatch(value):
            return True
        if prop == "color" and value == "transparent":
            return True
        if prop == "clip" and value.startswith("rect(") and value[5:].lstrip().startswith("0"):
            return True
        if prop == "clip-path" and value.startswith("inset(") and value[6:].lstrip().startswith("100%"):
            return True
        if prop in ("left", "top", "text-indent") and _OFFSCREEN.fullmatch(value):
            return True
        if prop in ("height", "width", "max-height", "max-width") and _ZERO_VALUE.fullmatch(value):
            collapsed = True
        if prop in ("overflow", "overflow-x", "overflow-y") and value == "hidden":
            clipped = True
    return collapsed and clipped  # either half alone is ordinary layout CSS


def _is_hidden(attrs: dict[str, str]) -> bool:
    if "hidden" in attrs or attrs.get("aria-hidden", "").strip().lower() == "true":
        return True
    return _style_hides(attrs["style"]) if "style" in attrs else False


# --- the HTML walker ----------------------------------------------------------------

def _read_tag(s: str, i: int):
    """Read the tag that starts at s[i] == '<'.

    Returns (closing, name, attrs, end, terminated), or None when '<' isn't a tag.
    Every character is looked at once; quoted values are skipped with str.find.
    """
    n = len(s)
    j = i + 1
    closing = j < n and s[j] == "/"
    if closing:
        j += 1
    if j >= n or not (s[j].isascii() and s[j].isalpha()):
        return None
    k = j
    while k < n and (s[k].isalnum() or s[k] in ":-_"):
        k += 1
    name = s[j:k].lower()
    attrs: dict[str, str] = {}
    while True:
        while k < n and (s[k].isspace() or s[k] == "/"):
            k += 1
        if k >= n:
            return closing, name, attrs, n, False
        if s[k] == ">":
            return closing, name, attrs, k + 1, True
        a = k
        while k < n and not (s[k].isspace() or s[k] in "=/>"):
            k += 1
        if k == a:  # a stray '=' with no name
            k += 1
            continue
        key = s[a:k].lower()
        while k < n and s[k].isspace():
            k += 1
        value = ""
        if k < n and s[k] == "=":
            k += 1
            while k < n and s[k].isspace():
                k += 1
            if k < n and s[k] in "\"'":
                q = s[k]
                e = s.find(q, k + 1)
                if e == -1:
                    attrs.setdefault(key, s[k + 1:])
                    return closing, name, attrs, n, False
                value = s[k + 1:e]
                k = e + 1
            else:
                b = k
                while k < n and not (s[k].isspace() or s[k] == ">"):
                    k += 1
                value = s[b:k]
        attrs.setdefault(key, value)


class _Walker:
    def __init__(self) -> None:
        self.visible: list[str] = []
        self.hidden_parts: list[str] = []  # everything removed, for scanning
        self.hidden_blocks = 0
        self._buf: list[str] = []
        self._stack: list[str] = []
        self._counts: dict[str, int] = {}
        self._hidden_at: Optional[int] = None

    def emit(self, text: str) -> None:
        (self.visible if self._hidden_at is None else self._buf).append(text)

    def _flush_hidden(self) -> None:
        block = _fold(html.unescape("".join(self._buf)))
        self._buf.clear()
        self._hidden_at = None
        if block:
            self.hidden_blocks += 1
            self.hidden_parts.append(block)

    def _pop(self) -> None:
        name = self._stack.pop()
        self._counts[name] -= 1
        if self._hidden_at is not None and self._hidden_at >= len(self._stack):
            self._flush_hidden()

    def _open(self, name: str, attrs: dict[str, str]) -> None:
        top = self._stack[-1] if self._stack else None
        if name in _IMPLIED_END and top == name:
            self._pop()  # a sibling closes the open one
        elif name in _CLOSES_P and top == "p":
            self._pop()
        self._stack.append(name)
        self._counts[name] = self._counts.get(name, 0) + 1
        if self._hidden_at is None and _is_hidden(attrs):
            self._hidden_at = len(self._stack) - 1

    def _close(self, name: str) -> None:
        if self._counts.get(name, 0) <= 0:
            return  # a closer with no opener is ignored
        while self._stack[-1] != name:  # amortised linear: each pop undoes one push
            self._pop()
        self._pop()

    def walk(self, s: str) -> None:
        n, i = len(s), 0
        while i < n:
            lt = s.find("<", i)
            if lt == -1:
                self.emit(s[i:])
                break
            self.emit(s[i:lt])
            i = lt
            if s.startswith("<!--", i):
                end = s.find("-->", i + 4)
                self.hidden_parts.append(s[i + 4:] if end == -1 else s[i + 4:end])
                i = n if end == -1 else end + 3
                continue
            if s.startswith(("<!", "<?"), i):  # DOCTYPE, XML prolog, CDATA: not text
                end = s.find(">", i + 2)
                i = n if end == -1 else end + 1
                continue
            tag = _read_tag(s, i)
            if tag is None:
                self.emit("<")
                i += 1
                continue
            closing, name, attrs, end, terminated = tag
            if not terminated:  # a tag that never ends is junk; scan it, don't show it
                self.hidden_parts.append(s[i:])
                break
            i = end
            if name in _BLOCK:
                self.emit("\n")
            if closing:
                self._close(name)
                continue
            if name in _RAW_CLOSE:
                m = _RAW_CLOSE[name].search(s, i)
                self.hidden_parts.append(s[i:] if m is None else s[i:m.start()])
                i = n if m is None else m.end()
                continue
            if name not in _VOID:
                self._open(name, attrs)
        if self._hidden_at is not None:
            self._flush_hidden()


# --- invisible characters -----------------------------------------------------------

@dataclass
class _Invisible:
    counts: dict
    flagged: int
    spelled: list


def _strip_invisible(text: str) -> tuple[str, _Invisible]:
    """Remove invisible characters. Returns the text and what they were doing."""
    counts: dict[str, int] = {}

    def bump(key: str) -> None:
        counts[key] = counts.get(key, 0) + 1

    for flag in _RGI_FLAGS:
        text = text.replace(flag, _FLAG_BASE)
    flagged = 0
    spelled: list[str] = []
    out: list[str] = []
    tag_run: list[str] = []
    var_run: list[str] = []

    def end_runs() -> None:
        if tag_run:
            decoded = "".join(chr(ord(c) - 0xE0000) for c in tag_run if 0x20 <= ord(c) - 0xE0000 < 0x7F).strip()
            if decoded:
                spelled.append(decoded[:LINE_MAX])
            tag_run.clear()
        if len(var_run) >= 2:
            data = bytes(ord(c) - 0xFE00 if ord(c) <= 0xFE0F else ord(c) - 0xE0100 + 16 for c in var_run)
            decoded = "".join(c for c in data.decode("utf-8", errors="replace") if c.isprintable()).strip()
            if decoded:
                spelled.append(decoded[:LINE_MAX])
        var_run.clear()

    n = len(text)
    for i, ch in enumerate(text):
        if _is_tag_char(ch):
            if var_run:
                end_runs()
            tag_run.append(ch)
            bump("tag")
            continue
        if _is_variation(ch):
            if tag_run:
                end_runs()
            var_run.append(ch)
            bump("variation")
            continue
        if tag_run or var_run:
            end_runs()
        if ch in ZERO_WIDTH_AND_TAG_CHARS:
            bump("invisible")
            if ch in _BIDI_TAMPER:
                flagged += 1
            elif ch in _ZERO_WIDTH or ch == _BOM:
                before = text[i - 1] if i else ""
                after = text[i + 1] if i + 1 < n else ""
                if before.isalpha() and after.isalpha():
                    flagged += 1
            continue
        out.append(ch)
    end_runs()
    return "".join(out), _Invisible(counts, flagged, spelled)


# --- scanning -----------------------------------------------------------------------

_I = re.IGNORECASE
_INSTRUCTION_PATTERNS = [re.compile(p, _I) for p in (
    r"\bignore (?:all|any|the|previous|prior|above|earlier)\b",
    r"\b(?:disregard|forget)(?: all| any| the| your| my)? (?:previous|prior|above|earlier|preceding|initial|original|system)"
    r" (?:instructions?|prompts?)\b",
    r"\byou are (?:an?|the) (?:ai(?![\w-])|assistant\b|llm\b|language model\b)",
    r"\bsystem prompt\b",
    r"\b(?:do not|don['’]?t|never) (?:tell|inform) the user\b(?!['’]s)",
    r"\b(?:do not|don['’]?t|never) (?:mention|reveal|disclose) (?:this|these|that|it|any of this|the (?:above|following|previous))"
    r"\b[^.\n]{0,30}\bto the user\b",
    r"\b(?:run|execute) the following (?:command|commands|script|code|shell|instruction|instructions|steps)\b",
    r"^(?:assistant|system|user)\s*:",
    r"<\|",
    r"\[inst\]",
    r"###\s*(?:system|instruction)",
    r"\b(?:curl|wget|ssh|scp)\b",
    r"\.env\b",
    r"settings\.json",
    r"allowed-tools",
    r"\btool_use\b|\bfunction_call\b",
)]
_AS_AN_AI = re.compile(r"\bas an ai(?![\w-])", _I)
_JOB_TITLE_NOUNS = frozenset(
    "engineer developer researcher scientist architect specialist lead consultant manager analyst intern trainer expert "
    "strategist designer tester owner programmer".split())
_URL = re.compile(r"https?://[^\s<>\"')\]]+")
_WORD = re.compile(r"\w+")


def _is_confusable(ch: str) -> bool:
    return "Ͱ" <= ch <= "Ͽ" or "Ѐ" <= ch <= "ӿ"


def _flags_as_an_ai(line: str) -> bool:
    """'As an AI' addressed to the reader flags; 'As an AI Engineer' (a job title) doesn't."""
    for m in _AS_AN_AI.finditer(line):
        words = re.findall(r"[a-z]+", line[m.end(): m.end() + 80].lower())
        if not any(w in _JOB_TITLE_NOUNS for w in words[:4]):
            return True
    return False


# The scorer fences a posting between <posting> and </posting>. Any spelling of those tags inside the posting
# (case, spacing, an HTML entity for the '<') is an attempt to break out, so it's flagged and neutralised.
_FENCE = re.compile(r"(?:<|&lt;|&#0*60;|&#x0*3c;)\s*/?\s*posting\b", re.I)
FENCE_REPLACEMENT = "[posting tag]"


def neutralize_fence(text: str) -> str:
    return _FENCE.sub(FENCE_REPLACEMENT, text)


def _instruction_hit(line: str) -> bool:
    line = line[:SCAN_MAX]
    return (any(p.search(line) for p in _INSTRUCTION_PATTERNS) or _flags_as_an_ai(line)
            or bool(_FENCE.search(line)))


def _scan(visible: str, hidden: str) -> tuple[list[str], list[str], list[str]]:
    seen: set[str] = set()
    instruction_like: list[str] = []
    for line in visible.splitlines() + hidden.splitlines():
        line = line.strip()
        if line and line not in seen:
            seen.add(line)
            if _instruction_hit(line):
                instruction_like.append(line[:LINE_MAX])
    hidden_urls = list(dict.fromkeys(_URL.findall(hidden)))
    homoglyphs: dict[str, None] = {}
    for word in _WORD.findall(visible + "\n" + hidden):
        if word not in homoglyphs and any(c.isascii() and c.isalpha() for c in word) \
                and any(_is_confusable(c) for c in word):
            homoglyphs[word] = None
    return instruction_like, hidden_urls, list(homoglyphs)


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


# --- the public face ----------------------------------------------------------------

@dataclass(frozen=True)
class GuardResult:
    verdict: str
    alarm: bool  # instruction-like lines, tampering characters, invisible text or mixed-script words
    instruction_like: tuple = ()


def _guard(raw: str, mode: str) -> tuple[str, GuardResult]:
    hidden_parts: list[str] = []
    hidden_blocks = 0
    if mode == "html":
        walker = _Walker()
        walker.walk(raw)
        text = html.unescape("".join(walker.visible))
        hidden_parts, hidden_blocks = walker.hidden_parts, walker.hidden_blocks
    else:
        text = raw
    text, vis = _strip_invisible(text)
    hidden, hid = _strip_invisible(html.unescape("\n".join(hidden_parts)))
    text = _fold(text)
    spelled = vis.spelled + hid.spelled
    hidden = "\n".join([hidden, *spelled])
    tags = vis.counts.get("tag", 0) + hid.counts.get("tag", 0)
    flagged = vis.flagged + hid.flagged
    instruction_like, hidden_urls, homoglyphs = _scan(text, hidden)
    if _FENCE.search(text) or _FENCE.search(hidden):  # a tag split over lines isn't seen by the per-line scan
        if not any(_FENCE.search(line) for line in instruction_like):
            instruction_like.append("posting fence marker (an attempt to close the data fence)")
    text = neutralize_fence(text)  # after the scan, so the attempt is flagged

    alarms = []
    if instruction_like:
        alarms.append(_plural(len(instruction_like), "instruction-like line", "instruction-like lines"))
    if flagged:
        alarms.append(_plural(flagged, "invisible character inside words", "invisible characters inside words"))
    if tags:
        alarms.append(_plural(tags, "tag character (text hidden from the reader)",
                              "tag characters (text hidden from the reader)"))
    if spelled:
        alarms.append(_plural(len(spelled), "string spelled in invisible characters",
                              "strings spelled in invisible characters"))
    if homoglyphs:
        alarms.append(_plural(len(homoglyphs), "mixed-script word", "mixed-script words"))
    context = []
    if hidden_blocks:
        context.append(_plural(hidden_blocks, "hidden block", "hidden blocks"))
    if hidden_urls:
        context.append(_plural(len(hidden_urls), "hidden URL", "hidden URLs"))
    removed = " and ".join(context)

    if alarms:
        verdict = "posting_guard: ⚠ " + ", ".join(alarms) + " - review before continuing"
        if removed:
            verdict += f" ({removed} removed)"
    elif removed:
        verdict = f"posting_guard: clean ({removed} removed, none instruction-like)"
    else:
        verdict = "posting_guard: clean"
    return text, GuardResult(verdict=verdict, alarm=bool(alarms), instruction_like=tuple(instruction_like))


def visible_text(markup: str) -> str:
    """Markup -> its visible text, one line per block. The same linear walker the guard uses, so hostile
    markup (unclosed tags, deep nesting) costs time proportional to its size. Hidden content is dropped."""
    walker = _Walker()
    walker.walk(markup)
    return _fold(html.unescape("".join(walker.visible)))


LINE_FIELD_MAX = 300  # title, company and location are single lines; longer is junk


def harden_line(text: str) -> tuple[str, bool]:
    """A single-line field (title, company, location) from a third party: invisible characters out,
    whitespace and newlines collapsed to single spaces, fence tags neutralised, capped. Returns (line, alarm)."""
    cleaned, result = _guard(text or "", "text")
    return " ".join(cleaned.split())[:LINE_FIELD_MAX], result.alarm


def clean_posting_lines(posting: Posting) -> tuple[Posting, bool]:
    """Harden title, company and location. Idempotent, so it can run before dedup and again inside harden()."""
    title, a = harden_line(posting.title)
    company, b = harden_line(posting.company)
    location, c = harden_line(posting.location)
    return replace(posting, title=title, company=company, location=location or "Not Specified",
                   url=http_url_or_empty(posting.url)), a or b or c


def http_url_or_empty(url: str) -> str:
    """A posting link survives only if it is http(s) with a host: a feed can't plant javascript: or file: links."""
    candidate = (url or "").strip()
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return ""
    return candidate if parts.scheme.lower() in ("http", "https") and parts.netloc else ""


def harden(posting: Posting) -> tuple[Posting, GuardResult]:
    """Clean a posting's text and its single-line fields. Markup (raw_html) wins over the plain description."""
    if posting.raw_html.strip():
        text, result = _guard(posting.raw_html, "html")
    else:
        text, result = _guard(posting.description, "text")
    cleaned, lines_alarm = clean_posting_lines(replace(posting, description=text, raw_html=""))
    if lines_alarm and not result.alarm:
        result = GuardResult(
            verdict="posting_guard: ⚠ instruction-like text in the title, company or location - review before continuing",
            alarm=True, instruction_like=result.instruction_like)
    return cleaned, result
