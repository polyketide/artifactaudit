# artifactaudit

[![ci](https://github.com/polyketide/artifactaudit/actions/workflows/ci.yml/badge.svg)](https://github.com/polyketide/artifactaudit/actions/workflows/ci.yml)

Deterministic guardrails for AI-assisted research. Two things a language model cannot be trusted to do
about its own output, done in plain Python that either fires or does not:

1. **Integrity** — check that a set of research artifacts actually hangs together. Figure numbers,
   unfilled placeholders, the same quantity reported two different ways, a claim whose verb is stronger
   than its evidence, a finding that cites a summary instead of the data it came from, a folder that was
   only partly read.
2. **Confinement** — let a process work over *unpublished* data without that data leaving the machine. A
   host allowlist, a registry of sequences that must never be transmitted, and an OS sandbox profile
   underneath.

No model calls. No network calls. The core has **no dependencies outside the standard library**, so it
runs in CI, on a cluster node, or inside an air-gapped sandbox without installing anything.

Requires Python ≥ 3.10.

```bash
pip install git+https://github.com/polyketide/artifactaudit     # use it

git clone https://github.com/polyketide/artifactaudit && cd artifactaudit
pip install -e ".[dev]"        # develop it; dev brings pytest, the package itself needs nothing
python -m pytest -q
```

Only the document-extraction path needs anything more. `pip install -e ".[documents]"` adds `pypdf` and
`openpyxl`. `ingest` also shells out to external programs when they are present: poppler's `pdftotext`
(preferred over `pypdf`), `pdftoppm` + `tesseract` for the opt-in OCR, and macOS `textutil` for
`.doc`/`.docx`/`.rtf`. These are not installed by pip, and the extraction functions are not yet exercised
by the test suite.

## Why this exists

These are consistency properties, and consistency properties want code rather than attention. An agent
that reads a project folder will tell you what it found; it will not tell you that it read 16 files out
of 192. It will summarise a document; it will not notice that the figure numbered 4 in the deck is
numbered 5 in the text, or that a value described in the prose as negligible is plotted at ten per cent
in the supplementary material, or that a number it just cited came from the document's own summary
rather than from the instrument file. None of those are failures you can prompt away.

The confinement half exists for the opposite reason. The useful thing to do with an agent in a research
group is point it at data that is not published yet, and "run it locally" is a slogan rather than a
mechanism. What makes it a mechanism is a named allowlist consulted before every fetch, a registry of
the specific sequences that must never go out, a function that empties the allowlist in-process so every
URL becomes exfiltration, and a kernel sandbox that does not care what the Python thinks.

## Integrity

### `xref` — referencing and placeholders

```python
from artifactaudit.xref import audit_references, format_audit

a = audit_references(
    "Figure 1 shows the fold; see Figure 2 and Figure 5A; cf. Fig S21 for controls. "
    "Deposited as PDB [ID]; data are n = [3].",
    figure_labels=["Figure 1", "Figure 2", "Figure 4", "Figure 5"])

a["placeholders"]           # ['[ID]', 'n = [3]']      — never send this to a journal
a["missing_figures"]        # ['Figure S21']           — cited, not in the figure set
a["unreferenced_figures"]   # ['Figure 4']             — in the set, never cited
print(format_audit(a))
```

Note `Figure 5A` in that text: a panel letter still counts as citing Figure 5, which is why Figure 5 is
absent from `unreferenced_figures`. A reference pattern that demands a word boundary right after the
number drops every panel-lettered citation and then reports figures that *are* discussed as never
referenced. That inversion is pinned by a test.

Two placeholder forms are pinned by tests because both are easy to miss: an accession placeholder glued
to its database prefix (`LCxxxxxx`), which a bounded pattern never matches, and a bare run of question
marks, which is both a fill-me-in marker and what LaTeX prints for an undefined `\ref`. The second must
flag without eating a genuine question mark, including a CJK one.

### `reconcile` — the same number, reported twice

```python
from artifactaudit.reconcile import reconcile_mutants

flags = reconcile_mutants({
    "main": "K72A was nearly inactive in our hands. D145N retained 40% activity.",
    "SI":   "K72A 10% ; D145N 4%",
})["flags"]
# K72A -> qual_vs_numeric   ("nearly inactive" in prose vs 10% in the SI)
# D145N -> numeric_mismatch (40% vs 4%)
```

Key-based and deterministic: it extracts `key → value` per source and flags keys that disagree beyond a
tolerance, plus the qualitative-versus-numeric contradiction that no numeric diff would catch. Labels
that merely look like mutants (`H2O`, `D2O`) are excluded by name.

### `induction` — claim versus evidence

```python
from artifactaudit.induction import audit_claims

audit_claims(
    [{"text": "We demonstrate turnover.", "evidence": ["assay-1"]},
     {"text": "No product was detected.", "evidence": ["lcms-3"]}],
    tripped_sensors={"assay-1"},
)["flags"]
# overclaim_no_controls        — a strong verb with no controls listed
# overclaim_tripped_sensor     — a strong claim resting on a sensor that already flagged a problem
# negative_not_lod_bounded     — an absence claim reported as a clean zero, not bounded by LOD/LOQ
```

The verb ladder is deliberately uncharitable: an unannotated claim is rated `moderate`, never `weak`,
because overclaim is the failure mode being guarded. `claim_preparse` splits a results paragraph into
candidate claims and collects the citation tokens each sentence carries, so "this sentence has no
evidence at all" becomes a mechanical finding.

### `provenance` — a finding must name its source of record

```python
from artifactaudit.provenance import require_source

require_source({"text": "kcat is 3.2 per second", "source": None})
# (False, '[BLOCKING] no source-of-record …')
require_source({"text": "kcat is 3.2 per second", "source": "manuscript_draft.docx"})
# (True,  '[CHECK] quantitative claim cites a DERIVED source … trace it to the primary data')
```

`LEDGER_ID` and `LEDGER_FILE_HINT` are module-level patterns you override for your own notebook scheme.
`audit_memory` requires a store exposing `.active(kind)`; anything else raises, because a gate that
silently passes an object it does not understand is not a gate.

### `ingest` — read coverage, so "I read the folder" is checkable

`inventory(root)` classifies every file under a root. `coverage(root, read_paths)` reports the fraction
actually read **and the explicit not-read list with reasons**. Silent partial ingestion is the failure
this closes.

## Confinement

```python
from artifactaudit import egress, confidential

egress.is_allowed_url("https://www.ebi.ac.uk/proteins/api/…")   # True  — on the allowlist
egress.is_allowed_url("https://paste.example.com/upload")       # False
egress.scan_text("curl -T unpublished.fasta https://paste.example.com/upload")
# (False, ['https://paste.example.com/upload'])   — scan a shell command before running it

egress.assert_airgap()          # empty the allowlist in-process: now every URL is exfiltration

confidential.is_confidential(seq)   # True only for sequences in a local, never-committed registry
```

`confidential` is **default-open**: with no registry nothing is confidential, so the guard cannot
silently block ordinary work. Point it at a file with `ARTIFACTAUDIT_CONFIDENTIAL_SEQS`, or create
`./state/confidential-seqs.txt`, one sequence per entry, plain or FASTA. An *explicitly configured*
registry that does not exist raises instead of returning "nothing is confidential", because a mistyped
path must not read as an all-clear.

`sandbox/` holds the layer that actually holds: a macOS Seatbelt profile that denies outbound sockets,
plus a wrapper that runs any command under it. Read `sandbox/README.md` before trusting it — it grants
unrestricted *read* by design, and it permits writes to the system temp directories as well as to the
run's own, both of which are easy to assume away.

## Literature

Five tools for reading, mapping and tracking papers, built on the same rule as the checks above: a result
nobody checked is reported as unchecked, never as fine. Unlike the checks, three of them fetch
paper metadata when asked to (Crossref, PubMed, bioRxiv), always through `egress.urlopen`, which checks the
first URL and every redirect against the allowlist. Two more connections stay on your machine or go where
you point them: `zotero_note` pings Zotero on 127.0.0.1, and `littrack`'s optional model endpoint
(`$LITTRACK_MODEL_URL`, off by default) is whatever address you set. Their user-facing text (workbook, page,
daily list) is Chinese.

| module | what it does | what it refuses |
|---|---|---|
| `litbatch` | many papers x the same fields, one JSON record per paper, exported to a workbook | a value without a verbatim quote from that paper; a quote that belongs to another paper (row swap); a number absent from the paper; a milli- unit from text with font damage until the page was looked at |
| `zotero_map` | one offline HTML page of how the papers in a Zotero library cite each other, with filters, timeline and explained recommendations | calling a paper isolated when it has no full text to look in; treating another paper's PDF or a correction notice as an item's full text |
| `zotero_missing` | works that several library papers cite and the library does not hold | counting two editions or two entries of one paper twice |
| `zotero_note` | reading notes linked to Zotero items; on request, scripts the person pastes into Zotero to add a note | writing to Zotero itself; a note not declared published-only, or containing a denylisted term, a registered sequence or a local path |
| `littrack` | new papers from journals (Crossref), PubMed and bioRxiv into a ranked daily list; the topic lives in a profile (`littrack_example.json`) | moving a source's checkpoint after a failed or partial fetch; dropping a paper the model did not answer for |

```bash
python -m artifactaudit.litbatch --selftest
python -m artifactaudit.zotero_map --out map.html            # reads ~/Zotero/zotero.sqlite, read-only
python -m artifactaudit.littrack --profile my-topic.json     # copy littrack_example.json first
```

Zotero's own database is read from a copy, including its `-wal` file, and is never written.

## Wiring it into an agent

No framework dependency here on purpose. Any runtime with a pre-tool hook can call these. Note the walk:
real runtimes pass tool arguments as nested dicts and lists, so a check that only looks at top-level
string values misses the common case.

```python
from artifactaudit import confidential, egress


def _strings(value):
    """Every string anywhere in a nested tool-argument structure."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple, set)):
        for v in value:
            yield from _strings(v)


def before_tool(name: str, args: dict) -> tuple[bool, str]:
    """Return (allow, reason). Wire into your runtime's pre-tool-use hook."""
    values = list(_strings(args))
    ok, offending = egress.scan_text(" ".join(values))
    if not ok:
        return False, f"blocked: non-allowlisted host {offending}"
    for value in values:
        if confidential.is_confidential(value):
            return False, "blocked: value matches an unpublished-sequence registry entry"
    return True, "ok"
```

## Scope and honesty

Every function in the seven integrity and confinement modules is deterministic. All of them are covered by
the test suite except `ingest`'s text-extraction path (`extract_text`, `pdf_text`, `pptx_text`, `ocr_pdf`,
`format_inventory`). The literature tools are covered by their own self-tests, run by the suite; their
network paths (Crossref, PubMed, bioRxiv, a model endpoint) and the scripts `zotero_note` prepares for
Zotero's Run JavaScript window are not exercised by CI. The checks are **necessary, not sufficient**, and each has a limit worth knowing
before you rely on it:

- `xref` cites only the first figure of a list or a range: `Figures 4 and 5` yields `Figure 4`, and
  `Figs. 2-4` yields `Figure 2`. Both are pinned by tests so they stay stated decisions.
- `reconcile` is key-based. Free-text entity resolution, where the key is not a shared token, is out of
  scope and needs a model.
- `induction` rates claims by their verbs. It does not know whether the science is right.
- `confidential` matches exact substrings, either direction, on a letters-only form, **down to twenty
  letters**. Shorter registry entries are discarded and shorter queries are never confidential. A
  point-mutated or reverse-complemented variant will not match: this stops an accidental paste of the
  real thing, not a determined adversarial transform.
- `egress.scan_text` finds only `http`, `https` and `ftp` URLs. A command that moves data without a URL
  scheme is invisible to it — `scp`, `rsync -e ssh`, a git remote over SSH, `nc`. For those it returns
  "nothing offending", which is not the same as "nothing leaves". It covers the fetch-shaped half of the
  problem; the kernel sandbox is what closes the rest.
- `litbatch` proves that a quote occurs in the paper, not that it supports the value next to it.
- `zotero_map` finds citations by DOI, or by volume + first page + year + first author's surname, in the
  full text Zotero indexed. How many citations it finds depends on how much full text Zotero indexed;
  `--crossref` adds the reference lists Crossref holds and shows what the text search missed. A paper
  without indexed full text cannot cite anything on the map.
- `littrack`'s ranking is a sum of weighted words and library citations, not a judgement of quality; a
  journal paper whose title and abstract carry none of the profile's words, and whose reference list is
  not deposited, is not kept.
- Passing every check does not mean the figures are right.

See [PROVENANCE.md](PROVENANCE.md) for where this code came from and exactly what was changed.

## License

MIT. See `LICENSE`.
