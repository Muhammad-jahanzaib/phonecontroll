#!/usr/bin/env python3
"""
Task scheduler for PhoneDesk (Phase 5), built on APScheduler.

A schedule runs a saved workflow on chosen phones:
  once      at one date and time
  interval  every N minutes
  cron      a 5-field cron line, for example "0 9 * * 1-5" (09:00, Monday to Friday)

Each phone has its own queue and runs one workflow at a time, in the order
the jobs arrived. Steps that fail with a transient ADB error (unplugged,
offline, timeout) are retried. Every run is kept in the history with a
per-phone and per-step log.

Times are in the computer's local time zone.
"""

import json
import logging
import queue
import threading
import uuid
from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from flask import Blueprint, g, jsonify, request
from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text

import auth_telemetry as auth
import governance
from database import Base, Phone, Session, Workflow, create_all

logger = logging.getLogger(__name__)

scheduler_bp = Blueprint('scheduler', __name__)

TRIGGER_TYPES = ('once', 'interval', 'cron')
MIN_INTERVAL_MINUTES = 1
MAX_RETRIES = 5
LOCK_WAIT_SECONDS = 120    # how long a queued job waits for a phone that someone is using

_status_provider = lambda: {}
_scheduler = BackgroundScheduler(job_defaults={'coalesce': True, 'max_instances': 1, 'misfire_grace_time': 300})


class ScheduleError(ValueError):
    pass


# ====================================================================
# Models
# ====================================================================

class Schedule(Base):
    __tablename__ = 'schedules'

    id = Column(Integer, primary_key=True)
    name = Column(String, unique=True, nullable=False)
    workflow_id = Column(Integer, nullable=False)
    targets_json = Column(Text, nullable=False, default='{}')    # {"serials": [...]} | {"group": "..."} | {"all_online": true}
    trigger_type = Column(String, nullable=False)
    trigger_json = Column(Text, nullable=False, default='{}')    # {"run_at": iso} | {"minutes": n} | {"cron": "..."}
    enabled = Column(Boolean, default=True)
    max_retries = Column(Integer, default=2)
    retry_delay_seconds = Column(Integer, default=10)
    created_by = Column(String, default='local')
    created_at = Column(DateTime, default=datetime.now)
    last_run_at = Column(DateTime, nullable=True)

    def to_dict(self):
        job = _scheduler.get_job(job_id(self.id)) if _scheduler.running else None
        next_run = job.next_run_time if job is not None else None
        return {
            'id': self.id,
            'name': self.name,
            'workflow_id': self.workflow_id,
            'targets': json.loads(self.targets_json or '{}'),
            'trigger_type': self.trigger_type,
            'trigger': json.loads(self.trigger_json or '{}'),
            'trigger_text': describe_trigger(self.trigger_type, json.loads(self.trigger_json or '{}')),
            'enabled': bool(self.enabled),
            'max_retries': self.max_retries,
            'retry_delay_seconds': self.retry_delay_seconds,
            'created_by': self.created_by,
            'last_run_at': self.last_run_at.isoformat() if self.last_run_at else None,
            'next_run_at': next_run.replace(tzinfo=None).isoformat(timespec='seconds') if next_run else None,
        }


class WorkflowRun(Base):
    __tablename__ = 'workflow_runs'

    id = Column(Integer, primary_key=True)
    schedule_id = Column(Integer, nullable=True, index=True)
    schedule_name = Column(String, default='')
    workflow_id = Column(Integer, nullable=True)
    workflow_name = Column(String, default='')
    trigger = Column(String, default='schedule')     # schedule | manual
    started_by = Column(String, default='')
    started_at = Column(DateTime, default=datetime.now)
    finished_at = Column(DateTime, nullable=True)
    status = Column(String, default='running')       # running | success | partial | failed | skipped
    note = Column(String, default='')

    def to_dict(self):
        return {
            'id': self.id, 'schedule_id': self.schedule_id, 'schedule_name': self.schedule_name,
            'workflow_id': self.workflow_id, 'workflow_name': self.workflow_name, 'trigger': self.trigger,
            'started_by': self.started_by, 'status': self.status, 'note': self.note or '',
            'started_at': self.started_at.isoformat(timespec='seconds') if self.started_at else None,
            'finished_at': self.finished_at.isoformat(timespec='seconds') if self.finished_at else None,
        }


class RunDevice(Base):
    __tablename__ = 'workflow_run_devices'

    id = Column(Integer, primary_key=True)
    run_id = Column(Integer, index=True)
    serial = Column(String, index=True)
    status = Column(String, default='queued')        # queued | running | success | failed
    queued_at = Column(DateTime, default=datetime.now)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    steps_run = Column(Integer, default=0)
    steps_total = Column(Integer, default=0)
    retries = Column(Integer, default=0)
    error = Column(Text, default='')
    log_json = Column(Text, default='[]')

    def to_dict(self, full=False):
        data = {
            'serial': self.serial, 'status': self.status, 'steps_run': self.steps_run,
            'steps_total': self.steps_total, 'retries': self.retries, 'error': self.error or '',
            'queued_at': self.queued_at.isoformat(timespec='seconds') if self.queued_at else None,
            'started_at': self.started_at.isoformat(timespec='seconds') if self.started_at else None,
            'finished_at': self.finished_at.isoformat(timespec='seconds') if self.finished_at else None,
        }
        if full:
            data['steps'] = json.loads(self.log_json or '[]')
        return data


# ====================================================================
# Per-device queues
# ====================================================================

class DeviceQueues:
    """One worker thread and one FIFO queue per phone."""

    def __init__(self):
        self._guard = threading.Lock()
        self._queues = {}    # serial -> {'queue', 'current', 'waiting': [labels]}

    def submit(self, serial, label, job):
        with self._guard:
            entry = self._queues.get(serial)
            if entry is None:
                entry = {'queue': queue.Queue(), 'current': None, 'waiting': []}
                self._queues[serial] = entry
                threading.Thread(target=self._work, args=(serial, entry), daemon=True).start()
            entry['waiting'].append(label)
            entry['queue'].put((label, job))

    def _work(self, serial, entry):
        while True:
            label, job = entry['queue'].get()
            with self._guard:
                if label in entry['waiting']:
                    entry['waiting'].remove(label)
                entry['current'] = label
            try:
                job()
            except Exception as e:
                logger.error(f"Queued job {label} on {serial} crashed: {e}")
            finally:
                with self._guard:
                    entry['current'] = None

    def snapshot(self):
        with self._guard:
            return [{'serial': s, 'running': e['current'], 'waiting': list(e['waiting'])}
                    for s, e in sorted(self._queues.items()) if e['current'] or e['waiting']]


queues = DeviceQueues()


# ====================================================================
# Triggers
# ====================================================================

def job_id(schedule_id):
    return f'schedule-{schedule_id}'


def build_trigger(trigger_type, config):
    """Returns an APScheduler trigger, or raises ScheduleError with a plain reason."""
    if trigger_type == 'once':
        try:
            run_at = datetime.fromisoformat(str(config.get('run_at')))
        except (TypeError, ValueError):
            raise ScheduleError('run_at must be a date and time, for example 2026-12-01T09:30')
        return DateTrigger(run_date=run_at.replace(tzinfo=None))
    if trigger_type == 'interval':
        try:
            minutes = float(config.get('minutes'))
        except (TypeError, ValueError):
            raise ScheduleError('minutes must be a number')
        if minutes < MIN_INTERVAL_MINUTES:
            raise ScheduleError(f'The shortest interval is {MIN_INTERVAL_MINUTES} minute')
        return IntervalTrigger(seconds=int(minutes * 60))
    if trigger_type == 'cron':
        expression = str(config.get('cron') or '').strip()
        try:
            return CronTrigger.from_crontab(expression)
        except (ValueError, TypeError) as e:
            raise ScheduleError(f'Cron line is not valid (need 5 fields, for example "0 9 * * *"): {e}')
    raise ScheduleError('trigger_type must be once, interval or cron')


def describe_trigger(trigger_type, config):
    if trigger_type == 'once':
        return f"once at {str(config.get('run_at', '')).replace('T', ' ')}"
    if trigger_type == 'interval':
        minutes = config.get('minutes')
        return f'every {minutes:g} minutes' if isinstance(minutes, (int, float)) else f'every {minutes} minutes'
    return f"cron {config.get('cron', '')}"


def register_job(schedule):
    """(Re)register the APScheduler job for a schedule row."""
    jid = job_id(schedule.id)
    if _scheduler.get_job(jid):
        _scheduler.remove_job(jid)
    if not schedule.enabled:
        return
    config = json.loads(schedule.trigger_json or '{}')
    if schedule.trigger_type == 'once':
        try:
            if datetime.fromisoformat(str(config.get('run_at'))).replace(tzinfo=None) <= datetime.now():
                return     # a one-time schedule whose time has passed
        except (TypeError, ValueError):
            return
    _scheduler.add_job(fire_schedule, build_trigger(schedule.trigger_type, config), id=jid, args=[schedule.id])


# ====================================================================
# Running
# ====================================================================

def online_serials():
    try:
        return set((_status_provider() or {}).keys())
    except Exception:
        return set()


def resolve_targets(targets, owner):
    """Serials a schedule means right now, limited to what its owner may control."""
    who = auth.actor_by_name(owner)
    if targets.get('all_online'):
        wanted = sorted(online_serials())
    elif targets.get('group'):
        session = Session()
        try:
            wanted = [p.serial for p in session.query(Phone).filter_by(group=targets['group']).all()]
        finally:
            session.close()
    else:
        wanted = [str(s) for s in targets.get('serials') or []]
    wanted = list(dict.fromkeys(wanted))
    return auth.controllable_serials(wanted, who), [s for s in wanted if not auth.can_control(s, who)]


def start_run(workflow_id, workflow_name, steps, serials, started_by, trigger='manual',
              schedule=None, max_retries=0, retry_delay=10, note=''):
    """Create a run, put one job per phone on the device queues, return the run id."""
    session = Session()
    try:
        run = WorkflowRun(schedule_id=schedule.id if schedule else None,
                          schedule_name=schedule.name if schedule else '',
                          workflow_id=workflow_id, workflow_name=workflow_name, trigger=trigger,
                          started_by=started_by, note=note,
                          status='running' if serials else 'skipped')
        if not serials:
            run.finished_at = datetime.now()
            run.note = note or 'No phones to run on'
        session.add(run)
        session.commit()
        run_id = run.id
        for serial in serials:
            session.add(RunDevice(run_id=run_id, serial=serial, steps_total=len(steps)))
        session.commit()
    finally:
        session.close()

    actor_name = f'schedule:{schedule.name}' if schedule else started_by
    lock_owner = schedule.created_by if schedule else started_by
    label = f"run #{run_id} {workflow_name}"
    for serial in serials:
        queues.submit(serial, label, lambda s=serial: _run_device(run_id, s, steps, lock_owner, actor_name, label,
                                                                   max_retries, retry_delay))
    return run_id


def _run_device(run_id, serial, steps, lock_owner, actor_name, label, max_retries, retry_delay):
    _update_device(run_id, serial, status='running', started_at=datetime.now())
    try:
        result = governance.run_on_device(lock_owner, serial, steps, label, max_retries=max_retries,
                                          retry_delay=retry_delay, lock_wait=LOCK_WAIT_SECONDS,
                                          token=f'{run_id}-{serial}-{uuid.uuid4().hex[:8]}')
    except Exception as e:
        logger.error(f"{label} on {serial} crashed: {e}")
        result = {'success': False, 'error': f'{type(e).__name__}: {e}', 'steps_run': 0, 'retries': 0, 'results': []}
    governance.audit(actor_name, serial, 'schedule.run', result['success'], label, result.get('error'))
    _update_device(run_id, serial, status='success' if result['success'] else 'failed',
                   finished_at=datetime.now(), steps_run=result.get('steps_run', 0),
                   retries=result.get('retries', 0), error=result.get('error') or '',
                   log_json=json.dumps(result.get('results', []), default=str))
    _finish_run_if_done(run_id)


def _update_device(run_id, serial, **fields):
    session = Session()
    try:
        row = session.query(RunDevice).filter_by(run_id=run_id, serial=serial).first()
        if row is not None:
            for key, value in fields.items():
                setattr(row, key, value)
            session.commit()
    finally:
        session.close()


def _finish_run_if_done(run_id):
    session = Session()
    try:
        devices = session.query(RunDevice).filter_by(run_id=run_id).all()
        if any(d.status in ('queued', 'running') for d in devices):
            return
        run = session.get(WorkflowRun, run_id)
        if run is None or run.finished_at is not None:
            return
        passed = sum(1 for d in devices if d.status == 'success')
        run.status = 'success' if passed == len(devices) else 'failed' if passed == 0 else 'partial'
        run.finished_at = datetime.now()
        session.commit()
    finally:
        session.close()


def fire_schedule(schedule_id, started_by=None):
    """Called by APScheduler (or run-now). Returns the run id, or None."""
    session = Session()
    try:
        schedule = session.get(Schedule, schedule_id)
        if schedule is None:
            return None
        workflow = session.get(Workflow, schedule.workflow_id)
        schedule.last_run_at = datetime.now()
        session.commit()
        session.refresh(schedule)
        session.expunge(schedule)
        workflow_name = workflow.name if workflow else '(deleted workflow)'
        steps = workflow.steps if workflow else []
    finally:
        session.close()

    trigger = 'manual' if started_by else 'schedule'
    starter = started_by or f'schedule:{schedule.name}'
    if not steps:
        return start_run(schedule.workflow_id, workflow_name, [], [], starter, trigger, schedule,
                         note='The workflow was deleted or has no steps')
    try:
        governance.check_steps_allowed(steps)
    except governance.GovernanceError as e:
        governance.audit(starter, None, 'schedule.run', False, schedule.name, str(e))
        return start_run(schedule.workflow_id, workflow_name, steps, [], starter, trigger, schedule, note=str(e))

    serials, denied = resolve_targets(json.loads(schedule.targets_json or '{}'), schedule.created_by)
    note = f"{len(denied)} phone(s) skipped: not in the owner's device groups" if denied else ''
    return start_run(schedule.workflow_id, workflow_name, steps, serials, starter, trigger, schedule,
                     max_retries=schedule.max_retries, retry_delay=schedule.retry_delay_seconds, note=note)


# ====================================================================
# Flask wiring
# ====================================================================

def init_app(app, status_provider):
    global _status_provider
    _status_provider = status_provider
    create_all()
    app.register_blueprint(scheduler_bp)

    # Runs that were in progress when the server stopped can never finish
    session = Session()
    try:
        for run in session.query(WorkflowRun).filter_by(status='running').all():
            run.status, run.finished_at, run.note = 'failed', datetime.now(), 'Server restarted during the run'
        for device in session.query(RunDevice).filter(RunDevice.status.in_(('queued', 'running'))).all():
            device.status, device.error = 'failed', 'Server restarted during the run'
        session.commit()
        schedules = session.query(Schedule).all()
        if not _scheduler.running:
            _scheduler.start()
        for schedule in schedules:
            try:
                register_job(schedule)
            except Exception as e:
                logger.error(f"Could not load schedule {schedule.name}: {e}")
    finally:
        session.close()


# ====================================================================
# API
# ====================================================================

def _bad(message, code=400):
    return jsonify({'success': False, 'error': message}), code


def _apply(schedule, data, session, creating):
    """Validate request data onto a schedule row. Raises ScheduleError."""
    if creating or 'name' in data:
        name = str(data.get('name') or '').strip()
        if not name:
            raise ScheduleError('name is required')
        clash = session.query(Schedule).filter(Schedule.name == name).first()
        if clash is not None and clash.id != schedule.id:
            raise ScheduleError(f'A schedule named "{name}" already exists')
        schedule.name = name
    if creating or 'workflow_id' in data:
        try:
            workflow = session.get(Workflow, int(data.get('workflow_id')))
        except (TypeError, ValueError):
            workflow = None
        if workflow is None:
            raise ScheduleError('workflow_id does not match a saved workflow')
        schedule.workflow_id = workflow.id
    if creating or 'targets' in data or any(k in data for k in ('serials', 'group', 'all_online')):
        source = data.get('targets') if isinstance(data.get('targets'), dict) else data
        if source.get('all_online'):
            targets = {'all_online': True}
        elif source.get('group'):
            targets = {'group': str(source['group'])}
        elif source.get('serials'):
            targets = {'serials': [str(s) for s in source['serials']]}
        else:
            raise ScheduleError('Choose phones: serials, group or all_online')
        if 'group' in targets and not auth.can_use_group(targets['group']):
            raise ScheduleError(f"Device group \"{targets['group']}\" is not assigned to you")
        denied = [s for s in targets.get('serials', []) if not auth.can_control(s)]
        if denied:
            raise ScheduleError('Not in your device groups: ' + ', '.join(denied[:5]))
        schedule.targets_json = json.dumps(targets)
    if creating or 'trigger_type' in data or 'trigger' in data:
        trigger_type = data.get('trigger_type', schedule.trigger_type)
        config = data.get('trigger') if isinstance(data.get('trigger'), dict) else json.loads(schedule.trigger_json or '{}')
        build_trigger(trigger_type, config)      # validates
        if trigger_type == 'once' and datetime.fromisoformat(str(config['run_at'])).replace(tzinfo=None) <= datetime.now():
            raise ScheduleError('run_at is in the past')
        schedule.trigger_type, schedule.trigger_json = trigger_type, json.dumps(config)
    if 'enabled' in data:
        schedule.enabled = bool(data['enabled'])
    for key, low, high in (('max_retries', 0, MAX_RETRIES), ('retry_delay_seconds', 0, 300)):
        if key in data:
            try:
                value = int(data[key])
            except (TypeError, ValueError):
                raise ScheduleError(f'{key} must be a whole number')
            if not low <= value <= high:
                raise ScheduleError(f'{key} must be between {low} and {high}')
            setattr(schedule, key, value)


@scheduler_bp.route('/api/schedules', methods=['GET'])
def list_schedules():
    session = Session()
    try:
        workflows = {w.id: w.name for w in session.query(Workflow).all()}
        rows = []
        for schedule in session.query(Schedule).order_by(Schedule.name).all():
            data = schedule.to_dict()
            data['workflow_name'] = workflows.get(schedule.workflow_id, '(deleted workflow)')
            rows.append(data)
    finally:
        session.close()
    return jsonify({'success': True, 'schedules': rows, 'now': datetime.now().isoformat(timespec='seconds'),
                    'trigger_types': list(TRIGGER_TYPES)})


@scheduler_bp.route('/api/schedules', methods=['POST'])
def create_schedule():
    data = request.get_json(silent=True) or {}
    session = Session()
    try:
        schedule = Schedule(created_by=auth.actor_name())
        try:
            _apply(schedule, data, session, creating=True)
        except ScheduleError as e:
            return _bad(str(e), 409 if 'already exists' in str(e) else 400)
        session.add(schedule)
        session.commit()
        register_job(schedule)
        result = schedule.to_dict()
    finally:
        session.close()
    return jsonify({'success': True, 'schedule': result}), 201


@scheduler_bp.route('/api/schedules/<int:schedule_id>', methods=['PUT'])
def update_schedule(schedule_id):
    data = request.get_json(silent=True) or {}
    session = Session()
    try:
        schedule = session.get(Schedule, schedule_id)
        if schedule is None:
            return _bad('Schedule not found', 404)
        try:
            _apply(schedule, data, session, creating=False)
        except ScheduleError as e:
            session.rollback()
            return _bad(str(e), 409 if 'already exists' in str(e) else 400)
        session.commit()
        register_job(schedule)
        result = schedule.to_dict()
    finally:
        session.close()
    return jsonify({'success': True, 'schedule': result})


@scheduler_bp.route('/api/schedules/<int:schedule_id>', methods=['DELETE'])
def delete_schedule(schedule_id):
    session = Session()
    try:
        schedule = session.get(Schedule, schedule_id)
        if schedule is None:
            return _bad('Schedule not found', 404)
        if _scheduler.get_job(job_id(schedule_id)):
            _scheduler.remove_job(job_id(schedule_id))
        # Keep the history (it still shows the schedule's name) but unlink it,
        # so a later schedule that gets the same id does not inherit these runs
        session.query(WorkflowRun).filter_by(schedule_id=schedule_id).update({'schedule_id': None})
        session.delete(schedule)
        session.commit()
    finally:
        session.close()
    return jsonify({'success': True})


@scheduler_bp.route('/api/schedules/<int:schedule_id>/run', methods=['POST'])
def run_schedule_now(schedule_id):
    """Start a schedule's workflow right now, through the device queues."""
    session = Session()
    try:
        if session.get(Schedule, schedule_id) is None:
            return _bad('Schedule not found', 404)
    finally:
        session.close()
    run_id = fire_schedule(schedule_id, started_by=auth.actor_name())
    return jsonify({'success': True, 'run_id': run_id}), 202


@scheduler_bp.route('/api/schedules/runs', methods=['GET'])
def list_runs():
    try:
        limit = max(1, min(int(request.args.get('limit', 50)), 200))
    except ValueError:
        limit = 50
    session = Session()
    try:
        query = session.query(WorkflowRun)
        if request.args.get('schedule_id', '').isdigit():
            query = query.filter(WorkflowRun.schedule_id == int(request.args['schedule_id']))
        if request.args.get('status'):
            query = query.filter(WorkflowRun.status == request.args['status'])
        runs = []
        for run in query.order_by(WorkflowRun.id.desc()).limit(limit).all():
            devices = session.query(RunDevice).filter_by(run_id=run.id).all()
            data = run.to_dict()
            data['devices_total'] = len(devices)
            data['devices_passed'] = sum(1 for d in devices if d.status == 'success')
            data['devices_failed'] = sum(1 for d in devices if d.status == 'failed')
            data['retries'] = sum(d.retries or 0 for d in devices)
            runs.append(data)
    finally:
        session.close()
    return jsonify({'success': True, 'runs': runs})


@scheduler_bp.route('/api/schedules/runs/<int:run_id>', methods=['GET'])
def get_run(run_id):
    session = Session()
    try:
        run = session.get(WorkflowRun, run_id)
        if run is None:
            return _bad('Run not found', 404)
        data = run.to_dict()
        data['devices'] = [d.to_dict(full=True) for d in session.query(RunDevice).filter_by(run_id=run_id).all()
                           if auth.can_view(d.serial)]
    finally:
        session.close()
    return jsonify({'success': True, 'run': data})


@scheduler_bp.route('/api/scheduler/queues', methods=['GET'])
def get_queues():
    rows = [q for q in queues.snapshot() if auth.can_view(q['serial'])]
    return jsonify({'success': True, 'queues': rows, 'scheduler_running': _scheduler.running})
