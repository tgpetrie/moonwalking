"""Origin gzip: shrinks large JSON, leaves everything it should not touch alone."""

import gzip
import json
import sys
from pathlib import Path

import pytest
from flask import Flask, Response, jsonify, send_file

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from http_compression import MIN_SIZE_BYTES, _accepts_gzip, install_gzip  # noqa: E402

BIG = {
    "rows": [
        {"symbol": f"C{i}", "price": i * 1.5, "note": "x" * 40} for i in range(400)
    ]
}


@pytest.fixture()
def client(tmp_path):
    app = Flask(__name__)
    install_gzip(app)
    big_file = tmp_path / "big.json"
    big_file.write_text(json.dumps(BIG))

    @app.get("/big")
    def big():
        return jsonify(BIG)

    @app.get("/small")
    def small():
        return jsonify({"ok": True})

    @app.get("/missing")
    def missing():
        return jsonify({"error": "x" * 5000}), 404

    @app.get("/stream")
    def stream():
        return Response(
            ("data: %d\n\n" % i for i in range(500)), mimetype="text/event-stream"
        )

    @app.get("/file")
    def file():
        return send_file(big_file, mimetype="application/json")

    @app.get("/png")
    def png():
        return Response(b"\x89PNG" + b"\0" * 5000, mimetype="image/png")

    @app.get("/encoded")
    def encoded():
        resp = Response(gzip.compress(b"{}" * 2000), mimetype="application/json")
        resp.headers["Content-Encoding"] = "gzip"
        return resp

    @app.get("/notransform")
    def notransform():
        resp = jsonify(BIG)
        resp.headers["Cache-Control"] = "no-store, no-transform"
        return resp

    return app.test_client()


def test_large_json_is_gzipped_and_round_trips(client):
    resp = client.get("/big", headers={"Accept-Encoding": "gzip, br"})
    assert resp.status_code == 200
    assert resp.headers["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in resp.headers["Vary"]
    assert int(resp.headers["Content-Length"]) == len(resp.data)
    assert json.loads(gzip.decompress(resp.data)) == BIG
    assert len(resp.data) < len(json.dumps(BIG)) / 4


def test_no_gzip_without_accept_encoding(client):
    resp = client.get("/big")
    assert "Content-Encoding" not in resp.headers
    assert resp.get_json() == BIG
    # The body still varies by the header, so caches must key on it.
    assert "Accept-Encoding" in resp.headers["Vary"]


@pytest.mark.parametrize("path", ["/small", "/missing", "/png", "/notransform"])
def test_left_uncompressed(client, path):
    resp = client.get(path, headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in resp.headers


def test_streams_and_files_are_never_buffered(client):
    for path in ("/stream", "/file"):
        resp = client.get(path, headers={"Accept-Encoding": "gzip"})
        assert "Content-Encoding" not in resp.headers
        assert resp.status_code == 200
        resp.close()


def test_already_encoded_body_is_not_double_compressed(client):
    resp = client.get("/encoded", headers={"Accept-Encoding": "gzip"})
    assert gzip.decompress(resp.data) == b"{}" * 2000


def test_small_threshold_is_meaningful():
    assert len(json.dumps({"ok": True})) < MIN_SIZE_BYTES < len(json.dumps(BIG))


@pytest.mark.parametrize(
    "header,expected",
    [
        ("gzip", True),
        ("gzip, deflate, br", True),
        ("br;q=1.0, gzip;q=0.8", True),
        ("*", True),
        ("gzip;q=0", False),
        ("identity", False),
        ("br", False),
        ("", False),
        (None, False),
    ],
)
def test_accept_encoding_parsing(header, expected):
    assert _accepts_gzip(header) is expected


def test_dashboard_data_route_is_gzipped(monkeypatch):
    """The real /data route, through the real app, comes back compressed."""
    try:
        import app as backend_app
    except Exception:  # pragma: no cover - fallback import path
        from backend import app as backend_app

    monkeypatch.setattr(backend_app, "_mw_ensure_background_started", lambda: None)
    # Cold start: the warming payload, which is still well over the threshold.
    monkeypatch.setattr(backend_app, "_mw_get_component_snapshot", lambda name: None)

    resp = backend_app.app.test_client().get(
        "/data", headers={"Accept-Encoding": "gzip"}
    )
    assert resp.status_code == 200
    assert resp.headers.get("Content-Encoding") == "gzip"
    body = gzip.decompress(resp.data)
    assert len(body) >= MIN_SIZE_BYTES
    assert "updated_at" in json.loads(body)
    assert resp.headers["Cache-Control"] == "no-store, max-age=0"
