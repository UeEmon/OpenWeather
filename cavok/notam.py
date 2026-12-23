"""Which NOTAMs matter for a flight, and which of them to point out.

The selection uses only the coded part of a NOTAM: place, period, levels and the area of the Q line. The text itself is
always shown as it is. A daily schedule (item D) is not worked out, so a NOTAM with one is shown for the whole period.
"""
import re
import time

from . import geo, taf

MARGIN = 3600  # a flight can be early or late
OLD = 3 * 3600
ROLES = ('departure', 'arrival', 'alternate')
SHOWN = 3
# (place, code pattern: subject + condition, level, words). The first match counts.
RULES = (
    ('airport', r'F[AP]LC', 'warning', '飛行場の閉鎖'),
    ('airport', r'MRLC', 'warning', '滑走路の閉鎖'),
    ('airport', r'(F[AP]|MR)..', 'caution', '飛行場か滑走路の制限・変更'),
    ('airport', r'I.(AS|AU|LC|CT)', 'caution', 'ILSなどの停止'),
    ('airport', r'N.(AS|AU|CT)', 'caution', '無線施設の停止'),
    ('airport', r'FU..', 'caution', '燃料の制限'),
    ('airport', r'P[A-Z]..', 'caution', '飛行方式の変更'),
    ('route', r'ARLC', 'warning', '航空路の閉鎖'),
    ('route', r'A[RT]..', 'caution', '航空路・管制空域の制限や変更'),
    ('route', r'R...', 'caution', '訓練空域・制限空域などの使用'),
    ('route', r'W...', 'caution', '航行に影響する行為（射撃・打ち上げ・無人機など）'),
    ('route', r'N.(AS|AU|CT)', 'caution', '無線施設の停止'),
)


def period(n):
    return f"{taf.label(n['from'])}〜{taf.label(n['to']) if n['to'] else '終わりの時刻なし（PERMなど）'}"


def where(n, req, line, altitudes, stops):
    """departure, arrival, alternate, a stop, route or None. altitudes: those of the flight, empty when one is not known."""
    for role in ROLES:
        if req.get(role) in n['locations']:
            return role
    for role, (code, _) in stops.items():
        if code in n['locations']:
            return role
    if altitudes and not any(n['lower_ft'] <= a <= n['upper_ft'] for a in altitudes) or not n['centre'] or n['radius_nm'] is None:
        return None if n['centre'] else 'route' if n['fir'] in n['locations'] else None
    if n['fir'] not in n['locations'] and not re.search('[EW]', n['scope']):
        return None  # another aerodrome
    return 'route' if min(geo.distance_km(n['centre'], p) for p in line) <= n['radius_nm'] * geo.KM_PER_NM else None


def brief(data, req, line, now=None, stops=None):
    """stops: {role: (code, words)} of the aerodromes landed at on the way. Returns (the NOTAMs of this flight with their place, the status fact, attention points)"""
    status = {'id': 'notam', 'type': 'NOTAM', 'raw': None}
    if data is None:
        return [], [{**status, 'available': False, 'note': 'NOTAMを取り込んでいません。航空局の正式な情報で必ず確認してください。SWIMで保存したファイルは、設定の画面から入れられます。'}], []
    now, stops = now or time.time(), stops or {}
    back = req.get('return')  # a round trip is looked at as one period, from the first departure to the last arrival
    etd, eta = taf.epoch_of(req['etd']), taf.epoch_of((back or req)['eta'])
    altitudes = [leg.get('altitude_ft') for leg in (req, back) if leg]
    altitudes = [] if None in altitudes else altitudes
    found = []
    for n in data['notams']:
        if n['from'] > eta + MARGIN or n['to'] is not None and n['to'] < etd - MARGIN:
            continue
        if not (place := where(n, req, line, altitudes, stops)):
            continue
        kind = 'route' if place == 'route' else 'airport'
        rule = next(((level, title) for k, pattern, level, title in RULES if k == kind and re.fullmatch('Q' + pattern, n['code'])), (None, None))
        found.append({'id': 'notam:' + n['number'].replace('/', '-'), 'number': n['number'], 'place': place, 'level': rule[0], 'title': rule[1],
                      'period': period(n), 'schedule': n['schedule'], 'raw': n['raw'], 'text': n['text']})
    order = {'warning': 0, 'caution': 1, None: 2}
    found.sort(key=lambda n: ((*ROLES, *stops, 'route').index(n['place']), order[n['level']], n['number']))
    saved = min((n['saved'] for n in data['notams']), default=taf.epoch_of(data['fetched_at']))
    old = now - saved > OLD
    note = f"SWIMで{taf.label(saved)}に保存したファイルから、この飛行にかかるものが{len(found)}件あります。それより後の発表と、検索の条件に入れなかった場所は含みません。出発の前に、最新のものを確かめてください。"
    facts = [{**status, 'available': True, 'note': note, 'stale': old}]
    points = []
    if old:
        points.append({'level': 'unknown', 'place': 'NOTAM', 'title': 'NOTAMが古くなっています', 'detail': f'{taf.label(saved)}に保存したものです。新しく保存して入れ直してください。', 'refs': ['notam'], 'rule': '保存から3時間'})
    if data.get('unread'):
        points.append({'level': 'unknown', 'place': 'NOTAM', 'title': f"読み取れないNOTAMが{data['unread']}件", 'detail': 'SWIMの画面で確かめてください。', 'refs': ['notam'], 'rule': 'データなし'})
    groups = {}
    for n in found:
        if n['level']:
            groups.setdefault((n['place'], n['title']), []).append(n)
    names = {'departure': '出発', 'arrival': '到着', 'alternate': '代替', 'route': '経路', **{role: words for role, (_, words) in stops.items()}}
    codes = {**req, **{role: code for role, (code, _) in stops.items()}}
    for (place, title), items in groups.items():
        # With a schedule the closure may not cover the time of the flight, so it is not raised to a warning by itself.
        level = 'warning' if any(n['level'] == 'warning' and not n['schedule'] for n in items) else 'caution'
        items.sort(key=lambda n: bool(n['schedule']))
        told = [f"{n['number']}（{n['period']}{'、時間帯 ' + n['schedule'] + '（UTC）' if n['schedule'] else ''}）{' '.join(n['text'].split())[:160]}" for n in items[:SHOWN]]
        points.append({'level': level, 'place': names[place] + (f' {codes[place]}' if place != 'route' else ''), 'title': title + 'のNOTAM' + (f'が{len(items)}件' if len(items) > 1 else ''),
                       'detail': ' / '.join(told) + (f' / ほか{len(items) - SHOWN}件' if len(items) > SHOWN else ''), 'refs': [n['id'] for n in items[:SHOWN]], 'rule': 'NOTAMのQコード・期間・範囲'})
        facts += [{'id': n['id'], 'type': 'NOTAM', 'available': True, 'raw': n['raw'], 'valid': n['period'], 'number': n['number']} for n in items[:SHOWN]]
    return found, facts, points
