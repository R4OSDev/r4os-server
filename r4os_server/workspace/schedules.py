"""Durable daily triggers; only the existing worker jobs perform remote work."""
from datetime import datetime, time, timedelta, timezone
import json
import logging
import threading
from zoneinfo import ZoneInfo

from . import catalog
from .process import scrub
from .store import Conflict, NoUpdates


DEFAULTS = (
    ('repository-refresh-daily', 'Repository Refresh', 'refresh_all', '00:00'),
    ('repository-update-daily', 'Repository Update all', 'update_all', '01:00'),
)
ZONE = 'Europe/Berlin'
INTERVAL = 15


def initialize(db):
    # Called inside Store's migration transaction; deliberately does not seed jobs.
    db.execute("""CREATE TABLE IF NOT EXISTS job_schedules(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
        time_of_day TEXT NOT NULL, timezone TEXT NOT NULL,
        next_run TEXT NOT NULL, created TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS scheduled_runs(
        schedule_id TEXT NOT NULL REFERENCES job_schedules(id),
        local_date TEXT NOT NULL, scheduled_for TEXT NOT NULL,
        status TEXT NOT NULL, job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
        detail TEXT NOT NULL DEFAULT '', checked_at TEXT NOT NULL,
        PRIMARY KEY(schedule_id,local_date))""")


def clock(at=None):
    value = at if at is not None else datetime.now(timezone.utc)
    if value.tzinfo is None:
        raise ValueError('A timezone-aware scheduler time is required.')
    return value.astimezone(timezone.utc)


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec='seconds')


def occurrence(schedule, day):
    return datetime.combine(day, time.fromisoformat(schedule['time_of_day']),
                            ZoneInfo(schedule['timezone'])).astimezone(timezone.utc)


def next_run(schedule, at):
    day = at.astimezone(ZoneInfo(schedule['timezone'])).date()
    due = occurrence(schedule, day)
    return due if due > at else occurrence(schedule, day + timedelta(days=1))


def ensure_defaults(store, at=None):
    """Seed once at worker startup, starting strictly in the future."""
    at = clock(at)
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for key, name, kind, when in DEFAULTS:
            schedule = {'time_of_day': when, 'timezone': ZONE}
            db.execute('INSERT OR IGNORE INTO job_schedules VALUES(?,?,?,?,?,?,?)',
                       (key, name, kind, when, ZONE, stamp(next_run(schedule, at)), stamp(at)))


def tick(store, at=None):
    """Atomically record each local day and enqueue its normal manual action."""
    at = clock(at)
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        schedules = db.execute('SELECT * FROM job_schedules WHERE next_run<=? ORDER BY next_run,id',
                               (stamp(at),)).fetchall()
        for schedule in schedules:
            # Recover at most the latest missed occurrence, never a backlog of days.
            day = at.astimezone(ZoneInfo(schedule['timezone'])).date()
            if occurrence(schedule, day) > at:
                day -= timedelta(days=1)
            due, local_date = stamp(occurrence(schedule, day)), day.isoformat()
            db.execute("""UPDATE scheduled_runs SET status='skipped',
                detail='Superseded by the next daily occurrence.',checked_at=?
                WHERE schedule_id=? AND status='waiting' AND local_date<?""",
                       (stamp(at), schedule['id'], local_date))
            db.execute("""INSERT OR IGNORE INTO scheduled_runs
                (schedule_id,local_date,scheduled_for,status,checked_at) VALUES(?,?,?,'waiting',?)""",
                       (schedule['id'], local_date, due, stamp(at)))
            run = db.execute('SELECT * FROM scheduled_runs WHERE schedule_id=? AND local_date=?',
                             (schedule['id'], local_date)).fetchone()
            following = stamp(next_run(schedule, at))
            if run['status'] != 'waiting':
                db.execute('UPDATE job_schedules SET next_run=? WHERE id=?', (following, schedule['id']))
                continue
            job_id, detail = None, ''
            try:
                if schedule['kind'] == 'refresh_all':
                    job = catalog.request_refresh_all(store, connection=db)
                elif schedule['kind'] == 'update_all':
                    job = store.enqueue('update_all', connection=db)
                else:
                    raise ValueError('Unsupported scheduled action.')
                status, job_id = 'queued', job['id']
            except Conflict as error:
                status, detail, following = 'waiting', scrub(str(error)), due
            except NoUpdates:
                status, detail = 'skipped', 'No updates available.'
            except ValueError as error:
                status, detail = 'failed', scrub(str(error))
            db.execute("""UPDATE scheduled_runs SET status=?,job_id=?,detail=?,checked_at=?
                WHERE schedule_id=? AND local_date=?""",
                       (status, job_id, detail[:2000], stamp(at), schedule['id'], local_date))
            db.execute('UPDATE job_schedules SET next_run=? WHERE id=?', (following, schedule['id']))
        db.execute("INSERT INTO kv VALUES('scheduler',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (json.dumps({'heartbeat': at.timestamp()}),))


def snapshot(store, at=None):
    """Read schedules and live outcomes without dispatching or contacting GitHub."""
    at = clock(at)
    items = []
    with store.connect() as db:
        for row in db.execute('SELECT * FROM job_schedules ORDER BY time_of_day,id').fetchall():
            item = dict(row)
            run = db.execute('SELECT * FROM scheduled_runs WHERE schedule_id=? ORDER BY local_date DESC LIMIT 1',
                             (row['id'],)).fetchone()
            last = dict(run) if run else None
            if last:
                last['detail'] = scrub(last['detail'])
                job = db.execute('SELECT * FROM jobs WHERE id=?', (last['job_id'],)).fetchone()
                if job:
                    children = dict(db.execute("""SELECT status,COUNT(*) FROM jobs
                        WHERE json_extract(payload,'$.batch_id')=? GROUP BY status""", (job['id'],)).fetchall())
                    result = json.loads(job['result'])
                    last['status'] = job['status']
                    last['detail'] = scrub(job['error']) or scrub(job['phase'])
                    if job['status'] == 'completed':
                        issues = (result.get('failed', 0) or result.get('skipped') or
                                  any(c.get('status') == 'failed' for c in result.get('connections', [])) or
                                  any(children.get(s) for s in ('failed', 'interrupted', 'cancelled')))
                        if any(children.get(s) for s in ('queued', 'running')):
                            last.update(status='running', detail='Repository refresh jobs are still active.')
                        elif issues:
                            last.update(status='incomplete', detail='Completed with issues. See the job log.')
                        else:
                            last['detail'] = 'Completed.'
                    last['children'] = children
                elif last['status'] == 'queued':
                    last.update(status='unavailable', detail='The job record is no longer available.')
            item['last_run'] = last
            items.append(item)
        pulse = db.execute("SELECT value FROM kv WHERE key='scheduler'").fetchone()
    heartbeat = json.loads(pulse[0]).get('heartbeat') if pulse else None
    return {'schedules': items, 'scheduler_available': heartbeat is not None and 0 <= at.timestamp() - heartbeat < 90}


def start(store, stopped):
    ensure_defaults(store)

    def run():
        while not stopped.is_set():
            try:
                tick(store)
            except Exception as error:
                logging.error('Job scheduler failed: %s', scrub(str(error)))
            stopped.wait(INTERVAL)

    thread = threading.Thread(target=run, name='workspace-scheduler', daemon=True)
    thread.start()
    return thread
