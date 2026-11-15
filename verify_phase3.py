#!/usr/bin/env python3
"""Verification for Phase 2 (scrcpy H.264 streaming) + Phase 3 grid. Run while the server is up:
    venv/bin/python verify_phase3.py
Does not send any taps or key presses to the phones."""
import io
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import base64
import struct

import av

from PIL import Image
from simple_websocket import Client

BASE = 'http://127.0.0.1:8730'
results = []


def check(name, ok, detail=''):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ''))


def http(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def js(raw):
    return json.loads(raw.decode())


status, _, page = http('GET', '/')
page = page.decode()
check('Dashboard loads', status == 200)
check('Grid View tab present', 'Grid View' in page and 'id="grid-wall"' in page and '/static/grid.js' in page)
status, _, raw = http('GET', '/static/grid.js')
check('static/grid.js served', status == 200 and b'PhoneDeskGrid' in raw)

status, _, raw = http('GET', '/api/devices')
devices = js(raw)
online = [d['serial'] for d in devices if d.get('online')]
check('At least one phone online', bool(online), f"{len(online)} online")
if not online:
    print('\nNo phone online: stream and grid frame tests cannot run.')
    sys.exit(1)
serial = online[0]

wm = subprocess.run(['adb', '-s', serial, 'shell', 'wm', 'size'], capture_output=True, text=True).stdout
m = re.search(r'Override size:\s*(\d+)x(\d+)', wm) or re.search(r'Physical size:\s*(\d+)x(\d+)', wm)
wm_size = (int(m.group(1)), int(m.group(2)))

# ---------- Phase 2 ----------
status, _, raw = http('POST', f'/api/device/{serial}/stream/start', {'max_size': 1080, 'max_fps': 10})
start = js(raw)
check('stream/start succeeds', status == 200 and start.get('success') is True)
status, _, raw = http('GET', f'/api/device/{serial}/stream/status')
check('stream/status active right after start', js(raw).get('active') is True)


def read_frame(ws):
    while True:
        msg = json.loads(ws.receive(timeout=15))
        if msg.get('type') == 'screenshot':
            return msg


# --- H.264 mode (what the browser uses with WebCodecs) ---
t0 = time.time()
ws = Client.connect(start['ws_url'] + '?mode=h264')
info, config, key, first_frame_at, binary = None, None, None, None, 0
deadline = time.time() + 12
while time.time() < deadline and key is None:
    msg = ws.receive(timeout=12)
    if isinstance(msg, str):
        data = json.loads(msg)
        if data.get('type') == 'info':
            info = data
    elif msg:
        binary += 1
        if msg[0] == 0:
            config = msg[9:]
        elif msg[0] == 1:
            key = msg[9:]
            first_frame_at = time.time() - t0
check('H.264: info message with engine scrcpy', info is not None and info.get('engine') == 'scrcpy',
      str({k: info.get(k) for k in ('engine', 'video_width', 'video_height')}) if info else 'no info')
check('H.264: info carries real_width / real_height matching `wm size`',
      info is not None and sorted((info['real_width'], info['real_height'])) == sorted(wm_size),
      f"{info.get('real_width')}x{info.get('real_height')}" if info else '')
check('H.264: config packet has SPS', config is not None and b'\x00\x00\x01\x67' in config.replace(b'\x00\x00\x00\x01', b'\x00\x00\x01'))
check('H.264: key frame received', key is not None, f"first frame after {first_frame_at:.2f}s" if first_frame_at else '')
decoded = None
if config and key:
    codec = av.CodecContext.create('h264', 'r')
    out = codec.decode(av.Packet(config + key)) or codec.decode(None)
    decoded = out[0] if out else None
check('H.264: key frame decodes to a picture within max_size 1080',
      decoded is not None and max(decoded.width, decoded.height) <= 1080,
      f"{decoded.width}x{decoded.height}" if decoded is not None else 'not decodable')
status, _, raw = http('GET', f'/api/device/{serial}/stream/status')
st = js(raw)
check('stream/status reports scrcpy engine, h264 mode', st.get('engine') == 'scrcpy' and st.get('mode') == 'h264', str({k: st.get(k) for k in ('engine', 'mode', 'frames_sent')}))
http('POST', f'/api/device/{serial}/stream/settings', {'max_size': 480, 'max_fps': 10})
info2, key2 = None, None
deadline = time.time() + 12
while time.time() < deadline and (info2 is None or key2 is None):
    try:
        msg = ws.receive(timeout=12)
    except Exception:
        break
    if isinstance(msg, str):
        data = json.loads(msg)
        if data.get('type') == 'info' and data.get('max_size') == 480:
            info2 = data
    elif msg and msg[0] == 1 and info2 is not None:
        key2 = msg
check('H.264: Apply Settings restarts video at the new size',
      info2 is not None and key2 is not None and max(info2['video_width'], info2['video_height']) <= 480,
      f"{info2['video_width']}x{info2['video_height']}" if info2 else '')
try:
    ws.close()
except Exception:
    pass
time.sleep(1.5)

# --- JPEG mode (fallback for browsers without WebCodecs) ---
status, _, raw = http('POST', f'/api/device/{serial}/stream/start', {'max_size': 1080, 'max_fps': 10})
start = js(raw)
ws = Client.connect(start['ws_url'] + '?mode=jpeg')
frames = [read_frame(ws) for _ in range(3)]
f = frames[-1]
jpeg = base64.b64decode(f['data'])
check('JPEG mode: WebSocket delivers 3 JPEG frames', all(base64.b64decode(x['data'])[:2] == b'\xff\xd8' for x in frames))
check('Frames carry real_width / real_height', all('real_width' in x and 'real_height' in x for x in frames),
      f"{f.get('real_width')}x{f.get('real_height')}")
check('real size matches `wm size`', sorted((f['real_width'], f['real_height'])) == sorted(wm_size),
      f"wm size {wm_size[0]}x{wm_size[1]}")
check('Frame respects max_size 1080', max(Image.open(io.BytesIO(jpeg)).size) <= 1080,
      'x'.join(map(str, Image.open(io.BytesIO(jpeg)).size)))

status, _, raw = http('POST', f'/api/device/{serial}/stream/settings', {'resolution': 480, 'fps': 5})
s = js(raw)
check('stream/settings updates max_size and max_fps',
      status == 200 and s.get('success') and s.get('max_size') == 480 and s.get('max_fps') == 5, str(s))
small = None
for _ in range(6):
    x = read_frame(ws)
    size = Image.open(io.BytesIO(base64.b64decode(x['data']))).size
    if max(size) <= 480:
        small = (x, size)
        break
check('New resolution applied to live stream', small is not None, 'x'.join(map(str, small[1])) if small else '')
check('real size unchanged at lower resolution',
      small is not None and sorted((small[0]['real_width'], small[0]['real_height'])) == sorted(wm_size))
status, _, raw = http('POST', f'/api/device/{serial}/stream/settings', {})
check('stream/settings rejects empty body', status == 400)
status, _, raw = http('POST', '/api/device/NO_SUCH_PHONE/stream/settings', {'max_fps': 5})
check('stream/settings 404 without active stream', status == 404)

status, _, raw = http('POST', f'/api/device/{serial}/stream/stop')
check('stream/stop succeeds', js(raw).get('success') is True)
try:
    ws.close()
except Exception:
    pass
time.sleep(1.5)
status, _, raw = http('GET', f'/api/device/{serial}/stream/status')
check('stream/status inactive after stop', js(raw).get('active') is False)
status, _, raw = http('POST', f'/api/device/{serial}/stream/stop')
check('stream/stop safe to call twice', status == 200)

# ---------- Phase 3 ----------
status, _, raw = http('GET', '/api/grid/config')
cfg = js(raw)
check('Grid config is 360px / 5 FPS / quality 60 / 30 tiles',
      (cfg.get('max_size'), cfg.get('max_fps'), cfg.get('quality'), cfg.get('max_tiles')) == (360, 5, 60, 30), str(cfg))

http('POST', '/api/grid/resume', {'all': True})
status, _, raw = http('GET', '/api/grid/devices')
gd = js(raw)
entry = next((d for d in gd['devices'] if d['serial'] == serial), None)
check('Grid device list has name / group / battery / state',
      entry is not None and all(k in entry for k in ('name', 'group', 'battery_level', 'state', 'paused', 'online')),
      str({k: entry.get(k) for k in ('group', 'battery_level', 'state')}) if entry else '')
check('Grid device list returns groups', isinstance(gd.get('groups'), list) and len(gd['groups']) >= 1, str(gd.get('groups')))
status, _, raw = http('GET', f"/api/grid/devices?group={urllib.request.quote(entry['group'])}")
check('Group filter works', any(d['serial'] == serial for d in js(raw)['devices']))
status, _, raw = http('GET', '/api/grid/devices?group=__no_such_group__')
check('Group filter excludes other groups', js(raw)['devices'] == [])

seq, first = -1, None
deadline = time.time() + 12
while time.time() < deadline:
    status, headers, raw = http('GET', f'/api/grid/frame/{serial}?since={seq}')
    if status == 200:
        first = raw
        seq = int(headers['X-Frame-Seq'])
        break
    time.sleep(0.2)
check('Grid frame arrives as JPEG', first is not None and first[:2] == b'\xff\xd8')
if first:
    size = Image.open(io.BytesIO(first)).size
    check('Grid frame is low-res (max 360px)', max(size) <= 360, f"{size[0]}x{size[1]}, {len(first)} bytes")

count, t0 = 1, time.time()
while time.time() - t0 < 3:
    status, headers, raw = http('GET', f'/api/grid/frame/{serial}?since={seq}')
    if status == 200:
        count += 1
        seq = int(headers['X-Frame-Seq'])
    time.sleep(0.03)
fps = count / 3
check('Grid preview never exceeds 5 FPS', fps <= 5.5, f"{count} frames in 3s on a still screen")
status, _, raw = http('GET', '/api/grid/devices')
entry = next(d for d in js(raw)['devices'] if d['serial'] == serial)
check('Grid preview uses scrcpy and shows "live"', entry.get('engine') == 'scrcpy' and entry['state'] == 'live',
      str({k: entry.get(k) for k in ('engine', 'state')}))
status, headers, raw = http('GET', f'/api/grid/frame/{serial}?since={seq + 1000}')
check('No duplicate frame when nothing is new (204)', status == 204)

status, _, raw = http('POST', '/api/grid/pause', {'serials': [serial]})
check('Pause one phone', js(raw).get('success') is True)
time.sleep(1.5)
status, headers, raw = http('GET', f'/api/grid/frame/{serial}?since=-1')
check('Paused phone sends no frames', status == 204 and headers.get('X-Grid-Paused') == '1')
status, _, raw = http('GET', '/api/grid/devices')
check('Paused phone shows state "paused"', next(d for d in js(raw)['devices'] if d['serial'] == serial)['state'] == 'paused')
status, _, raw = http('GET', '/api/grid/config')
check('Paused phone uses no capture worker', js(raw)['active_workers'] == 0, f"{js(raw)['active_workers']} workers")

status, _, raw = http('POST', '/api/grid/resume', {'serials': [serial]})
check('Resume one phone', js(raw).get('success') is True)
got = False
deadline = time.time() + 12
while time.time() < deadline:
    status, headers, raw = http('GET', f'/api/grid/frame/{serial}?since={seq}')
    if status == 200:
        got = True
        break
    time.sleep(0.2)
check('Frames flow again after resume', got)

status, _, raw = http('POST', '/api/grid/pause', {'all': True})
check('Pause All', js(raw).get('success') is True and serial in js(raw).get('paused', []))
status, _, raw = http('POST', '/api/grid/resume', {'all': True})
check('Resume All', js(raw).get('success') is True and serial in js(raw).get('resumed', []))
status, _, raw = http('POST', '/api/grid/pause', {})
check('Pause rejects empty request', status == 400)

status, _, raw = http('GET', '/api/grid/frame/NO_SUCH_PHONE')
check('Offline phone returns 503 placeholder state', status == 503 and js(raw).get('state') == 'offline')

passed = sum(results)
print(f"\n{passed}/{len(results)} checks passed: {'ALL PASS' if passed == len(results) else 'SOME FAILED'}")
sys.exit(0 if passed == len(results) else 1)
