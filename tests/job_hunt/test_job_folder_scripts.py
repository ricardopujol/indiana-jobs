"""The PC scripts behind the dashboard's "Open folder" link: the jobhunt:// link handler, the folder sync and the
link registration. They run with -WhatIf here (or against a stand-in ssh): never the real registry, never the VPS,
never an Explorer window."""

import io
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.parse
import uuid
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
OPEN = SCRIPTS / "open_job_folder.ps1"
SYNC = SCRIPTS / "sync_applications.ps1"
REGISTER = SCRIPTS / "register_job_folder_link.ps1"

windows_only = pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell") is None,
                                  reason="Windows PowerShell only")


def _ps(script, *args, env=None):
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                           str(script), *args], capture_output=True, timeout=120, env=env)
    return done.returncode, done.stdout.decode("utf-8", errors="replace").strip(), \
        done.stderr.decode("utf-8", errors="replace").strip()


def _open(url, root, *extra):
    return _ps(OPEN, "-Url", url, "-Root", str(root), "-WhatIf", *extra)


def _url(name):
    return "jobhunt://open/" + urllib.parse.quote(name, safe="")


@windows_only
@pytest.mark.parametrize("script", [OPEN, SYNC, REGISTER])
def test_the_scripts_parse(script):
    command = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
               f"'{script}', [ref]$null, [ref]$e); if ($e -and $e.Count) {{ $e | ForEach-Object {{ $_.Message }}; exit 1 }}")
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


# --- the link handler: what it opens ----------------------------------------------------------------------------------

@pytest.fixture
def root(tmp_path):
    r = tmp_path / "applications"
    r.mkdir()
    return r


@windows_only
@pytest.mark.parametrize("name", ["001 - Acme - Sound Designer", "031 - Студия, Ltd - Звукорежиссёр",
                                  "012 - Acme - Audio (100% Remote)"])
def test_a_synced_job_folder_is_opened(root, name):
    (root / name).mkdir()
    code, out, err = _open(_url(name), root)
    assert code == 0, err
    assert out.lower() == f"open {root / name}".lower()


@windows_only
def test_a_raw_cyrillic_name_and_one_trailing_slash_are_accepted(root):
    name = "031 - Студия - Звукорежиссёр"
    (root / name).mkdir()
    assert _open("jobhunt://open/" + name, root)[1].lower() == f"open {root / name}".lower()
    assert _open(_url(name) + "/", root)[1].lower() == f"open {root / name}".lower()
    assert _open("JOBHUNT://OPEN/" + urllib.parse.quote(name), root)[1].lower() == f"open {root / name}".lower()


@windows_only
def test_a_missing_folder_is_synced_first_when_a_host_is_given_else_root_is_opened(root):
    name = "037 - Acme - Not Yet"
    assert _open(_url(name), root, "-SshHost", "vps")[1].lower() == f"sync then open {root / name}".lower()
    code, out, _ = _open(_url(name), root)
    assert code == 0 and out.lower() == f"not synced: open {root}".lower()


@windows_only
def test_a_name_of_exactly_200_characters_is_accepted(root):
    code, out, _ = _open(_url("x" * 200), root)
    assert code == 0 and out.startswith("not synced:")


REJECTS = [
    ("", "not a jobhunt://open/ link"),
    ("jobhunt://open", "not a jobhunt://open/ link"),
    ("http://open/x", "not a jobhunt://open/ link"),
    ("jobhunt://delete/x", "not a jobhunt://open/ link"),
    ("jobhunt://open/", "empty name"),
    ("jobhunt://open/%20%20", "empty name"),
    ("jobhunt://open/.", "dot name"),
    ("jobhunt://open/..", "dot name"),
    ("jobhunt://open/%2E%2E", "dot name"),
    ("jobhunt://open/..%2F..", "bad character"),
    ("jobhunt://open/a%2Fb", "bad character"),
    ("jobhunt://open/a%5Cb", "bad character"),
    ("jobhunt://open/..%5C..%5CWindows", "bad character"),
    ("jobhunt://open/a/b", "extra path parts"),
    ("jobhunt://open/a//", "extra path parts"),
    ("jobhunt://open/../x", "extra path parts"),
    ("jobhunt://open/C:", "bad character"),
    ("jobhunt://open/a*b", "bad character"),
    ("jobhunt://open/a%3Fb", "bad character"),
    ("jobhunt://open/a?b", "bad character"),
    ("jobhunt://open/a%22b", "bad character"),
    ("jobhunt://open/a%3Cb", "bad character"),
    ("jobhunt://open/a%3Eb", "bad character"),
    ("jobhunt://open/a%7Cb", "bad character"),
    ("jobhunt://open/a%00b", "control character"),
    ("jobhunt://open/a%0Ab", "control character"),
    ("jobhunt://open/a%1Fb", "control character"),
    ("jobhunt://open/" + "x" * 201, "too long"),
    ("jobhunt://open/NUL", "reserved name"),
    ("jobhunt://open/com1.txt", "reserved name"),
    ("jobhunt://open/CONIN%24", "reserved name"),            # Dexter #6
    ("jobhunt://open/CONOUT%24", "reserved name"),
    ("jobhunt://open/COM%C2%B9", "reserved name"),            # COM¹
    ("jobhunt://open/lpt%C2%B3.txt", "reserved name"),        # LPT³ with an extension
    ("jobhunt://open/NUL%20.txt", "reserved name"),           # "NUL .txt" is NUL to Windows
    ("jobhunt://open/NUL%20", "reserved name"),               # a trailing space
    ("jobhunt://open/con.tar.gz", "reserved name"),
]


@windows_only
@pytest.mark.parametrize("name", ["COM0", "Console - Sound Designer", "NULL", "LPT10"])
def test_names_that_only_look_reserved_are_accepted(root, name):
    code, out, _ = _open(_url(name), root)
    assert code == 0 and out.startswith("not synced:"), out


@windows_only
def test_a_drive_root_as_root_keeps_its_backslash(tmp_path):
    # Dexter #9: "D:" would make every link fail ("D:\x"'s parent is "D:\", not "D:").
    drive = Path(tmp_path.anchor)
    name = f"zz-not-there-{uuid.uuid4().hex}"
    code, out, _ = _open(_url(name), drive, "-SshHost", "vps")
    assert code == 0 and out.lower() == f"sync then open {drive / name}".lower()
    assert _open(_url(name), drive)[1].lower() == f"not synced: open {drive}".lower()


@windows_only
def test_a_link_does_not_start_a_second_sync_within_the_cooldown(root):
    # Dexter #3 / Miguel Y4: any web page can fire links with random names; each one would start a full sync.
    stamp = root / ".last-link-sync"
    stamp.write_text("", encoding="ascii")
    name = "040 - Acme - Missing"
    code, out, _ = _open(_url(name), root, "-SshHost", "vps")
    assert code == 0 and out.lower() == f"recently synced: open {root}".lower()
    old = time.time() - 120
    os.utime(stamp, (old, old))
    assert _open(_url(name), root, "-SshHost", "vps")[1].lower() == f"sync then open {root / name}".lower()


@windows_only
@pytest.mark.parametrize("url,reason", REJECTS)
def test_anything_else_is_rejected_with_its_reason_and_nothing_opened(root, url, reason):
    code, out, _ = _open(url, root, "-SshHost", "vps")
    assert code == 1
    assert out == f"reject: {reason}"


@windows_only
def test_a_file_with_the_jobs_name_is_never_opened(root):
    (root / "001 - Acme - CV.docx").write_text("x")
    code, out, _ = _open(_url("001 - Acme - CV.docx"), root, "-SshHost", "vps")
    assert code == 1 and out == "reject: not a folder"


@windows_only
@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(name=st.text(st.characters(blacklist_categories=("Cs",)) | st.sampled_from(". %/\\:"), min_size=1, max_size=40))
def test_any_accepted_name_stays_directly_under_root(root, name):
    code, out, _ = _open(_url(name), root, "-SshHost", "vps")
    if code == 1:
        assert out.startswith("reject: ")
        return
    assert code == 0 and out.startswith("sync then open "), out
    target = Path(out[len("sync then open "):])
    assert str(target.parent).lower() == str(root).lower()


@pytest.mark.parametrize("script", [OPEN, SYNC, REGISTER])
def test_the_scripts_are_ascii_so_windows_powershell_reads_them_right(script):
    # Windows PowerShell 5.1 reads a file without a BOM as the ANSI code page: any other character is mangled.
    assert script.read_bytes().isascii()


# --- the extractor: Windows tar.exe can't write names outside the ANSI code page, so Python's tarfile does it ----------

VPS_TIME = 1_700_000_000          # the VPS file times in the archives (tar keeps them)
OLD = VPS_TIME - 100_000           # a local file older than any of them


def _pax(path, files, *, extra=(), mtime=VPS_TIME):
    """A pax archive like GNU tar on the VPS writes: './' names, UTF-8, folders first. `files` maps name -> text."""
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as t:
        for name in sorted({str(Path(n).parent).replace("\\", "/") for n in files} - {"."}):
            info = tarfile.TarInfo("./" + name)
            info.type, info.mtime = tarfile.DIRTYPE, mtime
            t.addfile(info)
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo("./" + name)
            info.size, info.mtime = len(data), mtime
            t.addfile(info, io.BytesIO(data))
        for info in extra:
            t.addfile(info)
    return path


def _local(path, text, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def test_the_extractor_adds_and_replaces_an_older_untouched_file_and_keeps_cyrillic_names(tmp_path):
    from scripts.extract_applications import extract
    archive = _pax(tmp_path / "a.tar", {"001 - Acme - Sound Designer/CV.docx": "new",
                                        "031 - Студия, Ltd - Звукорежиссёр/CV.docx": "cv"})
    dest = tmp_path / "applications"
    cv = _local(dest / "001 - Acme - Sound Designer" / "CV.docx", "old", OLD)
    _local(dest / "mine.txt", "mine", OLD)
    result = extract(archive, dest)
    assert (result.new, result.updated, result.failed) == (1, 1, [])
    assert cv.read_text(encoding="utf-8") == "new" and abs(cv.stat().st_mtime - VPS_TIME) < 1   # the VPS's time
    assert (dest / "031 - Студия, Ltd - Звукорежиссёр" / "CV.docx").read_text(encoding="utf-8") == "cv"
    assert (dest / "mine.txt").read_text(encoding="utf-8") == "mine"


def test_an_unchanged_archive_member_leaves_a_local_edit_alone(tmp_path):
    # Dexter #1: the second sync of the same archive used to overwrite an edit made on the PC.
    from scripts.extract_applications import extract
    archive = _pax(tmp_path / "a.tar", {"001 - Acme/CV.docx": "vps"})
    dest = tmp_path / "applications"
    assert extract(archive, dest).new == 1
    cv = _local(dest / "001 - Acme" / "CV.docx", "edited", VPS_TIME + 500)    # edited in Word after the sync
    result = extract(archive, dest)
    assert cv.read_text(encoding="utf-8") == "edited"
    assert (result.kept_local, result.updated, result.conflicts) == (1, 0, [])


def test_a_newer_member_replaces_a_local_file_nobody_touched(tmp_path):
    from scripts.extract_applications import extract
    dest = tmp_path / "applications"
    extract(_pax(tmp_path / "a.tar", {"001 - Acme/CV.docx": "v1"}), dest)
    result = extract(_pax(tmp_path / "b.tar", {"001 - Acme/CV.docx": "v2"}, mtime=VPS_TIME + 60), dest)
    assert (dest / "001 - Acme" / "CV.docx").read_text(encoding="utf-8") == "v2"
    assert (result.updated, result.unchanged) == (1, 0)
    assert extract(_pax(tmp_path / "b.tar", {"001 - Acme/CV.docx": "v2"}, mtime=VPS_TIME + 60), dest).unchanged == 1


def test_when_both_sides_changed_the_local_file_stays_and_the_vps_copy_goes_beside_it(tmp_path):
    from scripts.extract_applications import extract
    dest = tmp_path / "applications"
    extract(_pax(tmp_path / "a.tar", {"001 - Acme/CV.docx": "v1"}), dest)
    cv = _local(dest / "001 - Acme" / "CV.docx", "edited", VPS_TIME + 30)
    newer = _pax(tmp_path / "b.tar", {"001 - Acme/CV.docx": "v2"}, mtime=VPS_TIME + 60)
    result = extract(newer, dest)
    assert result.conflicts == ["001 - Acme/CV.docx"]
    assert cv.read_text(encoding="utf-8") == "edited"
    assert (dest / "001 - Acme" / "CV (VPS).docx").read_text(encoding="utf-8") == "v2"
    again = extract(newer, dest)                     # reported once: the next sync keeps the local file quietly
    assert (again.conflicts, again.kept_local) == ([], 1) and cv.read_text(encoding="utf-8") == "edited"


def test_without_a_record_of_the_last_sync_a_newer_local_file_is_kept(tmp_path):
    from scripts.extract_applications import extract
    dest = tmp_path / "applications"
    cv = _local(dest / "001 - Acme" / "CV.docx", "mine", VPS_TIME + 500)
    result = extract(_pax(tmp_path / "a.tar", {"001 - Acme/CV.docx": "vps"}), dest)
    assert cv.read_text(encoding="utf-8") == "mine" and result.kept_local == 1


def test_the_extractor_refuses_paths_out_of_the_folder_and_links_and_keeps_going(tmp_path):
    from scripts.extract_applications import extract
    escape = tarfile.TarInfo("../outside.txt")
    link = tarfile.TarInfo("./001 - Acme/link")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
    archive = _pax(tmp_path / "a.tar", {"001 - Acme/CV.docx": "cv"}, extra=[escape, link])
    dest = tmp_path / "applications"
    dest.mkdir()
    failed = extract(archive, dest).failed
    assert sorted(failed) == ["../outside.txt", "./001 - Acme/link"]
    assert not (tmp_path / "outside.txt").exists() and not (dest / "001 - Acme" / "link").exists()
    assert (dest / "001 - Acme" / "CV.docx").is_file()


def test_the_extractor_cli_prints_the_counts_says_what_it_could_not_write_and_exits_2(tmp_path, capsys):
    from scripts.extract_applications import main
    escape = tarfile.TarInfo("../outside.txt")
    archive = _pax(tmp_path / "a.tar", {"001 - Acme/CV.docx": "cv"}, extra=[escape])
    assert main([str(archive), str(tmp_path / "applications")]) == 2
    out = capsys.readouterr()
    assert "../outside.txt" in out.err
    assert "new 1, updated 0, unchanged 0, kept local 0, conflicts 0, skipped 1" in out.out
    assert main([str(_pax(tmp_path / "b.tar", {"002 - B/CV.docx": "cv"})), str(tmp_path / "applications")]) == 0


def test_a_cut_short_archive_is_a_clear_failure_not_a_traceback(tmp_path, capsys):
    # Miguel G5
    from scripts.extract_applications import main
    whole = _pax(tmp_path / "a.tar", {"001 - Acme/CV.docx": "x" * 5000}).read_bytes()
    cut = tmp_path / "cut.tar"
    cut.write_bytes(whole[:1500])
    assert main([str(cut), str(tmp_path / "applications")]) == 1
    assert "damaged or cut short" in capsys.readouterr().err


def test_a_python_without_the_data_filter_is_a_clear_failure(tmp_path, capsys, monkeypatch):
    # Miguel G5: tarfile's "data" filter came in Python 3.11.4; without it extract() must not run unfiltered.
    import scripts.extract_applications as extractor
    monkeypatch.delattr(extractor.tarfile, "data_filter")
    archive = _pax(tmp_path / "a.tar", {"001 - Acme/CV.docx": "cv"})
    assert extractor.main([str(archive), str(tmp_path / "applications")]) == 1
    assert "3.11.4" in capsys.readouterr().err and not (tmp_path / "applications" / "001 - Acme").exists()


# --- the sync: one tar stream over ssh, extracted here, adding and overwriting only -------------------------------------

def _stand_in_ssh(tmp_path, body):
    """A stand-in for ssh.exe: it writes its arguments to args.txt, then runs `body` (cmd.exe lines)."""
    exe = tmp_path / "ssh.cmd"
    exe.write_text(f'@echo off\r\necho %*> "{tmp_path / "args.txt"}"\r\n{body}\r\n', encoding="ascii")
    return exe


def _stand_in_ssh_sending(tmp_path, archive):
    """A stand-in ssh that writes `archive`'s bytes to its stdout, as the VPS's tar would."""
    copy = "import shutil,sys; shutil.copyfileobj(open(sys.argv[1], 'rb'), sys.stdout.buffer)"
    return _stand_in_ssh(tmp_path, f'"{sys.executable}" -c "{copy}" "{archive}"')


def _sync(dest, ssh, *extra, lock=None):
    """The sync with the stand-in ssh, its temp files in <dest's parent>/temp so the test can see them go, and a lock
    of its own so parallel test runs don't wait on each other."""
    temp = dest.parent / "temp"
    temp.mkdir(exist_ok=True)
    env = {**os.environ, "TEMP": str(temp), "TMP": str(temp)}
    return _ps(SYNC, "-SshHost", "vps", "-Dest", str(dest), "-SshExe", str(ssh), "-Python", sys.executable,
               "-LockName", lock or f"Local\\JobHuntSyncTest-{uuid.uuid4().hex}", *extra, env=env)


@pytest.fixture
def remote(tmp_path):
    """The VPS's "CV drafts" folder as its tar stream, served by a stand-in ssh."""
    names = ("001 - Acme - Sound Designer", "031 - Студия, Ltd - Звукорежиссёр")
    archive = _pax(tmp_path / "remote.tar", {f"{n}/CV.docx": f"new cv of {n}" for n in names})
    return archive, _stand_in_ssh_sending(tmp_path, archive)


@windows_only
def test_sync_whatif_shows_the_ssh_and_tar_commands_and_changes_nothing(tmp_path):
    dest = tmp_path / "applications"
    code, out, err = _ps(SYNC, "-SshHost", "vps", "-Dest", str(dest), "-WhatIf")
    assert code == 0, err
    for option in ("-n ", "-o BatchMode=yes", "-o ConnectTimeout=15", "-o ServerAliveInterval=15",
                   "-o ServerAliveCountMax=2", " vps "):
        assert option in out, option
    assert "tar --format=pax --ignore-failed-read " in out
    assert "-C '/var/lib/job-hunt/vault/Job Hunt/CV drafts' -cf - ." in out
    assert f"extract into {dest} with" in out and not dest.exists()


def _gnu_tar():
    """Git for Windows' GNU tar (Windows' own tar.exe is bsdtar, not what the VPS runs), or None."""
    git = shutil.which("git")   # <Git>\cmd\git.exe, or <Git>\mingw64\bin\git.exe from Git Bash
    if not git:
        return None
    return next((p / "usr" / "bin" / "tar.exe" for p in Path(git).resolve().parents
                 if (p / "usr" / "bin" / "tar.exe").is_file()), None)


@windows_only
@pytest.mark.skipif(_gnu_tar() is None, reason="needs Git for Windows' GNU tar")
def test_the_remote_tar_command_leaves_the_cv_editors_private_files_on_the_vps(tmp_path):
    # Miguel (PR 42): adapted.json, its rendered copy, their .versions/ copies and the editor's work files are
    # root-only on the VPS; tar can't read them, so they must never be in the archive.
    import re
    import shlex
    job = tmp_path / "drafts" / "001 - Acme - Sound Designer"
    for rel in ("CV.docx", "CV.pdf", "Cover Letter - Acme.md", ".versions/CV.1.docx", "adapted.json",
                ".adapted.rendered.json", ".versions/adapted.1.json", ".versions/.adapted.rendered.1.json",
                ".tmp-k2j4.json", ".rerender-x9/adapted.json"):
        (job / rel).parent.mkdir(parents=True, exist_ok=True)
        (job / rel).write_text(rel, encoding="utf-8")
    code, out, err = _ps(SYNC, "-SshHost", "vps", "-Dest", str(tmp_path / "applications"), "-WhatIf")
    assert code == 0, err
    args = shlex.split(re.search(r'"(tar [^"]+)"', out).group(1))
    args[args.index("-C") + 1] = (tmp_path / "drafts").as_posix()
    done = subprocess.run([str(_gnu_tar()), *args[1:]], capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        files = sorted(m.name.removeprefix("./") for m in archive.getmembers() if m.isfile())
    folder = "001 - Acme - Sound Designer"
    assert files == [f"{folder}/.versions/CV.1.docx", f"{folder}/CV.docx", f"{folder}/CV.pdf",
                     f"{folder}/Cover Letter - Acme.md"]


@windows_only
def test_sync_without_dest_extracts_into_the_repos_applications_folder():
    # Windows PowerShell 5.1 leaves $PSScriptRoot empty inside param() defaults: the default must be resolved later.
    code, out, err = _ps(SYNC, "-SshHost", "vps", "-WhatIf")
    assert code == 0, err
    assert f"extract into {SCRIPTS.parent / 'applications'} with" in out


@windows_only
def test_sync_at_a_drive_root_keeps_the_drive_roots_backslash(tmp_path):
    # Dexter #9: "D:\" trimmed to "D:" is the drive's current folder, not its root.
    drive = Path(tmp_path.anchor)
    code, out, err = _ps(SYNC, "-SshHost", "vps", "-Dest", str(drive), "-WhatIf")
    assert code == 0, err
    assert f"extract into {drive} with" in out and str(drive).endswith("\\")


@windows_only
def test_sync_copies_every_job_folder_with_its_cyrillic_name_and_keeps_local_files(tmp_path, remote):
    src, ssh = remote
    dest = tmp_path / "applications"
    _local(dest / "001 - Acme - Sound Designer" / "CV.docx", "old cv", OLD)
    _local(dest / "my notes.txt", "mine", OLD)
    code, out, err = _sync(dest, ssh)
    assert code == 0, out + err
    assert (dest / "001 - Acme - Sound Designer" / "CV.docx").read_text(encoding="utf-8") == \
        "new cv of 001 - Acme - Sound Designer"                                            # changed: overwritten
    assert (dest / "031 - Студия, Ltd - Звукорежиссёр" / "CV.docx").is_file()               # UTF-8 name round-trips
    assert (dest / "my notes.txt").read_text(encoding="utf-8") == "mine"                    # never deleted
    assert "new 1, updated 1, unchanged 0, kept local 0, conflicts 0" in out               # the counts are shown
    args = (tmp_path / "args.txt").read_text()
    assert "BatchMode=yes" in args and "vps" in args and "--format=pax" in args
    assert list((tmp_path / "temp").iterdir()) == []                                       # the temp .tar is gone


@windows_only
def test_tar_exit_1_file_changed_while_read_still_extracts_and_warns(tmp_path, remote):
    # Dexter #2: GNU tar exits 1 for "file changed as we read it"; the archive is whole.
    archive, _ = remote
    copy = "import shutil,sys; shutil.copyfileobj(open(sys.argv[1], 'rb'), sys.stdout.buffer)"
    ssh = _stand_in_ssh(tmp_path, f'"{sys.executable}" -c "{copy}" "{archive}"\r\nexit /b 1')
    dest = tmp_path / "applications"
    code, out, err = _sync(dest, ssh)
    assert code == 0, out + err
    assert "changed while it was read" in out + err
    assert (dest / "001 - Acme - Sound Designer" / "CV.docx").is_file()


@windows_only
def test_tar_exit_2_is_still_a_failure_and_nothing_is_extracted(tmp_path, remote):
    archive, _ = remote
    copy = "import shutil,sys; shutil.copyfileobj(open(sys.argv[1], 'rb'), sys.stdout.buffer)"
    ssh = _stand_in_ssh(tmp_path, f'"{sys.executable}" -c "{copy}" "{archive}"\r\nexit /b 2')
    dest = tmp_path / "applications"
    code, out, err = _sync(dest, ssh)
    assert code != 0 and "exit 2" in out + err
    assert not (dest / "001 - Acme - Sound Designer").exists()


@windows_only
def test_a_stalled_ssh_is_stopped_after_the_timeout_and_the_sync_fails(tmp_path):
    ssh = _stand_in_ssh(tmp_path, "ping -n 60 localhost >nul")
    started = time.monotonic()
    code, out, err = _sync(tmp_path / "applications", ssh, "-TimeoutSeconds", "2")
    assert code != 0 and "stopped" in (out + err).lower()
    assert time.monotonic() - started < 40


@windows_only
def test_a_second_sync_waits_for_the_first_then_gives_up_with_a_message(tmp_path, remote):
    _, ssh = remote
    lock = f"Local\\JobHuntSyncTest-{uuid.uuid4().hex}"
    holder = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                               f"$m = New-Object System.Threading.Mutex($true, '{lock}'); "
                               "[Console]::Out.WriteLine('locked'); Start-Sleep 30"], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "locked"
        dest = tmp_path / "applications"
        code, out, err = _sync(dest, ssh, "-LockWaitSeconds", "1", lock=lock)
    finally:
        holder.kill()
    assert code != 0 and "another sync" in (out + err).lower()
    assert not dest.exists()


@windows_only
def test_sync_fails_loudly_when_ssh_fails_and_leaves_the_folder_alone(tmp_path):
    ssh = _stand_in_ssh(tmp_path, "echo Permission denied (publickey).>&2\r\nexit /b 255")
    dest = tmp_path / "applications"
    code, out, err = _sync(dest, ssh)
    assert code != 0
    assert "vps" in out + err and "255" in out + err and "Permission denied" in out + err
    assert not dest.exists()


@windows_only
def test_sync_fails_loudly_when_ssh_sends_nothing(tmp_path):
    ssh = _stand_in_ssh(tmp_path, "exit /b 0")
    code, out, err = _sync(tmp_path / "applications", ssh)
    assert code != 0 and "nothing" in (out + err).lower()


@windows_only
def test_a_file_open_elsewhere_is_reported_and_the_rest_still_syncs(tmp_path, remote):
    src, ssh = remote
    dest = tmp_path / "applications"
    locked = _local(dest / "001 - Acme - Sound Designer" / "CV.docx", "old cv", OLD)   # older: the sync must write
    handle = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                               f"$f = [IO.File]::Open('{locked}', 'Open', 'ReadWrite', 'None'); "
                               "[Console]::Out.WriteLine('locked'); Start-Sleep 60"], stdout=subprocess.PIPE, text=True)
    try:
        assert handle.stdout.readline().strip() == "locked"
        code, out, err = _sync(dest, ssh)
    finally:
        handle.kill()
    assert code == 2, out + err
    assert "CV.docx" in out + err and "open in another program" in (out + err).lower()
    assert (dest / "031 - Студия, Ltd - Звукорежиссёр" / "CV.docx").is_file()


@windows_only
@pytest.mark.parametrize("args,word", [
    (["-SshHost", "vps -oProxyCommand=calc"], "SshHost"),
    (["-SshHost", "vps;calc"], "SshHost"),
    (["-SshHost", "vps\n"], "SshHost"),                       # Dexter #8: `$` lets a final newline through
    (["-SshHost", "vps", "-LockName", "Global\\x"], "LockName"),
    (["-SshHost", "vps", "-RemoteDir", "/x'; rm -rf ~; '"], "RemoteDir"),
    (["-SshHost", "vps", "-RemoteDir", "relative/dir"], "RemoteDir"),
])
def test_sync_refuses_a_host_or_remote_folder_that_could_inject_a_command(tmp_path, args, word):
    code, out, err = _ps(SYNC, *args, "-Dest", str(tmp_path / "applications"), "-WhatIf")
    assert code != 0 and word in out + err


# --- the link registration: HKCU only, and only -WhatIf here ------------------------------------------------------------

@pytest.fixture
def scheme():
    """A throwaway URL scheme under HKCU\\Software\\Classes (never the real jobhunt key), deleted afterwards."""
    import winreg
    name = f"jobhunt-test-{uuid.uuid4().hex[:12]}"
    yield name

    def delete_tree(parent, sub):
        try:
            with winreg.OpenKey(parent, sub, 0, winreg.KEY_ALL_ACCESS) as key:
                while True:
                    try:
                        child = winreg.EnumKey(key, 0)
                    except OSError:
                        break
                    delete_tree(key, child)
            winreg.DeleteKey(parent, sub)
        except FileNotFoundError:
            pass
    delete_tree(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{name}")


def _reg(scheme, sub="", value=""):
    """A value under the test key, or None when it isn't there."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{scheme}" + (f"\\{sub}" if sub else "")) as k:
            return winreg.QueryValueEx(k, value)[0]
    except FileNotFoundError:
        return None


def _plant(scheme, command):
    """Another handler (or this one from another folder) already registered under the test key."""
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{scheme}\shell\open\command") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, command)


def _register(scheme, *args):
    return _ps(REGISTER, "-ClassName", scheme, *args)


def _command_line(out):
    return next(line for line in out.splitlines() if "shell\\open\\command" in line).split(" = ", 1)[1]


@windows_only
def test_register_writes_the_per_user_handler_and_a_second_run_changes_nothing(scheme, tmp_path):
    root = tmp_path / "applications"
    code, out, err = _register(scheme, "-SshHost", "vps", "-Root", str(root) + "\\")
    assert code == 0 and out.startswith("Registered"), out + err
    assert _reg(scheme) == "URL:Job Hunt folder" and _reg(scheme, value="URL Protocol") == ""
    command = _reg(scheme, r"shell\open\command")
    assert "powershell.exe\" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File" in command
    assert f'"{OPEN}"'.lower() in command.lower()                      # the absolute path of the handler
    assert f'-Root "{root}" -SshHost vps -Url "%1"' in command          # no trailing \ before the closing quote
    code, out, _ = _register(scheme, "-SshHost", "vps", "-Root", str(root))
    assert code == 0 and out.startswith("Already registered") and _reg(scheme, r"shell\open\command") == command


@windows_only
def test_the_same_handler_registered_from_another_folder_is_updated_and_can_be_removed(scheme, tmp_path):
    # Dexter #7 / Miguel Y1: a moved repo or another checkout must not lock the handler in.
    _plant(scheme, r'"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -File '
                   r'"D:\OLD-CHECKOUT\scripts\OPEN_JOB_FOLDER.ps1" -Root "D:\OLD-CHECKOUT\applications" -Url "%1"')
    code, out, err = _register(scheme, "-SshHost", "vps", "-Root", str(tmp_path))
    assert code == 0 and out.startswith("Updated"), out + err
    assert f'"{OPEN}"'.lower() in _reg(scheme, r"shell\open\command").lower()
    _plant(scheme, r'"C:\x\powershell.exe" -File "D:\elsewhere\open_job_folder.ps1" -Url "%1"')
    code, out, err = _register(scheme, "-Unregister")
    assert code == 0 and out.startswith("Removed"), out + err
    assert _reg(scheme) is None and _reg(scheme, r"shell\open\command") is None


@windows_only
def test_a_foreign_handler_is_never_overwritten_or_removed(scheme, tmp_path):
    foreign = r'"C:\Program Files\Other\other.exe" "%1"'
    _plant(scheme, foreign)
    code, out, err = _register(scheme, "-SshHost", "vps", "-Root", str(tmp_path))
    assert code != 0 and "another handler" in out + err
    code, out, err = _register(scheme, "-Unregister")
    assert code != 0 and "another handler" in out + err
    assert _reg(scheme, r"shell\open\command") == foreign


@windows_only
def test_unregister_removes_our_key_and_then_says_there_is_nothing(scheme, tmp_path):
    assert _register(scheme, "-SshHost", "vps", "-Root", str(tmp_path))[0] == 0
    code, out, _ = _register(scheme, "-Unregister", "-WhatIf")
    assert code == 0 and out == f"remove HKCU:\\Software\\Classes\\{scheme}" and _reg(scheme) is not None
    assert _register(scheme, "-Unregister")[1].startswith("Removed") and _reg(scheme) is None
    assert _register(scheme, "-Unregister")[1] == "not registered: nothing to remove"


@windows_only
def test_register_whatif_writes_nothing(scheme, tmp_path):
    code, out, err = _register(scheme, "-SshHost", "vps", "-Root", str(tmp_path), "-WhatIf")
    assert code == 0, err
    assert f"set HKCU:\\Software\\Classes\\{scheme} (default) = URL:Job Hunt folder" in out
    assert f"set HKCU:\\Software\\Classes\\{scheme} URL Protocol = " in out
    assert _reg(scheme) is None


@windows_only
def test_register_without_root_points_the_handler_at_the_repos_applications_folder(scheme):
    code, out, err = _register(scheme, "-SshHost", "vps", "-WhatIf")
    assert code == 0, err
    assert f'-Root "{SCRIPTS.parent / "applications"}"' in _command_line(out)
    assert _reg(scheme) is None


def _run_registered(command, url, *extra):
    """Run a registered command line as Windows would for `url` (the "%1"), plus `extra` arguments at the end."""
    line = command.replace("%1", url) + "".join(" " + e for e in extra)
    done = subprocess.run(line, capture_output=True, timeout=120)
    return done.returncode, done.stdout.decode("utf-8", errors="replace").strip(), \
        done.stderr.decode("utf-8", errors="replace").strip()


@windows_only
@pytest.mark.parametrize("drive_root", [False, True])
def test_the_registered_command_line_reaches_the_handler_with_root_intact(scheme, tmp_path, drive_root):
    # Dexter #9: a drive root must survive the command line ("D:\" before a quote would escape it).
    root = Path(tmp_path.anchor) if drive_root else tmp_path / "applications"
    code, out, err = _register(scheme, "-SshHost", "vps", "-Root", str(root), "-WhatIf")
    assert code == 0, err
    name = f"zz-not-there-{uuid.uuid4().hex}"
    code, out, err = _run_registered(_command_line(out), _url(name), "-WhatIf")
    assert code == 0, err
    assert out.lower() == f"sync then open {root / name}".lower()


@windows_only
def test_a_quote_in_the_url_cannot_add_a_parameter(scheme, tmp_path):
    # Miguel G3: "%1" sits in quotes; a '"' in the URL ends them, but a second -Root (or any given one) fails to bind.
    code, out, err = _register(scheme, "-SshHost", "vps", "-Root", str(tmp_path), "-WhatIf")
    code, out, err = _run_registered(_command_line(out), 'jobhunt://open/x" -Root "C:\\Windows')
    assert code != 0 and "Root" in err and not out.startswith(("open", "sync"))


@windows_only
@pytest.mark.parametrize("args,word", [([], "SshHost"), (["-SshHost", "vps;calc"], "SshHost"),
                                       (["-SshHost", "vps\n"], "SshHost"),
                                       (["-SshHost", "vps", "-Root", 'C:\\a"b'], "Root"),
                                       (["-SshHost", "vps", "-ClassName", "job hunt"], "ClassName")])
def test_register_refuses_a_missing_or_unsafe_host_root_or_class_name(args, word):
    code, out, err = _ps(REGISTER, *args, "-WhatIf")
    assert code != 0 and word in out + err


def test_register_writes_the_current_user_only_and_never_with_new_item():
    text = REGISTER.read_text(encoding="utf-8")
    assert "HKLM" not in text and "LocalMachine" not in text and "HKEY_LOCAL_MACHINE" not in text
    assert "New-Item" not in text                     # New-Item -Force would wipe an existing key's values


def test_the_handler_only_ever_opens_a_folder_in_explorer():
    text = OPEN.read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    for word in ("Invoke-Item", "Invoke-Expression", "iex ", "ShellExecute", "& $target", "Start-Process $target"):
        assert word not in code, word
    assert "explorer.exe" in code and "-PathType Container" in code
