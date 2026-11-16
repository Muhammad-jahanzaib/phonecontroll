#!/usr/bin/env python3
"""
Instagram Workflows Blueprint for PhoneDesk

Specialized workflows and content management for Instagram automation:
- Account warming workflows
- Feed/Reels engagement workflows  
- Post/Reel publishing workflows
- Story/Highlight publishing workflows
- Content template management
- Media status tracking
"""

import json
import logging
import random
import time
from datetime import datetime, timedelta
from flask import Blueprint, jsonify, request
from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, ForeignKey

from database import Base, Session, get_setting, set_setting
import auth_telemetry as auth
import governance

logger = logging.getLogger(__name__)

ig_bp = Blueprint('ig_workflows', __name__)

# Instagram package name
INSTAGRAM_PACKAGE = 'com.instagram.android'

# Default Instagram workflows
DEFAULT_IG_WORKFLOWS = {
    'Account Warming': {
        'description': 'Gentle account warming activities to establish natural behavior patterns',
        'steps': [
            {'type': 'launch_app', 'package': INSTAGRAM_PACKAGE, 'delay_ms': 3000},
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 5},
            {'type': 'swipe', 'x1_pct': 50, 'y1_pct': 80, 'x2_pct': 50, 'y2_pct': 20, 'duration_ms': 800},
            {'type': 'random_delay', 'min_sec': 1, 'max_sec': 3},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/tab_avatar'},
                    {'description': 'Profile'},
                    {'textContains': 'Profile'},
                    {'x_pct': 50, 'y_pct': 30}  # Fallback to coordinates
                ]
            }, 'delay_ms': 2000},
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 4},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/action_bar_button_back'},
                    {'description': 'Back'},
                    {'textContains': 'Back'},
                    {'x_pct': 10, 'y_pct': 10}  # Fallback to coordinates
                ]
            }, 'delay_ms': 1000},
            {'type': 'key', 'key': 'back', 'delay_ms': 1500}
        ]
    },
    'Feed Engagement': {
        'description': 'Engage with posts in the main feed (likes, comments, shares)',
        'steps': [
            {'type': 'launch_app', 'package': INSTAGRAM_PACKAGE, 'delay_ms': 3000},
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 4},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/feed_composer_button'},
                    {'description': 'Create'},
                    {'textContains': 'Photo'},
                    {'x_pct': 50, 'y_pct': 50}  # Fallback to coordinates
                ]
            }, 'delay_ms': 2000},
            {'type': 'random_delay', 'min_sec': 1, 'max_sec': 2},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/row_feed_button_like'},
                    {'description': 'Like'},
                    {'textContains': 'Like'},
                    {'x_pct': 90, 'y_pct': 20}  # Fallback to coordinates
                ]
            }, 'delay_ms': 1000},  # Like
            {'type': 'random_delay', 'min_sec': 1, 'max_sec': 3},
            {'type': 'swipe', 'x1_pct': 50, 'y1_pct': 80, 'x2_pct': 50, 'y2_pct': 20, 'duration_ms': 800},
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 4}
        ]
    },
    'Publish Reel': {
        'description': 'Publish a new reel from gallery content',
        'steps': [
            {'type': 'launch_app', 'package': INSTAGRAM_PACKAGE, 'delay_ms': 3000},
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 4},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/tab_center_button'},
                    {'description': 'Create'},
                    {'textContains': 'Create'},
                    {'x_pct': 90, 'y_pct': 10}  # Fallback to coordinates
                ]
            }, 'delay_ms': 2000},  # Plus button
            {'type': 'random_delay', 'min_sec': 1, 'max_sec': 2},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/creation_tab_reel'},
                    {'description': 'Reel'},
                    {'textContains': 'Reel'},
                    {'x_pct': 50, 'y_pct': 70}  # Fallback to coordinates
                ]
            }, 'delay_ms': 2000},  # Reel
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 4},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/gallery_tab'},
                    {'description': 'Gallery'},
                    {'textContains': 'Gallery'},
                    {'x_pct': 50, 'y_pct': 80}  # Fallback to coordinates
                ]
            }, 'delay_ms': 3000},  # Gallery
            {'type': 'random_delay', 'min_sec': 1, 'max_sec': 3},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/image_view'},
                    {'description': 'Photo'},
                    {'textContains': 'Photo'},
                    {'x_pct': 30, 'y_pct': 30}  # Fallback to coordinates
                ]
            }, 'delay_ms': 2000},  # Select video
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 5}
        ]
    },
    'Publish Story': {
        'description': 'Publish a story from gallery content',
        'steps': [
            {'type': 'launch_app', 'package': INSTAGRAM_PACKAGE, 'delay_ms': 3000},
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 4},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/tab_center_button'},
                    {'description': 'Create'},
                    {'textContains': 'Create'},
                    {'x_pct': 90, 'y_pct': 10}  # Fallback to coordinates
                ]
            }, 'delay_ms': 2000},  # Plus button
            {'type': 'random_delay', 'min_sec': 1, 'max_sec': 2},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/creation_tab_story'},
                    {'description': 'Story'},
                    {'textContains': 'Story'},
                    {'x_pct': 30, 'y_pct': 70}  # Fallback to coordinates
                ]
            }, 'delay_ms': 2000},  # Story
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 4},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/gallery_tab'},
                    {'description': 'Gallery'},
                    {'textContains': 'Gallery'},
                    {'x_pct': 50, 'y_pct': 80}  # Fallback to coordinates
                ]
            }, 'delay_ms': 3000},  # Gallery
            {'type': 'random_delay', 'min_sec': 1, 'max_sec': 3},
            {'type': 'tap_element', 'selector': {
                'fallbacks': [
                    {'resourceId': 'com.instagram.android:id/image_view'},
                    {'description': 'Photo'},
                    {'textContains': 'Photo'},
                    {'x_pct': 30, 'y_pct': 30}  # Fallback to coordinates
                ]
            }, 'delay_ms': 2000},  # Select image
            {'type': 'random_delay', 'min_sec': 2, 'max_sec': 5}
        ]
    }
}

# ====================================================================
# Database Models
# ====================================================================

class TextTemplate(Base):
    """Text templates for Instagram captions, comments, and hashtags"""
    __tablename__ = 'ig_text_templates'
    
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    category = Column(String, default='caption')  # caption, comment, hashtags, bio
    content = Column(Text, nullable=False)
    variables = Column(Text, default='{}')  # JSON dict of variable definitions
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    
    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'category': self.category,
            'content': self.content,
            'variables': json.loads(self.variables or '{}'),
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }

class MediaStatus(Base):
    """Track media files and their Instagram posting status"""
    __tablename__ = 'ig_media_status'
    
    id = Column(Integer, primary_key=True)
    filename = Column(String, nullable=False)
    filepath = Column(String, nullable=False)
    media_type = Column(String, default='image')  # image, video, reel, story
    status = Column(String, default='pending')  # pending, sent, posted, archived, error
    caption = Column(Text, default='')
    hashtags = Column(Text, default='')
    posted_at = Column(DateTime, nullable=True)
    instagram_post_id = Column(String, nullable=True)
    device_serial = Column(String, nullable=True)
    error_message = Column(Text, default='')
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    
    def to_dict(self):
        return {
            'id': self.id,
            'filename': self.filename,
            'filepath': self.filepath,
            'media_type': self.media_type,
            'status': self.status,
            'caption': self.caption,
            'hashtags': self.hashtags,
            'posted_at': self.posted_at.isoformat() if self.posted_at else None,
            'instagram_post_id': self.instagram_post_id,
            'device_serial': self.device_serial,
            'error_message': self.error_message,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }

class IGWorkflowQuota(Base):
    """Daily action quotas for Instagram workflows"""
    __tablename__ = 'ig_workflow_quotas'
    
    id = Column(Integer, primary_key=True)
    workflow_name = Column(String, nullable=False)
    device_serial = Column(String, nullable=False)
    date = Column(String, nullable=False)  # YYYY-MM-DD
    actions_count = Column(Integer, default=0)
    max_actions = Column(Integer, default=50)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    
    def to_dict(self):
        return {
            'id': self.id,
            'workflow_name': self.workflow_name,
            'device_serial': self.device_serial,
            'date': self.date,
            'actions_count': self.actions_count,
            'max_actions': self.max_actions,
            'remaining_actions': max(0, self.max_actions - self.actions_count),
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }

# ====================================================================
# Helper Functions
# ====================================================================

def ensure_ig_whitelisted():
    """Ensure Instagram is whitelisted by default"""
    whitelist_enabled = get_setting('whitelist_enabled', False)
    allowed_packages = get_setting('allowed_packages', [])
    
    if INSTAGRAM_PACKAGE not in allowed_packages:
        allowed_packages.append(INSTAGRAM_PACKAGE)
        set_setting('allowed_packages', allowed_packages)
        logger.info(f"Added {INSTAGRAM_PACKAGE} to allowed packages")

def seed_ig_workflows():
    """Seed default Instagram workflows"""
    session = Session()
    try:
        from database import Workflow
        
        for name, data in DEFAULT_IG_WORKFLOWS.items():
            # Check if workflow already exists
            existing = session.query(Workflow).filter_by(name=name).first()
            if not existing:
                workflow = Workflow(
                    name=name,
                    description=data['description'],
                    steps_json=json.dumps(data['steps'])
                )
                session.add(workflow)
                logger.info(f"Seeded Instagram workflow: {name}")
        
        session.commit()
    except Exception as e:
        logger.error(f"Error seeding IG workflows: {e}")
        session.rollback()
    finally:
        session.close()

def get_jitter_seconds(base_delay, jitter_pct=0.2):
    """Add random jitter to delay times"""
    jitter = base_delay * jitter_pct
    return base_delay + random.uniform(-jitter, jitter)

def check_daily_quota(workflow_name, device_serial):
    """Check if daily quota for workflow has been reached"""
    today = datetime.now().strftime('%Y-%m-%d')
    session = Session()
    try:
        quota = session.query(IGWorkflowQuota).filter_by(
            workflow_name=workflow_name,
            device_serial=device_serial,
            date=today
        ).first()
        
        if not quota:
            quota = IGWorkflowQuota(
                workflow_name=workflow_name,
                device_serial=device_serial,
                date=today,
                max_actions=50  # Default daily quota
            )
            session.add(quota)
            session.commit()
        
        return quota.actions_count < quota.max_actions, quota.to_dict()
    finally:
        session.close()

def increment_quota(workflow_name, device_serial):
    """Increment daily action count for workflow"""
    today = datetime.now().strftime('%Y-%m-%d')
    session = Session()
    try:
        quota = session.query(IGWorkflowQuota).filter_by(
            workflow_name=workflow_name,
            device_serial=device_serial,
            date=today
        ).first()
        
        if quota:
            quota.actions_count += 1
            session.commit()
            return quota.to_dict()
    finally:
        session.close()
    return None

# ====================================================================
# API Routes
# ====================================================================

@ig_bp.route('/api/ig/workflows', methods=['GET'])
def list_ig_workflows():
    """Get list of Instagram-specific workflows"""
    session = Session()
    try:
        from database import Workflow
        workflows = session.query(Workflow).filter(
            Workflow.name.in_(list(DEFAULT_IG_WORKFLOWS.keys()))
        ).all()
        
        result = []
        for workflow in workflows:
            data = workflow.to_dict(include_steps=False)
            data['is_ig_workflow'] = True
            result.append(data)
        
        return jsonify({'success': True, 'workflows': result})
    finally:
        session.close()

@ig_bp.route('/api/ig/text-templates', methods=['GET'])
def list_text_templates():
    """Get all text templates"""
    session = Session()
    try:
        templates = session.query(TextTemplate).order_by(TextTemplate.category, TextTemplate.name).all()
        return jsonify({'success': True, 'templates': [t.to_dict() for t in templates]})
    finally:
        session.close()

@ig_bp.route('/api/ig/text-templates', methods=['POST'])
def create_text_template():
    """Create a new text template"""
    data = request.get_json()
    
    if not data.get('name') or not data.get('content'):
        return jsonify({'success': False, 'error': 'Name and content are required'}), 400
    
    session = Session()
    try:
        template = TextTemplate(
            name=data['name'],
            category=data.get('category', 'caption'),
            content=data['content'],
            variables=json.dumps(data.get('variables', {}))
        )
        session.add(template)
        session.commit()
        return jsonify({'success': True, 'template': template.to_dict()})
    except Exception as e:
        session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        session.close()

@ig_bp.route('/api/ig/text-templates/<int:template_id>', methods=['PUT'])
def update_text_template(template_id):
    """Update a text template"""
    data = request.get_json()
    
    session = Session()
    try:
        template = session.get(TextTemplate, template_id)
        if not template:
            return jsonify({'success': False, 'error': 'Template not found'}), 404
        
        if 'name' in data:
            template.name = data['name']
        if 'category' in data:
            template.category = data['category']
        if 'content' in data:
            template.content = data['content']
        if 'variables' in data:
            template.variables = json.dumps(data['variables'])
        
        session.commit()
        return jsonify({'success': True, 'template': template.to_dict()})
    except Exception as e:
        session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        session.close()

@ig_bp.route('/api/ig/text-templates/<int:template_id>', methods=['DELETE'])
def delete_text_template(template_id):
    """Delete a text template"""
    session = Session()
    try:
        template = session.get(TextTemplate, template_id)
        if not template:
            return jsonify({'success': False, 'error': 'Template not found'}), 404
        
        session.delete(template)
        session.commit()
        return jsonify({'success': True})
    except Exception as e:
        session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        session.close()

@ig_bp.route('/api/ig/media', methods=['GET'])
def list_media():
    """Get media files with status"""
    session = Session()
    try:
        status_filter = request.args.get('status')
        query = session.query(MediaStatus)
        
        if status_filter:
            query = query.filter(MediaStatus.status == status_filter)
        
        media = query.order_by(MediaStatus.created_at.desc()).all()
        return jsonify({'success': True, 'media': [m.to_dict() for m in media]})
    finally:
        session.close()

@ig_bp.route('/api/ig/media/<int:media_id>', methods=['PUT'])
def update_media_status(media_id):
    """Update media status"""
    data = request.get_json()
    
    session = Session()
    try:
        media = session.get(MediaStatus, media_id)
        if not media:
            return jsonify({'success': False, 'error': 'Media not found'}), 404
        
        if 'status' in data:
            media.status = data['status']
            if data['status'] == 'posted':
                media.posted_at = datetime.now()
        if 'caption' in data:
            media.caption = data['caption']
        if 'hashtags' in data:
            media.hashtags = data['hashtags']
        if 'device_serial' in data:
            media.device_serial = data['device_serial']
        if 'error_message' in data:
            media.error_message = data['error_message']
        
        session.commit()
        return jsonify({'success': True, 'media': media.to_dict()})
    except Exception as e:
        session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        session.close()

@ig_bp.route('/api/ig/quotas', methods=['GET'])
def get_quotas():
    """Get daily quotas for workflows"""
    device_serial = request.args.get('device_serial')
    session = Session()
    try:
        today = datetime.now().strftime('%Y-%m-%d')
        query = session.query(IGWorkflowQuota).filter_by(date=today)
        
        if device_serial:
            query = query.filter_by(device_serial=device_serial)
        
        quotas = query.all()
        return jsonify({'success': True, 'quotas': [q.to_dict() for q in quotas]})
    finally:
        session.close()

@ig_bp.route('/api/ig/quotas/<workflow_name>', methods=['POST'])
def set_quota(workflow_name):
    """Set daily quota for a workflow"""
    data = request.get_json()
    device_serial = data.get('device_serial')
    max_actions = data.get('max_actions', 50)
    
    if not device_serial:
        return jsonify({'success': False, 'error': 'Device serial is required'}), 400
    
    session = Session()
    try:
        today = datetime.now().strftime('%Y-%m-%d')
        quota = session.query(IGWorkflowQuota).filter_by(
            workflow_name=workflow_name,
            device_serial=device_serial,
            date=today
        ).first()
        
        if not quota:
            quota = IGWorkflowQuota(
                workflow_name=workflow_name,
                device_serial=device_serial,
                date=today,
                max_actions=max_actions
            )
            session.add(quota)
        else:
            quota.max_actions = max_actions
        
        session.commit()
        return jsonify({'success': True, 'quota': quota.to_dict()})
    except Exception as e:
        session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        session.close()

def init_app(app, status_provider):
    """Initialize Instagram workflows module"""
    # Ensure database tables exist
    from database import engine
    Base.metadata.create_all(engine)
    
    # Ensure Instagram is whitelisted
    ensure_ig_whitelisted()
    
    # Seed default workflows
    seed_ig_workflows()
    
    logger.info("Instagram workflows module initialized")
