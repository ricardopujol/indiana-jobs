"""Extracts the VPS's "CV drafts" tar stream into the PC's applications folder (sync_applications.ps1 runs it).

Windows tar.exe writes names in the ANSI code page, so it skips a folder with a Cyrillic name; Python's tarfile writes
any name. It never deletes, and it never overwrites a file edited on the PC. For each file in the archive:

- missing here: written ("new");
- changed on the VPS since the last sync, untouched here: replaced ("updated");
- edited here, unchanged on the VPS: left alone ("kept local");
- changed on both sides: left alone, and the VPS version is saved beside it as "<name> (VPS)<ext>" ("conflict",
  reported once);
- otherwise: left alone ("unchanged").

"Changed" is read from file times: tar keeps the VPS's time and a written file gets it. For every file,
applications/.sync-manifest.json keeps the VPS time last seen and the local time the sync left, so a newer VPS time
is a VPS change and a different local time is an edit here. Without a record of a file (the first sync), a VPS copy
newer than the local file replaces it and an older one is left alone.

A file it can't write (open in Word) or a member the "data" filter refuses (a path or a link out of the folder, a
device) is reported and skipped, and the rest still goes in.

    python -I scripts/extract_applications.py <archive.tar> <dest folder>

Exit code 0 when everything went in, 2 when something was skipped (each one named on stderr), 1 when the archive
is damaged or this Python is too old. Standard library only; needs Python 3.11.4+ (tarfile's "data" filter).
"""

from __future__ import annotations

import json
import posixpath
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

MANIFEST = ".sync-manifest.json"
SLACK = 0.01   # seconds: file times round-trip through NTFS and float with a little noise


@dataclass
class Result:
    new: int = 0
    updated: int = 0
    unchanged: int = 0
    kept_local: int = 0
    conflicts: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (f"new {self.new}, updated {self.updated}, unchanged {self.unchanged}, kept local {self.kept_local}, "
                f"conflicts {len(self.conflicts)}, skipped {len(self.failed)}")


class TooOldPython(RuntimeError):
    pass


def _load_manifest(dest: Path) -> dict[str, list[float]]:
    """name -> [the VPS file time last seen, the local file time the sync left]; {} when missing or unreadable."""
    try:
        data = json.loads((dest / MANIFEST).read_text(encoding="utf-8"))
        return {str(k): [float(v[0]), float(v[1])] for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        return {}


def _save_manifest(dest: Path, manifest: dict[str, list[float]]) -> None:
    tmp = dest / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    tmp.replace(dest / MANIFEST)


def _vps_copy_name(name: str) -> str:
    path = PurePosixPath(name)
    return str(path.with_name(f"{path.stem} (VPS){path.suffix}"))


def _one(tar: tarfile.TarFile, member: tarfile.TarInfo, dest: Path, manifest: dict, result: Result) -> None:
    tarfile.data_filter(member, str(dest))           # refuses a path or a link out of dest, a device, ...
    if not member.isfile():
        tar.extract(member, dest, filter="data")     # folders (and links that stay inside)
        return
    key = posixpath.normpath(member.name)
    target = dest / key
    if not target.exists():
        tar.extract(member, dest, filter="data")     # sets the file time to the VPS's
        manifest[key] = [member.mtime, target.stat().st_mtime]
        result.new += 1
        return
    local = target.stat().st_mtime
    known = manifest.get(key)                        # [the VPS time last seen, the local time it left behind]
    if known is None:                                # no record: the newer side wins, nothing is overwritten blind
        vps_changed, local_changed = member.mtime > local + SLACK, local > member.mtime + SLACK
    else:
        vps_changed, local_changed = member.mtime > known[0] + SLACK, abs(local - known[1]) > SLACK
    if vps_changed and local_changed and known is not None:
        tar.extract(member.replace(name=_vps_copy_name(member.name), deep=False), dest, filter="data")
        manifest[key] = [member.mtime, known[1]]     # reported once; from now on the local file is simply kept
        result.conflicts.append(key)
    elif vps_changed:
        tar.extract(member, dest, filter="data")
        manifest[key] = [member.mtime, target.stat().st_mtime]
        result.updated += 1
    elif local_changed:
        result.kept_local += 1
    else:
        manifest[key] = [member.mtime, local]
        result.unchanged += 1


def extract(archive: Path, dest: Path) -> Result:
    """Bring `archive` into `dest` by the rules above. Raises tarfile.ReadError on a damaged archive and
    TooOldPython when tarfile has no "data" filter."""
    if not hasattr(tarfile, "data_filter"):
        raise TooOldPython("this Python has no tarfile 'data' filter: the sync needs Python 3.11.4 or newer")
    dest.mkdir(parents=True, exist_ok=True)
    manifest = _load_manifest(dest)
    result = Result()
    try:
        with tarfile.open(archive, "r:") as tar:
            for member in tar:
                try:
                    _one(tar, member, dest, manifest, result)
                except tarfile.ReadError:
                    raise
                except (OSError, tarfile.TarError) as e:
                    result.failed.append(member.name)
                    print(f"could not write {member.name}: {e}", file=sys.stderr)
    finally:
        _save_manifest(dest, manifest)
    return result


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 1
    try:
        result = extract(Path(argv[0]), Path(argv[1]))
    except TooOldPython as e:
        print(str(e), file=sys.stderr)
        return 1
    except tarfile.ReadError as e:
        print(f"the archive from the VPS is damaged or cut short ({e}); nothing after that point came in",
              file=sys.stderr)
        return 1
    for name in result.conflicts:
        print(f"conflict: {name} changed here and on the VPS; kept yours, saved the VPS one as {_vps_copy_name(name)}")
    print(result.summary())
    return 2 if result.failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
