"""MIT asks for the copyright and permission notice to travel with copies or substantial portions (Miguel Y6)."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CAREER_OPS = "Copyright (c) 2026 Santiago Fernández de Valderrama"
AI_JOB_SEARCH = "Copyright (c) 2026 Mads Lorentzen"
PERMISSION = [
    "Permission is hereby granted, free of charge, to any person obtaining a copy",
    "of this software and associated documentation files (the \"Software\"), to deal",
    "The above copyright notice and this permission notice shall be included in all",
    "THE SOFTWARE IS PROVIDED \"AS IS\", WITHOUT WARRANTY OF ANY KIND",
]


@pytest.mark.parametrize("path,copyright_line", [
    ("src/job_hunt/tier.py", CAREER_OPS),
    ("tests/job_hunt/test_tier.py", CAREER_OPS),
    ("tests/job_hunt/test_hardening.py", AI_JOB_SEARCH),
])
def test_ported_files_carry_the_full_mit_notice(path, copyright_line):
    text = (ROOT / path).read_text(encoding="utf-8")
    assert "MIT License" in text and copyright_line in text
    for phrase in PERMISSION:
        assert phrase in text, (path, phrase)
