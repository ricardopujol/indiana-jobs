"""A note's box that the owner didn't touch since it was rendered is not a tick: an Undo made after the render stands."""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from src.job_hunt.pipeline import read_ticks, render_notes
from src.job_hunt.store import Store
from tests.job_hunt.test_bot import _p
from tests.job_hunt.test_pipeline import _cfg

NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)
DAY = date(2026, 11, 8)
ROOT = Path(__file__).resolve().parents[2]


def _setup(tmp_path):
    store = Store(tmp_path / "h.db")
    pid = store.add_posting(_p(1), run_date=DAY.isoformat(), now=NOW)
    return store, pid, tmp_path / "vault" / "Job Hunt"


def _render(store, notes_dir, tmp_path):
    render_notes(store, _cfg(), day=DAY, notes_dir=notes_dir, vault_root=tmp_path / "vault", month_spend=None,
                 show_threshold=4, learning_until=None, notices=(), dry_run=False)


def _read(store, notes_dir):
    return read_ticks(store, notes_dir, since=DAY - timedelta(days=3), now=NOW + timedelta(minutes=30))


def _edit_box(notes_dir, old, new):
    path = notes_dir / f"Job Hunt {DAY.isoformat()}.md"
    text = path.read_text(encoding="utf-8")
    assert f"- [{old}] " in text
    path.write_text(text.replace(f"- [{old}] ", f"- [{new}] ", 1), encoding="utf-8", newline="\n")


def test_an_undo_made_after_a_render_is_not_reverted_by_the_stale_box(tmp_path):
    store, pid, notes_dir = _setup(tmp_path)
    token = store.label_if_new(pid, "skipped", origin="telegram", now=NOW)
    _render(store, notes_dir, tmp_path)                           # the pdf pass re-renders: the line says [-]
    assert store.unlabel_if(pid, token, now=NOW + timedelta(minutes=5))   # Undo; the vault isn't touched
    assert _read(store, notes_dir)[0] == 0
    assert store.status_of(pid) == "new" and store.label_rows() == []


def test_a_real_tick_made_after_a_render_still_applies(tmp_path):
    store, pid, notes_dir = _setup(tmp_path)
    _render(store, notes_dir, tmp_path)
    _edit_box(notes_dir, " ", "x")
    assert _read(store, notes_dir)[0] == 1
    assert store.status_of(pid) == "applied"


def test_a_box_he_flips_after_an_undo_still_applies(tmp_path):
    store, pid, notes_dir = _setup(tmp_path)
    token = store.label_if_new(pid, "skipped", origin="telegram", now=NOW)
    _render(store, notes_dir, tmp_path)
    store.unlabel_if(pid, token, now=NOW + timedelta(minutes=5))
    _edit_box(notes_dir, "-", "x")                                # a different box than the one rendered: new evidence
    assert _read(store, notes_dir)[0] == 1 and store.status_of(pid) == "applied"


def test_a_note_rendered_before_this_fix_still_reads_ticks_as_before(tmp_path):
    store, pid, notes_dir = _setup(tmp_path)
    _render(store, notes_dir, tmp_path)
    store.conn.execute("DELETE FROM note_boxes")                  # nothing recorded for it
    store.conn.commit()
    _edit_box(notes_dir, " ", "-")
    assert _read(store, notes_dir)[0] == 1 and store.status_of(pid) == "skipped"
