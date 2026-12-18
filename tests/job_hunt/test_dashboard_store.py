"""The store's dashboard v2 pieces: stars, an action's payload, and the actions shown on a job."""

import sqlite3
from datetime import datetime, timedelta, timezone

from src.job_hunt.models import Posting
from src.job_hunt.store import Store

NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)


def _posting(store, i=1):
    return store.add_posting(Posting(title=f"Job {i}", company="Acme", url=f"https://a.test/{i}", source="t",
                                     description="d", location="Remote", work_type="Remote", track="audio"),
                             run_date="2026-11-08", now=NOW)


def test_an_old_database_gets_the_stars_table_and_the_payload_column(tmp_path):
    db = tmp_path / "old.db"
    store = Store(db)
    pid = _posting(store)
    store.conn.execute("DROP TABLE stars")
    store.conn.execute("ALTER TABLE bot_actions DROP COLUMN payload")
    store.conn.commit()
    store.close()
    store = Store(db)   # the migration runs on open
    tables = {r[0] for r in store.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    cols = {r[1] for r in store.conn.execute("PRAGMA table_info(bot_actions)")}
    assert "stars" in tables and "payload" in cols
    assert store.toggle_star(pid, now=NOW) is True   # and the new table works
    store.close()
    assert {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(stars)")} == {"posting_id", "starred_at"}


def test_toggle_star_flips_and_reports_the_new_state(tmp_path):
    store = Store(tmp_path / "s.db")
    pid = _posting(store)
    assert store.is_starred(pid) is False
    assert store.toggle_star(pid, now=NOW) is True and store.is_starred(pid) is True
    assert store.toggle_star(pid, now=NOW) is False and store.is_starred(pid) is False


def test_set_star_is_idempotent(tmp_path):
    store = Store(tmp_path / "s.db")
    pid = _posting(store)
    store.set_star(pid, True, now=NOW)
    store.set_star(pid, True, now=NOW + timedelta(hours=1))
    assert store.conn.execute("SELECT COUNT(*) FROM stars").fetchone()[0] == 1
    assert store.conn.execute("SELECT starred_at FROM stars").fetchone()[0] == NOW.isoformat(timespec="seconds")
    store.set_star(pid, False, now=NOW)
    store.set_star(pid, False, now=NOW)
    assert store.is_starred(pid) is False


def test_a_star_survives_a_label_and_its_undo(tmp_path):
    store = Store(tmp_path / "s.db")
    pid = _posting(store)
    store.set_star(pid, True, now=NOW)
    token = store.label_if_new(pid, "skipped", origin="telegram", now=NOW)
    assert store.is_starred(pid)
    assert store.unlabel_if(pid, token, now=NOW) and store.is_starred(pid)


def test_the_row_carries_starred(tmp_path):
    store = Store(tmp_path / "s.db")
    a, b = _posting(store, 1), _posting(store, 2)
    store.set_star(b, True, now=NOW)
    assert (store.row(a)["starred"], store.row(b)["starred"]) == (0, 1)


def test_queue_action_keeps_a_payload_and_a_vault_commit_is_a_known_action(tmp_path):
    store = Store(tmp_path / "s.db")
    pid = _posting(store)
    assert store.queue_action("web-1", "vault_commit", pid, now=NOW, payload="saved the cover letter")
    row = store.queued_actions()[0]
    assert (row["action"], row["payload"]) == ("vault_commit", "saved the cover letter")
    assert store.queue_action("web-2", "make_pdf", pid, now=NOW)
    assert store.queued_actions()[1]["payload"] is None


def test_actions_for_a_posting_newest_first_and_only_that_posting(tmp_path):
    store = Store(tmp_path / "s.db")
    a, b = _posting(store, 1), _posting(store, 2)
    store.queue_action("1", "draft_cv", a, now=NOW)
    store.queue_action("2", "make_pdf", a, now=NOW + timedelta(minutes=1))
    store.queue_action("3", "draft_cv", b, now=NOW)
    store.queue_action("4", "vault_commit", a, now=NOW, payload="x")   # bookkeeping: never shown as a job
    assert [r["action"] for r in store.actions_for(a)] == ["make_pdf", "draft_cv"]
    assert store.has_open_action(a, "draft_cv") is True
    store.finish_action(store.queued_actions()[0]["id"], "done", None, now=NOW)
    assert store.has_open_action(a, "draft_cv") is False
    assert store.has_open_action(b, "make_pdf") is False
