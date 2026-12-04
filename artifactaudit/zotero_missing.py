#!/usr/bin/env python3
# lang:cjk-by-design -- the page is Chinese; code and comments are English.
"""zotero_missing -- papers that several papers of a Zotero library cite, and the library does not hold.

Reference lists come from api.crossref.org, through `artifactaudit.egress`: the DOIs of library papers go out,
nothing else. Replies are cached (OUT/crossref_refs_full.json), so a re-run asks only for what is new.

What the number is: how many DIFFERENT library papers cite the work. Two entries of one paper (duplicate entries,
the German and English editions of one article) count once. What it is not: a judgement that the work matters.
A library built around one group's papers will show that group's favourite references.

Not seen: references Crossref lists without a DOI, and library papers without a DOI or without a deposited list.
The counts of each are printed with the result. `--also FILE` (repeatable) marks works already held somewhere
else: any DOI found in that file counts, and the file's name is the label.

  python -m artifactaudit.zotero_missing [--min 4] [--collection NAME] [--out DIR] [--also refs.bib ...]
  python -m artifactaudit.zotero_missing --selftest
The HTML list is written with Chinese headings.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

OUT = Path("zotero-missing")
TOOL = re.compile(r"\b(software|program|phenix|coot|xds|pymol|chimera|autodock|clustal|mafft|muscle|mega ?\d|blast|"
                  r"iq-?tree|raxml|hmmer|pfam|interpro|alphafold|molprobity|phaser|refmac|ccp4|dali server|foldseek|"
                  r"force field|charmm|gromacs|amber|gaussian|basis set|density functional|density-functional|"
                  r"genome assembl|hidden markov|sequence alignment|alignment search|crystallograph\w* (data|suite|system)|"
                  r"processing of x-ray|refinement of macromolecular|web (tool|resource)|similarity tool|resource to interpret|maximum.likelihood method|"
                  r"macromolecular (structure|crystal)|structure (validation|prediction|comparison)|web server|database)\b", re.I)


def _zm():
    from . import zotero_map
    return zotero_map


class Crossref:
    def __init__(self, cache: Path):
        from . import egress
        self.ok, self.open, self.path = egress.is_allowed_url, egress.urlopen, cache
        self.store = json.loads(cache.read_text()) if cache.exists() else {}
        self.asked = self.failed = 0

    def get(self, doi: str) -> dict | None:
        if doi in self.store:
            m = self.store[doi]
            if m and "<" in m["title"]:
                m["title"] = re.sub(r"\s+", " ", html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", m["title"]))).strip()
            return m
        u = "https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="")
        if not self.ok(u):
            raise SystemExit("crossref is not on the egress allowlist")
        self.asked += 1
        for attempt in range(3):
            try:
                with self.open(urllib.request.Request(u, headers={"User-Agent": "reference-check/1.0"}), timeout=25) as r:
                    m = json.load(r)["message"]
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    m = None; break
                time.sleep(2 * (attempt + 1))
            except (OSError, ValueError):
                time.sleep(2 * (attempt + 1))
        else:
            self.failed += 1
            return None                       # not cached: a failure is not an answer
        self.store[doi] = None if m is None else {
            "title": re.sub(r"\s+", " ", html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", (m.get("title") or [""])[0]))).strip(), "type": m.get("type", ""),
            "journal": (m.get("container-title") or [""])[0], "author": ((m.get("author") or [{}])[0].get("family") or ""),
            "year": ((m.get("issued") or {}).get("date-parts") or [[None]])[0][0], "cited": m.get("is-referenced-by-count", 0),
            "n_refs": len(m.get("reference") or []),
            "refs": sorted({x["DOI"].lower().strip() for x in m.get("reference") or [] if x.get("DOI")})}
        time.sleep(0.05)
        if self.asked % 25 == 0:
            self.save()
        return self.store[doi]

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.store, ensure_ascii=False))


def works(nodes: list[dict], same) -> list[int]:
    """work[i] = representative of node i; nodes with one title (two editions, two entries) share it."""
    rep, by = [], defaultdict(list)
    sq = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
    for i, n in enumerate(nodes):
        k = sq(n["title"])[:25]
        hit = next((j for j in by[k] if len(sq(n["title"])) > 25 and same(nodes[j]["title"], n["title"])), None)
        rep.append(i if hit is None else hit)
        if hit is None:
            by[k].append(i)
    return rep


def tally(nodes: list[dict], rep: list[int], refs: dict[int, list[str]]) -> dict[str, set[int]]:
    """missing DOI -> set of citing works. A DOI held by any node is not missing."""
    have = {n["doi"] for n in nodes if n["doi"]}
    out: dict[str, set[int]] = defaultdict(set)
    for i, ds in refs.items():
        for d in ds:
            if d not in have:
                out[d].add(rep[i])
    return out


def fold(cands: dict[str, set[int]], meta: dict[str, dict], nodes: list[dict], squash) -> list[dict]:
    """Merge candidates with one title; drop those whose title the library already holds under another DOI."""
    held = {squash(n["title"]) for n in nodes if len(squash(n["title"])) > 25}
    by: dict[str, dict] = {}
    for d, c in sorted(cands.items()):
        m = meta.get(d)
        if not m or not m["title"]:
            by["doi:" + d] = {"doi": d, "dois": [d], "meta": None, "by": set(c)}
            continue
        k = squash(m["title"])
        if k in held:
            continue
        key = k if len(k) > 25 else "doi:" + d
        if key in by:
            by[key]["by"] |= c; by[key]["dois"].append(d)
            if d.startswith("10.1002/anie"):
                by[key]["doi"], by[key]["meta"] = d, m
        else:
            by[key] = {"doi": d, "dois": [d], "meta": m, "by": set(c)}
    return sorted(by.values(), key=lambda x: (-len(x["by"]), -(x["meta"] or {}).get("cited", 0), x["doi"]))


def holdings(files: list[Path]) -> dict[str, set[str]]:
    """DOIs already held outside Zotero: file name -> the DOIs found in that file (any text format)."""
    rx = re.compile(r"10\.\d{4,9}/[^\s\"'<>,;)}\]|]+")
    return {p.name: {m.rstrip(".").lower() for m in rx.findall(p.read_text(errors="ignore"))} for p in files if p.exists()}


def selftest() -> int:
    ok = n = 0

    def t(name, cond):
        nonlocal ok, n
        n += 1; ok += bool(cond)
        print(("[ok]   " if cond else "[FAIL] ") + name)
    zm = _zm()
    L = "A long enough title about seasonal flowering in alpine meadows"
    nodes = [{"doi": "10.1/a", "title": L}, {"doi": "10.1/a-de", "title": L.upper()}, {"doi": "10.1/b", "title": "Another completely different paper about peptides"},
             {"doi": "", "title": "Held without a DOI but with a perfectly good title"}]
    rep = works(nodes, zm.same_title)
    t("two editions are one work", rep[0] == rep[1] and rep[2] != rep[0])
    refs = {0: ["10.2/x", "10.1/b", "10.2/held"], 1: ["10.2/x"], 2: ["10.2/x", "10.2/y", "10.2/y2", "10.2/held"], 3: []}
    c = tally(nodes, rep, refs)
    t("two editions count once", c["10.2/x"] == {0, 2})
    t("a held DOI is not missing", "10.1/b" not in c)
    meta = {"10.2/x": {"title": "Missing work cited twice by the library, long title", "cited": 9},
            "10.2/y": {"title": "Same article, German edition, quite long title here", "cited": 1},
            "10.2/y2": {"title": "Same article, German edition, quite long title HERE", "cited": 2},
            "10.2/held": {"title": "Held without a DOI, but with a perfectly good title", "cited": 5}}
    f = fold(c, meta, nodes, zm.squash)
    t("ranked by citing works", f[0]["doi"] == "10.2/x" and len(f[0]["by"]) == 2)
    t("editions of a missing work merge", sum(x["dois"] == ["10.2/y", "10.2/y2"] for x in f) == 1)
    t("held under another DOI (title match) is dropped", all("10.2/held" not in x["dois"] for x in f))
    f2 = fold({"10.2/z": {0}}, {}, nodes, zm.squash)
    t("a work without metadata stays, unnamed", f2[0]["meta"] is None)
    t("leave-one-out: a held paper removed from the library comes back on top",
      fold(tally(nodes[:2] + [{"doi": "10.9/q", "title": "q"}], [0, 0, 2], {0: ["10.1/b"], 2: ["10.1/b"]}),
           {"10.1/b": {"title": nodes[2]["title"], "cited": 0}}, nodes[:2], zm.squash)[0]["doi"] == "10.1/b")
    t("software is recognised, a topic title is not", TOOL.search("PHENIX: a comprehensive Python-based system") and not TOOL.search("Seasonal flowering in alpine meadows"))
    print(f"{ok}/{n} passed")
    return 0 if ok == n else 1


def main(argv=None) -> int:
    global OUT
    ap = argparse.ArgumentParser(prog="python -m artifactaudit.zotero_missing", description=__doc__.split("\n")[0])
    ap.add_argument("--db", type=Path, default=Path.home() / "Zotero" / "zotero.sqlite")
    ap.add_argument("--min", type=int, default=4, help="cited by at least this many library papers")
    ap.add_argument("--collection"); ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--leave-out", metavar="DOI", help="control: pretend this held paper is missing")
    ap.add_argument("--out", type=Path, default=OUT); ap.add_argument("--also", type=Path, action="append", default=[])
    a = ap.parse_args(argv)
    OUT = a.out
    if a.selftest:
        return selftest()
    zm = _zm()
    full = zm.read_library(a.db)["nodes"]
    nodes = full if not a.collection else zm.read_library(a.db, a.collection)["nodes"]
    cr = Crossref(OUT / "crossref_refs_full.json")
    if a.leave_out:
        full = [n for n in full if n["doi"] != a.leave_out.lower()]
        nodes = [n for n in nodes if n["doi"] != a.leave_out.lower()]
    refs, nolist, nodoi, total, withdoi = {}, 0, 0, 0, 0
    for i, n in enumerate(nodes):
        if not n["doi"]:
            nodoi += 1; continue
        m = cr.get(n["doi"])
        if not m or not m["n_refs"]:
            nolist += 1; continue
        refs[i] = m["refs"]; total += m["n_refs"]; withdoi += len(m["refs"])
    cr.save()
    rep = works(nodes, zm.same_title)
    c = tally(nodes, rep, refs)
    have_all = {n["doi"] for n in full if n["doi"]}
    c = {d: s for d, s in c.items() if d not in have_all}
    # Names are asked for one step below the cut, so a work split over two DOIs (editions) can still reach it.
    # A split further apart (2 + 2 at a cut of 4) is missed; asking for everything cited twice costs ~3x the requests.
    need = [d for d, s in c.items() if len(s) >= max(2, a.min - 1)]
    meta = {d: m for d in need if (m := cr.get(d))}
    cr.save()
    rows = [x for x in fold({d: c[d] for d in need}, meta, full, zm.squash) if len(x["by"]) >= a.min]
    hold = holdings(a.also)
    for x in rows:
        x["where"] = [k for k, s in hold.items() if any(d in s for d in x["dois"])]
        x["tool"] = bool(x["meta"] and TOOL.search(x["meta"]["title"]))
        x["coll"] = Counter(co.split(" / ")[0] for i in x["by"] for co in nodes[i]["collections"]).most_common(2)
        x["citers"] = sorted((nodes[i] for i in x["by"]), key=lambda n: -(n["year"] or 0))
    stat = {"papers": len(nodes), "works": len(set(rep)), "lists": len(refs), "nolist": nolist, "nodoi": nodoi,
            "refs": total, "withdoi": withdoi, "missing": len(c), "failed": cr.failed, "asked": cr.asked}
    sci, tool = [x for x in rows if not x["tool"]], [x for x in rows if x["tool"]]
    OUT.mkdir(parents=True, exist_ok=True)
    tag = "" if not (a.collection or a.leave_out) else "-" + re.sub(r"\W+", "_", a.collection or "control")
    with (OUT / f"missing{tag}.tsv").open("w", newline="") as f:
        w = csv.writer(f, dialect="excel-tab")                # quotes in titles must not join rows
        w.writerow("cited_by_library_papers kind doi year first_author journal type title already_in citing_library_papers".split())
        for x in sci + tool:
            m = x["meta"] or {}
            w.writerow([len(x["by"]), "tool" if x["tool"] else "paper", x["doi"], m.get("year") or "", m.get("author", ""),
                        m.get("journal", ""), m.get("type", ""), m.get("title", ""), "; ".join(x["where"]),
                        "; ".join(n["doi"] or n["title"] for n in x["citers"])])
    e = html.escape

    def tr(x):
        m = x["meta"] or {}
        cit = "；".join(f"{e((n['surname'] or '?').title())} {n['year'] or ''}" for n in x["citers"][:6]) + ("…" if len(x["citers"]) > 6 else "")
        return (f"<tr><td class=n>{len(x['by'])}</td><td><a href=\"https://doi.org/{e(x['doi'])}\">{e(m.get('title') or x['doi'])}</a>"
                f"<br><small>{e(m.get('author', ''))} {m.get('year') or ''} · {e(m.get('journal', ''))}</small></td>"
                f"<td><small>{e('、'.join(x['where'])) or '—'}</small></td><td><small>{cit}</small></td></tr>")
    table = lambda xs: "<table><tr><th>被几篇引用</th><th>文献</th><th>已在别处</th><th>引用它的本库论文</th></tr>" + "".join(map(tr, xs)) + "</table>"
    (OUT / f"missing{tag}.html").write_text(
        "<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content='width=device-width'><title>库外缺口</title><style>"
        "body{max-width:1000px;margin:1.5rem auto;padding:0 16px;font:15px/1.55 -apple-system,'PingFang SC',sans-serif;color:#0b0b0b;background:#fcfcfb}"
        "table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #dcdbd5;padding:6px 8px;text-align:left;vertical-align:top}.n{text-align:right;font-variant-numeric:tabular-nums}"
        "small{color:#52514e}a{color:#256abf}@media(prefers-color-scheme:dark){body{color:#f0efec;background:#1a1a19}small{color:#c3c2b7}a{color:#6da7ec}th,td{border-color:#34342f}}</style>"
        f"<h1>本库多篇引用、但库里没有的文献</h1><p>范围：{e(a.collection or '全库')}，{stat['works']} 篇论文；其中 {stat['lists']} 个条目有参考文献表。"
        f"门槛：至少被 {a.min} 篇引用。</p><p><small>查不到的部分：{stat['nolist']} 个条目在 Crossref 没有参考文献表，{stat['nodoi']} 个没有 DOI；"
        f"有表的参考文献里 {100 * withdoi / max(1, total):.0f}% 带 DOI，其余看不见。次数只说明本库常引，不代表重要。</small></p>"
        f"<h2>论文 {len(sci)} 篇</h2>{table(sci)}<h2>软件与方法 {len(tool)} 篇（按题名粗分）</h2>{table(tool)}</html>")
    print(json.dumps(stat))
    print(f"{len(sci)} papers and {len(tool)} tools/methods cited by >= {a.min} library papers")
    for x in sci[:40]:
        m = x["meta"] or {}
        print(f"{len(x['by']):3}  {m.get('author', '')} {m.get('year') or ''}  {(m.get('title') or '')[:90]}  {x['doi']}  {'/'.join(x['where'])}  {x['coll'][:1]}")
    print(f"written: {(OUT / f'missing{tag}.html').resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
