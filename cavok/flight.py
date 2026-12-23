"""The flight plan, the facts collected for it and the points that need attention.

Every fact keeps the provider's original text (raw). Nothing here invents or
fills missing values: data that is not available becomes an explicit
"unavailable" fact. The attention points come only from the rules below, never
from an AI, and never say whether the flight can go.
"""
import datetime as dt
import logging
import re

from . import geo, notam, places, taf, upper
from .places import PLACES
from .taf import JST

MAX_WAYPOINTS = 60  # a long route along airways lists every point it passes
NEAR_KM = 150
REPORT_KM, REPORT_FT = 200, 5000
ORDER = {'warning': 0, 'caution': 1, 'unknown': 2}
SAMPLES = 9
# JMA's domestic SIGWX elements chart (FBJP112) marks 12 and 17 kt/1,000 ft. ICAO gives no number for vertical shear aloft.
SHEAR_MODERATE, SHEAR_STRONG = 12, 17
ICING_MIN_C, ICING_MAX_C, ICING_RH = -20, 0, 80  # the humidity limit is CAVOK's own guide for "likely in cloud"
AIRCRAFT = {'airplane': '飛行機', 'helicopter': 'ヘリコプター'}
ROLES = {'departure': '出発', 'arrival': '到着', 'alternate': '代替'}
HAZARDS = {'TURB': '乱気流', 'ICE': '着氷', 'TS': '雷電', 'TSGR': 'ひょうを伴う雷電', 'VA': '火山灰', 'TC': '熱帯低気圧',
           'MTW': '山岳波', 'DS': '砂じん嵐', 'SS': '砂嵐', 'RDOACT': '放射性物質'}
NOT_CONNECTED = {
    'navwarn': ('航行警報', '航行警報は未接続です。海上保安庁の航行警報を必ず確認してください。'),
}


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
    unknown = set(data) - {'departure', 'arrival', 'alternate', 'waypoints', 'etd', 'eta', 'altitude_ft', 'detail', 'aircraft'}
    if unknown:
        raise RequestError('不明な項目: ' + ', '.join(sorted(unknown)))
    aircraft = data.get('aircraft') or 'airplane'
    if aircraft not in AIRCRAFT:
        raise RequestError('機体の種類が不正です。')
    req = {'aircraft': aircraft, 'names': {}, 'sites': {}}
    for role, name in ROLES.items():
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
    if geo.distance_km(*((p['lat'], p['lon']) for p in where)) < 0.5 and not data.get('waypoints') and not unfinished:
        raise RequestError('出発地と到着地が同じときは、経由地点を入れてください。')
    times = {k: parse_time(n, data.get(k)) for k, n in (('etd', '出発予定'), ('eta', '到着予定'))}
    if not dt.timedelta(0) < times['eta'] - times['etd'] <= dt.timedelta(hours=18):
        raise RequestError('到着予定は、出発予定より後で18時間以内にしてください。')
    req.update({k: t.isoformat(timespec='minutes') for k, t in times.items()})
    altitude = data.get('altitude_ft')
    if altitude not in (None, ''):
        if type(altitude) is not int or not 500 <= altitude <= 60000:
            raise RequestError('巡航高度は500〜60,000ftの整数で指定してください。')
        req['altitude_ft'] = altitude
    points = data.get('waypoints') or []
    if not isinstance(points, list) or len(points) > MAX_WAYPOINTS:
        raise RequestError(f'経由地点は最大{MAX_WAYPOINTS}点です。')
    req['waypoints'] = []
    for i, p in enumerate(points, 1):
        try:
            lat, lon = float(p['lat']), float(p['lon'])
        except (TypeError, KeyError, ValueError):
            raise RequestError(f'経由地点{i}の緯度・経度が不正です。') from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise RequestError(f'経由地点{i}の緯度・経度が範囲外です。')
        via = str(p.get('via') or '')
        if not re.fullmatch(r'([A-Z]\d{1,3})?', via):
            raise RequestError(f'経由地点{i}の航空路名が不正です。')
        req['waypoints'].append({'lat': lat, 'lon': lon, 'name': str(p.get('name') or f'WP{i}')[:20], 'via': via})  # via: the airway into this point
    req['detail'] = bool(data.get('detail'))
    return req


def place_of(req, role):
    return req.get('sites', {}).get(req[role]) or PLACES[req[role]]


def route_text(req):
    """The route as a flight plan writes it: only the points where the airway changes. DCT is a straight line."""
    out, points = [places.label(req['departure'], req['names']['departure']) if not places.is_icao(req['departure']) else req['departure']], req['waypoints']
    for p, following in zip(points, [*points[1:], None]):
        if out[-1] != p['via'] or not p['via']:
            out.append(p['via'] or 'DCT')
        if not following or not p['via'] or following['via'] != p['via']:
            out.append(p['name'])
    return ' '.join([*out, 'DCT', req['arrival'] if places.is_icao(req['arrival']) else req['names']['arrival']])


def epoch(iso):
    return int(dt.datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp())


def jst(iso):
    return taf.label(epoch(iso)) if iso else None


def feet(ft):
    return f'FL{round(ft / 100):03d}' if ft >= 14000 else f'{round(ft):,}ft'


def metar_fact(code, data):
    item = ((data or {}).get('latest') or {}).get(code)
    fact = {'id': f'metar:{code}', 'type': 'METAR', 'station': code}
    if not item:
        return {**fact, 'available': False, 'raw': None, 'note': '実況を取得できていません。' if data is None else '過去2時間の報告がありません（補完しません）。'}
    keys = ('wdir', 'wspd', 'wgst', 'visib', 'wxString', 'clouds', 'temp', 'dewp', 'altim', 'fltCat')
    return {**fact, 'available': True, 'raw': item['rawOb'], 'time_jst': jst(item['obsTimeIso']), 'stale': data.get('stale', False),
            'decoded': {k: item[k] for k in keys if item.get(k) not in (None, '')}}


def taf_facts(role, code, when, data):
    item = ((data or {}).get('forecasts') or {}).get(code)
    raw = {'id': f'taf:{code}', 'type': 'TAF', 'station': code}
    judged = {'id': f'judge:{role}', 'type': 'TAF判定', 'station': code, 'role': role, 'raw': None}
    if not item:
        note = '予報を取得できていません。' if data is None else '有効なTAFを取得できていません（発表がないとは断定しません）。'
        return [{**raw, 'available': False, 'raw': None, 'note': note}, {**judged, 'available': False, 'note': note}]
    groups = [{'kind': g.get('fcstChange') or 'BASE', 'from': g['timeFrom'], 'to': g.get('timeTo'), 'settled': g.get('timeBec')}
              for g in item.get('fcsts') or [] if g.get('timeFrom')]
    result = taf.judge(item, when)
    if result['available']:
        states = taf.prevailing_states([g for g in item['fcsts'] if g.get('timeFrom') is not None], epoch(item['validToIso']))
        judged['bars'] = [{'kind': s['change'] or '', 'from': s['settled'], 'to': s['end'], 'category': taf.category(s['state']),
                           'text': taf.describe(s['state'])} for s in states]
        judged['bars_from'], judged['bars_to'], judged['at'] = epoch(item['validFromIso']), epoch(item['validToIso']), epoch(when)
    return [{**raw, 'available': True, 'raw': item['rawTAF'], 'stale': data.get('stale', False), 'groups': groups,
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
    return out or [{**empty, 'available': True, 'note': f'経路の約{NEAR_KM}km以内にかかる国際SIGMETは、収集データにありません。発表がないことの保証ではありません。'}]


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
    return out or [{**empty, 'available': True, 'note': f'経路の{REPORT_KM}km以内・計画高度の±{REPORT_FT:,}ftの報告は、過去8時間にありません。現象がないことの保証ではありません。'}]


def upper_fact(corners, etd, eta, altitude, get=None):
    """Model profile at points along the route, each at the time a constant speed would pass it."""
    fact = {'id': 'upper', 'type': '上空の予報', 'raw': None, 'note': 'Open-Meteoの数値予報の値で、観測値ではありません。高度の間隔が粗いため、薄い層の強いシアーは現れません。'}
    fractions = [i / (SAMPLES - 1) for i in range(SAMPLES)]
    points = [geo.along(corners, f) for f in fractions]
    try:
        data = upper.fetch(points, etd // 3600 * 3600, -(-eta // 3600) * 3600, get)
    except Exception as exc:  # the briefing goes on without this dataset and says so
        logging.warning('upper air failed: %s', type(exc).__name__)
        return {**fact, 'available': False, 'note': '上空の風・気温の予報を取得できていません。'}
    out = []
    for f, point, block in zip(fractions, points, data):
        when = etd + f * (eta - etd)
        levels = upper.column(block['hourly'], when)
        if len(levels) < 2:
            return {**fact, 'available': False, 'note': '上空の風・気温の予報が、この時刻の値を持っていません。'}
        out.append({'fraction': f, 'lat': round(point[0], 2), 'lon': round(point[1], 2), 'time_jst': taf.label(when), 'levels': levels,
                    'layers': upper.layers(levels), 'freezing_ft': upper.freezing_ft(levels), 'cruise': upper.at_altitude(levels, altitude) if altitude else None})
    return {**fact, 'available': True, 'points': out}


def add(points, level, place, title, detail, refs, rule):
    points.append({'level': level, 'place': place, 'title': title, 'detail': detail, 'refs': refs, 'rule': rule})


def airport_points(points, place, name, judged):
    refs = [f"taf:{judged['station']}", judged['id']]
    if not judged['available']:
        return add(points, 'unknown', place, f'{name}の予報を判定できていません', judged['note'], refs, 'データなし')
    now, overall = judged['worst_at_time'], judged['worst_overall']
    text = lambda w: f"視程{w['visibility']}・シーリング{w['ceiling']}" + (f"・{' '.join(w['weather'])}" if w['weather'] else '')
    rule = 'TAFのBECMG・FMは全て、TEMPO・PROBは予定時刻と直前・直後のもの。区分は米国FAAの表示区分'
    bad, low = ('IFR', 'LIFR'), taf.RANK
    storm = any('TS' in w for w in now['weather']) or now['cb']
    if storm:
        add(points, 'warning', place, f'{name}の予定時刻に雷か積乱雲の予報', text(now), refs, rule)
    if now['category'] in bad:
        add(points, 'warning', place, f"{name}は予定時刻に最悪{now['category']}", text(now), refs, rule)
    elif now['category'] == 'MVFR':
        add(points, 'caution', place, f'{name}は予定時刻に最悪MVFR', text(now), refs, rule)
    elif now['category'] is None:
        add(points, 'unknown', place, f'{name}は予定時刻の区分が不明', text(now), refs, rule)
    if overall['category'] and now['category'] and low[overall['category']] > low[now['category']]:
        add(points, 'caution', place, f"{name}は前後の時間に{overall['category']}まで悪化", text(overall), refs, rule)
    if any('wind_shear' in s for s in judged['at_time']):
        add(points, 'warning', place, f'{name}に低層ウインドシアーの予報', '、'.join(s['text'] for s in judged['at_time']), refs, 'TAFのWS')
    for limit in judged['limits']:
        add(points, 'unknown', place, f'{name}のTAFに読み取れない部分', limit, refs, 'データなし')


def metar_points(points, place, name, metar):
    if not metar['available']:
        return add(points, 'unknown', place, f'{name}の実況がありません', metar['note'], [metar['id']], 'データなし')
    if metar['decoded'].get('fltCat') in ('IFR', 'LIFR'):
        add(points, 'caution', place, f"{name}は現在{metar['decoded']['fltCat']}", metar['raw'], [metar['id']], '実況。区分は米国FAAの表示区分')
    if re.search(r'\bWS (R\d|ALL RWY)', metar['raw']):
        add(points, 'warning', place, f'{name}で低層ウインドシアーの報告', metar['raw'], [metar['id']], 'METARのWS')


def icing(level):
    return level is not None and ICING_MIN_C <= level['temp_c'] <= ICING_MAX_C and level['rh'] >= ICING_RH


def attention(facts, req, airports, extra=()):
    """Attention points, most serious first; extra ones come from the NOTAMs. Rules only; no judgement on whether to fly."""
    by_id, points, altitude = {f['id']: f for f in facts}, [], req.get('altitude_ft')
    for role, airport in airports.items():
        place, name, near = ROLES[role] + (f" {airport['icao']}" if places.is_icao(airport['icao']) else ''), airport['name'], airport['near']
        airport_points(points, place, name, by_id[f'judge:{role}'])
        metar_points(points, place, name, by_id[f"metar:{airport['icao']}"])
        # The nearest reports stand in for a place that has none, but only as a hint: another place, another terrain.
        hints = []
        if 'taf' in near:
            airport_points(hints, place, f"参考の{near['taf']['name']}（約{near['taf']['km']}km）", by_id[f'judge:{role}-near'])
        if 'metar' in near:
            metar_points(hints, place, f"参考の{near['metar']['name']}（約{near['metar']['km']}km）", by_id[f"metar:{near['metar']['icao']}"])
        told = {(p['refs'][0], p['detail']) for p in points}  # two places can share one nearest airport
        points += [{**p, 'level': 'caution' if p['level'] == 'warning' else p['level']} for p in hints if (p['refs'][0], p['detail']) not in told]
    for f in facts:
        if f['type'] == 'SIGMET' and f['available'] and f.get('raw'):
            name = HAZARDS.get(f['hazard'], f['hazard'] or '悪天')
            layer = f"{feet(f['base_ft'] or 0)}〜{feet(f['top_ft'])}" if f['top_ft'] else '高度の記載なし'
            hit = f['relation'] == 'crosses' and f['in_time'] and f['at_altitude'] is not False
            why = [{'crosses': '経路にかかる', 'near': '経路の約150km以内', 'no_geometry': '範囲を読み取れない'}[f['relation']],
                   '飛行時間と重なる' if f['in_time'] else '飛行時間の前か後', {True: '計画高度を含む', False: '計画高度の外', None: '高度は比較できない'}[f['at_altitude']]]
            add(points, 'warning' if hit else 'caution', '経路', f'{name}のSIGMET', f"{layer}、{f['valid']}。{'・'.join(why)}。", [f['id']], 'SIGMETの範囲・時間・高度')
        elif f['type'] == '航空機からの報告' and f['available'] and (f.get('turbulence') or f.get('icing')):
            strong = any(w in f"{f.get('turbulence')} {f.get('icing')}" for w in ('MOD', 'SEV', 'EXTM'))
            if strong:
                add(points, 'caution', '経路', '航空機が並以上の乱気流か着氷を報告', f"{f['time_jst']} {f['raw']}", [f['id']], 'PIREP・AIREP')
        elif not f['available'] and f['type'] in ('SIGMET', '航空機からの報告', '上空の予報'):
            add(points, 'unknown', '経路', f"{f['type']}がありません", f['note'], [f['id']], 'データなし')
    profile = by_id['upper']
    if profile['available'] and altitude:
        layers = [(layer['shear_kt'], p) for p in profile['points'] for layer in p['layers'] if layer['base_ft'] <= altitude <= layer['top_ft']]
        if layers:
            most, p = max(layers, key=lambda x: x[0])
            if most >= SHEAR_MODERATE:
                add(points, 'warning' if most >= SHEAR_STRONG else 'caution', '経路', f'計画高度付近の鉛直シアーが最大{most:g}kt/1,000ft',
                    f"北緯{p['lat']}・東経{p['lon']}付近、{p['time_jst']}ごろ。乱気流の可能性の目安です。", ['upper'], '気象庁の図の12・17kt/1,000ft。ICAOの区分ではない')
        cold = [p for p in profile['points'] if icing(p['cruise'])]
        if cold:
            add(points, 'caution', '経路', '計画高度に着氷しやすい気温と湿りの区間',
                f"{len(cold)}/{len(profile['points'])}地点で0〜-20℃・湿度{ICING_RH}%以上。雲の中なら着氷の可能性があります。", ['upper'], '気温は0〜-20℃、湿度の値はCAVOKの目安')
    return sorted([*points, *extra], key=lambda p: ORDER[p['level']])


def gather(read, req, get_upper=None):
    """read(kind) returns a stored dataset or None."""
    metar, forecast, sigmet, reports = (read(k) for k in ('metar', 'taf', 'sigmet', 'aireport'))
    airports = {}
    for role in ROLES:
        if role not in req:
            continue
        code, place = req[role], place_of(req, role)
        near = {}
        for kind, held in (('metar', (metar or {}).get('latest') or {}), ('taf', (forecast or {}).get('forecasts') or {})):
            if code not in held and (found := places.nearest(place['lat'], place['lon'], held)):
                near[kind] = {'icao': found[0], 'name': PLACES[found[0]]['name'], 'km': found[1]}
        airports[role] = {'icao': code, 'name': place['name'], 'kind': place.get('kind', 'site'), 'lat': place['lat'], 'lon': place['lon'], 'near': near}
    ends = [(airports[r]['lat'], airports[r]['lon']) for r in ('departure', 'arrival')]
    corners = [ends[0], *((w['lat'], w['lon']) for w in req['waypoints']), ends[1]]
    route, etd, eta, altitude = geo.densify(corners), epoch(req['etd']), epoch(req['eta']), req.get('altitude_ft')
    facts = []
    for role in airports:
        code = req[role]
        when = req['etd' if role == 'departure' else 'eta']  # the alternate is judged at the ETA; its own time is unknown
        new, near = [metar_fact(code, metar), *taf_facts(role, code, when, forecast)], airports[role]['near']
        if 'metar' in near:
            new.append(metar_fact(near['metar']['icao'], metar))
        if 'taf' in near:
            new += taf_facts(f'{role}-near', near['taf']['icao'], when, forecast)
        facts += [f for f in new if f['id'] not in {g['id'] for g in facts}]
    facts += sigmet_facts(sigmet, route, etd, eta, altitude)
    facts += report_facts(reports, route, altitude)
    facts.append(upper_fact(corners, etd, eta, altitude, get_upper))
    notams, held, told = notam.brief(read('notam'), req, route)
    facts += held
    facts += [{'id': key, 'type': label, 'available': False, 'raw': None, 'note': note} for key, (label, note) in NOT_CONNECTED.items()]
    return {'request': req, 'airports': airports, 'corners': [list(p) for p in corners], 'route': [[round(v, 4) for v in p] for p in route],
            'route_text': route_text(req), 'distance_nm': round(sum(geo.distance_km(a, b) for a, b in zip(corners, corners[1:])) / geo.KM_PER_NM), 'facts': facts, 'notams': notams,
            'attention': attention(facts, req, airports, told), 'collected_at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}
