"""What the dashboard may do to the vault, kept small and testable.

The dashboard container has no git and no deploy key (those stay on the host). So a dashboard write to the vault is:
take the job-hunt lock (the same file `deploy/vps/hunt.sh` flocks, mounted in), change the files, and queue a
`vault_commit` action. The host's next `hunt.sh bot` pass pulls, commits only `Job Hunt/` with the message
`job-hunt: dashboard <words>` and pushes. Nothing here deletes a file: old versions move into `.versions/`.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import time
from pathlib import Path
from typing import Iterator, Optional, Sequence

from src.job_hunt.cover_letter import FOOTER_RULE, _letter_text

VERSIONS_DIR = ".versions"
_VERSIONED = re.compile(r"^(?P<stem>.+)\.(?P<n>\d+)\.(?P<ext>[^.]+)$")


class VaultError(RuntimeError):
    """A vault write that can't go ahead. The message is plain words for the page."""


class VaultBusy(VaultError):
    """The job-hunt lock is held (a run or a bot pass is writing the vault). Try again in a minute."""


class VaultWritesOff(VaultError):
    """The dashboard wasn't given the job-hunt lock, so it won't write to the vault."""


class Changed(VaultError):
    """The file changed on disk since the page opened it (Obsidian, a git pull)."""


# --- the lock ----------------------------------------------------------------------------------------------------------

def _try_lock(fd: int) -> bool:
    try:
        import fcntl
    except ImportError:   # Windows (the dev machine): a one-byte lock does the same job
        import msvcrt
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fd: int) -> None:
    try:
        import fcntl
    except ImportError:
        import msvcrt
        with contextlib.suppress(OSError):
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    with contextlib.suppress(OSError):
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def vault_lock(lock_path: Optional[str], wait: float = 20.0) -> Iterator[None]:
    """Hold the job-hunt lock for the block. Waits up to `wait` seconds, then raises VaultBusy. No path means the
    dashboard wasn't set up to write: VaultWritesOff, never a silent unlocked write."""
    if not lock_path:
        raise VaultWritesOff("Vault writes are off: the dashboard wasn't given the job-hunt lock (JOB_HUNT_LOCK).")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o666)
    try:
        deadline = time.monotonic() + wait
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise VaultBusy("A job-hunt run is using the vault right now. Try again in a minute.")
            time.sleep(0.1)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


# --- the cover letter file -----------------------------------------------------------------------------------------------

def file_sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_letter(path: Path) -> str:
    """The letter (header and body), without the frontmatter and the footer: what the page edits."""
    return _letter_text(Path(path).read_text(encoding="utf-8"))


def read_letter_and_sha(path: Path) -> tuple[str, str]:
    """The letter and the sha of the file it came from, out of ONE read: the sha is what a later Save compares, so
    it must describe exactly the text the page was given."""
    data = Path(path).read_bytes()
    return _letter_text(data.decode("utf-8").replace("\r\n", "\n")), hashlib.sha256(data).hexdigest()


def letter_for_check(letter: str) -> str:
    """The body the validator should see: the contact header (name, email, city) is the code's, not the writer's."""
    first, sep, rest = letter.partition("\n\n")
    return rest if sep and "@" in first and first.count("\n") <= 3 else letter


def _bounds(text: str) -> tuple[int, int]:
    """Where the letter starts and ends in the file: after the frontmatter, before the footer rule."""
    start = 0
    if text.startswith("---\n"):
        end = text.find(FOOTER_RULE, 3)
        if end != -1:
            start = end + len(FOOTER_RULE)
    foot = text.rfind(FOOTER_RULE, start)
    return start, (foot if foot != -1 else len(text))


def save_letter(path: Path, letter: str, *, expect_sha: Optional[str] = None) -> None:
    """Write `letter` back between the frontmatter and the footer, atomically (a temp file, then a replace).
    With `expect_sha`, refuse (Changed) when the file isn't the one the page opened."""
    path = Path(path)
    if expect_sha is not None and file_sha(path) != expect_sha:
        raise Changed("The letter changed on disk since you opened it. Reload to see the new version.")
    text = path.read_text(encoding="utf-8")
    start, foot = _bounds(text)
    body = letter.strip()
    # The blank line after a frontmatter. A file with none gets one only when the letter itself opens with a rule,
    # which the reader would otherwise take for the start of a frontmatter.
    lead = "\n" if start > 0 or (body + "\n").startswith("---\n") else ""
    tail = text[foot:]
    if not tail and FOOTER_RULE in "\n" + body + "\n":
        tail = FOOTER_RULE   # no footer, and a rule inside the letter: an empty footer keeps it readable back
    new = text[:start] + lead + body + "\n" + tail
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(new, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def make_letter_checker(*, allowed_urls: Sequence[str], banned_phrases: Sequence[str], cv_facts: Optional[str],
                        tags: Sequence[str] = ()):
    """The dashboard's letter check, the generator's own `validate_letter` on the saved text: (text, row) -> errors,
    warnings and a word count. `cv_facts` None (the master CV is unreadable) skips the unsourced-number check."""
    from src.job_hunt.cover_letter import validate_letter

    def check(text: str, row) -> dict:
        known = None if cv_facts is None else "\n".join([cv_facts, str(row["title"] or ""), str(row["description"] or "")])
        result = validate_letter(letter_for_check(text), allowed_urls=allowed_urls, banned_phrases=banned_phrases,
                                 known_text=known, tags=tags)
        return {"errors": list(result.errors), "warnings": list(result.warnings), "words": result.words}

    return check


# --- versions ----------------------------------------------------------------------------------------------------------

def _next_n(versions: Path) -> int:
    top = 0
    if versions.is_dir():
        for p in versions.iterdir():
            m = _VERSIONED.match(p.name)
            if m:
                top = max(top, int(m["n"]))
    return top + 1


def _versioned_name(path: Path, n: int) -> str:
    stem, dot, ext = path.name.rpartition(".")
    return f"{stem}.{n}.{ext}" if dot and stem else f"{path.name}.{n}"


Moves = list[tuple[Path, Path]]   # (where it was, where it went)


def restore_moves(moves: Moves) -> None:
    """Put moved files back where they were (the dashboard's database write failed after the move)."""
    for src, dst in reversed(moves):
        with contextlib.suppress(OSError):
            os.replace(dst, src)


def _move_all(files: Sequence[Path], versions: Path) -> Moves:
    """Move each file to .versions/<stem>.<n>.<ext>, one shared n. All or nothing: a failure puts the moved ones back."""
    existing = [Path(f) for f in files if Path(f).is_file()]
    if not existing:
        return []
    versions.mkdir(exist_ok=True)
    n = _next_n(versions)
    done: list[tuple[Path, Path]] = []
    try:
        for src in existing:
            dst = versions / _versioned_name(src, n)
            os.replace(src, dst)
            done.append((src, dst))
    except BaseException:
        for src, dst in reversed(done):
            with contextlib.suppress(OSError):
                os.replace(dst, src)
        raise
    return done


def archive_letter_moves(path: Path) -> Moves:
    """Move the letter into the job folder's .versions/ as `Cover Letter - X.<n>.md`. Returns the moves."""
    path = Path(path)
    moved = _move_all([path], path.parent / VERSIONS_DIR)
    if not moved:
        raise VaultError("There's no letter to version.")
    return moved


def archive_letter(path: Path) -> Path:
    """archive_letter_moves, returning where the letter went."""
    return archive_letter_moves(path)[0][1]


def archive_cv_files(folder: Path, *, docx: Optional[Path], pdf: Optional[Path]) -> list[Path]:
    """archive_cv_moves, returning where the files went."""
    return [dst for _, dst in archive_cv_moves(folder, docx=docx, pdf=pdf)]


def archive_cv_moves(folder: Path, *, docx: Optional[Path], pdf: Optional[Path]) -> Moves:
    """Move a CV draft's own files (DOCX, PDF, warnings log, adapted.json and its rendered copy) into .versions/,
    so a fresh draft can take their place. Anything else in the folder (the letter, his notes) stays."""
    folder = Path(folder)
    files: list[Path] = []
    for f in (docx, pdf):
        if f:
            files.append(Path(f))
    if docx:
        files.append(Path(docx).with_suffix(".warnings.log"))
    files += [folder / "adapted.json", folder / ".adapted.rendered.json"]
    # only files that live in this job folder: the paths come from the database, so keep them in
    folder_real = folder.resolve()
    files = [f for f in files if f.resolve().parent == folder_real]
    return _move_all(files, folder / VERSIONS_DIR)
