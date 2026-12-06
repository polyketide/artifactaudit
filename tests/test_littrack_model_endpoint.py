"""littrack's relevance model receives titles and abstracts only on loopback or a host you list.

The model call does not go through egress.urlopen, so it has its own gate: http(s), host loopback or named in
$LITTRACK_MODEL_HOSTS, checked on every call, redirects never followed. Loopback servers only.
"""
from __future__ import annotations

import http.server
import json
import socketserver
import threading

import pytest

from artifactaudit import littrack


def _serve(handler):
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class _Quiet(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass


def test_hosts():
    ok = littrack.model_endpoint_problem
    assert ok("http://127.0.0.1:11434/v1/chat/completions", extra="") is None
    assert ok("http://localhost:8000/v1/chat/completions", extra="") is None
    assert ok("http://[::1]:8000/v1/chat/completions", extra="") is None
    assert ok("http://gpu-box.lan:8000/v1/chat/completions", extra="gpu-box.lan, other") is None
    for bad in ("https://api.example.com/v1/chat/completions", "http://gpu-box.lan.example.com:1/x",
                "http://10.0.0.9:8000/x", "ftp://127.0.0.1/x", "file:///etc/hosts", "http:///x"):
        assert ok(bad, extra="gpu-box.lan"), bad


def test_judge_refuses_before_any_request(monkeypatch):
    monkeypatch.setattr(littrack, "LOCAL_URL", "https://api.example.com/v1/chat/completions")
    monkeypatch.setattr(littrack, "EXTRA_HOSTS", "")

    class DB:
        def execute(self, *a):
            class R:
                def fetchone(self):
                    return (3,)
            return R()

    def boom(*a, **k):
        raise AssertionError("a request was attempted")

    out = littrack.judge(DB(), 10, None, models=boom, asker=boom)
    assert out.startswith("refused:") and "3 waiting" in out


def test_redirects_are_not_followed():
    hits = []

    class Target(_Quiet):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"data": []}')

    tgt, tgt_url = _serve(Target)

    class Away(_Quiet):
        def do_GET(self):
            self.send_response(302); self.send_header("Location", "http://example.invalid/v1/models"); self.end_headers()

    class Back(_Quiet):
        def do_GET(self):
            self.send_response(302); self.send_header("Location", tgt_url + "/v1/models"); self.end_headers()

    away, away_url = _serve(Away)
    back, back_url = _serve(Back)
    try:
        for url in (away_url, back_url):            # off-host, and even back to loopback
            with pytest.raises(littrack.ModelEndpointRefused):
                littrack.model_open(url + "/v1/models", timeout=3)
        assert hits == []
    finally:
        for s in (tgt, away, back):
            s.shutdown()


def test_loopback_model_still_answers(monkeypatch):
    """Positive control: the gate does not break the real path."""
    class Server(_Quiet):
        def do_GET(self):
            self.send_response(200); self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "m1"}]}).encode())

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200); self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": "RELEVANT\non topic"}}]}).encode())

    srv, url = _serve(Server)
    try:
        monkeypatch.setattr(littrack, "LOCAL_URL", url + "/v1/chat/completions")
        assert littrack.gate_models() == ["m1"]
        assert littrack.ask("t", "a", "m1")[0] == "relevant"
    finally:
        srv.shutdown()
