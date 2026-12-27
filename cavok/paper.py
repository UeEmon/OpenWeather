"""python -m cavok.paper FOLDER: the printed page that the screen sends (standard input) as FOLDER/paper.part.pdf.

A process of its own, so that its memory is free again when the PDF is done. The page
comes from a browser: it may show pictures of its own document and of web/, nothing else.
"""
import re
import sys
import urllib.parse
from pathlib import Path

import weasyprint

from . import OUTSIDE

WEB = Path(__file__).resolve().parent.parent / 'web'
BASE = 'http://page.invalid/'  # never asked: Pictures answers
KINDS = {'.png': 'image/png', '.jpg': 'image/jpeg'}


class Pictures(weasyprint.urls.URLFetcher):
    def __init__(self, folder):
        super().__init__()
        self.folder = folder

    def fetch(self, url, headers=None):
        path = urllib.parse.urlsplit(url).path
        name = path.rsplit('/', 1)[-1]
        target = (self.folder if path.startswith('/api/documents/') else WEB) / name
        if not url.startswith(BASE) or not re.fullmatch(r'[A-Za-z0-9-]+\.(png|jpg)', name) or not target.is_file():
            raise ValueError('not a picture of this document')
        return weasyprint.urls.URLFetcherResponse(url, target.read_bytes(), {'Content-Type': KINDS[target.suffix]})


def write(html, folder, target):
    pictures = Pictures(folder)
    sheets = [weasyprint.CSS(string=path.read_text(encoding='utf-8'), base_url=BASE, url_fetcher=pictures) for path in (WEB / 'style.css', Path(__file__).with_name('paper.css'))]
    sheets.append(weasyprint.CSS(string=f'@page{{@top-left{{content:"{OUTSIDE}"}}}}'))  # on every page: pages get separated
    weasyprint.HTML(string=html, base_url=BASE, url_fetcher=pictures).write_pdf(target, stylesheets=sheets)


if __name__ == '__main__':
    place = Path(sys.argv[1])
    write(sys.stdin.buffer.read().decode(), place, place / 'paper.part.pdf')
