"""What the dashboard does to the vault: save a letter, version old files, take the job-hunt lock."""

import os

import pytest

from src.job_hunt import vault_edit
from src.job_hunt.cover_letter import _letter_text
from src.job_hunt.vault_edit import (
    Changed, VaultBusy, VaultWritesOff, archive_cv_files, archive_letter, file_sha, letter_for_check, read_letter,
    save_letter, vault_lock,
)

FRONT = "---\ntags:\n  - cover-letter\n  - job-hunt\n---\n\n"
FOOT = "\n\n---\n\nDraft by model: 40 words. Read it, edit it.\nPosting: <https://a.test/1> · Note: [[Job Hunt 2026-11-08]]\n⚠ semicolon: use a period or a comma\n"
LETTER = "Jamie Rivera\nr@x.test\nVancouver\n\nHi Acme team,\n\nI make rewards feel good."


def _file(tmp_path, body=LETTER):
    path = tmp_path / "Cover Letter - Acme.md"
    path.write_text(FRONT + body + FOOT, encoding="utf-8", newline="\n")
    return path


def test_read_letter_matches_the_generators_own_reader(tmp_path):
    path = _file(tmp_path)
    assert read_letter(path) == _letter_text(path.read_text(encoding="utf-8")) == LETTER


def test_save_keeps_the_frontmatter_and_the_footer_byte_for_byte(tmp_path):
    path = _file(tmp_path)
    save_letter(path, "Hi Acme team,\n\nA new body.\n")
    text = path.read_text(encoding="utf-8")
    assert text == FRONT + "Hi Acme team,\n\nA new body." + FOOT
    assert read_letter(path) == "Hi Acme team,\n\nA new body."


def test_saving_the_same_text_twice_changes_nothing(tmp_path):
    path = _file(tmp_path)
    save_letter(path, "One.")
    first = path.read_bytes()
    save_letter(path, "One.")
    assert path.read_bytes() == first


def test_a_file_with_no_frontmatter_or_footer_is_just_replaced(tmp_path):
    path = tmp_path / "Cover Letter - Bare.md"
    path.write_text("old words\n", encoding="utf-8")
    save_letter(path, "new words")
    assert path.read_text(encoding="utf-8") == "new words\n"


def test_a_letter_with_a_rule_inside_it_still_reads_back_as_written(tmp_path):
    path = _file(tmp_path)
    save_letter(path, "Part one.\n\n---\n\nPart two.")
    assert read_letter(path) == "Part one.\n\n---\n\nPart two."


def test_the_write_is_atomic_a_failed_replace_leaves_the_old_file_and_no_temp(tmp_path, monkeypatch):
    path = _file(tmp_path)
    before = path.read_bytes()

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        save_letter(path, "lost words")
    monkeypatch.undo()
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [path.name]


def test_a_save_over_a_file_that_changed_since_it_was_opened_is_refused(tmp_path):
    path = _file(tmp_path)
    opened = file_sha(path)
    path.write_text(path.read_text(encoding="utf-8").replace("Hi Acme", "Hello Acme"), encoding="utf-8")   # Obsidian
    with pytest.raises(Changed):
        save_letter(path, "mine", expect_sha=opened)
    assert "Hello Acme" in path.read_text(encoding="utf-8")
    save_letter(path, "mine", expect_sha=file_sha(path))   # re-opened: fine
    assert read_letter(path) == "mine"


def test_the_check_runs_on_the_body_not_the_contact_header():
    assert letter_for_check(LETTER) == "Hi Acme team,\n\nI make rewards feel good."
    assert letter_for_check("Hi there,\n\nNo header here.") == "Hi there,\n\nNo header here."


def test_archive_letter_moves_it_into_versions_and_numbers_up(tmp_path):
    path = _file(tmp_path)
    kept = archive_letter(path)
    assert not path.exists() and kept == tmp_path / ".versions" / "Cover Letter - Acme.1.md"
    assert "Hi Acme team" in kept.read_text(encoding="utf-8")
    path.write_text("second", encoding="utf-8")
    assert archive_letter(path).name == "Cover Letter - Acme.2.md"
    assert sorted(p.name for p in (tmp_path / ".versions").iterdir()) == ["Cover Letter - Acme.1.md", "Cover Letter - Acme.2.md"]


def test_archive_cv_files_moves_the_whole_draft_and_deletes_nothing(tmp_path):
    for name in ("Jamie Rivera CV - Audio.docx", "Jamie Rivera CV - Audio.pdf", "Jamie Rivera CV - Audio.warnings.log",
                 "adapted.json", ".adapted.rendered.json", "Cover Letter - Acme.md", "notes.txt"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    moved = archive_cv_files(tmp_path, docx=tmp_path / "Jamie Rivera CV - Audio.docx", pdf=tmp_path / "Jamie Rivera CV - Audio.pdf")
    left = sorted(p.name for p in tmp_path.iterdir() if p.is_file())
    assert left == ["Cover Letter - Acme.md", "notes.txt"]   # the letter and anything else stay
    kept = sorted(p.name for p in (tmp_path / ".versions").iterdir())
    assert kept == [".adapted.rendered.1.json", "Jamie Rivera CV - Audio.1.docx", "Jamie Rivera CV - Audio.1.pdf",
                    "Jamie Rivera CV - Audio.warnings.1.log", "adapted.1.json"]
    assert len(moved) == 5
    assert (tmp_path / ".versions" / "adapted.1.json").read_text(encoding="utf-8") == "adapted.json"


def test_archive_cv_files_rolls_back_when_a_move_fails(tmp_path, monkeypatch):
    docx, pdf = tmp_path / "A.docx", tmp_path / "A.pdf"
    docx.write_text("d")
    pdf.write_text("p")
    real = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("locked")
        real(src, dst)

    monkeypatch.setattr(vault_edit.os, "replace", flaky)
    with pytest.raises(OSError):
        archive_cv_files(tmp_path, docx=docx, pdf=pdf)
    monkeypatch.undo()
    assert docx.read_text() == "d" and pdf.read_text() == "p"


def test_the_lock_is_exclusive_and_released(tmp_path):
    lock = str(tmp_path / "job-hunt.lock")
    with vault_lock(lock, wait=0.2):
        with pytest.raises(VaultBusy):
            with vault_lock(lock, wait=0.2):
                pass
    with vault_lock(lock, wait=0.2):   # free again
        pass


def test_no_lock_path_means_writes_are_off():
    with pytest.raises(VaultWritesOff):
        with vault_lock(None):
            pass


def test_the_letter_checker_runs_the_generators_checks_on_the_body_only():
    check = vault_edit.make_letter_checker(allowed_urls=["https://owner.test"], banned_phrases=["synergy"],
                                           cv_facts="Shipped 12 games in 2019.")
    row = {"title": "Audio Lead", "description": "We ship games."}
    clean = check("Jamie Rivera\nr@x.test\nVancouver\n\nHi team, I've shipped 12 games in 2019.", row)
    assert clean["errors"] == [] and clean["words"] > 5   # the header's email isn't a "contact detail in the body"
    bad = check("Hi team; synergy. See https://other.test and I shipped 99 games.", row)
    assert any("banned phrase: synergy" in e for e in bad["errors"])
    assert any("https://other.test" in e for e in bad["errors"])
    assert any("99" in e for e in bad["errors"])
    assert any("semicolon" in w for w in bad["warnings"])


def test_without_cv_facts_the_number_check_is_skipped():
    check = vault_edit.make_letter_checker(allowed_urls=[], banned_phrases=[], cv_facts=None)
    assert check("Hi, I shipped 99 games.", {"title": "x", "description": "y"})["errors"] == []
