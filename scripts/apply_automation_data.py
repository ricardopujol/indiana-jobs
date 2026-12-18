"""Apply the approved ai_automation wording to a master_cv.json, into a NEW file.

    python scripts/apply_automation_data.py <master_cv.json> --out <new.json>
        [--wording config/automation_wording.json]

Reads the master, adds what config/automation_wording.json (private, gitignored;
copy config/automation_wording.example.json to start it) holds (the mode's
locked sentence in en + es, the ``ai_automation`` summary variant, the
transferable bullets of each named company, the new skills) and writes the
result to ``--out``. It never writes in place, never touches the vault, and
refuses to overwrite ``--out`` unless ``--force`` is given.

It fails loudly (exit 1, nothing written) when a target company or skill
category is missing, when an entry already holds different text, or when the
result isn't a valid MasterCV. Running it again on its own output is a no-op.

After the real master has Webhooks, empty ``pending_skills`` under
``content_policy.ai_automation_jobs`` in config.yaml (one line).
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pydantic import ValidationError  # noqa: E402

from src.schema import MasterCV  # noqa: E402
from src.sources import require_private  # noqa: E402

DEFAULT_WORDING = ROOT / "config" / "automation_wording.json"   # private; made-up example: automation_wording.example.json


class ApplyError(Exception):
    """The master can't take the wording; the message says why."""


def _set(container: dict, key: str, value, what: str) -> None:
    """Set ``container[key]``; an existing different value is an error."""
    if key in container and container[key] != value:
        raise ApplyError(f"{what} already exists with different text; refusing to overwrite it.")
    container[key] = value


def apply_wording(master: dict, wording: dict) -> dict:
    """A copy of ``master`` (a raw dict) with ``wording`` applied."""

    out = copy.deepcopy(master)
    mode = wording["mode"]

    ps = out.get("professional_summary")
    if not isinstance(ps, dict):
        raise ApplyError("master has no professional_summary object.")
    locks = ps.setdefault("mode_locked_sentences", {}).setdefault(mode, {})
    for lang, sentence in wording["locked_sentence"].items():
        _set(locks, lang, sentence, f"mode_locked_sentences['{mode}']['{lang}']")
    _set(ps.setdefault("variants", {}), mode, wording["summary_variant"], f"variants['{mode}']")

    by_company = {e.get("company"): e for e in out.get("work_experience", [])}
    for company, bullets in wording["transferable_bullets"].items():
        if company not in by_company:
            raise ApplyError(
                f"work_experience has no entry for company {company!r} (found: {sorted(map(str, by_company))})."
            )
        _set(by_company[company], "transferable_bullets", list(bullets), f"{company}.transferable_bullets")

    skills = out.get("technical_skills")
    if not isinstance(skills, dict):
        raise ApplyError("master has no technical_skills object.")
    for skill in wording.get("skills", []):
        category = skill["category"]
        if category not in skills:
            raise ApplyError(f"technical_skills has no category {category!r} for skill {skill['name']!r}.")
        if any(skill["name"] in items for items in skills.values()):
            continue  # already in the data (this or another category): leave it where it is
        items = skills[category]
        after = skill.get("after")
        position = items.index(after) + 1 if after in items else len(items)
        items.insert(position, skill["name"])
    return out


def validate(master: dict) -> None:
    try:
        MasterCV.model_validate(master)
    except ValidationError as e:
        raise ApplyError(f"the result isn't a valid master CV:\n{e}") from e


def run(master_path: Path, out_path: Path, wording_path: Path, *, force: bool = False) -> None:
    if out_path.resolve() == master_path.resolve():
        raise ApplyError("--out is the input file; this tool never writes in place.")
    if out_path.exists() and not force:
        raise ApplyError(f"{out_path} exists; pass --force to overwrite it.")
    master = json.loads(master_path.read_text(encoding="utf-8"))
    # The wording is private (gitignored); a missing file names its example.
    wording = json.loads(require_private(wording_path).read_text(encoding="utf-8"))
    result = apply_wording(master, wording)
    validate(result)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("master", type=Path, help="master_cv.json to read (never modified)")
    ap.add_argument("--out", type=Path, required=True, help="new file to write")
    ap.add_argument("--wording", type=Path, default=DEFAULT_WORDING)
    ap.add_argument("--force", action="store_true", help="overwrite --out if it exists")
    args = ap.parse_args(argv)
    try:
        run(args.master, args.out, args.wording, force=args.force)
    except (ApplyError, OSError, json.JSONDecodeError, KeyError) as e:
        print(f"apply_automation_data: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
