"""cv-pipeline command line entry point."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Sequence
from typing import Optional

# Force UTF-8 output on Windows so Rich can print characters like →, —, ✦
# without hitting cp1252 encoding errors on legacy consoles.
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import typer
from dotenv import load_dotenv
from pydantic import ValidationError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src import automation_mode, sources
from src.folder_names import fs_safe, next_output_number
from src.cv_adapter import adapt_cv, missing_bullet_notes
from src.jd_parser import parse_jd
from src.job_rules import DEFAULT_AUTOMATION_TITLE, resolve_role_title, unknown_skill_rules
from src.llm_client import LLMClient, LLMError
from src.page_fit import count_pdf_pages, fit_to_pages
from src.pdf_export import PdfExportError, docx_to_pdf, find_soffice
from src.rerender import Busy, Invalid, NotFound, RerenderError, rerender, save_adapted_json
from src.renderer import RenderConfig, ensure_default_template, render_docx, render_markdown
from src.schema import (
    AdaptedCV,
    ContentPolicy,
    Language,
    MasterCV,
    ParsedJD,
    RoleArchetype,
    SupplementalExperience,
)
from src.validator import ValidationReport, find_banned_phrase, validate_all


app = typer.Typer(
    add_completion=False,
    help="Adapt your master CV to a specific job description using Claude.",
    no_args_is_help=True,
)
console = Console()
err_console = Console(stderr=True)


# ---------------------------------------------------------------------------
# Project root + config helpers
# ---------------------------------------------------------------------------


def _project_root() -> Path:
    return sources.project_root()


def _load_config() -> dict:
    # Kept on cli's own _project_root (tests and callers redirect it); the re-render uses sources.load_config.
    # config.local.yaml (gitignored: the owner's paths and links) is laid over config.yaml.
    return sources.load_config(_project_root())


def _master_cv_path(paths_cfg: dict) -> Path:
    """The master CV to read: ``RESUME_ADAPTER_MASTER_CV`` when set (a preview
    copy, without editing config.yaml), else ``paths.master_cv``."""
    override = (os.environ.get("RESUME_ADAPTER_MASTER_CV") or "").strip()
    if override:
        # Relative paths resolve against the project root, like paths.master_cv.
        return _project_root() / override
    return _project_root() / paths_cfg.get("master_cv", "data/master_cv.json")


def _master_override_notice() -> Optional[str]:
    """A notice when RESUME_ADAPTER_MASTER_CV redirects this run, else None."""
    if not (os.environ.get("RESUME_ADAPTER_MASTER_CV") or "").strip():
        return None
    return f"Warning: using master CV from {_master_cv_path({})} (RESUME_ADAPTER_MASTER_CV), not config.yaml."


_fs_safe = fs_safe  # the helpers live in src/folder_names.py, shared with the job hunt
_next_output_number = next_output_number


def _load_master_cv(path: Path) -> MasterCV:
    try:
        return sources.load_master_cv(path)
    except sources.SourceError as e:
        if not path.exists():
            raise typer.BadParameter(str(e))
        err_console.print(f"[red]{e}[/red]")
        raise typer.Exit(code=2)


_load_supplemental_experience = sources.load_supplemental_experience  # shared with the re-render


def _read_jd(jd: Optional[str]) -> str:
    if jd is None or jd == "-":
        if sys.stdin.isatty():
            raise typer.BadParameter("--jd not provided and stdin is empty")
        return sys.stdin.read()
    p = Path(jd)
    if p.exists():
        return p.read_text(encoding="utf-8")
    # Treat the value as inline text
    return jd


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@app.command()
def init() -> None:
    """Initialize the project: copy .env.example, ensure data files exist."""

    root = _project_root()
    env_example = root / ".env.example"
    env_path = root / ".env"
    if not env_path.exists() and env_example.exists():
        shutil.copy(env_example, env_path)
        console.print(f"[green]Created[/green] {env_path}")
    elif env_path.exists():
        console.print(f"[dim]{env_path} already exists — leaving alone.[/dim]")

    # Master CV skeleton (only if missing)
    master_path = root / _load_config().get("paths", {}).get(
        "master_cv", "data/master_cv.json"
    )
    if not master_path.exists():
        console.print(
            f"[yellow]No master_cv.json found at {master_path}. "
            f"Run the project's emit_schema script or copy the skeleton.[/yellow]"
        )
    else:
        console.print(f"[dim]{master_path} present.[/dim]")

    # Schema file
    schema_path = root / "data" / "master_cv.schema.json"
    if not schema_path.exists():
        schema_path.write_text(
            json.dumps(MasterCV.model_json_schema(), indent=2), encoding="utf-8"
        )
        console.print(f"[green]Wrote[/green] {schema_path}")

    # Default DOCX template
    template_path = root / "data" / "templates" / "default.docx"
    ensure_default_template(template_path)
    console.print(f"[green]Template ready[/green] at {template_path}")

    console.print(
        Panel.fit(
            "[bold]Next steps[/bold]\n"
            "1. Put your Anthropic API key in [cyan].env[/cyan]\n"
            "2. Fill in the master CV at [cyan]paths.master_cv[/cyan] in config.yaml\n"
            "3. Run: [cyan]cv-pipeline validate-cv[/cyan]\n"
            "4. Run: [cyan]cv-pipeline adapt --jd <path> --company X --role Y[/cyan]",
            title="cv-pipeline init complete",
        )
    )


@app.command("validate-cv")
def validate_cv() -> None:
    """Validate the master CV (paths.master_cv in config.yaml) against the schema."""

    cfg = _load_config()
    paths = cfg.get("paths", {})
    master_path = _master_cv_path(paths)
    master = _load_master_cv(master_path)
    if _master_override_notice():
        err_console.print(f"[yellow]{_master_override_notice()}[/yellow]")

    issues: list[str] = []
    placeholder_re = re.compile(r"FILL_ME", re.IGNORECASE)
    serialized = json.dumps(master.model_dump(mode="json"), ensure_ascii=False)
    if placeholder_re.search(serialized):
        issues.append("FILL_ME placeholders are still present.")

    # Responsibility id uniqueness (auto-generated, but check anyway in case
    # the user authored explicit ids).
    counts: dict[str, int] = {}
    for exp in master.work_experience:
        for r in exp.responsibilities:
            counts[r.id] = counts.get(r.id, 0) + 1
        for proj in exp.projects:
            for r in proj.responsibilities:
                counts[r.id] = counts.get(r.id, 0) + 1
    dupes = [rid for rid, c in counts.items() if c > 1]
    if dupes:
        issues.append(f"Duplicate responsibility ids: {', '.join(dupes)}")

    policy = ContentPolicy.model_validate(cfg.get("content_policy", {}) or {})
    unknown = unknown_skill_rules(policy, master)
    if unknown:
        issues.append("config.yaml skill rules name nothing in the master CV: " + "; ".join(unknown))

    total_responsibilities = sum(counts.values())
    total_projects = sum(len(e.projects) for e in master.work_experience)

    table = Table(title="master_cv summary", show_header=False)
    table.add_row("Name", master.personal_info.name)
    if master.personal_info.title:
        table.add_row("Title", master.personal_info.title)
    table.add_row("Location", master.personal_info.location.display())
    table.add_row(
        "Summary",
        f"canonical + {len(master.professional_summary.variants)} variant(s)",
    )
    table.add_row("Work entries", str(len(master.work_experience)))
    table.add_row("Projects (total)", str(total_projects))
    table.add_row("Responsibilities (total)", str(total_responsibilities))
    table.add_row(
        "Technical skill categories",
        ", ".join(master.technical_skills.keys()) or "(none)",
    )
    table.add_row("Soft skills", str(len(master.soft_skills)))
    table.add_row("Certifications", str(len(master.certifications)))
    table.add_row(
        "Languages",
        ", ".join(lang.language for lang in master.languages) or "(none)",
    )
    console.print(table)

    if issues:
        console.print("[yellow]Warnings:[/yellow]")
        for i in issues:
            console.print(f"  • {i}")
        raise typer.Exit(code=1)
    console.print("[green]master_cv.json is valid.[/green]")


@app.command("list-variants")
def list_variants() -> None:
    """List summary sources: the canonical summary_text + any variants."""

    cfg = _load_config()
    master_path = _master_cv_path(cfg.get("paths", {}))
    master = _load_master_cv(master_path)
    if _master_override_notice():
        err_console.print(f"[yellow]{_master_override_notice()}[/yellow]")

    table = Table(title="Summary sources")
    table.add_column("source", style="cyan")
    table.add_column("preview", overflow="fold")

    canonical = master.professional_summary.summary_text
    table.add_row(
        "summary_text",
        canonical if len(canonical) <= 200 else canonical[:197] + "...",
    )
    for k, v in master.professional_summary.variants.items():
        preview = v if len(v) <= 200 else v[:197] + "..."
        table.add_row(k, preview)
    console.print(table)


@dataclass
class AdaptOutcome:
    """Where one adapt run wrote its files. docx_path is None on a dry run."""

    job_folder: Path
    docx_path: Optional[Path]
    pdf_path: Optional[Path]
    warnings_path: Path
    # Page-fit notes (what was trimmed, or a ⚠ when the page count couldn't be checked).
    fit_notes: list[str] = field(default_factory=list)
    # What the CV can't show for this posting (flag for a cover letter). Added for the Telegram buttons.
    gaps: list[str] = field(default_factory=list)
    # The editable content saved for `rerender` (None on a dry run).
    adapted_path: Optional[Path] = None


def run_adapt(
    jd_text: str,
    *,
    company: str,
    role: str,
    language: Optional[str] = None,
    dry_run: bool = False,
    pdf: bool = False,
    fit_pages: bool = False,
    title: Optional[str] = None,
    client: Optional[LLMClient] = None,
    master_cv_path: Optional[Path] = None,
    supplemental_experience_path: Optional[Path] = None,
    outputs_dir: Optional[Path] = None,
    job_folder: Optional[Path] = None,
) -> AdaptOutcome:
    """The adapt pipeline without the CLI: parse JD, adapt master CV, render.

    ``client`` lets a caller (the job-hunt drafter) pass its own metered
    LLMClient; without one, a client is built from config.yaml as before.
    The three path arguments override config.yaml's paths. ``fit_pages`` keeps
    the two-page rule for a DOCX-only run: a throwaway PDF (deleted afterwards)
    measures the page count and the CV is trimmed to fit, but only the DOCX is
    delivered; without LibreOffice the DOCX stays untrimmed and a ⚠ note says
    so. Failures still raise ``typer.Exit`` with the CLI's exit codes (2 setup,
    3 validation, 4 LLM stage). Each call writes a new numbered folder (or the
    given ``job_folder``); nothing is overwritten.
    """

    load_dotenv(_project_root() / ".env")
    cfg = _load_config()
    paths_cfg = cfg.get("paths", {})
    llm_cfg = cfg.get("llm", {})
    rendering_cfg = cfg.get("rendering", {})
    validator_cfg = cfg.get("validator", {})
    policy = ContentPolicy.model_validate(cfg.get("content_policy", {}) or {})

    # An explicit argument (the job-hunt drafter) wins over RESUME_ADAPTER_MASTER_CV,
    # which wins over config.yaml.
    master_path = master_cv_path or _master_cv_path(paths_cfg)
    template_path = _project_root() / paths_cfg.get(
        "template", "data/templates/default.docx"
    )
    outputs_dir = outputs_dir or _project_root() / paths_cfg.get("outputs_dir", "outputs")

    master = _load_master_cv(master_path)
    supplemental_path = supplemental_experience_path or _project_root() / paths_cfg.get(
        "supplemental_experience", "data/supplemental_experience.json"
    )
    supplemental, supplemental_notice = _load_supplemental_experience(supplemental_path)
    # Silent-failure notices: printed as they happen, and also written to the
    # warnings log next to the DOCX, which is what gets reviewed afterwards.
    notices: list[str] = []
    override_notice = None if master_cv_path else _master_override_notice()
    if override_notice:
        notices.append(override_notice)
        err_console.print(f"[yellow]{override_notice}[/yellow]")
    if supplemental_notice:
        notices.append(supplemental_notice)
        err_console.print(f"[yellow]{supplemental_notice}[/yellow]")

    # Output folder: sequential number + company + role, unless the caller already picked this job's folder
    # (the job hunt shares one folder between a posting's proposal and its CV draft).
    if job_folder is None:
        n = _next_output_number(outputs_dir)
        jd_label = _fs_safe(f"{n:03d} - {company} - {role}")
        job_folder = outputs_dir / jd_label

    temperature = float(llm_cfg.get("temperature", 0.2))

    # ----- LLM client (single instance reused across stages)
    if client is None:
        try:
            client = LLMClient(model=llm_cfg.get("model"))
        except LLMError as e:
            err_console.print(f"[red]LLM client setup failed:[/red] {e}")
            raise typer.Exit(code=2)

    # ----- Stage 1: parse JD
    try:
        with console.status("[bold cyan]Parsing JD..."):
            parsed = parse_jd(
                jd_text,
                client=client,
                max_tokens=int(llm_cfg.get("max_tokens_jd_parser", 2048)),
                temperature=temperature,
            )
    except (LLMError, ValueError) as e:
        err_console.print(f"[red]JD parsing failed:[/red] {e}")
        raise typer.Exit(code=4)

    # Optional language override
    if language:
        if language not in ("en", "es"):
            raise typer.BadParameter("--language must be 'en' or 'es'")
        parsed = parsed.model_copy(update={"language": Language(language)})

    console.print(
        f"[green]JD parsed[/green] — archetype={parsed.role_archetype.value}, "
        f"seniority={parsed.seniority.value}, language={parsed.language.value}, "
        f"must_have={len(parsed.must_have_skills)}, keywords={len(parsed.keywords_verbatim)}"
    )

    # An automation job whose master lacks the mode's data gets an ai_ml CV
    # (adapt_cv falls back the same way), so its title must match.
    title_parsed, fallback_warning = automation_mode.effective_parsed(master, parsed)
    if fallback_warning:
        notices.append(fallback_warning)
        err_console.print(f"[yellow]{fallback_warning}[/yellow]")
    role_title = resolve_role_title(
        title_parsed,
        override=title,
        ai_title=str(cfg.get("ai_role_title") or "Audio Engineer"),
        banned=policy.banned_phrases,
        automation_title=str(cfg.get("ai_automation_role_title") or DEFAULT_AUTOMATION_TITLE),
    )
    banned_hit = (
        find_banned_phrase(parsed.job_title, policy.banned_phrases)
        if role_title is None
        else None
    )
    if banned_hit:
        notices.append(
            f"Posting title '{parsed.job_title.strip()}' hits the content policy "
            f"('{banned_hit}'); used the master title instead."
        )
        err_console.print(f"[yellow]{notices[-1]}[/yellow]")
    candidate_name = master.personal_info.name
    # File stem follows the title actually rendered under the name.
    title_for_file = role_title or master.personal_info.title or role
    file_stem = _fs_safe(f"{candidate_name} CV - {title_for_file}")
    docx_path = job_folder / f"{file_stem}.docx"

    # Music portfolio link is surfaced in the contact bar for composition-archetype JDs.
    is_music_role = parsed.role_archetype == RoleArchetype.composition

    # ----- Stage 2: adapt CV
    try:
        with console.status("[bold cyan]Adapting CV..."):
            adapted = adapt_cv(
                master,
                parsed,
                policy=policy,
                supplemental=supplemental,
                client=client,
                max_tokens=int(llm_cfg.get("max_tokens_cv_adapter", 8192)),
                temperature=temperature,
                jd_text=jd_text,
            )
    except (LLMError, ValueError) as e:
        err_console.print(f"[red]CV adaptation failed:[/red] {e}")
        raise typer.Exit(code=4)

    # ----- Stage 3: validate
    length_drift_pct = int(validator_cfg.get("rewrite_drift_length_pct", 25))
    report = validate_all(
        adapted,
        master,
        policy=policy,
        supplemental=supplemental,
        length_drift_pct=length_drift_pct,
    )
    if (
        parsed.role_archetype in (RoleArchetype.ai_ml, RoleArchetype.ai_automation)
        and supplemental.ai_projects
        and not adapted.selected_ai_projects_in_order
    ):
        notices.append("AI job, but the adapter selected no AI projects. Review before sending, or rerun.")
        err_console.print(f"[yellow]{notices[-1]}[/yellow]")
    for note in adapted.diff_log:
        # Warnings the adapter raised (short project pick, ai_ml fallback) go to the log too.
        if note.startswith("Warning:") and note not in notices:
            notices.append(note)
            err_console.print(f"[yellow]{note}[/yellow]")
    for note in missing_bullet_notes(adapted, supplemental):
        notices.append(note)
        err_console.print(f"[yellow]{note}[/yellow]")
    # A typo'd skill rule fails open (shows a skill meant to be hidden).
    unknown = unknown_skill_rules(policy, master)
    if unknown:
        notices.append("config.yaml skill rules name nothing in the master CV: " + "; ".join(unknown))
        err_console.print(f"[yellow]{notices[-1]}[/yellow]")
    report.warnings.extend(notices)
    warnings_path = job_folder / f"{file_stem}.warnings.log"
    _render_validation_report(report, warnings_path=warnings_path)

    if report.errors:
        err_console.print(
            "[red]Validation errors block rendering. Fix master CV or rerun.[/red]"
        )
        raise typer.Exit(code=3)
    if validator_cfg.get("rewrite_drift_block", False) and report.rewrite_drift:
        err_console.print("[red]rewrite_drift_block=true and rewrite drift present.[/red]")
        raise typer.Exit(code=3)

    # ----- Stage 4: render

    render_config = RenderConfig.from_dict(rendering_cfg)
    if dry_run:
        md_text = render_markdown(
            master,
            adapted,
            role_title=role_title,
            include_music_link=is_music_role,
            supplemental=supplemental,
            config=render_config,
        )
        console.print(Panel.fit("DRY RUN — DOCX skipped"))
        console.print(md_text)
        _render_diff_log(adapted)
        return AdaptOutcome(job_folder=job_folder, docx_path=None, pdf_path=None, warnings_path=warnings_path,
                            gaps=list(adapted.gaps))

    render_docx(
        master,
        adapted,
        template_path,
        docx_path,
        config=render_config,
        role_title=role_title,
        include_music_link=is_music_role,
        supplemental=supplemental,
    )

    pdf_path: Optional[Path] = None
    fit_notes: list[str] = []
    if pdf or fit_pages:
        if find_soffice() is None:
            if pdf:
                err_console.print(
                    "[yellow]--pdf requested but LibreOffice not found. "
                    "Install from https://www.libreoffice.org/ or set "
                    "CV_PIPELINE_SOFFICE. Skipping PDF.[/yellow]"
                )
            else:
                fit_notes = [
                    "⚠ LibreOffice not found: the DOCX wasn't checked against the 2-page limit. "
                    "Open it and confirm it fits before sending."
                ]
        else:
            # A DOCX-only run still measures the page count, with a PDF that is thrown away.
            with tempfile.TemporaryDirectory() as scratch:
                target = (job_folder if pdf else Path(scratch)) / f"{file_stem}.pdf"

                def _render_pages(a: AdaptedCV) -> int:
                    render_docx(
                        master, a, template_path, docx_path, config=render_config,
                        role_title=role_title, include_music_link=is_music_role,
                        supplemental=supplemental,
                    )
                    return count_pdf_pages(docx_to_pdf(docx_path, target))

                logged = len(adapted.diff_log)
                with console.status("[bold cyan]Exporting PDF via LibreOffice..."):
                    try:
                        fit_notes = fit_to_pages(adapted, master, _render_pages).notes
                        if pdf:
                            pdf_path = target
                    except PdfExportError as e:
                        err_console.print(f"[red]PDF export failed:[/red] {e}")
                        # The DOCX may already be trimmed: say what was cut.
                        fit_notes = adapted.diff_log[logged:]
                        if not pdf:
                            fit_notes.append(
                                "⚠ The page check failed: confirm the DOCX fits 2 pages before sending."
                            )
        if fit_notes:
            for note in fit_notes:
                err_console.print(f"[yellow]{note}[/yellow]")
            with warnings_path.open("a", encoding="utf-8") as log:
                log.write("\n".join(fit_notes) + "\n")

    # After fit_to_pages, which trims `adapted` in place: the saved content is what was rendered.
    # A sidecar failure (disk full, read-only folder) must never fail a delivered draft.
    adapted_path: Optional[Path] = None
    try:
        adapted_path = save_adapted_json(
            job_folder, adapted, master=master,
            supplemental=None if supplemental_notice else supplemental,
            role_title=role_title, include_music_link=is_music_role,
            template_path=template_path, file_stem=file_stem, language=parsed.language.value,
            archetype=parsed.role_archetype.value, master_source=master_path,
            supplemental_source=supplemental_path, root=_project_root(),
        )
    except Exception as e:  # noqa: BLE001 - the draft is done; say so and carry on
        note = f"adapted.json wasn't saved ({e}); the CV can't be re-rendered from its content."
        err_console.print(f"[yellow]{note}[/yellow]")
        with contextlib.suppress(OSError), warnings_path.open("a", encoding="utf-8") as log:
            log.write(note + "\n")

    _render_diff_log(adapted)
    panel_lines = [f"[green]DOCX:[/green]  {docx_path}"]
    if pdf_path:
        panel_lines.append(f"[green]PDF:[/green]   {pdf_path}")
    console.print(Panel.fit("\n".join(panel_lines), title="Rendered"))
    return AdaptOutcome(
        job_folder=job_folder, docx_path=docx_path, pdf_path=pdf_path,
        warnings_path=warnings_path, fit_notes=list(fit_notes), gaps=list(adapted.gaps),
        adapted_path=adapted_path,
    )


@app.command()
def adapt(
    jd: str = typer.Option(..., "--jd", help="Path to JD file or '-' for stdin"),
    company: str = typer.Option(..., "--company", help="Company name (used in filename)"),
    role: str = typer.Option(..., "--role", help="Role name (used in filename)"),
    language: Optional[str] = typer.Option(
        None, "--language", help="Override JD language detection: 'en' or 'es'"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Skip DOCX rendering; print Markdown + diff log"
    ),
    pdf: bool = typer.Option(
        False, "--pdf", help="Also export a PDF (requires LibreOffice installed)"
    ),
    title: Optional[str] = typer.Option(
        None,
        "--title",
        help="Title under your name. Overrides the posting's title and the AI-job default.",
    ),
) -> None:
    """Run the full pipeline: parse JD, adapt master CV, render outputs."""

    run_adapt(
        _read_jd(jd), company=company, role=role, language=language,
        dry_run=dry_run, pdf=pdf, title=title,
    )


@app.command("rerender")
def rerender_command(
    job_folder: Path = typer.Argument(..., help="A job folder holding adapted.json"),
    pdf: Optional[bool] = typer.Option(
        None, "--pdf/--no-pdf",
        help="Rebuild the PDF (needs LibreOffice). Default: only if the folder already has one.",
    ),
) -> None:
    """Rebuild a draft's DOCX (and PDF) from its edited adapted.json.

    Exit codes: 2 nothing to re-render, 3 invalid content, 5 another re-render is running,
    6 rendering or file write failed (the old files are untouched).
    """

    try:
        result = rerender(job_folder, pdf=pdf)
    except NotFound as e:
        err_console.print(f"[red]{e}[/red]")
        raise typer.Exit(code=2)
    except Invalid as e:
        err_console.print(f"[red]{e}[/red]")
        raise typer.Exit(code=3)
    except Busy as e:
        err_console.print(f"[red]{e}[/red]")
        raise typer.Exit(code=5)
    except RerenderError as e:
        cause = f" ({e.__cause__})" if e.__cause__ else ""
        err_console.print(f"[red]{e}{cause}[/red]")
        raise typer.Exit(code=6)
    lines = [f"[green]DOCX:[/green]  {result.docx_path}"]
    if result.pdf_path:
        lines.append(f"[green]PDF:[/green]   {result.pdf_path} ({result.pages} pages)")
    lines.append(f"Previous state kept in {result.version_dir}: " + ", ".join(result.kept))
    lines += [f"[red]Policy:[/red] {e}" for e in result.errors]
    lines += [f"[yellow]{w}[/yellow]" for w in result.warnings]
    console.print(Panel.fit("\n".join(lines), title="Re-rendered"))


# ---------------------------------------------------------------------------
# Pretty-print helpers
# ---------------------------------------------------------------------------


def _render_validation_report(
    report: ValidationReport, *, warnings_path: Optional[Path] = None
) -> None:
    """Print errors to terminal; route warnings to a log file with a summary.

    Drift/heuristic warnings are noisy by nature; piping them to a file keeps
    the terminal readable while leaving the full list available for tuning.
    """

    if report.ok and not report.warnings:
        console.print("[green]Validator: clean (0 errors, 0 warnings).[/green]")
        return

    if report.errors:
        table = Table(title="Validation errors")
        table.add_column("message", overflow="fold")
        for e in report.errors:
            table.add_row(f"[red]{e}[/red]")
        console.print(table)

    if report.warnings:
        if warnings_path is not None:
            warnings_path.parent.mkdir(parents=True, exist_ok=True)
            warnings_path.write_text(
                "\n".join(report.warnings) + "\n", encoding="utf-8"
            )
            console.print(
                f"[yellow]{len(report.warnings)} warning(s)[/yellow] → "
                f"{warnings_path}"
            )
        else:
            console.print(f"[yellow]{len(report.warnings)} warning(s):[/yellow]")
            for w in report.warnings:
                console.print(f"  • {w}")


def _render_diff_log(adapted: AdaptedCV) -> None:
    if adapted.diff_log:
        console.print("[bold]Diff log[/bold]")
        for entry in adapted.diff_log:
            console.print(f"  • {entry}")
    if adapted.gaps:
        console.print("[bold yellow]Gaps[/bold yellow] (flag for cover letter):")
        for g in adapted.gaps:
            console.print(f"  • {g}")


# Job hunt engine: `cv-pipeline hunt run|status|calibrate|pdf` (src/job_hunt/cli.py).
# Imported here, after `app` exists; src.job_hunt.cli imports src.cli lazily.
from src.job_hunt.cli import hunt_app  # noqa: E402

app.add_typer(hunt_app, name="hunt")


if __name__ == "__main__":
    app()
