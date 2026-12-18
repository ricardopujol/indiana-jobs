"""SQLite store: postings, status, scores, drafts, labels, spend ledger, counters, runs, meta.

Other tools may read this file as the engine's interface, so table and column
names are part of the contract. Times are ISO 8601 UTC strings with second
precision, so comparing the strings compares the times.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Collection, Iterable, Iterator, Mapping, Optional, Union

from src.job_hunt.dedup import ct_key, url_key
from src.job_hunt.models import Posting, ScoreResult, clean_application_code, is_upwork_url
from src.job_hunt.normalize import parse_datetime

STATUSES = ("new", "applied", "skipped", "expired")
PROPOSAL_STATES = ("requested", "done", "failed")
DRAFT_STATES = ("done", "failed", "skipped")
LABELS = ("applied", "skipped")
SCHEMA_VERSION = "1"

_STATUS_TABLE = """
CREATE TABLE {name} (
    posting_id INTEGER PRIMARY KEY REFERENCES postings (id),
    value TEXT NOT NULL CHECK (value IN ('new', 'applied', 'skipped', 'expired')),
    updated_at TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('db', 'note', 'telegram'))
)"""
ORIGINS = ("db", "note", "telegram")
ACTIONS = ("draft_cv", "draft_cover_letter", "make_pdf",   # queued for the work pass; labels are applied at the press
           "vault_commit")   # bookkeeping: the dashboard changed the vault, the host's commit-and-push pass follows
BOOKKEEPING_ACTIONS = ("vault_commit",)   # never shown to the owner as a job's action
ACTION_STATES = ("queued", "running", "done", "failed")
LABELLED = ("applied", "skipped")   # statuses the owner chose: such a job is never shown as a match again

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS postings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url_key TEXT NOT NULL,
    ct_key TEXT NOT NULL,
    source TEXT NOT NULL,
    track TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    location TEXT NOT NULL,
    work_type TEXT NOT NULL,
    posted_at TEXT,
    description TEXT NOT NULL,
    guard_verdict TEXT NOT NULL,
    guard_alarm INTEGER NOT NULL,
    run_date TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT,
    score_failures INTEGER NOT NULL DEFAULT 0,
    draft_anyway INTEGER NOT NULL DEFAULT 0,
    thin INTEGER NOT NULL DEFAULT 0,
    application_code TEXT NOT NULL DEFAULT '',
    draft_folder TEXT NOT NULL DEFAULT '',
    dup_of INTEGER,
    location_check TEXT NOT NULL DEFAULT '',
    location_check_note TEXT NOT NULL DEFAULT '',
    location_check_tries INTEGER NOT NULL DEFAULT 0,
    location_browsed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS postings_url_key ON postings (url_key);
CREATE INDEX IF NOT EXISTS postings_ct_key ON postings (ct_key);
CREATE INDEX IF NOT EXISTS postings_run_date ON postings (run_date);
CREATE TABLE IF NOT EXISTS scores (
    posting_id INTEGER PRIMARY KEY REFERENCES postings (id),
    score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 10),
    model_score INTEGER NOT NULL CHECK (model_score BETWEEN 0 AND 10),
    why TEXT NOT NULL,
    age_days INTEGER,
    seniority TEXT NOT NULL,
    seniority_quote TEXT NOT NULL,
    location TEXT NOT NULL,
    location_quote TEXT NOT NULL,
    archetype TEXT NOT NULL,
    unreal_focus INTEGER NOT NULL,
    unreal_experience_required TEXT NOT NULL,
    unreal_quote TEXT NOT NULL,
    tools_hit TEXT NOT NULL,
    gate TEXT NOT NULL CHECK (gate IN ('kept', 'dropped')),
    gate_reason TEXT,
    flags TEXT NOT NULL,
    favorite INTEGER NOT NULL,
    scorer TEXT NOT NULL,
    scored_at TEXT NOT NULL,
    pay_type TEXT NOT NULL DEFAULT 'unknown',
    pay_min REAL,
    pay_max REAL,
    pay_quote TEXT NOT NULL DEFAULT '',
    floor_penalty INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS drafts (
    posting_id INTEGER PRIMARY KEY REFERENCES postings (id),
    state TEXT NOT NULL CHECK (state IN ('done', 'failed', 'skipped')),
    attempts INTEGER NOT NULL,
    docx_path TEXT,
    warnings_path TEXT,
    error TEXT,
    pdf_requested INTEGER NOT NULL DEFAULT 0,
    pdf_requested_at TEXT,
    pdf_path TEXT,
    pdf_pages INTEGER,
    updated_at TEXT NOT NULL,
    gaps TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS proposals (
    posting_id INTEGER PRIMARY KEY REFERENCES postings (id),
    status TEXT NOT NULL CHECK (status IN ('requested', 'done', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    path TEXT,
    error TEXT,
    requested_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS labels (
    posting_id INTEGER PRIMARY KEY REFERENCES postings (id),
    label TEXT NOT NULL CHECK (label IN ('applied', 'skipped')),
    score INTEGER,
    track TEXT NOT NULL,
    archetype TEXT,
    labeled_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spend (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    month TEXT NOT NULL,
    run_id TEXT NOT NULL,
    model TEXT NOT NULL,
    label TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL CHECK (cost_usd >= 0)
);
CREATE INDEX IF NOT EXISTS spend_month ON spend (month);
CREATE TABLE IF NOT EXISTS counters (
    month TEXT NOT NULL, name TEXT NOT NULL, value INTEGER NOT NULL, PRIMARY KEY (month, name)
);
CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, report_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS note_boxes (
    posting_id INTEGER PRIMARY KEY REFERENCES postings (id),
    box TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bot_cards (
    posting_id INTEGER PRIMARY KEY REFERENCES postings (id),
    message_id INTEGER NOT NULL,
    markup TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bot_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    callback_id TEXT NOT NULL UNIQUE,
    action TEXT NOT NULL,
    posting_id INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'failed')),
    queued_at TEXT NOT NULL,
    finished_at TEXT,
    note TEXT,
    claimed_at TEXT
);
CREATE TABLE IF NOT EXISTS stars (
    posting_id INTEGER PRIMARY KEY REFERENCES postings (id),
    starred_at TEXT NOT NULL
);
"""

_ROW_SQL = """
SELECT p.*, s.value AS status,
       sc.score, sc.model_score, sc.why, sc.age_days, sc.seniority, sc.location, sc.archetype,
       sc.tools_hit, sc.gate, sc.gate_reason, sc.flags, sc.favorite, sc.scorer, sc.scored_at, sc.floor_penalty,
       d.state AS draft_state, d.attempts AS draft_attempts, d.docx_path, d.warnings_path,
       d.error AS draft_error, d.pdf_requested, d.pdf_path, d.pdf_pages, d.gaps AS draft_gaps,
       pr.status AS proposal_status, pr.attempts AS proposal_attempts, pr.path AS proposal_path,
       pr.error AS proposal_error,
       l.label, l.reason AS label_reason,
       (st.posting_id IS NOT NULL) AS starred
FROM postings p
JOIN status s ON s.posting_id = p.id
LEFT JOIN scores sc ON sc.posting_id = p.id
LEFT JOIN drafts d ON d.posting_id = p.id
LEFT JOIN proposals pr ON pr.posting_id = p.id
LEFT JOIN labels l ON l.posting_id = p.id
LEFT JOIN stars st ON st.posting_id = p.id
"""


# Columns added after the first release: (table, column, definition). Applied to older databases on open.
_ADDED_COLUMNS: list[tuple[str, str, str]] = [
    ("postings", "last_seen", "TEXT"),
    ("postings", "score_failures", "INTEGER NOT NULL DEFAULT 0"),
    ("postings", "draft_anyway", "INTEGER NOT NULL DEFAULT 0"),
    ("postings", "application_code", "TEXT NOT NULL DEFAULT ''"),
    ("postings", "thin", "INTEGER NOT NULL DEFAULT 0"),
    ("postings", "draft_folder", "TEXT NOT NULL DEFAULT ''"),
    ("postings", "dup_of", "INTEGER"),
    ("postings", "location_check", "TEXT NOT NULL DEFAULT ''"),  # '' | ok | wrong | unclear | pending (page_check)
    ("postings", "location_check_note", "TEXT NOT NULL DEFAULT ''"),   # the judge's quote, or why it is unclear
    ("postings", "location_check_tries", "INTEGER NOT NULL DEFAULT 0"),  # runs the judge failed on it (pending)
    ("postings", "location_browsed", "INTEGER NOT NULL DEFAULT 0"),      # the page check's browser opened it once
    ("drafts", "gaps", "TEXT NOT NULL DEFAULT '[]'"),
    ("bot_actions", "claimed_at", "TEXT"),
    ("bot_actions", "payload", "TEXT"),
    ("labels", "token", "INTEGER NOT NULL DEFAULT 0"),
    ("labels", "reason", "TEXT"),
    ("scores", "pay_type", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("scores", "pay_min", "REAL"),
    ("scores", "pay_max", "REAL"),
    ("scores", "pay_quote", "TEXT NOT NULL DEFAULT ''"),
    ("scores", "floor_penalty", "INTEGER NOT NULL DEFAULT 0"),
]


class LedgerUnreadable(RuntimeError):
    """The spend ledger can't be read: the caller must make no LLM calls."""


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def month_of(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m")


def posting_from_row(row) -> Posting:
    return Posting(
        title=row["title"], company=row["company"], url=row["url"], source=row["source"],
        description=row["description"], location=row["location"], work_type=row["work_type"],
        posted_at=parse_datetime(row["posted_at"]), track=row["track"], application_code=row["application_code"],
    )


class Store:
    def __init__(self, path: Union[Path, str]) -> None:
        target = str(path)
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        # The listener and the daily run share this file from two containers: wait for each other's short writes.
        self.conn = sqlite3.connect(target, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(_SCHEMA)
        self.conn.execute(_STATUS_TABLE.format(name="IF NOT EXISTS status"))
        self._widen_status_origin()
        for table, column, definition in _ADDED_COLUMNS:
            self._add_column(table, column, definition)
        self.conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
        self.conn.commit()

    def _add_column(self, table: str, column: str, definition: str, *, have: Optional[set] = None) -> None:
        """Add a column an older database lacks. Two processes opening the same old file can both see it missing:
        the loser's "duplicate column name" means the work is done, not an error. `have` is a test seam."""
        if have is None:
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
        if column in have:
            return
        try:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

    def close(self) -> None:
        self.conn.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        """One write transaction (BEGIN IMMEDIATE: it waits its turn, so a check made inside can't go stale). Inside it
        use only the raw helpers (_insert_action and friends): the public methods commit on their own."""
        self.conn.commit()
        previous, self.conn.isolation_level = self.conn.isolation_level, None
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise
        finally:
            self.conn.isolation_level = previous

    # A test seam: called with the step name inside the migration's transaction ("renamed", "created", "copied").
    _migration_probe = staticmethod(lambda step: None)

    def _widen_status_origin(self) -> None:
        """A database made before the Telegram buttons only allows the origins 'db' and 'note': rebuild its status
        table (nothing references it) with 'telegram' allowed too, rows kept.

        The whole rebuild is ONE transaction (BEGIN IMMEDIATE, so another container can't interleave): a failure
        rolls back to the old table. It also heals the state the earlier, non-atomic rebuild could leave: a
        `status_old` holding the rows under an empty or missing `status`. Rows already in `status` win."""
        def state() -> tuple[Optional[str], bool]:
            row = self.conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'status'").fetchone()
            old = self.conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'status_old'").fetchone()
            return (row[0] if row else None), old is not None

        sql, has_old = state()
        if sql is not None and "'telegram'" in sql and not has_old:
            return
        self.conn.commit()
        previous, self.conn.isolation_level = self.conn.isolation_level, None   # explicit BEGIN/COMMIT below
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                sql, has_old = state()   # look again inside the lock: another container may have finished it
                if sql is not None and "'telegram'" not in sql:
                    if has_old:   # both exist: fold the old-shape rows into the leftover copy
                        self.conn.execute("INSERT OR IGNORE INTO status_old SELECT posting_id, value, updated_at, origin FROM status")
                        self.conn.execute("DROP TABLE status")
                    else:
                        self.conn.execute("ALTER TABLE status RENAME TO status_old")
                        has_old = True
                    sql = None
                self._migration_probe("renamed")
                if sql is None:
                    self.conn.execute(_STATUS_TABLE.format(name="status"))
                self._migration_probe("created")
                if has_old:
                    self.conn.execute("INSERT OR IGNORE INTO status SELECT posting_id, value, updated_at, origin FROM status_old")
                    self.conn.execute("DROP TABLE status_old")
                self._migration_probe("copied")
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
        finally:
            self.conn.isolation_level = previous

    # --- meta -----------------------------------------------------------------

    def first_run_date(self) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'first_run_date'").fetchone()
        return row[0] if row else None

    def ensure_first_run_date(self, day: str) -> str:
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('first_run_date', ?)", (day,))
        return self.first_run_date()

    # --- postings and status ---------------------------------------------------

    def known_keys(self, *, seen_since: Optional[datetime] = None) -> tuple[set[str], set[str]]:
        """Dedup keys of stored postings. With seen_since, only keys last seen at or after it: an older key
        counts as new again, so a role re-posted months later isn't hidden by its first posting."""
        where = "" if seen_since is None else " AND COALESCE(last_seen, first_seen) >= ?"
        args = () if seen_since is None else (iso(seen_since),)
        # A URL the owner acted on (applied, skipped) is permanent: the same URL coming back after a long absence
        # is the posting he already dealt with. Only untouched ('new') and 'expired' rows' URLs use the horizon.
        url_where = "" if seen_since is None else (
            " AND (COALESCE(last_seen, first_seen) >= ?"
            " OR id IN (SELECT posting_id FROM status WHERE value IN ('applied', 'skipped')))")
        urls = {r[0] for r in self.conn.execute(f"SELECT url_key FROM postings WHERE url_key != ''{url_where}", args)}
        cts = {r[0] for r in self.conn.execute(f"SELECT ct_key FROM postings WHERE ct_key != ''{where}", args)}
        return urls, cts

    def touch_seen(self, url_keys: Iterable[str], ct_keys: Iterable[str], *, now: datetime) -> None:
        """A feed showed these keys again today: the posting is still live, so renew its horizon."""
        with self.conn:
            for key in url_keys:
                if key:
                    self.conn.execute("UPDATE postings SET last_seen = ? WHERE url_key = ?", (iso(now), key))
            for key in ct_keys:
                if key:
                    self.conn.execute("UPDATE postings SET last_seen = ? WHERE ct_key = ?", (iso(now), key))

    def labelled_keys(self, *, ct_since: Optional[datetime] = None) -> list[tuple[int, str, str]]:
        """(id, url key, company+title key) of every posting he applied to or marked not interested. A label older
        than `ct_since` keeps its URL key (a URL he dealt with stays dealt with) but loses its company+title key,
        so a re-post under a new URL is a new posting."""
        marks = ", ".join("?" for _ in LABELLED)
        rows = self.conn.execute(
            f"SELECT p.id, p.url_key, p.ct_key, s.updated_at FROM postings p JOIN status s ON s.posting_id = p.id"
            f" WHERE s.value IN ({marks}) ORDER BY p.id", LABELLED)
        cutoff = iso(ct_since) if ct_since is not None else None
        return [(r[0], r[1], "" if cutoff is not None and r[3] < cutoff else r[2]) for r in rows]

    def add_posting(self, p: Posting, *, run_date: str, now: datetime,
                    guard_verdict: str = "", guard_alarm: bool = False, thin: bool = False,
                    dup_of: Optional[int] = None) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO postings (url_key, ct_key, source, track, company, title, url, location, work_type,"
                " posted_at, description, guard_verdict, guard_alarm, run_date, first_seen, last_seen, application_code, thin, dup_of)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (url_key(p.url), ct_key(p, day=run_date), p.source, p.track, p.company, p.title, p.url, p.location, p.work_type,
                 iso(p.posted_at) if p.posted_at else None, p.description, guard_verdict, int(guard_alarm),
                 run_date, iso(now), iso(now), p.application_code, int(thin), dup_of),
            )
            pid = int(cur.lastrowid)
            self.conn.execute("INSERT INTO status (posting_id, value, updated_at, origin) VALUES (?, 'new', ?, 'db')",
                              (pid, iso(now)))
        return pid

    def fill_application_code(self, code: str, *, url_key: str, ct_keys: Iterable[str]) -> int:
        """A later sighting (another source) knows the code word the stored posting lacks: fill it in.
        Never overwrites a code that's already there. Returns how many rows it filled."""
        code = clean_application_code(code)
        if not code:
            return 0
        filled = 0
        with self.conn:
            if url_key:
                filled += self.conn.execute(
                    "UPDATE postings SET application_code = ? WHERE application_code = '' AND url_key = ?",
                    (code, url_key)).rowcount
            for key in ct_keys:
                filled += self.conn.execute(
                    "UPDATE postings SET application_code = ? WHERE application_code = '' AND ct_key = ?",
                    (code, key)).rowcount
        return filled

    def row(self, posting_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute(_ROW_SQL + " WHERE p.id = ?", (posting_id,)).fetchone()

    def rows_for_day(self, day: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            _ROW_SQL + " WHERE p.run_date = ? ORDER BY sc.score IS NULL, sc.score DESC, p.id", (day,)
        ).fetchall()

    def days_with_postings(self, *, since: str) -> list[str]:
        rows = self.conn.execute("SELECT DISTINCT run_date FROM postings WHERE run_date >= ? ORDER BY run_date", (since,))
        return [r[0] for r in rows]

    def status_of(self, posting_id: int) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM status WHERE posting_id = ?", (posting_id,)).fetchone()
        return row[0] if row else None

    def set_status(self, posting_id: int, value: str, *, origin: str, now: datetime) -> None:
        if value not in STATUSES:
            raise ValueError(f"unknown status {value!r}")
        if origin not in ORIGINS:
            raise ValueError(f"unknown origin {origin!r}")
        with self.conn:
            self.conn.execute("UPDATE status SET value = ?, updated_at = ?, origin = ? WHERE posting_id = ?",
                              (value, iso(now), origin, posting_id))

    def expire_stale(self, *, posted_before: datetime, now: datetime) -> int:
        with self.conn:
            cur = self.conn.execute(
                "UPDATE status SET value = 'expired', updated_at = ?, origin = 'db' WHERE value = 'new'"
                " AND posting_id IN (SELECT id FROM postings WHERE COALESCE(posted_at, first_seen) < ?)",
                (iso(now), iso(posted_before)),
            )
        return cur.rowcount

    def status_counts(self) -> dict[str, int]:
        counts = {s: 0 for s in STATUSES}
        for value, n in self.conn.execute("SELECT value, COUNT(*) FROM status GROUP BY value"):
            counts[value] = n
        return counts

    # --- scores ------------------------------------------------------------------

    def pending_scores(self, *, posted_after: datetime, max_failures: int = 3) -> list[sqlite3.Row]:
        """Postings still to score. One whose scoring failed max_failures times is unscorable and is left alone."""
        return self.conn.execute(
            _ROW_SQL + " WHERE s.value = 'new' AND sc.posting_id IS NULL AND p.score_failures < ?"
            " AND p.dup_of IS NULL AND (p.posted_at IS NULL OR p.posted_at >= ?) ORDER BY p.id",
            (max_failures, iso(posted_after)),
        ).fetchall()

    def record_score_failure(self, posting_id: int) -> int:
        """A scoring attempt that was paid for but gave nothing usable. Returns the failures so far."""
        with self.conn:
            self.conn.execute("UPDATE postings SET score_failures = score_failures + 1 WHERE id = ?", (posting_id,))
        return int(self.conn.execute("SELECT score_failures FROM postings WHERE id = ?", (posting_id,)).fetchone()[0])

    def unscorable_count(self, *, max_failures: int) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM postings p JOIN status s ON s.posting_id = p.id LEFT JOIN scores sc"
            " ON sc.posting_id = p.id WHERE s.value = 'new' AND sc.posting_id IS NULL AND p.score_failures >= ?",
            (max_failures,)).fetchone()[0])

    def save_score(
        self, posting_id: int, result: ScoreResult, *, final_score: int, kept: bool, gate_reason: Optional[str],
        flags: Iterable[str], favorite: bool, scorer: str, now: datetime, floor_penalty: int = 0,
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO scores (posting_id, score, model_score, why, age_days, seniority,"
                " seniority_quote, location, location_quote, archetype, unreal_focus, unreal_experience_required,"
                " unreal_quote, tools_hit, gate, gate_reason, flags, favorite, scorer, scored_at,"
                " pay_type, pay_min, pay_max, pay_quote, floor_penalty)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (posting_id, final_score, result.score, result.why, result.age_days, result.seniority,
                 result.seniority_quote, result.location, result.location_quote, result.archetype,
                 int(result.unreal_focus), result.unreal_experience_required, result.unreal_quote,
                 json.dumps(list(result.tools_hit), ensure_ascii=False), "kept" if kept else "dropped",
                 gate_reason, json.dumps(list(flags), ensure_ascii=False), int(favorite), scorer, iso(now),
                 result.pay_type, result.pay_min, result.pay_max, result.pay_quote, floor_penalty),
            )

    # --- page check and recheck (never touch a labelled row's label; a labelled row is never dropped or hidden) ---

    def rows_to_page_check(self, *, min_score: int, scored_at: Optional[str] = None) -> list[sqlite3.Row]:
        """Kept, unlabelled, non-duplicate matches at min_score or more (best first), the score judged before the
        Upwork rate-floor penalty as the Telegram bar is: id, url, title, company, the board's location and work
        type, the description, location_check, location_browsed and score_location. With scored_at, only the
        scores saved at exactly that time (one run's) plus every row whose location check is still pending."""
        extra, args = ("", ()) if scored_at is None else (
            " AND (sc.scored_at = ? OR p.location_check = 'pending')", (scored_at,))
        return self.conn.execute(
            "SELECT p.id, p.url, p.title, p.company, p.source, p.location, p.work_type, p.description, p.location_check,"
            " p.location_browsed, sc.location AS score_location, sc.score FROM postings p"
            " JOIN scores sc ON sc.posting_id = p.id JOIN status s ON s.posting_id = p.id"
            " WHERE sc.gate = 'kept' AND sc.score + COALESCE(sc.floor_penalty, 0) >= ? AND p.dup_of IS NULL"
            " AND s.value = 'new' AND p.id NOT IN (SELECT posting_id FROM labels)" + extra +
            " ORDER BY sc.score DESC, p.id", (min_score, *args)).fetchall()

    def drop_kept(self, posting_id: int, reason: str) -> bool:
        """Turn a kept match into a dropped one with `reason`. False if it wasn't kept or he labelled it."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE scores SET gate = 'dropped', gate_reason = ? WHERE posting_id = ? AND gate = 'kept'"
                " AND posting_id NOT IN (SELECT posting_id FROM labels)"
                " AND posting_id NOT IN (SELECT posting_id FROM status WHERE value IN ('applied', 'skipped'))",
                (reason, posting_id))
        return cur.rowcount == 1

    def set_location_check(self, posting_id: int, verdict: str, note: str) -> None:
        """The location judge's verdict (ok | wrong | unclear) and its quote or reason. 'unclear' keeps the job off
        Telegram; the dashboard reads it from the row (postings.location_check)."""
        if verdict not in ("ok", "wrong", "unclear"):
            raise ValueError(f"location_check {verdict!r}")
        with self.conn:
            self.conn.execute("UPDATE postings SET location_check = ?, location_check_note = ?,"
                              " location_check_tries = 0 WHERE id = ?", (verdict, note[:300], posting_id))

    def mark_location_pending(self, posting_id: int, reason: str, *, max_tries: int) -> str:
        """The judge couldn't answer this run: 'pending' (off Telegram, asked again on the next run), or 'unclear'
        once it has failed `max_tries` runs. Returns which."""
        with self.conn:
            row = self.conn.execute("SELECT location_check_tries FROM postings WHERE id = ?", (posting_id,)).fetchone()
            tries = (row[0] if row else 0) + 1
            state = "unclear" if tries >= max_tries else "pending"
            note = f"the judge failed {tries} times: {reason}" if state == "unclear" else reason
            self.conn.execute("UPDATE postings SET location_check = ?, location_check_note = ?,"
                              " location_check_tries = ? WHERE id = ?", (state, note[:300], tries, posting_id))
        return state

    def mark_browsed(self, posting_id: int) -> None:
        with self.conn:
            self.conn.execute("UPDATE postings SET location_browsed = 1 WHERE id = ?", (posting_id,))

    def add_flag(self, posting_id: int, flag: str) -> None:
        """Append a ⚠ note to a scored row's flags, once."""
        with self.conn:
            row = self.conn.execute("SELECT flags FROM scores WHERE posting_id = ?", (posting_id,)).fetchone()
            if row is None:
                return
            try:
                flags = json.loads(row["flags"] or "[]")
            except ValueError:
                flags = []
            flags = [str(f) for f in flags] if isinstance(flags, list) else [str(flags)]
            if flag not in flags:
                self.conn.execute("UPDATE scores SET flags = ? WHERE posting_id = ?",
                                  (json.dumps(flags + [flag], ensure_ascii=False), posting_id))

    def dedup_rows(self, *, seen_since: datetime) -> list[sqlite3.Row]:
        """Every posting last seen since `seen_since`, with whether he labelled it (the recheck's dedup backfill)."""
        return self.conn.execute(
            "SELECT p.id, p.source, p.title, p.company, p.url, p.location, p.track, p.run_date, p.ct_key, p.dup_of,"
            " (p.id IN (SELECT posting_id FROM labels) OR s.value IN ('applied', 'skipped')) AS labelled"
            " FROM postings p JOIN status s ON s.posting_id = p.id"
            " WHERE COALESCE(p.last_seen, p.first_seen) >= ? ORDER BY p.id", (iso(seen_since),)).fetchall()

    def set_ct_key(self, posting_id: int, key: str, *, title: Optional[str] = None,
                   company: Optional[str] = None) -> None:
        with self.conn:
            self.conn.execute("UPDATE postings SET ct_key = ? WHERE id = ?", (key, posting_id))
            if title and company:   # a company read out of the title: the title loses the company's name
                self.conn.execute("UPDATE postings SET title = ?, company = ? WHERE id = ?", (title, company, posting_id))

    def set_dup_of(self, posting_id: int, keeper_id: int) -> bool:
        """Mark a copy as another posting's duplicate. Never a labelled row, never over an existing dup_of."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE postings SET dup_of = ? WHERE id = ? AND dup_of IS NULL"
                " AND id NOT IN (SELECT posting_id FROM labels)"
                " AND id NOT IN (SELECT posting_id FROM status WHERE value IN ('applied', 'skipped'))",
                (keeper_id, posting_id))
        return cur.rowcount == 1

    # --- drafts and PDFs -----------------------------------------------------------

    def pending_drafts(self, *, threshold: int, max_attempts: int) -> list[sqlite3.Row]:
        rows = self.conn.execute(
            _ROW_SQL + " WHERE s.value = 'new' AND sc.gate = 'kept' AND sc.score >= ?"
            " AND (d.posting_id IS NULL OR (d.state = 'failed' AND d.attempts < ?))"
            " AND ((p.guard_alarm = 0 AND p.thin = 0) OR p.draft_anyway = 1)"
            " ORDER BY sc.score DESC, p.id",
            (threshold, max_attempts),
        ).fetchall()
        return rows

    def held_for_review(self, *, threshold: int) -> list[sqlite3.Row]:
        """Matches the guard flagged, or whose text is thin, that would have been drafted: they wait for the owner's
        'draft anyway'."""
        return self.conn.execute(
            _ROW_SQL + " WHERE s.value = 'new' AND sc.gate = 'kept' AND sc.score >= ? AND d.posting_id IS NULL"
            " AND (p.guard_alarm = 1 OR p.thin = 1) AND p.draft_anyway = 0 ORDER BY sc.score DESC, p.id",
            (threshold,),
        ).fetchall()

    def request_draft(self, posting_id: int, *, now: datetime) -> bool:
        """The owner approved drafting a held posting (guard-flagged or thin). False if it isn't held or he already did."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE postings SET draft_anyway = 1 WHERE id = ? AND (guard_alarm = 1 OR thin = 1) AND draft_anyway = 0",
                (posting_id,),
            )
        return cur.rowcount == 1

    def save_draft(self, posting_id: int, *, state: str, now: datetime, docx_path: Optional[str] = None,
                   warnings_path: Optional[str] = None, error: Optional[str] = None,
                   gaps: Iterable[str] = ()) -> None:
        if state not in DRAFT_STATES:
            raise ValueError(f"unknown draft state {state!r}")
        with self.conn:
            self.conn.execute(
                "INSERT INTO drafts (posting_id, state, attempts, docx_path, warnings_path, error, updated_at, gaps)"
                " VALUES (?, ?, 1, ?, ?, ?, ?, ?)"
                " ON CONFLICT (posting_id) DO UPDATE SET state = excluded.state, attempts = drafts.attempts + 1,"
                " docx_path = excluded.docx_path, warnings_path = excluded.warnings_path,"
                " error = excluded.error, updated_at = excluded.updated_at, gaps = excluded.gaps",
                (posting_id, state, docx_path, warnings_path, error, iso(now),
                 json.dumps([str(g) for g in gaps], ensure_ascii=False)),
            )

    def request_pdf(self, posting_id: int, *, now: datetime) -> bool:
        """Queue a PDF of the posting's DOCX. False if there's no DOCX or it's already queued or made."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE drafts SET pdf_requested = 1, pdf_requested_at = ? WHERE posting_id = ?"
                " AND state = 'done' AND docx_path IS NOT NULL AND pdf_requested = 0",
                (iso(now), posting_id),
            )
        return cur.rowcount == 1

    def pdf_queue(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            _ROW_SQL + " WHERE d.state = 'done' AND d.pdf_requested = 1 AND d.pdf_path IS NULL ORDER BY p.id"
        ).fetchall()

    def save_pdf(self, posting_id: int, *, pdf_path: Optional[str], pages: Optional[int], now: datetime) -> None:
        """None clears it (the PDF went stale), so the PDF pass makes it again when one was asked for."""
        with self.conn:
            self._set_pdf(posting_id, pdf_path, pages, now)

    def _set_pdf(self, posting_id: int, pdf_path: Optional[str], pages: Optional[int], now: datetime) -> None:
        """save_pdf's UPDATE alone, for use inside a transaction()."""
        self.conn.execute("UPDATE drafts SET pdf_path = ?, pdf_pages = ?, updated_at = ? WHERE posting_id = ?",
                          (pdf_path, pages, iso(now), posting_id))

    # --- Upwork proposals ------------------------------------------------------------------------------------------

    def request_proposal(self, posting_id: int, *, now: datetime) -> bool:
        """Queue a proposal draft. False if it isn't an Upwork posting, or one is already queued or done.
        A failed one is queued again by a tick read after it failed (the stale [x] the same pass is about to
        re-render doesn't count): a fresh tick is the only way to pay for another try."""
        row = self.conn.execute("SELECT url FROM postings WHERE id = ?", (posting_id,)).fetchone()
        if row is None or not is_upwork_url(row["url"]):
            return False
        with self.conn:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO proposals (posting_id, status, attempts, requested_at, updated_at)"
                " VALUES (?, 'requested', 0, ?, ?)", (posting_id, iso(now), iso(now)))
            if cur.rowcount == 1:
                return True
            again = self.conn.execute(
                "UPDATE proposals SET status = 'requested', requested_at = ?, updated_at = ?"
                " WHERE posting_id = ? AND status = 'failed' AND updated_at < ?", (iso(now), iso(now), posting_id, iso(now)))
        return again.rowcount == 1

    def proposal_queue(self) -> list[sqlite3.Row]:
        """Proposals waiting to be drafted. A failed one is not retried by itself (each try costs money)."""
        return self.conn.execute(_ROW_SQL + " WHERE pr.status = 'requested' ORDER BY p.id").fetchall()

    def set_draft_folder(self, posting_id: int, folder: str) -> None:
        """Remember the folder picked for this job (its CV draft and its proposal share it). The first pick stays."""
        with self.conn:
            self.conn.execute("UPDATE postings SET draft_folder = ? WHERE id = ? AND draft_folder = ''",
                              (str(folder), posting_id))

    def save_proposal(self, posting_id: int, *, state: str, now: datetime, path: Optional[str] = None,
                      error: Optional[str] = None) -> None:
        if state not in PROPOSAL_STATES or state == "requested":
            raise ValueError(f"unknown proposal state {state!r}")
        with self.conn:
            self.conn.execute(
                "UPDATE proposals SET status = ?, attempts = attempts + 1, path = ?, error = ?, updated_at = ?"
                " WHERE posting_id = ?", (state, path, error, iso(now), posting_id))

    # --- labels (his ticks: the labelled set) -----------------------------------

    def _write_label(self, posting_id: int, label: str, now: datetime, reason: Optional[str] = None) -> int:
        """Insert or replace the label row with a fresh token (a counter that never repeats). Call inside a transaction."""
        if self.conn.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'label_seq'").rowcount == 0:
            self.conn.execute("INSERT INTO meta (key, value) VALUES ('label_seq', '1')")
        token = int(self.conn.execute("SELECT value FROM meta WHERE key = 'label_seq'").fetchone()[0])
        self.conn.execute(
            "INSERT OR REPLACE INTO labels (posting_id, label, score, track, archetype, labeled_at, token, reason)"
            " SELECT p.id, ?, sc.score, p.track, sc.archetype, ?, ?, ? FROM postings p"
            " LEFT JOIN scores sc ON sc.posting_id = p.id WHERE p.id = ?",
            (label, iso(now), token, reason, posting_id))
        return token

    def save_label(self, posting_id: int, label: str, *, now: datetime) -> None:
        if label not in LABELS:
            raise ValueError(f"unknown label {label!r}")
        with self.conn:
            self._write_label(posting_id, label, now)

    def label_if_new(self, posting_id: int, label: str, *, origin: str, now: datetime,
                     reason: Optional[str] = None) -> Optional[int]:
        """Move a `new` posting to `label` and save the label in ONE transaction, so the status and the label can't
        disagree. The UPDATE is conditional. Returns the label's token (what its Undo button carries), or None when
        the posting isn't `new` at that moment and nothing was written."""
        if label not in LABELS:
            raise ValueError(f"unknown label {label!r}")
        if origin not in ORIGINS:
            raise ValueError(f"unknown origin {origin!r}")
        with self.conn:
            cur = self.conn.execute(
                "UPDATE status SET value = ?, updated_at = ?, origin = ? WHERE posting_id = ? AND value = 'new'",
                (label, iso(now), origin, posting_id))
            if cur.rowcount != 1:
                return None
            return self._write_label(posting_id, label, now, reason)

    def label_token(self, posting_id: int) -> Optional[int]:
        row = self.conn.execute("SELECT token FROM labels WHERE posting_id = ?", (posting_id,)).fetchone()
        return int(row[0]) if row else None

    def label_rows(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM labels ORDER BY labeled_at").fetchall()

    def recent_labels(self, *, per_label: int) -> list[sqlite3.Row]:
        """Up to per_label newest labels of each kind, newest first, with the posting's title and company."""
        out: list[sqlite3.Row] = []
        for label in ("skipped", "applied"):
            out += self.conn.execute(
                "SELECT l.*, p.title, p.company FROM labels l JOIN postings p ON p.id = l.posting_id"
                " WHERE l.label = ? AND l.score IS NOT NULL ORDER BY l.labeled_at DESC LIMIT ?",
                (label, per_label),
            ).fetchall()
        return sorted(out, key=lambda r: r["labeled_at"], reverse=True)

    def unlabel_if(self, posting_id: int, token: int, *, now: datetime) -> bool:
        """Undo the label that carries `token`: delete it and put the posting back to new, in ONE transaction. False
        (nothing written) when that label isn't the current one any more or was already undone."""
        with self.conn:
            if self.conn.execute("DELETE FROM labels WHERE posting_id = ? AND token = ?",
                                 (posting_id, token)).rowcount != 1:
                return False
            self.conn.execute(
                "UPDATE status SET value = 'new', updated_at = ?, origin = 'telegram' WHERE posting_id = ?"
                " AND value IN ('applied', 'skipped')", (iso(now), posting_id))
        return True

    def save_rendered_boxes(self, boxes: Mapping[int, str]) -> None:
        """Remember the box each posting's line was rendered with, so a later read can tell a box he flipped from one
        he never touched."""
        with self.conn:
            self.conn.executemany("INSERT OR REPLACE INTO note_boxes (posting_id, box) VALUES (?, ?)", boxes.items())

    def rendered_box(self, posting_id: int) -> Optional[str]:
        row = self.conn.execute("SELECT box FROM note_boxes WHERE posting_id = ?", (posting_id,)).fetchone()
        return row[0] if row else None

    def save_card(self, posting_id: int, message_id: int, markup: str) -> None:
        """Remember a card's keyboard as it was before a label press trimmed it, so Undo can put it back."""
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO bot_cards (posting_id, message_id, markup) VALUES (?, ?, ?)",
                              (posting_id, message_id, markup))

    def take_card(self, posting_id: int) -> Optional[tuple[int, dict]]:
        row = self.conn.execute("SELECT message_id, markup FROM bot_cards WHERE posting_id = ?", (posting_id,)).fetchone()
        if row is None:
            return None
        with self.conn:
            self.conn.execute("DELETE FROM bot_cards WHERE posting_id = ?", (posting_id,))
        return int(row[0]), json.loads(row[1])

    # --- the Telegram listener: offset and the queue of button presses -----------------------------------------------

    def bot_offset(self) -> Optional[int]:
        """The getUpdates offset: the id of the first update not read yet."""
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'telegram_offset'").fetchone()
        return int(row[0]) if row else None

    def set_bot_offset(self, offset: int) -> None:
        with self.conn:
            self.conn.execute("INSERT INTO meta (key, value) VALUES ('telegram_offset', ?)"
                              " ON CONFLICT (key) DO UPDATE SET value = excluded.value", (str(int(offset)),))

    def queue_action(self, callback_id: str, action: str, posting_id: int, *, now: datetime,
                     payload: Optional[str] = None) -> bool:
        """Queue a button press. False if this callback was already queued: a press runs at most once.
        `payload` is free text the action carries (a vault_commit's words for the commit message)."""
        with self.conn:
            return self._insert_action(callback_id, action, posting_id, now=now, payload=payload)

    def _insert_action(self, callback_id: str, action: str, posting_id: int, *, now: datetime,
                       payload: Optional[str] = None) -> bool:
        """The INSERT alone, for use inside a transaction()."""
        if action not in ACTIONS:
            raise ValueError(f"unknown action {action!r}")
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO bot_actions (callback_id, action, posting_id, state, queued_at, payload)"
            " VALUES (?, ?, ?, 'queued', ?, ?)", (callback_id, action, posting_id, iso(now), payload))
        return cur.rowcount == 1

    def queue_if_none_open(self, callback_id: str, action: str, posting_id: int, *, now: datetime,
                           payload: Optional[str] = None) -> bool:
        """queue_action, unless this action is already queued or running for the posting. The check and the insert
        are one transaction, so a double press can't queue (and pay for) it twice."""
        with self.transaction():
            if self.has_open_action(posting_id, action):
                return False
            return self._insert_action(callback_id, action, posting_id, now=now, payload=payload)

    def mark_draft_moved(self, posting_id: int, note: str, *, now: datetime, folder: Optional[str] = None) -> None:
        """The dashboard moved this draft's files aside for a redraft: the row says so instead of claiming a done draft
        whose files are gone (it keeps its gaps). `folder` becomes the job folder if none is stored, so the new draft
        joins it. For use inside a transaction()."""
        self.conn.execute(
            "UPDATE drafts SET state = 'failed', error = ?, docx_path = NULL, warnings_path = NULL, pdf_path = NULL,"
            " pdf_pages = NULL, pdf_requested = 0, updated_at = ? WHERE posting_id = ?", (note, iso(now), posting_id))
        if folder:
            self.conn.execute("UPDATE postings SET draft_folder = ? WHERE id = ? AND draft_folder = ''",
                              (str(folder), posting_id))

    def is_busy(self, posting_id: int) -> bool:
        """Is any (non-bookkeeping) action for the posting queued or running?"""
        marks = ", ".join("?" for _ in BOOKKEEPING_ACTIONS)
        return self.conn.execute(
            f"SELECT 1 FROM bot_actions WHERE posting_id = ? AND state IN ('queued', 'running')"
            f" AND action NOT IN ({marks}) LIMIT 1", (posting_id, *BOOKKEEPING_ACTIONS)).fetchone() is not None

    def actions_for(self, posting_id: int, *, limit: int = 8) -> list[sqlite3.Row]:
        """This posting's recent actions, newest first, without the bookkeeping ones."""
        marks = ", ".join("?" for _ in BOOKKEEPING_ACTIONS)
        return self.conn.execute(
            f"SELECT * FROM bot_actions WHERE posting_id = ? AND action NOT IN ({marks}) ORDER BY id DESC LIMIT ?",
            (posting_id, *BOOKKEEPING_ACTIONS, limit)).fetchall()

    def has_open_action(self, posting_id: int, action: str) -> bool:
        """Is this action queued or running for the posting?"""
        return self.conn.execute(
            "SELECT 1 FROM bot_actions WHERE posting_id = ? AND action = ? AND state IN ('queued', 'running')",
            (posting_id, action)).fetchone() is not None

    # --- stars (the owner's own shortlist; separate from the scorer's `favorite`) ----------------------------------

    def is_starred(self, posting_id: int) -> bool:
        return self.conn.execute("SELECT 1 FROM stars WHERE posting_id = ?", (posting_id,)).fetchone() is not None

    def set_star(self, posting_id: int, starred: bool, *, now: datetime) -> None:
        with self.conn:
            if starred:
                self.conn.execute("INSERT OR IGNORE INTO stars (posting_id, starred_at) VALUES (?, ?)",
                                  (posting_id, iso(now)))
            else:
                self.conn.execute("DELETE FROM stars WHERE posting_id = ?", (posting_id,))

    def toggle_star(self, posting_id: int, *, now: datetime) -> bool:
        """Flip the star; returns the new state."""
        with self.conn:
            if self.conn.execute("DELETE FROM stars WHERE posting_id = ?", (posting_id,)).rowcount:
                return False
            self.conn.execute("INSERT INTO stars (posting_id, starred_at) VALUES (?, ?)", (posting_id, iso(now)))
            return True

    def queued_actions(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM bot_actions WHERE state = 'queued' ORDER BY id").fetchall()

    def claim_action(self, action_id: int, *, now: Optional[datetime] = None) -> bool:
        """queued -> running, atomically. False if someone else has it, or it already ran."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE bot_actions SET state = 'running', claimed_at = ? WHERE id = ? AND state = 'queued'",
                (iso(now or datetime.now(timezone.utc)), action_id))
        return cur.rowcount == 1

    def sweep_stale_actions(self, *, older_than: datetime, now: datetime) -> list[sqlite3.Row]:
        """Presses a dead worker left `running` since before `older_than` become `failed`. Returns them, so the
        caller can tell the owner once. Nothing is run again: a paid action is never retried by itself."""
        stale = self.conn.execute(
            "SELECT * FROM bot_actions WHERE state = 'running' AND COALESCE(claimed_at, queued_at) < ? ORDER BY id",
            (iso(older_than),)).fetchall()
        with self.conn:
            for row in stale:
                self.conn.execute("UPDATE bot_actions SET state = 'failed', note = 'stale: the worker died',"
                                  " finished_at = ? WHERE id = ?", (iso(now), row["id"]))
        return stale

    def finish_action(self, action_id: int, state: str, note: Optional[str], *, now: datetime) -> None:
        if state not in ("done", "failed"):
            raise ValueError(f"unknown action state {state!r}")
        with self.conn:
            self.conn.execute("UPDATE bot_actions SET state = ?, note = ?, finished_at = ? WHERE id = ?",
                              (state, note, iso(now), action_id))

    # --- spend ledger and counters -------------------------------------------------

    def record_spend(self, *, ts: datetime, run_id: str, model: str, label: str,
                     input_tokens: int, output_tokens: int, cost_usd: float) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO spend (ts, month, run_id, model, label, input_tokens, output_tokens, cost_usd)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (iso(ts), month_of(ts), run_id, model, label, input_tokens, output_tokens, cost_usd),
            )

    def month_spend(self, month: str) -> float:
        try:
            row = self.conn.execute("SELECT COALESCE(SUM(cost_usd), 0.0) FROM spend WHERE month = ?", (month,)).fetchone()
        except sqlite3.Error as e:
            raise LedgerUnreadable(str(e)) from e
        return float(row[0])

    def counter(self, month: str, name: str) -> int:
        row = self.conn.execute("SELECT value FROM counters WHERE month = ? AND name = ?", (month, name)).fetchone()
        return int(row[0]) if row else 0

    def bump_counter(self, month: str, name: str, n: int) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO counters (month, name, value) VALUES (?, ?, ?)"
                " ON CONFLICT (month, name) DO UPDATE SET value = counters.value + excluded.value",
                (month, name, n),
            )

    # --- runs ------------------------------------------------------------------------

    def save_run(self, run_id: str, *, started_at: datetime, report: dict) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO runs (run_id, started_at, report_json) VALUES (?, ?, ?)",
                              (run_id, iso(started_at), json.dumps(report, ensure_ascii=False)))

    def last_run(self) -> Optional[dict]:
        row = self.conn.execute("SELECT report_json FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None
