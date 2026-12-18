# Ported from career-ops (https://github.com/career-ops-hq/career-ops), classify-tier.mjs
# at 8ce89bdc492bd17698c72c6245d0638d7af78d39. JavaScript → Python; logic and regexes unchanged.
#
# MIT License
#
# Copyright (c) 2026 Santiago Fernández de Valderrama
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
#
# Local change: titles are cut to 500 characters first, so a hostile title can't make the
# [a-z]{2,} patterns scan a long run again and again. Security read 2026-11-07: the only
# imports in the .mjs are its CLI helpers; the classifier itself is pure regex logic.
"""Seniority tier of a job title: 'intern', 'entry', 'mid' or 'senior' ('mid' when nothing matches).

In the job hunt this is a HINT passed to the scorer, never a drop: whether a
junior role is acceptable depends on its field (the junior rule), and the
field isn't known until the scorer reads the posting.

Position decides, not rank: English titles put the level first, so the
leftmost marker is the role's own ("Summer Intern, Director of Product" is an
internship). Weight only breaks a tie at the same offset.
"""

from __future__ import annotations

import re

_I = re.IGNORECASE
_TITLE_MAX = 500

_ACRONYMS = (
    (r"\bA\.I\.", "AI"), (r"\bA\.I\b", "AI"), (r"\bA\.\s+I\b", "AI"),
    (r"\bI\.T\.", "IT"), (r"\bI\.T\b", "IT"), (r"\bI\.\s+T\b", "IT"),
    (r"\bi/o\b", "IO"),
)

_MATCHERS = [(re.compile(p, _I), tier, weight) for p, tier, weight in (
    (r"\bchief\b", "senior", 4), (r"\bvp\b", "senior", 4), (r"\bvice\s+president\b", "senior", 4),
    (r"\bdirector\b", "senior", 4), (r"\bprincipal\b", "senior", 4), (r"\bstaff\b", "senior", 4),
    (r"\blead\b", "senior", 4), (r"\bsenior\b", "senior", 4), (r"\bsr\b", "senior", 4), (r"\bsr\.", "senior", 4),
    (r"\bhead\s+of\b", "senior", 4), (r"\b[a-z]{2,}[\s-](iii|iv|v)\b", "senior", 4),
    (r"\bmid-level\b", "mid", 3), (r"\bmid\b", "mid", 3), (r"\b[a-z]{2,}[\s-](ii)\b", "mid", 3),
    (r"\b(l4|l5)\b", "mid", 3),
    (r"\bentry-level\b", "entry", 2), (r"\bentry\b", "entry", 2), (r"\bassociate\b", "entry", 2),
    (r"\bjunior\b", "entry", 2), (r"\b[a-z]{2,}[\s-](i)\b", "entry", 2), (r"\b(l1|l2)\b", "entry", 2),
    (r"\binternship\b", "intern", 1), (r"\bintern\b", "intern", 1), (r"\btrainee\b", "intern", 1),
    (r"\bco-op\b", "intern", 1),
)]

_GRADUATE = re.compile(r"\bgraduate\b", _I)
_PROGRAMME = re.compile(r"\b(program|scheme)\b", _I)
_ASSOCIATE = re.compile(r"\bassociate\b", _I)
_JUNIOR_MARKER = re.compile(r"\b(?:intern(?:ship)?|trainee|co-op|graduate|junior|entry(?:-level)?)\b", _I)
_ASSOCIATE_SENIOR = re.compile(
    r"\s+(?:[a-z]+\s+){0,2}(director|vice\s+president|vp|principal|partner|chief|head\s+of|professor|dean"
    r"|provost|chancellor|superintendent|general\s+counsel)\b", _I)
_BRIDGE = re.compile(
    r"\b(?:intern(?:ship)?|trainee|co-op|graduate|junior|entry(?:-level)?)\s+(?:program|scheme|talent|cohort)\b", _I)
_BRIDGE_SENIOR = re.compile(r"\b(chief|vp|vice\s+president|director|principal|staff|lead|senior|sr\.?|head\s+of|partner)\b", _I)


def classify_tier(title: object) -> str:
    if not isinstance(title, str):
        return "mid"
    t = title[:_TITLE_MAX]
    for pattern, replacement in _ACRONYMS:
        t = re.sub(pattern, replacement, t, flags=_I)

    # Guard (a): "Associate <senior noun>" is senior, unless a junior marker leads the title.
    associate = _ASSOCIATE.search(t)
    if associate:
        junior = _JUNIOR_MARKER.search(t)
        if junior is None or junior.start() > associate.start():
            if _ASSOCIATE_SENIOR.match(t[associate.start() + len("associate"):]):
                return "senior"

    # Guard (b): [junior marker] + [programme noun] + [senior noun] runs the programme.
    if _BRIDGE.search(t):
        if _BRIDGE_SENIOR.search(_BRIDGE.sub(" ", t, count=1).strip()):
            return "senior"

    best: tuple[int, int, str] | None = None  # (index, weight, tier)

    def consider(index: int, weight: int, tier: str) -> None:
        nonlocal best
        if best is None or index < best[0] or (index == best[0] and weight > best[1]):
            best = (index, weight, tier)

    for pattern, tier, weight in _MATCHERS:
        m = pattern.search(t)
        if m:
            consider(m.start(), weight, tier)
    graduate = _GRADUATE.search(t)
    if graduate and _PROGRAMME.search(t):  # a compound condition, positioned on "graduate"
        consider(graduate.start(), 1, "intern")
    return best[2] if best else "mid"
