"""Everything about one finished document as one ZIP: the printed page as a PDF, the video, the charts, and the data collected and analysed."""
import json
import re
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

from . import OUTSIDE
from .flight import RequestError

ROOT = Path(__file__).resolve().parent.parent
HTML_LIMIT = 8 * 1024 * 1024
SECONDS = 240  # for the PDF, on a small shared machine
HOUR = 3600
ONE = threading.Lock()  # one PDF at a time: it needs some hundred megabytes
RESULT = ('result', 'checks', 'notices', 'attention')  # what was analysed; the rest of document.json was collected or computed
CAUTION = 'この資料は意思決定を助ける参考情報です。運航の判断は、気象庁と航空局の正式な情報で行ってください。'
READ_ME = '''CAVOK ブリーフィング一式

{outside}

{flight}
資料の作成 {made}

{listed}

{caution}
電文・気象図・参考資料には、それぞれの提供元の利用条件があります。部内のほかの人に渡すときも、条件を確かめてください。
'''
FOLDERS = (('ブリーフィング資料.pdf', '印刷用の資料（質問と回答を含む）'), ('ブリーフィング動画.mp4', '動画'), ('動画の原稿.txt', '動画の読み原稿'), ('電文.txt', 'METAR・TAF・SIGMET・NOTAM・航行警報などの原文'),
           ('気象図/', '集めた気象図、経路の周りの拡大図、線を重ねた解析の図、経路の地図'), ('質問の図/', '質問への回答で使った図'),
           ('データ/収集データ.json', '集めた電文・予報・参考資料と、そこから計算した値'), ('データ/解析結果.json', '解説、注意点、事実確認の結果'), ('データ/質問と回答.json', '質問と回答'))


def safe(name):
    """A file name that Windows, a Mac and a telephone all take."""
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '・', name).strip(' .')[:80]


def pictures(document, chat):
    """[(name in the ZIP, file in the document's folder)]"""
    out = [('気象図/00 経路の地図', document['route_map']['file'])]

    def add(place, charts):
        for i, c in enumerate((c for c in charts if c.get('available')), 1):
            head = f"{place}{i:02d} {safe(c['name'])}"
            out.append((head, c.get('file')))
            for near in c.get('near') or []:
                out.append((f"{head}（拡大 {safe(near['name'])}）", near['file']))
                if near.get('marked'):
                    out.append((f"{head}（解析 {safe(near['name'])}）", near['marked']))
    add('気象図/', document['charts'])
    for n, entry in enumerate(chat, 1):
        add(f'質問の図/問{n}-', entry.get('charts') or [])
    return [(name, file) for name, file in out if file]


def telegrams(document):
    """The reports as they were issued, each under its heading."""
    out = []
    for f in document['facts']:
        if f.get('raw') and f['type'] in ('METAR', 'TAF', 'SIGMET', '航空機からの報告'):
            out.append((' '.join(filter(None, (f['type'], f.get('station'), f.get('time_jst') or f.get('valid'), f.get('typed') and f"（{f['typed']}に手で入力）"))), f['raw']))
    out += [('NOTAM ' + (n.get('period') or ''), n['raw']) for n in document.get('notams') or []]
    out += [('航行警報 ' + (w.get('what') or ''), w['raw']) for w in document.get('navwarns') or []]
    return '\n\n'.join(f'■ {head.strip()}\n{raw.strip()}' for head, raw in out) or '電文はありません。'


def paper(html, folder):
    """The page as a PDF in the document's folder."""
    if not isinstance(html, str) or not html.strip():
        raise RequestError('印刷する内容がありません。画面を開き直して、もう一度お試しください。')
    try:
        done = subprocess.run([sys.executable, '-m', 'cavok.paper', str(folder)], input=html.encode(), capture_output=True, timeout=SECONDS, cwd=ROOT)
    except subprocess.TimeoutExpired:
        raise RequestError('PDFを作るのに時間がかかりすぎたため、止めました。少し待ってから、もう一度お試しください。') from None
    if done.returncode:
        raise RuntimeError('PDF: ' + done.stderr.decode(errors='replace')[-500:])
    return folder / 'paper.part.pdf'


def make(documents, did, html):
    """Write package.zip into the document's folder: {'size', 'video'}."""
    status = documents.status(did)
    if status['step'] != 'done':
        raise RequestError('資料が完成してから、まとめて保存できます。')
    if not ONE.acquire(timeout=SECONDS):
        raise RequestError('ほかの資料をまとめています。少し待ってから、もう一度お試しください。')
    folder = documents.folder(did)
    pdf, part = folder / 'paper.part.pdf', folder / 'package.part'
    try:
        for old in documents.root.glob('*/package.zip'):  # saved long ago, and quickly made again
            if time.time() - old.stat().st_mtime > HOUR:
                old.unlink()
        paper(html, folder)
        found = documents.read(did)
        film = write(part, folder, found, pdf)
        part.replace(folder / 'package.zip')
        return {'size': (folder / 'package.zip').stat().st_size, 'video': film}
    finally:
        pdf.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
        ONE.release()


def write(target, folder, found, pdf):
    document, chat, video = found['document'], found['chat'], found.get('video') or {}
    top, names = f"cavok-{found['id']}/", []
    film = video.get('step') == 'done' and (folder / 'video.mp4').is_file()
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as out:
        def text(name, value):
            names.append(name)
            out.writestr(top + name, value if name.endswith('.json') else '\ufeff' + value.replace('\n', '\r\n'))  # as Windows' own editor reads it

        def data(name, value):
            text(name, json.dumps(value, ensure_ascii=False, indent=1))

        def file(name, path):
            names.append(name)
            out.write(path, top + name, zipfile.ZIP_STORED)  # pictures and films are packed already
        file('ブリーフィング資料.pdf', pdf)
        if film:
            file('ブリーフィング動画.mp4', folder / 'video.mp4')
            text('動画の原稿.txt', '\n\n'.join(f"■ {c['title']}\n{c['text']}" for c in video.get('chapters') or []))
        text('電文.txt', telegrams(document))
        for name, source in pictures(document, chat):
            if (folder / source).is_file():
                file(name + '.png', folder / source)
        data('データ/収集データ.json', {k: v for k, v in document.items() if k not in RESULT})
        data('データ/解析結果.json', {**{k: document.get(k) for k in RESULT}, 'ai': found.get('ai')})
        if chat:
            data('データ/質問と回答.json', chat)
        ends = document['airports']
        listed = '\n'.join(f'{name}　{what}' for name, what in FOLDERS if any(n.startswith(name) for n in names))
        text('はじめに.txt', READ_ME.format(flight=f"{ends['departure']['name']}→{ends['arrival']['name']}　{document['request']['etd'].replace('T', ' ')[:16]} 出発（日本時間）",
                                        made=str(document.get('created_at') or '').replace('T', ' ')[:16], listed=listed, caution=CAUTION, outside=OUTSIDE))
    return film
