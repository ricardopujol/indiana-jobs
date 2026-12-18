"""micro1 job portal (POST listing API). The field mapping comes from hunt.yaml
(recorded from a real response on 2026-11-07). The listing carries no description:
a skills list stands in for it, and the hourly rate becomes a pay line."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from src.job_hunt.config import Micro1Cfg
from src.job_hunt.http import Fetch, FetchError
from src.job_hunt.models import Posting
from src.job_hunt.normalize import html_to_text, infer_work_type_from_text, normalize_url, parse_datetime
from src.job_hunt.sources.base import SourceError


def page_params(cfg: Micro1Cfg, page: int) -> dict[str, str]:
    return {"page": str(page), "limit": str(cfg.page_size), "keyword": ""}


def _pick(item: Any, path: Optional[str]) -> Any:
    if not path:
        return None
    for key in path.split("."):
        if not isinstance(item, dict):
            return None
        item = item.get(key)
    return item


def _num(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return f"{value:g}"


def _pay_line(rate: Any) -> str:
    """'Pay: $45–90/hour' from {min, max}; empty unless both are numbers."""
    if not isinstance(rate, dict):
        return ""
    low, high = _num(rate.get("min")), _num(rate.get("max"))
    return f"Pay: ${low}–{high}/hour" if low and high else ""


def _to_posting(item: dict, cfg: Micro1Cfg) -> Optional[Posting]:
    f = cfg.fields
    title = str(_pick(item, f.get("title")) or "").strip()
    if not title:
        return None
    ident = str(_pick(item, f.get("id")) or "").strip()
    url = str(_pick(item, f.get("url")) or "").strip() or (cfg.url_template.format(id=ident) if ident else "")
    raw = _pick(item, f.get("description"))
    markup = "" if isinstance(raw, list) else str(raw or "")
    if isinstance(raw, list):
        skills = ", ".join(s.strip() for s in raw if isinstance(s, str) and s.strip())
        text = f"Skills: {skills}" if skills else ""
    else:
        text = html_to_text(markup)
    pay = _pay_line(item.get("ideal_hourly_rate"))
    description = "\n".join(part for part in (text, pay) if part)
    location = str(_pick(item, f.get("location")) or "").strip() or "Not Specified"
    return Posting(
        title=title,
        company=cfg.company,
        url=normalize_url(url),
        source="micro1",
        description=description,
        location=location,
        work_type=infer_work_type_from_text(title, location),
        posted_at=parse_datetime(_pick(item, f.get("posted_at"))),
        raw_html=markup if "<" in markup else "",
        track_hint=cfg.track,
    )


def _fetch_items(cfg: Micro1Cfg, fetch: Fetch) -> tuple[list[dict], Optional[int]]:
    """Every listing item over the paged POST, and the `total` the API last reported.

    Stops when `total` is reached, on an empty page, or (with no total) on a short page. A server that sends fewer
    than page_size a page still gets read up to `total`.
    """
    items_out: list[dict] = []
    total_out: Optional[int] = None
    for page in range(1, cfg.max_pages + 1):
        try:
            r = fetch("POST", cfg.url, params=page_params(cfg, page), json_body=cfg.body)
        except FetchError as e:
            raise SourceError(str(e)) from e
        if r.status != 200:
            raise SourceError(f"HTTP {r.status}")
        try:
            data = r.json()
        except ValueError as e:
            raise SourceError(f"invalid JSON ({e})") from e
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise SourceError("unexpected payload (no data list)")
        items_out.extend(i for i in items if isinstance(i, dict))
        total = data.get("total")
        total_out = total if isinstance(total, int) and not isinstance(total, bool) else total_out
        if not items:
            break
        if total_out is not None:
            if len(items_out) >= total_out:
                break
        elif len(items) < cfg.page_size:
            break
    return items_out, total_out


def _postings(items: list[dict], cfg: Micro1Cfg) -> list[Posting]:
    return [p for p in (_to_posting(i, cfg) for i in items) if p]


def fetch_micro1(cfg: Micro1Cfg, fetch: Fetch) -> list[Posting]:
    return _postings(_fetch_items(cfg, fetch)[0], cfg)


@dataclass(frozen=True)
class WriteResult:
    listings: int  # items that map to a posting
    raw: int       # items the API sent
    total: Optional[int]  # what the API said it has

    @property
    def truncated(self) -> bool:
        return self.total is not None and self.raw < self.total


def write_micro1_file(cfg: Micro1Cfg, fetch: Fetch, path: Path, now: datetime) -> WriteResult:
    """Fetch every page and write the vault file atomically.

    Any failure raises SourceError before the old file is touched: a bad answer, no item that maps to a posting
    (a renamed field would otherwise overwrite a good file with a useless one), or an OS error while writing.
    """
    items, total = _fetch_items(cfg, fetch)
    listings = len(_postings(items, cfg))
    if not listings:
        raise SourceError(f"micro1 returned {len(items)} item(s) but no usable listings (are the field names in "
                          "hunt.yaml still right?): the old file is kept")
    payload = {"fetched_at": now.astimezone(timezone.utc).isoformat(), "total": total if total is not None else len(items),
               "data": items}
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=True)  # ASCII: a lone surrogate in a title can't break the write
        os.replace(tmp, path)
    except (OSError, UnicodeError) as e:
        raise SourceError(f"cannot write {path}: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)
    return WriteResult(listings=listings, raw=len(items), total=total)


def _age_text(age: timedelta) -> str:
    if age.days >= 1:
        return f"{age.days} day" + ("" if age.days == 1 else "s")
    hours = int(age.total_seconds() // 3600)
    return f"{hours} hour" + ("" if hours == 1 else "s")


def read_micro1_file(cfg: Micro1Cfg, path: Path, now: datetime) -> tuple[list[Posting], list[str]]:
    """Postings from the PC's file, plus notices: it's older than max_file_age_hours, or the fetch was cut short."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise SourceError(f"cannot read {path}: {e}. Run `hunt fetch-micro1` on the PC.") from e
    except ValueError as e:
        raise SourceError(f"{path} is not valid JSON ({e})") from e
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise SourceError(f"{path} has no data list")
    postings = _postings([i for i in items if isinstance(i, dict)], cfg)
    if not postings:
        raise SourceError(f"{path} holds {len(items)} item(s) but no usable listings "
                          "(are the field names in hunt.yaml still right?)")
    notices: list[str] = []
    fetched = parse_datetime(data.get("fetched_at"))
    if fetched is None:
        notices.append("micro1 file age is unknown (no readable fetched_at): is the PC's daily fetch running?")
    elif now - fetched > timedelta(hours=cfg.max_file_age_hours):
        notices.append(f"micro1 file is {_age_text(now - fetched)} old: is the PC's daily fetch running?")
    total = data.get("total")
    if isinstance(total, int) and not isinstance(total, bool) and total > len(items):
        notices.append(f"micro1 file holds {len(items)} of {total} listings: max_pages cut the fetch short.")
    return postings, notices
