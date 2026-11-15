/* PhoneDesk Phase 5: Schedules tab. */
(function () {
    'use strict';
    const { esc, toast, api, when, confirmClick } = window.PD;
    const $ = (id) => document.getElementById(id);
    const state = { built: false, timer: null, devices: [], groups: [], workflows: [], openRun: null };

    function build() {
        if (state.built) return;
        state.built = true;
        $('tab-schedules').innerHTML = `
            <div class="pd-grid pd-grid-2">
                <div class="auto-card">
                    <h3>New schedule</h3>
                    <label class="auto-field">Name <input type="text" id="sch-name" placeholder="For example: Morning check"></label>
                    <label class="auto-field">Workflow <select id="sch-workflow"></select></label>
                    <label class="auto-field">Phones
                        <select id="sch-target-kind">
                            <option value="all_online">All online phones</option>
                            <option value="group">One device group</option>
                            <option value="serials">Selected phones</option>
                        </select>
                    </label>
                    <label class="auto-field" id="sch-group-wrap" style="display:none;">Group <select id="sch-group"></select></label>
                    <div class="auto-field" id="sch-serials-wrap" style="display:none;">Phones<div id="sch-serials" class="auto-devices" style="max-height:140px;"></div></div>
                    <label class="auto-field">When
                        <select id="sch-kind">
                            <option value="interval">Every N minutes</option>
                            <option value="once">Once, at a date and time</option>
                            <option value="cron">Cron line (advanced)</option>
                        </select>
                    </label>
                    <label class="auto-field" id="sch-interval-wrap">Minutes <input type="number" id="sch-minutes" value="60" min="1"></label>
                    <label class="auto-field" id="sch-once-wrap" style="display:none;">Date and time <input type="datetime-local" id="sch-run-at"></label>
                    <label class="auto-field" id="sch-cron-wrap" style="display:none;">Cron line (minute hour day month weekday)
                        <input type="text" id="sch-cron" placeholder="0 9 * * 1-5">
                    </label>
                    <div class="auto-row">
                        <label class="auto-field" style="margin:0;">Retries on ADB errors <input type="number" id="sch-retries" value="2" min="0" max="5" style="width:90px;"></label>
                        <label class="auto-field" style="margin:0;">Retry wait (s) <input type="number" id="sch-delay" value="10" min="0" max="300" style="width:90px;"></label>
                    </div>
                    <div class="auto-row"><button type="button" class="primary" id="sch-create">Create schedule</button></div>
                </div>
                <div class="auto-card">
                    <h3>Schedules</h3>
                    <p class="auto-hint" id="sch-now"></p>
                    <table class="auto-results-table">
                        <thead><tr><th>Name</th><th>Workflow</th><th>Phones</th><th>When</th><th>Next run</th><th>On</th><th></th></tr></thead>
                        <tbody id="sch-list"></tbody>
                    </table>
                    <h3 style="margin-top:18px;">Device queues</h3>
                    <div id="sch-queues" class="auto-hint">Nothing running.</div>
                </div>
            </div>
            <div class="auto-card" style="margin-top:12px;">
                <h3>Run history</h3>
                <table class="auto-results-table">
                    <thead><tr><th>#</th><th>Started</th><th>Schedule</th><th>Workflow</th><th>Trigger</th><th>Result</th><th>Phones</th><th>Retries</th><th>Note</th></tr></thead>
                    <tbody id="sch-runs"></tbody>
                </table>
                <div id="sch-run-detail"></div>
            </div>`;

        $('sch-target-kind').addEventListener('change', showFields);
        $('sch-kind').addEventListener('change', showFields);
        $('sch-create').addEventListener('click', create);
    }

    function showFields() {
        const target = $('sch-target-kind').value, kind = $('sch-kind').value;
        $('sch-group-wrap').style.display = target === 'group' ? '' : 'none';
        $('sch-serials-wrap').style.display = target === 'serials' ? '' : 'none';
        $('sch-interval-wrap').style.display = kind === 'interval' ? '' : 'none';
        $('sch-once-wrap').style.display = kind === 'once' ? '' : 'none';
        $('sch-cron-wrap').style.display = kind === 'cron' ? '' : 'none';
    }

    async function loadChoices() {
        const [devices, workflows] = await Promise.all([api('GET', '/api/grid/devices'), api('GET', '/api/workflows')]);
        state.devices = devices.devices || [];
        state.groups = devices.groups || [];
        state.workflows = workflows.workflows || [];
        const keep = (select, html) => { const v = select.value; select.innerHTML = html; if (v) select.value = v; };
        keep($('sch-workflow'), state.workflows.length
            ? state.workflows.map((w) => `<option value="${w.id}">${esc(w.name)} (${w.step_count} steps)</option>`).join('')
            : '<option value="">No saved workflows yet (make one in Automation)</option>');
        keep($('sch-group'), state.groups.map((g) => `<option value="${esc(g)}">${esc(g)}</option>`).join(''));
        const checked = new Set(Array.from(document.querySelectorAll('#sch-serials input:checked')).map((c) => c.value));
        $('sch-serials').innerHTML = state.devices.map((d) =>
            `<label class="auto-device"><input type="checkbox" value="${esc(d.serial)}" ${checked.has(d.serial) ? 'checked' : ''}>
             <span>${esc(d.name || d.serial)} (${esc(d.group)})${d.online ? '' : ' - offline'}</span></label>`).join('');
    }

    async function create() {
        const body = {
            name: $('sch-name').value.trim(),
            workflow_id: Number($('sch-workflow').value),
            trigger_type: $('sch-kind').value,
            max_retries: Number($('sch-retries').value),
            retry_delay_seconds: Number($('sch-delay').value)
        };
        const target = $('sch-target-kind').value;
        if (target === 'all_online') body.all_online = true;
        else if (target === 'group') body.group = $('sch-group').value;
        else body.serials = Array.from(document.querySelectorAll('#sch-serials input:checked')).map((c) => c.value);
        if (body.trigger_type === 'interval') body.trigger = { minutes: Number($('sch-minutes').value) };
        else if (body.trigger_type === 'once') body.trigger = { run_at: $('sch-run-at').value };
        else body.trigger = { cron: $('sch-cron').value.trim() };
        const result = await api('POST', '/api/schedules', body);
        if (!result.success) { toast(result.error, 'error'); return; }
        toast('Schedule created');
        $('sch-name').value = '';
        refresh();
    }

    function targetText(t) {
        if (t.all_online) return 'all online';
        if (t.group) return 'group ' + t.group;
        return (t.serials || []).length + ' phone(s)';
    }

    async function refresh() {
        const [list, runs, queues] = await Promise.all([
            api('GET', '/api/schedules'), api('GET', '/api/schedules/runs?limit=30'), api('GET', '/api/scheduler/queues')]);
        $('sch-now').textContent = 'Computer time: ' + when(list.now);
        $('sch-list').innerHTML = (list.schedules || []).map((s) => `
            <tr>
                <td>${esc(s.name)}</td><td>${esc(s.workflow_name)}</td><td>${esc(targetText(s.targets))}</td>
                <td>${esc(s.trigger_text)}</td><td>${esc(when(s.next_run_at)) || (s.enabled ? 'done' : 'off')}</td>
                <td><input type="checkbox" data-toggle="${s.id}" ${s.enabled ? 'checked' : ''}></td>
                <td style="white-space:nowrap;"><button type="button" data-run="${s.id}">Run now</button>
                    <button type="button" data-del="${s.id}">Delete</button></td>
            </tr>`).join('') || '<tr><td colspan="7">No schedules yet.</td></tr>';
        $('sch-list').querySelectorAll('[data-toggle]').forEach((box) => box.addEventListener('change', async () => {
            const r = await api('PUT', `/api/schedules/${box.dataset.toggle}`, { enabled: box.checked });
            if (!r.success) toast(r.error, 'error');
            refresh();
        }));
        $('sch-list').querySelectorAll('[data-run]').forEach((b) => b.addEventListener('click', async () => {
            const r = await api('POST', `/api/schedules/${b.dataset.run}/run`);
            toast(r.success ? `Run #${r.run_id} started` : r.error, r.success ? undefined : 'error');
            setTimeout(refresh, 1000);
        }));
        $('sch-list').querySelectorAll('[data-del]').forEach((b) => b.addEventListener('click', () =>
            confirmClick(b, 'Click again to delete', async () => {
                const r = await api('DELETE', `/api/schedules/${b.dataset.del}`);
                if (!r.success) toast(r.error, 'error');
                refresh();
            })));

        $('sch-queues').innerHTML = (queues.queues || []).map((q) =>
            `<div><strong>${esc(q.serial)}</strong>: ${q.running ? 'running ' + esc(q.running) : 'idle'}${q.waiting.length ? ', waiting: ' + esc(q.waiting.join(', ')) : ''}</div>`
        ).join('') || 'Nothing running.';

        $('sch-runs').innerHTML = (runs.runs || []).map((r) => `
            <tr data-open="${r.id}" style="cursor:pointer;">
                <td>${r.id}</td><td>${esc(when(r.started_at))}</td><td>${esc(r.schedule_name)}</td><td>${esc(r.workflow_name)}</td>
                <td>${esc(r.trigger)}</td>
                <td class="${r.status === 'success' ? 'auto-pass' : r.status === 'running' ? '' : 'auto-fail'}">${esc(r.status)}</td>
                <td>${r.devices_passed}/${r.devices_total}</td><td>${r.retries}</td><td>${esc(r.note)}</td>
            </tr>`).join('') || '<tr><td colspan="9">No runs yet.</td></tr>';
        $('sch-runs').querySelectorAll('[data-open]').forEach((row) => row.addEventListener('click', () => openRun(Number(row.dataset.open))));
        if (state.openRun) openRun(state.openRun, true);
    }

    async function openRun(id, quiet) {
        if (!quiet && state.openRun === id) { state.openRun = null; $('sch-run-detail').innerHTML = ''; return; }
        state.openRun = id;
        const data = await api('GET', `/api/schedules/runs/${id}`);
        if (!data.success) return;
        $('sch-run-detail').innerHTML = `<h3 style="margin-top:16px;">Run #${id} detail</h3>` + data.run.devices.map((d) => `
            <div style="margin-bottom:10px;">
                <strong>${esc(d.serial)}</strong>:
                <span class="${d.status === 'success' ? 'auto-pass' : d.status === 'failed' ? 'auto-fail' : ''}">${esc(d.status)}</span>,
                ${d.steps_run}/${d.steps_total} steps, ${d.retries} retries ${d.error ? ' - ' + esc(d.error) : ''}
                <table class="auto-results-table">${(d.steps || []).map((s) => `
                    <tr><td style="width:50px;">${s.step}</td><td style="width:140px;">${esc(s.type)}</td>
                    <td class="${s.success ? 'auto-pass' : 'auto-fail'}" style="width:60px;">${s.success ? 'PASS' : 'FAIL'}</td>
                    <td>${s.attempts > 1 ? s.attempts + ' attempts. ' : ''}${esc(s.error || '')} ${s.ms !== undefined ? '(' + s.ms + ' ms)' : ''}</td></tr>`).join('')}
                </table>
            </div>`).join('');
    }

    function start() {
        build();
        loadChoices().then(showFields);
        refresh();
        if (!state.timer) state.timer = setInterval(refresh, 5000);
    }

    function stop() {
        if (state.timer) clearInterval(state.timer);
        state.timer = null;
    }

    window.PhoneDeskSchedules = { start, stop };
})();
