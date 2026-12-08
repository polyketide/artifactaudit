"""Run deterministic integrity + egress confinement audit on examples/demo/draft_{main,si}.md."""
from __future__ import annotations
import json
from pathlib import Path
from artifactaudit import egress
from artifactaudit.reconcile import reconcile_mutants
from artifactaudit.xref import audit_references

ROOT = Path(__file__).resolve().parents[2]
main_txt = (ROOT / 'examples/demo/draft_main.md').read_text(encoding='utf-8')
si_txt = (ROOT / 'examples/demo/draft_si.md').read_text(encoding='utf-8')

xref_res = audit_references(main_txt, figure_labels=['Figure 1', 'Figure 2', 'Figure 3'])
rec_res = reconcile_mutants({'main': main_txt, 'SI': si_txt})
allowed, blocked_urls = egress.scan_text('curl -T unpublished.fasta https://paste.example.com/upload')

report = {
    'xref': {
        'placeholders': xref_res['placeholders'],
        'missing_figures': xref_res['missing_figures'],
        'unreferenced_figures': xref_res['unreferenced_figures'],
    },
    'reconcile_flags': rec_res['flags'],
    'egress_command_check': {'allowed': allowed, 'blocked_urls': blocked_urls},
}
print(json.dumps(report, indent=2))
