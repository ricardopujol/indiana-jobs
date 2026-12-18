"""The editable side of a CV draft: what a form shows, and what a form's answer turns into.

The dashboard's CV tab (a later lane) calls this module; there's no HTTP and no UI here.
``job_folder`` must be a trusted, resolved path: nothing here checks containment, so the caller maps
a job id to its folder (and rejects ``..``) itself.

* ``editable_view(job_folder)`` reads the folder's ``adapted.json`` and returns JSON-ready fields.
  Every text comes from the master snapshot saved inside adapted.json, never from today's vault.
* ``apply_edits(job_folder, edits)`` turns the form's answer (the same shape) into a valid
  ``AdaptedCV``. It never writes. The caller passes the result to ``rerender.rerender(folder, adapted,
  pdf=True)``.
* ``restore_version(job_folder, n)`` re-renders version n with version n's own master, supplemental
  and render settings, so "Back to version n" is itself a new, undoable version.
* ``has_editable(job_folder)``: True when the folder has an adapted.json that looks usable (the oldest
  drafts have none).

The guiding rule: an edit never loses text or picks the person didn't touch. Hiding something keeps
what's behind it (its order and rewrites), so showing it again restores it.

The shape of ``editable_view`` (a ``bullet`` is ``{"id", "text", "master_text", "shown"}``)::

    {
      "revision": str,            # send it back unchanged; a draft that changed since raises Stale
      "summary": {"text": str, "locked_sentence": str | None, "locked_intact": bool | None,
                  "parts": [{"text": str, "locked": bool}, ...]},
      "companies": [{"index": int, "name": str, "role": str, "shown": bool, "transferable": bool,
                     "bullets": [bullet, ...],            # the company's direct bullets
                     "projects": [{"index": int, "name": str, "shown": bool, "bullets": [bullet, ...]}]}],
      "skills": [{"key": str, "label": str, "shown": bool,
                  "items": [{"name": str, "shown": bool}, ...]}],
      "soft_skills": [{"index": int, "category": str, "description": str, "shown": bool}],
      "credits": [{"index": int, "title": str, "shown": bool}],
      "versions": [{"n": int, "modified": "<ISO 8601 UTC>"}]      # newest first; ignored by apply_edits
    }

Lists are in display order: what the CV shows first, in its order, then what's hidden (``shown:
false``) in master order. A hidden company, project or category keeps its picks: its bullets (or items)
marked shown are what comes back when it's shown again. ``apply_edits`` reads the answer in list order
and keeps what has ``shown: true``. Every master company, project, bullet, skill category and item,
soft skill and credit must come back (shown or not): a form that lost one is broken, so that's an
error, not a deletion. Only the keys listed above matter in the answer: an unknown top-level key is an
error, an unknown key inside an item is ignored.

The summary: ``locked_sentence`` is the one sentence allowed to state years of experience, and
``locked_intact`` says whether the text holds it exactly once (None when there's no such sentence), so
the UI can show it read-only. Editing it isn't blocked: the validator reports it as an error in the
re-render result, like any hand edit. ``{{LOCKED}}`` in a submitted summary is filled with the
sentence; the sentence twice, or ``{{LOCKED}}`` with no sentence to fill it, is ``Invalid``.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from src import rerender
from src.renderer import _humanize_category
from src.rerender import Invalid, RerenderError, RerenderResult, Saved
from src.schema import AdaptedCV, ExperienceAdaptation, ProjectAdaptation, Responsibility
from src.time_words import LOCKED_PLACEHOLDER, fill_locked

MAX_BULLET_CHARS = 1000
MAX_SUMMARY_CHARS = 3000
MAX_ERRORS = 50
MAX_ECHO_CHARS = 80

_TOP_KEYS = {"revision", "summary", "companies", "skills", "soft_skills", "credits", "versions"}
_NEWLINES = re.compile(r"\r\n|\r|\u0085")
# Invisible or direction-changing characters that have no place in a CV line.
_REJECTED = set("​‌‍⁠﻿‎‏؜  ")
_REJECTED.update(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))

__all__ = [
    "MAX_BULLET_CHARS", "MAX_SUMMARY_CHARS", "Stale", "apply_edits", "build_adapted", "editable_view",
    "has_editable", "restore_version", "view_of",
]


class Stale(Invalid):
    """The draft changed since the form was loaded (its ``revision`` doesn't match): reload and redo."""


# --- the view ----------------------------------------------------------------------------


def has_editable(job_folder: Path) -> bool:
    """True when ``job_folder`` has an adapted.json that parses as a saved draft (schema, adapted and
    master present). A cheap check for a job list; ``editable_view`` still validates in full."""
    try:
        data = json.loads((Path(job_folder) / rerender.ADAPTED_JSON).read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(data, dict) and data.get("schema") == rerender.SCHEMA_VERSION
        and isinstance(data.get("adapted"), dict) and isinstance(data.get("master"), dict)
    )


def editable_view(job_folder: Path) -> dict[str, Any]:
    """The folder's editable fields as JSON-ready data (see the module docstring for the shape).

    Raises ``rerender.NotFound`` without an adapted.json and ``rerender.Invalid`` if it's damaged.
    """
    job_folder = Path(job_folder)
    return view_of(rerender.load_saved(job_folder), versions=_list_versions(job_folder))


def view_of(saved: Saved, versions: Sequence[dict[str, Any]] = ()) -> dict[str, Any]:
    """``editable_view`` for an already loaded draft (``versions`` is passed through)."""
    master, adapted = saved.master, saved.adapted
    return {
        "revision": saved.revision,
        "summary": _summary_view(saved),
        "companies": _companies_view(saved),
        "skills": _skills_view(saved),
        "soft_skills": [
            {"index": i, "category": master.soft_skills[i].category,
             "description": master.soft_skills[i].description, "shown": shown}
            for i, shown in _shown_then_rest(adapted.soft_skills_selected, len(master.soft_skills))
        ],
        "credits": [
            {"index": i, "title": credits[i].title, "shown": shown}
            for credits in [saved.supplemental.credits]
            for i, shown in _shown_then_rest(adapted.selected_credits_in_order, len(credits))
        ],
        "versions": list(versions),
    }


def _list_versions(job_folder: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    d = job_folder / rerender.VERSIONS_DIR
    if d.is_dir():
        for p in d.iterdir():
            m = rerender.VERSION_JSON_RE.fullmatch(p.name)
            if m:
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                found.append({"n": int(m.group(1)),
                              "modified": datetime.fromtimestamp(mtime, timezone.utc).isoformat()})
    return sorted(found, key=lambda v: -v["n"])


def _shown_then_rest(chosen: Sequence[int], total: int) -> list[tuple[int, bool]]:
    """(index, shown): the valid chosen indices in their order, then every other index in master order."""
    out: list[tuple[int, bool]] = []
    seen: set[int] = set()
    for i in chosen:
        if 0 <= i < total and i not in seen:
            seen.add(i)
            out.append((i, True))
    out.extend((i, False) for i in range(total) if i not in seen)
    return out


def _squash(text: str) -> str:
    return " ".join(text.split())


def _locked_sentence(saved: Saved) -> Optional[str]:
    adapted = saved.adapted
    lock = saved.master.professional_summary.lock_for(adapted.role_archetype, adapted.language.value)
    return lock.strip() if lock and lock.strip() else None


def _summary_view(saved: Saved) -> dict[str, Any]:
    text = saved.adapted.summary_text
    lock = _locked_sentence(saved)
    parts: list[dict[str, Any]] = []
    at = text.find(lock) if lock else -1
    if lock and at >= 0:
        for chunk, locked in ((text[:at], False), (lock, True), (text[at + len(lock):], False)):
            if chunk:
                parts.append({"text": chunk, "locked": locked})
    elif text:
        parts.append({"text": text, "locked": False})
    intact = None if lock is None else _squash(text).count(_squash(lock)) == 1
    return {"text": text, "locked_sentence": lock, "locked_intact": intact, "parts": parts}


def _stored_text(rewrites: dict[str, str], r: Responsibility) -> str:
    """What the bullet says now: its rewrite, or the master text when there's none (or a blank one)."""
    rw = rewrites.get(r.id)
    return rw if rw and rw.strip() else r.text


def _bullets_view(resps: Sequence[Responsibility], shown_ids: Sequence[str], rewrites: dict[str, str]) -> list[dict[str, Any]]:
    by_id = {r.id: r for r in resps}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(r: Responsibility, shown: bool) -> None:
        seen.add(r.id)
        out.append({"id": r.id, "text": _stored_text(rewrites, r), "master_text": r.text, "shown": shown})

    for rid in shown_ids:
        if rid in by_id and rid not in seen:
            add(by_id[rid], True)
    for r in resps:
        if r.id not in seen:
            add(r, False)
    return out


def _by_index(items: Sequence[Any], attr: str, total: int) -> dict[int, Any]:
    """The first item per valid index."""
    out: dict[int, Any] = {}
    for it in items:
        i = getattr(it, attr)
        if 0 <= i < total:
            out.setdefault(i, it)
    return out


def _companies_view(saved: Saved) -> list[dict[str, Any]]:
    master, adapted = saved.master, saved.adapted
    total = len(master.work_experience)
    shown_entries = _by_index(adapted.experience_order, "company_index", total)
    stash = _by_index(adapted.hidden_companies, "company_index", total)
    out: list[dict[str, Any]] = []
    for ci, shown in _shown_then_rest([e.company_index for e in adapted.experience_order], total):
        exp = master.work_experience[ci]
        entry: Optional[ExperienceAdaptation] = shown_entries.get(ci) or stash.get(ci)
        transferable = ci in adapted.transferable_companies
        company: dict[str, Any] = {
            "index": ci, "name": exp.company, "role": exp.role, "shown": shown,
            "transferable": transferable, "bullets": [], "projects": [],
        }
        if not transferable:
            company["bullets"] = _bullets_view(
                exp.responsibilities,
                entry.direct_responsibility_ids_in_order if entry else [],
                entry.direct_responsibility_rewrites if entry else {},
            )
            company["projects"] = _projects_view(exp.projects, entry)
        out.append(company)
    return out


def _projects_view(projects: Sequence[Any], entry: Optional[ExperienceAdaptation]) -> list[dict[str, Any]]:
    total = len(projects)
    chosen = entry.projects_in_order if entry else []
    picks = {**_by_index(entry.hidden_projects if entry else [], "project_index", total),
             **_by_index(chosen, "project_index", total)}
    out: list[dict[str, Any]] = []
    for pi, shown in _shown_then_rest([p.project_index for p in chosen], total):
        pe = picks.get(pi)
        out.append({
            "index": pi, "name": projects[pi].title, "shown": shown,
            "bullets": _bullets_view(
                projects[pi].responsibilities,
                pe.responsibility_ids_in_order if pe else [],
                pe.responsibility_rewrites if pe else {},
            ),
        })
    return out


def _skill_universe(saved: Saved) -> dict[str, list[str]]:
    """Every category the draft knows and every item each could show: the master's, plus what the
    adapter put there (an automation skill group isn't a master category)."""
    adapted, master = saved.adapted, saved.master
    universe: dict[str, list[str]] = {}

    def add(key: str, items: Sequence[str]) -> None:
        have = universe.setdefault(key, [])
        have.extend(i for i in items if i not in have)

    for key, items in master.technical_skills.items():
        add(key, items)
    for key in adapted.technical_skills_order:
        add(key, [])
    for key, items in adapted.technical_skills_items_order.items():
        add(key, items)
    for key, items in adapted.skill_groups.items():
        add(key, items)
    return universe


def _current_items(saved: Saved, key: str) -> list[str]:
    """The items a category shows now, the way the renderer picks them. A category that isn't shown
    keeps the items it was last given (none if it never had any)."""
    adapted = saved.adapted
    explicit = list(adapted.technical_skills_items_order.get(key) or [])
    if explicit or key not in adapted.technical_skills_order:
        return explicit
    return [i for i in saved.master.technical_skills.get(key, []) if i not in adapted.hidden_skills]


def _skills_view(saved: Saved) -> list[dict[str, Any]]:
    adapted = saved.adapted
    universe = _skill_universe(saved)
    shown_keys = [k for k in dict.fromkeys(adapted.technical_skills_order) if _current_items(saved, k)]
    out: list[dict[str, Any]] = []
    for key in [*shown_keys, *(k for k in universe if k not in shown_keys)]:
        current = _current_items(saved, key)
        label = adapted.skill_labels.get(key)
        out.append({
            "key": key, "label": label.upper() if label else _humanize_category(key),
            "shown": key in shown_keys,
            "items": [{"name": i, "shown": True} for i in current]
            + [{"name": i, "shown": False} for i in universe[key] if i not in current],
        })
    return out


# --- the edits ---------------------------------------------------------------------------


def apply_edits(job_folder: Path, edits: dict[str, Any]) -> AdaptedCV:
    """Turn the form's answer (the shape ``editable_view`` returns) into a valid ``AdaptedCV``.

    Raises ``Stale`` when the draft changed since the form's ``revision`` and ``rerender.Invalid``
    (with ``errors``) for bad input. It never writes to disk. Fields the form doesn't edit (the diff
    log, AI project picks, role archetype...) stay as adapted.json has them.
    """
    return build_adapted(rerender.load_saved(Path(job_folder)), edits)


class _Errors:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.more = 0

    def add(self, loc: Sequence[Any], msg: str) -> None:
        if len(self.items) < MAX_ERRORS:
            self.items.append({"loc": [str(p) for p in loc], "msg": msg})
        else:
            self.more += 1

    def raise_if_any(self) -> None:
        if not self.items:
            return
        shown = "; ".join(f"{'.'.join(e['loc'])}: {e['msg']}" for e in self.items[:5])
        extra = len(self.items) - 5 + self.more
        if self.more:
            self.items.append({"loc": [], "msg": f"and {self.more} more"})
        raise Invalid(f"The edits are invalid ({shown}{f' and {extra} more' if extra > 0 else ''}).", self.items)


def _short(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= MAX_ECHO_CHARS else text[:MAX_ECHO_CHARS] + "..."


def _list(err: _Errors, value: Any, loc: Sequence[Any]) -> list[Any]:
    if isinstance(value, list):
        return value
    err.add(loc, "must be a list")
    return []


def _dict(err: _Errors, value: Any, loc: Sequence[Any]) -> Optional[dict[str, Any]]:
    if isinstance(value, dict):
        return value
    err.add(loc, "must be an object")
    return None


def _newlines(text: str) -> str:
    return _NEWLINES.sub("\n", text)


def _bad_char(ch: str) -> bool:
    o = ord(ch)
    if ch in _REJECTED or 0xFDD0 <= o <= 0xFDEF or (o & 0xFFFE) == 0xFFFE:
        return True
    return unicodedata.category(ch) in ("Cc", "Cs") and ch not in "\n\t"


def _clean(err: _Errors, value: Any, loc: Sequence[Any], cap: int, *, required: bool) -> Optional[str]:
    """New text: newlines normalised, trimmed; None (after reporting) when it isn't usable."""
    if not isinstance(value, str):
        err.add(loc, "must be a string")
        return None
    text = _newlines(value)
    if len(text) > cap:
        err.add(loc, f"is too long ({len(text)} characters; the limit is {cap})")
        return None
    if any(_bad_char(ch) for ch in text):
        err.add(loc, "has control, invisible or direction-changing characters")
        return None
    text = text.strip()
    if required and not text:
        err.add(loc, "can't be empty")
        return None
    return text


def _flag(err: _Errors, item: dict[str, Any], loc: Sequence[Any]) -> bool:
    shown = item.get("shown")
    if not isinstance(shown, bool):
        err.add([*loc, "shown"], "must be true or false")
        return False
    return shown


def _index(err: _Errors, item: dict[str, Any], loc: Sequence[Any], total: int, seen: set[int]) -> Optional[int]:
    i = item.get("index")
    if type(i) is not int or not 0 <= i < total:
        err.add([*loc, "index"], f"unknown index {_short(i)}")
        return None
    if i in seen:
        err.add([*loc, "index"], f"index {i} is listed twice")
        return None
    seen.add(i)
    return i


def _require_all(err: _Errors, loc: Sequence[Any], seen: set[Any], expected: Sequence[Any], label: str) -> None:
    for x in expected:
        if x not in seen:
            err.add(loc, f"{label} {_short(x)} is missing")


def _bullets_edit(
    err: _Errors, value: Any, loc: Sequence[Any], resps: Sequence[Responsibility], stored: dict[str, str],
) -> tuple[list[str], dict[str, str]]:
    """(ids to show, in order; rewrites of every bullet, shown or not).

    A text that's what the bullet says now keeps its stored rewrite as it is; one equal to the master
    text has no rewrite; anything else is new text and is checked. A hidden bullet keeps its rewrite.
    """
    by_id = {r.id: r for r in resps}
    ids: list[str] = []
    rewrites: dict[str, str] = {}
    seen: set[str] = set()
    for n, raw in enumerate(_list(err, value, loc)):
        at = [*loc, n]
        b = _dict(err, raw, at)
        if b is None:
            continue
        rid = b.get("id")
        if not isinstance(rid, str) or rid not in by_id:
            err.add([*at, "id"], f"unknown bullet id {_short(rid)}")
            continue
        if rid in seen:
            err.add([*at, "id"], f"bullet {rid} is listed twice")
            continue
        seen.add(rid)
        shown = _flag(err, b, at)
        text = b.get("text")
        if not isinstance(text, str):
            err.add([*at, "text"], "must be a string")
            continue
        if shown:
            ids.append(rid)
        now = _newlines(text).strip()
        if now == _newlines(_stored_text(stored, by_id[rid])).strip():
            if stored.get(rid) and stored[rid].strip():
                rewrites[rid] = stored[rid]
        elif now != _newlines(by_id[rid].text).strip():
            new = _clean(err, text, [*at, "text"], MAX_BULLET_CHARS, required=shown)
            if new:
                rewrites[rid] = new
    if isinstance(value, list):
        _require_all(err, loc, seen, list(by_id), "bullet")
    return ids, rewrites


def _top(err: _Errors, saved: Saved, edits: Any) -> dict[str, Any]:
    if not isinstance(edits, dict):
        raise Invalid("The edits must be an object.", [{"loc": [], "msg": "must be an object"}])
    unknown = sorted(str(k) for k in edits if k not in _TOP_KEYS)
    for k in unknown[:MAX_ERRORS]:
        err.add([k], "unknown field")
    err.raise_if_any()
    rev = edits.get("revision")
    if not isinstance(rev, str) or not rev:
        raise Invalid("The edits need the revision the form was loaded with.",
                      [{"loc": ["revision"], "msg": "must be the revision from the view"}])
    if rev != saved.revision:
        raise Stale("This draft changed since the form was loaded; reload it and redo the edit.",
                    [{"loc": ["revision"], "msg": "stale"}])
    return edits


def _summary_edit(err: _Errors, saved: Saved, raw: Any) -> dict[str, Any]:
    s = _dict(err, raw, ["summary"])
    if s is None:
        return {}
    loc = ["summary", "text"]
    text = s.get("text")
    if not isinstance(text, str):
        err.add(loc, "must be a string")
        return {}
    if _newlines(text).strip() == _newlines(saved.adapted.summary_text).strip():
        return {}   # untouched: kept byte for byte
    new = _clean(err, text, loc, MAX_SUMMARY_CHARS, required=True)
    if new is None:
        return {}
    lock = _locked_sentence(saved)
    if LOCKED_PLACEHOLDER in new:
        if lock is None:
            err.add(loc, f"uses {LOCKED_PLACEHOLDER}, but this CV has no locked sentence to fill it with")
            return {}
        new = fill_locked(new, lock)
    if lock and _squash(new).count(_squash(lock)) > 1:
        err.add(loc, "states the locked sentence more than once")
        return {}
    return {"summary_text": new}


def _project_edit(
    err: _Errors, value: Any, loc: Sequence[Any], projects: Sequence[Any], entry: Optional[ExperienceAdaptation],
) -> tuple[list[ProjectAdaptation], list[ProjectAdaptation]]:
    """(shown projects in order, hidden projects that keep picks)."""
    total = len(projects)
    stored = {**_by_index(entry.hidden_projects if entry else [], "project_index", total),
              **_by_index(entry.projects_in_order if entry else [], "project_index", total)}
    shown_out: list[ProjectAdaptation] = []
    hidden_out: list[ProjectAdaptation] = []
    seen: set[int] = set()
    for k, raw in enumerate(_list(err, value, loc)):
        at = [*loc, k]
        p = _dict(err, raw, at)
        if p is None:
            continue
        pi = _index(err, p, at, total, seen)
        shown = _flag(err, p, at)
        if pi is None:
            continue
        old = stored.get(pi)
        ids, rw = _bullets_edit(err, p.get("bullets"), [*at, "bullets"], projects[pi].responsibilities,
                                old.responsibility_rewrites if old else {})
        pick = ProjectAdaptation(project_index=pi, responsibility_ids_in_order=ids, responsibility_rewrites=rw)
        if shown:
            shown_out.append(pick)
        elif ids or rw:
            hidden_out.append(pick)
    if isinstance(value, list):
        _require_all(err, loc, seen, range(total), "project")
    return shown_out, hidden_out


def _experience_edit(
    err: _Errors, saved: Saved, value: Any,
) -> tuple[list[ExperienceAdaptation], list[ExperienceAdaptation]]:
    """(shown companies in order, hidden companies that keep picks)."""
    master, adapted = saved.master, saved.adapted
    total = len(master.work_experience)
    stored = {**_by_index(adapted.hidden_companies, "company_index", total),
              **_by_index(adapted.experience_order, "company_index", total)}
    shown_out: list[ExperienceAdaptation] = []
    hidden_out: list[ExperienceAdaptation] = []
    seen: set[int] = set()
    for n, raw in enumerate(_list(err, value, ["companies"])):
        at = ["companies", n]
        c = _dict(err, raw, at)
        if c is None:
            continue
        ci = _index(err, c, at, total, seen)
        shown = _flag(err, c, at)
        if ci is None:
            continue
        exp, old = master.work_experience[ci], stored.get(ci)
        if ci in adapted.transferable_companies:   # shows its transferable bullets: only on or off
            if shown:
                shown_out.append(ExperienceAdaptation(company_index=ci))
            continue
        ids, rw = _bullets_edit(err, c.get("bullets"), [*at, "bullets"], exp.responsibilities,
                                old.direct_responsibility_rewrites if old else {})
        projects, hidden_projects = _project_edit(err, c.get("projects"), [*at, "projects"], exp.projects, old)
        entry = ExperienceAdaptation(
            company_index=ci, projects_in_order=projects, direct_responsibility_ids_in_order=ids,
            direct_responsibility_rewrites=rw, hidden_projects=hidden_projects)
        if shown:
            shown_out.append(entry)
        elif ids or rw or projects or hidden_projects:
            hidden_out.append(entry)
    if isinstance(value, list):
        _require_all(err, ["companies"], seen, range(total), "company")
    return shown_out, hidden_out


def _skills_edit(err: _Errors, saved: Saved, value: Any) -> tuple[list[str], dict[str, list[str]]]:
    universe = _skill_universe(saved)
    order: list[str] = []
    items_order: dict[str, list[str]] = {}
    seen: set[str] = set()
    for n, raw in enumerate(_list(err, value, ["skills"])):
        at = ["skills", n]
        s = _dict(err, raw, at)
        if s is None:
            continue
        key = s.get("key")
        if not isinstance(key, str) or key not in universe:
            err.add([*at, "key"], f"unknown skill category {_short(key)}")
            continue
        if key in seen:
            err.add([*at, "key"], f"category {key} is listed twice")
            continue
        seen.add(key)
        shown = _flag(err, s, at)
        names: list[str] = []
        shown_items: list[str] = []
        for m, item_raw in enumerate(_list(err, s.get("items"), [*at, "items"])):
            item = _dict(err, item_raw, [*at, "items", m])
            if item is None:
                continue
            name = item.get("name")
            if not isinstance(name, str) or name not in universe[key]:
                err.add([*at, "items", m, "name"], f"unknown skill {_short(name)} for {key}")
            elif name in names:
                err.add([*at, "items", m, "name"], f"skill {_short(name)} is listed twice")
            else:
                names.append(name)
                if _flag(err, item, [*at, "items", m]):
                    shown_items.append(name)
        if isinstance(s.get("items"), list):
            _require_all(err, [*at, "items"], set(names), universe[key], "skill")
        if shown_items:   # an empty list would make the renderer fall back to the master's items
            items_order[key] = shown_items
            if shown:
                order.append(key)
    if isinstance(value, list):
        _require_all(err, ["skills"], seen, list(universe), "category")
    return order, items_order


def _picks(err: _Errors, value: Any, loc: Sequence[Any], total: int) -> list[int]:
    """The shown indices of a list of ``{"index", "shown"}``, in order; every index must appear once."""
    chosen: list[int] = []
    seen: set[int] = set()
    for n, raw in enumerate(_list(err, value, loc)):
        item = _dict(err, raw, [*loc, n])
        if item is None:
            continue
        i = _index(err, item, [*loc, n], total, seen)
        shown = _flag(err, item, [*loc, n])
        if i is not None and shown:
            chosen.append(i)
    if isinstance(value, list):
        _require_all(err, loc, seen, range(total), "item")
    return chosen


def build_adapted(saved: Saved, edits: Any) -> AdaptedCV:
    """``apply_edits`` for an already loaded draft."""
    err = _Errors()
    edits = _top(err, saved, edits)
    updates: dict[str, Any] = _summary_edit(err, saved, edits.get("summary"))
    order, hidden = _experience_edit(err, saved, edits.get("companies"))
    updates["experience_order"], updates["hidden_companies"] = order, hidden
    updates["technical_skills_order"], updates["technical_skills_items_order"] = _skills_edit(
        err, saved, edits.get("skills"))
    # soft skills and credits: optional sections; left as they are when the form doesn't send them
    if "soft_skills" in edits:
        updates["soft_skills_selected"] = _picks(err, edits["soft_skills"], ["soft_skills"], len(saved.master.soft_skills))
    if "credits" in edits:
        updates["selected_credits_in_order"] = _picks(
            err, edits["credits"], ["credits"], len(saved.supplemental.credits))
    err.raise_if_any()
    return AdaptedCV.model_validate(saved.adapted.model_copy(update=updates).model_dump(mode="json"))


# --- going back --------------------------------------------------------------------------


def restore_version(job_folder: Path, n: int) -> RerenderResult:
    """Re-render version ``n`` with a PDF, using that version's own master, supplemental and render
    settings (its content is index-based, so today's snapshot could be a different CV).

    The current state becomes a new version first, so going back can itself be undone. Raises
    ``rerender.NotFound`` for a version that isn't there and ``rerender.Invalid`` for a damaged one
    or a bad number; nothing changes then.
    """
    if type(n) is not int or n < 1:
        raise Invalid("The version number must be a positive whole number.", [{"loc": ["n"], "msg": "not a version number"}])
    job_folder = Path(job_folder)
    saved = rerender.load_saved(job_folder / rerender.VERSIONS_DIR, f"adapted.{n}.json")
    return rerender.rerender(job_folder, saved.adapted, pdf=True, base=saved)
