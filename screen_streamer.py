#!/usr/bin/env python3
"""
Screen streaming module for PhoneDesk (Phase 2).

Frames are captured with `adb exec-out screencap -p`, resized and encoded as
JPEG with Pillow, then pushed to the browser over a WebSocket.

Every frame payload carries the phone's real screen size (`real_width`,
`real_height` from `wm size`) so the browser can map clicks to real pixels
no matter what stream resolution is in use.
"""

import base64
import io
import json
import logging
import re
import subprocess
import threading
import time

from flask_sock import Sock
from PIL import Image

logger = logging.getLogger(__name__)

MIN_SIZE, MAX_SIZE = 240, 1920
MIN_FPS, MAX_FPS = 1, 30
DEFAULT_SIZE, DEFAULT_FPS, DEFAULT_QUALITY = 1080, 15, 70
SIZE_CACHE_SECONDS = 30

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
            if max_size is not None:
                session['max_size'] = clamp(max_size, MIN_SIZE, MAX_SIZE, session['max_size'])
            if max_fps is not None:
                session['max_fps'] = clamp(max_fps, MIN_FPS, MAX_FPS, session['max_fps'])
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

            old_ws = session.get('ws')
            if old_ws is not None and old_ws is not ws:
                try:
                    old_ws.close()
                except Exception:
                    pass
            session['ws'] = ws
            session['connected'] = True

            sender = threading.Thread(
                target=self._frame_loop, args=(serial, session, ws), daemon=True
            )
            sender.start()

            try:
                while session['active'] and session.get('ws') is ws:
                    message = ws.receive(timeout=1)
                    if message:
                        self.handle_client_message(serial, message)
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

    def _frame_loop(self, serial, session, ws):
        """Capture frames and push them to one WebSocket client."""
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

    def handle_client_message(self, serial, message):
        """Handle incoming WebSocket messages (touch events, etc.)"""
        try:
            data = json.loads(message)
            action = data.get('action')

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
