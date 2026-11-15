# PhoneDesk status

Last updated: 2026-11-16

Local Flask app on `http://127.0.0.1:8730` for managing Android phones over ADB:
device dashboard, live screen streaming, multi-phone grid, app control, and UI test automation.

Start: `venv/bin/python app.py` from this folder (logs go to `server.log` if you redirect them).

## Phase status

| Phase | Status | Notes |
|---|---|---|
| 1. Device dashboard, batch actions, content router | Built | Built by Cline. Not re-audited in this pass. The "Launch scrcpy" button passes `--bit-rate`, which scrcpy 5 may not accept (untested). |
| 2. Screen streaming and single-device control | Built, tested on one phone | scrcpy-server H.264 over WebSocket, decoded with WebCodecs. Click, drag, text. Resolution/FPS settings. App Inspector. |
| 3. Multi-phone grid (up to 30) | Built, tested on one phone | Auto-fit 9:20 tiles, 360px / 5 FPS previews, filter, pause/resume, offline states. 30-phone load is untested. |
| 4. Group gestures, UI engine, workflows, MCP | Built, tested on one phone | See "Phase 4" below for what is in and what was left out. |
| 5. Team access, scheduling | Not started | |
| 6. Remote access, API docs, telemetry | Not started | |

## Files

| File | Purpose |
|---|---|
| `app.py` | Flask app, Phase 1 routes, stream start/stop/settings |
| `adb_manager.py`, `content_watcher.py`, `database.py` | Device polling, media router, SQLite models (`Phone`, `Workflow`) |
| `scrcpy_client.py` | Starts scrcpy-server on a phone and reads its H.264 stream |
| `screen_streamer.py` | Single-device stream over WebSocket (H.264, JPEG fallback, screenshot fallback) |
| `stream_controls.py` | Key and text input routes for the stream modal |
| `grid_manager.py`, `static/grid.js` | Grid previews and Grid View tab |
| `app_inspector.py`, `static/apps.js` | List, launch, force-stop apps |
| `ui_engine.py` | uiautomator2 engine: scaled group actions, element actions, workflows, recording |
| `automation_api.py`, `static/automation.js` | Phase 4 web API and Automation tab |
| `mcp_server.py` | MCP server (stdio) over the web API |
| `verify_phase3.py`, `verify_phase4.py` | Automated checks. Run with the server up. |

## API summary

Phase 2 and 3
- `POST /api/device/<serial>/stream/start|stop|settings`, `GET .../stream/status`, WebSocket `/ws/stream/<serial>?mode=h264|jpeg`
- `GET /api/grid/devices`, `GET /api/grid/frame/<serial>`, `POST /api/grid/pause|resume`, `GET /api/grid/config`
- `GET /api/device/<serial>/apps` (`?all=1` adds system apps), `POST /api/device/<serial>/apps/<package>/launch|stop`

Phase 4
- `POST /api/group/action` with `{serials | group | all_online, action}`
- `GET /api/device/<serial>/ui/dump`, `GET /api/device/<serial>/screen`
- `POST /api/group/record/start|stop`, `GET /api/group/record/status`
- `GET|POST /api/workflows`, `GET|PUT|DELETE /api/workflows/<id>`, `POST /api/workflows/<id>/run`, `POST /api/workflows/run`

Action types (also the workflow step types): `tap`, `swipe`, `text`, `key`, `tap_element`, `type_element`,
`wait_element`, `launch_app`, `stop_app`, `wait`. Positions are percentages of the screen (0 to 100) and are
scaled to each phone's `wm size`. Element selectors: `text`, `textContains`, `resourceId`, `description`.
A step may set `delay_ms` (fixed pause after the step) and `continue_on_error`.

MCP tools: `list_devices`, `dump_ui`, `tap_element`, `tap`, `swipe`, `input_text`, `press_key`, `list_apps`,
`launch_app`, `stop_app`, `list_workflows`, `run_workflow`.

## Phase 4: what was left out

- Human-like randomized Bezier swipes and randomized delays were not built. Swipes are straight and timed,
  delays are fixed, so every run of a test does the same thing. The MCP tool is `swipe`, not `swipe_human`.
- Roadmap governance items are not built yet: one controller per phone (locks), allowed-apps whitelist,
  approval mode, action audit log.
- Clipboard actions are not built.

## Known limits

- App names: Android does not give an app's display name over ADB. Names come from a built-in table of
  common apps, otherwise they are derived from the package name.
- `text` typing over ADB is ASCII only. Use `type_element` for other scripts.
- Taps in the stream modal go through `adb shell input`, which adds a short delay per tap.
- Everything has been tested with one phone (Samsung SM-A075F, 720x1600). Multi-phone scaling is covered
  by the pixel math checks only.
- The settings search screen on Samsung is a separate app (`com.android.settings.intelligence`).
  Force-stopping Settings alone leaves it open.

## Verification

- `venv/bin/python verify_phase3.py`: 45 checks (streaming and grid).
- `venv/bin/python verify_phase4.py`: 37 checks (App Inspector, group actions, element actions, workflows, MCP).
  It only touches the Android Settings app and changes no setting.
