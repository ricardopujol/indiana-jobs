import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from src import cli as main_cli
from src.job_hunt import cli as hunt_cli
from src.job_hunt.http import FetchError, FixtureFetch
from src.job_hunt.models import Posting, ScoreResult
from src.job_hunt.store import Store
from tests.job_hunt.helpers import FIXTURES

ROOT = Path(__file__).resolve().parents[2]
NOW_ARG = "2026-11-07T12:00:00+00:00"


def _invoke(*args):
    return CliRunner().invoke(main_cli.app, ["hunt", *args])


def _tmp_config(tmp_path):
    raw = yaml.safe_load((FIXTURES / "hunt.yaml").read_text(encoding="utf-8"))
    raw["paths"]["db"] = str(tmp_path / "hunt.db")
    raw["vault"]["root"] = str(tmp_path / "vault")
    raw["vault"]["master_cv"] = str(ROOT / "tests" / "fixtures" / "sample_master_cv.json")
    path = tmp_path / "hunt.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def _no_secrets(monkeypatch):
    monkeypatch.setattr(hunt_cli, "load_dotenv", lambda *a, **k: None)
    for name in ("ANTHROPIC_API_KEY", "JSEARCH_API_KEY", "SERPER_API_KEY", "JOB_HUNT_TELEGRAM_BOT_TOKEN", "JOB_HUNT_TELEGRAM_CHAT_ID",
                 "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(name, raising=False)


def _fixture_network(monkeypatch):
    """A real (non-dry) run served from the recorded fixtures: the network door is swapped, not --fixtures."""
    monkeypatch.setattr(hunt_cli, "urllib_fetch", FixtureFetch.from_dir(FIXTURES))
    monkeypatch.setenv("JSEARCH_API_KEY", "fixture")


def test_fixtures_without_a_dry_run_is_refused_and_touches_nothing(monkeypatch, tmp_path):
    """Miguel Y2: fixture data must never reach the live DB or vault, or start the learning-month clock."""
    _no_secrets(monkeypatch)
    config = _tmp_config(tmp_path)
    result = _invoke("run", "--config", str(config), "--fixtures", str(FIXTURES), "--now", NOW_ARG)
    assert result.exit_code == 2 and "--dry-run" in result.output
    assert not (tmp_path / "hunt.db").exists() and not (tmp_path / "vault").exists()


def test_dry_run_on_fixtures_prints_json_and_writes_nothing(monkeypatch):
    _no_secrets(monkeypatch)
    state = ROOT / "state"
    before = sorted(state.rglob("*")) if state.exists() else []
    result = _invoke("run", "--dry-run", "--json", "--config", str(FIXTURES / "hunt.yaml"),
                     "--fixtures", str(FIXTURES), "--now", NOW_ARG)
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["dry_run"] is True
    assert (report["fetched"], report["new_postings"], report["unscored"]) == (17, 11, 11)
    assert "source: job-hunt" in report["note_text"]
    assert report["note_path"] is None
    # the whole state/ tree (database and vault of the fixture config) is exactly as it was
    assert (sorted(state.rglob("*")) if state.exists() else []) == before


def test_dry_run_human_summary(monkeypatch):
    _no_secrets(monkeypatch)
    result = _invoke("run", "--dry-run", "--config", str(FIXTURES / "hunt.yaml"), "--fixtures", str(FIXTURES), "--now", NOW_ARG)
    assert result.exit_code == 0, result.output
    assert "Fetched 17" in result.stdout and "Not scored yet (11)" in result.stdout


def test_dry_run_without_fixtures_skips_jsearch(monkeypatch, tmp_path):
    """A dry run must not spend the free JSearch quota."""
    _no_secrets(monkeypatch)
    calls = []
    monkeypatch.setattr(hunt_cli, "urllib_fetch", lambda *a, **k: calls.append(a[1]) or hunt_cli.Response(404, ""))
    result = _invoke("run", "--dry-run", "--json", "--config", str(_tmp_config(tmp_path)), "--now", NOW_ARG)
    assert result.exit_code == 0, result.output
    assert not any("rapidapi" in url for url in calls)
    assert any("JSearch skipped" in n for n in json.loads(result.stdout)["notices"])


def _serper_config(tmp_path):
    raw = yaml.safe_load(_tmp_config(tmp_path).read_text(encoding="utf-8"))
    raw["serper"].update(enabled=True, sites=["site:workwithindies.com"])
    path = tmp_path / "serper.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def test_dry_run_without_fixtures_skips_serper(monkeypatch, tmp_path):
    """A dry run must not spend Serper credits."""
    _no_secrets(monkeypatch)
    monkeypatch.setenv("SERPER_API_KEY", "real-looking-key")
    calls = []
    monkeypatch.setattr(hunt_cli, "urllib_fetch", lambda *a, **k: calls.append(a[1]) or hunt_cli.Response(404, ""))
    result = _invoke("run", "--dry-run", "--json", "--config", str(_serper_config(tmp_path)), "--now", NOW_ARG)
    assert result.exit_code == 0, result.output
    assert not any("serper" in url for url in calls)
    assert any("Serper skipped" in n for n in json.loads(result.stdout)["notices"])


def test_dry_run_on_fixtures_reads_serper_from_the_recorded_answer(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    result = _invoke("run", "--dry-run", "--json", "--config", str(_serper_config(tmp_path)),
                     "--fixtures", str(FIXTURES), "--now", NOW_ARG)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["fetched"] == 17 + 3  # the 17 recorded postings plus the 3 mapped Serper results


def test_the_response_size_cap_from_the_config_reaches_every_fetch(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    raw = yaml.safe_load(_tmp_config(tmp_path).read_text(encoding="utf-8"))
    raw["max_response_bytes"] = 1234
    config = tmp_path / "capped.yaml"
    config.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    caps = set()
    monkeypatch.setattr(hunt_cli, "urllib_fetch",
                        lambda *a, **k: caps.add(k.get("max_bytes")) or hunt_cli.Response(404, ""))
    assert _invoke("run", "--dry-run", "--json", "--config", str(config), "--now", NOW_ARG).exit_code == 0
    assert caps == {1234}


def test_real_run_without_an_api_key_still_renders(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(main_cli, "_load_config", lambda: {"llm": {"model": "claude-sonnet-4-5-20250929"}})
    _fixture_network(monkeypatch)
    result = _invoke("run", "--json", "--config", str(_tmp_config(tmp_path)), "--now", NOW_ARG)
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert (report["new_postings"], report["scored"], report["unscored"]) == (11, 0, 11)
    assert "LLM client setup failed" in report["llm_stopped_reason"]
    assert (tmp_path / "vault" / "Job Hunt" / "Job Hunt 2026-11-07.md").exists() and (tmp_path / "hunt.db").exists()


def test_an_unpriced_draft_model_stops_all_llm_work_but_the_run_still_renders(monkeypatch, tmp_path):
    """Miguel Y5: the CV drafts model comes from config.yaml; no price for it means no LLM calls at all."""
    _no_secrets(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(main_cli, "_load_config", lambda: {"llm": {"model": "claude-sonnet-9-9"}})
    _fixture_network(monkeypatch)
    result = _invoke("run", "--json", "--config", str(_tmp_config(tmp_path)), "--now", NOW_ARG)
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert "claude-sonnet-9-9" in report["llm_stopped_reason"]
    assert (report["new_postings"], report["scored"], report["unscored"]) == (11, 0, 11)


def test_the_cv_drafts_model_in_config_yaml_is_sonnet_5_5_and_priced():
    from src.job_hunt.config import load_config

    llm_model = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))["llm"]["model"]
    assert llm_model == "claude-sonnet-5-5"
    assert llm_model in load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT).pricing


def test_telegram_without_credentials_exits_1_but_prints_the_report(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(main_cli, "_load_config", lambda: {"llm": {"model": "claude-sonnet-4-5-20250929"}})
    _fixture_network(monkeypatch)
    result = _invoke("run", "--json", "--telegram", "--config", str(_tmp_config(tmp_path)), "--now", NOW_ARG)
    assert result.exit_code == 1 and json.loads(result.stdout)["new_postings"] == 11


def test_telegram_reads_the_prefixed_variable_names(monkeypatch, tmp_path):
    """Miguel Y1: these are the names the owner was given."""
    _no_secrets(monkeypatch)
    monkeypatch.setattr(main_cli, "_load_config", lambda: {"llm": {"model": "claude-sonnet-4-5-20250929"}})
    sent = []
    monkeypatch.setattr(hunt_cli, "send_digest",
                        lambda cards, summary, **kw: sent.append((summary, kw["token"], kw["chat_id"], cards)))
    monkeypatch.setenv("JOB_HUNT_TELEGRAM_BOT_TOKEN", "T0KEN")
    monkeypatch.setenv("JOB_HUNT_TELEGRAM_CHAT_ID", "42")
    _fixture_network(monkeypatch)
    result = _invoke("run", "--json", "--telegram", "--config", str(_tmp_config(tmp_path)), "--now", NOW_ARG)
    assert result.exit_code == 0, result.output
    assert len(sent) == 1 and sent[0][1:3] == ("T0KEN", "42") and sent[0][0].startswith("Job hunt 2026-11-07")
    assert sent[0][3] == []   # nothing was scored, so there are no cards: only the summary goes out


def test_the_unprefixed_telegram_names_are_not_read(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(main_cli, "_load_config", lambda: {"llm": {"model": "claude-sonnet-4-5-20250929"}})
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "OLD")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    _fixture_network(monkeypatch)
    result = _invoke("run", "--json", "--telegram", "--config", str(_tmp_config(tmp_path)), "--now", NOW_ARG)
    assert result.exit_code == 1 and "JOB_HUNT_TELEGRAM_BOT_TOKEN" in result.output


def test_the_help_names_the_prefixed_variables():
    assert "JOB_HUNT_TELEGRAM_BOT_TOKEN" in _invoke("run", "--help").stdout


def _seed(tmp_path):
    store = Store(tmp_path / "hunt.db")
    now = datetime.now(timezone.utc)
    pid = store.add_posting(Posting(title="T", company="C", url="https://a.test/1", source="s", track="audio",
                                    posted_at=now), run_date=now.date().isoformat(), now=now)
    result = ScoreResult(age_days=0, seniority="mid", seniority_quote="", location="pass", location_quote="",
                         archetype="sound_design", unreal_focus=False, unreal_experience_required="unknown",
                         unreal_quote="", tools_hit=(), score=8, why="w")
    store.save_score(pid, result, final_score=8, kept=True, gate_reason=None, flags=(), favorite=False,
                     scorer="m", now=now)
    store.save_label(pid, "applied", now=now)
    store.record_spend(ts=now, run_id="r", model="m", label="x", input_tokens=1, output_tokens=1, cost_usd=1.5)
    store.close()


def test_status_reports_counts_and_spend(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    config = _tmp_config(tmp_path)
    _seed(tmp_path)
    result = _invoke("status", "--json", "--config", str(config))
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["statuses"]["new"] == 1 and data["month_spend_usd"] == 1.5 and data["monthly_limit_usd"] == 60.0


def test_calibrate_prints_the_band_table(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    config = _tmp_config(tmp_path)
    _seed(tmp_path)
    result = _invoke("calibrate", "--config", str(config))
    assert result.exit_code == 0, result.output
    assert "advisory only" in result.stdout and "8-10" in result.stdout and "n<5" in result.stdout
    as_json = json.loads(_invoke("calibrate", "--json", "--config", str(config)).stdout)
    assert as_json[0]["band"] == "8-10" and as_json[0]["applied"] == 1


def test_pdf_with_nothing_queued_and_without_libreoffice(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    config = _tmp_config(tmp_path)
    monkeypatch.setattr(hunt_cli, "find_soffice", lambda: Path("soffice"))
    ok = _invoke("pdf", "--config", str(config))
    assert ok.exit_code == 0, ok.output
    assert "made 0 of 0" in ok.stdout
    monkeypatch.setattr(hunt_cli, "find_soffice", lambda: None)
    missing = _invoke("pdf", "--config", str(config))
    # Dexter 11: no LibreOffice skips only the PDF part, with a note; nothing is waiting so it isn't a failure
    assert missing.exit_code == 0 and "LibreOffice not found" in missing.output and "PDFs are skipped" in " ".join(missing.output.split())


def test_pdf_without_libreoffice_fails_only_when_a_pdf_is_waiting(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    config = _tmp_config(tmp_path)
    monkeypatch.setattr(hunt_cli, "find_soffice", lambda: None)
    store = Store(tmp_path / "hunt.db")
    now = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)
    pid = store.add_posting(Posting(title="T", company="C", url="https://a.test/1", source="s", track="audio"),
                            run_date="2026-11-07", now=now)
    store.save_draft(pid, state="done", now=now, docx_path=str(tmp_path / "cv.docx"))
    store.conn.execute("UPDATE drafts SET pdf_requested = 1")
    store.conn.commit()
    store.close()
    result = _invoke("pdf", "--config", str(config), "--now", "2026-11-07T13:00:00+00:00")
    assert result.exit_code == 1 and "1 waiting" in " ".join(result.output.split())


def test_bad_config_exits_2(tmp_path):
    assert _invoke("run", "--dry-run", "--config", str(tmp_path / "missing.yaml")).exit_code == 2


# --- hunt fetch-micro1 (the PC's daily job) -------------------------------------------------------------------

def _vault_file(tmp_path):
    return tmp_path / "vault" / "Job Hunt" / "_sources" / "micro1.json"


def test_fetch_micro1_writes_the_vault_file_from_the_paged_post(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(hunt_cli, "urllib_fetch", FixtureFetch.from_dir(FIXTURES))
    (tmp_path / "vault").mkdir()
    result = _invoke("fetch-micro1", "--config", str(_tmp_config(tmp_path)))
    assert result.exit_code == 0, result.output
    saved = json.loads(_vault_file(tmp_path).read_text(encoding="utf-8"))
    assert saved["total"] == 3 and len(saved["data"]) == 3 and saved["fetched_at"].endswith("+00:00")
    assert "wrote 3 listings" in result.output


def test_fetch_micro1_failure_exits_1_and_keeps_the_old_file(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(hunt_cli, "urllib_fetch", lambda *a, **k: hunt_cli.Response(403, "forbidden"))
    target = _vault_file(tmp_path)
    target.parent.mkdir(parents=True)
    target.write_text("OLD", encoding="utf-8")
    result = _invoke("fetch-micro1", "--config", str(_tmp_config(tmp_path)))
    assert result.exit_code == 1 and "403" in result.output
    assert target.read_text(encoding="utf-8") == "OLD"


def test_fetch_micro1_writes_under_job_hunt_vault_root_when_set(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(hunt_cli, "urllib_fetch", FixtureFetch.from_dir(FIXTURES))
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.setenv("JOB_HUNT_VAULT_ROOT", str(tmp_path / "elsewhere"))
    result = _invoke("fetch-micro1", "--config", str(_tmp_config(tmp_path)))
    assert result.exit_code == 0, result.output
    assert (tmp_path / "elsewhere" / "Job Hunt" / "_sources" / "micro1.json").exists()


def test_a_dry_run_in_file_mode_reads_the_vault_file_and_reports_a_stale_one(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    raw = yaml.safe_load(_tmp_config(tmp_path).read_text(encoding="utf-8"))
    raw["micro1"].update({"enabled": True})
    config = tmp_path / "file-mode.yaml"
    config.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    target = _vault_file(tmp_path)
    target.parent.mkdir(parents=True)
    data = json.loads((FIXTURES / "micro1_page1.json").read_text(encoding="utf-8"))["data"]
    target.write_text(json.dumps({"fetched_at": "2026-11-01T06:00:00+00:00", "total": 3, "data": data}), encoding="utf-8")
    result = _invoke("run", "--dry-run", "--json", "--config", str(config), "--fixtures", str(FIXTURES), "--now", NOW_ARG)
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert any("micro1 file is 6 days old" in n for n in report["notices"])
    assert not any(e.startswith("micro1") for e in report["source_errors"])


def test_fetch_micro1_with_no_items_exits_1_keeps_the_old_file_and_says_why(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(hunt_cli, "urllib_fetch", lambda *a, **k: hunt_cli.Response(200, '{"total": 0, "data": []}'))
    target = _vault_file(tmp_path)
    target.parent.mkdir(parents=True)
    target.write_text("OLD", encoding="utf-8")
    result = _invoke("fetch-micro1", "--config", str(_tmp_config(tmp_path)))
    assert result.exit_code == 1 and "no usable listings" in result.output
    assert target.read_text(encoding="utf-8") == "OLD"


def test_fetch_micro1_page_two_failing_keeps_the_old_file(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    raw = yaml.safe_load(_tmp_config(tmp_path).read_text(encoding="utf-8"))
    raw["micro1"]["page_size"] = 2
    config = tmp_path / "small-pages.yaml"
    config.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    page1 = '{"total": 9, "data": [{"job_id": "a", "job_name": "AI Trainer", "skills": ["x"]}, {"job_id": "b", "job_name": "AI Trainer 2", "skills": ["x"]}]}'
    answers = iter([hunt_cli.Response(200, page1), hunt_cli.Response(500, "boom")])
    monkeypatch.setattr(hunt_cli, "urllib_fetch", lambda *a, **k: next(answers))
    target = _vault_file(tmp_path)
    target.parent.mkdir(parents=True)
    target.write_text("OLD", encoding="utf-8")
    result = _invoke("fetch-micro1", "--config", str(config))
    assert result.exit_code == 1 and "HTTP 500" in result.output
    assert target.read_text(encoding="utf-8") == "OLD"


def test_fetch_micro1_warns_when_max_pages_cut_the_listing_short(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    raw = yaml.safe_load(_tmp_config(tmp_path).read_text(encoding="utf-8"))
    raw["micro1"].update({"page_size": 2, "max_pages": 1})
    config = tmp_path / "one-page.yaml"
    config.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    page1 = '{"total": 9, "data": [{"job_id": "a", "job_name": "AI Trainer", "skills": ["x"]}, {"job_id": "b", "job_name": "AI Trainer 2", "skills": ["x"]}]}'
    monkeypatch.setattr(hunt_cli, "urllib_fetch", lambda *a, **k: hunt_cli.Response(200, page1))
    (tmp_path / "vault").mkdir()
    result = _invoke("fetch-micro1", "--config", str(config))
    assert result.exit_code == 0, result.output
    assert "wrote 2 listings" in result.output and "only 2 of 9" in " ".join(result.output.split())


def test_fetch_micro1_refuses_a_vault_folder_that_does_not_exist(monkeypatch, tmp_path):
    """Miguel Y6: a typo in vault.root or a stray JOB_HUNT_VAULT_ROOT must not create a vault out of thin air."""
    _no_secrets(monkeypatch)
    monkeypatch.setattr(hunt_cli, "urllib_fetch", FixtureFetch.from_dir(FIXTURES))
    config = _tmp_config(tmp_path)  # points at tmp_path/vault
    missing = tmp_path / "no-such-vault"
    monkeypatch.setenv("JOB_HUNT_VAULT_ROOT", str(missing))
    result = _invoke("fetch-micro1", "--config", str(config))
    assert result.exit_code == 1 and "vault folder not found" in result.output
    assert not missing.exists()


def test_fetch_micro1_creates_only_the_sources_folder_inside_an_existing_vault(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(hunt_cli, "urllib_fetch", FixtureFetch.from_dir(FIXTURES))
    (tmp_path / "vault").mkdir()
    result = _invoke("fetch-micro1", "--config", str(_tmp_config(tmp_path)))
    assert result.exit_code == 0, result.output
    assert _vault_file(tmp_path).exists()


def test_fetch_micro1_error_text_with_square_brackets_is_printed_literally(monkeypatch, tmp_path):
    """Miguel S6: Rich would read '[red]' or '[/x]' in an error message as markup."""
    _no_secrets(monkeypatch)
    def broken(*a, **k):
        raise FetchError("[/oops] connection reset")

    monkeypatch.setattr(hunt_cli, "urllib_fetch", broken)
    (tmp_path / "vault").mkdir()
    result = _invoke("fetch-micro1", "--config", str(_tmp_config(tmp_path)))
    assert result.exit_code == 1 and "[/oops]" in result.output


# --- hunt pdf also drafts the Upwork proposals ticked in the note --------------------------------------------------------

UPWORK_URL = "https://www.upwork.com/freelance-jobs/apply/Game-Sound-Designer_~01abc"


class FakeProposalClient:
    """Stands in for LLMClient: answers a valid proposal and reports a billed call through on_usage."""

    instances = []

    def __init__(self, api_key=None, model="", *, on_usage=None):
        self.model, self.on_usage, self.calls = model, on_usage, []
        FakeProposalClient.instances.append(self)

    def call_json(self, prompt, system, max_tokens=4096, temperature=0.2, label="llm"):
        from src.llm_client import UsageEvent

        self.calls.append(dict(prompt=prompt, system=system, label=label, temperature=temperature))
        if self.on_usage:
            self.on_usage(UsageEvent(self.model, label, 1000, 300))
        return {"proposal": " ".join(["word"] * 115) + " https://jamie-rivera.example.com/music https://jamie-rivera.example.com/tools Fit?"}


def _seed_ticked_proposal(tmp_path):
    store = Store(tmp_path / "hunt.db")
    now = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)
    pid = store.add_posting(Posting(title="Game Sound Designer", company="Indie Co", url=UPWORK_URL, source="jsearch",
                                    description="Horror SFX in Wwise. Budget $25-$35/hr.", track="audio", posted_at=now),
                            run_date="2026-11-07", now=now)
    store.request_proposal(pid, now=now)
    store.close()
    return pid


def _pdf_setup(monkeypatch, tmp_path, *, model=None):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(hunt_cli, "find_soffice", lambda: Path("soffice"))
    monkeypatch.setattr(hunt_cli, "LLMClient", FakeProposalClient)
    FakeProposalClient.instances = []
    raw = yaml.safe_load(_tmp_config(tmp_path).read_text(encoding="utf-8"))
    if model:
        raw["upwork"]["proposal_model"] = model
    config = tmp_path / "proposals.yaml"
    config.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return config


def test_pdf_drafts_a_queued_proposal_with_the_proposal_model_and_bills_it(monkeypatch, tmp_path):
    config = _pdf_setup(monkeypatch, tmp_path)
    pid = _seed_ticked_proposal(tmp_path)
    result = _invoke("pdf", "--config", str(config), "--now", "2026-11-07T13:00:00+00:00")
    assert result.exit_code == 0, result.output
    assert "Proposals: made 1 of 1 queued" in result.stdout
    (client,) = FakeProposalClient.instances
    assert client.model == "claude-sonnet-5-5" and client.calls[0]["label"] == "upwork_proposal"
    assert client.calls[0]["temperature"] is None                      # Claude 5.x rejects a temperature
    store = Store(tmp_path / "hunt.db")
    try:
        row = store.row(pid)
        assert row["proposal_status"] == "done" and Path(row["proposal_path"]).exists()
        assert store.month_spend("2026-11") > 0                        # the call went through the spend ledger
    finally:
        store.close()
    assert "[[" in (tmp_path / "vault" / "Job Hunt" / "Job Hunt 2026-11-07.md").read_text(encoding="utf-8")


def test_pdf_with_no_queued_proposal_never_builds_the_llm_client(monkeypatch, tmp_path):
    config = _pdf_setup(monkeypatch, tmp_path)
    result = _invoke("pdf", "--config", str(config))
    assert result.exit_code == 0 and "made 0 of 0" in result.stdout and FakeProposalClient.instances == []


def test_an_unpriced_proposal_model_leaves_the_proposal_queued_and_says_why(monkeypatch, tmp_path):
    config = _pdf_setup(monkeypatch, tmp_path, model="claude-sonnet-9-9")
    pid = _seed_ticked_proposal(tmp_path)
    result = _invoke("pdf", "--config", str(config), "--now", "2026-11-07T13:00:00+00:00")
    assert "claude-sonnet-9-9" in result.output and FakeProposalClient.instances == []
    store = Store(tmp_path / "hunt.db")
    try:
        assert store.row(pid)["proposal_status"] == "requested"
    finally:
        store.close()


def test_a_missing_style_profile_is_a_notice_not_a_stop(monkeypatch, tmp_path):
    config = _pdf_setup(monkeypatch, tmp_path)
    _seed_ticked_proposal(tmp_path)
    result = _invoke("pdf", "--config", str(config), "--now", "2026-11-07T13:00:00+00:00")
    assert "Style Profile not found" in result.output and "Proposals: made 1 of 1" in result.stdout
    assert "No voice reference" in FakeProposalClient.instances[0].calls[0]["prompt"]


def test_the_style_profile_in_the_vault_reaches_the_prompt(monkeypatch, tmp_path):
    config = _pdf_setup(monkeypatch, tmp_path)
    _seed_ticked_proposal(tmp_path)
    style = tmp_path / "vault" / "voice"
    style.mkdir(parents=True)
    (style / "Style Profile.md").write_text("## Overall voice\nWarm and direct, always contractions.\n", encoding="utf-8")
    _invoke("pdf", "--config", str(config), "--now", "2026-11-07T13:00:00+00:00")
    prompt = FakeProposalClient.instances[0].calls[0]["prompt"]
    assert "Warm and direct, always contractions." in prompt and "No voice reference" not in prompt
    assert "https://jamie-rivera.example.com/music" in prompt and "https://jamie-rivera.example.com/tools" in prompt


def test_the_help_says_pdf_also_drafts_proposals():
    assert "proposal" in _invoke("pdf", "--help").stdout.lower()


def test_status_counts_queued_proposals(monkeypatch, tmp_path):
    _no_secrets(monkeypatch)
    config = _tmp_config(tmp_path)
    _seed_ticked_proposal(tmp_path)
    assert json.loads(_invoke("status", "--json", "--config", str(config)).stdout)["proposals_queued"] == 1


def test_proposals_are_drafted_even_when_libreoffice_is_missing(monkeypatch, tmp_path):
    """Dexter 11: the early exit used to skip the ticks and the proposals too."""
    config = _pdf_setup(monkeypatch, tmp_path)
    monkeypatch.setattr(hunt_cli, "find_soffice", lambda: None)
    pid = _seed_ticked_proposal(tmp_path)
    result = _invoke("pdf", "--config", str(config), "--now", "2026-11-07T13:00:00+00:00")
    assert result.exit_code == 0 and "Proposals: made 1 of 1 queued" in result.stdout, result.output
    store = Store(tmp_path / "hunt.db")
    try:
        row = store.row(pid)
        assert row["proposal_status"] == "done" and row["draft_folder"] == str(Path(row["proposal_path"]).parent)
    finally:
        store.close()


# --- hunt bot poll | work (the Telegram buttons) --------------------------------------------------------------------

def _bot_env(monkeypatch, api):
    _no_secrets(monkeypatch)
    monkeypatch.setattr(main_cli, "_load_config", lambda: {"llm": {"model": "claude-sonnet-4-5-20250929"}})
    monkeypatch.setenv("JOB_HUNT_TELEGRAM_BOT_TOKEN", "T0KEN")
    monkeypatch.setenv("JOB_HUNT_TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(hunt_cli, "BotApi", lambda token, fetch, **kw: api)


def _bot_store(tmp_path):
    store = Store(tmp_path / "hunt.db")
    pid = store.add_posting(Posting(title="Sound Designer", company="Acme", url="https://a.test/1", source="s",
                                    track="audio", description="Wwise " * 80), run_date="2026-11-08",
                            now=datetime(2026, 11, 8, 12, tzinfo=timezone.utc))
    return store, pid


def test_bot_poll_queues_a_press_and_exits_10_so_the_wrapper_runs_the_work(monkeypatch, tmp_path):
    from tests.job_hunt.test_bot import FakeApi, _cb

    store, pid = _bot_store(tmp_path)
    store.close()
    api = FakeApi([_cb(1, f"draft_cv:{pid}")])
    _bot_env(monkeypatch, api)
    result = _invoke("bot", "poll", "--config", str(_tmp_config(tmp_path)), "--seconds", "30")
    assert result.exit_code == 10, result.output
    assert api.answers == [("cb1", "Drafting…")] and "T0KEN" not in result.output
    store = Store(tmp_path / "hunt.db")
    assert [r["action"] for r in store.queued_actions()] == ["draft_cv"] and store.status_of(pid) == "new"


def test_bot_poll_with_nothing_to_do_exits_0(monkeypatch, tmp_path):
    from tests.job_hunt.test_bot import FakeApi

    _bot_store(tmp_path)[0].close()
    _bot_env(monkeypatch, FakeApi())
    assert _invoke("bot", "poll", "--config", str(_tmp_config(tmp_path)), "--seconds", "0").exit_code == 0


@pytest.mark.parametrize("sub", ["poll", "work"])
def test_the_bot_needs_its_token_and_chat_id_and_never_prints_them(monkeypatch, tmp_path, sub):
    _no_secrets(monkeypatch)
    result = _invoke("bot", sub, "--config", str(_tmp_config(tmp_path)))
    assert result.exit_code == 2 and "JOB_HUNT_TELEGRAM_BOT_TOKEN" in result.output


def test_bot_work_runs_the_queue_replies_and_rerenders_the_note(monkeypatch, tmp_path):
    from tests.job_hunt.test_bot import FakeApi

    store, pid = _bot_store(tmp_path)
    store.queue_action("cb1", "make_pdf", pid, now=datetime(2026, 11, 8, 12, tzinfo=timezone.utc))
    store.queue_action("cb2", "draft_cv", pid, now=datetime(2026, 11, 8, 12, tzinfo=timezone.utc))
    store.close()
    api = FakeApi()
    _bot_env(monkeypatch, api)
    result = _invoke("bot", "work", "--config", str(_tmp_config(tmp_path)), "--now", "2026-11-08T13:00:00+00:00")
    assert result.exit_code == 0, result.output
    store = Store(tmp_path / "hunt.db")
    assert api.messages[0][1] == "There's no CV draft for Sound Designer · Acme yet. Tap Draft CV first."
    assert "ran 2 action" in result.output
    note = (tmp_path / "vault" / "Job Hunt" / "Job Hunt 2026-11-08.md").read_text(encoding="utf-8")
    assert f"%%jh:{pid}%%" in note   # the day's note was re-rendered after the pass


def test_bot_work_with_an_empty_queue_does_nothing(monkeypatch, tmp_path):
    from tests.job_hunt.test_bot import FakeApi

    _bot_store(tmp_path)[0].close()
    api = FakeApi()
    _bot_env(monkeypatch, api)
    result = _invoke("bot", "work", "--config", str(_tmp_config(tmp_path)))
    assert result.exit_code == 0 and "ran 0 action" in result.output and api.messages == []
    assert not (tmp_path / "vault").exists()   # no note was rewritten for nothing


def test_a_press_queued_while_the_work_pass_starts_up_still_gets_its_tool(monkeypatch, tmp_path):
    """Dexter 2: the tools are built when used, so a press queued after the pass began never meets a missing one."""
    from src.job_hunt.cover_letter import CoverLetterOutcome
    from src.job_hunt.drafter import DraftOutcome
    from tests.job_hunt.test_bot import FakeApi

    now = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)
    store, pid = _bot_store(tmp_path)
    store.queue_action("cb1", "draft_cv", pid, now=now)
    docx = tmp_path / "cv.docx"
    docx.write_bytes(b"x")
    letter = tmp_path / "Cover Letter - Acme.md"
    letter.write_text("x", encoding="utf-8")
    real_read_ticks = hunt_cli.read_ticks
    late = []

    def read_ticks_then_a_late_press(*a, **k):
        if not late:   # the second press lands in the gap between the pass starting and the queue being read
            late.append(store.queue_action("cb2", "draft_cover_letter", pid, now=now))
        return real_read_ticks(*a, **k)

    api = FakeApi()
    _bot_env(monkeypatch, api)
    monkeypatch.setattr(hunt_cli, "read_ticks", read_ticks_then_a_late_press)
    monkeypatch.setattr(hunt_cli, "_build_drafter",
                        lambda cfg, guard, root: (lambda row: DraftOutcome("done", docx_path=str(docx)), [], False))
    monkeypatch.setattr(hunt_cli, "_cover_letter_factory",
                        lambda cfg, guard, root, store: (lambda row: CoverLetterOutcome("done", path=str(letter), text="Hi Acme")))
    result = _invoke("bot", "work", "--config", str(_tmp_config(tmp_path)), "--now", "2026-11-08T13:00:00+00:00")
    assert result.exit_code == 0, result.output
    assert [d[1].name for d in api.documents] == ["cv.docx", "Cover Letter - Acme.md"]
    assert not any("isn't available" in m[1] for m in api.messages)


def test_a_revoked_token_exits_1_so_the_unit_alerts_and_never_prints_the_token(monkeypatch, tmp_path):
    from src.job_hunt.telegram_bot import BotApiError
    from tests.job_hunt.test_bot import FakeApi

    _bot_store(tmp_path)[0].close()
    _bot_env(monkeypatch, FakeApi(BotApiError("getUpdates: Telegram answered HTTP 401", status=401)))
    result = _invoke("bot", "poll", "--config", str(_tmp_config(tmp_path)), "--seconds", "30")
    assert result.exit_code == 1 and "401" in result.output and "T0KEN" not in result.output


def test_an_unpriced_cover_letter_model_gives_a_clear_setup_message(monkeypatch, tmp_path):
    from tests.job_hunt.test_bot import FakeApi

    config = _tmp_config(tmp_path)
    raw = yaml.safe_load(config.read_text(encoding="utf-8"))
    raw["cover_letter"]["model"] = "claude-no-such-model"
    config.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    store, pid = _bot_store(tmp_path)
    store.queue_action("cb1", "draft_cover_letter", pid, now=datetime(2026, 11, 8, 12, tzinfo=timezone.utc))
    store.close()
    api = FakeApi()
    _bot_env(monkeypatch, api)
    assert _invoke("bot", "work", "--config", str(config), "--now", "2026-11-08T13:00:00+00:00").exit_code == 0
    assert api.messages[0][1] == ("I can't write cover letters right now: the cover-letter model 'claude-no-such-model' has "
                                  "no price in hunt.yaml. Add its row under pricing: to turn cover letters on.")
