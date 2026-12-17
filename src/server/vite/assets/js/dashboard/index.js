import { createDashboardStore } from './store.js';
import { mountPlaying } from './playing.js';
import { mountSystem } from './system.js';
import { mountLibrary } from './library.js';
import { mountStatus } from './status.js';

const mounts = { system: mountSystem, playing: mountPlaying, library: mountLibrary };
const root = document.querySelector('[data-dashboard]');
const store = createDashboardStore({
    stateUrl: root.dataset.stateUrl,
    socketUrl: root.dataset.socketUrl,
    initialState: JSON.parse(root.querySelector('#dashboard-state').textContent),
});

const connection = root.querySelector('[data-connection]');
const playerName = root.querySelector('[data-player-name]');
store.subscribe(({ player }, { connected, stale }) => {
    playerName.textContent = player.name;
    const label = connected ? 'Dashboard connected' : 'Dashboard disconnected';
    connection.textContent = stale ? `${label} · Stale data` : label;
    connection.classList.toggle('font-bold', stale || !connected);
});
mountStatus(root, store);

// HTMX also loads nested fragments (e.g. discussion pages). Mount once per
// actual tab replacement and dispose the subscription with its panel.
const content = root.querySelector('#tab_content');
let currentPanel, unmount;
function mount() {
    const panel = content.querySelector('[data-dashboard-tab]');
    if (!panel || currentPanel === panel) return;
    unmount?.();
    currentPanel = panel;
    unmount = mounts[panel.dataset.dashboardTab](panel, store);
}
content.addEventListener('htmx:load', mount);
mount();
store.start();
window.addEventListener('pagehide', () => store.stop());
window.addEventListener('pageshow', () => store.start());
