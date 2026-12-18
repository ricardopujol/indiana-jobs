"""Jobs the owner already labelled (applied, not interested) never come back as matches, on any board."""

import sqlite3
from datetime import datetime, timedelta, timezone

from src.job_hunt.dedup import LabelledIndex, url_key
from src.job_hunt.models import Posting
from src.job_hunt.note import NoteContext, item_from_row, render_note
from src.job_hunt.store import Store
from tests.job_hunt.test_pipeline import NOW, _cfg, _facts, _note, _run

DAY = "2026-11-07"


def _p(i=1, **over):
    base = dict(title="Senior Sound Designer", company="Acme", url=f"https://a.test/{i}", source="test",
                description="Wwise " * 80, location="Remote", work_type="Remote", posted_at=NOW - timedelta(days=1),
                track="audio")
    base.update(over)
    return Posting(**base)


def _label(store, pid, value, origin="telegram"):
    store.set_status(pid, value, origin=origin, now=NOW)
    store.save_label(pid, value, now=NOW)


# --- the index -----------------------------------------------------------------------------------------------------

def test_the_index_finds_the_same_url_and_the_same_company_and_title_on_another_board():
    index = LabelledIndex([(7, url_key("https://a.test/1"), "acme|designer senior sound|remote")])
    assert index.find(_p(1, title="Other title")) == 7                           # same URL
    assert index.find(_p(2, url="https://other.test/x", source="board2")) == 7   # same company + title, another board
    assert index.find(_p(3, url="https://other.test/y", title="Composer")) is None
    assert index.find(_p(4, url="https://other.test/z", company="Other Co")) is None


def test_the_index_keeps_the_first_labelled_id_and_skips_an_empty_key():
    index = LabelledIndex([(3, url_key("https://a.test/1"), ""), (9, url_key("https://a.test/1"), "")])
    assert index.find(_p(1)) == 3
    assert LabelledIndex([]).find(_p(1)) is None


# --- the store -----------------------------------------------------------------------------------------------------

def test_labelled_keys_list_only_applied_and_not_interested_postings(tmp_path):
    s = Store(tmp_path / "h.db")
    a, b, c = (s.add_posting(_p(i, title=f"T{i}"), run_date=DAY, now=NOW) for i in (1, 2, 3))
    _label(s, a, "applied")
    _label(s, b, "skipped")
    assert sorted(i for i, _, _ in s.labelled_keys()) == [a, b]
    assert c not in [i for i, _, _ in s.labelled_keys()]


def test_a_telegram_label_is_accepted_and_an_older_database_gets_the_new_origin(tmp_path):
    path = tmp_path / "old.db"
    s = Store(path)
    pid = s.add_posting(_p(1), run_date=DAY, now=NOW)
    s.close()
    old = sqlite3.connect(path)   # rebuild the status table the way a pre-telegram database has it
    old.executescript(
        "PRAGMA foreign_keys = OFF; ALTER TABLE status RENAME TO status_old;"
        " CREATE TABLE status (posting_id INTEGER PRIMARY KEY REFERENCES postings (id),"
        " value TEXT NOT NULL CHECK (value IN ('new', 'applied', 'skipped', 'expired')), updated_at TEXT NOT NULL,"
        " origin TEXT NOT NULL CHECK (origin IN ('db', 'note')));"
        " INSERT INTO status SELECT * FROM status_old; DROP TABLE status_old;")
    old.commit()
    old.close()
    s = Store(path)   # opening it migrates
    s.set_status(pid, "applied", origin="telegram", now=NOW)
    assert s.status_of(pid) == "applied"
    assert s.conn.execute("SELECT origin FROM status WHERE posting_id = ?", (pid,)).fetchone()[0] == "telegram"


def test_a_posting_stored_as_a_dup_is_not_scored(tmp_path):
    s = Store(tmp_path / "h.db")
    first = s.add_posting(_p(1), run_date=DAY, now=NOW)
    dup = s.add_posting(_p(2), run_date=DAY, now=NOW, dup_of=first)
    assert [r["id"] for r in s.pending_scores(posted_after=NOW - timedelta(days=7))] == [first]
    assert s.row(dup)["dup_of"] == first and s.row(first)["dup_of"] is None


# --- the pipeline --------------------------------------------------------------------------------------------------

def test_a_labelled_posting_that_is_scored_again_stays_out_of_the_matches_and_the_digest(tmp_path):
    store = Store(tmp_path / "h.db")
    first = _run(store, tmp_path)
    shown = first.matches[0]["posting_id"]
    _label(store, shown, "skipped")
    store.save_score(shown, _facts(score=9), final_score=9, kept=True, gate_reason=None, flags=(), favorite=False,
                     scorer="m", now=NOW)   # re-scored today, higher than ever
    again = _run(store, tmp_path)
    assert shown not in [m["posting_id"] for m in again.matches]
    assert len(again.matches) == len(first.matches) - 1
    assert f"Job hunt 2026-11-07: {len(again.matches)} match" in again.digest_text
    assert f"- [-] " in _note(tmp_path) and f"%%jh:{shown}%%" in _note(tmp_path)   # still ticked in its own day's note


def test_the_same_job_on_another_board_goes_below_not_into_the_matches(tmp_path):
    store = Store(tmp_path / "h.db")
    first = _run(store, tmp_path)
    labelled = first.matches[0]["posting_id"]
    _label(store, labelled, "applied")
    # Two days on, with a one-day dedup horizon, the company + title key is new again; the first board's URL
    # key is gone, so this is "the same job on another board".
    store.conn.execute("UPDATE postings SET url_key = 'gone.test/' || id")
    store.conn.commit()
    cfg = _cfg()
    cfg = cfg.model_copy(update={"dedup_expiry_days": 1})
    second = _run(store, tmp_path, now=NOW + timedelta(days=2), cfg=cfg)
    dup_rows = [r for r in store.conn.execute("SELECT id, dup_of FROM postings WHERE dup_of IS NOT NULL")]
    assert dup_rows and all(r["dup_of"] is not None for r in dup_rows)
    assert {m["posting_id"] for m in second.matches}.isdisjoint(r["id"] for r in dup_rows)
    note = _note(tmp_path, day=second.day)
    assert "dup of labelled #" in note
    dup_id = dup_rows[0]["id"]
    below = note.split("## Below")[1]
    assert f"%%jh:{dup_id}%%" in below and f"%%jh:{dup_id}%%" not in note.split("## Below")[0]


def test_unlabelled_postings_still_match(tmp_path):
    store = Store(tmp_path / "h.db")
    report = _run(store, tmp_path)
    assert report.matches and "dup of labelled" not in _note(tmp_path)


def test_a_dup_renders_below_with_the_labelled_id(tmp_path):
    s = Store(tmp_path / "h.db")
    first = s.add_posting(_p(1), run_date=DAY, now=NOW)
    dup = s.add_posting(_p(2), run_date=DAY, now=NOW, dup_of=first)
    s.save_score(dup, _facts(score=9), final_score=9, kept=True, gate_reason=None, flags=(), favorite=True,
                 scorer="m", now=NOW)   # even a favourite with a high score
    item = item_from_row(s.row(dup), vault_root=tmp_path, draft_threshold=6, waiting_tracks=())
    ctx = NoteContext(day=NOW.date(), previous_note="p", profile_note="Profile", tags=("a", "b", "c"),
                      month_spend=0.0, monthly_limit=60.0)
    text = render_note(ctx, [item])
    assert "## Matches (0)" in text and f"dup of labelled #{first}" in text
    assert text.index("## Below") < text.index(f"%%jh:{dup}%%")



# --- the 90-day horizon and no wildcard locations -------------------------------------------------------------------

def test_a_labelled_posting_without_a_location_does_not_hide_other_cities():
    nowhere = LabelledIndex([(7, "x.test/1", "acme|designer senior sound")])   # labelled with no location at all
    assert nowhere.find(_p(2, url="https://o.test/2", location="Toronto, ON")) is None
    assert nowhere.find(_p(3, url="https://o.test/3", location="")) == 7        # the same wildcard key is a true copy
    located = LabelledIndex([(8, "x.test/1", "acme|designer senior sound|montreal|can qc")])
    assert located.find(_p(4, url="https://o.test/4", location="Montréal, QC")) == 8
    assert located.find(_p(5, url="https://o.test/5", location="")) is None     # an unspecified copy is not proof either
    assert located.find(_p(6, url="https://o.test/6", location="Toronto, ON")) is None


def test_the_labelled_keys_keep_a_label_for_its_horizon_then_only_the_url_stays(tmp_path):
    s = Store(tmp_path / "h.db")
    old, fresh = (s.add_posting(_p(i, title=f"T{i}"), run_date=DAY, now=NOW) for i in (1, 2))
    s.set_status(old, "skipped", origin="telegram", now=NOW - timedelta(days=91))
    s.set_status(fresh, "applied", origin="note", now=NOW - timedelta(days=89))
    rows = {i: (u, c) for i, u, c in s.labelled_keys(ct_since=NOW - timedelta(days=90))}
    assert rows[old][0] and rows[old][1] == ""        # past the horizon: the URL still counts, the company+title key doesn't
    assert rows[fresh][0] and rows[fresh][1]          # inside it: both count


def test_a_same_title_copy_with_a_new_url_after_the_horizon_is_a_new_posting(tmp_path):
    store = Store(tmp_path / "h.db")
    first = _run(store, tmp_path)
    labelled = first.matches[0]["posting_id"]
    store.set_status(labelled, "skipped", origin="telegram", now=NOW)
    store.save_label(labelled, "skipped", now=NOW)
    store.conn.execute("UPDATE postings SET url_key = 'gone.test/' || id")
    store.conn.commit()
    cfg = _cfg().model_copy(update={"dedup_expiry_days": 1, "labelled_hide_days": 1})
    second = _run(store, tmp_path, now=NOW + timedelta(days=2), cfg=cfg)   # two days on: past a one-day horizon
    assert store.conn.execute("SELECT COUNT(*) FROM postings WHERE dup_of IS NOT NULL").fetchone()[0] == 0
    assert second.new_postings > 0 and second.matches


def test_the_horizon_is_a_config_value_defaulting_to_90_days():
    assert _cfg().labelled_hide_days == 90
