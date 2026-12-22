"""SQLite snapshots of the collected datasets, their schedule and the operator's settings."""
import contextlib
import datetime as dt
import json
import sqlite3
import time
from pathlib import Path

SOURCES = json.loads((Path(__file__).parent / 'sources.json').read_text(encoding='utf-8'))
SCHEDULED = [k for k, s in SOURCES.items() if not s.get('on_demand')]


def utc(stamp):
    return dt.datetime.fromtimestamp(stamp, dt.timezone.utc).isoformat(timespec='seconds') if stamp else None


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS dataset(kind TEXT PRIMARY KEY, payload TEXT, fetched REAL, attempted REAL, '
                       'error TEXT, failures INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0)')
            db.execute('CREATE TABLE IF NOT EXISTS setting(kind TEXT PRIMARY KEY, enabled INTEGER NOT NULL, interval INTEGER NOT NULL)')

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def setting(self, kind):
        with self.connect() as db:
            row = db.execute('SELECT enabled, interval FROM setting WHERE kind=?', (kind,)).fetchone()
        return (bool(row[0]), row[1]) if row else (SOURCES[kind]['enabled'], SOURCES[kind]['collection_interval_seconds'])

    def change(self, kind, data):
        if kind not in SCHEDULED:
            raise ValueError('変更できないデータです。')
        if not isinstance(data, dict) or set(data) != {'enabled', 'interval_seconds'} or not isinstance(data['enabled'], bool):
            raise ValueError('enabledとinterval_secondsを指定してください。')
        low, high = (SOURCES[kind][f'{end}imum_collection_interval_seconds'] for end in ('min', 'max'))
        if type(data['interval_seconds']) is not int or not low <= data['interval_seconds'] <= high:
            raise ValueError(f'取得間隔は{low // 60}〜{high // 60}分で指定してください。')
        with self.connect() as db:
            db.execute('INSERT INTO setting VALUES (?,?,?) ON CONFLICT(kind) DO UPDATE SET enabled=excluded.enabled, interval=excluded.interval',
                       (kind, data['enabled'], data['interval_seconds']))
            db.execute('UPDATE dataset SET due=0 WHERE kind=?', (kind,))

    def due(self, now=None):
        now = time.time() if now is None else now
        with self.connect() as db:
            planned = dict(db.execute('SELECT kind, due FROM dataset'))
        return [k for k in SCHEDULED if self.setting(k)[0] and planned.get(k, 0) <= now]

    def save(self, kind, payload, now=None):
        now = time.time() if now is None else now
        with self.connect() as db:
            db.execute('INSERT INTO dataset(kind,payload,fetched,attempted,error,failures,due) VALUES (?,?,?,?,NULL,0,?) ON CONFLICT(kind) DO UPDATE '
                       'SET payload=excluded.payload, fetched=excluded.fetched, attempted=excluded.attempted, error=NULL, failures=0, due=excluded.due',
                       (kind, json.dumps(payload, ensure_ascii=False, allow_nan=False), now, now, now + self.setting(kind)[1]))

    def fail(self, kind, error, retry_after=0, now=None):
        """Keep the last good payload; retry with backoff, never sooner than the provider asks."""
        now = time.time() if now is None else now
        with self.connect() as db:
            row = db.execute('SELECT failures FROM dataset WHERE kind=?', (kind,)).fetchone()
            failures = (row[0] if row else 0) + 1
            wait = max(min(self.setting(kind)[1], 60 * 2 ** min(failures - 1, 6)), min(retry_after, 86400))
            db.execute('INSERT INTO dataset(kind,attempted,error,failures,due) VALUES (?,?,?,?,?) ON CONFLICT(kind) DO UPDATE '
                       'SET attempted=excluded.attempted, error=excluded.error, failures=excluded.failures, due=excluded.due',
                       (kind, now, error, failures, now + wait))

    def read(self, kind):
        """The last good payload with its age, or None when nothing was ever collected."""
        with self.connect() as db:
            row = db.execute('SELECT payload, fetched FROM dataset WHERE kind=?', (kind,)).fetchone()
        if not row or row[0] is None:
            return None
        return {**json.loads(row[0]), 'fetched_at': utc(row[1]), 'stale': self.is_stale(kind, row[1])}

    def is_stale(self, kind, fetched):
        return time.time() - fetched > max(3600, 2 * self.setting(kind)[1])

    def status(self):
        with self.connect() as db:
            rows = {r[0]: r[1:] for r in db.execute('SELECT kind, fetched, attempted, error, failures, due FROM dataset')}
        out = {}
        for kind, source in SOURCES.items():
            info = {k: source.get(k) for k in ('name', 'attribution', 'license', 'terms_urls', 'provider_update_schedule', 'notes', 'reviewed_on')}
            if kind in SCHEDULED:
                enabled, interval = self.setting(kind)
                fetched, attempted, error, failures, due = rows.get(kind, (None, None, None, 0, 0))
                state = 'off' if not enabled else 'missing' if not fetched else 'stale' if self.is_stale(kind, fetched) else 'failing' if error else 'ok'
                info.update(state=state, enabled=enabled, interval_seconds=interval, fetched_at=utc(fetched), attempted_at=utc(attempted),
                            error=error, failures=failures, next_at=utc(due), min_seconds=source['minimum_collection_interval_seconds'],
                            max_seconds=source['maximum_collection_interval_seconds'])
            else:
                info.update(state='on_demand')
            out[kind] = info
        return out
