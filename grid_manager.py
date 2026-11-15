#!/usr/bin/env python3
"""
Grid manager for PhoneDesk (Phase 3): multi-phone preview wall.

One background worker per watched phone captures low-res JPEG previews
(max_size=360, max_fps=5, quality=60) and keeps only the latest frame.
A worker runs only while its tile is being requested by a browser and is
not paused, so phones nobody is looking at cost no CPU.
"""

import logging
import threading
import time

from flask import Blueprint, Response, jsonify, request

from database import Session, Phone
from screen_streamer import capture_frame

logger = logging.getLogger(__name__)

grid_bp = Blueprint('grid', __name__)

GRID_MAX_SIZE = 360
GRID_MAX_FPS = 5
GRID_QUALITY = 60
GRID_MAX_TILES = 30
IDLE_TIMEOUT = 10       # stop a worker when no browser asked for frames this long
LIVE_WINDOW = 5         # a frame newer than this counts as "live"
RECONNECT_WINDOW = 30   # after a disconnect, show "Reconnecting" this long


class GridManager:
    def __init__(self):
        self.tiles = {}  # serial -> tile dict
        self.lock = threading.Lock()
        self._status_provider = lambda: {}

    def init(self, status_provider):
        """status_provider() must return {serial: live device info} for online phones."""
        self._status_provider = status_provider

    def _tile(self, serial):
        tile = self.tiles.get(serial)
        if tile is None:
            tile = {
                'paused': False,
                'frame': None,
                'seq': 0,
                'frame_time': 0.0,
                'width': 0,
                'height': 0,
                'last_request': 0.0,
                'last_online': 0.0,
                'fail_count': 0,
                'error': None,
                'thread': None,
            }
            self.tiles[serial] = tile
        return tile

    def live_status(self):
        try:
            return dict(self._status_provider() or {})
        except Exception as e:
            logger.error(f"Grid status provider failed: {e}")
            return {}

    def active_workers(self):
        with self.lock:
            return sum(1 for t in self.tiles.values() if t['thread'] is not None)

    # ---------- workers ----------

    def touch(self, serial, online):
        """Record a frame request and make sure a worker runs if it should."""
        with self.lock:
            tile = self._tile(serial)
            now = time.time()
            tile['last_request'] = now
            if online:
                tile['last_online'] = now
            if not online or tile['paused'] or tile['thread'] is not None:
                return tile
            running = sum(1 for t in self.tiles.values() if t['thread'] is not None)
            if running >= GRID_MAX_TILES:
                tile['error'] = f'Grid limit of {GRID_MAX_TILES} live tiles reached'
                return tile
            thread = threading.Thread(target=self._worker, args=(serial,), daemon=True)
            tile['thread'] = thread
            thread.start()
            return tile

    def _worker(self, serial):
        logger.info(f"Grid preview started for {serial}")
        try:
            while True:
                with self.lock:
                    tile = self._tile(serial)
                    idle = time.time() - tile['last_request'] > IDLE_TIMEOUT
                    if tile['paused'] or idle:
                        return
                if serial not in self.live_status():
                    return

                started = time.time()
                try:
                    frame = capture_frame(serial, GRID_MAX_SIZE, GRID_QUALITY)
                    with self.lock:
                        tile['frame'] = frame['jpeg']
                        tile['width'] = frame['width']
                        tile['height'] = frame['height']
                        tile['seq'] += 1
                        tile['frame_time'] = time.time()
                        tile['fail_count'] = 0
                        tile['error'] = None
                except Exception as e:
                    with self.lock:
                        tile['fail_count'] += 1
                        tile['error'] = str(e)
                    time.sleep(1)
                    continue

                delay = (1.0 / GRID_MAX_FPS) - (time.time() - started)
                if delay > 0:
                    time.sleep(delay)
        finally:
            with self.lock:
                self._tile(serial)['thread'] = None
            logger.info(f"Grid preview stopped for {serial}")

    # ---------- pause / resume ----------

    def set_paused(self, serials, paused):
        changed = []
        with self.lock:
            for serial in serials:
                tile = self._tile(serial)
                tile['paused'] = paused
                changed.append(serial)
        return changed

    # ---------- device list ----------

    def devices(self, group=None):
        live = self.live_status()
        now = time.time()

        db_session = Session()
        try:
            phones = {p.serial: p.to_dict() for p in db_session.query(Phone).all()}
        finally:
            db_session.close()

        serials = list(phones.keys()) + [s for s in live if s not in phones]
        result = []
        with self.lock:
            for serial in serials:
                info = phones.get(serial, {'serial': serial, 'name': '', 'group': 'Default'})
                live_info = live.get(serial)
                online = live_info is not None
                tile = self._tile(serial)
                if online:
                    tile['last_online'] = now

                if online:
                    if tile['paused']:
                        state = 'paused'
                    elif tile['frame'] is not None and now - tile['frame_time'] < LIVE_WINDOW:
                        state = 'live'
                    elif tile['fail_count'] > 0:
                        state = 'reconnecting'
                    else:
                        state = 'connecting'
                elif tile['last_online'] and now - tile['last_online'] < RECONNECT_WINDOW:
                    state = 'reconnecting'
                else:
                    state = 'offline'

                entry = {
                    'serial': serial,
                    'name': info.get('name') or '',
                    'group': info.get('group') or 'Default',
                    'model': (live_info or {}).get('model') or info.get('model') or '',
                    'online': online,
                    'battery_level': (live_info or {}).get('battery_level'),
                    'battery_temp': (live_info or {}).get('battery_temp'),
                    'paused': tile['paused'],
                    'state': state,
                    'seq': tile['seq'],
                    'error': tile['error'],
                }
                if group and entry['group'] != group:
                    continue
                result.append(entry)

        result.sort(key=lambda d: (not d['online'], (d['name'] or d['serial']).lower()))
        return result


grid_manager = GridManager()


def init_grid(status_provider):
    grid_manager.init(status_provider)


@grid_bp.route('/api/grid/config')
def grid_config():
    return jsonify({
        'max_size': GRID_MAX_SIZE,
        'max_fps': GRID_MAX_FPS,
        'quality': GRID_QUALITY,
        'max_tiles': GRID_MAX_TILES,
        'active_workers': grid_manager.active_workers(),
    })


@grid_bp.route('/api/grid/devices')
def grid_devices():
    devices = grid_manager.devices(request.args.get('group') or None)
    groups = sorted({d['group'] for d in grid_manager.devices()})
    return jsonify({
        'devices': devices,
        'groups': groups,
        'online_count': sum(1 for d in devices if d['online']),
        'max_tiles': GRID_MAX_TILES,
    })


@grid_bp.route('/api/grid/frame/<serial>')
def grid_frame(serial):
    """
    Latest preview JPEG for one phone.
    200 image/jpeg  new frame (header X-Frame-Seq)
    204             nothing newer than ?since=, paused, or still warming up
    503             phone is offline
    """
    online = serial in grid_manager.live_status()
    tile = grid_manager.touch(serial, online)

    if not online:
        return jsonify({'success': False, 'state': 'offline', 'error': 'Device not connected'}), 503

    try:
        since = int(request.args.get('since', -1))
    except ValueError:
        since = -1

    with grid_manager.lock:
        frame, seq, paused = tile['frame'], tile['seq'], tile['paused']

    if paused or frame is None or seq <= since:
        response = Response(status=204)
    else:
        response = Response(frame, mimetype='image/jpeg')
    response.headers['X-Frame-Seq'] = str(seq)
    response.headers['X-Grid-Paused'] = '1' if paused else '0'
    response.headers['Cache-Control'] = 'no-store'
    return response


def _serials_from_request():
    data = request.get_json(silent=True) or {}
    if data.get('all'):
        return [d['serial'] for d in grid_manager.devices()]
    serials = data.get('serials') or []
    if data.get('serial'):
        serials = list(serials) + [data['serial']]
    return [str(s) for s in serials]


@grid_bp.route('/api/grid/pause', methods=['POST'])
def grid_pause():
    serials = _serials_from_request()
    if not serials:
        return jsonify({'success': False, 'error': 'serials or all required'}), 400
    changed = grid_manager.set_paused(serials, True)
    return jsonify({'success': True, 'paused': changed})


@grid_bp.route('/api/grid/resume', methods=['POST'])
def grid_resume():
    serials = _serials_from_request()
    if not serials:
        return jsonify({'success': False, 'error': 'serials or all required'}), 400
    changed = grid_manager.set_paused(serials, False)
    return jsonify({'success': True, 'resumed': changed})
