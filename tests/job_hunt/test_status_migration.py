"""The status-table rebuild (origin 'telegram') is one transaction, and a half-done one heals on the next open."""

import sqlite3
from datetime import datetime, timezone

import pytest

from src.job_hunt.models import Posting
from src.job_hunt.store import Store

NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)
OLD_STATUS = ("CREATE TABLE {name} (posting_id INTEGER PRIMARY KEY REFERENCES postings (id),"
              " value TEXT NOT NULL CHECK (value IN ('new', 'applied', 'skipped', 'expired')), updated_at TEXT NOT NULL,"
              " origin TEXT NOT NULL CHECK (origin IN ('db', 'note')))")


def _old_db(path, n=3):
    """A database as it was before the Telegram buttons: n postings, the old-shape status table."""
    s = Store(path)
    for i in range(n):
        s.add_posting(Posting(title=f"T{i}", company="Acme", url=f"https://a.test/{i}", source="s", track="audio"),
                      run_date="2026-11-08", now=NOW)
    s.close()
    raw = sqlite3.connect(path)
    raw.executescript("ALTER TABLE status RENAME TO status_tmp;" + OLD_STATUS.format(name="status") + ";"
                      " INSERT INTO status SELECT * FROM status_tmp; DROP TABLE status_tmp;")
    raw.execute("UPDATE status SET value = 'applied', origin = 'note' WHERE posting_id = 1")
    raw.commit()
    raw.close()


def _tables(path):
    raw = sqlite3.connect(path)
    try:
        return {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        raw.close()


def test_a_failure_in_the_middle_rolls_everything_back_and_the_next_open_finishes(tmp_path, monkeypatch):
    path = tmp_path / "h.db"
    _old_db(path)

    def die(step):
        if step == "created":   # after the RENAME and the CREATE, before the copy
            raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(Store, "_migration_probe", staticmethod(die))
    with pytest.raises(sqlite3.OperationalError):
        Store(path)
    raw = sqlite3.connect(path)
    assert "status_old" not in _tables(path)                       # the whole rebuild was rolled back
    assert raw.execute("SELECT COUNT(*) FROM status").fetchone()[0] == 3
    assert "'telegram'" not in raw.execute("SELECT sql FROM sqlite_master WHERE name = 'status'").fetchone()[0]
    raw.close()
    monkeypatch.undo()
    s = Store(path)
    assert sum(s.status_counts().values()) == 3 and s.status_of(1) == "applied" and "status_old" not in _tables(path)
    s.set_status(1, "skipped", origin="telegram", now=NOW)


def test_a_leftover_status_old_with_an_empty_new_status_is_finished_not_ignored(tmp_path):
    """The state the old, non-atomic rebuild could leave: every row stranded in status_old."""
    path = tmp_path / "h.db"
    _old_db(path)
    raw = sqlite3.connect(path)
    raw.executescript("ALTER TABLE status RENAME TO status_old;"
                      " CREATE TABLE status (posting_id INTEGER PRIMARY KEY REFERENCES postings (id),"
                      " value TEXT NOT NULL CHECK (value IN ('new', 'applied', 'skipped', 'expired')),"
                      " updated_at TEXT NOT NULL, origin TEXT NOT NULL CHECK (origin IN ('db', 'note', 'telegram')))")
    raw.commit()
    raw.close()
    s = Store(path)
    assert sum(s.status_counts().values()) == 3 and s.status_of(1) == "applied"
    assert "status_old" not in _tables(path)


def test_a_leftover_status_old_with_no_status_at_all_is_restored(tmp_path):
    path = tmp_path / "h.db"
    _old_db(path)
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE status RENAME TO status_old")
    raw.commit()
    raw.close()
    s = Store(path)
    assert sum(s.status_counts().values()) == 3 and "status_old" not in _tables(path)


def test_rows_already_in_the_new_status_win_over_the_leftover_copy(tmp_path):
    path = tmp_path / "h.db"
    _old_db(path)
    raw = sqlite3.connect(path)
    raw.executescript("ALTER TABLE status RENAME TO status_old;"
                      " CREATE TABLE status (posting_id INTEGER PRIMARY KEY REFERENCES postings (id),"
                      " value TEXT NOT NULL CHECK (value IN ('new', 'applied', 'skipped', 'expired')),"
                      " updated_at TEXT NOT NULL, origin TEXT NOT NULL CHECK (origin IN ('db', 'note', 'telegram')));"
                      " INSERT INTO status VALUES (1, 'skipped', '2026-11-09T00:00:00+00:00', 'telegram')")
    raw.commit()
    raw.close()
    s = Store(path)
    assert s.status_of(1) == "skipped" and sum(s.status_counts().values()) == 3


def test_a_current_database_is_left_alone(tmp_path, monkeypatch):
    path = tmp_path / "h.db"
    Store(path).close()
    steps = []
    monkeypatch.setattr(Store, "_migration_probe", staticmethod(steps.append))
    Store(path).close()
    assert steps == []
