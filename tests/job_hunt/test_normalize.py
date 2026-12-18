import time
from datetime import datetime, timezone

import pytest

from src.job_hunt.models import Posting
from src.job_hunt.normalize import (
    host_of,
    html_to_text,
    infer_work_type_from_text,
    normalize_url,
    parse_datetime,
)

UTC = timezone.utc


# --- ported from automation/tests/test_normalize.py -------------------------

def test_strips_fragment():
    assert normalize_url("https://example.com/jobs#top") == "https://example.com/jobs"


def test_lowercases_hostname():
    assert normalize_url("HTTPS://Example.COM/Jobs") == "https://example.com/Jobs"


def test_drops_trailing_slash():
    assert normalize_url("https://example.com/jobs/") == "https://example.com/jobs"


def test_drops_tracking_params_keeps_others():
    assert normalize_url("https://example.com/job?id=42&utm_source=x&gclid=y") == "https://example.com/job?id=42"


def test_handles_none_and_empty():
    assert normalize_url(None) == ""
    assert normalize_url("") == ""


def test_returns_raw_on_garbage():
    assert normalize_url("not a url") == "not a url"


def test_preserves_query_order_in_kept_params():
    assert normalize_url("https://example.com/x?a=1&utm_source=y&b=2") == "https://example.com/x?a=1&b=2"


# --- new ----------------------------------------------------------------------

def test_infer_work_type_prefers_remote_then_hybrid():
    assert infer_work_type_from_text("Sound Designer", "Remote - Canada") == "Remote"
    assert infer_work_type_from_text("Hybrid, Montreal") == "Hybrid"
    assert infer_work_type_from_text("Montreal", None) == "Not Specified"


def test_parse_datetime_iso_with_offset_becomes_utc():
    assert parse_datetime("2026-10-15T05:28:20-04:00") == datetime(2026, 10, 15, 9, 28, 20, tzinfo=UTC)


def test_parse_datetime_z_suffix_and_fraction():
    assert parse_datetime("2026-11-05T17:22:55.886Z") == datetime(2026, 11, 5, 17, 22, 55, 886000, tzinfo=UTC)


def test_parse_datetime_date_only_is_utc_midnight():
    assert parse_datetime("2026-07-09") == datetime(2026, 7, 9, tzinfo=UTC)


def test_parse_datetime_tims_day_first_dotted_date():
    assert parse_datetime("25.10.2026") == datetime(2026, 10, 25, tzinfo=UTC)


def test_parse_datetime_epoch_milliseconds():
    assert parse_datetime(1793890800000) == datetime(2026, 11, 5, 15, tzinfo=UTC)  # Lever's createdAt


def test_parse_datetime_rejects_garbage_and_empty():
    for value in (None, "", "   ", "soon", True, "31.02.2026"):
        assert parse_datetime(value) is None, value


def test_html_to_text_unescapes_greenhouse_double_escaped_html():
    raw = "&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Wwise&lt;/li&gt;&lt;/ul&gt;"
    assert html_to_text(raw) == "Hi & bye\nWwise"


def test_html_to_text_handles_plain_html_and_nbsp():
    assert html_to_text("<p>Sound&nbsp;design</p><br>FMOD") == "Sound design\nFMOD"


def test_html_to_text_drops_hidden_markup_instead_of_keeping_it():
    assert html_to_text("<p>Real.</p><div hidden>secret</div><!-- note --><script>x()</script>") == "Real."


@pytest.mark.parametrize("name,raw", [
    ("unclosed_tags", "<a " * 33_333),
    ("lt_run", "<" * 100_000),
    ("lt_then_text", "<p " + "x" * 100_000),
    ("nested", "<div>" * 20_000),
    ("unterminated_quote", '<div title="' + "x" * 100_000),
    ("entities", "&amp;&#x41;&bogus;" * 5_000),
    ("closers", "</x>" * 25_000),
], ids=lambda value: value if len(str(value)) < 30 else "raw")
def test_html_to_text_is_linear_on_hostile_input(name, raw):
    """Miguel Y4: the old tag regex took minutes on unclosed '<'; this runs before the guard on raw feed text."""
    start = time.perf_counter()
    html_to_text(raw)
    assert time.perf_counter() - start < 1.0, name


def test_html_to_text_empty():
    assert html_to_text(None) == "" and html_to_text("") == ""


def test_host_of():
    assert host_of("https://Jobs.Lever.co/x") == "jobs.lever.co"
    assert host_of("not a url") == "" and host_of(None) == ""


def test_posting_to_dict_serializes_date_and_leaves_out_raw_html():
    p = Posting(title="T", company="C", url="u", source="s", posted_at=datetime(2026, 11, 5, tzinfo=UTC),
                raw_html="<p>x</p>")
    d = p.to_dict()
    assert d["posted_at"] == "2026-11-05T00:00:00+00:00" and "raw_html" not in d
