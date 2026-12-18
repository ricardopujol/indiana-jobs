from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from src.job_hunt.config import load_config, resolve, vault_root

ROOT = Path(__file__).resolve().parents[2]
REPO_CONFIG = ROOT / "config" / "job_hunt" / "hunt.example.yaml"   # the real hunt.yaml is private (gitignored)


def _load():
    return load_config(REPO_CONFIG, root=ROOT)


def _write(tmp_path, mutate=None, studios=None):
    raw = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    raw["studios_file"] = str(tmp_path / "studios.yaml")
    (tmp_path / "studios.yaml").write_text(
        yaml.safe_dump({"studios": studios or [{"name": "A", "ats": "lever", "slug": "a", "track": "audio"}]}),
        encoding="utf-8",
    )
    if mutate:
        mutate(raw)
    path = tmp_path / "hunt.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def test_the_location_judge_needs_a_home_area_and_the_example_has_a_made_up_one(tmp_path):
    area = _load().page_check.home_area
    assert area.city == "Vancouver" and area.label == "British Columbia"      # matches brief.example.md
    with pytest.raises(ValueError, match="page_check.home_area"):
        load_config(_write(tmp_path, lambda raw: raw["page_check"].pop("home_area")), root=ROOT)


def test_repo_config_loads_with_both_tracks():
    cfg = _load()
    assert list(cfg.tracks) == ["audio", "ai_automation"]
    assert cfg.scoring.model in cfg.pricing
    assert (cfg.scoring.show_threshold, cfg.scoring.draft_threshold, cfg.learning.show_threshold) == (6, 6, 4)
    assert (cfg.budget.monthly_limit_usd, cfg.budget.soft_cap_usd) == (60.0, 55.0)
    # The CV automation mode merged (PR #8) and its wording is in the data (2026-11-07).
    assert cfg.drafting.automation_cv_mode_ready is True


def test_prices_are_the_verified_ones_and_cover_every_model_the_engine_uses():
    """Verified 2026-11-07 against https://platform.claude.com/docs/en/about-claude/pricing."""
    cfg = _load()
    haiku, s55, s45 = (cfg.pricing[m] for m in ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-sonnet-4-5-20250929"))
    assert (haiku.input, haiku.output) == (0.10, 0.50)
    assert (haiku.long_prompt_tokens, haiku.long_input, haiku.long_output) == (100_000, 0.50, 2.50)
    assert (s55.input, s55.output, s45.input, s45.output) == (2.0, 10.0, 3.0, 15.0)
    text = REPO_CONFIG.read_text(encoding="utf-8")
    assert "from memory" not in text and "platform.claude.com/docs/en/about-claude/pricing" in text


def test_audio_track_keeps_the_ported_filter():
    audio = _load().tracks["audio"].filter
    assert "wwise" in audio.positive_keywords and "voice actor" in audio.negative_keywords
    assert audio.match_fields == ["title", "company", "description"] and audio.whole_words is False
    assert audio.veto_fields == ["title"]


def test_ai_track_matches_titles_by_whole_word():
    ai = _load().tracks["ai_automation"].filter
    assert ai.match_fields == ["title"] and ai.whole_words is True
    assert {"ai", "automation", "n8n"} <= set(ai.positive_keywords)


def test_studios_cover_four_ats_and_both_tracks_and_feeds_exist():
    cfg = _load()
    assert {s.ats for s in cfg.studios} == {"greenhouse", "lever", "ashby", "workable"}
    assert {s.track for s in cfg.studios} == {"audio", "ai_automation"}
    assert {f.kind for f in cfg.feeds} == {"remoteok", "wwr_rss"}
    assert cfg.blocked_domains == ["learn4good.com"]


def test_brief_states_the_junior_rule_and_both_edge_archetypes():
    brief = resolve(ROOT, _load().scoring.brief_file).read_text(encoding="utf-8")
    for phrase in ("I wouldn't accept junior jobs", "Unreal", "- other:", "- none:", "Based in"):
        assert phrase in brief, phrase


def _sections(text):
    parts = {}
    current = "top"
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
        parts[current] = parts.get(current, "") + line + "\n"
    return parts


def test_fmod_and_unreal_are_not_the_personas_skills_but_fmod_postings_are_still_scored():
    """The example persona has neither FMOD nor Unreal. FMOD stays an audio keyword for the pre-filter."""
    cfg = _load()
    brief = _sections(resolve(ROOT, cfg.scoring.brief_file).read_text(encoding="utf-8"))
    assert cfg.scoring.always_show == ["Wwise", "Unity", "composition"]
    for name in ("Who I am", "Always show", "Tools to report in tools_hit"):
        assert "FMOD" not in brief[name], name
    for name in ("Who I am", "Always show", "Tools to report in tools_hit"):
        assert "Unreal" not in brief[name], name
    assert "Wwise" in brief["Who I am"] and "Wwise, Unity, composition" in brief["Always show"]
    assert "Unreal" in brief["Seniority and the junior rule"]  # the junior-rule exception is the only place
    prompt = resolve(ROOT, cfg.scoring.prompt_file).read_text(encoding="utf-8")
    assert "fmod" not in prompt.lower()
    assert "fmod" in cfg.tracks["audio"].filter.positive_keywords  # an FMOD posting is still an audio posting


def test_vault_paths_resolve_against_the_vault_root(tmp_path):
    cfg = load_config(_write(tmp_path, lambda raw: raw["vault"].update(root=str(tmp_path / "vault"))), root=ROOT)
    vault = resolve(ROOT, cfg.vault.root)
    assert resolve(vault, cfg.vault.notes_dir) == tmp_path / "vault" / "Job Hunt"


def test_vault_root_env_override_wins_when_set(tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_HUNT_VAULT_ROOT", f"  {tmp_path / 'elsewhere'}  ")
    assert vault_root(_load(), ROOT) == tmp_path / "elsewhere"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_vault_root_without_a_usable_env_uses_the_config(value, monkeypatch):
    if value is None:
        monkeypatch.delenv("JOB_HUNT_VAULT_ROOT", raising=False)
    else:
        monkeypatch.setenv("JOB_HUNT_VAULT_ROOT", value)
    cfg = _load()
    assert vault_root(cfg, ROOT) == resolve(ROOT, cfg.vault.root)


def test_resolve_keeps_absolute_paths(tmp_path):
    assert resolve(ROOT, tmp_path) == tmp_path
    assert resolve(ROOT, "state/x.db") == ROOT / "state" / "x.db"


@pytest.mark.parametrize("mutate", [
    lambda raw: raw.update(note_tags=["job-hunt", "career"]),
    lambda raw: raw["budget"].update(soft_cap_usd=70.0),
    lambda raw: raw["scoring"].update(model="claude-unknown"),
    lambda raw: raw.update(tracks={}),
    lambda raw: raw["feeds"].append({"name": "X", "kind": "remoteok", "url": "https://x.test", "track": "nope"}),
    lambda raw: raw["drafting"].update(track_adapt_options={"audio": {"pdf": "yes"}}),
    lambda raw: raw["drafting"].update(track_adapt_options={"nope": {"title": "X"}}),
    lambda raw: raw.update(timezone="Mars/Olympus"),
])
def test_invalid_configs_are_rejected(tmp_path, mutate):
    with pytest.raises(ValidationError):
        load_config(_write(tmp_path, mutate), root=ROOT)


def test_unknown_ats_or_track_in_studios_is_rejected(tmp_path):
    with pytest.raises(ValidationError):
        load_config(_write(tmp_path, studios=[{"name": "A", "ats": "taleo", "slug": "a"}]), root=ROOT)
    with pytest.raises(ValueError, match="track"):
        load_config(_write(tmp_path, studios=[{"name": "A", "ats": "lever", "slug": "a", "track": "nope"}]), root=ROOT)


@pytest.mark.parametrize("slug", ["a/b", "a b", "a?x=1", "a#f", "..", "a/../b", "", "a@evil.test", "café", "a\nb"])
def test_a_studio_slug_must_be_a_plain_identifier(tmp_path, slug):
    """Miguel Y7: the slug is interpolated into a URL; a typo should be a config error, not a strange request."""
    with pytest.raises(ValidationError):
        load_config(_write(tmp_path, studios=[{"name": "A", "ats": "lever", "slug": slug}]), root=ROOT)


@pytest.mark.parametrize("slug", ["riotgames", "devoted-studios-1", "a.b_c-D9"])
def test_ordinary_slugs_are_fine(tmp_path, slug):
    assert load_config(_write(tmp_path, studios=[{"name": "A", "ats": "lever", "slug": slug}]), root=ROOT).studios


def test_duplicate_studio_is_rejected(tmp_path):
    dup = [{"name": "A", "ats": "lever", "slug": "a"}, {"name": "A2", "ats": "lever", "slug": "A"}]
    with pytest.raises(ValueError, match="twice"):
        load_config(_write(tmp_path, studios=dup), root=ROOT)


# --- upwork: the rate floors, the penalty and the proposal model ----------------------------------------------

FIXTURE_CONFIG = ROOT / "tests" / "fixtures" / "job_hunt" / "hunt.yaml"


def test_the_example_upwork_settings():
    up = _load().upwork
    assert up.rate_floor_usd == {"audio": 45, "ai_automation": 25}   # made-up example floors
    assert up.below_floor_penalty == 2
    assert up.proposal_model == "claude-sonnet-5-5" and up.proposal_model in _load().pricing


def test_the_fixture_hunt_yaml_mirrors_the_shipped_upwork_settings():
    shipped = _load().upwork.model_dump()
    fixture = load_config(FIXTURE_CONFIG, root=ROOT).upwork.model_dump()
    assert fixture == shipped


@pytest.mark.parametrize("change", [
    {"rate_floor_usd": {"nope": 10}},               # not a track
    {"rate_floor_usd": {"audio": -1}},
    {"below_floor_penalty": -1},
    {"below_floor_penalty": 11},
    {"unknown_key": 1},
])
def test_bad_upwork_settings_are_refused(tmp_path, change):
    path = _write(tmp_path, lambda raw: raw["upwork"].update(change))
    with pytest.raises((ValidationError, ValueError)):
        load_config(path, root=ROOT)


def test_a_floor_of_zero_is_allowed_and_upwork_may_be_left_out(tmp_path):
    cfg = load_config(_write(tmp_path, lambda raw: raw["upwork"].update(rate_floor_usd={"audio": 0})), root=ROOT)
    assert cfg.upwork.rate_floor_usd == {"audio": 0}
    cfg = load_config(_write(tmp_path, lambda raw: raw.pop("upwork")), root=ROOT)
    assert cfg.upwork.rate_floor_usd == {} and cfg.upwork.below_floor_penalty == 2


# --- telegram buttons and the cover letter ---------------------------------------------------------------------

def test_the_shipped_telegram_and_cover_letter_settings():
    cfg = _load()
    assert (cfg.telegram.button_min_score, cfg.telegram.max_match_messages) == (4, 10)
    assert cfg.cover_letter.model == "claude-sonnet-5-5" and cfg.cover_letter.model in cfg.pricing
    assert cfg.cover_letter.prompt_file == "src/prompts/cover_letter.md"


def test_the_fixture_hunt_yaml_mirrors_the_telegram_and_cover_letter_settings():
    shipped, fixture = _load(), load_config(FIXTURE_CONFIG, root=ROOT)
    assert fixture.telegram.model_dump() == shipped.telegram.model_dump()
    assert fixture.cover_letter.model_dump() == shipped.cover_letter.model_dump()


@pytest.mark.parametrize("section,change", [
    ("telegram", {"button_min_score": 11}), ("telegram", {"button_min_score": -1}),
    ("telegram", {"max_match_messages": -1}), ("telegram", {"unknown_key": 1}),
    ("cover_letter", {"max_tokens": 0}), ("cover_letter", {"unknown_key": 1}),
])
def test_bad_telegram_or_cover_letter_settings_are_refused(tmp_path, section, change):
    with pytest.raises((ValidationError, ValueError)):
        load_config(_write(tmp_path, lambda raw: raw.setdefault(section, {}).update(change)), root=ROOT)


def test_both_sections_may_be_left_out(tmp_path):
    def drop(raw):
        raw.pop("telegram", None)
        raw.pop("cover_letter", None)

    cfg = load_config(_write(tmp_path, drop), root=ROOT)
    assert cfg.telegram.button_min_score == 6 and cfg.telegram.max_match_messages == 10
