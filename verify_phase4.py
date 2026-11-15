#!/usr/bin/env python3
"""Verification for the App Inspector (Phase 2) and Phase 4 (UI engine, workflows, MCP).
Run while the server is up:   venv/bin/python verify_phase4.py

Everything it does on the phone happens inside the Android Settings app:
it opens Settings, opens the settings search, types "wifi", scrolls, then
closes Settings again. It changes no setting."""
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = 'http://127.0.0.1:8730'
SETTINGS = 'com.android.settings'
SEARCH = 'com.android.settings.intelligence'   # the settings search screen is its own app
HERE = os.path.dirname(os.path.abspath(__file__))
results = []


def check(name, ok, detail=''):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ''))


def http(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.status, json.loads(r.read().decode() or '{}')
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {}


def foreground(serial):
    return http('GET', f'/api/device/{serial}/foreground')[1].get('package')


def first(result):
    return (result.get('results') or [{}])[0]


status, devices = http('GET', '/api/devices')
online = [d['serial'] for d in devices if d.get('online')]
check('At least one phone online', bool(online), f"{len(online)} online")
if not online:
    sys.exit(1)
S = online[0]
wm = subprocess.run(['adb', '-s', S, 'shell', 'wm', 'size'], capture_output=True, text=True).stdout
import re
m = re.search(r'Override size:\s*(\d+)x(\d+)', wm) or re.search(r'Physical size:\s*(\d+)x(\d+)', wm)
W, H = int(m.group(1)), int(m.group(2))

print('\n--- App Inspector ---')
status, apps = http('GET', f'/api/device/{S}/apps')
check('GET /apps lists third-party apps', status == 200 and apps.get('success') and apps['count'] > 0, f"{apps.get('count')} apps")
check('Every app has a name and a package', all(a.get('name') and a.get('package') for a in apps.get('apps', [])))
known = sum(1 for a in apps.get('apps', []) if a['name_source'] == 'known')
print(f"      names: {known} from the known-apps table, {apps.get('count', 0) - known} derived from the package name")
status, all_apps = http('GET', f'/api/device/{S}/apps?all=1')
check('GET /apps?all=1 includes system apps', all_apps.get('count', 0) > apps.get('count', 0)
      and any(a['package'] == SETTINGS for a in all_apps.get('apps', [])), f"{all_apps.get('count')} apps")
status, r = http('POST', f'/api/device/{S}/apps/not_a_package/launch')
check('Launch rejects an invalid package name (400)', status == 400)
status, r = http('POST', f'/api/device/{S}/apps/com.example.not.installed/launch')
check('Launch reports an app that is not installed (404)', status == 404, r.get('error', ''))
http('POST', f'/api/device/{S}/apps/{SETTINGS}/stop')
status, r = http('POST', f'/api/device/{S}/apps/{SETTINGS}/launch')
time.sleep(2)
check('Launch opens the app on the phone', status == 200 and r.get('success') and foreground(S) == SETTINGS, f"foreground: {foreground(S)}")
status, r = http('POST', f'/api/device/{S}/apps/{SETTINGS}/stop')
time.sleep(1.5)
check('Stop force-stops the app', status == 200 and r.get('success') and foreground(S) != SETTINGS, f"foreground: {foreground(S)}")

print('\n--- Phase 4: scaling and group actions ---')
status, screen = http('GET', f'/api/device/{S}/screen')
check('Screen size comes from `wm size`', (screen.get('width'), screen.get('height')) == (W, H), f"{screen.get('width')}x{screen.get('height')}")
status, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'tap', 'x_pct': 50, 'y_pct': 0.5}})
t = first(r)
check('Tap: percent scaled to this phone\'s pixels', t.get('success') and t.get('x') == round(0.5 * (W - 1)) and t.get('y') == round(0.005 * (H - 1)),
      f"50%, 0.5% -> {t.get('x')}, {t.get('y')} on {W}x{H} (status bar, nothing pressed)")
status, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'tap', 'x_pct': 150, 'y_pct': 10}})
check('Out-of-range percent is rejected (400)', status == 400, r.get('error', ''))
status, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'fly'}})
check('Unknown action type is rejected (400)', status == 400)
status, r = http('POST', '/api/group/action', {'serials': [S, 'OFFLINE_PHONE'], 'action': {'type': 'wait', 'seconds': 0}})
by = {x['serial']: x for x in r.get('results', [])}
check('Group action reports each phone separately', by.get(S, {}).get('success') is True
      and by.get('OFFLINE_PHONE', {}).get('error') == 'Device not connected', str(r.get('summary')))
status, r = http('POST', '/api/group/action', {'all_online': True, 'action': {'type': 'launch_app', 'package': SETTINGS}})
check('Group launch_app on all online phones', r.get('success') is True and len(r.get('results', [])) == len(online))
status, r = http('POST', '/api/group/action', {'group': 'Default', 'action': {'type': 'wait_element', 'text': 'Connections', 'timeout': 10}})
check('Target by group + wait_element by text', r.get('success') is True, str(r.get('summary')))

print('\n--- Phase 4: element actions (no coordinates) ---')
status, dump = http('GET', f'/api/device/{S}/ui/dump')
texts = [e['text'] for e in dump.get('elements', [])]
check('UI dump returns XML and elements', dump.get('success') and dump.get('xml', '').startswith('<?xml') and 'Connections' in texts,
      f"{dump.get('element_count')} elements")
status, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'swipe', 'x1_pct': 50, 'y1_pct': 70, 'x2_pct': 50, 'y2_pct': 40, 'duration_ms': 300}})
sw = first(r)
check('Swipe: both ends scaled to pixels', sw.get('success') and sw.get('start') == [round(0.5 * (W - 1)), round(0.7 * (H - 1))]
      and sw.get('end') == [round(0.5 * (W - 1)), round(0.4 * (H - 1))], f"{sw.get('start')} -> {sw.get('end')}")
status, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'tap_element', 'resourceId': 'com.android.settings:id/search_src_text'}})
check('tap_element by resourceId (opens settings search)', first(r).get('success') is True, first(r).get('error', ''))
status, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'type_element', 'resourceId': 'com.android.settings.intelligence:id/search_src_text', 'text': 'wifi'}})
check('type_element sets text in the search field', first(r).get('success') is True, first(r).get('error', ''))
status, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'wait_element', 'textContains': 'Wi-Fi', 'timeout': 10}})
check('wait_element by textContains finds a search result', first(r).get('success') is True, first(r).get('error', ''))
status, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'tap_element', 'description': 'No such button anywhere', 'timeout': 2}})
check('Missing element fails cleanly with a reason', first(r).get('success') is False and 'not found' in first(r).get('error', ''), first(r).get('error', ''))
status, r = http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'key', 'key': 'back'}})
check('key action (back)', first(r).get('success') is True)
http('POST', f'/api/device/{S}/apps/{SEARCH}/stop')

print('\n--- Phase 4: recording and workflows ---')
http('POST', '/api/group/record/start')
http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'wait', 'seconds': 0}})
status, rec = http('POST', '/api/group/record/stop', {})
check('Recording captures executed actions as steps', rec.get('steps') == [{'type': 'wait', 'seconds': 0}], str(rec.get('steps')))

name = f'verify-{int(time.time())}'
steps = [
    {'type': 'stop_app', 'package': SEARCH},
    {'type': 'stop_app', 'package': SETTINGS},
    {'type': 'launch_app', 'package': SETTINGS, 'delay_ms': 500},
    {'type': 'wait_element', 'text': 'Connections', 'timeout': 10},
    {'type': 'swipe', 'x1_pct': 50, 'y1_pct': 70, 'x2_pct': 50, 'y2_pct': 40},
    {'type': 'wait', 'seconds': 0.5},
    {'type': 'stop_app', 'package': SETTINGS},
]
status, bad = http('POST', '/api/workflows', {'name': name, 'steps': [{'type': 'tap'}]})
check('Invalid workflow is rejected with the reason (400)', status == 400, bad.get('error', ''))
status, made = http('POST', '/api/workflows', {'name': name, 'steps': steps})
wf = made.get('workflow', {})
check('Create workflow', status == 201 and wf.get('step_count') == len(steps), f"id {wf.get('id')}")
status, dup = http('POST', '/api/workflows', {'name': name, 'steps': steps})
check('Duplicate name is rejected (409)', status == 409)
status, listed = http('GET', '/api/workflows')
check('List workflows', any(w['id'] == wf.get('id') for w in listed.get('workflows', [])))
status, upd = http('PUT', f"/api/workflows/{wf.get('id')}", {'description': 'verification run'})
check('Update workflow', upd.get('success') and upd['workflow']['description'] == 'verification run')
status, run = http('POST', f"/api/workflows/{wf.get('id')}/run", {'serials': [S, 'OFFLINE_PHONE']})
by = {x['serial']: x for x in run.get('results', [])}
mine = by.get(S, {})
check('Run saved workflow: all steps pass on the phone', mine.get('success') is True and mine.get('steps_run') == len(steps),
      f"{mine.get('steps_run')}/{mine.get('steps_total')} steps" + ('' if mine.get('success') else ' ' + str([x for x in mine.get('results', []) if not x.get('success')])))
check('Run reports an offline phone as failed', by.get('OFFLINE_PHONE', {}).get('success') is False)
status, adhoc = http('POST', '/api/workflows/run', {'serials': [S], 'steps': [
    {'type': 'wait_element', 'text': 'Nope never here', 'timeout': 1}, {'type': 'wait', 'seconds': 0}]})
a = first(adhoc)
check('Workflow stops at the first failed step', a.get('success') is False and a.get('steps_run') == 1 and a.get('steps_total') == 2)

print('\n--- Phase 4: MCP server ---')


async def mcp_checks(workflow_id):
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters
    params = StdioServerParameters(command=sys.executable, args=[os.path.join(HERE, 'mcp_server.py')])

    def payload(result):
        if getattr(result, 'structured_content', None):
            return result.structured_content
        if getattr(result, 'structuredContent', None):
            return result.structuredContent
        for item in result.content:
            if getattr(item, 'text', None):
                return json.loads(item.text)
        return {}

    async with Client(params) as client:
        tools = await client.list_tools()
        names = {t.name for t in tools.tools}
        wanted = {'list_devices', 'tap_element', 'swipe', 'input_text', 'launch_app', 'run_workflow'}
        check('MCP server lists its tools', wanted <= names, ', '.join(sorted(names)))
        listed = payload(await client.call_tool('list_devices', {}))
        check('MCP list_devices returns the phone', any(d['serial'] == S for d in listed.get('devices', [])), f"{listed.get('online_count')} online")
        launched = payload(await client.call_tool('launch_app', {'package': SETTINGS, 'serials': [S]}))
        check('MCP launch_app', launched.get('success') is True)
        tapped = payload(await client.call_tool('tap_element', {'text': 'No such element', 'serials': [S], 'timeout': 1}))
        check('MCP tap_element reports a missing element', tapped.get('success') is False and 'not found' in str(tapped))
        ran = payload(await client.call_tool('run_workflow', {'workflow_id': workflow_id, 'serials': [S]}))
        check('MCP run_workflow runs the saved workflow', ran.get('success') is True, str(ran.get('summary')))

try:
    asyncio.run(mcp_checks(wf.get('id')))
except Exception as e:
    check('MCP server reachable over stdio', False, f'{type(e).__name__}: {e}')

status, gone = http('DELETE', f"/api/workflows/{wf.get('id')}")
check('Delete workflow', gone.get('success') is True and http('GET', f"/api/workflows/{wf.get('id')}")[0] == 404)
http('POST', f'/api/device/{S}/apps/{SEARCH}/stop')
http('POST', f'/api/device/{S}/apps/{SETTINGS}/stop')
http('POST', '/api/group/action', {'serials': [S], 'action': {'type': 'key', 'key': 'home'}})

passed = sum(results)
print(f"\n{passed}/{len(results)} checks passed: {'ALL PASS' if passed == len(results) else 'SOME FAILED'}")
sys.exit(0 if passed == len(results) else 1)
