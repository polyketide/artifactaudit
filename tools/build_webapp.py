#!/usr/bin/env python3
"""Build the dual-mode Pyodide WASM Integrity Auditor + Interactive Citation Map site for artifactaudit."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def build(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO / "examples/demo/citation_map.html", out_dir / "citation_map.html")

    pkg_files = {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted((REPO / "artifactaudit").glob("*.py"))
        if p.name in ("__init__.py", "xref.py", "reconcile.py", "induction.py", "egress.py")
    }
    main_md = (REPO / "examples/demo/draft_main.md").read_text(encoding="utf-8")
    si_md = (REPO / "examples/demo/draft_si.md").read_text(encoding="utf-8")
    rep0 = json.loads((REPO / "examples/demo/audit_report.json").read_text(encoding="utf-8"))

    vfs_json = json.dumps(pkg_files).replace("</", r"<\/")
    rep_json = json.dumps(rep0, indent=2).replace("</", r"<\/")

    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>artifactaudit — Live Research Integrity Auditor &amp; Citation Graph</title>
<style>
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{background:#f1f5f9;color:#0f172a;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Hiragino Sans","Noto Sans JP",sans-serif;padding:20px}}
  .wrap{{max-width:1200px;margin:0 auto}}
  .hdr{{background:#0f172a;color:#f8fafc;padding:18px 22px;border-radius:12px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;margin-bottom:16px}}
  .hdr h1{{font-size:18px;font-weight:700}}
  .sub{{font-size:12.5px;color:#94a3b8;margin-top:4px}}
  .pill{{font-size:11.5px;padding:4px 10px;border-radius:999px;background:#1e293b;border:1px solid #334155;color:#38bdf8;font-family:monospace}}
  .pill.ready{{color:#4ade80;border-color:#166534;background:rgba(22,101,52,0.25)}}
  .btn{{border:1px solid #475569;background:#1e293b;color:#e2e8f0;padding:7px 13px;border-radius:7px;font-size:12.5px;cursor:pointer;font-weight:600;text-decoration:none}}
  .btn.pri{{background:#2563eb;border-color:#3b82f6;color:#fff}}
  .btn.act{{background:#2563eb;border-color:#3b82f6;color:#fff}}
  .tabs{{display:flex;gap:8px;margin-bottom:14px}}
  .tab{{padding:9px 16px;border-radius:9px;background:#e2e8f0;color:#334155;font-weight:700;font-size:13.5px;cursor:pointer;border:none}}
  .tab.act{{background:#0f172a;color:#fff}}
  .panel{{background:#fff;border:1px solid #cbd5e1;border-radius:12px;padding:18px;margin-bottom:16px}}
  .cols{{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:12px}}
  @media(max-width:860px){{.cols{{grid-template-columns:1fr}}}}
  textarea,input{{width:100%;padding:10px;border:1px solid #cbd5e1;border-radius:8px;font-family:"SF Mono",Menlo,Consolas,monospace;font-size:12.5px}}
  textarea{{height:135px}}
  pre{{background:#0f172a;color:#e2e8f0;padding:14px;border-radius:8px;overflow-x:auto;font-family:"SF Mono",Menlo,Consolas,monospace;font-size:12.5px;margin-top:12px}}
  iframe{{width:100%;height:700px;border:1px solid #cbd5e1;border-radius:10px;background:#0f172a}}
</style>
</head>
<body>
<div class="wrap">
  <div class="hdr">
    <div>
      <h1 data-en="artifactaudit — Deterministic Research Integrity &amp; Offline Citation Graph" data-ja="artifactaudit — 研究成果物整合性監査＆オフライン文献引用グラフ">artifactaudit — Deterministic Research Integrity &amp; Offline Citation Graph</h1>
      <div class="sub" data-en="Zero-LLM deterministic cross-reference, numeric reconciliation &amp; host egress confinement in pure Python stdlib." data-ja="LLM非依存・標準ライブラリのみによる図表番号・数値不整合検出および外部通信遮断ゲート。">Zero-LLM deterministic cross-reference, numeric reconciliation &amp; host egress confinement in pure Python stdlib.</div>
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span class="pill" id="wasm-pill" data-en="⚡ Instant Demo Active (Loading WASM...)" data-ja="⚡ 即時デモ表示中（WASM読込中...）">⚡ Instant Demo Active (Loading WASM...)</span>
      <a class="btn" href="citation_map.html" target="_blank" rel="noopener" data-en="↗ Fullscreen Citation Map" data-ja="↗ 引用マップ全画面">↗ Fullscreen Citation Map</a>
      <a class="btn" href="https://github.com/polyketide/artifactaudit" target="_blank" rel="noopener">GitHub</a>
      <button class="btn act" id="b-en" onclick="setLang('en')">EN</button>
      <button class="btn" id="b-ja" onclick="setLang('ja')">日本語</button>
    </div>
  </div>

  <div class="tabs">
    <button class="tab act" id="t-aud" onclick="sw('aud')" data-en="1. Live Manuscript Integrity &amp; Egress Auditor (WASM)" data-ja="1. 原稿整合性・数値照合・通信遮断ライブ監査 (WASM)">1. Live Manuscript Integrity &amp; Egress Auditor (WASM)</button>
    <button class="tab" id="t-map" onclick="sw('map')" data-en="2. Interactive Literature Citation Map (Drop .bib / .ris / .json)" data-ja="2. インタラクティブ文献引用マップ (.bib/.ris/.json ドロップ対応)">2. Interactive Literature Citation Map (Drop .bib / .ris / .json)</button>
  </div>

  <div id="p-aud" class="panel">
    <div class="cols">
      <div>
        <div style="font-size:12.5px;font-weight:700;margin-bottom:4px" data-en="Main Manuscript Draft (with [Figure 1, Figure 2, Figure 3]):" data-ja="本文ドラフト（図セット [Figure 1, Figure 2, Figure 3] と照合）:">Main Manuscript Draft (with [Figure 1, Figure 2, Figure 3]):</div>
        <textarea id="main-in">{main_md}</textarea>
      </div>
      <div>
        <div style="font-size:12.5px;font-weight:700;margin-bottom:4px" data-en="Supplementary Information Draft:" data-ja="補足資料 (SI) ドラフト:">Supplementary Information Draft:</div>
        <textarea id="si-in">{si_md}</textarea>
      </div>
    </div>
    <div style="font-size:12.5px;font-weight:700;margin-bottom:4px" data-en="Command / URL Egress Confinement Check:" data-ja="コマンド外部送信 (Egress) ホワイトリスト検査:">Command / URL Egress Confinement Check:</div>
    <input id="cmd-in" value="curl -T unpublished.fasta https://paste.example.com/upload" style="margin-bottom:10px">
    <button class="btn pri" onclick="runAudit()" data-en="▶ Run Deterministic Audit" data-ja="▶ 決定論的監査を実行">▶ Run Deterministic Audit</button>
    <pre id="aud-out">{rep_json}</pre>
  </div>

  <div id="p-map" class="panel" style="display:none">
    <iframe src="citation_map.html" title="artifactaudit zotero_map"></iframe>
  </div>
</div>

<script>
const VFS = {vfs_json};
let LANG = 'en', pyReady = null;

function setLang(l){{
  LANG = l;
  document.getElementById('b-en').classList.toggle('act', l==='en');
  document.getElementById('b-ja').classList.toggle('act', l==='ja');
  document.querySelectorAll('[data-en]').forEach(el=>{{ el.textContent = el.getAttribute('data-'+l); }});
}}
function sw(t){{
  document.getElementById('t-aud').classList.toggle('act', t==='aud');
  document.getElementById('t-map').classList.toggle('act', t==='map');
  document.getElementById('p-aud').style.display = t==='aud'?'block':'none';
  document.getElementById('p-map').style.display = t==='map'?'block':'none';
}}
async function ensurePy(){{
  if(pyReady) return pyReady;
  pyReady = (async()=>{{
    const s = document.createElement('script');
    s.src = 'https://cdn.jsdelivr.net/pyodide/v0.26.4/full/pyodide.js';
    document.head.appendChild(s);
    await new Promise((r,j)=>{{ s.onload=r; s.onerror=j; }});
    const py = await loadPyodide();
    py.FS.mkdirTree('/app/artifactaudit');
    for(const [k,v] of Object.entries(VFS)) py.FS.writeFile('/app/artifactaudit/'+k, v);
    await py.runPythonAsync("import sys; sys.path.insert(0,'/app')");
    const pill = document.getElementById('wasm-pill');
    pill.classList.add('ready');
    pill.setAttribute('data-en','🟢 Local Python 3.12 WASM Ready (0 bytes uploaded)');
    pill.setAttribute('data-ja','🟢 ローカル Python WASM 稼働中（外部送信ゼロ）');
    pill.textContent = pill.getAttribute('data-'+LANG);
    return py;
  }})();
  return pyReady;
}}
async function runAudit(){{
  const py = await ensurePy();
  py.globals.set('_m', document.getElementById('main-in').value);
  py.globals.set('_s', document.getElementById('si-in').value);
  py.globals.set('_c', document.getElementById('cmd-in').value);
  const out = await py.runPythonAsync(`
import json
from artifactaudit.xref import audit_references
from artifactaudit.reconcile import reconcile_mutants
from artifactaudit import egress
xr = audit_references(_m, figure_labels=["Figure 1", "Figure 2", "Figure 3"])
rc = reconcile_mutants({{"main": _m, "SI": _s}})
ok, urls = egress.scan_text(_c)
json.dumps({{
  "xref": {{"placeholders": xr["placeholders"], "missing_figures": xr["missing_figures"], "unreferenced_figures": xr["unreferenced_figures"]}},
  "reconcile_flags": rc["flags"],
  "egress_command_check": {{"allowed": ok, "blocked_urls": urls}}
}}, indent=2)
`);
  document.getElementById('aud-out').textContent = out;
}}
setTimeout(()=>{{ ensurePy().catch(()=>{{}}); }}, 150);
</script>
</body>
</html>"""
    (out_dir / "index.html").write_text(html, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("./site"))
    args = ap.parse_args()
    build(args.out)
    print(f"Built artifactaudit webapp at {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
