"""The guard for every commit: no file git would commit holds the owner's personal data.

This file holds no personal value. The forbidden tokens are read at run time from private, gitignored sources:
- `config/private-guard.txt`: one token per line (case-insensitive), `re:` for a regular expression, `#` for a
  comment (copy `config/private-guard.example.txt`). Its presence marks the owner's checkout.
- the private master CV (`paths.master_cv` in config.local.yaml): the name and surname, every contact link, the
  employers, the project titles, the clients and the locked summary sentences;
- this machine's git identity (user.name, user.email) and the home folder's name, as a `Users/<name>` path.

Without `config/private-guard.txt` (a public clone, CI) there is nothing private to leak, so the content check skips.
It reads every tracked file and every untracked file that isn't gitignored (what `git add -A` would take), and the
members of zip-based files (.docx, .xlsx, .pptx, .zip) and of .gz files. A hit is reported by file and token
number, never by its value, so a CI log doesn't print the owner's data either.

Two exceptions. The root pyproject.toml's authors line may hold exactly
`authors = [{ name = "<the full name in the master CV>" }]` (owner's decision, 2026-11-12), and the root LICENSE's
copyright line may hold exactly `Copyright (c) <year> <the full name>` (public-release brief, 2026-12-18). Only that
whole line is left out; the name or the surname anywhere else, or anything more on that line, is a hit.
"""

from __future__ import annotations

import gzip
import io
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from src import sources

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "config" / "private-guard.txt"
ZIPPED = {".docx", ".xlsx", ".pptx", ".zip"}
MIN_LEN = 5   # shorter tokens ("Tag", "Arc") would match ordinary words
has_git = pytest.mark.skipif(shutil.which("git") is None or not (ROOT / ".git").exists(), reason="needs the git checkout")

# Every private path: none may be tracked, and the repo's own .gitignore must ignore each one.
PRIVATE = ["config.local.yaml", "config/automation_wording.json", "config/job_hunt/hunt.yaml",
           "config/job_hunt/brief.md", "config/job_hunt/studios.yaml", "config/job_hunt/prompts/x.md",
           "config/private-guard.txt", "data/master_cv.json", "data/supplemental_experience.json",
           "deploy/vps/vps.local", "apis.txt", "scp", "AGENTS.md", ".env", ".env.local", "state/x",
           ".claude/settings.local.json", ".claude/scheduled_tasks.lock", "applications/x"]


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=60).stdout


def _patterns_from_guard(text: str) -> list[re.Pattern]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        out.append(re.compile(line[3:], re.I) if line.startswith("re:") else _literal(line))
    return out


def _literal(token: str) -> re.Pattern:
    return re.compile(re.escape(token.strip()), re.I)


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


# Words of a company or client name that say nothing on their own (the brand word is what people write).
GENERIC_WORDS = frozenset({
    "studio", "studios", "games", "game", "gaming", "inc", "ltd", "llc", "gmbh", "corp", "co", "company", "group",
    "entertainment", "interactive", "audio", "media", "music", "sound", "labs", "lab", "digital", "productions",
    "production", "agency", "the", "of", "and", "de", "del", "la", "el", "los", "las", "y", "e", "and", "&",
})


def _brand_words(name: str) -> list[str]:
    """The distinctive words of a multi-word company or client name ("Brightfin Games" -> ["Brightfin"])."""
    words = re.findall(r"[^\W_][\w'’.-]*", name)
    return [w for w in words if w.lower().strip(".") not in GENERIC_WORDS] if len(words) > 1 else []


def _tokens_from_master_cv(cv: dict) -> list[str]:
    info = cv.get("personal_info") or {}
    name = str(info.get("name") or "").strip()
    found = [name, *name.split()[1:]]                                      # the full name and the surname(s)
    for url in _strings(info.get("links")):
        found.append(re.sub(r"^(?:https?://)?(?:www\.)?|/+$", "", url.strip()))
    for job in cv.get("work_experience") or []:
        names = [str(job.get("company") or ""), *_strings(job.get("notable_clients"))]
        found += names + [w for n in names for w in _brand_words(n)]
        found += [str(p.get("title") or "") for p in job.get("projects") or []]
    found += _strings((cv.get("professional_summary") or {}).get("locked_sentence"))
    return found


def _private_patterns() -> list[re.Pattern]:
    patterns = _patterns_from_guard(GUARD.read_text(encoding="utf-8"))
    tokens: list[str] = []
    master = (sources.load_config(ROOT).get("paths") or {}).get("master_cv")
    if master:
        path = Path(master) if Path(master).is_absolute() else ROOT / master
        if path.is_file():
            tokens += _tokens_from_master_cv(json.loads(path.read_text(encoding="utf-8")))
    tokens += [_git("config", "user.name").strip(), _git("config", "user.email").strip()]
    patterns += [_literal(t) for t in tokens if len(t.strip()) >= MIN_LEN]
    patterns.append(re.compile(r"users[\\/]+" + re.escape(Path.home().name) + r"\b", re.I))   # a bare profile path
    return patterns


def _owner_name() -> str:
    """The full name in the private master CV ("" when there is none)."""
    master = (sources.load_config(ROOT).get("paths") or {}).get("master_cv")
    path = (Path(master) if Path(master).is_absolute() else ROOT / master) if master else None
    if path is None or not path.is_file():
        return ""
    return str((json.loads(path.read_text(encoding="utf-8")).get("personal_info") or {}).get("name") or "").strip()


def _authors_line(name: str) -> re.Pattern:
    """The one place the owner's name may be public (owner's decision, 2026-11-12): the root pyproject.toml's authors
    line holding exactly `{ name = "<the full name>" }` and nothing else (no email, URL, phone, path)."""
    return re.compile(r'(?m)^[ \t]*authors[ \t]*=[ \t]*\[\{[ \t]*name[ \t]*=[ \t]*"' + re.escape(name)
                      + r'"[ \t]*\}\][ \t]*\r?$')


def _copyright_line(name: str) -> re.Pattern:
    """The second public place (public-release brief, 2026-12-18): the root LICENSE's copyright line holding exactly
    `Copyright (c) <year or year range> <the full name>` and nothing else. (c), (C) or ©; a year is 19xx or 20xx and a
    range uses a plain hyphen. Anything else (an en dash, no (c), a word before Copyright) stays scanned."""
    year = r"(?:19|20)\d{2}"
    return re.compile(r"(?m)^[ \t]*Copyright[ \t]+(?:\([cC]\)|©)[ \t]+" + year + r"(?:[ \t]*-[ \t]*" + year
                      + r")?[ \t]+" + re.escape(name) + r"[ \t]*\r?$")


# The only files with an exempt line: exact names, directly in the repo root.
_EXEMPT_LINES = {"pyproject.toml": _authors_line, "LICENSE": _copyright_line}


def _exempt_line(path: Path, root: Path, author: str):
    """The line pattern `path` may leave out, or None. The name must match exactly (no "License" on Windows) and the
    file must sit in `root` itself, not in a subfolder."""
    make = _EXEMPT_LINES.get(path.name)
    if not author or make is None or path.parent.resolve() != root.resolve():
        return None
    return make(author)


def _texts(path: Path, *, root: Path = ROOT, author: str = ""):
    """(where, text) for a file, and for each member of a zip-based or gzip file. In `root`'s own pyproject.toml
    the authors line that holds exactly `author` is left out, and in `root`'s own LICENSE its copyright line."""
    line = _exempt_line(path, root, author)
    if line is not None:
        yield path.name, line.sub("", path.read_bytes().decode("utf-8", errors="replace"))
        return
    data = path.read_bytes()
    if path.suffix.lower() in ZIPPED:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for member in z.namelist():
                    yield f"{path.name}!{member}", z.read(member).decode("utf-8", errors="replace")
            return
        except zipfile.BadZipFile:
            pass
    if path.suffix.lower() == ".gz":
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError):
            pass
    yield path.name, data.decode("utf-8", errors="replace")


def _scan(paths: list[Path], patterns: list[re.Pattern], *, root: Path = ROOT, author: str = "") -> list[str]:
    hits = []
    for path in paths:
        if not path.is_file():                       # deleted in the working tree
            continue
        for where, text in _texts(path, root=root, author=author):
            found = [f"token {i}" for i, p in enumerate(patterns, 1) if p.search(text)]
            if found:
                hits.append(f"{path.relative_to(ROOT) if path.is_relative_to(ROOT) else path} ({where}): "
                            f"{', '.join(found)}")
    return hits


def _files_git_would_commit() -> list[Path]:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         capture_output=True, timeout=60, check=True).stdout.decode("utf-8")
    return [ROOT / p for p in sorted({p for p in out.split("\0") if p})]


@has_git
@pytest.mark.skipif(not GUARD.is_file(), reason="no config/private-guard.txt: not the owner's checkout, nothing to leak")
def test_no_file_git_would_commit_holds_the_owners_data():
    hits = _scan(_files_git_would_commit(), _private_patterns(), author=_owner_name())
    assert not hits, "personal data in files git would commit (token numbers count the private sources in order):\n" \
        + "\n".join(hits)


# --- the scanner itself, on made-up data ---------------------------------------------------------------------------

def test_the_scanner_reads_inside_zipped_and_gzipped_files_and_matches_a_bare_profile_path(tmp_path):
    docx = tmp_path / "t.docx"
    with zipfile.ZipFile(docx, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("docProps/core.xml", "<dc:creator>Avery Quill</dc:creator>")
    gz = tmp_path / "t.json.gz"
    gz.write_bytes(gzip.compress(b'{"site": "avery-quill.example"}'))
    plain = tmp_path / "t.ps1"
    plain.write_text("$Root = 'C:\\Users\\averyq'\n", encoding="utf-8")
    clean = tmp_path / "clean.txt"
    clean.write_text("nothing here", encoding="utf-8")
    patterns = _patterns_from_guard("# a comment\nAvery Quill\nre:avery-quill\\.example\n")
    patterns.append(re.compile(r"users[\\/]+" + re.escape("averyq") + r"\b", re.I))
    hits = _scan([docx, gz, plain, clean], patterns)
    assert len(hits) == 3 and not any("clean.txt" in h for h in hits)
    assert "Avery" not in "\n".join(hits)        # a hit names the token number, not the value


_PATTERNS = [_literal("Avery Quill"), _literal("Quill")]
_GOOD_AUTHORS = 'authors = [{ name = "Avery Quill" }]\n'


def _root_pyproject_hits(tmp_path: Path, text: str) -> list[str]:
    root = tmp_path / "repo"
    return _scan([_mk_file(root / "pyproject.toml", text)], _PATTERNS, root=root, author="Avery Quill")


def test_the_owners_full_name_alone_is_allowed_on_the_root_pyproject_authors_line(tmp_path):
    # Owner's decision, 2026-11-12: the public author name goes in pyproject.toml's authors, with no email.
    assert _root_pyproject_hits(tmp_path, '[project]\nname = "x"\n' + _GOOD_AUTHORS) == []


@pytest.mark.parametrize("line", [
    'authors = [{ name = "Avery Quill", email = "a@q.example" }]',     # an email key
    'authors = [{ name = "Avery Quill +1 514 555 0100" }]',             # a phone number
    'authors = [{ name = "Avery Quill https://aq.example" }]',          # a URL
    'authors = [{ name = "Avery Quill C:/Users/averyq" }]',             # a home path
    'authors = [{ name = "Avery Quill \\u0040q.example" }]',            # an escaped @
    'authors = [{ name = "Avery Quill @" }]',                           # an @ alone
    'authors = [{ name = "Avery Quill" }, { name = "x" }]',             # anything else on the line
])
def test_an_authors_line_with_anything_but_the_full_name_is_scanned(tmp_path, line):
    assert len(_root_pyproject_hits(tmp_path, line + "\n")) == 1


def test_the_name_or_the_surname_elsewhere_in_the_root_pyproject_is_a_hit(tmp_path):
    assert len(_root_pyproject_hits(tmp_path, _GOOD_AUTHORS + 'description = "by Avery Quill"\n')) == 1
    assert len(_root_pyproject_hits(tmp_path, _GOOD_AUTHORS + 'description = "Quill tools"\n')) == 1


def test_the_exception_is_only_for_the_root_pyproject(tmp_path):
    root = tmp_path / "repo"
    nested = _mk_file(root / "sub" / "pyproject.toml", _GOOD_AUTHORS)
    other = _mk_file(root / "README.md", _GOOD_AUTHORS)
    assert len(_scan([nested, other], _PATTERNS, root=root, author="Avery Quill")) == 2


# Public-release brief, 2026-12-18: the MIT LICENSE names the owner as the copyright holder.
_MIT_HEAD = "MIT License\n\n"
_GOOD_COPYRIGHT = "Copyright (c) 2026 Avery Quill\n"
_MIT_BODY = "\nPermission is hereby granted, free of charge, to any person obtaining a copy\n"


def _root_license_hits(tmp_path: Path, text: str, name: str = "LICENSE") -> list[str]:
    root = tmp_path / "repo"
    return _scan([_mk_file(root / name, text)], _PATTERNS, root=root, author="Avery Quill")


@pytest.mark.parametrize("line", ["Copyright (c) 2026 Avery Quill", "Copyright (c) 2025-2026 Avery Quill",
                                  "Copyright (C) 2026 Avery Quill", "Copyright © 2026 Avery Quill"])
def test_the_owners_full_name_alone_is_allowed_on_the_root_license_copyright_line(tmp_path, line):
    assert _root_license_hits(tmp_path, _MIT_HEAD + line + "\n" + _MIT_BODY) == []


@pytest.mark.parametrize("line", [
    "Copyright (c) 2026 Avery Quill <a@q.example>",                     # an email
    "Copyright (c) 2026 Avery Quill https://aq.example",                # a URL
    "Copyright (c) 2026 Avery Quill, Montreal",                         # anything more
    "Copyright (c) 2026 Quill",                                         # the surname alone
    "  Avery Quill",                                                    # no copyright line at all
    "See Copyright (c) 2026 Avery Quill",                               # a word before Copyright (the ^ anchor)
    "Copyright (c) 4821-7730 Avery Quill",                              # digits that aren't years (Dexter 1)
    "Copyright (c) 2025–2026 Avery Quill",                              # an en dash in the range
    "Copyright 2026 Avery Quill",                                       # no (c)
])
def test_a_license_line_with_anything_but_the_copyright_and_full_name_is_scanned(tmp_path, line):
    assert len(_root_license_hits(tmp_path, _MIT_HEAD + line + "\n" + _MIT_BODY)) == 1


def test_the_name_elsewhere_in_the_root_license_is_a_hit(tmp_path):
    assert len(_root_license_hits(tmp_path, _MIT_HEAD + _GOOD_COPYRIGHT + _MIT_BODY + "Ask Avery Quill.\n")) == 1


def test_the_license_exception_is_only_for_the_root_license_file(tmp_path):
    root = tmp_path / "repo"
    nested = _mk_file(root / "sub" / "LICENSE", _MIT_HEAD + _GOOD_COPYRIGHT)
    other = _mk_file(root / "LICENSE.md", _MIT_HEAD + _GOOD_COPYRIGHT)
    readme = _mk_file(root / "README.md", _GOOD_COPYRIGHT)
    assert len(_scan([nested, other, readme], _PATTERNS, root=root, author="Avery Quill")) == 3


def test_the_copyright_line_with_crlf_line_endings_is_still_left_out(tmp_path):
    text = (_MIT_HEAD + _GOOD_COPYRIGHT + _MIT_BODY).replace("\n", "\r\n")
    root = tmp_path / "repo"
    lic = root / "LICENSE"
    lic.parent.mkdir(parents=True)
    lic.write_bytes(text.encode("utf-8"))
    assert _scan([lic], _PATTERNS, root=root, author="Avery Quill") == []


def test_a_root_license_named_in_another_case_gets_no_exception(tmp_path):
    # Dexter 2: on Windows a resolved-path compare ignores case; the exact name must match.
    assert len(_root_license_hits(tmp_path, _MIT_HEAD + _GOOD_COPYRIGHT, name="License")) == 1


def test_each_exception_holds_only_in_its_own_file(tmp_path):
    # Miguel 7: the authors form in LICENSE and the copyright form in pyproject.toml are both hits.
    root = tmp_path / "repo"
    lic = _mk_file(root / "LICENSE", _GOOD_AUTHORS)
    pyproject = _mk_file(root / "pyproject.toml", _GOOD_COPYRIGHT)
    assert len(_scan([lic, pyproject], _PATTERNS, root=root, author="Avery Quill")) == 2


def test_without_an_owner_name_the_root_license_is_scanned_whole(tmp_path):
    root = tmp_path / "repo"
    lic = _mk_file(root / "LICENSE", _MIT_HEAD + _GOOD_COPYRIGHT)
    assert len(_scan([lic], _PATTERNS, root=root, author="")) == 1


def _mk_file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_master_cv_tokens_cover_the_name_links_employers_titles_clients_and_locked_sentence():
    cv = {"personal_info": {"name": "Avery Quill", "links": {"email": "avery@q.example",
                                                            "linkedin": "https://www.linkedin.com/in/avery-q/"}},
          "work_experience": [{"company": "Brightfin Labs", "notable_clients": ["Orbital Foods"],
                               "projects": [{"title": "Skyward Drift"}]}],
          "professional_summary": {"locked_sentence": {"en": "Ten years of making things."}}}
    tokens = _tokens_from_master_cv(cv)
    for want in ("Avery Quill", "Quill", "avery@q.example", "linkedin.com/in/avery-q", "Brightfin Labs",
                 "Orbital Foods", "Skyward Drift", "Ten years of making things."):
        assert want in tokens, want


def test_the_brand_word_of_a_multi_word_employer_or_client_is_a_token_of_its_own(tmp_path):
    # Miguel M1: people write the short form ("Brightfin"), not the CV's full name ("Brightfin Labs").
    cv = {"work_experience": [{"company": "Brightfin Games Studio", "notable_clients": ["Orbital Foods Group"]},
                              {"company": "Casa de Tolmo y Hijos"}]}
    tokens = _tokens_from_master_cv(cv)
    for want in ("Brightfin", "Orbital", "Tolmo", "Hijos"):
        assert want in tokens, want
    for generic in ("Games", "Studio", "Group", "de", "y"):
        assert generic not in tokens, generic
    planted = tmp_path / "notes.md"
    planted.write_text("I shipped two games at Brightfin.\n", encoding="utf-8")
    clean = tmp_path / "clean.md"
    clean.write_text("Bright fins and games studios.\n", encoding="utf-8")
    hits = _scan([planted, clean], [_literal(t) for t in tokens if len(t) >= MIN_LEN])
    assert len(hits) == 1 and "notes.md" in hits[0]


# --- the private files can't reach a commit --------------------------------------------------------------------------

@has_git
def test_no_private_path_is_tracked():
    tracked = _git("ls-files", "--cached", "--", *[p.rsplit("/x", 1)[0] for p in PRIVATE]).split()
    assert tracked == [], tracked


@has_git
def test_the_repos_own_gitignore_ignores_every_private_path():
    # No global excludes (core.excludesFile=), so only this repo's rules count; without -v, a path re-included by a
    # `!` pattern is not printed.
    done = subprocess.run(["git", "-c", "core.excludesFile=", "-C", str(ROOT), "check-ignore", "--no-index", *PRIVATE],
                          capture_output=True, text=True, timeout=60)
    ignored = set(done.stdout.split("\n")) - {""}
    assert ignored == set(PRIVATE), sorted(set(PRIVATE) - ignored)
    kept = subprocess.run(["git", "-c", "core.excludesFile=", "-C", str(ROOT), "check-ignore", "--no-index",
                           ".env.example", "config/private-guard.example.txt", "src/applications/x"],
                          capture_output=True, text=True, timeout=60).stdout.split()
    assert kept == [], kept     # the tracked examples stay visible; only the root applications/ folder is ignored
