"""Several models check the same document with known errors in it: which of them finds what, how long it takes and what it costs.

The errors are put in by code at places where the document had passed its check. Whether an issue names an error is
judged by simple rules, so the reader also gets every issue in full.
"""
import copy
import re
import tempfile
import time
from pathlib import Path

from . import analysis, inhouse, providers, spending

MODELS = (('gemini', providers.MODELS['gemini']), ('openai', 'gpt-6.1-sol'), ('openai', 'gpt-6.1-terra'))  # a provider without a key is left out
EACH = 2  # errors of one kind
SHIFT = 5  # degrees of longitude a mark is moved: more than twice what the check has to object to


def contenders(document):
    """(provider, model) of those that can check this document now. One that was made inside is not sent to a company."""
    own = list(dict.fromkeys(m for m in (inhouse.settings()['model'], inhouse.settings()['check_model']) if m))
    inside = (document['result'].get('by') or {}).get('provider') == inhouse.NAME
    return [(p, m) for p, m in (*(() if inside else MODELS), *((inhouse.NAME, m) for m in own)) if providers.configured(p)]


def later(m):
    return f'{(int(m[1]) + 5) % 24:02d}:{m[2]}'


TEXTS = (  # (what kind of error, pattern, the wrong text for it)
    ('時刻', re.compile(r'(?<!\d)([01]\d|2[0-3]):([0-5]\d)'), later),
    ('風速', re.compile(r'(?<!\d)(\d{2,3})(?=kt)'), lambda m: str(int(m[1]) + 45)),
    ('気温', re.compile(r'(?:-|−)(\d{1,2})(?=℃)'), lambda m: f'-{int(m[1]) + 17}'),
    ('動く向き', re.compile(r'(?<![北南])東(?=へ|進)'), lambda m: '西'),
    ('気象状態', re.compile(r'VMC|IMC'), lambda m: 'IMC' if m[0] == 'VMC' else 'VMC'),
    ('気圧', re.compile(r'(?<!\d)(9[5-9]\d|10[0-4]\d)(?=hPa)'), lambda m: str(int(m[1]) - 22)),
)


def places(result):
    """(name, holder, key) of the texts that may get an error, one part of the document after the other."""
    study = result['study']
    yield from ((f"図 {c['id']}", c, 'finding') for c in result['charts'])
    yield from ((analysis.STUDY[k], study[k], 'text') for k in analysis.STUDY if k in study)
    yield from ((a['role'], a, 'explanation') for a in result['airports'])
    yield '経路', result['route'], 'explanation'


def plant(result):
    """(a copy with errors, [{'kind', 'where', 'right', 'wrong', 'number'?}]). Never two errors in one text."""
    result, planted, used = copy.deepcopy(result), [], set()
    for kind, pattern, wrong in TEXTS * EACH:
        for where, holder, key in places(result):
            m = None if where in used else pattern.search(holder[key])
            if m:
                bad = wrong(m)
                holder[key] = holder[key][:m.start()] + bad + holder[key][m.end():]
                near = lambda word: holder[key][max(0, m.start() - 12):m.start()] + word + holder[key][m.start() + len(bad):][:8]
                planted.append({'kind': kind, 'where': where, 'right': near(m[0]), 'wrong': near(bad), 'values': [m[0], bad]})
                used.add(where)
                break
    for mark in [m for m in result['study']['marks'] if m['kind'] in ('trough', 'jet', 'cold', 'vorticity')][:EACH]:
        for p in mark['points']:
            p['lon'] += SHIFT if p['lon'] < 135 else -SHIFT
        planted.append({'kind': '図の印', 'where': f"印{mark['number']}（{mark['label']}）", 'right': '元の位置', 'wrong': f'経度を{SHIFT}度ずらした位置', 'number': mark['number'], 'values': []})
    return result, planted


def names(issue, error):
    """Does this issue speak of this error?"""
    text = issue['where'] + ' ' + issue['problem']
    if 'number' in error:
        return bool(re.search(rf"(?:印|number|marks?)\D{{0,12}}0*{error['number']}(?!\d)", text))
    right, wrong = error['values']
    return wrong in text and (right in text or error['wrong'][-14:].strip() in text or error['where'] in text or error['where'].removeprefix('図 ') in text)


def run(document, folder, generate=providers.generate_json):
    """What each model said about the document with errors: {'planted': [...], 'models': [{'model', 'issues', 'found', 'seconds', 'usd'}]}."""
    result, planted = plant({k: v for k, v in document['result'].items() if k != 'by'})
    out = []
    with tempfile.TemporaryDirectory() as work:
        parts = analysis.parts_to_check(document, document['charts'], document['library'], result, folder, Path(work))
        for provider, model in contenders(document):
            calls, began, outer = [], time.time(), providers.meter()
            with providers.metered(lambda call: (calls.append(call), outer and outer(call))):
                found, _ = generate(provider, analysis.CHECK_SYSTEM, parts, analysis.CHECK_SCHEMA, 'checker_trial', model=model)
            issues = [i for i in found['issues'] if i['problem'].strip()]
            hits = [any(names(i, e) for i in issues) for e in planted]
            paid = [spending.dollars(c) for c in calls]
            out.append({'model': model, 'issues': issues, 'found': hits, 'other': sum(not any(names(i, e) for e in planted) for i in issues),
                        'seconds': round(time.time() - began), 'usd': None if None in paid else sum(paid)})
    return {'planted': [{k: v for k, v in e.items() if k != 'values'} for e in planted], 'models': out}
