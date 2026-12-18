"""bot.sh and hunt.sh behave: the loop is run for real with a fake `docker` and a fake `hunt.sh` on the path.

Skipped when there is no working bash (a Windows PATH may only have WSL's stub). Each test lets the script run for a
few seconds, so the whole file takes about half a minute.
"""

import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

VPS = Path(__file__).resolve().parents[2] / "deploy" / "vps"


def _find_bash():
    candidates = [shutil.which("bash"), r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe",
                  "/bin/bash", "/usr/bin/bash"]
    for c in candidates:
        if not c:
            continue
        try:
            ok = subprocess.run([c, "-c", "echo ok; echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        out = ok.stdout.split()
        if out[:1] == ["ok"] and len(out) > 1 and int(out[1]) >= 5:   # `wait -n -p` needs bash 5.1
            return c
    return None


BASH = _find_bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="no working bash 5 here")

FAKE_DOCKER = textwrap.dedent("""\
    #!/usr/bin/env bash
    echo "docker $*" >> "$FAKE_LOG"
    case "$1" in
      rm) exit 0 ;;
      stop)
        for a in "$@"; do name="$a"; done
        # like dockerd: a container whose name isn't registered yet isn't found, or (FAKE_STOP_NOOP_BEFORE_REGISTER) is
        # "created but not started": the stop succeeds and does nothing
        if [ ! -f "$FAKE_DIR/$name.pid" ]; then
          [ -z "${FAKE_STOP_NOOP_BEFORE_REGISTER:-}" ] || exit 0
          echo "Error: No such container: $name" >&2; exit 1
        fi
        [ -z "${FAKE_STOP_IGNORED:-}" ] || exit 0     # a stop the container doesn't obey: only the kill ends it
        [ ! -f "$FAKE_DIR/$name.stopping" ] || exit 0     # a stop on a container already stopping signals nothing new
        touch "$FAKE_DIR/$name.stopping"
        kill -TERM "$(cat "$FAKE_DIR/$name.pid")" 2>/dev/null
        exit 0 ;;
      kill)
        for a in "$@"; do name="$a"; done
        [ -f "$FAKE_DIR/$name.pid" ] || exit 1
        kill -KILL "$(cat "$FAKE_DIR/$name.pid")" 2>/dev/null
        echo "container killed" >> "$FAKE_LOG"
        exit 0 ;;
      run)
        name=""; prev=""
        for a in "$@"; do [ "$prev" = "--name" ] && name="$a"; prev="$a"; done
        case "$*" in
          *"bot poll"*)
            n=$(cat "$FAKE_DIR/poll.count" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$FAKE_DIR/poll.count"
            rc=$(sed -n "${n}p" "$FAKE_DIR/poll.results" 2>/dev/null | tr -d '\\r')
            [ -z "$rc" ] || { [ -z "${FAKE_POLL_SLEEP:-}" ] || sleep "$FAKE_POLL_SLEEP"; exit "$rc"; }
            echo $$ > "$FAKE_DIR/$name.pid"; trap 'exit 0' TERM; sleep 600 & wait $!; exit 0 ;;
          *)
            # the work container (hunt.sh's own): runs for FAKE_CONTAINER_SECONDS, and exits late on a stop;
            # FAKE_REGISTER_DELAY: seconds before dockerd knows its name
            sleep "${FAKE_REGISTER_DELAY:-0}"
            echo $$ > "$FAKE_DIR/$name.pid"
            trap 'sleep "${FAKE_STOP_DELAY:-0}"; echo "container exited" >> "$FAKE_LOG"; exit 143' TERM
            sleep "${FAKE_CONTAINER_SECONDS:-600}" & wait $!
            echo "container done" >> "$FAKE_LOG"; exit 0 ;;
        esac ;;
    esac
    """)

FAKE_HUNT = textwrap.dedent("""\
    #!/usr/bin/env bash
    echo "work start" >> "$FAKE_LOG"
    n=$(cat "$FAKE_DIR/work.count" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$FAKE_DIR/work.count"
    rc=$(sed -n "${n}p" "$FAKE_DIR/work.results" 2>/dev/null | tr -d '\\r'); rc="${rc:-0}"
    trap 'echo "work TERM" >> "$FAKE_LOG"; exit 143' TERM
    sleep "${FAKE_WORK_SLEEP:-0}" & wait $!
    echo "work end" >> "$FAKE_LOG"
    exit "$rc"
    """)

FAKE_SIMPLE = {"flock": "#!/usr/bin/env bash\nsleep \"${FAKE_FLOCK_SLEEP:-0}\"\nexit 0\n",
               "git": "#!/usr/bin/env bash\necho \"git $*\" >> \"$FAKE_LOG\"\n"
                      "case \"$*\" in *\"diff --cached --quiet\"*) exit 0 ;; *\" grep \"*) exit 1 ;; esac\nexit 0\n"}   # grep: no conflict markers


def _posix(path):
    """A path bash understands, including inside PATH (where "C:/x" would split at the colon): /c/x on Windows."""
    text = Path(path).as_posix()
    return f"/{text[0].lower()}{text[2:]}" if len(text) > 2 and text[1] == ":" else text


class Rig:
    def __init__(self, tmp_path, *, poll=(), work=(), **env):
        self.dir = tmp_path / "fake"
        self.dir.mkdir()
        self.log = self.dir / "log.txt"
        self.log.write_text("", encoding="utf-8")
        for name, body in {"docker": FAKE_DOCKER, "hunt-fake.sh": FAKE_HUNT, **FAKE_SIMPLE}.items():
            f = self.dir / name
            f.write_text(body, encoding="utf-8", newline="\n")
        (self.dir / "poll.results").write_text("".join(f"{r}\n" for r in poll), encoding="utf-8", newline="\n")
        (self.dir / "work.results").write_text("".join(f"{r}\n" for r in work), encoding="utf-8", newline="\n")
        self.env = {"FAKE_DIR": _posix(self.dir), "FAKE_LOG": _posix(self.log), "JOB_HUNT_HUNT_SH": _posix(self.dir / "hunt-fake.sh"),
                    "JOB_HUNT_STATE": _posix(tmp_path / "state"), "JOB_HUNT_ENV_FILE": _posix(tmp_path / "env"),
                    "POLL_RETRY": "0", **{k: str(v) for k, v in env.items()}}

    def drive(self, script, args_after, *, run_seconds, term=False):
        """Start `script` in the background inside one bash, let it run, then optionally TERM it. Returns the
        driver's printed lines (EXITED rc / TERM rc, seconds)."""
        exports = "\n".join(f"export {k}='{v}'" for k, v in self.env.items())
        driver = f"""
            {exports}
            export PATH="{_posix(self.dir)}:$PATH"
            chmod +x "{_posix(self.dir)}"/docker "{_posix(self.dir)}"/hunt-fake.sh "{_posix(self.dir)}"/flock "{_posix(self.dir)}"/git
            bash "{_posix(script)}" {args_after} > "{_posix(self.dir)}/out.txt" 2>&1 &
            P=$!
            sleep {run_seconds}
            if kill -0 $P 2>/dev/null; then
              if [ "{int(term)}" = 1 ]; then
                T0=$EPOCHREALTIME; kill -TERM $P; wait $P; rc=$?; T1=$EPOCHREALTIME
                echo "TERM rc=$rc seconds=$(echo "$T1 $T0" | awk '{{printf "%.2f", $1 - $2}}')"
              else
                kill -9 $P 2>/dev/null; echo "RUNNING"
              fi
            else
              wait $P; echo "EXITED rc=$?"
            fi
            """
        done = subprocess.run([BASH, "-c", textwrap.dedent(driver)], capture_output=True, text=True, timeout=120)
        return done.stdout.strip().splitlines()[-1] if done.stdout.strip() else done.stderr

    def lines(self):
        return self.log.read_text(encoding="utf-8").splitlines()

    def count(self, text):
        return sum(1 for line in self.lines() if line.startswith(text))


BOT = VPS / "bot.sh"


def test_the_loop_runs_a_pass_at_start_and_another_after_a_press(tmp_path):
    rig = Rig(tmp_path, poll=[10])
    assert rig.drive(BOT, "", run_seconds=3) == "RUNNING"
    assert rig.count("work start") == 2 and rig.count("work end") == 2


def test_a_press_during_a_pass_causes_exactly_one_follow_up_pass(tmp_path):
    rig = Rig(tmp_path, poll=[10, 10], FAKE_WORK_SLEEP=2)
    assert rig.drive(BOT, "", run_seconds=7) == "RUNNING"
    assert rig.count("work start") == 2 and rig.count("work end") == 2
    assert rig.count("docker run") >= 3          # it kept listening: both presses were polled while the pass ran


def test_a_term_stops_the_loop_within_seconds_stops_both_containers_and_exits_zero(tmp_path):
    rig = Rig(tmp_path, FAKE_WORK_SLEEP=60)
    result = rig.drive(BOT, "", run_seconds=2, term=True)
    assert result.startswith("TERM rc=0")
    assert float(result.split("seconds=")[1]) < 5
    assert any(line.startswith("docker stop") and "job-hunt-bot-poll" in line for line in rig.lines())
    assert rig.count("work TERM") == 1            # the work pass was told to stop, not orphaned


def test_a_poll_that_fails_again_and_again_ends_the_script_with_exit_1(tmp_path):
    rig = Rig(tmp_path, poll=[1, 1, 1, 1])
    assert rig.drive(BOT, "", run_seconds=5) == "EXITED rc=1"
    assert sum(1 for line in rig.lines() if line.startswith("docker run") and "bot poll" in line) == 3


def test_a_poll_that_fails_once_still_gets_its_queued_press_worked(tmp_path):
    """Dexter 5: the poll may queue a press and then fail; a non-zero exit schedules a pass anyway."""
    rig = Rig(tmp_path, poll=[1])
    assert rig.drive(BOT, "", run_seconds=3) == "RUNNING"
    assert rig.count("work start") == 2


def test_listening_goes_on_while_a_failed_pass_backs_off_and_it_is_retried(tmp_path):
    rig = Rig(tmp_path, poll=[0, 0, 0, 0, 0, 0, 0, 0], work=[1], FAKE_POLL_SLEEP=0.3, WORK_RETRY=2)
    assert rig.drive(BOT, "", run_seconds=5) == "RUNNING"
    assert sum(1 for line in rig.lines() if line.startswith("docker run") and "bot poll" in line) >= 4   # listening never paused for the 2 s back-off
    assert rig.count("work start") == 2          # the first failed, the retry came after the pause


def test_a_pass_that_keeps_failing_ends_the_script_with_exit_1(tmp_path):
    rig = Rig(tmp_path, work=[1, 1, 1, 1], WORK_RETRY=0)
    assert rig.drive(BOT, "", run_seconds=5) == "EXITED rc=1"


# --- hunt.sh: a TERM stops its container and keeps the lock until the container has exited ----------------------------

def test_hunt_sh_forwards_a_term_to_its_container_and_waits_for_it(tmp_path):
    rig = Rig(tmp_path, FAKE_STOP_DELAY=2, STOP_TIMEOUT=5,
              JOB_HUNT_VAULT=_posix(tmp_path / "vault"), JOB_HUNT_LOCK=_posix(tmp_path / "lock"))
    (tmp_path / "vault").mkdir()
    result = rig.drive(VPS / "hunt.sh", "bot", run_seconds=2, term=True)
    assert result.startswith("TERM rc=143"), result
    assert float(result.split("seconds=")[1]) >= 1.8          # it waited for the slow container, not just the signal
    lines = rig.lines()
    assert any(line.startswith("docker stop") and "job-hunt-bot" in line for line in lines)
    assert lines.index("container exited") < len(lines)
    assert not any(line.startswith("git") and ("commit" in line or "push" in line) for line in lines)   # nothing pushed


def test_hunt_sh_logs_its_bot_mode_as_bot_work(tmp_path):
    rig = Rig(tmp_path, FAKE_CONTAINER_SECONDS=0, JOB_HUNT_VAULT=_posix(tmp_path / "vault"),
              JOB_HUNT_LOCK=_posix(tmp_path / "lock"))
    (tmp_path / "vault").mkdir()
    assert rig.drive(VPS / "hunt.sh", "bot", run_seconds=3).startswith("EXITED rc=0")
    assert "job-hunt[bot-work]" in (rig.dir / "out.txt").read_text(encoding="utf-8")


def test_hunt_sh_keeps_asking_docker_to_stop_when_the_term_comes_before_the_name_is_registered(tmp_path):
    """A TERM right after `docker run &`, before dockerd knows the name, used to make `docker stop` find nothing."""
    rig = Rig(tmp_path, FAKE_REGISTER_DELAY=2, FAKE_CONTAINER_SECONDS=20, STOP_TIMEOUT=5,
              JOB_HUNT_VAULT=_posix(tmp_path / "vault"), JOB_HUNT_LOCK=_posix(tmp_path / "lock"))
    (tmp_path / "vault").mkdir()
    result = rig.drive(VPS / "hunt.sh", "bot", run_seconds=0.5, term=True)
    assert result.startswith("TERM rc=143"), result
    assert float(result.split("seconds=")[1]) < 10            # stopped soon after the name appeared, not after 20 s
    lines = rig.lines()
    assert "container exited" in lines and "container done" not in lines
    assert sum(1 for line in lines if line.startswith("docker stop")) >= 2   # the first try found nothing; it retried


def test_hunt_sh_keeps_asking_when_an_early_stop_succeeds_on_a_container_not_started_yet(tmp_path):
    """A stop that exits 0 before the container runs must not end the retries."""
    rig = Rig(tmp_path, FAKE_REGISTER_DELAY=2, FAKE_STOP_NOOP_BEFORE_REGISTER=1, FAKE_CONTAINER_SECONDS=20, STOP_TIMEOUT=5,
              JOB_HUNT_VAULT=_posix(tmp_path / "vault"), JOB_HUNT_LOCK=_posix(tmp_path / "lock"))
    (tmp_path / "vault").mkdir()
    result = rig.drive(VPS / "hunt.sh", "bot", run_seconds=0.5, term=True)
    assert result.startswith("TERM rc=143"), result
    assert float(result.split("seconds=")[1]) < 10
    assert "container exited" in rig.lines() and "container done" not in rig.lines()


def test_hunt_sh_kills_a_container_that_ignores_stop_after_the_grace_period(tmp_path):
    rig = Rig(tmp_path, FAKE_STOP_IGNORED=1, FAKE_CONTAINER_SECONDS=30, STOP_TIMEOUT=1, KILL_GRACE=1,
              JOB_HUNT_VAULT=_posix(tmp_path / "vault"), JOB_HUNT_LOCK=_posix(tmp_path / "lock"))
    (tmp_path / "vault").mkdir()
    result = rig.drive(VPS / "hunt.sh", "bot", run_seconds=1, term=True)
    assert result.startswith("TERM rc="), result
    assert float(result.split("seconds=")[1]) < 15
    assert "container killed" in rig.lines()


def test_hunt_sh_logs_the_first_failed_stop(tmp_path):
    rig = Rig(tmp_path, FAKE_REGISTER_DELAY=2, FAKE_CONTAINER_SECONDS=20, STOP_TIMEOUT=5,
              JOB_HUNT_VAULT=_posix(tmp_path / "vault"), JOB_HUNT_LOCK=_posix(tmp_path / "lock"))
    (tmp_path / "vault").mkdir()
    rig.drive(VPS / "hunt.sh", "bot", run_seconds=0.5, term=True)
    assert "docker stop failed" in (rig.dir / "out.txt").read_text(encoding="utf-8")


def test_a_term_while_waiting_for_the_lock_ends_the_script_at_once_without_starting_a_container(tmp_path):
    rig = Rig(tmp_path, FAKE_FLOCK_SLEEP=30, JOB_HUNT_VAULT=_posix(tmp_path / "vault"),
              JOB_HUNT_LOCK=_posix(tmp_path / "lock"))
    (tmp_path / "vault").mkdir()
    result = rig.drive(VPS / "hunt.sh", "bot", run_seconds=1, term=True)
    assert result.startswith("TERM rc=143"), result
    assert float(result.split("seconds=")[1]) < 5
    assert rig.count("docker run") == 0
