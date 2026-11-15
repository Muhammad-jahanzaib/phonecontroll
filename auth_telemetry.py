#!/usr/bin/env python3
"""
Team roles and device health for PhoneDesk (Phase 6).

Roles
  admin     everything, including users and settings
  operator  control phones, run workflows and schedules
  viewer    read-only (can watch streams, cannot send input)
A user can be limited to device groups. An empty group list means all groups.

Login is OFF until the first admin account is created (the app then behaves
as before: open on 127.0.0.1). After that every page and API call needs a
login, or an API token sent as "Authorization: Bearer <token>".

Forgot the admin password?   venv/bin/python auth_telemetry.py reset-auth
(removes all users, which turns login off again)

Telemetry: battery, temperature, IP addresses, disk space and USB
disconnect events per phone, with alerts.
"""

import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

from flask import Blueprint, jsonify, redirect, render_template, request
from flask_login import LoginManager, UserMixin, current_user, login_user, logout_user
from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text
from werkzeug.security import check_password_hash, generate_password_hash

from database import Base, Session, create_all, get_setting, phone_groups, set_setting

logger = logging.getLogger(__name__)

auth_bp = Blueprint('auth', __name__)
login_manager = LoginManager()

ROLES = ('admin', 'operator', 'viewer')
MIN_PASSWORD = 8
PUBLIC_PREFIXES = ('/login', '/api/auth/login', '/api/auth/setup', '/api/auth/status', '/static/')
ADMIN_WRITE_PREFIXES = ('/api/auth/users', '/api/governance/settings', '/api/telemetry/thresholds')
LOCAL_ACTOR = {'username': 'local', 'role': 'admin', 'groups': []}

DEFAULT_THRESHOLDS = {
    'temp_warn_c': 40.0,
    'temp_critical_c': 45.0,
    'battery_low_pct': 15,
    'disk_free_warn_pct': 10,
    'disconnects_per_hour_warn': 3,
}

_audit = lambda actor, serial, action, success=True, detail=None, error=None: None
_status_provider = lambda: {}


def set_audit_hook(fn):
    global _audit
    _audit = fn


# ====================================================================
# Models
# ====================================================================

class User(Base, UserMixin):
    __tablename__ = 'users'

    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True, nullable=False)
    password_hash = Column(String, nullable=False)
    role = Column(String, nullable=False, default='viewer')
    groups_json = Column(Text, nullable=False, default='[]')
    active = Column(Boolean, nullable=False, default=True)
    api_token = Column(String, unique=True, nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    last_login = Column(DateTime, nullable=True)

    @property
    def is_active(self):
        return bool(self.active)

    @property
    def groups(self):
        try:
            return list(json.loads(self.groups_json or '[]'))
        except ValueError:
            return []

    def to_dict(self):
        return {
            'id': self.id,
            'username': self.username,
            'role': self.role,
            'groups': self.groups,
            'active': bool(self.active),
            'has_token': bool(self.api_token),
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'last_login': self.last_login.isoformat() if self.last_login else None,
        }


class DeviceEvent(Base):
    __tablename__ = 'device_events'

    id = Column(Integer, primary_key=True)
    ts = Column(DateTime, default=datetime.now, index=True)
    serial = Column(String, index=True)
    type = Column(String)        # disconnect | reconnect | temp_high | disk_low | battery_low
    detail = Column(String, default='')

    def to_dict(self):
        return {'id': self.id, 'ts': self.ts.isoformat(), 'serial': self.serial,
                'type': self.type, 'detail': self.detail or ''}


# ====================================================================
# Who is acting, and what may they touch
# ====================================================================

_user_count = {'value': None}
_group_cache = {'at': 0.0, 'map': {}}
_failed_logins = {}   # username -> [timestamps]


def auth_enabled():
    """Login is required once at least one user exists."""
    if _user_count['value'] is None:
        session = Session()
        try:
            _user_count['value'] = session.query(User).count()
        finally:
            session.close()
    return _user_count['value'] > 0


def _users_changed():
    _user_count['value'] = None


def group_of(serial):
    now = time.time()
    if now - _group_cache['at'] > 5:
        _group_cache['map'] = phone_groups()
        _group_cache['at'] = now
    return _group_cache['map'].get(serial, 'Default')


def actor():
    """The current user as a plain dict. In open mode this is the local admin."""
    if not auth_enabled():
        return dict(LOCAL_ACTOR)
    try:
        if current_user and current_user.is_authenticated:
            return {'username': current_user.username, 'role': current_user.role, 'groups': current_user.groups}
    except RuntimeError:
        pass   # outside a request
    return {'username': 'anonymous', 'role': 'none', 'groups': []}


def actor_name():
    return actor()['username']


def _group_allowed(who, group):
    return who['role'] == 'admin' or not who['groups'] or group in who['groups']


def can_view(serial, who=None):
    who = who or actor()
    return who['role'] in ROLES and _group_allowed(who, group_of(serial))


def can_control(serial, who=None):
    who = who or actor()
    return who['role'] in ('admin', 'operator') and _group_allowed(who, group_of(serial))


def can_use_group(group, who=None):
    who = who or actor()
    return who['role'] in ('admin', 'operator') and _group_allowed(who, group)


def visible_serials(serials, who=None):
    who = who or actor()
    return [s for s in serials if can_view(s, who)]


def controllable_serials(serials, who=None):
    who = who or actor()
    return [s for s in serials if can_control(s, who)]


def actor_by_name(username):
    """Permissions of a stored user, for work that runs later (schedules, approvals)."""
    if username == 'local' or not auth_enabled():
        return dict(LOCAL_ACTOR, username=username or 'local')
    session = Session()
    try:
        user = session.query(User).filter_by(username=username, active=True).first()
        if user is None:
            return {'username': username, 'role': 'none', 'groups': []}
        return {'username': user.username, 'role': user.role, 'groups': user.groups}
    finally:
        session.close()


def is_admin(who=None):
    return (who or actor())['role'] == 'admin'


# ====================================================================
# Flask wiring
# ====================================================================

@login_manager.user_loader
def _load_user(user_id):
    session = Session()
    try:
        user = session.get(User, int(user_id))
        if user is not None:
            session.expunge(user)
        return user
    finally:
        session.close()


@login_manager.request_loader
def _load_from_token(req):
    header = req.headers.get('Authorization', '')
    if not header.startswith('Bearer '):
        return None
    token = header[7:].strip()
    if len(token) < 20:
        return None
    session = Session()
    try:
        user = session.query(User).filter_by(api_token=token, active=True).first()
        if user is not None:
            session.expunge(user)
        return user
    finally:
        session.close()


def _deny(code, message):
    return jsonify({'success': False, 'error': message}), code


def _guard():
    """Runs before every request: login, role and device-group checks."""
    if not auth_enabled():
        return None
    path = request.path
    if path.startswith(PUBLIC_PREFIXES):
        return None

    if not current_user.is_authenticated:
        if path.startswith('/api/') or path.startswith('/ws/'):
            return _deny(401, 'Login required')
        return redirect('/login')

    who = actor()
    serial = (request.view_args or {}).get('serial')
    if serial and not can_view(serial, who):
        return _deny(403, 'This phone is not in your device groups')

    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        if path.startswith('/api/auth/users') and who['role'] != 'admin':
            return _deny(403, 'Admins only')
        return None

    # ----- anything that changes something -----
    if path in ('/api/auth/logout', '/api/auth/password'):
        return None
    if who['role'] == 'viewer':
        if path.endswith(('/stream/start', '/stream/stop')):
            return None     # watching a stream changes nothing on the phone
        return _deny(403, 'Viewers cannot make changes')
    if who['role'] != 'admin':
        if path.startswith(ADMIN_WRITE_PREFIXES) or request.endpoint == 'update_device':
            return _deny(403, 'Admins only')
    if serial and not can_control(serial, who):
        return _deny(403, 'This phone is not in your device groups')

    data = request.get_json(silent=True)
    if isinstance(data, dict):
        named = []
        for key in ('serials', 'devices'):
            if isinstance(data.get(key), list):
                named += [str(s) for s in data[key]]
        if isinstance(data.get('serial'), str):
            named.append(data['serial'])
        denied = [s for s in named if not can_control(s, who)]
        if denied:
            return _deny(403, 'Not in your device groups: ' + ', '.join(denied[:5]))
        if isinstance(data.get('group'), str) and data['group'] and not can_use_group(data['group'], who):
            return _deny(403, f"Device group \"{data['group']}\" is not assigned to you")
    return None


def init_app(app, status_provider):
    """Attach login handling to the Flask app and start the telemetry collector."""
    global _status_provider
    _status_provider = status_provider
    create_all()

    key_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.secret_key')
    if not os.path.exists(key_file):
        with open(key_file, 'w') as handle:
            handle.write(secrets.token_hex(32))
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
    with open(key_file) as handle:
        app.secret_key = handle.read().strip()
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=7)

    login_manager.init_app(app)
    app.before_request(_guard)
    app.register_blueprint(auth_bp)
    collector.start()


# ====================================================================
# Auth API
# ====================================================================

def _valid_username(name):
    return bool(re.match(r'^[A-Za-z0-9_.-]{3,32}$', name or '')) and name not in ('local', 'anonymous')


def _clean_groups(groups):
    if not isinstance(groups, list):
        return []
    return sorted({str(g).strip() for g in groups if str(g).strip()})


@auth_bp.route('/login')
def login_page():
    if not auth_enabled() or current_user.is_authenticated:
        return redirect('/')
    return render_template('login.html')


@auth_bp.route('/api/auth/status')
def auth_status():
    enabled = auth_enabled()
    authed = bool(enabled and current_user.is_authenticated)
    who = actor()
    return jsonify({
        'success': True,
        'auth_enabled': enabled,
        'authenticated': authed,
        'user': who if (authed or not enabled) else None,
        'roles': list(ROLES),
    })


@auth_bp.route('/api/auth/setup', methods=['POST'])
def auth_setup():
    """Create the first admin account. Only works while no users exist."""
    if auth_enabled():
        return _deny(409, 'Setup is already done')
    data = request.get_json(silent=True) or {}
    username, password = (data.get('username') or '').strip(), data.get('password') or ''
    if not _valid_username(username):
        return _deny(400, 'Username: 3 to 32 letters, digits, dot, dash or underscore')
    if len(password) < MIN_PASSWORD:
        return _deny(400, f'Password must be at least {MIN_PASSWORD} characters')
    session = Session()
    try:
        user = User(username=username, password_hash=generate_password_hash(password), role='admin')
        session.add(user)
        session.commit()
        _users_changed()
        login_user(user, remember=True)
        result = user.to_dict()
    finally:
        session.close()
    _audit(username, None, 'auth.setup', True, 'first admin created, login turned on')
    return jsonify({'success': True, 'user': result})


@auth_bp.route('/api/auth/login', methods=['POST'])
def auth_login():
    if not auth_enabled():
        return _deny(409, 'Login is off: no accounts exist yet')
    data = request.get_json(silent=True) or {}
    username, password = (data.get('username') or '').strip(), data.get('password') or ''
    now = time.time()
    recent = [t for t in _failed_logins.get(username, []) if now - t < 300]
    if len(recent) >= 5:
        return _deny(429, 'Too many failed attempts. Try again in a few minutes.')
    session = Session()
    try:
        user = session.query(User).filter_by(username=username).first()
        if user is None or not user.active or not check_password_hash(user.password_hash, password):
            _failed_logins[username] = recent + [now]
            _audit(username or '?', None, 'auth.login', False, error='wrong username or password')
            return _deny(401, 'Wrong username or password')
        _failed_logins.pop(username, None)
        user.last_login = datetime.now()
        session.commit()
        login_user(user, remember=True)
        result = user.to_dict()
    finally:
        session.close()
    _audit(username, None, 'auth.login', True)
    return jsonify({'success': True, 'user': result})


@auth_bp.route('/api/auth/logout', methods=['POST'])
def auth_logout():
    name = actor_name()
    logout_user()
    _audit(name, None, 'auth.logout', True)
    return jsonify({'success': True})


@auth_bp.route('/api/auth/password', methods=['POST'])
def auth_password():
    """Change your own password."""
    if not auth_enabled() or not current_user.is_authenticated:
        return _deny(401, 'Login required')
    data = request.get_json(silent=True) or {}
    if len(data.get('new_password') or '') < MIN_PASSWORD:
        return _deny(400, f'Password must be at least {MIN_PASSWORD} characters')
    session = Session()
    try:
        user = session.get(User, current_user.id)
        if not check_password_hash(user.password_hash, data.get('current_password') or ''):
            return _deny(403, 'Current password is wrong')
        user.password_hash = generate_password_hash(data['new_password'])
        session.commit()
    finally:
        session.close()
    _audit(actor_name(), None, 'auth.password_change', True)
    return jsonify({'success': True})


@auth_bp.route('/api/auth/users', methods=['GET'])
def list_users():
    session = Session()
    try:
        users = [u.to_dict() for u in session.query(User).order_by(User.username).all()]
    finally:
        session.close()
    return jsonify({'success': True, 'auth_enabled': auth_enabled(), 'users': users,
                    'groups': sorted(set(phone_groups().values()))})


@auth_bp.route('/api/auth/users', methods=['POST'])
def create_user():
    if not auth_enabled():
        return _deny(409, 'Create the first admin with setup first')
    data = request.get_json(silent=True) or {}
    username, password, role = (data.get('username') or '').strip(), data.get('password') or '', data.get('role')
    if not _valid_username(username):
        return _deny(400, 'Username: 3 to 32 letters, digits, dot, dash or underscore')
    if len(password) < MIN_PASSWORD:
        return _deny(400, f'Password must be at least {MIN_PASSWORD} characters')
    if role not in ROLES:
        return _deny(400, 'Role must be admin, operator or viewer')
    session = Session()
    try:
        if session.query(User).filter_by(username=username).first():
            return _deny(409, 'That username is taken')
        user = User(username=username, password_hash=generate_password_hash(password), role=role,
                    groups_json=json.dumps(_clean_groups(data.get('groups'))))
        session.add(user)
        session.commit()
        result = user.to_dict()
    finally:
        session.close()
    _users_changed()
    _audit(actor_name(), None, 'auth.user_create', True, f'{username} as {role}')
    return jsonify({'success': True, 'user': result}), 201


def _admin_count(session, excluding_id=None):
    query = session.query(User).filter_by(role='admin', active=True)
    if excluding_id is not None:
        query = query.filter(User.id != excluding_id)
    return query.count()


@auth_bp.route('/api/auth/users/<int:user_id>', methods=['PUT'])
def update_user(user_id):
    data = request.get_json(silent=True) or {}
    session = Session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return _deny(404, 'User not found')
        new_role = data.get('role', user.role)
        new_active = bool(data.get('active', user.active))
        if new_role not in ROLES:
            return _deny(400, 'Role must be admin, operator or viewer')
        losing_admin = user.role == 'admin' and user.active and (new_role != 'admin' or not new_active)
        if losing_admin and _admin_count(session, excluding_id=user.id) == 0:
            return _deny(409, 'There must be at least one active admin')
        user.role, user.active = new_role, new_active
        if 'groups' in data:
            user.groups_json = json.dumps(_clean_groups(data['groups']))
        if data.get('password'):
            if len(data['password']) < MIN_PASSWORD:
                return _deny(400, f'Password must be at least {MIN_PASSWORD} characters')
            user.password_hash = generate_password_hash(data['password'])
        session.commit()
        result = user.to_dict()
    finally:
        session.close()
    _audit(actor_name(), None, 'auth.user_update', True, f"{result['username']}: {result['role']}, groups {result['groups']}")
    return jsonify({'success': True, 'user': result})


@auth_bp.route('/api/auth/users/<int:user_id>', methods=['DELETE'])
def delete_user(user_id):
    session = Session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return _deny(404, 'User not found')
        others = session.query(User).filter(User.id != user.id).count()
        if user.role == 'admin' and others > 0 and _admin_count(session, excluding_id=user.id) == 0:
            return _deny(409, 'Delete the other users first, or make another admin')
        name = user.username
        deleting_self = current_user.is_authenticated and current_user.id == user.id
        session.delete(user)
        session.commit()
    finally:
        session.close()
    _users_changed()
    if deleting_self:
        logout_user()
    _audit(actor_name() if not deleting_self else name, None, 'auth.user_delete', True, name)
    return jsonify({'success': True, 'auth_enabled': auth_enabled()})


@auth_bp.route('/api/auth/users/<int:user_id>/token', methods=['POST'])
def make_token(user_id):
    """Create (or replace) an API token for a user. The token is shown once."""
    session = Session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return _deny(404, 'User not found')
        token = secrets.token_hex(24)
        user.api_token = token
        session.commit()
        name = user.username
    finally:
        session.close()
    _audit(actor_name(), None, 'auth.token_create', True, name)
    return jsonify({'success': True, 'username': name, 'token': token})


@auth_bp.route('/api/auth/users/<int:user_id>/token', methods=['DELETE'])
def revoke_token(user_id):
    session = Session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return _deny(404, 'User not found')
        user.api_token = None
        session.commit()
    finally:
        session.close()
    return jsonify({'success': True})


# ====================================================================
# Telemetry
# ====================================================================

def thresholds():
    stored = get_setting('telemetry_thresholds', {}) or {}
    return {**DEFAULT_THRESHOLDS, **{k: v for k, v in stored.items() if k in DEFAULT_THRESHOLDS}}


def _number(pattern, text, default=None, cast=float):
    match = re.search(pattern, text, re.M)
    if not match:
        return default
    try:
        return cast(match.group(1))
    except ValueError:
        return default


def collect_device(serial):
    """Battery, IP addresses and disk space of one phone, in one adb call."""
    result = subprocess.run(
        ['adb', '-s', serial, 'shell', 'dumpsys battery; echo ---IP---; ip -o -4 addr show; echo ---DF---; df -k /data'],
        capture_output=True, text=True, timeout=20
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or 'adb failed')
    battery_text, _, rest = result.stdout.partition('---IP---')
    ip_text, _, df_text = rest.partition('---DF---')

    status_code = _number(r'^\s*status: (\d+)', battery_text, cast=int)
    temperature = _number(r'^\s*temperature: (-?\d+)', battery_text)
    power = [name for name, key in (('AC', 'AC powered'), ('USB', 'USB powered'), ('wireless', 'Wireless powered'))
             if re.search(rf'^\s*{key}: true', battery_text, re.M)]
    data = {
        'battery_level': _number(r'^\s*level: (\d+)', battery_text, cast=int),
        'battery_temp_c': round(temperature / 10.0, 1) if temperature is not None else None,
        'battery_status': {1: 'unknown', 2: 'charging', 3: 'discharging', 4: 'not charging', 5: 'full'}.get(status_code),
        'battery_health': {2: 'good', 3: 'overheat', 4: 'dead', 5: 'over voltage', 6: 'failure', 7: 'cold'}.get(
            _number(r'^\s*health: (\d+)', battery_text, cast=int), 'unknown'),
        'power_source': ', '.join(power) or 'none',
        'wifi_ip': None,
        'cellular_ip': None,
        'other_ips': [],
    }

    for line in ip_text.splitlines():
        match = re.match(r'\s*\d+:\s+(\S+)\s+inet\s+([0-9.]+)', line)
        if not match:
            continue
        iface, address = match.group(1), match.group(2)
        if iface == 'lo' or iface.startswith('dummy'):
            continue
        if iface.startswith('wlan') and data['wifi_ip'] is None:
            data['wifi_ip'] = address
        elif re.match(r'(v4-)?(rmnet|ccmni|pdp|clat)', iface) and data['cellular_ip'] is None:
            data['cellular_ip'] = address
        else:
            data['other_ips'].append(f'{iface} {address}')

    data.update(disk_total_gb=None, disk_free_gb=None, disk_free_pct=None)
    for line in df_text.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].isdigit() and parts[3].isdigit():
            total, free = int(parts[1]), int(parts[3])
            if total > 0:
                data.update(disk_total_gb=round(total / 1048576, 1), disk_free_gb=round(free / 1048576, 1),
                            disk_free_pct=round(free * 100.0 / total, 1))
    return data


def add_event(serial, kind, detail=''):
    session = Session()
    try:
        session.add(DeviceEvent(serial=serial, type=kind, detail=detail))
        session.commit()
    except Exception as e:
        logger.warning(f"Could not store device event: {e}")
    finally:
        session.close()


class TelemetryCollector:
    """Watches which phones are connected (every 5s) and reads their health (every 30s)."""

    WATCH_SECONDS = 5
    COLLECT_SECONDS = 30

    def __init__(self):
        self.latest = {}          # serial -> metrics dict
        self.lock = threading.Lock()
        self._known_online = None
        self._alert_state = {}    # (serial, kind) -> True while the alert is active
        self._started = False

    def start(self):
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _online(self):
        try:
            return set((_status_provider() or {}).keys())
        except Exception:
            return set()

    def _loop(self):
        time.sleep(8)   # let the device poller find the phones first
        last_collect = 0.0
        while True:
            try:
                online = self._online()
                self.watch_once(online)
                if time.time() - last_collect >= self.COLLECT_SECONDS:
                    last_collect = time.time()
                    for serial in online:
                        self.refresh(serial)
            except Exception as e:
                logger.warning(f"Telemetry loop error: {e}")
            time.sleep(self.WATCH_SECONDS)

    def watch_once(self, online):
        """Compare the connected phones with the last look and record USB drops and returns."""
        if self._known_online is not None:
            for serial in self._known_online - online:
                add_event(serial, 'disconnect', 'USB connection lost')
            for serial in online - self._known_online:
                add_event(serial, 'reconnect', 'USB connection restored')
        self._known_online = set(online)

    def refresh(self, serial):
        try:
            data = collect_device(serial)
        except Exception as e:
            with self.lock:
                self.latest.setdefault(serial, {})['error'] = str(e)
            return None
        data['collected_at'] = datetime.now().isoformat()
        data['error'] = None
        with self.lock:
            self.latest[serial] = data
        self._raise_events(serial, data)
        return data

    def _raise_events(self, serial, data):
        limits = thresholds()
        checks = (
            ('temp_high', data['battery_temp_c'] is not None and data['battery_temp_c'] >= limits['temp_warn_c'],
             f"battery {data['battery_temp_c']} C"),
            ('disk_low', data['disk_free_pct'] is not None and data['disk_free_pct'] < limits['disk_free_warn_pct'],
             f"{data['disk_free_pct']}% free"),
            ('battery_low', data['battery_level'] is not None and data['battery_level'] < limits['battery_low_pct']
             and data['battery_status'] != 'charging', f"{data['battery_level']}%"),
        )
        for kind, active, detail in checks:
            key = (serial, kind)
            if active and not self._alert_state.get(key):
                add_event(serial, kind, detail)     # one event when the problem starts
            self._alert_state[key] = active


collector = TelemetryCollector()


def _disconnect_counts(serials):
    """{serial: (last hour, last 24 hours)} USB disconnect counts."""
    now = datetime.now()
    counts = {s: [0, 0] for s in serials}
    session = Session()
    try:
        rows = session.query(DeviceEvent).filter(DeviceEvent.type == 'disconnect',
                                                 DeviceEvent.ts >= now - timedelta(hours=24)).all()
        for row in rows:
            if row.serial in counts:
                counts[row.serial][1] += 1
                if row.ts >= now - timedelta(hours=1):
                    counts[row.serial][0] += 1
    finally:
        session.close()
    return counts


def device_alerts(metrics, online, disconnects_hour, limits):
    alerts = []
    if not online:
        alerts.append({'level': 'critical', 'type': 'offline', 'message': 'Phone is disconnected'})
        return alerts
    temp = metrics.get('battery_temp_c')
    if temp is not None and temp >= limits['temp_critical_c']:
        alerts.append({'level': 'critical', 'type': 'temp_high', 'message': f'Battery very hot: {temp} C'})
    elif temp is not None and temp >= limits['temp_warn_c']:
        alerts.append({'level': 'warning', 'type': 'temp_high', 'message': f'Battery hot: {temp} C'})
    free = metrics.get('disk_free_pct')
    if free is not None and free < limits['disk_free_warn_pct']:
        alerts.append({'level': 'warning', 'type': 'disk_low', 'message': f'Low storage: {free}% free'})
    level = metrics.get('battery_level')
    if level is not None and level < limits['battery_low_pct'] and metrics.get('battery_status') != 'charging':
        alerts.append({'level': 'warning', 'type': 'battery_low', 'message': f'Battery low: {level}%'})
    if disconnects_hour >= limits['disconnects_per_hour_warn']:
        alerts.append({'level': 'warning', 'type': 'usb_unstable',
                       'message': f'USB unstable: {disconnects_hour} disconnects in the last hour'})
    if metrics.get('error'):
        alerts.append({'level': 'warning', 'type': 'no_data', 'message': f"Health read failed: {metrics['error']}"})
    return alerts


@auth_bp.route('/api/telemetry')
def telemetry():
    """Health of every phone the caller may see, with alerts."""
    live = {}
    try:
        live = dict(_status_provider() or {})
    except Exception:
        pass
    groups = phone_groups()
    serials = visible_serials(sorted(set(groups) | set(live)))
    if request.args.get('refresh') in ('1', 'true'):
        for serial in serials:
            if serial in live:
                collector.refresh(serial)
    limits = thresholds()
    counts = _disconnect_counts(serials)
    with collector.lock:
        latest = {s: dict(collector.latest.get(s, {})) for s in serials}

    session = Session()
    try:
        from database import Phone
        names = {p.serial: (p.name or '') for p in session.query(Phone).all()}
    finally:
        session.close()

    devices = []
    for serial in serials:
        online = serial in live
        metrics = latest[serial]
        hour, day = counts[serial]
        devices.append({
            'serial': serial,
            'name': names.get(serial, ''),
            'group': groups.get(serial, 'Default'),
            'model': (live.get(serial) or {}).get('model', ''),
            'online': online,
            **{k: metrics.get(k) for k in ('battery_level', 'battery_temp_c', 'battery_status', 'battery_health',
                                           'power_source', 'wifi_ip', 'cellular_ip', 'other_ips', 'disk_total_gb',
                                           'disk_free_gb', 'disk_free_pct', 'collected_at')},
            'usb_disconnects_1h': hour,
            'usb_disconnects_24h': day,
            'alerts': device_alerts(metrics, online, hour, limits),
        })
    devices.sort(key=lambda d: (not d['online'], (d['name'] or d['serial']).lower()))
    alert_count = sum(len(d['alerts']) for d in devices)
    return jsonify({'success': True, 'devices': devices, 'thresholds': limits, 'alert_count': alert_count})


@auth_bp.route('/api/telemetry/events')
def telemetry_events():
    try:
        limit = max(1, min(int(request.args.get('limit', 100)), 500))
    except ValueError:
        limit = 100
    session = Session()
    try:
        query = session.query(DeviceEvent)
        if request.args.get('serial'):
            query = query.filter(DeviceEvent.serial == request.args['serial'])
        if request.args.get('type'):
            query = query.filter(DeviceEvent.type == request.args['type'])
        rows = query.order_by(DeviceEvent.id.desc()).limit(limit * 3).all()
        events = [r.to_dict() for r in rows if can_view(r.serial)][:limit]
    finally:
        session.close()
    return jsonify({'success': True, 'events': events})


@auth_bp.route('/api/telemetry/thresholds', methods=['GET'])
def get_thresholds():
    return jsonify({'success': True, 'thresholds': thresholds(), 'defaults': DEFAULT_THRESHOLDS})


@auth_bp.route('/api/telemetry/thresholds', methods=['PUT'])
def put_thresholds():
    data = request.get_json(silent=True) or {}
    current = thresholds()
    for key in DEFAULT_THRESHOLDS:
        if key in data:
            try:
                value = float(data[key])
            except (TypeError, ValueError):
                return _deny(400, f'{key} must be a number')
            if not 0 <= value <= 1000:
                return _deny(400, f'{key} is out of range')
            current[key] = value
    if current['temp_critical_c'] < current['temp_warn_c']:
        return _deny(400, 'temp_critical_c must not be below temp_warn_c')
    set_setting('telemetry_thresholds', current)
    _audit(actor_name(), None, 'telemetry.thresholds', True, json.dumps(current))
    return jsonify({'success': True, 'thresholds': current})


# ====================================================================
# Command line rescue
# ====================================================================

if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] == 'reset-auth':
        create_all()
        session = Session()
        try:
            removed = session.query(User).delete()
            session.commit()
        finally:
            session.close()
        print(f'Removed {removed} user(s). Login is now off. Restart PhoneDesk, then create a new admin in the Team & Health tab.')
    else:
        print('Usage: venv/bin/python auth_telemetry.py reset-auth')
