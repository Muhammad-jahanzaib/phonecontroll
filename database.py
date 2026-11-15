"""
Database models and session management for PhoneDesk
"""

from sqlalchemy import create_engine, Column, Integer, String, DateTime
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

# Initialize database
engine = create_engine('sqlite:///phonedesk.db', echo=False)
Session = sessionmaker(bind=engine)
Base.metadata.create_all(engine)