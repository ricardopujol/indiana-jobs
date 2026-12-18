"""Job-folder naming shared by the CV adapter and the job hunt's proposal drafter (no private cross-imports)."""

from __future__ import annotations

import re
from pathlib import Path


def fs_safe(text: str) -> str:
    """Strip characters that are illegal in Windows/Linux file/folder names."""
    return re.sub(r'[\\/:*?"<>|]', "", text).strip().rstrip(".")


def next_output_number(outputs_dir: Path) -> int:
    """Return the next sequential folder number by scanning existing ###-prefixed folders."""
    highest = 0
    if outputs_dir.exists():
        for entry in outputs_dir.iterdir():
            if entry.is_dir():
                m = re.match(r"^(\d{3}) - ", entry.name)
                if m:
                    highest = max(highest, int(m.group(1)))
    return highest + 1
