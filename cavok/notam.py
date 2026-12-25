"""Which NOTAMs matter for a flight, and which of them to point out.

The selection uses only the coded part of a NOTAM: place, period, levels and the area of the Q line. The text itself is
always shown as it is. A schedule (item D) of days and hours is worked out. One in other words is not, and then the
NOTAM counts for the whole period, but never as a warning.
"""
import datetime as dt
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

# The subject and the condition of a Q code (ICAO Doc 8400), for the video.
SUBJECTS = {'FA': '飛行場', 'FP': 'ヘリポート', 'FF': '消火・救難', 'FI': '除氷', 'FM': '気象業務', 'FS': '除雪設備', 'FT': '滑走路視距離の観測装置', 'FU': '燃料', 'FW': '風向灯・吹流し', 'FZ': '税関',
            'MA': '走行区域', 'MB': '舗装の強度', 'MD': '公示距離', 'MK': '駐機場', 'MM': '標識', 'MN': 'エプロン', 'MO': '停止線灯', 'MP': '駐機スポット', 'MR': '滑走路', 'MS': '過走帯', 'MT': '滑走路末端', 'MU': '滑走路の転回場所', 'MW': '着陸帯・ショルダー', 'MX': '誘導路', 'MY': '高速離脱誘導路',
            'LA': '進入灯', 'LB': '飛行場灯台', 'LC': '滑走路中心線灯', 'LE': '滑走路灯', 'LF': '連鎖式閃光灯', 'LH': '高光度の滑走路灯', 'LI': '滑走路末端識別灯', 'LP': 'PAPI', 'LT': '滑走路末端灯', 'LX': '誘導路中心線灯', 'LY': '誘導路灯', 'LZ': '接地帯灯',
            'IC': 'ILS', 'ID': 'ILSのDME', 'IG': 'グライドパス', 'IL': 'ローカライザー', 'IS': 'カテゴリー1のILS', 'IT': 'カテゴリー2のILS', 'IU': 'カテゴリー3のILS',
            'NB': 'NDB', 'ND': 'DME', 'NM': 'VORとDME', 'NN': 'TACAN', 'NT': 'VORTAC', 'NV': 'VOR', 'GA': 'GNSS', 'GW': 'GNSS',
            'PA': '標準到着経路', 'PD': '標準出発経路', 'PF': '交通流の制御', 'PH': '待機の方式', 'PI': '計器進入方式', 'PK': 'VFRの進入方式', 'PM': '最低気象条件', 'PO': '障害物との間隔の高度', 'PU': '進入復行の方式',
            'SA': 'ATIS', 'SF': '飛行場情報業務', 'SP': '進入管制', 'ST': '管制塔', 'SV': 'ボルメット', 'CR': '監視レーダー', 'CP': '精測進入レーダー', 'OB': '障害物', 'OL': '障害灯', 'WU': '無人機の飛行', 'WP': '落下傘の降下', 'WL': '気球の飛揚'}
CONDITIONS = {'AC': '保守のための停止', 'AH': '運用時間の変更', 'AK': '復旧', 'AP': '事前の許可が必要', 'AS': '停止', 'AU': '利用不可', 'AW': '廃止', 'CA': '開始', 'CD': '終了', 'CE': '設置', 'CF': '周波数の変更', 'CH': '変更', 'CM': '移設', 'CS': '設置', 'CT': '試験中',
              'HW': '工事', 'LC': '閉鎖', 'LP': '禁止', 'LT': '制限', 'LW': '実施', 'LS': '中断のおそれ', 'LX': '注意して運用'}

MONTHS = dict(zip('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split(), range(1, 13)))


def hours(schedule, start, end):
    """[(from, to)] in epoch seconds of an item D like 'DEC 07-11 14 1330/2100', or None when it says anything else. A day is the day a time begins, in UTC."""
    first = dt.datetime.fromtimestamp(start, dt.timezone.utc).date()
    year, month, named, days, out, timed = first.year, first.month, None, [], [], False
    for word in re.sub(r'\s*-\s*', ' - ', schedule).split():
        if word in MONTHS:
            year, month = named or year + (MONTHS[word] < month), MONTHS[word]
            named = None
        elif re.fullmatch(r'20\d\d', word):
            named = int(word)
        elif re.fullmatch(r'\d\d', word) or word == '-':
            if timed:
                days, timed = [], False
            try:
                days.append(word if word == '-' else dt.date(year, month, int(word)))
            except ValueError:
                return None
        elif m := re.fullmatch(r'([01]\d|2[0-3])([0-5]\d)/([01]\d|2[0-4])([0-5]\d)', word):
            timed = True
            if not days:
                last = dt.datetime.fromtimestamp(end, dt.timezone.utc).date()
                chosen = [first - dt.timedelta(days=1), '-', last]  # every day; the first may have begun the evening before
            else:
                chosen = days
            for i, day in enumerate(chosen):
                if day == '-':
                    if not 0 < i < len(chosen) - 1 or '-' in (chosen[i - 1], chosen[i + 1]) or not 0 <= (chosen[i + 1] - chosen[i - 1]).days <= 400:
                        return None
                    spread = [chosen[i - 1] + dt.timedelta(days=n) for n in range(1, (chosen[i + 1] - chosen[i - 1]).days)]
                else:
                    spread = [day]
                for one in spread:
                    midnight = int(dt.datetime(one.year, one.month, one.day, tzinfo=dt.timezone.utc).timestamp())
                    a, b = midnight + int(m[1]) * 3600 + int(m[2]) * 60, midnight + int(m[3]) * 3600 + int(m[4]) * 60
                    out.append((a, b if b > a else b + 86400))
        else:
            return None
    return out if timed else None


def windows(n, end):
    """The times of its schedule within its validity; empty when there is none or it cannot be read."""
    last = n['to'] or max(end, n['from'] + 86400)
    listed = hours(n['schedule'], n['from'], last) if n['schedule'] else None
    return [(max(a, n['from']), min(b, last)) for a, b in listed or [] if a < last and b > n['from']]


def applies(n, start, end):
    """True or False: in force at some time between start and end by its schedule. None when there is none or it cannot be read."""
    listed = windows(n, end)
    return any(a < end and b > start for a, b in listed) if listed else None  # no time at all within the validity means it was read wrongly


def around(n, when):
    """{'from', 'to', 'sure'} of a NOTAM in force within an hour of a time, else None. Not sure: the hours of its schedule cannot be read."""
    if n['from'] > when + MARGIN or n['to'] is not None and n['to'] < when - MARGIN:
        return None
    listed = windows(n, when + MARGIN)
    if not listed:
        return {'from': n['from'], 'to': n['to'], 'sure': not n['schedule']}
    return next(({'from': a, 'to': b, 'sure': True} for a, b in listed if a < when + MARGIN and b > when - MARGIN), None)


def words(n):
    """What a NOTAM is about, from its Q code and the runway its text names: 滑走路16R/34Lの閉鎖. None when the code does not say."""
    code = re.search(r'Q\) ?\w{4}/Q([A-Z]{2})([A-Z]{2})/', n['raw'])
    subject, condition = (SUBJECTS.get(code[1]), CONDITIONS.get(code[2])) if code else (None, None)
    if not subject:
        return n['title']
    runways = list(dict.fromkeys(re.findall(r'\bRWY ?(\d\d[LRC]?(?:/\d\d[LRC]?)?)(?![\dA-Z])', n['text'])))
    if len(runways) == 1 and re.match('M[DRST]|L[ACEFHILTZ]|I', code[1]):
        subject = f'滑走路{runways[0]}' + ('' if code[1] == 'MR' else f'の{subject}')
    return f'{subject}の{condition}' if condition else f'{subject}についてのお知らせ'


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
    # An aerodrome is used around its own times. Everything else counts for the whole flight.
    used = {'departure': [etd], 'arrival': [taf.epoch_of(req['eta'])]}
    if back:
        used['departure'].append(eta)
        used['arrival'].append(taf.epoch_of(back['etd']))

    def in_hours(n, place):
        times = [t for role, held in used.items() if place in used and req[role] in n['locations'] for t in held]
        told = [applies(n, t - MARGIN, t + MARGIN) for t in times] or [applies(n, etd - MARGIN, eta + MARGIN)]
        return None if None in told else any(told)

    def uses(n):
        """[{'role', 'at', 'from', 'to', 'sure'}]: where it is in force around the time the flight uses the aerodrome."""
        held = ((role, t, around(n, t)) for role, times in used.items() if req[role] in n['locations'] for t in times)
        return [{'role': role, 'at': t, **found} for role, t, found in held if found]

    found = []
    for n in data['notams']:
        if n['from'] > eta + MARGIN or n['to'] is not None and n['to'] < etd - MARGIN:
            continue
        if not (place := where(n, req, line, altitudes, stops)):
            continue
        kind = 'route' if place == 'route' else 'airport'
        rule = next(((level, title) for k, pattern, level, title in RULES if k == kind and re.fullmatch('Q' + pattern, n['code'])), (None, None))
        found.append({'id': 'notam:' + n['number'].replace('/', '-'), 'number': n['number'], 'place': place, 'level': rule[0], 'title': rule[1],
                      'period': period(n), 'schedule': n['schedule'], 'in_hours': in_hours(n, place), 'uses': uses(n), 'raw': n['raw'], 'text': n['text']})
    order = {'warning': 0, 'caution': 1, None: 2}
    found.sort(key=lambda n: ((*ROLES, *stops, 'route').index(n['place']), order[n['level'] if n['in_hours'] is not False else None], n['number']))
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
        if n['level'] and n['in_hours'] is not False:
            groups.setdefault((n['place'], n['title']), []).append(n)
    names = {'departure': '出発', 'arrival': '到着', 'alternate': '代替', 'route': '経路', **{role: words for role, (_, words) in stops.items()}}
    codes = {**req, **{role: code for role, (code, _) in stops.items()}}
    for (place, title), items in groups.items():
        # With a schedule that cannot be read the closure may not cover the time of the flight, so it is not raised to a warning by itself.
        sure = lambda n: not n['schedule'] or n['in_hours']
        level = 'warning' if any(n['level'] == 'warning' and sure(n) for n in items) else 'caution'
        items.sort(key=lambda n: not sure(n))
        told = [f"{n['number']}（{n['period']}{'、時間帯 ' + n['schedule'] + '（UTC）' if n['schedule'] else ''}）{' '.join(n['text'].split())[:160]}" for n in items[:SHOWN]]
        points.append({'level': level, 'place': names[place] + (f' {codes[place]}' if place != 'route' else ''), 'title': title + 'のNOTAM' + (f'が{len(items)}件' if len(items) > 1 else ''),
                       'detail': ' / '.join(told) + (f' / ほか{len(items) - SHOWN}件' if len(items) > SHOWN else ''), 'refs': [n['id'] for n in items[:SHOWN]], 'rule': 'NOTAMのQコード・期間・時間帯・範囲'})
        facts += [{'id': n['id'], 'type': 'NOTAM', 'available': True, 'raw': n['raw'], 'valid': n['period'], 'number': n['number']} for n in items[:SHOWN]]
    return found, facts, points
