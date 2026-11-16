#!/usr/bin/env python3
"""
UI engine for PhoneDesk (Phase 4), built on uiautomator2.

- Resolution-scaled group actions: taps, swipes, text and keys are given as
  percentages of the screen (0-100) and converted to each phone's own pixel
  size (`wm size`, turned to the current orientation), so one action lands
  on the same spot on phones with different resolutions.
- Element actions: find a button or field by text, textContains, resourceId
  or description and tap / type on it. No fixed coordinates.
- Workflows: a JSON list of steps, run on one or many phones in parallel.

Everything here is deterministic: the same step does the same thing on every
run, which is what a UI test needs to be repeatable.
"""

import logging
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
import random
import math
from concurrent.futures import ThreadPoolExecutor

import uiautomator2 as u2

import app_inspector
from screen_streamer import get_real_size

logger = logging.getLogger(__name__)

MAX_STEPS = 200
MAX_WAIT_SECONDS = 60
DEFAULT_ELEMENT_TIMEOUT = 10

SELECTOR_KEYS = ('text', 'textContains', 'resourceId', 'description', 'descriptionContains', 'className')

# type -> required fields
ACTION_FIELDS = {
    'tap': ('x_pct', 'y_pct'),
    'swipe': ('x1_pct', 'y1_pct', 'x2_pct', 'y2_pct'),
    'human_swipe': ('x1_pct', 'y1_pct', 'x2_pct', 'y2_pct'),
    'text': ('text',),
    'key': ('key',),
    'tap_element': (),
    'type_element': ('text',),
    'wait_element': (),
    'launch_app': ('package',),
    'stop_app': ('package',),
    'wait': ('seconds',),
    'random_delay': ('min_sec', 'max_sec'),
    'set_clipboard': ('text',),
}
ELEMENT_ACTIONS = ('tap_element', 'type_element', 'wait_element')

KEY_NAMES = {'home', 'back', 'enter', 'recent', 'menu', 'power', 'volume_up', 'volume_down', 'delete', 'search'}

_devices = {}
_devices_lock = threading.Lock()


class ActionError(RuntimeError):
    pass


# ---------- devices and sizes ----------

def device(serial):
    """Cached uiautomator2 connection. The first call starts its helper on the phone."""
    with _devices_lock:
        d = _devices.get(serial)
        if d is None:
            d = u2.connect(serial)
            _devices[serial] = d
        return d


def forget_device(serial):
    with _devices_lock:
        _devices.pop(serial, None)


def screen_size(serial):
    """(width, height) in pixels for the phone's current orientation."""
    d = device(serial)
    real = get_real_size(serial)
    if real is None:
        return d.window_size()
    width, height = real
    try:
        if int(d.info.get('displayRotation', 0)) % 2 == 1:
            width, height = height, width
    except Exception:
        pass
    return width, height


def pct_to_px(size, x_pct, y_pct):
    """Convert screen percentages (0-100) to pixels on a screen of the given size."""
    width, height = size
    x = min(max(float(x_pct), 0.0), 100.0)
    y = min(max(float(y_pct), 0.0), 100.0)
    return int(round(x / 100.0 * (width - 1))), int(round(y / 100.0 * (height - 1)))


def bezier_curve(p0, p1, p2, t):
    """Calculate point on quadratic Bezier curve at parameter t (0-1)."""
    x = (1-t)**2 * p0[0] + 2*(1-t)*t * p1[0] + t**2 * p2[0]
    y = (1-t)**2 * p0[1] + 2*(1-t)*t * p1[1] + t**2 * p2[1]
    return int(round(x)), int(round(y))


def generate_human_swipe_path(start_x, start_y, end_x, end_y, curve_strength=0.3):
    """Generate a human-like curved swipe path using Bezier curves."""
    # Calculate control point for curve
    dx = end_x - start_x
    dy = end_y - start_y
    
    # Randomize curve direction and strength
    curve_dir = random.choice([-1, 1])
    curve_magnitude = random.uniform(0.2, curve_strength)
    
    # Control point is perpendicular to the swipe direction
    control_x = (start_x + end_x) / 2 + curve_dir * dy * curve_magnitude
    control_y = (start_y + end_y) / 2 - curve_dir * dx * curve_magnitude
    
    # Generate points along the curve
    points = []
    for t in [i/20 for i in range(21)]:
        point = bezier_curve((start_x, start_y), (control_x, control_y), (end_x, end_y), t)
        points.append(point)
    
    return points


def random_duration(min_ms, max_ms):
    """Generate random duration with human-like variability."""
    base = random.uniform(min_ms, max_ms)
    # Add small random variations for human-like timing
    variation = random.uniform(-0.1, 0.1) * base
    return max(min_ms, min(max_ms, base + variation))


# ---------- validation ----------

def selector_of(action):
    """
    The element selector of an action: its "selector" object, or selector keys
    written directly on the action. For type_element the top-level "text" is
    the text to type, so there a text selector must go inside "selector".
    """
    if isinstance(action.get('selector'), dict):
        source, keys = action['selector'], SELECTOR_KEYS
    else:
        source = action
        keys = [k for k in SELECTOR_KEYS if not (k == 'text' and action.get('type') == 'type_element')]
    return {k: str(source[k]) for k in keys if source.get(k) not in (None, '')}


def validate_action(action):
    """Returns an error string, or None if the action is well formed."""
    if not isinstance(action, dict):
        return 'step must be an object'
    kind = action.get('type')
    if kind not in ACTION_FIELDS:
        return f"unknown type {kind!r} (allowed: {', '.join(ACTION_FIELDS)})"
    for field in ACTION_FIELDS[kind]:
        if action.get(field) in (None, ''):
            return f"{kind} needs {field}"
    for field in ('x_pct', 'y_pct', 'x1_pct', 'y1_pct', 'x2_pct', 'y2_pct'):
        if field in ACTION_FIELDS[kind]:
            try:
                value = float(action[field])
            except (TypeError, ValueError):
                return f"{field} must be a number"
            if not 0 <= value <= 100:
                return f"{field} must be between 0 and 100"
    if kind in ELEMENT_ACTIONS and not selector_of(action):
        return f"{kind} needs a selector: text, textContains, resourceId or description"
    if kind in ('launch_app', 'stop_app') and not app_inspector.PACKAGE_RE.match(str(action['package'])):
        return 'invalid package name'
    if kind == 'wait':
        try:
            if not 0 <= float(action['seconds']) <= MAX_WAIT_SECONDS:
                return f'seconds must be between 0 and {MAX_WAIT_SECONDS}'
        except (TypeError, ValueError):
            return 'seconds must be a number'
    return None


def validate_steps(steps):
    """Returns a list of error strings (empty when the workflow is valid)."""
    if not isinstance(steps, list) or not steps:
        return ['steps must be a non-empty list']
    if len(steps) > MAX_STEPS:
        return [f'at most {MAX_STEPS} steps']
    errors = []
    for index, step in enumerate(steps):
        error = validate_action(step)
        if error:
            errors.append(f'step {index + 1}: {error}')
    return errors


# ---------- single actions ----------

def _input_text(serial, text):
    if not text.isascii():
        raise ActionError('text typing over ADB is ASCII only; use type_element for other scripts')
    escaped = text.replace('\\', '\\\\').replace("'", "'\\''").replace(' ', '%s')
    for char in '&|;<>()$`"*?~#':
        escaped = escaped.replace(char, '\\' + char)
    result = subprocess.run(['adb', '-s', serial, 'shell', f"input text '{escaped}'"],
                            capture_output=True, text=True, timeout=20)
    if result.returncode != 0:
        raise ActionError(result.stderr.strip() or 'input text failed')


def _press_key(serial, key):
    key = str(key)
    if key.lower() in KEY_NAMES:
        device(serial).press(key.lower())
        return
    if not re.match(r'^(KEYCODE_[A-Z0-9_]+|\d{1,3})$', key):
        raise ActionError(f'unknown key {key!r}')
    result = subprocess.run(['adb', '-s', serial, 'shell', 'input', 'keyevent', key],
                            capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        raise ActionError(result.stderr.strip() or 'keyevent failed')


def _find(serial, action):
    selector = selector_of(action)
    timeout = min(float(action.get('timeout', DEFAULT_ELEMENT_TIMEOUT)), MAX_WAIT_SECONDS)
    element = device(serial)(**selector)
    if not element.wait(timeout=timeout):
        raise ActionError(f'element not found within {timeout:g}s: {selector}')
    return element, selector


def run_action(serial, action, ready=None):
    """
    Run one action on one phone. Returns a result dict with `success`.
    `ready` is an optional threading.Barrier: the action fires when every
    phone in the group has finished its preparation.
    """
    started = time.time()
    result = {'serial': serial, 'type': action.get('type'), 'success': False}

    passed = {'barrier': False}

    def go():
        if ready is not None:
            passed['barrier'] = True
            try:
                ready.wait(timeout=15)
            except threading.BrokenBarrierError:
                pass

    try:
        error = validate_action(action)
        if error:
            raise ActionError(error)
        kind = action['type']

        if kind == 'tap':
            size = screen_size(serial)
            x, y = pct_to_px(size, action['x_pct'], action['y_pct'])
            d = device(serial)
            go()
            d.click(x, y)
            result.update(x=x, y=y, screen=list(size))

        elif kind == 'swipe':
            size = screen_size(serial)
            x1, y1 = pct_to_px(size, action['x1_pct'], action['y1_pct'])
            x2, y2 = pct_to_px(size, action['x2_pct'], action['y2_pct'])
            duration = min(max(float(action.get('duration_ms', 300)), 50), 5000) / 1000.0
            d = device(serial)
            go()
            d.swipe(x1, y1, x2, y2, duration=duration)
            result.update(start=[x1, y1], end=[x2, y2], duration_ms=int(duration * 1000), screen=list(size))

        elif kind == 'text':
            go()
            _input_text(serial, str(action['text']))

        elif kind == 'key':
            go()
            _press_key(serial, action['key'])

        elif kind == 'tap_element':
            element, selector = _find(serial, action)
            go()
            bounds = element.info.get('bounds', {})
            element.click()
            result.update(selector=selector, bounds=bounds)

        elif kind == 'type_element':
            element, selector = _find(serial, action)
            go()
            element.set_text(str(action['text']))
            result.update(selector=selector)

        elif kind == 'wait_element':
            go()
            _, selector = _find(serial, action)
            result.update(selector=selector)

        elif kind == 'launch_app':
            go()
            app_inspector.launch_app(serial, str(action['package']))

        elif kind == 'stop_app':
            go()
            app_inspector.stop_app(serial, str(action['package']))

        elif kind == 'wait':
            go()
            time.sleep(float(action['seconds']))

        elif kind == 'random_delay':
            go()
            min_sec = float(action['min_sec'])
            max_sec = float(action['max_sec'])
            delay = random.uniform(min_sec, max_sec)
            time.sleep(delay)
            result.update(delay_sec=delay)

        elif kind == 'human_swipe':
            size = screen_size(serial)
            x1, y1 = pct_to_px(size, action['x1_pct'], action['y1_pct'])
            x2, y2 = pct_to_px(size, action['x2_pct'], action['y2_pct'])
            duration = min(max(float(action.get('duration_ms', 800)), 300), 2000) / 1000.0
            
            # Create a curved Bezier path for more human-like swipe
            mid_x = (x1 + x2) / 2
            mid_y = (y1 + y2) / 2
            
            # Add some random curvature to make it more human-like
            curve_strength = random.uniform(0.1, 0.3)
            curve_x = mid_x + random.uniform(-50, 50) * curve_strength
            curve_y = mid_y + random.uniform(-50, 50) * curve_strength
            
            d = device(serial)
            go()
            
            # Perform the curved swipe using multiple small swipes
            steps = int(duration * 30)  # 30 steps per second
            for i in range(steps):
                t = i / (steps - 1)
                x = bezier_curve((x1, y1), (curve_x, curve_y), (x2, y2), t)[0]
                y = bezier_curve((x1, y1), (curve_x, curve_y), (x2, y2), t)[1]
                
                if i == 0:
                    d.swipe(x1, y1, x, y, duration=duration/steps)
                else:
                    d.swipe(x, y, x, y, duration=duration/steps)
                
                # Add small random delays between micro-swipes for human-like variation
                time.sleep(random.uniform(0.01, 0.03))
            
            result.update(start=[x1, y1], end=[x2, y2], duration_ms=int(duration * 1000), 
                         screen=list(size), curved=True)

        elif kind == 'set_clipboard':
            d = device(serial)
            go()
            d.set_clipboard(str(action['text']))

        result['success'] = True
    except (ActionError, app_inspector.InspectorError) as e:
        result['error'] = str(e)
    except Exception as e:
        logger.warning(f"Action {action.get('type')} failed on {serial}: {e}")
        result['error'] = f'{type(e).__name__}: {e}'
        forget_device(serial)   # reconnect next time, the helper may have died
    if ready is not None and not passed['barrier']:
        # Failed during preparation: still check in, so the other phones are not kept waiting
        try:
            ready.wait(timeout=15)
        except threading.BrokenBarrierError:
            pass
    result['ms'] = int((time.time() - started) * 1000)
    return result


# ---------- groups and workflows ----------

def run_group_action(serials, action):
    """Run one action on many phones at the same moment."""
    serials = list(dict.fromkeys(serials))
    if not serials:
        return []
    ready = threading.Barrier(len(serials)) if len(serials) > 1 else None
    with ThreadPoolExecutor(max_workers=min(len(serials), 32)) as pool:
        return list(pool.map(lambda s: run_action(s, action, ready), serials))


def run_workflow_on(serial, steps):
    """Run all steps on one phone. Stops at the first failure unless the step says continue_on_error."""
    results = []
    ok = True
    for index, step in enumerate(steps):
        outcome = run_action(serial, step)
        outcome['step'] = index + 1
        results.append(outcome)
        if not outcome['success']:
            ok = False
            if not step.get('continue_on_error'):
                break
        delay = min(max(float(step.get('delay_ms', 0) or 0), 0), MAX_WAIT_SECONDS * 1000)
        if delay:
            time.sleep(delay / 1000.0)
    return {
        'serial': serial,
        'success': ok and len(results) == len(steps),
        'steps_run': len(results),
        'steps_total': len(steps),
        'results': results,
    }


def run_workflow(serials, steps):
    """Run a workflow on many phones in parallel (each phone runs its steps in order)."""
    serials = list(dict.fromkeys(serials))
    if not serials:
        return []
    with ThreadPoolExecutor(max_workers=min(len(serials), 32)) as pool:
        return list(pool.map(lambda s: run_workflow_on(s, steps), serials))


# ---------- UI tree ----------

def dump_ui(serial, max_nodes=400):
    """XML hierarchy plus a flat list of the elements that can be addressed."""
    xml = device(serial).dump_hierarchy()
    elements = []
    try:
        for node in ET.fromstring(xml.encode('utf-8')).iter('node'):
            text = node.get('text') or ''
            resource_id = node.get('resource-id') or ''
            description = node.get('content-desc') or ''
            clickable = node.get('clickable') == 'true'
            # Keep what a test can address: anything with words, or a clickable control with an id
            if not (text or description or (clickable and resource_id)):
                continue
            elements.append({
                'text': text,
                'resourceId': resource_id,
                'description': description,
                'className': node.get('class') or '',
                'clickable': clickable,
                'bounds': node.get('bounds') or '',
            })
            if len(elements) >= max_nodes:
                break
    except ET.ParseError as e:
        logger.warning(f"UI dump for {serial} could not be parsed: {e}")
    return {'xml': xml, 'elements': elements}


# ---------- recording ----------

class Recorder:
    """Collects the group actions that are executed while recording is on."""

    def __init__(self):
        self._lock = threading.Lock()
        self.active = False
        self.steps = []

    def start(self):
        with self._lock:
            self.active = True
            self.steps = []

    def stop(self):
        with self._lock:
            self.active = False
            return list(self.steps)

    def record(self, action):
        with self._lock:
            if self.active and len(self.steps) < MAX_STEPS:
                self.steps.append(dict(action))

    def status(self):
        with self._lock:
            return {'active': self.active, 'steps': list(self.steps)}


recorder = Recorder()
