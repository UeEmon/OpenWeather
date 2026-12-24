"""Where a flight can start and end: aerodromes, heliports and, for a helicopter, any point the operator names.

places.json holds the aerodromes (four-letter ICAO codes) and the heliports of
the ministry's lists (their positions come from the GSI address search, so they
are approximate). Heliports without an ICAO code get a letter and their
number in that list, so a code of four letters always means an ICAO code.
"""
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

from . import geo

PLACES = json.loads((Path(__file__).parent / 'places.json').read_text(encoding='utf-8'))
# How the names that a voice may read in another way are read.
NAME_READINGS = dict(zip(*[iter('''
紋別 モンベツ 女満別 メマンベツ 中標津 ナカシベツ 丘珠 オカダマ 新千歳 シンチトセ 千歳 チトセ 奥尻 オクシリ 鹿部 シカベ
大湊 オオミナト 三沢 ミサワ 八戸 ハチノヘ 大館能代 オオダテノシロ 花巻 ハナマキ 霞目 カスミノメ
百里 ヒャクリ 霞ヶ浦 カスミガウラ 竜ヶ崎 リュウガサキ 入間 イルマ 下総 シモフサ 調布 チョウフ 木更津 キサラヅ 厚木 アツギ
新島 ニイジマ 神津島 コウヅシマ 三宅島 ミヤケジマ 硫黄島 イオウトウ 南鳥島 ミナミトリシマ
静浜 シズハマ 小牧 コマキ 明野 アケノ 伊丹 イタミ 八尾 ヤオ 但馬 タジマ 南紀白浜 ナンキシラハマ
隠岐 オキ 米子 ヨナゴ 美保 ミホ 出雲 イズモ 石見 イワミ 岡南 コウナン 岩国 イワクニ 防府 ホウフ 小月 オヅキ
芦屋 アシヤ 築城 ツイキ 目達原 メタバル 新田原 ニュウタバル 鹿屋 カノヤ 壱岐 イキ 対馬 ツシマ 小値賀 オヂカ 上五島 カミゴトウ 福江 フクエ 天草 アマクサ
種子島 タネガシマ 屋久島 ヤクシマ 奄美 アマミ 喜界 キカイ 徳之島 トクノシマ 沖永良部 オキノエラブ 与論 ヨロン
伊江島 イエジマ 粟国 アグニ 久米島 クメジマ 嘉手納 カデナ 普天間 フテンマ 慶良間 ケラマ 北大東 キタダイトウ 南大東 ミナミダイトウ 下地島 シモジシマ 多良間 タラマ 与那国 ヨナグニ 波照間 ハテルマ
'''.split())] * 2))
STATIONS = {code: p['name'] for code, p in PLACES.items() if code.isalpha()}  # those that can have a METAR or TAF
KINDS = {'civil': '民間空港', 'military': '自衛隊・米軍の飛行場', 'general': '小型機の飛行場', 'public': '公共用ヘリポート', 'private': '非公共用ヘリポート'}
HELIPORTS = {'public', 'private'}
SITES = {'departure': 'S001', 'arrival': 'S002', 'alternate': 'S003'}  # a point named by the operator has no code of its own
JAPAN = (20.0, 122.0, 46.5, 154.5)  # south, west, north, east
NEAR_KM = 100
GSI_SEARCH = 'https://msearch.gsi.go.jp/address-search/AddressSearch?q='


def with_jma(product):
    """Aerodromes for which JMA publishes this product: comment, table or climate."""
    return [code for code, p in PLACES.items() if product in p['jma']]


def is_icao(code):
    return code.isalpha()


def label(code, name):
    return f'{name} {code}' if is_icao(code) else name


def site(value):
    """{name, lat, lon} of a landing site given by the operator, or ValueError in words for the screen."""
    name = re.sub(r'\s+', ' ', str(value.get('name') or '')).strip()[:30]
    try:
        lat, lon = float(value['lat']), float(value['lon'])
    except (KeyError, TypeError, ValueError):
        raise ValueError('場外の地点は、緯度と経度を入れてください。') from None
    if not (JAPAN[0] <= lat <= JAPAN[2] and JAPAN[1] <= lon <= JAPAN[3]):
        raise ValueError('場外の地点が日本の範囲の外です。緯度と経度の順番を確かめてください。')
    return {'name': name or f'場外（{lat:.3f}, {lon:.3f}）', 'lat': round(lat, 5), 'lon': round(lon, 5)}


def nearest(lat, lon, codes, limit_km=NEAR_KM):
    """(code, km) of the closest of these aerodromes, or None beyond the limit."""
    found = min(((geo.distance_km((lat, lon), (PLACES[c]['lat'], PLACES[c]['lon'])), c) for c in codes if c in PLACES), default=None)
    return (found[1], round(found[0])) if found and found[0] <= limit_km else None


def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'CAVOK/2.0'})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read(1 << 20)


def search(words, get=fetch):
    """Up to eight points in Japan that match an address or a place name, from the address search of GSI Maps."""
    found = json.loads(get(GSI_SEARCH + urllib.parse.quote(words)))
    out = []
    for item in found if isinstance(found, list) else []:
        lon, lat = item['geometry']['coordinates'][:2]
        place = {'name': str(item['properties']['title'])[:60], 'lat': lat, 'lon': lon}
        if place not in out:  # the same facility is often in two of GSI's lists
            out.append(place)
    out.sort(key=lambda place: words not in place['name'])  # GSI puts parts of the words (the town) before the facility itself
    return out[:8]
