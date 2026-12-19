# Tools guide: model scripts and documentation

The `obzen-listen` folder has three Python helpers for models and two documentation pipelines. None of them runs on a device.

## Structure

| Path | Purpose | Needs |
|---|---|---|
| `download_models.py` | Downloads the English models into `app/assets/models/` | Python 3 standard library, internet |
| `spring_to_ckpt.py` | Turns a SPRINGLab TorchScript model into an icefall `epoch-99.pt` checkpoint | PyTorch |
| `scripts/gen_api_reference.py` | Writes Part 6 (`docs/api/*.md`) from the source code | Python 3 standard library |
| `scripts/diagrams.py` | Draws the SVG diagrams in `docs/diagrams/` | Python 3 standard library |
| `scripts/check_docs.py` | Checks that every file path, `--dart-define` and link named in the docs exists | Python 3 standard library |
| `scripts/build_pdf.py` | Builds this combined PDF | `Markdown`, `PyMuPDF`, `playwright`, and Google Chrome installed |
| `docs/publish.py`, `docs/verify_exports.py` | Build and verify the separate product and engineering HTML/PDF libraries | `docs/requirements.txt` (Markdown, reportlab, pypdf, PyMuPDF) |

## Model scripts

`python download_models.py` runs once per machine before building the app. It skips files that already exist and aren't empty, so it is safe to run again. `spring_to_ckpt.py` is used only when converting an Indian language; the full procedure is in Part 2, *Language models*.

## This combined PDF

From `obzen-listen`, with Python 3.12 and Chrome installed:

```powershell
python -m pip install Markdown PyMuPDF playwright
python scripts/gen_api_reference.py --check   # Part 6; fails if a handler or citation can't be found
python scripts/diagrams.py                    # SVG diagrams
python scripts/check_docs.py                  # paths, defines and links named in the docs
python scripts/build_pdf.py                   # runs the three above, then renders and merges
```

The output is `docs-output/OBZEN Listen - Complete documentation.pdf`. Use `--out <folder>` to write somewhere else. `build_pdf.py` renders each Markdown file with headless Chrome (A4), then merges them with PyMuPDF. It adds the cover, the clickable contents, part pages, page numbers and nested bookmarks. The order of documents is the `PARTS` list at the top of `scripts/build_pdf.py`.

To change the documentation, edit the Markdown in `docs/reference/`, `docs/product/` or `docs/internal/`, or the code for Part 6, then run `build_pdf.py` again. Don't edit `docs/api/*.md` by hand.

## Product and engineering libraries

`docs/publish.py` is the older, separate publisher for the product and engineering articles. It writes HTML catalogs and chapter PDFs, by default to `Downloads/OBZEN Listen Documentation`. See `docs/README.md` (Part 5).
