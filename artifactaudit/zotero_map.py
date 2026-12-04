#!/usr/bin/env python3
"""zotero_map — one offline HTML page that shows how the papers in a Zotero library relate.

Zotero's relation table usually holds merge history rather than citations, so a map built from it alone shows
no citation edges and reports nothing wrong. Citation edges are therefore read from the full text Zotero has
already indexed (`storage/<key>/.zotero-ft-cache`), matched against papers that are themselves in the library:

  doi    the cited paper's DOI occurs in the text
  volpg  its volume + first page occur together, with its year within 60 characters and its first author's
         surname within the preceding 400 (reference lists that print no DOI)

A paper with no usable full text can be cited but cannot cite. It is marked `ft: false` so the page never
presents "we could not look" as "this paper is isolated". Two things look like full text and are not: an
attachment that is another paper, and a correction notice or abstract page. The first is dropped and
reported, the second is too short to count.

Everything is local and read-only: the database is copied (with its -wal file) before it is opened, Zotero is
never written, no network. `--crossref` is opt-in: it sends library DOIs (nothing else) to api.crossref.org,
through `artifactaudit.egress`, and adds the reference lists that come back; replies are cached next to the
output. The page's user interface is Chinese.

  python -m artifactaudit.zotero_map [--db ~/Zotero/zotero.sqlite] [--out zotero-visualizer.html] [--notes DIR]
  python -m artifactaudit.zotero_map --collection NAME   # one collection and its children
  python -m artifactaudit.zotero_map --json FILE         # also write the extracted records
  python -m artifactaudit.zotero_map --selftest
"""
from __future__ import annotations

import argparse
import contextlib
import difflib
import datetime as dt
import html
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

TEMPLATE = Path(__file__).resolve().with_name("zotero_map_template.html")
OUT = Path("zotero-visualizer.html")
NOTES = Path(os.environ.get("ARTIFACTAUDIT_NOTES", "zotero-notes"))          # see artifactaudit.zotero_note
INVIS = re.compile("[\u00ad\u200b-\u200d\u2060\ufeff]")
SKIP = {"attachment", "note", "annotation"}
MIN_TEXT = 6000     # characters; shorter "full texts" are usually corrections or abstract pages


def strip_tags(s: str) -> str:
    return html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", s or "")).strip()


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def year_of(s: str) -> int | None:
    m = re.search(r"(?<!\d)(1[89]\d\d|20\d\d)(?!\d)", s or "")
    return int(m.group(1)) if m else None


def norm_doi(s: str) -> str:
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)\s*", "", (s or "").strip().lower())


def prep(text: str) -> tuple[str, str]:
    """(line breaks as spaces, line breaks removed) after dropping invisible soft wraps."""
    t = INVIS.sub("", text)
    t = re.sub(r"[\u2010-\u2015\u2212]", "-", fold(t))
    return re.sub(r"\s+", " ", t), re.sub(r"\s*\n\s*", "", t)


def cites(a: str, b: str, p: dict) -> str | None:
    """Route by which a text (prepared as a, b) cites paper p, or None."""
    if p["doi"]:
        rx = re.compile(re.escape(p["doi"]) + r"(?![a-z0-9])")
        if p["doi"] in a and rx.search(a) or p["doi"] in b and rx.search(b):
            return "doi"
    vol, pg, y, s = p["vol"], p["page"], p["year"], p["surname"]
    if vol and len(pg) >= 3 and y and len(s) >= 2 and pg in a:
        rx = re.compile(r"(?<![\w.])" + re.escape(vol) + r"(?:\s*\(\d+[^)]*\))?[\s,:;.]{1,6}(?:pp?\.?\s*)?"
                        + re.escape(pg) + r"(?!\w)")
        for m in rx.finditer(a):
            if s in a[max(0, m.start() - 400):m.end()] and str(y) in a[max(0, m.start() - 60):m.end() + 40]:
                return "volpg"
    return None


def squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(s))


def same_title(a: str, b: str) -> bool:
    x, y = squash(a), squash(b)
    return x[:25] == y[:25] or difflib.SequenceMatcher(None, x, y).ratio() > 0.6


def drop_foreign(nodes: list[dict]) -> list[tuple[str, int]]:
    """Remove attachments that are other papers. An attachment is its item's own when the item's DOI or title is
    in its opening text. One that is not, and opens with another library paper's title, is foreign; an item
    with a foreign attachment loses every attachment that is not its own."""
    titles = [(n, squash(n["title"])) for n in nodes]
    out = []
    for n, t in titles:
        rest, foreign = [], False
        for f in n["_ft"]:
            raw = f.read_text(errors="ignore")[:8000]
            a, b = prep(raw)
            q = squash(raw)
            if n["doi"] and (n["doi"] in a or n["doi"] in b) or len(t) > 15 and t[:40] in q:
                continue
            rest.append(f)
            head = squash(raw[:3000])
            foreign |= any(m is not n and len(u) > 25 and u[:60] in head for m, u in titles)
        if foreign:
            n["_ft"] = [f for f in n["_ft"] if f not in rest]
            out.append((n["doi"] or n["title"][:60], len(rest)))
    return out


@contextlib.contextmanager
def open_copy(db: Path):
    """A connection to a private copy. In WAL mode the main file alone is an old snapshot, so the
    -wal file is copied with it and replayed in the copy. A write during the copy is detected, not assumed away."""
    jour, wal = db.with_name(db.name + "-journal"), db.with_name(db.name + "-wal")
    if jour.exists() and jour.stat().st_size and any(jour.open("rb").read(8)):
        raise SystemExit("Zotero is in the middle of a write (hot journal). Wait a few seconds and run again.")
    stamp = lambda: [(f.stat().st_mtime_ns, f.stat().st_size) for f in (db, wal) if f.exists()]
    tmp, con = Path(tempfile.mkdtemp(prefix="zmap-")), None
    try:
        before = stamp()
        shutil.copy2(db, tmp / "z.sqlite")
        if wal.exists():
            shutil.copy2(wal, tmp / "z.sqlite-wal")
        if stamp() != before:
            raise SystemExit("Zotero wrote while the copy was being made. Run again.")
        con = sqlite3.connect(tmp / "z.sqlite")
        yield con
    finally:
        if con is not None:
            con.close()
        shutil.rmtree(tmp, ignore_errors=True)


def read_library(db: Path, collection: str | None = None) -> dict:
    with open_copy(db) as con:
        q = lambda s, *a: con.execute(s, a).fetchall()
        deleted = {r[0] for r in q("select itemID from deletedItems")}
        cname = {c: (n, p) for c, n, p in q("select collectionID, collectionName, parentCollectionID from collections")}

        def path(c):
            parts, guard = [], 0
            while c in cname and guard < 20:
                parts.append(cname[c][0]); c = cname[c][1]; guard += 1
            return " / ".join(reversed(parts))
        item_coll, item_tag = defaultdict(list), defaultdict(list)
        for c, i in q("select collectionID, itemID from collectionItems"):
            item_coll[i].append(path(c))
        for i, n, ty in q("select itemID, name, type from itemTags join tags using(tagID)"):
            item_tag[i].append(n)
        ft = defaultdict(list)
        for p, k in q("select a.parentItemID, i.key from itemAttachments a join items i using(itemID)"):
            f = db.parent / "storage" / k / ".zotero-ft-cache"
            if p and f.exists():
                ft[p].append(f)
        items = []
        for i, key, ty in q("select itemID, key, typeName from items join itemTypes using(itemTypeID)"):
            if i in deleted or ty in SKIP:
                continue
            f = dict(q("select f.fieldName, v.value from itemData d join fields f using(fieldID) "
                       "join itemDataValues v using(valueID) where d.itemID=?", i))
            cr = q("select lastName, firstName from itemCreators join creators using(creatorID) "
                   "where itemID=? order by orderIndex", i)
            if not f.get("title"):
                continue
            items.append({"key": key, "type": ty, "title": strip_tags(f["title"]), "doi": norm_doi(f.get("DOI", "")),
                          "year": year_of(f.get("date", "")), "journal": strip_tags(f.get("publicationTitle", "")),
                          "vol": fold(f.get("volume", "")).strip(),
                          "page": re.split(r"[-\u2010-\u2015]", f.get("pages", "") or "")[0].strip().lower(),
                          "abstract": strip_tags(f.get("abstractNote", "")), "url": f.get("url", ""),
                          "authors": [f"{(a or '').strip()}, {(b or '').strip()}".strip(", ") for a, b in cr],
                          "surname": fold(cr[0][0] or "").strip() if cr else "",
                          "tags": sorted(set(item_tag[i])), "collections": sorted(set(item_coll[i])), "_ft": ft.get(i, [])})
    n_items = len(items)
    # Duplicate entries of one paper become one node; nothing an entry carried is dropped.
    by: dict[str, dict] = {}
    conflicts: list[tuple[str, str, str]] = []
    for it in items:
        k = it["doi"] or "key:" + it["key"]
        if k in by and not same_title(by[k]["title"], it["title"]):
            conflicts.append((k, by[k]["title"], it["title"]))      # one DOI on two papers: never merged
            k = "key:" + it["key"]; it["doi"] = ""
        if k not in by:
            by[k] = dict(it, keys=[it["key"]])
            continue
        o = by[k]
        o["keys"].append(it["key"])
        for f in ("tags", "collections"):
            o[f] = sorted(set(o[f]) | set(it[f]))
        o["_ft"] = o["_ft"] + it["_ft"]
        for f in ("abstract", "year", "vol", "page", "journal", "surname", "authors", "url"):
            o[f] = o[f] or it[f]
    nodes = list(by.values())
    if collection:
        nodes = [n for n in nodes if any(collection.casefold() in [s.casefold() for s in c.split(" / ")]
                                         for c in n["collections"])]
        if not nodes:
            raise SystemExit(f"no papers in a collection named {collection!r}")
    return {"nodes": nodes, "n_items": n_items, "conflicts": conflicts, "foreign": drop_foreign(list(by.values()))}


def link(nodes: list[dict]) -> Counter:
    routes: Counter = Counter()
    for i, n in enumerate(nodes):
        raw = "\n".join(f.read_text(errors="ignore") for f in n["_ft"])
        n["refs"], n["ft"], n["short"] = {}, len(raw) >= MIN_TEXT, bool(raw) and len(raw) < MIN_TEXT
        if not n["ft"]:
            continue
        a, b = prep(raw)
        for j, p in enumerate(nodes):
            if j == i:
                continue
            r = cites(a, b, p)
            if r:
                n["refs"][j] = r; routes[r] += 1
    return routes


def add_crossref(nodes: list[dict], cache: Path) -> Counter:
    from . import egress
    store = json.loads(cache.read_text()) if cache.exists() else {}
    where = {n["doi"]: i for i, n in enumerate(nodes) if n["doi"]}
    c: Counter = Counter()
    for i, n in enumerate(nodes):
        d = n["doi"]
        if not d:
            continue
        if d not in store:
            u = "https://api.crossref.org/works/" + urllib.parse.quote(d, safe="")
            if not egress.is_allowed_url(u):
                raise SystemExit("crossref is not on the egress allowlist; run without --crossref")
            try:
                req = urllib.request.Request(u, headers={"User-Agent": "reference-check/1.0"})
                with egress.urlopen(req, timeout=20) as r:
                    refs = json.load(r)["message"].get("reference") or []
                store[d] = [x["DOI"].lower() for x in refs if x.get("DOI")]
            except Exception as e:
                c["failed"] += 1
                print(f"crossref failed for {d}: {e}", file=sys.stderr)
                continue
        c["asked"] += 1
        for r in store[d]:
            j = where.get(r)
            if j is not None and j != i and j not in n["refs"]:
                n["refs"][j] = "crossref"; c["added"] += 1
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(store))
    return c


def payload(lib: dict, routes: Counter, label: str, out_dir: Path = OUT.parent, notes: Path = NOTES) -> dict:
    nodes = lib["nodes"]
    note = lambda n: next((os.path.relpath(notes / f"{k}.html", out_dir) for k in n["keys"] if (notes / f"{k}.html").exists()), "")
    out = [{"id": i, "key": n["keys"][0], "keys": n["keys"], "type": n["type"], "title": n["title"], "doi": n["doi"],
            "year": n["year"], "journal": n["journal"], "abstract": n["abstract"], "authors": n["authors"],
            "tags": n["tags"], "collections": n["collections"], "ft": n["ft"], "url": n["url"],
            "note": note(n), "refs": sorted(n["refs"])} for i, n in enumerate(nodes)]
    return {"meta": {"label": label, "built": dt.datetime.now().isoformat(timespec="minutes"), "items": lib["n_items"],
                     "nodes": len(out), "merged": sum(len(n["keys"]) - 1 for n in nodes),
                     "fulltext": sum(n["ft"] for n in nodes), "short": sum(n["short"] for n in nodes),
                     "foreign": sum(c for _, c in lib["foreign"]), "notes": sum(bool(x["note"]) for x in out), "routes": dict(routes)}, "nodes": out}


def render(data: dict) -> str:
    t = TEMPLATE.read_text()
    blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    mark = "/*__DATA__*/null"
    if t.count(mark) != 1:
        raise SystemExit("template marker missing or repeated")
    return t.replace(mark, blob)


def selftest() -> int:
    p = {"doi": "10.5555/xmpl.2b01234", "vol": "57", "page": "31250", "year": 2022, "surname": "ostergard"}
    cases = [
        ("doi on one line", "see https://doi.org/10.5555/xmpl.2b01234.", "doi"),
        ("doi broken by a soft wrap", "10.5555/\u200b\nxmpl.2b01234 next", "doi"),
        ("doi is a prefix of a longer one", "10.5555/xmpl.2b012345", None),
        ("volume+page, accents folded", "\u00d6sterg\u00e5rd, A.; Roe, B. J. Example Biol. 2022, 57, 31250-31258.", "volpg"),
        ("volume(issue)+page", "Ostergard, A. J Example Biol 57(36), 31250 (2022)", "volpg"),
        ("year elsewhere", "Ostergard, A. J. Example Biol. 2019, 57, 31250-31258.", None),
        ("other first author", "Quinlan, A. J. Example Biol. 2022, 57, 31250-31258.", None),
        ("page is a prefix", "Ostergard, A. J. Example Biol. 2022, 57, 312501.", None),
        ("volume is a suffix", "Ostergard, A. J. Example Biol. 2022, 157, 31250.", None),
        ("unrelated", "nothing here", None)]
    ok = 0
    for name, text, want in cases:
        got = cites(*prep(text), p)
        ok += got == want
        print(("[ok]   " if got == want else "[FAIL] ") + f"{name}: {got}")
    n = len(cases)
    d = {"meta": {}, "nodes": [{"title": "</script><b>x"}]}
    good = "</script><b>x" not in render(d); n += 1; ok += good
    print(("[ok]   " if good else "[FAIL] ") + "a title cannot close the script block")
    # a real sqlite file with a duplicate, a deleted item and one citation
    tmp = Path(tempfile.mkdtemp()); db = tmp / "zotero.sqlite"; c = sqlite3.connect(db)
    c.executescript("""create table items(itemID,itemTypeID,key); create table itemTypes(itemTypeID,typeName);
      create table deletedItems(itemID); create table collections(collectionID,collectionName,parentCollectionID);
      create table collectionItems(collectionID,itemID); create table itemTags(itemID,tagID,type); create table tags(tagID,name);
      create table itemAttachments(itemID,parentItemID); create table itemData(itemID,fieldID,valueID);
      create table fields(fieldID,fieldName); create table itemDataValues(valueID,value);
      create table itemCreators(itemID,creatorID,orderIndex); create table creators(creatorID,firstName,lastName);
      insert into itemTypes values(1,'journalArticle'),(2,'attachment');
      insert into items values(1,1,'AAA'),(2,1,'BBB'),(3,1,'CCC'),(4,1,'DDD'),(9,2,'ATT');
      insert into deletedItems values(4); insert into collections values(1,'Top',null),(2,'Child',1);
      insert into collectionItems values(2,1),(1,3); insert into itemAttachments values(9,1);
      insert into fields values(1,'title'),(2,'DOI'); insert into itemDataValues values(1,'One'),(2,'10.1/one'),(3,'Two'),(4,'10.1/two'),(5,'Gone');
      insert into itemData values(1,1,1),(1,2,2),(2,1,3),(2,2,4),(3,1,1),(3,2,2),(4,1,5);""")
    c.commit(); c.close()
    (tmp / "storage" / "ATT").mkdir(parents=True); (tmp / "storage" / "ATT" / ".zotero-ft-cache").write_text("One\n10.1/one\n" + "x " * 4000 + "refs: 10.1/two")
    before = db.read_bytes()
    lib = read_library(db); routes = link(lib["nodes"]); one = next(x for x in lib["nodes"] if x["doi"] == "10.1/one")
    for name, good in (("deleted item excluded", all(x["title"] != "Gone" for x in lib["nodes"])),
                       ("duplicate merged, both collections kept", one["collections"] == ["Top", "Top / Child"] and len(lib["nodes"]) == 2),
                       ("citation found through the cache", routes == Counter({"doi": 1})),
                       ("paper without full text is marked", sorted(x["ft"] for x in lib["nodes"]) == [False, True]),
                       ("collection filter reaches children", len(read_library(db, "child")["nodes"]) == 1),
                       ("the database was not written", db.read_bytes() == before)):
        n += 1; ok += good
        print(("[ok]   " if good else "[FAIL] ") + name)
    w = tmp / "wal.sqlite"; c = sqlite3.connect(w); c.execute("pragma journal_mode=wal"); c.execute("create table t(x)"); c.commit()
    c.execute("pragma wal_checkpoint(truncate)"); c.execute("insert into t values(1)"); c.commit()      # lives in -wal only
    with open_copy(w) as k:
        seen = k.execute("select count(*) from t").fetchone()[0]
    shutil.copy2(w, tmp / "alone.sqlite"); alone = sqlite3.connect(tmp / "alone.sqlite").execute("select count(*) from t").fetchone()[0]
    c.close()
    nd = tmp / "notes"; nd.mkdir(); (nd / "AAA.html").write_text("x")
    for x in lib["nodes"]:
        x.setdefault("short", False)
    pl = payload(lib, routes, "t", tmp / "map", nd)
    for name, good in (("WAL content is read (main file alone misses it)", seen == 1 and alone == 0),
                       ("a paper with a local note is marked", sorted(x["note"] for x in pl["nodes"]) == ["", "../notes/AAA.html"])):
        n += 1; ok += good
        print(("[ok]   " if good else "[FAIL] ") + name)
    A = "Light harvesting by a model antenna protein in algae"
    B = "Tidal mixing in an entirely different coastal estuary here"
    (tmp / "own").write_text(A + "\n10.1/a\n" + "y " * 4000); (tmp / "oth").write_text(B + "\n10.1/b\n" + "z " * 4000 + "10.1/c")
    mk = lambda t, d, *f: {"title": t, "doi": d, "_ft": [tmp / x for x in f], "vol": "", "page": "", "year": None, "surname": ""}
    ns = [mk(A, "10.1/a", "own", "oth"), mk(B, "10.1/b"), mk("Cited thing with a long enough title indeed", "10.1/c")]
    rep = drop_foreign(ns); r2 = link(ns)
    (tmp / "corr").write_text("Correction to " + B + " 10.1/b see 10.1/a"); short = [mk(B, "10.1/b", "corr"), mk(A, "10.1/a")]
    r3 = link(short)
    for name, good in (("another paper's PDF is not this item's text", rep == [("10.1/a", 1)] and not r2),
                       ("a correction notice is not full text", not r3 and short[0]["short"] and not short[0]["ft"]),
                       ("one DOI on two titles is not merged", not same_title(A, B) and same_title(A, A + " and more"))):
        n += 1; ok += good
        print(("[ok]   " if good else "[FAIL] ") + name)
    print(f"{ok}/{n} passed")
    return 0 if ok == n else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m artifactaudit.zotero_map", description=__doc__.split("\n")[0])
    ap.add_argument("--db", type=Path, default=Path.home() / "Zotero" / "zotero.sqlite")
    ap.add_argument("--out", type=Path, default=OUT); ap.add_argument("--collection"); ap.add_argument("--json", type=Path)
    ap.add_argument("--crossref", action="store_true", help="opt-in: send library DOIs to api.crossref.org")
    ap.add_argument("--notes", type=Path, default=NOTES, help="folder of notes written by artifactaudit.zotero_note")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.db.exists():
        print(f"no Zotero database at {a.db}. Pass --db, or open the built page and drop a .bib / .ris / .json file on it.")
        return 2
    lib = read_library(a.db, a.collection)
    routes = link(lib["nodes"])
    if a.crossref:
        c = add_crossref(lib["nodes"], a.out.parent / "crossref_refs.json")
        routes["crossref"] = c["added"]
        print(f"crossref: {c['asked']} papers answered, {c['failed']} failed, {c['added']} citations added")
    data = payload(lib, routes, a.collection or "Zotero", a.out.resolve().parent, a.notes)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(render(data))
    if a.json:
        a.json.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    m = data["meta"]
    for d, c in lib["foreign"]:
        print(f"attachments that are other papers: {c} under {d}; not used (check the item in Zotero)")
    for d, x, y in lib["conflicts"]:
        print(f"one DOI on two papers: {d}: {x[:50]!r} / {y[:50]!r}; kept apart")
    if m["short"]:
        print(f"{m['short']} papers have only a short text (correction or abstract page); counted as no full text")
    print(f"{m['items']} Zotero items -> {m['nodes']} papers ({m['merged']} duplicate entries merged), "
          f"{m['fulltext']} with indexed full text; citations {dict(routes)}")
    print(f"written: {a.out.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
