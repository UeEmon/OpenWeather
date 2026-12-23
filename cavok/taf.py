"""Judge a TAF at the departure or arrival time, including the changes around it.

Rules (the operator's decision, 2026-12-21 and 22):
- Permanent changes (BECMG, FM) are all applied and all reported, wherever they
  are in the TAF. While a BECMG transition is in progress both the old and the
  new condition are possible, so both are judged.
- Temporary changes (TEMPO, PROB) count when they cover the time, plus the last
  one before it and the first one after it, however far away they are. Elements a temporary group leaves out keep the prevailing value.

The categories are the FAA ceiling/visibility display categories. They are not
the Japanese VMC, landing minima or a go/no-go decision. An element the TAF
does not give, or that the provider could not decode, stays unknown.
"""
import datetime as dt

from . import units

JST = dt.timezone(dt.timedelta(hours=9))
RANK = {'VFR': 0, 'MVFR': 1, 'IFR': 2, 'LIFR': 3}
PERMANENT = ('BECMG', 'FM')
METRES_PER_MILE = 1609.344
CATEGORY_NOTE = '区分は米国FAAの表示用で、日本のVMCの判定ではありません。'


def label(epoch):
    return dt.datetime.fromtimestamp(epoch, JST).strftime('%m/%d %H:%M JST')


def span(start, end):
    a, b = (dt.datetime.fromtimestamp(t, JST) for t in (start, end))
    return f"{a:%d日%H:%M}〜{b:%H:%M}" if a.date() == b.date() else f"{a:%d日%H:%M}〜{b:%d日%H:%M}"


def epoch_of(iso):
    return int(dt.datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp()) if iso else None


def metres(miles):
    """AWC converts metres to statute miles; go back to the step a TAF is written in."""
    m = miles * METRES_PER_MILE
    step = 50 if m < 800 else 100 if m < 5000 else 1000
    return round(m / step) * step


def elements(group):
    """Only the elements this group states. A stated 'no ceiling' is ceiling_ft None with cloud_known."""
    out = {}
    if group.get('wspd') is not None:
        out['wind'] = {'dir': group.get('wdir'), 'speed_kt': group['wspd'], 'gust_kt': group.get('wgst')}
    visib = group.get('visib')
    if visib not in (None, ''):
        try:
            miles = float(str(visib).rstrip('+'))
            # AWC writes 9999 (10 km or more) as "6+".
            out['visibility'] = {'miles': miles, 'metres': metres(miles), 'or_more': str(visib).endswith('+')}
        except ValueError:
            pass
    clouds = group.get('clouds') or []
    if clouds or group.get('vertVis') is not None:
        bases = [c['base'] for c in clouds if c.get('cover') in ('BKN', 'OVC') and c.get('base') is not None]
        # AWC repeats the previous vertical visibility in a BECMG that replaces it with cloud layers
        # (VV001, then BECMG FEW003 BKN012). It only applies while the sky is obscured or no layer is given.
        if group.get('vertVis') is not None and (not clouds or any(c.get('cover') == 'OVX' for c in clouds)):
            bases.append(group['vertVis'])
        # An obscured sky or a ceiling layer without a height is not "no ceiling".
        lost = not bases and any(c.get('cover') in ('BKN', 'OVC', 'OVX') for c in clouds)
        if not lost:
            out['ceiling'] = {'ft': min(bases) if bases else None}
        out['cb'] = any(c.get('type') == 'CB' for c in clouds)
    if group.get('wxString'):
        out['weather'] = '' if group['wxString'] == 'NSW' else group['wxString']
    if group.get('wshearSpd') is not None:
        out['wind_shear'] = {'height_ft': group.get('wshearHgt'), 'dir': group.get('wshearDir'), 'speed_kt': group['wshearSpd']}
    return out


def category(state):
    """Worst category supported by the known elements; None when a missing one could change a VFR answer."""
    found = ['VFR']
    if 'visibility' in state:
        v = state['visibility']['miles']
        found.append('LIFR' if v < 1 else 'IFR' if v < 3 else 'MVFR' if v <= 5 else 'VFR')
    ft = state.get('ceiling', {}).get('ft')
    if ft is not None:
        found.append('LIFR' if ft < 500 else 'IFR' if ft < 1000 else 'MVFR' if ft <= 3000 else 'VFR')
    worst = max(found, key=RANK.get)
    return None if worst == 'VFR' and not {'visibility', 'ceiling'} <= set(state) else worst


def describe(state, full=True):
    """Short coded text for the slide panel. full also names the elements that are missing."""
    parts = []
    if 'visibility' in state:
        v = state['visibility']
        parts.append("視程10km以上" if v['or_more'] else f"視程{v['metres']}m")
    elif full:
        parts.append('視程不明')
    if 'ceiling' in state:
        parts.append('シーリングなし' if state['ceiling']['ft'] is None else f"シーリング{state['ceiling']['ft']}ft")
    elif full:
        parts.append('シーリング不明')
    if state.get('weather'):
        parts.append(state['weather'])
    if state.get('cb'):
        parts.append('CB')
    if 'wind' in state:
        w = state['wind']
        direction = units.bearing(w['dir']) if isinstance(w['dir'], int) else '風向不定'
        parts.append(('静穏' if w['dir'] == 0 and not w['speed_kt'] else f"{direction}{w['speed_kt']}kt") + (f"(最大{w['gust_kt']}kt)" if w.get('gust_kt') else ''))
    if 'wind_shear' in state:
        s = state['wind_shear']
        parts.append(f"WS {s['height_ft']}ft {units.bearing(s['dir']) if isinstance(s['dir'], int) else '風向不定'}{s['speed_kt']}kt")
    return ' '.join(parts)


def condition(state):
    return {**state, 'category': category(state), 'text': describe(state)}


def prevailing_states(groups, end):
    """[state, first possible time, last possible time, group]; neighbours overlap during a BECMG transition."""
    states = []
    for g in groups:
        change = g.get('fcstChange')
        if change not in PERMANENT and change is not None:
            continue
        new = elements(g)
        if change == 'BECMG' and states:
            old = {k: v for k, v in states[-1]['state'].items() if k != 'wind_shear'}
            new = {**old, **new}
        settled = (g.get('timeBec') or g['timeFrom']) if change == 'BECMG' else g['timeFrom']
        if states:
            states[-1]['end'] = settled
        states.append({'state': new, 'start': g['timeFrom'], 'settled': settled, 'end': end, 'change': change})
    return states


def worst_of(states):
    """Element-wise worst values, so one entry can combine several conditions."""
    miles = [s['visibility'] for s in states if 'visibility' in s]
    ceilings = [s['ceiling']['ft'] for s in states if s.get('ceiling', {}).get('ft') is not None]
    winds = [max(s['wind']['speed_kt'], s['wind'].get('gust_kt') or 0) for s in states if 'wind' in s]
    weather = []
    for s in states:
        weather += [w for w in s.get('weather', '').split() if w not in weather]
    cats = [category(s) for s in states]
    known = [c for c in cats if c]
    worst = max(known, key=RANK.get) if known else None
    if worst == 'VFR' and None in cats:
        worst = None
    lowest = min(miles, key=lambda v: v['miles']) if miles else None
    seen, sky = '不明', '不明'
    if lowest:
        seen = "10km以上" if lowest['or_more'] else f"{lowest['metres']}m"
    if ceilings:
        sky = f'{min(ceilings)}ft'
    elif all('ceiling' in s for s in states):
        sky = 'なし'
    return {'category': worst, 'visibility': seen, 'ceiling': sky, 'max_wind_kt': max(winds) if winds else None,
            'weather': weather, 'cb': any(s.get('cb') for s in states)}


def compare(before, after):
    a, b = category(before), category(after)
    if a is None or b is None:
        return '比較不可'
    return '悪化' if RANK[b] > RANK[a] else '好転' if RANK[b] < RANK[a] else '区分は同じ'


def changed_text(before, after):
    """Only what differs, so that every change fits on the slide; the whole condition when nothing does."""
    diff = {k: v for k, v in after.items() if before.get(k) != v}
    text = describe(diff, full=False)
    if diff.get('weather') == '':
        text = f'{text} NSW'.strip()
    return text or describe(after)


def pick_temporary(groups, when, end):
    """[(position, group)]: groups covering the time and the nearest ones on each side; equal distances are all kept."""
    found = [(g['timeFrom'], g.get('timeTo') or end, g) for g in groups if g.get('fcstChange') not in (None, *PERMANENT)]
    last = max((stop for _, stop, _ in found if stop <= when), default=None)
    first = min((start for start, _, _ in found if start > when), default=None)
    picked = []
    for start, stop, g in found:
        position = 'at_time' if start <= when < stop else 'before' if stop == last else 'after' if start == first else None
        if position:
            picked.append((position, g))
    return sorted(picked, key=lambda p: ('at_time', 'after', 'before').index(p[0]))


def judge(item, when_iso):
    """Judgement of one AWC TAF item at one time, or {'available': False, 'note': reason}."""
    groups = [g for g in item.get('fcsts') or [] if g.get('timeFrom') is not None]
    if not groups or groups[0].get('fcstChange') is not None:
        return {'available': False, 'note': 'TAFの内容を機械で読み取れないため判定していません。原文を確認してください。'}
    when = epoch_of(when_iso)
    start = epoch_of(item.get('validFromIso')) or groups[0]['timeFrom']
    end = epoch_of(item.get('validToIso')) or max(g.get('timeTo') or 0 for g in groups)
    if not start <= when <= end:
        return {'available': False, 'note': f'{label(when)}はTAFの有効期間外のため判定していません。'}

    states = prevailing_states(groups, end)
    now = [s for s in states if s['start'] <= when < s['end'] or (s is states[-1] and when == end)]
    changes = []
    for prev, s in zip(states, states[1:]):
        phase = 'after' if s['start'] > when else 'before' if s['settled'] <= when else 'in_progress'
        changes.append({'kind': s['change'], 'from': label(s['start']), 'to': label(s['settled']),
                        'period': span(s['start'], s['settled']), 'phase': phase,
                        'trend': compare(prev['state'], s['state']), 'condition': condition(s['state']),
                        'text': changed_text(prev['state'], s['state']) if s['change'] == 'BECMG' else describe(s['state'])})

    temporary, covering, mixed = [], [], []
    for position, g in pick_temporary(groups, when, end):
        given, stop = elements(g), g.get('timeTo') or end
        # Combine only with conditions that can hold while this group is in effect.
        both = [{**s['state'], **given} for s in states if s['start'] < stop and s['end'] > g['timeFrom']]
        mixed += both
        if position == 'at_time':
            covering += [{**s['state'], **given} for s in now]
        change, prob = g['fcstChange'], g.get('probability')
        kind = change if not prob else f'PROB{prob}' if change == 'PROB' else f'PROB{prob} {change}'
        temporary.append({'kind': kind, 'from': label(g['timeFrom']), 'to': label(stop), 'period': span(g['timeFrom'], stop),
                          'position': position, 'category': worst_of(both)['category'],
                          'given': given, 'text': describe(given, full=False)})
    out = {'available': True, 'time_jst': label(when),
           'at_time': [condition(s['state']) for s in now], 'permanent_changes': changes, 'temporary_changes': temporary,
           'worst_at_time': worst_of([s['state'] for s in now] + covering),
           'worst_overall': worst_of([s['state'] for s in states] + mixed)}
    limits = []
    if any(g.get('notDecoded') for g in groups):
        limits.append('TAFの一部を機械で読み取れていません。原文を確認してください。')
    out['limits'] = limits
    out['lines'] = panel_lines(out)
    out['note'] = CATEGORY_NOTE
    return out


def panel_lines(j):
    name = lambda c: c or '区分不明'
    bad = lambda w: f"{name(w['category'])} 視程{w['visibility']} シーリング{w['ceiling']}"
    place = {'before': '直前', 'at_time': '予定時刻', 'after': '直後'}
    now = ' → '.join(f"{name(c['category'])} {c['text']}" for c in j['at_time'])
    lines = [('変化の途中: ' if len(j['at_time']) > 1 else '予定時刻: ') + now,
             f"予定時刻の最悪: {bad(j['worst_at_time'])}", f"前後の変化を含む最悪: {bad(j['worst_overall'])}"]
    phase = {'before': '変化済み', 'in_progress': '変化中', 'after': '今後'}
    lines += [f"{c['kind']} {c['period']}（{phase[c['phase']]}{'' if c['trend'] == '区分は同じ' else '・' + c['trend']}）{name(c['condition']['category'])} {c['text']}"
              for c in j['permanent_changes']]
    lines += [f"{t['kind']} {t['period']}（{place[t['position']]}）{name(t['category'])} {t['text']}"
              for t in j['temporary_changes']]
    return lines + j['limits']
