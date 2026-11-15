#!/usr/bin/env python3
"""
PhoneDesk MCP server (Phase 4).

Lets any MCP client (Claude Desktop, Cline, ...) drive the phone fleet.
It is a thin layer over the PhoneDesk web API, so the dashboard must be
running on http://127.0.0.1:8730 (override with PHONEDESK_URL).

Run:   venv/bin/python mcp_server.py          (stdio transport)

Client config example:
  {"mcpServers": {"phonedesk": {
      "command": "/Users/mac/Desktop/PhoneDesk/venv/bin/python",
      "args": ["/Users/mac/Desktop/PhoneDesk/mcp_server.py"],
      "env": {"PHONEDESK_TOKEN": "<API token, only needed when login is on>"}}}}

Targets: every tool that acts on phones takes `serials` (list of serial
numbers), or `group` (a PhoneDesk group name), or all_online=True.
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request

try:
    from mcp.server.mcpserver import MCPServer          # mcp 2.x
except ImportError:                                      # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

BASE_URL = os.environ.get('PHONEDESK_URL', 'http://127.0.0.1:8730').rstrip('/')
# Needed once login is turned on: an API token made in the Team & Health tab
TOKEN = os.environ.get('PHONEDESK_TOKEN', '').strip()

mcp = MCPServer(
    'phonedesk',
    instructions='Control Android phones managed by PhoneDesk for UI testing. '
                 'Call list_devices first to get serial numbers. Coordinates are '
                 'percentages of the screen (0-100), so they work on any resolution. '
                 'Prefer tap_element / input_text with a selector over coordinates.'
)


def api(method, path, body=None, timeout=300):
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Content-Type': 'application/json'}
    if TOKEN:
        headers['Authorization'] = f'Bearer {TOKEN}'
    request = urllib.request.Request(BASE_URL + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode() or '{}')
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except ValueError:
            return {'success': False, 'error': f'HTTP {e.code}'}
    except urllib.error.URLError as e:
        return {'success': False, 'error': f'PhoneDesk is not reachable at {BASE_URL}: {e.reason}'}


def targets(serials=None, group=None, all_online=False):
    body = {}
    if serials:
        body['serials'] = serials
    if group:
        body['group'] = group
    if all_online:
        body['all_online'] = True
    return body


def selector(text=None, text_contains=None, resource_id=None, description=None):
    found = {'text': text, 'textContains': text_contains, 'resourceId': resource_id, 'description': description}
    return {k: v for k, v in found.items() if v}


@mcp.tool()
def list_devices() -> dict:
    """List the phones PhoneDesk knows: serial, name, group, model, online state, battery."""
    result = api('GET', '/api/grid/devices')
    devices = [{k: d.get(k) for k in ('serial', 'name', 'group', 'model', 'online', 'battery_level')}
               for d in result.get('devices', [])]
    return {'devices': devices, 'groups': result.get('groups', []),
            'online_count': sum(1 for d in devices if d['online'])}


@mcp.tool()
def dump_ui(serial: str) -> dict:
    """List the on-screen elements of one phone (text, resourceId, description, bounds)."""
    result = api('GET', f'/api/device/{urllib.parse.quote(serial)}/ui/dump?xml=0')
    return result


@mcp.tool()
def tap_element(text: str | None = None, text_contains: str | None = None,
                resource_id: str | None = None, description: str | None = None,
                serials: list[str] | None = None, group: str | None = None,
                all_online: bool = False, timeout: float = 10) -> dict:
    """Find a UI element by text, text_contains, resource_id or description and tap it on the chosen phones."""
    action = {'type': 'tap_element', 'timeout': timeout, **selector(text, text_contains, resource_id, description)}
    return api('POST', '/api/group/action', {**targets(serials, group, all_online), 'action': action})


@mcp.tool()
def tap(x_pct: float, y_pct: float, serials: list[str] | None = None,
        group: str | None = None, all_online: bool = False) -> dict:
    """Tap a point given as percentages of the screen (0-100). Scaled to each phone's resolution."""
    action = {'type': 'tap', 'x_pct': x_pct, 'y_pct': y_pct}
    return api('POST', '/api/group/action', {**targets(serials, group, all_online), 'action': action})


@mcp.tool()
def swipe(x1_pct: float, y1_pct: float, x2_pct: float, y2_pct: float, duration_ms: int = 300,
          serials: list[str] | None = None, group: str | None = None, all_online: bool = False) -> dict:
    """Swipe between two points given as screen percentages (0-100). Scaled to each phone's resolution."""
    action = {'type': 'swipe', 'x1_pct': x1_pct, 'y1_pct': y1_pct, 'x2_pct': x2_pct, 'y2_pct': y2_pct,
              'duration_ms': duration_ms}
    return api('POST', '/api/group/action', {**targets(serials, group, all_online), 'action': action})


@mcp.tool()
def input_text(text: str, field_text: str | None = None, field_text_contains: str | None = None,
               field_resource_id: str | None = None, field_description: str | None = None,
               serials: list[str] | None = None, group: str | None = None, all_online: bool = False) -> dict:
    """Type text. With a field_* selector the text is set on that field; without one it is typed into the focused field (ASCII only)."""
    field = selector(field_text, field_text_contains, field_resource_id, field_description)
    action = {'type': 'type_element', 'text': text, 'selector': field} if field else {'type': 'text', 'text': text}
    return api('POST', '/api/group/action', {**targets(serials, group, all_online), 'action': action})


@mcp.tool()
def press_key(key: str, serials: list[str] | None = None, group: str | None = None,
              all_online: bool = False) -> dict:
    """Press a key: home, back, enter, recent, power, volume_up, volume_down, or an Android KEYCODE_ name."""
    return api('POST', '/api/group/action', {**targets(serials, group, all_online), 'action': {'type': 'key', 'key': key}})


@mcp.tool()
def list_apps(serial: str, include_system: bool = False) -> dict:
    """List the apps installed on one phone (third-party only unless include_system)."""
    return api('GET', f'/api/device/{urllib.parse.quote(serial)}/apps' + ('?all=1' if include_system else ''))


@mcp.tool()
def launch_app(package: str, serials: list[str] | None = None, group: str | None = None,
               all_online: bool = False) -> dict:
    """Launch an app by package name on the chosen phones."""
    return api('POST', '/api/group/action',
               {**targets(serials, group, all_online), 'action': {'type': 'launch_app', 'package': package}})


@mcp.tool()
def stop_app(package: str, serials: list[str] | None = None, group: str | None = None,
             all_online: bool = False) -> dict:
    """Force-stop an app by package name on the chosen phones."""
    return api('POST', '/api/group/action',
               {**targets(serials, group, all_online), 'action': {'type': 'stop_app', 'package': package}})


@mcp.tool()
def set_clipboard(text: str, serials: list[str] | None = None, group: str | None = None,
                  all_online: bool = False) -> dict:
    """Put text on the clipboard of the chosen phones."""
    return api('POST', '/api/group/action',
               {**targets(serials, group, all_online), 'action': {'type': 'set_clipboard', 'text': text}})


@mcp.tool()
def get_clipboard(serial: str) -> dict:
    """Read the clipboard text of one phone."""
    return api('GET', f'/api/device/{urllib.parse.quote(serial)}/clipboard')


@mcp.tool()
def list_workflows() -> dict:
    """List the saved UI test workflows and the step types a workflow may use."""
    return api('GET', '/api/workflows')


@mcp.tool()
def run_workflow(workflow_id: int | None = None, steps: list[dict] | None = None,
                 serials: list[str] | None = None, group: str | None = None, all_online: bool = False) -> dict:
    """Run a saved workflow (workflow_id) or a list of steps on the chosen phones. Each phone runs the steps in order; phones run in parallel."""
    body = targets(serials, group, all_online)
    if workflow_id is not None:
        return api('POST', f'/api/workflows/{int(workflow_id)}/run', body)
    return api('POST', '/api/workflows/run', {**body, 'steps': steps or []})


if __name__ == '__main__':
    mcp.run()
