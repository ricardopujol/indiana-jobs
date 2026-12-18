"""Pins the Task Scheduler settings the review asked for (Miguel Y1-Y4, Y7, S12); on Windows the runner also really runs."""

import os
import shutil
import sys
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
REGISTER = (SCRIPTS / "register_micro1_task.ps1").read_text(encoding="utf-8")
RUNNER = (SCRIPTS / "run_micro1_fetch.ps1").read_text(encoding="utf-8")


def test_the_task_runs_the_wrapper_hidden_through_powershell():
    assert ('-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`"' in REGISTER)
    assert 'New-ScheduledTaskAction -Execute "powershell.exe"' in REGISTER
    assert r'scripts\run_micro1_fetch.ps1' in REGISTER and '-Python `"$Python`"' in REGISTER  # python baked in


def test_the_task_survives_a_laptop_on_battery_without_network_or_asleep():
    for flag in ("-StartWhenAvailable", "-AllowStartIfOnBatteries", "-DontStopIfGoingOnBatteries",
                 "-RunOnlyIfNetworkAvailable", "-RestartCount 3", "-RestartInterval (New-TimeSpan -Minutes 10)"):
        assert flag in REGISTER, flag


def test_registration_checks_the_repo_and_the_python_before_registering():
    assert "Test-Path -LiteralPath $RepoPath" in REGISTER
    assert "WindowsApps" in REGISTER
    assert 'import src.job_hunt.cli' in REGISTER
    assert REGISTER.index("import src.job_hunt.cli") < REGISTER.index("Register-ScheduledTask")


def test_the_wrapper_logs_skips_off_develop_runs_the_command_and_exits_with_its_code():
    assert r"state\job_hunt" in RUNNER and "micro1-fetch.log" in RUNNER
    assert "$KeepLines = 500" in RUNNER and "Select-Object -Last $KeepLines" in RUNNER
    assert "branch --show-current" in RUNNER and '-ne "develop"' in RUNNER
    assert "-m src.cli hunt fetch-micro1" in RUNNER and "2>&1" in RUNNER
    assert "$code = $LASTEXITCODE" in RUNNER and RUNNER.rstrip().endswith("exit $code")


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell") is None, reason="Windows PowerShell only")
def test_the_registration_defaults_the_repo_path_to_its_own_checkout_under_windows_powershell(tmp_path):
    # Dexter 5: $PSScriptRoot is empty inside param() defaults under 5.1. A copy with no runner next to it stops at
    # the runner check, before any Python check or registration, and that message names the folder it resolved.
    repo = tmp_path / "repo with space"
    (repo / "scripts").mkdir(parents=True)
    script = repo / "scripts" / "register_micro1_task.ps1"
    shutil.copy(SCRIPTS / "register_micro1_task.ps1", script)
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-File", str(script), "-TaskName", "job-hunt test never registered"],
                            capture_output=True, text=True, timeout=60)
    out = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0
    assert "Missing" in out and str(repo / "scripts" / "run_micro1_fetch.ps1").lower() in out.lower(), out
    assert r"C:\Users" not in REGISTER


def test_the_task_passes_the_repo_path_and_trims_a_trailing_backslash():
    assert '-RepoPath `"$RepoPath`""' in REGISTER
    # "C:\repo\" would escape the closing quote of the -RepoPath argument.
    assert REGISTER.index("$RepoPath.TrimEnd(") < REGISTER.index("$arguments =")


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell") is None or shutil.which("git") is None,
                    reason="Windows PowerShell and git only")
@pytest.mark.parametrize("pass_repo_path", [False, True], ids=["default-repo-path", "explicit-repo-path"])
def test_the_wrapper_runs_under_windows_powershell_and_logs_a_skip_off_develop(tmp_path, pass_repo_path):
    # Windows PowerShell 5.1 leaves $PSScriptRoot empty inside param() defaults; the first
    # scheduled run died there with exit 1 and no log (2026-11-07). The explicit case is what
    # the task passes, from a folder with a space in its name.
    repo = tmp_path / "repo with space"
    (repo / "scripts").mkdir(parents=True)
    runner = repo / "scripts" / "run_micro1_fetch.ps1"
    shutil.copy(SCRIPTS / "run_micro1_fetch.ps1", runner)
    args = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(runner), "-Python", "python"]
    if pass_repo_path:
        args += ["-RepoPath", str(repo)]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    result = subprocess.run(args, capture_output=True, text=True, timeout=60, env=env)
    assert result.returncode == 3, result.stdout + result.stderr  # the temp folder isn't a checkout on develop
    log = (repo / "state" / "job_hunt" / "micro1-fetch.log").read_text(encoding="utf-8-sig")
    assert "skipped:" in log and str(repo).lower() in log.lower()
