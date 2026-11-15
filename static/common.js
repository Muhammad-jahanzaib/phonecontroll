/* PhoneDesk shared helpers for the tab scripts. */
(function () {
    'use strict';

    function esc(value) {
        return String(value === null || value === undefined ? '' : value)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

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
        let data = {};
        try { data = await response.json(); } catch (e) { data = { success: false, error: 'HTTP ' + response.status }; }
        data._status = response.status;
        return data;
    }

    function when(iso) {
        if (!iso) return '';
        return String(iso).replace('T', ' ').slice(0, 19);
    }

    // A button that needs a second click within 4 seconds (used for deletes)
    function confirmClick(button, label, action) {
        if (button.dataset.armed) {
            button.dataset.armed = '';
            action();
            return;
        }
        const original = button.textContent;
        button.dataset.armed = '1';
        button.textContent = label || 'Click again';
        setTimeout(() => { button.dataset.armed = ''; button.textContent = original; }, 4000);
    }

    window.PD = { esc, toast, api, when, confirmClick, user: null, authEnabled: false };

    // Send people to the login page when their session ends
    const nativeFetch = window.fetch.bind(window);
    window.fetch = async function (...args) {
        const response = await nativeFetch(...args);
        if (response.status === 401 && window.PD.authEnabled && !String(args[0]).includes('/api/auth/')) {
            window.location.href = '/login';
        }
        return response;
    };
})();
