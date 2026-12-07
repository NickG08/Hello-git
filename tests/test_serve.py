import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from kzbonds import serve


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _get(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=5) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_link_preview_picture_is_served(server):
    status, headers, body = _get(server + "/static/og-image.png")
    assert status == 200
    assert headers["Content-Type"] == "image/png"
    assert "max-age" in headers["Cache-Control"]
    assert body.startswith(b"\x89PNG")
    # Open Graph image of 1200x627, as the page's og:image tags say.
    assert int.from_bytes(body[16:20], "big") == 1200 and int.from_bytes(body[20:24], "big") == 627


def test_other_paths_stay_closed(server):
    assert _get(server + "/static/")[0] == 404
    assert _get(server + "/static/../serve.py")[0] == 404
    assert _get(server + "/healthz")[:1] == (200,)


def _get_backup(url, key=None):
    req = urllib.request.Request(url, headers={"X-Backup-Key": key} if key else {})
    return _get(req)


@pytest.fixture
def snapshot_db(tmp_path, monkeypatch):
    """A database with two runs, the second one later."""
    import pandas as pd
    from sqlalchemy import create_engine

    from kzbonds import db

    engine = create_engine(f"sqlite:///{tmp_path / 'kzbonds.db'}")
    monkeypatch.setattr(db, "_engine", engine)
    rows = [
        {"run_id": "r1", "fetched_at": "2026-12-07T05:45:00+00:00", "ticker": "AAA", "price": 100.0},
        {"run_id": "r1", "fetched_at": "2026-12-07T05:45:00+00:00", "ticker": "BBB", "price": None},
        {"run_id": "r2", "fetched_at": "2026-12-07T12:50:00+00:00", "ticker": "AAA", "price": 101.5},
    ]
    pd.DataFrame(rows).to_sql(db.TABLE, engine, index=False)
    return engine


def test_backup_address_is_closed_without_the_right_key(server, snapshot_db, monkeypatch):
    monkeypatch.setattr(serve.config, "BACKUP_KEY", "")
    assert _get_backup(server + "/backup/snapshots", "")[0] == 404  # no key set on the server
    monkeypatch.setattr(serve.config, "BACKUP_KEY", "s3cret-key")
    assert _get_backup(server + "/backup/snapshots")[0] == 404
    assert _get_backup(server + "/backup/snapshots", "wrong")[0] == 404


def test_backup_hands_out_only_runs_after_the_given_time(server, snapshot_db, monkeypatch):
    import gzip
    import json

    monkeypatch.setattr(serve.config, "BACKUP_KEY", "s3cret-key")
    status, headers, body = _get_backup(server + "/backup/snapshots", "s3cret-key")
    assert status == 200 and headers["X-Rows"] == "3"
    assert headers["X-Last-Fetched-At"] == "2026-12-07T12:50:00+00:00"
    rows = [json.loads(line) for line in gzip.decompress(body).decode().splitlines()]
    assert rows[1] == {"run_id": "r1", "fetched_at": "2026-12-07T05:45:00+00:00", "ticker": "BBB", "price": None}

    since = urllib.parse.quote("2026-12-07T05:45:00+00:00")
    status, headers, body = _get_backup(server + f"/backup/snapshots?since={since}", "s3cret-key")
    assert headers["X-Rows"] == "1"
    assert json.loads(gzip.decompress(body))["run_id"] == "r2"

    since = urllib.parse.quote("2026-12-07T12:50:00+00:00")
    status, headers, body = _get_backup(server + f"/backup/snapshots?since={since}", "s3cret-key")
    assert (status, headers["X-Rows"], gzip.decompress(body)) == (200, "0", b"")
    assert headers["X-Last-Fetched-At"] == "2026-12-07T12:50:00+00:00"
