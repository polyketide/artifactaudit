"""artifactaudit — deterministic guardrails for AI-assisted research.

Two halves of checks that neither call a model nor open a socket, and a set of literature tools.

**integrity** — does this set of research artifacts actually hang together?
    `xref`        cross-artifact referencing plus unfilled placeholders ("Figure Sx", "[ID]", "n = [3]")
    `reconcile`   the same quantity reported differently in two places, incl. qualitative-vs-numeric
    `induction`   claim to evidence to strength to controls: catches overclaim and unbounded negatives
    `provenance`  a recorded finding must name its source of record, not a downstream summary
    `ingest`      inventory, text extraction and read coverage, so "I read the folder" is checkable

**confinement** — can a process work over unpublished data without that data leaving the machine?
    `egress`      host allowlist plus a URL scan of free text; `assert_airgap()` for a hard local mode
    `confidential` an unpublished-sequence registry: refuse to transmit *these*, allow everything else
    `sandbox/`    an OS-level companion (macOS Seatbelt profile) — the layer that actually holds

**literature** — reading, mapping and tracking papers, with the same refusal to trust what was not checked.
    `litbatch`       many papers x the same fields: frozen contract, verbatim-quote evidence gate, workbook
    `zotero_map`     an offline page of how the papers in a Zotero library cite each other (read-only)
    `zotero_missing` works several library papers cite that the library does not hold (Crossref, opt-in)
    `zotero_note`    reading notes linked to Zotero items; writing into Zotero only by the person, on request
    `littrack`       new papers from journals, PubMed and bioRxiv into a ranked daily list; failed sources
                     are reported as failed, unjudged papers stay pending
    These are tools rather than pure checks: four of them go to the network when asked to, always through
    `egress`, and their user-facing text is Chinese.

Every function in the seven integrity and confinement modules is deterministic and covered by the test suite. The honest
limits of each check are stated in its own docstring and collected in the README, because a guardrail
that is weaker than advertised is worse than none.
"""
__all__ = ["xref", "reconcile", "induction", "provenance", "ingest", "egress", "confidential",
           "litbatch", "zotero_map", "zotero_missing", "zotero_note", "littrack"]
__version__ = "0.2.0"
