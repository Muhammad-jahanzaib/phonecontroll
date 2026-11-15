# PhoneDesk status

Last updated: 2026-11-16

Local Flask app on `http://127.0.0.1:8730` for managing Android phones over ADB:
device dashboard, live screen streaming, multi-phone grid, app control, UI test automation,
scheduling, governance, roles and device health.

Start: `venv/bin/python app.py` from this folder.

## Phase status

| Phase | Status | Notes |
|---|---|---|
| 1. Device dashboard, batch actions, content router | Built | Built by Cline. Not re-audited. The "Launch scrcpy" button passes `--bit-rate`, which scrcpy 5 may not accept (untested). |
| 2. Screen streaming and single-device control | Built, tested on one phone | scrcpy-server H.264 over WebSocket, WebCodecs. Click, drag, text. App Inspector. |
| 3. Multi-phone grid (up to 30) | Built, tested on one phone | Auto-fit 9:20 tiles, 360px / 5 FPS previews, filter, pause/resume. 30-phone load untested. |
| 4. Group gestures, UI engine, workflows, MCP, governance | Built, tested on one phone | Locks, allowed-apps list, approval mode, audit log, clipboard. No randomized "human-like" gestures (see below). |
| 5. Scheduler | Built, tested on one phone | Once / interval / cron, per-device queues, retries, run history. No randomized jitter. |
| 6. Roles and device health | Built, tested on one phone | Admin / Operator / Viewer with device groups, API tokens, health dashboard and alerts. Remote access and OpenAPI docs are not built. |

## Files

| File | Purpose |
|---|---|
| `app.py` | Flask app, Phase 1 routes, stream start/stop/settings, wiring of all modules |
| `adb_manager.py`, `content_watcher.py`, `database.py` | Device polling, media router, SQLite base models and settings store |
| `scrcpy_client.py`, `screen_streamer.py`, `stream_controls.py` | Single-device video stream and input |
| `grid_manager.py`, `static/grid.js` | Grid previews and Grid View tab |
| `app_inspector.py`, `static/apps.js` | List, launch, force-stop apps |
| `ui_engine.py` | uiautomator2 engine: scaled group actions, element actions, workflows, recording |
| `automation_api.py`, `static/automation.js` | Phase 4 web API and Automation tab |
| `governance.py`, `static/governance.js` | Device locks, allowed apps, approvals, audit log, clipboard, Governance tab |
| `scheduler_manager.py`, `static/schedules.js` | Schedules, device queues, retries, run history, Schedules tab |
| `auth_telemetry.py`, `static/team.js`, `templates/login.html` | Login, roles, device groups, API tokens, device health, Team & Health tab |
| `mcp_server.py` | MCP server (stdio) over the web API |
| `static/common.js` | Shared browser helpers |
| `verify_phase3.py`, `verify_phase4.py`, `verify_phase456.py` | Automated checks. Run with the server up. |

## Login and roles

- Login is OFF until the first admin is created in the Team & Health tab. Until then the app is open on this computer, as before.
- After that every page and API call needs a login. Scripts and the MCP server use an API token
  (`Authorization: Bearer <token>`, or `PHONEDESK_TOKEN` for `mcp_server.py`). Tokens are made in the Team & Health tab.
- Roles: `admin` (everything), `operator` (control phones, workflows, schedules), `viewer` (read-only, may watch streams).
- A user can be limited to device groups. Empty group list = all groups. Only admins can change a phone's group.
- Forgot the admin password: `venv/bin/python auth_telemetry.py reset-auth`, then restart. This removes all users and turns login off.
- `.secret_key` signs login cookies. It is created on first start and is not in git.

## Governance

- Locks: each phone has a manual slot (someone has its control window open, 60 s lease renewed by the browser)
  and a run slot (a workflow or scheduled run is working). Another user gets HTTP 423. Two runs never share a phone.
- Allowed apps: when on, launching an app that is not listed is refused everywhere (App Inspector, actions, workflows, MCP, schedules).
- Approval mode: when on, a workflow run returns 202 and waits in the Governance tab. Scheduled runs do not wait for approval.
- Audit log: who, phone, action, time, result for every changing call. Typed text and clipboard contents are not stored, only their length.

## Scheduler

- Triggers: `once` (`run_at`), `interval` (`minutes`, at least 1), `cron` (5-field line). Times are the computer's local time.
- Each phone has its own queue and runs one job at a time. A queued job waits up to 120 s for a phone that someone is using.
- A step that fails with a transient ADB error (unplugged, offline, timeout) is retried `max_retries` times (0 to 5) with `retry_delay_seconds` between tries.
- A schedule runs with the permissions of the user who created it.
- Runs that were in progress when the server stops are marked failed on the next start.

## API summary

Phases 2 and 3
- `POST /api/device/<serial>/stream/start|stop|settings`, `GET .../stream/status`, WebSocket `/ws/stream/<serial>?mode=h264|jpeg`
- `GET /api/grid/devices`, `GET /api/grid/frame/<serial>`, `POST /api/grid/pause|resume`, `GET /api/grid/config`
- `GET /api/device/<serial>/apps` (`?all=1` adds system apps), `POST /api/device/<serial>/apps/<package>/launch|stop`

Phase 4
- `POST /api/group/action` with `{serials | group | all_online, action}`
- `GET /api/device/<serial>/ui/dump`, `GET /api/device/<serial>/screen`
- `POST /api/group/record/start|stop`, `GET /api/group/record/status`
- `GET|POST /api/workflows`, `GET|PUT|DELETE /api/workflows/<id>`, `POST /api/workflows/<id>/run`, `POST /api/workflows/run`
- `GET|PUT /api/governance/settings`, `GET /api/locks`, `POST|DELETE /api/device/<serial>/lock`
- `GET /api/approvals`, `POST /api/approvals/<id>/approve|reject`
- `GET /api/audit` (filters: `serial`, `actor`, `action`, `result`, `limit`, `before_id`)
- `GET|POST /api/device/<serial>/clipboard`

Phase 5
- `GET|POST /api/schedules`, `PUT|DELETE /api/schedules/<id>`, `POST /api/schedules/<id>/run`
- `GET /api/schedules/runs`, `GET /api/schedules/runs/<id>`, `GET /api/scheduler/queues`

Phase 6
- `GET /api/auth/status`, `POST /api/auth/setup|login|logout|password`
- `GET|POST /api/auth/users`, `PUT|DELETE /api/auth/users/<id>`, `POST|DELETE /api/auth/users/<id>/token`
- `GET /api/telemetry` (`?refresh=1` reads the phones now), `GET /api/telemetry/events`, `GET|PUT /api/telemetry/thresholds`

Action types (also the workflow step types): `tap`, `swipe`, `text`, `key`, `tap_element`, `type_element`,
`wait_element`, `launch_app`, `stop_app`, `wait`, `set_clipboard`. Positions are percentages of the screen (0 to 100),
scaled to each phone's `wm size`. Element selectors: `text`, `textContains`, `resourceId`, `description`.
For `type_element`, a text selector goes inside `"selector": {...}` because top-level `text` is the text to type.
A step may set `delay_ms` (fixed pause after the step) and `continue_on_error`.

MCP tools: `list_devices`, `dump_ui`, `tap_element`, `tap`, `swipe`, `input_text`, `press_key`, `list_apps`,
`launch_app`, `stop_app`, `set_clipboard`, `get_clipboard`, `list_workflows`, `run_workflow`.

## Deliberately not built

- Human-like randomized Bezier swipes, randomized delays and schedule jitter. Gestures and timing are deterministic.
- Roadmap Phase 6 warnings for IP overlap, synchronized timing and repeated media hashes.

## Not built yet

- Remote access guide (Tailscale / Cloudflare Tunnel) and OpenAPI / Swagger docs.
- Phase 5 extras from the roadmap: saved text templates, content status tracking, failure notifications.
- Live "who is controlling" badges on the device cards (the Governance tab shows the locks).

## Known limits

- Everything has been tested with one phone (Samsung SM-A075F, 720x1600).
- USB disconnect detection was tested by simulation, not by unplugging the phone.
- App names: Android does not give display names over ADB. Names come from a built-in table, otherwise from the package name.
- `text` typing over ADB is ASCII only. Use `type_element` for other scripts.
- Taps in the stream window go through `adb shell input`, which adds a short delay per tap.
- The app uses Flask's development server. It is fine on 127.0.0.1 and should not be exposed to a network as it is.
- The settings search screen on Samsung is a separate app (`com.android.settings.intelligence`).

## Verification

- `venv/bin/python verify_phase3.py`: 45 checks (streaming and grid).
- `venv/bin/python verify_phase4.py`: 37 checks (App Inspector, group actions, element actions, workflows, MCP).
- `venv/bin/python verify_phase456.py`: 76 checks (governance, clipboard, audit, scheduler, health, login and roles).
  It needs login to be off, creates temporary test users and removes them again.
All three passed on 2026-11-16 with the phone connected.
