#!/usr/bin/env python3
# lang:cjk-by-design -- the notes and the text shown in Zotero is Chinese; code and comments are English.
"""zotero_note — reading notes tied to Zotero papers: link by default, write only on demand.

LINK (default, touches nothing in Zotero). A note lives in NOTES/<item key>.md with a rendered .html beside it
(NOTES = $ARTIFACTAUDIT_NOTES, default ./zotero-notes). It links to the paper with zotero://select, and
`artifactaudit.zotero_map --notes NOTES` marks the paper on the map.

WRITE (one paper, when its owner asks for it). Zotero 7's own interfaces cannot attach a note to an existing
item: the local API is read-only, and the connector only creates new items. So this tool never writes to
Zotero. It prepares three scripts that the PERSON pastes into Tools > Developer > Run JavaScript:
    1-preview   changes nothing, says what would happen
    2-write     adds one child note
    3-undo      moves that note to the Trash, unless it was edited since
Each script checks that the item still has the expected title and DOI, and refuses to write twice.
A synced library uploads the note to zotero.org, so a note must be declared published-only, and `prepare`
refuses a note that contains a term from $ARTIFACTAUDIT_DENYLIST (one term per line; a missing list refuses
rather than passes), a sequence registered with `artifactaudit.confidential`, or a local path.

  python -m artifactaudit.zotero_note status
  python -m artifactaudit.zotero_note find "10.5555/example"        # or words from the title
  python -m artifactaudit.zotero_note new KEY --body note.md --published
  python -m artifactaudit.zotero_note from-batch BATCH_DIR KEY --published   # from an artifactaudit.litbatch record
  python -m artifactaudit.zotero_note list
  python -m artifactaudit.zotero_note prepare KEY       # on demand: writes the three scripts
  python -m artifactaudit.zotero_note verify KEY        # read-only: is the note really in Zotero, unchanged?
  python -m artifactaudit.zotero_note --selftest
The text placed in Zotero (heading, notice, tags) is Chinese.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import os
import json
import re
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

NOTES = Path(os.environ.get("ARTIFACTAUDIT_NOTES", "zotero-notes"))
DB = Path.home() / "Zotero" / "zotero.sqlite"
TAGS = ("agent-note", "AI精读")
KEY = re.compile(r"^[23456789ABCDEFGHIJKLMNPQRSTUVWXYZ]{8}$")
LONG = 100_000      # characters; the sync limit is not documented, so this is a caution, not a known bound


# --- markdown subset -> HTML (headings, paragraphs, lists, tables, bold, italic, code, links) -------
def _inline(s: str) -> str:
    out = []
    for part in re.split(r"(`[^`]+`)", s):
        if part.startswith("`") and part.endswith("`") and len(part) > 2:
            out.append(f"<code>{html.escape(part[1:-1])}</code>")
            continue
        t = html.escape(part)

        def link(m):
            u = html.unescape(m.group(2))
            return f'<a href="{html.escape(u)}">{m.group(1)}</a>' if re.match(r"(https?|zotero)://", u) else m.group(0)
        t = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, t)
        t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
        t = re.sub(r"(?<![*\w])\*([^*\s][^*]*)\*(?![*\w])", r"<em>\1</em>", t)
        out.append(t)
    return "".join(out)


def md_html(md: str) -> str:
    out, lines, i = [], md.replace("\r\n", "\n").split("\n"), 0
    while i < len(lines):
        l = lines[i]
        if not l.strip():
            i += 1
        elif m := re.match(r"(#{1,4})\s+(.*)", l):
            n = len(m.group(1))
            out.append(f"<h{n}>{_inline(m.group(2).strip())}</h{n}>"); i += 1
        elif l.lstrip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            cells = lambda r: [_inline(c.strip()) for c in r.strip().strip("|").split("|")]
            rows = [f"<tr>{''.join(f'<th>{c}</th>' for c in cells(l))}</tr>"]
            i += 2
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(f"<tr>{''.join(f'<td>{c}</td>' for c in cells(lines[i]))}</tr>"); i += 1
            out.append(f"<table><tbody>{''.join(rows)}</tbody></table>")
        elif m := re.match(r"\s*([-*]|\d+\.)\s+", l):
            tag = "ul" if m.group(1) in "-*" else "ol"
            pat, items = (r"\s*[-*]\s+(.*)" if tag == "ul" else r"\s*\d+\.\s+(.*)"), []
            while i < len(lines) and (k := re.match(pat, lines[i])):
                items.append(f"<li>{_inline(k.group(1))}</li>"); i += 1
            out.append(f"<{tag}>{''.join(items)}</{tag}>")
        else:
            para = [l.strip()]; i += 1
            while i < len(lines) and lines[i].strip() and not re.match(r"(#{1,4}\s|\s*([-*]|\d+\.)\s|\s*\|)", lines[i]):
                para.append(lines[i].strip()); i += 1
            out.append(f"<p>{_inline(' '.join(para))}</p>")
    return "\n".join(out)


def plain(h: str) -> str:
    """Text of an HTML note with markup and whitespace removed: survives the editor re-serialising it."""
    return re.sub(r"\s+", "", html.unescape(re.sub(r"<[^>]+>", "", h or "")))


def digest(h: str) -> str:
    return hashlib.sha256(plain(h).encode()).hexdigest()


# --- Zotero, read-only -----------------------------------------------------------------------------
def items(db: Path = DB) -> dict[str, dict]:
    from . import zotero_map as zm
    with zm.open_copy(db) as con:
        q = lambda s, *a: con.execute(s, a).fetchall()
        gone = {r[0] for r in q("select itemID from deletedItems")}
        out, by_id = {}, {}
        for i, k, ty in q("select itemID, key, typeName from items join itemTypes using(itemTypeID)"):
            if i in gone or ty in ("attachment", "note", "annotation"):
                continue
            f = dict(q("select f.fieldName, v.value from itemData d join fields f using(fieldID) "
                       "join itemDataValues v using(valueID) where d.itemID=?", i))
            by_id[i] = out[k] = {"key": k, "type": ty, "title": zm.strip_tags(f.get("title", "")),
                                 "doi": zm.norm_doi(f.get("DOI", "")), "year": zm.year_of(f.get("date", "")),
                                 "pdf": 0, "notes": [], "collections": []}
        for p, ct in q("select a.parentItemID, a.contentType from itemAttachments a where a.itemID not in "
                       "(select itemID from deletedItems)"):
            if p in by_id and ct == "application/pdf":
                by_id[p]["pdf"] += 1
        for i, c in q("select itemID, collectionName from collectionItems join collections using(collectionID)"):
            if i in by_id:
                by_id[i]["collections"].append(c)
        for i, k, p, note in q("select n.itemID, i.key, n.parentItemID, n.note from itemNotes n join items i using(itemID)"):
            if p in by_id and i not in gone:
                tags = [t for t, in q("select name from itemTags join tags using(tagID) where itemID=?", i)]
                by_id[p]["notes"].append({"key": k, "html": note or "", "tags": tags})
    return out


def duplicates(all_: dict, it: dict) -> list[dict]:
    return [x for x in all_.values() if x["key"] != it["key"] and it["doi"] and x["doi"] == it["doi"]]


def line(x: dict) -> str:
    return (f"{x['key']}  {x['year'] or '----'}  PDF {x['pdf']}  notes {len(x['notes'])}  "
            f"[{', '.join(x['collections']) or '-'}]  {x['title'][:70]}  {x['doi']}")


# --- gates -----------------------------------------------------------------------------------------
def denylist() -> list[str]:
    """Terms that may not leave the machine: one per line in $ARTIFACTAUDIT_DENYLIST, '#' comments ignored."""
    p = os.environ.get("ARTIFACTAUDIT_DENYLIST")
    if not p or not Path(p).is_file():
        return []
    return [t for t in (l.split("#", 1)[0].strip() for l in Path(p).read_text(encoding="utf-8").splitlines()) if t]


def leaks(text: str) -> list[str]:
    """Reasons this text may not leave the machine. Counts only; never echoes an embargoed term."""
    why = []
    deny = denylist()
    if not deny:
        why.append("the denylist ($ARTIFACTAUDIT_DENYLIST) is missing or empty, so nothing could be checked")
    n = sum(any(t.lower() in l.lower() for t in deny) for l in text.split("\n"))    # no per-line escape here
    if n:
        why.append(f"{n} line(s) contain a denylisted term")
    from .confidential import is_confidential
    for run in re.findall(r"[A-Z]{20,}", text):
        if is_confidential(run):
            why.append("contains a registered confidential sequence")
            break
    if re.search(r"/Users/|/home/|/private/|[A-Za-z]:\\Users\\", text):
        why.append("contains a local path")
    return why


# --- local note ------------------------------------------------------------------------------------
HEAD = ("key", "doi", "title", "published", "created", "source")


def read_note(key: str, base: Path = NOTES) -> tuple[dict, str]:
    s = (base / f"{key}.md").read_text()
    m = re.match(r"---\n(.*?)\n---\n(.*)", s, re.S)
    if not m:
        raise SystemExit(f"{key}.md has no header")
    meta = dict(l.split(": ", 1) for l in m.group(1).split("\n") if ": " in l)
    return meta, m.group(2).strip()


def note_body(meta: dict, body: str) -> str:
    """What the reader sees: a heading, the paper's identity, then the note."""
    doi = f"[{meta['doi']}](https://doi.org/{meta['doi']})" if meta["doi"] else "无 DOI"
    return (f"# 文献精读｜{meta['title']}\n\n由 AI 根据已发表的论文整理，未经人工逐字核对。{meta['created'][:10]}。DOI：{doi}。\n\n" + body)


CSS = ("body{max-width:760px;margin:2rem auto;padding:0 16px;font:16px/1.65 -apple-system,'PingFang SC',sans-serif;"
       "color:#0b0b0b;background:#fcfcfb}table{border-collapse:collapse}th,td{border:1px solid #dcdbd5;padding:4px 8px;"
       "text-align:left;vertical-align:top}a{color:#256abf}@media(prefers-color-scheme:dark){body{color:#f0efec;"
       "background:#1a1a19}a{color:#6da7ec}th,td{border-color:#34342f}}")


def save_note(it: dict, body: str, published: bool, source: str, base: Path = NOTES) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    p = base / f"{it['key']}.md"
    if p.exists():
        old = base / f"{it['key']}.{dt.datetime.now():%Y%m%d-%H%M%S}.old.md"
        old.write_text(p.read_text())
    meta = {"key": it["key"], "doi": it["doi"], "title": it["title"], "published": "yes" if published else "no",
            "created": dt.datetime.now().isoformat(timespec="seconds"), "source": source}
    p.write_text("---\n" + "\n".join(f"{k}: {meta[k]}" for k in HEAD) + "\n---\n\n" + body.strip() + "\n")
    page = md_html(note_body(meta, body))
    p.with_suffix(".html").write_text(
        f"<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width\">"
        f"<title>{html.escape(it['title'])}</title><style>{CSS}</style>"
        f"<p><a href=\"zotero://select/library/items/{it['key']}\">在 Zotero 中打开</a></p>{page}</html>")
    return p


def from_batch(batch: Path, it: dict) -> str:
    """Markdown body from a checked litbatch record. Refuses while the batch has errors."""
    from . import litbatch as lb
    m, recs, texts, _ = lb.load(batch)
    errs = [f for f in lb.check(m, recs, texts) if f["level"] == "ERROR"]
    if errs:
        raise SystemExit(f"the batch has {len(errs)} errors; run litbatch check first")
    did = lb.document_id(it["doi"], "") if it["doi"] else ""
    if did not in recs:
        raise SystemExit(f"{it['doi'] or it['key']} is not in this batch")
    r, out = recs[did], []
    if r["evidence_level"] != "fulltext":
        out.append(f"**证据等级：{r['evidence_level']}，不是全文。**")
    for f in sorted(m["fields"], key=lambda x: x["order"]):
        v = r["fields"][f["field_id"]]
        out.append(f"## {f['label']}\n\n{lb._cell(v)}")
        ev = v.get("evidence") or []
        if ev:
            out.append("\n".join(f"- {'分析判断' if e.get('basis') == 'analysis' else '原文'}，{e['locator']}"
                                 + (f"（已看页面：{e['page_seen']}）" if e.get("page_seen") else "") for e in ev))
    return "\n\n".join(out)


# --- scripts the author runs inside Zotero ---------------------------------------------------------
PRE = r"""// %(what)s
// Paper: %(title)s
const P = %(data)s;
const lib = Zotero.Libraries.userLibraryID;
const item = await Zotero.Items.getByLibraryAndKeyAsync(lib, P.key);
if (!item) return "停止：库里没有条目 " + P.key;
await item.loadAllData();
const norm = s => (s || "").replace(/<[^>]+>/g, "").normalize("NFKD").replace(/[^\p{L}\p{N}]/gu, "").toLowerCase();
const doi = s => (s || "").trim().toLowerCase().replace(/^(https?:\/\/(dx\.)?doi\.org\/|doi:)\s*/, "");
const text = h => { const d = new DOMParser().parseFromString(h, "text/html"); return d.body.textContent.replace(/\s+/g, ""); };
if (!item.isRegularItem()) return "停止：" + P.key + " 不是文献主条目";
if (item.deleted) return "停止：条目在回收站里";
if (norm(item.getField("title")) !== norm(P.title)) return "停止：题名对不上。Zotero 里是：" + item.getField("title");
if (doi(item.getField("DOI")) !== P.doi) return "停止：DOI 对不上。Zotero 里是：" + item.getField("DOI");
const mine = [];
for (const id of item.getNotes()) { const n = await Zotero.Items.getAsync(id); await n.loadAllData(); if (n.getTags().some(t => t.tag === P.tags[0])) mine.push(n); }
"""
PREVIEW = r"""return (mine.length ? "已有一条本工具写的笔记（" + mine.map(n => n.key).join("、") + "），写入脚本会停止。\n" : "可以写入。\n")
  + "条目：" + item.getField("title") + "\nDOI：" + item.getField("DOI") + "\n现有子笔记：" + item.getNotes().length
  + " 条\n将新增 1 条笔记，" + text(P.html).length + " 字，标签：" + P.tags.join("、")
  + "\n同步：" + (Zotero.Users.getCurrentUserID() ? "已登录，写入后会上传 zotero.org" : "未登录，只留在本机") + "\n本脚本没有改动任何内容。";
"""
WRITE = r"""if (mine.length) return "停止：已有一条本工具写的笔记（" + mine.map(n => n.key).join("、") + "），没有重复写入。";
const n = new Zotero.Item("note");
n.libraryID = lib;
n.parentKey = P.key;
n.setNote(P.html);
for (const t of P.tags) n.addTag(t);
await n.saveTx();
return "已写入笔记 " + n.key + "，挂在：" + item.getField("title");
"""
UNDO = r"""if (!mine.length) return "没有找到本工具写的笔记，没有改动。";
const edited = mine.filter(n => text(n.getNote()) !== text(P.html));
if (edited.length) return "停止：笔记 " + edited.map(n => n.key).join("、") + " 写入后被改过，请手动处理。";
await Zotero.Items.trashTx(mine.map(n => n.id));
return "已移到回收站：" + mine.map(n => n.key).join("、");
"""


def scripts(meta: dict, body: str) -> dict[str, str]:
    data = json.dumps({"key": meta["key"], "title": meta["title"], "doi": meta["doi"], "tags": list(TAGS),
                       "html": md_html(note_body(meta, body))})          # ASCII only: safe inside a script
    title = re.sub(r"[\r\n\u2028\u2029]", " ", meta["title"])[:100]
    out = {}
    for name, what, tail in (("1-preview", "PREVIEW ONLY, changes nothing", PREVIEW), ("2-write", "WRITES one child note", WRITE),
                             ("3-undo", "UNDO, moves the note to the Trash", UNDO)):
        out[name] = PRE.replace("%(what)s", what).replace("%(title)s", title).replace("%(data)s", data) + tail
    return out


def gate(meta: dict, body: str, all_: dict) -> tuple[list[str], list[str]]:
    """(refusals, cautions) for preparing a write."""
    no, warn = [], []
    it = all_.get(meta["key"])
    if meta.get("published") != "yes":
        no.append("not declared published-only (--published); a synced library uploads the note")
    no += leaks(note_body(meta, body))
    if it is None:
        no.append(f"no such paper in Zotero: {meta['key']}")
        return no, warn
    if it["doi"] != meta["doi"] or it["title"] != meta["title"]:
        no.append("the Zotero item changed since the note was made; run new again")
    if not it["doi"]:
        no.append("the item has no DOI, so 'published' cannot be checked; add the DOI in Zotero first")
    if any(TAGS[0] in n["tags"] for n in it["notes"]):
        no.append("Zotero already has a note from this tool on this item")
    dup = duplicates(all_, it)
    if dup:
        warn.append("this paper has other entries; the note goes to the one you named:\n    " +
                    "\n    ".join(line(x) for x in [it] + dup))
        if any(TAGS[0] in n["tags"] for x in dup for n in x["notes"]):
            no.append("a duplicate entry already carries a note from this tool")
    if len(md_html(note_body(meta, body))) > LONG:
        warn.append(f"longer than {LONG} characters; Zotero may refuse to sync it")
    return no, warn


def verify(meta: dict, body: str, all_: dict) -> tuple[bool, str]:
    it = all_.get(meta["key"])
    if it is None:
        return False, "paper not found in Zotero"
    mine = [n for n in it["notes"] if TAGS[0] in n["tags"]]
    if not mine:
        return False, "no note from this tool on this paper (not written, or undone)"
    if len(mine) > 1:
        return False, f"{len(mine)} notes from this tool; expected one"
    same = digest(mine[0]["html"]) == digest(md_html(note_body(meta, body)))
    return same, f"note {mine[0]['key']} " + ("matches the local note" if same else "differs from the local note (edited, or the local note changed)")


# --- selftest --------------------------------------------------------------------------------------
def selftest() -> int:
    global leaks
    n = ok = 0

    def t(name, cond):
        nonlocal n, ok
        n += 1; ok += bool(cond)
        print(("[ok]   " if cond else "[FAIL] ") + name)
    h = md_html("# T\n\nA **b** *c* `d<e` [x](https://a.b) [y](javascript:alert(1)) <script>\n\n- one\n- two\n\n1. a\n2. b\n\n| p | q |\n|---|---|\n| 1 | 2 |\n\nline one\nline two")
    t("markdown subset", all(x in h for x in ("<h1>T</h1>", "<strong>b</strong>", "<em>c</em>", "<code>d&lt;e</code>",
                                              '<a href="https://a.b">x</a>', "<ul><li>one</li><li>two</li></ul>",
                                              "<ol><li>a</li><li>b</li></ol>", "<th>p</th>", "<td>2</td>", "<p>line one line two</p>")))
    t("raw HTML and unsafe links are inert", "<script>" not in h and 'href="javascript' not in h)
    t("digest ignores re-serialisation", digest("<p>a  b</p>") == digest('<div data-schema-version="9"><p>a b</p></div>'))
    t("digest sees a changed word", digest("<p>1 mM</p>") != digest("<p>1 μM</p>"))
    meta = {"key": "ABCD2345", "doi": "10.1/x", "title": 'A "quoted" </script> \u2028 title', "published": "yes", "created": dt.datetime(2001, 1, 1).isoformat(), "source": "t"}
    s = scripts(meta, "body\u2028x")
    t("three scripts, data is ASCII", set(s) == {"1-preview", "2-write", "3-undo"} and all("\u2028" not in x for x in s.values()))
    t("only the write script creates, only undo trashes", ["new Zotero.Item" in s[k] for k in sorted(s)] == [False, True, False]
      and ["trashTx" in s[k] for k in sorted(s)] == [False, False, True] and "saveTx" not in s["1-preview"] + s["3-undo"])
    t("no script erases permanently", not any(re.search(r"erase|eraseTx|deleteTx", x) for x in s.values()))
    it = {"key": "ABCD2345", "doi": "10.1/x", "title": meta["title"], "notes": [], "year": 2020, "pdf": 1, "collections": []}
    real, leaks = leaks, (lambda x: ["private"] if "SECRETWORD" in x else [])
    t("clean note passes", gate(meta, "b", {"ABCD2345": it}) == ([], []))
    t("undeclared note refused", gate(dict(meta, published="no"), "b", {"ABCD2345": it})[0])
    t("embargoed content refused", gate(meta, "SECRETWORD", {"ABCD2345": it})[0])
    t("missing paper refused", gate(meta, "b", {})[0])
    t("renamed paper refused", gate(meta, "b", {"ABCD2345": dict(it, title="other")})[0])
    t("paper without DOI refused", gate(dict(meta, doi=""), "b", {"ABCD2345": dict(it, doi="")})[0])
    full = md_html(note_body(meta, "b"))
    wr = dict(it, notes=[{"key": "N", "html": full, "tags": [TAGS[0]]}])
    t("second write refused", gate(meta, "b", {"ABCD2345": wr})[0])
    dup = dict(it, key="DUPE2345")
    g = gate(meta, "b", {"ABCD2345": it, "DUPE2345": dup})
    t("duplicate entry is a caution, not a guess", not g[0] and g[1])
    t("note on a duplicate blocks", gate(meta, "b", {"ABCD2345": it, "DUPE2345": dict(wr, key="DUPE2345")})[0])
    t("verify: written", verify(meta, "b", {"ABCD2345": wr})[0])
    t("verify: absent", not verify(meta, "b", {"ABCD2345": it})[0])
    t("verify: edited", not verify(meta, "b2", {"ABCD2345": wr})[0])
    leaks = real
    t("a local path is refused", leaks("see /Users/x/file"))
    dl = Path(tempfile.mkdtemp()) / "deny.txt"; dl.write_text("Embargoedword\n")
    old_env = os.environ.get("ARTIFACTAUDIT_DENYLIST"); os.environ["ARTIFACTAUDIT_DENYLIST"] = str(dl)
    t("ordinary text is clean", not leaks("Km = 42.0 \u00b1 3.1 \u03bcM"))
    t("a denylisted term is refused, any case", leaks("the EMBARGOEDWORD here"))
    dl.write_text("")
    t("an empty denylist refuses instead of passing", leaks("ordinary"))
    os.environ["ARTIFACTAUDIT_DENYLIST"] = str(dl) + ".missing"
    t("a missing denylist refuses instead of passing", leaks("ordinary"))
    if old_env is None:
        os.environ.pop("ARTIFACTAUDIT_DENYLIST")
    else:
        os.environ["ARTIFACTAUDIT_DENYLIST"] = old_env
    d = Path(tempfile.mkdtemp())
    save_note(it, "one", True, "t", d); save_note(it, "two", True, "t", d)
    t("rewriting keeps the previous note", read_note("ABCD2345", d)[1] == "two" and len(list(d.glob("*.old.md"))) == 1)
    print(f"{ok}/{n} passed")
    return 0 if ok == n else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m artifactaudit.zotero_note", description=__doc__.split("\n")[0])
    ap.add_argument("--selftest", action="store_true"); ap.add_argument("--db", type=Path, default=DB)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status"); sub.add_parser("list")
    p = sub.add_parser("find"); p.add_argument("q")
    p = sub.add_parser("new"); p.add_argument("key"); p.add_argument("--body", type=Path, required=True); p.add_argument("--published", action="store_true")
    p = sub.add_parser("from-batch"); p.add_argument("batch", type=Path); p.add_argument("key"); p.add_argument("--published", action="store_true")
    for c in ("prepare", "verify"):
        sub.add_parser(c).add_argument("key")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.cmd:
        ap.print_help(); return 2
    if a.cmd == "status":
        try:
            r = urllib.request.urlopen("http://127.0.0.1:23119/connector/ping", timeout=3)
            v = r.headers.get("X-Zotero-Version", "?")
        except (urllib.error.URLError, OSError):
            print("Zotero is not running. Linking works; writing needs Zotero open."); return 0
        major = int(re.match(r"\d+", v).group()) if re.match(r"\d+", v) else 0
        print(f"Zotero {v} is running.")
        print("link : available (no change to Zotero)")
        print("write: on demand, by pasting a prepared script into Tools > Developer > Run JavaScript"
              if major < 10 else "write: this Zotero has an official local write API; this tool does not use it yet. "
              "The pasted scripts were tested on 7.0.4 only")
        return 0
    if a.cmd == "list":
        ms = sorted(x for x in NOTES.glob("*.md") if KEY.match(x.stem))
        all_ = items(a.db) if ms else {}
        for x in ms:
            meta, body = read_note(x.stem)
            print(f"{x.stem}  published={meta['published']}  {'in Zotero' if verify(meta, body, all_)[0] else 'local only'}  {meta['title'][:70]}")
        print(f"{len(ms)} notes in {NOTES}")
        return 0
    all_ = items(a.db)
    if a.cmd == "find":
        q = a.q.lower().strip()
        hit = [x for x in all_.values() if x["doi"] == q or all(w in x["title"].lower() for w in q.split())]
        print("\n".join(line(x) for x in hit[:20]) or "nothing found"); return 0 if hit else 1
    if not KEY.match(a.key):
        print(f"{a.key!r} is not a Zotero item key (8 characters); use find"); return 2
    if a.cmd in ("new", "from-batch"):
        it = all_.get(a.key)
        if it is None:
            print(f"no such paper in Zotero: {a.key}"); return 1
        body = a.body.read_text() if a.cmd == "new" else from_batch(a.batch, it)
        p = save_note(it, body, a.published, "file" if a.cmd == "new" else f"litbatch {a.batch.name}")
        for x in duplicates(all_, it):
            print("also in Zotero: " + line(x))
        print(f"local note saved; nothing written to Zotero.\n{p.with_suffix('.html').resolve()}"); return 0
    meta, body = read_note(a.key)
    if a.cmd == "verify":
        ok, why = verify(meta, body, all_)
        print(("OK    " if ok else "CHECK ") + why)
        with (NOTES / "ledger.jsonl").open("a") as f:
            f.write(json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), "key": a.key, "ok": ok, "what": why}, ensure_ascii=False) + "\n")
        return 0 if ok else 1
    no, warn = gate(meta, body, all_)
    for w in warn:
        print("caution: " + w)
    if no:
        print("refused:\n  - " + "\n  - ".join(no)); return 1
    d = NOTES / "scripts"
    d.mkdir(parents=True, exist_ok=True)
    for name, js in scripts(meta, body).items():
        (d / f"{a.key}-{name}.js").write_text(js)
    print(f"prepared for: {meta['title']}\nNothing has been written to Zotero. In Zotero: Tools > Developer > Run JavaScript,\n"
          f"tick 'Run as async function', paste 1-preview and run it; if it says it can write, paste 2-write.\n"
          f"Then: python -m artifactaudit.zotero_note verify {a.key}\nscripts: {d.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
