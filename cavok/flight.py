"""The flight plan, the facts collected for it and the points that need attention.

Every fact keeps the provider's original text (raw). Nothing here invents or
fills missing values: data that is not available becomes an explicit
"unavailable" fact. The attention points come only from the rules below, never
from an AI, and never say whether the flight can go.
"""
import datetime as dt
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor

from . import geo, navwarn, notam, places, pressure, surface, synoptic, taf, units, upper
from .places import PLACES
from .taf import JST
from .units import feet

MAX_WAYPOINTS = 60  # a long route along airways lists every point it passes
NEAR_KM = 150
REPORT_KM, REPORT_FT = 200, 5000
ORDER = {'warning': 0, 'caution': 1, 'unknown': 2}
SAMPLES = 9
CALM_KT = 3  # less than this along the route is called neither head nor tail wind
MAX_STOPS, MAX_HOLD_MIN, HOLD_SAMPLES = 5, 600, 4  # places on one way that the plan names: to pass, to stay over, or to land at
MAX_STAY = dt.timedelta(days=3)  # between the arrival and the way back; no forecast here reaches much further
# JMA's domestic SIGWX elements chart (FBJP112) marks 12 and 17 kt/1,000 ft. ICAO gives no number for vertical shear aloft.
SHEAR_MODERATE, SHEAR_STRONG = 12, 17
ICING_MIN_C, ICING_MAX_C, ICING_RH = -20, 0, 80  # the humidity limit is CAVOK's own guide for "likely in cloud"
LOW_TOP_FT = 15000  # a helicopter without a planned altitude is looked at up to here, the top of the low-level charts
PERFORMANCE = ('jet', 'turboprop', 'piston')  # the kinds of airplane in cruise.py
AIRCRAFT = {'airplane': '飛行機', 'helicopter': 'ヘリコプター'}
PLACED = {'departure': '出発', 'arrival': '到着', 'alternate': '代替'}  # those the plan names itself
BACK = 'return_'  # the way back of a round trip has the same roles with this in front
STOPS = {f'stop{i}': f'経由{i}' for i in range(1, MAX_STOPS + 1)}
ROLES = {**PLACED, **STOPS, **{BACK + role: '復路' + name for role, name in {**PLACED, **STOPS}.items() if role != 'alternate'}}
HAZARDS = {'TURB': '乱気流', 'ICE': '着氷', 'TS': '雷電', 'TSGR': 'ひょうを伴う雷電', 'VA': '火山灰', 'TC': '熱帯低気圧',
           'MTW': '山岳波', 'DS': '砂じん嵐', 'SS': '砂嵐', 'RDOACT': '放射性物質'}
TYPED = '利用者が手で入力した電文。CAVOKは取得していない'
STEP_KM = 5  # how closely the line is followed to find the areas of navigational warnings


class RequestError(ValueError):
    """The flight plan cannot be briefed (bad input or missing airport data)."""


def parse_time(key, value):
    try:
        parsed = dt.datetime.fromisoformat(str(value))
    except ValueError:
        raise RequestError(f'{key}の日時を入力してください。') from None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=JST)).astimezone(JST)


def validate(data, unfinished=False):
    """unfinished: a plan whose route is still being chosen, so a flight back to the same place may have no waypoints yet."""
    if not isinstance(data, dict):
        raise RequestError('飛行計画の形式が不正です。')
    unknown = set(data) - {'departure', 'arrival', 'alternate', 'waypoints', 'etd', 'eta', 'altitude_ft', 'detail', 'aircraft', 'performance', 'return'}
    if unknown:
        raise RequestError('不明な項目: ' + ', '.join(sorted(unknown)))
    aircraft = data.get('aircraft') or 'airplane'
    if aircraft not in AIRCRAFT:
        raise RequestError('機体の種類が不正です。')
    if (performance := data.get('performance') or None) and performance not in PERFORMANCE:
        raise RequestError('飛行機の区分が不正です。')
    req = {'aircraft': aircraft, 'names': {}, 'sites': {}, **({'performance': performance} if performance and aircraft == 'airplane' else {})}
    for role, name in PLACED.items():
        value = data.get(role)
        if not value and role == 'alternate':
            continue
        if isinstance(value, dict):
            if aircraft != 'helicopter':
                raise RequestError('場外の地点は、ヘリコプターのときだけ指定できます。')
            code = places.SITES[role]
            try:
                req['sites'][code] = places.site(value)
            except ValueError as exc:
                raise RequestError(f'{name}地: {exc}') from None
            req['names'][role] = req['sites'][code]['name']
        else:
            code = str(value or '').strip().upper()
            if code not in PLACES:
                raise RequestError(f'{name}地を、一覧から選んでください。')
            if PLACES[code]['kind'] in places.HELIPORTS and aircraft != 'helicopter':
                raise RequestError(f"{PLACES[code]['name']}は、ヘリコプターのときだけ選べます。")
            req['names'][role] = PLACES[code]['name']
        req[role] = code
    where = [place_of(req, role) for role in ('departure', 'arrival')]
    same = geo.distance_km(*((p['lat'], p['lon']) for p in where)) < 0.5
    if same and not data.get('waypoints') and not unfinished:
        raise RequestError('出発地と到着地が同じときは、経由地を入れてください。')
    req.update(way(data, aircraft))
    if back := data.get('return'):
        if not isinstance(back, dict) or set(back) - {'etd', 'eta', 'altitude_ft', 'waypoints'}:
            raise RequestError('復路の指定が不正です。')
        if same:
            raise RequestError('往復にするときは、到着地を出発地と別の場所にしてください。出発地に戻るだけなら、往復にせず経由地を入れてください。')
        req['return'] = way(back, aircraft, '復路の')  # an altitude left open is not that of the way out: the direction is the other one
        stay = dt.datetime.fromisoformat(req['return']['etd']) - dt.datetime.fromisoformat(req['eta'])
        if not dt.timedelta(0) <= stay <= MAX_STAY:
            raise RequestError(f'復路の出発予定は、往路の到着予定から{MAX_STAY.days}日以内にしてください。')
    req['detail'] = bool(data.get('detail'))
    return req


def way(data, aircraft, which=''):
    """Times, altitude and points of one way."""
    times = {k: parse_time(which + n, data.get(k)) for k, n in (('etd', '出発予定'), ('eta', '到着予定'))}
    if not dt.timedelta(0) < times['eta'] - times['etd'] <= dt.timedelta(hours=18):
        raise RequestError(f'{which}到着予定は、{which}出発予定より後で18時間以内にしてください。')
    out = {k: t.isoformat(timespec='minutes') for k, t in times.items()}
    altitude = data.get('altitude_ft')
    if altitude not in (None, ''):
        if type(altitude) is not int or not 500 <= altitude <= 60000:
            raise RequestError(f'{which}巡航高度は500〜60,000ftの整数で指定してください。')
        out['altitude_ft'] = altitude
    points = data.get('waypoints') or []
    if not isinstance(points, list) or len(points) > MAX_WAYPOINTS:
        raise RequestError(f'{which}経由地点は最大{MAX_WAYPOINTS}点です。')
    out['waypoints'] = []
    for i, p in enumerate(points, 1):
        try:
            lat, lon = float(p['lat']), float(p['lon'])
        except (TypeError, KeyError, ValueError):
            raise RequestError(f'{which}経由地点{i}の緯度・経度が不正です。') from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise RequestError(f'{which}経由地点{i}の緯度・経度が範囲外です。')
        via = str(p.get('via') or '')
        if not re.fullmatch(r'([A-Z]\d{1,3})?', via):
            raise RequestError(f'{which}経由地点{i}の航空路名が不正です。')
        point = {'lat': lat, 'lon': lon, 'name': str(p.get('name') or f'WP{i}')[:20], 'via': via}  # via: the airway into this point
        if (stay := p.get('hold_min')) is not None:
            if type(stay) is not int or not 0 <= stay <= MAX_HOLD_MIN:
                raise RequestError(f'{which}経由地の滞在時間は0〜{MAX_HOLD_MIN}分の整数で指定してください。')
            point['hold_min'] = stay  # also marks a place that the plan names, which a new route has to keep
            if code := p.get('place'):  # an aerodrome to land at; its own position and name count
                if code not in PLACES or PLACES[code]['kind'] in places.HELIPORTS and aircraft != 'helicopter':
                    raise RequestError(f'{which}経由地の飛行場を、一覧から選んでください。')
                point.update(place=code, **{k: PLACES[code][k] for k in ('name', 'lat', 'lon')})
        out['waypoints'].append(point)
    if sum('hold_min' in p for p in out['waypoints']) > MAX_STOPS:
        raise RequestError(f'{which}経由地は{MAX_STOPS}か所までです。')
    if dt.timedelta(minutes=held(out['waypoints'])) >= times['eta'] - times['etd']:
        raise RequestError(f'{which}経由地にいる時間の合計が、出発から到着までの時間より長くなっています。到着予定を、その分だけ遅くしてください。')
    return out


def held(points):
    """Minutes spent over the points of a way."""
    return sum(p.get('hold_min', 0) for p in points)


def ways(req):
    """[(ending of the fact ids, words, a plan of that way alone)]: the plan itself, and the way back of a round trip."""
    out = [('', '', {k: v for k, v in req.items() if k != 'return'})]
    if back := req.get('return'):
        turned = {'departure': req['arrival'], 'arrival': req['departure'], 'names': {'departure': req['names']['arrival'], 'arrival': req['names']['departure']}}
        kept = {k: v for k, v in req.items() if k not in ('return', 'alternate', 'altitude_ft', 'altitude_by')}
        out.append(('-return', '復路の', {**kept, **turned, **back}))
    return out


def when_of(document, role):
    """The planned time (ISO) at a place of the document. Documents made before round trips have it only in the request."""
    return document['airports'][role].get('at') or document['request']['etd' if role == 'departure' else 'eta']


class Passage:
    """When a flight is where: one speed along the line, and a stop of the clock at every point where it stays."""

    def __init__(self, line, points, etd, eta):
        legs = [geo.distance_km(a, b) for a, b in zip(line, line[1:])]
        whole = sum(legs) or 1
        self.etd, self.moving = etd, eta - etd - held(points) * 60
        self.stops = [(sum(legs[:i + 1]) / whole, p) for i, p in enumerate(points) if 'hold_min' in p]

    def at(self, fraction):
        """The time of passing this fraction of the length; at a stop, the time of reaching it."""
        return self.etd + fraction * self.moving + sum(p['hold_min'] * 60 for f, p in self.stops if f < fraction - 1e-9)

    def visits(self):
        """[(fraction, point, from, to)]"""
        out, passed = [], 0
        for f, p in self.stops:
            start = self.etd + f * self.moving + passed
            passed += p['hold_min'] * 60
            out.append((f, p, start, start + p['hold_min'] * 60))
        return out


def moments(words, plan, corners):
    """One way as the navigational warnings are compared with it: where it is when, and whether it is low there (or no altitude is known)."""
    line, passage = geo.densify(corners, STEP_KM), Passage(corners, plan['waypoints'], epoch(plan['etd']), epoch(plan['eta']))
    gone = [0]
    for a, b in zip(line, line[1:]):
        gone.append(gone[-1] + geo.distance_km(a, b))
    low = plan.get('altitude_ft') is None or plan['altitude_ft'] <= navwarn.LOW_FT
    stays = [((p['lat'], p['lon']), t, True) for _, p, since, until in passage.visits() if p['hold_min'] for t in (since, until)]
    return {'words': words or '経路', 'step_nm': STEP_KM / geo.KM_PER_NM, 'samples': [(p, passage.at(d / (gone[-1] or 1)), low) for p, d in zip(line, gone)] + stays}


def ways_flown(document):
    """The same for a document made before."""
    return [moments(words, plan, [tuple(p) for p in (document['back'] if ending else document)['corners']]) for ending, words, plan in ways(document['request'])]


def during(start, end):
    """Moments to look at while the flight stays at a point: both ends and at least every hour, but only a few."""
    n = max(1, min(HOLD_SAMPLES, -(-(end - start) // 3600)))
    return [start + (end - start) * i / n for i in range(int(n) + 1)]


def place_of(req, role):
    return req.get('sites', {}).get(req[role]) or PLACES[req[role]]


def route_text(req):
    """The route as a flight plan writes it: only the points where the airway changes. DCT is a straight line."""
    out, points = [places.label(req['departure'], req['names']['departure']) if not places.is_icao(req['departure']) else req['departure']], req['waypoints']
    for p, following in zip(points, [*points[1:], None]):
        if out[-1] != p['via'] or not p['via']:
            out.append(p['via'] or 'DCT')
        if 'hold_min' in p:
            out.append(p['name'] + (f"（{'滞在' if 'place' in p else '滞空'}{p['hold_min']}分）" if p['hold_min'] else ''))
        elif not following or not p['via'] or following['via'] != p['via']:
            out.append(p['name'])
    return ' '.join([*out, 'DCT', req['arrival'] if places.is_icao(req['arrival']) else req['names']['arrival']])


def epoch(iso):
    return int(dt.datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp())


def jst(iso):
    return taf.label(epoch(iso)) if iso else None


def seen(item):
    """The visibility in metres, because the provider gives statute miles: its 6+ is 10 km or more, not 6 km."""
    found = taf.elements(item).get('visibility')
    return {'visibility': f"{found['metres']:,}m" + ('以上' if found['or_more'] else '')} if found else {}


def metar_fact(code, data):
    item = ((data or {}).get('latest') or {}).get(code)
    fact = {'id': f'metar:{code}', 'type': 'METAR', 'station': code}
    if not item:
        return {**fact, 'available': False, 'raw': None, 'note': '実況を取得できていません。' if data is None else '過去2時間の報告がありません（補完しません）。'}
    keys = ('wdir', 'wspd', 'wgst', 'visib', 'wxString', 'clouds', 'temp', 'dewp', 'altim')
    return {**fact, 'available': True, 'raw': item['rawOb'], 'time_jst': jst(item['obsTimeIso']), 'stale': data.get('stale', False),
            'decoded': {**{k: item[k] for k in keys if item.get(k) not in (None, '')}, **seen(item), 'category': taf.observed(item)}}


def taf_facts(role, code, when, data):
    """when: the planned time, or several while the flight stays there; then the worst of them counts."""
    item = ((data or {}).get('forecasts') or {}).get(code)
    raw = {'id': f'taf:{code}', 'type': 'TAF', 'station': code}
    judged = {'id': f'judge:{role}', 'type': 'TAF判定', 'station': code, 'role': role, 'raw': None}
    if not item:
        note = '予報を取得できていません。' if data is None else '有効なTAFを取得できていません（発表がないとは断定しません）。'
        return [{**raw, 'available': False, 'raw': None, 'note': note}, {**judged, 'available': False, 'note': note}]
    groups = [{'kind': g.get('fcstChange') or 'BASE', 'from': g['timeFrom'], 'to': g.get('timeTo'), 'settled': g.get('timeBec')}
              for g in item.get('fcsts') or [] if g.get('timeFrom')]
    if item.get('typed'):
        raw['typed'] = taf.label(item['typed'])
        raw['source'] = judged['source'] = f"{TYPED}（{raw['typed']}に入力）"
    times = [when] if isinstance(when, str) else when
    judgements = [(t, taf.judge(item, t)) for t in times]
    usable = [(t, j) for t, j in judgements if j['available']]
    when, result = max(usable, key=lambda x: -1 if x[1]['worst_at_time']['severity'] is None else x[1]['worst_at_time']['severity']) if usable else judgements[0]
    if usable and len(usable) < len(times):
        result['limits'].append('経由地にいる時間の一部は、TAFの有効期間の外です。')
    if result['available']:
        states = taf.prevailing_states([g for g in item['fcsts'] if g.get('timeFrom') is not None], epoch(item['validToIso']))
        judged['bars'] = [{'kind': s['change'] or '', 'from': s['settled'], 'to': s['end'], 'category': taf.category(s['state']),
                           'text': taf.describe(s['state'])} for s in states]
        judged['bars_from'], judged['bars_to'], judged['at'] = epoch(item['validFromIso']), epoch(item['validToIso']), epoch(when)
    return [{**raw, 'available': True, 'raw': item['rawTAF'], 'stale': data.get('stale', False) and not item.get('typed'), 'groups': groups,
             'valid': f"{jst(item['validFromIso'])}〜{jst(item['validToIso'])}"}, {**judged, **result}]


def sigmet_facts(data, route, etd, eta, altitude):
    empty = {'id': 'sigmet:none', 'type': 'SIGMET', 'raw': None}
    if data is None:
        return [{**empty, 'available': False, 'note': '国際SIGMETを取得できていません。'}]
    out = []
    for item in data['sigmets']:
        area = [(c['lat'], c['lon']) for c in item['coords']]
        where = geo.relation(area, route, NEAR_KM)
        if where is None or (where == 'no_geometry' and item['firId'] != 'RJJJ'):
            continue
        base, top = item.get('base'), item.get('top')
        known = altitude is not None and isinstance(top, (int, float))
        out.append({'id': f'sigmet:{len(out)}', 'type': 'SIGMET', 'available': True, 'raw': item['rawSigmet'], 'relation': where,
                    'fir': item['firId'], 'hazard': item.get('hazard'), 'qualifier': item.get('qualifier'), 'base_ft': base, 'top_ft': top,
                    'in_time': epoch(item['validFromIso']) <= eta and epoch(item['validToIso']) >= etd,
                    'at_altitude': (base or 0) <= altitude <= top if known else None,
                    'valid': f"{jst(item['validFromIso'])}〜{jst(item['validToIso'])}", 'coords': [list(p) for p in area]})
    return out or [{**empty, 'available': True, 'note': f'経路の約{units.miles(NEAR_KM, 10)}以内にかかる国際SIGMETは、収集データにありません。発表がないことの保証ではありません。'}]


def report_facts(data, route, altitude):
    empty = {'id': 'aireport:none', 'type': '航空機からの報告', 'raw': None}
    if data is None:
        return [{**empty, 'available': False, 'note': '航空機からの報告を取得できていません。'}]
    out = []
    for item in data['reports']:
        level = item.get('fltLvl')
        ft = level * 100 if isinstance(level, (int, float)) else None
        if altitude is not None and ft is not None and abs(ft - altitude) > REPORT_FT:
            continue
        if min(geo.distance_km((item['lat'], item['lon']), p) for p in route[::2]) > REPORT_KM:
            continue
        out.append({'id': f'aireport:{len(out)}', 'type': '航空機からの報告', 'available': True, 'raw': item['rawOb'], 'time_jst': jst(item['obsTimeIso']),
                    'lat': item['lat'], 'lon': item['lon'], 'altitude_ft': ft, 'temp_c': item.get('temp'), 'wind_dir': item.get('wdir'),
                    'wind_kt': item.get('wspd'), 'turbulence': item.get('tbInt1') or None, 'icing': item.get('icgInt1') or None})
        if len(out) == 8:
            break
    heights = '全ての高度' if altitude is None else f'計画高度の±{REPORT_FT:,}ft'
    return out or [{**empty, 'available': True, 'note': f'経路の約{units.miles(REPORT_KM, 10)}以内・{heights}の報告は、過去8時間にありません。現象がないことの保証ではありません。'}]


def wind_along(points, corners):
    """Head, tail and cross wind at the cruising altitude, for quarters of the way; None without an altitude. Worked out here, because an AI mixes up the signs."""
    held, nm = [p for p in points if p.get('cruise') and 'hold' not in p], sum(geo.distance_km(a, b) for a, b in zip(corners, corners[1:])) / geo.KM_PER_NM
    if len(held) < SAMPLES or not nm:
        return None
    parts = []
    for p in held:
        track = surface.bearing(geo.along(corners, max(0, p['fraction'] - .01)), geo.along(corners, min(1, p['fraction'] + .01)))
        angle = math.radians(p['cruise']['wind_dir'] - track)
        parts.append((-p['cruise']['wind_kt'] * math.cos(angle), p['cruise']['wind_kt'] * math.sin(angle)))
    mean, sections = lambda values: sum(values) / len(values), []
    for start in range(0, SAMPLES - 1, 2):
        tail, cross = (mean([p[i] for p in parts[start:start + 3]]) for i in (0, 1))
        sections.append({'from_nm': round(nm * held[start]['fraction']), 'to_nm': round(nm * held[start + 2]['fraction']), 'kind': '追い風' if tail >= CALM_KT else '向かい風' if tail <= -CALM_KT else '弱い',
                         'kt': abs(round(tail)), 'cross_from': '右' if cross > 0 else '左', 'cross_kt': abs(round(cross))})
    return {'mean_tailwind_kt': round(mean([tail for tail, _ in parts])), 'sections': sections}


def upper_fact(corners, etd, eta, altitude, get=None, stays=(), fid='upper'):
    """Model profile at points along the route, each at the time a constant speed would pass it, and over the time of every stay (points with hold_min)."""
    fact = {'id': fid, 'type': '上空の予報', 'raw': None, 'note': 'Open-Meteoの数値予報の値で、観測値ではありません。高度の間隔が粗いため、薄い層の強いシアーは現れません。'}
    passage = Passage(corners, stays, etd, eta)
    samples = [(passage.at(i / (SAMPLES - 1)), i / (SAMPLES - 1), None) for i in range(SAMPLES)]
    samples += [(t, f, p['name']) for f, p, start, end in passage.visits() if p['hold_min'] and 'place' not in p for t in during(start, end)]  # on the ground the wind aloft does not matter
    samples.sort(key=lambda s: s[:2])
    points = [geo.along(corners, f) for _, f, _ in samples]
    try:
        data = upper.fetch(points, etd // 3600 * 3600, -(-eta // 3600) * 3600, get)
    except Exception as exc:  # the briefing goes on without this dataset and says so
        logging.warning('upper air failed: %s', type(exc).__name__)
        return {**fact, 'available': False, 'note': '上空の風・気温の予報を取得できていません。'}
    out = []
    for (when, f, over), point, block in zip(samples, points, data):
        levels = upper.column(block['hourly'], when)
        if len(levels) < 2:
            return {**fact, 'available': False, 'note': '上空の風・気温の予報が、この時刻の値を持っていません。'}
        out.append({'fraction': f, **({'hold': over} if over else {}), 'lat': round(point[0], 2), 'lon': round(point[1], 2), 'time_jst': taf.label(when), 'levels': levels,
                    'layers': upper.layers(levels), 'freezing_ft': upper.freezing_ft(levels), **upper.indices(levels), 'cruise': upper.at_altitude(levels, altitude) if altitude else None})
    along = wind_along(out, corners)
    return {**fact, 'available': True, 'points': out, **({'wind_along': along} if along else {})}


def model_fact(role, place, get=None):
    """Model values at the surface of a point with no forecast of an aerodrome nearby, for the time the flight stays there."""
    fact = {'id': 'model:' + role.replace('_', '-'), 'type': '地点の数値予報', 'role': role, 'raw': None, 'note': 'Open-Meteoの数値予報の値で、観測値ではありません。'}
    try:
        hours = [{**h, 'time_jst': taf.label(h['time'])} for h in upper.surface(place, epoch(place['at']), epoch(place['until']), get)]
    except Exception as exc:  # the charts are still there
        logging.warning('model at a point failed: %s', type(exc).__name__)
        hours = []
    usable = any(v is not None for h in hours for k, v in h.items() if k not in ('time', 'time_jst'))
    return {**fact, 'available': True, 'hours': hours} if usable else {**fact, 'available': False, 'note': '地点の数値予報を取得できていません。'}


LIMITS = '視程5,000m未満か、シーリング1,000ft（300m）未満をIMCとする'


def add(points, level, place, title, detail, refs, rule):
    points.append({'level': level, 'place': place, 'title': title, 'detail': detail, 'refs': refs, 'rule': rule})


def airport_points(points, place, name, judged):
    refs = [f"taf:{judged['station']}", judged['id']]
    if not judged['available']:
        return add(points, 'unknown', place, f'{name}の予報を判定できていません', judged['note'], refs, 'データなし')
    now, overall = judged['worst_at_time'], judged['worst_overall']
    text = lambda w: f"視程{w['visibility']}・シーリング{w['ceiling']}" + (f"・{' '.join(w['weather'])}" if w['weather'] else '')
    rule = 'TAFのBECMG・FMは全て、TEMPO・PROBは予定時刻と直前・直後のもの。' + LIMITS + (f"。{judged['source']}" if judged.get('source') else '')
    storm = any('TS' in w for w in now['weather']) or now['cb']
    if storm:
        add(points, 'warning', place, f'{name}の予定時刻に雷か積乱雲の予報', text(now), refs, rule)
    if now['category'] == 'IMC':
        add(points, 'warning', place, f'{name}は予定時刻に最低IMC', text(now), refs, rule)
    elif now['severity'] == 1:
        add(points, 'caution', place, f'{name}は予定時刻にVMCでも、視程か雲が低め', text(now), refs, rule + '。視程8,000m以下かシーリング3,000ft以下で注意')
    elif now['category'] is None:
        add(points, 'unknown', place, f'{name}は予定時刻にVMCかIMCか不明', text(now), refs, rule)
    if overall['category'] and now['category'] and overall['severity'] > now['severity']:
        add(points, 'caution', place, f'{name}は前後の時間に' + (f"{now['category']}のままさらに悪化" if overall['category'] == now['category'] else 'IMCまで悪化'), text(overall), refs, rule)
    if any('wind_shear' in s for s in judged['at_time']):
        add(points, 'warning', place, f'{name}に低層ウインドシアーの予報', '、'.join(s['text'] for s in judged['at_time']), refs, 'TAFのWS')
    for limit in judged['limits']:
        add(points, 'unknown', place, f'{name}のTAFに読み取れない部分', limit, refs, 'データなし')


def metar_points(points, place, name, metar):
    if not metar['available']:
        return add(points, 'unknown', place, f'{name}の実況がありません', metar['note'], [metar['id']], 'データなし')
    if metar['decoded'].get('category') == 'IMC':
        add(points, 'caution', place, f'{name}は観測でIMC', metar['raw'], [metar['id']], '観測。' + LIMITS)
    if re.search(r'\bWS (R\d|ALL RWY)', metar['raw']):
        add(points, 'warning', place, f'{name}で低層ウインドシアーの報告', metar['raw'], [metar['id']], 'METARのWS')


def icing(level):
    return level is not None and ICING_MIN_C <= level['temp_c'] <= ICING_MAX_C and level['rh'] >= ICING_RH


def by_height(points, profile, words, place, top, reason):
    """Without a planned altitude nothing can be compared with it, so this says so, and at which heights shear and ice are forecast."""
    levels = lambda p: [v for v in p['levels'] if v['ft'] <= top]
    span = lambda base, high: feet(base) if base == high else f'{feet(base)}〜{feet(high)}'
    why = 'どの高度を飛ぶか分からないので、警戒にはしていません。'
    add(points, 'unknown', place, f'{words}巡航高度が未入力', f'{reason}鉛直シアー・着氷・SIGMETを、飛ぶ高度と比べられません。' + ('予報に目立つ層があれば、高度帯ごとに注意点へ示します。' if profile['available'] else '')
        + '高度が決まったら、入力して作り直してください。', [profile['id']], '巡航高度の入力なし')
    if not profile['available']:
        return
    shear = {}
    for layer in (layer for p in profile['points'] for layer in p['layers'] if layer['top_ft'] <= top):
        band = layer['base_ft'], layer['top_ft']
        shear[band] = max(shear.get(band, 0), layer['shear_kt'])
    strong = sorted(sorted((b for b in shear if shear[b] >= SHEAR_MODERATE), key=shear.get, reverse=True)[:3])
    if strong:
        add(points, 'caution', place, f'{words}鉛直シアーの大きい高度帯（巡航高度が未入力）', '、'.join(f'{span(*b)}で最大{shear[b]:g}kt/1,000ft' for b in strong) + '。乱気流の可能性の目安です。' + why,
            [profile['id']], '気象庁の図の12・17kt/1,000ft。ICAOの区分ではない。大きいほうから3つの高度帯まで')
    icy, bands = {v['ft'] for p in profile['points'] for v in levels(p) if icing(v)}, []
    for ft in sorted({v['ft'] for p in profile['points'] for v in levels(p)}):
        if ft not in icy:
            bands.append(None)
        elif bands and bands[-1]:
            bands[-1][1] = ft
        else:
            bands.append([ft, ft])
    if icy:
        count = sum(any(icing(v) for v in levels(p)) for p in profile['points'])
        add(points, 'caution', place, f'{words}着氷しやすい気温と湿りの高度帯（巡航高度が未入力）', f"{'、'.join(span(*b) for b in bands if b)}。{count}/{len(profile['points'])}地点で0〜-20℃・湿度{ICING_RH}%以上。雲の中なら着氷の可能性があります。" + why,
            [profile['id']], '気温は0〜-20℃、湿度の値はCAVOKの目安。予報の気圧面の高さで示す')


def attention(facts, req, airports, extra=()):
    """Attention points, most serious first; extra ones come from the NOTAMs and the navigational warnings. Rules only; no judgement on whether to fly."""
    by_id, points, told, seen = {f['id']: f for f in facts}, [], set(), set()
    round_trip = 'return' in req
    for role, airport in airports.items():
        place, name, near = ROLES[role] + (f" {airport['icao']}" if places.is_icao(airport['icao']) else ''), airport['name'], airport['near']
        staying, back = airport['kind'] == 'point', role.startswith(BACK)
        name = f'復路の{name}' if back and not staying else name
        reported = not staying and airport['icao'] not in seen
        seen.add(airport['icao'])
        # Nothing reports or forecasts a point in the air or at sea by itself, and what an aerodrome reports now is told once.
        if not staying:
            airport_points(points, place, name, by_id[f'judge:{role}'])
        elif 'taf' not in near:
            add(points, 'unknown', place, f'滞空する{name}の近くに予報のある空港がありません', f'{places.NEAR_KM}km以内の空港のTAFが、収集データにありません。', [], 'データなし')
        if reported:
            metar_points(points, place, name, by_id[f"metar:{airport['icao']}"])
        # The nearest reports stand in for a place that has none, but only as a hint: another place, another terrain.
        hints, of = [], '参考の' if not staying and not back else f'{name}の参考の'
        if 'taf' in near:
            airport_points(hints, place, f"{of}{near['taf']['name']}（約{near['taf']['km']}km）", by_id[f'judge:{role}-near'])
        if 'metar' in near and (reported or staying):
            metar_points(hints, place, f"{of}{near['metar']['name']}（約{near['metar']['km']}km）", by_id[f"metar:{near['metar']['icao']}"])
        # Two places can share one nearest airport. The same words for another time are news.
        key = lambda p: (p['refs'][0], p['detail'], airport.get('at') if p['refs'][0].startswith('taf') else None)
        told |= {key(p) for p in points if p['place'] == place and p['refs']}
        points += [{**p, 'level': 'caution' if p['level'] == 'warning' else p['level']} for p in hints if key(p) not in told]
        told |= {key(p) for p in hints}
    for f in facts:
        if f['type'] == 'SIGMET' and f['available'] and f.get('raw'):
            name = HAZARDS.get(f['hazard'], f['hazard'] or '悪天')
            layer = f"{feet(f['base_ft'] or 0)}〜{feet(f['top_ft'])}" if f['top_ft'] else '高度の記載なし'
            hit = f['relation'] == 'crosses' and f['in_time'] and f['at_altitude'] is not False
            why = [{'crosses': '経路にかかる', 'near': '経路の約80NM以内', 'no_geometry': '範囲を読み取れない'}[f['relation']],
                   '飛行時間と重なる' if f['in_time'] else '飛行時間の前か後', {True: '計画高度を含む', False: '計画高度の外', None: '高度は比較できない'}[f['at_altitude']]]
            add(points, 'warning' if hit else 'caution', '経路', f'{name}のSIGMET', f"{layer}、{f['valid']}。{'と'.join(f['ways']) + 'で、' if round_trip else ''}{'・'.join(why)}。", [f['id']], 'SIGMETの範囲・時間・高度')
        elif f['type'] == '航空機からの報告' and f['available'] and (f.get('turbulence') or f.get('icing')):
            strong = any(w in f"{f.get('turbulence')} {f.get('icing')}" for w in ('MOD', 'SEV', 'EXTM'))
            if strong:
                add(points, 'caution', '経路', '航空機が並以上の乱気流か着氷を報告', f"{f['time_jst']} {f['raw']}", [f['id']], 'PIREP・AIREP')
        elif not f['available'] and f['type'] in ('SIGMET', '航空機からの報告', '上空の予報'):
            words = '復路の' if f['id'] == 'upper-return' else ''
            add(points, 'unknown', words + '経路', f"{words}{f['type']}がありません", f['note'], [f['id']], 'データなし')
        elif f['type'] == '空港の下層の計算' and f['available']:
            for a in f['airports']:
                place, name = ROLES[a['role']] + (f" {airports[a['role']]['icao']}" if places.is_icao(airports[a['role']]['icao']) else ''), a['name']
                if synoptic.foggy(a):
                    add(points, 'caution', place, f'{name}は霧の出やすい気温・湿り・風の予想', f"{a['time_jst']}の数値予報で、気温と露点の差{a['spread_c']:g}℃、地上の風{a['wind_kt']:.0f}kt。TAFと実況の視程を確かめてください。",
                        [f['id']], f'気温と露点の差が{synoptic.FOG_SPREAD_C}℃以下で風が{synoptic.FOG_WIND_KT}kt以下（FAA-H-8083-28B 18章）')
                if synoptic.unstable(a):
                    add(points, 'caution', place, f'{name}は大気の状態が不安定の予想', f"{a['time_jst']}の数値予報で、リフティド指数{a['lifted_index']:g}、CAPE {a['cape']:.0f}J/kg。対流雲が発達する可能性の目安です。",
                        [f['id']], 'リフティド指数が負で、CAPEが0より大きい（FAA-H-8083-28B 13.5）')
    for ending, words, plan in ways(req):
        profile, altitude, place, called = by_id['upper' + ending], plan.get('altitude_ft'), words + '経路', '推奨高度' if plan.get('altitude_by') else '計画高度'
        if profile['available'] and (over := [p for p in profile['points'] if p.get('cloud_base_ft') and (not altitude or p['cloud_base_ft'] <= altitude + 2000)]):
            add(points, 'caution', place, f'{words}経路に、中層雲の雲底で乱気流の起こりやすい層', f"{len(over)}/{len(profile['points'])}地点で、約{feet(over[0]['cloud_base_ft'])}に氷点下の湿った厚い層があり、その下が乾いています。鉛直シアーが小さくても揺れることがあります。",
                [profile['id']], f'湿度{upper.CLOUD_RH}%以上の層の下が{upper.DRY_RH}%以下（湿度の値はCAVOKの目安。考え方は気象庁の羽田空港の解説）')
        if not altitude:
            by_height(points, profile, words, place, LOW_TOP_FT if req.get('aircraft') == 'helicopter' else math.inf, by_id['cruise' + ending]['note'])
        if not profile['available'] or not altitude:
            continue
        layers = [(layer['shear_kt'], p) for p in profile['points'] for layer in p['layers'] if layer['base_ft'] <= altitude <= layer['top_ft']]
        if layers:
            most, p = max(layers, key=lambda x: x[0])
            if most >= SHEAR_MODERATE:
                add(points, 'warning' if most >= SHEAR_STRONG else 'caution', place, f'{words}{called}付近の鉛直シアーが最大{most:g}kt/1,000ft',
                    f"北緯{p['lat']}・東経{p['lon']}付近、{p['time_jst']}ごろ。乱気流の可能性の目安です。", [profile['id']], '気象庁の図の12・17kt/1,000ft。ICAOの区分ではない')
        cold = [p for p in profile['points'] if icing(p['cruise'])]
        if cold:
            over = list(dict.fromkeys(p['hold'] for p in cold if p.get('hold')))
            add(points, 'caution', place, f'{words}{called}に着氷しやすい気温と湿りの区間',
                f"{len(cold)}/{len(profile['points'])}地点で0〜-20℃・湿度{ICING_RH}%以上。{'滞空する' + '・'.join(over) + 'を含みます。' if over else ''}雲の中なら着氷の可能性があります。", [profile['id']], '気温は0〜-20℃、湿度の値はCAVOKの目安')
    return sorted([*points, *extra], key=lambda p: ORDER[p['level']])


def merged(found, rank):
    """One list from the facts of each way [(words, facts)]. What touches both ways is kept once, as the way it touches most sees it."""
    out = {}
    for words, facts in found:
        for f in facts:
            before = out.get(f['raw'])
            if before is None or rank(f) > rank(before):
                out[f['raw']] = {**f, 'ways': [words]}
            elif rank(f) == rank(before):
                before['ways'].append(words)
    real = [f for f in out.values() if f['raw']]
    return [{**f, 'id': f"{f['id'].split(':')[0]}:{i}"} for i, f in enumerate(real)] or [{k: v for k, v in f.items() if k != 'ways'} for f in out.values()]


def severity(f):
    return (f.get('relation') == 'crosses' and f.get('in_time') and f.get('at_altitude') is not False, f.get('relation') == 'crosses', bool(f.get('in_time')))


def from_typhoon(fact, airports):
    """Where each airport lies as seen from the centre of a typhoon, written into the fact of the surface chart. On which side it lies decides the wind."""
    for centre in (s for chart in fact.get('charts', []) for s in chart['systems'] if s['kind'] in ('台風', '熱帯低気圧')):
        at = (centre['lat'], centre['lon'])
        centre['airports'] = [{'name': a['name'], 'direction': surface.compass(surface.bearing(at, (a['lat'], a['lon']))), 'distance_nm': round(geo.distance_km(at, (a['lat'], a['lon'])) / geo.KM_PER_NM)}
                              for a in {a['name']: a for a in airports.values()}.values()]


def gather(read, req, get_upper=None):
    """read(kind) returns a stored dataset or None."""
    metar, forecast, sigmet, reports = (read(k) for k in ('metar', 'taf', 'sigmet', 'aireport'))
    airports, flown = {}, []
    iso = lambda t: dt.datetime.fromtimestamp(round(t), JST).isoformat(timespec='minutes')

    def visit(role, code, place, at, **more):
        near = {}
        for kind, held_by in (('metar', (metar or {}).get('latest') or {}), ('taf', (forecast or {}).get('forecasts') or {})):
            if code not in held_by and (found := places.nearest(place['lat'], place['lon'], held_by)):
                near[kind] = {'icao': found[0], 'name': PLACES[found[0]]['name'], 'km': found[1]}
        airports[role] = {'icao': code, 'name': place['name'], 'kind': place.get('kind', 'site'), 'lat': place['lat'], 'lon': place['lon'], 'near': near, 'at': at, **more}

    for ending, words, plan in ways(req):
        before = BACK if ending else ''
        start, end = (place_of(plan, role) for role in ('departure', 'arrival'))
        corners = [(start['lat'], start['lon']), *((w['lat'], w['lon']) for w in plan['waypoints']), (end['lat'], end['lon'])]
        etd, eta = epoch(plan['etd']), epoch(plan['eta'])
        visit(before + 'departure', plan['departure'], start, plan['etd'])
        named = [v for v in Passage(corners, plan['waypoints'], etd, eta).visits() if v[1]['hold_min'] or 'place' in v[1]]  # a point only passed is part of the route
        for i, (_, p, since, until) in enumerate(named, 1):
            code = p.get('place') or f"X{'1' if ending else '0'}{i:02d}"
            visit(f'{before}stop{i}', code, PLACES[code] if 'place' in p else {**p, 'kind': 'point'}, iso(since), until=iso(until))
        visit(before + 'arrival', plan['arrival'], end, plan['eta'])
        if 'alternate' in plan:
            visit('alternate', plan['alternate'], place_of(plan, 'alternate'), plan['eta'])  # judged at the ETA; its own time is unknown
        flown.append({'ending': ending, 'words': words, 'plan': plan, 'corners': corners, 'route': geo.densify(corners), 'etd': etd, 'eta': eta, 'altitude': plan.get('altitude_ft')})
    from . import cruise  # here, because it builds on this module
    chosen = {}
    for w in flown:
        if w['altitude']:
            continue
        profile = upper_fact(w['corners'], w['etd'], w['eta'], None, get_upper, w['plan']['waypoints'], 'upper' + w['ending'])  # kept, so asking again below is free
        found = chosen[w['ending']] = cruise.recommend(w['plan'], w['corners'], profile, sigmet, w['ending'], w['words'])
        if found['available']:
            w['altitude'] = found['altitude_ft']
            more = {'altitude_ft': w['altitude'], 'altitude_by': 'CAVOK'}  # not what the person planned
            w['plan'] = {**w['plan'], **more}
            req = {**req, 'return': {**req['return'], **more}} if w['ending'] else {**req, **more}
    facts = []
    for role, place in airports.items():
        code, near, staying = place['icao'], place['near'], place['kind'] == 'point'
        when = [iso(t) for t in during(epoch(place['at']), epoch(place['until']))] if 'until' in place else place['at']
        new = [] if staying else [metar_fact(code, metar), *taf_facts(role, code, when, forecast)]
        if 'metar' in near:
            new.append(metar_fact(near['metar']['icao'], metar))
        if 'taf' in near:
            new += taf_facts(f'{role}-near', near['taf']['icao'], when, forecast)
        facts += [f for f in new if f['id'] not in {g['id'] for g in facts}]
    facts += [model_fact(role, place, get_upper) for role, place in airports.items() if place['kind'] == 'point' and 'taf' not in place['near']]
    out, *back = flown
    if back:
        named = [('往路', out), ('復路', back[0])]
        facts += merged([(n, sigmet_facts(sigmet, w['route'], w['etd'], w['eta'], w['altitude'])) for n, w in named], severity)
        facts += merged([(n, report_facts(reports, w['route'], w['altitude'])) for n, w in named], lambda f: 0)
    else:
        facts += sigmet_facts(sigmet, out['route'], out['etd'], out['eta'], out['altitude'])
        facts += report_facts(reports, out['route'], out['altitude'])
    facts += chosen.values()
    # Asked for side by side: one slow answer must not hold up the others.
    wanted = [lambda w=w: upper_fact(w['corners'], w['etd'], w['eta'], w['altitude'], get_upper, w['plan']['waypoints'], 'upper' + w['ending']) for w in flown]
    wanted += [lambda w=w: synoptic.pattern_fact(w['corners'], w['etd'], w['eta'], get_upper, 'pattern' + w['ending']) for w in flown]
    wanted.append(lambda: synoptic.ground_fact(airports, get_upper))
    wanted.append(lambda: pressure.fact([(w['route'], (w['etd'] + w['eta']) / 2) for w in flown], get_upper))
    with ThreadPoolExecutor(len(wanted)) as pool:
        facts += [f.result() for f in [pool.submit(w) for w in wanted]]
    from_typhoon(facts[-1], airports)
    notams, listed, told = notam.brief(read('notam'), req, [p for w in flown for p in w['route']], stops={r: (a['icao'], ROLES[r]) for r, a in airports.items() if 'until' in a and a['kind'] != 'point'})
    facts += listed
    navwarns, listed, warned = navwarn.brief(read('navwarn'), [moments(w['words'], w['plan'], w['corners']) for w in flown], (read('notam') or {}).get('notams'))
    facts += listed
    lines = [{'corners': [list(p) for p in w['corners']], 'route': [[round(v, 4) for v in p] for p in w['route']], 'route_text': route_text(w['plan']),
              'distance_nm': round(sum(geo.distance_km(a, b) for a, b in zip(w['corners'], w['corners'][1:])) / geo.KM_PER_NM)} for w in flown]
    return {'request': req, 'airports': airports, **lines[0], 'back': lines[1] if back else None, 'facts': facts, 'notams': notams, 'navwarns': navwarns,
            'attention': attention(facts, req, airports, told + warned), 'collected_at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}
