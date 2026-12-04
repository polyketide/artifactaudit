"""Egress policy (data-exfiltration boundary) — the in-process half of a two-layer defense.

Layer 1 (authoritative): OS-level — run the agent under `sandbox/agent.sb` (macOS Seatbelt) so
the process *physically* cannot open an outbound socket or write outside its workspace. Prompt
tricks can't bypass the kernel. See sandbox/README.md.

Layer 2 (this file, defense-in-depth): a host **allowlist** the gate consults, so any tool that
would reach a non-allowlisted host (a WebFetch URL, a `curl`/`wget` in Bash) is denied *before* it
runs. This is still in-process and heuristic — it backstops the OS layer and gives a clear reason,
it does not replace it. Pure stdlib; unit-tested offline.
"""
from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request

# The hosts a process is allowed to reach. Everything else is treated as potential exfiltration and
# denied before the call runs. Keep this list minimal, and keep the comments to one word: a roster of
# databases is itself informative about what the work is, which is the opposite of the point.
ALLOWED_HOSTS = frozenset({
    "eutils.ncbi.nlm.nih.gov",          # PubMed
    "www.ebi.ac.uk",                    # EBI / Europe PMC
    "ebi.ac.uk",                        # EBI / Europe PMC
    "api.crossref.org",                 # Crossref
    "api.biorxiv.org",                  # bioRxiv preprint listings (littrack)
    "rest.uniprot.org",                 # UniProt
    "www.rhea-db.org",                  # Rhea
    "rest.kegg.jp",                     # KEGG
    "reactome.org",                     # Reactome
    "string-db.org",                    # STRING
    "mibig.secondarymetabolites.org",   # MIBiG
    "dl.secondarymetabolites.org",      # MIBiG archive
    "www.npatlas.org",                  # NPAtlas
    "coconut.naturalproducts.net",      # COCONUT
    "coconut.s3.uni-jena.de",           # COCONUT dump
    "files.rcsb.org",                   # PDB coordinates
    "www.ncbi.nlm.nih.gov",             # PMC OA service
    "pmc.ncbi.nlm.nih.gov",             # PMC article HTML
    "cdn.ncbi.nlm.nih.gov",             # PMC figure images
    "doi.org",                          # DOI metadata
    "raw.githubusercontent.com",        # CSL styles
})

# Env vars that put the Hugging Face stack (huggingface_hub / transformers / datasets /
# sentence-transformers) into cache-only mode. Without them, loading even a fully CACHED model sends
# HEAD requests to huggingface.co, which the allowlist above cannot see (the library opens its own
# connections). With the flags set, a cached model loads with no network attempt. Call this before
# assert_airgap() in a process that loads such a model.
HF_OFFLINE_ENV = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE")


def force_hf_offline() -> None:
    """Put the Hugging Face libraries in offline mode for this process and its children. Idempotent.

    Sets the env vars (read at import time, and inherited by subprocesses), and, if
    `huggingface_hub.constants` is ALREADY imported, also patches its module-global flag, because
    `is_offline_mode()` returns that global, which was computed from the environment at import."""
    import os
    import sys
    for key in HF_OFFLINE_ENV:
        os.environ[key] = "1"
    constants = sys.modules.get("huggingface_hub.constants")
    if constants is not None:
        constants.HF_HUB_OFFLINE = True


def assert_airgap() -> None:
    """Empty the allowlist IN-PROCESS so any URL is treated as exfiltration (the soft layer of the
    two-layer air-gap; the kernel sandbox/agent.sb is the hard layer). Idempotent.

    Because is_allowed_host/is_allowed_url/scan_text read the module-global ALLOWED_HOSTS, emptying
    it makes EVERY URL non-allowlisted → scan_text returns (False, [url]) and the registry router +
    gate deny. We rebind the name to a fresh empty frozenset (never mutate in place).

    The allowlist only governs traffic that goes through this module. Libraries that open their own
    connections are switched off separately: `force_hf_offline()` (Hugging Face model loading)."""
    global ALLOWED_HOSTS
    ALLOWED_HOSTS = frozenset()
    force_hf_offline()


_URL = re.compile(r"\b(?:https?|ftp)://[^\s'\"|>)]+", re.I)


def host_of(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url.strip()).hostname or "").lower()
    except Exception:
        return ""


def is_allowed_host(host: str) -> bool:
    """Allow an exact allowlisted host or a subdomain of one (e.g. x.ebi.ac.uk)."""
    host = (host or "").lower()
    return any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)


def is_allowed_url(url: str) -> bool:
    return is_allowed_host(host_of(url))


def scan_text(text: str) -> tuple[bool, list[str]]:
    """Find URLs in free text (e.g. a shell command); return (all_allowed, offending_urls).

    HONEST LIMIT, and a real one: this finds only http, https and ftp URLs. A command that moves data
    without a URL scheme is invisible to it — `scp file user@host:/path`, `rsync -e ssh`, a git remote
    over SSH, `nc host port`, a DNS channel. For those it returns (True, []), which reads as "nothing
    offending" and is not the same as "nothing leaves". Treat it as a check on the fetch-shaped half of
    the problem; the kernel sandbox is what closes the rest.
    """
    offending = [u for u in _URL.findall(text or "") if not is_allowed_url(u)]
    return (not offending, offending)


# --- allowlist-enforcing urlopen (every hop, not just the first) -----------------------------------
# Audit finding: tools checked is_allowed_url(url) and then called urllib.request.urlopen, which
# follows 30x redirects on its own. An allowlisted host that redirected elsewhere (doi.org → a publisher,
# or a compromised/misconfigured endpoint) was fetched without a second check, and the result still named
# the original URL as its source. Reproduced on loopback: the off-list host was hit once per tool.
# `urlopen` below checks the first URL AND every redirect target against the same allowlist.

class EgressBlocked(urllib.error.URLError):
    """A request (or one of its redirects) targeted a host outside ALLOWED_HOSTS. Subclasses URLError so
    existing `except URLError` handlers report it as a failed fetch instead of crashing."""


class _AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_allowed_url(newurl):
            raise EgressBlocked(f"egress gate: {code} redirect from {host_of(req.full_url)!r} "
                                f"to non-allowlisted host {host_of(newurl)!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urlopen(req, timeout: float):
    """Drop-in for urllib.request.urlopen(req, timeout=...) that refuses any non-allowlisted hop.
    The allowlist is read at call time, so assert_airgap() applies to requests opened after it."""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    if not is_allowed_url(url):
        raise EgressBlocked(f"egress gate: {host_of(url)!r} not allowlisted")
    return urllib.request.build_opener(_AllowlistRedirectHandler).open(req, timeout=timeout)
