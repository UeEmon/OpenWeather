"""The briefing video: one drawn slide per chapter, a voice (or silence), and captions that follow the voice.

script.py decides the chapters and the words; every figure on a slide is drawn here from the document's own data.
No browser and no GPU: each slide is one SVG picture, and ffmpeg turns slides, voice and captions into one MP4.
"""
import base64
import datetime as dt
import json
import logging
import math
import re
import subprocess
from xml.sax.saxutils import escape

from . import OUTSIDE, charts, overhead, providers, script, speech, voicevox
from .flight import ROLES, feet, jst, ways, when_of
from .guides import GREETINGS, GUIDES, TRAINEE
from .mapsvg import FONT
from .taf import JST

W, H, FPS = 1280, 720, 5
TOP, BOTTOM, LEFT, RIGHT = 128, 596, 44, 1236  # the part of a slide below the title and above the captions
CAPTION_COLUMNS = 72
INK, MUTED, GRID, CARD, BACK, ACCENT = '#eef4f7', '#a9bcc7', '#2b4553', '#16303c', '#0c1f29', '#ffb000'
LEVELS = {'warning': ('警戒', '#d8453b', '#fff'), 'caution': ('注意', '#f2b632', '#1c1400'), 'info': ('参考', '#5fb3c8', '#06222b')}
CATEGORIES = {'VMC': '#1f8a4c', 'IMC': '#c9372c'}
ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: Default,{font},33,&H00FFFFFF,&H00100A06,&H00000000,1,1,2,0,2,30,30,44

[Events]
Format: Layer, Start, End, Style, Text
"""


class FilmError(RuntimeError):
    """A failure whose words may be shown on the screen."""


# How wide the bold letters of Noto Sans CJK JP are, in em: the font of the server. The other fonts of FONT are narrower.
WIDTHS = {c: w for w, letters in ((0.33, " ',.:;Iil"), (0.4, '!()-/[]{}|°fj'), (0.52, '*?rst'), (0.6, '"0123456789$+<=>_acegkxyz'), (0.93, 'W'), (1.0, '%m@'), (0.86, 'Mw'), (0.78, 'ACDGHNOQUVXY&K')) for c in letters}


def width(ch):
    if ord(ch) < 0x250:
        return WIDTHS.get(ch, 1.0 if ch in '±×§' else 0.69)
    return 0.5 if 0xFF61 <= ord(ch) <= 0xFF9F else 1.0


def measure(text):
    return sum(map(width, text))


def wrap(text, max_em, max_lines):
    """Lines of at most max_em; words, numbers and codes stay whole and no line starts with a closing mark."""
    lines, line = [], ''
    for part in re.findall(r'[A-Za-z0-9.,:/+%-]+|\s+|.[、。，．）」』ー〜々]*', str(text)):
        if line and measure(line + part) > max_em:
            lines.append(line.rstrip())
            line = part.lstrip()
        else:
            line += part
    lines = [t for t in [*lines, line] if t]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        while lines[-1] and measure(lines[-1]) > max_em - 1:
            lines[-1] = lines[-1][:-1]
        lines[-1] += '…'
    return lines


def fitted(text, size, em, rows, least=0.7):
    """(size, lines) for the space of rows lines of em characters: smaller letters, down to least of the size, come before leaving words out.
    What is still too long ends after a whole sentence, and says that the document has the rest."""
    text = str(text)
    sizes = [n / 2 for n in range(round(size * 2), max(round(size * 2 * least), 22) - 1, -1)] or [size]
    for small in sizes:
        room = int(rows * size / small + 0.01), em * size / small
        lines = wrap(text, room[1], 999)
        if len(lines) <= room[0] and all(measure(t) <= room[1] for t in lines):
            return small, lines
    said = re.findall(r'.*?(?:。|\. |$)', text)
    for n in range(len(said) - 1, 0, -1):
        lines = wrap(''.join(said[:n]).rstrip() + '（続きは資料）', room[1], 999)
        if len(lines) <= room[0]:
            return small, lines
    return small, wrap(text, room[1], room[0])


class Slide:
    def __init__(self, document, folder, title, number, total, level=None):
        self.folder, self.parts = folder, []
        req, ends = document['request'], [document['airports'][r]['name'] for r in ('departure', 'arrival')]
        back = req.get('return')
        self.rect(0, 0, W, 54, '#081720')
        self.text(LEFT, 36, 'CAVOK', 24, bold=True, fill=ACCENT)
        self.text(140, 35, f"{ends[0]} → {ends[1]}　{int(req['etd'][5:7])}/{int(req['etd'][8:10])} {req['etd'][11:16]}〜{req['eta'][11:16]}" + (f"　復路 {int(back['etd'][5:7])}/{int(back['etd'][8:10])} {back['etd'][11:16]}〜{back['eta'][11:16]}" if back else ''), 19, em=46)
        self.text(RIGHT, 35, f"データ {jst(document['collected_at'])}", 16, MUTED, 'end')
        x = LEFT
        if level:
            word, color, ink = LEVELS[level]
            self.rect(LEFT, 74, 76, 38, color, 6)
            self.text(LEFT + 38, 101, word, 22, ink, 'middle', True)
            x += 92
        self.text(x, 103, title, 30, bold=True, em=(RIGHT - x - 90) / 30)
        self.text(RIGHT, 101, f'{number} / {total}', 17, MUTED, 'end')
        self.text(W / 2, H - 14, OUTSIDE, 15, MUTED, 'middle')  # below the captions, on every slide
        self.rect(0, H - 4, W * number / total, 4, ACCENT)

    def rect(self, x, y, w, h, fill, r=0, extra=''):
        self.parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0, w):.1f}" height="{h:.1f}" rx="{r}" fill="{fill}" {extra}/>')

    def line(self, x1, y1, x2, y2, color, size=1, dash=''):
        self.parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{color}" stroke-width="{size}"' + (f' stroke-dasharray="{dash}"' if dash else '') + '/>')

    def text(self, x, y, value, size, fill=INK, anchor='start', bold=False, em=None, rows=1, leading=1.45, halo=False):
        """Draw text in rows lines of em characters, smaller where it is too long; returns the y below it."""
        size, lines = fitted(value, size, em, rows) if em else (size, [str(value)])
        for i, t in enumerate(lines):
            self.parts.append(f'<text x="{x:.1f}" y="{y + i * size * leading:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}"' + (' font-weight="bold"' if bold else '') + (f' paint-order="stroke" stroke="{CARD}" stroke-width="5"' if halo else '') + f'>{escape(t)}</text>')
        return y + len(lines) * size * leading

    def picture(self, name, x, y, w, h, caption='', credit=''):
        data = base64.b64encode((self.folder / name).read_bytes()).decode()
        self.rect(x, y, w, h, '#fff', 4)
        foot = 44 if caption or credit else 0
        self.parts.append(f'<image x="{x}" y="{y}" width="{w}" height="{h - foot}" preserveAspectRatio="xMidYMid meet" href="data:image/png;base64,{data}"/>')
        if foot:
            self.rect(x, y + h - foot, w, foot, CARD)
            self.text(x + 10, y + h - 26, caption, 15, em=(w - 20) / 15)
            self.text(x + 10, y + h - 8, re.sub(r'（https?://[^）]*）', '', credit), 11, MUTED, em=(w - 20) / 11)

    def badge(self, x, y, category, size=20):
        w = size * 3.4
        self.rect(x, y, w, size * 1.6, CATEGORIES.get(category, '#5a6b75'), 5)
        self.text(x + w / 2, y + size * 1.16, category or 'なし', size, '#fff', 'middle', True)
        return x + w

    def svg(self):
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="{FONT}" xml:lang="ja">'
                f'<rect width="{W}" height="{H}" fill="{BACK}"/>' + ''.join(self.parts) + '</svg>')


def shown(chart):
    return f"{chart['name']}　{charts.when(chart)}"


def overview(s, document, chapter):
    s.picture(document['route_map']['file'], 676, TOP, 560, 466, '飛行経路', document['route_map']['credit'] or '図: CAVOK')
    y, many = TOP, len(document['airports']) > script.PLACES_SHOWN
    for role, airport in document['airports'].items():
        judged, near = script.source(document, role)
        if many:  # one line each, as many as there is room for beside the map
            if y + 34 > BOTTOM:
                break
            s.rect(LEFT, y, 612, 34, CARD, 6)
            s.text(LEFT + 12, y + 23, ROLES[role], 15, MUTED)
            s.text(LEFT + 98, y + 24, airport['name'], 18, bold=True, em=13)
            s.text(LEFT + 345, y + 23, f"{when_of(document, role)[11:16]}　{'参考' if near else ''}", 15, MUTED)
            s.badge(LEFT + 548, y + 5, judged['worst_at_time']['category'] if judged['available'] else None, 15)
            y += 39
            continue
        s.rect(LEFT, y, 612, 74, CARD, 8)
        s.text(LEFT + 16, y + 30, ROLES[role], 16, MUTED)
        s.text(LEFT + 66, y + 31, airport['name'], 23, bold=True, em=15)
        when = when_of(document, role)[11:16]
        s.text(LEFT + 16, y + 59, f'{when}　' + (f"参考 {near['name']}（約{near['km']}km）の予報" if near else '予定時刻の予報') + 'の最低', 15, MUTED, em=28)
        s.badge(LEFT + 510, y + 20, judged['worst_at_time']['category'] if judged['available'] else None)
        y += 84
    if y + 86 < BOTTOM:
        s.text(LEFT, y + 26, '要点', 18, ACCENT, bold=True)
    y += 58
    for item in document['result']['summary']:
        lines = min(2, len(wrap(item, 30, 9)))
        if y + (lines - 1) * 28 > BOTTOM:
            break
        s.rect(LEFT, y - 13, 6, 6, ACCENT, 3)
        y = s.text(LEFT + 18, y, item, 19, em=30, rows=2) + 7


def weather(s, document, chapter):
    pictures = chapter['charts']
    w = (RIGHT - LEFT - 16 * (len(pictures) - 1)) / len(pictures)
    for i, c in enumerate(pictures):
        s.picture(c['file'], LEFT + i * (w + 16), TOP, w, BOTTOM - TOP, shown(c), c['credit'])


def point(s, document, chapter):
    p, chart = chapter['point'], chapter['chart']
    x = LEFT + 736 if chart else LEFT
    em = RIGHT - x
    if chart:
        s.picture(chart['file'], LEFT, TOP, 712, BOTTOM - TOP, shown(chart), chart['credit'])
    parts = [(head, script.worded(p[k])) for head, k in (('いつ', 'when'), ('何が起こるか', 'analysis'), ('飛行への影響', 'impact'), ('出発前に見直すもの', 'check')) if p[k]]
    y, room = TOP + 20, BOTTOM - TOP - 20
    tall = lambda size: sum(40 + len(wrap(body, em / size, 999)) * size * 1.45 for _, body in parts) - 12
    size = next((n for n in range(24, 11, -1) if tall(n) <= room), 12)  # as large as the whole text allows
    for head, body in parts:
        if y + 28 + size < BOTTOM:
            y = s.text(x, y, head, 15, ACCENT, bold=True) + 6
            y = s.text(x, y, body, size, em=em / size, rows=max(1, int((BOTTOM - y) / (size * 1.45)) + 1)) + 12


def hazards(s, document, chapter):
    """The chart of the hazards beside what was found of each."""
    chart, parts = chapter['chart'], chapter['parts']
    x = LEFT + 576 if chart else LEFT
    if chart:
        s.picture(chart['file'], LEFT, TOP, 560, BOTTOM - TOP, shown(chart), chart['credit'])
    h, em = (BOTTOM - TOP - 12 * (len(parts) - 1)) / len(parts), RIGHT - x - 36
    # One size for all the cards, as large as the longest text allows.
    size = next((n for n in range(20, 12, -1) if all(len(wrap(t, em / n, 999)) * n * 1.45 <= h - 44 for t in parts.values())), 13)
    for i, (key, text) in enumerate(parts.items()):
        y = TOP + i * (h + 12)
        s.rect(x, y, RIGHT - x, h, CARD, 8)
        s.text(x + 18, y + 27, overhead.HAZARDS[key], 17, ACCENT, bold=True)
        s.text(x + 18, y + 36 + size, text, size, em=em / size, rows=max(1, int((h - 40) / (size * 1.45))))


def points(s, document, chapter):
    listed = chapter['points']
    if not listed:
        s.text(W / 2, 330, '規則で見つかった注意点はありません', 30, anchor='middle', bold=True)
        s.text(W / 2, 380, '悪天がないことの保証ではありません。', 20, MUTED, 'middle')
        return
    h = (BOTTOM - TOP - 14 * (len(listed) - 1)) / len(listed)
    for i, p in enumerate(listed):
        y, (word, color, ink) = TOP + i * (h + 14), LEVELS[p['level']]
        s.rect(LEFT, y, RIGHT - LEFT, h, CARD, 8)
        s.rect(LEFT, y, 8, h, color, 4)
        s.rect(LEFT + 26, y + 18, 66, 32, color, 5)
        s.text(LEFT + 59, y + 41, word, 18, ink, 'middle', True)
        s.text(LEFT + 108, y + 43, p['title'], 25, bold=True, em=41)
        rows = max(1, int((h - 74) / 28))
        s.text(LEFT + 26, y + 84, script.worded('　'.join(t for t in (p['when'], p['impact'] or p['analysis']) if t)), 19, em=60, rows=rows)


def notams(s, document, chapter):
    places, warned = chapter['places'], chapter.get('warnings')
    columns = len(places) + bool(warned)
    w = (RIGHT - LEFT - 14 * (columns - 1)) / columns
    for i, p in enumerate(places):
        x, em = LEFT + i * (w + 14), (w - 40)
        s.rect(x, TOP, w, BOTTOM - TOP, CARD, 8)
        s.text(x + 18, TOP + 32, f"{ROLES[p['role']]}　{p['name']}", 23, bold=True, em=em / 23)
        s.text(x + 18, TOP + 58, '予定時刻の前後1時間にかかるもの（日本時間）', 15, MUTED, em=em / 15)
        if not p['told']:
            s.text(x + 18, TOP + 120, '取り込んだファイルにはありません', 20, MUTED, em=em / 20)
        for k, held in enumerate(p['told']):
            n, y = held[0], TOP + 76 + k * 126
            _, color, _ = LEVELS[n['level'] or 'info']
            s.rect(x + 18, y, 6, 112, color, 3)
            end = y + 112
            y = s.text(x + 36, y + 20, n['what'] + (f'（{len(held)}件）' if len(held) > 1 else ''), 20, bold=True, em=(em - 18) / 20, rows=2 if columns > 2 else 1)
            y = s.text(x + 36, y - 3, script.notam_period(n['use']) + ('' if n['use']['sure'] else '（時間帯の指定あり）'), 16, em=(em - 18) / 16)
            hours = '' if n['use']['sure'] else f"時間帯 {n['schedule']}（UTC）　"
            told, room = f"{n['number']}　{hours}{' '.join(n['text'].split())}", {'em': (em - 18) / 14, 'rows': (end - y + 12) / (14 * 1.45)}
            if fitted(told, 14, **room)[1][-1].endswith('…'):
                told = f"{n['number']}　{'時間帯と' if hours else ''}原文は資料にあります"
            s.text(x + 36, y - 1, told, 14, MUTED, **room)
        if p['more']:
            s.text(x + w - 18, TOP + 32, f"ほか{p['more']}件", 16, MUTED, 'end')
    if warned:
        x, em = LEFT + len(places) * (w + 14), w - 40
        s.rect(x, TOP, w, BOTTOM - TOP, CARD, 8)
        s.text(x + 18, TOP + 32, '航行警報', 23, bold=True, em=em / 23)
        s.text(x + 18, TOP + 58, '経路の近くを通る時刻の前後1時間（日本時間）', 15, MUTED, em=em / 15)
        for k, n in enumerate(warned['told']):
            y, use = TOP + 76 + k * 180, n['uses'][0]
            s.rect(x + 18, y, 6, 162, LEVELS[n['level']][1], 3)
            y = s.text(x + 36, y + 20, n['what'], 20, bold=True, em=(em - 18) / 20, rows=2)
            for told, rows in ((n['place'], 1), (script.warning_period(use) or use['period'], 1), (use['lies'], 2)):
                y = s.text(x + 36, y - 2, told, 15, em=(em - 18) / 15, rows=rows)
            s.text(x + 36, y - 2, n['number'], 13, MUTED, em=(em - 18) / 13)
        if warned['more']:
            s.text(x + w - 18, TOP + 32, f"ほか{warned['more']}件", 16, MUTED, 'end')
        s.text(x + 18, BOTTOM - 14, '海しるAPIを利用。海上保安庁が保証したものではありません', 12, MUTED, em=em / 12)


def moment(label, start):
    """The time of a TAF label such as '12/24 01:00 JST', in the year that follows the TAF's start."""
    month, day, hour, minute = map(int, re.match(r'(\d+)/(\d+) (\d+):(\d+)', label).groups())
    base = dt.datetime.fromtimestamp(start, JST)
    when = base.replace(month=1, day=1, hour=0, minute=0, second=0).replace(year=base.year + (month < base.month - 6), month=month, day=day, hour=hour % 24, minute=minute)
    return when.timestamp() + (86400 if hour == 24 else 0)


def airports(s, document, chapter):
    roles = chapter.get('roles') or list(document['airports'])
    h = (BOTTOM - TOP - 14 * (len(roles) - 1)) / max(2, len(roles))
    x0, x1 = LEFT + 390, RIGHT - 24
    for i, role in enumerate(roles):
        y, airport, (judged, near) = TOP + i * (h + 14), document['airports'][role], script.source(document, role)
        s.rect(LEFT, y, RIGHT - LEFT, h, CARD, 8)
        s.text(LEFT + 18, y + 30, ROLES[role], 16, MUTED)
        s.text(LEFT + 34 + 16 * max(2, len(ROLES[role])), y + 31, airport['name'], 23, bold=True, em=13)
        s.text(LEFT + 18, y + 56, f"参考 {near['name']}（約{near['km']}km）" if near else (airport['icao'] if airport['icao'].isalpha() else ''), 15, ACCENT if near else MUTED, em=22)
        if read := script.reading(document, role):
            told = [(item['title'], next((f"{l['source'].split('（')[0]}: {l['text']}" for l in item['lines'] if script.point.told(l)), '図からは読み取れません')) for item in read['items']]
            for n, (title, words) in enumerate(told):
                line = y + 26 + n * (h - 30) / (len(told) - 1)
                s.text(x0, line, title, 15, MUTED)
                s.text(x0 + 96, line, words, 15, em=42)
            continue
        if not judged['available']:
            s.text(x0, y + h / 2 + 8, '予報がないため判定できていません', 21, MUTED)
            continue
        worst = judged['worst_at_time']
        s.badge(LEFT + 18, y + 70, worst['category'], 18)
        s.text(LEFT + 92, y + 91, f"視程{worst['visibility']}", 17, em=16)
        below = s.text(LEFT + 18, y + 124, f"シーリング{worst['ceiling']}", 17, em=20)
        if worst['weather']:
            s.text(LEFT + 18, below, script.weather(' '.join(worst['weather']).split()), 17, em=20, rows=3)
        start, end = judged['bars_from'], judged['bars_to']
        at = lambda t: x0 + (x1 - x0) * max(0, min(1, (t - start) / (end - start)))
        for b in judged['bars']:
            s.rect(at(b['from']) + 1, y + 34, at(b['to']) - at(b['from']) - 2, 34, CATEGORIES.get(b['category'], '#5a6b75'), 3)
            if at(b['to']) - at(b['from']) > 60:
                s.text((at(b['from']) + at(b['to'])) / 2, y + 57, b['category'] or '不明', 16, '#fff', 'middle', True)
        for c in judged['temporary_changes']:
            a, b = at(moment(c['from'], start)), at(moment(c['to'], start))
            s.rect(a + 1, y + 74, b - a - 2, 24, CATEGORIES.get(c['category'], '#5a6b75'), 3, 'opacity=".8"')
            if b - a > 100:
                s.text((a + b) / 2, y + 92, f"一時 {c['category'] or '不明'}", 14, '#fff', 'middle')
        hour = 3600 * 6
        for t in range(math.ceil((start + 9 * 3600) / hour) * hour - 9 * 3600, int(end) + 1, hour):
            s.line(at(t), y + 104, at(t), y + 110, MUTED)
            local = dt.datetime.fromtimestamp(t, JST)
            s.text(at(t), y + 126, f'{local.day}日{local.hour}時', 13, MUTED, 'middle')
        s.line(at(judged['at']), y + 26, at(judged['at']), y + 110, ACCENT, 3)
        s.text(max(x0 + 40, min(x1 - 40, at(judged['at']))), y + 20, '予定時刻', 14, ACCENT, 'middle', True)


def route(s, document, chapter):
    ending = chapter.get('ending', '')
    way = next(way for e, _, way in ways(document['request']) if e == ending)
    upper = next((f for f in document['facts'] if f['id'] == 'upper' + ending), {'available': False})
    names = [way['names'][r] for r in ('departure', 'arrival')]
    if not upper['available']:
        picture = next((c for want in ('chart:section' + ending, 'chart:section', 'chart:sigwx') for c in document['charts'] if c['id'] == want and c['available']), None)
        if picture:
            s.picture(picture['file'], LEFT, TOP, RIGHT - LEFT, BOTTOM - TOP, shown(picture), picture['credit'])
        else:
            s.text(W / 2, 350, '上空の風と気温の予報は取得できていません', 28, MUTED, 'middle')
        return
    altitude, listed = way.get('altitude_ft'), upper['points']
    top = 42000 if not altitude or altitude > 24000 else 26000 if altitude > 10000 else 14000
    x0, x1, y0, y1 = LEFT + 120, RIGHT - 60, TOP + 40, BOTTOM - 44
    x = lambda i: x0 + (x1 - x0) * i / max(1, len(listed) - 1)
    y = lambda ft: y1 - (y1 - y0) * min(ft, top) / top
    half = (x(1) - x(0)) / 2 if len(listed) > 1 else 50
    s.rect(LEFT, TOP, RIGHT - LEFT, BOTTOM - TOP, CARD, 8)
    s.text(LEFT + 16, TOP + 26, names[0], 18, bold=True, em=14)
    s.text(RIGHT - 16, TOP + 26, names[1], 18, anchor='end', bold=True, em=14)
    s.text(W / 2, TOP + 26, '矢印は風の吹いていく向き。数字は風速・気温（数値予報）', 14, MUTED, 'middle')
    for ft in range(0, top + 1, 10000 if top > 26000 else 5000 if top > 14000 else 2000):
        s.line(LEFT + 80, y(ft), RIGHT - 16, y(ft), GRID)
        s.text(LEFT + 74, y(ft) + 5, feet(ft), 14, MUTED, 'end')
    for i, p in enumerate(listed):
        for layer in (l for l in p['layers'] if l['shear_kt'] >= 12 and l['base_ft'] < top):
            s.rect(x(i) - half + 2, y(layer['top_ft']), half * 2 - 4, y(layer['base_ft']) - y(layer['top_ft']), '#d8453b' if layer['shear_kt'] >= 17 else '#f2b632', 3, 'opacity=".45"')
    zero = [(x(i), y(p['freezing_ft'])) for i, p in enumerate(listed) if p['freezing_ft'] is not None and p['freezing_ft'] < top]
    if len(zero) > 1:
        s.parts.append('<polyline points="' + ' '.join(f'{a:.1f},{b:.1f}' for a, b in zero) + '" fill="none" stroke="#6db3ff" stroke-width="3" stroke-dasharray="9 5"/>')
        s.text((zero[0][0] + zero[1][0]) / 2, (zero[0][1] + zero[1][1]) / 2 - 8, '0℃', 16, '#6db3ff', 'middle', True, halo=True)
    if altitude:
        s.line(LEFT + 80, y(altitude), RIGHT - 16, y(altitude), ACCENT, 3)
        s.text(LEFT + 86, y(altitude) - 7, f"{'推奨' if way.get('altitude_by') else '計画'} {feet(altitude)}", 14, ACCENT, bold=True)
    for i, p in list(enumerate(listed))[::math.ceil(len(listed) / 11)]:
        last = 1e9
        for l in p['levels']:
            if l['ft'] >= top or y(l['ft']) > last - 40:
                continue
            last = y(l['ft'])
            s.parts.append(f'<path d="M0 9V-9M-5 -3L0 -9L5 -3" transform="translate({x(i) - 32:.1f},{last:.1f}) rotate({l["wind_dir"] + 180})" fill="none" stroke="{INK}" stroke-width="2"/>')
            s.text(x(i) - 18, last + 1, f"{round(l['wind_kt'])}kt", 16, bold=True, halo=True)
            s.text(x(i) - 18, last + 17, f"{round(l['temp_c'])}℃", 14, MUTED, halo=True)
        s.text(x(i), BOTTOM - 14, p['time_jst'][6:11], 15, MUTED, 'middle')


def summary(s, document, chapter):
    y = TOP + 16
    checks = ['NOTAMと航行警報（この動画では全てを伝えていません）', *(['上空の気圧配置（資料の「上空と悪天の解析」）'] if chapter.get('left') else []), '最新のMETAR・TAF・SIGMET', *(p['check'] for p in document['result']['points'] if p['check']),
              *(f"{p['place']}: {p['title']}" for p in document['attention'] if p['level'] == 'unknown')]
    checks = checks[:5]
    tall = lambda size: sum(len(wrap(t, 1150 / size, 9)) * size * 1.45 + 27 for t in checks)
    size = next((n for n in range(23, 14, -1) if tall(n) <= 452 - y), 14)  # the box of sources begins at 452
    for item in checks:
        s.rect(LEFT, y - 2, 24, 24, 'none', 4, f'stroke="{ACCENT}" stroke-width="2.5"')
        y = s.text(LEFT + 40, y + 19, item, size, em=1150 / size, rows=2) + 8
    used = ' '.join(c['credit'] for c in document['charts'] if c['available'])
    sources = ['METAR・TAF・SIGMET: NOAA/NWS Aviation Weather Center', *(['気象図: 気象庁ホームページを加工して作成'] if '気象庁' in used else []),
               *(['背景地図: 国土地理院 淡色地図'] if '国土地理院' in used + document['route_map']['credit'] else []), '上空の予報: Open-Meteo（CC BY 4.0）']
    by = document['result']['by']
    made = [f"解説: {by['label']}（{by['model']}）" if by else '解説: 規則で作成', '原稿: ' + document['script_credit'], document['voice_credit']]
    s.rect(LEFT, 452, RIGHT - LEFT, 144, CARD, 8)
    s.text(LEFT + 18, 482, '出典', 15, ACCENT, bold=True)
    for i, t in enumerate(sources):
        s.text(LEFT + 18, 508 + i * 24, t, 15, em=42)
    s.text(LEFT + 690, 482, '作り方', 15, ACCENT, bold=True)
    y = 505
    for t in made:
        y = s.text(LEFT + 690, y, t, 13, em=482 / 13, rows=2)


DRAW = {'overview': overview, 'weather': weather, 'point': point, 'points': points, 'airports': airports, 'notams': notams, 'hazards': hazards, 'route': route, 'summary': summary}


def slide(document, listed, index, folder):
    c = listed[index]
    s = Slide(document, folder, c['title'], index + 1, len(listed), c['point']['level'] if c['kind'] == 'point' else None)
    DRAW[c['kind']](s, document, c)
    return s.svg()


def captions(text):
    """Caption lines: one sentence at a time, long ones cut at a comma, never inside a word or a figure."""
    columns = lambda t: measure(t) * 2
    out = []
    for sentence in (s for s in re.split(r'(?<=[。！？])', text) if s.strip()):
        pieces = re.findall(r'[^、]+、?', sentence) if columns(sentence) > CAPTION_COLUMNS else [sentence]
        line = ''
        for piece in pieces:
            if line and columns(line + piece) > CAPTION_COLUMNS:
                out.append(line)
                line = ''
            line += piece
            if columns(line) > CAPTION_COLUMNS:
                *full, line = wrap(line, CAPTION_COLUMNS / 2, 99)
                out += full
        out.append(line)
    return [t for t in out if t.strip()]


def cues(listed, timeline):
    """[(start, end, line)]: the lines of a chapter share its spoken time in proportion to how long they take to read."""
    out = []
    for chapter, t in zip(listed, timeline):
        lines = captions(chapter['text'])
        sizes = [len(speech.spoken(x)) for x in lines]
        at, whole = t['start'], t['voice'] - t['start']
        for i, (line, size) in enumerate(zip(lines, sizes)):
            end = t['voice'] + 0.4 if i == len(lines) - 1 else at + whole * size / sum(sizes)
            out.append((round(at, 2), round(end, 2), line))
            at = end
    return out


def caption_font():
    """The first installed font of the Japanese list: a missing name would let another language's glyphs in."""
    names = [n.strip(" '") for n in FONT.split(',')]
    try:
        held = run(['fc-list', ':', 'family'], 20).decode()
    except (OSError, FilmError):
        held = ''
    return next((n for n in names if n in held), names[0])


def ass(items):
    stamp = lambda t: f'{int(t // 3600)}:{int(t // 60 % 60):02d}:{t % 60:05.2f}'
    clean = lambda t: t.rstrip('。').replace('\\', '＼').replace('{', '（').replace('}', '）')
    return ASS.format(font=caption_font()) + ''.join(f'Dialogue: 0,{stamp(a)},{stamp(b)},Default,{clean(t)}\n' for a, b, t in items)


def run(command, timeout, folder=None):
    done = subprocess.run(command, capture_output=True, timeout=timeout, cwd=folder)
    if done.returncode:
        raise FilmError('動画を作る処理が失敗しました（ffmpeg）: ' + done.stderr.decode(errors='replace').strip()[-200:])
    return done.stdout


def check(path, seconds):
    """Read the finished file back: one picture and one sound stream, the planned length, and every frame decodes."""
    info = json.loads(run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)], 60))
    kinds = sorted((s['codec_type'], s['codec_name']) for s in info['streams'])
    if kinds != [('audio', 'aac'), ('video', 'h264')] or abs(float(info['format']['duration']) - seconds) > 1.5:
        raise FilmError('できた動画の検査に通りませんでした。もう一度作成してください。')
    run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(path), '-f', 'null', '-'], 300)


def told(voice, listed, wav, kept, readings, guide, progress):
    """Speak the chapters: (who spoke, the chapters as they were spoken, the timeline, a note or None).

    When the voice that was asked for fails, the spare one reads the whole video, so that one video never has two voices. When that
    one was asked for and fails, there are captions only, as without any voice.
    """
    failure = None
    for engine in dict.fromkeys((voice, 'none' if voice == voicevox.NAME else voicevox.NAME if voicevox.configured() and voice != 'none' else voice)):
        chapters = [dict(c) for c in listed]
        if engine == voicevox.NAME and guide != TRAINEE:  # it does not give itself out for one of the six; the trainee has no other voice
            chapters[0]['text'] = voicevox.GREETING + chapters[0]['text'].removeprefix(GREETINGS[guide])
        try:
            progress('speaking', 0, len(chapters))
            timeline = speech.narrate(engine, chapters, wav, speech.keeping(kept, readings=readings, guide=guide), lambda n: progress('speaking', n, len(chapters)))
        except Exception as exc:
            logging.warning('voice %s failed: %s', engine, type(exc).__name__)
            failure = failure or exc
            continue
        if not failure:
            return engine, chapters, timeline, None
        if engine == 'none':
            return engine, chapters, timeline, '予備のBOT音声が使えなかったため、字幕だけの動画です。'
        why = providers.explain(failure)
        return engine, chapters, timeline, f'{providers.LABELS[voice]}の音声が使えなかったため、予備のBOT音声（VOICEVOX）で読んでいます。' + (f'理由: {why}' if why else '') + f'作り直すと、もう一度{providers.LABELS[voice]}に頼みます。'
    raise failure


def make(document, folder, voice, length='standard', writer='none', checker='none', progress=lambda *_: None, guide='hiyori'):
    """Write video.mp4 into the document's folder and return what the screen shows about it. voice: the AI that speaks, guide: who speaks it."""
    kept = folder / 'speech'  # the script and the finished speech stay until the video is done, so another try goes on from there
    kept.mkdir(exist_ok=True)
    progress('writing')
    draft = kept / f'script-{length}.json'
    listed, about = json.loads(draft.read_text(encoding='utf-8')) if draft.exists() else script.write(document, length, writer, checker, guide=guide)
    if not about['note']:
        draft.write_text(json.dumps([listed, about], ensure_ascii=False), encoding='utf-8')
    credit = f"{about['by']['label']}（{about['by']['model']}）" + (f"、確認 {about['checked']}" if about['checked'] else '') if about['by'] else 'データから規則で作成'
    wav, made = folder / 'narration.wav', []
    try:
        spoke, listed, timeline, spare = told(voice, listed, wav, kept, [*(document.get('readings') or []), *(document.get('spots') or [])], guide, progress)
        document = {**document, 'voice_credit': speech.credit(spoke, guide), 'script_credit': credit}
        seconds, entries = timeline[-1]['end'], []
        for i, t in enumerate(timeline):
            svg, png = folder / f'slide{i:02d}.svg', folder / f'slide{i:02d}.png'
            made += [svg, png]
            svg.write_text(slide(document, listed, i, folder), encoding='utf-8')
            run(['ffmpeg', '-v', 'error', '-y', '-threads', '1', '-i', str(svg), '-frames:v', '1', str(png)], 120)
            entries.append(f"file '{png.name}'\nduration {t['end'] - t['start']:.3f}")
            progress('rendering', i + 1, len(listed))
        entries.append(f"file 'slide{len(listed) - 1:02d}.png'")  # the concat demuxer needs the last file repeated
        order, words, part = folder / 'slides.txt', folder / 'captions.ass', folder / 'video.part.mp4'
        made += [order, words, part]
        order.write_text('\n'.join(entries) + '\n')
        words.write_text(ass(cues(listed, timeline)), encoding='utf-8')
        progress('encoding')
        run(['ffmpeg', '-v', 'error', '-y', '-threads', '2', '-f', 'concat', '-safe', '0', '-i', order.name, '-i', wav.name,
             '-vf', f'fps={FPS},ass={words.name},format=yuv420p', '-c:v', 'libx264', '-preset', 'veryfast', '-tune', 'stillimage', '-crf', '22',
             '-c:a', 'aac', '-b:a', '96k', '-t', f'{seconds:.3f}', '-movflags', '+faststart', part.name], 900, folder)
        check(part, seconds)
        part.replace(folder / 'video.mp4')
        if spoke == voice:  # otherwise what the voice that was asked for did finish is used when the video is made again
            speech.forget(kept)
        return {'seconds': round(seconds), 'length': length, 'note': ' '.join(filter(None, (spare, about['note']))) or None, 'script_by': credit, 'voice_by': document['voice_credit'] if spoke == voicevox.NAME else None,
                'chapters': [{'title': c['title'], 'start': t['start'], 'text': c['text']} for c, t in zip(listed, timeline)]}
    finally:
        for path in [wav, *made]:
            path.unlink(missing_ok=True)
