"""
Database models and session management for PhoneDesk
"""

from sqlalchemy import create_engine, event, Column, Integer, String, DateTime, Text
import json
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from datetime import datetime

Base = declarative_base()

class Phone(Base):
    __tablename__ = 'phones'
    
    id = Column(Integer, primary_key=True)
    serial = Column(String, unique=True, nullable=False)
    name = Column(String, default="")
    group = Column(String, default="Default")
    model = Column(String, default="")
    android_version = Column(String, default="")
    notes = Column(String, default="")
    last_seen = Column(DateTime, default=datetime.now)
    created_at = Column(DateTime, default=datetime.now)
    
    def to_dict(self):
        return {
            'id': self.id,
            'serial': self.serial,
            'name': self.name,
            'group': self.group,
            'model': self.model,
            'android_version': self.android_version,
            'notes': self.notes,
            'last_seen': self.last_seen.isoformat() if self.last_seen else None
        }

class Workflow(Base):
    """A saved multi-step UI test workflow (steps stored as JSON)."""
    __tablename__ = 'workflows'

    id = Column(Integer, primary_key=True)
    name = Column(String, unique=True, nullable=False)
    description = Column(String, default="")
    steps_json = Column(Text, nullable=False, default="[]")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    @property
    def steps(self):
        try:
            return json.loads(self.steps_json or "[]")
        except ValueError:
            return []

    def to_dict(self, include_steps=True):
        data = {
            'id': self.id,
            'name': self.name,
            'description': self.description or '',
            'step_count': len(self.steps),
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }
        if include_steps:
            data['steps'] = self.steps
        return data

class Setting(Base):
    """Small key/value store for app settings (values are JSON)."""
    __tablename__ = 'settings'

    key = Column(String, primary_key=True)
    value = Column(Text, nullable=False, default="null")

# Initialize database
# SQLite with many threads (device poller, scheduler workers, audit log, web requests):
# - WAL mode lets readers keep reading while one thread writes
# - busy_timeout makes a writer wait up to 10 s for another writer instead of
#   failing at once with "database is locked"
# - each unit of work opens its own short-lived Session and closes it, so no
#   session or connection is ever shared between threads
engine = create_engine('sqlite:///phonedesk.db', echo=False,
                       connect_args={'timeout': 15, 'check_same_thread': False},
                       pool_pre_ping=True)


@event.listens_for(engine, 'connect')
def _sqlite_pragmas(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA busy_timeout=10000')
        cursor.execute('PRAGMA synchronous=NORMAL')
    finally:
        cursor.close()


Session = sessionmaker(bind=engine)
Base.metadata.create_all(engine)


def get_setting(key, default=None):
    session = Session()
    try:
        row = session.get(Setting, key)
        if row is None:
            return default
        try:
            return json.loads(row.value)
        except ValueError:
            return default
    finally:
        session.close()


def set_setting(key, value):
    session = Session()
    try:
        row = session.get(Setting, key)
        if row is None:
            row = Setting(key=key)
            session.add(row)
        row.value = json.dumps(value)
        session.commit()
    finally:
        session.close()


def phone_groups():
    """{serial: group} for every phone PhoneDesk has seen."""
    session = Session()
    try:
        return {p.serial: (p.group or 'Default') for p in session.query(Phone).all()}
    finally:
        session.close()


def create_all():
    """Create tables for every model that has been imported so far."""
    Base.metadata.create_all(engine)
