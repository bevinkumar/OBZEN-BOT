"""Build, verify and serve the two OBZEN Listen documentation libraries."""

import argparse
import base64
import csv
from dataclasses import dataclass
from functools import partial
import hmac
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import mimetypes
import os
from pathlib import Path
import re
import secrets
import subprocess
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

import markdown
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import HRFlowable, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, TableStyle
from reportlab.platypus.tableofcontents import TableOfContents


DOCS = Path(__file__).resolve().parent
CHAPTER_KEYS = ('setup', 'listen', 'languages', 'help')
NAMES = {'Product': 'Product guides', 'Internal': 'Engineering handbook'}
ACCENTS = {'Product': '#075F51', 'Internal': '#36528C'}
PDF_NAMES = {'Product': 'obzen-listen-product', 'Internal': 'obzen-listen-engineering'}
INTRO = {
    'Product': 'Set up your OBZEN microphone, read live captions, and recover when the connection drops.',
    'Internal': 'Maintain the Flutter app, audio pipeline, local language models, and microphone firmware.',
}


@dataclass
class Article:
    title: str
    key: str
    chapter: str
    content: str

    @property
    def file(self):
        return f'{self.chapter}/{self.key}.html'


@dataclass
class Chapter:
    title: str
    key: str
    articles: list[Article]


def slug(title):
    return re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')


def read_library(library):
    chapters = []
    source = DOCS / library.lower()
    for key in CHAPTER_KEYS:
        filename = 'hardware.md' if (library, key) == ('Internal', 'help') else f'{key}.md'
        raw = (source / filename).read_text(encoding='utf-8')
        title, rest = raw.rstrip().split('\n', 1)
        parts = re.split(r'^## (.+)\n', rest, flags=re.M)
        articles = [Article(title, slug(title), key, body.strip()) for title, body in zip(parts[1::2], parts[2::2])]
        if not title.startswith('# ') or parts[0].strip() or not articles:
            raise ValueError(f'Invalid chapter syntax in {filename}')
        if len({article.key for article in articles}) != len(articles):
            raise ValueError(f'Duplicate article title in {filename}')
        chapters.append(Chapter(title[2:], key, articles))
    return chapters


def article_markup(article):
    html = markdown.markdown(article.content, extensions=['fenced_code'])
    roots = ET.fromstring(f'<content>{html}</content>')
    sections = []
    for section in roots.findall('h3'):
        title = ''.join(section.itertext())
        key = slug(title)
        section.tag = 'h2'
        section.set('id', key)
        link = ET.SubElement(section, 'a', href=f'#{key}')
        link.set('aria-label', f'Link to {title}')
        link.text = '¶'
        sections.append((title, key))
    return ''.join(ET.tostring(element, encoding='unicode', method='html') for element in roots), sections


def page(library, title, root, trail, content, searchable=False):
    breadcrumbs = ''.join(
        f'<li><a href="{href}">{escape(label)}</a></li>' if href else f'<li aria-current="page">{escape(label)}</li>'
        for label, href in trail
    )
    script = f'<script src="{root}search.js" defer></script>' if searchable else ''
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · OBZEN Listen</title><link rel="stylesheet" href="{root}site.css">{script}</head>
<body class="{library.lower()}"><a class="skip" href="#main">Skip to content</a>
<header><div class="shell brand"><a href="{root}index.html">OBZEN Listen / {NAMES[library]}</a></div></header>
<div class="shell"><nav class="breadcrumbs" aria-label="Breadcrumb"><ol>{breadcrumbs}</ol></nav>
<main id="main">{content}</main></div></body></html>
'''


def chapter_nav(chapters, current):
    links = []
    for chapter in chapters:
        current_attr = ' aria-current="location"' if chapter == current else ''
        links.append(f'<li><a href="../{chapter.key}/index.html"{current_attr}>{escape(chapter.title)}</a></li>')
    index = chapters.index(current) + 1
    jump = ''
    if index < len(chapters):
        next_chapter = chapters[index]
        jump = f'<a href="../{next_chapter.articles[0].file}">Next chapter · {escape(next_chapter.title)}</a>'
    return f'<nav aria-label="Chapters"><strong>Chapters</strong><ul>{"".join(links)}</ul>{jump}</nav>'


def adjacent(articles, article):
    index = articles.index(article)
    links = []
    for direction, neighbor in [('Previous', index - 1), ('Next', index + 1)]:
        if 0 <= neighbor < len(articles):
            item = articles[neighbor]
            links.append(f'<a class="{direction.lower()}" href="../{item.file}"><span>{direction} article</span>{escape(item.title)}</a>')
    return f'<nav class="adjacent" aria-label="Article navigation">{"".join(links)}</nav>'


def web_library(target, library, chapters):
    for asset in ('site.css', 'search.js'):
        (target / asset).write_bytes((DOCS / asset).read_bytes())
    all_articles = [article for chapter in chapters for article in chapter.articles]
    cards = []
    for index, chapter in enumerate(chapters):
        folder = target / chapter.key
        folder.mkdir(exist_ok=True)
        chapter_link = f'{chapter.key}/index.html'
        cards.append(f'<section class="card"><h2><a href="{chapter_link}">{escape(chapter.title)}</a></h2><ol>')
        local_articles = []
        for article in chapter.articles:
            html, sections = article_markup(article)
            plain = ' '.join(ET.fromstring(f'<text>{markdown.markdown(article.content, extensions=["fenced_code"])}</text>').itertext())
            search = escape(f'{chapter.title} {article.title} {plain}'.lower())
            cards.append(f'<li data-search-text="{search}"><a href="{article.file}">{escape(article.title)}</a></li>')
            local_articles.append(f'<li><a href="{article.key}.html">{escape(article.title)}</a></li>')
            section_links = ''.join(f'<li><a href="#{key}">{escape(title)}</a></li>' for title, key in sections)
            on_page = f'<nav aria-label="On this page"><strong>On this page</strong><ul>{section_links}</ul></nav>' if sections else ''
            trail = [(NAMES[library], '../index.html'), (chapter.title, 'index.html'), (article.title, None)]
            body = (f'<div class="layout"><article><h1>{escape(article.title)}</h1>{html}{adjacent(all_articles, article)}</article>'
                    f'<aside>{on_page}{chapter_nav(chapters, chapter)}</aside></div>')
            (folder / f'{article.key}.html').write_text(page(library, article.title, '../', trail, body), encoding='utf-8')
        cards.append('</ol></section>')
        jumps = ''.join(f'<a class="{direction.lower()}" href="../{chapters[i].articles[0].file}">'
                        f'<span>{direction} chapter</span>{escape(chapters[i].title)}</a>'
                        for direction, i in [('Previous', index - 1), ('Next', index + 1)] if 0 <= i < len(chapters))
        trail = [(NAMES[library], '../index.html'), (chapter.title, None)]
        body = (f'<h1>{escape(chapter.title)}</h1><a class="download" href="../pdf/{chapter.key}.pdf">Download chapter PDF</a>'
                f'<div class="layout"><article><h2>In this chapter</h2><ol>{"".join(local_articles)}</ol>'
                f'<nav class="adjacent" aria-label="Chapter navigation">{jumps}</nav></article>'
                f'<aside>{chapter_nav(chapters, chapter)}</aside></div>')
        (folder / 'index.html').write_text(page(library, chapter.title, '../', trail, body), encoding='utf-8')
    body = (f'<h1>{NAMES[library]}</h1><p class="intro">{INTRO[library]}</p>'
            f'<a class="download" href="pdf/{PDF_NAMES[library]}.pdf">Download combined PDF</a>'
            '<div class="search" role="search"><label for="search">Search articles</label>'
            '<input id="search" type="search" autocomplete="off"><p id="search-status" aria-live="polite"></p></div>'
            f'<div class="catalog">{"".join(cards)}</div>')
    (target / 'index.html').write_text(page(library, NAMES[library], '', [(NAMES[library], None)], body, True), encoding='utf-8')


class Heading(Paragraph):
    def __init__(self, key, title, level, style):
        super().__init__(pdf_escape(title), style)
        self.key, self.title, self.level = key, title, level

    def draw(self):
        y = self.canv.absolutePosition(0, self.height)[1]
        self.canv.bookmarkPage(self.key, fit='FitH', top=y + 4)
        self.canv.addOutlineEntry(self.title, self.key, self.level, closed=False)
        super().draw()


class LibraryPDF(SimpleDocTemplate):
    def afterFlowable(self, flowable):
        if isinstance(flowable, Heading):
            self.notify('TOCEntry', (flowable.level, pdf_escape(flowable.title), self.page, flowable.key))


def styles_for(library):
    accent = colors.HexColor(ACCENTS[library])
    dark = colors.HexColor('#192725')
    text = ParagraphStyle('Text', fontName='Figtree', fontSize=11, leading=14.6 if library == 'Product' else 15.5,
                          textColor=dark, spaceAfter=7 if library == 'Product' else 8, allowWidows=0, allowOrphans=0)
    header = ParagraphStyle('Header', parent=text, fontName='Bricolage', textColor=accent, keepWithNext=True)
    return {
        'text': text,
        'list': ParagraphStyle('List', parent=text, spaceAfter=5),
        'code': ParagraphStyle('Code', parent=text, fontName='Courier', fontSize=8.4, leading=11.8, backColor=colors.HexColor('#eff3f2'), borderPadding=6, spaceBefore=3, spaceAfter=12),
        'brand': ParagraphStyle('Brand', parent=header, fontSize=10, leading=14, spaceAfter=5),
        'title': ParagraphStyle('Title', parent=header, fontSize=32, leading=37, spaceAfter=9),
        'chapter': ParagraphStyle('Chapter', parent=header, fontSize=23, leading=26, spaceBefore=16, spaceAfter=9),
        'article': ParagraphStyle('Article', parent=header, textColor=dark, fontSize=17, leading=21, spaceBefore=9, spaceAfter=6),
        'section': ParagraphStyle('Section', parent=header, fontSize=12, leading=16, spaceBefore=7, spaceAfter=5),
        'toc_chapter': ParagraphStyle('TocChapter', parent=header, fontSize=11, leading=14, spaceBefore=6, spaceAfter=0),
        'toc_article': ParagraphStyle('TocArticle', parent=text, fontSize=10, leading=13, leftIndent=13, spaceAfter=0),
    }


def pdf_escape(value):
    return escape(value.replace('\u2013', '-').replace('\u2014', '-').replace('\u2011', '-'), quote=False)


def pdf_inline(node):
    parts = [pdf_escape(node.text or '')]
    for child in node:
        data = pdf_inline(child)
        if child.tag in ('strong', 'em', 'code'):
            open_tag, close_tag = {'strong': ('<b>', '</b>'), 'em': ('<i>', '</i>'), 'code': ('<font face="Courier" size="9">', '</font>')}[child.tag]
            parts.append(f'{open_tag}{data}{close_tag}')
        else:
            raise ValueError(f'Unsupported inline PDF tag {child.tag}')
        parts.append(pdf_escape(child.tail or ''))
    return ''.join(parts)


def pdf_body(article, styles):
    markup = markdown.markdown(article.content, extensions=['fenced_code'])
    for node in ET.fromstring(f'<content>{markup}</content>'):
        if node.tag in ('p', 'h3'):
            yield Paragraph(pdf_inline(node), styles['text' if node.tag == 'p' else 'section'])
        elif node.tag in ('ul', 'ol'):
            items = [ListItem(Paragraph(pdf_inline(item), styles['list'])) for item in node]
            yield ListFlowable(items, bulletType='1' if node.tag == 'ol' else 'bullet', leftIndent=16, bulletFontName='Helvetica', bulletFontSize=9, spaceAfter=5)
        elif node.tag == 'pre':
            text = ''.join(node.itertext()).rstrip()
            yield Paragraph('<br/>'.join(pdf_escape(line).replace(' ', '&#160;') for line in text.splitlines()), styles['code'])
        else:
            raise ValueError(f'Unsupported PDF block {node.tag}')


def pdf_rule(color, thickness, space):
    rule = HRFlowable(width='100%', thickness=thickness, color=color, spaceBefore=space)
    rule.keepWithNext = True
    return rule


def export_pdf(filename, library, chapters, combined):
    styles = styles_for(library)
    title = NAMES[library] if combined else chapters[0].title
    contents = TableOfContents(
        levelStyles=[styles['toc_chapter'], styles['toc_article']],
        dotsMinLevel=0,
        tableStyle=TableStyle([
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ]),
    )
    rule = colors.HexColor('#cbd9d4')
    story = [Paragraph('OBZEN LISTEN', styles['brand'])]
    if combined:
        story.append(Paragraph(pdf_escape(title), styles['title']))
        story.append(Paragraph(INTRO[library], styles['text']))
    else:
        story.append(Heading(chapters[0].key, title, 0, styles['title']))
        story.append(Paragraph(NAMES[library], styles['text']))
    story.extend([Paragraph('Contents', styles['section']), contents])
    for chapter in chapters:
        story.append(pdf_rule(rule, 0.7, 12))
        if combined:
            story.append(Heading(chapter.key, chapter.title, 0, styles['chapter']))
        for index, article in enumerate(chapter.articles):
            if index:
                story.append(pdf_rule(rule, 0.4, 10))
            story.append(Heading(f'{chapter.key}-{article.key}', article.title, 1, styles['article']))
            story.extend(pdf_body(article, styles))

    document = LibraryPDF(str(filename), pagesize=A4, leftMargin=56, rightMargin=56, topMargin=50, bottomMargin=51,
                          title=f'OBZEN Listen | {title}', author='OBZEN Listen')

    def decorate(canvas, doc):
        width, height = doc.pagesize
        canvas.setFillColor(colors.HexColor(ACCENTS[library]))
        canvas.rect(0, height - 5, width, 5, fill=1, stroke=0)
        canvas.setStrokeColor(rule)
        canvas.line(56, 42, width - 56, 42)
        canvas.setFont('Figtree', 9)
        canvas.drawString(56, 28, f'OBZEN Listen  /  {NAMES[library]}')
        canvas.drawRightString(width - 56, 28, str(doc.page))

    document.multiBuild(story, onFirstPage=decorate, onLaterPages=decorate)


def protect(directory):
    """Apply owner-only access, plus Windows system and local administrators."""
    if os.name != 'nt':
        directory.chmod(0o700)
        return
    row = subprocess.check_output(['whoami', '/user', '/fo', 'csv', '/nh'], text=True).strip()
    owner = next(csv.reader([row]))[1]
    grants = [f'*{sid}:(OI)(CI)F' for sid in (owner, 'S-1-5-18', 'S-1-5-32-544')]
    for args in (['/grant:r', *grants], ['/inheritance:r']):
        subprocess.run(['icacls', str(directory), *args], check=True, stdout=subprocess.DEVNULL)


def build(output, libraries):
    fonts = DOCS.parent / 'app' / 'assets' / 'fonts'
    for name in ('Figtree', 'BricolageGrotesque'):
        pdfmetrics.registerFont(TTFont('Bricolage' if name == 'BricolageGrotesque' else name, str(fonts / f'{name}.ttf')))
    pdfmetrics.registerFontFamily('Figtree', normal='Figtree', bold='Helvetica-Bold', italic='Helvetica-Oblique', boldItalic='Helvetica-BoldOblique')
    for library in libraries:
        target = output / library
        target.mkdir(parents=True, exist_ok=True)
        if library == 'Internal':
            protect(DOCS / 'internal')
            protect(target)
        chapters = read_library(library)
        web_library(target, library, chapters)
        pdfs = target / 'pdf'
        pdfs.mkdir(exist_ok=True)
        for chapter in chapters:
            export_pdf(pdfs / f'{chapter.key}.pdf', library, [chapter], False)
        export_pdf(pdfs / f'{PDF_NAMES[library]}.pdf', library, chapters, True)
        print(f'{NAMES[library]}: {len(chapters)} chapters, {sum(len(chapter.articles) for chapter in chapters)} articles')


class LibraryHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, output, password, **kwargs):
        self.output = output
        self.credential = 'Basic ' + base64.b64encode(f'engineering:{password}'.encode()).decode()
        super().__init__(*args, **kwargs)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        host = self.headers.get('Host', '')
        if host not in {f'{name}:{self.server.server_port}' for name in ('localhost', '127.0.0.1')}:
            return self.send_error(400)
        path = unquote(urlsplit(self.path).path)
        if not re.fullmatch(r'/[A-Za-z0-9/_.-]*', path) or any(part in {'.', '..'} for part in path.split('/')):
            return self.send_error(404)
        if path == '/':
            self.send_response(302)
            self.send_header('Location', '/Product/index.html')
            self.end_headers()
            return
        library = path.split('/')[1]
        if library not in NAMES:
            return self.send_error(404)
        if library == 'Internal' and not hmac.compare_digest(self.headers.get('Authorization', '').encode(), self.credential.encode()):
            self.send_response(401)
            self.send_header('WWW-Authenticate', 'Basic realm="OBZEN Listen Engineering", charset="UTF-8"')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            return
        file = (self.output / path.lstrip('/')).resolve()
        if file.is_dir():
            file = (file / 'index.html').resolve()
        if not file.is_relative_to(self.output / library) or file.suffix not in {'.html', '.css', '.js', '.pdf'} or not file.is_file():
            return self.send_error(404)
        content = file.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', mimetypes.guess_type(file.name)[0] or 'application/octet-stream')
        self.send_header('Content-Length', str(len(content)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if library == 'Internal':
            self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(content)

    def log_message(self, format, *args):
        pass


def server(output, password, port):
    return ThreadingHTTPServer(('127.0.0.1', port), partial(LibraryHandler, output=output, password=password))


def default_output():
    downloads = Path.home() / 'Downloads'
    return downloads / 'OBZEN Listen Documentation' if downloads.is_dir() else DOCS / 'artifacts'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['build', 'verify', 'serve'])
    parser.add_argument('--output', type=Path, default=default_output())
    parser.add_argument('--public-only', action='store_true')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    output = args.output.resolve()
    libraries = ['Product'] if args.public_only else list(NAMES)
    if args.action == 'build':
        build(output, libraries)
    elif args.action == 'verify':
        from verify_exports import verify
        verify(output, libraries)
    else:
        password = os.environ.get('OBZEN_DOCS_PASSWORD') or secrets.token_urlsafe(24)
        with server(output, password, args.port) as site:
            print(f'Product guides: http://127.0.0.1:{site.server_port}/Product/', flush=True)
            print(f'Engineering handbook: http://127.0.0.1:{site.server_port}/Internal/', flush=True)
            print(f'Private login: engineering / {password}', flush=True)
            site.serve_forever()


if __name__ == '__main__':
    main()
