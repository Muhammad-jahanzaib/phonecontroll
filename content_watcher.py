"""
Content folder watcher for automatic file pushing to devices
"""

import logging
import subprocess
from pathlib import Path
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

logger = logging.getLogger(__name__)

class ContentWatcher(FileSystemEventHandler):
    def __init__(self, phone_serial, phone_name):
        self.phone_serial = phone_serial
        self.phone_name = phone_name
        self.base_path = Path(f"content/{phone_name}")
        self.sent_path = self.base_path / "_sent"
        self.sent_path.mkdir(parents=True, exist_ok=True)
    
    def on_created(self, event):
        if not event.is_directory:
            self.process_file(event.src_path)
    
    def process_file(self, file_path):
        try:
            path = Path(file_path)
            if path.parent == self.sent_path:
                return
            
            # Push file to device using ADB
            remote_path = f"/sdcard/DCIM/PhoneDesk/{path.name}"
            
            # Push file
            subprocess.run([
                'adb', '-s', self.phone_serial, 
                'push', file_path, remote_path
            ], capture_output=True, timeout=60)
            
            # Trigger media scanner
            subprocess.run([
                'adb', '-s', self.phone_serial,
                'shell', 'am', 'broadcast', '-a', 'android.intent.action.MEDIA_SCANNER_SCAN_FILE', 
                '-d', f'file://{remote_path}'
            ], capture_output=True, timeout=30)
            
            # Move to sent folder
            sent_file = self.sent_path / path.name
            path.rename(sent_file)
            
            logger.info(f"Pushed {path.name} to {self.phone_name}")
            
        except Exception as e:
            logger.error(f"Error processing file {file_path}: {e}")

def start_content_watchers():
    """Start watching content folders for all phones"""
    from database import Session, Phone
    
    content_watchers = {}
    db_session = Session()
    phones = db_session.query(Phone).all()
    
    for phone in phones:
        if phone.name:
            content_path = Path(f"content/{phone.name}")
            content_path.mkdir(parents=True, exist_ok=True)
            
            if phone.serial not in content_watchers:
                observer = Observer()
                handler = ContentWatcher(phone.serial, phone.name)
                observer.schedule(handler, str(content_path), recursive=False)
                observer.start()
                content_watchers[phone.serial] = observer
    
    db_session.close()
    return content_watchers