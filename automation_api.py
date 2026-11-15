#!/usr/bin/env python3
"""
Automation API for PhoneDesk (Phase 4): group actions, UI tree, recording
and saved workflows. The work itself is done by ui_engine.py.
"""

import json
import logging

from flask import Blueprint, g, jsonify, request

import auth_telemetry as auth
import governance
import ui_engine
from database import Phone, Session, Workflow

logger = logging.getLogger(__name__)

automation_bp = Blueprint('automation', __name__)

_status_provider = lambda: {}


def init_automation(status_provider):
    """status_provider() must return {serial: live device info} for online phones."""
    global _status_provider
    _status_provider = status_provider


def online_serials():
    try:
        return set((_status_provider() or {}).keys())
    except Exception:
        return set()


def resolve_targets(data):
    """
    Which phones a request means. Accepts one of:
      {"serials": ["..."]}, {"serial": "..."}, {"group": "Default"}, {"all_online": true}
    Returns (online serials to act on, serials that were asked for but are offline).
    """
    online = online_serials()
    if data.get('all_online'):
        # Only the phones this user is allowed to control
        return sorted(auth.controllable_serials(online)), []
    if data.get('group'):
        db_session = Session()
        try:
            wanted = [p.serial for p in db_session.query(Phone).filter_by(group=data['group']).all()]
        finally:
            db_session.close()
    else:
        wanted = [str(s) for s in (data.get('serials') or [])]
        if data.get('serial'):
            wanted.append(str(data['serial']))
    wanted = list(dict.fromkeys(wanted))
    return [s for s in wanted if s in online], [s for s in wanted if s not in online]


def offline_results(serials):
    return [{'serial': s, 'success': False, 'error': 'Device not connected'} for s in serials]


def summarize(results):
    ok = sum(1 for r in results if r.get('success'))
    return {'total': len(results), 'succeeded': ok, 'failed': len(results) - ok}


# ---------- group actions ----------

@automation_bp.route('/api/group/action', methods=['POST'])
def group_action():
    """Run one action on many phones at once. Body: targets + {"action": {...}}"""
    data = request.get_json(silent=True) or {}
    action = data.get('action')
    error = ui_engine.validate_action(action)
    if error:
        return jsonify({'success': False, 'error': error}), 400
    targets, offline = resolve_targets(data)
    if not targets and not offline:
        return jsonify({'success': False, 'error': 'No phones selected (serials, group or all_online)'}), 400

    g.audit_done = True   # governance writes one audit row per phone
    try:
        results = governance.run_group_action(auth.actor_name(), targets, action) + offline_results(offline)
    except governance.app_inspector.InspectorError as e:
        governance.audit(auth.actor_name(), None, f"action.{action.get('type')}", False, governance.describe_action(action), str(e))
        return jsonify({'success': False, 'error': str(e)}), 403
    for serial in offline:
        governance.audit(auth.actor_name(), serial, f"action.{action.get('type')}", False,
                         governance.describe_action(action), 'Device not connected')
    if targets:
        ui_engine.recorder.record(action)
    summary = summarize(results)
    return jsonify({'success': summary['failed'] == 0, 'summary': summary, 'results': results})


@automation_bp.route('/api/device/<serial>/ui/dump', methods=['GET'])
def ui_dump(serial):
    """UI hierarchy of one phone: XML plus the addressable elements."""
    if serial not in online_serials():
        return jsonify({'success': False, 'error': 'Device not connected'}), 404
    try:
        dump = ui_engine.dump_ui(serial)
    except Exception as e:
        ui_engine.forget_device(serial)
        return jsonify({'success': False, 'error': f'{type(e).__name__}: {e}'}), 502
    if request.args.get('xml') in ('0', 'false'):
        dump.pop('xml')
    return jsonify({'success': True, 'serial': serial, 'element_count': len(dump['elements']), **dump})


@automation_bp.route('/api/device/<serial>/screen', methods=['GET'])
def screen_info(serial):
    """Pixel size used to scale percentage coordinates on this phone."""
    if serial not in online_serials():
        return jsonify({'success': False, 'error': 'Device not connected'}), 404
    try:
        width, height = ui_engine.screen_size(serial)
    except Exception as e:
        ui_engine.forget_device(serial)
        return jsonify({'success': False, 'error': f'{type(e).__name__}: {e}'}), 502
    return jsonify({'success': True, 'serial': serial, 'width': width, 'height': height})


# ---------- recording ----------

@automation_bp.route('/api/group/record/start', methods=['POST'])
def record_start():
    ui_engine.recorder.start()
    return jsonify({'success': True, 'active': True})


@automation_bp.route('/api/group/record/stop', methods=['POST'])
def record_stop():
    """Stop recording. With {"name": "..."} the recorded steps are saved as a workflow."""
    data = request.get_json(silent=True) or {}
    steps = ui_engine.recorder.stop()
    response = {'success': True, 'active': False, 'steps': steps}
    name = (data.get('name') or '').strip()
    if name and steps:
        saved, error, code = save_workflow(None, {'name': name, 'description': data.get('description', ''), 'steps': steps})
        if error:
            return jsonify({'success': False, 'error': error, 'steps': steps}), code
        response['workflow'] = saved
    return jsonify(response)


@automation_bp.route('/api/group/record/status', methods=['GET'])
def record_status():
    return jsonify({'success': True, **ui_engine.recorder.status()})


# ---------- workflows ----------

def save_workflow(workflow_id, data):
    """Create (workflow_id None) or update a workflow. Returns (dict, error, http code)."""
    name = (data.get('name') or '').strip()
    steps = data.get('steps')
    db_session = Session()
    try:
        workflow = db_session.get(Workflow, workflow_id) if workflow_id is not None else None
        if workflow_id is not None and workflow is None:
            return None, 'Workflow not found', 404
        if workflow is None and not name:
            return None, 'name is required', 400
        if steps is not None or workflow is None:
            errors = ui_engine.validate_steps(steps)
            if errors:
                return None, '; '.join(errors), 400
        if name:
            clash = db_session.query(Workflow).filter(Workflow.name == name).first()
            if clash is not None and (workflow is None or clash.id != workflow.id):
                return None, f'A workflow named "{name}" already exists', 409
        if workflow is None:
            workflow = Workflow(name=name)
            db_session.add(workflow)
        elif name:
            workflow.name = name
        if 'description' in data:
            workflow.description = str(data.get('description') or '')
        if steps is not None:
            workflow.steps_json = json.dumps(steps)
        db_session.commit()
        return workflow.to_dict(), None, 200
    finally:
        db_session.close()


@automation_bp.route('/api/workflows', methods=['GET'])
def list_workflows():
    db_session = Session()
    try:
        workflows = [w.to_dict(include_steps=False) for w in db_session.query(Workflow).order_by(Workflow.name).all()]
    finally:
        db_session.close()
    return jsonify({'success': True, 'workflows': workflows, 'action_types': list(ui_engine.ACTION_FIELDS)})


@automation_bp.route('/api/workflows', methods=['POST'])
def create_workflow():
    saved, error, code = save_workflow(None, request.get_json(silent=True) or {})
    if error:
        return jsonify({'success': False, 'error': error}), code
    return jsonify({'success': True, 'workflow': saved}), 201


@automation_bp.route('/api/workflows/<int:workflow_id>', methods=['GET'])
def get_workflow(workflow_id):
    db_session = Session()
    try:
        workflow = db_session.get(Workflow, workflow_id)
        if workflow is None:
            return jsonify({'success': False, 'error': 'Workflow not found'}), 404
        return jsonify({'success': True, 'workflow': workflow.to_dict()})
    finally:
        db_session.close()


@automation_bp.route('/api/workflows/<int:workflow_id>', methods=['PUT'])
def update_workflow(workflow_id):
    saved, error, code = save_workflow(workflow_id, request.get_json(silent=True) or {})
    if error:
        return jsonify({'success': False, 'error': error}), code
    return jsonify({'success': True, 'workflow': saved})


@automation_bp.route('/api/workflows/<int:workflow_id>', methods=['DELETE'])
def delete_workflow(workflow_id):
    db_session = Session()
    try:
        workflow = db_session.get(Workflow, workflow_id)
        if workflow is None:
            return jsonify({'success': False, 'error': 'Workflow not found'}), 404
        db_session.delete(workflow)
        db_session.commit()
        return jsonify({'success': True})
    finally:
        db_session.close()


def _run(steps, data, workflow=None):
    errors = ui_engine.validate_steps(steps)
    if errors:
        return jsonify({'success': False, 'error': '; '.join(errors)}), 400
    targets, offline = resolve_targets(data)
    if not targets and not offline:
        return jsonify({'success': False, 'error': 'No phones selected (serials, group or all_online)'}), 400
    g.audit_done = True   # governance writes the audit rows
    label = f"workflow {workflow['name']}" if workflow else 'workflow (unsaved)'
    try:
        governance.check_steps_allowed(steps)
    except governance.GovernanceError as e:
        governance.audit(auth.actor_name(), None, 'workflow.run', False, label, str(e))
        return jsonify({'success': False, 'error': str(e)}), e.code

    if governance.approval_required():
        approval = governance.create_approval(auth.actor_name(), label, steps, targets + offline)
        return jsonify({'success': True, 'approval_required': True, 'approval': approval,
                        'message': 'Approval mode is on. The run starts when it is approved.'}), 202

    results = governance.run_workflow(auth.actor_name(), targets, steps, label) + offline_results(offline)
    for serial in offline:
        governance.audit(auth.actor_name(), serial, 'workflow.run', False, label, 'Device not connected')
    summary = summarize(results)
    response = {'success': summary['failed'] == 0, 'summary': summary, 'results': results}
    if workflow:
        response['workflow'] = workflow
    return jsonify(response)


@automation_bp.route('/api/workflows/<int:workflow_id>/run', methods=['POST'])
def run_saved_workflow(workflow_id):
    """Run a saved workflow. Body: targets (serials, group or all_online)."""
    db_session = Session()
    try:
        workflow = db_session.get(Workflow, workflow_id)
        if workflow is None:
            return jsonify({'success': False, 'error': 'Workflow not found'}), 404
        steps, meta = workflow.steps, {'id': workflow.id, 'name': workflow.name}
    finally:
        db_session.close()
    return _run(steps, request.get_json(silent=True) or {}, meta)


@automation_bp.route('/api/workflows/run', methods=['POST'])
def run_adhoc_workflow():
    """Run steps without saving them. Body: targets + {"steps": [...]}"""
    data = request.get_json(silent=True) or {}
    return _run(data.get('steps'), data)
