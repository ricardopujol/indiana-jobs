"""deploy/vps/deploy.sh and push-private-config.sh: the VPS gets the private config outside git.

The private files (deploy/vps/private-config.list) are gitignored, so the code clone on the VPS doesn't get them
from git. The PC pushes them into a private folder on the host (`/etc/job-hunt/private`), as a mirror: a file
removed on the PC is removed there too. `deploy.sh` installs that folder into the clone before it builds the image,
and refuses to build when any listed entry, or a file hunt.yaml points at, is missing. On the first deploy after the
config left git, a listed file git still tracks (and the pull will delete) is saved first, except hunt.yaml: the
tracked one is the old shared file, which points at the generic prompts and has no allowed links, so the deploy
asks for a push instead. Run for real under bash, against throwaway git repos, a fake docker and a fake ssh.
"""

import os
import shutil
import subprocess

import pytest

from tests.job_hunt.test_bot_loop import BASH, VPS, _posix

DEPLOY = VPS / "deploy.sh"
PUSH = VPS / "push-private-config.sh"
LIST = VPS / "private-config.list"
pytestmark = [pytest.mark.skipif(BASH is None, reason="no working bash 5 here"),
              pytest.mark.skipif(shutil.which("git") is None, reason="no git")]

FAKE_DOCKER = "#!/usr/bin/env bash\necho \"docker $*\" >> \"$FAKE_LOG\"\n"
ENTRIES = [line.strip() for line in LIST.read_text(encoding="utf-8").splitlines()
           if line.strip() and not line.lstrip().startswith("#")]
HUNT, BRIEF, STUDIOS, PROMPTS = ("config/job_hunt/hunt.yaml", "config/job_hunt/brief.md",
                                 "config/job_hunt/studios.yaml", "config/job_hunt/prompts")


def _git(*args, cwd):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false",
                    *args], check=True, capture_output=True, text=True, timeout=60)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _read(path):
    return path.read_text(encoding="utf-8")


def _fill(folder, skip=(), hunt="pushed hunt\n"):
    """A made-up private file (or folder, with one prompt) for every listed entry, under `folder`."""
    for rel in ENTRIES:
        if rel in skip:
            continue
        if rel == PROMPTS:
            _write(folder / rel / "x.md", "v1\n")
        else:
            _write(folder / rel, hunt if rel == HUNT else f"pushed {rel}\n")


@pytest.fixture
def rig(tmp_path):
    """origin (bare), `dev` (where commits are made) and `vps` (the code clone deploy.sh pulls). hunt.yaml, the brief
    and the studio list start tracked; then `dev` takes them out of git, as this branch does. The private folder
    starts with a full push."""
    origin, dev, vps = tmp_path / "origin.git", tmp_path / "dev", tmp_path / "vps"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "develop", str(origin)], check=True, timeout=60)
    subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=false", str(origin), str(dev)], check=True, timeout=60,
                   capture_output=True)
    _write(dev / "config.yaml", "paths: {}\n")
    for rel in (HUNT, BRIEF, STUDIOS):
        _write(dev / rel, f"old tracked {rel}\n")
    _git("add", "-A", cwd=dev)
    _git("commit", "-q", "-m", "tracked config", cwd=dev)
    _git("push", "-q", "origin", "HEAD:develop", cwd=dev)
    subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=false", "-b", "develop", str(origin), str(vps)],
                   check=True, timeout=60, capture_output=True)
    _git("rm", "-q", "--cached", HUNT, BRIEF, STUDIOS, cwd=dev)
    _write(dev / ".gitignore", "\n".join(ENTRIES) + "\n")
    # The list arrives with the same commit, so the VPS clone doesn't have it before the pull: deploy.sh must read
    # it from upstream.
    _write(dev / "deploy" / "vps" / "private-config.list", _read(LIST))
    _git("add", ".gitignore", "deploy/vps/private-config.list", cwd=dev)
    _git("commit", "-q", "-m", "private config out of git", cwd=dev)
    _git("push", "-q", "origin", "HEAD:develop", cwd=dev)
    bin_dir = tmp_path / "bin"
    _write(bin_dir / "docker", FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    private = tmp_path / "private"
    _fill(private)
    return {"vps": vps, "dev": dev, "private": private, "bin": bin_dir, "log": tmp_path / "docker.log"}


def _deploy(rig):
    """deploy.sh fed on stdin (`git show origin/develop:deploy/vps/deploy.sh | bash`, the first-deploy command), so it
    can't find anything next to itself."""
    if rig["log"].exists():
        rig["log"].unlink()
    env = {**os.environ, "JOB_HUNT_REPO": _posix(rig["vps"]), "JOB_HUNT_PRIVATE_DIR": _posix(rig["private"]),
           "FAKE_LOG": _posix(rig["log"])}
    script = f'export PATH="{_posix(rig["bin"])}:$PATH"; bash < "{_posix(DEPLOY)}"'
    done = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=120, env=env)
    return done.returncode, done.stdout + done.stderr


def _built(rig):
    return rig["log"].is_file() and "docker build" in _read(rig["log"])


def _pulled(rig):
    return (rig["vps"] / ".gitignore").is_file()


# --- deploy ------------------------------------------------------------------------------------------------------

def test_a_full_push_is_installed_into_the_clone_through_the_first_pull(rig):
    code, out = _deploy(rig)
    assert code == 0, out
    assert _pulled(rig) and _built(rig)
    for rel in ENTRIES:
        if rel == PROMPTS:
            assert _read(rig["vps"] / rel / "x.md") == "v1\n"
        else:
            assert _read(rig["vps"] / rel) == ("pushed hunt\n" if rel == HUNT else f"pushed {rel}\n"), rel


def test_a_tracked_file_the_push_lacked_is_saved_from_the_clone_on_the_first_deploy(rig):
    (rig["private"] / BRIEF).unlink()
    code, out = _deploy(rig)
    assert code == 0, out
    assert _read(rig["private"] / BRIEF) == f"old tracked {BRIEF}\n" == _read(rig["vps"] / BRIEF)
    assert _read(rig["vps"] / HUNT) == "pushed hunt\n"                 # the push wins where it has a copy


def test_the_old_tracked_hunt_yaml_is_never_saved_the_deploy_asks_for_a_push(rig):
    # Dexter 2: the tracked hunt.yaml predates the private prompts and allowed_links.
    (rig["private"] / HUNT).unlink()
    code, out = _deploy(rig)
    assert code != 0 and "hunt.yaml" in out and "push-private-config.sh" in out
    assert not (rig["private"] / HUNT).exists() and not _pulled(rig) and not _built(rig)


def test_a_hand_edit_of_a_tracked_file_on_the_vps_is_kept_and_does_not_block_the_pull(rig):
    (rig["private"] / BRIEF).unlink()
    _write(rig["vps"] / BRIEF, "edited on the vps\n")
    code, out = _deploy(rig)
    assert code == 0, out
    assert _read(rig["vps"] / BRIEF) == "edited on the vps\n" and _pulled(rig) and _built(rig)


@pytest.mark.parametrize("missing", [e for e in ENTRIES if e != HUNT])
def test_any_missing_listed_entry_stops_before_the_build(rig, missing):
    # Dexter 3: every entry is checked, not two. A tracked one is gone from the clone too (a fresh VPS).
    path = rig["private"] / missing
    shutil.rmtree(path) if path.is_dir() else path.unlink()
    if (rig["vps"] / missing).exists():
        (rig["vps"] / missing).unlink()
    code, out = _deploy(rig)
    assert code != 0 and missing in out and "push-private-config.sh" in out
    assert not _built(rig)


def test_a_prompt_file_hunt_yaml_points_at_must_exist(rig):
    _write(rig["private"] / HUNT, 'scoring:\n  prompt_file: "config/job_hunt/prompts/missing.md"   # private\n'
                                  'studios_file: "config/job_hunt/studios.yaml"\n')
    code, out = _deploy(rig)
    assert code != 0 and "config/job_hunt/prompts/missing.md" in out and not _built(rig)
    _write(rig["private"] / HUNT, 'scoring:\n  prompt_file: "config/job_hunt/prompts/x.md"\n'
                                  '  brief_file: "config/job_hunt/brief.md"\n')
    code, out = _deploy(rig)
    assert code == 0, out


def test_a_second_deploy_replaces_a_folder_entry_without_nesting_it(rig):
    # Dexter 10: the rm before the copy keeps cp from landing in prompts/prompts.
    assert _deploy(rig)[0] == 0
    _write(rig["private"] / PROMPTS / "x.md", "v2\n")
    code, out = _deploy(rig)
    assert code == 0, out
    assert _read(rig["vps"] / PROMPTS / "x.md") == "v2\n"
    assert not (rig["vps"] / PROMPTS / "prompts").exists()


def test_a_file_removed_from_the_private_folder_is_gone_after_the_next_deploy(rig):
    # Dexter 9: only a file git still tracks is ever saved from the clone, so an installed copy never comes back.
    assert _deploy(rig)[0] == 0
    (rig["private"] / PROMPTS / "x.md").unlink()
    _write(rig["private"] / PROMPTS / "y.md", "new\n")
    code, out = _deploy(rig)
    assert code == 0, out
    assert not (rig["vps"] / PROMPTS / "x.md").exists() and not (rig["private"] / PROMPTS / "x.md").exists()
    assert _read(rig["vps"] / PROMPTS / "y.md") == "new\n"


@pytest.mark.parametrize("bad", ["../outside.txt", "/etc/passwd", "config/../../x", "config/./x"])
def test_a_list_entry_that_leaves_the_repo_is_refused_before_anything_is_touched(rig, bad):
    # Miguel S2: the list comes from upstream; an entry with .. or an absolute path never reaches rm -rf.
    _write(rig["dev"] / "deploy" / "vps" / "private-config.list", _read(LIST) + bad + "\n")
    _git("commit", "-q", "-am", "bad list", cwd=rig["dev"])
    _git("push", "-q", "origin", "HEAD:develop", cwd=rig["dev"])
    code, out = _deploy(rig)
    assert code != 0 and bad in out and not _pulled(rig) and not _built(rig)


# --- push (a made-up checkout in tmp_path: the script finds its repo from its own place) ----------------------------

def _checkout(tmp_path, skip=(), extra_list=""):
    repo = tmp_path / "repo"
    shutil.copy(PUSH, _mk(repo / "deploy" / "vps") / PUSH.name)
    _write(repo / "deploy" / "vps" / LIST.name, _read(LIST) + extra_list)
    _fill(repo, skip=skip)
    return repo


def _mk(folder):
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _push(tmp_path, repo, *args, host=None):
    bin_dir, log = tmp_path / "bin", tmp_path / "ssh.log"
    _write(bin_dir / "ssh", "#!/usr/bin/env bash\necho \"ssh $*\" >> \"$FAKE_LOG\"\ncat > /dev/null\n")
    (bin_dir / "ssh").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "JOB_HUNT_VPS"}
    env["FAKE_LOG"] = _posix(log)
    if host:
        env["JOB_HUNT_VPS"] = host
    script = f'export PATH="{_posix(bin_dir)}:$PATH"; bash "{_posix(repo / "deploy" / "vps" / PUSH.name)}" {" ".join(args)}'
    done = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=120, env=env)
    return done.returncode, done.stdout + done.stderr, log


def test_the_push_dry_run_lists_the_files_and_calls_no_ssh(tmp_path):
    code, out, log = _push(tmp_path, _checkout(tmp_path), "--dry-run")
    assert code == 0, out
    assert all(rel in out for rel in ENTRIES) and "dry run" in out and not log.exists()


def test_the_push_mirrors_the_files_into_the_private_folder_on_the_host(tmp_path):
    code, out, log = _push(tmp_path, _checkout(tmp_path), host="me@vps.test")
    assert code == 0, out
    remote = _read(log)
    assert remote.startswith("ssh me@vps.test ") and "/etc/job-hunt/private.new" in remote
    # Extracted into a fresh folder, then swapped in: a file removed on the PC is gone on the host too (Miguel S3).
    assert remote.index("rm -rf /etc/job-hunt/private.new") < remote.index("tar -xf -")
    assert remote.index("tar -xf -") < remote.index("mv /etc/job-hunt/private.new /etc/job-hunt/private")


@pytest.mark.parametrize("missing", ENTRIES)
def test_the_push_refuses_when_a_listed_entry_is_missing_here(tmp_path, missing):
    # Dexter 8: the push and the deploy agree on what is required, so the deploy's advice can't loop.
    code, out, log = _push(tmp_path, _checkout(tmp_path, skip=(missing,)), host="me@vps.test")
    assert code == 1 and missing in out and not log.exists()
    if missing == "config.local.yaml":
        assert "config.local.example.yaml" in out


def test_the_push_without_a_host_refuses_and_names_both_ways(tmp_path):
    code, out, log = _push(tmp_path, _checkout(tmp_path))
    assert code != 0 and "JOB_HUNT_VPS" in out and "vps.local" in out and not log.exists()


def test_the_push_refuses_a_list_entry_that_leaves_the_repo(tmp_path):
    code, out, log = _push(tmp_path, _checkout(tmp_path, extra_list="../secret\n"), host="me@vps.test")
    assert code != 0 and "../secret" in out and not log.exists()


def test_both_scripts_read_the_same_list_and_no_host_is_written_in_them():
    assert {HUNT, "config.local.yaml", PROMPTS} <= set(ENTRIES)
    for script in (DEPLOY, PUSH):
        assert "private-config.list" in _read(script), script.name
    push = _read(PUSH)
    assert "JOB_HUNT_VPS" in push and "vps.local" in push          # the host comes from env or a gitignored file
