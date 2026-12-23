"""How wind is written everywhere: directions with three digits, speeds in knots."""
import re

KT_PER_MS = 3600 / 1852
NUMBER = r'\d+(?:[.．]\d+)?'
RANGE = rf'(?P<{{0}}low>{NUMBER})(?:(?P<{{0}}to> ?(?:〜|～|から|-|~) ?)(?P<{{0}}high>{NUMBER}))?'
METRES = (rf"{RANGE.format('a')} ?(?:[mｍ] ?[/／] ?[sｓ]|MPS|メートル毎秒)(?![A-Za-z0-9²^])"
          rf"|(?:毎秒|秒速) ?{RANGE.format('b')} ?(?:メートル|[mｍ](?![A-Za-z]))"
          rf"|(?<=風速){RANGE.format('c')} ?(?:メートル|[mｍ](?![A-Za-z/／]))")
KNOTS = r'\d+(?:\.\d+)? ?(?:kt|KT|ノット)'
SPEED = re.compile(rf'(?<![\d.])(?:{METRES})(?! ?(?:=|＝|は ?約?{NUMBER} ?(?:kt|KT|ノット)))')
TWICE = re.compile(rf'(?P<kept>{KNOTS}) ?[（(](?:約|およそ)?{KNOTS}[）)]')


def bearing(degrees):
    """Three digits, and north is 360, never 000."""
    return f'{round(degrees) % 360 or 360:03d}°'


def in_knots(text):
    """Wind speeds in metres per second as knots; '49kt（25m/s）' keeps the knots only. Heights and distances in metres stay."""
    def swap(match):
        low, to, high = next(v for v in ([match[k + n] for n in ('low', 'to', 'high')] for k in 'abc') if v[0])
        knots = lambda v: str(round(float(v.replace('．', '.')) * KT_PER_MS))
        return knots(low) + (to + knots(high) if high else '') + 'kt'
    changed = SPEED.sub(swap, text)
    return text if changed == text else TWICE.sub(lambda m: m['kept'], changed)


def all_in_knots(value):
    """The same for every text inside lists and dictionaries."""
    if isinstance(value, str):
        return in_knots(value)
    if isinstance(value, list):
        return [all_in_knots(v) for v in value]
    return {k: all_in_knots(v) for k, v in value.items()} if isinstance(value, dict) else value
