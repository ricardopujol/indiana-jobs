"""`hunt dashboard` wiring: the letter checker is built from the vault on first use and never needs the LLM."""

from src.job_hunt.cli import _dashboard_letter_checker
from tests.job_hunt.test_pipeline import ROOT, _cfg


def test_the_letter_checker_works_with_no_master_cv_in_the_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_HUNT_VAULT_ROOT", str(tmp_path))   # an empty vault: nothing to read
    check = _dashboard_letter_checker(_cfg(), ROOT)
    row = {"title": "Audio Lead", "description": "We ship games."}
    out = check("Hi team,\n\nSee https://not-allowed.test for my work.", row)
    assert any("https://not-allowed.test" in e for e in out["errors"])
    assert out["words"] > 3


def test_the_letter_checker_reads_the_masters_links_when_the_vault_has_one(tmp_path, monkeypatch):
    import json
    cfg = _cfg()
    monkeypatch.setenv("JOB_HUNT_VAULT_ROOT", str(tmp_path))
    master = tmp_path / cfg.vault.master_cv
    master.parent.mkdir(parents=True, exist_ok=True)
    master.write_text(json.dumps({"personal_info": {"name": "R", "links": {"portfolio": "https://owner.test"}}}),
                      encoding="utf-8")
    check = _dashboard_letter_checker(cfg, ROOT)
    out = check("Hi team,\n\nMy work is at https://owner.test today.", {"title": "x", "description": "y"})
    assert not any("link not in the allowed list" in e for e in out["errors"])
