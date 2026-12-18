"""A private web page over the job store: an inbox with the job's detail beside it, JSON endpoints behind it.

No login: the port is reachable only through an SSH tunnel. Three things keep another web page in the owner's browser
from using it: every POST is JSON under /api/jobs/<id>/ (a form post, the only cross-site POST that needs no
preflight, is refused: there are no form routes), the Host header must be localhost, 127.0.0.1 or [::1] (a rebound
DNS name is refused), and the page can't be framed or load scripts from elsewhere (CSP, X-Frame-Options).

Database writes (labels, stars, queueing) happen here, as the bot's store calls. Writes to the vault (saving a cover
letter, moving old files into `.versions/`) happen under the job-hunt lock and are committed and pushed by the
host's next `hunt.sh bot` pass (see vault_edit.py). Draft CV, Make PDF and the letter writer are queued with
Store.queue_action and run by that same pass.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
from urllib.parse import parse_qs, quote, urlparse

from src import cv_edit, rerender
from src.job_hunt import vault_edit
from src.job_hunt.cover_letter import cover_letter_file
from src.job_hunt.dashboard_page import PAGE
from src.job_hunt.store import _ROW_SQL, LABELS, Store

REASONS = {"location": "Not remote / wrong location", "duplicate": "Already applied / duplicate",
           "dead": "Posting expired or dead link", "not_a_job": "Not a real job posting (article, list, ad)",
           "field": "Not my field", "seniority": "Too senior / too junior", "pay": "Pay too low", "other": "Other"}
log = logging.getLogger(__name__)
TEXT_CAP = 500
BODY_CAP = 200_000   # a request body this big is not a letter


def encode_reason(codes, text: str) -> Optional[str]:
    """JSON for the label row: known codes only (in list order), text capped. None when there is nothing."""
    keep = [c for c in REASONS if c in set(codes)]
    text = (text or "").strip()[:TEXT_CAP]
    return json.dumps({"reasons": keep, "text": text}) if keep or text else None


def reason_text(raw) -> str:
    try:
        d = json.loads(raw or "")
        parts = [REASONS[c] for c in d.get("reasons", []) if c in REASONS] + ([d["text"]] if d.get("text") else [])
    except (ValueError, TypeError, AttributeError, KeyError):
        return ""
    return "; ".join(parts)


TABS = {"review": "To review", "applied": "Applied", "skipped": "Not interested", "all": "All"}
# To review holds only jobs the owner can still mark (status 'new'): an expired match has no label row but
# label_if_new would refuse it, so it shows in All only.
_WHERE = {"review": " AND l.label IS NULL AND s.value = 'new'", "applied": " AND l.label = 'applied'",
          "skipped": " AND l.label = 'skipped'", "all": ""}
_BASE = " WHERE sc.gate = 'kept' AND (sc.score >= 4 OR sc.favorite = 1) AND p.dup_of IS NULL"
_ACTION_WORDS = {"draft_cv": "Draft CV", "draft_cover_letter": "Draft cover letter", "make_pdf": "Make PDF"}
_CV_VIEW_EXTRAS = ("page", "limits")   # what GET /cv adds to cv_edit's view, for the preview and the form
LetterChecker = Callable[[str, Any], dict]   # (letter text, store row) -> {"errors": [...], "warnings": [...], "words": n}


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def list_matches(store: Store, tab: str, q: str = "") -> list:
    sql = _ROW_SQL + _BASE + _WHERE.get(tab, _WHERE["review"])
    args: list = []
    if q:
        sql += " AND (p.title LIKE ? ESCAPE '\\' OR p.company LIKE ? ESCAPE '\\')"
        args += [_like(q)] * 2
    return store.conn.execute(sql + " ORDER BY sc.score DESC, p.run_date DESC, p.id", args).fetchall()


def tab_counts(store: Store) -> dict:
    return {tab: store.conn.execute(f"SELECT COUNT(*) FROM ({_ROW_SQL}{_BASE}{where})").fetchone()[0]
            for tab, where in _WHERE.items()}


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}


def host_allowed(host: Optional[str]) -> bool:
    """Is this Host header the dashboard's own address (any port)? Anything else is a name that someone else pointed
    at this port (DNS rebinding): it's refused, so a page on another site can't be same-origin with the dashboard."""
    if not host:
        return False
    host = host.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return False
        name, rest = host[: end + 1], host[end + 1:]
        port_ok = not rest or (rest.startswith(":") and rest[1:].isascii() and rest[1:].isdigit())
    else:
        name, sep, port = host.partition(":")
        port_ok = not sep or (port.isascii() and port.isdigit())
    return port_ok and name in _LOCAL_HOSTS


def _pid(text: str) -> Optional[int]:
    """A posting id from a URL part: plain ASCII digits of a sane length, else None (a 404, never a traceback)."""
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 18 else None


_PAGE_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
             "frame-ancestors 'none'; object-src 'self'")


def find_file(row, kind: str, roots: Sequence[Path]) -> Optional[Path]:
    """The file for this posting (looked up by the row, never by a URL path), only if it's inside an allowed root."""
    if kind == "cv":
        raw = row["docx_path"]
    elif kind == "pdf":
        raw = row["pdf_path"]
    elif kind == "cover" and row["draft_folder"]:
        raw = str(Path(row["draft_folder"]) / cover_letter_file(row["company"], row["title"]))
    else:
        return None
    if not raw:
        return None
    try:
        path = Path(raw).resolve()
        ok = path.is_file() and any(path.is_relative_to(Path(r).resolve()) for r in roots)
    except OSError:
        return None
    return path if ok else None


# --- JSON payloads -----------------------------------------------------------------------------------------------------

def _editable(row, roots) -> bool:
    """The one test of "this draft can be edited here", for the list, the detail and the CV endpoints: a done draft
    whose folder is inside an allowed root and holds an adapted.json that cv_edit.has_editable accepts. Only rows
    with a done draft read a file."""
    if row["draft_state"] != "done":
        return False
    folder = _cv_folder(row, roots)
    return folder is not None and cv_edit.has_editable(folder)


def _brief(r, roots: Sequence[Path] = ()) -> dict:
    done = r["draft_state"] == "done"
    return {"id": r["id"], "title": r["title"], "company": r["company"], "score": r["score"], "track": r["track"],
            "location": r["location"], "run_date": r["run_date"], "label": r["label"],
            "reason": reason_text(r["label_reason"]), "starred": bool(r["starred"]), "favorite": bool(r["favorite"]),
            "draft": done, "pdf": done and bool(r["pdf_path"]), "editable": _editable(r, roots)}


def list_payload(store: Store, tab: str, q: str, roots: Sequence[Path] = ()) -> dict:
    tab = tab if tab in TABS else "review"
    rows = list_matches(store, tab, q)
    if tab == "review":
        rows = sorted(rows, key=lambda r: not r["starred"])   # stable: starred first, each group still by score
    jobs = [_brief(r, roots) for r in rows]
    return {"tab": tab, "counts": tab_counts(store), "starred": sum(1 for j in jobs if j["starred"]), "jobs": jobs}


def _cv_folder(row, roots) -> Optional[Path]:
    raw = row["draft_folder"] or (str(Path(row["docx_path"]).parent) if row["docx_path"] else "")
    if not raw:
        return None
    try:
        folder = Path(raw).resolve()
        return folder if any(folder.is_relative_to(Path(r).resolve()) for r in roots) else None
    except OSError:
        return None


def _folder_name(row, roots, drafts_dir: Optional[Path]) -> Optional[str]:
    """The name only of the job's draft folder, when it is an existing folder directly in `drafts_dir` (the folder
    the PC mirrors, under the same names) and inside an allowed root; else None. Never a server path."""
    if drafts_dir is None:
        return None
    folder = _cv_folder(row, roots)
    try:
        if folder is None or folder.parent != Path(drafts_dir).resolve() or not folder.is_dir():
            return None
        return folder.name
    except OSError:
        return None


def _cv_info(row, roots) -> dict:
    state = row["draft_state"] or "none"
    folder = _cv_folder(row, roots)
    return {"state": state, "docx": find_file(row, "cv", roots) is not None,
            "pdf": find_file(row, "pdf", roots) is not None,
            "editable": folder is not None and _editable(row, roots),
            "error": row["draft_error"] if state in ("failed", "skipped") else None,
            "note": row["draft_error"] if state == "done" else None}


def _cv_page(saved) -> dict:
    """What the live preview shows around the editable fields: the header, each company's dates and location, the
    bullets a transferable company shows as they are, and the education lines. All from the draft's own master."""
    m = saved.master
    info = m.personal_info
    companies = {}
    for i, exp in enumerate(m.work_experience):
        end = "Present" if exp.is_current else (exp.end_date or "")
        companies[str(i)] = {"dates": " – ".join(x for x in (exp.start_date or "", end) if x),
                             "location": exp.location or "", "transferable_bullets": list(exp.transferable_bullets)}
    education = [{"institution": e.institution, "degree": e.degree or "",
                  "dates": e.dates or " – ".join(str(y) for y in (e.start_year, e.end_year) if y)} for e in m.education]
    return {"name": info.name, "title": saved.render.role_title or info.title or "",
            "location": ", ".join(x for x in (info.location.city, info.location.country) if x),
            "companies": companies, "education": education}


def _files(row, roots, cv: dict) -> dict:
    return {"cv": cv["docx"], "pdf": cv["pdf"], "cover": find_file(row, "cover", roots) is not None}


def _action_json(a) -> dict:
    return {"id": a["id"], "action": a["action"], "label": _ACTION_WORDS.get(a["action"], a["action"]),
            "state": a["state"], "error": a["note"] if a["state"] == "failed" else None,
            "queued_at": a["queued_at"], "finished_at": a["finished_at"]}


def status_payload(store: Store, row, roots) -> dict:
    cv = _cv_info(row, roots)
    return {"actions": [_action_json(a) for a in store.actions_for(row["id"])], "busy": store.is_busy(row["id"]),
            "files": _files(row, roots, cv), "cv": cv}


def job_payload(store: Store, row, roots, drafts_dir: Optional[Path] = None) -> dict:
    try:
        flags = json.loads(row["flags"] or "[]")
        flags = [str(f) for f in flags] if isinstance(flags, list) else [str(flags)]
    except (ValueError, TypeError):
        flags = [row["flags"]] if row["flags"] else []
    pay = store.conn.execute("SELECT pay_type, pay_min, pay_max, pay_quote FROM scores WHERE posting_id = ?",
                             (row["id"],)).fetchone()
    pay_text = ""
    if pay and (pay["pay_type"] != "unknown" or pay["pay_min"] or pay["pay_max"] or pay["pay_quote"]):
        pay_text = f"{pay['pay_type']} {pay['pay_min'] or ''}-{pay['pay_max'] or ''} {pay['pay_quote']}".strip()
    status = status_payload(store, row, roots)
    return {**_brief(row, roots), "status": row["status"], "why": row["why"] or "", "flags": flags,
            "seniority": row["seniority"] or "", "pay": pay_text, "url": row["url"], "description": row["description"],
            "token": store.label_token(row["id"]), "cv": status["cv"], "files": status["files"],
            "folder": _folder_name(row, roots, drafts_dir), "actions": status["actions"], "busy": status["busy"]}


def _no_check(text: str, row) -> dict:
    return {"errors": [], "warnings": [], "words": len(text.split())}


class _Reply(Exception):
    """Raised inside a route to answer with a status and a JSON body."""

    def __init__(self, code: int, body: Any) -> None:
        super().__init__(code)
        self.code, self.body = code, body


def _fail(code: int, message: str) -> _Reply:
    return _Reply(code, {"error": message})


_DB_BUSY = "The database is busy or unreadable right now. Nothing was changed; try again."


def make_handler(db_path: Path, roots: Sequence[Path], *, lock_path: Optional[str] = None,
                 letter_checker: Optional[LetterChecker] = None, drafts_dir: Optional[Path] = None):
    """`lock_path` is the job-hunt lock file every vault write takes; None turns vault writes off.
    `letter_checker(text, row)` runs the cover-letter checks on a saved letter (None: no checks).
    `drafts_dir` is the vault's CV drafts folder, the one the PC mirrors (None: no "Open folder" links)."""
    check = letter_checker or _no_check

    class Handler(BaseHTTPRequestHandler):
        timeout = 30   # a client that stops sending can't pin a handler thread for ever

        # --- plumbing ---
        def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8", extra: Optional[dict] = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, payload: Any) -> None:
            self._send(code, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _text404(self) -> None:
            self._send(404, b"<!doctype html><meta charset=utf-8><p>Not found.</p>")

        def _host_ok(self) -> bool:
            if host_allowed(self.headers.get("Host")):
                return True
            self._json(421, {"error": "This dashboard answers only on localhost."})
            return False

        def _body(self) -> dict:
            if self.headers.get_content_type() != "application/json":
                raise _fail(415, "Send JSON (Content-Type: application/json).")
            raw = (self.headers.get("Content-Length") or "0").strip()
            if not (raw.isascii() and raw.isdigit()):
                raise _fail(400, "That request has no valid length.")
            length = int(raw) if len(raw) <= 12 else BODY_CAP + 1
            if length > BODY_CAP:
                raise _fail(413, "That request is too big.")
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except ValueError:
                raise _fail(400, "That wasn't valid JSON.") from None
            if not isinstance(data, dict):
                raise _fail(400, "Send a JSON object.")
            return data

        def _row(self, store: Store, pid: str):
            n = _pid(pid)
            row = store.row(n) if n is not None else None
            if row is None:
                raise _Reply(404, {"error": "No such job."})
            return row

        def _run(self, work: Callable[[Store], None]) -> None:
            """Open the store, run one request, and turn every failure into a JSON answer, never a dropped connection."""
            if not self._host_ok():
                return
            try:
                store = Store(db_path)
            except sqlite3.Error:
                return self._json(503, {"error": _DB_BUSY})
            try:
                work(store)
            except _Reply as r:
                self._json(r.code, r.body)
            except vault_edit.VaultBusy as e:
                self._json(503, {"error": str(e)})
            except vault_edit.VaultWritesOff as e:
                self._json(503, {"error": str(e)})
            except vault_edit.VaultError as e:   # Changed and the rest: the file isn't the one the page opened
                self._json(409, {"error": str(e)})
            except sqlite3.Error:
                log.exception("dashboard: database error on %s", self.path)
                self._json(503, {"error": _DB_BUSY})
            except OSError as e:
                log.exception("dashboard: file error on %s", self.path)
                self._json(500, {"error": f"The vault write failed ({type(e).__name__}). "
                                          "Reload the job to see what's on disk."})
            except Exception as e:   # anything else is still a JSON answer, never a dropped connection
                log.exception("dashboard: unexpected error on %s", self.path)
                self._json(500, {"error": f"Something went wrong ({type(e).__name__}). "
                                          "Reload the job to see what's on disk."})
            finally:
                store.close()

        # --- GET ---
        def do_GET(self) -> None:
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            parts = [p for p in url.path.split("/") if p]
            self._run(lambda store: self._get(store, parts, qs))

        def _get(self, store: Store, parts: list, qs: dict) -> None:
            if not parts:
                return self._send(200, PAGE, extra={"Content-Security-Policy": _PAGE_CSP, "X-Frame-Options": "DENY"})
            if parts[0] == "api" and parts[1:2] == ["jobs"]:
                if len(parts) == 2:
                    return self._json(200, list_payload(store, qs.get("tab", ["review"])[0], qs.get("q", [""])[0].strip(), roots))
                row = self._row(store, parts[2])
                if len(parts) == 3:
                    return self._json(200, job_payload(store, row, roots, drafts_dir))
                if parts[3:] == ["status"]:
                    return self._json(200, status_payload(store, row, roots))
                if parts[3:] == ["letter"]:
                    return self._json(200, self._letter_state(row))
                if parts[3:] == ["cv"]:
                    return self._json(200, self._cv_state(store, row))
                raise _Reply(404, {"error": "Not found."})
            if parts[0] == "job" and len(parts) == 2:   # an old link: open the page on that job
                row = self._row(store, parts[1])
                return self._send(303, b"", extra={"Location": f"/#job={row['id']}"})
            if parts[0] in ("pdf", "dl") and len(parts) == (2 if parts[0] == "pdf" else 3):
                n = _pid(parts[1])
                row = store.row(n) if n is not None else None
                path = find_file(row, "pdf" if parts[0] == "pdf" else parts[2], roots) if row else None
                if path is None:
                    return self._text404()
                if parts[0] == "pdf":   # the page frames its own PDF; nobody else may
                    return self._send(200, path.read_bytes(), "application/pdf", {
                        "Content-Disposition": f"inline; filename*=UTF-8''{quote(path.name)}",
                        "X-Frame-Options": "SAMEORIGIN", "Content-Security-Policy": "frame-ancestors 'self'"})
                return self._send(200, path.read_bytes(), "application/octet-stream",
                                  {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(path.name)}"})
            if parts[0] == "api":
                raise _Reply(404, {"error": "Not found."})
            self._text404()

        def _letter_state(self, row) -> dict:
            path = find_file(row, "cover", roots)
            if path is None:
                return {"exists": False}
            text, sha = vault_edit.read_letter_and_sha(path)   # one read: the sha is exactly this text's
            return {"exists": True, "text": text, "sha": sha, "name": path.name, **self._checks(text, row)}

        def _editable_folder(self, row) -> Path:
            """The job's draft folder when _editable holds, else a 404 (or a 422 for a damaged adapted.json) saying why."""
            folder = _cv_folder(row, roots)
            if folder is None or row["draft_state"] != "done":
                raise _fail(404, "There's no CV draft for this job yet.")
            if not (folder / rerender.ADAPTED_JSON).is_file():
                raise _fail(404, "This draft is older than the editor (it has no adapted.json): use Redraft to edit.")
            if not cv_edit.has_editable(folder):
                raise _fail(422, "This draft's adapted.json can't be read, so it can't be edited here. "
                                 "Use Redraft to edit for a fresh one.")
            return folder

        def _cv_view(self, folder: Path) -> dict:
            try:
                saved = rerender.load_saved(folder)
            except rerender.NotFound:
                raise _fail(404, "This draft has no adapted.json any more. Reload the job.") from None
            except rerender.Invalid as e:
                raise _fail(422, f"This draft's adapted.json can't be read, so it can't be edited here: {e}") from None
            return {**cv_edit.view_of(saved, versions=cv_edit._list_versions(folder)), "page": _cv_page(saved),
                    "limits": {"bullet": cv_edit.MAX_BULLET_CHARS, "summary": cv_edit.MAX_SUMMARY_CHARS}}

        def _cv_state(self, store: Store, row) -> dict:
            folder = self._editable_folder(row)
            view = self._cv_view(folder)
            try:
                self._heal_pdf(store, row, folder, datetime.now(timezone.utc))
            except sqlite3.Error:   # the view is still right; the next open tries again
                log.exception("dashboard: couldn't correct the PDF record of job %s", row["id"])
            return view

        def _heal_pdf(self, store: Store, row, folder: Path, now: datetime) -> None:
            """Make the row's pdf_path tell the truth when it can be known for sure: a path to a file that's gone is
            cleared (so the PDF pass remakes it), and a missing path is set when the draft's own PDF is on disk."""
            recorded = row["pdf_path"]
            if recorded:
                if not Path(recorded).is_file():
                    store.save_pdf(row["id"], pdf_path=None, pages=None, now=now)
                return
            try:
                stem = rerender.load_saved(folder).render.file_stem
            except rerender.RerenderError:
                return
            pdf = folder / f"{stem}.pdf"
            if pdf.is_file():
                store.save_pdf(row["id"], pdf_path=str(pdf), pages=None, now=now)

        def _checks(self, text: str, row) -> dict:
            try:
                out = check(text, row)
            except Exception:   # a broken checker must never stop a save, but it must be findable in the log
                log.exception("dashboard: the letter checker failed")
                return {"errors": [], "warnings": ["The checks couldn't run."], "words": len(text.split())}
            return {"errors": list(out.get("errors", [])), "warnings": list(out.get("warnings", [])),
                    "words": int(out.get("words", 0))}

        # --- POST: JSON under /api/jobs/<id>/ only ---
        def do_POST(self) -> None:
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            if parts[:2] == ["api", "jobs"] and len(parts) >= 4:
                def work(store: Store) -> None:
                    row = self._row(store, parts[2])
                    raise _Reply(200, self._api_post(store, row, parts[3:], self._body()))
                self._run(work)
            else:
                def nothing(store: Store) -> None:
                    raise _Reply(404, {"error": "Not found."})
                self._run(nothing)

        def _api_post(self, store: Store, row, rest: list, body: dict) -> dict:
            now, pid = datetime.now(timezone.utc), row["id"]
            if rest == ["label"]:
                label = body.get("label")
                if label not in LABELS:
                    raise _fail(400, "Label must be applied or skipped.")
                codes = body.get("reasons") if isinstance(body.get("reasons"), list) else []
                text = body.get("text") if isinstance(body.get("text"), str) else ""
                reason = encode_reason([c for c in codes if isinstance(c, str)], text) if label == "skipped" else None
                token = store.label_if_new(pid, label, origin="telegram", now=now, reason=reason)
                if token is None:
                    return {"ok": False, "notice": "Already marked"}
                return {"ok": True, "token": token, "notice": "Saved"}
            if rest == ["undo"]:
                token = body.get("token")
                if not isinstance(token, int) or isinstance(token, bool):
                    raise _fail(400, "Undo needs the label's token.")
                ok = store.unlabel_if(pid, token, now=now)
                return {"ok": ok, "notice": "Undone" if ok else "Nothing to undo"}
            if rest == ["star"]:
                if isinstance(body.get("starred"), bool):
                    store.set_star(pid, body["starred"], now=now)
                    return {"ok": True, "starred": body["starred"]}
                return {"ok": True, "starred": store.toggle_star(pid, now=now)}
            if rest == ["queue"]:
                action = body.get("action")
                if action not in _ACTION_WORDS:
                    raise _fail(400, "Unknown action.")
                ok = store.queue_if_none_open(f"web-{uuid.uuid4().hex}", action, pid, now=now)
                return {"ok": True, "queued": ok, "notice": "Queued" if ok else "Already queued"}
            if rest == ["letter"]:
                return self._save_letter(store, row, body, now)
            if rest == ["letter", "redraft"]:
                return self._redraft_letter(store, row, body, now)
            if rest == ["cv", "redraft"]:
                return self._redraft_cv(store, row, body, now)
            if rest == ["cv"]:
                return self._save_cv(store, row, body, now)
            if rest == ["cv", "restore"]:
                return self._restore_cv(store, row, body, now)
            raise _Reply(404, {"error": "Not found."})

        # --- the vault writes: the lock first, then one database transaction around the file change ---
        def _commit_request(self, store: Store, pid: int, words: str, now: datetime) -> None:
            store._insert_action(f"web-{uuid.uuid4().hex}", "vault_commit", pid, now=now, payload=words)

        def _save_letter(self, store: Store, row, body: dict, now: datetime) -> dict:
            text, sha = body.get("text"), body.get("sha")
            if not isinstance(text, str):
                raise _fail(400, "Send the letter as text.")
            if not isinstance(sha, str) or len(sha) != 64:
                raise _fail(400, "Send the sha the letter was opened with, so a newer edit isn't overwritten.")
            with vault_edit.vault_lock(lock_path):
                path = find_file(row, "cover", roots)
                if path is None:
                    raise _fail(404, "There's no letter for this job yet.")
                with store.transaction():   # the commit request first: a database failure leaves the file alone
                    self._commit_request(store, row["id"], "saved the cover letter", now)
                    vault_edit.save_letter(path, text, expect_sha=sha)
                saved, new_sha = vault_edit.read_letter_and_sha(path)
            return {"ok": True, "sha": new_sha, **self._checks(saved, row)}

        # The CV, all under the job-hunt lock: validate (a stale or bad form changes nothing and queues nothing),
        # re-render, then record it (the vault_commit request and the row's PDF, in one transaction). The render (a
        # LibreOffice run, seconds) isn't inside a transaction: holding BEGIN IMMEDIATE that long would stall the bot's
        # label writes. A render that fails rolls its files back and leaves no commit request behind. Once the files
        # have changed, every answer is a 200 that says what did and didn't get recorded, never "nothing was changed".
        def _cv_write(self, store: Store, row, now: datetime, words: str,
                      check: Callable[[Path], Any], render: Callable[[Path, Any], rerender.RerenderResult]) -> dict:
            with vault_edit.vault_lock(lock_path):
                folder = self._editable_folder(row)
                try:
                    checked = check(folder)
                    result = render(folder, checked)
                except cv_edit.Stale as e:
                    raise _Reply(409, {"error": str(e), "stale": True}) from None
                except rerender.NotFound as e:
                    raise _fail(404, str(e)) from None
                except rerender.Invalid as e:
                    raise _Reply(400, {"error": str(e), "errors": e.errors}) from None
                except rerender.Busy as e:
                    raise _fail(503, str(e)) from None
                except rerender.RenderFailed as e:
                    log.exception("dashboard: the CV re-render failed for job %s", row["id"])
                    raise _fail(500, f"{e} Nothing was changed.") from None
                warnings = list(result.warnings)
                try:
                    with store.transaction():
                        self._commit_request(store, row["id"], words, now)
                        if result.pdf_path is not None:
                            store._set_pdf(row["id"], str(result.pdf_path), result.pages, now)
                        elif result.pdf_removed:
                            store._set_pdf(row["id"], None, None, now)
                except sqlite3.Error:
                    log.exception("dashboard: the CV of job %s was saved but not recorded", row["id"])
                    warnings.append("Saved, but the database was busy, so the vault commit wasn't queued and the job's "
                                    "PDF record wasn't updated. The next run commits the files; reopen the CV tab to "
                                    "correct the record.")
                try:
                    view: Optional[dict] = self._cv_view(folder)
                except Exception:   # the files are saved: say so, whatever the read-back hit
                    log.exception("dashboard: the CV of job %s was saved but couldn't be read back", row["id"])
                    view = None
                    warnings.append("Saved, but the new draft couldn't be read back here. Reload the CV tab.")
            return {"ok": True, "view": view, "errors": result.errors, "warnings": warnings,
                    "pdf": result.pdf_path is not None, "pages": result.pages, "kept_version": result.previous_version}

        def _save_cv(self, store: Store, row, body: dict, now: datetime) -> dict:
            edits = {k: v for k, v in body.items() if k not in _CV_VIEW_EXTRAS}   # the form may send back what GET added
            return self._cv_write(store, row, now, "saved the CV edits",
                                  lambda folder: cv_edit.apply_edits(folder, edits),
                                  lambda folder, adapted: rerender.rerender(folder, adapted, pdf=True))

        def _restore_cv(self, store: Store, row, body: dict, now: datetime) -> dict:
            n, rev = body.get("n"), body.get("revision")
            if type(n) is not int or n < 1:
                raise _fail(400, "Send the version number to go back to.")
            if not isinstance(rev, str) or not rev:
                raise _fail(400, "Send the revision the CV tab was loaded with, so a newer edit isn't lost.")

            def check(folder: Path) -> int:
                if rerender.load_saved(folder).revision != rev:
                    raise cv_edit.Stale("This draft changed since the CV tab was loaded; reload it and go back again.")
                rerender.load_saved(folder / rerender.VERSIONS_DIR, f"adapted.{n}.json")   # there and readable
                return n

            return self._cv_write(store, row, now, f"put the CV back to version {n}", check,
                                  lambda folder, k: cv_edit.restore_version(folder, k))

        def _confirmed(self, body: dict) -> None:
            if body.get("confirm") is not True:
                raise _fail(400, "This costs money: send confirm: true.")

        def _redraft_letter(self, store: Store, row, body: dict, now: datetime) -> dict:
            self._confirmed(body)
            moves: vault_edit.Moves = []
            with vault_edit.vault_lock(lock_path):
                path = find_file(row, "cover", roots)
                if path is None:
                    raise _fail(404, "There's no letter to redraft.")
                try:
                    with store.transaction():   # queue first and move last: a failure undoes the other half
                        if store.has_open_action(row["id"], "draft_cover_letter"):
                            raise _fail(409, "A letter is already being written for this job.")
                        store._insert_action(f"web-{uuid.uuid4().hex}", "draft_cover_letter", row["id"], now=now)
                        self._commit_request(store, row["id"], "moved the cover letter to .versions and asked for a new one", now)
                        moves = vault_edit.archive_letter_moves(path)
                except sqlite3.Error:   # the commit of the transaction failed after the move
                    vault_edit.restore_moves(moves)
                    raise
            return {"ok": True, "kept": moves[0][1].name}

        def _redraft_cv(self, store: Store, row, body: dict, now: datetime) -> dict:
            self._confirmed(body)
            moves: vault_edit.Moves = []
            with vault_edit.vault_lock(lock_path):
                docx = find_file(row, "cv", roots)
                if docx is None:
                    raise _fail(404, "There's no CV draft to replace.")
                if cv_edit.has_editable(docx.parent):
                    raise _fail(409, "This draft is already editable: nothing to redraft.")
                try:
                    with store.transaction():
                        if store.has_open_action(row["id"], "draft_cv"):
                            raise _fail(409, "A CV draft is already being made for this job.")
                        # The row stops claiming a done draft the moment its files move, so a refused or failed
                        # redraft leaves "failed" (with a Draft CV button on the page), never "done" with no files.
                        store.mark_draft_moved(row["id"], "Moved aside for a redraft: waiting for a new draft.",
                                               now=now, folder=str(docx.parent))
                        store._insert_action(f"web-{uuid.uuid4().hex}", "draft_cv", row["id"], now=now)
                        self._commit_request(store, row["id"], "moved the old CV draft to .versions and asked for a new one", now)
                        moves = vault_edit.archive_cv_moves(docx.parent, docx=docx, pdf=find_file(row, "pdf", roots))
                except sqlite3.Error:
                    vault_edit.restore_moves(moves)
                    raise
            return {"ok": True, "kept": [dst.name for _, dst in moves]}

        def log_message(self, *args) -> None:
            pass

    return Handler


def serve(db_path: Path, roots: Sequence[Path], host: str, port: int, *, lock_path: Optional[str] = None,
          letter_checker: Optional[LetterChecker] = None, drafts_dir: Optional[Path] = None) -> None:
    ThreadingHTTPServer((host, port), make_handler(db_path, roots, lock_path=lock_path, letter_checker=letter_checker,
                                                   drafts_dir=drafts_dir)).serve_forever()
