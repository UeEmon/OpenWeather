"""Take in what the Japan Civil Aviation Bureau gives out on SWIM: NOTAMs, the airways of the AIP and weather reports.

The operator saves files on the SWIM screens and hands them over on the settings screen. The same function also reads
the answer of the NOTAM Web API and the messages of the distribution services (MassMessage), so that only the
connection itself has to be added once the use of the API is approved. Nothing here connects to SWIM.

Formats: SWIM service API specifications S2019 1.0.2, M2001 1.0.3, P2005 and P2003 1.0.6, Digital NOTAM Specification 1.0.
"""
import base64
import binascii
import datetime as dt
import io
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from . import aip, navwarn, routes, tac
from .aip import child, local, words
from .places import STATIONS

UNPACKED = 700 * 1024 * 1024  # all files of one ZIP; large ones are read piece by piece
WHOLE = 64 * 1024 * 1024  # a file that has to be in memory at once
SITTING = 3600  # files saved within this time belong together; older NOTAMs are replaced, because they may have been cancelled
KEEP_WEATHER = 12 * 3600
METARS, TAFS, SIGMETS = ('FYV00105', 'FYV00106', 'FYV00107', 'FYV00108'), ('FYV00111',), ('FYV00112', 'FYV00116')


class Found:
    def __init__(self, now):
        self.now, self.notams, self.features, self.weather, self.kml, self.unread = now, {}, {}, [], {}, 0
        self.warnings, self.lost = [], 0  # navigational warnings, and how many of them could not be read
        self.took = False  # something was understood, even when it held nothing


def expand(name, raw, found, depth=0):
    """Read one file, or what is inside it, into found."""
    if depth > 4:
        raise ValueError('ファイルの入れ子が深すぎます。')
    if zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as box:
            members = [m for m in box.infolist() if not m.is_dir() and not m.filename.startswith('__MACOSX')]
            if sum(m.file_size for m in members) > UNPACKED:
                raise ValueError('展開すると大きすぎるZIPです。')
            found.took = found.took or not members
            for m in members:
                with box.open(m) as f:
                    start = f.read(4096)
                if b'AIXMBasicMessage' in start and b'MassMessage' not in start:
                    with box.open(m) as f:
                        aixm(f, found)
                elif m.file_size > WHOLE:
                    raise ValueError(f'{m.filename}が大きすぎます。')
                else:
                    expand(m.filename, box.read(m), found, depth + 1)
    elif aip.KML_NAME.search(name):
        found.kml[name], found.took = raw, True
    elif raw.lstrip()[:1] == b'{':
        data = json.loads(raw)
        if 'features' in data:
            return warnings(navwarn.from_features(data, found.now), found)
        answer(data, found)
    elif b'MassMessage' in raw[:4096]:
        message(raw, found, depth)
    elif b'AIXMBasicMessage' in raw[:4096]:
        aixm(io.BytesIO(raw), found)
    elif (text := navwarn.decoded(raw)) and (read := navwarn.from_text(text, found.now))[0]:
        warnings(read, found)
    else:
        raise ValueError(f'{name}は、読み取れる形ではありません。SWIMで保存したノータムのZIPか、航空路のKML（4つ）か、航行警報を保存したファイルを選んでください。')


def warnings(read, found):
    found.warnings += read[0]
    found.lost += read[1]
    found.took = True


def answer(data, found):
    """The answer of the NOTAM Web API: each NOTAM is an XML text in JSON."""
    error = str((data.get('error_info') or {}).get('error_code', ''))
    if error not in ('0', '1'):
        raise ValueError(f'SWIMの検索がエラーでした（{error}）。')
    found.took = True
    blocks = data.get('data') or []
    for block in blocks if isinstance(blocks, list) else [blocks]:
        for xml in block.get('digitalNotam') or []:
            aixm(io.BytesIO(xml.encode()), found)


def message(raw, found, depth):
    """A distributed message: a common header, and a body that may be a ZIP in BASE64."""
    root = ET.fromstring(raw)
    head, body = child(root, 'MsgHeader', 'MsgInfo'), child(root, 'MsgBody')
    if body is None:
        body = child(root, 'MsgHeader', 'MsgBody')
    if head is None or body is None:
        raise ValueError('SWIMのメッセージの形が、仕様と違います。')
    kind = words(head, 'MsgDef')
    if len(body):
        inside = b''.join(ET.tostring(c) for c in body)
        if kind.startswith('FYV'):
            return weather(kind, body, found)
        return aixm(io.BytesIO(b'<body>' + inside + b'</body>'), found)
    text = body.text or ''
    try:
        inner = base64.b64decode(''.join(text.split()), validate=True)
    except (binascii.Error, ValueError):
        inner = text.encode()
    if kind.startswith('FYV'):
        if zipfile.is_zipfile(io.BytesIO(inner)):
            with zipfile.ZipFile(io.BytesIO(inner)) as box:
                inner = box.read(box.infolist()[0])
        return weather(kind, ET.fromstring(b'<body>' + re.sub(rb'^\s*<\?xml[^>]*\?>', b'', inner) + b'</body>'), found)
    expand(kind, inner, found, depth + 1)


# ---- AIXM: NOTAMs and airways ----
def aixm(stream, found):
    """Member by member, because the whole AIP is too large to hold."""
    found.took = True
    for _, node in ET.iterparse(stream):
        if local(node) != 'hasMember':
            continue
        for item in node:
            if local(item) == 'Event':
                event(item, found)
            elif feature := aip.feature(item):
                found.features[feature[0]] = feature[1]
        node.clear()


def moment(text):
    """A NOTAM time (YYMMDDhhmm, UTC) in epoch seconds; None for PERM and for what cannot be read, which means no known end."""
    m = re.match(r'(\d{10})', text)
    try:
        return int(dt.datetime.strptime(m[1], '%y%m%d%H%M').replace(tzinfo=dt.timezone.utc).timestamp()) if m else None
    except ValueError:
        return None


def number(series, digits, year):
    return f'{series}{int(digits):04d}/{int(year) % 100:02d}' if series and digits.isdigit() and year.isdigit() else ''


def event(node, found):
    notam = next((n for n in node.iter() if local(n) == 'NOTAM'), None)
    get = lambda key: words(notam, key)
    name = number(get('series'), get('number'), get('year')) if notam is not None else ''
    if not name or not get('text') or moment(get('effectiveStart')) is None and get('type') != 'C':
        found.unread += 1
        return
    centre = re.fullmatch(r'(\d{2})(\d{2})([NS])(\d{3})(\d{2})([EW])', get('coordinates'))
    level = lambda key, other: int(get(key)) * 100 if get(key).isdigit() else other
    item = {'number': name, 'type': get('type'), 'replaces': number(get('referredSeries'), get('referredNumber'), get('referredYear')),
            'fir': get('affectedFIR'), 'code': get('selectionCode').upper(), 'scope': get('scope'), 'locations': re.findall(r'[A-Z]{4}', get('location')),
            'lower_ft': level('minimumFL', 0), 'upper_ft': level('maximumFL', 99900), 'radius_nm': int(get('radius')) if get('radius').isdigit() else None,
            'centre': [(int(centre[1]) + int(centre[2]) / 60) * (1 if centre[3] == 'N' else -1), (int(centre[4]) + int(centre[5]) / 60) * (1 if centre[6] == 'E' else -1)] if centre else None,
            'from': moment(get('effectiveStart')), 'to': moment(get('effectiveEnd')), 'schedule': get('schedule'),
            'issued': get('issued'), 'text': '\n'.join(t.strip() for t in get('text').splitlines() if t.strip())}
    limits = ''.join(f' {tag}) {get(key)}' for tag, key in (('F', 'lowerLimit'), ('G', 'upperLimit')) if get(key))
    item['raw'] = '\n'.join(filter(None, [
        f"{name} NOTAM{item['type']}" + (f" {item['replaces']}" if item['replaces'] else ''),
        'Q) ' + '/'.join([item['fir'], item['code'], get('traffic'), get('purpose'), get('scope'), get('minimumFL'), get('maximumFL'), get('coordinates') + get('radius')]),
        f"A) {get('location')} B) {get('effectiveStart')} C) {get('effectiveEnd') or '不明'}" + (f"\nD) {item['schedule']}" if item['schedule'] else ''),
        f"E) {item['text']}", limits.strip()]))
    found.notams[name] = item


# ---- weather ----
def weather(kind, body, found):
    found.took = True
    if kind not in (*METARS, *TAFS, *SIGMETS):
        return
    get = lambda name: next(((n.text or '').strip() for n in body.iter() if local(n) == name and (n.text or '').strip()), '')
    text, station, edited = get('orgnData') or get('fltxData'), get('loc'), get('bshEditDateTime')
    try:
        ref = int(dt.datetime.strptime(edited, '%Y%m%d%H%M').replace(tzinfo=dt.timezone.utc).timestamp()) if edited else found.now
        if kind in SIGMETS:
            found.weather.append(('sigmet', tac.sigmet(text, ref, area(body))))
        elif station in STATIONS:
            found.weather.append(('metar', tac.metar(text, station, ref)) if kind in METARS else ('taf', tac.forecast(text, station, ref)))
    except ValueError as exc:
        logging.warning('SWIM weather %s: %s', kind, exc)
        found.unread += 1


def area(body):
    """The first area of a SIGMET, in degrees and minutes. Used only when the text itself gives no ring."""
    first = next((n for n in body.iter() if local(n) == 'AraRelatInf'), None)
    corners = [n for n in first.iter() if local(n) == 'LttdLgtdInf'] if first is not None else []
    corners.sort(key=lambda n: int(words(n, 'laloindex') or 0))
    out = [(tac.degrees(words(n, 'ltId'), words(n, 'lttd').zfill(4)), tac.degrees(words(n, 'lgId'), words(n, 'lgtd').zfill(5)))
           for n in corners if words(n, 'ltId') and words(n, 'lgId') and words(n, 'lttd') and words(n, 'lgtd')]
    return out if len(out) >= 3 else []


# ---- keep ----
def keep_notams(store, found, saved):
    old = store.read('notam') or {}
    if saved < max((n['saved'] for n in old.get('notams', [])), default=0) - SITTING:
        raise ValueError('今あるNOTAMより前に保存したファイルです。SWIMで新しく保存してください。')
    held = {n['number']: n for n in old.get('notams', []) if n['saved'] > saved - SITTING}
    held.update({k: {**n, 'saved': saved} for k, n in found.notams.items()})
    gone = {n['replaces'] for n in held.values() if n['type'] in ('R', 'C')}
    left = [n for k, n in sorted(held.items()) if k not in gone and n['type'] != 'C' and (n['to'] is None or n['to'] > found.now)]
    store.save('notam', {'notams': left, 'unread': found.unread}, now=saved)
    return left


def keep_airways(folder, found):
    folder.mkdir(parents=True, exist_ok=True)
    if found.kml:
        cycles = [aip.from_kml(found.kml)]
    else:
        target, today = folder / 'aixm.json', dt.datetime.fromtimestamp(found.now, routes.JST).date()
        features = {**(json.loads(target.read_text(encoding='utf-8')) if target.is_file() else {}), **found.features}
        cycles = [aip.from_aixm(features, start) for start in aip.covered(features, today)]
        write(target, json.dumps(features))
    for data in cycles:
        aip.check(data, routes.AIRWAYS)
        if data['from'] < routes.AIRWAYS['from']:
            raise ValueError(f"今のデータ（{routes.AIRWAYS['from']}から有効）より古い版（{data['from']}から有効）です。")
    for data in cycles:
        write(folder / f"{data['from']}.json", json.dumps(data, ensure_ascii=False))
    routes.refresh(folder, found.now)
    return cycles


def write(target, text):
    part = target.with_suffix('.part')
    part.write_text(text, encoding='utf-8')
    part.replace(target)


def keep_weather(store, found):
    held = store.held('swim-weather') or {}
    out = {'metar': dict(held.get('metar') or {}), 'taf': dict(held.get('taf') or {}), 'sigmet': list(held.get('sigmet') or [])}
    for kind, item in found.weather:
        if kind == 'sigmet':
            out['sigmet'].append(item)
        elif item['icaoId'] not in out[kind] or item['obsTime' if kind == 'metar' else 'issueTime'] >= out[kind][item['icaoId']]['obsTime' if kind == 'metar' else 'issueTime']:
            out[kind][item['icaoId']] = item
    out['metar'] = {k: v for k, v in out['metar'].items() if v['obsTime'] > found.now - KEEP_WEATHER}
    out['taf'] = {k: v for k, v in out['taf'].items() if v['validTimeTo'] > found.now}
    out['sigmet'] = list({(s['firId'], s['seriesId'], s['validTimeFrom']): s for s in out['sigmet'] if s['validTimeTo'] > found.now}.values())
    store.save('swim-weather', out)


def take(store, folder, files, now=None):
    """files: [(name, bytes, when it was saved in epoch seconds)]. Returns what was taken in, in words, or raises ValueError."""
    now = now or time.time()
    found = Found(now)
    try:
        for name, raw, _ in files:
            expand(name, raw, found)
    except (ET.ParseError, json.JSONDecodeError, zipfile.BadZipFile, UnicodeDecodeError, KeyError, StopIteration) as exc:
        logging.warning('SWIM file: %s', type(exc).__name__)
        raise ValueError(f'{name}を読み取れません。ファイルが壊れているか、形が違います。') from None
    told = []
    if found.kml or found.features and not found.notams and not found.unread:
        for data in keep_airways(Path(folder), found):
            start = dt.date.fromisoformat(data['from'])
            told.append(f"航空路: {data['from']}から{data['until']}の前日まで有効な版（地点{len(data['points']):,}、区間{len(data['segments']):,}）を入れました。"
                        + ('この日になると、自動で切り替わります。' if start > dt.datetime.fromtimestamp(now, routes.JST).date() else ''))
    if found.weather:
        keep_weather(store, found)
        told.append(f'気象の電文: {len(found.weather)}件を入れました。')
    if found.notams:
        saved = min(now, *(t for _, _, t in files))
        told.append(f'NOTAM: {len(found.notams)}件を読みました。今あるのは、期限切れと取り消しを除いて{len(keep_notams(store, found, saved))}件です。')
    if found.warnings:
        kept = navwarn.keep(store, found.warnings, found.lost, min(now, *(t for _, _, t in files)))
        told.append(f'航行警報: {len(kept)}件を入れました。' + (f'読み取れなかったものが{found.lost}件あります。海上保安庁の画面で確かめてください。' if found.lost else ''))
    if found.unread:
        told.append(f'読み取れなかったものが{found.unread}件あります。SWIMの画面で確かめてください。')
    if not told:
        raise ValueError('取り込めるデータがありません。' if found.took else '読み取れるファイルがありません。')
    return told
