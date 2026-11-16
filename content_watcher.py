"""
Content folder watcher for automatic file pushing to devices
"""

import logging
import subprocess
from pathlib import Path
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from datetime import datetime

# Import MediaStatus model from ig_workflows
from ig_workflows import MediaStatus
from database import Session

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
            
            # Create media status entry
            session = Session()
            try:
                media = MediaStatus(
                    filename=path.name,
                    filepath=str(path),
                    media_type='image' if path.suffix.lower() in ['.jpg', '.jpeg', '.png', '.gif'] else 'video',
                    status='pending',
                    device_serial=self.phone_serial
                )
                session.add(media)
                session.commit()
                media_id = media.id
            except Exception as e:
                logger.error(f"Error creating media status: {e}")
                session.rollback()
                media_id = None
            finally:
                session.close()
            
            # Push file to device using ADB
            remote_path = f"/sdcard/DCIM/PhoneDesk/{path.name}"
            
            try:
                # Push file
                push_result = subprocess.run([
                    'adb', '-s', self.phone_serial, 
                    'push', file_path, remote_path
                ], capture_output=True, timeout=60)
                
                if push_result.returncode == 0:
                    # Update media status to sent
                    session = Session()
                    try:
                        if media_id:
                            media = session.get(MediaStatus, media_id)
                            if media:
                                media.status = 'sent'
                                session.commit()
                    except Exception as e:
                        logger.error(f"Error updating media status: {e}")
                        session.rollback()
                    finally:
                        session.close()
                    
                    # Trigger media scanner
                    subprocess.run([
                        'adb', '-s', self.phone_serial,
                        'shell', 'am', 'broadcast', '-a', 'android.intent.action.MEDIA_SCANNER_SCAN_FILE', 
                        '-d', f'file://{remote_path}'
                    ], capture_output=True, timeout=30)
                    
                    logger.info(f"Pushed {path.name} to {self.phone_name}")
                else:
                    # Update media status to error
                    session = Session()
                    try:
                        if media_id:
                            media = session.get(MediaStatus, media_id)
                            if media:
                                media.status = 'error'
                                media.error_message = push_result.stderr.decode()[:500]
                                session.commit()
                    except Exception as e:
                        logger.error(f"Error updating media status: {e}")
                        session.rollback()
                    finally:
                        session.close()
                    
                    logger.error(f"Failed to push {path.name}: {push_result.stderr.decode()}")
                    
            except Exception as e:
                # Update media status to error
                session = Session()
                try:
                    if media_id:
                        media = session.get(MediaStatus, media_id)
                        if media:
                            media.status = 'error'
                            media.error_message = str(e)[:500]
                            session.commit()
                except Exception as e2:
                    logger.error(f"Error updating media status: {e2}")
                    session.rollback()
                finally:
                    session.close()
                
                logger.error(f"Error processing file {file_path}: {e}")
                return
            
            # Move to sent folder
            sent_file = self.sent_path / path.name
            path.rename(sent_file)
            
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