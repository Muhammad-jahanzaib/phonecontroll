/*
 * PhoneDesk App Inspector: search, launch and force-stop apps on one phone.
 * Used inside the single-device stream modal and from the device card.
 */
(function () {
    'use strict';

    function toast(message, type) {
        if (typeof window.showToast === 'function') window.showToast(message, type);
    }

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function mount(container, serial) {
        container.innerHTML = '';
        container.classList.add('apps-panel');

        const search = el('input', 'apps-search');
        search.type = 'text';
        search.placeholder = 'Search apps...';

        const options = el('div', 'apps-options');
        const systemLabel = el('label', 'apps-system');
        const systemBox = el('input');
        systemBox.type = 'checkbox';
        systemLabel.appendChild(systemBox);
        systemLabel.appendChild(document.createTextNode(' System apps'));
        const refresh = el('button', 'apps-refresh', 'Refresh');
        refresh.type = 'button';
        options.appendChild(systemLabel);
        options.appendChild(refresh);

        const list = el('div', 'apps-list');
        const status = el('div', 'apps-status', 'Loading apps...');

        container.appendChild(search);
        container.appendChild(options);
        container.appendChild(list);
        container.appendChild(status);

        let apps = [];

        function render() {
            const query = search.value.trim().toLowerCase();
            const shown = apps.filter((a) =>
                !query || a.name.toLowerCase().includes(query) || a.package.toLowerCase().includes(query));
            list.innerHTML = '';
            shown.forEach((app) => {
                const row = el('div', 'apps-row');
                const info = el('div', 'apps-info');
                const name = el('div', 'apps-name', app.name);
                if (app.foreground) name.appendChild(el('span', 'apps-tag apps-tag-front', 'open'));
                else if (app.running) name.appendChild(el('span', 'apps-tag', 'running'));
                info.appendChild(name);
                info.appendChild(el('div', 'apps-package', app.package));
                info.title = app.package;

                const launch = el('button', 'apps-btn apps-launch', 'Launch');
                launch.type = 'button';
                launch.addEventListener('click', () => act(app, 'launch', launch));
                const stop = el('button', 'apps-btn apps-stop', 'Stop');
                stop.type = 'button';
                stop.addEventListener('click', () => act(app, 'stop', stop));

                row.appendChild(info);
                row.appendChild(launch);
                row.appendChild(stop);
                list.appendChild(row);
            });
            status.textContent = apps.length
                ? `${shown.length} of ${apps.length} apps`
                : 'No apps found';
        }

        async function load() {
            status.textContent = 'Loading apps...';
            try {
                const url = `/api/device/${encodeURIComponent(serial)}/apps` + (systemBox.checked ? '?all=1' : '');
                const result = await fetch(url, { cache: 'no-store' }).then((r) => r.json());
                if (!result.success) {
                    apps = [];
                    list.innerHTML = '';
                    status.textContent = `Could not load apps: ${result.error}`;
                    return;
                }
                apps = result.apps;
                render();
            } catch (e) {
                status.textContent = 'Could not load apps';
            }
        }

        async function act(app, action, button) {
            button.disabled = true;
            try {
                const result = await fetch(
                    `/api/device/${encodeURIComponent(serial)}/apps/${encodeURIComponent(app.package)}/${action}`,
                    { method: 'POST' }
                ).then((r) => r.json());
                if (result.success) {
                    toast(action === 'launch' ? `Launched ${app.name}` : `Stopped ${app.name}`);
                    setTimeout(load, 1200);
                } else {
                    toast(`${app.name}: ${result.error}`, 'error');
                }
            } catch (e) {
                toast(`${app.name}: request failed`, 'error');
            } finally {
                button.disabled = false;
            }
        }

        search.addEventListener('input', render);
        systemBox.addEventListener('change', load);
        refresh.addEventListener('click', load);
        load();
        return { reload: load };
    }

    // Stand-alone window, opened from the device card
    function openModal(serial, title) {
        const existing = document.getElementById('appsModal');
        if (existing) existing.remove();
        const modal = el('div', 'modal');
        modal.id = 'appsModal';
        const content = el('div', 'modal-content apps-modal');
        const heading = el('h3', null, `Apps - ${title || serial}`);
        const body = el('div');
        const close = el('button', 'btn-secondary apps-close', 'Close');
        close.type = 'button';
        close.addEventListener('click', () => modal.remove());
        content.appendChild(heading);
        content.appendChild(body);
        content.appendChild(close);
        modal.appendChild(content);
        modal.addEventListener('click', (e) => { if (e.target === modal) modal.remove(); });
        document.body.appendChild(modal);
        mount(body, serial);
    }

    window.PhoneDeskApps = { mount, openModal };
})();
