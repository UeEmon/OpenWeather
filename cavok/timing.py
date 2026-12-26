"""When a document will be ready: an estimate for the person who is about to order it, from how long the last ones took.

One job is made at a time (documents.py), so the work ahead of a new document counts too.
"""
import datetime as dt
import time

from . import inhouse, spending

TEXT = {'external': (300, 600), 'none': (60, 180), 'inhouse': (600, 3600)}  # seconds, least and most, while nothing was measured; a server of one's own can be of any speed
FILM = {'short': (180, 360), 'standard': (240, 480)}
LAST, LEAST = 5, 2  # how many of the newest count, and how many of the very same kind it takes
OVER = ('done', 'failed')


def spread(took):
    return min(took), max(took)


def text(made, ai, plan):
    """((least, most) seconds for a document, how many past ones that rests on). made: the states of the documents, newest first."""
    side, wanted, like, same = inhouse.side(ai['writer']), spending.kind(ai, plan), [], []
    for s in made:
        if s.get('took') is None or s.get('cheap') or s.get('since') or inhouse.side(s['ai']['writer']) != side:
            continue
        if side != 'none' and not any(k.startswith('briefing_document/') for k in s.get('usage') or {}):
            continue  # the AI did not answer, so it was ready too soon
        like.append(s['took'])
        if spending.kind_of(s) == wanted:
            same.append(s['took'])
    found = same if len(same) >= LEAST else like
    return (spread(found[:LAST]), len(found[:LAST])) if len(found) >= LEAST else (TEXT[side], 0)


def film(made, length):
    took = [v['took'] for v in (s.get('video') or {} for s in made) if v.get('took') is not None and v.get('length') == length][:LAST]
    return (spread(took), len(took)) if len(took) >= LEAST else (FILM[length], 0)


def left(need, began, now):
    """What is still to come of a job that began at this time. One that takes longer than usual may end at any moment."""
    gone = now - dt.datetime.fromisoformat(began).timestamp() if began else 0
    return tuple(max(0, n - gone) for n in need)


def ahead(made, waiting, now):
    """((least, most) seconds until a new document has its turn, the same for the videos that go after it)."""
    first, after = [], []
    for s in made:
        if s['step'] not in OVER and s['id'] not in waiting:  # one that waits for a cheaper answer holds nobody up
            need = text(made, s['ai'], s['request'])[0]
            first.append(need if s['step'] == 'queued' else left(need, s.get('began_at'), now))
            if s.get('film'):
                after.append(film(made, s['film']['length'])[0])
        video = s.get('video') or {}
        if video.get('step') not in (None, *OVER):
            need = film(made, video['length'])[0]
            after.append(need) if video['step'] == 'queued' else first.append(left(need, video.get('began_at'), now))
    total = lambda pairs: tuple(sum(p[i] for p in pairs) for i in (0, 1))
    return total(first), total(after)


def estimate(made, waiting, ai, plan, wanted=None, now=None):
    """For the screen, in seconds from now: {'document': [least, most], 'video': [...] or None, 'wait': [...] that is in it, 'from': how many past documents it rests on}."""
    now = now or time.time()
    (first, after), (need, count) = ahead(made, waiting, now), text(made, ai, plan)
    ready = [a + b for a, b in zip(first, need)]
    told = lambda pair: [round(v) for v in pair]
    return {'document': told(ready), 'video': told(r + a + f for r, a, f in zip(ready, after, film(made, wanted['length'])[0])) if wanted else None, 'wait': told(first), 'from': count}
