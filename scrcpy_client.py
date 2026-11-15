#!/usr/bin/env python3
"""
Minimal scrcpy-server client for PhoneDesk.

Starts the scrcpy server (the same one the `scrcpy` desktop app uses) on a
phone and reads its H.264 video stream over an adb-forwarded socket.

Wire format (checked against scrcpy 5.0.1):
  1 dummy byte, 4-byte codec id ("h264"), then 12-byte packet headers:
    - first bit set   -> session packet: u32 flags, u32 width, u32 height
    - otherwise       -> u64 pts+flags, u32 size, then `size` bytes of H.264
                         bit 62 = config (SPS/PPS), bit 61 = key frame
"""

import collections
import logging
import os
import re
import secrets
import socket
import struct
import subprocess
import threading
import time

logger = logging.getLogger(__name__)

DEVICE_JAR = '/data/local/tmp/phonedesk-scrcpy-server.jar'
SERVER_CANDIDATES = [
    os.environ.get('SCRCPY_SERVER_PATH'),
    '/opt/homebrew/share/scrcpy/scrcpy-server',
    '/usr/local/share/scrcpy/scrcpy-server',
    '/usr/share/scrcpy/scrcpy-server',
]

FLAG_SESSION = 0x80
FLAG_CONFIG = 1 << 62
FLAG_KEY = 1 << 61
PTS_MASK = (1 << 61) - 1

_version = None
_pushed = set()
_setup_lock = threading.Lock()


class ScrcpyError(RuntimeError):
    pass


def find_server_jar():
    for path in SERVER_CANDIDATES:
        if path and os.path.isfile(path):
            return path
    return None


def scrcpy_version():
    """Version of the installed scrcpy. The server refuses any other version string."""
    global _version
    if _version is None:
        try:
            out = subprocess.run(['scrcpy', '--version'], capture_output=True, text=True, timeout=10).stdout
            match = re.search(r'scrcpy\s+(\d+(?:\.\d+)+)', out)
            _version = match.group(1) if match else ''
        except Exception as e:
            logger.warning(f"Could not read scrcpy version: {e}")
            _version = ''
    return _version


def is_available():
    return bool(find_server_jar() and scrcpy_version())


def _push_server(serial, force=False):
    with _setup_lock:
        if serial in _pushed and not force:
            return
        jar = find_server_jar()
        if not jar:
            raise ScrcpyError('scrcpy-server file not found on this computer')
        result = subprocess.run(['adb', '-s', serial, 'push', jar, DEVICE_JAR],
                                capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            raise ScrcpyError(f"could not copy scrcpy-server to phone: {result.stderr.strip() or result.stdout.strip()}")
        _pushed.add(serial)


class ScrcpyVideoSession:
    """
    One scrcpy video stream from one phone.

    on_packet(kind, pts, data) is called from the reader thread:
      'session' -> data = (width, height) of the video
      'config'  -> data = SPS/PPS bytes (Annex B)
      'key'     -> data = key frame bytes (Annex B)
      'delta'   -> data = delta frame bytes (Annex B)
      'closed'  -> stream ended, data = None
    """

    def __init__(self, serial, max_size, max_fps, bit_rate=4_000_000, on_packet=None):
        self.serial = serial
        self.max_size = int(max_size)
        self.max_fps = int(max_fps)
        self.bit_rate = int(bit_rate)
        self.on_packet = on_packet or (lambda kind, pts, data: None)
        self.alive = False
        self.video_size = None
        self._process = None
        self._socket = None
        self._port = None
        self._log = collections.deque(maxlen=20)
        self._stopped = False

    # ---------- start ----------

    def start(self):
        version = scrcpy_version()
        if not version:
            raise ScrcpyError('scrcpy is not installed')
        try:
            self._start(version)
        except ScrcpyError:
            self.stop()
            raise
        except Exception as e:
            self.stop()
            raise ScrcpyError(str(e))

    def _start(self, version):
        _push_server(self.serial)
        scid = '%08x' % (secrets.randbits(31) or 1)

        self._process = subprocess.Popen(
            ['adb', '-s', self.serial, 'shell',
             f'CLASSPATH={DEVICE_JAR}', 'app_process', '/', 'com.genymobile.scrcpy.Server', version,
             f'scid={scid}', 'log_level=info', 'tunnel_forward=true',
             'audio=false', 'control=false', 'cleanup=false', 'power_on=false',
             f'max_size={self.max_size}', f'max_fps={self.max_fps}', f'video_bit_rate={self.bit_rate}',
             'send_device_meta=false', 'send_frame_meta=true', 'send_dummy_byte=true'],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL
        )
        threading.Thread(target=self._drain_log, daemon=True).start()

        result = subprocess.run(
            ['adb', '-s', self.serial, 'forward', 'tcp:0', f'localabstract:scrcpy_{scid}'],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode != 0 or not result.stdout.strip().isdigit():
            raise ScrcpyError(f"adb forward failed: {result.stderr.strip() or result.stdout.strip()}")
        self._port = int(result.stdout.strip())

        # The server needs a moment before it listens. Until then the
        # forwarded connection closes at once, so retry until the dummy byte arrives.
        sock = None
        deadline = time.time() + 8
        while time.time() < deadline and not self._stopped:
            if self._process.poll() is not None:
                break
            try:
                candidate = socket.create_connection(('127.0.0.1', self._port), timeout=2)
                candidate.settimeout(2)
                if candidate.recv(1):
                    sock = candidate
                    break
                candidate.close()
            except OSError:
                pass
            time.sleep(0.1)
        if sock is None:
            raise ScrcpyError('scrcpy server did not start: ' + (' | '.join(self._log) or 'no output'))

        sock.settimeout(5)
        codec = self._read_exact(sock, 4)
        if codec != b'h264':
            sock.close()
            raise ScrcpyError(f'unexpected video codec {codec!r}')
        sock.settimeout(None)
        self._socket = sock
        self.alive = True
        threading.Thread(target=self._read_loop, daemon=True).start()

    def _drain_log(self):
        try:
            for line in self._process.stdout:
                text = line.decode('utf-8', 'replace').strip()
                if text:
                    self._log.append(text)
        except Exception:
            pass

    @staticmethod
    def _read_exact(sock, size):
        chunks = []
        remaining = size
        while remaining:
            chunk = sock.recv(min(remaining, 65536))
            if not chunk:
                raise EOFError('stream closed')
            chunks.append(chunk)
            remaining -= len(chunk)
        return b''.join(chunks)

    # ---------- read ----------

    def _read_loop(self):
        sock = self._socket
        try:
            while not self._stopped:
                header = self._read_exact(sock, 12)
                if header[0] & FLAG_SESSION:
                    width, height = struct.unpack('>II', header[4:12])
                    self.video_size = (width, height)
                    self.on_packet('session', 0, (width, height))
                    continue
                pts_flags, size = struct.unpack('>QI', header)
                if size > 20_000_000:
                    raise ScrcpyError(f'bad packet size {size}')
                data = self._read_exact(sock, size)
                if pts_flags & FLAG_CONFIG:
                    self.on_packet('config', 0, data)
                else:
                    kind = 'key' if pts_flags & FLAG_KEY else 'delta'
                    self.on_packet(kind, pts_flags & PTS_MASK, data)
        except Exception as e:
            if not self._stopped:
                logger.info(f"scrcpy stream for {self.serial} ended: {e}")
        finally:
            self.alive = False
            try:
                self.on_packet('closed', 0, None)
            except Exception:
                pass

    # ---------- stop ----------

    def stop(self):
        self._stopped = True
        self.alive = False
        if self._socket is not None:
            try:
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._socket.close()
            except OSError:
                pass
            self._socket = None
        if self._process is not None:
            try:
                self._process.terminate()
                self._process.wait(timeout=3)
            except Exception:
                try:
                    self._process.kill()
                except Exception:
                    pass
            self._process = None
        if self._port is not None:
            try:
                subprocess.run(['adb', '-s', self.serial, 'forward', '--remove', f'tcp:{self._port}'],
                               capture_output=True, timeout=5)
            except Exception:
                pass
            self._port = None

    def last_log(self):
        return ' | '.join(self._log)


class H264Decoder:
    """Decodes scrcpy packets to PIL images (used for JPEG previews)."""

    def __init__(self):
        self._config = b''
        self._codec = None
        self._new_codec()

    def _new_codec(self):
        import av
        codec = av.CodecContext.create('h264', 'r')
        # No frame threads and low delay: every frame comes out as soon as it goes in
        for setter in (lambda: setattr(codec, 'thread_type', 'NONE'),
                       lambda: setattr(codec, 'thread_count', 1),
                       lambda: setattr(codec, 'options', {'flags': 'low_delay'})):
            try:
                setter()
            except Exception:
                pass
        self._codec = codec

    def feed(self, kind, data):
        """Returns a PIL image when a frame is decoded, else None."""
        import av
        if kind == 'session':
            self._new_codec()
            return None
        if kind == 'config':
            self._config = data
            return None
        if kind not in ('key', 'delta'):
            return None
        payload = self._config + data if kind == 'key' else data
        try:
            frames = self._codec.decode(av.Packet(payload))
        except Exception as e:
            logger.debug(f"H.264 decode error: {e}")
            return None
        if not frames:
            return None
        return frames[-1].to_image()
