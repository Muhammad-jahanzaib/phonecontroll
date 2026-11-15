#!/usr/bin/env python3
"""
Screen streaming module for PhoneDesk (Phase 2).

Video comes from scrcpy-server as H.264 and is pushed to the browser over a
WebSocket. The browser decodes it with WebCodecs and draws it on a canvas.

Two fallbacks keep the stream working everywhere:
  - `?mode=jpeg` on the WebSocket: the server decodes the H.264 itself and
    sends JPEG frames (for browsers without WebCodecs).
  - If scrcpy cannot start, frames are captured with `adb exec-out screencap`.

Every info and frame payload carries the phone's real screen size (`real_width`,
`real_height` from `wm size`) so the browser can map clicks to real pixels
no matter what stream resolution is in use.
"""

import base64
import io
import json
import logging
import queue
import re
import struct
import subprocess
import threading
import time

from flask import request
from flask_sock import Sock
from PIL import Image

from scrcpy_client import H264Decoder, ScrcpyError, ScrcpyVideoSession

logger = logging.getLogger(__name__)

MIN_SIZE, MAX_SIZE = 240, 1920
MIN_FPS, MAX_FPS = 1, 30
DEFAULT_SIZE, DEFAULT_FPS, DEFAULT_QUALITY = 1080, 15, 70
SIZE_CACHE_SECONDS = 30

PACKET_CODES = {'config': 0, 'key': 1, 'delta': 2}

_size_cache = {}  # serial -> (width, height, timestamp)
_size_lock = threading.Lock()


def clamp(value, low, high, default):
    """Convert to int and keep inside [low, high]."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def get_real_size(serial):
    """Real screen size from `wm size` (override size if one is set), cached."""
    now = time.time()
    with _size_lock:
        cached = _size_cache.get(serial)
        if cached and now - cached[2] < SIZE_CACHE_SECONDS:
            return cached[0], cached[1]
    try:
        result = subprocess.run(
            ['adb', '-s', serial, 'shell', 'wm', 'size'],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0:
            override = re.search(r'Override size:\s*(\d+)x(\d+)', result.stdout)
            physical = re.search(r'Physical size:\s*(\d+)x(\d+)', result.stdout)
            match = override or physical
            if match:
                size = int(match.group(1)), int(match.group(2))
                with _size_lock:
                    _size_cache[serial] = (size[0], size[1], now)
                return size
    except Exception as e:
        logger.warning(f"Could not read wm size for {serial}: {e}")
    return None


def oriented_real_size(serial, width, height):
    """Real screen size, turned to match a frame of the given shape."""
    real_w, real_h = get_real_size(serial) or (width, height)
    # `wm size` is always reported in portrait. Swap when the screen is rotated.
    if (width > height) != (real_w > real_h):
        real_w, real_h = real_h, real_w
    return real_w, real_h


def bit_rate_for(max_size):
    if max_size >= 1080:
        return 6_000_000
    if max_size >= 720:
        return 4_000_000
    if max_size >= 480:
        return 2_000_000
    return 1_000_000


def capture_frame(serial, max_size=DEFAULT_SIZE, quality=DEFAULT_QUALITY):
    """
    Capture one screen frame as JPEG.

    Returns a dict: jpeg (bytes), width, height (of the JPEG),
    real_width, real_height (phone pixels, in the current orientation).
    Raises RuntimeError if the capture fails.
    """
    result = subprocess.run(
        ['adb', '-s', serial, 'exec-out', 'screencap', '-p'],
        capture_output=True, timeout=10
    )
    if result.returncode != 0 or not result.stdout:
        detail = result.stderr.decode('utf-8', 'replace').strip() or 'empty screenshot'
        raise RuntimeError(f"screencap failed: {detail}")

    try:
        img = Image.open(io.BytesIO(result.stdout))
        img.load()
    except Exception as e:
        raise RuntimeError(f"screenshot could not be decoded: {e}")

    src_w, src_h = img.size
    real = get_real_size(serial) or (src_w, src_h)
    real_w, real_h = real
    # `wm size` is always reported in portrait. Swap when the screen is rotated.
    if (src_w > src_h) != (real_w > real_h):
        real_w, real_h = real_h, real_w

    img = img.convert('RGB')
    if max(src_w, src_h) > max_size:
        img.thumbnail((max_size, max_size), Image.BILINEAR)

    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=quality)
    return {
        'jpeg': buf.getvalue(),
        'width': img.width,
        'height': img.height,
        'real_width': real_w,
        'real_height': real_h,
    }


class ScreenStreamer:
    def __init__(self):
        self.streams = {}  # serial -> session dict
        # Set by app.py: input_gate(serial, message, actor) -> True to allow a tap / swipe / key / text
        self.input_gate = None
        self.actor_provider = None
        self.lock = threading.Lock()
        self.sock = None

    def init_app(self, app):
        """Initialize with Flask app"""
        self.sock = Sock(app)
        self.setup_websocket_routes()

    # ---------- sessions ----------

    def create_session(self, serial, max_size=None, max_fps=None):
        """Create (or update) the stream session for a phone."""
        with self.lock:
            session = self.streams.get(serial)
            if session is None:
                session = {
                    'active': True,
                    'connected': False,
                    'ws': None,
                    'max_size': DEFAULT_SIZE,
                    'max_fps': DEFAULT_FPS,
                    'quality': DEFAULT_QUALITY,
                    'mode': 'h264',
                    'engine': None,
                    'generation': 0,
                    'frames_sent': 0,
                    'last_error': None,
                    'started_at': time.time(),
                }
                self.streams[serial] = session
            if max_size is not None:
                session['max_size'] = clamp(max_size, MIN_SIZE, MAX_SIZE, DEFAULT_SIZE)
            if max_fps is not None:
                session['max_fps'] = clamp(max_fps, MIN_FPS, MAX_FPS, DEFAULT_FPS)
            return session

    def update_settings(self, serial, max_size=None, max_fps=None):
        """Change resolution / FPS of a running session. Returns None if no session."""
        with self.lock:
            session = self.streams.get(serial)
            if session is None:
                return None
            before = (session['max_size'], session['max_fps'])
            if max_size is not None:
                session['max_size'] = clamp(max_size, MIN_SIZE, MAX_SIZE, session['max_size'])
            if max_fps is not None:
                session['max_fps'] = clamp(max_fps, MIN_FPS, MAX_FPS, session['max_fps'])
            if (session['max_size'], session['max_fps']) != before:
                session['generation'] += 1   # the video loop restarts with the new values
            return {'max_size': session['max_size'], 'max_fps': session['max_fps']}

    def stop_stream(self, serial):
        """Stop streaming for a device. Safe to call more than once."""
        with self.lock:
            session = self.streams.pop(serial, None)
        if session is None:
            return False
        session['active'] = False
        ws = session.get('ws')
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        logger.info(f"Stopped stream for {serial}")
        return True

    def get_stream_info(self, serial):
        """Get stream information for a device (JSON safe)."""
        with self.lock:
            session = self.streams.get(serial)
            if session is None:
                return {'active': False, 'connected': False}
            return {
                'active': session['active'],
                'connected': session['connected'],
                'max_size': session['max_size'],
                'max_fps': session['max_fps'],
                'mode': session['mode'],
                'engine': session['engine'],
                'frames_sent': session['frames_sent'],
                'last_error': session['last_error'],
            }

    # ---------- websocket ----------

    def setup_websocket_routes(self):
        """Setup WebSocket routes"""

        @self.sock.route('/ws/stream/<serial>')
        def stream_socket(ws, serial):
            logger.info(f"WebSocket connection established for device {serial}")
            session = self.create_session(serial)
            session['mode'] = 'jpeg' if request.args.get('mode') == 'jpeg' else 'h264'
            who = self.actor_provider() if self.actor_provider else {'username': 'local', 'role': 'admin', 'groups': []}

            old_ws = session.get('ws')
            if old_ws is not None and old_ws is not ws:
                try:
                    old_ws.close()
                except Exception:
                    pass
            session['ws'] = ws
            session['connected'] = True

            sender = threading.Thread(
                target=self._stream_loop, args=(serial, session, ws), daemon=True
            )
            sender.start()

            try:
                while session['active'] and session.get('ws') is ws:
                    message = ws.receive(timeout=1)
                    if message:
                        self.handle_client_message(serial, message, ws, who)
            except Exception as e:
                logger.info(f"WebSocket closed for {serial}: {e}")
            finally:
                if session.get('ws') is ws:
                    session['connected'] = False
                    session['active'] = False
                    with self.lock:
                        if self.streams.get(serial) is session:
                            del self.streams[serial]
                    logger.info(f"Stream session ended for {serial}")

    def _stream_loop(self, serial, session, ws):
        """Run the scrcpy video stream. Fall back to screenshots if scrcpy fails twice."""
        failures = 0
        while session['active'] and session.get('ws') is ws:
            if failures >= 2:
                logger.warning(f"scrcpy unavailable for {serial}, using screenshot fallback")
                self._frame_loop(serial, session, ws)
                return
            outcome = self._scrcpy_loop(serial, session, ws)
            if outcome == 'stop':
                return
            if outcome == 'failed':
                failures += 1
                time.sleep(0.5)
            else:
                failures = 0

    def _send_info(self, serial, session, ws, video_size):
        width, height = video_size
        real_w, real_h = oriented_real_size(serial, width, height)
        ws.send(json.dumps({
            'type': 'info',
            'mode': session['mode'],
            'engine': 'scrcpy',
            'video_width': width,
            'video_height': height,
            'real_width': real_w,
            'real_height': real_h,
            'max_size': session['max_size'],
            'max_fps': session['max_fps'],
        }))
        return real_w, real_h

    def _scrcpy_loop(self, serial, session, ws):
        """
        One scrcpy session. Returns:
          'restart' settings changed or the stream ended after working
          'failed'  scrcpy did not start or never produced a frame
          'stop'    the browser went away
        """
        packets = queue.Queue()
        generation = session['generation']
        video = ScrcpyVideoSession(
            serial, session['max_size'], session['max_fps'],
            bit_rate_for(session['max_size']),
            on_packet=lambda kind, pts, data: packets.put((kind, pts, data))
        )
        try:
            video.start()
        except ScrcpyError as e:
            session['last_error'] = f"scrcpy: {e}"
            logger.warning(f"scrcpy start failed for {serial}: {e}")
            return 'failed'

        session['engine'] = 'scrcpy'
        decoder = H264Decoder() if session['mode'] == 'jpeg' else None
        real = (0, 0)
        got_frame = False
        started = time.time()
        logger.info(f"scrcpy stream started for {serial} ({session['max_size']}px, {session['max_fps']} fps, {session['mode']})")
        try:
            while session['active'] and session.get('ws') is ws:
                if session['generation'] != generation:
                    return 'restart'
                try:
                    kind, pts, data = packets.get(timeout=0.5)
                except queue.Empty:
                    if not got_frame and time.time() - started > 8:
                        session['last_error'] = 'scrcpy: no video received'
                        return 'failed'
                    continue

                if kind == 'closed':
                    if got_frame:
                        time.sleep(0.5)
                        return 'restart'
                    session['last_error'] = 'scrcpy: ' + (video.last_log() or 'stream closed')
                    return 'failed'

                try:
                    if kind == 'session':
                        real = self._send_info(serial, session, ws, data)
                        if decoder is not None:
                            decoder.feed(kind, data)
                        continue
                    if decoder is None:
                        ws.send(bytes([PACKET_CODES[kind]]) + struct.pack('>Q', pts) + data)
                    else:
                        image = decoder.feed(kind, data)
                        if image is not None:
                            buf = io.BytesIO()
                            image.save(buf, 'JPEG', quality=session['quality'])
                            ws.send(json.dumps({
                                'type': 'screenshot',
                                'format': 'jpeg',
                                'data': base64.b64encode(buf.getvalue()).decode('ascii'),
                                'width': image.width,
                                'height': image.height,
                                'real_width': real[0] or image.width,
                                'real_height': real[1] or image.height,
                                'max_size': session['max_size'],
                                'max_fps': session['max_fps'],
                            }))
                except Exception as e:
                    logger.info(f"Video send stopped for {serial}: {e}")
                    return 'stop'

                if kind in ('key', 'delta'):
                    got_frame = True
                    session['frames_sent'] += 1
                    session['last_error'] = None
            return 'stop'
        finally:
            video.stop()

    def _frame_loop(self, serial, session, ws):
        """Fallback: capture screenshots and push them to one WebSocket client."""
        session['engine'] = 'screencap'
        while session['active'] and session.get('ws') is ws:
            started = time.time()
            try:
                frame = capture_frame(serial, session['max_size'], session['quality'])
            except Exception as e:
                session['last_error'] = str(e)
                logger.warning(f"Frame capture failed for {serial}: {e}")
                try:
                    ws.send(json.dumps({'type': 'error', 'message': str(e)}))
                except Exception:
                    break
                time.sleep(1)
                continue

            payload = {
                'type': 'screenshot',
                'format': 'jpeg',
                'data': base64.b64encode(frame['jpeg']).decode('ascii'),
                'width': frame['width'],
                'height': frame['height'],
                'real_width': frame['real_width'],
                'real_height': frame['real_height'],
                'max_size': session['max_size'],
                'max_fps': session['max_fps'],
            }
            try:
                ws.send(json.dumps(payload))
            except Exception as e:
                logger.info(f"Frame send stopped for {serial}: {e}")
                break

            session['frames_sent'] += 1
            session['last_error'] = None
            delay = (1.0 / session['max_fps']) - (time.time() - started)
            if delay > 0:
                time.sleep(delay)

    # ---------- input ----------

    def handle_client_message(self, serial, message, ws=None, who=None):
        """Handle incoming WebSocket messages (touch events, etc.)"""
        try:
            data = json.loads(message)
            action = data.get('action')
            if action not in ('touch', 'swipe', 'key', 'text'):
                return
            if self.input_gate is not None and not self.input_gate(serial, data, who or {}):
                if ws is not None:
                    try:
                        ws.send(json.dumps({'type': 'denied', 'message': 'Input blocked: no permission, or the phone is in use'}))
                    except Exception:
                        pass
                return

            if action == 'touch':
                self.send_touch_event(serial, int(data['x']), int(data['y']))
            elif action == 'swipe':
                self.send_swipe_event(
                    serial, int(data['x1']), int(data['y1']),
                    int(data['x2']), int(data['y2']),
                    clamp(data.get('duration', 300), 50, 5000, 300)
                )
            elif action == 'key':
                self.send_key_event(serial, data['keycode'])
            elif action == 'text':
                self.send_text(serial, data['text'])
        except Exception as e:
            logger.error(f"Error handling message for {serial}: {e}")

    def send_touch_event(self, serial, x, y):
        """Send touch event to device"""
        try:
            subprocess.run(
                ['adb', '-s', serial, 'shell', 'input', 'tap', str(x), str(y)],
                timeout=5
            )
        except Exception as e:
            logger.error(f"Touch event failed for {serial}: {e}")

    def send_swipe_event(self, serial, x1, y1, x2, y2, duration=300):
        """Send swipe event to device"""
        try:
            subprocess.run(
                ['adb', '-s', serial, 'shell', 'input', 'swipe',
                 str(x1), str(y1), str(x2), str(y2), str(duration)],
                timeout=10
            )
        except Exception as e:
            logger.error(f"Swipe event failed for {serial}: {e}")

    def send_key_event(self, serial, keycode):
        """Send key event to device"""
        try:
            subprocess.run(
                ['adb', '-s', serial, 'shell', 'input', 'keyevent', str(keycode)],
                timeout=5
            )
        except Exception as e:
            logger.error(f"Key event failed for {serial}: {e}")

    def send_text(self, serial, text):
        """Send text input to device"""
        try:
            text = text.replace("'", "'\\''")
            subprocess.run(
                ['adb', '-s', serial, 'shell', 'input', 'text', f"'{text}'"],
                timeout=5
            )
        except Exception as e:
            logger.error(f"Text input failed for {serial}: {e}")


# Global instance
screen_streamer = ScreenStreamer()
