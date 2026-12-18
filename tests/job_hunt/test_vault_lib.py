"""deploy/vps/vault-lib.sh, run for real in bash against throwaway git repos: the commit message and the conflict guard.

hunt.sh sources this file. Skipped when there's no working bash or git here.
"""

import shutil
import subprocess
import textwrap

import pytest

from tests.job_hunt.test_bot_loop import BASH, VPS, _posix

LIB = VPS / "vault-lib.sh"
HUNT = VPS / "hunt.sh"
pytestmark = [pytest.mark.skipif(BASH is None, reason="no working bash 5 here"),
              pytest.mark.skipif(shutil.which("git") is None, reason="no git")]


def _sh(script, cwd=None):
    done = subprocess.run([BASH, "-c", textwrap.dedent(script)], capture_output=True, text=True, timeout=120, cwd=cwd)
    return done.returncode, done.stdout.strip(), done.stderr.strip()


def _git(*args, cwd):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false", *args],
                   check=True, capture_output=True, text=True, timeout=60)


def _msg(mode, file_text=None, tmp_path=None):
    f = tmp_path / "commit-message"
    if file_text is not None:
        f.write_text(file_text, encoding="utf-8", newline="\n")
    return _sh(f'. "{_posix(LIB)}"; commit_message {mode} "{_posix(f)}"')


# --- the commit message --------------------------------------------------------------------------------------------------

def test_a_bot_pass_with_dashboard_words_commits_with_them(tmp_path):
    code, out, _ = _msg("bot", "dashboard saved the cover letter", tmp_path)
    assert (code, out) == (0, "job-hunt: dashboard saved the cover letter")


def test_other_passes_and_a_bot_pass_with_nothing_keep_the_timed_message(tmp_path):
    for mode, text in (("bot", None), ("bot", ""), ("run", "dashboard saved the cover letter"), ("pdf", "dashboard x")):
        code, out, _ = _msg(mode, text, tmp_path)
        assert code == 0 and out.startswith(f"job-hunt: {mode} 20") and out.endswith("Z"), (mode, text, out)


def test_the_words_are_one_line_and_capped(tmp_path):
    _, out, _ = _msg("bot", "dashboard " + "x" * 400 + "\nsecond line\r\n", tmp_path)
    assert "\n" not in out and out.startswith("job-hunt: dashboard xxx") and len(out) <= len("job-hunt: ") + 200


# --- the conflict guard, with a real autostash conflict ----------------------------------------------------------------------

def _repos(tmp_path):
    """origin (bare), `pc` (the owner's Obsidian clone) and `vps` (the vault clone the dashboard writes into)."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, timeout=60)
    pc, vps = tmp_path / "pc", tmp_path / "vps"
    subprocess.run(["git", "clone", "-q", str(origin), str(pc)], check=True, capture_output=True, timeout=60)
    folder = pc / "Job Hunt" / "CV drafts" / "001 - Acme"
    folder.mkdir(parents=True)
    (folder / "Cover Letter - Acme.md").write_text("---\ntags: x\n---\n\nHi team,\n\nOriginal body.\n\n---\n\nfooter\n",
                                                   encoding="utf-8", newline="\n")
    _git("checkout", "-q", "-b", "main", cwd=pc)
    _git("add", "-A", cwd=pc)
    _git("commit", "-q", "-m", "start", cwd=pc)
    _git("push", "-q", "-u", "origin", "main", cwd=pc)
    subprocess.run(["git", "clone", "-q", str(origin), str(vps)], check=True, capture_output=True, timeout=60)
    return pc, vps


def _letter(repo):
    return repo / "Job Hunt" / "CV drafts" / "001 - Acme" / "Cover Letter - Acme.md"


def _guard(vps):
    return _sh(f'. "{_posix(LIB)}"; vault_conflicted "{_posix(vps)}" "Job Hunt" && echo CONFLICT || echo CLEAN')[1]


def test_a_clean_vault_is_not_conflicted_and_a_dashboard_edit_alone_is_fine(tmp_path):
    pc, vps = _repos(tmp_path)
    _letter(vps).write_text(_letter(vps).read_text(encoding="utf-8").replace("Original", "Dashboard"), encoding="utf-8", newline="\n")
    assert _guard(vps) == "CLEAN"


def test_an_autostash_conflict_with_his_obsidian_edit_is_caught_before_anything_is_committed(tmp_path):
    pc, vps = _repos(tmp_path)
    # the dashboard edits the letter in the vault clone (uncommitted) ...
    _letter(vps).write_text(_letter(vps).read_text(encoding="utf-8").replace("Original body.", "Dashboard body."),
                            encoding="utf-8", newline="\n")
    # ... while the owner edits the same line in Obsidian and pushes
    _letter(pc).write_text(_letter(pc).read_text(encoding="utf-8").replace("Original body.", "Obsidian body."),
                           encoding="utf-8", newline="\n")
    _git("commit", "-q", "-am", "his edit", cwd=pc)
    _git("push", "-q", cwd=pc)
    # hunt.sh's pull
    pulled = subprocess.run(["git", "-C", str(vps), "pull", "--rebase", "--autostash", "-X", "ours"], capture_output=True,
                            text=True, timeout=60)
    text = _letter(vps).read_text(encoding="utf-8")
    assert "<<<<<<<" in text, (pulled.stdout, pulled.stderr)   # the premise: git left markers in his letter
    assert _guard(vps) == "CONFLICT"
    # and without the guard the commit stage would have committed the markers:
    _git("add", "-A", "--", "Job Hunt", cwd=vps)
    staged = subprocess.run(["git", "-C", str(vps), "diff", "--cached"], capture_output=True, text=True, timeout=60).stdout
    assert "<<<<<<<" in staged or _guard(vps) == "CONFLICT"


def test_a_conflict_marker_in_an_untracked_file_is_caught_too(tmp_path):
    pc, vps = _repos(tmp_path)
    (vps / "Job Hunt" / "note.md").write_text("a\n<<<<<<< Updated upstream\nb\n=======\nc\n>>>>>>> Stashed changes\n", encoding="utf-8")
    assert _guard(vps) == "CONFLICT"


def test_markdown_that_merely_looks_like_a_rule_is_not_a_conflict(tmp_path):
    pc, vps = _repos(tmp_path)
    (vps / "Job Hunt" / "note.md").write_text("Title\n=======\n\n> quote\n>> nested\n---\n", encoding="utf-8")
    assert _guard(vps) == "CLEAN"


# --- hunt.sh uses both ---------------------------------------------------------------------------------------------------------

def test_hunt_sh_checks_for_conflicts_after_the_pull_and_again_before_it_commits():
    text = HUNT.read_text(encoding="utf-8")
    assert '. "$HERE/vault-lib.sh"' in text
    pull = text.index("sync_vault() {")
    assert "vault_conflicted" in text[pull:text.index("# A TERM")]   # inside the pull
    commit_stage = text.index('git -C "$VAULT" add -A')
    assert "vault_conflicted" in text[commit_stage - 700:commit_stage]   # and right before the add
    assert "commit_message" in text[commit_stage:] and "commit-message" in text
