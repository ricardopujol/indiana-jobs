import json
from datetime import datetime, timedelta, timezone

import pytest

from src.job_hunt.models import Posting, ScoreResult
from src.job_hunt.store import LedgerUnreadable, Store, month_of, posting_from_row

NOW = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)
DAY = "2026-11-07"


def _p(i, **over):
    base = dict(title=f"Sound Designer {i}", company="Acme", url=f"https://a.test/{i}", source="test",
                description="Wwise", location="Remote", work_type="Remote", posted_at=NOW - timedelta(days=1),
                track="audio")
    base.update(over)
    return Posting(**base)


def _result(score=8, archetype="sound_design"):
    return ScoreResult(age_days=1, seniority="senior", seniority_quote="", location="pass", location_quote="",
                       archetype=archetype, unreal_focus=False, unreal_experience_required="unknown",
                       unreal_quote="", tools_hit=("Wwise",), score=score, why="w")


def _score(s, pid, score=8, kept=True, **kw):
    s.save_score(pid, _result(score), final_score=score, kept=kept, gate_reason=None if kept else "location",
                 flags=kw.get("flags", ()), favorite=kw.get("favorite", False), scorer="m", now=NOW)


def test_add_posting_starts_new_and_round_trips(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = s.add_posting(_p(1), run_date=DAY, now=NOW, guard_verdict="posting_guard: clean")
    assert s.status_of(pid) == "new"
    assert posting_from_row(s.row(pid)) == _p(1)
    assert s.row(pid)["guard_verdict"] == "posting_guard: clean"


def test_the_application_code_round_trips_through_the_store(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = s.add_posting(_p(1, application_code="SUPREME"), run_date=DAY, now=NOW)
    assert posting_from_row(s.row(pid)).application_code == "SUPREME"
    assert s.row(pid)["application_code"] == "SUPREME"


def test_a_later_sighting_fills_in_a_missing_code_but_never_overwrites_one(tmp_path):
    """Miguel Y1: the first source to store a posting may not know the code word the second one does."""
    s = Store(tmp_path / "h.db")
    bare = s.add_posting(_p(1), run_date=DAY, now=NOW)
    coded = s.add_posting(_p(2, application_code="FIRST"), run_date=DAY, now=NOW)
    other = s.add_posting(_p(3), run_date=DAY, now=NOW)
    assert s.fill_application_code("SUPREME", url_key="https://a.test/1", ct_keys=[]) == 1
    assert s.fill_application_code("SECOND", url_key="https://a.test/2", ct_keys=[]) == 0
    assert s.fill_application_code("VIACT", url_key="https://nowhere.test", ct_keys=["acme|3 designer sound|remote"]) == 1
    assert s.fill_application_code("", url_key="https://a.test/1", ct_keys=[]) == 0           # nothing to fill in
    assert [s.row(i)["application_code"] for i in (bare, coded, other)] == ["SUPREME", "FIRST", "VIACT"]


def test_an_older_database_gains_the_application_code_column(tmp_path):
    """Miguel Y2: rows that exist BEFORE the migration must survive it, reading as the default ''."""
    path = tmp_path / "old.db"
    s = Store(path)
    before = [s.add_posting(_p(i), run_date=DAY, now=NOW) for i in (1, 2)]
    s.set_status(before[1], "applied", origin="note", now=NOW)
    s.conn.execute("ALTER TABLE postings DROP COLUMN application_code")   # what a database from before looks like
    s.conn.commit()
    s.close()
    reopened = Store(path)
    try:
        assert "application_code" in {r[1] for r in reopened.conn.execute("PRAGMA table_info(postings)")}
        assert [reopened.row(i)["application_code"] for i in before] == ["", ""]
        assert [reopened.row(i)["title"] for i in before] == ["Sound Designer 1", "Sound Designer 2"]
        assert [reopened.status_of(i) for i in before] == ["new", "applied"]
        new_id = reopened.add_posting(_p(3, application_code="NEW"), run_date=DAY, now=NOW)
        assert reopened.row(new_id)["application_code"] == "NEW"
    finally:
        reopened.close()


def test_known_keys_persist_across_connections(tmp_path):
    s1 = Store(tmp_path / "h.db")
    s1.add_posting(_p(1), run_date=DAY, now=NOW)
    s1.close()
    assert Store(tmp_path / "h.db").known_keys() == ({"https://a.test/1"}, {"acme|1 designer sound|remote"})


def test_keys_last_seen_before_the_horizon_count_as_new_and_seeing_them_again_renews_them(tmp_path):
    """Dexter 1: a re-posted role months later must not be hidden by a key from the first posting."""
    s = Store(tmp_path / "h.db")
    old = NOW - timedelta(days=60)
    s.add_posting(_p(1), run_date="2026-09-08", now=old)
    s.add_posting(_p(2), run_date="2026-10-20", now=NOW - timedelta(days=18))
    horizon = NOW - timedelta(days=45)
    urls, cts = s.known_keys(seen_since=horizon)
    assert urls == {"https://a.test/2"} and cts == {"acme|2 designer sound|remote"}
    s.touch_seen(["https://a.test/1"], ["acme|1 designer sound|remote"], now=NOW)
    assert "https://a.test/1" in s.known_keys(seen_since=horizon)[0]


def test_url_keys_of_postings_owner_acted_on_never_expire(tmp_path):
    """R3: applied or skipped postings keep blocking their own URL however long they were absent from the feeds."""
    s = Store(tmp_path / "h.db")
    long_ago = NOW - timedelta(days=50)
    ids = {n: s.add_posting(_p(i), run_date="2026-09-18", now=long_ago)
           for i, n in enumerate(["applied", "skipped", "untouched", "expired"], start=1)}
    s.set_status(ids["applied"], "applied", origin="note", now=long_ago)
    s.set_status(ids["skipped"], "skipped", origin="note", now=long_ago)
    s.set_status(ids["expired"], "expired", origin="db", now=long_ago)
    urls, cts = s.known_keys(seen_since=NOW - timedelta(days=45))
    assert urls == {"https://a.test/1", "https://a.test/2"}           # applied, skipped
    assert cts == set()                                               # the ct horizon is unchanged
    assert s.known_keys()[0] == {f"https://a.test/{i}" for i in (1, 2, 3, 4)}   # no horizon: everything


def test_set_status_validates(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = s.add_posting(_p(1), run_date=DAY, now=NOW)
    s.set_status(pid, "applied", origin="note", now=NOW)
    assert s.status_of(pid) == "applied"
    with pytest.raises(ValueError):
        s.set_status(pid, "maybe", origin="db", now=NOW)


def test_pending_scores_include_undated_and_skip_old_scored_or_moved(tmp_path):
    s = Store(tmp_path / "h.db")
    fresh = s.add_posting(_p(1), run_date=DAY, now=NOW)
    undated = s.add_posting(_p(2, posted_at=None), run_date=DAY, now=NOW)
    scored = s.add_posting(_p(3), run_date=DAY, now=NOW)
    _score(s, scored)
    s.add_posting(_p(4, posted_at=NOW - timedelta(days=10)), run_date=DAY, now=NOW)
    applied = s.add_posting(_p(5), run_date=DAY, now=NOW)
    s.set_status(applied, "applied", origin="db", now=NOW)
    assert [r["id"] for r in s.pending_scores(posted_after=NOW - timedelta(days=7))] == [fresh, undated]


def test_a_posting_whose_score_keeps_failing_stops_being_pending(tmp_path):
    """Dexter 4: each failed attempt is billed, so the retries are bounded."""
    s = Store(tmp_path / "h.db")
    pid = s.add_posting(_p(1), run_date=DAY, now=NOW)
    horizon = NOW - timedelta(days=7)
    for attempt in (1, 2):
        s.record_score_failure(pid)
        assert [r["id"] for r in s.pending_scores(posted_after=horizon, max_failures=3)] == [pid], attempt
    s.record_score_failure(pid)
    assert s.pending_scores(posted_after=horizon, max_failures=3) == []
    assert s.row(pid)["score_failures"] == 3


def test_save_score_keeps_facts_gate_and_flags(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = s.add_posting(_p(1), run_date=DAY, now=NOW)
    s.save_score(pid, _result(9), final_score=9, kept=False, gate_reason="location", flags=("location unclear",),
                 favorite=True, scorer="claude-haiku-5-5", now=NOW)
    row = s.row(pid)
    assert (row["score"], row["model_score"], row["gate"], row["gate_reason"], row["favorite"]) == (9, 9, "dropped", "location", 1)
    assert json.loads(row["flags"]) == ["location unclear"] and json.loads(row["tools_hit"]) == ["Wwise"]


def test_pending_drafts_respect_gate_threshold_state_attempts_and_skipped_tracks(tmp_path):
    s = Store(tmp_path / "h.db")
    names = ["undrafted", "low", "dropped", "done", "failed_once", "failed_twice", "skipped", "applied", "ai"]
    ids = {n: s.add_posting(_p(i, track="ai_automation" if n == "ai" else "audio"), run_date=DAY, now=NOW)
           for i, n in enumerate(names)}
    for n, pid in ids.items():
        _score(s, pid, score=5 if n == "low" else 8, kept=n != "dropped")
    s.save_draft(ids["done"], state="done", now=NOW, docx_path="x.docx")
    s.save_draft(ids["failed_once"], state="failed", now=NOW, error="boom")
    for _ in range(2):
        s.save_draft(ids["failed_twice"], state="failed", now=NOW, error="boom")
    s.save_draft(ids["skipped"], state="skipped", now=NOW, error="no text")
    s.set_status(ids["applied"], "applied", origin="db", now=NOW)
    pending = s.pending_drafts(threshold=6, max_attempts=2)
    # the store knows nothing of tracks; the pipeline filters the ones still waiting for their CV mode
    assert sorted(r["id"] for r in pending) == sorted([ids["undrafted"], ids["failed_once"], ids["ai"]])


def test_flagged_postings_are_not_drafted_until_draft_anyway_is_ticked(tmp_path):
    """Miguel Y3: a posting with a hardening alarm waits for the owner's go-ahead."""
    s = Store(tmp_path / "h.db")
    clean = s.add_posting(_p(1), run_date=DAY, now=NOW)
    flagged = s.add_posting(_p(2), run_date=DAY, now=NOW, guard_alarm=True)
    for pid in (clean, flagged):
        _score(s, pid)
    assert [r["id"] for r in s.pending_drafts(threshold=6, max_attempts=3)] == [clean]
    assert [r["id"] for r in s.held_for_review(threshold=6)] == [flagged]
    assert s.request_draft(flagged, now=NOW) is True
    assert s.request_draft(flagged, now=NOW) is False      # already asked
    assert s.request_draft(clean, now=NOW) is False        # nothing to approve
    assert sorted(r["id"] for r in s.pending_drafts(threshold=6, max_attempts=3)) == sorted([clean, flagged])
    assert s.held_for_review(threshold=6) == []


def test_pdf_requests_queue_once_and_clear_when_made(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = s.add_posting(_p(1), run_date=DAY, now=NOW)
    nodraft = s.add_posting(_p(2), run_date=DAY, now=NOW)
    s.save_draft(pid, state="done", now=NOW, docx_path="cv.docx")
    assert s.request_pdf(pid, now=NOW) is True
    assert s.request_pdf(pid, now=NOW) is False      # already requested
    assert s.request_pdf(nodraft, now=NOW) is False  # no DOCX to convert
    assert [r["id"] for r in s.pdf_queue()] == [pid]
    s.save_pdf(pid, pdf_path="cv.pdf", pages=2, now=NOW)
    assert s.pdf_queue() == [] and s.row(pid)["pdf_path"] == "cv.pdf" and s.row(pid)["pdf_pages"] == 2


def test_labels_copy_the_score_and_list_newest_first(tmp_path):
    s = Store(tmp_path / "h.db")
    a = s.add_posting(_p(1), run_date=DAY, now=NOW)
    b = s.add_posting(_p(2, track="ai_automation"), run_date=DAY, now=NOW)
    c = s.add_posting(_p(3), run_date=DAY, now=NOW)
    _score(s, a, score=8)
    _score(s, b, score=4)
    s.save_label(a, "applied", now=NOW)
    s.save_label(b, "skipped", now=NOW + timedelta(hours=1))
    s.save_label(c, "skipped", now=NOW + timedelta(hours=2))  # unscored: score stays NULL
    rows = {r["posting_id"]: r for r in s.label_rows()}
    assert (rows[a]["label"], rows[a]["score"], rows[b]["track"], rows[c]["score"]) == ("applied", 8, "ai_automation", None)
    recent = s.recent_labels(per_label=1)  # unscored labels can't be examples, so c is left out
    assert [(r["label"], r["posting_id"]) for r in recent] == [("skipped", b), ("applied", a)]
    with pytest.raises(ValueError):
        s.save_label(a, "maybe", now=NOW)


def test_month_spend_sums_one_month_and_fails_closed(tmp_path):
    s = Store(tmp_path / "h.db")
    for usd, ts in ((1.25, NOW), (0.75, NOW), (9.0, NOW - timedelta(days=40))):
        s.record_spend(ts=ts, run_id="r", model="m", label="a", input_tokens=1, output_tokens=1, cost_usd=usd)
    assert s.month_spend(month_of(NOW)) == 2.0 and s.month_spend("2030-01") == 0.0
    s.conn.execute("DROP TABLE spend")
    with pytest.raises(LedgerUnreadable):
        s.month_spend(month_of(NOW))


def test_counters_first_run_date_and_runs(tmp_path):
    s = Store(tmp_path / "h.db")
    s.bump_counter("2026-11", "jsearch_requests", 2)
    s.bump_counter("2026-11", "jsearch_requests", 3)
    assert s.counter("2026-11", "jsearch_requests") == 5 and s.counter("2026-12", "jsearch_requests") == 0
    assert s.first_run_date() is None
    assert s.ensure_first_run_date("2026-11-07") == "2026-11-07"
    assert s.ensure_first_run_date("2026-12-01") == "2026-11-07"  # set once
    assert s.last_run() is None
    s.save_run("r1", started_at=NOW - timedelta(days=1), report={"day": "2026-11-06"})
    s.save_run("r2", started_at=NOW, report={"day": DAY})
    assert s.last_run() == {"day": DAY}


def test_expire_stale_uses_first_seen_for_undated_and_only_moves_new(tmp_path):
    s = Store(tmp_path / "h.db")
    old = s.add_posting(_p(1, posted_at=NOW - timedelta(days=40)), run_date="2026-10-01", now=NOW)
    old_applied = s.add_posting(_p(2, posted_at=NOW - timedelta(days=40)), run_date="2026-10-01", now=NOW)
    s.set_status(old_applied, "applied", origin="db", now=NOW)
    undated_old = s.add_posting(_p(3, posted_at=None), run_date="2026-10-01", now=NOW - timedelta(days=40))
    recent = s.add_posting(_p(4), run_date=DAY, now=NOW)
    assert s.expire_stale(posted_before=NOW - timedelta(days=30), now=NOW) == 2
    assert [s.status_of(i) for i in (old, old_applied, undated_old, recent)] == ["expired", "applied", "expired", "new"]


def test_rows_for_day_order_and_status_counts(tmp_path):
    s = Store(tmp_path / "h.db")
    a, b, c = (s.add_posting(_p(i), run_date=DAY, now=NOW) for i in (1, 2, 3))
    _score(s, a, score=4)
    _score(s, c, score=9)
    assert [r["id"] for r in s.rows_for_day(DAY)] == [c, a, b]
    assert s.days_with_postings(since="2026-11-01") == [DAY]
    assert s.status_counts() == {"new": 3, "applied": 0, "skipped": 0, "expired": 0}


# --- pay facts and the proposals queue (Upwork) ---------------------------------------------------------------------

UPWORK = "https://www.upwork.com/freelance-jobs/apply/Sound-Designer_~01abc/"


def test_the_pay_facts_are_saved_with_the_score(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = s.add_posting(_p(1, url=UPWORK), run_date=DAY, now=NOW)
    paid = ScoreResult(age_days=1, seniority="mid", seniority_quote="", location="pass", location_quote="",
                       archetype="sound_design", unreal_focus=False, unreal_experience_required="unknown",
                       unreal_quote="", tools_hit=(), score=8, why="w", pay_type="hourly", pay_min=30, pay_max=45,
                       pay_quote="$30-$45/hr")
    s.save_score(pid, paid, final_score=6, kept=True, gate_reason=None, flags=[], favorite=False, scorer="m", now=NOW)
    row = s.conn.execute("SELECT pay_type, pay_min, pay_max, pay_quote FROM scores WHERE posting_id = ?", (pid,)).fetchone()
    assert tuple(row) == ("hourly", 30, 45, "$30-$45/hr")


def test_an_older_database_gains_the_pay_columns_and_the_proposals_table(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    Store(path).close()
    raw = sqlite3.connect(path)
    raw.execute("DROP TABLE proposals")
    for col in ("pay_type", "pay_min", "pay_max", "pay_quote"):
        raw.execute(f"ALTER TABLE scores DROP COLUMN {col}")
    raw.commit()
    raw.close()
    s = Store(path)
    assert {r[1] for r in s.conn.execute("PRAGMA table_info(scores)")} >= {"pay_type", "pay_min", "pay_max", "pay_quote"}
    assert s.conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def _upwork(s, i=1):
    return s.add_posting(_p(i, url=f"{UPWORK}{i}"), run_date=DAY, now=NOW)


def test_a_proposal_is_requested_once_and_only_for_an_upwork_posting(tmp_path):
    s = Store(tmp_path / "h.db")
    up, other = _upwork(s), s.add_posting(_p(2), run_date=DAY, now=NOW)
    assert s.request_proposal(up, now=NOW) is True
    assert s.request_proposal(up, now=NOW) is False          # already asked
    assert s.request_proposal(other, now=NOW) is False       # not an Upwork posting
    assert s.request_proposal(999, now=NOW) is False         # no such posting
    assert [r["id"] for r in s.proposal_queue()] == [up]
    row = s.row(up)
    assert (row["proposal_status"], row["proposal_attempts"], row["proposal_path"]) == ("requested", 0, None)


def test_saving_a_proposal_moves_it_out_of_the_queue_and_keeps_the_path(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = _upwork(s)
    s.request_proposal(pid, now=NOW)
    s.save_proposal(pid, state="done", path="C:/v/Proposal - Upwork.md", now=NOW)
    assert s.proposal_queue() == []
    row = s.row(pid)
    assert (row["proposal_status"], row["proposal_attempts"], row["proposal_path"]) == ("done", 1, "C:/v/Proposal - Upwork.md")
    assert s.request_proposal(pid, now=NOW) is False          # a done proposal isn't redrafted by a stale tick


def test_a_failed_proposal_is_final_until_owner_ticks_it_again(tmp_path):
    """Dexter 6: no new paid attempts on later passes; the worst case is the two calls of one pass."""
    s = Store(tmp_path / "h.db")
    pid = _upwork(s)
    s.request_proposal(pid, now=NOW)
    s.save_proposal(pid, state="failed", error="too long", now=NOW)
    assert s.proposal_queue() == []                              # not retried by itself
    row = s.row(pid)
    assert (row["proposal_status"], row["proposal_attempts"], row["proposal_error"]) == ("failed", 1, "too long")
    assert s.request_proposal(pid, now=NOW) is False             # the stale [x] of the pass that just failed is not a tick
    later = NOW + timedelta(minutes=10)
    assert s.request_proposal(pid, now=later) is True            # a tick read after the failure asks again
    assert [r["id"] for r in s.proposal_queue()] == [pid] and s.row(pid)["proposal_status"] == "requested"
    assert s.request_proposal(pid, now=later) is False           # but a queued one isn't doubled


def test_the_job_folder_is_set_once_on_the_posting(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = _upwork(s)
    assert s.row(pid)["draft_folder"] == ""
    s.set_draft_folder(pid, "C:/v/012 - A - B")
    s.set_draft_folder(pid, "C:/v/013 - A - B")                  # the first pick stays
    assert s.row(pid)["draft_folder"] == "C:/v/012 - A - B"


def test_an_unknown_proposal_state_is_refused(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = _upwork(s)
    with pytest.raises(ValueError):
        s.save_proposal(pid, state="maybe", now=NOW)


def test_the_rate_floor_points_are_saved_so_the_bar_can_judge_the_score_before_them(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = s.add_posting(_p(1, url=UPWORK), run_date=DAY, now=NOW)
    s.save_score(pid, _result(7), final_score=5, kept=True, gate_reason=None, flags=[], favorite=False, scorer="m",
                 now=NOW, floor_penalty=2)
    row = s.row(pid)
    assert (row["score"], row["floor_penalty"]) == (5, 2)
    other = s.add_posting(_p(2), run_date=DAY, now=NOW)
    _score(s, other)
    assert s.row(other)["floor_penalty"] == 0


def test_a_drafts_gaps_round_trip_and_default_to_none(tmp_path):
    s = Store(tmp_path / "h.db")
    pid = s.add_posting(_p(1), run_date=DAY, now=NOW)
    s.save_draft(pid, state="done", now=NOW, docx_path="d.docx")
    assert json.loads(s.row(pid)["draft_gaps"]) == []
    s.save_draft(pid, state="done", now=NOW, docx_path="d.docx", gaps=["No Unreal", "FMOD"])
    assert json.loads(s.row(pid)["draft_gaps"]) == ["No Unreal", "FMOD"]
