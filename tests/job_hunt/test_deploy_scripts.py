"""The VPS files for the Telegram listener: shell syntax, the shared lock, and the always-on unit."""

import re
import subprocess
from pathlib import Path

import pytest

VPS = Path(__file__).resolve().parents[2] / "deploy" / "vps"
HUNT_SH = VPS / "hunt.sh"
BOT_SH = VPS / "bot.sh"
UNIT = VPS / "systemd" / "job-hunt-bot.service"


def _text(path):
    return path.read_text(encoding="utf-8")


def _bash_syntax_check(script):
    """`bash -n` reading the script from stdin, with the bash the loop tests found. None when there is none."""
    from tests.job_hunt.test_bot_loop import BASH

    if BASH is None:
        return None
    return subprocess.run([BASH, "-n"], input=script.read_text(encoding="utf-8"), capture_output=True, text=True,
                          timeout=20)


@pytest.mark.parametrize("script", [HUNT_SH, BOT_SH])
def test_the_scripts_parse(script):
    done = _bash_syntax_check(script)
    if done is None:
        pytest.skip("no working bash here")
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("script", [HUNT_SH, BOT_SH, VPS / "vault-lib.sh"])
def test_the_scripts_use_unix_line_endings(script):
    assert b"\r" not in script.read_bytes()


def test_hunt_sh_has_a_bot_mode_that_runs_the_queue_under_the_same_lock_and_git_flow():
    text = _text(HUNT_SH)
    assert re.search(r"bot\)\s*CMD=\(hunt bot work\)", text)
    assert "usage: $0 <run|pdf|bot|recheck [--apply]>" in text
    # the mode shares everything below the case: the lock, the pull, the container, the commit and push of Job Hunt/
    assert text.count("flock") == 1 and "sync_vault || exit 1" in text and 'NOTES_DIR="Job Hunt"' in text


def test_bot_sh_is_the_poll_loop_that_hands_work_to_hunt_sh_bot_and_never_takes_the_lock_itself():
    text = _text(BOT_SH)
    assert '"$HUNT_SH" bot' in text and 'HUNT_SH="${JOB_HUNT_HUNT_SH:-$HERE/hunt.sh}"' in text   # work runs through hunt.sh
    assert "hunt bot poll" in text and "10)" in text   # exit 10 means "a press was queued"
    assert "flock" not in text.replace("hunt.sh", "")   # the lock is hunt.sh's, so a press never races a run
    assert '-v "$STATE":/app/state' in text and ":/vault" not in text   # the poll never touches the vault


def test_the_unit_is_always_on_restarts_and_alerts_like_the_other_job_hunt_units():
    text = _text(UNIT)
    assert "Restart=always" in text and "OnFailure=job-hunt-failure@%n.service" in text
    assert "ExecStart=/opt/job-hunt/cv-pipeline/deploy/vps/bot.sh" in text
    assert "Type=simple" in text and "WantedBy=multi-user.target" in text
    # a normal stop must not look like a failure, and the stop timeout must outlast the container stop timeouts
    assert "SuccessExitStatus=143" in text
    timeout = int(re.search(r"TimeoutStopSec=(\d+)", text).group(1))
    assert timeout > 10 + 30
    assert b"\r" not in UNIT.read_bytes()


def test_every_systemd_unit_is_lf_and_git_pins_it():
    # A core.autocrlf checkout once wrote CRLF unit files; systemd on the VPS reads the git clone, but the rule
    # in .gitattributes keeps every checkout LF (Miguel, PR #22).
    units = sorted((VPS / "systemd").glob("*.service")) + sorted((VPS / "systemd").glob("*.timer"))
    assert len(units) >= 6
    for unit in units:
        assert b"\r" not in unit.read_bytes(), unit.name
        rel = unit.relative_to(VPS.parents[1]).as_posix()
        done = subprocess.run(["git", "-C", str(VPS.parents[1]), "check-attr", "eol", "--", rel],
                              capture_output=True, text=True, timeout=30)
        assert done.returncode == 0 and done.stdout.strip().endswith("eol: lf"), done.stdout + done.stderr


DASHBOARD_UNIT = VPS / "systemd" / "job-hunt-dashboard.service"


def test_hunt_sh_commits_dashboard_changes_with_the_words_the_work_pass_left():
    text = _text(HUNT_SH)
    # the dashboard has no git: `hunt bot work` leaves its words in a file and the commit says them (run for real in
    # test_vault_lib.py); no database query in the shell
    assert 'MSG_FILE="$STATE/job_hunt/commit-message"' in text and 'commit_message "$MODE" "$MSG_FILE"' in text
    assert "sqlite3" not in text
    assert text.count("flock") == 1   # still the one lock, taken once


def test_the_dashboard_unit_gets_only_the_lock_file_not_the_whole_lock_directory():
    text = _text(DASHBOARD_UNIT)
    lock = hunt_lock_path()
    assert lock == "/run/lock/job-hunt.lock"   # the file hunt.sh flocks is the one that's mounted in
    assert f"ExecStartPre=/usr/bin/touch {lock}" in text   # docker would make a directory of a missing file
    assert f"-v {lock}:/job-hunt.lock" in text and "JOB_HUNT_LOCK=/job-hunt.lock" in text
    assert "-v /run/lock:" not in text and "-v /run/lock " not in text


def hunt_lock_path():
    return re.search(r'LOCK="\$\{JOB_HUNT_LOCK:-([^}]+)\}"', _text(HUNT_SH)).group(1)


def test_the_job_container_drops_capabilities_privilege_gain_and_caps_processes():
    """Miguel I1: Chromium renders third-party pages in the container that holds the keys."""
    run = re.search(r"docker run (.*?)\"\$IMAGE\"", _text(HUNT_SH), re.S).group(1)
    assert "--cap-drop ALL" in run and "--security-opt no-new-privileges" in run and "--pids-limit 512" in run
    added = re.findall(r"--cap-add (\S+)", run)
    assert sorted(added) == ["CHOWN", "DAC_OVERRIDE", "FOWNER"]   # only what writing the mounted files needs
