"""Laws and ordinances from the Digital Agency's e-Gov law API (version 2), cut by article.

The API answers with the text in force today, so a source that is fetched again
after an amendment takes effect holds the new text by itself.
"""
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .collector import USER_AGENT

PAGE = 'https://laws.e-gov.go.jp/law/'
API = 'https://laws.e-gov.go.jp/api/2/'
LAW_ID = re.compile(r'[0-9]{3}[0-9A-Z]{12}')
LEVELS = {'Part': 'Pa', 'Chapter': 'Ch', 'Section': 'Se', 'Subsection': 'Ss', 'Division': 'Di'}
TABLES = ('AppdxTable', 'AppdxNote', 'Appdx')  # forms (様式) and pictures have no text to search
DIGITS = {c: i for i, c in enumerate('〇一二三四五六七八九')}
NUMBER = r'[0-9]+|[〇一二三四五六七八九十百千]+'
ARTICLE = re.compile(rf'第?({NUMBER})条((?:の(?:{NUMBER}))*)')


def is_law(url):
    return bool(url) and url.startswith(PAGE)


def address(url):
    """Where the text of a law is fetched, from the address people open."""
    return f'{API}law_data/{url[len(PAGE):]}?law_full_text_format=xml&response_format=xml'


def find(get=None, **query):
    """Laws in force that match law_title or law_id, as [{id, title, number}]."""
    url = f"{API}laws?{urllib.parse.urlencode({**query, 'limit': 30, 'response_format': 'json'})}"
    if get:
        raw = get(url)
    else:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': USER_AGENT}), timeout=20) as response:
            raw = response.read(8 << 20)
    out = []
    for law in json.loads(raw).get('laws', []):
        info, revision = law['law_info'], law.get('current_revision_info') or law['revision_info']
        if LAW_ID.fullmatch(info['law_id']) and (revision.get('repeal_status') or 'None') == 'None':
            out.append({'id': info['law_id'], 'title': revision['law_title'], 'number': info['law_num']})
    return sorted(out, key=lambda x: len(x['title']))


def words(node):
    """The text of an element without its reading aids."""
    if node.tag == 'Rt':
        return ''
    return re.sub(r'\s*\n\s*', '', node.text or '') + ''.join(words(c) + re.sub(r'\s*\n\s*', '', c.tail or '') for c in node)


def lines(node):
    """One line for each paragraph, item and table row."""
    if node.tag == 'Table':
        return rows(node)
    head, below = [], []
    for child in node:
        if child.tag in ('ArticleCaption', 'ArticleTitle', 'FigStruct', 'StyleStruct'):
            continue
        if child.tag.endswith(('Num', 'Title', 'Label', 'Sentence')):
            columns = child.findall('Column')
            head.append('　'.join(words(c) for c in columns) if columns else words(child))
        elif child.tag == 'Column' or not len(child):
            head.append(words(child))
        else:
            below += lines(child)
    return [x for x in ['　'.join(h for h in head if h), *below] if x]


def rows(table):
    """Every row with all its cells: a cell that spans rows is repeated, so that a row can be read alone."""
    out, spans = [], {}  # column -> [rows left, text]
    for row in table:
        cells, column = [], 0
        for cell in [*row, None]:
            while column in spans:
                spans[column][0] -= 1
                cells.append(spans[column][1])
                if not spans[column][0]:
                    del spans[column]
                column += 1
            if cell is None:
                break
            text, down, across = ' '.join(lines(cell)), int(cell.get('rowspan') or 1), int(cell.get('colspan') or 1)
            for i in range(across):
                if down > 1:
                    spans[column + i] = [down - 1, '' if i else text]
            cells.append(text)
            column += across
        out.append('｜'.join(c for c in cells if c))
    return out


def article_name(num):
    first, *rest = num.split('_')
    return f'第{first}条' + ''.join(f'の{n}' for n in rest)


def read(raw):
    """(which version this is, [(anchor on the e-Gov page, heading, text)])."""
    root = ET.fromstring(raw)
    law = root if root.tag == 'Law' else root.find('.//Law')
    if law is None:
        raise ValueError('no law text')
    info = lambda name: (root.findtext(f'.//revision_info/{name}') or '').strip()
    version = f"{info('amendment_enforcement_date')}施行の版" if info('amendment_enforcement_date') else ''
    if number := info('amendment_law_num'):
        version += f'（{number}による改正まで）'
    if info('repeal_status') not in ('', 'None'):
        version = '廃止・失効した法令　' + version
    out = []

    def walk(node, path):
        for child in node:
            if child.tag in LEVELS:
                walk(child, [*path, f"{LEVELS[child.tag]}_{child.get('Num', '')}"])
            elif child.tag == 'Article':
                caption, text = child.findtext('ArticleCaption') and words(child.find('ArticleCaption')) or '', '\n'.join(lines(child))
                if text and not re.fullmatch(r'\s*削除\s*', text):
                    out.append(('-'.join([*path, f"At_{child.get('Num', '')}"]), article_name(child.get('Num', '')) + caption, text))
            elif child.tag == 'Paragraph':  # a short law without articles
                out.append(('-'.join(path), '', '\n'.join(lines(child))))

    body = law.find('LawBody')
    if (main := body.find('MainProvision')) is not None:
        walk(main, ['Mp'])
    for table in body:
        if table.tag in TABLES:
            title = table.find(table.tag + 'Title')
            text = '\n'.join(lines(table))
            if text and '様式' not in (words(title) if title is not None else ''):
                out.append(('', words(title) if title is not None else '別表', text))
    return version, out


def number(text):
    """十二 and 12 as 12."""
    if text.isdigit():
        return int(text)
    if not set(text) & set('十百千'):
        return int(''.join(str(DIGITS[c]) for c in text))
    total, digit = 0, None
    for c in text:
        if c in DIGITS:
            digit = DIGITS[c]
        else:
            total += (1 if digit is None else digit) * {'十': 10, '百': 100, '千': 1000}[c]
            digit = None
    return total + (digit or 0)


def articles(text):
    """[(where, heading)] of the articles a question names, in the form they are kept: 73条の2 -> 第73条の2."""
    return [(m.start(), '第%d条' % number(m[1]) + ''.join(f'の{number(n)}' for n in re.findall(NUMBER, m[2]))) for m in ARTICLE.finditer(text)]
