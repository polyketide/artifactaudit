# lang:cjk-by-design -- the daily list is Chinese; code and comments are English.
"""littrack — new papers from journals (Crossref), PubMed and bioRxiv -> a ranked daily list.

Rules it follows:
  1. A source is ok / partial / failed. Its checkpoint moves only on ok; a failed source keeps its old window, so
     the next run covers it. "Failed" is never shown as "no new papers".
  2. Windows overlap (bioRxiv 1 day, the others 7), so late indexing is caught. Papers are stored once, by DOI.
  3. Every paper kept stays stored with its verdict. `pending` means not judged; it is asked again until it is.
     A tracker that marks an unanswered paper as seen loses it silently, and its health check stays green.
  4. The list does not depend on a model. Ranking is deterministic and explained: topic words from the profile,
     how many papers of your Zotero library the new paper cites (compared locally), known authors. A relevance
     verdict from an OpenAI-compatible endpoint ($LITTRACK_MODEL_URL) is added when there is one; a missing
     verdict is shown as missing.
  5. counters.json says what was produced: papers judged, complete source passes, the last complete one.

What the tracker looks for lives in a PROFILE (JSON): keep words, weighted title words, journals by ISSN, PubMed
queries and the topic sentence put to the model. `littrack_example.json` is a worked example from an unrelated
field; copy it and edit. `--profile FILE` or $LITTRACK_PROFILE selects one.

Egress: public metadata comes in. What goes out: journal ISSNs and dates (Crossref), the profile's PubMed
queries, dates and preprint DOIs (bioRxiv), and titles and abstracts of PUBLIC papers to the model endpoint, if
you configure one. The library never leaves; Zotero is never written. POSIX only (it uses fcntl).

  python -m artifactaudit.littrack --profile my.json              # one pass; journals and PubMed once a day
  python -m artifactaudit.littrack --profile my.json --all        # force every source now
  python -m artifactaudit.littrack --report | --status | --selftest
State: $LITTRACK_STATE (default ./littrack-state): tracker.sqlite3, counters.json, daily/<date>.md, latest.html.
The daily list is written in Chinese.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import html
import ipaddress
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import egress
from pathlib import Path

HOME = os.path.expanduser("~")
STATE = Path(os.environ.get("LITTRACK_STATE") or "littrack-state")
EXAMPLE = Path(__file__).resolve().with_name("littrack_example.json")

# Filled from the profile by apply_profile(); empty until then.
KEEP_KW: list[str] = []       # loose prefilter: a paper with none of these and no library citation is not kept
STRONG: dict[str, float] = {}     # regex -> weight in the title; a quarter of it in the abstract
DOWN_TERMS: tuple[str, ...] = ()       # weights containing one of these count a quarter unless CONTEXT matches the text
CONTEXT = re.compile(r"$^")
PUBMED: list[str] = []
JOURNALS: dict[str, str] = {}     # ISSN -> short name
TOPIC = ""                        # one sentence for the model: what counts as on-topic


def apply_profile(p: dict) -> None:
    """Install a profile. Unknown keys are refused, so a typo cannot silently switch a rule off."""
    global KEEP_KW, STRONG, DOWN_TERMS, CONTEXT, PUBMED, JOURNALS, TOPIC, TIER_A, TIER_B
    known = {"topic", "keep_words", "title_weights", "downweight", "pubmed", "journals", "tiers", "_comment"}
    bad = set(p) - known
    if bad:
        raise SystemExit(f"unknown profile key(s): {sorted(bad)}")
    TOPIC = p.get("topic", "")
    KEEP_KW = [w.lower() for w in p.get("keep_words", [])]
    STRONG = {k: float(v) for k, v in p.get("title_weights", {}).items()}
    dw = p.get("downweight") or {}
    DOWN_TERMS = tuple(dw.get("terms", []))
    CONTEXT = re.compile(dw.get("unless", r"$^"))
    PUBMED = list(p.get("pubmed", []))
    JOURNALS = dict(p.get("journals", {}))
    TIER_A, TIER_B = (p.get("tiers") or [TIER_A, TIER_B])[:2]
    if not KEEP_KW and not STRONG:
        raise SystemExit("the profile has neither keep_words nor title_weights: nothing would ever be kept")


def load_profile(path: str | None) -> dict:
    p = Path(path or os.environ.get("LITTRACK_PROFILE") or EXAMPLE)
    if not p.is_file():
        raise SystemExit(f"no profile at {p}; copy {EXAMPLE.name} and edit it")
    return json.loads(p.read_text(encoding="utf-8"))


OVERLAP = {"biorxiv": 1, "crossref": 7, "pubmed": 7}
INITIAL = {"biorxiv": 7, "crossref": 30, "pubmed": 30}
EVERY_H = {"biorxiv": 0, "crossref": 20, "pubmed": 20}
CAP = 2000              # records per source and run; beyond it the source is partial and keeps its window
TIER_A, TIER_B = 8, 4
UA = {"User-Agent": "literature-tracker/2.0"}


# --- small helpers -----------------------------------------------------------------------------------
def now() -> dt.datetime:
    return dt.datetime.now()


def log(msg: str) -> None:
    line = f"{now().isoformat(timespec='seconds')}  {msg}"
    print(line, flush=True)
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "littrack.log").open("a") as fh:
        fh.write(line + "\n")


def plain(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"</?[A-Za-z][^>]*>", " ", s or ""))).strip()


def norm_doi(s: str) -> str:
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)\s*", "", (s or "").strip().lower())


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def author_key(family: str, given: str) -> str | None:
    g = re.split(r"[\s.-]+", fold(given).strip())[0]
    return f"{fold(family).strip()}|{g}" if family and len(g) >= 3 else None       # initials cannot identify anyone


def get(url: str, tries: int = 4, timeout: int = 60) -> bytes:
    for i in range(tries):
        try:
            with egress.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or i == tries - 1:
                raise
        except (urllib.error.URLError, OSError):
            if i == tries - 1:
                raise
        time.sleep(3 * 2 ** i)
    raise OSError("unreachable")


# --- store -------------------------------------------------------------------------------------------
def connect(path: Path | None = None) -> sqlite3.Connection:
    STATE.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path or STATE / "tracker.sqlite3", timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""
      create table if not exists papers(doi text primary key, title text, abstract text, date text, venue text, kind text,
        source text, first_seen text, refs text, authors text, score real, why text, lib_cites integer,
        verdict text default 'pending', verdict_by text, verdict_at text, reason text, attempts integer default 0);
      create table if not exists rejected(doi text primary key, title text, source text, date text, policy text);
      create table if not exists checkpoints(task text primary key, until text, at text);
      create table if not exists runs(at text, task text, since text, until text, status text, fetched integer, kept integer, detail text);
      create table if not exists meta(k text primary key, v text);""")
    return db


def policy() -> str:
    import hashlib
    return hashlib.sha256(repr((KEEP_KW, sorted(STRONG.items()))).encode()).hexdigest()[:12]


# --- ranking (deterministic, local) --------------------------------------------------------------------
def library() -> tuple[set[str], dict[str, int]]:
    """(DOIs of the Zotero library, author -> number of papers). Cached, so a busy Zotero does not blank it."""
    cache = STATE / "library-cache.json"
    try:
        from . import zotero_map as zm
        nodes = zm.read_library(Path(os.environ.get("LITTRACK_ZOTERO_DB") or Path(HOME) / "Zotero" / "zotero.sqlite"))["nodes"]
        au: dict[str, int] = {}
        for n in nodes:
            for a in n["authors"]:
                fam, _, giv = a.partition(", ")
                k = author_key(fam, giv)
                if k:
                    au[k] = au.get(k, 0) + 1
        out = {"dois": sorted({n["doi"] for n in nodes if n["doi"]}), "authors": au}
        cache.write_text(json.dumps(out))
    except (Exception, SystemExit) as e:
        if not cache.exists():
            log(f"library not read ({e}); ranking without it")
            return set(), {}
        out = json.loads(cache.read_text())
        log(f"library not read ({str(e)[:80]}); using the cached copy")
    return set(out["dois"]), out["authors"]


def rank(p: dict, dois: set[str], known: dict[str, int]) -> tuple[float, str, int]:
    title, abst, score, why = fold(p["title"]), fold(p.get("abstract") or ""), 0.0, []
    in_context = bool(CONTEXT.search(title + " " + abst))
    for rx, w in STRONG.items():
        if not in_context and any(r in rx for r in DOWN_TERMS):
            w = w / 4
        if re.search(rx, title):
            score += w; why.append(re.search(rx, title).group(0))
        elif re.search(rx, abst):
            score += w / 4
    score = min(score, 12)
    cites = len({r for r in p.get("refs") or [] if r in dois and r != p["doi"]})
    if cites:
        score += min(cites, 6) * 1.5; why.append(f"引用本库 {cites} 篇")
    au = [a for a in p.get("authors") or [] if known.get(a, 0) >= 3]
    if au:
        score += 2; why.append("本库常见作者 " + "、".join(a.split("|")[0].title() for a in au[:2]))
    return round(score, 1), "；".join(why[:6]), cites


def keep(p: dict, dois: set[str]) -> bool:
    hay = fold(p["title"] + " " + (p.get("abstract") or ""))
    return any(k in hay for k in KEEP_KW) or any(r in dois for r in p.get("refs") or [])


# --- sources: each returns (papers, status, detail) ------------------------------------------------------
def src_biorxiv(_arg: str, since: str, until: str):
    out, cursor, total = [], 0, None
    while True:
        try:
            d = json.loads(get(f"https://api.biorxiv.org/details/biorxiv/{since}/{until}/{cursor}"))
        except (OSError, ValueError) as e:
            return out, ("partial" if out else "failed"), f"{type(e).__name__}: {str(e)[:80]} at {cursor}"
        coll = d.get("collection", [])
        msg = (d.get("messages") or [{}])[0]
        if total is None:
            total = int(msg.get("total", 0) or 0)
            if not coll and "no posts" not in str(msg.get("status", "")).lower() and total == 0 and msg.get("status") not in ("ok", None):
                return out, "failed", f"unexpected answer: {str(msg)[:80]}"
        for it in coll:
            au = [author_key(*(a.split(",", 1) + [""])[:2]) for a in (it.get("authors") or "").split(";")]
            out.append({"doi": norm_doi(it.get("doi")), "title": plain(it.get("title")), "abstract": plain(it.get("abstract")),
                        "date": it.get("date"), "venue": "bioRxiv", "kind": "preprint", "refs": [], "authors": [a for a in au if a]})
        cursor += len(coll)
        if not coll or cursor >= total:
            break
        if cursor >= CAP:
            return out, "partial", f"reached {CAP} of {total}"
    return out, ("ok" if cursor >= (total or 0) else "partial"), f"{cursor} of {total}"


def parse_crossref(it: dict, name: str) -> dict | None:
    title = plain((it.get("title") or [""])[0])
    doi = norm_doi(it.get("DOI"))
    if not title or not doi or re.match(r"(correction|erratum|retraction|author correction|corrigendum|issue (information|editorial)|front cover|"
                                        r"cover (feature|picture|profile)|inside (front|back)|frontispiece|graphical abstract)", title, re.I):
        return None
    parts = ((it.get("published") or it.get("created") or {}).get("date-parts") or [[None]])[0]
    au = [author_key(a.get("family", ""), a.get("given", "")) for a in it.get("author") or []]
    return {"doi": doi, "title": title, "abstract": re.sub(r"^abstract\s+", "", plain(it.get("abstract")), flags=re.I),
            "date": "-".join(str(x) if i == 0 else f"{x:02d}" for i, x in enumerate(parts) if x), "venue": name, "kind": "article",
            "refs": sorted({norm_doi(r["DOI"]) for r in it.get("reference") or [] if r.get("DOI")}), "authors": [a for a in au if a]}


def src_crossref(issn: str, since: str, until: str):
    out, cursor, n, total = [], "*", 0, None
    while True:
        q = urllib.parse.urlencode({"filter": f"issn:{issn},from-created-date:{since},until-created-date:{until},type:journal-article",
                                    "rows": 100, "cursor": cursor, "select": "DOI,title,abstract,author,published,created,container-title,reference"})
        try:
            m = json.loads(get("https://api.crossref.org/works?" + q, timeout=90))["message"]
        except (OSError, ValueError, KeyError) as e:
            return out, ("partial" if out else "failed"), f"{type(e).__name__}: {str(e)[:80]}"
        items, total = m.get("items", []), m.get("total-results", 0)
        n += len(items)
        out += [p for p in (parse_crossref(i, JOURNALS.get(issn, issn)) for i in items) if p]
        nxt = m.get("next-cursor")
        if not items or n >= total or not nxt:
            break
        if n >= CAP:
            return out, "partial", f"reached {CAP} of {total}"
        cursor = nxt
        time.sleep(1.0)
    time.sleep(1.0)
    return out, ("ok" if n >= total else "partial"), f"{n} of {total}"


def src_pubmed(query: str, since: str, until: str):
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    com = {"db": "pubmed", "tool": "literature-tracker"}
    try:
        d = json.loads(get(base + "esearch.fcgi?" + urllib.parse.urlencode({**com, "term": query, "datetype": "edat",
                           "mindate": since.replace("-", "/"), "maxdate": until.replace("-", "/"), "retmode": "json", "retmax": 500})))["esearchresult"]
    except (OSError, ValueError, KeyError) as e:
        return [], "failed", f"{type(e).__name__}: {str(e)[:80]}"
    if d.get("ERROR"):
        return [], "failed", str(d["ERROR"])[:80]
    ids, total, out, noid = d.get("idlist", []), int(d.get("count", 0)), [], 0
    for i in range(0, len(ids), 100):
        time.sleep(0.5)
        try:
            tree = ET.fromstring(get(base + "efetch.fcgi?" + urllib.parse.urlencode({**com, "id": ",".join(ids[i:i + 100]), "retmode": "xml"}), timeout=90))
        except (OSError, ET.ParseError) as e:
            return out, "partial", f"fetch: {type(e).__name__}"
        for a in tree.findall("PubmedArticle"):
            doi = next((x.text for x in a.findall("PubmedData/ArticleIdList/ArticleId") if x.get("IdType") == "doi"), None)
            t = a.find(".//ArticleTitle")
            if not doi or t is None:
                noid += 1
                continue
            au = [author_key(x.findtext("LastName", ""), x.findtext("ForeName", "")) for x in a.findall(".//AuthorList/Author")]
            out.append({"doi": norm_doi(doi), "title": plain("".join(t.itertext())), "refs": [], "kind": "article",
                        "abstract": plain(" ".join("".join(x.itertext()) for x in a.findall(".//Abstract/AbstractText"))),
                        "date": "-".join(x for x in (a.findtext(".//PubDate/Year"), a.findtext(".//PubDate/Month")) if x),
                        "venue": a.findtext(".//Journal/ISOAbbreviation", ""), "authors": [x for x in au if x]})
    return out, ("ok" if total <= len(ids) else "partial"), f"{len(ids)} of {total}" + (f", {noid} without a DOI not stored" if noid else "")


SOURCES = {"biorxiv": src_biorxiv, "crossref": src_crossref, "pubmed": src_pubmed}


def tasks() -> list[tuple[str, str]]:
    return [("biorxiv", "all")] + [("crossref", i) for i in JOURNALS] + [("pubmed", q) for q in PUBMED]


def window(db, name: str, arg: str, today: dt.date) -> tuple[str, str]:
    row = db.execute("select until from checkpoints where task=?", (f"{name}:{arg}",)).fetchone()
    base = dt.date.fromisoformat(row["until"]) - dt.timedelta(days=OVERLAP[name]) if row else today - dt.timedelta(days=INITIAL[name])
    return base.isoformat(), today.isoformat()


def due(db, name: str, arg: str, at: dt.datetime) -> bool:
    """Not again within EVERY_H of the last COMPLETE pass; a failed or partial source is retried, at most every 3 h."""
    if not EVERY_H[name]:
        return True
    r = db.execute("select at,status from runs where task=? order by at desc limit 1", (f"{name}:{arg}",)).fetchone()
    if r is None:
        return True
    h = (at - dt.datetime.fromisoformat(r["at"])).total_seconds() / 3600
    return h >= (EVERY_H[name] if r["status"] == "ok" else 3)


def store(db, p: dict, source: str, dois: set[str], known: dict[str, int], at: str) -> str:
    """'new', 'known', 'library' (already held) or 'rejected'. Fills gaps of a known paper, never blanks a field."""
    if not p["doi"] or p["doi"] in dois:
        return "library"
    old = db.execute("select * from papers where doi=?", (p["doi"],)).fetchone()
    if old:
        m = {"doi": p["doi"], "title": old["title"] or p["title"], "abstract": old["abstract"] or p.get("abstract") or "",
             "refs": json.loads(old["refs"] or "[]") or p.get("refs") or [], "authors": json.loads(old["authors"] or "[]") or p.get("authors") or []}
        s, why, c = rank(m, dois, known)
        db.execute("update papers set title=?,abstract=?,refs=?,authors=?,score=?,why=?,lib_cites=?,venue=coalesce(nullif(venue,''),?),"
                   "date=coalesce(nullif(date,''),?) where doi=?", (m["title"], m["abstract"], json.dumps(m["refs"]), json.dumps(m["authors"]),
                   s, why, c, p.get("venue"), p.get("date"), p["doi"]))
        return "known"
    if not keep(p, dois):
        db.execute("insert or replace into rejected values(?,?,?,?,?)", (p["doi"], p["title"], source, at[:10], policy()))
        return "rejected"
    s, why, c = rank(p, dois, known)
    db.execute("delete from rejected where doi=?", (p["doi"],))
    db.execute("insert into papers(doi,title,abstract,date,venue,kind,source,first_seen,refs,authors,score,why,lib_cites) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (p["doi"], p["title"], p.get("abstract") or "", p.get("date"), p.get("venue"), p.get("kind"), source, at,
                json.dumps(p.get("refs") or []), json.dumps(p.get("authors") or []), s, why, c))
    return "new"


def harvest(db, dois, known, at: dt.datetime, force=False, only=None) -> None:
    for name, arg in tasks():
        if only and name not in only:
            continue
        if not force and not due(db, name, arg, at):
            continue
        since, until = window(db, name, arg, at.date())
        try:
            got, status, detail = SOURCES[name](arg, since, until)
        except Exception as e:                                     # a broken source is recorded, not swallowed
            got, status, detail = [], "failed", f"{type(e).__name__}: {str(e)[:100]}"
        c: dict[str, int] = {}
        for p in got:
            k = store(db, p, f"{name}:{arg}", dois, known, at.isoformat(timespec="seconds"))
            c[k] = c.get(k, 0) + 1
        db.execute("insert into runs values(?,?,?,?,?,?,?,?)", (at.isoformat(timespec="seconds"), f"{name}:{arg}", since, until, status,
                                                              len(got), c.get("new", 0), detail))
        if status == "ok":
            db.execute("insert or replace into checkpoints values(?,?,?)", (f"{name}:{arg}", until, at.isoformat(timespec="seconds")))
        db.commit()
        label = JOURNALS.get(arg, arg)[:40]
        if status != "ok" or c.get("new"):
            log(f"{name} {label}: {status}, {len(got)} fetched, {c.get('new', 0)} new ({detail})")


# --- relevance model (optional, any OpenAI-compatible chat endpoint) -------------------------------------------
LOCAL_URL = os.environ.get("LITTRACK_MODEL_URL", "")            # e.g. http://localhost:11434/v1/chat/completions
LOCAL_MODEL = os.environ.get("LITTRACK_MODEL", "")
# Hosts other than loopback that may receive titles and abstracts, comma-separated exact names (e.g. a GPU box
# on your LAN). Empty = loopback only.
EXTRA_HOSTS = os.environ.get("LITTRACK_MODEL_HOSTS", "")


class ModelEndpointRefused(RuntimeError):
    """The model URL points somewhere not allowed. Deliberately not an OSError / ValueError, so ask() and
    gate_models() cannot swallow it as "no answer" / "not reachable"."""


def model_endpoint_problem(url: str, extra: str | None = None) -> str | None:
    """None if `url` may receive paper titles and abstracts, else the reason.

    The model call does not go through egress.urlopen (its host is yours, not a metadata service), so it has
    its own gate: http(s) only, host loopback or named in $LITTRACK_MODEL_HOSTS."""
    try:
        u = urllib.parse.urlparse(url.strip())
        host = (u.hostname or "").lower()
    except ValueError:
        return f"unparseable model URL {url!r}"
    if u.scheme not in ("http", "https"):
        return f"model URL scheme {u.scheme!r} is not http(s)"
    if not host:
        return f"model URL {url!r} has no host"
    if host == "localhost":
        return None
    try:
        if ipaddress.ip_address(host).is_loopback:
            return None
    except ValueError:
        pass
    allowed = {h.strip().lower() for h in (EXTRA_HOSTS if extra is None else extra).split(",") if h.strip()}
    if host in allowed:
        return None
    return (f"model host {host!r} is not loopback and not listed in LITTRACK_MODEL_HOSTS; "
            f"add it there if you mean to send titles and abstracts to it")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ModelEndpointRefused(f"model endpoint redirected ({code}) to {newurl!r}; not followed")


def model_open(req, timeout: float):
    """urlopen for the model endpoint only: host checked on every call, redirects refused."""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    bad = model_endpoint_problem(url)
    if bad:
        raise ModelEndpointRefused(bad)
    return urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout)


def gate_models() -> list[str] | None:
    """Models the endpoint serves, or None when none is configured or it does not answer."""
    if not LOCAL_URL:
        return None
    try:
        with model_open(LOCAL_URL.rsplit("/chat/completions", 1)[0] + "/models", timeout=4) as r:
            return [m.get("id") for m in json.load(r).get("data", []) if m.get("id")]
    except (OSError, ValueError):
        return None


def ask(title: str, abstract: str, model: str) -> tuple[str | None, str]:
    """('relevant' | 'not' | None, reason). None = no usable answer; the caller keeps the paper pending."""
    instr = (f"You are a strict relevance filter for a literature tracker locked to ONE topic: {TOPIC}\nIs the paper below ON-TOPIC? Answer on the FIRST line exactly 'RELEVANT' or 'NOT', "
             "then one short line of why. When genuinely unsure, answer RELEVANT (false positives are cheap; a missed paper is not).\n\n"
             f"TITLE: {title}\nABSTRACT: {(abstract or '(not available)')[:2000]}")
    req = urllib.request.Request(LOCAL_URL, headers={"Content-Type": "application/json"}, data=json.dumps(
        {"model": model, "stream": False, "temperature": 0.1, "max_tokens": 200, "messages": [{"role": "user", "content": instr}]}).encode())
    try:
        with model_open(req, timeout=90) as r:
            out = (json.load(r).get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
    except (OSError, ValueError) as e:
        return None, f"no answer: {str(e)[:80]}"
    return parse_verdict(out)


def parse_verdict(out: str) -> tuple[str | None, str]:
    if not out:
        return None, "empty answer"
    lines = out.splitlines()
    first = re.sub(r"[^A-Z ]", "", lines[0].upper()).strip()
    reason = " ".join(lines[1:]).strip()[:240]
    if re.match(r"(NOT\b|IRRELEVANT|OFF)", first):
        return "not", reason
    if first.startswith("RELEVANT") or first.startswith("ON TOPIC") or first.startswith("ONTOPIC"):
        return "relevant", reason
    return None, f"unreadable answer: {lines[0][:80]}"


def judge(db, cap: int, at: dt.datetime, models=gate_models, asker=ask) -> str:
    wait = db.execute("select count(*) from papers where verdict='pending'").fetchone()[0]
    if not wait:
        return "nothing waiting"
    bad = model_endpoint_problem(LOCAL_URL) if LOCAL_URL else None
    if bad:                                    # checked before any request: no title or abstract leaves
        return f"refused: {bad}; {wait} waiting"
    names = models()
    if names is None:
        return f"model endpoint not configured or not reachable; {wait} waiting"
    if not names:
        return f"model endpoint serves no model; {wait} waiting"
    model = LOCAL_MODEL if LOCAL_MODEL in names else names[0]
    n = miss = 0
    for r in db.execute("select doi,title,abstract from papers where verdict='pending' order by attempts, score desc, first_seen desc limit ?", (cap,)).fetchall():
        v, why = asker(r["title"], r["abstract"], model)
        if v is None:
            miss += 1
            db.execute("update papers set attempts=attempts+1, reason=? where doi=?", (why, r["doi"]))
            if miss >= 3 and n == 0:
                db.commit()
                return f"model {model} gave no usable answer 3 times; {wait} waiting"
        else:
            n += 1
            db.execute("update papers set verdict=?, verdict_by=?, verdict_at=?, reason=?, attempts=attempts+1 where doi=?",
                       (v, f"local:{model}", at.isoformat(timespec="seconds"), why, r["doi"]))
        db.commit()
    return f"{n} judged by {model}, {miss} without an answer, {wait - n} waiting"


# --- output --------------------------------------------------------------------------------------------------
def tier(s: float) -> str:
    return "A" if s >= TIER_A else "B" if s >= TIER_B else "C"


def coverage(db, at: dt.datetime) -> list[dict]:
    out = []
    for name, arg in tasks():
        k = f"{name}:{arg}"
        last = db.execute("select * from runs where task=? order by at desc limit 1", (k,)).fetchone()
        cp = db.execute("select at,until from checkpoints where task=?", (k,)).fetchone()
        age = (at - dt.datetime.fromisoformat(cp["at"])).total_seconds() / 3600 if cp else None
        out.append({"task": k, "name": name, "label": JOURNALS.get(arg, arg), "status": last["status"] if last else "never", "detail": last["detail"] if last else "",
                    "ok_age_h": age, "fresh": age is not None and age <= 30})
    return out


VERDICT = {"relevant": "相关", "not": "不相关", "pending": "未判"}


def report(db, at: dt.datetime, gate: str) -> Path:
    cov, day = coverage(db, at), at.date().isoformat()
    rows = [dict(r) for r in db.execute("select * from papers where substr(first_seen,1,10)=? and verdict!='not' order by score desc, date desc", (day,))]
    stale = [c for c in cov if not c["fresh"]]
    first = db.execute("select min(substr(at,1,10)) from runs").fetchone()[0] == day
    hidden = db.execute("select count(*) from papers where substr(first_seen,1,10)=? and verdict='not'", (day,)).fetchone()[0]
    head = [f"# 新文献 {day}", "", f"今日新增 {len(rows)} 篇" + ("（首次运行，含 30 天回溯）" if first else "") + f"，另有 {hidden} 篇模型判为不相关未列。",
            "检索完整：30 小时内所有来源都完整取过。" if not stale else
            f"**检索不完整**：{len(stale)}/{len(cov)} 个来源在 30 小时内没有完整取过，不能理解为它们没有新文献：" + "、".join(f"{c['label']}（{c['status']}）" for c in stale[:12]) + ("…" if len(stale) > 12 else ""),
            f"模型判定：{gate}。", "",
            "分数由题名与摘要的主题词、引用本库论文数、常见作者算出；「未判」表示模型还没看过。分数不代表论文质量。", ""]
    md, hl = list(head), ["<h1>" + html.escape(head[0][2:]) + "</h1>"] + [f"<p>{html.escape(x).replace('**', '')}</p>" for x in head[2:6] if x]
    for t, name in (("A", "A 优先看"), ("B", "B 可看"), ("C", "C 其余")):
        part = [r for r in rows if tier(r["score"]) == t]
        md += [f"## {name}（{len(part)}）", ""]
        hl += [f"<h2>{name}（{len(part)}）</h2>", "<table>"]
        for r in (part if t != "C" else part[:60]):
            base = "" if r["abstract"] else "；仅题名"
            md.append(f"- **{r['score']}** [{r['title']}](https://doi.org/{r['doi']}) · {r['venue']} {r['date']} · {VERDICT[r['verdict']]} · {r['why'] or '主题词在摘要中'}{base}")
            hl.append(f"<tr><td class=n>{r['score']}</td><td><a href=\"https://doi.org/{html.escape(r['doi'])}\">{html.escape(r['title'])}</a><br><small>"
                      f"{html.escape(r['venue'] or '')} {r['date'] or ''} · {html.escape(r['why'] or '主题词在摘要中')}{base}</small></td><td><small>{VERDICT[r['verdict']]}</small></td></tr>")
        if t == "C" and len(part) > 60:
            md.append(f"- 另有 {len(part) - 60} 篇未列出")
            hl.append(f"<tr><td></td><td>另有 {len(part) - 60} 篇未列出</td><td></td></tr>")
        hl.append("</table>"); md.append("")
    md += ["## 来源状态", "", "| 来源 | 最近一次 | 距上次完整 | 说明 |", "|---|---|---|---|"]
    md += [f"| {c['label'][:50]} | {c['status']} | {'—' if c['ok_age_h'] is None else format(c['ok_age_h'], '.0f') + ' h'} | {c['detail']} |" for c in cov]
    d = STATE / "daily"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{day}.md").write_text("\n".join(md) + "\n")
    css = ("body{max-width:960px;margin:1.5rem auto;padding:0 16px;font:15px/1.55 -apple-system,'PingFang SC',sans-serif;color:#0b0b0b;background:#fcfcfb}"
           "table{border-collapse:collapse;width:100%}td{border-bottom:1px solid #dcdbd5;padding:6px 8px;vertical-align:top}.n{text-align:right;font-variant-numeric:tabular-nums}"
           "small{color:#52514e}a{color:#256abf}@media(prefers-color-scheme:dark){body{color:#f0efec;background:#1a1a19}small{color:#c3c2b7}a{color:#6da7ec}td{border-color:#34342f}}")
    (STATE / "latest.html").write_text(f"<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content='width=device-width'><title>新文献 {day}</title><style>{css}</style>"
                                       + "\n".join(hl) + "</html>")
    return d / f"{day}.md"


def counters(db, at: dt.datetime, gate: str) -> dict:
    cov = coverage(db, at)
    one = lambda s: db.execute(s).fetchone()[0]
    ages = [c["ok_age_h"] for c in cov]
    c = {"at": at.isoformat(timespec="seconds"), "papers": one("select count(*) from papers"),
         "judged": one("select count(*) from papers where verdict!='pending'"), "pending": one("select count(*) from papers where verdict='pending'"),
         "last_verdict": one("select max(verdict_at) from papers"), "ok_passes": one("select count(*) from runs where status='ok'"),
         "last_verdict_epoch": int(dt.datetime.fromisoformat(v).timestamp()) if (v := one("select max(verdict_at) from papers")) else 0,
         "gate": gate, "sources": len(cov),
         "stale_sources": sum(not x["fresh"] for x in cov), "dead_sources": sum(a is None or a > 72 for a in ages),
         "last_ok_epoch": int(dt.datetime.fromisoformat(r).timestamp()) if (r := one("select max(at) from checkpoints")) else 0,
         "newest_report": max((p.stem for p in (STATE / "daily").glob("*.md")), default="")}
    tmp = STATE / "counters.json.tmp"
    tmp.write_text(json.dumps(c, ensure_ascii=False, indent=1))
    tmp.replace(STATE / "counters.json")
    return c


# --- selftest ------------------------------------------------------------------------------------------------
def selftest() -> int:
    import tempfile
    global STATE, SOURCES, JOURNALS, PUBMED, KEEP_KW, STRONG, DOWN_TERMS, CONTEXT
    n = ok = 0

    def t(name, cond):
        nonlocal n, ok
        n += 1; ok += bool(cond)
        print(("[ok]   " if cond else "[FAIL] ") + name)
    keepers = (STATE, SOURCES, JOURNALS, PUBMED, KEEP_KW, STRONG, DOWN_TERMS, CONTEXT)
    STATE = Path(tempfile.mkdtemp())
    apply_profile({"topic": "test", "keep_words": ["lactamase", "efflux"], "title_weights": {"lactamase": 6, "efflux": 4, "clinical isolate": 2},
                   "downweight": {"terms": ["efflux"], "unless": "bacteri"}, "journals": {"1111-1111": "J Test"}, "pubmed": []})
    A = dt.datetime.combine(dt.date.today() - dt.timedelta(days=30), dt.time(9, 0))
    H = lambda h: A + dt.timedelta(hours=h)
    P = lambda d, title="A beta-lactamase variant in clinical isolates", **k: {"doi": d, "title": title, "abstract": "", "date": (A - dt.timedelta(days=2)).date().isoformat(), "venue": "J Test", "kind": "article", "refs": [], "authors": [], **k}
    ans = {"biorxiv": ([], "ok", ""), "crossref": ([P("10.1/a")], "ok", "1 of 1")}
    asked = []
    SOURCES = {k: (lambda arg, s, u, k=k: (asked.append((k, s, u)), ans[k])[1]) for k in ("biorxiv", "crossref", "pubmed")}
    db = connect(STATE / "t.sqlite3")
    cp = lambda k="crossref:1111-1111": (db.execute("select until from checkpoints where task=?", (k,)).fetchone() or [None])[0]
    V = lambda d: db.execute("select verdict from papers where doi=?", (d,)).fetchone()[0]
    # 1. an unanswered gate must not lose the paper
    harvest(db, set(), {}, A)
    t("a paper is stored as pending", V("10.1/a") == "pending")
    g = judge(db, 10, A, models=lambda: None, asker=lambda *x: (_ for _ in ()).throw(AssertionError("asked")))
    t("model down: nothing asked, paper still pending", "not reachable" in g and V("10.1/a") == "pending")
    judge(db, 10, A, models=lambda: ["m"], asker=lambda *x: (None, "timeout"))
    t("no answer: still pending, attempt counted", V("10.1/a") == "pending" and db.execute("select attempts from papers").fetchone()[0] == 1)
    harvest(db, set(), {}, H(1), force=True)
    judge(db, 10, H(1), models=lambda: ["m"], asker=lambda *x: ("relevant", "why"))
    t("asked again later and judged", V("10.1/a") == "relevant")
    harvest(db, set(), {}, H(2), force=True)
    t("seeing it again does not reset the verdict", V("10.1/a") == "relevant")
    # 2. checkpoints
    before = cp()
    ans["crossref"] = ([], "failed", "boom")
    harvest(db, set(), {}, A + dt.timedelta(days=3), force=True)
    t("a failed source keeps its checkpoint", cp() == before)
    ans["crossref"] = ([P("10.1/b")], "partial", "cap")
    harvest(db, set(), {}, A + dt.timedelta(days=4), force=True)
    t("a partial source keeps its checkpoint but its papers are stored", cp() == before and V("10.1/b") == "pending")
    ans["crossref"] = ([], "ok", "")
    asked.clear(); harvest(db, set(), {}, A + dt.timedelta(days=5), force=True)
    t("the next window starts at the old checkpoint minus the overlap", [x for x in asked if x[0] == "crossref"][0][1] == (A - dt.timedelta(days=OVERLAP["crossref"])).date().isoformat())
    t("a complete source moves its checkpoint", cp() == (A + dt.timedelta(days=5)).date().isoformat())
    SOURCES["crossref"] = lambda *a: (_ for _ in ()).throw(RuntimeError("parser broke"))
    harvest(db, set(), {}, A + dt.timedelta(days=6), force=True)
    r = db.execute("select status,detail from runs where task like 'crossref%' order by at desc limit 1").fetchone()
    t("an exception in a source is recorded as failed", r["status"] == "failed" and "parser broke" in r["detail"] and cp() == (A + dt.timedelta(days=5)).date().isoformat())
    # 3. schedule
    SOURCES["crossref"] = lambda arg, s, u: (asked.append(("crossref", s, u)), ([], "ok", ""))[1]
    D = A + dt.timedelta(days=7)
    harvest(db, set(), {}, D, force=True); asked.clear(); harvest(db, set(), {}, D + dt.timedelta(hours=5))
    t("a complete journal pass is not repeated within the day", not [x for x in asked if x[0] == "crossref"])
    SOURCES["crossref"] = lambda arg, s, u: (asked.append(("crossref", s, u)), ([], "failed", "x"))[1]
    harvest(db, set(), {}, D + dt.timedelta(hours=21)); asked.clear()
    harvest(db, set(), {}, D + dt.timedelta(hours=22)); early = len([x for x in asked if x[0] == "crossref"])
    harvest(db, set(), {}, D + dt.timedelta(hours=25))
    t("a failed journal is retried after 3 h, not every hour", early == 0 and len([x for x in asked if x[0] == "crossref"]) == 1)
    # 4. report honesty
    ans["biorxiv"] = ([], "failed", "x")
    E = D + dt.timedelta(days=5)          # past the 72 h after which a source counts as dead
    harvest(db, set(), {}, E, force=True)
    txt = report(db, E, "model endpoint not reachable").read_text()
    t("failed sources are reported as incomplete, not as zero", "检索不完整" in txt and "J Test（failed）" in txt)
    k = counters(db, E, "x")
    t("counters: stale and dead sources are counted", k["stale_sources"] == 2 and k["dead_sources"] == 2)
    SOURCES["crossref"] = lambda *a: ([P("10.1/c", refs=["10.9/lib1", "10.9/lib2"])], "ok", ""); ans["biorxiv"] = ([], "ok", "")
    F = E + dt.timedelta(hours=4)
    harvest(db, {"10.9/lib1", "10.9/lib2"}, {}, F, force=True)
    txt = report(db, F, "g").read_text()
    t("complete coverage says so; library citations are explained", "检索完整" in txt and "引用本库 2 篇" in txt)
    k2 = counters(db, F, "g")
    t("counters: judged counts verdicts, not papers seen", k2["judged"] == 1 and k2["papers"] == 3 and k2["pending"] == 2)
    # 5. ranking and filter
    t("a paper already in the library is not listed", store(db, P("10.9/lib1"), "s", {"10.9/lib1"}, {}, "x") == "library")
    t("off-topic is rejected but remembered", store(db, P("10.1/off", "Glacier retreat in the Alps"), "s", set(), {}, A.isoformat()) == "rejected"
      and db.execute("select 1 from rejected where doi='10.1/off'").fetchone())
    t("off-topic title citing the library is kept", store(db, P("10.1/cites", "An unusual title", refs=["10.9/z"]), "s", {"10.9/z"}, {}, A.isoformat()) == "new")
    s0, s1 = rank(P("d"), set(), {})[0], rank(P("d", refs=["10.9/z"]), {"10.9/z"}, {})[0]
    t("citing the library raises the rank", s1 > s0)
    t("a paper does not count as citing itself", rank(P("10.9/z", refs=["10.9/z"]), {"10.9/z"}, {})[2] == 0)
    t("a down-weighted word counts less outside its context", rank(P("d", "Efflux of water from plant roots"), set(), {})[0]
      < rank(P("d", "Efflux pumps in bacteria"), set(), {})[0])
    t("initials are not an author identity", author_key("Wang", "Y.") is None and author_key("Okafor", "Chidi") == "okafor|chidi")
    t("a gap is filled, a field is never blanked", (store(db, P("10.1/a", abstract="now here"), "s", set(), {}, "x"),
      store(db, P("10.1/a", abstract=""), "s", set(), {}, "x"), db.execute("select abstract from papers where doi='10.1/a'").fetchone()[0])[2] == "now here")
    # 6. parsing
    t("verdicts parse", [parse_verdict(x)[0] for x in ("RELEVANT\nyes", "NOT\nno", "**RELEVANT**", "Not relevant: glaciers", "IRRELEVANT", "", "I think so")]
      == ["relevant", "not", "relevant", "not", "not", None, None])
    t("corrections and covers are dropped", parse_crossref({"DOI": "10.1/x", "title": ["Correction to X"]}, "J") is None
      and parse_crossref({"DOI": "10.1/x", "title": ["Front Cover: X"]}, "J") is None)
    cj = parse_crossref({"DOI": "10.1/X", "title": ["A <i>B</i> &amp; C"], "abstract": "<jats:title>Abstract</jats:title><jats:p>Hi</jats:p>", "published": {"date-parts": [[2026, 1]]},
                         "author": [{"family": "Okafor", "given": "Chidi"}], "reference": [{"DOI": "10.2/Y"}, {}]}, "J")
    t("crossref record parses", cj["doi"] == "10.1/x" and cj["title"] == "A B & C" and cj["abstract"] == "Hi" and cj["refs"] == ["10.2/y"] and cj["date"] == "2026-01")
    t("every journal and query is a task", len(tasks()) == 1 + len(JOURNALS) + len(PUBMED))
    try:
        apply_profile({"keep_words": ["x"], "titel_weights": {}})
        t("a misspelt profile key is refused", False)
    except SystemExit:
        t("a misspelt profile key is refused", True)
    apply_profile(load_profile(str(EXAMPLE)))
    t("the bundled example profile loads", bool(JOURNALS) and bool(KEEP_KW))
    STATE, SOURCES, JOURNALS, PUBMED, KEEP_KW, STRONG, DOWN_TERMS, CONTEXT = keepers
    print(f"{ok}/{n} passed")
    return 0 if ok == n else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m artifactaudit.littrack", description=__doc__.split("\n")[0])
    ap.add_argument("--profile", help="profile JSON (default: $LITTRACK_PROFILE, else the bundled example)")
    ap.add_argument("--all", action="store_true"); ap.add_argument("--report", action="store_true")
    ap.add_argument("--status", action="store_true"); ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--only", nargs="+", choices=sorted(SOURCES)); ap.add_argument("--no-gate", action="store_true")
    ap.add_argument("--cap", type=int, default=40, help="papers to put to the model in this pass")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    apply_profile(load_profile(a.profile))
    STATE.mkdir(parents=True, exist_ok=True)
    lock = (STATE / ".lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another pass is running; nothing done")
        return 0
    db, at = connect(), now()
    if a.status:
        print(json.dumps(counters(db, at, "not asked"), ensure_ascii=False, indent=1)); return 0
    dois, known = library()
    if not a.report:
        log("=== start ===")
        harvest(db, dois, known, at, force=a.all, only=a.only)
    gate = "本次没有问模型" if a.no_gate or a.report else judge(db, a.cap, at)
    p = report(db, at, gate)
    c = counters(db, at, gate)
    log(f"gate: {gate} | papers {c['papers']}, judged {c['judged']}, pending {c['pending']} | stale sources {c['stale_sources']}/{c['sources']} | {p.name}")
    log("=== end ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
