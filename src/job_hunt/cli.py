"""`cv-pipeline hunt run | status | calibrate | pdf`: the job-hunt engine's command line.

Other tools read `hunt run --json` plus the SQLite file.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import sys
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import typer
import yaml
from dotenv import load_dotenv
from rich.console import Console
from rich.markup import escape

from src.job_hunt.calibration import calibrate, render_report
from src.job_hunt.config import HuntConfig, area_label, load_config, local_day, resolve, vault_root
from src.job_hunt.cover_letter import (
    CoverLetterContext, CoverLetterOutcome, draft_cover_letter, load_contact_header, load_examples,
)
from src.job_hunt.digest import Card, DigestSendError, send_digest
from src.job_hunt.drafter import DraftOutcome, DraftPaths, draft_posting
from src.job_hunt.http import FixtureFetch, Response, urllib_fetch  # Response: tests stub urllib_fetch with it
from src.job_hunt.location_judge import LocationJudge
from src.job_hunt.normalize import parse_datetime
from src.job_hunt.sources.base import SourceError
from src.job_hunt.sources.micro1 import write_micro1_file
from src.job_hunt.pdfs import ProposerFactory, rerender_notes, run_pdf
from src.job_hunt.pipeline import RunDeps, RunReport, read_ticks, run_pipeline
from src.job_hunt.recheck import run_recheck
from src.job_hunt.proposals import (
    AllowedLink, ProposalContext, build_allowed_links, draft_proposal, load_cv_facts, load_voice,
)
from src.job_hunt.scoring import UnknownScoringMethod, build_scorer, load_profile
from src.job_hunt.spend import MeteredClient, SpendGuard
from src.job_hunt.store import LedgerUnreadable, Store, month_of
from src.job_hunt.telegram_bot import ActionContext, BotApi, BotFatalError, ToolUnavailable, poll, run_queue
from src.llm_client import LLMClient, LLMError
from src.page_fit import count_pdf_pages
from src.pdf_export import docx_to_pdf, find_soffice
from src.sources import require_private

hunt_app = typer.Typer(
    help="Daily job hunt: fetch postings, score them, draft CVs, render the note and the digest.",
    no_args_is_help=True,
)
console = Console()
err_console = Console(stderr=True)
DEFAULT_CONFIG = Path("config") / "job_hunt" / "hunt.yaml"
CONFIG_HELP = "hunt.yaml to use (default config/job_hunt/hunt.yaml)."


def _root() -> Path:
    return Path(__file__).resolve().parents[2]


def _load(config: Optional[Path], root: Path) -> HuntConfig:
    path = config or root / DEFAULT_CONFIG
    try:
        return load_config(path, root=root)
    except (OSError, ValueError, yaml.YAMLError) as e:
        err_console.print(f"[red]Job-hunt config failed to load ({path}):[/red] {e}")
        raise typer.Exit(code=2)


def _now(value: Optional[str]) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    dt = parse_datetime(value)
    if dt is None:
        raise typer.BadParameter("--now must be an ISO 8601 time, e.g. 2026-11-07T12:00:00+00:00")
    return dt


def _draft_model() -> str:
    """The model the CV drafts use: resume-adapter's own config.yaml llm.model."""
    from src import cli as main_cli  # lazy: src.cli imports this module

    return str((main_cli._load_config().get("llm") or {}).get("model") or "")


def _llm_deps(cfg: HuntConfig, guard: SpendGuard, root: Path):
    """Scorer, profile, drafter and notices for a real run. Anything that can't
    start stops LLM work through the guard; the run still renders."""
    notices: list[str] = []
    try:
        profile = load_profile(cfg, root=root)
    except OSError as e:
        guard.stop(f"Scorer brief unreadable ({e}): no scoring or drafts this run.")
        return None, None, None, notices
    try:
        scorer = build_scorer(cfg, root=root, on_usage=guard.record)
    except UnknownScoringMethod as e:
        scorer = None
        notices.append(str(e))
    except (LLMError, OSError) as e:
        guard.stop(f"LLM client setup failed ({e}): no scoring or drafts this run.")
        return None, None, None, notices

    drafter, draft_notices, fatal = _build_drafter(cfg, guard, root)
    notices += draft_notices
    if fatal:
        return None, None, None, notices
    return scorer, profile, drafter, notices


def _location_judge(cfg: HuntConfig, guard: SpendGuard, root: Path) -> tuple[Optional[LocationJudge], Optional[str]]:
    """(the page check's location judge, or None with the notice saying why)."""
    if not guard.can_call():
        return None, None   # the guard's own stop reason is already a notice
    try:
        prompt = resolve(root, cfg.page_check.prompt_file).read_text(encoding="utf-8")
        client = MeteredClient(LLMClient(model=cfg.page_check.judge_model, on_usage=guard.record), guard)
    except (OSError, LLMError) as e:
        return None, f"Location judge off ({e}): page locations aren't checked this run."
    return LocationJudge(client, system_prompt=prompt, max_tokens=cfg.page_check.judge_max_tokens,
                         max_chars=cfg.page_check.judge_max_chars, home_area=cfg.page_check.home_area), None


def _page_browser(cfg: HuntConfig):
    """The page check's browser fallback (started on the first page that needs it), or None when it's off."""
    if not cfg.page_check.browser:
        return None
    from src.job_hunt.browser import PlaywrightBrowser

    return PlaywrightBrowser(timeout_seconds=cfg.page_check.browser_timeout_seconds)


def _build_drafter(cfg: HuntConfig, guard: SpendGuard, root: Path):
    """(the CV drafter or None, notices, fatal). `fatal` means the LLM client couldn't start, which stops every
    LLM call through the guard (the scorer too)."""
    from src import cli as main_cli  # lazy: src.cli imports this module

    notices: list[str] = []
    vault = vault_root(cfg, root)
    master_path = resolve(vault, cfg.vault.master_cv)
    if not master_path.exists():
        notices.append(f"Master CV not found at {master_path}: drafts are off this run.")
        return None, notices, False
    draft_model = _draft_model()
    if not guard.has_price(draft_model):
        notices.append(f"No price for the draft model '{draft_model}' in hunt.yaml: drafts are off until it's added.")
        return None, notices, False
    try:
        drafting_client = MeteredClient(LLMClient(model=draft_model, on_usage=guard.record), guard)
    except LLMError as e:
        guard.stop(f"LLM client setup failed ({e}): no scoring or drafts this run.")
        return None, notices, True
    paths = DraftPaths(master_cv=master_path, supplemental=resolve(vault, cfg.vault.supplemental_experience),
                       outputs_dir=resolve(vault, cfg.vault.drafts_dir))

    def drafter(row):
        return draft_posting(row, adapt_fn=main_cli.run_adapt, client=drafting_client, paths=paths,
                             track_options=cfg.drafting.track_adapt_options)

    return drafter, notices, False


def _site_pages(cfg: HuntConfig) -> list[AllowedLink]:
    """hunt.yaml `allowed_links`: the owner's own pages a proposal or a letter may link to."""
    return [AllowedLink(link.label, link.url) for link in cfg.allowed_links]


def _proposal_factory(cfg: HuntConfig, guard: SpendGuard, root: Path, store: Store) -> ProposerFactory:
    """Builds the Upwork proposal drafter on demand (only when a proposal is queued), or says why it can't."""
    from src import cli as main_cli  # lazy: src.cli imports this module

    def build():
        notices: list[str] = []
        model = cfg.upwork.proposal_model
        if not guard.has_price(model):
            notices.append(f"No price for the proposal model '{model}' in hunt.yaml: proposals wait until it's added.")
            return None, notices
        vault = vault_root(cfg, root)
        master_path = resolve(vault, cfg.vault.master_cv)
        supplemental = resolve(vault, cfg.vault.supplemental_experience)
        try:
            cv_facts = load_cv_facts(master_path, supplemental)
            brief = require_private(resolve(root, cfg.scoring.brief_file)).read_text(encoding="utf-8")
            system_prompt = resolve(root, cfg.upwork.prompt_file).read_text(encoding="utf-8")
        except (OSError, ValueError) as e:
            notices.append(f"Proposal inputs unreadable ({e}): proposals wait until they are.")
            return None, notices
        voice, voice_notice = load_voice(vault, cfg.upwork.style_profile)
        if voice_notice:
            notices.append(voice_notice)
        try:
            client = MeteredClient(LLMClient(model=model, on_usage=guard.record), guard)
        except LLMError as e:
            guard.stop(f"LLM client setup failed ({e}): no proposals this pass.")
            notices.append(guard.stopped_reason)
            return None, notices
        banned = ((main_cli._load_config().get("content_policy") or {}).get("banned_phrases")) or []
        ctx = ProposalContext(
            client=client, system_prompt=system_prompt, brief=brief, cv_facts=cv_facts,
            links=build_allowed_links(master_path, supplemental, _site_pages(cfg)), voice=voice,
            banned_phrases=list(banned),
            drafts_dir=resolve(vault, cfg.vault.drafts_dir), profile_note=cfg.profile_note, tags=tuple(cfg.note_tags),
            model=model, max_tokens=cfg.upwork.proposal_max_tokens)
        return (lambda row: draft_proposal(row, ctx, on_folder=store.set_draft_folder)), notices

    return build


def _cover_letter_factory(cfg: HuntConfig, guard: SpendGuard, root: Path, store: Store):
    """The cover-letter writer for the bot, built on its first use: (row) -> CoverLetterOutcome. When it can't be
    built (no price, an unreadable input) every call answers with the reason instead of spending anything."""
    from src import cli as main_cli  # lazy: src.cli imports this module

    state: dict = {}

    def build() -> tuple[Optional[CoverLetterContext], str]:
        model = cfg.cover_letter.model
        if not guard.has_price(model):
            return None, (f"the cover-letter model '{model}' has no price in hunt.yaml. "
                          "Add its row under pricing: to turn cover letters on.")
        vault = vault_root(cfg, root)
        master_path = resolve(vault, cfg.vault.master_cv)
        supplemental = resolve(vault, cfg.vault.supplemental_experience)
        try:
            cv_facts = load_cv_facts(master_path, supplemental)
            system_prompt = resolve(root, cfg.cover_letter.prompt_file).read_text(encoding="utf-8")
        except (OSError, ValueError) as e:
            return None, f"its inputs are unreadable ({e})"
        voice, _ = load_voice(vault, cfg.cover_letter.style_profile)
        try:
            client = MeteredClient(LLMClient(model=model, on_usage=guard.record), guard)
        except LLMError as e:
            guard.stop(f"LLM client setup failed ({e}): no cover letters this pass.")
            return None, "the LLM client couldn't start"
        banned = ((main_cli._load_config().get("content_policy") or {}).get("banned_phrases")) or []
        return CoverLetterContext(
            client=client, system_prompt=system_prompt, cv_facts=cv_facts,
            links=build_allowed_links(master_path, supplemental, _site_pages(cfg)), voice=voice,
            examples=load_examples(vault, cfg.cover_letter.references_file), banned_phrases=list(banned),
            drafts_dir=resolve(vault, cfg.vault.drafts_dir), profile_note=cfg.profile_note, tags=tuple(cfg.note_tags),
            model=model, header=load_contact_header(master_path), max_tokens=cfg.cover_letter.max_tokens), ""

    def write(row) -> CoverLetterOutcome:
        if "ctx" not in state:
            state["ctx"], state["why"] = build()
        if state["ctx"] is None:
            raise ToolUnavailable(state["why"])
        return draft_cover_letter(row, state["ctx"], on_folder=store.set_draft_folder)

    return write


def _dashboard_letter_checker(cfg: HuntConfig, root: Path):
    """The dashboard's cover-letter check, built on its first use from the master CV, the allowed links, the voice
    reference's music tags and the banned phrases (the generator's own inputs). No LLM, no spend."""
    from src import cli as main_cli  # lazy: src.cli imports this module
    from src.job_hunt.cover_letter import parse_music_tags
    from src.job_hunt.vault_edit import make_letter_checker

    state: dict = {}

    def check(text: str, row) -> dict:
        if "fn" not in state:
            vault = vault_root(cfg, root)
            master = resolve(vault, cfg.vault.master_cv)
            supplemental = resolve(vault, cfg.vault.supplemental_experience)
            try:
                facts = load_cv_facts(master, supplemental)
            except (OSError, ValueError):
                facts = None
            voice, _ = load_voice(vault, cfg.cover_letter.style_profile)
            banned = ((main_cli._load_config().get("content_policy") or {}).get("banned_phrases")) or []
            state["fn"] = make_letter_checker(
                allowed_urls=[link.url for link in build_allowed_links(master, supplemental, _site_pages(cfg))],
                banned_phrases=list(banned), cv_facts=facts, tags=parse_music_tags(voice))
        return state["fn"](text, row)

    return check


def _lazy_drafter(cfg: HuntConfig, guard: SpendGuard, root: Path):
    """The CV drafter for the bot, built on its first use: (row) -> DraftOutcome. When it can't be built, every call
    raises ToolUnavailable with the reason (no price, no master CV, no key) instead of spending anything."""
    state: dict = {}

    def draft(row) -> DraftOutcome:
        if "fn" not in state:
            state["fn"], notices, _ = _build_drafter(cfg, guard, root)
            state["why"] = " ".join(notices) or "the drafter couldn't start (see the server log)"
            for notice in notices:
                err_console.print(f"! {notice}", markup=False, highlight=False)
        if state["fn"] is None:
            raise ToolUnavailable(state["why"])
        return state["fn"](row)

    return draft


def _send_digest(report: RunReport, fetch) -> int:
    token, chat_id = os.environ.get("JOB_HUNT_TELEGRAM_BOT_TOKEN"), os.environ.get("JOB_HUNT_TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        err_console.print("[yellow]Telegram digest not sent: set JOB_HUNT_TELEGRAM_BOT_TOKEN and JOB_HUNT_TELEGRAM_CHAT_ID.[/yellow]")
        return 1
    try:
        cards = [Card(text=c["text"], keyboard=c["reply_markup"]) for c in report.digest_cards]
        send_digest(cards, report.digest_text, token=token, chat_id=chat_id, fetch=fetch)
    except DigestSendError as e:
        err_console.print(f"[red]Telegram digest not sent:[/red] {e}")
        return 1
    err_console.print("[green]Telegram digest sent.[/green]")
    return 0


def _print_summary(report: RunReport) -> None:
    say = lambda text, **kw: console.print(text, markup=False, highlight=False, **kw)  # noqa: E731
    say(f"Job hunt {report.day}{' (dry run)' if report.dry_run else ''}"
        f"{' · learning month' if report.in_learning_month else ''} · showing {report.show_threshold}+")
    filtered = ", ".join(f"{k} {v}" for k, v in report.filtered_out.items()) or "none"
    say(f"Fetched {report.fetched} · duplicates {report.duplicates} · new {report.new_postings}"
        f" · filtered out: {filtered} · undated {report.undated} · hardening alarms {report.hardening_alarms}")
    say(f"Scored {report.scored} · failed {report.score_failures} · not scored {report.unscored}"
        f" · dropped by gates {report.dropped_by_gate} · matches {len(report.matches)}")
    say(f"Drafts: done {report.drafts_done} · failed {report.drafts_failed} · skipped {report.drafts_skipped}"
        f" · waiting {report.drafts_pending} · waiting for the automation CV mode {report.drafts_waiting_cv_mode}")
    spend = f"${report.month_spend_usd:.2f}" if report.month_spend_usd is not None else "unknown"
    say(f"Month spend: {spend} of ${report.monthly_limit_usd:.2f}")
    for notice in report.notices:
        say(f"! {notice}", style="yellow")
    if report.note_path:
        say(f"Note: {report.note_path}")
    if report.note_text:
        say(report.note_text)


@hunt_app.command("run")
def run_cmd(
    json_out: bool = typer.Option(False, "--json", help="Print the run report as JSON (for other tools)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="No LLM calls, no drafts, nothing saved or sent."),
    config: Optional[Path] = typer.Option(None, "--config", help=CONFIG_HELP),
    fixtures: Optional[Path] = typer.Option(None, "--fixtures", help="Serve every HTTP call from recorded fixtures (a folder with manifest.json)."),
    now: Optional[str] = typer.Option(None, "--now", help="Run as if it were this ISO 8601 time."),
    telegram: bool = typer.Option(False, "--telegram", help="Send the digest with Telegram (JOB_HUNT_TELEGRAM_BOT_TOKEN, JOB_HUNT_TELEGRAM_CHAT_ID)."),
) -> None:
    """Run today's hunt: sources, dedup, filter, score, gates, drafts, note and digest."""

    if fixtures and not dry_run:
        err_console.print("[red]--fixtures needs --dry-run:[/red] recorded data must not reach the real database,"
                          " the vault or the learning-month clock.")
        raise typer.Exit(code=2)
    root = _root()
    load_dotenv(root / ".env")
    cfg = _load(config, root)
    at = _now(now)
    run_id = at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fetch = (FixtureFetch.from_dir(fixtures) if fixtures
             else functools.partial(urllib_fetch, max_bytes=cfg.max_response_bytes))
    store = Store(":memory:" if dry_run else resolve(root, cfg.paths.db))
    # Every model the run could call must have a price, or the run makes no LLM calls (fail closed).
    models = [] if dry_run else [cfg.scoring.model, _draft_model(), cfg.page_check.judge_model]
    guard = SpendGuard(store, cfg.budget, cfg.pricing, run_id=run_id, now=at, required_models=models)

    scorer = profile = drafter = None
    notices: list[str] = []
    if not dry_run:
        scorer, profile, drafter, notices = _llm_deps(cfg, guard, root)
    if fixtures:
        jsearch_key = os.environ.get("JSEARCH_API_KEY") or "fixture"  # fixtures never reach RapidAPI
        serper_key = os.environ.get("SERPER_API_KEY") or "fixture"  # nor Serper
    elif dry_run:
        cfg = cfg.model_copy(update={"jsearch": cfg.jsearch.model_copy(update={"enabled": False}),
                                     "serper": cfg.serper.model_copy(update={"enabled": False})})
        jsearch_key = serper_key = None
        notices.append("Dry run: JSearch skipped to save the free quota.")
        notices.append("Dry run: Serper skipped to save credits.")
    else:
        jsearch_key = os.environ.get("JSEARCH_API_KEY")
        serper_key = os.environ.get("SERPER_API_KEY")

    check_pages = not fixtures and not dry_run
    judge = browser = None
    if check_pages and scorer is not None:
        judge, judge_notice = _location_judge(cfg, guard, root)
        notices += [judge_notice] if judge_notice else []
        browser = _page_browser(cfg)
    deps = RunDeps(fetch=fetch, scorer=scorer, profile=profile, drafter=drafter, jsearch_key=jsearch_key,
                   serper_key=serper_key, notices=notices, check_pages=check_pages, judge=judge, browser=browser)
    vault = vault_root(cfg, root)
    try:
        with contextlib.redirect_stdout(sys.stderr):  # adapt's Rich output must not pollute --json
            report = run_pipeline(cfg, store, deps, guard, run_id=run_id, now=at,
                                  notes_dir=resolve(vault, cfg.vault.notes_dir), vault_root=vault, dry_run=dry_run)
    finally:
        if browser is not None:
            browser.close()
        store.close()

    exit_code = _send_digest(report, fetch) if telegram and not dry_run else 0
    if json_out:
        typer.echo(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_summary(report)
    if exit_code:
        raise typer.Exit(code=exit_code)


@hunt_app.command("fetch-micro1")
def fetch_micro1_cmd(
    config: Optional[Path] = typer.Option(None, "--config", help=CONFIG_HELP),
) -> None:
    """Fetch micro1's listing from this PC and write it to the vault file the VPS reads.

    micro1 answers 403 to the VPS's datacenter IP. Exits 1 on any error and leaves the old file in place.
    """

    root = _root()
    load_dotenv(root / ".env")
    cfg = _load(config, root)
    fetch = functools.partial(urllib_fetch, max_bytes=cfg.max_response_bytes)
    vault = vault_root(cfg, root)
    if not vault.is_dir():  # only Job Hunt/_sources/ may be created, never a whole vault
        err_console.print(f"[red]micro1 fetch failed:[/red] vault folder not found: {escape(str(vault))}")
        raise typer.Exit(code=1)
    path = resolve(vault, cfg.micro1.source_file)
    try:
        result = write_micro1_file(cfg.micro1, fetch, path, datetime.now(timezone.utc))
    except SourceError as e:
        err_console.print(f"[red]micro1 fetch failed:[/red] {escape(str(e))} (the old file, if any, is kept)")
        raise typer.Exit(code=1)
    console.print(f"micro1: wrote {result.listings} listings to {escape(str(path))}")
    if result.truncated:
        console.print(f"[yellow]Warning:[/yellow] only {result.raw} of {result.total} listings were fetched: "
                      "max_pages stopped it. Raise micro1.max_pages in hunt.yaml.")


@hunt_app.command("status")
def status_cmd(
    json_out: bool = typer.Option(False, "--json", help="Print the status as JSON."),
    config: Optional[Path] = typer.Option(None, "--config", help=CONFIG_HELP),
) -> None:
    """Show posting statuses, this month's spend, waiting drafts and the last run."""

    root = _root()
    cfg = _load(config, root)
    store = Store(resolve(root, cfg.paths.db))
    now = datetime.now(timezone.utc)
    try:
        try:
            spent: Optional[float] = store.month_spend(month_of(now))
        except LedgerUnreadable:
            spent = None
        last = store.last_run()
        data = {
            "statuses": store.status_counts(),
            "month": month_of(now),
            "month_spend_usd": spent,
            "monthly_limit_usd": cfg.budget.monthly_limit_usd,
            "soft_cap_usd": cfg.budget.soft_cap_usd,
            "first_run_date": store.first_run_date(),
            "pending_drafts": len(store.pending_drafts(threshold=cfg.scoring.draft_threshold,
                                                       max_attempts=cfg.drafting.max_draft_attempts)),
            "pdfs_queued": len(store.pdf_queue()),
            "proposals_queued": len(store.proposal_queue()),
            "labels": len(store.label_rows()),
            "last_run": {k: last.get(k) for k in ("run_id", "day", "new_postings", "scored", "drafts_done",
                                                  "llm_stopped_reason")} if last else None,
        }
    finally:
        store.close()
    if json_out:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
        return
    spend = f"${spent:.2f}" if spent is not None else "unknown (ledger unreadable)"
    for line in (
        "Postings: " + " · ".join(f"{k} {v}" for k, v in data["statuses"].items()),
        f"{data['month']} spend: {spend} of ${cfg.budget.monthly_limit_usd:.2f} (drafts pause at ${cfg.budget.soft_cap_usd:.2f})",
        f"Drafts waiting: {data['pending_drafts']} · PDFs queued: {data['pdfs_queued']}"
        f" · proposals queued: {data['proposals_queued']} · labels: {data['labels']}",
        f"First run: {data['first_run_date'] or 'not yet'} · last run: {data['last_run'] or 'none yet'}",
    ):
        console.print(line, markup=False, highlight=False)


@hunt_app.command("calibrate")
def calibrate_cmd(
    json_out: bool = typer.Option(False, "--json", help="Print the bands as JSON."),
    config: Optional[Path] = typer.Option(None, "--config", help=CONFIG_HELP),
) -> None:
    """How your ticks split by score band, per track. Advisory only."""

    root = _root()
    cfg = _load(config, root)
    store = Store(resolve(root, cfg.paths.db))
    try:
        bands = calibrate(store.label_rows())
    finally:
        store.close()
    if json_out:
        typer.echo(json.dumps([asdict(b) | {"total": b.total, "applied_pct": b.applied_pct()} for b in bands], indent=2))
        return
    console.print(render_report(bands, track_labels={k: t.label for k, t in cfg.tracks.items()}),
                  markup=False, highlight=False)


@hunt_app.command("pdf")
def pdf_cmd(
    config: Optional[Path] = typer.Option(None, "--config", help=CONFIG_HELP),
    now: Optional[str] = typer.Option(None, "--now", help="Run as if it were this ISO 8601 time."),
) -> None:
    """Make PDFs of the drafts you ticked "make PDF" on, from each DOCX as you left it, and draft the Upwork
    proposals you ticked "draft proposal" on (about $0.05 each, under the same spend limits as the CV drafts)."""

    root = _root()
    load_dotenv(root / ".env")
    cfg = _load(config, root)
    store = Store(resolve(root, cfg.paths.db))
    vault = vault_root(cfg, root)
    at = _now(now)
    guard = SpendGuard(store, cfg.budget, cfg.pricing, run_id=at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                       now=at, required_models=[cfg.upwork.proposal_model])
    try:
        report = run_pdf(cfg, store, notes_dir=resolve(vault, cfg.vault.notes_dir), vault_root=vault, now=at,
                         convert=(lambda docx, target: docx_to_pdf(docx, target)) if find_soffice() else None,
                         count_pages=count_pdf_pages, make_proposer=_proposal_factory(cfg, guard, root, store),
                         guard=guard)
    finally:
        store.close()
    console.print(f"PDFs: made {report.made} of {report.queued} queued"
                  f"{f' · {report.over_page_limit} over 2 pages' if report.over_page_limit else ''}",
                  markup=False, highlight=False)
    if report.proposals_queued:
        console.print(f"Proposals: made {report.proposals_made} of {report.proposals_queued} queued",
                      markup=False, highlight=False)
    for line in [*report.notices, *([report.proposals_paused_reason] if report.proposals_paused_reason else []),
                 *report.proposals_failed]:   # a proposal that fails is shown in the note and retried; it isn't an exit code
        err_console.print(f"! {line}", markup=False, highlight=False)
    for failure in report.failed:
        err_console.print(f"! {failure}", markup=False, highlight=False)
    if report.failed or report.pdfs_skipped:   # a PDF waiting with no LibreOffice is a failure; none waiting is not
        raise typer.Exit(code=1)


@hunt_app.command("recheck")
def recheck_cmd(
    apply: bool = typer.Option(False, "--apply", help="Write the changes. Without it, only print what would change."),
    no_browser_cap: bool = typer.Option(False, "--no-browser-cap",
                                        help="Let the browser open every page that needs it this time (the backfill)."),
    rebrowse: bool = typer.Option(False, "--rebrowse",
                                  help="Let the browser open again pages it already opened on an earlier recheck."),
    config: Optional[Path] = typer.Option(None, "--config", help=CONFIG_HELP),
    now: Optional[str] = typer.Option(None, "--now", help="Run as if it were this ISO 8601 time."),
) -> None:
    """Re-check the matches already stored: dedup keys and cross-board copies, non-job pages, dead postings, and
    the location judge over every To review match it hasn't placed yet (outside the home area is dropped, a starred one
    only marked; unclear stays off Telegram). A dry run by default, but the judge is a paid Haiku call either way
    (about a tenth of a cent a page). Run it under the same lock as the daily run (deploy/vps/hunt.sh recheck
    [--apply]). The browser opens at most page_check.browser_max_pages pages; the rest wait for the next recheck."""

    root = _root()
    load_dotenv(root / ".env")
    cfg = _load(config, root)
    at = _now(now)
    store = Store(resolve(root, cfg.paths.db))
    guard = SpendGuard(store, cfg.budget, cfg.pricing, run_id=at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                       now=at, required_models=[cfg.page_check.judge_model])
    judge, judge_notice = _location_judge(cfg, guard, root)
    browser = _page_browser(cfg) if judge is not None else None
    try:
        report = run_recheck(store, functools.partial(urllib_fetch, max_bytes=cfg.max_response_bytes), now=at,
                             dedup_days=cfg.dedup_expiry_days, apply=apply, judge=judge, browser=browser,
                             browser_cap=None if no_browser_cap else cfg.page_check.browser_max_pages,
                             rebrowse=rebrowse, max_tries=cfg.page_check.judge_max_tries, area_label=area_label(cfg))
        if report.stop_reason:
            guard.stop(report.stop_reason)
        for c in report.changes:
            if c.what != "key":
                console.print(f"{c.what:9} #{c.posting_id} | {c.title[:60]} | {c.detail}", markup=False, highlight=False)
        console.print(f"Recheck{' (applied)' if apply else ' (dry run: nothing written, add --apply)'}: "
                      f"{report.count('key')} keys filled · {report.count('duplicate')} duplicates · "
                      f"{report.count('not a job')} not job postings · {report.count('dead')} dead · "
                      f"{report.count('location')} outside {area_label(cfg)} · {report.count('starred')} starred "
                      f"outside {area_label(cfg)}"
                      f" (kept) · {report.count('unclear')} location unconfirmed · {report.count('pending')} not judged"
                      f" (pending) · {report.page_checked} pages checked"
                      f" · {report.browser_pages} opened in the browser · {report.deferred} left for the next recheck",
                      markup=False, highlight=False)
        stopped = [guard.stopped_reason] if guard.stopped_reason else []
        for line in [*([judge_notice] if judge_notice else []), *stopped, *report.notices]:
            err_console.print(f"! {line}", markup=False, highlight=False)
        if apply and report.changed:   # the notes must stop showing what was dropped
            vault = vault_root(cfg, root)
            notes_dir = resolve(vault, cfg.vault.notes_dir)
            since = local_day(cfg, at) - timedelta(days=cfg.rerender_days)
            read_ticks(store, notes_dir, since=since, now=at)   # his unread ticks must survive the re-render
            with contextlib.redirect_stdout(sys.stderr):
                rerender_notes(cfg, store, notes_dir=notes_dir, vault_root=vault, now=at)
    finally:
        if browser is not None:
            browser.close()
        store.close()


@hunt_app.command("dashboard")
def dashboard_cmd(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(8090, "--port"),
    config: Optional[Path] = typer.Option(None, "--config", help=CONFIG_HELP),
) -> None:
    """Serve the private job-hunt web page (no login: reach it through an SSH tunnel only).

    Writes to the vault (saving a cover letter, moving old files into .versions/) take the job-hunt lock: set
    JOB_HUNT_LOCK to the lock file hunt.sh flocks. Without it the page still works but won't write the vault."""

    from src.job_hunt.dashboard import serve

    root = _root()
    load_dotenv(root / ".env")
    cfg = _load(config, root)
    db = resolve(root, cfg.paths.db)
    lock = os.environ.get("JOB_HUNT_LOCK") or None
    if lock is None:
        err_console.print("! JOB_HUNT_LOCK isn't set: the dashboard will not write to the vault (letters, redrafts).",
                          markup=False, highlight=False)
    vault = vault_root(cfg, root)
    serve(db, [db.parent, vault], host, port, lock_path=lock, letter_checker=_dashboard_letter_checker(cfg, root),
          drafts_dir=resolve(vault, cfg.vault.drafts_dir))


# --- hunt bot: the Telegram buttons -----------------------------------------------------------------------------------

bot_app = typer.Typer(help="Telegram buttons: `poll` queues presses from your chat, `work` runs the queued actions.",
                      no_args_is_help=True)
hunt_app.add_typer(bot_app, name="bot")
QUEUED_EXIT_CODE = 10   # `bot poll` exits with this when it queued a press: the wrapper then runs `bot work`


def _bot_credentials() -> tuple[str, str]:
    token, chat_id = os.environ.get("JOB_HUNT_TELEGRAM_BOT_TOKEN"), os.environ.get("JOB_HUNT_TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        err_console.print("[red]The bot needs JOB_HUNT_TELEGRAM_BOT_TOKEN and JOB_HUNT_TELEGRAM_CHAT_ID.[/red]")
        raise typer.Exit(code=2)
    return token, chat_id


@bot_app.command("poll")
def bot_poll_cmd(
    seconds: int = typer.Option(240, "--seconds", min=0, help="Stop after this long with nothing to do."),
    config: Optional[Path] = typer.Option(None, "--config", help=CONFIG_HELP),
) -> None:
    """Listen for button presses from your chat. Answers each press at once and queues it; runs nothing. Exits 10
    as soon as a press is queued (so the wrapper runs `bot work` under the lock), 0 after a quiet spell."""

    root = _root()
    load_dotenv(root / ".env")
    token, chat_id = _bot_credentials()
    cfg = _load(config, root)
    logging.basicConfig(level=logging.INFO, format="job-hunt-bot %(levelname)s %(message)s")
    store = Store(resolve(root, cfg.paths.db))
    api = BotApi(token, functools.partial(urllib_fetch, max_bytes=cfg.max_response_bytes))
    try:
        queued = poll(store, api, chat_id=chat_id, now=lambda: datetime.now(timezone.utc), max_seconds=seconds)
    except BotFatalError as e:   # the message has no token; a non-zero exit lets the unit's alert fire
        err_console.print(f"[red]The bot can't listen:[/red] {escape(str(e))}")
        raise typer.Exit(code=1)
    finally:
        store.close()
    if queued:
        console.print(f"Bot: queued {queued} action(s).", markup=False, highlight=False)
        raise typer.Exit(code=QUEUED_EXIT_CODE)


@bot_app.command("work")
def bot_work_cmd(
    config: Optional[Path] = typer.Option(None, "--config", help=CONFIG_HELP),
    now: Optional[str] = typer.Option(None, "--now", help="Run as if it were this ISO 8601 time."),
) -> None:
    """Run the queued button presses (CV drafts, PDFs, cover letters, labels) and reply on Telegram. Meant to run
    under the same lock as the daily run, between a git pull and a git push (deploy/vps/hunt.sh bot)."""

    root = _root()
    load_dotenv(root / ".env")
    token, chat_id = _bot_credentials()
    cfg = _load(config, root)
    at = _now(now)
    store = Store(resolve(root, cfg.paths.db))
    try:
        vault = vault_root(cfg, root)
        notes_dir = resolve(vault, cfg.vault.notes_dir)
        since = local_day(cfg, at) - timedelta(days=cfg.rerender_days)
        run_id = at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        # No required models: each tool checks its own price when it is first used, so a press queued after this
        # pass started never meets a tool that wasn't built, and one missing price blocks only its own button.
        guard = SpendGuard(store, cfg.budget, cfg.pricing, run_id=run_id, now=at)

        def rerender() -> None:
            read_ticks(store, notes_dir, since=since, now=at)   # his unread ticks must survive the re-render
            rerender_notes(cfg, store, notes_dir=notes_dir, vault_root=vault, now=at)

        ctx = ActionContext(
            store=store, api=BotApi(token, functools.partial(urllib_fetch, max_bytes=cfg.max_response_bytes)),
            chat_id=chat_id, guard=guard, now=lambda: at, drafter=_lazy_drafter(cfg, guard, root),
            converter=docx_to_pdf if find_soffice() else None, count_pages=count_pdf_pages,
            cover_letter=_cover_letter_factory(cfg, guard, root, store), rerender=rerender,
            stale_after_minutes=cfg.telegram.stale_action_minutes,
            commit_message_path=resolve(root, cfg.paths.db).parent / "commit-message")
        read_ticks(store, notes_dir, since=since, now=at)   # a tick he made on the PC counts before a button does
        with contextlib.redirect_stdout(sys.stderr):   # adapt's Rich output isn't for this command's stdout
            ran = run_queue(ctx)
    finally:
        store.close()
    console.print(f"Bot: ran {ran} action(s).", markup=False, highlight=False)
