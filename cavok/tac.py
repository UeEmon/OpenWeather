"""Decode METAR, TAF and SIGMET texts (TAC) into the same fields as the AWC Data API.

SWIM gives the original text of a report, not AWC's fields. taf.py and flight.py
read those fields, so a report means the same whichever way it came. A part that
cannot be read is left out and, in a TAF, named in notDecoded.
"""
import datetime as dt
import re

from . import taf

UTC = dt.timezone.utc
WIND = re.compile(r'(\d{3}|VRB)P?(\d{2,3})(?:GP?(\d{2,3}))?(KT|MPS)')
SHEAR = re.compile(r'WS(\d{3})/(\d{3})(\d{2,3})KT')
CLOUD = re.compile(r'(FEW|SCT|BKN|OVC)(\d{3}|///)(CB|TCU|///)?')
WEATHER = re.compile(r'(?:[+-]|VC)?(?:MI|BC|PR|DR|BL|SH|TS|FZ)?(?:DZ|RA|SN|SG|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PO|SQ|FC|SS|DS|IC){0,3}')
SKIPPED = re.compile(r'\d{3}V\d{3}|\d{6}|T[XN]M?\d{2}/\d{4}Z|QNH\d{4}INS|(?:NIL|AMD|COR|AUTO)')
SPAN = re.compile(r'(\d{2})(\d{2})/(\d{2})(\d{2})')
REMARKS = re.compile(r'\b(?:RMK|LAST NO AMDS?|NO AMDS?|AMDS? (?:NOT SKED|LTD|LIMITED)|LIMITED METWATCH|FCST BY|(?:AMD|COR) \d{4})\b')  # what follows is no forecast; its times must not be read as visibility
LEVEL = r'(?:SFC|FL\d{3}|\d{4,5}FT|\d{4}M)'


def near(ref, day, hour, minute=0):
    """The time with this day of the month that is closest to ref (epoch seconds). Hour 24 is the end of the day."""
    month, found = dt.datetime.fromtimestamp(ref, UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0), []
    for first in (month - dt.timedelta(days=1), month, month + dt.timedelta(days=32)):
        try:
            found.append(int((first.replace(day=day) + dt.timedelta(hours=hour, minutes=minute)).timestamp()))
        except ValueError:  # no such day in this month
            pass
    if not found or hour > 24 or minute > 59:
        raise ValueError('time out of range')
    return min(found, key=lambda t: abs(t - ref))


def iso(epoch):
    return dt.datetime.fromtimestamp(epoch, UTC).isoformat().replace('+00:00', 'Z')


def miles(metres):
    return '6+' if metres >= 9999 else round(metres / taf.METRES_PER_MILE, 2)


def conditions(words):
    """(fields of one group, words that could not be read)"""
    out, left, clouds, weather = {'clouds': []}, [], [], []
    for word in words:
        if m := WIND.fullmatch(word):
            knots = lambda v: None if v is None else round(int(v) * (1.943844 if m[4] == 'MPS' else 1))
            out.update(wdir='VRB' if m[1] == 'VRB' else int(m[1]), wspd=knots(m[2]), wgst=knots(m[3]))
        elif word == 'CAVOK':
            out['visib'] = '6+'
            clouds.append({'cover': 'CAVOK', 'base': None, 'type': None})
        elif re.fullmatch(r'\d{4}(NDV)?', word):
            out.setdefault('visib', miles(int(word[:4])))
        elif m := CLOUD.fullmatch(word):
            clouds.append({'cover': m[1], 'base': None if m[2] == '///' else int(m[2]) * 100, 'type': m[3] if m[3] in ('CB', 'TCU') else None})
        elif m := re.fullmatch(r'VV(\d{3}|///)', word):
            base = None if m[1] == '///' else int(m[1]) * 100
            clouds.append({'cover': 'OVX', 'base': base, 'type': None})
            if base is not None:
                out['vertVis'] = base
        elif word in ('NSC', 'SKC', 'NCD', 'CLR'):
            clouds.append({'cover': word, 'base': None, 'type': None})
        elif m := SHEAR.fullmatch(word):
            out.update(wshearHgt=int(m[1]) * 100, wshearDir=int(m[2]), wshearSpd=int(m[3]))
        elif word == 'NSW' or word.lstrip('+-') and WEATHER.fullmatch(word):
            weather.append(word)
        elif not SKIPPED.fullmatch(word):
            left.append(word)
            if m := re.match(r'BKN|OVC|VV', word):  # a ceiling is there, only its height is not known
                clouds.append({'cover': 'OVX' if m[0] == 'VV' else m[0], 'base': None, 'type': None})
    out['clouds'] = clouds
    if weather:
        out['wxString'] = ' '.join(weather)
    return out, left


def metar(text, station, ref):
    text = ' '.join(text.replace('=', ' ').split())
    issued = re.search(r'\b(\d{2})(\d{2})(\d{2})Z\b', text)
    if not issued:
        raise ValueError('METAR without a time')
    observed = near(ref, *map(int, issued.groups()))
    # What follows is a trend or a remark, not the observation.
    now = re.split(r'\b(?:TEMPO|BECMG|NOSIG|RMK)\b', text[issued.end():])[0].split()
    out, _ = conditions(w for w in now if not re.match(r'R\d{2}[LCR]?/|RE[A-Z]|WS$', w))
    if m := re.search(r'\b(M?\d{2})/(M?\d{2})\b', ' '.join(now)):
        out['temp'], out['dewp'] = (int(v.replace('M', '-')) for v in m.groups())
    if m := re.search(r'\bQ(\d{4})\b', text):
        out['altim'] = int(m[1])
    return {**out, 'icaoId': station, 'obsTime': observed, 'obsTimeIso': iso(observed),
            'rawOb': text if station in text else f'{station} {text}'}


def forecast(text, station, ref):
    text = ' '.join(text.replace('=', ' ').split())
    issued, valid = re.search(r'\b(\d{2})(\d{2})(\d{2})Z\b', text), SPAN.search(text)
    if not issued or not valid or re.search(r'\b(CNL|NIL)\b', text):
        raise ValueError('TAF without a forecast')
    at = near(ref, *map(int, issued.groups()))
    start = near(at, *map(int, valid.groups()[:2]))
    end = near(start + 43200, *map(int, valid.groups()[2:]))
    heads = r'(?=\b(?:PROB\d{2}(?: TEMPO)?|(?<!PROB\d\d )TEMPO|BECMG) \d{4}/\d{4}\b|\bFM\d{6}\b)'
    groups = []
    for part in re.split(heads, REMARKS.split(text[valid.end():])[0]):
        head = re.match(r'(?:PROB(\d{2}) ?)?(TEMPO|BECMG)? ?(\d{2})(\d{2})/(\d{2})(\d{2})\b|FM(\d{2})(\d{2})(\d{2})\b', part)
        fields, left = conditions(part[head.end() if head else 0:].split())
        group = {**fields, 'timeFrom': start, 'timeTo': end, 'timeBec': None, 'fcstChange': None, 'probability': None, 'notDecoded': ' '.join(left) or None}
        if head and head[7]:
            group.update(fcstChange='FM', timeFrom=near(start + 43200, *map(int, head.groups()[6:])))
        elif head:
            a, b = near(start + 43200, int(head[3]), int(head[4])), near(start + 43200, int(head[5]), int(head[6]))
            group.update(fcstChange=head[2] or 'PROB', probability=int(head[1]) if head[1] else None, timeFrom=a, timeTo=b)
            if head[2] == 'BECMG':
                group.update(timeBec=b, timeTo=end)
        groups.append(group)
    return {'icaoId': station, 'rawTAF': text if station in text else f'TAF {station} {text}', 'issueTime': iso(at), 'validTimeFrom': start, 'validTimeTo': end,
            'validFromIso': iso(start), 'validToIso': iso(end), 'fcsts': groups}


def level(text):
    if text == 'SFC':
        return 0
    n = int(re.sub(r'\D', '', text))
    return n * 100 if text.startswith('FL') else round(n * 3.28084) if text.endswith('M') else n


def degrees(hemisphere, digits):
    """N3530 or N35, E13945 or E139."""
    n = 2 if hemisphere in 'NS' else 3
    value = int(digits[:n]) + int(digits[n:] or 0) / 60
    return round(-value if hemisphere in 'SW' else value, 3)


def sigmet(text, ref, area=()):
    """area: [(lat, lon)] when the message gives it apart from the text. cancels: the number of the SIGMET this one takes back."""
    one = ' '.join(text.replace('=', ' ').split())
    head = re.search(r'\b([A-Z]{4}) SIGMET ((?:[A-Z]{3,} )?\w+) VALID (\d{2})(\d{2})(\d{2})/(\d{2})(\d{2})(\d{2})\b', one)
    if not head:
        raise ValueError('SIGMET without a validity')
    start = near(ref, *map(int, head.groups()[2:5]))
    end = near(start, *map(int, head.groups()[5:]))
    out = {'firId': head[1], 'seriesId': head[2], 'validTimeFrom': start, 'validTimeTo': end, 'validFromIso': iso(start), 'validToIso': iso(end), 'rawSigmet': text.strip()}
    if m := re.search(r'\bCNL SIGMET (\w+)', one):
        return {**out, 'cancels': m[1]}
    body = re.split(r'\bFCST AT\b|\bFCST \d{4}Z', one[head.end():])[0]
    hazard = next((code for code, words in (('VA', r'VA (?:CLD|ERUPTION)|ERUPTION'), ('TC', r'\bTC\b'), ('TSGR', r'\bTS ?GR\b'), ('TS', r'\bTSG?R?\b'), ('TURB', r'\bTURB\b'),
                                            ('ICE', r'\bICE\b'), ('MTW', r'\bMTW\b'), ('RDOACT', r'\bRDOACT'), ('DS', r'\bDS\b'), ('SS', r'\bSS\b')) if re.search(words, body)), None)
    quality = re.search(r'\b(EMBD|FRQ|OBSC|SQL|HVY|SEV)\b', body)
    if m := re.search(rf'\b({LEVEL})/(FL)?(\d{{3,5}}(?:FT|M)?)\b', body):
        base = level(m[1])
        top = level(('FL' if m[2] or m[1].startswith('FL') else '') + m[3])
    elif m := re.search(r'\b(?:TOPS?|BLW) (?:ABV |BLW )?(FL\d{3})', body):
        base, top = None, level(m[1])
    elif m := re.search(rf'\b({LEVEL})\b', body):
        base = top = level(m[1])
    else:
        base = top = None
    point = r'([NS])(\d{4}|\d{2}) ([EW])(\d{5}|\d{3})'
    ring = re.search(rf'\b({point}(?: ?- ?{point}){{2,}})', body)
    if ring and 'LINE' not in body[max(0, ring.start() - 12):ring.start()]:
        area = [(degrees(a, b), degrees(c, d)) for a, b, c, d in re.findall(point, ring[1])]
    return {**out, 'hazard': hazard, 'qualifier': quality[1] if quality else None, 'base': base, 'top': top, 'coords': [{'lat': a, 'lon': b} for a, b in area]}

