import '../../css/dashboard-post.css';
import '../../css/dashboard-media.css';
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

// The signed-in cloud overlays a profile picture, often from a third
// party. Keep the local logo visible even if that picture cannot load.
const avatar = root.querySelector('[data-core-avatar-anchor] img');
if (avatar) {
    const hideAvatar = () => { avatar.closest('[data-core-avatar-anchor]').hidden = true; };
    avatar.addEventListener('error', hideAvatar);
    if (avatar.complete && !avatar.naturalWidth) hideAvatar();
}

const connection = root.querySelector('[data-connection]');
store.subscribe(({ player }, { connected, stale }) => {
    // The name now lives in a tab's heading, which HTMX can replace.
    root.querySelectorAll('[data-player-name]').forEach(element => { element.textContent = player.name; });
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
    unmount = mounts[panel.dataset.dashboardTab]?.(panel, store);
}
// Retire the card and its Alpine effects while the outgoing panel is
// still attached. The next tab may need a different soundLayers store.
content.addEventListener('htmx:beforeCleanupElement', ({ detail }) => {
    if (detail.elt !== currentPanel) return;
    unmount?.();
    unmount = currentPanel = null;
});
content.addEventListener('htmx:load', mount);
mount();
// The base page normally waits 900 ms before allowing a click. Once the
// dashboard is mounted there is no audio or artwork to wait for.
document.getElementById('page-loader')?.remove();
store.start();
window.addEventListener('pagehide', () => store.stop());
window.addEventListener('pageshow', () => store.start());
