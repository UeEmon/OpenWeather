"""The same problems every time: how many errors the organisation's own AI makes with its present model, settings and correction cases.

A problem is a practice document that an administrator has kept: its charts and data, frozen. For a run the own AI writes every
explanation anew, and the program counts what it has to take out, what it has to add, and how many planted errors the check finds.
What only a person can see is not counted. A run goes on while no document waits, one problem after the other, and gives way to one that does.
"""
import json
import logging
import re
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import analysis, cases, grounding, inhouse, providers, stages, trial

PROBLEM = re.compile(r'[0-9]{8}T[0-9]{6}-[0-9a-f]{6}')
MOST, RUNS = 30, 20
SETTINGS = ('model', 'check_model', 'effort', 'check_effort', 'limit', 'temperature', 'check_temperature')


class GaveWay(BaseException):
    """A document is waiting; this problem is begun again later. No Exception, because the steps of an analysis carry on after those."""


def count(result):
    """What the program found in one text: parts left without an explanation, sentences it took out, and things it had to add."""
    values = result['by']['values']
    bare = [name for name, held, key, *_ in grounding.parts(result) if held[key].startswith((grounding.LACKS, grounding.GONE))]
    return {'bare': bare, 'cut': [f"{v['sentence']}（{v['problem']}）" for v in values['cut']], 'added': [v['what'] for v in values['added']]}


def solve(document, folder, known=(), generate=providers.generate_json):
    """One problem: {'ok', 'cut', 'added', 'doubts', 'planted', 'found', 'other', 'seconds'}."""
    began, name = time.time(), inhouse.NAME
    try:
        result, checks = analysis.analyse(name, name, document, document['charts'], document['library'], folder, generate=generate, cases=known)
    except (analysis.AnalysisError, inhouse.Failed, providers.ProviderError) as exc:
        return {'ok': False, 'error': str(exc)[:200], 'seconds': round(time.time() - began)}
    out = {'ok': True, **count(result), 'doubts': len(checks[-1]['issues']) if checks else 0, 'seconds': round(time.time() - began)}
    wrong, planted = trial.plant({k: v for k, v in result.items() if k != 'by'})
    with tempfile.TemporaryDirectory() as work:
        drawn = analysis.drawn_marks(document['charts'], document, wrong, folder, Path(work))
        try:
            issues, _, lost = stages.check(name, document, document['charts'], document['library'], wrong, folder, Path(work), drawn, generate)
        except analysis.AnalysisError:
            return {**out, 'planted': len(planted), 'found': 0, 'other': 0, 'seconds': round(time.time() - began)}
    issues += grounding.asked([i for i in grounding.issues(wrong, document, document['charts']) if i['sure']])
    return {**out, 'planted': len(planted), 'found': sum(any(trial.names(i, e) for i in issues) for e in planted),
            'other': sum(not any(trial.names(i, e) for e in planted) for i in issues), 'seconds': round(time.time() - began)}


class Measure:
    def __init__(self, root, known=None):
        self.root, self.cases, self.lock = Path(root), known, threading.RLock()

    # ---- the problems ----
    def problems(self):
        out = []
        for path in sorted(self.root.iterdir()) if self.root.is_dir() else []:
            if PROBLEM.fullmatch(path.name):
                out.append({'id': path.name, **json.loads((path / 'about.json').read_text(encoding='utf-8'))})
        return out

    def keep(self, status, folder):
        """Freeze a practice document as a problem."""
        document = json.loads((folder / 'document.json').read_text(encoding='utf-8'))
        if status.get('practice') is not True or document.get('practice') is not True:
            raise ValueError('問題集に入れられるのは、練習用の資料だけです。')
        if status['step'] != 'done':
            raise ValueError('資料が完成してから、問題集に入れてください。')
        if any(i.get('verdict') == 'right' for i in (status.get('review') or {}).get('issues', [])):
            raise ValueError('「正しい指摘」のある資料は入れられません。訂正事例にすると、答えを見て解くことになり、精度を測れないためです。')
        with self.lock:
            if (self.root / status['id']).is_dir():
                raise ValueError('もう問題集に入っています。')
            if len(self.problems()) >= MOST:
                raise ValueError(f'問題集に入れられるのは{MOST}件までです。')
            self.root.mkdir(parents=True, exist_ok=True)
            part = self.root / ('part-' + secrets.token_hex(4))
            part.mkdir()
            try:
                for picture in folder.glob('*.png'):
                    if not re.search('-(?:marked|computed)$', picture.stem):
                        shutil.copyfile(picture, part / picture.name)
                for near in (n for c in document['charts'] for n in c.get('near') or []):
                    near.pop('marked', None)
                document = {k: v for k, v in document.items() if k not in ('result', 'checks', 'notices')}
                (part / 'document.json').write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
                about = {'names': document['request']['names'], 'etd': document['request']['etd'], 'weather': cases.weather(document)}
                (part / 'about.json').write_text(json.dumps(about, ensure_ascii=False), encoding='utf-8')
                part.rename(self.root / status['id'])
            except OSError:
                shutil.rmtree(part, ignore_errors=True)
                raise

    def drop(self, pid):
        with self.lock:
            if self.going():
                raise ValueError('試験中は、問題集を変えられません。')
            if not PROBLEM.fullmatch(pid) or not (self.root / pid).is_dir():
                raise ValueError('見つかりません。画面を読み込み直してください。')
            shutil.rmtree(self.root / pid)

    # ---- the runs ----
    def runs(self):
        try:
            return json.loads((self.root / 'runs.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            return []

    def write(self, runs):
        part = self.root / 'runs.part'
        part.write_text(json.dumps(runs, ensure_ascii=False), encoding='utf-8')
        part.replace(self.root / 'runs.json')

    def going(self):
        return next((r for r in self.runs() if r['state'] == 'running'), None)

    def begin(self, name, with_cases):
        with self.lock:
            if not providers.configured(inhouse.NAME):
                raise ValueError('試験は、部内の生成AIを使うときに行えます。')
            if not self.problems():
                raise ValueError('問題集が空です。練習用の資料を「問題集に入れる」で加えてください。')
            if self.going():
                raise ValueError('いま試験をしています。')
            now = inhouse.settings()
            run = {'id': secrets.token_hex(6), 'at': cases.now_jst(), 'by': re.sub('@.*', '', name), 'state': 'running', 'cases': bool(with_cases),
                   'settings': {k: now[k] for k in SETTINGS}, 'todo': [p['id'] for p in self.problems()], 'rows': []}
            self.write([run, *self.runs()][:RUNS])

    def change(self, rid, **changes):
        """None when the run was stopped or deleted in the meantime."""
        with self.lock:
            runs = self.runs()
            run = next((r for r in runs if r['id'] == rid), None)
            if run:
                run.update(changes)
                self.write(runs)
            return run

    def act(self, rid, what):
        with self.lock:
            run = next((r for r in self.runs() if r['id'] == rid), None)
            if not run or what == 'stop' and run['state'] != 'running':
                raise ValueError('見つかりません。画面を読み込み直してください。')
            if what == 'stop':
                self.change(rid, state='stopped')
            else:
                self.write([r for r in self.runs() if r['id'] != rid])

    def step(self, waiting=lambda: False, generate=providers.generate_json):
        """One problem of the run under way. waiting: whether a document wants the AI. Returns whether there was anything to do."""
        run = self.going()
        if not run:
            return False
        now = inhouse.settings()
        if {k: now[k] for k in SETTINGS} != {k: run['settings'].get(k, '') for k in SETTINGS} or not providers.configured(inhouse.NAME):
            self.change(run['id'], state='stopped', why='途中で部内の生成AIの設定が変わったため、止めました。')
            return True
        pid, folder = run['todo'][0], self.root / run['todo'][0]

        def polite(*args, **more):
            if waiting():
                raise GaveWay
            if (self.going() or {}).get('id') != run['id']:
                raise GaveWay
            return generate(*args, **more)
        try:
            document = json.loads((folder / 'document.json').read_text(encoding='utf-8'))
            known = self.cases.for_ai(inhouse.NAME, document, document['charts']) if run['cases'] and self.cases else []
            row = {'id': pid, 'cases': len(known), **solve(document, folder, known, polite)}
        except GaveWay:
            return True
        except Exception as exc:  # one problem must not hold up the others
            logging.exception('problem %s failed', pid)
            row = {'id': pid, 'ok': False, 'error': f'処理中にエラーが起きました（{type(exc).__name__}）。', 'seconds': 0}
        with self.lock:
            fresh = next((r for r in self.runs() if r['id'] == run['id']), None)
            if fresh and fresh['state'] == 'running':
                left = fresh['todo'][1:]
                self.change(run['id'], rows=[*fresh['rows'], row], todo=left, **({} if left else {'state': 'done', 'finished_at': cases.now_jst()}))
        return True

    def overview(self):
        names = {p['id']: p for p in self.problems()}
        return {'problems': list(names.values()), 'runs': [{**r, 'sum': total(r['rows'])} for r in self.runs()], 'usable': providers.configured(inhouse.NAME)}


def total(rows):
    good = [r for r in rows if r['ok']]
    add = lambda key: sum(len(v) if isinstance(v := r.get(key, 0), list) else v for r in good)
    return {'written': len(good), 'of': len(rows), **{k: add(k) for k in ('bare', 'cut', 'added', 'doubts', 'planted', 'found', 'other')}, 'seconds': round(sum(r['seconds'] for r in rows) / len(rows)) if rows else 0}
