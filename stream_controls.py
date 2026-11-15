#!/usr/bin/env python3
"""
Stream Controls Blueprint - Handles device input streaming
"""

from flask import Blueprint, request, jsonify
import subprocess
import logging

logger = logging.getLogger(__name__)

controls_bp = Blueprint('controls', __name__)

@controls_bp.route('/api/device/<serial>/keyevent', methods=['POST'])
def device_keyevent(serial):
    """Send key event to device"""
    try:
        data = request.get_json()
        keycode = data.get('keycode')
        
        if keycode is None:
            return jsonify({'error': 'keycode parameter required'}), 400
        
        # Execute ADB keyevent command
        cmd = ['adb', '-s', serial, 'shell', 'input', 'keyevent', str(keycode)]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        
        if result.returncode == 0:
            return jsonify({'success': True, 'serial': serial, 'keycode': keycode})
        else:
            return jsonify({'success': False, 'error': result.stderr}), 500
            
    except Exception as e:
        logger.error(f"Keyevent failed for {serial}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@controls_bp.route('/api/device/<serial>/text', methods=['POST'])
def device_text(serial):
    """Send text input to device"""
    try:
        data = request.get_json()
        text = data.get('text')
        
        if text is None:
            return jsonify({'error': 'text parameter required'}), 400
        
        # Execute ADB text input command
        # Escape special characters for shell
        escaped_text = text.replace("'", "'\\''")
        cmd = ['adb', '-s', serial, 'shell', 'input', 'text', f"'{escaped_text}'"]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        
        if result.returncode == 0:
            return jsonify({'success': True, 'serial': serial, 'text': text})
        else:
            return jsonify({'success': False, 'error': result.stderr}), 500
            
    except Exception as e:
        logger.error(f"Text input failed for {serial}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500