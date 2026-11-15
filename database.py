"""
Database models and session management for PhoneDesk
"""

from sqlalchemy import create_engine, Column, Integer, String, DateTime, Text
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

# Initialize database
engine = create_engine('sqlite:///phonedesk.db', echo=False)
Session = sessionmaker(bind=engine)
Base.metadata.create_all(engine)