"""DOCX → PDF conversion via LibreOffice headless.

Locating LibreOffice
--------------------
We probe (in order):
  1. The ``soffice`` / ``soffice.exe`` binary on PATH.
  2. The standard Windows install paths.
  3. The ``CV_PIPELINE_SOFFICE`` env var override.

Why LibreOffice
---------------
We already have a polished DOCX renderer; rebuilding the full layout in PDF
primitives (reportlab/fpdf) would mean maintaining two parallel renderers.
LibreOffice reads the DOCX we just produced and prints a faithful PDF — same
fonts, colors, tables, tab stops. It runs cold ~3-5s per conversion.

Microsoft Word would also work via COM, but it requires Word installed and
ties us to Windows; LibreOffice is cross-platform and free.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional


_WINDOWS_CANDIDATES = [
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
]

_POSIX_CANDIDATES = [
    "/usr/bin/soffice",
    "/usr/local/bin/soffice",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
]


class PdfExportError(RuntimeError):
    """Raised when LibreOffice is missing or conversion fails."""


def find_soffice() -> Optional[Path]:
    """Locate the LibreOffice ``soffice`` binary, or return None."""

    override = os.environ.get("CV_PIPELINE_SOFFICE")
    if override and Path(override).exists():
        return Path(override)

    for name in ("soffice", "soffice.exe", "libreoffice"):
        found = shutil.which(name)
        if found:
            return Path(found)

    if os.name == "nt":
        for c in _WINDOWS_CANDIDATES:
            p = Path(c)
            if p.exists():
                return p
    else:
        for c in _POSIX_CANDIDATES:
            p = Path(c)
            if p.exists():
                return p

    return None


def docx_to_pdf(
    docx_path: Path,
    output_path: Path,
    *,
    soffice: Optional[Path] = None,
    timeout_seconds: float = 60.0,
) -> Path:
    """Convert a DOCX to PDF using LibreOffice headless.

    Args:
        docx_path: source .docx file (must exist).
        output_path: target .pdf path.
        soffice: optional explicit binary path; otherwise auto-detected.
        timeout_seconds: kill the LibreOffice process after this long.

    Returns:
        The path to the produced PDF.

    Raises:
        PdfExportError: if soffice is missing, the conversion fails, or the
            output PDF is not produced.
    """

    if not docx_path.exists():
        raise PdfExportError(f"DOCX not found: {docx_path}")

    binary = soffice or find_soffice()
    if binary is None:
        raise PdfExportError(
            "LibreOffice not found. Install it from https://www.libreoffice.org/, "
            "or set CV_PIPELINE_SOFFICE to the path of soffice/soffice.exe."
        )

    output_path = output_path.with_suffix(".pdf")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # LibreOffice writes ``<docx_basename>.pdf`` into ``--outdir``. We then
    # move/rename to the requested filename.
    out_dir = output_path.parent
    # LibreOffice can exit 0 without writing (e.g. another instance is open);
    # an earlier render's PDF must not then pass for this one.
    (out_dir / (docx_path.stem + ".pdf")).unlink(missing_ok=True)
    cmd = [
        str(binary),
        "--headless",
        "--norestore",
        "--nolockcheck",
        "--nologo",
        "--convert-to",
        "pdf",
        "--outdir",
        str(out_dir),
        str(docx_path),
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise PdfExportError(
            f"LibreOffice timed out after {timeout_seconds}s"
        ) from e

    if result.returncode != 0:
        raise PdfExportError(
            f"LibreOffice exited {result.returncode}.\n"
            f"stdout: {result.stdout.strip()}\nstderr: {result.stderr.strip()}"
        )

    produced = out_dir / (docx_path.stem + ".pdf")
    if not produced.exists():
        raise PdfExportError(
            "LibreOffice reported success but no PDF was produced. "
            f"Expected {produced}."
        )

    if produced != output_path:
        # Replace any existing target before rename (Windows-safe).
        if output_path.exists():
            output_path.unlink()
        produced.rename(output_path)

    return output_path
