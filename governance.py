#!/usr/bin/env python3
"""
Governance for PhoneDesk (Phase 4): device locks, allowed-apps whitelist,
approval mode, audit log and clipboard.

Locks
  Each phone has two slots.
    manual  held by an operator who has the phone open for control (short
            lease, renewed by the browser while the control window is open)
    run     held by a workflow or scheduled run while it is working
  A different user is blocked by either slot. Two runs can never hold the
  same phone at once, whoever started them.

Every action is written to the audit log: who, device, action, time, result.
Typed text and clipboard contents are not stored, only their length.
"""

import json
import logging
import random
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from flask import Blueprint, g, jsonify, request
from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text

import app_inspector
import auth_telemetry as auth
import ui_engine
from database import Base, Session, create_all, get_setting, set_setting

logger = logging.getLogger(__name__)

governance_bp = Blueprint('governance', __name__)

DEFAULT_SETTINGS = {
    'whitelist_enabled': False,
    'allowed_packages': [],
    'approval_mode': False,
}
MANUAL_LOCK_SECONDS = 60
RUN_LOCK_SECONDS = 3600

# Requests on a phone that never count as "controlling" it
LOCK_EXEMPT_SUFFIXES = ('/stream/start', '/stream/stop', '/stream/settings', '/lock')

TRANSIENT_ERROR = re.compile(
    r"device '?[\w.:-]*'? ?not found|device offline|not connected|not reachable|no devices|"
    r"adb.*(closed|timeout)|timed out|connection (reset|refused|aborted)|"
    r"ConnectError|ConnectionError|AdbError|BrokenPipe|RemoteDisconnected|HTTPError",
    re.I
)

_status_provider = lambda: {}


class GovernanceError(RuntimeError):
    def __init__(self, message, code=403):
        super().__init__(message)
        self.code = code


# ====================================================================
# Models
# ====================================================================

class AuditLog(Base):
    __tablename__ = 'audit_log'

    id = Column(Integer, primary_key=True)
    ts = Column(DateTime, default=datetime.now, index=True)
    actor = Column(String, index=True)
    serial = Column(String, index=True, nullable=True)
    action = Column(String, index=True)
    success = Column(Boolean, default=True)
    detail = Column(Text, default='')
    error = Column(Text, default='')

    def to_dict(self):
        return {'id': self.id, 'ts': self.ts.isoformat(), 'actor': self.actor, 'serial': self.serial,
                'action': self.action, 'success': bool(self.success), 'result': 'ok' if self.success else 'failed',
                'detail': self.detail or '', 'error': self.error or ''}


class DeviceLease(Base):
    """Copy of the live locks, so they can be inspected in the database."""
    __tablename__ = 'device_leases'

    id = Column(Integer, primary_key=True)
    serial = Column(String, index=True)
    kind = Column(String)            # manual | run
    owner = Column(String)
    purpose = Column(String, default='')
    token = Column(String, default='')
    acquired_at = Column(DateTime, default=datetime.now)
    expires_at = Column(DateTime)


class Approval(Base):
    __tablename__ = 'approvals'

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, default=datetime.now)
    requested_by = Column(String)
    label = Column(String, default='')
    steps_json = Column(Text, default='[]')
    serials_json = Column(Text, default='[]')
    status = Column(String, default='pending')   # pending | approved | rejected | done | failed
    decided_by = Column(String, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    result_json = Column(Text, nullable=True)

    def to_dict(self, full=False):
        steps = json.loads(self.steps_json or '[]')
        data = {
            'id': self.id,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'requested_by': self.requested_by,
            'label': self.label or '',
            'serials': json.loads(self.serials_json or '[]'),
            'step_count': len(steps),
            'status': self.status,
            'decided_by': self.decided_by,
            'decided_at': self.decided_at.isoformat() if self.decided_at else None,
        }
        if full:
            data['steps'] = steps
            data['result'] = json.loads(self.result_json) if self.result_json else None
        return data


# ====================================================================
# Audit log
# ====================================================================

def audit(actor, serial, action, success=True, detail=None, error=None):
    """Write one audit row. Never raises: logging must not break the action."""
    try:
        session = Session()
        try:
            session.add(AuditLog(actor=str(actor or '?'), serial=serial, action=str(action), success=bool(success),
                                 detail=str(detail or '')[:1000], error=str(error or '')[:1000]))
            session.commit()
        finally:
            session.close()
    except Exception as e:
        logger.warning(f"Audit write failed: {e}")


def describe_action(action):
    """Short text for the audit log. Typed text and clipboard content are not stored."""
    if not isinstance(action, dict):
        return ''
    shown = {}
    for key, value in action.items():
        if key == 'type':
            continue
        if key == 'text' and action.get('type') in ('text', 'type_element', 'set_clipboard'):
            shown['text_length'] = len(str(value))
        else:
            shown[key] = value
    return json.dumps(shown, sort_keys=True)[:500] if shown else ''


# ====================================================================
# Settings (whitelist, approval mode)
# ====================================================================

def settings():
    stored = get_setting('governance', {}) or {}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in DEFAULT_SETTINGS}}


def check_package_allowed(package):
    """Raises if the whitelist is on and this package is not on it."""
    current = settings()
    if current['whitelist_enabled'] and package not in current['allowed_packages']:
        raise app_inspector.InspectorError(f'{package} is not on the allowed-apps list')


def check_steps_allowed(steps):
    current = settings()
    if not current['whitelist_enabled']:
        return
    blocked = sorted({str(s.get('package')) for s in steps
                      if isinstance(s, dict) and s.get('type') == 'launch_app'
                      and s.get('package') not in current['allowed_packages']})
    if blocked:
        raise GovernanceError('Not on the allowed-apps list: ' + ', '.join(blocked), 403)


# ====================================================================
# Device locks
# ====================================================================

class LockManager:
    def __init__(self):
        self._guard = threading.Lock()
        self._manual = {}   # serial -> entry
        self._run = {}      # serial -> entry

    @staticmethod
    def _entry(owner, purpose, token, seconds):
        now = time.time()
        return {'owner': owner, 'purpose': purpose, 'token': token, 'acquired': now, 'expires': now + seconds}

    def _live(self, table, serial):
        entry = table.get(serial)
        if entry and entry['expires'] < time.time():
            del table[serial]
            self._mirror(serial)
            return None
        return entry

    def _mirror(self, serial):
        """Copy the current state of one phone's locks into SQLite."""
        try:
            session = Session()
            try:
                session.query(DeviceLease).filter_by(serial=serial).delete()
                for kind, table in (('manual', self._manual), ('run', self._run)):
                    entry = table.get(serial)
                    if entry:
                        session.add(DeviceLease(serial=serial, kind=kind, owner=entry['owner'], purpose=entry['purpose'],
                                                token=entry['token'] or '',
                                                acquired_at=datetime.fromtimestamp(entry['acquired']),
                                                expires_at=datetime.fromtimestamp(entry['expires'])))
                session.commit()
            finally:
                session.close()
        except Exception as e:
            logger.warning(f"Lock mirror failed: {e}")

    def clear_stale(self):
        try:
            session = Session()
            try:
                session.query(DeviceLease).delete()
                session.commit()
            finally:
                session.close()
        except Exception:
            pass

    # ----- manual control lease -----

    def acquire_manual(self, serial, user, seconds=MANUAL_LOCK_SECONDS):
        """Returns (True, None) or (False, reason)."""
        with self._guard:
            manual, run = self._live(self._manual, serial), self._live(self._run, serial)
            if manual and manual['owner'] != user:
                return False, f"Phone is being controlled by {manual['owner']}"
            if run and run['owner'] != user:
                return False, f"Phone is busy: {run['purpose']} (started by {run['owner']})"
            fresh = manual is None
            self._manual[serial] = self._entry(user, 'manual control', None, seconds)
            if manual:
                self._manual[serial]['acquired'] = manual['acquired']
            if fresh:
                self._mirror(serial)
            return True, None

    def release_manual(self, serial, user, force=False):
        with self._guard:
            manual = self._live(self._manual, serial)
            if manual is None:
                return False
            if manual['owner'] != user and not force:
                return False
            del self._manual[serial]
            self._mirror(serial)
            return True

    # ----- run lock -----

    def acquire_run(self, serial, user, token, purpose, seconds=RUN_LOCK_SECONDS):
        """Returns (True, None) or (False, reason)."""
        with self._guard:
            manual, run = self._live(self._manual, serial), self._live(self._run, serial)
            if run and run['token'] != token:
                return False, f"Phone is busy: {run['purpose']} (started by {run['owner']})"
            if manual and manual['owner'] != user:
                return False, f"Phone is being controlled by {manual['owner']}"
            self._run[serial] = self._entry(user, purpose, token, seconds)
            self._mirror(serial)
            return True, None

    def release_run(self, serial, token, force=False):
        with self._guard:
            run = self._run.get(serial)
            if run and (run['token'] == token or force):
                del self._run[serial]
                self._mirror(serial)
                return True
            return False

    # ----- queries -----

    def blocked_for(self, serial, user):
        """A reason if someone else holds this phone, else None."""
        with self._guard:
            for table in (self._manual, self._run):
                entry = self._live(table, serial)
                if entry and entry['owner'] != user:
                    what = 'being controlled' if table is self._manual else f"busy with {entry['purpose']}"
                    return f"Phone is {what} by {entry['owner']}"
        return None

    def snapshot(self):
        now = time.time()
        rows = []
        with self._guard:
            for kind, table in (('manual', self._manual), ('run', self._run)):
                for serial in list(table):
                    entry = self._live(table, serial)
                    if entry:
                        rows.append({'serial': serial, 'kind': kind, 'owner': entry['owner'],
                                     'purpose': entry['purpose'],
                                     'held_seconds': int(now - entry['acquired']),
                                     'expires_in': int(entry['expires'] - now)})
        return sorted(rows, key=lambda r: (r['serial'], r['kind']))


locks = LockManager()


# ====================================================================
# Governed execution (locks + whitelist + audit + retry)
# ====================================================================

def online_serials():
    try:
        return set((_status_provider() or {}).keys())
    except Exception:
        return set()


def is_transient(error):
    """True for ADB / connection hiccups that are worth retrying."""
    return bool(error and TRANSIENT_ERROR.search(str(error)))


def run_group_action(actor_name, serials, action):
    """One action on many phones at once, with locks and audit."""
    if action.get('type') == 'launch_app':
        check_package_allowed(str(action.get('package')))
    token = uuid.uuid4().hex
    free, results = [], []
    for serial in serials:
        ok, reason = locks.acquire_run(serial, actor_name, token, f"action {action.get('type')}", seconds=120)
        if ok:
            free.append(serial)
        else:
            results.append({'serial': serial, 'type': action.get('type'), 'success': False, 'error': reason})
    try:
        results = ui_engine.run_group_action(free, action) + results
    finally:
        for serial in free:
            locks.release_run(serial, token)
    detail = describe_action(action)
    for result in results:
        audit(actor_name, result['serial'], f"action.{action.get('type')}", result.get('success'), detail, result.get('error'))
    return results


def run_on_device(actor_name, serial, steps, label, max_retries=0, retry_delay=5, lock_wait=0, token=None):
    """
    Run a workflow on one phone under a run lock.
    Transient ADB errors are retried per step (max_retries, retry_delay seconds).
    lock_wait: how long to wait for a busy phone before giving up.
    """
    token = token or uuid.uuid4().hex
    deadline = time.time() + lock_wait
    while True:
        ok, reason = locks.acquire_run(serial, actor_name, token, label)
        if ok or time.time() >= deadline:
            break
        time.sleep(2)
    if not ok:
        audit(actor_name, serial, 'workflow.run', False, label, reason)
        return {'serial': serial, 'success': False, 'error': reason, 'steps_run': 0, 'steps_total': len(steps),
                'attempts': 0, 'results': []}

    results, success, retries_used = [], True, 0
    try:
        for index, step in enumerate(steps):
            attempt = 0
            while True:
                attempt += 1
                if serial not in online_serials():
                    outcome = {'serial': serial, 'type': step.get('type'), 'success': False,
                               'error': 'Device not connected', 'ms': 0}
                else:
                    outcome = ui_engine.run_action(serial, step)
                if outcome['success'] or attempt > max_retries or not is_transient(outcome.get('error')):
                    break
                retries_used += 1
                audit(actor_name, serial, f"step.{step.get('type')}", False,
                      f"{label} step {index + 1}, retry {attempt} of {max_retries}", outcome.get('error'))
                # Add jitter to retry delay to make it more human-like
                jittered_delay = max(0, retry_delay * random.uniform(0.8, 1.2))
                time.sleep(jittered_delay)
            outcome['step'] = index + 1
            outcome['attempts'] = attempt
            results.append(outcome)
            audit(actor_name, serial, f"step.{step.get('type')}", outcome['success'],
                  f"{label} step {index + 1}: {describe_action(step)}", outcome.get('error'))
            if not outcome['success']:
                success = False
                if not step.get('continue_on_error'):
                    break
            delay = min(max(float(step.get('delay_ms', 0) or 0), 0), 60000)
            if delay:
                time.sleep(delay / 1000.0)
    finally:
        locks.release_run(serial, token)

    done = success and len(results) == len(steps)
    failed = next((r for r in results if not r['success']), None)
    audit(actor_name, serial, 'workflow.run', done, f"{label}: {len(results)}/{len(steps)} steps, {retries_used} retries",
          failed.get('error') if failed else None)
    return {'serial': serial, 'success': done, 'steps_run': len(results), 'steps_total': len(steps),
            'retries': retries_used, 'results': results,
            'error': (f"step {failed['step']} ({failed['type']}): {failed.get('error')}" if failed else None)}


def run_workflow(actor_name, serials, steps, label, max_retries=0, retry_delay=5):
    """A workflow on many phones in parallel, each under its own run lock."""
    check_steps_allowed(steps)
    serials = list(dict.fromkeys(serials))
    if not serials:
        return []
    with ThreadPoolExecutor(max_workers=min(len(serials), 32)) as pool:
        return list(pool.map(lambda s: run_on_device(actor_name, s, steps, label, max_retries, retry_delay), serials))


# ====================================================================
# Approvals
# ====================================================================

def approval_required():
    return bool(settings()['approval_mode'])


def create_approval(requested_by, label, steps, serials):
    session = Session()
    try:
        row = Approval(requested_by=requested_by, label=label, steps_json=json.dumps(steps),
                       serials_json=json.dumps(serials))
        session.add(row)
        session.commit()
        data = row.to_dict()
    finally:
        session.close()
    audit(requested_by, None, 'approval.request', True, f"#{data['id']} {label} on {len(serials)} phone(s)")
    return data


def decide_approval(approval_id, decider, approve):
    """Approve (and run) or reject a pending request. Returns the approval dict."""
    session = Session()
    try:
        row = session.get(Approval, approval_id)
        if row is None:
            raise GovernanceError('Approval not found', 404)
        if row.status != 'pending':
            raise GovernanceError(f'This request is already {row.status}', 409)
        who = decider['username']
        if approve and who == row.requested_by and who != 'local' and decider['role'] != 'admin':
            raise GovernanceError('Someone else has to approve your request', 403)
        row.status = 'approved' if approve else 'rejected'
        row.decided_by, row.decided_at = who, datetime.now()
        session.commit()
        steps, serials = json.loads(row.steps_json), json.loads(row.serials_json)
        label, requester = row.label, row.requested_by
    finally:
        session.close()

    audit(decider['username'], None, 'approval.approve' if approve else 'approval.reject', True, f'#{approval_id} {label}')
    if approve:
        # Run with the requester's permissions, as they stand now
        allowed = auth.controllable_serials(serials, auth.actor_by_name(requester))
        denied = [s for s in serials if s not in allowed]
        try:
            results = run_workflow(requester, [s for s in allowed if s in online_serials()], steps, label)
            results += [{'serial': s, 'success': False, 'error': 'Device not connected'}
                        for s in allowed if s not in online_serials()]
            results += [{'serial': s, 'success': False, 'error': 'Not in the requester\'s device groups'} for s in denied]
            status = 'done' if results and all(r.get('success') for r in results) else 'failed'
        except GovernanceError as e:
            results, status = [{'serial': None, 'success': False, 'error': str(e)}], 'failed'
        session = Session()
        try:
            row = session.get(Approval, approval_id)
            row.status, row.result_json = status, json.dumps(results)
            session.commit()
        finally:
            session.close()

    session = Session()
    try:
        return session.get(Approval, approval_id).to_dict(full=True)
    finally:
        session.close()


# ====================================================================
# Clipboard
# ====================================================================

def set_clipboard(serial, text):
    ui_engine.device(serial).set_clipboard(str(text))


def get_clipboard(serial):
    return ui_engine.device(serial).clipboard or ''


# ====================================================================
# Flask wiring
# ====================================================================

def _lock_gate():
    """Before a request that controls a phone: refuse if someone else holds it."""
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return None
    serial = (request.view_args or {}).get('serial')
    if not serial or request.path.endswith(LOCK_EXEMPT_SUFFIXES):
        return None
    reason = locks.blocked_for(serial, auth.actor_name())
    if reason:
        audit(auth.actor_name(), serial, f'{request.method} {request.endpoint}', False, 'blocked by device lock', reason)
        g.audit_done = True
        return jsonify({'success': False, 'error': reason, 'locked': True}), 423
    return None


def _audit_request(response):
    """After every changing API call that did not write its own audit rows."""
    try:
        if (request.method not in ('GET', 'HEAD', 'OPTIONS') and request.path.startswith('/api/')
                and not getattr(g, 'audit_done', False)
                and not request.path.startswith(('/api/auth/', '/api/grid/'))
                and not request.path.endswith('/lock')):
            args = request.view_args or {}
            extra = {k: v for k, v in args.items() if k != 'serial'}
            body = request.get_json(silent=True)
            if isinstance(body, dict):
                for key in ('action', 'keycode', 'package', 'file_path', 'remote_path', 'command', 'name',
                            'max_size', 'max_fps', 'resolution', 'fps'):
                    if key in body:
                        extra[key] = body[key]
                targets = body.get('devices') or body.get('serials')
            else:
                targets = None
            ok = response.status_code < 400
            error = None
            if not ok:
                try:
                    error = (response.get_json(silent=True) or {}).get('error')
                except Exception:
                    error = None
                error = error or f'HTTP {response.status_code}'
            action = f"{request.method} {(request.endpoint or request.path).split('.')[-1]}"
            detail = json.dumps(extra, sort_keys=True, default=str)[:500] if extra else ''
            serials = [args['serial']] if args.get('serial') else (targets if isinstance(targets, list) else [None])
            for serial in serials[:64]:
                audit(auth.actor_name(), serial, action, ok, detail, error)
    except Exception as e:
        logger.warning(f"Request audit failed: {e}")
    return response


def stream_input_gate(serial, data, who):
    """
    Called for every tap / swipe / key / text sent through a stream window.
    `who` is the actor captured when the window connected. Returns True to allow.
    """
    name = who.get('username', '?')
    action = f"stream.{data.get('action')}"
    if not auth.can_control(serial, who):
        audit(name, serial, action, False, error='not permitted (viewer or other device group)')
        return False
    reason = locks.blocked_for(serial, name)
    if reason:
        audit(name, serial, action, False, error=reason)
        return False
    locks.acquire_manual(serial, name)
    shown = {k: v for k, v in data.items() if k not in ('action', 'text')}
    if 'text' in data:
        shown['text_length'] = len(str(data['text']))
    audit(name, serial, action, True, json.dumps(shown, sort_keys=True))
    return True


def init_app(app, status_provider):
    global _status_provider
    _status_provider = status_provider
    create_all()
    locks.clear_stale()
    auth.set_audit_hook(audit)
    app_inspector.launch_guard = check_package_allowed
    app.before_request(_lock_gate)
    app.after_request(_audit_request)
    app.register_blueprint(governance_bp)


# ====================================================================
# API
# ====================================================================

def _error(e):
    return jsonify({'success': False, 'error': str(e)}), getattr(e, 'code', 400)


@governance_bp.route('/api/governance/settings', methods=['GET'])
def get_governance_settings():
    return jsonify({'success': True, 'settings': settings()})


@governance_bp.route('/api/governance/settings', methods=['PUT'])
def put_governance_settings():
    data = request.get_json(silent=True) or {}
    current = settings()
    for key in ('whitelist_enabled', 'approval_mode'):
        if key in data:
            current[key] = bool(data[key])
    if 'allowed_packages' in data:
        packages = data['allowed_packages']
        if not isinstance(packages, list):
            return jsonify({'success': False, 'error': 'allowed_packages must be a list'}), 400
        cleaned = sorted({str(p).strip() for p in packages if str(p).strip()})
        bad = [p for p in cleaned if not app_inspector.PACKAGE_RE.match(p)]
        if bad:
            return jsonify({'success': False, 'error': 'Invalid package name: ' + ', '.join(bad[:5])}), 400
        current['allowed_packages'] = cleaned
    set_setting('governance', current)
    audit(auth.actor_name(), None, 'governance.settings', True, json.dumps(current, sort_keys=True))
    g.audit_done = True
    return jsonify({'success': True, 'settings': current})


@governance_bp.route('/api/locks', methods=['GET'])
def list_locks():
    rows = [r for r in locks.snapshot() if auth.can_view(r['serial'])]
    return jsonify({'success': True, 'locks': rows, 'you': auth.actor_name()})


@governance_bp.route('/api/device/<serial>/lock', methods=['POST'])
def take_lock(serial):
    """Take or renew the manual control lease for this phone."""
    ok, reason = locks.acquire_manual(serial, auth.actor_name())
    if not ok:
        return jsonify({'success': False, 'error': reason, 'locked': True}), 423
    return jsonify({'success': True, 'serial': serial, 'owner': auth.actor_name(), 'expires_in': MANUAL_LOCK_SECONDS})


@governance_bp.route('/api/device/<serial>/lock', methods=['DELETE'])
def drop_lock(serial):
    """Release your manual lease. Admins may add ?force=1 to clear every lock on the phone."""
    force = request.args.get('force') in ('1', 'true') and auth.is_admin()
    released = locks.release_manual(serial, auth.actor_name(), force=force)
    if force:
        with locks._guard:
            run = locks._run.pop(serial, None)
        if run:
            locks._mirror(serial)
            released = True
        audit(auth.actor_name(), serial, 'lock.force_release', True)
    return jsonify({'success': True, 'released': released})


@governance_bp.route('/api/audit', methods=['GET'])
def get_audit():
    try:
        limit = max(1, min(int(request.args.get('limit', 100)), 500))
    except ValueError:
        limit = 100
    session = Session()
    try:
        query = session.query(AuditLog)
        for field in ('serial', 'actor'):
            if request.args.get(field):
                query = query.filter(getattr(AuditLog, field) == request.args[field])
        if request.args.get('action'):
            query = query.filter(AuditLog.action.like(f"%{request.args['action']}%"))
        if request.args.get('result') in ('ok', 'failed'):
            query = query.filter(AuditLog.success == (request.args['result'] == 'ok'))
        if request.args.get('before_id', '').isdigit():
            query = query.filter(AuditLog.id < int(request.args['before_id']))
        total = query.count()
        rows = query.order_by(AuditLog.id.desc()).limit(limit).all()
        who = auth.actor()
        entries = [r.to_dict() for r in rows
                   if who['role'] == 'admin' or (r.serial and auth.can_view(r.serial, who)) or r.actor == who['username']]
    finally:
        session.close()
    return jsonify({'success': True, 'total': total, 'entries': entries})


@governance_bp.route('/api/approvals', methods=['GET'])
def list_approvals():
    session = Session()
    try:
        query = session.query(Approval)
        if request.args.get('status'):
            query = query.filter(Approval.status == request.args['status'])
        rows = [r.to_dict() for r in query.order_by(Approval.id.desc()).limit(100).all()]
    finally:
        session.close()
    return jsonify({'success': True, 'approvals': rows, 'approval_mode': approval_required()})


@governance_bp.route('/api/approvals/<int:approval_id>', methods=['GET'])
def get_approval(approval_id):
    session = Session()
    try:
        row = session.get(Approval, approval_id)
        if row is None:
            return jsonify({'success': False, 'error': 'Approval not found'}), 404
        return jsonify({'success': True, 'approval': row.to_dict(full=True)})
    finally:
        session.close()


@governance_bp.route('/api/approvals/<int:approval_id>/approve', methods=['POST'])
def approve(approval_id):
    g.audit_done = True
    try:
        return jsonify({'success': True, 'approval': decide_approval(approval_id, auth.actor(), True)})
    except GovernanceError as e:
        return _error(e)


@governance_bp.route('/api/approvals/<int:approval_id>/reject', methods=['POST'])
def reject(approval_id):
    g.audit_done = True
    try:
        return jsonify({'success': True, 'approval': decide_approval(approval_id, auth.actor(), False)})
    except GovernanceError as e:
        return _error(e)


@governance_bp.route('/api/device/<serial>/clipboard', methods=['GET'])
def read_clipboard(serial):
    if serial not in online_serials():
        return jsonify({'success': False, 'error': 'Device not connected'}), 404
    try:
        text = get_clipboard(serial)
    except Exception as e:
        ui_engine.forget_device(serial)
        audit(auth.actor_name(), serial, 'clipboard.get', False, error=f'{type(e).__name__}: {e}')
        return jsonify({'success': False, 'error': f'{type(e).__name__}: {e}'}), 502
    audit(auth.actor_name(), serial, 'clipboard.get', True, f'text_length {len(text)}')
    return jsonify({'success': True, 'serial': serial, 'text': text})


@governance_bp.route('/api/device/<serial>/clipboard', methods=['POST'])
def write_clipboard(serial):
    g.audit_done = True
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get('text'), str):
        return jsonify({'success': False, 'error': 'text is required'}), 400
    if serial not in online_serials():
        return jsonify({'success': False, 'error': 'Device not connected'}), 404
    try:
        set_clipboard(serial, data['text'])
    except Exception as e:
        ui_engine.forget_device(serial)
        audit(auth.actor_name(), serial, 'clipboard.set', False, error=f'{type(e).__name__}: {e}')
        return jsonify({'success': False, 'error': f'{type(e).__name__}: {e}'}), 502
    audit(auth.actor_name(), serial, 'clipboard.set', True, f"text_length {len(data['text'])}")
    return jsonify({'success': True, 'serial': serial, 'length': len(data['text'])})
