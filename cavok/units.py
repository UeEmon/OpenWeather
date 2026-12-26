"""How figures are written everywhere: wind directions with three digits, every speed in knots, distances of the route in nautical miles, altitudes in feet or as flight levels."""
import re

from .geo import KM_PER_NM

KT_PER_MS, KT_PER_KMH, KT_PER_MPH = 3600 / 1852, 1 / 1.852, 1.609344 / 1.852
NUMBER = r'\d+(?:[.．]\d+)?'
RANGE = rf'(?P<{{0}}low>{NUMBER})(?:(?P<{{0}}to> ?(?:〜|～|から|-|~) ?)(?P<{{0}}high>{NUMBER}))?'
METRES = (rf"{RANGE.format('a')} ?(?:[mｍ] ?[/／] ?[sｓ]|MPS|メートル毎秒)(?![A-Za-z0-9²^])"
          rf"|(?:毎秒|秒速) ?{RANGE.format('b')} ?(?:メートル|[mｍ](?![A-Za-z]))"
          rf"|(?<=風速){RANGE.format('c')} ?(?:メートル|[mｍ](?![A-Za-z/／]))")
KILOMETRES = (rf"{RANGE.format('d')} ?(?:(?:km|ｋｍ|㎞) ?[/／] ?[hｈ]|KMH|(?:キロ(?:メートル)?|km)毎時)(?![A-Za-z0-9])"
              rf"|(?:毎時|時速) ?(?P<about>約|およそ)?{RANGE.format('e')} ?(?:キロ(?:メートル)?|km|ｋｍ|㎞)(?![A-Za-z/／])")
MILES = rf"{RANGE.format('f')} ?(?:mph|MPH)(?![A-Za-z])"
FACTORS = {'a': KT_PER_MS, 'b': KT_PER_MS, 'c': KT_PER_MS, 'd': KT_PER_KMH, 'e': KT_PER_KMH, 'f': KT_PER_MPH}
KNOTS = r'\d+(?:\.\d+)? ?(?:kt|KT|ノット)'
SPEED = re.compile(rf'(?<![\d.])(?:{METRES}|{KILOMETRES}|{MILES})(?! ?(?:=|＝|は ?約?{NUMBER} ?(?:kt|KT|ノット)))')
TWICE = re.compile(rf'(?P<kept>{KNOTS}) ?[（(](?:約|およそ)?{KNOTS}[）)]')

TRANSITION_FT = 14000  # in Japan QNH is set below this height above sea level (feet), and QNE from it on (flight levels)
FEET = re.compile(r'(?<![\d.,/])(\d{1,3}(?:,\d{3})+|\d+)(?: ?(?:ft|フィート))?(?:( ?(?:〜|～|から|-|~) ?約?)(\d{1,3}(?:,\d{3})+|\d+))? ?(?:ft|フィート)(?![A-Za-z]| ?(?:高|低|上|下|厚|ずつ|の(?:差|厚)|(?:高度を)?変))')
FLIGHT_LEVEL = re.compile(r'(?<![A-Za-z])(?:FL|フライトレベル) ?(\d{2,3})(?![\d,.])(?:( ?(?:/|〜|～|から|-|~) ?)(\d{3})(?! ?[\d,.A-Za-z°度℃%％ノフメキヘ]))?')
ABOVE_GROUND = re.compile(r'(?:雲底|雲高|シーリング|対地|地上高|AGL|厚さ|FEW|SCT|BKN|OVC|VV)[^。、]{0,12}$')
ALTIMETRY = re.compile(r'QNH|QNE|高度計|[転遷移]移高度|航空法|施行規則|第[\d一二三四五六七八九十百]+条')


def feet(ft):
    """An altitude above sea level: 9,500ft, or FL240 from 14,000 ft on."""
    return f'FL{round(ft / 100):03d}' if ft >= TRANSITION_FT else f'{round(ft):,}ft'


def by_altimeter(text):
    """24,000ft as FL240 and FL090 as 9,000ft. A height above the ground (cloud base), a difference, and a text about the rule itself stay."""
    def level(m):
        low, high = (int(v.replace(',', '')) if v else 0 for v in m.group(1, 3))
        if max(low, high) < TRANSITION_FT or ABOVE_GROUND.search(m.string[:m.start()]):
            return m[0]
        return feet(low) + (m[2] + feet(high) if high else '')

    def height(m):
        if int(m[1]) * 100 >= TRANSITION_FT:
            return m[0]
        return feet(int(m[1]) * 100) + (('〜' if '/' in m[2] else m[2]) + feet(int(m[3]) * 100) if m[3] else '')
    return ''.join(s if ALTIMETRY.search(s) else FLIGHT_LEVEL.sub(height, FEET.sub(level, s)) for s in re.split('(?<=[。\n])', text))


def miles(km, step=1):
    """A distance of the route as 1,080NM, to the nearest step."""
    return f'{step * round(km / KM_PER_NM / step):,}NM'


DISTANCE = re.compile(r'(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?: ?(?:km|ｋｍ|㎞|キロ(?:メートル)?))?(?:( ?(?:〜|～|から|-|~) ?約?)(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?))? ?(?:km|ｋｍ|㎞|キロ(?:メートル)?)(?![A-Za-z0-9²/／]| ?(?:毎時|四方|メッシュ|格子|以上|以下|未満|(?:ほど)?離れた最寄り|(?:前後|程度)?の(?:視程|見通し|高さ|高度)))')
ON_ROUTE = re.compile(r'(?:(?:経路|航路|ルート|出発地|到着地|離陸地|目的地)(?:上|付近|の空港)?(?:から|に沿)|(?:経路|航路|ルート)(?:上)?の(?:[東西南北左右]|両側|中心|周囲|周辺|全長|距離|長さ)|飛行距離|全長)[^。、\n]{0,16}$|(?:経路|航路|ルート)の?(?:約|およそ)?$')
OTHER = re.compile(r'(?:視程|見通し|間隔|高度|高さ|厚さ|格子|幅|最寄り|近くの空港)[^。、\n]{0,16}$')
MILES_TWICE = re.compile(r'(?P<kept>\d[\d,]*NM) ?[（(](?:約|およそ)?\d[\d,]*NM[）)]')


def in_miles(text):
    """Distances along the route or from it in km as NM. Every other distance, such as the visibility of a TAF, stays."""
    def swap(m):
        before = m.string[:m.start()]
        if not ON_ROUTE.search(before) or OTHER.search(before):
            return m[0]
        value = lambda v: float(v.replace(',', '')) / KM_PER_NM
        show = lambda v: f'{10 * round(value(v) / 10) if value(v) >= 50 else max(1, round(value(v))):,}'
        return show(m[1]) + (m[2] + show(m[3]) if m[3] else '') + 'NM'
    changed = ''.join(s if ALTIMETRY.search(s) else DISTANCE.sub(swap, s) for s in re.split('(?<=[。\n])', text))
    return text if changed == text else MILES_TWICE.sub(lambda m: m['kept'], changed)


def bearing(degrees):
    """Three digits, and north is 360, never 000."""
    return f'{round(degrees) % 360 or 360:03d}°'


def in_knots(text):
    """Speeds in m/s, km/h and mph as knots; '49kt（25m/s）' keeps the knots only. Heights, distances and rain (mm/h) stay."""
    def swap(match):
        kind = next(k for k in FACTORS if match[k + 'low'])
        low, to, high = (match[kind + n] for n in ('low', 'to', 'high'))
        knots = lambda v: str(round(float(v.replace('．', '.')) * FACTORS[kind]))
        return (match['about'] or '') + knots(low) + (to + knots(high) if high else '') + 'kt'
    changed = SPEED.sub(swap, text)
    return text if changed == text else TWICE.sub(lambda m: m['kept'], changed)


def house_style(value):
    """The words of an AI, in a text or inside lists and dictionaries: speeds in knots, distances of the route in NM, altitudes by the altimeter setting, and 最低 for the lowest condition, never 最悪."""
    if isinstance(value, str):
        return by_altimeter(in_miles(in_knots(value))).replace('最悪', '最低')
    if isinstance(value, list):
        return [house_style(v) for v in value]
    return {k: house_style(v) for k, v in value.items()} if isinstance(value, dict) else value
