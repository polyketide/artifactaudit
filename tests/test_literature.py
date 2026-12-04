"""The literature tools carry their own self-tests (synthetic fixtures only); run each one here."""
import importlib

import pytest

MODULES = ["litbatch", "zotero_map", "zotero_note", "zotero_missing", "littrack"]


@pytest.mark.parametrize("name", MODULES)
def test_module_selftest(name, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)                  # anything a self-test writes by default lands here
    mod = importlib.import_module(f"artifactaudit.{name}")
    assert mod.selftest() == 0


def test_example_profile_is_complete():
    import json
    from pathlib import Path
    import artifactaudit.littrack as lt
    p = json.loads((Path(lt.__file__).with_name("littrack_example.json")).read_text(encoding="utf-8"))
    for k in ("topic", "keep_words", "title_weights", "journals", "pubmed"):
        assert p[k], k


def test_map_template_ships_with_the_package():
    from artifactaudit import zotero_map
    assert zotero_map.TEMPLATE.is_file() and "/*__DATA__*/null" in zotero_map.TEMPLATE.read_text(encoding="utf-8")


def test_note_scripts_never_erase():
    from artifactaudit.zotero_note import scripts
    import re
    s = scripts({"key": "ABCD2345", "doi": "10.5555/x", "title": "T", "published": "yes", "created": "x", "source": "t"}, "body")
    assert not any(re.search(r"erase|deleteTx", x) for x in s.values())


def test_fetches_go_through_the_egress_gate(monkeypatch, tmp_path):
    """With the allowlist emptied, every paper-metadata fetch is refused before a socket opens."""
    from artifactaudit import egress, littrack, zotero_missing

    monkeypatch.setattr(egress, "ALLOWED_HOSTS", frozenset())
    monkeypatch.setattr("urllib.request.OpenerDirector.open",
                        lambda *a, **k: pytest.fail("a request reached the network layer"))
    for url in ("https://api.biorxiv.org/details/biorxiv/x", "https://api.crossref.org/works/x",
                "https://eutils.ncbi.nlm.nih.gov/x"):
        with pytest.raises(egress.EgressBlocked):
            littrack.get(url, tries=1)
    with pytest.raises((egress.EgressBlocked, SystemExit)):
        zotero_missing.Crossref(tmp_path / "cache.json").get("10.5555/x")


def test_no_bare_urlopen_outside_the_declared_local_calls():
    """Only the loopback Zotero ping and the user-set model endpoint may bypass egress.urlopen."""
    import re
    from pathlib import Path
    import artifactaudit
    allowed = {("zotero_note.py", "127.0.0.1"), ("littrack.py", "LOCAL_URL"), ("littrack.py", "req, timeout=90")}
    root = Path(artifactaudit.__file__).parent
    for name in ("litbatch.py", "littrack.py", "zotero_map.py", "zotero_missing.py", "zotero_note.py"):
        for line in (root / name).read_text().splitlines():
            if re.search(r"urllib\.request\.urlopen\(", line):
                assert any(n == name and key in line for n, key in allowed), (name, line.strip())
