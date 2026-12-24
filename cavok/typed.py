"""TAFs of military aerodromes that a user types in, for those the collector does not get.

Many forecasts of the Self-Defense Forces and the US forces are not in the international exchange. What a person
types counts only in that person's own briefings, only while nothing was collected for the aerodrome, and only
until it ends. Every fact made from it says that it was typed.
"""
import json
import re
import time
import unicodedata

from . import tac, taf
from .places import PLACES

SHARED = ('RJCO', 'RJSM', 'RJAH', 'RJNK', 'RJOH', 'RJOI', 'RJOS')  # civil airports on a field of the Self-Defense Forces or the US forces
STATIONS = {code: p['name'] for code, p in PLACES.items() if p['kind'] == 'military' or code in SHARED}
MAX_TEXT, LONGEST, AHEAD = 2000, 36 * 3600, 3600
HEAD = re.compile(r'^(?:.*?\bTAF )?(?:TAF )?((?:AMD |COR )?)(?:([A-Z]{4}) )?((?:AMD |COR )?)(\d{6}Z \d{4}/\d{4}\b.*)$')
CHANGE = re.compile(r'(?:BECMG|TEMPO|PROB|FM\d|INTER).*|\d{4}[/-]\d{4}')  # left over: then the values after it were read into the wrong period


def read(text, station, now=None):
    """The forecast as the collector would keep it, or ValueError in words for the screen."""
    now = time.time() if now is None else now
    if station not in STATIONS:
        raise ValueError('TAFを入力できるのは、自衛隊・米軍の飛行場と、共用の空港だけです。')
    plain = ' '.join(unicodedata.normalize('NFKC', str(text or '')).upper().split())
    if not plain:
        raise ValueError('TAFの電文を入れてください。')
    if len(plain) > MAX_TEXT:
        raise ValueError(f'電文は{MAX_TEXT:,}文字までです。')
    if odd := sorted(set(re.findall(r'[^A-Z0-9 /+\-.=()$]', plain))):
        raise ValueError(f"電文に使わない文字があります: {' '.join(odd[:5])}")
    first, _, rest = plain.partition('=')
    found = HEAD.match(first.strip())
    if not found:
        raise ValueError('発表時刻と有効期間を読み取れません。「TAF RJTJ 220505Z 2206/2312 …」の形で入れてください。')
    if found[2] and found[2] != station:
        raise ValueError(f'{found[2]}の電文です。{STATIONS[station]}（{station}）の電文を入れてください。')
    if rest.strip(' =') or re.search(r'\d{6}Z \d{4}/\d{4}', found[4][7:]):
        raise ValueError('電文は1つだけ入れてください。')
    try:
        item = tac.forecast(f'TAF {found[1] or found[3]}{station} {found[4]}', station, now)
    except ValueError:
        raise ValueError('電文の日時を読み取れないか、取り消し（CNL・NIL）の電文です。') from None
    start, end, groups = item['validTimeFrom'], item['validTimeTo'], item['fcsts']
    issued = taf.epoch_of(item['issueTime'])
    if not 0 < end - start <= LONGEST or abs(start - issued) > 86400:
        raise ValueError('有効期間の日時が正しくありません。')
    if issued > now + AHEAD:
        raise ValueError('発表時刻が今より後です。電文の日時を確かめてください。')
    if end <= now:
        raise ValueError(f'有効期間が{taf.label(end)}に終わったTAFです。新しい電文を入れてください。')
    for g in groups:
        if wrong := [w for w in (g['notDecoded'] or '').split() if CHANGE.fullmatch(w)]:
            raise ValueError(f"「{' '.join(wrong)}」を読み取れません。変化の時間は「BECMG 2212/2214」「FM221200」の形で入れてください。")
        if not start <= g['timeFrom'] < (g['timeBec'] or g['timeTo']) <= end:
            raise ValueError(f"{g['fcstChange']}の時間（{taf.span(g['timeFrom'], g['timeBec'] or g['timeTo'])}）が、有効期間（{taf.span(start, end)}）と合いません。")
    if not {'wind', 'visibility', 'ceiling'} & set(taf.elements(groups[0])):
        raise ValueError('風・視程・雲を読み取れません。電文を確かめてください。')
    return {**item, 'typed': int(now)}


def shown(item):
    """What was understood, for a look before it is used."""
    words = lambda g: ' '.join(filter(None, [taf.describe(taf.elements(g), full=not g['fcstChange']), 'NSW' if g.get('wxString') == 'NSW' else ''])) or '変化する値を読み取れません'
    lines = [{'kind': g['fcstChange'] and (f"PROB{g['probability']}" + (' TEMPO' if g['fcstChange'] == 'TEMPO' else '') if g['probability'] else g['fcstChange']) or '初め',
              'period': taf.span(g['timeFrom'], g['timeBec'] or g['timeTo']) if g['fcstChange'] != 'FM' else taf.label(g['timeFrom']) + 'から',
              'text': words(g), 'unread': g['notDecoded']} for g in item['fcsts']]
    return {'raw': item['rawTAF'], 'issued': taf.label(taf.epoch_of(item['issueTime'])), 'valid': f"{taf.label(item['validTimeFrom'])}〜{taf.label(item['validTimeTo'])}",
            'typed': taf.label(item['typed']), 'groups': lines}


def held(store, owner, now=None):
    """{station: forecast} that this person typed and that is still valid."""
    now = time.time() if now is None else now
    with store.connect() as db:
        rows = db.execute('SELECT station, payload FROM typed_taf WHERE owner=? AND ends>?', (owner, now)).fetchall()
    return {station: json.loads(payload) for station, payload in rows}


def collected(store, now=None):
    """The aerodromes with a valid forecast from the collector."""
    now = time.time() if now is None else now
    return {code for code, item in ((store.read('taf') or {}).get('forecasts') or {}).items() if item.get('validTimeTo', now + 1) > now}


def save(store, owner, station, text):
    item = read(text, station)
    if station in collected(store):
        raise ValueError(f'{STATIONS[station]}のTAFは取得できています。入力は要りません。')
    with store.connect() as db:
        db.execute('DELETE FROM typed_taf WHERE ends<=?', (time.time(),))
        db.execute('INSERT OR REPLACE INTO typed_taf VALUES (?,?,?,?)', (owner, station, json.dumps(item, ensure_ascii=False), item['validTimeTo']))


def remove(store, owner, station):
    with store.connect() as db:
        db.execute('DELETE FROM typed_taf WHERE owner=? AND station=?', (owner, station))


def overview(store, owner):
    got, own = collected(store), held(store, owner)
    return {'stations': {code: {'name': name, 'collected': code in got, 'typed': shown(own[code]) if code in own else None} for code, name in STATIONS.items()}}


class Own:
    """The store as one person sees it: the collected data and, where no TAF was collected, the ones this person typed."""

    def __init__(self, store, owner):
        self.store, self.owner = store, owner

    def __getattr__(self, name):
        return getattr(self.store, name)

    def read(self, kind):
        data = self.store.read(kind)
        if kind != 'taf' or not (own := held(self.store, self.owner)):
            return data
        data = data or {'forecasts': {}, 'stale': False}
        got = collected(self.store)
        return {**data, 'forecasts': {**data['forecasts'], **{code: item for code, item in own.items() if code not in got}}}
