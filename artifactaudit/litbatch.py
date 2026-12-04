# lang:cjk-by-design -- the workbook is Chinese; code and comments are English.
"""litbatch — a frozen contract and an evidence gate for reading MANY papers into ONE comparable table.

The reading is done by a person or a model; this module does not read papers and does not call a model. It
freezes what was asked (documents x fields), checks each returned record against the paper's own text,
merges retries without letting a late attempt overwrite a newer one, and writes the workbook.

What it checks, beyond the shape of a record:
  * every field has exactly one of five states (supported / not_mentioned / not_applicable /
    insufficient_evidence / read_failed), and the states are not interchangeable;
  * every value carries a verbatim `quote`, a `locator` and a `basis` (author or analysis); a locator such as
    "Methods" is refused;
  * the quote must occur in that paper's own text; a quote found only in ANOTHER paper of the batch is
    reported as a ROW SWAP;
  * a number in a value that occurs nowhere in the paper's text is an error;
  * a milli- unit taken from a text that shows font-decoding damage is refused until the rendered page has
    been looked at (see `glyph_damage`);
  * a `compound` value carries SMILES + InChIKey, and the InChIKey is recomputed when RDKit is installed.

Limits, stated: a quote check proves the words are in the paper, not that they support the value. That
judgement stays with the reader, preferably a second, independent one.

CLI:
  python -m artifactaudit.litbatch init  BATCH_DIR --title T --preset enzyme --docs docs.tsv [--fields f.json]
  python -m artifactaudit.litbatch check BATCH_DIR
  python -m artifactaudit.litbatch export BATCH_DIR            # needs openpyxl; refuses while check reports errors
  python -m artifactaudit.litbatch --selftest
docs.tsv columns (tab, header row): file, text, doi, title. `text` = extracted text of the paper, for example
pdftotext output or a Zotero full-text cache.
The user interface of the workbook (sheet names, field labels, states) is Chinese.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

STATES = ("supported", "not_mentioned", "not_applicable", "insufficient_evidence", "read_failed")
LEVELS = ("fulltext", "abstract", "metadata", "unavailable")
STATUSES = ("completed", "partial", "failed")
TYPES = ("text", "number", "list", "boolean", "compound")
BASES = ("author", "analysis")
MAX_FIELDS, MAX_CUSTOM = 20, 10
MIN_QUOTE = 20          # letters after normalisation; shorter strings match by accident
MIN_SEGMENT = 12        # each side of an ellipsis
_MULTI = ("methods", "design", "results", "assay")   # fields that one sentence rarely covers

_STATE_TEXT = {"not_mentioned": "未提及", "not_applicable": "不适用",          # lang:cjk-by-design (UI labels)
               "insufficient_evidence": "证据不足（非全文）", "read_failed": "读取失败"}

# Field id -> (label, requirement, type). `enzyme` suits enzymology papers; `general` suits any experimental
# paper. A field the paper cannot have is `not_applicable`, never an invented value.
PRESETS: dict[str, list[tuple[str, str, str, str]]] = {
    "enzyme": [
        ("enzyme_identity", "酶与来源", "Enzyme name, organism, UniProt/GenBank accession as printed", "text"),
        ("reaction", "反应", "Substrate -> product and reaction class, incl. stereo/regiochemical outcome", "text"),
        ("substrate", "底物身份", "Principal substrate as a compound identity block", "compound"),
        ("product", "产物身份", "Principal product as a compound identity block", "compound"),
        ("product_evidence", "产物鉴定依据", "How identity was shown: authentic standard, NMR, HRMS; or not run", "text"),
        ("assay", "活性测定条件", "Buffer, pH, T, [E], [S], cofactor/metal, time, readout, n", "text"),
        ("kinetics", "动力学参数", "kcat, KM, kcat/KM each with unit, error, its definition and n", "text"),
        ("cofactor_metal", "辅因子与金属", "Cofactor and metal, and how they were established", "text"),
        ("structure", "结构", "PDB id, method, resolution, ligand state; or none", "text"),
        ("variants", "突变体与对照", "Variants, effect, and the folding/expression control used", "text"),
        ("mechanism_claim", "机理主张", "Proposed mechanism with the source's own modality kept", "text"),
        ("limits_author", "作者所述局限", "Limitations the authors state", "text"),
        ("limits_analysis", "分析所见局限", "Limits visible from the data, basis=analysis only", "text"),
    ],
    "general": [
        ("background", "研究背景", "Known state, gap, why this setting, what motivated the study", "text"),
        ("methods", "研究方法", "Objects, data sources, procedure, analysis; a method name alone is not enough", "text"),
        ("design", "实验设计", "Setting, sample size, groups/controls, exposure, outcomes, time points", "text"),
        ("question", "主要问题", "One to three questions or hypotheses actually answered", "text"),
        ("solution", "解决方案", "Framework or strategy: components, order, mechanism", "text"),
        ("novelty", "关键创新点", "What is new against which named baseline", "text"),
        ("findings", "主要发现", "Conclusions with direction and scope, strength matched to design", "text"),
        ("results", "实验结果", "Values with denominator, unit, group, time, uncertainty", "text"),
        ("metrics", "性能指标", "Metric, definition, unit, dataset/time point, value", "text"),
        ("comparison", "与现有方法对比", "Direct comparison on one basis; indirect is labelled indirect", "text"),
        ("application", "实际应用价值", "Scenario, user, condition; not beyond the result", "text"),
        ("limits_author", "作者所述局限", "Limitations the authors state", "text"),
        ("limits_analysis", "分析所见局限", "Limits visible from the data, basis=analysis only", "text"),
        ("improvements", "潜在改进空间", "Each tied to one specific limitation", "text"),
        ("future_author", "作者提出的后续", "Future work the authors state", "text"),
        ("future_analysis", "分析推导的后续", "Executable next steps from a gap, basis=analysis only", "text"),
        ("key_refs", "关键参考文献", "References that carry theory, method or baseline, with their role", "list"),
        ("extensions", "延伸研究方向", "Beyond the paper's own scope, basis=analysis only", "text"),
    ],
}

_GENERIC_LOCATOR = re.compile(
    r"^\s*(full ?text|whole paper|the paper|main text|methods?|results?|discussion|abstract|si|"
    r"全文|正文|方法|结果|讨论|摘要)(\s*[;；,、/]\s*(methods?|results?|discussion|abstract|si|方法|结果|讨论|摘要))*\s*$",
    re.I)
_INVIS = re.compile("[\u00ad\u200b-\u200d\u2060\ufeff]")
_INCHIKEY = re.compile(r"^[A-Z]{14}-[A-Z]{10}-[A-Z]$")


# --- normalisation ---------------------------------------------------------------------------------
def _tidy(s: str) -> str:
    """Case-folded text with invisible soft wraps, line-break hyphens and typographic variants removed."""
    s = _INVIS.sub("", s or "")
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"[‐-―−]", "-", s)
    s = re.sub(r"[‘’′]", "'", s)
    s = re.sub(r"[“”″]", '"', s)
    s = re.sub(r"(?<=[a-zA-Z])-[ \t]*\n[ \t]*(?=[a-z])", "", s)
    return s.replace("µ", "μ").casefold()


def _squash(s: str) -> str:
    return re.sub(r"[\s\-]+", "", _tidy(s))          # hyphens go too: line-break hyphenation is ambiguous


def _numbers(s: str) -> list[str]:
    """Numeric tokens worth checking: anything with a decimal point, or an integer of two digits or more."""
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", _tidy(s))
    return [n for n in re.findall(r"(?<![\w.])\d+(?:\.\d+)?", t) if "." in n or len(n) >= 2]


# Publisher fonts with a private encoding extract as the wrong letters: "+/-" as AE ligature or a control byte,
# superscript minus as A-grave, the degree sign as 8, and MICRO AS "m". The first three look broken; the last
# looks like a correct value 1000x too large, in pdftotext and in the Zotero cache alike. A value read
# this way stays consistent with the values derived from it, so arithmetic cannot catch it. The visible damage is the only warning.
_GLYPH = (("\u00c6 for +/-", re.compile(r"\d\s?\u00c6\s?\d")),
          ("\u00c0 for minus", re.compile(r"[A-Za-z\d]\s?\u00c0\s?\d")),
          ("8 for degree", re.compile(r"\d\s8\s?C\b")),
          ("control byte", re.compile(r"[\x01-\x08\x0b\x0e-\x1f]")))
_MILLI = re.compile(r"(?<![A-Za-z])m(?:M|mol|L|l|g|m|s|W|V|U|A)(?![A-Za-z])")


def glyph_damage(text: str) -> dict[str, int]:
    """Counts of font-decoding damage in extracted text; empty when none was seen (not proof of none)."""
    return {k: n for k, r in _GLYPH if (n := len(r.findall(text or "")))}


def quote_in(quote: str, squashed: str) -> bool:
    """True when every ellipsis-separated segment of `quote` occurs, in order, in the squashed text."""
    segs = [_squash(x) for x in re.split(r"\s*(?:\.\.\.|…)\s*", quote or "")]
    segs = [x for x in segs if x]
    if not segs or sum(map(len, segs)) < MIN_QUOTE or any(len(x) < MIN_SEGMENT for x in segs):
        return False
    at = 0
    for x in segs:
        i = squashed.find(x, at)
        if i < 0:
            return False
        at = i + len(x)
    return True


# --- batch definition ------------------------------------------------------------------------------
def document_id(doi: str, text: str) -> str:
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", (doi or "").strip().lower())
    return f"doi:{doi}" if doi else "sha256:" + hashlib.sha256((text or "").encode()).hexdigest()[:16]


def _digest(m: dict) -> str:
    core = {k: m[k] for k in ("batch_id", "documents", "fields")}
    return hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def make_fields(preset: str | None = None, only: list[str] | None = None, custom: list[dict] | None = None) -> list[dict]:
    rows = PRESETS[preset] if preset else []
    if only:
        known = {r[0] for r in rows}
        missing = [x for x in only if x not in known]
        if missing:
            raise ValueError(f"not in preset {preset!r}: {missing}")
        rows = [r for x in only for r in rows if r[0] == x]
    out = [{"field_id": i, "label": l, "requirement": q, "type": t, "source": "preset"} for i, l, q, t in rows]
    custom = custom or []
    if len(custom) > MAX_CUSTOM:
        raise ValueError(f"{len(custom)} custom fields; the limit is {MAX_CUSTOM}")
    for n, c in enumerate(custom, 1):
        label, typ = (c.get("label") or "").strip(), c.get("type", "text")
        if not 2 <= len(label) <= 20:
            raise ValueError(f"custom label must be 2-20 characters: {label!r}")
        if not (c.get("requirement") or "").strip() or len(c["requirement"]) > 100:
            raise ValueError(f"custom field {label!r} needs a requirement of 1-100 characters")
        if typ not in TYPES:
            raise ValueError(f"custom field {label!r}: type {typ!r} not in {TYPES}")
        out.append({"field_id": f"custom_{n}", "label": label, "requirement": c["requirement"].strip(),
                    "type": typ, "source": "custom"})
    labels = [f["label"] for f in out]
    if len(set(labels)) != len(labels):
        raise ValueError("duplicate field label")
    if not out:
        raise ValueError("no fields selected")
    if len(out) > MAX_FIELDS:
        raise ValueError(f"{len(out)} fields; the limit is {MAX_FIELDS}. Drop some; none is cut silently")
    for n, f in enumerate(out):
        f["order"] = n
    return out


def make_manifest(title: str, docs: list[dict], fields: list[dict], batch_id: str | None = None) -> dict:
    """docs: [{file, text, doi, title}] where `text` is a path to extracted text (may be empty)."""
    out, seen = [], {}
    for d in docs:
        p = Path(d["text"]).expanduser() if d.get("text") else None
        body = p.read_text(errors="ignore") if p and p.exists() else ""
        did = document_id(d.get("doi", ""), body or d.get("file", ""))
        if did in seen:
            raise ValueError(f"same document twice: {did} ({seen[did]} and {d.get('file')})")
        seen[did] = d.get("file")
        out.append({"document_id": did, "file_name": d.get("file", ""), "initial_title": d.get("title", ""),
                    "doi": d.get("doi", ""), "text_path": str(p) if p else "",
                    "text_sha256": hashlib.sha256(body.encode()).hexdigest() if body else ""})
    m = {"batch_id": batch_id or "B" + _dt.datetime.now().strftime("%Y%m%d-%H%M%S"), "title": title,
         "created": _dt.datetime.now().isoformat(timespec="seconds"), "documents": out, "fields": fields}
    m["frozen_sha256"] = _digest(m)
    return m


# --- merge (retry safety) --------------------------------------------------------------------------
def merge_attempts(attempts: list[dict], redo: set[tuple[str, str]] | None = None) -> tuple[dict, list[str]]:
    """Fold attempts into one record per document, keyed on document_id + field_id.

    Attempts apply in `attempt` order whatever order they arrived in. A field already `supported` is locked
    unless (document_id, field_id) is in `redo`; so a late or repeated attempt can only fill gaps."""
    redo, out, log = redo or set(), {}, []
    seen: set[tuple[str, int]] = set()
    for a in sorted(attempts, key=lambda r: (r.get("document_id", ""), int(r.get("attempt", 1)))):
        did, n = a.get("document_id", ""), int(a.get("attempt", 1))
        if (did, n) in seen:
            log.append(f"{did}: attempt {n} appears twice; the second copy was ignored")
            continue
        seen.add((did, n))
        cur = out.get(did)
        if cur is None:
            out[did] = json.loads(json.dumps(a))
            continue
        for k in ("evidence_level", "status", "verified_title", "error"):
            if k in a:
                cur[k] = a[k]
        for fid, v in (a.get("fields") or {}).items():
            old = cur.setdefault("fields", {}).get(fid)
            if old and old.get("state") == "supported" and (did, fid) not in redo:
                log.append(f"{did}/{fid}: locked, attempt {n} not applied")
                continue
            cur["fields"][fid] = json.loads(json.dumps(v))
        cur["attempt"] = n
    return out, log


# --- checks ----------------------------------------------------------------------------------------
def _flat(v) -> str:
    if isinstance(v, dict):
        return " ".join(_flat(x) for k, x in v.items() if k not in ("smiles", "inchikey"))
    if isinstance(v, (list, tuple)):
        return " ".join(_flat(x) for x in v)
    return "" if isinstance(v, bool) or v is None else str(v)


def _smiles_validate(smiles: str) -> dict:
    """{ok, inchikey} via RDKit when it is installed; otherwise ok=False with error 'rdkit unavailable'."""
    try:
        from rdkit import Chem
        from rdkit.Chem import inchi
    except Exception as e:
        return {"ok": False, "error": f"rdkit unavailable: {e}"}
    m = Chem.MolFromSmiles(smiles or "")
    if m is None:
        return {"ok": False, "error": "invalid SMILES"}
    return {"ok": True, "inchikey": inchi.MolToInchiKey(m) if inchi.INCHI_AVAILABLE else None}


def _check_compound(v) -> list[tuple[str, str]]:
    if not isinstance(v, dict) or not v.get("name"):
        return [("ERROR", "compound value must be {name, smiles, inchikey}")]
    smi, key = v.get("smiles"), v.get("inchikey")
    if not smi or not key:
        return [("ERROR", "compound without SMILES + InChIKey")]
    if not _INCHIKEY.match(key):
        return [("ERROR", f"malformed InChIKey {key!r}")]
    try:
        r = _smiles_validate(smi)
    except Exception as e:
        return [("WARN", f"InChIKey not recomputed: {e}")]
    if not r.get("ok"):
        return [("WARN" if "rdkit unavailable" in str(r.get("error", "")) else "ERROR",
                 f"SMILES not validated: {r.get('error') or r.get('note')}")]
    if not r.get("inchikey"):
        return [("WARN", "InChIKey not recomputed: no InChI layer")]
    return [] if r["inchikey"] == key else [("ERROR", f"InChIKey {key} != recomputed {r['inchikey']}")]


def check(manifest: dict, records: dict[str, dict], texts: dict[str, str]) -> list[dict]:
    """Every finding as {level, code, document_id, field_id, message}. Empty ERROR set = deliverable."""
    out: list[dict] = []

    def add(level, code, did, fid, msg):
        out.append({"level": level, "code": code, "document_id": did, "field_id": fid, "message": msg})

    if manifest.get("frozen_sha256") != _digest(manifest):
        add("ERROR", "FROZEN", "", "", "batch definition changed after it was frozen; start a new batch")
    docs = {d["document_id"]: d for d in manifest["documents"]}
    fields = {f["field_id"]: f for f in manifest["fields"]}
    if len(docs) != len(manifest["documents"]):
        add("ERROR", "DUP_DOC", "", "", "document_id not unique")
    squash = {d: _squash(t) for d, t in texts.items()}
    for did, d in docs.items():
        body = texts.get(did, "")
        if d.get("text_sha256") and hashlib.sha256(body.encode()).hexdigest() != d["text_sha256"]:
            add("ERROR", "TEXT_CHANGED", did, "", "source text differs from the one that was frozen")
    for did in records:
        if did not in docs:
            add("ERROR", "UNKNOWN_DOC", did, "", "record for a document that is not in the batch")
    for did in docs:
        r = records.get(did)
        if r is None:
            add("ERROR", "NO_RECORD", did, "", "no record; a failed read is recorded as status=failed")
            continue
        level, status = r.get("evidence_level"), r.get("status")
        if level not in LEVELS:
            add("ERROR", "LEVEL", did, "", f"evidence_level {level!r} not in {LEVELS}")
        if status not in STATUSES:
            add("ERROR", "STATUS", did, "", f"status {status!r} not in {STATUSES}")
        if status == "failed" and not r.get("error"):
            add("ERROR", "FAILED_NO_STAGE", did, "", "failed without an error stage")
        have_text = bool(squash.get(did))
        if level in ("fulltext", "abstract") and not have_text:
            add("ERROR", "NO_TEXT", did, "", f"evidence_level={level} but no extracted text to check against")
        if status != "failed" and have_text:
            vt = _squash(r.get("verified_title", ""))
            if not vt:
                add("ERROR", "TITLE", did, "", "verified_title missing")
            elif vt not in squash[did][:20000]:
                add("ERROR", "TITLE", did, "", "verified_title not found in the first part of this paper's text")
        got = r.get("fields") or {}
        for fid in got:
            if fid not in fields:
                add("ERROR", "EXTRA_FIELD", did, fid, "field is not in the frozen definition")
        n_read_failed = 0
        for fid, f in fields.items():
            v = got.get(fid)
            if v is None:
                add("ERROR", "MISSING_FIELD", did, fid, "selected field absent from the record")
                continue
            st, val, ev = v.get("state"), v.get("value"), v.get("evidence") or []
            if st not in STATES:
                add("ERROR", "STATE", did, fid, f"state {st!r} not in {STATES}")
                continue
            n_read_failed += st == "read_failed"
            if st in ("not_mentioned", "read_failed") and val not in (None, "", []):
                add("ERROR", "STATE_VALUE", did, fid, f"state {st} must not carry a value")
            if st == "insufficient_evidence" and level == "fulltext":
                add("ERROR", "STATE_LEVEL", did, fid, "insufficient_evidence is for abstract/metadata; "
                                                      "with full text use not_mentioned or not_applicable")
            if st == "not_mentioned" and level != "fulltext":
                add("WARN", "STATE_LEVEL", did, fid, "not_mentioned without full text: say insufficient_evidence")
            if st == "not_applicable" and not v.get("reason"):
                add("ERROR", "NO_REASON", did, fid, "not_applicable needs a reason")
            if st not in ("supported", "insufficient_evidence") or val in (None, "", []):
                if st == "supported":
                    add("ERROR", "EMPTY", did, fid, "supported without a value")
                continue
            # --- a value is present: it must be evidenced and typed
            if not ev:
                add("ERROR", "NO_EVIDENCE", did, fid, "value without evidence")
            for e in ev:
                q, loc, basis = e.get("quote", ""), (e.get("locator") or "").strip(), e.get("basis", "author")
                if basis not in BASES:
                    add("ERROR", "BASIS", did, fid, f"basis {basis!r} not in {BASES}")
                if not loc:
                    add("ERROR", "LOCATOR", did, fid, "evidence without a locator")
                elif _GENERIC_LOCATOR.match(loc):
                    add("ERROR", "LOCATOR", did, fid, f"locator {loc!r} is too general to check")
                if level == "metadata" and not have_text:
                    continue
                if not quote_in(q, squash.get(did, "")):
                    other = [o for o, t in squash.items() if o != did and quote_in(q, t)]
                    if other:
                        add("ERROR", "ROW_SWAP", did, fid, f"quote belongs to another paper in the batch: {other[0]}")
                    elif len(_squash(q)) < MIN_QUOTE:
                        add("ERROR", "QUOTE_SHORT", did, fid, f"quote under {MIN_QUOTE} characters proves nothing")
                    else:
                        add("ERROR", "QUOTE_NOT_FOUND", did, fid, f"quote not in this paper's text: {q[:40]!r}")
            if fid.endswith("_analysis") and any(e.get("basis", "author") != "analysis" for e in ev):
                add("ERROR", "BASIS", did, fid, "analysis field must be marked basis=analysis")
            if fid.endswith("_author") and any(e.get("basis", "author") != "author" for e in ev):
                add("ERROR", "BASIS", did, fid, "author field cannot rest on analysis")
            t = f["type"]
            if t == "number":
                ok = (isinstance(val, dict) and val.get("unit") is not None
                      and any(isinstance(val.get(k), (int, float)) and not isinstance(val.get(k), bool)
                              for k in ("value", "low", "high")))
                if not ok:
                    add("ERROR", "TYPE", did, fid, "number must be {value | low/high, unit}")
            elif t == "list" and not isinstance(val, list):
                add("ERROR", "TYPE", did, fid, "list expected")
            elif t == "boolean" and not isinstance(val, bool):
                add("ERROR", "TYPE", did, fid, "boolean expected")
            elif t == "compound":
                for lv, msg in _check_compound(val):
                    add(lv, "COMPOUND", did, fid, msg)
            elif t == "text" and not isinstance(val, str):
                add("ERROR", "TYPE", did, fid, "text expected")
            if have_text and _MILLI.search(_flat(val)) and not any(e.get("page_seen") for e in ev):
                dmg = glyph_damage(texts[did])
                if dmg:
                    add("ERROR", "GLYPH", did, fid, f"milli- unit from a text with damaged glyphs {dmg}: it may be "
                                                    "micro. Look at the page, then set page_seen on the evidence")
                elif not re.search("[\u00b5\u03bc]", texts[did]):
                    add("WARN", "GLYPH", did, fid, "milli- unit from a text with no micro sign anywhere; check the page")
            if have_text:
                flat = re.sub(r"(?<=\d),(?=\d{3}\b)", "", _tidy(texts[did]))
                q_all = re.sub(r"(?<=\d),(?=\d{3}\b)", "", _tidy(" ".join(e.get("quote", "") for e in ev)))
                for n in dict.fromkeys(_numbers(_flat(val))):
                    rx = re.compile(r"(?<![\d.])" + re.escape(n) + r"(?!\d|\.\d)")
                    if not rx.search(flat):
                        add("ERROR", "NUMBER", did, fid, f"{n} occurs nowhere in this paper's text")
                    elif not rx.search(q_all):
                        add("WARN", "NUMBER", did, fid, f"{n} is in the paper but not in any quote for this field")
            if level == "fulltext" and fid in _MULTI and len(ev) < 2:
                add("WARN", "THIN", did, fid, "one evidence point from a full text; say more only if it is there")
        if status == "completed" and n_read_failed:
            add("ERROR", "STATUS", did, "", "completed but some fields are read_failed; use partial")
    return out


# --- io --------------------------------------------------------------------------------------------
def load(batch: Path) -> tuple[dict, dict, dict, list[str]]:
    m = json.loads((batch / "manifest.json").read_text())
    attempts = [json.loads(p.read_text()) for p in sorted((batch / "records").glob("*.json"))]
    redo = set()
    if (batch / "redo.json").exists():
        redo = {tuple(x) for x in json.loads((batch / "redo.json").read_text())}
    recs, log = merge_attempts(attempts, redo)
    texts = {}
    for d in m["documents"]:
        p = Path(d["text_path"]) if d["text_path"] else None
        texts[d["document_id"]] = p.read_text(errors="ignore") if p and p.exists() else ""
    return m, recs, texts, log


def _cell(v: dict | None) -> str | float | bool:
    if v is None:
        return ""
    st, val = v.get("state"), v.get("value")
    if st != "supported":
        t = _STATE_TEXT.get(st, str(st))
        if v.get("reason"):
            t += "：" + v["reason"]
        return f"{t}｜{_flat(val)}" if val not in (None, "", []) else t
    if isinstance(val, dict) and "smiles" in val:
        return f"{val.get('name')} | {val.get('smiles')} | {val.get('inchikey')}"
    if isinstance(val, dict) and "unit" in val:
        x = val.get("value")
        if x is None:
            x = f"{val.get('low', '')}–{val.get('high', '')}"
        return f"{x} {val['unit']}".strip()
    if isinstance(val, list):
        return "\n".join(_flat(x) for x in val)
    return val


def export_xlsx(m: dict, recs: dict, findings: list[dict], path: Path) -> dict:
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    def put(ws, rows):
        for r, row in enumerate(rows, 1):
            for c, v in enumerate(row, 1):
                cell = ws.cell(r, c)
                cell.value = v
                if isinstance(v, str):
                    cell.data_type = "s"            # paper text beginning with "=" is text, not a formula
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                if r == 1:
                    cell.font = Font(bold=True)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for c in range(1, ws.max_column + 1):
            w = max(len(str(ws.cell(r, c).value or "")) for r in range(1, ws.max_row + 1))
            ws.column_dimensions[get_column_letter(c)].width = min(60, max(12, w * 0.9))

    fs = sorted(m["fields"], key=lambda f: f["order"])
    wb = Workbook()
    main, ev, info, fail = wb.active, wb.create_sheet("逐字段证据"), wb.create_sheet("批次说明"), wb.create_sheet("失败与重试")
    main.title = "批量阅读结果"
    rows = [["文献 ID", "题名", "文件名", "证据等级", "提取状态"] + [f["label"] for f in fs] + ["证据位置"]]
    evr = [["文献 ID", "字段 ID", "字段", "状态", "字段值", "依据", "证据位置", "原文摘句"]]
    for d in m["documents"]:
        r = recs.get(d["document_id"], {})
        got = r.get("fields") or {}
        locs = []
        for f in fs:
            v = got.get(f["field_id"]) or {}
            ls = [e.get("locator", "") for e in v.get("evidence") or []]
            if ls:
                locs.append(f"{f['label']}：" + "；".join(dict.fromkeys(ls)))
            for e in v.get("evidence") or [{}]:
                evr.append([d["document_id"], f["field_id"], f["label"], v.get("state", ""), _cell(v),
                            {"author": "作者", "analysis": "分析判断"}.get(e.get("basis", "author")) if e else "",
                            e.get("locator", ""), e.get("quote", "")])
        rows.append([d["document_id"], r.get("verified_title") or d["initial_title"], d["file_name"],
                     r.get("evidence_level", ""), r.get("status", "")]
                    + [_cell(got.get(f["field_id"])) for f in fs] + ["\n".join(locs)])
    put(main, rows)
    put(ev, evr)
    st = [recs.get(d["document_id"], {}).get("status") for d in m["documents"]]
    lv = [recs.get(d["document_id"], {}).get("evidence_level") for d in m["documents"]]
    warn = sum(f["level"] == "WARN" for f in findings)
    put(info, [["项目", "内容"], ["批次", m["batch_id"]], ["主题", m["title"]], ["建立时间", m["created"]],
               ["文献数", len(m["documents"])]]
        + [[f"状态 {s}", st.count(s)] for s in STATUSES] + [[f"证据等级 {x}", lv.count(x)] for x in LEVELS]
        + [["未消除的提醒（WARN）", warn], ["定义指纹", m["frozen_sha256"]]]
        + [[f"字段 {f['field_id']}（{f['source']}）", f"{f['label']}：{f['requirement']} [{f['type']}]"] for f in fs])
    bad = [[d["document_id"], d["file_name"], recs.get(d["document_id"], {}).get("status", ""),
            recs.get(d["document_id"], {}).get("error") or "", recs.get(d["document_id"], {}).get("attempt", 1)]
           for d in m["documents"] if recs.get(d["document_id"], {}).get("status") != "completed"]
    put(fail, [["文献 ID", "文件名", "当前状态", "失败阶段", "第几次尝试"]] + (bad or [["无失败记录", "", "", "", ""]]))
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    # read back: the file on disk is what gets delivered
    back = load_workbook(path)["批量阅读结果"]
    ids = [back.cell(r, 1).value for r in range(2, back.max_row + 1)]
    want = [d["document_id"] for d in m["documents"]]
    if ids != want:
        raise RuntimeError(f"workbook rows differ from the batch: {len(ids)} vs {len(want)}")
    head = [back.cell(1, c).value for c in range(6, 6 + len(fs))]
    if head != [f["label"] for f in fs]:
        raise RuntimeError("workbook columns differ from the frozen field order")
    if any(back.cell(r, c).data_type == "f" for r in range(1, back.max_row + 1) for c in range(1, back.max_column + 1)):
        raise RuntimeError("a formula cell appeared")
    return {"ok": True, "path": str(path), "rows": len(ids), "evidence_rows": len(evr) - 1}


# --- selftest --------------------------------------------------------------------------------------
def selftest() -> int:
    import copy
    import tempfile
    tmp = Path(tempfile.mkdtemp())
    t1 = ("Alpha enzyme hydrolyses an ester\nMethods. Assays contained 50 mM HEPES pH 7.5 and 2 μM enzyme at 30 °C.\n"
          "Results. The turnover number was 4.6 min−1 under satu-\nrating substrate, consistent with one active site.\n")
    t2 = ("Beta enzyme oxidises a thiol\nMethods. Reactions were quenched with acid after 15 min at 25 °C in phosphate buffer.\n"
          "Results. No product was detected with the variant under these conditions.\n")
    (tmp / "a.txt").write_text(t1); (tmp / "b.txt").write_text(t2)
    fields = make_fields("general", ["methods", "results", "limits_analysis"],
                         [{"label": "温度", "requirement": "assay temperature", "type": "number"}])
    m = make_manifest("t", [{"file": "a.pdf", "text": str(tmp / "a.txt"), "doi": "10.1000/a", "title": "A"},
                            {"file": "b.pdf", "text": str(tmp / "b.txt"), "doi": "", "title": "B"}], fields, "B1")
    ida, idb = (d["document_id"] for d in m["documents"])
    texts = {ida: t1, idb: t2}

    def ev(q, loc="Methods, p. 2", basis="author"):
        return {"locator": loc, "quote": q, "basis": basis}
    good = {
        ida: {"document_id": ida, "attempt": 1, "evidence_level": "fulltext", "status": "completed",
              "verified_title": "Alpha enzyme hydrolyses an ester", "error": None, "fields": {
                  "methods": {"state": "supported", "value": "50 mM HEPES pH 7.5, 30 °C",
                              "evidence": [ev("Assays contained 50 mM HEPES pH 7.5 and 2 µM enzyme at 30 °C")]},
                  "results": {"state": "supported", "value": "kcat 4.6 min-1",
                              "evidence": [ev("turnover number was 4.6 min-1 under saturating substrate", "Results, p. 3")]},
                  "limits_analysis": {"state": "not_mentioned"},
                  "custom_1": {"state": "supported", "value": {"value": 30, "unit": "°C"},
                               "evidence": [ev("2 μM enzyme at 30 °C")] * 1 + [ev("HEPES pH 7.5 and 2 μM enzyme at 30 °C")]}}},
        idb: {"document_id": idb, "attempt": 1, "evidence_level": "fulltext", "status": "completed",
              "verified_title": "Beta enzyme oxidises a thiol", "error": None, "fields": {
                  "methods": {"state": "supported", "value": "quenched after 15 min",
                              "evidence": [ev("Reactions were quenched with acid … in phosphate buffer")]},
                  "results": {"state": "supported", "value": "no product detected",
                              "evidence": [ev("No product was detected with the variant", "Results, p. 4")]},
                  "limits_analysis": {"state": "supported", "value": "one time point only",
                                      "evidence": [ev("quenched with acid after 15 min", "Methods, p. 2", "analysis")]},
                  "custom_1": {"state": "not_mentioned"}}}}
    good[ida]["fields"]["custom_1"]["evidence"] = [ev("HEPES pH 7.5 and 2 μM enzyme at 30 °C")]
    n_ok = n = 0

    def case(name, want, recs, man=m, tx=texts):
        nonlocal n, n_ok
        errs = {f["code"] for f in check(man, recs, tx) if f["level"] == "ERROR"}
        ok = errs == want
        n += 1; n_ok += ok
        print(("[ok]   " if ok else "[FAIL] ") + f"{name}: expected {sorted(want) or 'clean'}, got {sorted(errs) or 'clean'}")

    def mut(fn):
        r = copy.deepcopy(good); fn(r); return r
    F = lambda r, d, f: r[d]["fields"][f]
    case("clean batch", set(), good)
    case("row swap", {"ROW_SWAP", "NUMBER"}, mut(lambda r: r[ida]["fields"].__setitem__("methods", copy.deepcopy(F(good, idb, "methods")))))
    case("invented quote", {"QUOTE_NOT_FOUND"}, mut(lambda r: F(r, idb, "results")["evidence"][0].__setitem__("quote", "The product was formed in excellent yield overall")))
    case("short quote", {"QUOTE_SHORT"}, mut(lambda r: F(r, idb, "results")["evidence"][0].__setitem__("quote", "No product")))
    case("segments reversed", {"QUOTE_NOT_FOUND"}, mut(lambda r: F(r, idb, "methods")["evidence"][0].__setitem__("quote", "in phosphate buffer … Reactions were quenched with acid")))
    case("wrong number", {"NUMBER"}, mut(lambda r: F(r, ida, "results").__setitem__("value", "kcat 4.7 min-1")))
    case("wrong number, prefix trap", {"NUMBER"}, mut(lambda r: F(r, ida, "results").__setitem__("value", "kcat 4.61 min-1")))
    case("generic locator", {"LOCATOR"}, mut(lambda r: F(r, ida, "results")["evidence"][0].__setitem__("locator", "Methods; Results")))
    case("no locator", {"LOCATOR"}, mut(lambda r: F(r, ida, "results")["evidence"][0].__setitem__("locator", "")))
    case("missing field", {"MISSING_FIELD"}, mut(lambda r: r[ida]["fields"].pop("results")))
    case("extra field", {"EXTRA_FIELD"}, mut(lambda r: r[ida]["fields"].__setitem__("summary", {"state": "not_mentioned"})))
    case("bad state", {"STATE"}, mut(lambda r: F(r, ida, "limits_analysis").__setitem__("state", "unknown")))
    case("value under not_mentioned", {"STATE_VALUE"}, mut(lambda r: F(r, ida, "limits_analysis").__setitem__("value", "probably small")))
    case("supported but empty", {"EMPTY"}, mut(lambda r: F(r, ida, "results").__setitem__("value", "")))
    case("value without evidence", {"NO_EVIDENCE"}, mut(lambda r: F(r, idb, "results").__setitem__("evidence", [])))
    case("analysis passed off as author", {"BASIS"}, mut(lambda r: F(r, idb, "limits_analysis")["evidence"][0].__setitem__("basis", "author")))
    case("insufficient_evidence with full text", {"STATE_LEVEL"}, mut(lambda r: F(r, ida, "limits_analysis").__setitem__("state", "insufficient_evidence")))
    case("not_applicable without reason", {"NO_REASON"}, mut(lambda r: F(r, ida, "limits_analysis").__setitem__("state", "not_applicable")))
    case("read_failed inside completed", {"STATUS"}, mut(lambda r: F(r, ida, "limits_analysis").__setitem__("state", "read_failed")))
    case("failed without stage", {"FAILED_NO_STAGE"}, mut(lambda r: r[ida].__setitem__("status", "failed")))
    case("wrong title", {"TITLE"}, mut(lambda r: r[ida].__setitem__("verified_title", "Beta enzyme oxidises a thiol")))
    case("number type without unit", {"TYPE"}, mut(lambda r: F(r, ida, "custom_1").__setitem__("value", 30)))
    case("missing record", {"NO_RECORD"}, {ida: good[ida]})
    case("unknown document", {"UNKNOWN_DOC"}, mut(lambda r: r.__setitem__("doi:x", copy.deepcopy(good[idb]))))
    m2 = copy.deepcopy(m); m2["fields"][0]["label"] = "renamed"
    case("definition edited after freeze", {"FROZEN"}, good, m2)
    case("source text edited after freeze", {"TEXT_CHANGED"}, good, m, {ida: t1 + "x", idb: t2})
    case("claims full text, has none", {"NO_TEXT", "TEXT_CHANGED", "QUOTE_NOT_FOUND"}, good, m, {ida: "", idb: t2})
    # glyph damage: micro extracted as "m"
    t3 = t1.replace("2 \u03bcM", "2 mM").replace("4.6 min\u22121", "4.6 \u00c6 0.2 min\u00c01")
    (tmp / "a.txt").write_text(t3)
    m3 = make_manifest("t", [{"file": "a.pdf", "text": str(tmp / "a.txt"), "doi": "10.1000/a"}], fields, "B3")
    (tmp / "a.txt").write_text(t1)
    r3 = {ida: copy.deepcopy(good[ida])}
    r3[ida]["fields"]["methods"]["evidence"] = [ev("Assays contained 50 mM HEPES pH 7.5 and 2 mM enzyme")]
    r3[ida]["fields"]["results"] = {"state": "supported", "value": "4.6", "evidence": [ev("The turnover number was 4.6 \u00c6 0.2", "Results, p. 3")]}
    r3[ida]["fields"]["custom_1"]["evidence"] = [ev("HEPES pH 7.5 and 2 mM enzyme at 30 \u00b0C")]
    case("milli unit from damaged text", {"GLYPH"}, r3, m3, {ida: t3})
    r3b = copy.deepcopy(r3); r3b[ida]["fields"]["methods"]["evidence"][0]["page_seen"] = "p. 2, 400 dpi"
    case("same, after the page was looked at", set(), r3b, m3, {ida: t3})
    # compound identity
    for nm, smi, key, want in (("right", "OC(=O)c1ccccc1", "WPYMKLBDIGXBTP-UHFFFAOYSA-N", set()),
                               ("wrong key", "OC(=O)c1ccccc1", "AAAAAAAAAAAAAA-UHFFFAOYSA-N", {"ERROR"}),
                               ("no key", "OC(=O)c1ccccc1", "", {"ERROR"})):
        got = {lv for lv, _ in _check_compound({"name": "benzoic acid", "smiles": smi, "inchikey": key})}
        n += 1
        if "WARN" in got and nm != "no key":
            print(f"[skip] compound {nm}: RDKit not importable here"); n -= 1; continue
        ok = got == want; n_ok += ok
        print(("[ok]   " if ok else "[FAIL] ") + f"compound {nm}: {sorted(got) or 'clean'}")
    # merge: completed fields locked, late attempt ignored, redo honoured, arrival order irrelevant
    a2 = copy.deepcopy(good[ida]); a2["attempt"] = 2
    a2["fields"] = {"results": {"state": "supported", "value": "OTHER"},
                    "limits_analysis": {"state": "not_applicable", "reason": "x"}}
    fw, _ = merge_attempts([good[ida], a2]); bw, _ = merge_attempts([a2, good[ida]])
    rd, _ = merge_attempts([good[ida], a2], {(ida, "results")})
    for nm, ok in (("locked field kept", fw[ida]["fields"]["results"]["value"] == "kcat 4.6 min-1"),
                   ("gap filled by retry", fw[ida]["fields"]["limits_analysis"]["state"] == "not_applicable"),
                   ("arrival order irrelevant", fw == bw),
                   ("redo overrides the lock", rd[ida]["fields"]["results"]["value"] == "OTHER")):
        n += 1; n_ok += ok
        print(("[ok]   " if ok else "[FAIL] ") + nm)
    for nm, fn in (("too many fields", lambda: make_fields("general", None, [{"label": f"字段{i}", "requirement": "x"} for i in range(3)])),
                   ("duplicate label", lambda: make_fields("general", ["methods"], [{"label": "研究方法", "requirement": "x"}])),
                   ("same DOI twice", lambda: make_manifest("t", [{"file": "a", "text": "", "doi": "10.1/x"}, {"file": "b", "text": "", "doi": "https://doi.org/10.1/X"}], fields))):
        n += 1
        try:
            fn(); print(f"[FAIL] {nm}: accepted")
        except ValueError:
            n_ok += 1; print(f"[ok]   {nm}: refused")
    try:
        g = copy.deepcopy(good); F(g, idb, "results")["value"] = "=1+1 no product"
        r = export_xlsx(m, g, [], tmp / "o.xlsx"); n += 1; n_ok += r["rows"] == 2
        print(f"[ok]   workbook read back: {r['rows']} rows, formula-like text kept as text")
    except ImportError:
        print("[skip] workbook: openpyxl not installed (pip install openpyxl)")
    print(f"{n_ok}/{n} passed")
    return 0 if n_ok == n else 1


def main(argv: list[str] | None = None) -> int:
    if "--selftest" in (argv or sys.argv[1:]):
        return selftest()
    ap = argparse.ArgumentParser(prog="litbatch", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("batch", type=Path); p.add_argument("--title", required=True)
    p.add_argument("--docs", type=Path, required=True); p.add_argument("--preset", choices=sorted(PRESETS))
    p.add_argument("--only", help="comma-separated preset field ids, in order")
    p.add_argument("--fields", type=Path, help="JSON list of custom fields")
    for c in ("check", "export"):
        q = sub.add_parser(c); q.add_argument("batch", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "init":
        if (a.batch / "manifest.json").exists():
            print(f"refused: {a.batch}/manifest.json exists; a frozen batch is not redefined"); return 2
        lines = [l.split("\t") for l in a.docs.read_text().splitlines() if l.strip()]
        docs = [dict(zip(lines[0], l)) for l in lines[1:]]
        custom = json.loads(a.fields.read_text()) if a.fields else None
        try:
            m = make_manifest(a.title, docs, make_fields(a.preset, a.only.split(",") if a.only else None, custom))
        except ValueError as e:
            print(f"refused: {e}"); return 2
        (a.batch / "records").mkdir(parents=True, exist_ok=True)
        (a.batch / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=1))
        print(f"frozen {m['batch_id']}: {len(m['documents'])} documents x {len(m['fields'])} fields")
        for d in m["documents"]:
            print(f"  {d['document_id']}\t{'text' if d['text_sha256'] else 'NO TEXT'}\t{d['initial_title'][:60]}")
        return 0
    m, recs, texts, log = load(a.batch)
    fs = check(m, recs, texts)
    errs = [f for f in fs if f["level"] == "ERROR"]
    for x in log:
        print("merge  " + x)
    for f in fs:
        print(f"{f['level']:5} {f['code']:15} {f['document_id']} {f['field_id']}: {f['message']}")
    print(f"{len(errs)} errors, {len(fs) - len(errs)} warnings; {len(recs)}/{len(m['documents'])} documents recorded")
    if errs or a.cmd == "check":
        if errs and a.cmd == "export":
            print("refused: fix the errors first; nothing was written")
        return 1 if errs else 0
    print(json.dumps(export_xlsx(m, recs, fs, a.batch / f"{m['batch_id']}.xlsx"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
