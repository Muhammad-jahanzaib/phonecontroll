/*
 * PhoneDesk Phase 4: Automation tab.
 * Pick phones, run one action on all of them at once, build and run
 * multi-step JSON workflows. Coordinates are percentages of the screen.
 */
(function () {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const state = { built: false, devices: [], selected: new Set(), workflows: [], currentId: null, recording: false, timer: null };

    const SELECTOR_KINDS = [
        ['text', 'Text is'], ['textContains', 'Text contains'],
        ['resourceId', 'Resource ID'], ['description', 'Description']
    ];

    // type -> [label, fields]; a field is [key, label, default, kind]
    const ACTIONS = {
        tap_element: ['Tap element', [['__selector']]],
        type_element: ['Type into element', [['__selector'], ['text', 'Text to type', '', 'text']]],
        wait_element: ['Wait for element', [['__selector'], ['timeout', 'Timeout (s)', 10, 'number']]],
        tap: ['Tap at position', [['x_pct', 'X %', 50, 'number'], ['y_pct', 'Y %', 50, 'number']]],
        swipe: ['Swipe', [['x1_pct', 'From X %', 50, 'number'], ['y1_pct', 'From Y %', 75, 'number'],
                          ['x2_pct', 'To X %', 50, 'number'], ['y2_pct', 'To Y %', 25, 'number'],
                          ['duration_ms', 'Duration (ms)', 300, 'number']]],
        text: ['Type text (focused field)', [['text', 'Text', '', 'text']]],
        key: ['Press key', [['key', 'Key (home, back, enter, recent...)', 'home', 'text']]],
        launch_app: ['Launch app', [['package', 'Package name', '', 'text']]],
        stop_app: ['Force-stop app', [['package', 'Package name', '', 'text']]],
        wait: ['Wait', [['seconds', 'Seconds', 1, 'number']]],
        set_clipboard: ['Set clipboard', [['text', 'Text', '', 'text']]]
    };

    function toast(message, type) {
        if (typeof window.showToast === 'function') window.showToast(message, type);
    }

    async function api(method, path, body) {
        const response = await fetch(path, {
            method,
            cache: 'no-store',
            headers: { 'Content-Type': 'application/json' },
            body: body === undefined ? undefined : JSON.stringify(body)
        });
        return response.json();
    }

    // ---------- phones ----------

    async function refreshDevices() {
        try {
            const data = await api('GET', '/api/grid/devices');
            state.devices = data.devices || [];
            const online = new Set(state.devices.filter((d) => d.online).map((d) => d.serial));
            Array.from(state.selected).forEach((s) => { if (!online.has(s)) state.selected.delete(s); });
            renderDevices();
        } catch (e) {
            console.error('Automation device refresh failed:', e);
        }
    }

    function renderDevices() {
        const box = $('auto-devices');
        box.innerHTML = '';
        if (!state.devices.length) {
            box.textContent = 'No phones known yet.';
        }
        state.devices.forEach((d) => {
            const label = document.createElement('label');
            label.className = 'auto-device' + (d.online ? '' : ' offline');
            const check = document.createElement('input');
            check.type = 'checkbox';
            check.disabled = !d.online;
            check.checked = state.selected.has(d.serial);
            check.addEventListener('change', () => {
                if (check.checked) state.selected.add(d.serial); else state.selected.delete(d.serial);
                updateCount();
            });
            const text = document.createElement('span');
            text.textContent = `${d.name || d.serial} (${d.group})` + (d.online ? '' : ' - offline');
            label.appendChild(check);
            label.appendChild(text);
            box.appendChild(label);
        });
        updateCount();
    }

    function updateCount() {
        $('auto-count').textContent = `${state.selected.size} selected`;
    }

    function targets() {
        if (!state.selected.size) {
            toast('Select at least one phone', 'error');
            return null;
        }
        return Array.from(state.selected);
    }

    // ---------- quick action ----------

    function renderFields() {
        const type = $('auto-type').value;
        const box = $('auto-fields');
        box.innerHTML = '';
        ACTIONS[type][1].forEach((field) => {
            if (field[0] === '__selector') {
                const kind = document.createElement('select');
                kind.id = 'auto-f-selkind';
                SELECTOR_KINDS.forEach(([value, label]) => {
                    const option = document.createElement('option');
                    option.value = value;
                    option.textContent = label;
                    kind.appendChild(option);
                });
                const value = document.createElement('input');
                value.type = 'text';
                value.id = 'auto-f-selvalue';
                value.placeholder = 'Element to find';
                const wrap = document.createElement('label');
                wrap.className = 'auto-field';
                wrap.appendChild(document.createTextNode('Find element where'));
                wrap.appendChild(kind);
                wrap.appendChild(value);
                box.appendChild(wrap);
                return;
            }
            const [key, label, fallback, kind] = field;
            const wrap = document.createElement('label');
            wrap.className = 'auto-field';
            wrap.appendChild(document.createTextNode(label));
            const input = document.createElement('input');
            input.type = kind === 'number' ? 'number' : 'text';
            input.id = 'auto-f-' + key;
            input.value = fallback;
            wrap.appendChild(input);
            box.appendChild(wrap);
        });
    }

    function readAction() {
        const type = $('auto-type').value;
        const action = { type };
        for (const field of ACTIONS[type][1]) {
            if (field[0] === '__selector') {
                const value = $('auto-f-selvalue').value;
                if (!value) { toast('Enter the element to find', 'error'); return null; }
                action.selector = { [$('auto-f-selkind').value]: value };
                continue;
            }
            const [key, label, , kind] = field;
            const raw = $('auto-f-' + key).value;
            if (raw === '') { toast(`${label} is required`, 'error'); return null; }
            action[key] = kind === 'number' ? Number(raw) : raw;
        }
        return action;
    }

    async function runAction() {
        const action = readAction();
        const serials = action && targets();
        if (!action || !serials) return;
        setBusy(true, 'Running action...');
        try {
            const result = await api('POST', '/api/group/action', { serials, action });
            if (result.results) showResults(result.results.map((r) => ({
                serial: r.serial, ok: r.success,
                detail: r.success ? describe(r) : r.error
            })));
            else toast(result.error || 'Action failed', 'error');
            if (state.recording) refreshRecording();
        } catch (e) {
            toast('Action request failed', 'error');
        } finally {
            setBusy(false);
        }
    }

    function describe(r) {
        if (r.type === 'tap') return `tapped ${r.x}, ${r.y} on ${r.screen[0]}x${r.screen[1]} (${r.ms} ms)`;
        if (r.type === 'swipe') return `swiped ${r.start.join(', ')} to ${r.end.join(', ')} on ${r.screen[0]}x${r.screen[1]} (${r.ms} ms)`;
        return `done (${r.ms} ms)`;
    }

    // ---------- workflows ----------

    function readSteps() {
        try {
            const steps = JSON.parse($('auto-steps').value || '[]');
            if (!Array.isArray(steps)) throw new Error('not a list');
            return steps;
        } catch (e) {
            toast('Steps are not valid JSON: ' + e.message, 'error');
            return null;
        }
    }

    function writeSteps(steps) {
        $('auto-steps').value = JSON.stringify(steps, null, 2);
    }

    function addStep() {
        const action = readAction();
        const steps = action && readSteps();
        if (!action || !steps) return;
        steps.push(action);
        writeSteps(steps);
    }

    async function loadWorkflows(selectId) {
        const data = await api('GET', '/api/workflows');
        state.workflows = data.workflows || [];
        const select = $('auto-workflow');
        select.innerHTML = '';
        const blank = document.createElement('option');
        blank.value = '';
        blank.textContent = 'New workflow';
        select.appendChild(blank);
        state.workflows.forEach((w) => {
            const option = document.createElement('option');
            option.value = w.id;
            option.textContent = `${w.name} (${w.step_count} steps)`;
            select.appendChild(option);
        });
        select.value = selectId !== undefined && selectId !== null ? String(selectId) : '';
        state.currentId = select.value ? Number(select.value) : null;
    }

    async function openWorkflow() {
        const id = $('auto-workflow').value;
        resetDelete();
        if (!id) {
            state.currentId = null;
            $('auto-name').value = '';
            writeSteps([]);
            return;
        }
        const data = await api('GET', `/api/workflows/${id}`);
        if (!data.success) { toast(data.error, 'error'); return; }
        state.currentId = data.workflow.id;
        $('auto-name').value = data.workflow.name;
        writeSteps(data.workflow.steps);
    }

    async function saveWorkflow() {
        const steps = readSteps();
        if (!steps) return;
        const name = $('auto-name').value.trim();
        if (!name) { toast('Give the workflow a name', 'error'); return; }
        const result = state.currentId
            ? await api('PUT', `/api/workflows/${state.currentId}`, { name, steps })
            : await api('POST', '/api/workflows', { name, steps });
        if (!result.success) { toast(result.error, 'error'); return; }
        toast('Workflow saved');
        await loadWorkflows(result.workflow.id);
    }

    function resetDelete() {
        const button = $('auto-delete');
        button.dataset.armed = '';
        button.textContent = 'Delete';
    }

    async function deleteWorkflow() {
        if (!state.currentId) return;
        const button = $('auto-delete');
        if (!button.dataset.armed) {
            button.dataset.armed = '1';
            button.textContent = 'Click again to delete';
            setTimeout(resetDelete, 4000);
            return;
        }
        const result = await api('DELETE', `/api/workflows/${state.currentId}`);
        if (!result.success) { toast(result.error, 'error'); return; }
        toast('Workflow deleted');
        await loadWorkflows();
        await openWorkflow();
    }

    async function runWorkflow() {
        const steps = readSteps();
        const serials = steps && targets();
        if (!steps || !serials) return;
        setBusy(true, 'Running workflow...');
        try {
            const result = await api('POST', '/api/workflows/run', { serials, steps });
            if (result.approval_required) {
                $('auto-summary').textContent = `Waiting for approval (request #${result.approval.id}). Approve it in the Governance tab.`;
                toast('Approval mode is on: the run waits for approval');
                return;
            }
            if (!result.results) { toast(result.error || 'Workflow failed', 'error'); return; }
            showResults(result.results.map((r) => {
                if (r.success) return { serial: r.serial, ok: true, detail: `all ${r.steps_total} steps passed` };
                if (!r.results) return { serial: r.serial, ok: false, detail: r.error };
                const failed = r.results.find((s) => !s.success);
                return { serial: r.serial, ok: false, detail: `step ${failed.step} (${failed.type}) failed: ${failed.error}` };
            }));
        } catch (e) {
            toast('Workflow request failed', 'error');
        } finally {
            setBusy(false);
        }
    }

    // ---------- recording ----------

    async function refreshRecording() {
        const data = await api('GET', '/api/group/record/status');
        state.recording = !!data.active;
        $('auto-record').textContent = state.recording
            ? `Stop recording (${data.steps.length} steps)` : 'Record actions';
        $('auto-record').classList.toggle('recording', state.recording);
    }

    async function toggleRecording() {
        if (!state.recording) {
            await api('POST', '/api/group/record/start');
            toast('Recording: every action you run is added as a step');
        } else {
            const data = await api('POST', '/api/group/record/stop', {});
            const steps = readSteps() || [];
            writeSteps(steps.concat(data.steps || []));
            toast(`Recording stopped: ${(data.steps || []).length} steps added`);
        }
        refreshRecording();
    }

    // ---------- results ----------

    function showResults(rows) {
        const body = $('auto-results');
        body.innerHTML = '';
        const names = {};
        state.devices.forEach((d) => { names[d.serial] = d.name || d.serial; });
        rows.forEach((row) => {
            const tr = document.createElement('tr');
            const device = document.createElement('td');
            device.textContent = names[row.serial] || row.serial;
            const result = document.createElement('td');
            result.textContent = row.ok ? 'PASS' : 'FAIL';
            result.className = row.ok ? 'auto-pass' : 'auto-fail';
            const detail = document.createElement('td');
            detail.textContent = row.detail || '';
            tr.appendChild(device);
            tr.appendChild(result);
            tr.appendChild(detail);
            body.appendChild(tr);
        });
        const failed = rows.filter((r) => !r.ok).length;
        $('auto-summary').textContent = `${rows.length - failed} passed, ${failed} failed`;
    }

    function setBusy(busy, text) {
        ['auto-run-action', 'auto-run-workflow'].forEach((id) => { $(id).disabled = busy; });
        if (busy) $('auto-summary').textContent = text;
    }

    // ---------- lifecycle ----------

    function build() {
        if (state.built) return;
        state.built = true;
        const type = $('auto-type');
        Object.keys(ACTIONS).forEach((key) => {
            const option = document.createElement('option');
            option.value = key;
            option.textContent = ACTIONS[key][0];
            type.appendChild(option);
        });
        type.addEventListener('change', renderFields);
        renderFields();
        writeSteps([]);

        $('auto-select-all').addEventListener('click', () => {
            state.devices.filter((d) => d.online).forEach((d) => state.selected.add(d.serial));
            renderDevices();
        });
        $('auto-select-none').addEventListener('click', () => { state.selected.clear(); renderDevices(); });
        $('auto-run-action').addEventListener('click', runAction);
        $('auto-add-step').addEventListener('click', addStep);
        $('auto-workflow').addEventListener('change', openWorkflow);
        $('auto-save').addEventListener('click', saveWorkflow);
        $('auto-delete').addEventListener('click', deleteWorkflow);
        $('auto-run-workflow').addEventListener('click', runWorkflow);
        $('auto-record').addEventListener('click', toggleRecording);
    }

    function start() {
        build();
        refreshDevices();
        loadWorkflows(state.currentId);
        refreshRecording();
        if (!state.timer) state.timer = setInterval(refreshDevices, 5000);
    }

    function stop() {
        if (state.timer) clearInterval(state.timer);
        state.timer = null;
    }

    window.PhoneDeskAutomation = { start, stop };
})();
