import pytest

from src.job_hunt.models import ScoreError, ScoreResult


def _result(**over):
    base = dict(age_days=2, seniority="senior", seniority_quote="Senior", location="pass",
                location_quote="Remote (worldwide)", archetype="game_audio", unreal_focus=False,
                unreal_experience_required="unknown", unreal_quote="", tools_hit=("Wwise",), score=8,
                why="Wwise implementation role.")
    base.update(over)
    return ScoreResult(**base)


def test_valid_result_builds():
    assert _result().score == 8


@pytest.mark.parametrize("bad", [11, -1, "8", 7.5, True, None])
def test_score_must_be_an_int_between_0_and_10(bad):
    with pytest.raises(ScoreError):
        _result(score=bad)


@pytest.mark.parametrize("field,bad", [
    ("seniority", "junior"), ("location", "maybe"), ("archetype", "qa"),
    ("unreal_experience_required", "lots"),
])
def test_enums_must_be_known(field, bad):
    with pytest.raises(ScoreError):
        _result(**{field: bad})


@pytest.mark.parametrize("bad", [-1, 1.5, "3", True])
def test_age_days_is_a_non_negative_int_or_none(bad):
    with pytest.raises(ScoreError):
        _result(age_days=bad)
    assert _result(age_days=None).age_days is None


def test_types_of_flags_quotes_and_tools():
    with pytest.raises(ScoreError):
        _result(unreal_focus="yes")
    with pytest.raises(ScoreError):
        _result(location_quote=None)
    with pytest.raises(ScoreError):
        _result(tools_hit=["Wwise"])
    with pytest.raises(ScoreError):
        _result(why="  ")


# --- Upwork detection and the pay fields ------------------------------------------------------------------------

from src.job_hunt.models import PAY_TYPES, Posting, is_upwork_url  # noqa: E402


@pytest.mark.parametrize("url", [
    "https://www.upwork.com/freelance-jobs/apply/Sound-Designer_~0123/",
    "https://upwork.com/jobs/x", "http://UPWORK.COM/x", "https://support.upwork.com/hc/x",
    "https://www.upwork.com:443/jobs/~01",
])
def test_an_upwork_host_is_an_upwork_posting(url):
    assert is_upwork_url(url)
    assert Posting(title="t", company="c", url=url, source="jsearch").is_upwork


@pytest.mark.parametrize("url", [
    "", "https://www.notupwork.com/jobs/1", "https://upwork.com.evil.test/jobs/1", "https://example.com/upwork.com",
    "https://example.com/?next=https://www.upwork.com/x", "https://www.linkedin.com/jobs/view/1", "not a url",
    "https://fakeupwork.com/x", "ftp://www.upwork.com/x",
])
def test_anything_else_is_not(url):
    assert not is_upwork_url(url)
    assert not Posting(title="t", company="c", url=url, source="jsearch").is_upwork


def test_the_pay_fields_default_to_unknown():
    r = _result()
    assert (r.pay_type, r.pay_min, r.pay_max, r.pay_quote) == ("unknown", None, None, "")
    assert PAY_TYPES == ("hourly", "fixed", "unknown")


def test_pay_fields_validate():
    ok = _result(pay_type="hourly", pay_min=30, pay_max=45.5, pay_quote="$30-$45/hr")
    assert (ok.pay_min, ok.pay_max) == (30, 45.5)
    for bad in (dict(pay_type="weekly"), dict(pay_min="30"), dict(pay_max=True), dict(pay_min=-1),
                dict(pay_max=float("nan")), dict(pay_quote=None), dict(pay_min=50, pay_max=40)):
        with pytest.raises(ScoreError):
            _result(**bad)
