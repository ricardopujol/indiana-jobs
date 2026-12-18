from datetime import datetime, timezone

import pytest

from src.job_hunt.config import Feed
from src.job_hunt.http import Response
from src.job_hunt.sources.base import SourceError
from src.job_hunt.sources.wwr import fetch_wwr
from tests.job_hunt.helpers import fetch_serving

FEED = Feed(name="WeWorkRemotely", kind="wwr_rss", url="https://weworkremotely.com/remote-jobs.rss")


def test_parses_items_and_splits_company_from_title():
    first, second = fetch_wwr(FEED, fetch_serving((FEED.url, None, "wwr.rss")))
    assert (first.company, first.title) == ("Acme AI", "Junior Automation Engineer (n8n)")
    assert first.url == "https://weworkremotely.com/remote-jobs/acme-ai-junior-automation-engineer"
    assert (first.source, first.work_type, first.location) == ("weworkremotely", "Remote", "Remote (Anywhere in the World)")
    assert first.posted_at == datetime(2026, 11, 6, 20, 13, 18, tzinfo=timezone.utc)
    assert 'style="display:none"' in first.raw_html
    assert second.location == "Remote (USA Only)"


def test_title_without_a_company_prefix_is_kept_whole():
    xml = ("<rss><channel><item><title>Automation Lead</title><link>https://weworkremotely.com/x</link>"
           "<pubDate>bad date</pubDate></item></channel></rss>")
    only = fetch_wwr(FEED, fetch_serving((FEED.url, None, Response(200, xml))))[0]
    assert (only.company, only.title, only.posted_at) == ("", "Automation Lead", None)


@pytest.mark.parametrize("body", [
    "<rss><channel><item>",                                     # malformed
    '<!DOCTYPE rss [<!ENTITY x "y">]><rss><channel></channel></rss>',  # entity tricks refused
])
def test_bad_feeds_raise_source_error(body):
    with pytest.raises(SourceError):
        fetch_wwr(FEED, fetch_serving((FEED.url, None, Response(200, body))))
