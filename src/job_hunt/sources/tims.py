"""Tim's curated games-industry spreadsheet (public Google Sheets CSV export).

Ported from automation/src/sources/tims_spreadsheet.py and adapted to the
sheet as it is on 2026-11-07: three preamble rows sit above the header, every
row is a remote job (the "Remote" column holds the region), and "Added" is
day-first. A row without a readable date gets no date; the old port stamped
it "now".
"""

from __future__ import annotations

import csv
import io

from src.job_hunt.config import TimsCfg
from src.job_hunt.http import Fetch
from src.job_hunt.models import Posting
from src.job_hunt.normalize import normalize_url, parse_datetime
from src.job_hunt.sources.base import get_text

NO_DESC_PLACEHOLDER = "No Description Available via Tim's CSV"


def _parse_csv(text: str) -> list[list[str]]:
    if text.startswith("﻿"):
        text = text[1:]
    return list(csv.reader(io.StringIO(text)))


def _data_start(rows: list[list[str]]) -> int:
    for i, row in enumerate(rows):
        cells = [c.strip().lower() for c in row]
        if cells and cells[0] == "company" and "added" in cells:
            return i + 1
    return 1  # no header found: the old contract (header on row 0)


def parse_rows(rows: list[list[str]], *, track: str) -> list[Posting]:
    out: list[Posting] = []
    for row in rows[_data_start(rows):]:
        if len(row) < 8:
            continue
        company, category, title = row[0].strip(), row[2].strip().lower(), row[3].strip()
        region, link, added = row[5].strip(), row[6].strip(), row[7].strip()
        if category != "audio":
            continue
        out.append(Posting(
            title=title,
            company=company,
            url=normalize_url(link),
            source="tims",
            description=NO_DESC_PLACEHOLDER,
            work_type="Remote",
            location=f"Remote ({region})" if region else "Remote",
            posted_at=parse_datetime(added),
            track_hint=track,
        ))
    return out


def fetch_tims(cfg: TimsCfg, fetch: Fetch) -> list[Posting]:
    return parse_rows(_parse_csv(get_text(fetch, cfg.url)), track=cfg.track)
