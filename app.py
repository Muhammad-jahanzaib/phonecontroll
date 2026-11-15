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

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Global device status and lock
device_status = {}
device_lock = threading.Lock()
content_watchers = {}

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