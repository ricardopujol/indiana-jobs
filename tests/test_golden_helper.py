"""MORTIMER_GEN_GOLDEN=1 must write every golden a test compares, then fail on purpose."""

from __future__ import annotations

import conftest
import pytest

from tests import test_mortimer_kills5 as kills5


def test_regeneration_writes_all_goldens_a_test_compares(monkeypatch, tmp_path):
    monkeypatch.setattr(kills5, "GOLDEN", tmp_path)
    monkeypatch.setenv("MORTIMER_GEN_GOLDEN", "1")
    kills5._check_golden("a.xml", "first")
    kills5._check_golden("b.xml", "second")  # used to be unreachable: the first call failed
    assert (tmp_path / "a.xml").read_text(encoding="utf-8") == "first"
    assert (tmp_path / "b.xml").read_text(encoding="utf-8") == "second"
    assert conftest.REGENERATED_GOLDENS[-2:] == ["a.xml", "b.xml"]
    conftest.REGENERATED_GOLDENS.clear()  # this test checks the helper; it shouldn't fail itself


def test_the_fixture_fails_a_test_that_regenerated_goldens():
    conftest.REGENERATED_GOLDENS.append("x.md")
    with pytest.raises(pytest.fail.Exception, match="x.md"):
        next_ = conftest._fail_after_regenerating_goldens.__wrapped__()  # the plain generator
        next(next_)
        next(next_)
    assert conftest.REGENERATED_GOLDENS == []


def test_normal_mode_still_compares(monkeypatch, tmp_path):
    monkeypatch.setattr(kills5, "GOLDEN", tmp_path)
    monkeypatch.delenv("MORTIMER_GEN_GOLDEN", raising=False)
    (tmp_path / "a.md").write_text("same", encoding="utf-8")
    kills5._check_golden("a.md", "same")
    with pytest.raises(AssertionError):
        kills5._check_golden("a.md", "different")
