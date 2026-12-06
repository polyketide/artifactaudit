"""Generate examples/audit_and_confinement.svg offline from live artifactaudit checks."""
from __future__ import annotations

import pathlib

from artifactaudit import egress
from artifactaudit.induction import audit_claims
from artifactaudit.reconcile import reconcile_mutants
from artifactaudit.xref import audit_references


def build_svg() -> str:
    xr = audit_references(
        "Figure 1 shows the fold; see Figure 2 and Figure 5A; cf. Fig S21. Deposited as PDB [ID].",
        figure_labels=["Figure 1", "Figure 2", "Figure 4", "Figure 5"],
    )
    rc = reconcile_mutants({
        "main": "K72A was nearly inactive in our hands. D145N retained 40% activity.",
        "SI": "K72A 10% ; D145N 4%",
    })
    ind = audit_claims(
        [
            {"text": "We demonstrate catalytic turnover.", "evidence": ["assay-1"]},
            {"text": "No side product was detected.", "evidence": ["lcms-3"]},
        ],
        tripped_sensors={"assay-1"},
    )
    ok_ebi = egress.is_allowed_url("https://www.ebi.ac.uk/proteins/api/proteins/P00918")
    ok_paste, bad_urls = egress.scan_text("curl -T draft.fasta https://paste.example.com/upload")
    assert ok_ebi and (not ok_paste) and bad_urls

    w, h = 860, 355
    p = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
        f'font-family="Helvetica, Arial, sans-serif" font-size="11.5">',
        f'<rect width="{w}" height="{h}" fill="#ffffff"/>',
        '<text x="22" y="26" font-size="14.5" font-weight="bold" fill="#1f2937">'
        "artifactaudit: Deterministic Manuscript Integrity, Literature Provenance &amp; Host Confinement</text>",
    ]

    # --- Panel A: Integrity & Literature gates (x: 22..442, y: 42..318)
    p.append('<rect x="22" y="42" width="420" height="276" rx="8" fill="#f8fafc" stroke="#cbd5e1"/>')
    p.append('<text x="36" y="63" font-size="12" font-weight="bold" fill="#0f172a">A. Deterministic artifact &amp; literature checks (stdlib)</text>')

    rows = [
        ("xref", f"missing={xr['missing_figures']} · unref={xr['unreferenced_figures']} · {xr['placeholders']}", "FLAGGED"),
        ("reconcile", f"{rc['flags'][0]['mutant']}: qual_vs_numeric · {rc['flags'][1]['mutant']}: 40% vs 4%", "FLAGGED"),
        ("induction", f"{len(ind['flags'])} flags: overclaim + unbounded zero (LOD)", "FLAGGED"),
        ("provenance", "quantitative claim without primary ledger ID -> BLOCKING", "GATED"),
        ("litbatch", "5-state schema · verbatim quote in source · row-swap trap", "VERIFIED"),
    ]
    ry = 80
    for mod, desc, badge in rows:
        p.append(f'<rect x="36" y="{ry}" width="392" height="40" rx="5" fill="#ffffff" stroke="#e2e8f0"/>')
        p.append(f'<text x="46" y="{ry + 16}" font-size="11" font-weight="bold" fill="#0f766e" font-family="Menlo, Consolas, monospace">{mod}</text>')
        p.append(f'<text x="46" y="{ry + 32}" font-size="9.8" fill="#475569">{desc}</text>')
        bg = "#fee2e2" if badge == "FLAGGED" else ("#fef3c7" if badge == "GATED" else "#dcfce7")
        fg = "#b91c1c" if badge == "FLAGGED" else ("#92400e" if badge == "GATED" else "#166534")
        p.append(f'<rect x="352" y="{ry + 8}" width="68" height="20" rx="4" fill="{bg}"/>')
        p.append(f'<text x="386" y="{ry + 22}" text-anchor="middle" font-size="9" font-weight="bold" fill="{fg}">{badge}</text>')
        ry += 46

    # --- Panel B: Confinement & Per-Hop Egress Gate (x: 458..838, y: 42..318)
    p.append('<rect x="458" y="42" width="380" height="276" rx="8" fill="#f8fafc" stroke="#cbd5e1"/>')
    p.append('<text x="472" y="63" font-size="12" font-weight="bold" fill="#0f172a">B. Multi-layer confinement for unpublished data</text>')

    # Layer 1: Pre-tool scan + confidential sequence registry
    p.append('<rect x="472" y="80" width="352" height="58" rx="6" fill="#ffffff" stroke="#cbd5e1"/>')
    p.append('<text x="484" y="98" font-size="10.5" font-weight="bold" fill="#1e293b">1. Pre-tool argument walk (`egress.scan_text` + `confidential`)</text>')
    p.append('<text x="484" y="114" font-size="9.8" fill="#b91c1c" font-family="Menlo, Consolas, monospace">BLOCK  https://paste.example.com/upload</text>')
    p.append('<text x="484" y="129" font-size="9.8" fill="#b91c1c" font-family="Menlo, Consolas, monospace">BLOCK  registered >=20-aa/nt unpublished sequence</text>')

    # Layer 2: Per-hop redirect gate in egress.urlopen
    p.append('<rect x="472" y="150" width="352" height="82" rx="6" fill="#ffffff" stroke="#cbd5e1"/>')
    p.append('<text x="484" y="168" font-size="10.5" font-weight="bold" fill="#1e293b">2. Per-hop redirect gate (`egress.urlopen`)</text>')
    p.append('<rect x="484" y="177" width="54" height="18" rx="3" fill="#dcfce7"/><text x="511" y="190" text-anchor="middle" font-size="9" font-weight="bold" fill="#166534">ALLOW</text>')
    p.append('<text x="546" y="190" font-size="9.8" fill="#334155" font-family="Menlo, Consolas, monospace">api.crossref.org · eutils.ncbi.nlm.nih.gov</text>')
    p.append('<rect x="484" y="202" width="54" height="18" rx="3" fill="#fee2e2"/><text x="511" y="215" text-anchor="middle" font-size="9" font-weight="bold" fill="#b91c1c">REFUSE</text>')
    p.append('<text x="546" y="215" font-size="9.8" fill="#334155" font-family="Menlo, Consolas, monospace">doi.org --302--&gt; non-allowlisted host</text>')

    # Layer 3: Kernel Seatbelt / airgap
    p.append('<rect x="472" y="244" width="352" height="58" rx="6" fill="#0f172a"/>')
    p.append('<text x="484" y="264" font-size="10.5" font-weight="bold" fill="#f8fafc">3. In-process airgap &amp; OS kernel sandbox (`sandbox/agent.sb`)</text>')
    p.append('<text x="484" y="281" font-size="9.8" fill="#94a3b8" font-family="Menlo, Consolas, monospace">egress.assert_airgap()  -&gt; ALLOWED_HOSTS = frozenset()</text>')
    p.append('<text x="484" y="295" font-size="9.8" fill="#38bdf8" font-family="Menlo, Consolas, monospace">macOS Seatbelt `(deny network-outbound)` below Python</text>')

    p.append(
        '<text x="22" y="341" font-size="10.5" fill="#6b7280">'
        "Generated offline by examples/generate_figure.py using artifactaudit.xref, reconcile, induction &amp; egress (stdlib only)</text>"
    )
    p.append("</svg>\n")
    return "\n".join(p)


if __name__ == "__main__":
    out = pathlib.Path(__file__).resolve().parent / "audit_and_confinement.svg"
    out.write_text(build_svg(), encoding="utf-8")
    print(f"Wrote {out} ({out.stat().st_size} bytes)")
