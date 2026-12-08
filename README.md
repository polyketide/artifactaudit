# artifactaudit

[![ci](https://github.com/polyketide/artifactaudit/actions/workflows/ci.yml/badge.svg)](https://github.com/polyketide/artifactaudit/actions/workflows/ci.yml) [![webapp](https://img.shields.io/badge/Web_App-Live_(Zero--Install_·_EN%2F日本語)-2563eb)](https://polyketide.github.io/artifactaudit/)

Deterministic guardrails for AI-assisted research. Two things a language model cannot be trusted to do
about its own output, done in plain Python that either fires or does not:

1. **Integrity.** Check that a set of research artifacts actually hangs together: figure numbers,
   unfilled placeholders, the same quantity reported two different ways, a claim whose verb is stronger
   than its evidence, a finding that cites a summary instead of the data it came from, a folder that was
   only partly read.
2. **Confinement.** Let a process work over *unpublished* data without that data leaving the machine: a
   host allowlist checked on every hop of every fetch, a registry of sequences that must never be
   transmitted, and an OS sandbox profile underneath.

A third group, added in 0.2.0, applies the same rule to reading the literature: **a result nobody checked
is reported as unchecked, never as fine.**

The integrity and confinement modules make no model calls and no network calls, and the whole package has
**no dependencies outside the standard library**, so it runs in CI, on a cluster node, or inside an
air-gapped sandbox without installing anything.

![artifactaudit deterministic integrity checks and multi-layer host confinement](examples/audit_and_confinement.svg)

*Generated offline by `examples/generate_figure.py` directly from `artifactaudit.xref`, `reconcile`, `induction`, and `egress`.*

## Quick Demo (Input → Command → Output)

| Step | Clickable sample file(s) | Format & contents |
| :--- | :--- | :--- |
| **Input** | [`examples/demo/draft_main.md`](examples/demo/draft_main.md) · [`examples/demo/draft_si.md`](examples/demo/draft_si.md) | Synthetic manuscript + SI draft containing `[ID]` / `n = [3]` placeholders, missing `Fig. S9`, `K72A` / `D145N` discrepancies, and an outbound upload command |
| **Runner** | [`examples/demo/run_audit_demo.py`](examples/demo/run_audit_demo.py) · [`examples/demo/run_demo.sh`](examples/demo/run_demo.sh) | Offline stdlib integrity, cross-document reconciliation & egress allowlist check |
| **Output** | [`examples/demo/audit_report.json`](examples/demo/audit_report.json) · [`examples/demo/citation_map.html`](examples/demo/citation_map.html) · [`citation_graph.json`](examples/demo/citation_graph.json) | Structured JSON audit report + self-contained offline interactive citation graph HTML (`artifactaudit.zotero_map`) |

```bash
python3 examples/demo/run_audit_demo.py > examples/demo/audit_report.json
```

![artifactaudit CLI terminal run screenshot](examples/demo/terminal_demo.png)

![artifactaudit.zotero_map interactive offline HTML citation map preview](examples/demo/web_map_preview.png)


### Interactive HTML: Choose Mode A (Browser) or Mode B (CLI `--html`)

- **Mode A (Zero-Install Browser App)**: **[▶ Open Live Web App (`https://polyketide.github.io/artifactaudit/`)](https://polyketide.github.io/artifactaudit/)** — runs the unmodified Python stdlib package locally in your browser via WebAssembly (`EN / 日本語` toggle, `0` bytes uploaded to any server, one-click offline `.html` export).
- **Mode B (Offline Single-File HTML from CLI)**: generate a zero-CDN standalone interactive file ([`examples/demo/citation_map.html`](examples/demo/citation_map.html)) for local review or automated pipelines:

```bash
python3 -m artifactaudit.zotero_map --out examples/demo/citation_map.html
```

![artifactaudit interactive browser web app preview](examples/demo/webapp_preview.png)

## Contents

- [What is in the package](#what-is-in-the-package)
- [Install](#install)
- [Quick start](#quick-start)
- [Why this exists](#why-this-exists)
- [Integrity](#integrity): `xref`, `reconcile`, `induction`, `provenance`, `ingest`
- [Confinement](#confinement): `egress`, `confidential`, `sandbox/`
- [Literature](#literature): `litbatch`, `zotero_map`, `zotero_missing`, `zotero_note`, `littrack`
- [Configuration reference](#configuration-reference)
- [Exit codes](#exit-codes)
- [Wiring it into an agent](#wiring-it-into-an-agent)
- [Project layout](#project-layout)
- [Tests and CI](#tests-and-ci)
- [Scope and honesty](#scope-and-honesty)
- [Provenance](#provenance) and [License](#license)

## What is in the package

| group | module | what it does | network |
|---|---|---|---|
| integrity | `xref` | figure and table references, unfilled placeholders | none |
| integrity | `reconcile` | the same quantity reported differently in two sources | none |
| integrity | `induction` | claim strength against the evidence it rests on | none |
| integrity | `provenance` | a finding must name its source of record | none |
| integrity | `ingest` | which files under a folder were actually read | none |
| confinement | `egress` | host allowlist, URL scan of a command, a gated `urlopen` | none of its own |
| confinement | `confidential` | a local registry of sequences that must not be sent | none |
| confinement | `sandbox/` | macOS Seatbelt profile that denies outbound sockets | none |
| literature | `litbatch` | many papers x the same fields, checked against each paper's text | none |
| literature | `zotero_map` | offline citation map of a Zotero library | opt-in Crossref |
| literature | `zotero_missing` | works several library papers cite that the library lacks | Crossref |
| literature | `zotero_note` | reading notes linked to Zotero items | 127.0.0.1 only |
| literature | `littrack` | new papers from journals, PubMed and bioRxiv, ranked daily | Crossref, PubMed, bioRxiv, optional model endpoint |

Every fetch in the package goes through `egress.urlopen`, which checks the first URL **and every
redirect** against the allowlist. The two exceptions are named in [Literature](#literature) and pinned
by a test.

## Install

Requires Python 3.10 or later.

```bash
pip install git+https://github.com/polyketide/artifactaudit     # use it

git clone https://github.com/polyketide/artifactaudit && cd artifactaudit
pip install -e ".[dev]"        # develop it; dev brings pytest, the package itself needs nothing
python -m pytest -q
```

Optional extras:

| extra | adds | needed for |
|---|---|---|
| `documents` | `pypdf`, `openpyxl` | `ingest` text extraction from `.pdf` / `.xlsx`; `litbatch export` (the workbook) |
| `dev` | `pytest` | the test suite |

`ingest` also shells out to external programs when they are present: poppler's `pdftotext` (preferred
over `pypdf`), `pdftoppm` + `tesseract` for the opt-in OCR, and macOS `textutil` for `.doc`/`.docx`/`.rtf`.
These are not installed by pip, and the extraction functions are not yet exercised by the test suite.

`litbatch` recomputes an InChIKey for `compound` fields when RDKit is installed, and skips that one check
when it is not. `littrack` uses `fcntl` and therefore runs on POSIX systems only. The macOS sandbox in
`sandbox/` needs macOS; `sandbox/README.md` names the Linux alternatives.

## Quick start

```python
from artifactaudit.xref import audit_references
from artifactaudit.reconcile import reconcile_mutants
from artifactaudit import egress

audit_references("See Figure 2 and Figure 5A. Deposited as PDB [ID].",
                 figure_labels=["Figure 1", "Figure 2", "Figure 5"])["placeholders"]
# ['[ID]']

reconcile_mutants({"main": "D145N retained 40% activity.", "SI": "D145N 4%"})["flags"]
# [{'mutant': 'D145N', 'type': 'numeric_mismatch', 'values': {'main': 40.0, 'SI': 4.0}}]

egress.scan_text("curl -T draft.fasta https://paste.example.com/upload")
# (False, ['https://paste.example.com/upload'])
```

Every literature tool has a self-test that needs no network and no Zotero:

```bash
python -m artifactaudit.litbatch --selftest
python -m artifactaudit.zotero_map --selftest
python -m artifactaudit.zotero_missing --selftest
python -m artifactaudit.zotero_note --selftest
python -m artifactaudit.littrack --selftest
```

## Why this exists

These are consistency properties, and consistency properties want code rather than attention. An agent
that reads a project folder will tell you what it found; it will not tell you that it read 16 files out
of 192. It will summarise a document; it will not notice that the figure numbered 4 in the deck is
numbered 5 in the text, or that a value described in the prose as negligible is plotted at ten per cent
in the supplementary material, or that a number it just cited came from the document's own summary
rather than from the instrument file. None of those are failures you can prompt away.

The confinement half exists for the opposite reason. The useful thing to do with an agent in a research
group is point it at data that is not published yet, and "run it locally" is a slogan rather than a
mechanism. What makes it a mechanism is a named allowlist consulted before every fetch and on every
redirect, a registry of the specific sequences that must never go out, a function that empties the
allowlist in-process so every URL becomes exfiltration, and a kernel sandbox that does not care what the
Python thinks.

## Integrity

### `xref`: referencing and placeholders

```python
from artifactaudit.xref import audit_references, format_audit

a = audit_references(
    "Figure 1 shows the fold; see Figure 2 and Figure 5A; cf. Fig S21 for controls. "
    "Deposited as PDB [ID]; data are n = [3].",
    figure_labels=["Figure 1", "Figure 2", "Figure 4", "Figure 5"])

a["placeholders"]           # ['[ID]', 'n = [3]']      never send this to a journal
a["missing_figures"]        # ['Figure S21']           cited, not in the figure set
a["unreferenced_figures"]   # ['Figure 4']             in the set, never cited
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

### `reconcile`: the same number, reported twice

```python
from artifactaudit.reconcile import reconcile_mutants

flags = reconcile_mutants({
    "main": "K72A was nearly inactive in our hands. D145N retained 40% activity.",
    "SI":   "K72A 10% ; D145N 4%",
})["flags"]
# K72A -> qual_vs_numeric   ("nearly inactive" in prose vs 10% in the SI)
# D145N -> numeric_mismatch (40% vs 4%)
```

Key-based and deterministic: it extracts `key -> value` per source and flags keys that disagree beyond a
tolerance, plus the qualitative-versus-numeric contradiction that no numeric diff would catch. Labels
that merely look like mutants (`H2O`, `D2O`) are excluded by name.

### `induction`: claim versus evidence

```python
from artifactaudit.induction import audit_claims

audit_claims(
    [{"text": "We demonstrate turnover.", "evidence": ["assay-1"]},
     {"text": "No product was detected.", "evidence": ["lcms-3"]}],
    tripped_sensors={"assay-1"},
)["flags"]
# overclaim_no_controls        a strong verb with no controls listed
# overclaim_tripped_sensor     a strong claim resting on a sensor that already flagged a problem
# negative_not_lod_bounded     an absence claim reported as a clean zero, not bounded by LOD/LOQ
```

The verb ladder is deliberately uncharitable: an unannotated claim is rated `moderate`, never `weak`,
because overclaim is the failure mode being guarded. `claim_preparse` splits a results paragraph into
candidate claims and collects the citation tokens each sentence carries, so "this sentence has no
evidence at all" becomes a mechanical finding.

### `provenance`: a finding must name its source of record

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

### `ingest`: read coverage, so "I read the folder" is checkable

`inventory(root)` classifies every file under a root. `coverage(root, read_paths)` reports the fraction
actually read **and the explicit not-read list with reasons**. Silent partial ingestion is the failure
this closes.

## Confinement

```python
from artifactaudit import egress, confidential

egress.is_allowed_url("https://www.ebi.ac.uk/proteins/api/…")   # True   on the allowlist
egress.is_allowed_url("https://paste.example.com/upload")       # False
egress.scan_text("curl -T unpublished.fasta https://paste.example.com/upload")
# (False, ['https://paste.example.com/upload'])   scan a shell command before running it

egress.assert_airgap()          # empty the allowlist in-process: now every URL is exfiltration

confidential.is_confidential(seq)   # True only for sequences in a local, never-committed registry
```

### `egress`: the allowlist, and a `urlopen` that checks every hop

`ALLOWED_HOSTS` is a fixed set of hosts, mostly public literature and database APIs. A subdomain of a
listed host is allowed; anything else is not. The check is per **host**, not per path or method: a listed
host that also accepts uploads (a job-submission service, a general file host) receives whatever the
caller sends it. Read the list in `artifactaudit/egress.py` before relying on it, trim it to what your
work needs, and edit it there: there is no configuration file, on purpose.

`egress.urlopen(req, timeout)` is a drop-in for `urllib.request.urlopen` that refuses a non-listed first
URL **and** any redirect to a non-listed host. The reason it exists: a tool that checks
`is_allowed_url(url)` and then calls `urllib.request.urlopen` follows 30x redirects on its own, so a listed
host that redirects elsewhere (`doi.org` to a publisher, or a misconfigured endpoint) gets the off-list host
fetched while the result still names the original URL. `EgressBlocked` subclasses `URLError`, so existing
`except URLError` handlers report a refusal as a failed fetch rather than crashing.

```python
import urllib.request
from artifactaudit import egress

egress.urlopen("https://example.com/", timeout=10)
# EgressBlocked: <urlopen error egress gate: 'example.com' not allowlisted>

egress.urlopen(urllib.request.Request("https://doi.org/10.1038/nature14539"), timeout=25)
# EgressBlocked: <urlopen error egress gate: 302 redirect from 'doi.org' to non-allowlisted host 'www.nature.com'>
```

The allowlist is read at call time, so `assert_airgap()` applies to every request opened after it.

### `confidential`: sequences that must never be transmitted

`confidential` is **default-open**: with no registry nothing is confidential, so the guard cannot
silently block ordinary work. Point it at a file with `ARTIFACTAUDIT_CONFIDENTIAL_SEQS`, or create
`./state/confidential-seqs.txt` (relative to the working directory), one sequence per entry, plain or
FASTA. An *explicitly configured* registry that does not exist raises instead of returning "nothing is
confidential", because a mistyped path must not read as an all-clear.

### `sandbox/`: the layer that actually holds

A macOS Seatbelt profile that denies outbound sockets, plus a wrapper that runs any command under it.
Read `sandbox/README.md` before trusting it: it grants unrestricted *read* by design, and it permits
writes to the system temp directories as well as to the run's own, both of which are easy to assume
away. Run literature retrieval as a separate, network-permitted phase, and the analysis of unpublished
data inside the sandbox.

## Literature

Five tools for reading, mapping and tracking papers. Three of them fetch paper metadata when asked to
(Crossref, PubMed, bioRxiv), always through `egress.urlopen`. Two connections stay on your machine or go
where you point them, and they are the only places in the package that open a connection without
`egress.urlopen`: `zotero_note` pings Zotero on 127.0.0.1, and `littrack`'s optional model endpoint
(`$LITTRACK_MODEL_URL`, off by default) has its own gate: http(s) only, the host must be loopback or listed
in `$LITTRACK_MODEL_HOSTS`, checked on every call, and a redirect is never followed. A URL that fails the gate
is refused before any title or abstract is sent, and the pass reports `refused: <reason>`. A test fails if
any other bare `urllib.request.urlopen(` appears in these modules.

Their user-facing text (workbook, page, daily list, the note placed in Zotero) is Chinese. Code, CLI,
messages and this documentation are English.

What leaves the machine, per tool:

| tool | sent | to | when |
|---|---|---|---|
| `litbatch` | nothing | | |
| `zotero_map` | the DOIs of library papers | api.crossref.org | only with `--crossref` |
| `zotero_missing` | the DOIs of library papers, then the DOIs of the cited works that are candidates for the list | api.crossref.org | every run; replies are cached, so a re-run asks only for new DOIs |
| `zotero_note` | nothing over the network | Zotero on 127.0.0.1 (ping only) | `status` |
| `littrack` | journal ISSNs and dates; the profile's PubMed queries; date ranges | Crossref, PubMed, bioRxiv | every pass |
| `littrack` | the profile's `topic` sentence, and titles and abstracts of the *public* papers it found (after a `GET /models` to list the endpoint's models) | your model endpoint (loopback, or a host in `$LITTRACK_MODEL_HOSTS`) | only if `$LITTRACK_MODEL_URL` is set |

Beyond the DOIs listed above, nothing from your Zotero library leaves the machine (titles, notes,
attachments and full text stay local), and no tool writes to Zotero. Note that the `topic` sentence of a
`littrack` profile goes to the model endpoint verbatim: if the topic itself is confidential, use a local
endpoint or none.

### `litbatch`: many papers, the same fields, every value checked against its paper

The reading is done by a person or a model; `litbatch` does not read papers and does not call a model. It
**freezes** what was asked (documents x fields), checks each returned record against the paper's own
text, merges retries without letting a late attempt overwrite a newer one, and writes the workbook.

Workflow:

```bash
python -m artifactaudit.litbatch init BATCH --title "Esterase kinetics" --preset enzyme --docs docs.tsv
#   ... a reader writes one JSON record per paper into BATCH/records/ ...
python -m artifactaudit.litbatch check BATCH       # findings; exit 1 while any ERROR remains
python -m artifactaudit.litbatch export BATCH      # BATCH/<batch_id>.xlsx; refuses while check reports errors
```

`docs.tsv` is tab-separated with a header row and four columns: `file`, `text`, `doi`, `title`. `text` is
the path to the extracted text of the paper, for example `pdftotext` output or a Zotero full-text cache.
A document with no text is listed as `NO TEXT` at `init`. Read the limits below before relying on a
record for such a document.

Fields come from a preset (`--preset enzyme` or `--preset general`), optionally narrowed and ordered with
`--only id1,id2,…`, plus up to ten custom fields from `--fields custom.json`, a JSON list of
`{"label": …, "requirement": …, "type": …}` (custom fields get the ids `custom_1`, `custom_2`, …). At most
twenty fields in all. Field types are `text`, `number`, `list`, `boolean` and `compound`. `init` refuses to
redefine a batch whose `manifest.json` exists: a frozen batch stays frozen.

| preset | fields |
|---|---|
| `enzyme` | enzyme identity, reaction, substrate, product, product evidence, assay conditions, kinetics, cofactor and metal, structure, variants and controls, mechanism claim, author-stated limits, limits seen in the data |
| `general` | background, methods, design, question, solution, novelty, findings, results, metrics, comparison, application, author-stated limits, limits seen in the data, improvements, author-stated future work, future work derived from a gap, key references, extensions |

A record, one file per attempt in `BATCH/records/`:

```json
{"document_id": "…", "attempt": 1, "evidence_level": "fulltext", "status": "completed",
 "verified_title": "Alpha enzyme hydrolyses an ester", "error": null,
 "fields": {
   "methods": {"state": "supported", "value": "50 mM HEPES pH 7.5, 30 °C",
               "evidence": [{"locator": "Methods, p. 2", "basis": "author",
                             "quote": "Assays contained 50 mM HEPES pH 7.5 and 2 µM enzyme at 30 °C"}]},
   "limits_analysis": {"state": "not_mentioned"}}}
```

What `check` enforces:

- every field has exactly one of five states, which are not interchangeable: `supported`,
  `not_mentioned`, `not_applicable`, `insufficient_evidence` (the reader had less than full text),
  `read_failed`;
- `evidence_level` is one of `fulltext`, `abstract`, `metadata`, `unavailable`; `status` is one of
  `completed`, `partial`, `failed`;
- every supported value carries a verbatim `quote` and a `locator`; a locator as vague as "Methods" is
  refused. `basis` is `author` or `analysis`; when it is missing it is taken as `author`;
- the quote must occur in **that** paper's text, after removing invisible soft-wrap characters and
  line-end hyphenation, unifying dash, quote and micro-sign variants, and ignoring case, whitespace and
  hyphens; at least twenty characters after that normalisation, and at least twelve on each side of an
  ellipsis. A
  quote found only in *another* paper of the batch is reported as a **row swap**;
- a number in a value that occurs nowhere in the paper's text is an error;
- a milli- unit taken from text that shows font-decoding damage is refused until the rendered page has been
  looked at, because damaged text layers turn a micro sign into an `m` and the value is then a thousand
  times wrong while every text check passes;
- a `compound` value carries SMILES and InChIKey, and the InChIKey is recomputed when RDKit is installed.

One gap is deliberate and worth knowing: when a record's `evidence_level` is `metadata` and the batch holds
no text for that paper, there is nothing to check a quote or a number against, so neither check runs. Such
a record passes `check` on its shape alone. Treat values from metadata-only records as unverified.

### `zotero_map`: how the papers in a Zotero library cite each other

```bash
python -m artifactaudit.zotero_map                                # ~/Zotero/zotero.sqlite -> zotero-visualizer.html
python -m artifactaudit.zotero_map --db PATH --out map.html
python -m artifactaudit.zotero_map --collection "Reading group"    # one collection and its children
python -m artifactaudit.zotero_map --json records.json             # also write the extracted records
python -m artifactaudit.zotero_map --notes zotero-notes            # mark papers that have a zotero_note note
python -m artifactaudit.zotero_map --crossref                      # opt-in: add Crossref reference lists
```

The output is one self-contained HTML page with filters, a timeline and explained recommendations. It
works offline; with no database, open the page and drop a `.bib`, `.ris` or `.json` export on it.

Zotero's relation table usually holds merge history rather than citations, so a map built from it alone
shows no citation edges and reports nothing wrong. Edges are therefore read from the full text Zotero has
already indexed (`storage/<key>/.zotero-ft-cache`), matched against papers that are themselves in the
library:

- `doi`: the cited paper's DOI occurs in the text;
- `volpg`: its volume and first page occur together, with its year within 60 characters and its first
  author's surname within the preceding 400 (for reference lists that print no DOI).

A paper with no usable full text can be cited but cannot cite. It is marked `ft: false`, so the page never
presents "we could not look" as "this paper is isolated". Two things look like full text and are not: an
attachment that is another paper (dropped and reported) and a correction notice or abstract page (too
short to count).

The database is copied, with its `-wal` file, before it is opened; Zotero is never written. If Zotero is
mid-write, the tool says so and asks you to run again rather than reading a torn copy.

### `zotero_missing`: what the library keeps citing and does not hold

```bash
python -m artifactaudit.zotero_missing                         # cited by at least 4 library papers
python -m artifactaudit.zotero_missing --min 3 --collection "Reading group" --out DIR
python -m artifactaudit.zotero_missing --also refs.bib --also other-library.json
python -m artifactaudit.zotero_missing --leave-out 10.5555/held-paper    # control
```

Reference lists come from api.crossref.org: the DOIs of library papers go out, and then the DOIs of the
cited works that reach (or nearly reach) the threshold, to fetch their titles. Nothing else is sent. Replies
are cached in `OUT/crossref_refs_full.json` (default `OUT` is `./zotero-missing`), and the list is written to
`OUT/missing*.html`.

The number reported is how many **different** library papers cite the work. Two entries of one paper
(duplicate entries, two language editions of one article) count once. It is not a judgement that the work
matters: a library built around one group's papers will show that group's favourite references. Not seen:
references Crossref lists without a DOI, and library papers without a DOI or without a deposited list; the
counts of each are printed with the result. `--also FILE` (repeatable) marks works already held elsewhere:
any DOI found in that file counts, and the file's name is the label. `--leave-out DOI` pretends a held paper
is missing, as a positive control: if at least `--min` library papers cite it, it must appear in the list.

### `zotero_note`: reading notes linked to Zotero, written only on demand

**Link (default, touches nothing in Zotero).** A note lives in `NOTES/<item key>.md` with a rendered
`.html` beside it (`NOTES` is `$ARTIFACTAUDIT_NOTES`, default `./zotero-notes`). It links to the paper with
`zotero://select`, and `zotero_map --notes NOTES` marks the paper on the map.

```bash
python -m artifactaudit.zotero_note status                          # is Zotero running
python -m artifactaudit.zotero_note find "10.5555/example"          # or words from the title
python -m artifactaudit.zotero_note new KEY --body note.md --published
python -m artifactaudit.zotero_note from-batch BATCH KEY --published  # from a litbatch record
python -m artifactaudit.zotero_note list
```

**Write (one paper, when its owner asks).** Zotero 7's own interfaces cannot attach a note to an existing
item: the local API is read-only, and the connector only creates new items. So this tool never writes to
Zotero. `prepare KEY` writes three scripts that the **person** pastes into Tools > Developer > Run
JavaScript:

| script | effect |
|---|---|
| `1-preview` | changes nothing; says what would happen |
| `2-write` | adds one child note |
| `3-undo` | moves that note to the Trash, unless it was edited since |

Each script checks that the item still has the expected title and DOI, and refuses to write twice. `verify
KEY` then checks, read-only, that the note is in Zotero and unchanged.

A synced library uploads notes to zotero.org, so `prepare` refuses a note that was not declared
`--published` (published information only), or that contains a term from `$ARTIFACTAUDIT_DENYLIST` (one
term per line, `#` comments allowed; a missing list refuses rather than passes), a sequence registered
with `confidential`, or a home-directory path (`/Users/…`, `/home/…`, `/private/…`, `C:\Users\…`). `from-batch` refuses while the batch still has `check` errors.

### `littrack`: a daily, ranked list of new papers on one topic

```bash
cp "$(python -c 'import artifactaudit, pathlib; print(pathlib.Path(artifactaudit.__file__).with_name("littrack_example.json"))')" my-topic.json
# edit my-topic.json, then:
python -m artifactaudit.littrack --profile my-topic.json            # one pass
python -m artifactaudit.littrack --profile my-topic.json --all      # force every source now
python -m artifactaudit.littrack --profile my-topic.json --only biorxiv pubmed
python -m artifactaudit.littrack --profile my-topic.json --no-gate  # do not ask the model this pass
python -m artifactaudit.littrack --profile my-topic.json --report   # rebuild the list, no fetching, no model
python -m artifactaudit.littrack --profile my-topic.json --status   # counters as JSON
```

Run it from a scheduler (cron, launchd, a systemd timer) as often as you like: a file lock lets one pass run
at a time, and a second pass started meanwhile exits without doing anything. Journals and PubMed are
fetched at most every 20 hours after a complete pass unless `--all` is given; a failed or partial source
is retried, at most every 3 hours; bioRxiv is fetched on every pass.

Rules it follows:

1. A source is `ok`, `partial` or `failed`. Its checkpoint moves **only** on `ok`; a failed source keeps its
   old window, so the next run covers it. "Failed" is never shown as "no new papers". A source that hits its
   per-run limit (2,000 records; 500 per PubMed query) is partial and keeps its window.
2. Windows overlap (bioRxiv by one day, the others by seven) so late indexing is caught; the first run
   looks back 7 days (bioRxiv) or 30 (the others). Papers are stored once, by DOI.
3. Every paper kept stays stored with its verdict. `pending` means not judged; it is asked again until it
   is. A tracker that marks an unanswered paper as seen loses it silently, and its health check stays green.
4. The list does not depend on a model. Ranking is deterministic and explained: topic words from the
   profile, how many papers of your Zotero library the new paper cites (compared locally), known authors. A
   relevance verdict from an OpenAI-compatible chat-completions endpoint is added when one is configured
   (`$LITTRACK_MODEL_URL`, `$LITTRACK_MODEL`); at most `--cap` papers (default 40) are put to it per pass. A
   missing verdict is shown as missing.
5. `counters.json` says what was produced: papers judged, complete source passes, the last complete one.

The profile (JSON) holds everything topic-specific. `littrack_example.json` is a worked example from an
unrelated field (antimicrobial resistance). Unknown keys are refused, so a typo cannot silently switch a
rule off, and a profile with neither `keep_words` nor `title_weights` is refused because nothing would
ever be kept.

| key | meaning |
|---|---|
| `topic` | one sentence put to the model: what counts as on-topic |
| `keep_words` | a paper with none of these in title or abstract, and citing nothing in your library, is not kept |
| `title_weights` | regex -> points when it matches the title (a quarter in the abstract) |
| `downweight` | `{"terms": [...], "unless": regex}`: weights whose regex contains a term count a quarter unless `unless` matches the text |
| `journals` | ISSN -> short name; fetched from Crossref by creation date |
| `pubmed` | queries in PubMed syntax |
| `tiers` | two score thresholds, for groups A and B |
| `_comment` | free text, ignored |

State lives in `$LITTRACK_STATE` (default `./littrack-state`):

| file | content |
|---|---|
| `tracker.sqlite3` | every kept paper, its score, its verdict and each source's checkpoint |
| `daily/<date>.md` | the day's list |
| `latest.html` | the newest list as a page |
| `counters.json` | what was produced, for a health check |
| `library-cache.json` | DOIs read from your Zotero library (`$LITTRACK_ZOTERO_DB`, default `~/Zotero/zotero.sqlite`) |
| `littrack.log` | one timestamped line per step |

## Configuration reference

Environment variables read by the package. None is required.

| variable | read by | default | meaning |
|---|---|---|---|
| `ARTIFACTAUDIT_CONFIDENTIAL_SEQS` | `confidential` | `./state/confidential-seqs.txt` if present | registry of sequences that must not be sent; a configured path that does not exist raises |
| `ARTIFACTAUDIT_DENYLIST` | `zotero_note` | unset (then `prepare` refuses) | terms a note may not contain, one per line |
| `ARTIFACTAUDIT_NOTES` | `zotero_note`, `zotero_map` | `./zotero-notes` | folder of local notes |
| `LITTRACK_PROFILE` | `littrack` | the bundled example | profile JSON, when `--profile` is not given |
| `LITTRACK_STATE` | `littrack` | `./littrack-state` | state folder |
| `LITTRACK_ZOTERO_DB` | `littrack` | `~/Zotero/zotero.sqlite` | library used for citation scoring |
| `LITTRACK_MODEL_URL` | `littrack` | unset (no model) | OpenAI-compatible `/v1/chat/completions` URL, for example a local server |
| `LITTRACK_MODEL` | `littrack` | unset | model name sent to that endpoint |
| `LITTRACK_MODEL_HOSTS` | `littrack` | unset (loopback only) | comma-separated host names, besides loopback, that the model URL may point to, for example a GPU machine on your network |

The egress allowlist is deliberately not configurable from the environment; edit `ALLOWED_HOSTS` in
`artifactaudit/egress.py`.

## Exit codes

| command | 0 | 1 | 2 |
|---|---|---|---|
| any `--selftest` | all cases passed | a case failed | |
| `litbatch init` | batch frozen | | refused (batch exists, or invalid fields) |
| `litbatch check` | no errors (warnings allowed) | errors remain | |
| `litbatch export` | workbook written | errors remain; nothing written | |
| `zotero_map` | page written | | no Zotero database at `--db` |
| `zotero_note` | done | no such paper, `prepare` refused, or `verify` found the note missing or changed | bad usage, or not an item key |
| `zotero_missing`, `littrack` | pass finished | | |

A problem that stops a run before it starts (Zotero mid-write, an unknown profile key, Crossref removed
from the allowlist for `zotero_map --crossref` or `zotero_missing`) exits non-zero with a one-line message
instead of a traceback. `littrack` exits 0 when another pass holds the lock, and says so. A `littrack`
source that cannot be fetched (unreachable, or refused by the allowlist) does not change the exit code: it
is recorded as `failed`, keeps its window, and shows in the list and in `counters.json`.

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

For tools you write yourself, open URLs with `egress.urlopen` rather than checking `is_allowed_url` and
calling `urllib.request.urlopen`: the check alone does not cover redirects.

## Project layout

```text
artifactaudit/
  xref.py reconcile.py induction.py provenance.py ingest.py     integrity
  egress.py confidential.py                                     confinement
  litbatch.py zotero_map.py zotero_missing.py zotero_note.py littrack.py
  zotero_map_template.html littrack_example.json                package data for the literature tools
sandbox/
  agent.sb run-sandboxed.sh README.md                           macOS Seatbelt profile and wrapper
tests/                                                          pytest suite, synthetic fixtures only
PROVENANCE.md                                                   where this code came from, what was changed
```

## Tests and CI

```bash
pip install -e ".[dev]"
python -m pytest -q
```

The suite uses synthetic fixtures only and needs no network. The egress tests check the allowlist
logic (`is_allowed_url`, `scan_text`, `assert_airgap`) and, on two loopback servers, the per-hop gate in
`egress.urlopen`: a redirect to an unlisted host is refused at any hop and the destination is never
contacted, a redirect within the list is followed, and, as the control, a bare `urllib.request.urlopen`
does follow the same redirect. The literature tests run each tool's self-test plus routing tests that fail
if a fetch reaches the network layer with the allowlist emptied, or if a bare `urllib.request.urlopen(`
appears outside the two declared local calls.

CI runs three jobs on every push: the core suite on Python 3.10 and 3.12 with **only pytest installed**
(which is what shows the core needs nothing beyond the standard library), and a third on 3.12 with the
`documents` extra installed in editable mode, which also imports the package and `ingest`. Because the
install is editable and the import runs from the repository root, that step does not prove that a
non-editable install ships every file.

## Scope and honesty

Every function in the seven integrity and confinement modules is deterministic. All of them are covered by
the test suite except `ingest`'s text-extraction path (`extract_text`, `pdf_text`, `pptx_text`, `ocr_pdf`,
`format_inventory`) and `egress.force_hf_offline`. The literature tools are covered by their own self-tests, run by the suite; their
live network paths (Crossref, PubMed, bioRxiv, a model endpoint) and the scripts `zotero_note` prepares for
Zotero's Run JavaScript window are not exercised by CI. The checks are **necessary, not sufficient**, and
each has a limit worth knowing before you rely on it:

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
  scheme is invisible to it: `scp`, `rsync -e ssh`, a git remote over SSH, `nc`. For those it returns
  "nothing offending", which is not the same as "nothing leaves". It covers the fetch-shaped half of the
  problem; the kernel sandbox is what closes the rest.
- `egress.urlopen` checks hosts, not content. A listed host receives whatever the caller sends it.
- `litbatch` proves that a quote occurs in the paper, not that it supports the value next to it. That
  judgement stays with the reader, preferably a second, independent one.
- `zotero_map` finds citations by DOI, or by volume + first page + year + first author's surname, in the
  full text Zotero indexed. How many citations it finds depends on how much full text Zotero indexed;
  `--crossref` adds the reference lists Crossref holds and shows what the text search missed. A paper
  without indexed full text cannot cite anything on the map.
- `zotero_missing` sees only references that Crossref holds with a DOI.
- `littrack`'s ranking is a sum of weighted words and library citations, not a judgement of quality; a
  journal paper whose title and abstract carry none of the profile's words, and whose reference list is
  not deposited, is not kept.
- Passing every check does not mean the figures are right.

## Provenance

`artifactaudit` is a whitelist extraction from a larger private research agent: only the parts that carry
no research content. See [PROVENANCE.md](PROVENANCE.md) for how the extraction works, which gates the build
runs, and exactly what was changed.

## License

MIT. See `LICENSE`.
