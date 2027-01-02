"""Compare what an AI wrote with the collected data, by rules and without another AI.

Two strengths. A sentence is wrong when it says a value of an airport, a pressure centre or the flight itself, for which
the data holds every value there is, and the value is another one. A sentence is unsure when its value is in no data at
all; it may have been read from a chart. What is wrong is given back to the AI with the right value, and taken out when
it is still there afterwards. Nothing is called wrong only because this module cannot tell what it speaks of.
"""
import datetime as dt
import json
import re

from . import surface, taf, waters
from .places import STATIONS

SENTENCE = re.compile(r'[^。\n]*(?:。(?:[ \u3000]*\[[^\]\n]*\])*|\n+|$)')  # with the ids an answer puts behind it
COMPASS = '|'.join(sorted(surface.COMPASS, key=len, reverse=True))
AREAS = re.compile('|'.join(sorted({n for n, _ in waters.AREAS} | {'日本海北部', '日本海中部', '日本海西部'}, key=len, reverse=True)))
NUM = r'\d+(?:,\d{3})*(?:\.\d+)?'
RANGE = rf'(?P<low>{NUM})(?: ?(?:〜|～|から|-|~) ?(?P<high>-?{NUM}))?'
KNOTS = re.compile(rf'(?<![\d.,]){RANGE} ?(?:kt|ノット)')
CELSIUS = re.compile(r'(?P<sign>-|−|－|マイナス|氷点下)?(?P<low>\d+(?:\.\d+)?) ?(?:℃|°C)')
METRES = re.compile(rf'視程[^。、\d]{{0,12}}(?P<low>{NUM}) ?(?P<unit>km|m|キロ|メートル)')
CLOUD = re.compile(rf'(?:シーリング|雲底|雲高)[^。、\d]{{0,12}}(?P<low>{NUM}) ?(?:ft|フィート)')
HPA = re.compile(r'(?<![\d.])(\d{3}|1,?0\d{2}) ?hPa')
CLOCK = re.compile(r'(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])')
LIMIT = re.compile(r' ?(?:以上|以下|未満|より|を(?:超|下回|上回)|程度(?:以上|以下))')
ROUGH = re.compile(r'(?:約|およそ|ほぼ) ?$')
ALOFT = re.compile(r'上空|FL\d|hPa|巡航|計画高度|推奨高度|ジェット|経路|低気圧|高気圧|前線|台風|シアー|地衡風|横風|向かい風|追い風|下層|ft(?:付近|では|で、|の風|以上|以下)')
READ = re.compile(r'図|衛星|レーダー|数値予報|読み取|計算|SIGMET|報告')  # a sentence that names another source than the reports of the airport
SPAN = re.compile(r'(?:から|〜|～) ?$')  # the second end of a range such as 0℃から-20℃
CHANGED = re.compile(r'強ま|弱ま|上が|下が|上昇|低下|差|増|減|変化')
DENIED = re.compile(r'ない|なく|ません|ず、|目安|条件|区分|場合|れば|なら|かどうか')
GENERAL = re.compile(r'例えば|たとえば|一般に|一般的|通常')  # knowledge, not this flight
CENTRE = re.compile(r'台風|熱帯低気圧|低気圧|高気圧|中心')
SPOKEN = {'departure': '出発地', 'arrival': '到着地', 'alternate': '代替'}
IMC = 'IMC'


def number(text):
    return float(text.replace(',', ''))


def sentences(text):
    return [s for s in SENTENCE.findall(text) if s]


def walk(value, key=''):
    """(key, value) of every number and text in a fact, however deep."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from walk(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from walk(v, key)
    elif value is not None and not isinstance(value, bool):
        yield key, value


def shown(values, unit='', most=6):
    """The right values as they are told to the AI."""
    listed = sorted(values)
    return '・'.join(f'{v:,g}{unit}' for v in listed[:most]) + ('など' if len(listed) > most else '')


class Station:
    """All that the reports of one airport say."""

    def __init__(self, name):
        self.names, self.kt, self.dirs, self.metres, self.feet, self.celsius = {name}, set(), set(), set(), set(), set()
        self.observed, self.planned, self.passing, self.every, self.foreign = set(), set(), set(), set(), False

    def report(self, raw):
        for direction, speed, gust in re.findall(r'\b(\d{3}|VRB)(\d{2,3})(?:G(\d{2,3}))?KT\b', raw):
            self.kt |= {int(speed), *([int(gust)] if gust else [])}
            self.dirs |= {int(direction)} if direction.isdigit() else set()
        self.dirs |= {int(d) for pair in re.findall(r'\b(\d{3})V(\d{3})\b', raw) for d in pair}
        self.metres |= {int(m) for m in re.findall(r'(?<![\w/])(\d{4})(?![\w/])', raw)} | ({10000} if re.search(r'\b(?:9999|CAVOK)\b', raw) else set())
        self.feet |= {int(h) * 100 for h in re.findall(r'\b(?:FEW|SCT|BKN|OVC|VV)(\d{3})', raw)}
        for pair in re.findall(r'\b(M?\d{2})/(M?\d{2})\b(?!/)', raw) + [(t, t) for t in re.findall(r'\bT[XN](M?\d{2})/', raw)]:
            self.celsius |= {float(t.replace('M', '-')) for t in pair}
        self.foreign |= bool(re.search(r'\bMPS\b|\dSM\b', raw))

    def judged(self, fact):
        for key, value in walk(fact):
            if key in ('speed_kt', 'gust_kt', 'max_wind_kt'):
                self.kt.add(value)
            elif key == 'metres':
                self.metres.add(value)
            elif key == 'ft':
                self.feet.add(value)
            elif key == 'dir' and isinstance(value, (int, float)):
                self.dirs.add(value)
            elif key == 'category':
                self.every.add(value)
        worst = {fact['worst_at_time']['category']} if fact.get('worst_at_time') else set()
        self.planned |= {s['category'] for s in fact.get('at_time', [])} | worst
        self.passing |= {s['category'] for s in fact.get('temporary_changes', [])} | worst

    def model(self, place):
        for key, value in walk(place):
            if isinstance(value, (int, float)):
                (self.kt if key.endswith('_kt') else self.celsius if key in ('temp_c', 'dew_c') else set()).add(value)


class Data:
    """The values a text may speak of, sorted by what they belong to."""

    def __init__(self, bundle, charts=(), heard=''):
        """heard: words of the reader, whose figures an answer may take up."""
        self.stations, self.roles, facts = {}, {}, bundle['facts']
        for f in facts:
            if f['type'] in ('METAR', 'TAF', 'TAF判定') and f.get('station') and f.get('available'):
                here = self.stations.setdefault(f['station'], Station(STATIONS.get(f['station'], f['station'])))
                here.report(f.get('raw') or '')
                if f['type'] == 'METAR':
                    here.observed |= {f['decoded'].get('category')} - {None}
                    here.every |= here.observed
                    here.kt |= {f['decoded'][k] for k in ('wspd', 'wgst') if isinstance(f['decoded'].get(k), (int, float))}
                    here.celsius |= {f['decoded'][k] for k in ('temp', 'dewp') if isinstance(f['decoded'].get(k), (int, float))}
                elif f['type'] == 'TAF判定':
                    here.judged(f)
        for role, a in bundle['airports'].items():
            self.roles[role] = [c for c in dict.fromkeys([a['icao'], *(n['icao'] for n in a.get('near', {}).values())]) if c in self.stations]
            if a['icao'] in self.stations:
                self.stations[a['icao']].names.add(a['name'])
        for f in facts:
            for place in (f.get('airports') or [] if f['type'] == '空港の下層の計算' else []):
                for code in self.roles.get(place['role'], []):
                    self.stations[code].model(place)
        self.hazard = next((f for f in facts if f['id'] == 'hazard' and f.get('heights')), None)
        self.surface = next((f for f in facts if f['id'] == 'pressure' and f.get('available')), None)
        self.centres = self.read_centres()
        self.winds = [f['wind_along'] for f in facts if f['type'] == '上空の予報' and f.get('wind_along')]
        self.judged = {f['role']: f for f in facts if f['type'] == 'TAF判定' and f.get('available') and f.get('at_time') and f.get('worst_at_time') and ' ' in (f.get('time_jst') or '')}
        self.jets = [f['jet_to_route']['text'] for f in facts if f['type'] == '上空の気圧配置の計算' and f.get('jet_to_route')]
        self.freezing = [p['freezing_ft'] for f in facts if f['type'] == '上空の予報' and f.get('available') for p in f['points'] if p.get('freezing_ft')]
        self.flight = [w for w in (bundle['request'], bundle['request'].get('return')) if w]
        written = ' '.join([heard, *(c.get('text') or '' for c in charts), *(f.get('raw') or '' for f in facts), *(str(f.get('note') or '') for f in facts), *(p['detail'] + p['title'] for p in bundle.get('attention', []))])
        self.told_hpa = {int(v.replace(',', '')) for v in HPA.findall(written)}
        pools = {'kt': set(), 'c': set()}
        for key, value in walk([{k: v for k, v in f.items() if k != 'coords'} for f in facts]):
            if isinstance(value, (int, float)):
                for unit in pools:
                    if key.endswith('_' + unit) or unit == 'kt' and key in ('wspd', 'wgst') or unit == 'c' and key in ('temp', 'dewp'):
                        pools[unit].add(value)
            else:
                written += ' ' + str(value)
        for s in self.stations.values():
            pools['kt'] |= s.kt
            pools['c'] |= s.celsius
        for w in self.winds:
            pools['kt'] |= {s[k] for s in w['sections'] for k in ('kt', 'cross_kt')} | {abs(w['mean_tailwind_kt'])}
        pools['kt'] |= {number(m[g]) for m in KNOTS.finditer(written) for g in ('low', 'high') if m[g] and not m[g].startswith('-')} | {int(v) for v in re.findall(r'\b(?:\d{3}|VRB)?(\d{2,3})KT\b', written)}
        pools['c'] |= {-float(m['low']) if m['sign'] else float(m['low']) for m in CELSIUS.finditer(written)}
        self.pools, self.clock = pools, self.clocks(bundle, charts, written)

    def read_centres(self):
        """[{kind, hpa, areas, toward, kt, nm, where}] of the charts and of the changes between them."""
        out = []
        for chart in (self.surface or {}).get('charts', []):
            out += [{'kind': s['kind'], 'hpa': s['pressure_hpa'], 'areas': {s['area']}, 'toward': s['toward'], 'kt': s['speed_kt'], 'nm': s['distance_nm'], 'where': s['where'], 'airports': s.get('airports', [])} for s in chart['systems']]
        for change in (self.surface or {}).get('changes', []):
            for s in change['systems']:
                ends = {'kind': s.get('kind'), 'toward': s.get('toward'), 'kt': s.get('mean_kt'), 'nm': None, 'where': '', 'airports': []}
                out += [{**ends, 'hpa': s[f'{end}_hpa'], 'areas': {s.get(end)}} for end in ('from', 'to') if s.get(f'{end}_hpa')]
        return [c for c in out if c['hpa'] and c['kind']]

    def clocks(self, bundle, charts, written):
        """Every time of day that stands in the data, in Japan and as UTC."""
        out = {(int(h), int(m)) for h, m in CLOCK.findall(written)}
        out |= {(int(h), int(m)) for h, m in re.findall(r'(?<!\d)\d{2}([01]\d|2[0-3])([0-5]\d)Z', written)} | {(int(h), 0) for pair in re.findall(r'\b\d{2}(\d{2})/\d{2}(\d{2})\b', written) for h in pair}
        out |= {(int(h), int(m)) for h, m in re.findall(r'(?<!\d)([01]\d|2[0-3])([0-5]\d)(?!\d)', written)}
        for _, value in walk([bundle['request'], *bundle['airports'].values(), *({k: c.get(k) for k in ('valid_jst', 'issued_jst')} for c in charts)]):
            out |= {(int(h), int(m)) for h, m in CLOCK.findall(str(value))}
        out |= {((h + move) % 24, m) for h, m in out for move in (9, -9)}
        self.passing = [(dt.datetime.fromisoformat(w['etd']), dt.datetime.fromisoformat(w['eta'])) for w in self.flight]
        return out

    def known(self, hour, minute):
        """In the data, or a time during the flight, at which it passes somewhere."""
        on_way = any((lambda at: at <= end or at + dt.timedelta(days=1) <= end)(start.replace(hour=hour, minute=minute) + dt.timedelta(days=start.time() > dt.time(hour, minute))) for start, end in self.passing)
        later = any(at.minute == minute and min((hour - at.hour) % 24, (at.hour - hour) % 24) <= 3 for way in self.passing for at in way)  # 'an hour late'
        return (hour, minute) in self.clock or on_way or later

    def named(self, sentence, role=None):
        """The airports whose reports a sentence speaks of."""
        found = [c for c, s in self.stations.items() if c in sentence or any(n in sentence for n in s.names)]
        return found or self.roles.get(role) or [c for r, word in SPOKEN.items() if word in sentence for c in self.roles.get(r, [])]


def near(value, held, slack):
    return any(abs(value - h) <= slack for h in held)


def figures(pattern, sentence):
    """(match, values, slack is wide) of the figures that are values of their own, not limits or differences."""
    for m in pattern.finditer(sentence):
        if not LIMIT.match(sentence[m.end():]):
            held = m.groupdict()
            yield m, [number(held[k]) for k in ('low', 'high') if held.get(k) and not held[k].startswith('-')], bool(ROUGH.search(sentence[:m.start()]) or re.match('程度|前後', sentence[m.end():]))


def of_airport(sentence, data, role):
    """Wind, visibility, ceiling, temperature and VMC or IMC against the reports of the airport that is named."""
    codes = data.named(sentence, role)
    stations = [data.stations[c] for c in codes]
    if not stations or any(s.foreign for s in stations):
        return
    name, held = '・'.join(sorted({STATIONS.get(c, c) for c in codes})), lambda field: set().union(*(getattr(s, field) for s in stations))
    if not READ.search(sentence):
        feet, metres = held('feet'), held('metres')
        for m, (value, *_), rough in figures(METRES, sentence):
            value *= 1000 if m['unit'] in ('km', 'キロ') else 1
            if metres and not near(value, metres, value * (.2 if rough else .05)) and not (value >= 9999 and max(metres) >= 9999):
                yield f'{name}の視程{value:,g}mは、METAR・TAFにありません（ある値: {shown(metres, "m")}）'
        for m, (value, *_), rough in figures(CLOUD, sentence):
            if feet and not near(value, feet, value * (.2 if rough else .04)):
                yield f'{name}の雲の高さ{value:,g}ftは、METAR・TAFにありません（ある値: {shown(feet, "ft")}）'
        if not ALOFT.search(sentence) and not CHANGED.search(sentence):
            kt, celsius = held('kt'), held('celsius')
            for m, values, rough in figures(KNOTS, sentence):
                if kt and not all(near(v, kt, 3 if rough else 1) or len(values) > 1 and min(kt) <= v <= max(kt) for v in values):
                    yield f'{name}の風速{m[0]}は、METAR・TAF・数値予報にありません（ある値: {shown(kt, "kt")}）'
            for m, (value, *_), rough in figures(CELSIUS, sentence):
                value = -value if m['sign'] else value
                if celsius and not near(value, celsius, 1.5 if rough else .6) and not SPAN.search(sentence[:m.start()]) and not re.match('から|〜|～', sentence[m.end():]):
                    yield f'{name}の気温{value:g}℃は、METAR・TAF・数値予報にありません（ある値: {shown(celsius, "℃")}）'
    said = set(re.findall('VMC|IMC', sentence))
    if said and not DENIED.search(sentence):
        if len(said) == 1 and re.search('実況|観測|METAR|現在', sentence) and not re.search('TAF|見込|予報|予想', sentence):
            right, when = held('observed'), '観測'
        elif len(said) == 1 and re.search('一時的|TEMPO|PROB', sentence):
            right, when = held('passing'), '一時的な変化'
        elif len(said) == 1 and re.search('予定時刻|(?:到着|出発)時', sentence) and not re.search('前後|最低|その後|以降|まで|悪化', sentence):
            right, when = held('planned'), '予定時刻'
        else:
            right, when = held('every'), '観測と予報'
        if right and said - right:
            yield f"{name}の{when}の気象状態は{'・'.join(sorted(right))}で、{'・'.join(sorted(said - right))}ではありません"


ON_TIME = re.compile('(?P<who>到着|出発)(?:予定)?(?:時(?!間|点|系)(?:刻)?)|予定時刻')
LATER = re.compile('後|以降|まで続|遅れ|遅延|早ま|翌|3日|以外|前後|場合|なら|ません|なく|ない')


def of_schedule(sentence, data, role):
    """Visibility and IMC said of the scheduled time, which the TAF only gives for another one."""
    at = ON_TIME.search(sentence)
    judged = at and data.judged.get({'到着': 'arrival', '出発': 'departure'}.get(at['who'], role))
    if not judged or LATER.search(sentence) or READ.search(sentence) or re.search('観測|METAR|実況', sentence):
        return
    hour, minute = judged['time_jst'].split(' ')[1].split(':')
    if any((int(h), int(m or 0)) != (int(hour), int(minute)) for h, m in re.findall(r'(?<!\d)(\d{1,2})(?::|時(?!間))(\d{2})?', sentence)):
        return
    then = [*judged['at_time'], *(c['given'] for c in judged['temporary_changes'] if c['position'] not in ('before', 'after'))]
    metres = {s['visibility']['metres'] for s in then if s.get('visibility')}
    for m, (value, *_), rough in figures(METRES, sentence):
        value *= 1000 if m['unit'] in ('km', 'キロ') else 1
        if metres and value < min(metres) * .8:
            yield f'予定時刻{hour}:{minute}の視程は、TAFでは{shown(metres, "m")}で、{value:,g}mではありません。{value:,g}mは別の時間帯の値か、誤りです'
    if 'IMC' in sentence and judged['worst_at_time']['category'] == 'VMC':
        yield f'予定時刻{hour}:{minute}の気象状態は、一時的な変化を含めてVMCで、IMCではありません'


def apart(a, b):
    """Degrees between two directions in words."""
    gap = abs(surface.COMPASS.index(a) - surface.COMPASS.index(b)) * 22.5
    return min(gap, 360 - gap)


def same_kind(said, kind):
    return said == '中心' or said == kind or said == '低気圧' and '低気圧' in kind or {said, kind} == {'台風', '熱帯低気圧'}


def of_centres(sentence, data):
    """Centre pressure, area, movement and distance of the highs, lows and typhoons against JMA's values for the surface chart."""
    if not data.surface:
        return
    clauses, found = re.split('(?<=[、。])', sentence), []
    for i, clause in enumerate(clauses):
        for m in HPA.finditer(clause):
            value, after, before = int(m[1].replace(',', '')), clause[m.end():], clause[:m.start()]
            if not 870 <= value <= 1085 or re.match(' ?(?:の)?(?:等圧線|面|天気図|の高さ|の等|付近)', after) or re.search('等圧線|QNH|高度計|気圧面', clause) or CHANGED.search(before[-8:]):
                continue
            words = [w for w in CENTRE.findall(clause)] or (CENTRE.findall(''.join(clauses[max(0, i - 1):i])) if i else [])
            if not words:
                continue
            kind = next((w for w in reversed(words) if w != '中心'), None) or next((w for w in reversed(CENTRE.findall(sentence)) if w != '中心'), '中心')
            held = [c for c in data.centres if same_kind(kind, c['kind'])]
            right = [c for c in held if c['hpa'] == value]
            if not right:
                if value not in data.told_hpa:
                    yield f'{kind}の中心の気圧{value}hPaは、気象庁の地上天気図のデータにありません（' + (f"ある値: {'、'.join(dict.fromkeys(f'{min(c['areas'])} {c['hpa']}hPa' for c in held))}" if held else f'飛行に影響する{kind}はありません') + '）'
                continue
            found.append(right)
            areas = AREAS.findall(clause)
            if len(areas) == 1 and not any(areas[0] in a or a.removesuffix('付近') in areas[0] for c in right for a in c['areas'] if a):
                yield f"{value}hPaの{kind}の場所は、{'か'.join(sorted({a for c in right for a in c['areas'] if a}))}で、{areas[0]}ではありません"
    if len(found) != 1:  # of none or of several nobody can tell here which one moves
        return
    centres, hpa = found[0], found[0][0]['hpa']
    if (m := re.search(rf'({COMPASS})(?:の方向|方向)?[へに](?:約|およそ)?(?:(\d+) ?kt|[^。、]{{0,6}}(?:進|移動|動))', sentence)) and (ways := {c['toward'] for c in centres if c['toward']}):
        speeds = {c['kt'] for c in centres if c['kt']}
        if min(apart(m[1], w) for w in ways) > 22.5:
            yield f"{hpa}hPaの中心の移動方向は{'か'.join(sorted(ways))}で、{m[1]}ではありません"
        if m[2] and speeds and not near(int(m[2]), speeds, 2):
            yield f"{hpa}hPaの中心の移動の速さは{shown(speeds, 'kt')}で、{m[2]}ktではありません"
    if (m := re.search(rf'経路の({COMPASS})(?:側|約|、|に|へ|の)', sentence)) and (sides := {w[1] for c in centres if (w := re.match(f'経路の({COMPASS})約', c['where']))}) and min(apart(m[1], s) for s in sides) > 67.5:
        yield f"{hpa}hPaの中心は経路の{'か'.join(sorted(sides))}で、{m[1]}ではありません"


def of_typhoon(sentence, data):
    """On which side of a typhoon an airport lies."""
    m = re.search(rf'(?:台風|熱帯低気圧)(?:の中心)?(?:から見て|の)({COMPASS})(?:側|象限|約|、|に|の)', sentence)
    sides = {p['direction'] for c in data.centres for p in c['airports'] if p['name'] in sentence}
    if m and sides and min(apart(m[1], s) for s in sides) > 45:
        yield f"台風の中心から見た空港の方角は{'か'.join(sorted(sides))}で、{m[1]}ではありません"


def of_wind(sentence, data):
    """Head or tail wind along the route at the cruising altitude."""
    said = set(re.findall('向かい風|追い風', sentence))
    if not data.winds or len(said) != 1 or re.search('滑走路|離陸|着陸|進入|空港|TAF|METAR', sentence) or DENIED.search(sentence):
        return
    said, signed = said.pop(), {(-1 if s['kind'] == '向かい風' else 1) * s['kt'] for w in data.winds for s in w['sections'] if s['kind'] != '弱い'} | {w['mean_tailwind_kt'] for w in data.winds}
    right, other = ({abs(v) for v in signed if (v > 0) == (said == '追い風') and v} for said in (said, '追い風' if said == '向かい風' else '向かい風'))
    if not right and other and max(other) > 5:
        yield f"経路の巡航高度の風は{'追い風' if said == '向かい風' else '向かい風'}（{shown(other, 'kt')}）で、{said}ではありません"
    elif m := re.search(rf'{said}[^。、\d]{{0,8}}(\d+) ?kt', sentence):
        if not near(int(m[1]), right, 4) and not min(right, default=0) <= int(m[1]) <= max(right, default=0):
            yield f"{said}の成分{m[1]}ktは、計算の値にありません（ある値: {shown(right, 'kt') or 'なし'}）"


def of_jet(sentence, data):
    """On which side of the route the axis of the jet stream lies."""
    sides = {m[1] for text in data.jets if (m := re.search('経路の([南北])側', text))}
    if len(sides) != 1 or len(data.jets) != len([t for t in data.jets if '側' in t]) or not re.search('ジェット(?:気流)?の?軸', sentence) or DENIED.search(sentence) or '寒帯前線' in sentence:
        return
    side = sides.pop()  # below: where the route lies, not "turbulence south of the axis", which speaks of an area
    other = '南' if side == '北' else '北'
    if re.search(f'軸[^。]{{0,12}}経路(?:より|の|から見て){other}', sentence) or re.search(f'軸(?:より|の|から)?{side}側(?:を|に位置|に入|にあ|であるため|のため|となる)', sentence):
        yield f'数値予報の計算では、ジェット気流の軸は経路の{side}側にあり、経路は軸の{other}側です'


def of_freezing(sentence, data):
    """The height of 0 degrees over the route."""
    m = re.search(rf'0℃(?:付近)?の?(?:線|高度|層)?[^。、\d]{{0,14}}(?:約)?({NUM}) ?ft(?: ?(?:〜|から|～) ?(?:約)?({NUM}) ?ft)?', sentence)
    if m and data.freezing and '-' not in sentence[max(0, m.start() - 1):m.start()]:
        low, high = min(data.freezing), max(data.freezing)
        if any(not low - 1500 <= number(v) <= high + 1500 for v in m.groups() if v):
            yield f'経路の0℃の高度は、数値予報では約{round(low, -2):,}〜{round(high, -2):,}ftです'


FLIGHT_LEVELS = re.compile(r'(?:FL ?(\d{2,3})|(?<![\d,])(\d{1,2},?\d{3}) ?(?:ft)?) ?(?:〜|～|から|-|~|/) ?(?:(\d{1,2},?\d{3}) ?ft|(?:FL ?)?(\d{2,3})(?![\d,]))')  # low heights stand in feet
GRADE = '並 ?(?:〜|～|から|または|・|、) ?強|[弱並強](?!以上|い|く)'
GRADED = re.compile(f'乱気流[（(](?:強度)?({GRADE})[）)、,]|({GRADE})の(?:晴天)?乱気流')
CRUISE_CLEAR = re.compile('巡航高度は、?この予想域の高度の外(?:であり、?影響はありません|ですが、?CBに近いため、?影響を受けるおそれがあります)')  # as hazard.py words it; it must not hide the heights before it
OTHER_SOURCE = re.compile('SIGMET|シグメット|下層悪天|狭域|断面|シアー|数値予報|計算|ジェット|軸|PIREP|報告|METAR|TAF|巡航|風')


def of_hazard(sentence, data, chart=False):
    """The heights of turbulence and the like on the significant weather chart. chart: the text is about that chart, so the sentence need not name it."""
    sentence = CRUISE_CLEAR.sub('', sentence)
    if not data.hazard or not (chart or re.search('悪天予想図|FBJP', sentence)) or not re.search('乱気流|CAT|山岳波|着氷|CB|積乱雲', sentence) or OTHER_SOURCE.search(sentence) or DENIED.search(sentence):
        return
    heights = data.hazard['heights']
    ranges, grades = {}, {re.sub('^並.+', '並〜強', m[1] or m[2]) for m in GRADED.finditer(sentence)}
    for m in FLIGHT_LEVELS.finditer(sentence):
        if m[2] and 'ft' not in m[0]:
            continue
        low, high = sorted((int(m[1] or number(m[2]) // 100), int(m[4] or number(m[3]) // 100)))
        ranges[low, high] = m[0]
        if [low, high] not in heights and not any(base <= low and high <= top for base, top in heights):
            yield f"国内悪天予想図に{m[0]}の予想域はありません。図の域の高度は{'、'.join(f'FL{b:03d}〜FL{t:03d}' for b, t in heights)}です（ジェット軸の高度を乱気流の高度としない）"
    if len(ranges) == len(grades) == sentence.count('乱気流') == 1:  # with more of them, which strength belongs to which heights would be a guess
        (pair, words), (said,) = *ranges.items(), grades
        held = {strength for base, top, strength in data.hazard.get('grades', []) if (base, top) == pair}
        if held and '' not in held and said not in held:
            yield f"国内悪天予想図の{words}の乱気流の強さは「{'」と「'.join(sorted(held))}」で、「{said}」ではありません"


def of_flight(sentence, data):
    """The planned times of the flight itself."""
    for m in re.finditer(r'(出発|到着)(?:予定)?(?:時刻)?(?:の|は|（|\()?[^。、\d]{0,3}(\d{1,2}):(\d{2})', sentence):
        planned = {w['etd' if m[1] == '出発' else 'eta'][11:16] for w in data.flight}
        said = f'{int(m[2]):02d}:{m[3]}'
        if said not in planned and re.search('予定', m[0]):
            yield f"{m[1]}の予定時刻は{'と'.join(sorted(planned))}で、{said}ではありません"
    for h, m in CLOCK.findall(sentence):
        if int(m) and not data.known(int(h), int(m)):
            yield f'{h}:{m}は、どのデータの時刻にもありません'


def unsure(sentence, data):
    """Values that are in no data. They may have been read from a chart."""
    if re.search('図では|およそ|読み取', sentence):
        return
    for pattern, unit, pool, slack in ((KNOTS, 'kt', data.pools['kt'], 2), (CELSIUS, '℃', data.pools['c'], 1)):
        for m, values, rough in figures(pattern, sentence):
            values = [-v if m.groupdict().get('sign') else v for v in values]
            if unit == '℃' and (SPAN.search(sentence[:m.start()]) or re.match('から|〜|～', sentence[m.end():])):
                continue
            if pool and not CHANGED.search(sentence[m.end():][:6]) and not all(near(v, pool, slack + 3 * rough) for v in values):
                yield f'{m[0]}は、数値のデータにありません。図から読んだ値なら「図ではおよそ」と書き、根拠がなければ消してください'
    for h, m in CLOCK.findall(sentence):
        if not int(m) and not data.known(int(h), 0):
            yield f'{h}:{m}は、どのデータの時刻にもありません'


def examine(text, data, role=None, reading=False, hazard=False):
    """[{'sentence', 'problem', 'sure'}]. role: the airport a text is about. reading: a text about what a chart shows, whose values nobody else has. hazard: that chart is the significant weather chart."""
    out = []
    for s in sentences(text):
        if GENERAL.search(s):
            continue
        said = list(of_airport(s, data, role))
        own = reading and '予定時刻' not in s  # a chart of one airport has figures of its own, but not for the time the TAF was judged for
        wrong = [p for check in (lambda: [] if own else said, lambda: of_schedule(s, data, role), lambda: of_centres(s, data), lambda: of_typhoon(s, data), lambda: of_wind(s, data), lambda: of_jet(s, data), lambda: of_freezing(s, data), lambda: of_flight(s, data)) for p in check()]
        out += [{'sentence': s.strip(), 'problem': p, 'sure': True} for p in dict.fromkeys(wrong)]
        levels = [] if wrong else list(of_hazard(s, data, hazard))
        out += [{'sentence': s.strip(), 'problem': p, 'sure': data.hazard['all_read']} for p in levels]
        wrong += levels
        if own:
            out += [{'sentence': s.strip(), 'problem': p, 'sure': False} for p in dict.fromkeys(said)]
        if not wrong and not reading:
            out += [{'sentence': s.strip(), 'problem': p, 'sure': False} for p in dict.fromkeys(unsure(s, data))]
    return out


def without(text, wrong):
    """The text without these sentences."""
    return ''.join(s for s in sentences(text) if s.strip() not in wrong).strip()


# ---- what must be there ----
GUST, THUNDER = re.compile(r'突風|ガスト|最大瞬間|G\d{2}'), re.compile('雷|積乱雲|CB|TS')


def owed(fact):
    """(what, pattern that tells it is there, sentence) for what the judgement of one TAF holds and a reader has to be told."""
    if not fact.get('available') or 'at_time' not in fact:
        return []
    states = [('予定時刻', s, s['category'], s['text']) for s in fact['at_time']]
    states += [(c['period'], c['condition'], c['condition']['category'], c['condition']['text']) for c in fact['permanent_changes'] if c['phase'] != 'before']
    states += [(c['period'] + 'に一時的', c['given'], c['category'], c['text']) for c in fact['temporary_changes'] if c['position'] != 'before']
    gusts = [((s.get('wind') or {}).get('gust_kt') or 0, when) for when, s, *_ in states]
    storms = [when for when, s, *_ in states if s.get('cb') or re.search(r'TS', s.get('weather') or '')]
    low, out = [(when, text) for when, _, category, text in states if category == IMC], []
    if max(gusts, default=(0, ''))[0]:
        gust, when = max(gusts, key=lambda g: g[0])
        # "Up to 30 kt" says it too, but only with the gust's own figure: "up to 190 kt" is the jet stream.
        out.append(('突風', re.compile(rf'{GUST.pattern}|最大(?:風速)? ?{gust} ?(?:kt|ノット)'), f'TAFでは、{when}に、最大瞬間風速{gust}ktの突風を見込んでいます。'))
    if storms:
        out.append(('雷・積乱雲', THUNDER, f"TAFでは、{'、'.join(dict.fromkeys(storms))}に、雷か積乱雲を見込んでいます。"))
    if low:
        out.append(('IMCの時間帯', re.compile('IMC'), 'TAFでは、' + '、'.join(f'{when}に{text}' for when, text in low[:3]) + 'を見込んでいて、気象状態はIMCです。'))
    return out


def left_out(result, bundle):
    """[{'role' or None, 'what', 'text'}]: what the data holds, the reader has to know, and no sentence says."""
    told = {a['role']: a['explanation'] for a in result['airports']}
    whole = [' '.join([p[k] for k in ('title', 'when', 'analysis', 'impact')]) for p in result['points']] + result['summary'] + [result['headline']]
    out = []
    for f in bundle['facts']:
        if f['type'] == 'TAF判定' and (a := bundle['airports'].get(f['role'])):
            when = (f.get('time_jst') or ' ').split(' ')[1]
            if f.get('available') and f.get('at_time') and not re.search(f"予定|{when or '予定'}", told.get(f['role'], '')):
                out.append({'role': f['role'], 'what': f"{a['name']}の予定時刻の予報", 'text': f"TAFでは、予定時刻の{when}に、" + '、または'.join(dict.fromkeys(s['text'].strip() for s in f['at_time'])) + 'の見込みです。'})
            said = ' '.join([told.get(f['role'], ''), *(t for t in whole if a['name'] in t or a['icao'] in t or SPOKEN.get(f['role'], '\0') in t)])
            out += [{'role': f['role'], 'what': f"{a['name']}の{what}", 'text': sentence} for what, there, sentence in owed(f) if not there.search(said)]
    fact = next((f for f in bundle['facts'] if f['id'] == 'pressure' and f.get('available')), None)
    said = ' '.join([*whole, result['study']['surface']['text']])
    for chart in (fact or {}).get('charts', [])[:1]:
        for s in chart['systems']:
            if s['kind'] in ('台風', '熱帯低気圧') and not (re.search('台風|熱帯低気圧', said) and (not s['pressure_hpa'] or re.search(f"{s['pressure_hpa']} ?hPa", said))):
                text = f"{chart['time_jst'].removesuffix(' JST')}の実況図では、{s['area'] or s['where']}に" + (f"{s['pressure_hpa']}hPaの" if s['pressure_hpa'] else '') + f"{s['kind']}があります。" + (f"移動は{s['moving']}です。" if s['moving'] else '')
                out.append({'role': None, 'what': s['kind'] + 'の位置と気圧', 'text': text})
    return out + unmet(result, bundle, whole)


def unmet(result, bundle, whole):
    """The areas of the significant weather chart that the flight passes and no sentence gives the heights of, or no text that does names the thunderstorms in."""
    texts = [*whole, (result['route'] or {}).get('explanation', ''), *(v['text'] for v in result['study'].values() if isinstance(v, dict)), *(c[k] for c in result['charts'] for k in ('finding', 'impact'))]
    there = lambda level: rf'(?:(?:FL ?|(?:[〜～/-]|から) ?)0*{level}(?!\d)|(?<![\d,]){level * 100:,} ?(?:ft|〜|～|から))'
    said = lambda m: any(re.search(there(m['base']), s) and re.search(there(m['top']), s) for t in texts if '雷電' not in m['what'] or '雷' in t for s in sentences(t))
    fact = next((f for f in bundle['facts'] if f['id'] == 'hazard'), {})
    return [{'role': None, 'study': 'convection' if m['kind'] == 'cb' else 'turbulence', 'what': f"{m['way']}経路の{m['what']}の予想域", 'text': m['text']} for m in fact.get('met', []) if not said(m)]


# ---- the document ----
POINT = ('title', 'when', 'analysis', 'impact', 'check')


def parts(result):
    """(name, holder, key, role, reading) of every text of a document."""
    yield '見出し', result, 'headline', None, False
    yield from (('要点', result['summary'], i, None, False) for i in range(len(result['summary'])))
    yield from ((f"注意点{p['number']}「{p['title']}」", p, k, None, False) for p in result['points'] for k in POINT)
    yield from ((f"図の解説 {c['id']}", c, k, None, True) for c in result['charts'] for k in ('finding', 'impact'))
    yield from ((f"空港 {a['role']}", a, 'explanation', a['role'], False) for a in result['airports'])
    yield from ((f'解析 {k}', v, 'text', None, True) for k, v in result['study'].items() if isinstance(v, dict))
    yield '解析 overview', result['study'], 'overview', None, False
    yield '経路', result['route'], 'explanation', None, False


def issues(result, bundle, charts):
    """What is wrong or unsure in a document, for the AI that puts it right."""
    data = Data(bundle, charts)
    return [{'where': name, **found} for name, holder, key, role, reading in parts(result) for found in examine(holder[key], data, role, reading, name.endswith('chart:sigwx'))]


def asked(found):
    """The same in the form in which the AI gets the doubts of a check."""
    return [{'where': i['where'], 'problem': f"「{i['sentence']}」: {i['problem']}。" + ('' if i['sure'] else '（確かめてください）')} for i in found]


def mend(result, bundle, charts):
    """Take out what is still wrong, add from the data what is missing, and say what was done: {'cut', 'added', 'unsure'}."""
    found, done = issues(result, bundle, charts), {'cut': [], 'added': [], 'unsure': []}
    wrong = {(i['where'], i['sentence']) for i in found if i['sure']}
    for name, holder, key, role, _ in list(parts(result)):
        mine = {s for where, s in wrong if where == name} & {s.strip() for s in sentences(holder[key])}
        if mine:
            holder[key] = without(holder[key], mine)
    done['cut'] = [{k: i[k] for k in ('where', 'sentence', 'problem')} for i in found if i['sure']]
    done['unsure'] = [{k: i[k] for k in ('where', 'sentence', 'problem')} for i in found if not i['sure']]
    fill(result, bundle, charts, {i['where'] for i in done['cut']})
    told = {a['role']: a for a in result['airports']}
    for gap in left_out(result, bundle):
        holder, key = (told[gap['role']], 'explanation') if gap['role'] in told else (result['study'][gap.get('study', 'surface')], 'text')
        if gap['role'] and gap['role'] not in told:
            told[gap['role']] = holder = {'role': gap['role'], 'explanation': '', 'facts': [f['id'] for f in bundle['facts'] if f.get('role') == gap['role']]}
            result['airports'].append(holder)
            key = 'explanation'
        holder[key] = (holder[key].rstrip() + ' ' + gap['text']).strip()
        done['added'].append({'what': gap['what'], 'text': gap['text']})
    return done


LACKS = 'AIが書かなかったため、解説がありません。データと原図で確かめてください。'
GONE = '書かれた文がデータと合わなかったため、載せていません。データと原図で確かめてください。'


def fill(result, bundle, charts, cut=()):
    """Something from the data, or a plain word, where the last sentence of a part was taken out. Nothing is left empty that a reader expects. cut: the names of the parts that lost a sentence."""
    why = lambda name: GONE if name in cut else LACKS
    from . import analysis  # here, because it builds on this module
    plain, attention = analysis.without_ai(bundle, charts), bundle['attention']
    result['summary'] = [s for s in result['summary'] if s.strip()] or plain['summary'] or [plain['headline']]
    if not result['headline'].strip():
        result['headline'] = plain['headline']
    for p in result['points']:
        own = [attention[i] for i in p['attention_ids'] if 0 <= i < len(attention)]
        p['title'] = p['title'].strip() or (own[0]['title'] if own else '注意点')
        p['analysis'] = p['analysis'].strip() or ' '.join(a['detail'] for a in own) or LACKS
    how = {c['id']: c for c in charts}
    for c in result['charts']:
        if not c['finding'].strip():
            c['finding'] = why(f"図の解説 {c['id']}") + (f"この図の見方: {how[c['id']]['how']}" if how.get(c['id'], {}).get('how') else '')
    for name, held, key, *_ in list(parts(result)):
        if name.startswith(('空港 ', '解析 ')) and not held[key].strip():
            held[key] = why(name)


def answer(text, bundle, charts=(), heard=''):
    """What is wrong in an answer to a question. What is only unsure is not named: a question may be about anything."""
    return [{'where': '回答', **i} for i in examine(text, Data(bundle, charts, heard)) if i['sure']]
