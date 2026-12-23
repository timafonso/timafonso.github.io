#!/usr/bin/env python3
"""Keep the publications on the site in sync with the outside world.

Two modes, both driven by the Markdown files in ``_publications/``:

* ``citations`` — look up each paper's citation count on OpenAlex and write
  ``_data/citations.yml``. Safe to run on a schedule and commit automatically:
  it only ever rewrites that one generated data file, never the hand-written
  publication pages.

* ``venues`` — detect preprints that have since appeared in a peer-reviewed
  venue (via the arXiv API and OpenAlex) and apply *surgical* edits to the
  affected publication files' front matter (``venue``, ``category``,
  ``paperurl``). It never touches the body text or the BibTeX block, and it is
  meant to run behind a pull request so a human reviews the result.

Only the Python standard library plus ``requests`` + ``PyYAML`` are needed.
No API keys are required. Set the optional ``OPENALEX_MAILTO`` environment
variable to your e-mail to join OpenAlex's faster "polite pool" (left unset by
default so no personal data is sent unless you opt in).
"""

from __future__ import annotations

import os
import re
import sys
import time
import pathlib
import datetime
import xml.etree.ElementTree as ET

import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
PUB_DIR = ROOT / "_publications"
DATA_FILE = ROOT / "_data" / "citations.yml"

OPENALEX = "https://api.openalex.org/works"
ARXIV_API = "https://export.arxiv.org/api/query"
MAILTO = os.environ.get("OPENALEX_MAILTO", "").strip()
USER_AGENT = "timafonso.github.io-publication-updater/1.0 (+https://github.com/timafonso)"

ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,6})", re.I)
ARXIV_DOI_RE = re.compile(r"10\.48550/arxiv", re.I)
BIBTEX_DOI_RE = re.compile(r"doi\s*=\s*\{([^}]+)\}", re.I)

# Words in a venue string that mark it as a conference rather than a journal.
CONFERENCE_HINTS = (
    "proceedings", "conference", "workshop", "symposium", "annual meeting",
    "international joint", "neurips", "icml", "iclr", "acl", "emnlp",
)


# --------------------------------------------------------------------------- #
# Reading the publication files
# --------------------------------------------------------------------------- #
def split_front_matter(text: str):
    """Return (front_matter_text, body_text). Assumes a leading '---' block."""
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not m:
        return None, text
    return m.group(1), m.group(2)


def field(front: str, name: str):
    """Pull a simple scalar front-matter field, stripping surrounding quotes."""
    m = re.search(rf"^{name}:[ \t]*(.*?)[ \t]*$", front, re.M)
    if not m:
        return None
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] in "'\"" and val[-1] == val[0]:
        val = val[1:-1]
    return val or None


def slug_for(permalink: str, path: pathlib.Path) -> str:
    """Stable key shared with the Liquid template: last segment of the permalink."""
    if permalink:
        parts = [p for p in permalink.split("/") if p]
        if parts:
            return parts[-1]
    return path.stem  # fallback


def load_publications():
    pubs = []
    for path in sorted(PUB_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        front, _ = split_front_matter(text)
        if front is None:
            continue
        paperurl = field(front, "paperurl") or ""
        arxiv_m = ARXIV_RE.search(paperurl)
        bib_doi_m = BIBTEX_DOI_RE.search(front)
        bib_doi = bib_doi_m.group(1).strip() if bib_doi_m else None
        pubs.append({
            "path": path,
            "text": text,
            "front": front,
            "title": field(front, "title") or path.stem,
            "slug": slug_for(field(front, "permalink"), path),
            "category": field(front, "category"),
            "venue": field(front, "venue"),
            "paperurl": paperurl,
            "arxiv_id": arxiv_m.group(1) if arxiv_m else None,
            "bibtex_doi": None if (bib_doi and ARXIV_DOI_RE.search(bib_doi)) else bib_doi,
        })
    return pubs


# --------------------------------------------------------------------------- #
# External lookups
# --------------------------------------------------------------------------- #
def _session():
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    return s


def openalex_work(session, doi: str):
    """Fetch an OpenAlex work by DOI. Returns the JSON dict or None."""
    params = {}
    if MAILTO:
        params["mailto"] = MAILTO
    url = f"{OPENALEX}/https://doi.org/{doi}"
    for attempt in range(3):
        try:
            r = session.get(url, params=params, timeout=30)
        except requests.RequestException:
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 200:
            return r.json()
        if r.status_code == 404:
            return None
        time.sleep(2 * (attempt + 1))
    return None


def best_doi(pub):
    """Prefer a real publisher DOI; otherwise fall back to the arXiv DOI."""
    if pub["bibtex_doi"]:
        return pub["bibtex_doi"]
    if pub["arxiv_id"]:
        return f"10.48550/arXiv.{pub['arxiv_id']}"
    return None


def arxiv_published_info(session, arxiv_id: str):
    """Ask the arXiv API whether the author has linked a published version.

    Returns (journal_ref, doi) with either value possibly None.
    """
    try:
        r = session.get(ARXIV_API, params={"id_list": arxiv_id}, timeout=30,
                        headers={"Accept": "application/atom+xml"})
        r.raise_for_status()
    except requests.RequestException:
        return None, None
    ns = {"a": "http://www.w3.org/2005/Atom",
          "arxiv": "http://arxiv.org/schemas/atom"}
    try:
        entry = ET.fromstring(r.text).find("a:entry", ns)
    except ET.ParseError:
        return None, None
    if entry is None:
        return None, None
    jr = entry.find("arxiv:journal_ref", ns)
    doi = entry.find("arxiv:doi", ns)
    return (jr.text.strip() if jr is not None and jr.text else None,
            doi.text.strip() if doi is not None and doi.text else None)


# --------------------------------------------------------------------------- #
# Mode: citations
# --------------------------------------------------------------------------- #
def run_citations():
    session = _session()
    pubs = load_publications()
    rows = []
    total = 0
    for pub in pubs:
        doi = best_doi(pub)
        if not doi:
            print(f"  ? {pub['slug']}: no DOI/arXiv id, skipped")
            continue
        work = openalex_work(session, doi)
        time.sleep(1)  # be gentle with the API
        if not work:
            print(f"  ! {pub['slug']}: not found on OpenAlex ({doi})")
            continue
        count = int(work.get("cited_by_count") or 0)
        oa_id = (work.get("id") or "").rsplit("/", 1)[-1]
        total += count
        rows.append((pub["slug"], count, oa_id))
        print(f"  ✓ {pub['slug']}: {count} citations")

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.date.today().isoformat()
    lines = [
        "# Auto-generated by scripts/update_publications.py — do not edit by hand.",
        "# Citation counts come from OpenAlex (https://openalex.org).",
        f"updated: \"{today}\"",
        "source: OpenAlex",
        f"total: {total}",
        "papers:",
    ]
    for slug, count, oa_id in rows:
        lines.append(f"  \"{slug}\":")
        lines.append(f"    count: {count}")
        lines.append(f"    openalex: \"{oa_id}\"")
    DATA_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote {DATA_FILE.relative_to(ROOT)} — total {total} citations "
          f"across {len(rows)} papers.")
    return 0


# --------------------------------------------------------------------------- #
# Mode: venues
# --------------------------------------------------------------------------- #
def guess_category(venue: str) -> str:
    low = venue.lower()
    if any(h in low for h in CONFERENCE_HINTS):
        return "conferences"
    return "manuscripts"


def yaml_quote(value: str) -> str:
    """Quote a scalar for YAML front matter, preferring single quotes."""
    return "'" + value.replace("'", "''") + "'"


def replace_field(text: str, name: str, new_value: str) -> str:
    pattern = re.compile(rf"^({name}:)[ \t]*.*$", re.M)
    return pattern.sub(lambda m: f"{m.group(1)} {new_value}", text, count=1)


def run_venues():
    session = _session()
    pubs = load_publications()
    changes = []

    for pub in pubs:
        # Only consider things we currently present as un-published preprints.
        is_preprint = (pub["category"] == "preprints") or \
            (pub["venue"] and pub["venue"].lower().startswith("arxiv"))
        if not is_preprint or not pub["arxiv_id"]:
            continue

        journal_ref, arxiv_doi = arxiv_published_info(session, pub["arxiv_id"])
        time.sleep(1)

        pub_venue = None
        pub_doi = None

        # Signal 1: the author linked the published version on arXiv.
        if journal_ref:
            pub_venue = journal_ref
            pub_doi = arxiv_doi

        # Signal 2: OpenAlex has a canonical, non-arXiv DOI for the work.
        work = openalex_work(session, f"10.48550/arXiv.{pub['arxiv_id']}")
        time.sleep(1)
        if work:
            canonical = (work.get("doi") or "").replace("https://doi.org/", "")
            if canonical and not ARXIV_DOI_RE.search(canonical):
                pub_doi = pub_doi or canonical
                src = ((work.get("primary_location") or {}).get("source") or {})
                name = src.get("display_name")
                if name and "arxiv" not in name.lower():
                    pub_venue = pub_venue or name

        if not pub_venue:
            continue  # still an unpublished preprint — nothing to do

        new_category = guess_category(pub_venue)
        new_text = pub["text"]
        new_text = replace_field(new_text, "venue", yaml_quote(pub_venue))
        if pub["category"] is not None:
            new_text = replace_field(new_text, "category", new_category)
        if pub_doi:
            new_text = replace_field(
                new_text, "paperurl", yaml_quote(f"https://doi.org/{pub_doi}"))

        if new_text != pub["text"]:
            pub["path"].write_text(new_text, encoding="utf-8")
            changes.append({
                "title": pub["title"],
                "file": str(pub["path"].relative_to(ROOT)),
                "venue": pub_venue,
                "category": new_category,
                "doi": pub_doi,
                "arxiv_id": pub["arxiv_id"],
            })
            print(f"  ★ {pub['slug']} -> {pub_venue}")
        else:
            print(f"  = {pub['slug']}: still a preprint")

    _emit_venue_outputs(changes)
    return 0


def _emit_venue_outputs(changes):
    """Write GitHub Actions outputs so a workflow can open a PR with details."""
    if changes:
        body_lines = [
            "Automated detection found that the following preprint(s) now appear "
            "in a peer-reviewed venue. The front matter has been updated "
            "mechanically — **please double-check the venue name and update the "
            "`citation` string, `bibtex` block, and the arXiv button in the body "
            "by hand** before merging.\n",
        ]
        for c in changes:
            body_lines.append(
                f"- **{c['title']}** (`{c['file']}`)\n"
                f"  - venue → _{c['venue']}_\n"
                f"  - category → `{c['category']}`\n"
                f"  - DOI → {c['doi'] or 'n/a'} (was arXiv:{c['arxiv_id']})"
            )
        body = "\n".join(body_lines)
    else:
        body = "No newly published preprints detected."

    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"changes={'true' if changes else 'false'}\n")
            fh.write("body<<__BODY_EOF__\n" + body + "\n__BODY_EOF__\n")
    print("\n" + body)


# --------------------------------------------------------------------------- #
def main(argv):
    mode = argv[1] if len(argv) > 1 else ""
    if mode == "citations":
        return run_citations()
    if mode == "venues":
        return run_venues()
    print(__doc__)
    print("\nUsage: python scripts/update_publications.py {citations|venues}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
