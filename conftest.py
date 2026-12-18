"""Make ``src`` importable when running pytest from the project root."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# Golden regeneration (MORTIMER_GEN_GOLDEN=1): tests/test_mortimer_kills5.py's
# _check_golden writes every golden a test compares and records its name here;
# the fixture below then fails that test once, on purpose, after all are written.
import pytest  # noqa: E402

REGENERATED_GOLDENS: list[str] = []


def pytest_addoption(parser):
    parser.addoption("--run-browser", action="store_true", default=False,
                     help="also run the tests marked `browser` (a real headless Chromium; skipped when it's missing)")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-browser"):
        return
    skip = pytest.mark.skip(reason="drives a real Chromium: pass --run-browser")
    for item in items:
        if item.get_closest_marker("browser") is not None:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _fail_after_regenerating_goldens():
    yield
    if REGENERATED_GOLDENS:
        names = ", ".join(REGENERATED_GOLDENS)
        REGENERATED_GOLDENS.clear()
        pytest.fail(f"golden(s) regenerated: {names}. Review the diff and rerun without MORTIMER_GEN_GOLDEN")
