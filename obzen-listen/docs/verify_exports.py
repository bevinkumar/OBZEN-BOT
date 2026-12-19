"""Check generated pages, access control, PDF outlines, contents and rendering."""

import base64
import csv
from html.parser import HTMLParser
from http.client import HTTPConnection
import json
import os
import re
import subprocess
from threading import Thread
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

import markdown
import pymupdf
from pypdf import PdfReader

from publish import PDF_NAMES, read_library, server


class PageLinks(HTMLParser):
    def __init__(self, path):
        super().__init__(convert_charrefs=True)
        self.ids, self.references = set(), []
        self.feed(path.read_text(encoding='utf-8'))

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if 'id' in fields:
            assert fields['id'] not in self.ids, f'Duplicate ID {fields["id"]}'
            self.ids.add(fields['id'])
        for field in ('href', 'src'):
            if field in fields:
                self.references.append(fields[field])


def verify_web(target, chapters):
    entries = [article for chapter in chapters for article in chapter.articles]
    catalog = PageLinks(target / 'index.html')
    assert 'search' in catalog.ids and 'search.js' in catalog.references
    for index, entry in enumerate(entries):
        article = PageLinks(target / entry.file)
        assert entry.file in catalog.references
        if index > 0:
            assert f'../{entries[index - 1].file}' in article.references
        if index < len(entries) - 1:
            assert f'../{entries[index + 1].file}' in article.references
        for chapter in chapters:
            assert f'../{chapter.key}/index.html' in article.references
        chapter_index = next(i for i, chapter in enumerate(chapters) if chapter.key == entry.chapter)
        if chapter_index < len(chapters) - 1:
            assert f'../{chapters[chapter_index + 1].articles[0].file}' in article.references
    for index, chapter in enumerate(chapters):
        catalog = PageLinks(target / chapter.key / 'index.html')
        if index < len(chapters) - 1:
            assert f'../{chapters[index + 1].articles[0].file}' in catalog.references
    links = 0
    for page in target.rglob('*.html'):
        for reference in PageLinks(page).references:
            url = urlsplit(reference)
            assert not url.scheme and not url.netloc, (page, reference)
            file = (page.parent / unquote(url.path)).resolve() if url.path else page
            assert file.is_relative_to(target) and file.is_file(), (page, reference)
            if url.fragment:
                assert url.fragment in PageLinks(file).ids, (page, reference)
            links += 1
    return links


def verify_pdf(file, chapters):
    expected = []
    for chapter in chapters:
        expected.append((1, chapter.title))
        expected.extend((2, article.title) for article in chapter.articles)
    reader = PdfReader(file)
    indexed = []
    for item in reader.outline:
        indexed.extend(item if isinstance(item, list) else [item])
    indexed_points = [(reader.get_destination_page_number(item), float(item.top)) for item in indexed]
    with pymupdf.open(file) as pdf:
        outline = pdf.get_toc()
        assert [(depth, title) for depth, title, _ in outline] == expected, file
        assert len(pdf) == len(reader.pages), file
        assert len(indexed_points) == len(outline), file
        assert indexed_points == sorted(indexed_points, key=lambda point: (point[0], -point[1])), file
        toc_destinations, number_labels = [], []
        for i, page in enumerate(reader.pages):
            links = page.get('/Annots', [])
            if not links:
                continue
            positioned_text = pdf[i].get_text('words')
            height = pdf[i].rect.height
            for reference in links:
                link = reference.get_object()
                assert link['/Subtype'] == '/Link' and '/Dest' in link, (file, link)
                dest = link['/Dest']
                target = reader.get_page_number(dest[0].get_object())
                toc_destinations.append((target, float(dest[2])))
                left, bottom, right, top = map(float, link['/Rect'])
                if left > pdf[i].rect.width - 85:
                    label = [word for x0, y0, x1, y1, word, *_ in positioned_text
                             if left <= (x0 + x1) / 2 <= right and bottom <= height - (y0 + y1) / 2 <= top]
                    assert label == [str(target + 1)], (file, target, label)
                    number_labels.append(label[0])
        assert toc_destinations == [point for point in indexed_points for _ in range(2)], (file, toc_destinations, indexed_points)
        assert len(number_labels) == len(indexed_points), (file, number_labels)
        for _, title, page in outline:
            text = ' '.join(pdf[page - 1].get_text().split())
            assert title in text, (file, page, title)
        articles = [article for chapter in chapters for article in chapter.articles]
        starts = [point for (depth, _, _), point in zip(outline, indexed_points, strict=True) if depth == 2]
        ends = starts[1:] + [(len(pdf) - 1, 51)]
        for article, start, end in zip(articles, starts, ends, strict=True):
            markup = markdown.markdown(article.content, extensions=['fenced_code'])
            blocks = ET.fromstring(f'<content>{markup}</content>')
            opening = words(''.join(blocks[0].itertext()))[:7]
            closing = words(''.join(blocks[-1].itertext()))[-7:]
            printed = ' '.join(words(extract_content(pdf, start, end)))
            assert ' '.join(opening) in printed and ' '.join(closing) in printed, (file, article.title, opening, closing)
        for page in pdf:
            assert page.get_pixmap(matrix=pymupdf.Matrix(0.35, 0.35)).width > 0, (file, page.number)
            spans = [span for block in page.get_text('dict')['blocks'] for line in block.get('lines', []) for span in line['spans']]
            assert all(span['bbox'][0] > 45 and span['bbox'][2] < page.rect.width - 44 for span in spans), (file, page.number)
            assert len(spans) >= 4, (file, page.number + 1, 'Nearly empty page')
        return len(pdf), len(indexed_points)


def words(value):
    return re.findall(r'[a-z0-9]+', value.lower())


def extract_content(pdf, start, end):
    first_page, first_top = start
    last_page, last_top = end
    text = []
    for i in range(first_page, last_page + 1):
        page = pdf[i]
        top = page.rect.height - first_top if i == first_page else 45
        bottom = page.rect.height - last_top if i == last_page else page.rect.height - 46
        text.append(page.get_text(clip=pymupdf.Rect(0, top, page.rect.width, bottom)))
    return ' '.join(text)


def verify_private(path):
    if os.name != 'nt':
        assert path.stat().st_mode & 0o077 == 0, path
        return
    owner = next(csv.reader([subprocess.check_output(['whoami', '/user', '/fo', 'csv', '/nh'], text=True).strip()]))[1]
    query = '''$acl = Get-Acl -LiteralPath $env:OBZEN_DOCS_VERIFY_PATH
$rules = @($acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | ForEach-Object { $_.IdentityReference.Value })
ConvertTo-Json -Compress -InputObject @{ Protected = $acl.AreAccessRulesProtected; Sids = $rules }'''
    env = dict(os.environ, OBZEN_DOCS_VERIFY_PATH=str(path))
    acl = json.loads(subprocess.check_output(['powershell', '-NoProfile', '-Command', query], env=env))
    allowed = {owner, 'S-1-5-18', 'S-1-5-32-544'}
    assert set(acl['Sids']) == allowed, (path, acl)
    if path.is_dir() and path.name in {'Internal', 'internal'}:
        assert acl['Protected'], (path, acl)


def verify_server(output, internal):
    password = 'fictional-verification-password'
    authorized = 'Basic ' + base64.b64encode(f'engineering:{password}'.encode()).decode()
    with server(output, password, 0) as app:
        worker = Thread(target=app.serve_forever, daemon=True)
        worker.start()

        def request(path, credential=None, method='GET'):
            headers = {'Authorization': credential} if credential else {}
            connection = HTTPConnection('127.0.0.1', app.server_port, timeout=5)
            try:
                connection.request(method, path, headers=headers)
                response = connection.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                connection.close()

        try:
            assert request('/')[0] == 302
            assert request('/Product/index.html')[0] == 200
            assert request('/Product/pdf/obzen-listen-product.pdf', method='HEAD')[0] == 200
            assert request('/Product/%2e%2e/Internal/index.html')[0] == 404
            assert request('/Product%5C..%5CInternal/index.html')[0] == 404
            assert request('/internal/index.html')[0] == 404
            if internal:
                for file in (output / 'Internal').rglob('*'):
                    if not file.is_file():
                        continue
                    path = '/' + file.relative_to(output).as_posix()
                    status, headers, content = request(path)
                    assert status == 401 and 'WWW-Authenticate' in headers and not content, path
                    assert request(path, 'Basic Zm9vOmJhcg==', method='HEAD')[0] == 401, path
                    status, headers, content = request(path, authorized)
                    assert status == 200 and headers['Cache-Control'] == 'no-store' and content == file.read_bytes(), path
        finally:
            app.shutdown()
            worker.join(timeout=5)


def verify(output, libraries):
    from publish import DOCS
    verify_server(output, 'Internal' in libraries)
    print('HTTP access and path isolation passed')
    for library in libraries:
        target = output / library
        chapters = read_library(library)
        links = verify_web(target, chapters)
        pages, destinations = verify_pdf(target / 'pdf' / f'{PDF_NAMES[library]}.pdf', chapters)
        summaries = []
        for chapter in chapters:
            count, _ = verify_pdf(target / 'pdf' / f'{chapter.key}.pdf', [chapter])
            summaries.append(f'{chapter.key} {count}p')
        if library == 'Internal':
            for path in (target, DOCS / 'internal', target / 'index.html', target / 'pdf' / f'{PDF_NAMES[library]}.pdf'):
                verify_private(path)
            print('Local engineering directory and representative files have restricted access')
        print(f'{library}: {links} HTML links, 5 verified PDFs, {pages} combined pages, {destinations} TOC destinations; chapter PDFs: {", ".join(summaries)}')
