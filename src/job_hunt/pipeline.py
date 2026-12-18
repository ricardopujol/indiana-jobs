"""One daily run: ticks → expire → collect → dedup → filter → harden → store → score → gate → draft → render.

The run always renders what it fetched, whatever happened to the LLM work.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from src.job_hunt.config import HuntConfig, area_label, local_day
from src.job_hunt.normalize import parse_datetime
from src.job_hunt.dedup import CtIndex, LabelledIndex, ct_key, dedup, url_key
from src.job_hunt.digest import build_card, build_summary, select_top
from src.job_hunt.drafter import DraftOutcome
from src.job_hunt.filter import filter_postings
from src.job_hunt.gate import decide, is_favorite, posting_is_thin, posting_text, structured_lines
from src.job_hunt.hardening import clean_posting_lines, harden
from src.job_hunt.http import Fetch
from src.job_hunt.models import ScoreError, clean_application_code
from src.job_hunt.page_check import (
    MIN_SCORE as PAGE_CHECK_MIN_SCORE, PageItem, PageVerdict, check_postings, record_verdict,
)
from src.job_hunt.note import (
    NoteContext, NoteItem, apply_draft_ticks, apply_pdf_ticks, apply_proposal_ticks, apply_ticks, box_for, item_from_row,
    note_day, parse_draft_ticks, parse_pdf_ticks, parse_proposal_ticks, parse_ticks,
    previous_note_name, render_note, write_note,
)
from src.job_hunt.scoring import LabelExample, Profile, Scorer
from src.job_hunt.sources import collect_all
from src.job_hunt.spend import SpendGuard, is_api_error, stop_reason_for
from src.job_hunt.store import LABELLED, Store, iso, month_of, posting_from_row
from src.llm_client import LLMError

AUTOMATION_TRACK = "ai_automation"
Drafter = Callable[[object], DraftOutcome]  # takes a store row


@dataclass
class RunDeps:
    fetch: Fetch
    scorer: Optional[Scorer] = None
    profile: Optional[Profile] = None
    drafter: Optional[Drafter] = None
    jsearch_key: Optional[str] = None
    serper_key: Optional[str] = None
    notices: list[str] = field(default_factory=list)
    check_pages: bool = False   # fetch each new match's real page (the CLI turns it on for real runs only)
    judge: Any = None           # the location judge (location_judge.LocationJudge); None: the location isn't checked
    browser: Any = None         # the page check's browser fallback (browser.PlaywrightBrowser); None: fetch only


@dataclass
class RunReport:
    run_id: str
    day: str
    dry_run: bool
    fetched: int = 0
    duplicates: int = 0
    new_postings: int = 0
    filtered_out: dict[str, int] = field(default_factory=dict)
    undated: int = 0
    hardening_alarms: int = 0
    scored: int = 0
    score_failures: int = 0
    score_unscorable: int = 0  # postings whose scoring failed max_score_attempts times: no longer sent
    unscored: int = 0
    dropped_by_gate: int = 0
    page_dead: int = 0          # matches dropped because their page (or Apply link) is gone
    page_wrong_location: int = 0  # matches dropped because the location judge put them outside the home area
    page_unconfirmed: int = 0     # matches the judge couldn't place: kept, dashboard only (no Telegram card)
    page_pending: int = 0         # matches the judge got no answer for this run: off Telegram, judged next run
    page_browser: int = 0         # pages the browser fallback opened
    in_learning_month: bool = False
    show_threshold: int = 6
    matches: list[dict] = field(default_factory=list)
    drafts_done: int = 0
    drafts_failed: int = 0
    drafts_skipped: int = 0
    drafts_pending: int = 0
    drafts_waiting_cv_mode: int = 0
    month_spend_usd: Optional[float] = None
    monthly_limit_usd: float = 0.0
    soft_cap_usd: float = 0.0
    llm_stopped_reason: Optional[str] = None
    drafts_paused_reason: Optional[str] = None
    source_errors: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    ticks_applied: int = 0
    pdf_ticks_applied: int = 0
    draft_ticks_applied: int = 0
    proposal_ticks_applied: int = 0  # "draft proposal" boxes ticked on Upwork matches, queued for `hunt pdf`
    serper_searches_today: int = 0   # Serper credits spent today, over every run of the day
    serper_searches_month: int = 0
    serper_covered: int = 0          # Serper results dropped: a direct source already reads that board
    serper_listing_pages: int = 0    # Serper results dropped: Google listing or category pages
    info: list[str] = field(default_factory=list)  # plain lines for the note (not warnings)
    drafts_held_for_review: int = 0  # matches the guard flagged: no CV draft until "draft anyway" is ticked
    expired: int = 0
    note_path: Optional[str] = None
    note_text: Optional[str] = None  # dry runs only
    digest_text: str = ""      # the summary message that follows the cards
    digest_cards: list[dict] = field(default_factory=list)   # {"text", "reply_markup"}: one per top match

    def to_dict(self) -> dict:
        return asdict(self)


def show_threshold_for(cfg: HuntConfig, store: Store, day: date, *, record: bool) -> tuple[int, Optional[date]]:
    """(threshold, learning month's end or None). record=True stores the first run date if it's missing."""
    first = store.ensure_first_run_date(day.isoformat()) if record else store.first_run_date()
    until = date.fromisoformat(first or day.isoformat()) + timedelta(days=cfg.learning.days)
    if day < until:
        return cfg.learning.show_threshold, until
    return cfg.scoring.show_threshold, None


def waiting_tracks(cfg: HuntConfig) -> set[str]:
    return set() if cfg.drafting.automation_cv_mode_ready else {AUTOMATION_TRACK}


def read_ticks(store: Store, notes_dir: Path, *, since: date, now: datetime) -> tuple[int, int, int, int]:
    """(status ticks applied, PDF requests queued, 'draft anyway' approvals, proposal requests queued) from every
    note since `since`."""
    if not notes_dir.is_dir():
        return 0, 0, 0, 0
    applied = queued = approved = proposals = 0
    for path in sorted(notes_dir.glob("Job Hunt *.md")):
        d = note_day(path.stem)
        if d is None or d < since:
            continue
        text = path.read_text(encoding="utf-8")
        applied += apply_ticks(store, parse_ticks(text), now=now)
        queued += apply_pdf_ticks(store, parse_pdf_ticks(text), now=now)
        approved += apply_draft_ticks(store, parse_draft_ticks(text), now=now)
        proposals += apply_proposal_ticks(store, parse_proposal_ticks(text), now=now)
    return applied, queued, approved, proposals


def _scored_on(scored_at: Optional[str], cfg: HuntConfig, day: date) -> bool:
    """Was this score saved on `day` in the configured zone? (scored_at is stored in UTC.)"""
    when = parse_datetime(scored_at)
    return when is not None and local_day(cfg, when) == day


def render_notes(
    store: Store,
    cfg: HuntConfig,
    *,
    day: date,
    notes_dir: Path,
    vault_root: Path,
    month_spend: Optional[float],
    show_threshold: int,
    learning_until: Optional[date],
    notices: Sequence[str],
    dry_run: bool,
    info: Sequence[str] = (),
) -> tuple[list[NoteItem], Optional[str], Optional[str]]:
    """Re-render every note of the last rerender_days from the DB. Returns
    (today's shown matches scored today, today's note path, today's note text)."""
    today = day.isoformat()
    since = (day - timedelta(days=cfg.rerender_days)).isoformat()
    waiting = waiting_tracks(cfg)
    tracks = tuple((key, t.label) for key, t in cfg.tracks.items())
    matches: list[NoteItem] = []
    note_path = note_text = None
    for d in sorted(set(store.days_with_postings(since=since)) | {today}):
        rows = store.rows_for_day(d)
        items = [item_from_row(r, vault_root=vault_root, draft_threshold=cfg.scoring.draft_threshold,
                               waiting_tracks=waiting, max_draft_attempts=cfg.drafting.max_draft_attempts,
                               max_score_attempts=cfg.scoring.max_score_attempts,
                               proposal_threshold=show_threshold)
                 for r in rows]
        matches += [it for it, r in zip(items, rows)
                    if not it.gate_reason and it.score is not None
                    and (it.score + it.floor_penalty >= show_threshold or it.favorite)
                    and not it.dup_of and it.status not in LABELLED   # a job he dealt with never comes back
                    and _scored_on(r["scored_at"], cfg, day)]
        d_date = date.fromisoformat(d)
        ctx = NoteContext(day=d_date, previous_note=previous_note_name(notes_dir, d_date), profile_note=cfg.profile_note,
                          tags=cfg.note_tags, month_spend=month_spend, monthly_limit=cfg.budget.monthly_limit_usd,
                          show_threshold=show_threshold, tracks=tracks, learning_until=learning_until,
                          notices=notices if d == today else (), info=info if d == today else ())
        text = render_note(ctx, items)
        if d == today:
            note_text = text
        if not dry_run:
            path = write_note(notes_dir, d_date, text)
            store.save_rendered_boxes({it.posting_id: box_for(it.status) for it in items if not it.gate_reason})
            if d == today:
                note_path = str(path)
    return matches, note_path, note_text


def run_pipeline(cfg: HuntConfig, store: Store, deps: RunDeps, guard: SpendGuard, *, run_id: str, now: datetime,
                 notes_dir: Path, vault_root: Path, dry_run: bool = False) -> RunReport:
    day = local_day(cfg, now)
    report = RunReport(run_id=run_id, day=day.isoformat(), dry_run=dry_run,
                       monthly_limit_usd=cfg.budget.monthly_limit_usd, soft_cap_usd=cfg.budget.soft_cap_usd)
    if not dry_run:
        (report.ticks_applied, report.pdf_ticks_applied, report.draft_ticks_applied,
         report.proposal_ticks_applied) = read_ticks(store, notes_dir, since=day - timedelta(days=cfg.rerender_days),
                                                     now=now)
    report.expired = store.expire_stale(posted_before=now - timedelta(days=cfg.expire_after_days), now=now)
    report.show_threshold, learning_until = show_threshold_for(cfg, store, day, record=not dry_run)
    report.in_learning_month = learning_until is not None

    month = month_of(now)
    used = store.counter(month, "jsearch_requests")
    serper_day_month, serper_day = day.strftime("%Y-%m"), f"serper_requests_{day.isoformat()}"
    serper_cap = cfg.serper.daily_query_cap if cfg.serper.daily_query_cap is not None else len(cfg.serper.sites)
    def _count_serper() -> None:  # saved search by search: a killed run can't let a re-run spend the cap again
        store.bump_counter(serper_day_month, serper_day, 1)
        store.bump_counter(month, "serper_requests", 1)

    collected = collect_all(cfg, deps.fetch, jsearch_key=deps.jsearch_key,
                            jsearch_requests_left=max(0, cfg.jsearch.monthly_request_cap - used), day=day,
                            vault=vault_root, now=now, serper_key=deps.serper_key,
                            serper_requests_left=max(0, serper_cap - store.counter(serper_day_month, serper_day)),
                            serper_on_request=_count_serper)
    if collected.jsearch_requests:
        store.bump_counter(month, "jsearch_requests", collected.jsearch_requests)
    report.serper_searches_today = store.counter(serper_day_month, serper_day)
    report.serper_searches_month = store.counter(month, "serper_requests")
    report.serper_covered, report.serper_listing_pages = collected.serper_covered, collected.serper_listing_pages
    if report.serper_searches_today:
        report.info.append(_serper_line(report))
    report.fetched, report.source_errors = len(collected.postings), collected.errors
    # Title, company and location come from third parties too: clean them before they become dedup keys.
    collected.postings = [clean_posting_lines(p)[0] for p in collected.postings]

    urls, cts = store.known_keys(seen_since=now - timedelta(days=cfg.dedup_expiry_days))
    fresh = dedup(collected.postings, urls, cts, day=day.isoformat())
    report.duplicates = len(collected.postings) - len(fresh)
    kept_ids = {id(p) for p in fresh}
    repeats = [p for p in collected.postings if id(p) not in kept_ids]
    # Renew the STORED rows each repeat matched (a repeat's own key may differ: wildcard or fuller location).
    stored_ct = CtIndex(cts)
    store.touch_seen([url_key(p.url) for p in repeats],
                     sorted({k for p in repeats for k in stored_ct.matches(ct_key(p, day=day.isoformat()))}), now=now)
    kept = filter_postings(fresh, cfg, now=now)
    report.filtered_out, report.undated = kept.dropped, kept.undated
    labelled = LabelledIndex(store.labelled_keys(ct_since=now - timedelta(days=cfg.labelled_hide_days)))   # a new copy of a job he labelled is stored, but never a match
    for posting in kept.kept:
        cleaned, guarded = harden(posting)
        report.hardening_alarms += guarded.alarm
        store.add_posting(cleaned, run_date=day.isoformat(), now=now, guard_verdict=guarded.verdict,
                          guard_alarm=guarded.alarm, thin=posting_is_thin(cleaned, cfg.scoring.thin_text_chars),
                          dup_of=labelled.find(cleaned, day=day.isoformat()))
    report.new_postings = len(kept.kept)
    _fill_application_codes(store, cfg, repeats, now, day.isoformat())

    _score(store, cfg, deps, guard, now, report)
    report.score_unscorable = store.unscorable_count(max_failures=cfg.scoring.max_score_attempts)
    if deps.check_pages and not dry_run and deps.scorer is not None:
        _page_check(store, cfg, deps, guard, now, report)   # before drafting and the note: a dropped job never reaches them
    _draft(store, cfg, deps, guard, now, report)

    report.month_spend_usd = guard.month_spend
    report.llm_stopped_reason = guard.stopped_reason
    report.drafts_paused_reason = guard.drafts_paused_reason() if report.drafts_pending else None
    report.notices = _notices(report, deps.notices + collected.notes, dry_run)

    matches, report.note_path, note_text = render_notes(
        store, cfg, day=day, notes_dir=notes_dir, vault_root=vault_root, month_spend=guard.month_spend,
        show_threshold=report.show_threshold, learning_until=learning_until, notices=report.notices, dry_run=dry_run,
        info=report.info)
    report.matches = [asdict(m) for m in matches]
    report.note_text = note_text if dry_run else None
    labels = {k: t.label for k, t in cfg.tracks.items()}
    top = select_top(matches, min_score=cfg.telegram.button_min_score, limit=cfg.telegram.max_match_messages)
    report.digest_cards = [{"text": c.text, "reply_markup": c.keyboard}
                           for c in (build_card(m, track_labels=labels) for m in top)]
    report.digest_text = build_summary(day, len(matches), shown=len(top), month_spend=guard.month_spend,
                                       monthly_limit=cfg.budget.monthly_limit_usd, new_postings=report.new_postings,
                                       scored=report.scored, notices=report.notices)
    store.save_run(run_id, started_at=now, report=report.to_dict())
    return report


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _serper_line(report: RunReport) -> str:
    n = report.serper_searches_today
    line = f"Serper: {'1 search' if n == 1 else f'{n} searches'} today ({report.serper_searches_month} this month)"
    if report.serper_covered:
        line += f"; {_plural(report.serper_covered, 'result')} already covered by direct feeds"
    if report.serper_listing_pages:
        line += f"; {_plural(report.serper_listing_pages, 'listing page')} dropped"
    return line


def _fill_application_codes(store: Store, cfg: HuntConfig, repeats: Sequence, now: datetime, day: str = "") -> None:
    """A repeat from another source may carry the code word the stored posting lacks (a RemoteOK sighting of an
    opening a board stored first, or a batch duplicate dropped in favour of the board's copy). Fill it in."""
    coded = [p for p in repeats if clean_application_code(p.application_code)]
    if not coded:
        return
    _, cts = store.known_keys(seen_since=now - timedelta(days=cfg.dedup_expiry_days))
    index = CtIndex(cts)
    for p in coded:
        store.fill_application_code(p.application_code, url_key=url_key(p.url), ct_keys=index.matches(ct_key(p, day=day)))


def _profile_for_run(store: Store, cfg: HuntConfig, deps: RunDeps, report: RunReport) -> Optional[Profile]:
    """The brief, plus his labelled picks once the learning month is over."""
    profile = deps.profile
    if profile is None or report.in_learning_month or cfg.few_shot.max_examples <= 0:
        return profile
    per_label = max(1, cfg.few_shot.max_examples // 2)
    rows = store.recent_labels(per_label=per_label)[: cfg.few_shot.max_examples]
    examples = tuple(LabelExample(label=r["label"], score=r["score"], track=r["track"], archetype=r["archetype"],
                                  title=r["title"], company=r["company"]) for r in rows)
    return replace(profile, examples=examples)


def _score(store: Store, cfg: HuntConfig, deps: RunDeps, guard: SpendGuard, now: datetime, report: RunReport) -> None:
    pending = store.pending_scores(posted_after=now - timedelta(days=cfg.recency_days),
                                   max_failures=cfg.scoring.max_score_attempts)
    profile = _profile_for_run(store, cfg, deps, report)
    if deps.scorer is None or profile is None:
        report.unscored = len(pending)
        return
    for i, row in enumerate(pending):
        if not guard.can_call():
            report.unscored = len(pending) - i
            return
        posting = posting_from_row(row)
        try:
            result = deps.scorer.score(posting, profile)
        except (LLMError, ScoreError):
            report.score_failures += 1
            store.record_score_failure(row["id"])
            continue
        except Exception as e:
            reason = stop_reason_for(e)
            if reason:
                guard.stop(reason)
                report.unscored = len(pending) - i
                return
            if is_api_error(e):
                report.score_failures += 1
                store.record_score_failure(row["id"])
                continue
            raise
        decision = decide(result, posting_text(posting), posted_at_known=posting.posted_at is not None,
                          none_cap=cfg.scoring.none_cap,
                          thin_text=posting_is_thin(posting, cfg.scoring.thin_text_chars),
                          upwork=posting.is_upwork, rate_floor=cfg.upwork.rate_floor_usd.get(posting.track),
                          floor_penalty=cfg.upwork.below_floor_penalty)
        store.save_score(row["id"], result, final_score=decision.score, kept=decision.kept,
                         gate_reason=decision.reason, flags=decision.flags,
                         favorite=is_favorite(result, cfg.scoring.always_show), scorer=deps.scorer.name, now=now,
                         floor_penalty=decision.floor_penalty)
        report.scored += 1
        report.dropped_by_gate += not decision.kept


def _page_check(store: Store, cfg: HuntConfig, deps: RunDeps, guard: SpendGuard, now: datetime,
                report: RunReport) -> None:
    """Fetch this run's new matches' pages (and the ones whose location check is still pending): drop the dead
    ones and the ones the location judge puts outside the home area, and mark the ones it can't place. Each verdict is
    written as soon as it's known. A match whose location needed the judge but got no answer (no judge this run,
    a spend stop, an error) is 'pending': kept off Telegram and asked again on the next run."""
    rows = store.rows_to_page_check(min_score=PAGE_CHECK_MIN_SCORE, scored_at=iso(now))
    # Judged when the scorer didn't clearly pass it, when the board states a location (an ATS job's own field
    # decides even when its text seemed fine to the scorer), or when it is still pending.
    items = [PageItem(r["id"], r["url"], r["score_location"] != "pass" or r["location_check"] == "pending"
                      or bool(structured_lines(r["location"], r["work_type"])),
                      r["title"], r["company"], r["location"], r["work_type"], r["description"]) for r in rows]
    needs_judge = {it.posting_id for it in items if it.check_location}
    judge = deps.judge if guard.can_call() else None
    max_tries = cfg.page_check.judge_max_tries
    area = area_label(cfg)

    def write(pid: int, v: PageVerdict) -> None:
        if judge is None and pid in needs_judge and v.status == "ok" and not v.judged:
            v = PageVerdict("pending", guard.stopped_reason or "no location judge this run")
        outcome = record_verdict(store, pid, v, max_tries=max_tries, area_label=area)
        report.page_dead += outcome == "dead"
        report.page_wrong_location += outcome == "location"
        report.page_unconfirmed += outcome == "unclear"
        report.page_pending += outcome == "pending"
        report.dropped_by_gate += outcome in ("dead", "location")

    run = check_postings(deps.fetch, items, judge=judge, browser=deps.browser,
                         browser_cap=cfg.page_check.browser_max_pages, on_verdict=write)
    if run.stop_reason:
        guard.stop(run.stop_reason)
    report.page_browser = run.browser_pages
    deps.notices.extend(run.notices)
    if report.page_pending:
        deps.notices.append(f"Page check: {report.page_pending} match(es) whose location couldn't be judged this run"
                            " are kept off Telegram and judged again on the next run.")
    if report.page_dead or report.page_wrong_location or report.page_unconfirmed:
        report.info.append(f"Page check: {report.page_dead} dead and {report.page_wrong_location} outside {area}"
                           f" dropped; {report.page_unconfirmed} with an unconfirmed location (dashboard only)"
                           + (f"; the browser opened {run.browser_pages} page(s)" if run.browser_pages else ""))


def _draft(store: Store, cfg: HuntConfig, deps: RunDeps, guard: SpendGuard, now: datetime, report: RunReport) -> None:
    every = store.pending_drafts(threshold=cfg.scoring.draft_threshold, max_attempts=cfg.drafting.max_draft_attempts)
    waiting = waiting_tracks(cfg)
    pending = [r for r in every if r["track"] not in waiting]
    held = store.held_for_review(threshold=cfg.scoring.draft_threshold)
    # A flagged match on a track whose CV mode isn't built yet is "waiting for the CV mode" first of all.
    report.drafts_waiting_cv_mode = (len(every) - len(pending)) + len([r for r in held if r["track"] in waiting])
    report.drafts_held_for_review = len([r for r in held if r["track"] not in waiting])
    if deps.drafter is None:
        report.drafts_pending = len(pending)
        return
    for i, row in enumerate(pending):
        if not guard.can_draft():
            report.drafts_pending = len(pending) - i
            return
        try:
            outcome = deps.drafter(row)
        except Exception as e:
            reason = stop_reason_for(e)
            if reason is not None:
                guard.stop(reason)
                report.drafts_pending = len(pending) - i
                return
            # The drafter itself broke: record it against this posting and carry on with the rest.
            outcome = DraftOutcome("failed", error=f"{type(e).__name__}: {str(e)[:200]}")
        # A done draft keeps its page-fit warning (if any) in the error column, which the note shows.
        store.save_draft(row["id"], state=outcome.state, now=now, docx_path=outcome.docx_path,
                         warnings_path=outcome.warnings_path,
                         error=outcome.note if outcome.state == "done" else outcome.error, gaps=outcome.gaps)
        if outcome.state == "done":
            if outcome.docx_path and not (row["draft_folder"] or ""):
                store.set_draft_folder(row["id"], str(Path(outcome.docx_path).parent))   # a later proposal joins it
            report.drafts_done += 1
        elif outcome.state == "skipped":
            report.drafts_skipped += 1
        else:
            report.drafts_failed += 1


def _notices(report: RunReport, extra: list[str], dry_run: bool) -> list[str]:
    out: list[str] = []
    if dry_run:
        out.append("Dry run: nothing was scored, drafted, saved or sent.")
    if report.llm_stopped_reason:
        out.append(report.llm_stopped_reason)
    elif report.drafts_paused_reason:
        out.append(report.drafts_paused_reason)
    if report.hardening_alarms:
        out.append(f"{report.hardening_alarms} posting(s) carried hidden or instruction-like text and were flagged"
                   " (⚠ on the line). Hidden HTML is dropped from the text; instruction-like lines stay in it.")
    if report.drafts_held_for_review:
        out.append(f"{report.drafts_held_for_review} match(es) with flagged text are held back from CV drafting:"
                   " tick 'draft anyway' under the posting in the note to draft it.")
    if report.source_errors:
        shown = "; ".join(report.source_errors[:5])
        more = " …" if len(report.source_errors) > 5 else ""
        out.append(f"{len(report.source_errors)} source(s) failed: {shown}{more}")
    out.extend(extra)
    return out
