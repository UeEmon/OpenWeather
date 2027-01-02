"""Choose the weather charts a flight needs, fetch them and say which time each one shows.

The Japan Meteorological Agency (JMA) website publishes these charts under the
Public Data License 1.0: the source has to be named, and edited pictures have to
say so. A chart file is overwritten in place, so its times come from the
schedule and are checked against Last-Modified; a file that does not belong to
the expected issue is skipped.
"""
import datetime as dt
import email.utils
import json
import logging
import re
import struct
import subprocess
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import aloft, hazard, mapsvg, point, sky, taf
from .collector import USER_AGENT
from .flight import BACK, ROLES, epoch, ways, when_of
from .places import PLACES, nearest, with_jma
from .units import feet

AIRINFO = 'https://www.data.jma.go.jp/airinfo/'
BOSAI = 'https://www.jma.go.jp/bosai/'
H = 3600
LOW_LEVEL_FT, HELICOPTER_FT = 15000, 3000  # a helicopter without a planned altitude is taken to fly low
SOON_HOURS = 12  # what satellite and radar show now says little about a stay later than this
CACHE_SECONDS = 600
WORKERS = 4
LIMIT = 8 * 1024 * 1024
AREA_CODES = [c for c, p in PLACES.items() if c.isalpha() and p['kind'] == 'civil']
GROUPS = {'point': '滞空する地点を読む', 'observe': '実況をつかむ', 'upper': '上空の構造を読む', 'hazard': '悪天域を高度つきで特定する', 'aerodrome': '空港の予報を時刻に当てはめる'}
LEVELS = {'standard': '標準', 'plan': '計画による', 'detail': '詳細'}
INK, MARGIN = bytes(v < 232 for v in range(256)), 8  # grey levels that count as drawn; pixels kept around the drawing
_cache, _lock = {}, threading.Lock()


def http_get(url):
    """(bytes, Last-Modified epoch or None); a short cache keeps repeated briefings off JMA's servers."""
    with _lock:
        for key in [k for k, v in _cache.items() if time.time() - v[0] > CACHE_SECONDS]:
            del _cache[key]
        if url in _cache:
            return _cache[url][1:]
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=25) as response:
        raw = response.read(LIMIT + 1)
        stamp = response.headers.get('Last-Modified')
    if len(raw) > LIMIT:
        raise ValueError('chart too large')
    modified = email.utils.parsedate_to_datetime(stamp).timestamp() if stamp else None
    with _lock:
        if sum(len(v[1]) for v in _cache.values()) > 24 * 1024 * 1024:
            _cache.clear()
        _cache[url] = (time.time(), raw, modified)
    return raw, modified


def forget(seconds):
    """Drop copies older than this, so that a new document gets the newest charts."""
    with _lock:
        for key in [k for k, v in _cache.items() if time.time() - v[0] > seconds]:
            del _cache[key]


def floor(t, hours):
    return int(t // (hours * H) * hours * H)


def hour(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%H')


def issues(url, now, every, lag, offsets, target, keep=24):
    """Candidates (url, base, valid), best first: the nearest valid time to the target, then the newest issue.

    url(base, offset) gives the address. Files are overwritten after `keep` hours.
    """
    newest = floor(now - lag, every)
    bases = range(newest, int(now - keep * H), -every * H)
    found = [(url(b, o), b, b + o * H) for b in bases for o in offsets]
    return sorted(found, key=lambda c: (abs(c[2] - target), -c[1]))


def region(code):
    """The low-level chart whose table of aerodromes holds this one."""
    if code[:3] == 'RJK' or code in ('RJFC', 'RJFG', 'RORY'):
        return 'fbkg', '奄美'
    if code.startswith('RO'):
        return 'fbok', '沖縄'
    if code[:3] in ('RJC', 'RJE'):
        return 'fbsp', '北海道'
    if code[:3] == 'RJS' and code not in ('RJSN', 'RJSD'):
        return 'fbsn', '東北'
    return ('fbtk', '東日本') if code[:3] in ('RJA', 'RJT', 'RJN', 'RJG', 'RJS') and code != 'RJNO' else ('fbos', '西日本')


def surface_map(now, target, get):
    """The analysis or 24/48-hour forecast map nearest to the target; file names carry both times (UTC)."""
    listing = json.loads(get(BOSAI + 'weather_map/data/list.json')[0])['near']
    found = []
    stamp = lambda s: dt.datetime.strptime(s, '%Y%m%d%H%M%S').replace(tzinfo=dt.timezone.utc).timestamp()
    for key, ahead in (('now', 0), ('ft24', 24), ('ft48', 48)):
        for name in listing.get(key, [])[-1:]:
            m = re.match(r'^\d{14}_0_Z__C_010000_(\d{14})_[A-Za-z0-9_]+\.png$', name)
            if m:
                found.append((BOSAI + 'weather_map/data/png/' + name, stamp(m[1]), stamp(m[1]) + ahead * H))
    return found


def plan(bundle, now, get=http_get, everything=False, extra=()):
    """The list of charts for this flight: each with its candidates and the reason it was chosen.

    everything: the whole catalogue, for a question about the briefing. extra: more airports to cover.
    """
    req = {**bundle['request'], **({'detail': True, 'aircraft': None} if everything else {})}
    trips = []  # (ending of the ids, words for the name, middle of the flight, altitude or None, why the altitude chose a chart)
    for ending, _, way in ways(req):
        altitude = None if everything else way.get('altitude_ft')
        height = '巡航高度が指定されていないため' if altitude is None else f"巡航高度が{feet(LOW_LEVEL_FT)}{'より高い' if altitude > LOW_LEVEL_FT else '以下の'}ため"
        if altitude is None and req.get('aircraft') == 'helicopter':
            altitude, height = HELICOPTER_FT, 'ヘリコプターの飛行のため'
        trips.append((ending, '（復路）' if ending else '', (epoch(way['etd']) + epoch(way['eta'])) / 2, altitude, height))
    middle = trips[0][2]
    nwp = AIRINFO + 'data/pict/nwp/'
    upper = lambda name: lambda b, o: f'{BOSAI}numericmap/data/nwpmap/{name}_{hour(b)}.pdf'
    observed = lambda name: issues(upper(name), now, 12, 3.6 * H, [0], now)
    out = []

    def chart(cid, name, group, level, page, what, how, candidates, why, target=middle, verify=24):
        if candidates and any(c.get('candidates') and c['candidates'][0] == candidates[0] and c['name'] == re.sub('（復路）$', '', name) for c in out):
            return  # the way back needs no picture that is there already
        out.append({'id': 'chart:' + cid, 'name': name, 'group': group, 'level': level, 'page': page, 'what': what, 'how': how,
                    'why': why, 'target': target, 'candidates': candidates, 'verify': verify})

    try:
        surface = surface_map(now, middle, get)
    except (OSError, ValueError, KeyError):
        surface = []
    chart('surface-now', '地上天気図（実況）', 'observe', 'standard', BOSAI + 'weather_map/', '高・低気圧と前線、等圧線の、今の位置',
          'どの高・低気圧や前線が飛行に影響するか、経路で等圧線が混んでいるかをつかみ、他の図を読む前提にします。', surface[:1], '今の気圧配置をつかむため', now, None)
    for ending, words, middle_of, _, _ in trips:
        later = sorted((c for c in surface[1:] if c[2] > surface[0][2]), key=lambda c: abs(c[2] - middle_of))
        if not later:
            continue
        nearer = abs(later[0][2] - middle_of) < abs(surface[0][2] - middle_of)
        chart('surface-forecast' + ending, '地上天気図（予想）' + words, 'observe', 'standard', BOSAI + 'weather_map/', '高・低気圧と前線、等圧線の、予想位置',
              '実況の図と見比べ、高・低気圧と前線がどちらへどれだけ動くか、等圧線の間隔が狭まるか広がるかを見ます。', later[:1], '飛行時刻には、実況より予想図のほうが近いため' if nearer else '実況の図と見比べ、これからの変化をつかむため', middle_of, None)
    chart('discussion', '短期予報解説資料', 'observe', 'standard', 'https://www.data.jma.go.jp/yoho/data/jishin/kaisetsu_tanki_latest.pdf', '気象庁の予報官による、実況の着目点と予想の根拠',
          '低気圧・前線・上空の寒気の動きと、注意する時間帯を文章でつかみます。一般の天気予報向けの資料です。',
          [('https://www.data.jma.go.jp/yoho/data/jishin/kaisetsu_tanki_latest.pdf', None, None)], '図の読み方を、予報官の説明と合わせるため', now, 'text')
    out.append({'id': 'chart:satellite', 'name': '気象衛星ひまわり 赤外画像', 'group': 'observe', 'level': 'standard', 'page': BOSAI + 'map.html#contents=himawari',
                'what': '雲の広がりと雲頂の高さ。濃淡は雲頂の温度を表す', 'how': '最も明るい所は高層の雲か積乱雲、次に明るい所は中層の雲、暗い所は低層の雲です。薄い高層の雲は中層の雲と間違えやすく、霧と層雲は赤外画像だけでは見つけにくいため、電文の雲の高さと比べます（気象庁「気象衛星画像の解析と利用」による見方）。',
                'why': '経路にかかる雲域を見るため', 'target': now, 'tiles': 'satellite'})
    out.append({'id': 'chart:radar', 'name': 'レーダー 降水の強さ', 'group': 'observe', 'level': 'standard', 'page': BOSAI + 'nowc/',
                'what': '今の降水の強さと場所、経路との位置', 'how': '経路と空港の周りの降水の強さと広がりを見て、1時間後の予想と比べ、飛行する時刻に経路へかかるか、離れるかを考えます。', 'why': '経路と空港の降水を見るため', 'target': now, 'tiles': 'radar'})

    # The upper air explains the rest, so these are read for every flight, whatever its altitude.
    reason = '谷・ジェット気流・寒気・前線帯の位置と動きを解析するため'
    chart('upper-300', '高層天気図 500・300hPa', 'upper', 'standard', BOSAI + 'numericmap/#type=upper', '上段は300hPa（約FL300）、下段は500hPa（約FL180）の実況',
          '300hPaの等風速線でジェット気流の位置、500hPaで気圧の谷と寒気を見ます。', observed('aupq35'), reason, now)
    chart('upper-850', '高層天気図 850・700hPa', 'upper', 'standard', BOSAI + 'numericmap/#type=upper', '上段は700hPa（約10,000ft）、下段は850hPa（約5,000ft）の実況',
          '湿った空気の広がりと、気温の差が大きい前線帯を見ます。', observed('aupq78'), reason, now)
    for ending, words, middle_of, _, _ in trips:
        def forecast(first, second):
            found = [c for name, offsets in ((first, [12, 24]), (second, [36, 48])) for c in issues(upper(name), now, 12, 4 * H, offsets, middle_of)]
            return sorted(found, key=lambda c: (abs(c[2] - middle_of), -c[1]))
        chart('forecast-vorticity' + ending, '数値予報天気図 500hPa高度・渦度と地上' + words, 'upper', 'standard', BOSAI + 'numericmap/#type=nwp', '上段は500hPaの高度（実線）と渦度（縦線の域が正）、下段は地上の気圧・降水量・風の予想',
              '等高線が南へ張り出し、正の渦度が並ぶ所が気圧の谷です。谷の東側で、地上の低気圧や雲が発達しやすくなります。', forecast('fxfe502', 'fxfe504'), reason, middle_of)
        chart('forecast-500' + ending, '数値予報天気図 500・700・850hPa' + words, 'upper', 'standard', BOSAI + 'numericmap/#type=nwp', '500hPaの気温、700hPaの湿りと上昇流、850hPaの気温と風の予想',
              '高層天気図で見つけた寒気や前線帯が、飛行時刻にどこまで動くかを追います。', forecast('fxfe5782', 'fxfe5784'), reason, middle_of)

    # FBJP is issued about six hours before 00/06/12/18 UTC and overwrites the previous one.
    chart('sigwx', '国内悪天予想図 FBJP', 'hazard', 'standard', AIRINFO + 'data/awfo_fbjp.html', '並以上の乱気流・着氷、雷電、山岳波、ジェット軸、0℃線',
          '経路上に悪天域があるか、その高度が計画高度に重なるかを見ます。図は1枚だけ公開されるので、対象時刻を必ず確かめます。',
          [(AIRINFO + 'data/pict/fbjp/fbjp.png', None, None)], '経路上の悪天を1枚でつかむため', middle, 'fbjp')
    for ending, words, middle_of, altitude, height in trips:
        if altitude is None or altitude > LOW_LEVEL_FT:
            chart('section' + ending, '国内航空路予想断面図 FXJP106・112' + words, 'hazard', 'plan', AIRINFO + 'awfo_fxjp106/awfo_fxjp106.html', '石垣〜札幌の断面で見る風、鉛直シアー、気温、湿り、圏界面',
                  '計画高度の風と気温を読み、太い破線（鉛直シアー）と波形の線（湿り）を避けられる高度を探します。上段が6時間後、下段が12時間後です。',
                  issues(lambda b, o: f'{nwp}fxjp106_{hour(b)}.png', now, 3, 2.4 * H, [6, 12], middle_of),
                  height, middle_of)
    for ending, words, _, altitude, height in trips:
        if altitude is not None and altitude > LOW_LEVEL_FT:
            continue
        areas = {}
        for role, a in bundle['airports'].items():
            if role != 'alternate' and role.startswith(BACK) == bool(ending):
                areas.setdefault(region(nearest(a['lat'], a['lon'], AREA_CODES, 5000)[0]), epoch(when_of(bundle, role)))
        for (area, label), when in areas.items():
            chart(f'low-{area}{ending}', f'下層悪天予想図 {label}{words}', 'hazard', 'plan', AIRINFO + 'data/awfo_low-level_sigwx.html', '地上〜FL150の降水、視程、雲底・雲頂、乱気流、発雷、0℃線',
                  '計画高度と雲底・雲頂、0℃線を比べます。数字は上段が雲頂、下段が雲底（100ft単位）です。',
                  issues(lambda b, o, a=area: f'{AIRINFO}data/pict/low-level_sigwx/{a}{o:02d}.png', now, 3, 1.2 * H, [3, 6, 9], when, 4),
                  height, when, 4)
    if req.get('detail') or any(p['level'] in ('warning', 'caution') for p in bundle['attention']):
        reason = '「詳細な図も入れる」を選んだため' if req.get('detail') else '注意点があり、原因と時間帯を絞り込むため'
        chart('elements', '国内悪天12時間予想図 FBJP112〜412', 'hazard', 'detail', AIRINFO + 'awfo_fbjp112/awfo_fbjp112.html', '左上からジェット軸と鉛直シアー、前線と湿り、着氷域と0℃線、雲量',
              '悪天予想図で気になった区域の、シアーの強さと着氷域を確かめます。', issues(lambda b, o: f'{nwp}fbjp112_{hour(b)}.png', now, 3, 2.4 * H, [12], middle), reason)
    out += spots(bundle, now)
    seen = set()
    held = {a['icao'] for a in bundle['airports'].values()}
    for role, name in (*((r, ROLES[r]) for r in bundle['airports'] if r not in (BACK + 'departure', BACK + 'arrival')), *((c, '質問の') for c in extra if c not in held)):
        place = PLACES[role] if role in extra else bundle['airports'][role]
        own, why = role if role in extra else place['icao'], f'{name}空港の見通しを気象台の解説で確かめるため'
        have = PLACES.get(own, {}).get('jma', [])
        code = own
        if 'comment' not in have and 'table' not in have:
            found = nearest(place['lat'], place['lon'], with_jma('comment'))
            if not found:
                continue
            code, why = found[0], f"{place['name']}の図がなく、約{found[1]}km離れた最寄りの空港を参考にするため"
        if code in seen:
            continue
        seen.add(code)
        when = epoch(req['eta'] if role in extra else when_of(bundle, role))
        if 'comment' in PLACES[code]['jma']:
            chart(f'aerodrome-{code}', f"飛行場気象解説情報 {PLACES[code]['name']}", 'aerodrome', 'standard', f'{AIRINFO}data/awfo_comment.html?{code}',
                  '気象台による留意事項と、時系列の風・横風・ウインドシアー・視程・シーリング', '予定時刻の列を縦に読み、留意事項とサブシナリオ（予想が外れたときの展開）を確かめます。',
                  [(f'{AIRINFO}data/pict/comment/ADJH01_{code}.png', None, None)], why, when, 'text')
        else:
            chart(f'aerodrome-{code}', f"飛行場時系列予報 {PLACES[code]['name']}", 'aerodrome', 'standard', f'{AIRINFO}data/awfo_taf.html',
                  '風・横風・視程・シーリング・天気の1時間ごとの予報', '予定時刻の列を縦に読みます。時刻はUTCです。',
                  [(f'{AIRINFO}data/pict/taf/QMCD98_{code}.png', None, None)], why.replace('気象台の解説', '気象台の予報'), when, 'text')
    return out


def spots(bundle, now):
    """Charts cut out around each point where the flight stays with no forecast nearby: [chart]. One picture serves two visits to the same point."""
    out, held = [], {}
    nwp = AIRINFO + 'data/pict/nwp/'
    for role, place in point.alone(bundle):
        where, name, since, until = (place['lat'], place['lon']), place['name'], epoch(place['at']), epoch(place['until'])
        near = since - now < SOON_HOURS * H
        middle, why = (since + until) / 2, '100km以内に予報のある空港がなく、地点の天気を図から読むため'
        moments = [middle] if until - since < 3 * H else [since, middle, until]  # the three-hourly charts of a long stay

        def add(kind, title, page, what, how, candidates=(), target=middle, nth=0, **more):
            if candidates and abs(point.away_hours(candidates[0][2], since, until)) > point.USABLE_HOURS:
                return  # not issued yet for that time, or too late
            key = (where, kind, tuple(candidates[:1]))
            if key in held:
                roles = held[key]['spot']['roles']
                return role in roles or roles.append(role)
            held[key] = {'id': f"chart:spot-{role.replace('_', '-')}-{kind}" + (f'-{nth + 1}' if nth else ''), 'name': f'{name}　{title}', 'group': 'point', 'level': 'plan', 'page': page, 'what': what, 'how': how, 'why': why,
                         'target': target, 'candidates': list(candidates), 'spot': {'kind': kind, 'name': name, 'lat': place['lat'], 'lon': place['lon'], 'roles': [role]}, 'verify': 24, **more}
            out.append(held[key])

        area = point.low_area(*where)
        for n, t in enumerate(moments if area else []):
            add('low', f'下層悪天予想図 {point.LOW[area][0]}', AIRINFO + 'data/awfo_low-level_sigwx.html', '印が地点。左は降水（緑が雨、紫が雪）・発雷・並の乱気流域、右は視程（薄い橙が5km未満、濃い橙が1km未満）・雲の範囲・0℃線。地上〜FL150の予想',
                '波形の線が雲の範囲で、横線の上の数字が雲頂、下が雲底です（100ft単位。XXXはFL150より上）。印を囲む範囲の数字を読みます。',
                issues(lambda b, o: f'{AIRINFO}data/pict/low-level_sigwx/{area}{o:02d}.png', now, 3, 1.2 * H, [3, 6, 9], t, 4), t, n, verify=4, area=area)
        for n, t in enumerate(moments if point.shows(point.ELEMENTS, point.ELEMENTS_FRAME, *where) else []):
            add('elements', '国内悪天12時間予想図', AIRINFO + 'awfo_fbjp112/awfo_fbjp112.html', '印が地点。左上はジェット軸・鉛直シアー・積乱雲（CB）の可能域、右上は前線と700hPaの湿り（波形の線の内側）、左下は0℃線と着氷域、右下は雲量の指数',
                '右下の数字が、下層・中層・上層（400hPa）の雲の組み合わせを表します。印に最も近い数字を読みます。', issues(lambda b, o: f'{nwp}fbjp112_{hour(b)}.png', now, 3, 2.4 * H, [12], t), t, n)
        found = [c for sheet, offsets in (('fxfe502', [12, 24]), ('fxfe504', [36, 48])) for c in issues(lambda b, o: f'{BOSAI}numericmap/data/nwpmap/{sheet}_{hour(b)}.pdf', now, 12, 4 * H, offsets, middle)]
        point.shows(point.SURFACE, point.SURFACE_FRAME, *where) and add('surface', '地上気圧・降水量・風の予想図', BOSAI + 'numericmap/#type=nwp', '印が地点。実線は気圧、破線は前12時間の降水量（mm）、矢羽は地上（海上）の風の予想',
            '印に近い矢羽の軸の向きが風の吹いてくる方向で、短い羽根が5kt、長い羽根が10kt、三角の旗が50ktです。矢羽の間は、周りの矢羽と等圧線の間隔から読みます。',
            sorted(found, key=lambda c: (abs(c[2] - middle), -c[1])), width=point.SURFACE_WIDTH)
        for kind, title, page, what, how in (('satellite', '気象衛星ひまわり 赤外画像', 'map.html#contents=himawari', '地点の周りの、今の雲。濃淡は雲頂の温度を表す', '最も明るい所は高層の雲か積乱雲、次に明るい所は中層の雲、暗い所は低層の雲です。霧と層雲は、赤外画像だけでは見つけにくい雲です（気象庁「気象衛星画像の解析と利用」による見方）。'),
                                                    ('radar', 'レーダー 降水の強さ', 'nowc/', '地点の周りの、今の降水の強さ', '地点へ近づく降水がないかを見ます。陸から遠い海上の弱い雨は、写らないことがあります。')) if near else ():
            add(kind, title, BOSAI + page, what, how, target=now, tiles=kind)
    return out


def settle(chart, modified, base, valid):
    """The times a downloaded file really shows, or None when it is another issue than expected."""
    kind = chart['verify']
    if kind == 'fbjp':
        return (modified, floor(modified, 6) + 6 * H) if modified else (None, None)
    if kind == 'text':
        return modified, None
    if kind is None:
        return base, valid
    return (base, valid) if modified and base <= modified < base + kind * H else None


def to_png(raw, path, width=1800):
    """Store PNG as it is; render a PDF chart at a size that keeps the figures readable."""
    if raw.startswith(b'%PDF'):
        done = subprocess.run(['pdftoppm', '-png', '-singlefile', '-scale-to', str(width), '-', str(path.with_suffix(''))], input=raw, capture_output=True, timeout=60)
        if done.returncode or not path.exists():
            raise ValueError('PDF変換に失敗しました')
    elif raw.startswith(b'\x89PNG'):
        path.write_bytes(raw)
    else:
        raise ValueError('画像ではありません')


def tile_chart(chart, bundle, path, get):
    """Satellite or radar tiles with the route drawn on top (an edited picture, and credited as one)."""
    if chart['tiles'] == 'satellite':
        times = json.loads(get(BOSAI + 'himawari/data/satimg/targetTimes_jp.json')[0])
        t = max(times, key=lambda x: x['validtime'])
        layers = [('image/jpeg', f"{BOSAI}himawari/data/satimg/{t['basetime']}/jp/{t['validtime']}/B13/TBB/{{z}}/{{x}}/{{y}}.jpg")]
        zooms = (4, 6)
    else:
        times = json.loads(get(BOSAI + 'jmatile/data/nowc/targetTimes_N1.json')[0])
        t = max(times, key=lambda x: x['validtime'])
        layers = [('image/png', mapsvg.GSI), ('image/png', f"{BOSAI}jmatile/data/nowc/{t['basetime']}/none/{t['validtime']}/surf/hrpns/{{z}}/{{x}}/{{y}}.png")]
        zooms = (5, 8)
    where = chart.get('spot')
    reach = {'satellite': 4, 'radar': 1.6}[chart['tiles']]
    box = where and (where['lat'] - reach, where['lon'] - reach * 1.6, where['lat'] + reach, where['lon'] + reach * 1.6)
    svg, used = mapsvg.route_map(bundle, 1200, 900, layers, lambda url: get(url)[0], zooms, dark=chart['tiles'] == 'satellite', box=box)
    if layers[-1][1] not in used:
        raise ValueError('画像のタイルを取得できません')
    mapsvg.to_png(svg, path)
    valid = dt.datetime.strptime(t['validtime'], '%Y%m%d%H%M%S').replace(tzinfo=dt.timezone.utc).timestamp()
    reading = None
    if where and chart['tiles'] == 'radar':
        try:
            reading = point.read_radar(where, layers[-1][1], lambda url: get(url)[0])
        except (OSError, ValueError, subprocess.SubprocessError) as exc:  # the picture itself is good
            logging.warning('radar at %s failed: %s', chart['id'], type(exc).__name__)
    elif not where:
        try:
            reading = sky.read(chart['tiles'], bundle, t, lambda url: get(url)[0], BOSAI)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            logging.warning('%s along the route failed: %s', chart['id'], type(exc).__name__)
    return valid, valid, mapsvg.GSI in used, reading


ISSUED = re.compile(r'(\d{4})年(\d{1,2})月(\d{1,2})日(\d{1,2})時(?:(\d{1,2})分)?発表')


def told_issue(text):
    """The time of issue that a document of JMA gives in its heading (Japan time), or None. The file itself is put on the server later."""
    m = ISSUED.search(re.sub(r'\s', '', unicodedata.normalize('NFKC', text[:200])))
    try:
        return dt.datetime(*(int(v or 0) for v in m.groups()), tzinfo=taf.JST).timestamp() if m else None
    except ValueError:
        return None


def when(entry):
    """The time of a chart in words. Where only the time of the file is known, it is not called the time of issue."""
    if entry['valid_jst']:
        return f"対象 {entry['valid_jst']}"
    return f"{'気象庁の更新' if entry.get('by_file') else '発表'} {entry['issued_jst']}"


def printed(entry):
    """What the dates printed on a chart mean, for the AI: most charts are in UTC, the surface maps in Japan time, and some sheets hold two times."""
    base, valid = entry.get('issued'), entry.get('valid')
    if not base or not valid or 'tiles' in entry or entry.get('spot') or entry['id'] in ('chart:satellite', 'chart:radar'):
        return ''
    if entry['id'].startswith('chart:surface-'):
        at = dt.datetime.fromtimestamp(valid, taf.JST)
        return f'図の左上に印刷された日時（{at.day}日{at.hour:02d}時）は日本時間で、9時間を足さない。'
    both = lambda t: f"{dt.datetime.fromtimestamp(t, dt.timezone.utc):%d%H%M}UTC＝日本時間 {taf.label(t).removesuffix(' JST')}"
    if entry['id'].startswith(('chart:forecast-vorticity', 'chart:forecast-500')):
        ahead = round((valid - base) / H)
        first = 12 if ahead <= 24 else 36
        sides = '、'.join(f'{side}の列は{h}時間後（{both(base + h * H)}）' for side, h in (('左', first), ('右', first + 12)))
        return f"図に印刷された日時は世界時（UTC）。1枚に2つの時刻があり、{sides}。対象時刻の図は{'左' if ahead == first else '右'}の列。"
    return f'図に印刷された日時は世界時（UTC）で、対象時刻は {both(valid)}。'


def fetch_one(chart, bundle, folder, name, get):
    entry = {k: chart[k] for k in ('id', 'name', 'group', 'level', 'page', 'what', 'how', 'why')}
    entry.update(available=False, credit=f"出典：気象庁ホームページ（{chart['page']}）")
    base = valid = told = None
    if where := chart.get('spot'):
        entry['spot'] = where
    try:
        if 'tiles' in chart:
            base, valid, gsi, reading = tile_chart(chart, bundle, folder / name, get)
            entry['reading'] = reading
            entry.update(available=True, credit=f"気象庁ホームページ（{chart['page']}）の画像に経路を重ねて作成" + ('。背景：国土地理院 淡色地図' if gsi else ''))
        else:
            for url, issued, shown in chart['candidates'][:6]:
                try:
                    raw, modified = get(url)
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:
                        continue
                    raise
                times = settle(chart, modified, issued, shown)
                if times:
                    base, valid = times
                    if where:
                        entry['reading'] = cut_out(chart, raw, folder / name, valid - base)
                        entry['credit'] = f"気象庁ホームページ（{chart['page']}）の図を地点の周りで切り抜き、印を重ねて作成"
                    else:
                        to_png(raw, folder / name)
                    if chart['id'] == 'chart:sigwx':
                        entry.update(areas_on(raw, bundle, folder / name))
                    if chart['group'] == 'upper':
                        entry['near'] = near_route(url, raw, valid - base, bundle, folder / name, chart['id'])
                    entry['available'] = True
                    if chart['id'] == 'chart:discussion':
                        entry['text'] = pdf_text(raw)
                        told = told_issue(entry['text'])
                        entry['drawing'] = drawing(raw, entry['text'], folder / name)
                    break
    except (OSError, ValueError, KeyError, struct.error, subprocess.SubprocessError) as exc:
        logging.warning('chart %s failed: %s', chart['id'], type(exc).__name__)
        entry['available'] = False
    if entry['available']:
        # 'issued' stays the time of the file, which latest.py compares; the words give the time the document itself tells.
        entry.update(file=name, issued_jst=taf.label(told or base) if base else None, by_file=chart.get('verify') == 'text' and not told, valid_jst=taf.label(valid) if valid else None,
                     issued=base, valid=valid, target_jst=taf.label(chart['target']), gap_hours=round((valid - chart['target']) / H, 1) if valid else None)
    else:
        entry['note'] = '取得できませんでした。提供元のページで確認してください。'
    return entry


def areas_on(raw, bundle, path):
    """What the code reads on the significant weather chart, or nothing when it looks other than expected: the whole chart is still good."""
    try:
        reading, near = hazard.read(raw, bundle, path)
        return {'reading': reading, 'near': near}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        logging.warning('areas not read: %s', exc)
        return {}


def near_route(url, raw, ahead, bundle, path, cid):
    """The close-ups of an upper-air chart, or none when it cannot be cut: the whole chart is still good."""
    try:
        return aloft.close_ups(raw, url, ahead, bundle, path, cid)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        logging.warning('no close-up of %s: %s', cid, exc)
        return []


def cut_out(chart, raw, path, ahead):
    """Keep the surroundings of the point, marked, and return what the code can read there."""
    whole = path.with_name(path.stem + '-whole.png')
    try:
        to_png(raw, whole, chart.get('width', 1800))
        return point.CUT[chart['spot']['kind']](whole, chart['spot'], path, chart.get('area'), ahead)
    finally:
        whole.unlink(missing_ok=True)


def for_ai(entry, folder, work):
    """(picture for the AI, what to say about it): the chart without its blank margins, and of the cross-section only the half for the flight's time.

    Nothing is made smaller. The screen keeps the whole chart, and so does the AI when anything about it is unexpected.
    """
    if entry.get('drawing'):
        return folder / entry['drawing'], '渡す画像は、資料の中の図だけです。資料の文章は、下の本文にすべてあります。'
    whole = folder / entry['file']
    try:
        width, height = point.size_of(whole)
        ink = point.cropped(whole, (0, 0, width, height), ['rawvideo'], 'gray').translate(INK)
        rows = [ink[i:i + width] for i in range(0, width * height, width)]
        if len(ink) != width * height or any(rows[y][x] for y in (0, -1) for x in (0, -1)):
            return whole, ''  # a photograph or a map up to its edge
        top, bottom, note = 0, height, ''
        ahead = (entry['valid'] - entry['issued']) / H if entry['id'].startswith('chart:section') and entry.get('valid') and entry.get('issued') else None
        if ahead in (6, 12):
            blank = [y for y in range(height * 45 // 100, height * 55 // 100) if not any(rows[y])]
            if not blank or blank[-1] - blank[0] + 1 != len(blank):
                raise ValueError('断面図の段の境目が分かりません')
            middle = blank[len(blank) // 2]
            top, bottom, note = (0, middle, '渡す画像は、上段（6時間後）だけを切り出したものです。') if ahead == 6 else (middle, height, '渡す画像は、下段（12時間後）だけを切り出したものです。')
        drawn = [y for y in range(top, bottom) if any(rows[y])]
        left = min(len(rows[y]) - len(rows[y].lstrip(b'\0')) for y in drawn)
        right = max(len(rows[y].rstrip(b'\0')) for y in drawn)
        x, y = max(0, left - MARGIN), max(top, drawn[0] - MARGIN)
        w, h = min(width, right + MARGIN) - x, min(bottom, drawn[-1] + 1 + MARGIN) - y
        if w * h > width * height * 0.97:
            return whole, ''
        target = work / entry['file']
        target.write_bytes(point.cropped(whole, (x, y, w, h), ['image2pipe', '-c:v', 'png'], 'rgb24'))
        return target, note
    except (OSError, ValueError, struct.error, subprocess.SubprocessError) as exc:
        logging.warning('chart %s sent whole: %s', entry['id'], exc)
        return whole, ''


TEXT_MAX = 6000


def pdf_text(raw):
    done = subprocess.run(['pdftotext', '-enc', 'UTF-8', '-', '-'], input=raw, capture_output=True, timeout=60)
    return re.sub(r'\s*\n\s*', '\n', done.stdout.decode('utf-8', 'replace')).strip()[:TEXT_MAX]


def drawing(raw, text, page):
    """The name of the only picture in a PDF of one page, stored beside the page: with the text it says all that the page does.

    None when the page is anything else, so that the AI is given the whole page.
    """
    if not 200 < len(text) < TEXT_MAX:
        return None
    with tempfile.TemporaryDirectory() as work:
        try:
            done = subprocess.run(['pdfimages', '-png', '-', work + '/x'], input=raw, capture_output=True, timeout=60)
            told = subprocess.run(['pdfinfo', '-'], input=raw, capture_output=True, timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        found = list(Path(work).iterdir())
        if done.returncode or len(found) != 1 or not re.search(rb'^Pages:\s+1$', told, re.M):
            return None
        target = page.with_name(page.stem + '-drawing.png')
        target.write_bytes(found[0].read_bytes())
        return target.name


def collect(planned, bundle, folder, get=http_get, progress=lambda *_: None, suffix=''):
    """Download the planned charts into folder. A chart that cannot be had stays in the list and says why."""
    done = iter(range(1, len(planned) + 1))

    def one(chart):
        entry = fetch_one(chart, bundle, folder, chart['id'].split(':')[1] + suffix + '.png', get)
        progress(next(done), len(planned))
        return entry

    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(one, planned))
