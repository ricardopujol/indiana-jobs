"""Fitting the CV on two pages: counting PDF pages and trimming in order."""

from __future__ import annotations

import json
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from src.page_fit import count_pdf_pages, fit_to_pages, trim_once
from src.schema import AdaptedCV, MasterCV

FIXTURES = Path(__file__).parent / "fixtures"


SELECTABLE = ["tools_a", "tools_b", "tools_c", "tools_d"]


def _master(mandatory=(False, False, False)) -> MasterCV:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    for cat in SELECTABLE:
        raw["technical_skills"][cat] = [f"{cat} item"]
    raw["selectable_skill_categories"] = list(SELECTABLE)
    for skill, flag in zip(raw["soft_skills"], mandatory):
        skill["mandatory"] = flag
    return MasterCV.model_validate(raw)


def _adapted(projects=(0, 1, 2, 3), credits=(0, 1), soft=(1, 0, 2)) -> AdaptedCV:
    raw = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    raw["selected_ai_projects_in_order"] = list(projects)
    raw["selected_credits_in_order"] = list(credits)
    raw["soft_skills_selected"] = list(soft)
    raw["technical_skills_order"] = SELECTABLE[:2] + raw["technical_skills_order"] + SELECTABLE[2:]
    for cat in SELECTABLE:
        raw["technical_skills_items_order"][cat] = [f"{cat} item"]
    return AdaptedCV.model_validate(raw)


def _bullets(adapted: AdaptedCV) -> list[list[str]]:
    return [p.responsibility_ids_in_order for e in adapted.experience_order for p in e.projects_in_order]


def _size(adapted: AdaptedCV) -> int:
    return (
        3 * len(adapted.selected_ai_projects_in_order)
        + len(adapted.soft_skills_selected)
        + len(adapted.selected_credits_in_order)
        + sum(len(b) for b in _bullets(adapted))
    )


def test_count_pdf_pages_counts_page_objects_not_the_page_tree(tmp_path):
    pdf = tmp_path / "cv.pdf"
    pdf.write_bytes(
        b"%PDF-1.4\n1 0 obj<</Type/Pages/Kids[2 0 R 3 0 R]/Count 2>>endobj\n"
        b"2 0 obj<</Type/Page/Parent 1 0 R>>endobj\n"
        b"3 0 obj<< /Type /Page /Parent 1 0 R>>endobj\n%%EOF"
    )
    assert count_pdf_pages(pdf) == 2


def test_trim_order_projects_then_soft_skills_then_credits_then_bullets():
    master, adapted = _master(), _adapted()
    notes = []
    while (note := trim_once(adapted, master)) is not None:
        notes.append(note)
    kinds = [n.split()[1] for n in notes]
    first = {k: kinds.index(k) for k in ("AI", "soft", "credit", "skill", "bullet")}
    assert first["AI"] < first["soft"] < first["credit"] < first["skill"] < first["bullet"]
    assert adapted.selected_ai_projects_in_order == [0, 1]  # two always stay
    assert adapted.soft_skills_selected == []
    assert adapted.selected_credits_in_order == []
    assert all(len(b) == 1 for b in _bullets(adapted))


def test_skill_categories_go_from_the_bottom_and_three_optional_ones_stay():
    master, adapted = _master(), _adapted(projects=(), credits=(), soft=())
    assert trim_once(adapted, master) == "Dropped skill category tools_d"
    assert "tools_d" not in adapted.technical_skills_order
    assert "tools_d" not in adapted.technical_skills_items_order
    assert trim_once(adapted, master).startswith("Dropped bullet")  # 3 optional left
    assert [c for c in adapted.technical_skills_order if c in SELECTABLE] == ["tools_a", "tools_b", "tools_c"]


def test_trim_keeps_mandatory_soft_skills():
    master, adapted = _master(mandatory=(True, False, False)), _adapted(projects=(), credits=())
    trim_once(adapted, master)
    assert adapted.soft_skills_selected == [0]


def test_bullets_go_from_the_longest_list_lowest_ranked_first():
    master, adapted = _master(), _adapted(projects=(), credits=(), soft=())
    assert trim_once(adapted, master) == "Dropped skill category tools_d"
    trim_once(adapted, master)
    assert _bullets(adapted)[0] == ["pixelpond_studios_stormcaller_002", "pixelpond_studios_stormcaller_001"]
    trim_once(adapted, master)  # tie at 2: the older job loses first
    assert _bullets(adapted)[1] == ["cieloluz_games_tideglass_001"]


def test_fit_renders_once_when_it_already_fits():
    calls = []
    result = fit_to_pages(_adapted(), _master(), lambda a: calls.append(1) or 2)
    assert len(calls) == 1 and result.pages == 2 and result.notes == []


def test_fit_trims_until_it_fits():
    adapted = _adapted()
    result = fit_to_pages(adapted, _master(), lambda a: 3 if _size(a) > 14 else 2)
    assert result.pages == 2
    assert _size(adapted) <= 14
    assert adapted.selected_ai_projects_in_order == [0, 1]
    assert result.notes and not any("still" in n for n in result.notes)


def test_trims_are_recorded_on_the_cv_even_when_a_later_render_fails():
    # Dexter F1: render 1 is 3 pages, a project is dropped, render 2 raises.
    adapted = _adapted()
    renders = []

    def render(a):
        renders.append(1)
        if len(renders) > 1:
            raise RuntimeError("soffice died")
        return 3

    try:
        fit_to_pages(adapted, _master(), render)
    except RuntimeError:
        pass
    assert adapted.diff_log[-1] == "Dropped AI project 3 to fit 2 pages"


def test_a_trimmed_ai_project_loses_its_bullet_choice():
    adapted = _adapted()
    adapted.ai_project_bullets = {3: 1, 0: 0}
    trim_once(adapted, _master())
    assert adapted.ai_project_bullets == {0: 0}


def test_fit_warns_when_the_page_count_reads_zero():
    # Miguel F4: page objects inside object streams count as 0, which must
    # not pass as "fits".
    adapted = _adapted()
    result = fit_to_pages(adapted, _master(), lambda a: 0)
    assert result.notes == ["Couldn't count the PDF's pages; check by hand that it fits 2 pages."]
    assert adapted.selected_ai_projects_in_order == [0, 1, 2, 3]


def test_fit_warns_when_trimming_runs_out():
    result = fit_to_pages(_adapted(), _master(), lambda a: 3)
    assert result.pages == 3
    assert "still 3 pages" in result.notes[-1]


# Each example validates a MasterCV, which trips the slow-input check under load.
@settings(max_examples=60, suppress_health_check=[HealthCheck.too_slow])
@given(
    projects=st.lists(st.integers(0, 5), unique=True, max_size=5),
    soft=st.lists(st.integers(0, 2), unique=True),
    mandatory=st.tuples(st.booleans(), st.booleans(), st.booleans()),
    limit=st.integers(0, 30),
)
def test_property_trimming_is_safe_and_terminates(projects, soft, mandatory, limit):
    master, adapted = _master(mandatory), _adapted(projects=projects, soft=soft)
    keep_mandatory = [i for i in soft if mandatory[i]]
    result = fit_to_pages(adapted, master, lambda a: 2 if _size(a) <= limit else 3)
    assert result.pages in (2, 3)
    assert [i for i in adapted.soft_skills_selected if mandatory[i]] == keep_mandatory
    assert adapted.selected_ai_projects_in_order == projects[: max(2, len(adapted.selected_ai_projects_in_order))]
    assert all(b for b in _bullets(adapted))


def _fake_pdf(pages: int) -> bytes:
    return b"%PDF-1.4\n" + b"<</Type/Page>>\n" * pages


def test_cli_trims_the_pdf_to_two_pages(monkeypatch, tmp_path):
    from src import cli
    from tests.test_ai_mode import RoleArchetype, _run_adapt_dry

    calls = []

    def fake_docx_to_pdf(docx, target, **_):
        calls.append(target)
        Path(target).write_bytes(_fake_pdf(3 if len(calls) == 1 else 2))
        return Path(target)

    monkeypatch.setattr(cli, "find_soffice", lambda: Path("soffice"))
    monkeypatch.setattr(cli, "docx_to_pdf", fake_docx_to_pdf)
    adapted = _adapted(projects=(), credits=())
    # The CLI loads the plain fixture master, which has no selectable categories.
    adapted.technical_skills_order = [c for c in adapted.technical_skills_order if c not in SELECTABLE]
    for cat in SELECTABLE:
        del adapted.technical_skills_items_order[cat]
    out = _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, adapted=adapted,
        dry_run=False, extra_args=("--pdf",),
    )
    assert len(calls) == 2
    assert "to fit 2 pages" in " ".join(out.split())
    assert adapted.soft_skills_selected == []


def test_cli_logs_the_trims_when_the_pdf_export_then_fails(monkeypatch, tmp_path):
    from src import cli
    from src.pdf_export import PdfExportError
    from tests.test_ai_mode import RoleArchetype, _run_adapt_dry

    calls = []

    def fake_docx_to_pdf(docx, target, **_):
        calls.append(target)
        if len(calls) > 1:
            raise PdfExportError("soffice died")
        Path(target).write_bytes(_fake_pdf(3))
        return Path(target)

    monkeypatch.setattr(cli, "find_soffice", lambda: Path("soffice"))
    monkeypatch.setattr(cli, "docx_to_pdf", fake_docx_to_pdf)
    adapted = _adapted(projects=(), credits=())
    adapted.technical_skills_order = [c for c in adapted.technical_skills_order if c not in SELECTABLE]
    for cat in SELECTABLE:
        del adapted.technical_skills_items_order[cat]
    _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, adapted=adapted,
        dry_run=False, extra_args=("--pdf",),
    )
    log = next((tmp_path / "outputs").rglob("*.warnings.log")).read_text(encoding="utf-8")
    assert "Dropped soft skills that aren't mandatory to fit 2 pages" in log



def test_ai_jobs_trim_ai_projects_after_optional_skills():
    from src.schema import RoleArchetype

    master, adapted = _master(), _adapted()
    adapted.role_archetype = RoleArchetype.ai_ml
    notes = []
    while (note := trim_once(adapted, master)) is not None:
        notes.append(note)
    kinds = [n.split()[1] for n in notes]
    first = {k: kinds.index(k) for k in ("AI", "soft", "credit", "skill", "bullet")}
    assert first["soft"] < first["credit"] < first["skill"] < first["AI"] < first["bullet"]


# ---------------------------------------------------------------- automation
from src.schema import RoleArchetype  # noqa: E402


def _auto(n_selected=6, soft=(1, 0, 2), credits=(0, 1)) -> AdaptedCV:
    adapted = _adapted(projects=range(n_selected), credits=credits, soft=soft)
    adapted.role_archetype = RoleArchetype.ai_automation
    adapted.ai_project_bullet_lists = {p: [0, 1] for p in range(n_selected)}
    adapted.more_projects = list(range(n_selected, 8))
    return adapted


def _auto_size(a: AdaptedCV) -> int:
    return (3 * len(a.selected_ai_projects_in_order) + sum(len(b) for b in a.ai_project_bullet_lists.values())
            + len(a.soft_skills_selected) + len(a.selected_credits_in_order) + sum(len(b) for b in _bullets(a)))


def test_automation_trim_order():
    master, adapted = _master(), _auto()
    notes = []
    while (note := trim_once(adapted, master)) is not None:
        notes.append(note)
    first = lambda text: next(i for i, n in enumerate(notes) if text in n)  # noqa: E731
    assert first("soft skills") < first("credit") < first("More projects line") < first("Dropped bullet 1 of AI project") < first("Dropped bullet pixelpond")
    assert all(n.startswith("Dropped ") for n in notes)
    assert adapted.selected_ai_projects_in_order == [0, 1, 2, 3]
    assert adapted.more_projects == [4, 5, 6, 7]
    assert all(len(b) == 1 for b in adapted.ai_project_bullet_lists.values())
    assert set(adapted.ai_project_bullet_lists) == {0, 1, 2, 3}


def test_second_bullets_go_from_the_lowest_ranked_project_first():
    master, adapted = _master(), _auto(n_selected=4, soft=(), credits=())
    assert trim_once(adapted, master) == "Dropped bullet 1 of AI project 3"
    assert trim_once(adapted, master) == "Dropped bullet 1 of AI project 2"


@settings(max_examples=60, suppress_health_check=[HealthCheck.too_slow])
@given(n_selected=st.integers(0, 6), limit=st.integers(0, 50), soft=st.lists(st.integers(0, 2), unique=True))
def test_property_automation_trimming_is_safe_and_terminates(n_selected, limit, soft):
    master, adapted = _master(), _auto(n_selected, soft=soft)
    named = set(range(8))
    result = fit_to_pages(adapted, master, lambda a: 2 if _auto_size(a) <= limit else 3)
    shown, more = adapted.selected_ai_projects_in_order, adapted.more_projects
    assert result.pages in (2, 3)
    assert set(shown) | set(more) == named and not set(shown) & set(more)
    assert more == sorted(more)
    assert len(shown) >= min(n_selected, 4)
    assert all(len(adapted.ai_project_bullet_lists[p]) >= 1 for p in shown)
    assert set(adapted.ai_project_bullet_lists) == set(shown)
