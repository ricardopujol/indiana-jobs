"""cv_edit: the editable view of a draft's adapted.json and the edits that come back from a form."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from docx import Document
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from src import cv_edit, rerender
from src.renderer import ensure_default_template
from src.schema import AdaptedCV, MasterCV, SupplementalExperience, _slug

FIXTURES = Path(__file__).parent / "fixtures"
STEM = "Jamie Rivera - Acme - Sound Designer"
LOCK = "Game audio implementer with 6 years shipping interactive titles across PC, console, and VR."

# The fixture's ids, in master order.
STORM = ["pixelpond_studios_stormcaller_001", "pixelpond_studios_stormcaller_002", "pixelpond_studios_stormcaller_003"]
TIDE = ["cieloluz_games_tideglass_001", "cieloluz_games_tideglass_002"]
DRIFT_DIRECT = ["driftwood_audio_001", "driftwood_audio_002", "driftwood_audio_003"]
DRIFT_P0 = ["driftwood_audio_night_shift_001", "driftwood_audio_night_shift_002"]
DRIFT_P1 = ["driftwood_audio_loops_001"]
REWRITE_DIRECT = "Recorded foley for six award-winning short films."
REWRITE_LOOPS = "Built a bigger loop library."


def _master() -> dict:
    """The sample master plus a third company that has direct bullets and two projects."""
    m = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    m["work_experience"][1]["transferable_bullets"] = ["Shipped audio for a VR title."]
    m["work_experience"].append({
        "company": "Driftwood Audio",
        "role": "Audio Engineer",
        "start_date": "2016-01",
        "end_date": "2018-12",
        "is_current": False,
        "responsibilities": ["Recorded foley for six short films.", "Mixed podcast episodes.", "Maintained the studio."],
        "projects": [
            {"title": "Night Shift", "responsibilities": ["Mixed the night shift radio drama.", "Cut dialogue for the pilot."]},
            {"title": "Loops", "responsibilities": ["Built a loop library."]},
        ],
    })
    return m


def _supplemental() -> dict:
    return {"credits": [
        {"title": "Credit A", "role": "Composer", "year": 2020},
        {"title": "Credit B", "role": "Mixer", "year": 2021},
    ], "ai_projects": []}


def _adapted_dict() -> dict:
    a = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    a["selected_credits_in_order"] = [1]
    a["experience_order"].append({
        "company_index": 2,
        "projects_in_order": [{"project_index": 1, "responsibility_ids_in_order": DRIFT_P1,
                               "responsibility_rewrites": {DRIFT_P1[0]: REWRITE_LOOPS}}],
        "direct_responsibility_ids_in_order": [DRIFT_DIRECT[2], DRIFT_DIRECT[0]],
        "direct_responsibility_rewrites": {DRIFT_DIRECT[0]: REWRITE_DIRECT},
    })
    return a


def _wrapper(master: dict, adapted: dict, supplemental: dict | None, stem: str = STEM) -> dict:
    return {
        "schema": 1,
        "adapted": AdaptedCV.model_validate(adapted).model_dump(mode="json"),
        "master": MasterCV.model_validate(master).model_dump(mode="json"),
        "supplemental": SupplementalExperience.model_validate(supplemental).model_dump(mode="json") if supplemental else None,
        "render": {"role_title": None, "include_music_link": False, "file_stem": stem, "docx": f"{stem}.docx",
                   "language": "en", "archetype": "implementation"},
    }


def _write_wrapper(folder: Path, data: dict) -> None:
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    (folder / "adapted.json").write_text(text, encoding="utf-8")
    (folder / ".adapted.rendered.json").write_text(text, encoding="utf-8")


def _write(folder: Path, master: dict, adapted: dict, supplemental: dict | None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    _write_wrapper(folder, _wrapper(master, adapted, supplemental))
    return folder


@pytest.fixture
def folder(tmp_path) -> Path:
    return _write(tmp_path / "job", _master(), _adapted_dict(), _supplemental())


@pytest.fixture
def render_env(monkeypatch, tmp_path):
    """Point rerender at a real (default) template and a config with no policy."""
    from src import sources

    template = tmp_path / "tpl" / "default.docx"
    ensure_default_template(template)
    config = {"paths": {"template": str(template)}, "content_policy": {"banned_phrases": []}}
    monkeypatch.setattr(sources, "load_config", lambda: config)
    monkeypatch.setattr(sources, "project_root", lambda: tmp_path)
    monkeypatch.setattr(rerender, "find_soffice", lambda: None)  # no PDF in tests; restore_version asks for one
    return config


def _docx_text(path: Path) -> str:
    doc = Document(str(path))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def _read(folder: Path) -> dict:
    return json.loads((folder / "adapted.json").read_text(encoding="utf-8"))


def _bullets(view: dict, company: int, project: int | None = None) -> list[dict]:
    c = next(c for c in view["companies"] if c["index"] == company)
    if project is None:
        return c["bullets"]
    return next(p for p in c["projects"] if p["index"] == project)["bullets"]


def _company(view: dict, index: int) -> dict:
    return next(c for c in view["companies"] if c["index"] == index)


def _skill(view: dict, key: str) -> dict:
    return next(s for s in view["skills"] if s["key"] == key)


def _norm(a: AdaptedCV, master: dict) -> dict:
    """The adapted content as a render sees it, with blank rewrites and empty hidden picks dropped
    and hidden picks in index order."""
    m = MasterCV.model_validate(master)
    d = a.model_dump(mode="json")

    def rw(x: dict) -> dict:
        return {k: v for k, v in x.items() if v.strip()}

    def proj(p: dict) -> dict:
        return {**p, "responsibility_rewrites": rw(p["responsibility_rewrites"])}

    def entry(e: dict) -> dict:
        hidden = [proj(p) for p in e.get("hidden_projects", [])]
        hidden = [p for p in hidden if p["responsibility_ids_in_order"] or p["responsibility_rewrites"]]
        return {**e, "direct_responsibility_rewrites": rw(e["direct_responsibility_rewrites"]),
                "projects_in_order": [proj(p) for p in e["projects_in_order"]],
                "hidden_projects": sorted(hidden, key=lambda p: p["project_index"])}

    def nonempty(e: dict) -> bool:
        return bool(e["direct_responsibility_ids_in_order"] or e["direct_responsibility_rewrites"]
                    or e["projects_in_order"] or e["hidden_projects"])

    d["experience_order"] = [entry(e) for e in d["experience_order"]]
    d["hidden_companies"] = sorted([e for e in map(entry, d.get("hidden_companies", [])) if nonempty(e)],
                                   key=lambda e: e["company_index"])
    rows, shown = [], set()
    for key in d["technical_skills_order"]:
        items = d["technical_skills_items_order"].get(key) or [
            i for i in m.technical_skills.get(key, []) if i not in d["hidden_skills"]]
        if items and key not in shown:
            rows.append([key, items])
            shown.add(key)
    d["skills_rows"] = rows
    d["leftover_items"] = {k: v for k, v in d["technical_skills_items_order"].items() if k not in shown and v}
    del d["technical_skills_order"], d["technical_skills_items_order"]
    return d


# --- editable_view -----------------------------------------------------------------------


def test_view_has_the_documented_shape(folder):
    v = cv_edit.editable_view(folder)
    assert set(v) == {"revision", "summary", "companies", "skills", "soft_skills", "credits", "versions"}
    assert isinstance(v["revision"], str) and len(v["revision"]) == 64
    assert [c["index"] for c in v["companies"]] == [0, 1, 2]
    assert [c["name"] for c in v["companies"]] == ["Pixelpond Studios", "Cieloluz Games", "Driftwood Audio"]
    json.dumps(v)  # JSON-ready


def test_view_revision_is_the_sha256_of_adapted_json(folder):
    import hashlib

    assert cv_edit.editable_view(folder)["revision"] == hashlib.sha256((folder / "adapted.json").read_bytes()).hexdigest()


def test_view_lists_shown_bullets_in_adapted_order_then_dropped_ones_in_master_order(folder):
    v = cv_edit.editable_view(folder)
    b = _bullets(v, 0, 0)
    assert [x["id"] for x in b] == [STORM[1], STORM[0], STORM[2]]
    assert all(x["shown"] for x in b)
    d = _bullets(v, 2)  # direct bullets of Driftwood: 003, 001 shown, 002 dropped
    assert [(x["id"], x["shown"]) for x in d] == [(DRIFT_DIRECT[2], True), (DRIFT_DIRECT[0], True), (DRIFT_DIRECT[1], False)]


def test_view_text_is_the_rewrite_and_master_text_is_the_original(folder):
    v = cv_edit.editable_view(folder)
    first = _bullets(v, 2)[1]
    assert first["text"] == REWRITE_DIRECT
    assert first["master_text"] == "Recorded foley for six short films."
    plain = _bullets(v, 2)[0]
    assert plain["text"] == plain["master_text"]


def test_view_lists_dropped_projects_after_shown_ones(folder):
    v = cv_edit.editable_view(folder)
    projects = _company(v, 2)["projects"]
    assert [(p["index"], p["name"], p["shown"]) for p in projects] == [(1, "Loops", True), (0, "Night Shift", False)]
    assert [(b["id"], b["shown"]) for b in projects[1]["bullets"]] == [(i, False) for i in DRIFT_P0]


def test_view_lists_a_company_the_adapter_dropped(tmp_path):
    a = _adapted_dict()
    a["experience_order"] = a["experience_order"][:1]
    v = cv_edit.editable_view(_write(tmp_path / "j", _master(), a, None))
    assert [(c["index"], c["shown"]) for c in v["companies"]] == [(0, True), (1, False), (2, False)]
    assert [b["shown"] for b in _bullets(v, 1, 0)] == [False, False]


def test_view_reads_the_master_snapshot_not_todays_vault(folder):
    data = _read(folder)
    data["master"]["work_experience"][1]["projects"][0]["responsibilities"][0]["text"] = "Snapshot text."
    (folder / "adapted.json").write_text(json.dumps(data), encoding="utf-8")
    assert _bullets(cv_edit.editable_view(folder), 1, 0)[0]["master_text"] == "Snapshot text."


def test_view_marks_the_locked_sentence_in_the_summary(folder):
    s = cv_edit.editable_view(folder)["summary"]
    assert s["locked_sentence"] == LOCK and s["locked_intact"] is True
    assert s["text"].startswith(LOCK)
    assert [(p["locked"], p["text"]) for p in s["parts"]] == [(True, LOCK), (False, s["text"][len(LOCK):])]
    assert "".join(p["text"] for p in s["parts"]) == s["text"]


def test_view_summary_without_the_locked_sentence_is_one_free_part_and_not_intact(tmp_path):
    a = _adapted_dict()
    a["summary_text"] = "A summary that says nothing about time."
    s = cv_edit.editable_view(_write(tmp_path / "j", _master(), a, None))["summary"]
    assert s["parts"] == [{"text": "A summary that says nothing about time.", "locked": False}]
    assert s["locked_intact"] is False


def test_view_locked_intact_is_false_when_the_sentence_is_altered_or_twice_and_none_without_a_lock(tmp_path):
    a = _adapted_dict()
    a["summary_text"] = LOCK.replace("6 years", "16 years") + " More."
    assert cv_edit.editable_view(_write(tmp_path / "a", _master(), a, None))["summary"]["locked_intact"] is False
    a["summary_text"] = f"{LOCK} Middle. {LOCK}"
    assert cv_edit.editable_view(_write(tmp_path / "b", _master(), a, None))["summary"]["locked_intact"] is False
    m = _master()
    m["professional_summary"]["locked_sentence"] = {"en": LOCK}
    a["language"], a["summary_text"] = "es", "Un resumen sin fechas."
    s = cv_edit.editable_view(_write(tmp_path / "c", m, a, None))["summary"]
    assert s["locked_sentence"] is None and s["locked_intact"] is None


def test_view_skills_list_every_category_and_item_hidden_ones_flagged(folder):
    v = cv_edit.editable_view(folder)
    assert [s["key"] for s in v["skills"]] == ["scripting", "audio_middleware", "engines", "spatial_audio"]
    assert v["skills"][1] == {"key": "audio_middleware", "label": "AUDIO MIDDLEWARE", "shown": True,
                              "items": [{"name": "Wwise", "shown": True}, {"name": "FMOD Studio", "shown": True}]}


def test_view_skills_show_hidden_categories_and_items_after_the_shown_ones(tmp_path):
    a = _adapted_dict()
    a["technical_skills_order"] = ["engines", "scripting"]
    a["technical_skills_items_order"] = {"engines": ["Unity"], "scripting": ["Lua", "Python"]}
    v = cv_edit.editable_view(_write(tmp_path / "j", _master(), a, None))
    assert [(s["key"], s["shown"]) for s in v["skills"]] == [
        ("engines", True), ("scripting", True), ("audio_middleware", False), ("spatial_audio", False)]
    assert _skill(v, "engines")["items"] == [{"name": "Unity", "shown": True}, {"name": "Unreal Engine 5", "shown": False}]
    assert [i["shown"] for i in _skill(v, "audio_middleware")["items"]] == [False, False]
    assert [i["name"] for i in _skill(v, "scripting")["items"]] == ["Lua", "Python", "C#"]


def test_view_skills_fall_back_to_the_master_minus_hidden_skills(tmp_path):
    a = _adapted_dict()
    a["technical_skills_order"], a["technical_skills_items_order"] = ["scripting"], {}
    a["hidden_skills"] = ["C#"]
    v = cv_edit.editable_view(_write(tmp_path / "j", _master(), a, None))
    assert _skill(v, "scripting")["items"] == [
        {"name": "Python", "shown": True}, {"name": "Lua", "shown": True}, {"name": "C#", "shown": False}]


def test_view_skills_include_an_automation_groups_left_out_items(tmp_path):
    a = _adapted_dict()
    a["technical_skills_order"] = ["automation", "engines"]
    a["technical_skills_items_order"] = {"automation": ["Python"], "engines": ["Unity", "Unreal Engine 5"]}
    a["skill_groups"] = {"automation": ["Python", "C#", "Lua"]}
    a["skill_labels"] = {"automation": "Automation tools"}
    v = cv_edit.editable_view(_write(tmp_path / "j", _master(), a, None))
    group = _skill(v, "automation")
    assert group["label"] == "AUTOMATION TOOLS" and group["shown"] is True
    assert group["items"] == [{"name": "Python", "shown": True}, {"name": "C#", "shown": False}, {"name": "Lua", "shown": False}]


def test_view_soft_skills_and_credits(folder):
    v = cv_edit.editable_view(folder)
    assert [(s["index"], s["shown"]) for s in v["soft_skills"]] == [(1, True), (0, True), (2, False)]
    assert [(c["index"], c["title"], c["shown"]) for c in v["credits"]] == [(1, "Credit B", True), (0, "Credit A", False)]


def test_view_versions_lists_numbers_and_mtimes(folder):
    assert cv_edit.editable_view(folder)["versions"] == []
    vdir = folder / ".versions"
    vdir.mkdir()
    (vdir / "adapted.1.json").write_text("{}", encoding="utf-8")
    (vdir / "adapted.3.json").write_text("{}", encoding="utf-8")
    (vdir / "adapted.x.json").write_text("{}", encoding="utf-8")
    (vdir / "adapted.٣.json").write_text("{}", encoding="utf-8")   # a non-ASCII digit isn't a version
    os.utime(vdir / "adapted.3.json", (1_700_000_000, 1_700_000_000))
    vs = cv_edit.editable_view(folder)["versions"]
    assert [v["n"] for v in vs] == [3, 1]  # newest first
    assert vs[0]["modified"] == "2023-11-14T22:13:20+00:00"


def test_view_of_defaults_versions_to_none(folder):
    assert cv_edit.view_of(rerender.load_saved(folder))["versions"] == []


def test_has_editable(folder, tmp_path):
    assert cv_edit.has_editable(folder) is True
    assert cv_edit.has_editable(tmp_path / "nothing-here") is False
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cv_edit.has_editable(empty) is False
    (empty / "adapted.json").write_text("not json", encoding="utf-8")
    assert cv_edit.has_editable(empty) is False
    (empty / "adapted.json").write_text(json.dumps({"schema": 2, "adapted": {}, "master": {}}), encoding="utf-8")
    assert cv_edit.has_editable(empty) is False
    (empty / "adapted.json").write_text(json.dumps({"schema": 1, "adapted": {}}), encoding="utf-8")
    assert cv_edit.has_editable(empty) is False
    (empty / "adapted.json").unlink()
    (empty / "adapted.json").mkdir()
    assert cv_edit.has_editable(empty) is False


def test_view_of_a_folder_without_adapted_json_raises_not_found(tmp_path):
    (tmp_path / "x").mkdir()
    with pytest.raises(rerender.NotFound):
        cv_edit.editable_view(tmp_path / "x")


# --- apply_edits: what each edit does ----------------------------------------------------


def _apply(folder, mutate) -> AdaptedCV:
    v = cv_edit.editable_view(folder)
    mutate(v)
    return cv_edit.apply_edits(folder, v)


def test_unedited_view_applies_to_the_same_content(folder):
    before = rerender.load_saved(folder).adapted
    after = cv_edit.apply_edits(folder, cv_edit.editable_view(folder))
    assert _norm(after, _master()) == _norm(before, _master())


def test_reorder_bullets(folder):
    def m(v):
        b = _bullets(v, 0, 0)
        b[0], b[2] = b[2], b[0]
    a = _apply(folder, m)
    assert a.experience_order[0].projects_in_order[0].responsibility_ids_in_order == [STORM[2], STORM[0], STORM[1]]


def test_hide_a_bullet_drops_it_from_the_list_and_keeps_its_rewrite(folder):
    a = _apply(folder, lambda v: _bullets(v, 2)[1].update(shown=False))
    e = a.experience_order[2]
    assert e.direct_responsibility_ids_in_order == [DRIFT_DIRECT[2]]
    assert e.direct_responsibility_rewrites == {DRIFT_DIRECT[0]: REWRITE_DIRECT}


def test_a_rewrite_on_a_bullet_page_fit_trimmed_survives_any_apply(tmp_path):
    """page_fit pops the id from the list and leaves its rewrite; an edit elsewhere mustn't lose it."""
    a = _adapted_dict()
    a["experience_order"][0]["projects_in_order"][0]["responsibility_ids_in_order"] = [STORM[0], STORM[1]]
    a["experience_order"][0]["projects_in_order"][0]["responsibility_rewrites"] = {STORM[2]: "Tailored text."}
    f = _write(tmp_path / "j", _master(), a, None)
    v = cv_edit.editable_view(f)
    assert _bullets(v, 0, 0)[2] == {"id": STORM[2], "text": "Tailored text.", "master_text": _master()["work_experience"][0]["projects"][0]["responsibilities"][2], "shown": False}
    v["summary"]["text"] = "Only the summary changed."
    out = cv_edit.apply_edits(f, v)
    assert out.experience_order[0].projects_in_order[0].responsibility_rewrites == {STORM[2]: "Tailored text."}
    assert out.experience_order[0].projects_in_order[0].responsibility_ids_in_order == [STORM[0], STORM[1]]
    # bringing it back later restores the tailored text
    v2 = cv_edit.editable_view(_write(tmp_path / "k", _master(), json.loads(out.model_dump_json()), None))
    _bullets(v2, 0, 0)[2]["shown"] = True
    back = cv_edit.apply_edits(tmp_path / "k", v2)
    assert back.experience_order[0].projects_in_order[0].responsibility_ids_in_order[-1] == STORM[2]
    assert back.experience_order[0].projects_in_order[0].responsibility_rewrites == {STORM[2]: "Tailored text."}


def test_bring_back_a_dropped_bullet_in_its_list_position(folder):
    def m(v):
        b = _bullets(v, 2)
        b[2]["shown"] = True          # DRIFT_DIRECT[1], listed last
        b.insert(0, b.pop(2))         # moved to the top
    a = _apply(folder, m)
    assert a.experience_order[2].direct_responsibility_ids_in_order == [DRIFT_DIRECT[1], DRIFT_DIRECT[2], DRIFT_DIRECT[0]]


def test_rewrite_a_bullet(folder):
    a = _apply(folder, lambda v: _bullets(v, 1, 0)[0].update(text="A sharper bullet."))
    assert a.experience_order[1].projects_in_order[0].responsibility_rewrites == {TIDE[0]: "A sharper bullet."}


def test_reverting_a_rewrite_to_the_master_text_removes_it(folder):
    def m(v):
        b = _bullets(v, 2)[1]
        b["text"] = b["master_text"]
        p = _bullets(v, 2, 1)[0]
        p["text"] = p["master_text"]
    a = _apply(folder, m)
    e = a.experience_order[2]
    assert e.direct_responsibility_rewrites == {} and e.projects_in_order[0].responsibility_rewrites == {}


def test_text_is_trimmed_and_whitespace_only_difference_is_no_rewrite(folder):
    def m(v):
        b = _bullets(v, 1, 0)
        b[0]["text"] = "  " + b[0]["master_text"] + "\n"
        b[1]["text"] = "  Trimmed.  "
    a = _apply(folder, m)
    assert a.experience_order[1].projects_in_order[0].responsibility_rewrites == {TIDE[1]: "Trimmed."}


def test_new_line_endings_are_normalised_to_newline(folder):
    a = _apply(folder, lambda v: _bullets(v, 1, 0)[0].update(text="one\r\ntwo\rthree\u0085four"))
    assert a.experience_order[1].projects_in_order[0].responsibility_rewrites == {TIDE[0]: "one\ntwo\nthree\nfour"}


def test_a_stored_empty_rewrite_counts_as_no_rewrite(tmp_path):
    a = _adapted_dict()
    a["experience_order"][1]["projects_in_order"][0]["responsibility_rewrites"] = {TIDE[0]: "", TIDE[1]: "   "}
    f = _write(tmp_path / "j", _master(), a, None)
    v = cv_edit.editable_view(f)
    assert all(b["text"] == b["master_text"] for b in _bullets(v, 1, 0))
    out = cv_edit.apply_edits(f, v)
    assert out.experience_order[1].projects_in_order[0].responsibility_rewrites == {}


def test_hide_a_project_and_a_company_keeps_their_picks_for_showing_them_again(folder):
    def hide(v):
        _company(v, 2)["projects"][0]["shown"] = False        # Loops
        _company(v, 1)["shown"] = False
    a = _apply(folder, hide)
    assert [e.company_index for e in a.experience_order] == [0, 2]
    assert a.experience_order[1].projects_in_order == []
    assert [(p.project_index, p.responsibility_rewrites) for p in a.experience_order[1].hidden_projects] == [
        (1, {DRIFT_P1[0]: REWRITE_LOOPS})]
    assert [(e.company_index, e.projects_in_order[0].responsibility_ids_in_order) for e in a.hidden_companies] == [(1, TIDE)]


def test_a_hidden_company_and_project_show_their_picks_in_the_view_and_come_back_whole(tmp_path):
    f = _write(tmp_path / "j", _master(), _adapted_dict(), _supplemental())
    def hide(v):
        _company(v, 2)["shown"] = False
        _company(v, 2)["projects"][0]["shown"] = False
    hidden = _apply(f, hide)
    f2 = _write(tmp_path / "k", _master(), json.loads(hidden.model_dump_json()), _supplemental())
    v = cv_edit.editable_view(f2)
    c2 = _company(v, 2)
    assert c2["shown"] is False and [(b["id"], b["shown"], b["text"]) for b in c2["bullets"]][:2] == [
        (DRIFT_DIRECT[2], True, "Maintained the studio."), (DRIFT_DIRECT[0], True, REWRITE_DIRECT)]
    assert [(p["index"], p["shown"], [b["shown"] for b in p["bullets"]]) for p in c2["projects"]] == [
        (0, False, [False, False]), (1, False, [True])]
    c2["shown"] = True
    c2["projects"][1]["shown"] = True
    back = cv_edit.apply_edits(f2, v)
    original = _adapted_dict()["experience_order"][2]
    got = next(e for e in back.experience_order if e.company_index == 2)
    assert got.direct_responsibility_ids_in_order == original["direct_responsibility_ids_in_order"]
    assert got.direct_responsibility_rewrites == original["direct_responsibility_rewrites"]
    assert got.projects_in_order[0].responsibility_rewrites == original["projects_in_order"][0]["responsibility_rewrites"]
    assert back.hidden_companies == []


def test_hiding_then_showing_a_company_round_trips_through_a_real_render(folder, render_env):
    v = cv_edit.editable_view(folder)
    _company(v, 2)["shown"] = False
    rerender.rerender(folder, cv_edit.apply_edits(folder, v), pdf=False)
    text = _docx_text(folder / f"{STEM}.docx")
    assert REWRITE_DIRECT not in text and REWRITE_LOOPS not in text
    v = cv_edit.editable_view(folder)
    assert _company(v, 2)["shown"] is False
    _company(v, 2)["shown"] = True
    rerender.rerender(folder, cv_edit.apply_edits(folder, v), pdf=False)
    text = _docx_text(folder / f"{STEM}.docx")
    assert REWRITE_DIRECT in text and REWRITE_LOOPS in text


def test_hiding_then_showing_a_project_round_trips_through_a_real_render(folder, render_env):
    def loops(v):
        return next(p for p in _company(v, 2)["projects"] if p["index"] == 1)

    v = cv_edit.editable_view(folder)
    loops(v)["shown"] = False
    rerender.rerender(folder, cv_edit.apply_edits(folder, v), pdf=False)
    assert REWRITE_LOOPS not in _docx_text(folder / f"{STEM}.docx")
    v = cv_edit.editable_view(folder)
    loops(v)["shown"] = True
    rerender.rerender(folder, cv_edit.apply_edits(folder, v), pdf=False)
    assert REWRITE_LOOPS in _docx_text(folder / f"{STEM}.docx")


def test_a_project_brought_back_that_never_had_picks_has_no_bullets_until_they_are_shown(folder):
    def m(v):
        p = _company(v, 2)["projects"][1]    # Night Shift, hidden with no picks
        p["shown"] = True
        p["bullets"][0]["shown"] = True
    a = _apply(folder, m)
    assert [(p.project_index, p.responsibility_ids_in_order) for p in a.experience_order[2].projects_in_order] == [
        (1, DRIFT_P1), (0, [DRIFT_P0[0]])]


def test_reorder_companies(folder):
    def m(v):
        v["companies"][0], v["companies"][1] = v["companies"][1], v["companies"][0]
    assert [e.company_index for e in _apply(folder, m).experience_order] == [1, 0, 2]


def test_transferable_company_only_toggles_and_stays_empty(tmp_path):
    a = _adapted_dict()
    a["transferable_companies"] = [1]
    a["experience_order"][1] = {"company_index": 1}
    f = _write(tmp_path / "j", _master(), a, None)
    v = cv_edit.editable_view(f)
    c = _company(v, 1)
    assert c["transferable"] is True and c["bullets"] == [] and c["projects"] == [] and c["shown"] is True
    out = cv_edit.apply_edits(f, v)
    assert [e.company_index for e in out.experience_order] == [0, 1, 2]
    assert out.experience_order[1] == AdaptedCV.model_validate(a).experience_order[1]
    assert out.transferable_companies == [1]
    c["shown"] = False
    assert [e.company_index for e in cv_edit.apply_edits(f, v).experience_order] == [0, 2]
    # junk sent for a transferable company's lists is ignored: there's nothing to edit
    c["shown"] = True
    c["bullets"] = [{"id": "nope", "text": "x", "shown": True}]
    out = cv_edit.apply_edits(f, v)
    assert out.experience_order[1].direct_responsibility_ids_in_order == []
    assert cv_edit.editable_view(_write(tmp_path / "k", _master(), json.loads(out.model_dump_json()), None)) is not None


def test_skills_reorder_categories_and_items(folder):
    def m(v):
        v["skills"].reverse()
        v["skills"][0]["items"].reverse()
    a = _apply(folder, m)
    assert a.technical_skills_order == ["spatial_audio", "engines", "audio_middleware", "scripting"]
    assert a.technical_skills_items_order["spatial_audio"] == ["Resonance Audio", "Ambisonics", "Wwise Spatial Audio"]


def test_removing_a_skill_and_bringing_it_back(folder):
    a = _apply(folder, lambda v: _skill(v, "scripting")["items"][2].update(shown=False))
    assert a.technical_skills_items_order["scripting"] == ["Python", "C#"]
    f2 = _write(folder.parent / "k", _master(), json.loads(a.model_dump_json()), _supplemental())
    v = cv_edit.editable_view(f2)
    assert _skill(v, "scripting")["items"][2] == {"name": "Lua", "shown": False}
    _skill(v, "scripting")["items"][2]["shown"] = True
    assert cv_edit.apply_edits(f2, v).technical_skills_items_order["scripting"] == ["Python", "C#", "Lua"]


def test_a_category_with_no_shown_items_is_dropped_and_can_come_back(folder):
    def m(v):
        for i in _skill(v, "scripting")["items"]:
            i["shown"] = False
    a = _apply(folder, m)
    assert "scripting" not in a.technical_skills_order and "scripting" not in a.technical_skills_items_order
    f2 = _write(folder.parent / "k", _master(), json.loads(a.model_dump_json()), _supplemental())
    v = cv_edit.editable_view(f2)
    s = _skill(v, "scripting")
    assert s["shown"] is False and [i["shown"] for i in s["items"]] == [False, False, False]
    s["shown"] = True
    s["items"][0]["shown"] = True
    back = cv_edit.apply_edits(f2, v)
    assert back.technical_skills_order[-1] == "scripting" and back.technical_skills_items_order["scripting"] == ["Python"]


def test_a_hidden_category_keeps_its_items_for_showing_it_again(folder):
    def m(v):
        _skill(v, "scripting")["items"].reverse()
        _skill(v, "scripting")["shown"] = False
    a = _apply(folder, m)
    assert "scripting" not in a.technical_skills_order and a.technical_skills_items_order["scripting"] == ["Lua", "C#", "Python"]
    f2 = _write(folder.parent / "k", _master(), json.loads(a.model_dump_json()), _supplemental())
    v = cv_edit.editable_view(f2)
    assert [i["name"] for i in _skill(v, "scripting")["items"]] == ["Lua", "C#", "Python"]
    assert _skill(v, "scripting")["shown"] is False


def test_an_automation_group_item_and_group_can_be_removed_and_come_back(tmp_path):
    a = _adapted_dict()
    a["technical_skills_order"] = ["automation", "engines"]
    a["technical_skills_items_order"] = {"automation": ["Python", "C#"], "engines": ["Unity", "Unreal Engine 5"]}
    a["skill_groups"] = {"automation": ["Python", "C#", "Lua"]}
    f = _write(tmp_path / "j", _master(), a, None)
    v = cv_edit.editable_view(f)
    _skill(v, "automation")["items"][1]["shown"] = False
    out = cv_edit.apply_edits(f, v)
    assert out.technical_skills_items_order["automation"] == ["Python"] and out.skill_groups == a["skill_groups"]
    # empty the group, then bring it back
    f2 = _write(tmp_path / "k", _master(), json.loads(out.model_dump_json()), None)
    v = cv_edit.editable_view(f2)
    for i in _skill(v, "automation")["items"]:
        i["shown"] = False
    gone = cv_edit.apply_edits(f2, v)
    assert "automation" not in gone.technical_skills_order
    f3 = _write(tmp_path / "l", _master(), json.loads(gone.model_dump_json()), None)
    v = cv_edit.editable_view(f3)
    group = _skill(v, "automation")
    assert group["shown"] is False and [i["name"] for i in group["items"]] == ["Python", "C#", "Lua"]
    group["shown"] = True
    group["items"][2]["shown"] = True
    assert cv_edit.apply_edits(f3, v).technical_skills_items_order["automation"] == ["Lua"]


def test_soft_skills_and_credits_follow_order_and_shown(folder):
    def m(v):
        v["soft_skills"][2]["shown"] = True
        v["soft_skills"][0]["shown"] = False
        v["credits"][1]["shown"] = True
        v["credits"].reverse()
    a = _apply(folder, m)
    assert a.soft_skills_selected == [0, 2]
    assert a.selected_credits_in_order == [0, 1]


def test_soft_skills_and_credits_are_left_alone_when_not_sent(folder):
    v = cv_edit.editable_view(folder)
    del v["soft_skills"], v["credits"]
    a = cv_edit.apply_edits(folder, v)
    assert a.soft_skills_selected == [1, 0] and a.selected_credits_in_order == [1]


def test_summary_edit(folder):
    assert _apply(folder, lambda v: v["summary"].update(text="A new summary with no dates in it.")).summary_text \
        == "A new summary with no dates in it."


def test_an_untouched_summary_is_kept_byte_for_byte(tmp_path):
    a = _adapted_dict()
    a["summary_text"] = "  Padded\r\nsummary.  "
    f = _write(tmp_path / "j", _master(), a, None)
    assert cv_edit.apply_edits(f, cv_edit.editable_view(f)).summary_text == "  Padded\r\nsummary.  "


def test_summary_placeholder_is_filled_with_the_locked_sentence(folder):
    out = _apply(folder, lambda v: v["summary"].update(text="{{LOCKED}} Then my own second sentence."))
    assert out.summary_text == LOCK + " Then my own second sentence."


def test_the_locked_sentence_is_never_rendered_twice(folder):
    for text in (f"{LOCK} I love tools. {{{{LOCKED}}}}", "{{LOCKED}} A. {{LOCKED}}", f"{LOCK} A. {LOCK}"):
        e = _invalid(folder, lambda v, t=text: v["summary"].update(text=t))
        assert e.errors[0]["loc"] == ["summary", "text"] and "more than once" in e.errors[0]["msg"]


def test_a_placeholder_with_no_lock_to_fill_it_is_invalid(tmp_path):
    m = _master()
    m["professional_summary"]["locked_sentence"] = {"en": LOCK}
    a = _adapted_dict()
    a["language"], a["summary_text"] = "es", "Un resumen."
    f = _write(tmp_path / "j", m, a, None)
    e = _invalid(f, lambda v: v["summary"].update(text="Hola. {{LOCKED}}"))
    assert e.errors[0]["loc"] == ["summary", "text"] and "no locked sentence" in e.errors[0]["msg"]


def test_altering_the_locked_sentence_is_not_blocked_here(folder):
    """The validator reports it as an error in the re-render result (his edits get warnings, not blocks)."""
    out = _apply(folder, lambda v: v["summary"].update(text=LOCK.replace("6 years", "16 years")))
    assert "16 years" in out.summary_text


def test_unrelated_adapted_fields_survive_an_edit(folder):
    a = _apply(folder, lambda v: None)
    assert a.diff_log and a.language.value == "en" and a.chosen_summary_source == "summary_text"


def test_apply_edits_never_writes(folder):
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    _apply(folder, lambda v: _bullets(v, 1, 0)[0].update(text="changed"))
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


# --- apply_edits: bad input --------------------------------------------------------------


def _invalid(folder, mutate) -> rerender.Invalid:
    v = cv_edit.editable_view(folder)
    mutate(v)
    with pytest.raises(rerender.Invalid) as e:
        cv_edit.apply_edits(folder, v)
    assert e.value.errors and all({"loc", "msg"} <= set(err) for err in e.value.errors)
    return e.value


def _has(e: rerender.Invalid, loc: list[str], contains: str) -> bool:
    return any(err["loc"] == loc and contains in err["msg"] for err in e.errors)


B = ["companies", "0", "projects", "0", "bullets"]


def test_unknown_bullet_id_names_the_field(folder):
    e = _invalid(folder, lambda v: _bullets(v, 0, 0)[0].update(id="made_up_id"))
    assert _has(e, [*B, "0", "id"], "unknown bullet id 'made_up_id'")


def test_a_bullet_from_another_project_is_invalid(folder):
    e = _invalid(folder, lambda v: _bullets(v, 0, 0)[0].update(id=TIDE[0]))
    assert _has(e, [*B, "0", "id"], "unknown bullet id")


def test_duplicate_bullet_id_is_reported_as_a_duplicate(folder):
    e = _invalid(folder, lambda v: _bullets(v, 0, 0)[1].update(id=STORM[1]))
    assert _has(e, [*B, "1", "id"], f"bullet {STORM[1]} is listed twice")


def test_unknown_company_or_project_index_is_invalid(folder):
    e = _invalid(folder, lambda v: v["companies"][0].update(index=9))
    assert _has(e, ["companies", "0", "index"], "unknown index 9")
    e = _invalid(folder, lambda v: v["companies"][0]["projects"][0].update(index=9))
    assert _has(e, ["companies", "0", "projects", "0", "index"], "unknown index 9")


def test_duplicate_company_index_is_reported_as_a_duplicate(folder):
    e = _invalid(folder, lambda v: v["companies"][1].update(index=0))
    assert _has(e, ["companies", "1", "index"], "index 0 is listed twice")


def test_a_missing_bullet_project_company_category_skill_soft_skill_or_credit_is_an_error(folder):
    assert _has(_invalid(folder, lambda v: _bullets(v, 0, 0).pop()), B, f"bullet {STORM[2]!r} is missing")
    assert _has(_invalid(folder, lambda v: v["companies"].pop(1)), ["companies"], "company 1 is missing")
    assert _has(_invalid(folder, lambda v: _company(v, 2)["projects"].pop()), ["companies", "2", "projects"], "project 0 is missing")
    assert _has(_invalid(folder, lambda v: v["skills"].pop(0)), ["skills"], "category 'scripting' is missing")
    assert _has(_invalid(folder, lambda v: v["skills"][0]["items"].pop()), ["skills", "0", "items"], "skill 'Lua' is missing")
    assert _has(_invalid(folder, lambda v: v["soft_skills"].pop()), ["soft_skills"], "item 2 is missing")
    assert _has(_invalid(folder, lambda v: v["credits"].pop()), ["credits"], "item 0 is missing")


@pytest.mark.parametrize("bad", [None, 5, ["x"], {"a": 1}, "", "   ", "x" * (cv_edit.MAX_BULLET_CHARS + 1)])
def test_bad_shown_bullet_text_is_invalid(folder, bad):
    e = _invalid(folder, lambda v: _bullets(v, 0, 0)[0].update(text=bad))
    assert any(err["loc"] == [*B, "0", "text"] for err in e.errors)


def test_a_hidden_bullet_may_have_empty_text_which_means_no_rewrite(folder):
    a = _apply(folder, lambda v: _bullets(v, 2)[2].update(text=""))
    assert DRIFT_DIRECT[1] not in a.experience_order[2].direct_responsibility_rewrites


BAD_CHARS = ["bad\ud800text", "x￾y", "x￿y", "x\U0001fffey", "﷐", "a‮b", "a⁦b", "a​b", "a‍b",
             "a﻿b", "a b", "a b", "a‎b", "bad\x00nul", "a\x1fb", "a\x7fb"]


@pytest.mark.parametrize("bad", BAD_CHARS)
def test_characters_that_crash_or_hide_in_a_render_are_invalid(folder, bad):
    e = _invalid(folder, lambda v: _bullets(v, 0, 0)[0].update(text=bad))
    assert any(err["loc"] == [*B, "0", "text"] for err in e.errors)
    e = _invalid(folder, lambda v: v["summary"].update(text=bad))
    assert any(err["loc"] == ["summary", "text"] for err in e.errors)


def test_tabs_newlines_and_ordinary_unicode_are_allowed(folder):
    a = _apply(folder, lambda v: _bullets(v, 0, 0)[0].update(text="Tab\there\nnew line, café, 日本語, emoji 🎧"))
    assert "🎧" in a.experience_order[0].projects_in_order[0].responsibility_rewrites[STORM[1]]


def test_untouched_master_text_with_odd_characters_never_blocks_an_apply(tmp_path):
    m = _master()
    resps = m["work_experience"][0]["projects"][0]["responsibilities"]
    resps[2] = "Line one.\r\nLine two\u0085and​more." + "x" * 1200
    a = _adapted_dict()
    a["experience_order"][0]["projects_in_order"][0]["responsibility_ids_in_order"] = [STORM[0], STORM[1]]
    f = _write(tmp_path / "j", m, a, None)
    out = cv_edit.apply_edits(f, cv_edit.editable_view(f))
    assert out.experience_order[0].projects_in_order[0].responsibility_rewrites == {}


def test_stored_rewrites_with_odd_characters_never_block_an_apply(tmp_path):
    a = _adapted_dict()
    a["experience_order"][1]["projects_in_order"][0]["responsibility_rewrites"] = {TIDE[0]: "Odd\r\nrewrite​" + "y" * 1500}
    f = _write(tmp_path / "j", _master(), a, None)
    out = cv_edit.apply_edits(f, cv_edit.editable_view(f))
    assert out.experience_order[1].projects_in_order[0].responsibility_rewrites == {TIDE[0]: "Odd\r\nrewrite​" + "y" * 1500}


@pytest.mark.parametrize("bad", [None, 1, "yes", [], ""])
def test_bad_shown_flag_is_invalid(folder, bad):
    e = _invalid(folder, lambda v: _bullets(v, 0, 0)[0].update(shown=bad))
    assert _has(e, [*B, "0", "shown"], "true or false")


@pytest.mark.parametrize("bad", [None, 5, "", "  ", "x" * (cv_edit.MAX_SUMMARY_CHARS + 1)])
def test_bad_summary_is_invalid(folder, bad):
    e = _invalid(folder, lambda v: v["summary"].update(text=bad))
    assert any(err["loc"] == ["summary", "text"] for err in e.errors)


def test_unknown_skill_category_or_item_is_invalid(folder):
    assert _has(_invalid(folder, lambda v: v["skills"][0].update(key="nope")), ["skills", "0", "key"], "unknown skill category 'nope'")
    e = _invalid(folder, lambda v: v["skills"][0]["items"].append({"name": "Cobol", "shown": True}))
    assert _has(e, ["skills", "0", "items", "3", "name"], "unknown skill 'Cobol'")
    e = _invalid(folder, lambda v: v["skills"][0]["items"].append(dict(v["skills"][0]["items"][0])))
    assert _has(e, ["skills", "0", "items", "3", "name"], "listed twice")
    e = _invalid(folder, lambda v: v["skills"].append(dict(v["skills"][0])))
    assert _has(e, ["skills", "4", "key"], "listed twice")


def test_unknown_soft_skill_or_credit_index_is_invalid(folder):
    assert _has(_invalid(folder, lambda v: v["soft_skills"][0].update(index=99)), ["soft_skills", "0", "index"], "unknown index 99")
    assert _has(_invalid(folder, lambda v: v["credits"][0].update(index=99)), ["credits", "0", "index"], "unknown index 99")
    e = _invalid(folder, lambda v: v["soft_skills"][1].update(index=v["soft_skills"][0]["index"]))
    assert _has(e, ["soft_skills", "1", "index"], "listed twice")


@pytest.mark.parametrize("bad", [None, [], "x", 3])
def test_a_wrong_top_level_type_is_invalid(folder, bad):
    with pytest.raises(rerender.Invalid):
        cv_edit.apply_edits(folder, bad)
    v = cv_edit.editable_view(folder)
    v["companies"] = bad
    with pytest.raises(rerender.Invalid):
        cv_edit.apply_edits(folder, v)


def test_display_only_keys_inside_items_are_ignored_but_an_unknown_top_level_key_is_an_error(folder):
    v = cv_edit.editable_view(folder)
    v["versions"] = "whatever"
    v["companies"][0]["role"] = "ignored"
    v["skills"][0]["label"] = "ignored"
    cv_edit.apply_edits(folder, v)
    v["soft_skill"] = []   # a typo'd optional section
    with pytest.raises(rerender.Invalid) as e:
        cv_edit.apply_edits(folder, v)
    assert _has(e.value, ["soft_skill"], "unknown field")


def test_errors_are_capped_and_echoed_values_truncated(folder):
    def junk(v):
        v["skills"] = [{"key": "x" * 10_000, "shown": True, "items": []} for _ in range(500)]
    e = _invalid(folder, junk)
    assert len(e.errors) <= cv_edit.MAX_ERRORS + 1
    assert e.errors[-1]["loc"] == [] and "more" in e.errors[-1]["msg"]
    assert all(len(err["msg"]) < 200 for err in e.errors) and len(str(e)) < 2000


# --- the revision token ------------------------------------------------------------------


def test_apply_edits_requires_the_revision(folder):
    v = cv_edit.editable_view(folder)
    del v["revision"]
    with pytest.raises(rerender.Invalid) as e:
        cv_edit.apply_edits(folder, v)
    assert not isinstance(e.value, cv_edit.Stale) and _has(e.value, ["revision"], "revision")
    v["revision"] = 7
    with pytest.raises(rerender.Invalid):
        cv_edit.apply_edits(folder, v)


def test_a_draft_that_changed_since_the_view_is_stale(folder, render_env):
    v = cv_edit.editable_view(folder)                       # tab A loads the form
    rerender.rerender(folder, cv_edit.apply_edits(folder, {**cv_edit.editable_view(folder), "summary": {"text": "Tab B."}}), pdf=False)
    with pytest.raises(cv_edit.Stale) as e:                 # tab A submits
        cv_edit.apply_edits(folder, v)
    assert isinstance(e.value, rerender.Invalid) and _has(e.value, ["revision"], "stale")
    assert cv_edit.apply_edits(folder, cv_edit.editable_view(folder))                # a fresh view applies


def test_a_restore_makes_an_open_form_stale(folder, render_env):
    rerender.rerender(folder, cv_edit.apply_edits(folder, {**cv_edit.editable_view(folder), "summary": {"text": "Changed."}}), pdf=False)
    v = cv_edit.editable_view(folder)
    cv_edit.restore_version(folder, 1)
    with pytest.raises(cv_edit.Stale):
        cv_edit.apply_edits(folder, v)


# --- round trip --------------------------------------------------------------------------

_ANY = st.text(
    alphabet=st.one_of(st.characters(blacklist_categories=("Cs", "Cc")), st.sampled_from(["\r", "\n", "\t", " ", "\x85"])),
    max_size=80)
_WORDS = st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc", "Cf", "Zl", "Zp")), min_size=1, max_size=40).filter(
    lambda s: s.strip() == s and "{{" not in s)


def _ids(master: dict, ci: int, pi: int | None = None) -> list[str]:
    exp = master["work_experience"][ci]
    if pi is None:
        return [f"{_slug(exp['company'])}_{k:03d}" for k in range(1, len(exp.get("responsibilities", [])) + 1)]
    p = exp["projects"][pi]
    return [f"{_slug(exp['company'])}_{_slug(p['title'])}_{k:03d}" for k in range(1, len(p["responsibilities"]) + 1)]


@st.composite
def _pick(draw, ids: list[str]):
    """(ids to show in order, rewrites over EVERY id, shown or not)."""
    shown = draw(st.lists(st.sampled_from(ids), unique=True, max_size=len(ids))) if ids else []
    return shown, {i: draw(_ANY) for i in ids if draw(st.booleans())}


@st.composite
def _entry(draw, master: dict, ci: int, transferable: bool) -> dict:
    if transferable:
        return {"company_index": ci}
    n = len(master["work_experience"][ci]["projects"])
    order = draw(st.permutations(list(range(n))))
    k = draw(st.integers(0, n))
    projects, hidden = [], []
    for pi in order[:k]:
        ids, rw = draw(_pick(_ids(master, ci, pi)))
        projects.append({"project_index": pi, "responsibility_ids_in_order": ids, "responsibility_rewrites": rw})
    for pi in order[k:]:
        ids, rw = draw(_pick(_ids(master, ci, pi)))
        hidden.append({"project_index": pi, "responsibility_ids_in_order": ids, "responsibility_rewrites": rw})
    ids, rw = draw(_pick(_ids(master, ci)))
    return {"company_index": ci, "projects_in_order": projects, "hidden_projects": hidden,
            "direct_responsibility_ids_in_order": ids, "direct_responsibility_rewrites": rw}


@st.composite
def _adapted(draw) -> dict:
    """A random valid AdaptedCV over the sample master, built from the inputs real drafts hold:
    rewrites on hidden bullets, blank/padded/CRLF text, hidden companies and projects with picks,
    transferable companies, hidden skills and automation groups, summaries around the locked sentence."""
    master = _master()
    a = _adapted_dict()
    companies = draw(st.permutations([0, 1, 2]))
    k = draw(st.integers(1, 3))
    transferable = draw(st.lists(st.sampled_from([0, 1, 2]), unique=True, max_size=3))
    a["experience_order"] = [draw(_entry(master, ci, ci in transferable)) for ci in companies[:k]]
    a["hidden_companies"] = [draw(_entry(master, ci, False)) for ci in sorted(companies[k:])
                             if ci not in transferable and draw(st.booleans())]
    a["transferable_companies"] = transferable

    flat = sorted(master["technical_skills"])
    cats = draw(st.lists(st.sampled_from(flat), unique=True, max_size=4))
    a["hidden_skills"] = draw(st.lists(st.sampled_from(sorted({i for c in flat for i in master["technical_skills"][c]})),
                                       unique=True, max_size=3))
    a["technical_skills_order"] = list(cats)
    a["technical_skills_items_order"] = {}
    for c in cats:
        if draw(st.booleans()):     # an explicit order; otherwise the renderer falls back to the master's
            a["technical_skills_items_order"][c] = draw(st.permutations(master["technical_skills"][c]))
    for c in flat:                  # items the adapter left on a category that isn't shown
        if c not in cats and draw(st.booleans()):
            a["technical_skills_items_order"][c] = draw(st.permutations(master["technical_skills"][c]))
    if draw(st.booleans()):         # an automation-style group that isn't a master category
        group = draw(st.lists(st.sampled_from(master["technical_skills"]["scripting"]), unique=True, min_size=1, max_size=3))
        a["skill_groups"] = {"automation": group}
        a["technical_skills_order"].append("automation")
        a["technical_skills_items_order"]["automation"] = draw(st.permutations(group))
    a["soft_skills_selected"] = draw(st.lists(st.sampled_from([0, 1, 2]), unique=True, max_size=3))
    a["selected_credits_in_order"] = draw(st.lists(st.sampled_from([0, 1]), unique=True, max_size=2))
    a["summary_text"] = draw(st.one_of(
        _ANY.filter(lambda s: s.strip()), st.just(LOCK),
        st.builds(lambda w: f"{LOCK} {w}", _WORDS), st.builds(lambda w: f"{w} {LOCK}", _WORDS),
        st.builds(lambda w: f"{LOCK} {w} {LOCK}", _WORDS)))
    return a


def _saved(adapted: dict):
    wrapper = _wrapper(_master(), adapted, _supplemental())
    wrapper["render"] = {"file_stem": STEM, "docx": f"{STEM}.docx"}
    return rerender._parse_saved(json.dumps(wrapper), "adapted.json")


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_adapted())
def test_applying_the_unedited_view_gives_back_the_same_content(adapted):
    saved = _saved(adapted)
    view = cv_edit.view_of(saved)
    json.dumps(view)
    s = view["summary"]
    assert "".join(p["text"] for p in s["parts"]) == s["text"]
    assert s["locked_intact"] == (" ".join(s["text"].split()).count(LOCK) == 1)
    again = cv_edit.build_adapted(saved, json.loads(json.dumps(view)))   # through JSON, like the form
    assert _norm(again, _master()) == _norm(saved.adapted, _master())


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_adapted(), st.randoms(use_true_random=False))
def test_reordering_and_toggling_never_breaks_validity(adapted, rnd):
    """Any shuffle/toggle of a valid view applies to a valid AdaptedCV that lists exactly the shown things in order."""
    saved = _saved(adapted)
    view = cv_edit.view_of(saved)
    expected: dict[tuple[int, int | None], list[str]] = {}
    for c in view["companies"]:
        c["shown"] = rnd.random() < 0.7
        rnd.shuffle(c["bullets"])
        for b in c["bullets"]:
            b["shown"] = rnd.random() < 0.6
        expected[(c["index"], None)] = [b["id"] for b in c["bullets"] if b["shown"]]
        for p in c["projects"]:
            p["shown"] = rnd.random() < 0.7
            rnd.shuffle(p["bullets"])
            for b in p["bullets"]:
                b["shown"] = rnd.random() < 0.6
            expected[(c["index"], p["index"])] = [b["id"] for b in p["bullets"] if b["shown"]]
    rnd.shuffle(view["skills"])
    for s in view["skills"]:
        s["shown"] = rnd.random() < 0.7
        rnd.shuffle(s["items"])
        for i in s["items"]:
            i["shown"] = rnd.random() < 0.6
    out = cv_edit.build_adapted(saved, view)
    AdaptedCV.model_validate(out.model_dump(mode="json"))
    shown_companies = [c["index"] for c in view["companies"] if c["shown"]]
    assert [e.company_index for e in out.experience_order] == shown_companies
    for e in out.experience_order:
        assert e.direct_responsibility_ids_in_order == expected[(e.company_index, None)]
        shown_projects = [p["index"] for c in view["companies"] if c["index"] == e.company_index
                          for p in c["projects"] if p["shown"]]
        assert [p.project_index for p in e.projects_in_order] == shown_projects
        for p in e.projects_in_order:
            assert p.responsibility_ids_in_order == expected[(e.company_index, p.project_index)]
    want = [s["key"] for s in view["skills"] if s["shown"] and any(i["shown"] for i in s["items"])]
    assert out.technical_skills_order == want
    for s in view["skills"]:
        if s["key"] in want:
            assert out.technical_skills_items_order[s["key"]] == [i["name"] for i in s["items"] if i["shown"]]


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_adapted(), st.lists(st.sampled_from(["{{LOCKED}}", LOCK, "plain words", " ", "\r\n"]), min_size=1, max_size=4))
def test_an_edited_summary_never_states_the_lock_twice_or_leaves_the_placeholder(adapted, pieces):
    saved = _saved(adapted)
    view = cv_edit.view_of(saved)
    view["summary"]["text"] = " ".join(pieces)
    try:
        out = cv_edit.build_adapted(saved, view).summary_text
    except rerender.Invalid:
        return
    assert "{{LOCKED}}" not in out and " ".join(out.split()).count(LOCK) <= 1


# --- restore_version and a real render ---------------------------------------------------


def test_restore_version_makes_a_new_version_whose_content_equals_version_n(folder, render_env):
    v1 = cv_edit.apply_edits(folder, {**cv_edit.editable_view(folder), "summary": {"text": "Second summary."}})
    rerender.rerender(folder, v1, pdf=False)          # version 1 = the original
    v2 = cv_edit.apply_edits(folder, {**cv_edit.editable_view(folder), "summary": {"text": "Third summary."}})
    rerender.rerender(folder, v2, pdf=False)          # version 2 = "Second summary."
    assert "Third summary." in _docx_text(folder / f"{STEM}.docx")

    original = json.loads((folder / ".versions" / "adapted.1.json").read_text(encoding="utf-8"))["adapted"]
    res = cv_edit.restore_version(folder, 1)

    assert res.previous_version == 3                                       # a new, undoable version
    assert (folder / ".versions" / "adapted.3.json").exists()
    assert _read(folder)["adapted"] == original
    assert "Third summary." not in _docx_text(folder / f"{STEM}.docx")
    assert json.loads((folder / ".versions" / "adapted.3.json").read_text(encoding="utf-8"))["adapted"]["summary_text"] == "Third summary."


def test_restore_version_renders_with_that_versions_own_master_not_todays(folder, render_env):
    """A second run into the same folder adds a company at index 0; going back must still show version 1's CV."""
    rerender.rerender(folder, pdf=False)                 # version 1 = the original draft (master M1)
    m2 = _master()
    m2["work_experience"].insert(0, {"company": "NewCo", "role": "Lead", "responsibilities": ["Newco bullet."]})
    a2 = {**_adapted_dict(), "experience_order": [{"company_index": 0, "direct_responsibility_ids_in_order": ["newco_001"]}],
          "selected_credits_in_order": [], "soft_skills_selected": []}
    _write_wrapper(folder, _wrapper(m2, a2, None))       # what the second run_adapt saves over adapted.json
    rerender.rerender(folder, pdf=False)                 # version 2 = M1's content; the folder now renders M2
    assert "NewCo" in _docx_text(folder / f"{STEM}.docx")

    cv_edit.restore_version(folder, 1)
    text = _docx_text(folder / f"{STEM}.docx")
    assert "[missing responsibility" not in text and "NewCo" not in text
    assert "Pixelpond Studios" in text and "Owned Wwise integration" in text and REWRITE_DIRECT in text
    saved = rerender.load_saved(folder)
    assert saved.master.work_experience[0].company == "Pixelpond Studios" and len(saved.supplemental.credits) == 2


def test_restore_version_keeps_the_folders_file_names(folder, render_env):
    rerender.rerender(folder, pdf=False)
    data = _read(folder)
    data["render"].update(file_stem="Other stem", docx="Other stem.docx")
    _write_wrapper(folder, data)
    cv_edit.restore_version(folder, 1)
    assert (folder / "Other stem.docx").exists() and _read(folder)["render"]["file_stem"] == "Other stem"


def test_restore_version_asks_for_a_pdf(folder, render_env, monkeypatch):
    seen = {}
    real = rerender.rerender

    def spy(job_folder, adapted=None, *, pdf=None, base=None):
        seen["pdf"], seen["base"] = pdf, base
        return real(job_folder, adapted, pdf=pdf, base=base)

    monkeypatch.setattr(rerender, "rerender", spy)
    rerender.rerender(folder, pdf=False)  # makes version 1
    seen.clear()
    cv_edit.restore_version(folder, 1)
    assert seen["pdf"] is True and seen["base"] is not None


@pytest.mark.parametrize("n", [0, 7, -1, True, "1", None, 1.0])
def test_restore_version_rejects_a_missing_or_bad_number(folder, render_env, n):
    rerender.rerender(folder, pdf=False)
    with pytest.raises((rerender.NotFound, rerender.Invalid)):
        cv_edit.restore_version(folder, n)


def test_restore_version_with_a_damaged_version_file_is_invalid_and_changes_nothing(folder, render_env):
    rerender.rerender(folder, pdf=False)
    (folder / ".versions" / "adapted.1.json").write_text("garbage", encoding="utf-8")
    before = (folder / "adapted.json").read_bytes()
    with pytest.raises(rerender.Invalid):
        cv_edit.restore_version(folder, 1)
    assert (folder / "adapted.json").read_bytes() == before


def test_an_edited_bullet_ends_up_in_the_docx(folder, render_env):
    def m(v):
        _bullets(v, 1, 0)[0]["text"] = "Shipped the tidal reverb system on Quest 3."
        _bullets(v, 0, 0)[0]["shown"] = False
        v["summary"]["text"] = "A summary I wrote myself."
    res = rerender.rerender(folder, _apply(folder, m), pdf=False)
    text = _docx_text(res.docx_path)
    assert "Shipped the tidal reverb system on Quest 3." in text
    assert "A summary I wrote myself." in text
    hidden = rerender.load_saved(folder).master.work_experience[0].projects[0].responsibilities[1].text
    assert hidden not in text
    b = _bullets(cv_edit.editable_view(folder), 1, 0)[0]
    assert b["text"] == "Shipped the tidal reverb system on Quest 3." and b["master_text"] != b["text"]
    assert [v["n"] for v in cv_edit.editable_view(folder)["versions"]] == [1]


def test_a_summary_with_the_placeholder_renders_the_sentence_once(folder, render_env):
    res = rerender.rerender(folder, _apply(folder, lambda v: v["summary"].update(text="{{LOCKED}} And more.")), pdf=False)
    text = _docx_text(res.docx_path)
    assert text.count(LOCK) == 1 and "{{LOCKED}}" not in text


# --- the adapter never sees or fills cv_edit's fields -------------------------------------


def test_the_adapted_json_has_no_hidden_keys_until_something_is_hidden():
    a = AdaptedCV.model_validate(_adapted_dict())
    d = a.model_dump(mode="json")
    assert "hidden_companies" not in d and all("hidden_projects" not in e for e in d["experience_order"])
    assert json.loads(a.model_dump_json()) == d
    a.experience_order[0].hidden_projects = [rerender.ProjectAdaptation(project_index=0, responsibility_rewrites={"x": "y"})] \
        if hasattr(rerender, "ProjectAdaptation") else []
    from src.schema import ExperienceAdaptation, ProjectAdaptation
    picked = AdaptedCV.model_validate({**_adapted_dict(), "hidden_companies": [
        {"company_index": 1, "hidden_projects": [{"project_index": 0, "responsibility_rewrites": {"x": "y"}}]}]})
    d = picked.model_dump(mode="json")
    assert d["hidden_companies"][0]["hidden_projects"][0]["project_index"] == 0
    assert AdaptedCV.model_validate(d) == picked
    assert ExperienceAdaptation(company_index=0).model_dump(mode="json").get("hidden_projects") is None
    assert ProjectAdaptation(project_index=0)


def test_the_adapter_drops_hidden_fields_from_the_models_reply(monkeypatch):
    from src import cv_adapter
    from src.schema import Language, ParsedJD, RoleArchetype

    raw = _adapted_dict()
    raw["hidden_companies"] = [{"company_index": 1, "direct_responsibility_ids_in_order": ["made_up"]}]
    raw["experience_order"][0]["hidden_projects"] = [{"project_index": 0, "responsibility_ids_in_order": ["made_up"]}]
    monkeypatch.setattr(cv_adapter, "call_claude_json", lambda **_: raw)
    parsed = ParsedJD(job_title="Sound Designer", role_archetype=RoleArchetype.implementation,
                      language=Language.en, raw_jd_hash="0" * 64)
    out = cv_adapter.adapt_cv(MasterCV.model_validate(_master()), parsed, jd_text="a posting")
    assert out.hidden_companies == [] and all(e.hidden_projects == [] for e in out.experience_order)
    assert "hidden_companies" not in out.model_dump(mode="json")
