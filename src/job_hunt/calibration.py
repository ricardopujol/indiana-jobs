"""Calibration: how the owner's ticks split by score band. Advisory only, never auto-tuning."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Optional

BANDS = ((0, 3, "0-3"), (4, 5, "4-5"), (6, 7, "6-7"), (8, 10, "8-10"))
BAND_ORDER = ["8-10", "6-7", "4-5", "0-3", "unscored"]
MIN_LABELS = 5  # below this, a band shows counts but no percentage


@dataclass(frozen=True)
class BandRow:
    track: str
    band: str
    applied: int
    skipped: int

    @property
    def total(self) -> int:
        return self.applied + self.skipped

    def applied_pct(self) -> Optional[float]:
        return None if self.total < MIN_LABELS else round(100.0 * self.applied / self.total, 1)


def band_of(score: Optional[int]) -> str:
    if score is None:
        return "unscored"
    for low, high, name in BANDS:
        if low <= score <= high:
            return name
    raise ValueError(f"score out of range: {score}")


def calibrate(rows: Iterable[Mapping]) -> list[BandRow]:
    counts: dict[tuple[str, str], list[int]] = {}
    for r in rows:
        key = (r["track"], band_of(r["score"]))
        cell = counts.setdefault(key, [0, 0])
        cell[0 if r["label"] == "applied" else 1] += 1
    return [BandRow(track, band, applied, skipped)
            for (track, band), (applied, skipped) in sorted(counts.items(), key=lambda kv: (kv[0][0], BAND_ORDER.index(kv[0][1])))]


def render_report(bands: list[BandRow], *, track_labels: Mapping[str, str]) -> str:
    if not bands:
        return "No labels yet: tick [x] applied or [-] not interested in the daily note."
    lines = ["Calibration: how your ticks split by score band (advisory only; nothing is tuned automatically).",
             f"A band with fewer than {MIN_LABELS} labels shows no percentage.", ""]
    for track in sorted({b.track for b in bands}):
        lines += [track_labels.get(track, track), f"  {'score':<9}{'applied':>8}{'not interested':>16}{'total':>7}{'applied %':>11}"]
        for b in (b for b in bands if b.track == track):
            pct = b.applied_pct()
            shown = f"{pct:.0f}%" if pct is not None else f"n<{MIN_LABELS}"
            lines.append(f"  {b.band:<9}{b.applied:>8}{b.skipped:>16}{b.total:>7}{shown:>11}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
