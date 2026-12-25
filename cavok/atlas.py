"""Keep the newest copy of every chart CAVOK can obtain, for the operator to look at on the chart screen.

This is separate from the charts chosen for a briefing (charts.py): nothing here
goes to an AI. One file at a time is asked for, with a pause, and with
If-Modified-Since, so an unchanged chart costs the publisher almost nothing.
"""
import datetime as dt
import email.utils
import json
import logging
import math
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import charts, mapsvg
from .charts import AIRINFO, BOSAI, H, LIMIT
from .collector import USER_AGENT
from .places import PLACES, with_jma
from .units import feet

DATA = AIRINFO + 'data/'
NWP = BOSAI + 'numericmap/data/nwpmap/'
SATPROD = 'https://www.data.jma.go.jp/tile/satprod/'
VAAC = 'https://www.data.jma.go.jp/vaac/data/'
PAUSE = 0.7
MINUTE = 60
JAPAN_BOX, SIZE = (23.5, 122.5, 46.0, 147.0), (1130, 1280)  # the box fills this frame at zoom 6
COAST = 'https://www.data.jma.go.jp/omaad/const/COASTLINE/{z}/{x}/{y}.png'
FIXED = ('https://cyberjapandata.gsi.go.jp/', COAST.split('{')[0])
EMPTY = {'airports': {}, 'route': [], 'facts': [], 'request': {'waypoints': []}}
GROUPS = {'now': '今の実況', 'hazard': '悪天', 'aerodrome': '空港', 'upper': '高層天気図（実況）', 'forecast': '予想天気図', 'week': '週間の見通し'}
AREAS = {'fbsp': '北海道', 'fbsn': '東北', 'fbtk': '東日本', 'fbos': '西日本', 'fbkg': '奄美', 'fbok': '沖縄'}
SECTIONS = {'99': '与那国〜稚内', '01': '福岡〜釧路', '02': '福岡〜紋別', '03': '東京〜稚内', '04': '東京〜女満別', '05': '福岡〜東京', '06': '鹿児島〜東京', '07': '石垣〜東京',
            '08': '与那国〜高松', '09': '与那国〜福岡', **{str(50 + i): f'東経{145 - 2.5 * i:g}度' for i in range(10)}}
DETAILED = {
    101: '宗谷', 102: '上川・留萌・空知', 103: '石狩・後志', 104: 'オホーツク', 105: '根室', 106: '釧路・十勝', 107: '胆振・日高', 108: '渡島・檜山',
    201: '青森', 202: '秋田', 203: '岩手', 204: '宮城', 205: '山形', 206: '福島', 301: '茨城', 302: '栃木', 303: '群馬', 304: '埼玉', 305: '東京', 306: '大島・新島',
    307: '三宅島・御蔵島', 308: '八丈島・青ヶ島', 309: '小笠原', 310: '千葉', 311: '神奈川', 312: '長野', 313: '山梨', 401: '静岡', 402: '愛知', 403: '岐阜', 404: '三重',
    501: '新潟', 502: '富山', 503: '石川', 504: '福井', 601: '滋賀', 602: '京都', 603: '大阪', 604: '兵庫', 605: '奈良', 606: '和歌山', 701: '岡山', 702: '広島',
    703: '島根', 704: '鳥取', 705: '山口', 711: '徳島', 712: '香川', 713: '愛媛', 714: '高知', 801: '福岡', 802: '大分', 803: '長崎', 804: '壱岐・対馬', 805: '佐賀',
    806: '熊本', 807: '宮崎', 808: '鹿児島', 809: '大隅・トカラ', 810: '奄美', 901: '沖縄本島', 902: '大東島', 903: '宮古島', 904: '八重山'}


def catalogue():
    """Every chart: its texts, how often to look for a new one (minutes) and its variants."""
    out = []

    def add(cid, group, name, what, page, every, variants):
        out.append({'id': cid, 'group': group, 'name': name, 'what': what, 'page': page, 'every': every, 'variants': variants})

    def file(key, label, url):
        return {'key': key, 'label': label, 'kind': 'file', 'url': url}

    def cycle(key, label, url, every, lag, valid=None, hold=24):
        return {'key': key, 'label': label, 'kind': 'cycle', 'url': url, 'every': every, 'lag': lag, 'valid': valid, 'hold': hold}

    def tiles(key, label, what, minutes=0):
        return {'key': key, 'label': label, 'kind': 'tiles', 'tiles': what, 'ahead': minutes}

    def nwp(cid, group, name, what, sheets, observed=False):
        kind = '#type=upper' if group == 'upper' else '#type=nwp'
        add(cid, group, name, what, BOSAI + 'numericmap/' + kind, 60,
            [cycle(sheet, label, f'{NWP}{sheet}_{{HH}}.pdf', 12, 3.4, 0 if observed else None) for sheet, label in sheets])

    page = BOSAI + 'weather_map/'
    add('surface', 'now', '地上天気図', '高・低気圧と前線の位置。実況と、24・48時間後の予想です。', page, 30,
        [{'key': k, 'label': label, 'kind': 'surface', 'index': i} for i, (k, label) in enumerate((('now', '実況'), ('ft24', '24時間予想'), ('ft48', '48時間予想')))])
    add('satellite', 'now', '気象衛星ひまわり', '赤外は濃淡が雲頂の温度を表し、最も明るい所が高層の雲か積乱雲、次に明るい所が中層の雲、暗い所が低層の雲です。可視は厚い雲ほど白く写ります（夜は写りません）。水蒸気は上空の湿りと乾きを見ます。', BOSAI + 'map.html#contents=himawari', 30,
        [tiles(k, label, f'sat/{band}') for k, label, band in (('b13', '赤外', 'B13/TBB'), ('b03', '可視', 'B03/ALBD'), ('b08', '水蒸気', 'B08/TBB'), ('rep', 'カラー', 'REP/ETC'), ('snd', '雲頂強調', 'SND/ETC'))])
    nowcast = 'の1時間後までの予想。色がなければ、対象の区域はありません。色の意味は元のページの凡例で確かめてください。'
    add('radar', 'now', 'レーダー 降水の強さ', '今の降水と、1時間後の予想です。色の意味は元のページの凡例で確かめてください。', BOSAI + 'nowc/', 30, [tiles('now', '実況', 'hrpns'), tiles('ft60', '60分後', 'hrpns', 60)])
    add('thunder', 'now', '雷ナウキャスト', '雷の激しさや可能性' + nowcast, BOSAI + 'nowc/#elements:thns', 30, [tiles('now', '実況', 'thns'), tiles('ft60', '60分後', 'thns', 60)])
    add('tornado', 'now', '竜巻発生確度ナウキャスト', '竜巻などの突風が起きる可能性' + nowcast, BOSAI + 'nowc/#elements:trns', 30, [tiles('now', '実況', 'trns'), tiles('ft60', '60分後', 'trns', 60)])
    omaad = 'https://www.data.jma.go.jp/omaad/aviation/jp/'
    add('cci', 'now', '積乱雲情報', '衛星で判定した積乱雲域（赤）、積雲が急に発達している域（緑）、上の雲に隠れて中・下層が分からない域（青緑）。', omaad + 'cci/', 30, [tiles('now', '実況', 'cbi')])
    add('fog', 'now', '霧プロダクト', '衛星で判定した霧域（橙）。上に雲があると、その下の霧は表示されません。', omaad + 'fog/', 30, [tiles('now', '実況', 'mfg')])
    add('profiler', 'now', 'ウィンドプロファイラ', '地上のレーダーで測った上空の風。矢羽根のそばの数字は「風向（真方位）/風速kt」です。', BOSAI + 'windprofiler/', 30,
        [{'key': f'{km}km', 'label': f'高度 約{km}km（{feet(round(km * 3280.84, -2))}）', 'kind': 'wind', 'level': str(km * 1000)} for km in range(1, 11)])
    maiji = DATA + 'awfo_maiji.html'
    planes, cuts = 'WANLF1', 'WANLC1'
    add('analysis-plane', 'now', '三十分大気解析 高度別', '観測と数値予報から作る、上空の風・気温・鉛直シアーの実況解析。', maiji, 20,
        [{'key': f'fl{h:02d}0', 'label': feet(h * 1000), 'kind': 'maiji', 'sheet': f'{planes}{h:02d}'} for h in range(5, 46, 2)])
    add('analysis-section', 'now', '三十分大気解析 断面', '航空路や経線に沿って縦に切った、上空の実況解析。', maiji, 20,
        [{'key': 'c' + k, 'label': label, 'kind': 'maiji', 'sheet': cuts + k} for k, label in SECTIONS.items()])

    add('sigmet', 'hazard', 'シグメット情報図', '発表中のシグメットの範囲。', DATA + 'awfo_sigmet.html', 20,
        [file(k.lower(), label, f'{DATA}pict/sigmet/{k}.png') for k, label in (('QGMA98', '福岡FIR全体'), ('QGOA98', '本州付近'), ('QGPA98', '南西諸島付近'))])
    add('fbjp', 'hazard', '国内悪天予想図 FBJP', '並以上の乱気流・着氷、雷電、山岳波、ジェット軸、0℃線。', DATA + 'awfo_fbjp.html', 30, [file('latest', '最新', DATA + 'pict/fbjp/fbjp.png')])
    add('fbjp112', 'hazard', '国内悪天12時間予想図 FBJP112〜412', 'ジェット軸と鉛直シアー、前線と湿り、着氷域と0℃線、雲量。', AIRINFO + 'awfo_fbjp112/awfo_fbjp112.html', 30,
        [cycle('latest', '12時間後', DATA + 'pict/nwp/fbjp112_{HH}.png', 3, 2.4, 12)])
    add('fxjp106', 'hazard', '国内航空路予想断面図 FXJP106・112', '石垣〜札幌の断面で見る風、鉛直シアー、気温、湿り、圏界面。上段が6時間後、下段が12時間後です。', AIRINFO + 'awfo_fxjp106/awfo_fxjp106.html', 30,
        [cycle('latest', '6・12時間後', DATA + 'pict/nwp/fxjp106_{HH}.png', 3, 2.4)])
    add('low', 'hazard', '下層悪天予想図', '地上〜FL150の降水、視程、雲底・雲頂、乱気流、発雷、0℃線。', DATA + 'awfo_low-level_sigwx.html', 30,
        [cycle(f'{a}{o:02d}', f'{label} {o}時間後', f'{DATA}pict/low-level_sigwx/{a}{o:02d}.png', 3, 1.2, o, 4) for a, label in AREAS.items() for o in (3, 6, 9)])
    add('low-detail', 'hazard', '下層悪天予想図（詳細版）', '府県ほどの範囲ごとの、下層の風、雲、視程、発雷の1時間ごとの予想。', DATA + 'awfo_low-level_detailed-sigwx.html', 30,
        [file(f'fig{n}', label, f'{DATA}pict/low-level_sigwx_p/Lsigp_Fig{n}.png') for n, label in DETAILED.items()])
    add('ash', 'hazard', '火山灰情報（東京VAAC）', '火山灰の拡散予測と実況のうち、最も新しいもの。日本以外の火山のこともあります。新しい噴火がなければ、古い図のままです。', VAAC + 'vaac_listj.html', 30,
        [{'key': k, 'label': label, 'kind': 'ash', 'sheet': s} for k, label, s in (('vag', '拡散予測図', 'VAG'), ('vagi', '実況図', 'VAGI'), ('vagfn', '狭域拡散予測図', 'VAGFN'))])

    airport = lambda code: f"{PLACES[code]['name']}（{code}）"
    comment = DATA + 'awfo_comment.html'
    add('commentary', 'aerodrome', '飛行場気象解説情報', '気象台による留意事項と、時系列の風・ウインドシアー・視程・シーリング。', comment, 30,
        [file(c, airport(c), f'{DATA}pict/comment/ADJH01_{c}.png') for c in with_jma('comment')])
    for cid, name, sheet, what in (('sequence-1', '飛行場時系列予報', 'QMCD98', '空港の予報を1時間ごとに並べた表（前半）。'), ('sequence-2', '飛行場時系列情報', 'QMCJ98', '空港の予報を3時間ごとに並べた表（後半）。')):
        add(cid, 'aerodrome', name, what + '風、横風成分、視程、シーリング、天気。', DATA + 'awfo_taf.html', 30, [file(c, airport(c), f'{DATA}pict/taf/{sheet}_{c}.png') for c in with_jma('table')])
    parts = ('北海道', '東北', '関東・中部', '近畿・中国・四国', '九州 Part1', '九州 Part2', '沖縄')
    add('digest', 'aerodrome', '全国航空気象解説報', '全国の飛行場のカテゴリー予想と地域別の解説、福岡FIRと国内空域の解説。', DATA + 'awfo_ajpn_cmnt_aerodrome.html', 30,
        [file('category', '飛行場 カテゴリー予想', DATA + 'pict/ajpn_cmnt/qyya86-0.png'), *(file(f'area{i}', '飛行場 ' + p, f'{DATA}pict/ajpn_cmnt/qyya87-{i}.png') for i, p in enumerate(parts)),
         file('fir', '福岡FIR', DATA + 'pict/ajpn_cmnt/qyya83.png'), file('domestic', '国内空域', DATA + 'pict/ajpn_cmnt/qyya82.png')])

    daily = lambda sheet, label: {'key': sheet, 'label': label, 'kind': 'file', 'url': f'{NWP}{sheet}_12.pdf', 'daily': True}
    nwp('asia-upper', 'upper', 'アジアの高層天気図', '気圧の谷、寒気、ジェット気流、湿りと前線帯。', [('aupq35', '500・300hPa AUPQ35'), ('aupq78', '850・700hPa AUPQ78')], True)
    nwp('wide-upper', 'upper', '広域の高層天気図', '国際線や広い範囲の上空の風と気温。', [('aupa20', 'アジア太平洋 200hPa AUPA20'), ('aupa25', 'アジア太平洋 250hPa AUPA25'), ('aupn30', '北太平洋 300hPa AUPN30')], True)
    nwp('far-east', 'upper', '極東の高層解析図 AXFE578', '850hPaの気温・風、700hPaの上昇流、500hPaの高度・渦度。', [('axfe578', '最新')], True)
    nwp('meridian', 'upper', '高層断面図 AXJP130・140', '東経130度と140度に沿った、風・気温・露点の断面。', [('axjp140', '東経130・140度')], True)
    add('hemisphere', 'upper', '北半球500hPa・アジア地上解析', '大きな流れの蛇行と、アジアの地上気圧・850hPa気温。1日1回です。', BOSAI + 'numericmap/#type=upper', 60,
        [daily('auxn50', '北半球 500hPa AUXN50'), daily('feas50', 'アジア 地上・500hPa FEAS50')])

    nwp('temperature', 'forecast', '極東の気温・湿り・上昇流 FXFE57', '500hPaの気温、700hPaの湿数と上昇流、850hPaの気温と風。', [('fxfe5782', '12・24時間後'), ('fxfe5784', '36・48時間後'), ('fxfe577', '72時間後')])
    nwp('pressure', 'forecast', '極東の地上気圧・降水量 FXFE50', '地上気圧・風・降水量と、500hPaの高度・渦度。', [('fxfe502', '12・24時間後'), ('fxfe504', '36・48時間後'), ('fxfe507', '72時間後')])
    nwp('theta-e', 'forecast', '日本の850hPa相当温位・風 FXJP854', '大雨や雷につながる、暖かく湿った空気の流れ込み。', [('fxjp854', '12〜48時間後')])
    nwp('wide-forecast', 'forecast', 'アジア太平洋の上空予想 FUPA', '24時間後の高度・気温・風。', [(f'fupa{p}2', f'{p}0hPa') for p in (25, 30, 40, 50)])
    add('asia-forecast', 'forecast', 'アジアの地上・500hPa予想 FEAS', '地上気圧・850hPa気温と、500hPaの高度・渦度。11日先まで、1日1回です。', BOSAI + 'numericmap/#type=nwp', 60,
        [daily(f'feas5{n:02d}', f'{h}時間後（{h // 24}日後）') for n, h in ((2, 24), (4, 48), (7, 72), (9, 96), (12, 120), (14, 144), (16, 168), (19, 192), (21, 216), (24, 240), (26, 264))])
    add('short-range', 'forecast', '短期予報解説資料', '気象庁の予報官による、実況の着目点と予想の根拠。画像は1ページ目です。続きは元の図で読めます。', 'https://www.data.jma.go.jp/yoho/data/jishin/kaisetsu_tanki_latest.pdf', 60,
        [file('latest', '最新', 'https://www.data.jma.go.jp/yoho/data/jishin/kaisetsu_tanki_latest.pdf')])

    add('week', 'week', '週間予報の図', '1週間の気圧配置の傾向と、予想のばらつき。', BOSAI + 'numericmap/#type=nwp', 60,
        [file(k, label, f'{NWP}{k}.png') for k, label in (('fefe19', '週間アンサンブル予想図 FEFE19'), ('fzcx50', '週間予報支援図（アンサンブル） FZCX50'), ('fxxn519', '週間予報支援図 FXXN519'))])
    return out



def fetch(url, modified=None):
    """(bytes, Last-Modified text), or None when the file has not changed since."""
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, **({'If-Modified-Since': modified} if modified else {})})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            raw, stamp = response.read(LIMIT + 1), response.headers.get('Last-Modified') or ''
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None
        raise
    if len(raw) > LIMIT:
        raise ValueError('chart too large')
    return raw, stamp


def utc(text):
    return dt.datetime.strptime(text, '%Y%m%d%H%M%S').replace(tzinfo=dt.timezone.utc).timestamp()


def epoch(stamp):
    return email.utils.parsedate_to_datetime(stamp).timestamp() if stamp else None


def barb(x, y, u, v, size=34):
    """A wind barb (kt) with its shaft to the wind and the feathers on the left of the flow, as in the northern hemisphere."""
    speed = math.hypot(u, v) * 3600 / 1852
    left, out = 5 * round(speed / 5), []
    if left < 5:
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="none" stroke="#0d2233" stroke-width="2"/>'
    sx, sy = -u / math.hypot(u, v), v / math.hypot(u, v)
    fx, fy = -sy, sx
    at = lambda along, side: f'{x + sx * along + fx * side:.1f},{y + sy * along + fy * side:.1f}'
    place = size
    out.append(f'M{at(0, 0)}L{at(size, 0)}')
    while left >= 50:
        out.append(f'M{at(place, 0)}L{at(place - 2, 13)}L{at(place - 7, 0)}Z')
        left, place = left - 50, place - 9
    if left < 10 and place == size:
        place -= 6
    while left > 0:
        reach = 13 if left >= 10 else 7
        out.append(f'M{at(place, 0)}L{at(place + reach * .35, reach)}')
        left, place = left - 10, place - 6
    return f'<path d="{"".join(out)}" fill="#0d2233" stroke="#0d2233" stroke-width="2.2"/><circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="#0d2233"/>'


class NoIssue(ValueError):
    """The provider still holds an earlier issue: normal at night for charts drawn only by day."""


class Atlas:
    def __init__(self, folder, get=fetch):
        self.folder, self.get, self.lock = Path(folder), get, threading.Lock()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.catalogue = catalogue()
        self.variants = {f"{c['id']}-{v['key']}": (c, v) for c in self.catalogue for v in c['variants']}
        try:
            stored = json.loads((self.folder / 'index.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            stored = {}
        self.state = {k: s for k, s in stored.items() if k in self.variants}
        for path in self.folder.iterdir():  # a chart that left the catalogue, or a file cut off by a restart
            if path.name != 'index.json' and path.stem not in self.state:
                path.unlink()
        self.lists, self.background = {}, {}

    # what the screen reads

    def overview(self):
        with self.lock:
            state = {k: dict(s) for k, s in self.state.items()}
        items = []
        for c in self.catalogue:
            variants = []
            for v in c['variants']:
                key = f"{c['id']}-{v['key']}"
                s = state.get(key, {})
                variants.append({'id': key, 'label': v['label'], **{k: s.get(k) for k in ('url', 'base', 'valid', 'modified_at', 'fetched', 'checked', 'error', 'note')}})
            first = c['variants'][0]
            edited = first['kind'] in ('tiles', 'wind')
            credit = '出典：気象庁ホームページ' if not edited else '気象庁ホームページの画像に海岸線を重ねて作成' if first.get('tiles', '').startswith('sat/') else '気象庁ホームページのデータを地図に重ねて作成。背景：国土地理院 淡色地図'
            items.append({**{k: c[k] for k in ('id', 'group', 'name', 'what', 'page')}, 'edited': edited, 'credit': credit, 'variants': variants})
        return {'groups': GROUPS, 'items': items, 'total': len(self.variants), 'ready': sum(bool(s.get('fetched')) for s in state.values())}

    def file(self, name):
        m = re.fullmatch(r'([A-Za-z0-9-]+)\.(png|jpg)', name)
        target = self.folder / name
        return target if m and m[1] in self.variants and target.is_file() else None

    # fetching

    def listing(self, url):
        """A list of times shared by many charts, kept for five minutes."""
        found = self.lists.get(url)
        if not found or time.time() - found[0] > 300:
            found = self.lists[url] = (time.time(), self.get(url)[0])
        return found[1]

    def tile(self, url):
        """Background map and coastline tiles do not change, so they are asked for once."""
        if not url.startswith(FIXED):
            return self.get(url)[0]
        if url not in self.background:
            self.background[url] = self.get(url)[0]
        return self.background[url]

    def candidates(self, v, now):
        """[(url, base, valid, hours the file stays this issue)], best first. No hours: the address itself names the issue or there is no schedule."""
        kind = v['kind']
        if kind == 'cycle':
            found = charts.issues(lambda b, o: v['url'].replace('{HH}', charts.hour(b)), now, v['every'], v['lag'] * H, [0], now)
            return [(url, b, None if v['valid'] is None else b + v['valid'] * H, v['hold']) for url, b, _ in found[:4]]
        if kind == 'maiji':
            newest = max(re.findall(r'ImageInfo\("(\d{14})"', self.listing(DATA + 'conf/list_maiji.js').decode('utf-8', 'replace')))
            return [(f"{DATA}pict/maiji/{v['sheet']}_RJTD_{newest}.PNG", utc(newest), utc(newest), None)]
        if kind == 'surface':
            url, base, valid = charts.surface_map(now, now, lambda u: (self.listing(u), None))[v['index']]
            return [(url, base, valid, None)]
        if kind == 'ash':
            page = self.listing(VAAC + 'vaac_list.html').decode('utf-8', 'replace')
            path = re.search(rf"'({v['sheet']}/\d{{4}}/)html/([\w-]+)\.html'", page)
            if not path:
                raise ValueError('no ash chart in the list')
            row = page[:path.start()].rsplit('<tr', 1)[1]
            volcano = re.search(r'UTC[^<]*</td>\s*<td[^>]*>([^<]{1,40})</td>', row)
            when = re.search(r'(\d{4})/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d)', row)
            v['note'] = volcano and volcano[1].strip()
            sheet = '_01' if v['sheet'] == 'VAGFN' else ''
            return [(f'{VAAC}{path[1]}Images/{path[2]}{sheet}.png', utc(''.join(when.groups())) if when else None, None, None)]
        return [(v['url'], None, None, None)]

    def draw(self, v, target):
        """Maps made here from JMA's tiles or observations: (source address, time shown)."""
        if v['kind'] == 'wind':
            root = BOSAI + 'windprofiler/'
            data, stations = json.loads(self.listing(root + 'data/japan.json')), json.loads(self.listing(root + 'const/station.json'))
            stamp = max(data)
            svg, _ = mapsvg.route_map(EMPTY, *SIZE, [('image/png', mapsvg.GSI)], self.tile, (4, 6), box=JAPAN_BOX)
            view, marks = mapsvg.View(JAPAN_BOX, *SIZE, (4, 6)), []
            for code, levels in sorted(data[stamp].items()):
                wind, place = levels.get(v['level']), stations.get(code)
                if wind and place:
                    x, y = view.xy(place['lat'], place['lon'])
                    toward = math.degrees(math.atan2(-wind['u'], -wind['v'])) % 360
                    knots = math.hypot(wind['u'], wind['v']) * 3600 / 1852
                    marks.append(barb(x, y, wind['u'], wind['v']) + mapsvg.tag(x, y + (-12 if wind['v'] > 0 else 24), f'{round(toward) or 360:03d}/{knots:.0f}', 12))
            mapsvg.to_png(svg.replace('</svg>', ''.join(marks) + '</svg>'), target)
            return root + 'data/japan.json', utc(stamp), None if marks else 'この高度の観測はありません'
        what, extra = v['tiles'], v['ahead'] * MINUTE
        base_map = [('image/png', mapsvg.GSI)]
        if what.startswith('sat/'):
            root, mime, pattern, base_map = BOSAI + 'himawari/data/satimg/', 'image/jpeg', f'{{b}}/jp/{{v}}/{what[4:]}/{{{{z}}}}/{{{{x}}}}/{{{{y}}}}.jpg', []
            times = root + 'targetTimes_jp.json'
        elif what in ('cbi', 'mfg'):
            root, mime = SATPROD, 'image/png'
            pattern = f"{{b}}/JP/{{v}}/{'CCI/CCI' if what == 'cbi' else 'FOG/FGNM'}/{{{{z}}}}/{{{{x}}}}/{{{{y}}}}.png"
            times = f'{root}targetTimes_{what}_jp.json'
        else:
            root, mime, pattern = BOSAI + 'jmatile/data/nowc/', 'image/png', f'{{b}}/none/{{v}}/surf/{what}/{{{{z}}}}/{{{{x}}}}/{{{{y}}}}.png'
            times = root + ('targetTimes_N3.json' if what != 'hrpns' else 'targetTimes_N2.json' if extra else 'targetTimes_N1.json')
        rows = [t for t in json.loads(self.listing(times)) if what in t.get('elements', [what]) and utc(t['validtime']) - utc(t['basetime']) == extra]
        if not rows:
            raise ValueError('no such time in the list')
        newest = max(rows, key=lambda t: t['validtime'])
        template = root + pattern.format(b=newest['basetime'], v=newest['validtime'])
        svg, used = mapsvg.route_map(EMPTY, *SIZE, base_map + [(mime, template)] + ([] if base_map else [('image/png', COAST)]), self.tile, (4, 6), dark=not base_map, box=JAPAN_BOX)
        if template not in used:
            raise ValueError('no tiles')
        mapsvg.to_png(svg, target)
        return times, utc(newest['validtime']), None

    def refresh(self, key, now=None):
        """Look for a newer copy of one chart. Whatever goes wrong, the last good picture stays."""
        now = now or time.time()
        c, v = self.variants[key]
        old = self.state.get(key, {})
        s, fresh = {**old, 'checked': now, 'next': now + c['every'] * MINUTE, 'error': None}, self.folder / f'new-{key}.png'
        lost = False
        try:
            if v['kind'] in ('tiles', 'wind'):
                url, shown, note = self.draw(v, fresh)
                s.update(url=c['page'], base=None, valid=shown, modified_at=None, note=note)
            else:
                self.download(v, old, s, fresh, now)
            if fresh.exists():
                self.publish(key, fresh)
                s['fetched'] = now
        except urllib.error.HTTPError as exc:
            s['error'] = '提供元にまだ図がありません' if exc.code == 404 else f'提供元のエラー（{exc.code}）'
        except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
            lost = isinstance(exc, OSError)
            s['error'] = '新しい発表がまだありません' if isinstance(exc, NoIssue) else '提供元につながりません' if lost else '図を読み取れません'
        finally:
            fresh.unlink(missing_ok=True)
        if s['error']:
            logging.warning('atlas %s: %s', key, s['error'])
        with self.lock:
            self.state[key] = s
            part = self.folder / 'index.part'
            part.write_text(json.dumps(self.state, ensure_ascii=False), encoding='utf-8')
            os.replace(part, self.folder / 'index.json')
        return not lost

    def download(self, v, old, s, fresh, now):
        seen, missing = {}, None
        have = (self.folder / f'{fresh.stem[4:]}.png').exists()
        for url, base, valid, hold in self.candidates(v, now):
            same = have and url == old.get('url')
            if hold is None and same and base is not None:
                return  # the address carries the time, so the file cannot have changed
            if url not in seen:
                try:
                    # Another file that has not changed since its issue time is still the earlier issue: no need to send it.
                    seen[url] = self.get(url, old.get('stamp') if same else email.utils.formatdate(base, usegmt=True) if hold else None)
                except urllib.error.HTTPError as exc:
                    if exc.code != 404:
                        raise
                    seen[url], missing = False, exc
            if seen[url] is False or seen[url] is None and not same:
                continue
            raw, stamp = seen[url] or (None, old.get('stamp'))
            changed = epoch(stamp)
            if hold and not (changed and base <= changed < base + hold * H):
                continue  # the file still holds an earlier issue
            if v.get('daily') and changed:
                base = charts.floor(changed - 12 * H, 24) + 12 * H
            if raw:
                charts.to_png(raw, fresh)
            s.update(url=url, stamp=stamp, base=base, valid=valid, modified_at=changed, note=v.get('note'))
            return
        raise missing or NoIssue('no current issue')

    def publish(self, key, fresh):
        thumb = self.folder / f'new-{key}.jpg'
        try:
            done = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-threads', '1', '-i', str(fresh), '-vf', "scale='min(640,iw)':-2:flags=area,format=yuvj420p", '-frames:v', '1', '-q:v', '5', str(thumb)],
                                  capture_output=True, timeout=60)
            if done.returncode:
                raise ValueError('picture cannot be read')
            os.replace(thumb, self.folder / f'{key}.jpg')
            os.replace(fresh, self.folder / f'{key}.png')
        finally:
            thumb.unlink(missing_ok=True)

    def due(self, now):
        """Maps made of some forty tiles take longest, so they come after everything else."""
        return sorted((k for k in self.variants if self.state.get(k, {}).get('next', 0) <= now), key=lambda k: self.variants[k][1]['kind'] == 'tiles')

    def loop(self, stop):
        while not stop.is_set():
            try:
                lost = 0
                for key in self.due(time.time()):
                    lost = 0 if self.refresh(key) else lost + 1
                    if stop.wait(PAUSE):
                        return
                    if lost == 5:  # the network is down: do not work through the whole list
                        stop.wait(300)
                        break
            except Exception:
                logging.exception('atlas loop')
            stop.wait(30)
