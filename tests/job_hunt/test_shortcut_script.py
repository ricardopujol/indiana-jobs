"""The Desktop shortcut setup script for the CV drafts folder. It is parsed here, never run."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "setup_job_applications_shortcut.ps1"
TEXT = SCRIPT.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell") is None, reason="Windows PowerShell only")
def test_the_script_parses():
    command = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
               f"'{SCRIPT}', [ref]$null, [ref]$e); if ($e -and $e.Count) {{ $e | ForEach-Object {{ $_.Message }}; exit 1 }}")
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


def test_it_points_the_desktop_shortcut_at_the_cv_drafts_folder_and_pins_it_to_quick_access():
    # The folder comes from -Target or JOB_HUNT_CV_DRAFTS: no owner's path is written in the script.
    assert "$env:JOB_HUNT_CV_DRAFTS" in TEXT and r"C:\Users" not in TEXT
    assert "Job Applications" in TEXT and ".lnk" in TEXT
    assert "WScript.Shell" in TEXT and "CreateShortcut" in TEXT
    assert "pintohome" in TEXT and "679f85cb-0220-4080-b29b-5540cc05aab6" in TEXT   # the Quick Access folder


def test_the_pin_path_avoids_split_path_literalpath_with_parent():
    # Windows PowerShell 5.1 has no parameter set for Split-Path -LiteralPath -Parent: the first real run
    # (2026-11-08) made the shortcut, then failed to pin with "Parameter set cannot be resolved".
    code = "\n".join(line for line in TEXT.splitlines() if not line.lstrip().startswith("#"))
    # Any Split-Path call that has both -LiteralPath and -Parent, in either order, is the bug.
    for call in re.findall(r"Split-Path[^\n|;)]*", code, flags=re.IGNORECASE):
        assert not (re.search(r"-LiteralPath\b", call, re.I) and re.search(r"-Parent\b", call, re.I)), call
    assert "[IO.Path]::GetDirectoryName(" in code


def test_it_is_idempotent_and_deletes_nothing():
    for word in ("Remove-Item", "del ", "rmdir", "Remove-ItemProperty", "Unregister"):
        assert word not in TEXT, word
    assert "already" in TEXT.lower()                    # it says so when there's nothing to do
    assert TEXT.index("Test-Path -LiteralPath $Target") < TEXT.index("CreateShortcut")   # checks the folder first


def test_it_changes_nothing_with_whatif_and_makes_no_network_call():
    assert "SupportsShouldProcess" in TEXT and "$PSCmdlet.ShouldProcess" in TEXT
    for word in ("Invoke-WebRequest", "Invoke-RestMethod", "curl", "Start-BitsTransfer", "Net.WebClient"):
        assert word not in TEXT, word


# --- it is run for real, against temp folders (never the Desktop, never Quick Access) ---------------------------------

windows_only = pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell") is None,
                                  reason="Windows PowerShell only")


def _run(*args):
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
                           "-NoPin", *args], capture_output=True, text=True, timeout=120)


def _link_target(link):
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                           f"(New-Object -ComObject WScript.Shell).CreateShortcut('{link}').TargetPath"],
                          capture_output=True, text=True, timeout=60)
    return done.stdout.strip()


@pytest.fixture
def folders(tmp_path):
    target, desktop = tmp_path / "CV drafts", tmp_path / "Desktop"
    target.mkdir()
    desktop.mkdir()
    return target, desktop


@windows_only
def test_it_creates_the_shortcut_and_a_second_run_says_it_is_already_there(folders):
    target, desktop = folders
    first = _run("-Target", str(target), "-ShortcutFolder", str(desktop))
    assert first.returncode == 0, first.stderr
    link = desktop / "Job Applications.lnk"
    assert link.exists() and _link_target(link).lower() == str(target).lower()
    second = _run("-Target", str(target), "-ShortcutFolder", str(desktop))
    assert second.returncode == 0 and "already points at the folder" in second.stdout


@windows_only
def test_it_refuses_to_overwrite_a_shortcut_that_points_elsewhere_and_says_so(folders, tmp_path):
    target, desktop = folders
    elsewhere = tmp_path / "Elsewhere"
    elsewhere.mkdir()
    assert _run("-Target", str(elsewhere), "-ShortcutFolder", str(desktop)).returncode == 0   # a shortcut with that name
    done = _run("-Target", str(target), "-ShortcutFolder", str(desktop))
    assert done.returncode != 0
    assert "points to" in done.stderr + done.stdout and str(elsewhere) in done.stderr + done.stdout
    assert _link_target(desktop / "Job Applications.lnk").lower() == str(elsewhere).lower()   # untouched


@windows_only
def test_whatif_creates_nothing(folders):
    target, desktop = folders
    done = _run("-Target", str(target), "-ShortcutFolder", str(desktop), "-WhatIf")
    assert done.returncode == 0 and not (desktop / "Job Applications.lnk").exists()


@windows_only
def test_it_refuses_without_a_target_and_names_the_env_variable(folders, monkeypatch):
    _, desktop = folders
    monkeypatch.delenv("JOB_HUNT_CV_DRAFTS", raising=False)
    done = _run("-ShortcutFolder", str(desktop))
    assert done.returncode != 0 and "JOB_HUNT_CV_DRAFTS" in done.stderr + done.stdout
    assert not (desktop / "Job Applications.lnk").exists()


@windows_only
def test_it_refuses_when_the_folder_does_not_exist_yet(folders, tmp_path):
    _, desktop = folders
    done = _run("-Target", str(tmp_path / "nope"), "-ShortcutFolder", str(desktop))
    assert done.returncode != 0 and "doesn't exist yet" in done.stderr + done.stdout
    assert not (desktop / "Job Applications.lnk").exists()
