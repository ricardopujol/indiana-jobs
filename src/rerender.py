"""Save a CV draft's editable content (adapted.json) and rebuild the DOCX/PDF from it.

``run_adapt`` writes ``adapted.json`` next to the DOCX. It is self-contained: the
adapted content is index-based, so it embeds a snapshot of the master CV and the
supplemental experience the render read, and ``rerender`` renders from that snapshot,
never from today's vault files. Nothing here calls an LLM, and nothing trims to two
pages: an edit is the owner's choice.

Safety, for a caller that isn't a terminal (the dashboard):

* The edited content may be passed as a dict or model: it's validated before anything
  touches disk.
* A per-folder lock file (``.rerender.lock``, ``O_EXCL``, stale after ``LOCK_STALE_SECONDS``)
  stops two re-renders racing. It only guards this process family on one machine: the
  caller should also hold the job-hunt flock on the VPS.
* Previous states are kept in ``<job folder>/.versions/`` (``adapted.<n>.json``,
  ``<stem>.<n>.docx`` and ``<stem>.<n>.pdf`` when there was one), ``n`` = highest + 1.
* Any failure rolls back: the old files stay as they were.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterator, Optional, Union

from pydantic import BaseModel, StrictBool, ValidationError, field_validator

from src import sources
from src.page_fit import count_pdf_pages
from src.pdf_export import PdfExportError, docx_to_pdf, find_soffice
from src.renderer import RenderConfig, render_docx
from src.schema import AdaptedCV, ContentPolicy, MasterCV, SupplementalExperience
from src.validator import validate_all

ADAPTED_JSON = "adapted.json"
# What the current DOCX was rendered from. adapted.json can be edited in place, so this
# copy is the content behind the live DOCX (the undo copy of it is the version's JSON).
RENDERED_JSON = ".adapted.rendered.json"
VERSIONS_DIR = ".versions"
LOCK_NAME = ".rerender.lock"
LOCK_STALE_SECONDS = 600.0
SCHEMA_VERSION = 1
MAX_PAGES = 2
_TOP_KEYS = {"schema", "adapted", "master", "supplemental", "render"}
VERSION_JSON_RE = re.compile(r"adapted\.([0-9]+)\.json")  # a kept version's content file
_BAD_STEM_CHARS = set('/\\:*?"<>|\x00')


class RerenderError(Exception):
    """Base of every failure ``rerender`` raises on purpose."""


class NotFound(RerenderError):
    """The job folder or its adapted.json doesn't exist."""


class Invalid(RerenderError):
    """The content or the saved file failed validation. ``errors`` is [{"loc": [...], "msg": ...}]."""

    def __init__(self, message: str, errors: Optional[list[dict[str, Any]]] = None) -> None:
        super().__init__(message)
        self.errors = errors or []


class Busy(RerenderError):
    """Another re-render holds this folder's lock."""


class RenderFailed(RerenderError):
    """Rendering or file IO failed (the cause is chained); the old files were left as they were."""


@dataclass
class RerenderResult:
    docx_path: Path
    pdf_path: Optional[Path] = None
    pages: Optional[int] = None
    previous_version: int = 0  # n of the version entry that holds the state before this render
    version_dir: Optional[Path] = None
    kept: list[str] = field(default_factory=list)  # names in version_dir
    pdf_removed: bool = False  # an old PDF was moved into the version set and no fresh one made
    errors: list[str] = field(default_factory=list)  # policy/fact violations: shown, never a block
    warnings: list[str] = field(default_factory=list)


class RenderInfo(BaseModel):
    """What's needed to render the same file again. Paths with ``_source`` or ``template`` are info only."""

    role_title: Optional[str] = None
    include_music_link: StrictBool = False
    file_stem: str
    docx: Optional[str] = None
    language: str = ""
    archetype: str = ""
    template: str = ""  # info: the repo's config path decides which template renders
    template_sha256: Optional[str] = None
    master_source: str = ""
    supplemental_source: str = ""
    docx_sha256: Optional[str] = None  # sha256 of the DOCX this content was rendered into

    @field_validator("file_stem")
    @classmethod
    def _safe_stem(cls, v: str) -> str:
        if (
            not v.strip() or v != v.strip() or ".." in v or v.startswith(".")
            or any(c in _BAD_STEM_CHARS for c in v) or Path(v).name != v
        ):
            raise ValueError("file_stem must be a plain file name (no separators, no '..')")
        return v


@dataclass
class _Saved:
    adapted: AdaptedCV
    master: MasterCV
    supplemental: SupplementalExperience
    render: RenderInfo
    data: dict[str, Any]  # the raw wrapper
    revision: str = ""  # sha256 of the saved text: changes whenever the file's content does


# --- helpers -----------------------------------------------------------------------

def sha256_of(path: Path) -> Optional[str]:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def portable_path(path: Path, root: Path) -> str:
    """``path`` relative to the repo root (forward slashes) when it's inside it, else absolute. Info only."""
    try:
        return Path(path).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _dump(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _pyd_errors(e: ValidationError) -> list[dict[str, Any]]:
    return [{"loc": [str(p) for p in err["loc"]], "msg": err["msg"]} for err in e.errors()]


def _fmt(errors: list[dict[str, Any]]) -> str:
    return "; ".join(f"{'.'.join(err['loc'])}: {err['msg']}" for err in errors[:5])


def _check_adapted_dict(raw: Any) -> AdaptedCV:
    if not isinstance(raw, dict):
        raise Invalid("The adapted content must be an object.", [{"loc": ["adapted"], "msg": "not an object"}])
    unknown = sorted(set(raw) - set(AdaptedCV.model_fields))
    if unknown:
        raise Invalid(
            f"Unknown field(s) in the adapted content: {', '.join(unknown)}.",
            [{"loc": ["adapted", k], "msg": "unknown field"} for k in unknown],
        )
    try:
        return AdaptedCV.model_validate(raw)
    except ValidationError as e:
        errs = [{"loc": ["adapted", *err["loc"]], "msg": err["msg"]} for err in _pyd_errors(e)]
        raise Invalid(f"The adapted content failed validation ({_fmt(errs)}).", errs) from e


def _parse_saved(text: str, where: str) -> _Saved:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise Invalid(f"{where} isn't valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise Invalid(f"{where} must be a JSON object.")
    unknown = sorted(set(data) - _TOP_KEYS)
    if unknown:
        raise Invalid(f"{where} has unknown top-level key(s): {', '.join(unknown)}.")
    schema = data.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise Invalid(f"{where} has schema {schema!r}; expected {SCHEMA_VERSION}.")
    for key in ("adapted", "master", "render"):
        if not isinstance(data.get(key), dict):
            raise Invalid(f"{where} needs a '{key}' object.")
    sup = data.get("supplemental")
    if sup is not None and not isinstance(sup, dict):
        raise Invalid(f"{where}: 'supplemental' must be an object or null.")
    try:
        adapted = _check_adapted_dict(data["adapted"])
    except Invalid as e:
        raise Invalid(f"{where}: {e}", e.errors) from e
    try:
        render = RenderInfo.model_validate(data["render"])
        master = MasterCV.model_validate(data["master"])
        supplemental = SupplementalExperience.model_validate(sup or {})
    except ValidationError as e:
        errs = _pyd_errors(e)
        raise Invalid(f"{where} failed validation ({_fmt(errs)}).", errs) from e
    if render.docx is not None and render.docx != f"{render.file_stem}.docx":
        raise Invalid(f"{where}: render.docx doesn't match render.file_stem.")
    return _Saved(adapted, master, supplemental, render, data, hashlib.sha256(text.encode("utf-8")).hexdigest())


Saved = _Saved  # the public name of what ``load_saved`` returns


def load_saved(job_folder: Path, name: str = ADAPTED_JSON) -> _Saved:
    """Read and validate ``<job_folder>/<name>`` (adapted.json by default). Nothing is written.

    Raises ``NotFound`` if the file isn't there and ``Invalid`` if it isn't a valid saved draft.
    """
    path = Path(job_folder) / name
    try:
        raw = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        raise NotFound(f"No {name} in {job_folder}.") from None
    except OSError as e:
        raise Invalid(f"Couldn't read {path}: {e}") from e
    return _parse_saved(raw.decode("utf-8", "replace"), name)


def _wrapper(
    adapted: AdaptedCV,
    master: MasterCV,
    supplemental: Optional[SupplementalExperience],
    render: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "adapted": adapted.model_dump(mode="json"),
        "master": master.model_dump(mode="json"),
        "supplemental": supplemental.model_dump(mode="json") if supplemental is not None else None,
        "render": render,
    }


def save_adapted_json(
    job_folder: Path,
    adapted: AdaptedCV,
    *,
    master: MasterCV,
    supplemental: Optional[SupplementalExperience],
    role_title: Optional[str],
    include_music_link: bool,
    template_path: Path,
    file_stem: str,
    language: str,
    archetype: str,
    master_source: Path,
    supplemental_source: Path,
    root: Path,
) -> Path:
    """Write adapted.json (atomically): the editable content plus a snapshot of what the render read.

    ``supplemental=None`` is the explicit "none" (the file was missing or invalid).
    Call it after the final DOCX exists: the DOCX's sha256 goes in, to spot Word edits later.
    """
    render = {
        "role_title": role_title,
        "include_music_link": include_music_link,
        "file_stem": file_stem,
        "docx": f"{file_stem}.docx",
        "language": language,
        "archetype": archetype,
        "template": portable_path(template_path, root),
        "template_sha256": sha256_of(template_path),
        "master_source": portable_path(master_source, root),
        "supplemental_source": portable_path(supplemental_source, root),
        "docx_sha256": sha256_of(job_folder / f"{file_stem}.docx"),
    }
    text = _dump(_wrapper(adapted, master, supplemental, render))
    job_folder.mkdir(parents=True, exist_ok=True)
    path = job_folder / ADAPTED_JSON
    _atomic_write(path, text)
    _atomic_write(job_folder / RENDERED_JSON, text)
    return path


@contextlib.contextmanager
def _folder_lock(job_folder: Path) -> Iterator[None]:
    lock = job_folder / LOCK_NAME
    for attempt in (1, 2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                continue
            if attempt == 1 and age > LOCK_STALE_SECONDS:
                lock.unlink(missing_ok=True)
                continue
            raise Busy(f"Another re-render is running in {job_folder}.") from None
        except OSError as e:
            raise RenderFailed(f"Couldn't take the lock in {job_folder}: {e}") from e
    else:  # pragma: no cover - the loop either breaks or raises
        raise Busy(f"Another re-render is running in {job_folder}.")
    try:
        os.write(fd, f"{os.getpid()}\n".encode())
        os.close(fd)
        yield
    finally:
        lock.unlink(missing_ok=True)


def _next_version(versions: Path) -> int:
    top = 0
    if versions.is_dir():
        for p in versions.iterdir():
            m = VERSION_JSON_RE.fullmatch(p.name) or re.fullmatch(r".+\.(\d+)\.(?:docx|pdf)", p.name)
            if m:
                top = max(top, int(m.group(1)))
    return top + 1


def _read_bytes(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _restore(path: Path, data: Optional[bytes]) -> None:
    if data is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(data)


# --- the re-render -------------------------------------------------------------------

def rerender(
    job_folder: Path,
    adapted: Union[dict[str, Any], AdaptedCV, None] = None,
    *,
    pdf: Optional[bool] = None,
    base: Optional[_Saved] = None,
) -> RerenderResult:
    """Rebuild the DOCX (and PDF) of ``job_folder`` from its adapted.json.

    ``base``: render with this saved draft's master, supplemental and render settings instead of the
    folder's current ones (a restored version brings its own, because its content is index-based);
    the folder's file names are kept.
    ``adapted``: the edited content (dict or model), validated before anything is written;
    None re-renders whatever adapted.json holds now (edited in place). ``pdf``: True makes a PDF,
    False doesn't, None (the default) rebuilds one only if the folder already has one. An old PDF
    that isn't replaced is moved into the version set, never left beside the new DOCX.
    Policy and fact findings land in ``errors``/``warnings`` and never block.
    """
    job_folder = Path(job_folder)
    if not job_folder.is_dir():
        raise NotFound(f"Job folder not found: {job_folder}")
    edited = _check_adapted_dict(adapted.model_dump(mode="json") if isinstance(adapted, AdaptedCV) else adapted) \
        if adapted is not None else None
    with _folder_lock(job_folder):
        return _rerender_locked(job_folder, edited, pdf, base)


def _with_folder_names(base: _Saved, current_bytes: Optional[bytes]) -> _Saved:
    """``base`` keeping the file names of the folder's current draft (when it can be read)."""
    try:
        cur = _parse_saved((current_bytes or b"").decode("utf-8", "replace"), ADAPTED_JSON).render
    except Invalid:
        return base
    return replace(base, render=base.render.model_copy(update={"file_stem": cur.file_stem, "docx": cur.docx}))


def _rerender_locked(
    job_folder: Path, edited: Optional[AdaptedCV], pdf: Optional[bool], base: Optional[_Saved] = None,
) -> RerenderResult:
    current_path = job_folder / ADAPTED_JSON
    snapshot_path = job_folder / RENDERED_JSON
    current_bytes = _read_bytes(current_path)
    snapshot_bytes = _read_bytes(snapshot_path)

    # The saved wrapper: a snapshot of master/supplemental/render settings. With explicit edited
    # content, a damaged adapted.json can fall back to the last-rendered snapshot.
    if base is not None:
        saved = _with_folder_names(base, current_bytes)
    else:
        if current_bytes is None and (edited is None or snapshot_bytes is None):
            raise NotFound(f"No {ADAPTED_JSON} in {job_folder}: nothing to re-render.")
        try:
            saved = _parse_saved((current_bytes or b"").decode("utf-8", "replace"), ADAPTED_JSON) \
                if current_bytes is not None else None
        except Invalid:
            if edited is None or snapshot_bytes is None:
                raise
            saved = None
        if saved is None:
            saved = _parse_saved(snapshot_bytes.decode("utf-8", "replace"), RENDERED_JSON)  # type: ignore[union-attr]
    adapted = edited if edited is not None else saved.adapted
    render = saved.render
    stem = render.file_stem

    result = RerenderResult(docx_path=job_folder / f"{stem}.docx")
    try:
        cfg = sources.load_config()
    except sources.SourceError as e:
        raise RenderFailed(str(e)) from e
    paths_cfg = cfg.get("paths") or {}
    template_path = sources.project_root() / paths_cfg.get("template", "data/templates/default.docx")
    if not template_path.is_file():
        raise RenderFailed(f"The CV template isn't at {template_path}; nothing was changed.")
    if render.template_sha256 and sha256_of(template_path) != render.template_sha256:
        result.warnings.append("The template changed since this draft was made; the layout may differ.")
    try:
        policy = ContentPolicy.model_validate(cfg.get("content_policy", {}) or {})
        drift_pct = int((cfg.get("validator") or {}).get("rewrite_drift_length_pct", 25))
        render_config = RenderConfig.from_dict(cfg.get("rendering", {}))
    except (ValidationError, ValueError, TypeError) as e:
        raise RenderFailed(f"config.yaml has an invalid setting: {e}") from e

    report = validate_all(adapted, saved.master, policy=policy, supplemental=saved.supplemental,
                          length_drift_pct=drift_pct)
    result.errors.extend(report.errors)  # The owner's own edits: shown, never a block
    result.warnings.extend(report.warnings)

    workdir = Path(tempfile.mkdtemp(prefix=".rerender-", dir=job_folder))
    try:
        tmp_docx = workdir / f"{stem}.docx"
        try:
            render_docx(
                saved.master, adapted, template_path, tmp_docx, config=render_config,
                role_title=render.role_title, include_music_link=render.include_music_link,
                supplemental=saved.supplemental,
            )
        except Exception as e:
            raise RenderFailed(f"Rendering failed: {e}") from e

        pdf_path = job_folder / f"{stem}.pdf"
        had_pdf = pdf_path.exists()
        want_pdf = had_pdf if pdf is None else pdf
        new_pdf: Optional[Path] = None
        if want_pdf:
            if find_soffice() is None:
                result.warnings.append("LibreOffice not found: no PDF was made, and the page count wasn't checked.")
            else:
                try:
                    made = docx_to_pdf(tmp_docx, workdir / f"{stem}.pdf")
                    result.pages = count_pdf_pages(made)
                    new_pdf = made
                except PdfExportError as e:
                    result.warnings.append(f"PDF export failed: {e}")
                if result.pages is not None and result.pages > MAX_PAGES:
                    result.warnings.append(f"The CV is {result.pages} pages (over {MAX_PAGES}); it wasn't trimmed.")

        new_render = {**render.model_dump(), "docx_sha256": sha256_of(tmp_docx)}
        new_text = _dump(_wrapper(adapted, saved.master, saved.supplemental, new_render))
        _commit(job_folder, stem, result, tmp_docx, new_pdf, had_pdf, new_text,
                current_bytes, snapshot_bytes)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    _append_log(job_folder, stem, result)
    return result


def _commit(
    job_folder: Path, stem: str, result: RerenderResult, tmp_docx: Path, new_pdf: Optional[Path],
    had_pdf: bool, new_text: str, current_bytes: Optional[bytes], snapshot_bytes: Optional[bytes],
) -> None:
    """Version the current state, then swap the new files in; any failure rolls everything back."""
    docx_path = job_folder / f"{stem}.docx"
    pdf_path = job_folder / f"{stem}.pdf"
    versions = job_folder / VERSIONS_DIR
    n = _next_version(versions)

    # The previous content is the last-rendered snapshot: adapted.json may hold unrendered edits.
    old_json: Optional[bytes] = snapshot_bytes
    if old_json is None:
        old_json = current_bytes
        result.warnings.append(
            f"{RENDERED_JSON} is missing: adapted.{n}.json is the saved adapted.json, "
            f"which may not match the previous DOCX."
        )
    if snapshot_bytes is not None and docx_path.exists():
        try:
            was = json.loads(snapshot_bytes.decode("utf-8")).get("render", {}).get("docx_sha256")
        except (ValueError, AttributeError):
            was = None
        if was and was != sha256_of(docx_path):
            result.warnings.append(f"the DOCX had Word edits; they're kept in version {n}.")

    created: list[Path] = []
    done: list[str] = []
    made_dir = not versions.exists()
    try:
        versions.mkdir(exist_ok=True)
        if old_json is not None:
            target = versions / f"adapted.{n}.json"
            target.write_bytes(old_json)
            created.append(target)
        if docx_path.exists():
            target = versions / f"{stem}.{n}.docx"
            shutil.copy2(docx_path, target)
            created.append(target)
        if had_pdf:
            target = versions / f"{stem}.{n}.pdf"
            shutil.copy2(pdf_path, target)
            created.append(target)

        os.replace(tmp_docx, docx_path)  # the step most likely to fail (Word holds the file open)
        done.append("docx")
        if new_pdf is not None:
            os.replace(new_pdf, pdf_path)
            done.append("pdf")
        elif had_pdf:
            pdf_path.unlink()
            done.append("pdf")
            result.pdf_removed = True
            result.warnings.append("PDF removed: stale; make it again.")
        _atomic_write(job_folder / ADAPTED_JSON, new_text)
        done.append("json")
        _atomic_write(job_folder / RENDERED_JSON, new_text)
    except BaseException as e:
        _rollback(job_folder, stem, versions, n, created, made_dir, done, current_bytes, snapshot_bytes, had_pdf)
        if isinstance(e, Exception):
            hint = " (is the DOCX open in Word?)" if isinstance(e, PermissionError) else ""
            raise RenderFailed(f"Couldn't write the re-rendered files{hint}: {e}") from e
        raise

    result.previous_version = n
    result.version_dir = versions
    result.kept = [p.name for p in created]
    result.pdf_path = pdf_path if new_pdf is not None else None


def _rollback(
    job_folder: Path, stem: str, versions: Path, n: int, created: list[Path], made_dir: bool,
    done: list[str], current_bytes: Optional[bytes], snapshot_bytes: Optional[bytes], had_pdf: bool,
) -> None:
    """Best effort: put the old DOCX, PDF, adapted.json and snapshot back, drop the version entry."""
    docx_path, pdf_path = job_folder / f"{stem}.docx", job_folder / f"{stem}.pdf"
    with contextlib.suppress(Exception):
        if "docx" in done:
            old = versions / f"{stem}.{n}.docx"
            if old in created:
                shutil.copy2(old, docx_path)
            else:
                docx_path.unlink(missing_ok=True)
        if "pdf" in done and had_pdf:
            shutil.copy2(versions / f"{stem}.{n}.pdf", pdf_path)
        elif "pdf" in done:
            pdf_path.unlink(missing_ok=True)
        if "json" in done:
            _restore(job_folder / ADAPTED_JSON, current_bytes)
            _restore(job_folder / RENDERED_JSON, snapshot_bytes)
    for p in created:
        with contextlib.suppress(OSError):
            p.unlink()
    if made_dir:
        with contextlib.suppress(OSError):
            versions.rmdir()


def _append_log(job_folder: Path, stem: str, result: RerenderResult) -> None:
    lines = [f"--- re-render (previous state kept as version {result.previous_version}) ---"]
    lines += [f"Policy: {e}" for e in result.errors] + result.warnings
    try:
        with (job_folder / f"{stem}.warnings.log").open("a", encoding="utf-8") as log:
            log.write("\n".join(lines) + "\n")
    except OSError as e:
        result.warnings.append(f"Couldn't update {stem}.warnings.log: {e}")
