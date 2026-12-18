"""The dashboard's download and search basics. The JSON endpoints are in test_dashboard_api.py."""

import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer

import pytest

from src.job_hunt.dashboard import make_handler
from src.job_hunt.models import Posting
from src.job_hunt.store import Store

NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)


def _add(store, i, title, company="Acme"):
    pid = store.add_posting(Posting(title=title, company=company, url=f"https://a.test/{i}", source="t",
                                    description="Wwise <b>x</b>", location="Remote", work_type="Remote",
                                    track="audio"), run_date="2026-11-08", now=NOW)
    store.conn.execute(
        "INSERT INTO scores (posting_id, score, model_score, why, seniority, seniority_quote, location, location_quote,"
        " archetype, unreal_focus, unreal_experience_required, unreal_quote, tools_hit, gate, flags, favorite, scorer,"
        " scored_at) VALUES (?, 7, 7, 'why', 'mid', '', 'Remote', '', 'a', 0, '', '', '[]', 'kept', '[]', 0, 's', ?)",
        (pid, NOW.isoformat()))
    store.conn.commit()
    return pid


@pytest.fixture
def site(tmp_path):
    db = tmp_path / "state" / "hunt.db"
    db.parent.mkdir()
    store = Store(db)
    ids = [_add(store, 1, "Sound Designer"), _add(store, 2, "Audio Engineer")]
    store.close()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(db, [tmp_path / "state"]))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", db, ids, tmp_path
    server.shutdown()


def _get(url):
    return urllib.request.urlopen(url).read().decode()


def _titles(base, tab="review", q=""):
    import json
    return [j["title"] for j in json.loads(_get(f"{base}/api/jobs?tab={tab}&q={q}"))["jobs"]]


def test_search_text_is_only_ever_data(site):
    base, *_ = site
    assert _titles(base, "all", "%3Cscript%3E") == []   # a query is matched as text, never echoed into markup
    assert "<script>" not in _get(base + "/api/jobs?tab=all&q=%3Cscript%3E")


def test_downloads_404_without_file_and_outside_roots(site):
    base, db, (a, _), tmp = site
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(f"{base}/dl/{a}/cv")
    assert e.value.code == 404
    outside = tmp / "secret.docx"
    outside.write_text("x")
    store = Store(db)
    store.save_draft(a, state="done", now=NOW, docx_path=str(outside))
    store.close()
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(f"{base}/dl/{a}/cv")
    assert e.value.code == 404
    inside = tmp / "state" / "cv.docx"
    inside.write_text("x")
    store = Store(db)
    store.save_draft(a, state="done", now=NOW, docx_path=str(inside))
    store.close()
    assert _get(f"{base}/dl/{a}/cv") == "x"


def test_old_database_gets_reason_column(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    store = Store(db)
    store.conn.execute("ALTER TABLE labels DROP COLUMN reason")
    store.conn.commit()
    store.close()
    Store(db).close()
    cols = [r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(labels)")]
    assert "reason" in cols
