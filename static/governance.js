/* PhoneDesk Phase 4: Governance tab (locks, allowed apps, approvals, clipboard, audit log). */
(function () {
    'use strict';
    const { esc, toast, api, when } = window.PD;
    const $ = (id) => document.getElementById(id);
    const state = { built: false, timer: null };

    function build() {
        if (state.built) return;
        state.built = true;
        $('tab-governance').innerHTML = `
            <div class="pd-grid pd-grid-3">
                <div class="auto-card">
                    <h3>Rules</h3>
                    <label class="auto-device"><input type="checkbox" id="gov-approval"> <span>Approval mode: a workflow run waits until it is approved</span></label>
                    <label class="auto-device" style="margin-top:8px;"><input type="checkbox" id="gov-whitelist"> <span>Only allow launching apps on this list</span></label>
                    <label class="auto-field">Allowed apps (one package name per line)
                        <textarea id="gov-packages" spellcheck="false" style="min-height:120px;" placeholder="com.android.settings"></textarea>
                    </label>
                    <div class="auto-row"><button type="button" class="primary" id="gov-save">Save rules</button></div>
                </div>
                <div class="auto-card">
                    <h3>Device locks</h3>
                    <p class="auto-hint">Who is using which phone right now. A phone can run only one workflow at a time.</p>
                    <table class="auto-results-table">
                        <thead><tr><th>Phone</th><th>Kind</th><th>Held by</th><th>For</th><th></th></tr></thead>
                        <tbody id="gov-locks"></tbody>
                    </table>
                    <h3 style="margin-top:18px;">Approvals</h3>
                    <table class="auto-results-table">
                        <thead><tr><th>#</th><th>Requested by</th><th>What</th><th>Phones</th><th>Status</th><th></th></tr></thead>
                        <tbody id="gov-approvals"></tbody>
                    </table>
                </div>
                <div class="auto-card">
                    <h3>Clipboard</h3>
                    <label class="auto-field">Phone <select id="gov-clip-device"></select></label>
                    <label class="auto-field">Text <input type="text" id="gov-clip-text" placeholder="Text to put on the phone clipboard"></label>
                    <div class="auto-row">
                        <button type="button" class="primary" id="gov-clip-set">Set clipboard</button>
                        <button type="button" id="gov-clip-get">Read clipboard</button>
                    </div>
                    <div id="gov-clip-out" class="auto-hint" style="margin-top:8px; word-break:break-all;"></div>
                </div>
            </div>
            <div class="auto-card" style="margin-top:12px;">
                <h3>Audit log</h3>
                <div class="auto-row" style="margin-top:0;">
                    <input type="text" id="gov-f-serial" placeholder="Phone serial" style="width:150px;">
                    <input type="text" id="gov-f-actor" placeholder="Who" style="width:120px;">
                    <input type="text" id="gov-f-action" placeholder="Action contains" style="width:150px;">
                    <select id="gov-f-result"><option value="">Any result</option><option value="ok">ok</option><option value="failed">failed</option></select>
                    <button type="button" id="gov-audit-refresh">Refresh</button>
                    <span id="gov-audit-count" class="auto-hint"></span>
                </div>
                <table class="auto-results-table">
                    <thead><tr><th>Time</th><th>Who</th><th>Phone</th><th>Action</th><th>Result</th><th>Detail</th></tr></thead>
                    <tbody id="gov-audit"></tbody>
                </table>
            </div>`;
        $('gov-save').addEventListener('click', save);
        $('gov-clip-set').addEventListener('click', setClip);
        $('gov-clip-get').addEventListener('click', getClip);
        $('gov-audit-refresh').addEventListener('click', loadAudit);
    }

    async function loadSettings() {
        const data = await api('GET', '/api/governance/settings');
        if (!data.success) return;
        $('gov-approval').checked = data.settings.approval_mode;
        $('gov-whitelist').checked = data.settings.whitelist_enabled;
        $('gov-packages').value = data.settings.allowed_packages.join('\n');
    }

    async function save() {
        const result = await api('PUT', '/api/governance/settings', {
            approval_mode: $('gov-approval').checked,
            whitelist_enabled: $('gov-whitelist').checked,
            allowed_packages: $('gov-packages').value.split('\n').map((p) => p.trim()).filter(Boolean)
        });
        toast(result.success ? 'Rules saved' : result.error, result.success ? undefined : 'error');
        if (result.success) loadSettings();
    }

    async function loadDevices() {
        const data = await api('GET', '/api/grid/devices');
        const select = $('gov-clip-device');
        const current = select.value;
        select.innerHTML = (data.devices || []).filter((d) => d.online)
            .map((d) => `<option value="${esc(d.serial)}">${esc(d.name || d.serial)}</option>`).join('') || '<option value="">No phone online</option>';
        if (current) select.value = current;
    }

    async function setClip() {
        const serial = $('gov-clip-device').value;
        if (!serial) return;
        const r = await api('POST', `/api/device/${encodeURIComponent(serial)}/clipboard`, { text: $('gov-clip-text').value });
        toast(r.success ? 'Clipboard set' : r.error, r.success ? undefined : 'error');
    }

    async function getClip() {
        const serial = $('gov-clip-device').value;
        if (!serial) return;
        const r = await api('GET', `/api/device/${encodeURIComponent(serial)}/clipboard`);
        $('gov-clip-out').textContent = r.success ? (r.text ? 'Clipboard: ' + r.text : 'Clipboard is empty') : r.error;
    }

    async function loadLive() {
        const [locks, approvals] = await Promise.all([api('GET', '/api/locks'), api('GET', '/api/approvals')]);
        $('gov-locks').innerHTML = (locks.locks || []).map((l) => `
            <tr><td>${esc(l.serial)}</td><td>${esc(l.kind)}</td><td>${esc(l.owner)}</td><td>${esc(l.purpose)} (${l.held_seconds}s)</td>
            <td><button type="button" data-release="${esc(l.serial)}">Release</button></td></tr>`).join('')
            || '<tr><td colspan="5">No phone is locked.</td></tr>';
        $('gov-locks').querySelectorAll('[data-release]').forEach((b) => b.addEventListener('click', async () => {
            const r = await api('DELETE', `/api/device/${encodeURIComponent(b.dataset.release)}/lock?force=1`);
            toast(r.released ? 'Lock released' : 'Only an admin can release this lock', r.released ? undefined : 'error');
            loadLive();
        }));
        $('gov-approvals').innerHTML = (approvals.approvals || []).slice(0, 15).map((a) => `
            <tr><td>${a.id}</td><td>${esc(a.requested_by)}</td><td>${esc(a.label)} (${a.step_count} steps)</td><td>${a.serials.length}</td>
            <td class="${a.status === 'done' ? 'auto-pass' : (a.status === 'failed' || a.status === 'rejected') ? 'auto-fail' : ''}">${esc(a.status)}${a.decided_by ? ' by ' + esc(a.decided_by) : ''}</td>
            <td style="white-space:nowrap;">${a.status === 'pending' ? `<button type="button" class="primary" data-approve="${a.id}">Approve and run</button> <button type="button" data-reject="${a.id}">Reject</button>` : ''}</td></tr>`).join('')
            || '<tr><td colspan="6">No approval requests.</td></tr>';
        const decide = (attr, verb) => $('gov-approvals').querySelectorAll(`[${attr}]`).forEach((b) => b.addEventListener('click', async () => {
            b.disabled = true;
            const r = await api('POST', `/api/approvals/${b.getAttribute(attr)}/${verb}`);
            toast(r.success ? `Request ${r.approval.status}` : r.error, r.success ? undefined : 'error');
            loadLive();
            loadAudit();
        }));
        decide('data-approve', 'approve');
        decide('data-reject', 'reject');
    }

    async function loadAudit() {
        const params = new URLSearchParams({ limit: '100' });
        [['serial', 'gov-f-serial'], ['actor', 'gov-f-actor'], ['action', 'gov-f-action'], ['result', 'gov-f-result']]
            .forEach(([key, id]) => { if ($(id).value.trim()) params.set(key, $(id).value.trim()); });
        const data = await api('GET', '/api/audit?' + params.toString());
        if (!data.success) { $('gov-audit').innerHTML = `<tr><td colspan="6">${esc(data.error)}</td></tr>`; return; }
        $('gov-audit-count').textContent = `${data.entries.length} shown of ${data.total}`;
        $('gov-audit').innerHTML = data.entries.map((e) => `
            <tr><td style="white-space:nowrap;">${esc(when(e.ts))}</td><td>${esc(e.actor)}</td><td>${esc(e.serial || '')}</td><td>${esc(e.action)}</td>
            <td class="${e.success ? 'auto-pass' : 'auto-fail'}">${e.success ? 'ok' : 'failed'}</td>
            <td style="word-break:break-word;">${esc(e.detail)}${e.error ? ' <span class="auto-fail" style="font-weight:400;">' + esc(e.error) + '</span>' : ''}</td></tr>`).join('')
            || '<tr><td colspan="6">No entries.</td></tr>';
    }

    function start() {
        build();
        loadSettings();
        loadDevices();
        loadLive();
        loadAudit();
        if (!state.timer) state.timer = setInterval(loadLive, 4000);
    }

    function stop() {
        if (state.timer) clearInterval(state.timer);
        state.timer = null;
    }

    window.PhoneDeskGovernance = { start, stop };
})();
