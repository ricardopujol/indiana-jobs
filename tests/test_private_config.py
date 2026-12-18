"""Private config: the owner's own files are gitignored, each with a tracked made-up `*.example.*` next to it.

A missing private file fails with a message that names its example. config.local.yaml (optional) is laid over
config.yaml, so the owner's paths and links never sit in the tracked file.
"""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest
import yaml

from src import cli, sources
from src.job_hunt.config import load_config
from src.renderer import RenderConfig, render_docx, render_markdown
from src.schema import AdaptedCV, MasterCV, RoleArchetype

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


# --- the example next to a private file ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,example", [
    ("hunt.yaml", "hunt.example.yaml"), ("brief.md", "brief.example.md"),
    ("automation_wording.json", "automation_wording.example.json"), ("config.local.yaml", "config.local.example.yaml"),
])
def test_the_example_sits_next_to_the_private_file(tmp_path, name, example):
    assert sources.example_for(tmp_path / name) == tmp_path / example


def test_an_existing_private_file_is_returned_as_is(tmp_path):
    path = tmp_path / "brief.md"
    path.write_text("x", encoding="utf-8")
    assert sources.require_private(path) == path


def test_a_missing_private_file_names_its_example(tmp_path):
    with pytest.raises(sources.MissingPrivateFile) as err:
        sources.require_private(tmp_path / "hunt.yaml")
    assert "hunt.example.yaml" in str(err.value) and "hunt.yaml" in str(err.value)
    # Callers that already catch OSError / FileNotFoundError keep working.
    assert isinstance(err.value, FileNotFoundError) and isinstance(err.value, sources.SourceError)


def test_every_private_file_has_a_tracked_example():
    for private in ("config/job_hunt/hunt.yaml", "config/job_hunt/brief.md", "config/job_hunt/studios.yaml",
                    "config/automation_wording.json", "config.local.yaml", "config/private-guard.txt"):
        assert sources.example_for(ROOT / private).is_file(), private


def test_the_job_hunt_config_names_the_example_when_hunt_yaml_is_missing(tmp_path):
    with pytest.raises(sources.MissingPrivateFile, match="hunt.example.yaml"):
        load_config(tmp_path / "hunt.yaml", root=tmp_path)


def test_the_job_hunt_config_names_the_example_when_the_studios_file_is_missing(tmp_path):
    raw = yaml.safe_load((ROOT / "config" / "job_hunt" / "hunt.example.yaml").read_text(encoding="utf-8"))
    raw["studios_file"] = str(tmp_path / "studios.yaml")
    path = tmp_path / "hunt.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(sources.MissingPrivateFile, match="studios.example.yaml"):
        load_config(path, root=ROOT)


def test_the_example_hunt_config_loads_with_its_example_files():
    cfg = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT)
    assert cfg.studios and (ROOT / cfg.scoring.brief_file).is_file()
    assert [link.url for link in cfg.allowed_links] == ["https://jamie-rivera.example.com/music",
                                                        "https://jamie-rivera.example.com/tools"]


def test_the_wording_script_names_the_example_when_its_default_file_is_missing(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("apply_automation_data", ROOT / "scripts" / "apply_automation_data.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    master = tmp_path / "master_cv.json"
    master.write_text("{}", encoding="utf-8")
    assert tool.main([str(master), "--out", str(tmp_path / "o.json"), "--wording", str(tmp_path / "w.json")]) == 1
    assert "w.example.json" in capsys.readouterr().err


# --- config.local.yaml over config.yaml ---------------------------------------------------------------------------

def _two_files(root: Path, local: str | None) -> None:
    (root / "config.yaml").write_text(
        "paths:\n  master_cv: data/master_cv.json\n  template: data/t.docx\nllm:\n  model: m\n"
        "rendering:\n  music_links: {}\n", encoding="utf-8")
    if local is not None:
        (root / "config.local.yaml").write_text(local, encoding="utf-8")


def test_config_local_is_laid_over_config_yaml_key_by_key(tmp_path, monkeypatch):
    _two_files(tmp_path, "paths:\n  master_cv: C:/vault/master_cv.json\nrendering:\n  music_links: {Music: https://m.test}\n")
    monkeypatch.setattr(sources, "project_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_project_root", lambda: tmp_path)
    want = {"paths": {"master_cv": "C:/vault/master_cv.json", "template": "data/t.docx"}, "llm": {"model": "m"},
            "rendering": {"music_links": {"Music": "https://m.test"}}}
    assert sources.load_config() == want
    assert cli._load_config() == want


def test_without_config_local_config_yaml_is_used_as_is(tmp_path, monkeypatch):
    _two_files(tmp_path, None)
    monkeypatch.setattr(sources, "project_root", lambda: tmp_path)
    assert sources.load_config()["paths"]["master_cv"] == "data/master_cv.json"


def test_a_broken_config_local_is_a_source_error(tmp_path, monkeypatch):
    _two_files(tmp_path, "paths: [unclosed\n")
    monkeypatch.setattr(sources, "project_root", lambda: tmp_path)
    with pytest.raises(sources.SourceError, match="config.local.yaml"):
        sources.load_config()


def test_a_null_block_in_config_local_keeps_the_tracked_block():
    # `content_policy:` with only comments under it is YAML null: it must not switch the banned phrases off.
    base = {"content_policy": {"banned_phrases": ["AI Engineer"]}, "rendering": {"ai_job_overrides": {"m": 1}}}
    assert sources.merge_config(base, {"content_policy": None, "rendering": None}) == base
    assert sources.merge_config(base, {"content_policy": {"banned_phrases": None}}) == base


def test_an_empty_mapping_or_a_nested_null_never_wipes_the_tracked_keys():
    base = {"rendering": {"ai_job_overrides": {"m": 1}, "music_links": {}}}
    got = sources.merge_config(base, {"rendering": {}})
    assert got == base
    got = sources.merge_config(base, {"rendering": {"ai_portfolio_url": None, "music_links": {"M": "https://m.test"}}})
    assert got["rendering"]["ai_job_overrides"] == {"m": 1} and got["rendering"]["music_links"] == {"M": "https://m.test"}


def test_a_commented_out_config_local_block_round_trips_through_the_loader(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text("content_policy:\n  banned_phrases: [AAA]\n", encoding="utf-8")
    (tmp_path / "config.local.yaml").write_text("content_policy:\n  # ai_automation_jobs: {}\n", encoding="utf-8")
    assert sources.load_config(tmp_path)["content_policy"] == {"banned_phrases": ["AAA"]}
    monkeypatch.setattr(cli, "_project_root", lambda: tmp_path)
    assert cli._load_config()["content_policy"] == {"banned_phrases": ["AAA"]}


@pytest.mark.parametrize("text", ["- a\n- b\n", "just a string\n", "42\n"])
def test_a_config_local_that_is_not_a_mapping_is_a_clear_error(tmp_path, monkeypatch, text):
    _two_files(tmp_path, text)
    with pytest.raises(sources.SourceError, match="config.local.yaml must be a mapping"):
        sources.load_config(tmp_path)
    monkeypatch.setattr(cli, "_project_root", lambda: tmp_path)
    with pytest.raises(sources.SourceError, match="config.local.yaml must be a mapping"):
        cli._load_config()


@pytest.mark.parametrize("value", ['""', "[]", "false", "0", "text"])
def test_a_non_mapping_value_over_a_tracked_block_is_a_clear_error(tmp_path, value):
    (tmp_path / "config.yaml").write_text("content_policy:\n  banned_phrases: [AAA]\n", encoding="utf-8")
    (tmp_path / "config.local.yaml").write_text(f"content_policy: {value}\n", encoding="utf-8")
    with pytest.raises(sources.SourceError, match="content_policy"):
        sources.load_config(tmp_path)
    with pytest.raises(sources.SourceError, match=r"rendering\.music_links"):
        sources.merge_config({"rendering": {"music_links": {"M": "u"}}}, {"rendering": {"music_links": ""}})


def test_there_is_one_config_loader():
    assert not hasattr(sources, "read_config")


def test_the_tracked_config_holds_no_owner_paths_or_links():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["paths"]["master_cv"] == "data/master_cv.json"
    assert cfg["paths"]["supplemental_experience"] == "data/supplemental_experience.json"
    assert cfg["rendering"]["music_links"] == {} and cfg["rendering"]["ai_portfolio_url"] == ""


def test_a_missing_master_cv_points_at_config_local(tmp_path):
    with pytest.raises(sources.SourceError, match="config.local.example.yaml"):
        sources.load_master_cv(tmp_path / "master_cv.json")


# --- the contact bar's job-dependent links come from the rendering config -----------------------------------------

def _cv(archetype: str = "composition"):
    master = MasterCV.model_validate(json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8")))
    master.personal_info.links["portfolio"] = "https://p.test"   # the music links go just before it
    raw = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    raw["role_archetype"] = archetype
    return master, AdaptedCV.model_validate(raw)


LINKS = RenderConfig.from_dict({"music_links": {"Music": "https://m.test/music", "Music Reel": "https://v.test/r"},
                                "ai_portfolio_url": "https://m.test/ai"})


def _rels(tmp_path, archetype: str, **kw) -> str:
    master, adapted = _cv(archetype)
    out = tmp_path / f"{archetype}.docx"
    render_docx(master, adapted, tmp_path / "missing.docx", out, **kw)
    with zipfile.ZipFile(out) as z:
        return z.read("word/_rels/document.xml.rels").decode("utf-8")


def test_music_links_and_the_ai_portfolio_come_from_the_config(tmp_path):
    master, adapted = _cv()
    text = render_markdown(master, adapted, include_music_link=True, config=LINKS)
    assert "LinkedIn · Music · Music Reel · Portfolio" in text and "AI Portfolio" not in text
    rels = _rels(tmp_path, "composition", include_music_link=True, config=LINKS)
    assert "https://m.test/music" in rels and "https://v.test/r" in rels and "https://m.test/ai" not in rels
    master, adapted = _cv(RoleArchetype.ai_ml.value)
    assert "AI Portfolio" in render_markdown(master, adapted, config=LINKS)
    assert "https://m.test/ai" in _rels(tmp_path, RoleArchetype.ai_ml.value, config=LINKS)


def test_a_null_link_setting_is_no_link_never_the_text_none(tmp_path):
    cfg = RenderConfig.from_dict({"ai_portfolio_url": None, "music_links": None})
    assert cfg.ai_portfolio_url == "" and cfg.music_links == {}
    master, adapted = _cv(RoleArchetype.ai_ml.value)
    assert "AI Portfolio" not in render_markdown(master, adapted, config=cfg)
    assert "None" not in _rels(tmp_path, RoleArchetype.ai_ml.value, config=cfg)


def test_without_configured_links_the_contact_bar_has_only_the_master_cv_links(tmp_path):
    master, adapted = _cv(RoleArchetype.ai_ml.value)
    text = render_markdown(master, adapted, include_music_link=True)
    assert "AI Portfolio" not in text and "Music" not in text
    rels = _rels(tmp_path, RoleArchetype.ai_ml.value, include_music_link=True)
    assert "m.test" not in rels and "v.test" not in rels
