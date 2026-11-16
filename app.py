#!/usr/bin/env python3
"""
PhoneDesk Flask Application - Main entry point
"""

import logging
import threading
import time
from datetime import datetime
from flask import Flask, render_template, jsonify, request
from adb_manager import poll_devices, execute_device_action
from content_watcher import start_content_watchers
from database import Session, Phone, Base, engine
from stream_controls import controls_bp
from screen_streamer import screen_streamer
from grid_manager import grid_bp, init_grid
from app_inspector import inspector_bp
from automation_api import automation_bp, init_automation
import auth_telemetry
import governance
import scheduler_manager
import ig_workflows

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Initialize screen streamer
screen_streamer.init_app(app)

# Register blueprints
app.register_blueprint(controls_bp)
app.register_blueprint(grid_bp)
app.register_blueprint(inspector_bp)
app.register_blueprint(automation_bp)
app.register_blueprint(ig_workflows.ig_bp)

# Global device status and lock
device_status = {}
device_lock = threading.Lock()
content_watchers = {}


def get_live_device_status():
    """Snapshot of online phones for the grid view"""
    with device_lock:
        return dict(device_status)


init_grid(get_live_device_status)
init_automation(get_live_device_status)

# Login / roles first, then locks + audit, then the scheduler (order matters:
# the login check must run before the lock check on every request)
auth_telemetry.init_app(app, get_live_device_status)
governance.init_app(app, get_live_device_status)
scheduler_manager.init_app(app, get_live_device_status)
ig_workflows.init_app(app, get_live_device_status)
screen_streamer.input_gate = governance.stream_input_gate
screen_streamer.actor_provider = auth_telemetry.actor

@app.route('/')
def index():
    """Main dashboard page"""
    return render_template('index.html')

@app.route('/api/devices')
def get_devices():
    """Get current device status"""
    with device_lock:
        devices = list(device_status.values())
    
    # Add database info
    db_session = Session()
    db_phones = db_session.query(Phone).all()
    
    # Merge with live status
    for device in devices:
        db_phone = next((p for p in db_phones if p.serial == device['serial']), None)
        if db_phone:
            device.update(db_phone.to_dict())
    
    db_session.close()
    devices = [d for d in devices if auth_telemetry.can_view(d['serial'])]
    return jsonify(devices)

@app.route('/api/device/<serial>/action', methods=['POST'])
def device_action(serial):
    """Execute action on device"""
    data = request.get_json()
    action = data.get('action')
    
    if not action:
        return jsonify({'error': 'No action specified'}), 400
    
    result = execute_device_action(serial, action, data)
    return jsonify(result)

@app.route('/api/batch/action', methods=['POST'])
def batch_action():
    """Execute action on multiple devices"""
    data = request.get_json()
    action = data.get('action')
    device_serials = data.get('devices', [])
    
    if not action or not device_serials:
        return jsonify({'error': 'Action and devices required'}), 400
    
    results = []
    for serial in device_serials:
        result = execute_device_action(serial, action, data)
        results.append(result)
    
    return jsonify(results)

@app.route('/api/batch/install_apk', methods=['POST'])
def batch_install_apk():
    """Batch install APK on multiple devices"""
    data = request.get_json()
    device_serials = data.get('devices', [])
    file_path = data.get('file_path')
    
    if not file_path or not device_serials:
        return jsonify({'error': 'File path and devices required'}), 400
    
    results = []
    for serial in device_serials:
        result = execute_device_action(serial, 'install_apk', {'file_path': file_path})
        results.append(result)
    
    return jsonify(results)

@app.route('/api/batch/push_file', methods=['POST'])
def batch_push_file():
    """Batch push file to multiple devices"""
    data = request.get_json()
    device_serials = data.get('devices', [])
    file_path = data.get('file_path')
    remote_path = data.get('remote_path')
    
    if not file_path or not remote_path or not device_serials:
        return jsonify({'error': 'File path, remote path, and devices required'}), 400
    
    results = []
    for serial in device_serials:
        result = execute_device_action(serial, 'push_file', {'file_path': file_path, 'remote_path': remote_path})
        results.append(result)
    
    return jsonify(results)

@app.route('/api/batch/shell_command', methods=['POST'])
def batch_shell_command():
    """Batch execute shell command on multiple devices"""
    data = request.get_json()
    device_serials = data.get('devices', [])
    command = data.get('command')
    
    if not command or not device_serials:
        return jsonify({'error': 'Command and devices required'}), 400
    
    results = []
    for serial in device_serials:
        result = execute_device_action(serial, 'shell_command', {'command': command})
        results.append(result)
    
    return jsonify(results)

@app.route('/api/device/<serial>/scrcpy', methods=['POST'])
def launch_scrcpy(serial):
    """Launch scrcpy for device"""
    try:
        import subprocess
        import os
        
        # Check if scrcpy is available
        scrcpy_path = os.environ.get('SCRCPY_PATH', 'scrcpy')
        
        # Launch scrcpy in background
        subprocess.Popen([
            scrcpy_path,
            '-s', serial,
            '--window-title', f'PhoneDesk - {serial}',
            '--max-size', '1024',
            '--bit-rate', '2M'
        ])
        
        return jsonify({'success': True, 'message': f'Launched scrcpy for {serial}'})
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/device/<serial>', methods=['PUT'])
def update_device(serial):
    """Update device metadata"""
    data = request.get_json()
    
    db_session = Session()
    phone = db_session.query(Phone).filter_by(serial=serial).first()
    
    if not phone:
        db_session.close()
        return jsonify({'error': 'Device not found'}), 404
    
    if 'name' in data:
        phone.name = data['name']
    if 'group' in data:
        phone.group = data['group']
    if 'notes' in data:
        phone.notes = data['notes']
    
    db_session.commit()
    db_session.close()
    
    return jsonify({'success': True})

@app.route('/api/device/<serial>/stream/start', methods=['POST'])
def start_stream(serial):
    """Start screen streaming for a device"""
    try:
        data = request.get_json() or {}
        max_size = data.get('max_size', 1024)
        max_fps = data.get('max_fps', 30)
        
        # Check if device is connected
        from adb_manager import get_connected_devices
        devices = get_connected_devices()
        device_connected = serial in devices
        
        if not device_connected:
            return jsonify({'success': False, 'error': 'Device not connected'})
        
        # Create the server-side session so status is active right away
        session = screen_streamer.create_session(serial, max_size, max_fps)

        # Return WebSocket URL for client to connect
        return jsonify({
            'success': True,
            'ws_url': f'ws://{request.host}/ws/stream/{serial}',
            'max_size': session['max_size'],
            'max_fps': session['max_fps']
        })

    except Exception as e:
        logger.error(f"Stream start error: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/device/<serial>/stream/stop', methods=['POST'])
def stop_stream(serial):
    """Stop screen streaming for a device"""
    try:
        screen_streamer.stop_stream(serial)
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/device/<serial>/stream/settings', methods=['POST'])
def stream_settings(serial):
    """Update resolution / FPS of a running stream"""
    data = request.get_json(silent=True) or {}
    max_size = data.get('max_size', data.get('resolution'))
    max_fps = data.get('max_fps', data.get('fps'))

    if max_size is None and max_fps is None:
        return jsonify({'success': False, 'error': 'max_size or max_fps required'}), 400

    settings = screen_streamer.update_settings(serial, max_size, max_fps)
    if settings is None:
        return jsonify({'success': False, 'error': 'No active stream for this device'}), 404

    return jsonify({'success': True, 'serial': serial, **settings})

@app.route('/api/device/<serial>/stream/status', methods=['GET'])
def stream_status(serial):
    """Get streaming status for a device"""
    status = screen_streamer.get_stream_info(serial)
    return jsonify(status)

@app.route('/api/device/<serial>/foreground', methods=['GET'])
def get_foreground_app(serial):
    """Get foreground app/activity"""
    try:
        import subprocess
        import re
        
        # Get foreground activity
        result = subprocess.run([
            'adb', '-s', serial, 'shell',
            'dumpsys', 'activity', 'activities'
        ], capture_output=True, text=True, timeout=10)
        
        if result.returncode == 0:
            # Parse activity info - look for resumed activity
            activity_match = re.search(r'ResumedActivity: ActivityRecord\{[^}]+ ([a-zA-Z0-9._]+)/([a-zA-Z0-9._]+)', result.stdout)
            
            if activity_match:
                package = activity_match.group(1)
                activity = activity_match.group(2)
                return jsonify({
                    'success': True,
                    'package': package,
                    'activity': activity
                })
        
        return jsonify({'success': False, 'error': 'Could not determine foreground app'})
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

def start_background_tasks():
    """Start background polling and watchers"""
    # Start device polling
    polling_thread = threading.Thread(
        target=poll_devices,
        args=(device_status, device_lock),
        daemon=True
    )
    polling_thread.start()
    
    # Start content watchers
    global content_watchers
    content_watchers = start_content_watchers()
    
    logger.info("Background tasks started")

if __name__ == '__main__':
    # Ensure database tables exist
    Base.metadata.create_all(engine)
    
    # Start background tasks
    start_background_tasks()
    
    # Start Flask app
    app.run(host='127.0.0.1', port=8730, debug=True, use_reloader=False)