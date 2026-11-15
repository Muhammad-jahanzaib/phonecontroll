/*
 * PhoneDesk Phase 3: multi-phone grid view (1 to 30 devices).
 *
 * - Polls /api/grid/devices for the phone list and tile states.
 * - Each visible tile polls /api/grid/frame/<serial> for its latest
 *   low-res JPEG preview (360px, 5 FPS, quality 60 on the server).
 * - Columns and tile size are fitted to the number of tiles and the
 *   viewport. Every tile keeps a 9:20 portrait shape.
 * - Clicking a tile opens the Phase 2 single-device control modal.
 */
(function () {
    'use strict';

    const ASPECT = 9 / 20;          // tile width / height
    const GAP = 8;                  // px between tiles
    const MAX_TILES = 30;
    const MIN_TILE_WIDTH = 70;      // below this the wall scrolls instead
    const DEVICE_POLL_MS = 3000;
    const FRAME_POLL_MS = 200;      // 5 FPS ceiling
    const SIZE_PRESETS = { small: 120, medium: 200, large: 300 };

    const state = {
        active: false,
        devices: [],
        groups: [],
        filter: 'online',           // 'online' | 'all' | 'group:<name>'
        tileSize: 'auto',           // 'auto' | 'small' | 'medium' | 'large'
        tiles: new Map(),           // serial -> tile
        timer: null,
        built: false
    };

    function loadPrefs() {
        try {
            state.filter = localStorage.getItem('phonedesk.grid.filter') || 'online';
            state.tileSize = localStorage.getItem('phonedesk.grid.tileSize') || 'auto';
        } catch (e) { /* storage not available */ }
    }

    function savePrefs() {
        try {
            localStorage.setItem('phonedesk.grid.filter', state.filter);
            localStorage.setItem('phonedesk.grid.tileSize', state.tileSize);
        } catch (e) { /* storage not available */ }
    }

    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const $ = (id) => document.getElementById(id);

    function toast(message, type) {
        if (typeof window.showToast === 'function') window.showToast(message, type);
    }

    // ---------- layout ----------

    // Allowed column range for a given number of tiles
    function columnRange(n) {
        if (n <= 1) return [1, 1];
        if (n <= 4) return [2, Math.min(n, 4)];
        if (n <= 10) return [4, 5];
        if (n <= 20) return [6, 7];
        return [8, 10];
    }

    // Largest tile width that fits `cols` columns in the given box
    function fitWidth(n, cols, width, height) {
        const rows = Math.ceil(n / cols);
        const byWidth = (width - GAP * (cols - 1)) / cols;
        const byHeight = ((height - GAP * (rows - 1)) / rows) * ASPECT;
        return Math.floor(Math.min(byWidth, byHeight));
    }

    function computeLayout(n, width, height) {
        if (n === 0) return { cols: 1, tileWidth: 200 };

        if (state.tileSize !== 'auto') {
            const tileWidth = SIZE_PRESETS[state.tileSize] || SIZE_PRESETS.medium;
            const cols = Math.max(1, Math.min(n, Math.floor((width + GAP) / (tileWidth + GAP))));
            return { cols, tileWidth };
        }

        const [minCols, maxCols] = columnRange(n);
        let best = { cols: minCols, tileWidth: 0 };
        for (let cols = minCols; cols <= maxCols; cols++) {
            const tileWidth = fitWidth(n, cols, width, height);
            if (tileWidth > best.tileWidth) best = { cols, tileWidth };
        }
        if (best.tileWidth < MIN_TILE_WIDTH) {
            // Screen too small to fit everything: keep tiles readable and scroll
            const byWidth = Math.floor((width - GAP * (best.cols - 1)) / best.cols);
            best.tileWidth = Math.max(MIN_TILE_WIDTH, Math.min(byWidth, 160));
            best.cols = Math.max(1, Math.min(best.cols, Math.floor((width + GAP) / (best.tileWidth + GAP))));
        }
        return best;
    }

    function applyLayout() {
        const wall = $('grid-wall');
        if (!wall) return;
        const n = state.tiles.size;
        const width = wall.clientWidth;
        const top = wall.getBoundingClientRect().top + window.scrollY;
        const height = Math.max(240, window.innerHeight - top - 20);
        const layout = computeLayout(n, width, height);
        wall.style.setProperty('--grid-cols', layout.cols);
        wall.style.setProperty('--tile-w', layout.tileWidth + 'px');
        wall.dataset.cols = layout.cols;
        wall.dataset.tileWidth = layout.tileWidth;
    }

    // ---------- filtering ----------

    function visibleDevices() {
        let list;
        if (state.filter === 'all') {
            list = state.devices;
        } else if (state.filter.indexOf('group:') === 0) {
            const group = state.filter.slice(6);
            list = state.devices.filter((d) => d.group === group);
        } else {
            // Online phones, plus ones that just dropped and may come back
            list = state.devices.filter((d) => d.online || d.state === 'reconnecting');
        }
        return list.slice(0, MAX_TILES);
    }

    // ---------- tiles ----------

    const STATE_LABELS = {
        live: 'Live',
        connecting: 'Connecting',
        reconnecting: 'Reconnecting',
        paused: 'Paused',
        offline: 'Offline'
    };

    function createTile(device) {
        const el = document.createElement('div');
        el.className = 'grid-tile';
        el.dataset.serial = device.serial;

        const img = document.createElement('img');
        img.className = 'grid-tile-img';
        img.alt = '';
        img.draggable = false;

        const placeholder = document.createElement('div');
        placeholder.className = 'grid-tile-placeholder';

        const top = document.createElement('div');
        top.className = 'grid-tile-top';
        const name = document.createElement('span');
        name.className = 'grid-tile-name';
        const badge = document.createElement('span');
        badge.className = 'grid-tile-badge';
        top.appendChild(name);
        top.appendChild(badge);

        const bottom = document.createElement('div');
        bottom.className = 'grid-tile-bottom';
        const group = document.createElement('span');
        group.className = 'grid-tile-group';
        const battery = document.createElement('span');
        battery.className = 'grid-tile-battery';
        bottom.appendChild(group);
        bottom.appendChild(battery);

        const pauseBtn = document.createElement('button');
        pauseBtn.className = 'grid-tile-pause';
        pauseBtn.type = 'button';
        pauseBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            setPaused([device.serial], !tile.device.paused);
        });

        el.appendChild(img);
        el.appendChild(placeholder);
        el.appendChild(top);
        el.appendChild(bottom);
        el.appendChild(pauseBtn);

        el.addEventListener('click', () => {
            if (!tile.device.online) {
                toast('This phone is offline', 'error');
                return;
            }
            if (typeof window.openDeviceStream === 'function') {
                window.openDeviceStream(device.serial);
            }
        });

        const tile = {
            serial: device.serial, device, el, img, placeholder, name, badge,
            group, battery, pauseBtn, seq: -1, hasFrame: false, objectUrl: null
        };
        updateTile(tile, device);
        pollTile(tile);
        return tile;
    }

    function updateTile(tile, device) {
        tile.device = device;
        let shown = device.state;
        if (device.online && !device.paused && tile.hasFrame && shown === 'connecting') shown = 'live';

        tile.name.textContent = device.name || device.serial;
        tile.name.title = device.serial;
        tile.group.textContent = device.group || 'Default';
        tile.battery.textContent =
            (device.online && device.battery_level !== null && device.battery_level !== undefined)
                ? device.battery_level + '%' : '';
        tile.battery.classList.toggle('low', device.online && device.battery_level !== null && device.battery_level <= 20);

        tile.badge.textContent = STATE_LABELS[shown] || shown;
        tile.el.dataset.state = shown;

        tile.pauseBtn.textContent = device.paused ? 'Resume' : 'Pause';
        tile.pauseBtn.style.display = device.online ? '' : 'none';

        let message = '';
        if (shown === 'offline') message = 'Offline';
        else if (shown === 'reconnecting') message = 'Reconnecting...';
        else if (shown === 'paused') message = 'Paused';
        else if (!tile.hasFrame) message = 'Connecting...';
        tile.placeholder.textContent = message;
        tile.placeholder.style.display = message ? '' : 'none';
    }

    function removeTile(tile) {
        state.tiles.delete(tile.serial);
        if (tile.objectUrl) URL.revokeObjectURL(tile.objectUrl);
        tile.el.remove();
    }

    async function pollTile(tile) {
        // Runs until the tile is removed from the wall
        while (state.tiles.get(tile.serial) === tile || !state.tiles.has(tile.serial)) {
            if (!state.tiles.has(tile.serial)) {
                // not registered yet (createTile still running) or already removed
                await sleep(50);
                if (!state.tiles.has(tile.serial)) return;
                continue;
            }
            const d = tile.device;
            const modalOpen = !!document.getElementById('streamModal');
            if (!state.active || document.hidden || modalOpen || !d.online || d.paused) {
                await sleep(500);
                continue;
            }
            try {
                const response = await fetch(
                    '/api/grid/frame/' + encodeURIComponent(tile.serial) + '?since=' + tile.seq,
                    { cache: 'no-store' }
                );
                if (response.status === 200) {
                    const blob = await response.blob();
                    const seq = parseInt(response.headers.get('X-Frame-Seq'), 10);
                    if (!isNaN(seq)) tile.seq = seq;
                    const url = URL.createObjectURL(blob);
                    const previous = tile.objectUrl;
                    tile.objectUrl = url;
                    tile.img.src = url;
                    if (previous) setTimeout(() => URL.revokeObjectURL(previous), 1000);
                    if (!tile.hasFrame) {
                        tile.hasFrame = true;
                        updateTile(tile, tile.device);
                    }
                } else if (response.status === 503) {
                    await sleep(1000);
                }
            } catch (e) {
                await sleep(1000);
            }
            await sleep(FRAME_POLL_MS);
        }
    }

    // ---------- rendering ----------

    function renderToolbar() {
        const select = $('grid-filter');
        if (!select) return;
        const wanted = ['online', 'all'].concat(state.groups.map((g) => 'group:' + g));
        const current = Array.from(select.options).map((o) => o.value);
        if (wanted.join('|') !== current.join('|')) {
            select.innerHTML = '';
            const add = (value, label) => {
                const option = document.createElement('option');
                option.value = value;
                option.textContent = label;
                select.appendChild(option);
            };
            add('online', 'Show All Online');
            add('all', 'All Phones (with offline)');
            state.groups.forEach((g) => add('group:' + g, 'Group: ' + g));
        }
        if (wanted.indexOf(state.filter) === -1) state.filter = 'online';
        select.value = state.filter;
        $('grid-tile-size').value = state.tileSize;
    }

    function render() {
        const wall = $('grid-wall');
        if (!wall) return;
        renderToolbar();

        const list = visibleDevices();
        const wanted = new Set(list.map((d) => d.serial));

        Array.from(state.tiles.values()).forEach((tile) => {
            if (!wanted.has(tile.serial)) removeTile(tile);
        });

        list.forEach((device) => {
            let tile = state.tiles.get(device.serial);
            if (!tile) {
                tile = createTile(device);
                state.tiles.set(device.serial, tile);
            } else {
                updateTile(tile, device);
            }
            wall.appendChild(tile.el);   // keeps server sort order
        });

        const empty = $('grid-empty');
        empty.style.display = list.length ? 'none' : '';
        if (!list.length) {
            empty.textContent = state.filter === 'online'
                ? 'No phones online. Connect a phone over USB with ADB debugging enabled.'
                : 'No phones match this filter.';
        }

        const online = list.filter((d) => d.online).length;
        const paused = list.filter((d) => d.online && d.paused).length;
        let summary = list.length + (list.length === 1 ? ' phone' : ' phones') + ', ' + online + ' online';
        if (paused) summary += ', ' + paused + ' paused';
        const total = state.filter === 'all' ? state.devices.length : null;
        if (total !== null && total > MAX_TILES) summary += ' (showing first ' + MAX_TILES + ' of ' + total + ')';
        $('grid-summary').textContent = summary;

        applyLayout();
    }

    async function refreshDevices() {
        try {
            const response = await fetch('/api/grid/devices', { cache: 'no-store' });
            const data = await response.json();
            state.devices = data.devices || [];
            state.groups = data.groups || [];
            if (state.active) render();
        } catch (e) {
            console.error('Grid device refresh failed:', e);
        }
    }

    async function setPaused(serials, paused, all) {
        try {
            const response = await fetch(paused ? '/api/grid/pause' : '/api/grid/resume', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(all ? { all: true } : { serials })
            });
            const result = await response.json();
            if (!result.success) {
                toast('Grid: ' + (result.error || 'request failed'), 'error');
                return;
            }
            state.devices.forEach((d) => {
                if (all || serials.indexOf(d.serial) !== -1) {
                    d.paused = paused;
                    if (d.online) d.state = paused ? 'paused' : 'connecting';
                }
            });
            render();
            refreshDevices();
        } catch (e) {
            console.error('Grid pause/resume failed:', e);
            toast('Grid pause/resume failed', 'error');
        }
    }

    // ---------- lifecycle ----------

    function build() {
        if (state.built) return;
        state.built = true;
        loadPrefs();

        $('grid-filter').addEventListener('change', (e) => {
            state.filter = e.target.value;
            savePrefs();
            render();
        });
        $('grid-tile-size').addEventListener('change', (e) => {
            state.tileSize = e.target.value;
            savePrefs();
            applyLayout();
        });
        $('grid-pause-all').addEventListener('click', () => setPaused([], true, true));
        $('grid-resume-all').addEventListener('click', () => setPaused([], false, true));

        let resizeTimer = null;
        window.addEventListener('resize', () => {
            clearTimeout(resizeTimer);
            resizeTimer = setTimeout(() => { if (state.active) applyLayout(); }, 100);
        });
    }

    function start() {
        build();
        if (state.active) return;
        state.active = true;
        refreshDevices();
        state.timer = setInterval(refreshDevices, DEVICE_POLL_MS);
    }

    function stop() {
        state.active = false;
        if (state.timer) clearInterval(state.timer);
        state.timer = null;
        // Remove tiles so their polling loops end and the server workers go idle
        Array.from(state.tiles.values()).forEach(removeTile);
    }

    window.PhoneDeskGrid = { start, stop, refresh: refreshDevices, computeLayout, columnRange };
})();
