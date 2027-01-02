"""What only a person can confirm on the original charts, and who did so when.

An AI reads areas on a chart poorly, and no data here could show that it was wrong. So these points stay open until somebody has looked.
"""
import re

from .documents import now_jst, read_json, write_json

FILE = 'confirmed.json'


def points(document):
    """[{'key', 'title', 'look', 'charts'}] for one document. None for a document without an AI's text: nothing was read there that could be wrong."""
    if not document or not (document.get('result') or {}).get('by'):
        return []
    shown = [c['id'] for c in document.get('charts', []) if c.get('available')]
    held = lambda *starts: [i for i in shown if i.startswith(starts)]
    hazard, out = held('chart:sigwx', 'chart:low-'), []
    if hazard:
        out.append({'key': 'hazard', 'title': '乱気流・着氷・雷電の予想域', 'look': '予想域が経路にかかるか、その高度が飛ぶ高度と重なるか', 'charts': hazard})
        out.append({'key': 'tops', 'title': '雲頂の高さ', 'look': '経路の雲頂が、飛ぶ高度より高いか低いか', 'charts': hazard + held('chart:satellite')})
    systems = [s for f in document.get('facts', []) if f['id'] == 'pressure' and f.get('available') for c in f.get('charts', []) for s in c['systems']]
    if any(s['kind'] in ('台風', '熱帯低気圧') for s in systems):
        out.append({'key': 'typhoon', 'title': '台風・熱帯低気圧', 'look': '中心の位置・気圧・進む向き、前線、雲頂の高さ', 'charts': held('chart:surface', 'chart:satellite', 'chart:sigwx')})
    if (document['result']['by'].get('values') or {}).get('unsure'):
        out.append({'key': 'unsure', 'title': '数値のデータにない値', 'look': '「数値のデータにない値」に挙げた文の値が、図のとおりか', 'charts': []})
    return out


def overview(folder):
    """The points with who confirmed them."""
    done = read_json(folder / FILE) or {}
    return [{**p, 'done': done.get(p['key'])} for p in points(read_json(folder / 'document.json'))]


def mark(documents, did, name, body):
    """Confirmed by this person now, or taken back."""
    folder = documents.folder(did)
    if not isinstance(body, dict) or not isinstance(body.get('done'), bool) or body.get('key') not in [p['key'] for p in points(read_json(folder / 'document.json'))]:
        raise ValueError('確認する項目の指定が不正です。')
    with documents.lock:
        held = read_json(folder / FILE) or {}
        held.pop(body['key'], None)
        if body['done']:
            held[body['key']] = {'by': re.sub('@.*', '', name), 'at': now_jst()}
        write_json(folder / FILE, held)
    return overview(folder)
