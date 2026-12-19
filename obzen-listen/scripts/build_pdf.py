#!/usr/bin/env python3
"""Builds the single OBZEN Listen documentation PDF.

    python scripts/build_pdf.py [--out docs-output]

Steps: regenerate Part 6 and the diagrams, check the docs, render every Markdown file to an A4 PDF with headless
Chrome (Playwright, channel "chrome"), then merge with PyMuPDF: cover, clickable contents with page numbers, part
pages, page footers, nested bookmarks (part → document → heading) and working links between documents.
Needs: Markdown, PyMuPDF, playwright, and Google Chrome.
"""
import argparse
import datetime
import html
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import fitz  # PyMuPDF
import markdown
from markdown.extensions.toc import slugify
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent  # obzen-listen
PROJECT = "OBZEN Listen"
TITLE = f"{PROJECT} - Complete documentation"

# (part title, one-line description, [(markdown path, H1 override or None)]). Order here = order in the PDF.
PARTS = [
    ("Architecture and hosting", "Where everything runs and lives, how the mic and the app work together, and the known risks.",
     [("docs/reference/architecture.md", None)]),
    ("Deployment", "How each artifact is built and released, settings, rollback and troubleshooting.",
     [("docs/reference/deployment.md", None)]),
    ("Apps", "One short guide per part: the Android app, the mic firmware and the tooling.",
     [("docs/reference/app-guide.md", None), ("docs/reference/firmware-guide.md", None), ("docs/reference/tools-guide.md", None)]),
    ("Product and user guides", "Task guides for the person using OBZEN Listen (existing product library).",
     [("docs/product/setup.md", None), ("docs/product/listen.md", None), ("docs/product/languages.md", None), ("docs/product/help.md", None)]),
    ("Internal and engineering", "Engineering handbook (existing internal library) and the repository READMEs. Internal: share privately.",
     [("docs/internal/setup.md", None), ("docs/internal/listen.md", None), ("docs/internal/languages.md", None),
      ("docs/internal/hardware.md", None), ("README.md", "Repository README: OBZEN Listen"),
      ("docs/README.md", "Documentation libraries README")]),
    ("API reference", "Generated from the source by scripts/gen_api_reference.py: Bluetooth LE contract, isolate messages, platform channel and downloads.",
     [("docs/api/01-bluetooth.md", None), ("docs/api/02-isolates.md", None), ("docs/api/03-platform-downloads.md", None)]),
]

CSS = """
@page { size: A4; margin: 18mm 17mm 20mm 17mm; }
* { box-sizing: border-box; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { font-family: 'Segoe UI', 'Helvetica Neue', Arial, 'Nirmala UI', sans-serif; font-size: 9.6pt; line-height: 1.5; color: #1F2937; margin: 0; }
.kicker { font-size: 8pt; font-weight: 700; letter-spacing: .12em; text-transform: uppercase; color: #0369A1; margin-bottom: 4pt; }
h1 { font-size: 22pt; line-height: 1.2; color: #0F172A; margin: 0 0 12pt; padding-bottom: 8pt; border-bottom: 3px solid #0369A1; }
h2 { font-size: 14pt; color: #0F172A; margin: 18pt 0 6pt; padding-bottom: 3pt; border-bottom: 1px solid #E2E8F0; break-after: avoid; }
h3 { font-size: 11pt; color: #0F172A; margin: 13pt 0 4pt; break-after: avoid; }
h4 { font-size: 10pt; margin: 10pt 0 3pt; break-after: avoid; }
p, ul, ol { margin: 0 0 7pt; }
li { margin: 1.5pt 0; }
a { color: #0369A1; text-decoration: none; }
code { font-family: Consolas, 'Cascadia Mono', monospace; font-size: 8.4pt; background: #F1F5F9; border-radius: 3px; padding: .5pt 2.5pt; overflow-wrap: anywhere; }
pre { background: #F8FAFC; border: 1px solid #E2E8F0; border-left: 3px solid #0369A1; border-radius: 4px; padding: 7pt 9pt; white-space: pre-wrap; break-inside: avoid; margin: 4pt 0 9pt; }
pre code { background: none; padding: 0; font-size: 8.2pt; }
blockquote { margin: 6pt 0 10pt; padding: 6pt 10pt; background: #F0F9FF; border-left: 3px solid #0EA5E9; color: #334155; font-size: 8.8pt; }
blockquote p { margin: 0; }
table { width: 100%; border-collapse: collapse; margin: 4pt 0 11pt; font-size: 8.6pt; line-height: 1.38; }
thead { display: table-header-group; }
tr { break-inside: avoid; }
th { background: #E0F2FE; color: #0F172A; text-align: left; font-weight: 600; padding: 4pt 5pt; border: 1px solid #BAE6FD; }
td { padding: 3.5pt 5pt; border: 1px solid #E2E8F0; vertical-align: top; }
tbody tr:nth-child(even) td { background: #F8FAFC; }
td.nw, th.nw { white-space: nowrap; }
table code.path { white-space: nowrap; overflow-wrap: normal; }
table.api { font-size: 7.9pt; table-layout: fixed; }
table.api code { font-size: 7.4pt; }
table.api th:nth-child(1) { width: 22.5%; } table.api th:nth-child(2) { width: 13%; }
table.api th:nth-child(3) { width: 17.5%; } table.api th:nth-child(4) { width: 23%; } table.api th:nth-child(5) { width: 24%; }
table.api td:nth-child(2) { white-space: nowrap; font-weight: 600; color: #0369A1; }
figure { margin: 8pt 0 12pt; break-inside: avoid; text-align: center; }
figure svg { width: 100%; height: auto; border: 1px solid #E2E8F0; border-radius: 6px; }
figcaption { font-size: 8.4pt; color: #475569; margin-top: 4pt; font-style: italic; }
"""


# ------------------------------------------------------------------ markdown → html
def doc_id(rel: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", rel.lower()).strip("-")


DOC_IDS = {str((ROOT / rel).resolve()).lower(): doc_id(rel) for _, _, docs in PARTS for rel, _ in docs}


def inline_figure(m, base: Path) -> str:
    src, alt = m.group("src"), html.unescape(m.group("alt"))
    path = (base / src).resolve()
    if path.suffix != ".svg" or not path.exists():
        raise SystemExit(f"image not found or not SVG: {src} (in {base})")
    svg = re.sub(r'^<svg([^>]*?) width="\d+" height="\d+"', r"<svg\1", path.read_text(encoding="utf-8").strip())
    return f'<figure>{svg}<figcaption>{html.escape(alt)}</figcaption></figure>'


def rewrite_link(m, base: Path) -> str:
    href, rest = m.group(1), m.group(2)
    if re.match(r"^(https?:|mailto:|#)", href):
        return m.group(0)
    target, _, anchor = href.partition("#")
    path = (base / target).resolve()
    key = str(path).lower()
    if key in DOC_IDS:
        return f'<a href="https://doc.internal/{DOC_IDS[key]}#{anchor}"{rest}>'
    return "<a>"  # a folder or a file that isn't in the PDF: keep the text, drop the link


def tune_tables(h: str) -> str:
    def table(m):
        t = m.group(0)
        if re.search(r"<th>API</th>\s*<th>Type</th>", t):
            t = t.replace("<table>", '<table class="api">', 1)
        t = re.sub(r"<code>([^<]*/[^<]*)</code>", lambda c: '<code class="path">' + c.group(1).replace("/", "/<wbr>") + "</code>", t)
        t = re.sub(r"<(td|th)>([^<]{1,14})</\1>", lambda c: f'<{c.group(1)} class="nw">{c.group(2)}</{c.group(1)}>'
                   if len(html.unescape(c.group(2))) <= 14 else c.group(0), t)
        return t
    return re.sub(r"<table>.*?</table>", table, h, flags=re.S)


def to_html(rel: str, title_override, part_label: str) -> str:
    path = ROOT / rel
    text = path.read_text(encoding="utf-8")
    if title_override:
        text = re.sub(r"^# .*$", f"# {title_override}", text, count=1, flags=re.M)
    body = markdown.markdown(text, extensions=["tables", "fenced_code", "toc", "sane_lists", "attr_list"])
    base = path.parent
    body = re.sub(r'<p>\s*<img alt="(?P<alt>[^"]*)" src="(?P<src>[^"]+)"\s*/?>\s*</p>', lambda m: inline_figure(m, base), body)
    body = re.sub(r'<a href="([^"]+)"([^>]*)>', lambda m: rewrite_link(m, base), body)
    body = tune_tables(body)
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>{CSS}</style></head><body>'
            f'<div class="kicker">{html.escape(part_label)}</div>{body}</body></html>')


# ------------------------------------------------------------------ cover, part pages, contents
PAGE_CSS = """
@page { size: A4; margin: 0; }
html, body { margin: 0; height: 100%; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { font-family: 'Segoe UI', 'Helvetica Neue', Arial, sans-serif; color: #0F172A; }
"""


def cover_html(meta: dict) -> str:
    svg = re.sub(r'^<svg([^>]*?) width="\d+" height="\d+"', r"<svg\1", (ROOT / "docs/diagrams/context.svg").read_text(encoding="utf-8").strip())
    rows = "".join(f"<tr><th>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>" for k, v in meta.items())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{PAGE_CSS}
.band {{ background: #0F172A; color: #fff; padding: 30mm 20mm 14mm; }}
.band small {{ letter-spacing: .2em; font-size: 9pt; color: #7DD3FC; font-weight: 700; }}
.band h1 {{ font-size: 40pt; margin: 4mm 0 2mm; font-weight: 700; }}
.band h2 {{ font-size: 17pt; margin: 0; font-weight: 400; color: #BAE6FD; }}
.band p {{ font-size: 10.5pt; color: #CBD5E1; max-width: 150mm; margin: 6mm 0 0; line-height: 1.5; }}
.body {{ padding: 10mm 20mm 0; }}
.body svg {{ width: 100%; height: auto; border: 1px solid #E2E8F0; border-radius: 6px; }}
table {{ border-collapse: collapse; font-size: 9pt; margin-top: 7mm; }}
th {{ text-align: left; color: #475569; font-weight: 600; padding: 1.5mm 6mm 1.5mm 0; vertical-align: top; }}
td {{ padding: 1.5mm 0; }}
.warn {{ margin-top: 6mm; font-size: 9pt; color: #9A3412; background: #FFF7ED; border-left: 3px solid #EA580C; padding: 3mm 4mm; }}
</style></head><body>
<div class="band"><small>OBZEN TECHNOLABS</small><h1>{PROJECT}</h1><h2>Complete documentation</h2>
<p>Live captions on an Android phone from a Bluetooth LE microphone anywhere in the room. Speech is recognised on the phone, offline: no server, no account, no cloud.</p></div>
<div class="body">{svg}<table>{rows}</table>
<div class="warn">Contains the internal engineering handbook. Share this file privately, not publicly.</div></div>
</body></html>"""


def part_html(n: int, title: str, desc: str, docs: list[str]) -> str:
    items = "".join(f"<li>{html.escape(d)}</li>" for d in docs)
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{PAGE_CSS}
.wrap {{ padding: 80mm 22mm 0; }}
.num {{ font-size: 12pt; font-weight: 700; letter-spacing: .2em; color: #0369A1; }}
h1 {{ font-size: 34pt; margin: 3mm 0 6mm; padding-bottom: 5mm; border-bottom: 4px solid #0369A1; }}
p {{ font-size: 12pt; color: #334155; line-height: 1.5; }}
ul {{ font-size: 11pt; color: #0F172A; line-height: 1.9; padding-left: 5mm; }}
</style></head><body><div class="wrap"><div class="num">PART {n}</div><h1>{html.escape(title)}</h1>
<p>{html.escape(desc)}</p><ul>{items}</ul></div></body></html>"""


def contents_html(entries) -> str:
    """entries: (level, title, page or None, link id). level 0 = part, 1 = document, 2 = section."""
    rows = []
    for level, title, page, lid in entries:
        num = "" if page is None else str(page)
        rows.append(f'<a class="l{level}" href="https://toc.internal/{lid}"><span class="t">{html.escape(title)}</span>'
                    f'<span class="dots"></span><span class="n">{num}</span></a>')
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@page {{ size: A4; margin: 18mm 20mm 20mm; }}
body {{ font-family: 'Segoe UI', 'Helvetica Neue', Arial, sans-serif; color: #0F172A; margin: 0; }}
h1 {{ font-size: 24pt; margin: 0 0 8mm; padding-bottom: 3mm; border-bottom: 3px solid #0369A1; }}
a {{ display: flex; align-items: baseline; text-decoration: none; color: inherit; break-inside: avoid; }}
.t {{ flex: 0 1 auto; }} .dots {{ flex: 1; border-bottom: 1px dotted #94A3B8; margin: 0 2mm; min-width: 6mm; }}
.n {{ flex: none; min-width: 8mm; text-align: right; font-variant-numeric: tabular-nums; }}
.l0 {{ font-size: 11.5pt; font-weight: 700; color: #0369A1; margin: 5mm 0 1.5mm; break-after: avoid; }}
.l1 {{ font-size: 10pt; font-weight: 600; margin: 1.6mm 0 .6mm 4mm; }}
.l2 {{ font-size: 8.8pt; color: #475569; margin: .5mm 0 .5mm 10mm; }}
</style></head><body><h1>Contents</h1>{''.join(rows)}</body></html>"""


# ------------------------------------------------------------------ build
def render(page, html_text: str, out: Path):
    page.set_content(html_text, wait_until="load")
    page.pdf(path=str(out), format="A4", print_background=True, outline=True, tagged=True, prefer_css_page_size=True)
    with fitz.open(out) as d:  # the tag tree (needed for Chrome's outline) doesn't survive merging: drop it
        d.xref_set_key(d.pdf_catalog(), "StructTreeRoot", "null")
        d.xref_set_key(d.pdf_catalog(), "MarkInfo", "null")
        d.save(out.with_suffix(".clean.pdf"), garbage=3)
    out.with_suffix(".clean.pdf").replace(out)


def page_count(path: Path) -> int:
    with fitz.open(path) as d:
        return d.page_count


def append(book, path: Path):
    with fitz.open(path) as d:
        book.insert_pdf(d)


def heading_point(pdf_page, title: str):
    hits = pdf_page.search_for(title[:60]) if title.strip() else []
    return fitz.Point(0, max(0, hits[0].y0 - 8)) if hits else fitz.Point(0, 0)


def git(*args) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return ""


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "docs-output"), help="output folder (default obzen-listen/docs-output)")
    args = ap.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    py = sys.executable
    for script in (["scripts/gen_api_reference.py", "--check"], ["scripts/diagrams.py"], ["scripts/check_docs.py"]):
        print("$ python " + " ".join(script), flush=True)
        if subprocess.run([py, *script], cwd=ROOT).returncode:
            raise SystemExit(f"{script[0]} failed: fix it before building the PDF")

    commit = git("rev-parse", "--short", "HEAD") or "unknown"
    dirty = bool(git("status", "--porcelain", "--", "."))
    pubspec = re.search(r"^version: (\S+)", (ROOT / "app/pubspec.yaml").read_text(encoding="utf-8"), re.M).group(1)
    meta = {
        "Generated": datetime.date.today().isoformat(),
        "Source": f"commit {commit}" + (" plus uncommitted changes in obzen-listen/" if dirty else ""),
        "App version": f"{pubspec} (app/pubspec.yaml)",
        "Covers": "Android app (app/), mic firmware (firmware/obzen_mic/), model and docs tooling",
    }

    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        tmp = Path(tmp)
        browser = pw.chromium.launch(channel="chrome")
        page = browser.new_page()

        # 1. Every document, rendered on its own.
        docs = []  # dicts: part, rel, title, pdf, toc
        for pi, (ptitle, pdesc, items) in enumerate(PARTS, 1):
            for rel, override in items:
                pdf = tmp / f"{doc_id(rel)}.pdf"
                render(page, to_html(rel, override, f"Part {pi} · {ptitle}"), pdf)
                with fitz.open(pdf) as d:
                    toc, count = d.get_toc(simple=True), d.page_count
                if not toc or toc[0][0] != 1:
                    raise SystemExit(f"{rel}: no H1 heading")
                docs.append({"part": pi, "rel": rel, "title": toc[0][1], "pdf": pdf, "toc": toc, "pages": count})
        render(page, cover_html(meta), tmp / "cover.pdf")
        for pi, (ptitle, pdesc, items) in enumerate(PARTS, 1):
            render(page, part_html(pi, ptitle, pdesc, [x["title"] for x in docs if x["part"] == pi]), tmp / f"part{pi}.pdf")

        # 2. Contents: render once to learn its length, then again with real page numbers.
        def entries(numbers: bool, toc_pages: int):
            out, pno = [], 1 + toc_pages + 1  # cover, contents, then the first part page (1-based)
            for pi, (ptitle, _, _) in enumerate(PARTS, 1):
                out.append((0, f"Part {pi} · {ptitle}", pno if numbers else None, f"part{pi}"))
                pno += 1
                for di, x in enumerate(d for d in docs if d["part"] == pi):
                    x["start"] = pno
                    out.append((1, x["title"], pno if numbers else None, f"doc-{doc_id(x['rel'])}"))
                    for level, title, p in x["toc"][1:]:
                        if level == 2:
                            out.append((2, title, pno + p - 1 if numbers else None, f"h-{doc_id(x['rel'])}-{p}-{slugify(title, '-')}"))
                    pno += x["pages"]
            return out, pno - 1
        render(page, contents_html(entries(False, 1)[0]), tmp / "contents.pdf")
        toc_pages = page_count(tmp / "contents.pdf")
        for _ in range(3):
            items, total = entries(True, toc_pages)
            render(page, contents_html(items), tmp / "contents.pdf")
            n = page_count(tmp / "contents.pdf")
            if n == toc_pages:
                break
            toc_pages = n
        browser.close()

        # 3. Merge.
        book = fitz.open()
        append(book, tmp / "cover.pdf")
        append(book, tmp / "contents.pdf")
        part_start = {}
        for pi in range(1, len(PARTS) + 1):
            part_start[pi] = book.page_count + 1
            append(book, tmp / f"part{pi}.pdf")
            for x in (d for d in docs if d["part"] == pi):
                assert x["start"] == book.page_count + 1, (x["rel"], x["start"], book.page_count + 1)
                append(book, x["pdf"])
        assert book.page_count == total, (book.page_count, total)

        # 4. Bookmarks: part → document → headings.
        outline = [[1, "Cover", 1], [1, "Contents", 2]]
        targets = {}  # link id → (0-based page, point)
        for pi, (ptitle, _, _) in enumerate(PARTS, 1):
            outline.append([1, f"Part {pi} · {ptitle}", part_start[pi]])
            targets[f"part{pi}"] = (part_start[pi] - 1, fitz.Point(0, 0))
            for x in (d for d in docs if d["part"] == pi):
                outline.append([2, x["title"], x["start"]])
                targets[f"doc-{doc_id(x['rel'])}"] = (x["start"] - 1, fitz.Point(0, 0))
                x["anchors"] = {"": (x["start"] - 1, fitz.Point(0, 0))}
                for level, title, p in x["toc"][1:]:
                    pg = x["start"] + p - 1
                    pt = heading_point(book[pg - 1], title)
                    outline.append([level + 1, title, pg, {"kind": fitz.LINK_GOTO, "page": pg - 1, "to": pt}])
                    targets[f"h-{doc_id(x['rel'])}-{p}-{slugify(title, '-')}"] = (pg - 1, pt)
                    x["anchors"].setdefault(slugify(title, "-"), (pg - 1, pt))
        book.set_toc(outline)

        # 5. Links: contents entries and links between documents become jumps inside the PDF.
        by_id = {doc_id(x["rel"]): x for x in docs}
        fixed = broken = 0
        for pno in range(book.page_count):
            pg = book[pno]
            for link in pg.get_links():
                uri = link.get("uri") or ""
                dest = None
                if uri.startswith("https://toc.internal/"):
                    dest = targets.get(uri.rsplit("/", 1)[1])
                elif uri.startswith("https://doc.internal/"):
                    did, _, anchor = uri[len("https://doc.internal/"):].partition("#")
                    x = by_id.get(did)
                    dest = x and (x["anchors"].get(anchor) or x["anchors"][""])
                else:
                    continue
                if dest is None:
                    broken += 1
                    continue
                link.update({"kind": fitz.LINK_GOTO, "page": dest[0], "to": dest[1]})
                link.pop("uri", None)
                pg.update_link(link)
                fixed += 1
        if broken:
            raise SystemExit(f"{broken} internal links have no target")

        # 6. Footer on every page but the cover.
        part_of = {}
        for pi, (ptitle, _, _) in enumerate(PARTS, 1):
            end = part_start[pi + 1] - 1 if pi < len(PARTS) else book.page_count
            for p in range(part_start[pi], end + 1):
                part_of[p] = f"Part {pi} - {ptitle}"
        grey = (0.42, 0.45, 0.5)
        for pno in range(1, book.page_count):
            pg = book[pno]
            w, h = pg.rect.width, pg.rect.height
            y = h - 28
            pg.draw_line((48, y - 10), (w - 48, y - 10), color=(0.88, 0.9, 0.93), width=0.6)
            pg.insert_text((48, y), TITLE, fontsize=7.5, fontname="helv", color=grey)
            mid = part_of.get(pno + 1, "Contents")
            pg.insert_text(((w - fitz.get_text_length(mid, "helv", 7.5)) / 2, y), mid, fontsize=7.5, fontname="helv", color=grey)
            num = f"Page {pno + 1} of {book.page_count}"
            pg.insert_text((w - 48 - fitz.get_text_length(num, "helv", 7.5), y), num, fontsize=7.5, fontname="helv", color=grey)

        book.set_metadata({"title": TITLE, "author": "Obzen Technolabs", "subject": "OBZEN Listen architecture, deployment, guides and API",
                           "creator": "obzen-listen/scripts/build_pdf.py", "producer": "Chrome + PyMuPDF"})
        target = out_dir / f"{TITLE}.pdf"
        book.save(target, garbage=4, deflate=True)
        size = target.stat().st_size
        print(f"Wrote {target}: {book.page_count} pages, {size / 1e6:.1f} MB, {len(outline)} bookmarks, {fixed} internal links")


if __name__ == "__main__":
    main()
