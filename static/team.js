/* PhoneDesk Phase 6: Team & Health tab (device health, alerts, users and roles). */
(function () {
    'use strict';
    const { esc, toast, api, when, confirmClick } = window.PD;
    const $ = (id) => document.getElementById(id);
    const state = { built: false, timer: null };

    function build() {
        if (state.built) return;
        state.built = true;
        $('tab-team').innerHTML = `
            <div class="auto-card">
                <div class="auto-row" style="margin-top:0; justify-content:space-between;">
                    <h3 style="margin:0;">Device health <span id="th-alert-count" class="auto-hint"></span></h3>
                    <button type="button" id="th-refresh">Read now</button>
                </div>
                <table class="auto-results-table">
                    <thead><tr><th>Phone</th><th>Status</th><th>Battery</th><th>Temp</th><th>Power</th><th>Wi-Fi IP</th><th>Mobile IP</th><th>Storage free</th><th>USB drops 1h / 24h</th><th>Alerts</th></tr></thead>
                    <tbody id="th-devices"></tbody>
                </table>
            </div>
            <div class="pd-grid pd-grid-2" style="margin-top:12px;">
                <div class="auto-card">
                    <h3>Recent events</h3>
                    <table class="auto-results-table">
                        <thead><tr><th>Time</th><th>Phone</th><th>Event</th><th>Detail</th></tr></thead>
                        <tbody id="th-events"></tbody>
                    </table>
                </div>
                <div class="auto-card">
                    <h3>Alert limits</h3>
                    <div class="auto-row" style="margin-top:0;">
                        <label class="auto-field" style="margin:0;">Temp warning (C) <input type="number" id="th-t-warn" style="width:100px;"></label>
                        <label class="auto-field" style="margin:0;">Temp critical (C) <input type="number" id="th-t-crit" style="width:100px;"></label>
                        <label class="auto-field" style="margin:0;">Battery low (%) <input type="number" id="th-batt" style="width:100px;"></label>
                        <label class="auto-field" style="margin:0;">Storage free low (%) <input type="number" id="th-disk" style="width:100px;"></label>
                        <label class="auto-field" style="margin:0;">USB drops per hour <input type="number" id="th-usb" style="width:100px;"></label>
                    </div>
                    <div class="auto-row"><button type="button" class="primary" id="th-save-limits">Save limits</button></div>
                    <h3 style="margin-top:20px;">Team</h3>
                    <div id="th-team"></div>
                </div>
            </div>`;
        $('th-refresh').addEventListener('click', () => loadHealth(true));
        $('th-save-limits').addEventListener('click', saveLimits);
    }

    const level = (a) => a.level === 'critical' ? 'auto-fail' : 'th-warn';

    async function loadHealth(fresh) {
        const [health, events] = await Promise.all([
            api('GET', '/api/telemetry' + (fresh ? '?refresh=1' : '')), api('GET', '/api/telemetry/events?limit=25')]);
        if (!health.success) return;
        $('th-alert-count').textContent = health.alert_count ? `(${health.alert_count} alert${health.alert_count === 1 ? '' : 's'})` : '(no alerts)';
        $('th-devices').innerHTML = health.devices.map((d) => `
            <tr>
                <td><strong>${esc(d.name || d.serial)}</strong><br><span class="auto-hint">${esc(d.model || '')} ${esc(d.group)}</span></td>
                <td class="${d.online ? 'auto-pass' : 'auto-fail'}">${d.online ? 'online' : 'offline'}</td>
                <td>${d.battery_level === null ? '' : d.battery_level + '%'} <span class="auto-hint">${esc(d.battery_status || '')}</span></td>
                <td>${d.battery_temp_c === null ? '' : d.battery_temp_c + ' C'}</td>
                <td>${esc(d.power_source || '')}</td>
                <td>${esc(d.wifi_ip || 'none')}</td>
                <td>${esc(d.cellular_ip || 'none')}</td>
                <td>${d.disk_free_pct === null ? '' : d.disk_free_gb + ' GB (' + d.disk_free_pct + '%)'}</td>
                <td>${d.usb_disconnects_1h} / ${d.usb_disconnects_24h}</td>
                <td>${d.alerts.map((a) => `<div class="${level(a)}">${esc(a.message)}</div>`).join('') || '<span class="auto-pass" style="font-weight:400;">ok</span>'}</td>
            </tr>`).join('') || '<tr><td colspan="10">No phones known yet.</td></tr>';
        $('th-events').innerHTML = (events.events || []).map((e) => `
            <tr><td style="white-space:nowrap;">${esc(when(e.ts))}</td><td>${esc(e.serial)}</td><td>${esc(e.type)}</td><td>${esc(e.detail)}</td></tr>`).join('')
            || '<tr><td colspan="4">No events yet.</td></tr>';
        if (!state.limitsLoaded) {
            state.limitsLoaded = true;
            const t = health.thresholds;
            $('th-t-warn').value = t.temp_warn_c; $('th-t-crit').value = t.temp_critical_c;
            $('th-batt').value = t.battery_low_pct; $('th-disk').value = t.disk_free_warn_pct;
            $('th-usb').value = t.disconnects_per_hour_warn;
        }
    }

    async function saveLimits() {
        const r = await api('PUT', '/api/telemetry/thresholds', {
            temp_warn_c: Number($('th-t-warn').value), temp_critical_c: Number($('th-t-crit').value),
            battery_low_pct: Number($('th-batt').value), disk_free_warn_pct: Number($('th-disk').value),
            disconnects_per_hour_warn: Number($('th-usb').value)
        });
        toast(r.success ? 'Limits saved' : r.error, r.success ? undefined : 'error');
        if (r.success) loadHealth();
    }

    // ---------- team ----------

    async function loadTeam() {
        const status = await api('GET', '/api/auth/status');
        const box = $('th-team');
        if (!status.auth_enabled) {
            box.innerHTML = `
                <p class="auto-hint">Login is off. Anyone who can open this page on this computer has full control.
                Create an admin account to turn login on. Keep the password safe: it is needed for every visit after this.</p>
                <label class="auto-field">Admin username <input type="text" id="th-setup-user" autocomplete="username"></label>
                <label class="auto-field">Password (8 characters or more) <input type="password" id="th-setup-pass" autocomplete="new-password"></label>
                <div class="auto-row"><button type="button" class="primary" id="th-setup">Create admin and turn login on</button></div>`;
            $('th-setup').addEventListener('click', async () => {
                const r = await api('POST', '/api/auth/setup', { username: $('th-setup-user').value.trim(), password: $('th-setup-pass').value });
                if (!r.success) { toast(r.error, 'error'); return; }
                toast('Login is on');
                window.location.reload();
            });
            return;
        }
        const me = status.user;
        let html = `<p class="auto-hint">Signed in as <strong>${esc(me.username)}</strong> (${esc(me.role)}${me.groups.length ? ', groups: ' + esc(me.groups.join(', ')) : ', all groups'}).</p>
            <div class="auto-row" style="margin-top:0;">
                <input type="password" id="th-pw-old" placeholder="Current password" autocomplete="current-password" style="width:160px;">
                <input type="password" id="th-pw-new" placeholder="New password" autocomplete="new-password" style="width:160px;">
                <button type="button" id="th-pw-save">Change my password</button>
            </div>`;
        if (me.role === 'admin') {
            const users = await api('GET', '/api/auth/users');
            html += `<table class="auto-results-table" style="margin-top:12px;">
                <thead><tr><th>User</th><th>Role</th><th>Device groups (comma separated, empty = all)</th><th>Active</th><th></th></tr></thead>
                <tbody>${(users.users || []).map((u) => `
                    <tr>
                        <td>${esc(u.username)}</td>
                        <td><select data-role="${u.id}">${status.roles.map((r) => `<option ${r === u.role ? 'selected' : ''}>${r}</option>`).join('')}</select></td>
                        <td><input type="text" data-groups="${u.id}" value="${esc(u.groups.join(', '))}" style="width:100%;"></td>
                        <td><input type="checkbox" data-active="${u.id}" ${u.active ? 'checked' : ''}></td>
                        <td style="white-space:nowrap;"><button type="button" data-save="${u.id}">Save</button>
                            <button type="button" data-token="${u.id}">${u.has_token ? 'New API token' : 'API token'}</button>
                            <button type="button" data-del="${u.id}">Delete</button></td>
                    </tr>`).join('')}</tbody></table>
                <p class="auto-hint" style="margin-top:6px;">Known device groups: ${esc((users.groups || []).join(', ') || 'none yet')}</p>
                <div id="th-token-out" class="auto-hint" style="word-break:break-all;"></div>
                <div class="auto-row">
                    <input type="text" id="th-new-user" placeholder="New username" autocomplete="off" style="width:140px;">
                    <input type="password" id="th-new-pass" placeholder="Password" autocomplete="new-password" style="width:140px;">
                    <select id="th-new-role">${status.roles.map((r) => `<option ${r === 'operator' ? 'selected' : ''}>${r}</option>`).join('')}</select>
                    <input type="text" id="th-new-groups" placeholder="Groups (empty = all)" style="width:160px;">
                    <button type="button" class="primary" id="th-add">Add user</button>
                </div>`;
        }
        box.innerHTML = html;

        $('th-pw-save').addEventListener('click', async () => {
            const r = await api('POST', '/api/auth/password', { current_password: $('th-pw-old').value, new_password: $('th-pw-new').value });
            toast(r.success ? 'Password changed' : r.error, r.success ? undefined : 'error');
            if (r.success) { $('th-pw-old').value = ''; $('th-pw-new').value = ''; }
        });
        if (me.role !== 'admin') return;
        const groupsOf = (value) => value.split(',').map((g) => g.trim()).filter(Boolean);
        box.querySelectorAll('[data-save]').forEach((b) => b.addEventListener('click', async () => {
            const id = b.dataset.save;
            const r = await api('PUT', `/api/auth/users/${id}`, {
                role: box.querySelector(`[data-role="${id}"]`).value,
                groups: groupsOf(box.querySelector(`[data-groups="${id}"]`).value),
                active: box.querySelector(`[data-active="${id}"]`).checked
            });
            toast(r.success ? 'User saved' : r.error, r.success ? undefined : 'error');
            loadTeam();
        }));
        box.querySelectorAll('[data-token]').forEach((b) => b.addEventListener('click', async () => {
            const r = await api('POST', `/api/auth/users/${b.dataset.token}/token`);
            $('th-token-out').textContent = r.success
                ? `API token for ${r.username} (shown once, copy it now): ${r.token}` : r.error;
        }));
        box.querySelectorAll('[data-del]').forEach((b) => b.addEventListener('click', () =>
            confirmClick(b, 'Click again to delete', async () => {
                const r = await api('DELETE', `/api/auth/users/${b.dataset.del}`);
                if (!r.success) { toast(r.error, 'error'); return; }
                if (!r.auth_enabled) { window.location.reload(); return; }
                loadTeam();
            })));
        $('th-add').addEventListener('click', async () => {
            const r = await api('POST', '/api/auth/users', {
                username: $('th-new-user').value.trim(), password: $('th-new-pass').value,
                role: $('th-new-role').value, groups: groupsOf($('th-new-groups').value)
            });
            toast(r.success ? 'User added' : r.error, r.success ? undefined : 'error');
            if (r.success) loadTeam();
        });
    }

    function start() {
        build();
        loadHealth();
        loadTeam();
        if (!state.timer) state.timer = setInterval(() => loadHealth(), 10000);
    }

    function stop() {
        if (state.timer) clearInterval(state.timer);
        state.timer = null;
    }

    window.PhoneDeskTeam = { start, stop };
})();
