"""How wind and speed are written everywhere: directions with three digits, every speed in knots."""
import re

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
    """The words of an AI, in a text or inside lists and dictionaries: speeds in knots, and 最低 for the lowest condition, never 最悪."""
    if isinstance(value, str):
        return in_knots(value).replace('最悪', '最低')
    if isinstance(value, list):
        return [house_style(v) for v in value]
    return {k: house_style(v) for k, v in value.items()} if isinstance(value, dict) else value
