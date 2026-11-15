"""
ADB device management and polling functions
"""

import logging
import time
import subprocess
import json
from datetime import datetime
from database import Session, Phone

logger = logging.getLogger(__name__)

def run_adb_command(serial, command):
    """Run ADB command for specific device"""
    try:
        if serial:
            cmd = ['adb', '-s', serial, 'shell', command]
        else:
            cmd = ['adb', 'shell', command]
        
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            return result.stdout.strip()
        else:
            return None
    except Exception as e:
        logger.error(f"ADB command failed: {e}")
        return None

def get_device_info(serial):
    """Get comprehensive device information"""
    try:
        info = {
            'serial': serial,
            'online': True,
            'last_update': datetime.now().isoformat()
        }
        
        # Get basic device info
        model = run_adb_command(serial, 'getprop ro.product.model')
        info['model'] = model if model else 'Unknown'
        
        android_version = run_adb_command(serial, 'getprop ro.build.version.release')
        info['android_version'] = android_version if android_version else 'Unknown'
        
        # Get battery info
        battery_info = run_adb_command(serial, 'dumpsys battery')
        if battery_info:
            for line in battery_info.split('\n'):
                if 'level:' in line:
                    info['battery_level'] = int(line.split(':')[1].strip())
                elif 'temperature:' in line:
                    temp = int(line.split(':')[1].strip())
                    info['battery_temp'] = round(temp / 10.0, 1)  # Convert to Celsius
        else:
            info['battery_level'] = 0
            info['battery_temp'] = 0.0
        
        return info
    
    except Exception as e:
        return {
            'serial': serial,
            'online': False,
            'last_update': datetime.now().isoformat(),
            'error': str(e)
        }

def get_connected_devices():
    """Get list of connected ADB devices"""
    try:
        result = subprocess.run(['adb', 'devices'], capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            devices = []
            lines = result.stdout.strip().split('\n')[1:]  # Skip first line
            for line in lines:
                if line.strip() and '\t' in line:
                    serial, status = line.split('\t')
                    if status == 'device':  # Only include connected devices
                        devices.append(serial)
            return devices
        return []
    except Exception as e:
        logger.error(f"Error getting devices: {e}")
        return []

def poll_devices(device_status, device_lock):
    """Continuously poll connected devices"""
    while True:
        try:
            devices = get_connected_devices()
            
            current_status = {}
            
            # Check existing devices
            for serial in devices:
                device_info = get_device_info(serial)
                current_status[serial] = device_info
                
                # Update database
                db_session = Session()
                phone = db_session.query(Phone).filter_by(serial=serial).first()
                
                if not phone:
                    phone = Phone(serial=serial)
                    db_session.add(phone)
                
                phone.last_seen = datetime.now()
                if not phone.model and device_info.get('model'):
                    phone.model = device_info['model']
                if not phone.android_version and device_info.get('android_version'):
                    phone.android_version = device_info['android_version']
                
                db_session.commit()
                db_session.close()
            
            # Update global status
            with device_lock:
                device_status.clear()
                device_status.update(current_status)
            
        except Exception as e:
            logger.error(f"Error polling devices: {e}")
        
        time.sleep(3)

def execute_device_action(serial, action, data=None):
    """Execute a single device action"""
    try:
        if action == 'wake':
            run_adb_command(serial, 'input keyevent KEYCODE_WAKEUP')
        elif action == 'sleep':
            run_adb_command(serial, 'input keyevent KEYCODE_SLEEP')
        elif action == 'home':
            run_adb_command(serial, 'input keyevent KEYCODE_HOME')
        elif action == 'screenshot':
            # Create screenshots directory if it doesn't exist
            import os
            os.makedirs("screenshots", exist_ok=True)
            
            # Take screenshot and save locally
            screenshot_path = f"screenshots/{serial}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            run_adb_command(serial, f'screencap -p > /sdcard/screenshot.png')
            
            # Pull the screenshot
            subprocess.run(['adb', '-s', serial, 'pull', '/sdcard/screenshot.png', screenshot_path], 
                         capture_output=True, timeout=30)
            
            # Clean up
            run_adb_command(serial, 'rm /sdcard/screenshot.png')
            
        elif action == 'reboot':
            run_adb_command(serial, 'reboot')
        elif action == 'install_apk' and data and 'file_path' in data:
            subprocess.run(['adb', '-s', serial, 'install', data['file_path']], 
                         capture_output=True, timeout=60)
        elif action == 'push_file' and data and 'file_path' in data and 'remote_path' in data:
            subprocess.run(['adb', '-s', serial, 'push', data['file_path'], data['remote_path']], 
                         capture_output=True, timeout=60)
        elif action == 'shell_command' and data and 'command' in data:
            result = run_adb_command(serial, data['command'])
            return {'serial': serial, 'success': True, 'result': result}
        
        return {'serial': serial, 'success': True}
        
    except Exception as e:
        return {'serial': serial, 'success': False, 'error': str(e)}