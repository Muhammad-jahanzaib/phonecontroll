#!/usr/bin/env python3
"""Verification for governance + clipboard (Phase 4), the scheduler (Phase 5)
and roles + device health (Phase 6). Run while the server is up, from this folder:

    venv/bin/python verify_phase456.py

On the phone it only opens and closes Settings, waits, and sets the clipboard
(the old clipboard text is put back). The login tests create temporary test
users and delete them again, which leaves login switched off as before.
If the script is interrupted during the login tests, run:
    venv/bin/python auth_telemetry.py reset-auth   (then restart PhoneDesk)"""
from http import cookiejar
import json
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

BASE = 'http://127.0.0.1:8730'
SETTINGS = 'com.android.settings'
CALC = 'com.sec.android.app.popupcalculator'
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ''))


class Client:
    """One browser-like session (own cookies), or a token client."""

    def __init__(self, token=None):
        self.jar = cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.token = token

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {'Content-Type': 'application/json'}
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'
        req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=180) as r:
                raw = r.read().decode()
                final = r.geturl()
                code = r.status
        except urllib.error.HTTPError as e:
            raw, final, code = e.read().decode(), e.geturl(), e.code
        try:
            payload = json.loads(raw or '{}')
        except ValueError:
            payload = {'_html': True, '_url': final}
        return code, payload

    def cookie_header(self):
        return '; '.join(f'{c.name}={c.value}' for c in self.jar)


local = Client()
http = local.call


def first(result):
    return (result.get('results') or [{}])[0]


def wait_run(run_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, data = http('GET', f'/api/schedules/runs/{run_id}')
        if data.get('run', {}).get('status') not in (None, 'running'):
            return data['run']
        time.sleep(0.5)
    return data.get('run', {})


code, status = http('GET', '/api/auth/status')
if status.get('auth_enabled'):
    print('Login is already turned on. This script needs login to be off (it creates its own test users).')
    sys.exit(2)

code, devices = http('GET', '/api/devices')
online = [d['serial'] for d in devices if d.get('online')]
check('At least one phone online', bool(online), f"{len(online)} online")
if not online:
    sys.exit(1)
S = online[0]
GROUP = next(d.get('group') or 'Default' for d in devices if d['serial'] == S)

# ======================================================================
print('\n--- Phase 4: governance ---')
code, r = http('GET', '/api/governance/settings')
original_rules = r.get('settings', {})
check('Rules can be read', code == 200 and 'approval_mode' in original_rules, str(original_rules))

code, r = http('PUT', '/api/governance/settings', {'allowed_packages': ['not a package']})
check('Whitelist rejects an invalid package name (400)', code == 400)
http('POST', f'/api/device/{S}/apps/{SETTINGS}/stop')
code, r = http('PUT', '/api/governance/settings', {'whitelist_enabled': True, 'allowed_packages': [SETTINGS]})
check('Whitelist can be turned on', r.get('settings', {}).get('whitelist_enabled') is True)
code, r = http('POST', f'/api/device/{S}/apps/{CALC}/launch')
check('Whitelist blocks launching an app that is not listed (403)', code == 403, r.get('error', ''))
code, r = http('POST', f'/api/device/{S}/apps/{SETTINGS}/launch')
check('Whitelist allows a listed app', code == 200 and r.get('success'))
http('POST', f'/api/device/{S}/apps/{SETTINGS}/stop')
code, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'launch_app', 'package': CALC}})
check('Whitelist also applies to group actions (403)', code == 403)
code, r = http('POST', '/api/workflows/run', {'serials': [S], 'steps': [{'type': 'launch_app', 'package': CALC}]})
check('Whitelist also applies to workflow steps (403)', code == 403, r.get('error', ''))
http('PUT', '/api/governance/settings', {'whitelist_enabled': False, 'allowed_packages': original_rules.get('allowed_packages', [])})

code, r = http('POST', f'/api/device/{S}/lock')
code2, locks = http('GET', '/api/locks')
check('Manual control lock is taken and listed', code == 200 and any(l['serial'] == S and l['kind'] == 'manual' for l in locks.get('locks', [])))
code, r = http('DELETE', f'/api/device/{S}/lock')
code2, locks = http('GET', '/api/locks')
check('Manual lock is released', r.get('released') is True and not locks.get('locks'))

slow = {}
thread = threading.Thread(target=lambda: slow.update(r=http('POST', '/api/workflows/run', {'serials': [S], 'steps': [{'type': 'wait', 'seconds': 4}]})[1]))
thread.start()
time.sleep(1.2)
code, locks = http('GET', '/api/locks')
check('A running workflow holds a run lock on the phone', any(l['serial'] == S and l['kind'] == 'run' for l in locks.get('locks', [])))
code, second = http('POST', '/api/workflows/run', {'serials': [S], 'steps': [{'type': 'wait', 'seconds': 0}]})
check('A second workflow on the same phone is refused while the first runs',
      first(second).get('success') is False and 'busy' in str(first(second).get('error')), str(first(second).get('error')))
code, act = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'wait', 'seconds': 0}})
check('A group action on the same phone is refused too', first(act).get('success') is False and 'busy' in str(first(act).get('error')))
thread.join()
code, locks = http('GET', '/api/locks')
check('The first workflow finishes and frees the phone', first(slow.get('r', {})).get('success') is True and not locks.get('locks'))

http('PUT', '/api/governance/settings', {'approval_mode': True})
code, pending = http('POST', '/api/workflows/run', {'serials': [S], 'steps': [{'type': 'wait', 'seconds': 0.2}]})
approval_id = pending.get('approval', {}).get('id')
check('Approval mode: a run waits instead of starting (202)', code == 202 and pending.get('approval_required') and approval_id)
code, listed = http('GET', '/api/approvals?status=pending')
check('The request shows up as pending', any(a['id'] == approval_id for a in listed.get('approvals', [])))
code, done = http('POST', f'/api/approvals/{approval_id}/approve')
ap = done.get('approval', {})
check('Approving runs the workflow', ap.get('status') == 'done' and (ap.get('result') or [{}])[0].get('success') is True, ap.get('status', ''))
code, again = http('POST', f'/api/approvals/{approval_id}/approve')
check('A request cannot be approved twice (409)', code == 409)
code, pending = http('POST', '/api/workflows/run', {'serials': [S], 'steps': [{'type': 'wait', 'seconds': 0}]})
code, rejected = http('POST', f"/api/approvals/{pending.get('approval', {}).get('id')}/reject")
check('Rejecting does not run it', rejected.get('approval', {}).get('status') == 'rejected' and rejected['approval'].get('result') is None)
http('PUT', '/api/governance/settings', {'approval_mode': original_rules.get('approval_mode', False)})

print('\n--- Phase 4: clipboard and audit log ---')
code, before = http('GET', f'/api/device/{S}/clipboard')
marker = 'pd-verify-' + secrets.token_hex(6)
code, r = http('POST', f'/api/device/{S}/clipboard', {'text': marker})
code2, after = http('GET', f'/api/device/{S}/clipboard')
check('set_clipboard then get_clipboard returns the text', code == 200 and after.get('text') == marker)
marker2 = 'pd-group-' + secrets.token_hex(6)
code, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'set_clipboard', 'text': marker2}})
code2, after = http('GET', f'/api/device/{S}/clipboard')
check('Clipboard as a group action', first(r).get('success') is True and after.get('text') == marker2)
http('POST', f'/api/device/{S}/clipboard', {'text': before.get('text') or ''})
code, r = http('POST', f'/api/device/{S}/clipboard', {})
check('Clipboard set without text is rejected (400)', code == 400)

code, log = http('GET', f'/api/audit?serial={S}&limit=200')
entries = log.get('entries', [])
check('Audit rows have who, device, action, time, result',
      bool(entries) and all(all(k in e for k in ('actor', 'serial', 'action', 'ts', 'result')) for e in entries),
      f"{log.get('total')} rows for this phone")
actions = {e['action'] for e in entries}
check('Audit covers clipboard, actions, workflows, app launches and blocked attempts',
      {'clipboard.set', 'clipboard.get', 'action.set_clipboard', 'workflow.run', 'step.wait', 'POST api_launch_app'} <= actions
      and any(not e['success'] for e in entries), ', '.join(sorted(actions))[:150])
check('Clipboard text is not written to the audit log',
      not any(marker in json.dumps(e) or marker2 in json.dumps(e) for e in entries))
code, flt = http('GET', '/api/audit?action=clipboard&result=ok&limit=50')
check('Audit log can be filtered', bool(flt.get('entries')) and all('clipboard' in e['action'] and e['success'] for e in flt['entries']))

# ======================================================================
print('\n--- Phase 5: scheduler ---')
tag = secrets.token_hex(3)
code, wf = http('POST', '/api/workflows', {'name': f'verify-sched-{tag}', 'steps': [{'type': 'wait', 'seconds': 2}]})
WF = wf.get('workflow', {}).get('id')
base = {'workflow_id': WF, 'serials': [S]}
code, r = http('POST', '/api/schedules', {**base, 'name': f'bad-{tag}', 'trigger_type': 'cron', 'trigger': {'cron': 'every day'}})
check('Bad cron line is rejected (400)', code == 400, r.get('error', '')[:80])
code, r = http('POST', '/api/schedules', {**base, 'name': f'bad-{tag}', 'trigger_type': 'once', 'trigger': {'run_at': '2020-01-01T00:00:00'}})
check('A time in the past is rejected (400)', code == 400)
code, r = http('POST', '/api/schedules', {**base, 'name': f'bad-{tag}', 'trigger_type': 'interval', 'trigger': {'minutes': 0.1}})
check('An interval under one minute is rejected (400)', code == 400)
code, r = http('POST', '/api/schedules', {'workflow_id': 999999, 'serials': [S], 'name': f'bad-{tag}', 'trigger_type': 'interval', 'trigger': {'minutes': 5}})
check('An unknown workflow is rejected (400)', code == 400)

code, runs = http('GET', '/api/schedules/runs?limit=1')
last_run_id = max([x['id'] for x in runs.get('runs', [])] or [0])
run_at = (datetime.now() + timedelta(seconds=6)).isoformat(timespec='seconds')
code, once = http('POST', '/api/schedules', {**base, 'name': f'once-{tag}', 'trigger_type': 'once', 'trigger': {'run_at': run_at}})
ONCE = once.get('schedule', {}).get('id')
check('Create a one-time schedule', code == 201 and once['schedule'].get('next_run_at'), f"due {once.get('schedule', {}).get('next_run_at')}")
found, deadline = None, time.time() + 40
while time.time() < deadline and not found:
    code, runs = http('GET', f'/api/schedules/runs?schedule_id={ONCE}')
    found = next((x for x in runs.get('runs', []) if x['id'] > last_run_id and x['status'] != 'running'), None)
    time.sleep(1)
check('The one-time schedule fires by itself at its time', bool(found) and found['status'] == 'success' and found['trigger'] == 'schedule',
      f"run #{found['id']} started {found['started_at']}" if found else 'no run seen in 40s')

code, every = http('POST', '/api/schedules', {**base, 'name': f'interval-{tag}', 'trigger_type': 'interval',
                                               'trigger': {'minutes': 30}, 'max_retries': 2, 'retry_delay_seconds': 1})
EVERY = every.get('schedule', {}).get('id')
check('Create an interval schedule', code == 201 and every['schedule'].get('next_run_at'), every.get('schedule', {}).get('trigger_text', ''))
code, cron = http('POST', '/api/schedules', {'workflow_id': WF, 'group': GROUP, 'name': f'cron-{tag}', 'trigger_type': 'cron', 'trigger': {'cron': '0 9 * * 1-5'}})
CRON = cron.get('schedule', {}).get('id')
nxt = cron.get('schedule', {}).get('next_run_at') or ''
check('Create a cron schedule for a device group', code == 201 and nxt[11:16] == '09:00', f"next run {nxt}")
code, off = http('PUT', f'/api/schedules/{EVERY}', {'enabled': False})
check('A disabled schedule has no next run', off.get('schedule', {}).get('enabled') is False and off['schedule'].get('next_run_at') is None)
code, dup = http('POST', '/api/schedules', {**base, 'name': f'interval-{tag}', 'trigger_type': 'interval', 'trigger': {'minutes': 5}})
check('Duplicate schedule name is rejected (409)', code == 409)

code, a = http('POST', f'/api/schedules/{EVERY}/run')
code, b = http('POST', f'/api/schedules/{EVERY}/run')
time.sleep(0.8)
code, q = http('GET', '/api/scheduler/queues')
mine = next((x for x in q.get('queues', []) if x['serial'] == S), {})
check('Per-device queue: second job waits while the first runs', bool(mine.get('running')) and len(mine.get('waiting', [])) == 1, str(mine))
run_a, run_b = wait_run(a.get('run_id')), wait_run(b.get('run_id'))
dev_a = next((d for d in run_a.get('devices', []) if d['serial'] == S), {})
dev_b = next((d for d in run_b.get('devices', []) if d['serial'] == S), {})
check('Queued jobs run one after the other, both pass',
      run_a.get('status') == 'success' and run_b.get('status') == 'success'
      and (dev_b.get('started_at') or '') >= (dev_a.get('finished_at') or 'z'),
      f"first finished {dev_a.get('finished_at', '')[11:]}, second started {dev_b.get('started_at', '')[11:]}")
check('Run history keeps a per-step log', bool(dev_a.get('steps')) and dev_a['steps'][0].get('type') == 'wait' and dev_a['steps'][0].get('success') is True)

http('PUT', f'/api/schedules/{EVERY}', {'serials': [S, 'OFFLINE_PHONE']})
code, c = http('POST', f'/api/schedules/{EVERY}/run')
run_c = wait_run(c.get('run_id'))
off_dev = next((d for d in run_c.get('devices', []) if d['serial'] == 'OFFLINE_PHONE'), {})
check('Retry on a transient ADB error: 2 retries, then the phone is marked failed',
      off_dev.get('status') == 'failed' and off_dev.get('retries') == 2 and (off_dev.get('steps') or [{}])[0].get('attempts') == 3,
      f"{off_dev.get('retries')} retries, error: {off_dev.get('error')}")
check('The run is "partial": the connected phone still passed', run_c.get('status') == 'partial')
code, hist = http('GET', '/api/schedules/runs?limit=20')
row = next((x for x in hist.get('runs', []) if x['id'] == c.get('run_id')), {})
check('History list shows pass / fail counts and retries', (row.get('devices_passed'), row.get('devices_failed'), row.get('retries')) == (1, 1, 2))

sys.path.insert(0, '.')
import governance as gov   # noqa: E402  (unit check of the retry classifier)
check('Retry classifier: ADB drop is transient, a missing button is not',
      gov.is_transient("adb: device 'R8VY800XZYX' not found") and gov.is_transient('Device not connected')
      and gov.is_transient('device offline') and not gov.is_transient("element not found within 10s: {'text': 'OK'}"))

for sid in (ONCE, EVERY, CRON):
    http('DELETE', f'/api/schedules/{sid}')
http('DELETE', f'/api/workflows/{WF}')
code, left = http('GET', '/api/schedules')
check('Schedules can be deleted', not any(x['id'] in (ONCE, EVERY, CRON) for x in left.get('schedules', [])))

# ======================================================================
print('\n--- Phase 6: device health ---')
code, t = http('GET', '/api/telemetry?refresh=1')
d = next((x for x in t.get('devices', []) if x['serial'] == S), {})
adb = subprocess.run(['adb', '-s', S, 'shell', 'dumpsys battery; echo ---; ip -o -4 addr show'], capture_output=True, text=True).stdout
level = int(re.search(r'^\s*level: (\d+)', adb, re.M).group(1))
ips = re.findall(r'inet ([0-9.]+)', adb.split('---')[1])
check('Battery level and temperature are read', d.get('battery_level') is not None and abs(d['battery_level'] - level) <= 1
      and 5 < (d.get('battery_temp_c') or 0) < 70, f"{d.get('battery_level')}%, {d.get('battery_temp_c')} C, {d.get('battery_status')}")
shown = [x for x in (d.get('wifi_ip'), d.get('cellular_ip')) if x]
check('Wi-Fi / mobile IP is shown and matches the phone', bool(shown) and all(x in ips for x in shown),
      f"Wi-Fi {d.get('wifi_ip') or 'none'}, mobile {d.get('cellular_ip') or 'none'}")
check('Storage is read', (d.get('disk_total_gb') or 0) > 1 and 0 <= (d.get('disk_free_pct') or -1) <= 100,
      f"{d.get('disk_free_gb')} GB free of {d.get('disk_total_gb')} GB ({d.get('disk_free_pct')}%)")

limits = t.get('thresholds', {})
code, r = http('PUT', '/api/telemetry/thresholds', {'temp_warn_c': 50, 'temp_critical_c': 40})
check('Limits are validated (400)', code == 400)
http('PUT', '/api/telemetry/thresholds', {'temp_warn_c': 1, 'temp_critical_c': 99, 'disk_free_warn_pct': 99})
code, hot = http('GET', '/api/telemetry?refresh=1')
alerts = {a['type']: a for a in next(x for x in hot['devices'] if x['serial'] == S)['alerts']}
check('Battery temperature alert fires when over the limit', alerts.get('temp_high', {}).get('level') == 'warning', alerts.get('temp_high', {}).get('message', ''))
check('Low storage alert fires when under the limit', 'disk_low' in alerts, alerts.get('disk_low', {}).get('message', ''))
code, ev = http('GET', f'/api/telemetry/events?serial={S}&limit=20')
check('Alerts are recorded as events', {'temp_high', 'disk_low'} <= {e['type'] for e in ev.get('events', [])})
http('PUT', '/api/telemetry/thresholds', limits)
code, calm = http('GET', '/api/telemetry?refresh=1')
check('Alerts clear when the limits are restored', not next(x for x in calm['devices'] if x['serial'] == S)['alerts'])

import auth_telemetry as at   # noqa: E402  (USB drop detection, checked without unplugging the phone)
from database import Session   # noqa: E402
fake = 'VERIFY_FAKE_' + tag
watcher = at.TelemetryCollector()
watcher.watch_once({fake})
for _ in range(3):
    watcher.watch_once(set())
    watcher.watch_once({fake})
session = Session()
rows = session.query(at.DeviceEvent).filter_by(serial=fake).all()
kinds = [x.type for x in rows]
check('USB disconnect and reconnect are detected and recorded (simulated)', kinds.count('disconnect') == 3 and kinds.count('reconnect') == 3)
counts = at._disconnect_counts([fake])[fake]
unstable = at.device_alerts({}, True, counts[0], at.thresholds())
check('USB unstable alert after 3 drops in an hour (simulated)', counts == [3, 3] and any(a['type'] == 'usb_unstable' for a in unstable))
check('Offline phone raises a critical alert', at.device_alerts({}, False, 0, at.thresholds())[0]['level'] == 'critical')
session.query(at.DeviceEvent).filter_by(serial=fake).delete()
session.commit()
session.close()

# ======================================================================
print('\n--- Phase 6: login and roles ---')
names = {k: f'verify_{k}_{tag}' for k in ('admin', 'viewer', 'outsider', 'operator')}
pw = {k: secrets.token_urlsafe(12) for k in names}
admin = Client()
ids = {}
try:
    code, r = admin.call('POST', '/api/auth/setup', {'username': names['admin'], 'password': 'short'})
    check('Setup rejects a short password (400)', code == 400)
    code, r = admin.call('POST', '/api/auth/setup', {'username': names['admin'], 'password': pw['admin']})
    ids['admin'] = r.get('user', {}).get('id')
    check('Creating the first admin turns login on', code == 200 and admin.call('GET', '/api/auth/status')[1].get('auth_enabled') is True)

    anon = Client()
    code, r = anon.call('GET', '/api/devices')
    check('Without login the API answers 401', code == 401)
    code, r = anon.call('GET', '/')
    check('Without login the dashboard goes to the login page', r.get('_url', '').endswith('/login'))
    code, r = anon.call('POST', '/api/auth/login', {'username': names['admin'], 'password': 'wrong-password-123'})
    check('Wrong password is refused (401)', code == 401)
    code, r = anon.call('POST', '/api/auth/setup', {'username': 'intruder', 'password': 'long-enough-password'})
    check('Setup cannot be used a second time (409)', code == 409)

    for key, role, groups in (('viewer', 'viewer', []), ('outsider', 'operator', ['NoSuchGroup']), ('operator', 'operator', [GROUP])):
        code, r = admin.call('POST', '/api/auth/users', {'username': names[key], 'password': pw[key], 'role': role, 'groups': groups})
        ids[key] = r.get('user', {}).get('id')
    check('Admin creates viewer and operator accounts', all(ids.get(k) for k in ('viewer', 'outsider', 'operator')))

    clients = {}
    for key in ('viewer', 'outsider', 'operator'):
        clients[key] = Client()
        clients[key].call('POST', '/api/auth/login', {'username': names[key], 'password': pw[key]})
    viewer, outsider, operator = clients['viewer'], clients['outsider'], clients['operator']

    code, seen = viewer.call('GET', '/api/devices')
    check('Viewer can see the phones', code == 200 and any(x['serial'] == S for x in seen))
    code, r = viewer.call('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'wait', 'seconds': 0}})
    code2, r2 = viewer.call('POST', f'/api/device/{S}/apps/{SETTINGS}/launch')
    check('Viewer cannot run actions or launch apps (403)', code == 403 and code2 == 403)
    code, r = viewer.call('POST', f'/api/device/{S}/stream/start', {'max_size': 480, 'max_fps': 5})
    check('Viewer may open a stream to watch', code == 200 and r.get('success'))
    try:
        from simple_websocket import Client as WS
        ws = WS.connect(r['ws_url'] + '?mode=jpeg', headers={'Cookie': viewer.cookie_header()})
        ws.send(json.dumps({'action': 'touch', 'x': 5, 'y': 5}))
        denied, deadline = False, time.time() + 10
        while time.time() < deadline and not denied:
            msg = ws.receive(timeout=10)
            denied = isinstance(msg, str) and json.loads(msg).get('type') == 'denied'
        ws.close()
        check("Viewer's tap in the stream window is blocked", denied)
    except Exception as e:
        check("Viewer's tap in the stream window is blocked", False, f'{type(e).__name__}: {e}')
    viewer.call('POST', f'/api/device/{S}/stream/stop')

    code, seen = outsider.call('GET', '/api/devices')
    check('Operator of another group does not see this phone', code == 200 and not any(x['serial'] == S for x in seen))
    code, r = outsider.call('POST', f'/api/device/{S}/apps/{SETTINGS}/launch')
    code2, r2 = outsider.call('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'wait', 'seconds': 0}})
    code3, r3 = outsider.call('POST', '/api/group/action', {'group': GROUP, 'action': {'type': 'wait', 'seconds': 0}})
    code4, r4 = outsider.call('POST', '/api/group/action', {'all_online': True, 'action': {'type': 'wait', 'seconds': 0}})
    check('...and cannot control it by serial, by group or by "all online"', (code, code2, code3) == (403, 403, 403) and code4 == 400,
          f"{code}, {code2}, {code3}, {code4}")

    code, r = operator.call('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'wait', 'seconds': 0}})
    check('Operator of this group can control the phone', code == 200 and first(r).get('success') is True)
    code, r = operator.call('PUT', '/api/governance/settings', {'approval_mode': True})
    code2, r2 = operator.call('GET', '/api/auth/users')
    code3, r3 = operator.call('POST', '/api/auth/users', {'username': 'sneaky_user', 'password': 'long-enough-password', 'role': 'admin'})
    check('Operator cannot change rules or manage users (403)', (code, code2, code3) == (403, 403, 403))

    code, r = operator.call('POST', f'/api/device/{S}/lock')
    code2, r2 = admin.call('POST', f'/api/device/{S}/apps/{SETTINGS}/launch')
    check("Device lock: another user is refused while the operator controls the phone (423)", code == 200 and code2 == 423, r2.get('error', ''))
    code, r = admin.call('DELETE', f'/api/device/{S}/lock?force=1')
    code2, r2 = admin.call('GET', '/api/locks')
    check('Admin can force-release a lock', r.get('released') is True and not r2.get('locks'))

    code, r = admin.call('POST', f"/api/auth/users/{ids['operator']}/token")
    bot = Client(token=r.get('token'))
    code, seen = bot.call('GET', '/api/devices')
    code2, r2 = Client(token='x' * 48).call('GET', '/api/devices')
    check('API token works for scripts and the MCP server; a wrong token is refused', code == 200 and any(x['serial'] == S for x in seen) and code2 == 401)

    code, r = admin.call('PUT', f"/api/auth/users/{ids['admin']}", {'role': 'viewer'})
    check('The last admin cannot be demoted (409)', code == 409)
    code, log = admin.call('GET', f"/api/audit?actor={names['operator']}&limit=20")
    check('Audit log records each user by name', any(e['action'] == 'action.wait' and e['serial'] == S for e in log.get('entries', []))
          and any(e['action'] == 'auth.login' for e in log.get('entries', [])))
finally:
    for key in ('viewer', 'outsider', 'operator', 'admin'):
        if ids.get(key):
            admin.call('DELETE', f'/api/auth/users/{ids[key]}')
    code, status = Client().call('GET', '/api/auth/status')
    still_on = status.get('auth_enabled')
    check('Test users are removed and login is off again', still_on is False)
    if still_on:
        print('\n!! Login is still on. Run:  venv/bin/python auth_telemetry.py reset-auth   then restart PhoneDesk.')

passed = sum(results)
print(f"\n{passed}/{len(results)} checks passed: {'ALL PASS' if passed == len(results) else 'SOME FAILED'}")
sys.exit(0 if passed == len(results) else 1)
