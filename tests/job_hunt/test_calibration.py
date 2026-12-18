from src.job_hunt.calibration import MIN_LABELS, band_of, calibrate, render_report


def _rows(*specs):
    return [{"label": label, "score": score, "track": track} for label, score, track in specs]


def test_band_edges():
    assert [band_of(s) for s in (0, 3, 4, 5, 6, 7, 8, 10, None)] == [
        "0-3", "0-3", "4-5", "4-5", "6-7", "6-7", "8-10", "8-10", "unscored"]


def test_counts_by_track_and_band():
    bands = calibrate(_rows(("applied", 8, "audio"), ("skipped", 9, "audio"), ("skipped", 4, "audio"),
                            ("applied", 7, "ai_automation"), ("skipped", None, "audio")))
    got = {(b.track, b.band): (b.applied, b.skipped) for b in bands}
    assert got == {("audio", "8-10"): (1, 1), ("audio", "4-5"): (0, 1), ("ai_automation", "6-7"): (1, 0),
                   ("audio", "unscored"): (0, 1)}


def test_no_percentage_below_the_floor():
    few = calibrate(_rows(*[("applied", 8, "audio")] * (MIN_LABELS - 1)))[0]
    enough = calibrate(_rows(*[("applied", 8, "audio")] * 4, ("skipped", 9, "audio")))[0]
    assert few.applied_pct() is None and enough.applied_pct() == 80.0


def test_report_text_is_advisory_and_shows_the_floor():
    text = render_report(calibrate(_rows(*[("applied", 8, "audio")] * 4, ("skipped", 9, "audio"), ("applied", 6, "audio"))),
                         track_labels={"audio": "Audio"})
    assert "advisory only" in text.lower() and "Audio" in text
    assert "80%" in text and f"n<{MIN_LABELS}" in text


def test_empty_report_says_so():
    assert "No labels yet" in render_report([], track_labels={})
