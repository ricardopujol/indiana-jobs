"""scripts/apply_automation_data.py: the reviewed way to put the approved
ai_automation wording into a master_cv.json (a new file, never in place)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from src.schema import MasterCV, RoleArchetype

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
WORDING_PATH = ROOT / "config" / "automation_wording.example.json"   # the real one is private (gitignored)

_spec = importlib.util.spec_from_file_location("apply_automation_data", ROOT / "scripts" / "apply_automation_data.py")
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

WORDING = json.loads(WORDING_PATH.read_text(encoding="utf-8"))


def _raw() -> dict:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["professional_summary"]["experience_since"] = {"audio": 2011, "game_audio": 2017}
    raw["professional_summary"]["locked_sentence"] = {
        "en": "Over {years:audio} years of experience in audio production.",
        "es": "Más de {years:audio} años de experiencia en producción de audio.",
    }
    raw["professional_summary"]["summary_text"] = "Over {years:audio} years of experience in audio production. Wwise."
    raw["professional_summary"]["variants"] = {}
    raw.pop("years_of_experience", None)
    raw["professional_summary"].pop("years_of_experience", None)
    # The fixture's two audio jobs (the example wording names them) and the category Webhooks goes into.
    raw["technical_skills"]["agents_and_automation"] = ["Telegram Bots", "Scheduled Pipelines"]
    return raw


def test_the_example_wording_file_has_the_shape_the_script_needs():
    assert WORDING["locked_sentence"]["en"] == (
        "Building AI automation and LLM tools since 2025, after {years:audio} years of technical audio work for games.")
    assert WORDING["locked_sentence"]["es"].startswith("Desarrollando automatización con IA y herramientas LLM desde 2025, tras {years:audio} años")
    assert WORDING["summary_variant"].startswith(WORDING["locked_sentence"]["en"] + " I build agents, pipelines and automations")
    assert len(WORDING["transferable_bullets"]["Pixelpond Studios"]) == 2
    assert len(WORDING["transferable_bullets"]["Cieloluz Games"]) == 2


def test_applies_lock_variant_bullets_and_webhooks_and_the_result_is_a_valid_master():
    out = tool.apply_wording(_raw(), WORDING)
    tool.validate(out)
    master = MasterCV.model_validate(out)
    ps = master.professional_summary
    assert ps.lock_for(RoleArchetype.ai_automation, "en").startswith("Building AI automation and LLM tools since 2025, after ")
    assert "desde 2025" in ps.lock_for("ai_automation", "es")
    assert ps.variants["ai_automation"].startswith(WORDING["locked_sentence"]["en"].split("{")[0])
    assert master.work_experience[0].transferable_bullets == WORDING["transferable_bullets"]["Pixelpond Studios"]
    assert master.work_experience[1].transferable_bullets == WORDING["transferable_bullets"]["Cieloluz Games"]
    assert master.technical_skills["agents_and_automation"] == ["Telegram Bots", "Webhooks", "Scheduled Pipelines"]


def test_does_not_modify_its_input_and_is_idempotent():
    raw = _raw()
    snapshot = json.dumps(raw, sort_keys=True)
    once = tool.apply_wording(raw, WORDING)
    assert json.dumps(raw, sort_keys=True) == snapshot
    assert tool.apply_wording(once, WORDING) == once


def test_a_missing_company_fails_loudly():
    raw = _raw()
    raw["work_experience"][0]["company"] = "Somewhere Else"
    with pytest.raises(tool.ApplyError, match="Pixelpond Studios"):
        tool.apply_wording(raw, WORDING)


def test_a_missing_skill_category_fails_loudly():
    raw = _raw()
    del raw["technical_skills"]["agents_and_automation"]
    with pytest.raises(tool.ApplyError, match="agents_and_automation"):
        tool.apply_wording(raw, WORDING)


def test_existing_different_text_is_never_overwritten():
    raw = _raw()
    raw["work_experience"][0]["transferable_bullets"] = ["Something else."]
    with pytest.raises(tool.ApplyError, match="refusing to overwrite"):
        tool.apply_wording(raw, WORDING)


def test_a_skill_already_in_another_category_stays_where_it_is():
    raw = _raw()
    raw["technical_skills"]["scripting"].append("Webhooks")
    out = tool.apply_wording(raw, WORDING)
    assert "Webhooks" not in out["technical_skills"]["agents_and_automation"]


def test_an_invalid_result_is_reported():
    bad = {**WORDING, "summary_variant": WORDING["summary_variant"] + " Since 2019 I shipped games."}
    with pytest.raises(tool.ApplyError, match="valid master CV"):
        tool.validate(tool.apply_wording(_raw(), bad))


def test_main_writes_a_new_file_and_leaves_the_input_alone(tmp_path, capsys):
    src = tmp_path / "master_cv.json"
    src.write_text(json.dumps(_raw(), ensure_ascii=False), encoding="utf-8")
    before = src.read_bytes()
    out = tmp_path / "sub" / "preview.json"
    assert tool.main([str(src), "--out", str(out), "--wording", str(WORDING_PATH)]) == 0
    assert src.read_bytes() == before
    MasterCV.model_validate(json.loads(out.read_text(encoding="utf-8")))


def test_main_refuses_in_place_and_existing_out_and_reports_failures(tmp_path, capsys):
    src = tmp_path / "master_cv.json"
    src.write_text(json.dumps(_raw(), ensure_ascii=False), encoding="utf-8")
    wording = ["--wording", str(WORDING_PATH)]
    assert tool.main([str(src), "--out", str(src), *wording]) == 1
    out = tmp_path / "o.json"
    out.write_text("keep", encoding="utf-8")
    assert tool.main([str(src), "--out", str(out), *wording]) == 1
    assert out.read_text(encoding="utf-8") == "keep"
    assert tool.main([str(src), "--out", str(out), "--force", *wording]) == 0
    broken = _raw()
    broken["work_experience"] = []
    src2 = tmp_path / "broken.json"
    src2.write_text(json.dumps(broken), encoding="utf-8")
    out2 = tmp_path / "o2.json"
    assert tool.main([str(src2), "--out", str(out2), *wording]) == 1
    assert not out2.exists()
    assert "Pixelpond Studios" in capsys.readouterr().err
