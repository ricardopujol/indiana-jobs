"""Config and source-file loaders shared by the CLI and the re-render (no typer, no consoles).

Failures raise ``SourceError`` with the real reason in the message, so a caller
that isn't a terminal (the dashboard) can show it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import yaml
from pydantic import ValidationError

from src.schema import MasterCV, SupplementalExperience


class SourceError(Exception):
    """A config or source file couldn't be read."""


class MissingPrivateFile(SourceError, FileNotFoundError):
    """A gitignored private config file isn't there. The message names the tracked example to copy."""


LOCAL_CONFIG = "config.local.yaml"   # gitignored; laid over config.yaml (the owner's paths and links)


def project_root() -> Path:
    # sources.py lives at <root>/src/sources.py
    return Path(__file__).resolve().parents[1]


def example_for(path: Path) -> Path:
    """The tracked made-up example next to a private file: hunt.yaml -> hunt.example.yaml."""
    path = Path(path)
    return path.with_name(f"{path.stem}.example{path.suffix}")


def require_private(path: Path) -> Path:
    """`path` when it exists, else MissingPrivateFile naming the example to copy to it."""
    path = Path(path)
    if path.exists():
        return path
    raise MissingPrivateFile(f"{path} is missing. It is private and gitignored: copy {example_for(path)} to it "
                             f"and fill in your own values.")


def merge_config(base: dict, over: dict, _at: str = "") -> dict:
    """`over` laid on `base`: nested mappings merge key by key, anything else is replaced.

    A null in `over` (a `content_policy:` with only comments under it, a blanked `ai_portfolio_url:`) is "no
    override": the tracked value stays. Without that, one empty block would switch off every guard under it. An
    empty mapping ({}) adds nothing, so it keeps the tracked keys too. A text value can be cleared with "".
    A value that isn't a mapping over a tracked mapping ("", [], false, a word) is a SourceError that names the key:
    it would replace the whole block."""
    out = dict(base)
    for key, value in over.items():
        if value is None:
            continue
        name = f"{_at}{key}"
        if isinstance(out.get(key), dict):
            if not isinstance(value, dict):
                raise SourceError(f"{LOCAL_CONFIG}: '{name}' must be a mapping (key: value lines) like in config.yaml, "
                                  f"not {value!r}. Leave it out to keep the tracked one.")
            out[key] = merge_config(out[key], value, f"{name}.")
        else:
            out[key] = value
    return out


def _read_yaml(path: Path) -> dict:
    """The mapping in a YAML file; a missing or empty file is {}. Anything else is a SourceError that names it."""
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as e:
        raise SourceError(f"{path.name} couldn't be read: {e}") from e
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise SourceError(f"{path.name} must be a mapping (key: value lines), not a {type(data).__name__}")
    return data


def load_config(root: Optional[Path] = None) -> dict:
    """config.yaml under `root` (default: the project root), with config.local.yaml (optional) laid over it. Either
    may be missing. A file that can't be read, or isn't a mapping, is a SourceError that names it."""
    root = Path(root) if root is not None else project_root()
    return merge_config(_read_yaml(root / "config.yaml"), _read_yaml(root / LOCAL_CONFIG))


def load_master_cv(path: Path) -> MasterCV:
    if not path.exists():
        raise SourceError(f"master_cv not found at {path} (set paths.master_cv in {LOCAL_CONFIG}; "
                          f"see config.local.example.yaml)")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise SourceError(f"master_cv.json is not valid JSON: {e}") from e
    if not isinstance(raw, dict):
        raise SourceError(f"master_cv.json at {path} isn't a JSON object")
    raw.pop("_comment", None)  # drop top-level _comment if present
    try:
        return MasterCV.model_validate(raw)
    except ValidationError as e:
        raise SourceError(f"master_cv.json failed schema validation:\n{e}") from e


def load_supplemental_experience(path: Path) -> tuple[SupplementalExperience, Optional[str]]:
    """Load the optional supplemental experience file.

    Returns the parsed file, or an empty one plus a notice when it's missing
    or invalid. The file lives outside the repo (Obsidian vault), so a rename,
    sync lag or bad edit must never silently strip every credit and AI
    project: the caller prints the notice and writes it to the warnings log.
    """

    empty = SupplementalExperience()
    suffix = "; rendered without credits or AI projects."
    if not path.is_file():
        return empty, f"Supplemental experience not found at {path}{suffix}"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return empty, f"Supplemental experience at {path} is not valid UTF-8 JSON ({e}){suffix}"
    if not isinstance(raw, dict):
        return empty, f"Supplemental experience at {path} isn't a JSON object{suffix}"
    raw.pop("_comment", None)
    raw.pop("_schema", None)
    try:
        return SupplementalExperience.model_validate(raw), None
    except ValidationError as e:
        errors = "; ".join(err["msg"] for err in e.errors()[:3])
        return empty, f"Supplemental experience at {path} failed validation ({errors}){suffix}"
