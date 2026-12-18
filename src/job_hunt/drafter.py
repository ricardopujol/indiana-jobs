"""CV drafts: resume-adapter's own adapt pipeline, DOCX only, for every match at or above the draft threshold.

Drafts keep the two-page rule: adapt measures the page count with a throwaway
PDF and trims to fit, but only the DOCX is delivered (PDFs come later from
`hunt pdf`, off the DOCX as the owner left it).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import click

from src.job_hunt.sources.tims import NO_DESC_PLACEHOLDER
from src.job_hunt.spend import stop_reason_for
from src.llm_client import LLMError


NAME_MAX = 80  # company and role become part of a folder name; keep the Windows path well under 260


@dataclass(frozen=True)
class DraftPaths:
    """Where adapt reads CV data and writes drafts (the configured vault)."""

    master_cv: Path
    supplemental: Path
    outputs_dir: Path


@dataclass(frozen=True)
class DraftOutcome:
    state: str  # done | failed | skipped
    docx_path: Optional[str] = None
    warnings_path: Optional[str] = None
    error: Optional[str] = None
    note: Optional[str] = None  # a done draft the owner should look at (page fit unchecked or still too long)
    gaps: tuple[str, ...] = ()  # what the CV can't show for this posting: the cover letter's job


def stored_folder(row) -> str:
    """The job folder already picked for this posting (by its Upwork proposal), or ""."""
    try:
        return str(row["draft_folder"] or "")
    except (KeyError, IndexError):
        return ""


def jd_text_for(row) -> str:
    head = [row["title"], row["company"], f"Location: {row['location']} ({row['work_type']})", f"Posting: {row['url']}"]
    return "\n".join(head) + "\n\n" + (row["description"] or "").strip() + "\n"


def _note_from(fit_notes: list[str]) -> Optional[str]:
    """Trim logs ("Dropped bullet ... to fit 2 pages") are routine; anything else needs a look."""
    needs_a_look = [n for n in fit_notes if not n.startswith("Dropped ")]
    return " ".join(needs_a_look) or None


def draft_posting(
    row,
    *,
    adapt_fn: Callable[..., Any],
    client: Any,
    paths: DraftPaths,
    track_options: Mapping[str, Mapping[str, str]] = {},
) -> DraftOutcome:
    """Draft one CV. Provider refusals propagate (the run must stop LLM work);
    every other failure is recorded and the run moves on."""
    description = (row["description"] or "").strip()
    if not description or description == NO_DESC_PLACEHOLDER:
        return DraftOutcome("skipped", error="the posting has no description to adapt the CV to")
    folder = stored_folder(row)
    shared = {"job_folder": Path(folder)} if folder else {}   # the proposal's folder: one folder per job
    try:
        out = adapt_fn(
            jd_text_for(row),
            company=(row["company"] or "Unknown company")[:NAME_MAX],
            role=(row["title"] or "Role")[:NAME_MAX],
            client=client,
            master_cv_path=paths.master_cv,
            supplemental_experience_path=paths.supplemental,
            outputs_dir=paths.outputs_dir,
            fit_pages=True,
            **shared,
            **dict(track_options.get(row["track"], {})),
        )
    except click.exceptions.Exit as e:
        return DraftOutcome("failed", error=f"adapt stopped with exit code {e.exit_code}")
    except click.ClickException as e:
        return DraftOutcome("failed", error=e.format_message()[:300])
    except (LLMError, ValueError, OSError) as e:
        return DraftOutcome("failed", error=str(e)[:300])
    except Exception as e:
        if stop_reason_for(e) is not None:
            raise  # a provider refusal: the run must stop LLM work
        # Anything else (a missing template, a bad zip, a KeyError on an odd reply) costs this draft, not the run.
        return DraftOutcome("failed", error=f"{type(e).__name__}: {str(e)[:200]}")
    return DraftOutcome("done", docx_path=str(out.docx_path) if out.docx_path else None,
                        warnings_path=str(out.warnings_path) if out.warnings_path else None,
                        note=_note_from(list(getattr(out, "fit_notes", []))),
                        gaps=tuple(str(g) for g in getattr(out, "gaps", []) or []))
