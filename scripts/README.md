# scripts/

Utility scripts for the Academic Pages template.

## `make-og-image.py`

Generates the default Open Graph / social preview image at
`images/og-image.png` (1200x630 PNG) used by `_includes/seo.html` when a page
does not define its own header image.

```
python3 scripts/make-og-image.py
```

Requirements:

- Python 3 with [Pillow](https://python-pillow.org) (`pip install Pillow`)
- A TrueType font; defaults to DejaVu Sans (`/usr/share/fonts/truetype/dejavu`),
  override with the `FONT_DIR` environment variable
- The site favicon at `images/favicon-512x512.png` (already in the template);
  it is composited as the card logo

The output is byte-reproducible for a given Pillow/font version and is committed
to the repo, so the build itself does not need Pillow.

## `update_publications.py`

Keeps the publications in sync with the outside world, driven by the Markdown
files in `_publications/`. Two modes:

```
python3 scripts/update_publications.py citations   # refresh citation counts
python3 scripts/update_publications.py venues      # detect published preprints
```

Requirements: Python 3 with [`requests`](https://pypi.org/project/requests/)
(`pip install requests`). No API key is needed.

### `citations`

Looks up each paper on [OpenAlex](https://openalex.org) (by its publisher DOI,
falling back to the arXiv DOI `10.48550/arXiv.<id>`) and writes
`_data/citations.yml` — a generated file keyed by the last segment of each
publication's `permalink`. The site reads it in
`_includes/components/citations.html` to show a per-paper badge (hidden when the
count is 0) and a total on the Publications page. **This is the only file the
mode writes**; the publication pages are never touched.

Runs weekly via `.github/workflows/update-citations.yml`, which commits the
updated counts; the Pages deploy workflow then rebuilds the site (it listens for
that workflow through `workflow_run`).

### `venues`

Checks each preprint (via the arXiv API's `journal_ref`/`doi` and OpenAlex's
canonical DOI) to see whether it has appeared in a peer-reviewed venue. If so it
makes *surgical* front-matter edits to that file only — `venue`, `category`,
`paperurl` — and never touches the body or the BibTeX block. The citation and
BibTeX strings are left for you to polish by hand.

Runs monthly via `.github/workflows/detect-published.yml`, which opens a **pull
request** with the proposed changes so you review and merge them. Nothing is
published automatically.

### Optional / one-time setup

- **Polite pool (optional):** add a repository *variable* `OPENALEX_MAILTO` set
  to your e-mail (Settings → Secrets and variables → Actions → Variables) to use
  OpenAlex's faster tier. Left unset, no e-mail is sent.
- **For the review PR:** enable Settings → Actions → General → *Allow GitHub
  Actions to create and approve pull requests*, or the `venues` workflow can't
  open its PR.
