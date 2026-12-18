const retryHint = 'Automatic retry on the next receiver refresh';

// A multichannel receiver counts once. Offline units remain in the total,
// but those with every speaker intentionally switched off do not.
export function trackStatus(soundId, receivers, revision) {
    const active = receivers.filter(receiver => receiver.in_use);
    let confirmed = 0, unverified = 0, failed = 0, offline = 0, missing = 0;
    for (const { online, status } of active) {
        if (!online) offline++;
        else if (!status) missing++;
        else if (status.assets.some(asset => asset.sound_id === soundId && asset.state === 'failed')) failed++;
        else if (revision && status.revision === revision && status.audible.includes(soundId)) {
            confirmed++;
            if (!status.verified) unverified++;
        }
    }

    const pending = active.length - confirmed - failed - offline - missing;
    return [
        confirmed ? `Confirmed on ${confirmed} of ${active.length} receiver${active.length === 1 ? '' : 's'}` : 'Scheduled',
        unverified && `${unverified} unverified`,
        failed && `${failed} failed · ${retryHint}`,
        pending && `${pending} pending`,
        offline && `${offline} offline`,
        missing && `${missing} without status`,
    ].filter(Boolean).join(' · ');
}

export function receiverReport(receiver, revision, titles) {
    const { online, in_use, status, expired } = receiver;
    const state = !online ? 'Offline' : !in_use ? 'Off' : 'Online';
    if (!online || !status) {
        const info = !online ? 'No recent check-in' : expired ? 'Status expired' : 'no status (older receiver)';
        return { state, info, assets: [] };
    }

    const info = [
        !status.verified && 'Unverified',
        `Software ${status.software_version}`,
        status.revision && `Applied revision ${status.revision}`,
        (!status.revision || status.revision !== revision) && 'Scheduled revision pending',
    ].filter(Boolean).join(' · ');

    // A receiver may still be rendering an outgoing layer during a transition.
    const assets = new Map(status.assets.map(asset => [asset.sound_id, asset]));
    for (const id of status.audible) {
        if (!assets.has(id)) assets.set(id, { sound_id: id });
    }
    const lines = Array.from(assets.values(), ({ sound_id, state, error }) => [
        titles.get(sound_id) || `Sound ${sound_id}`,
        state, error,
        in_use && status.audible.includes(sound_id) && 'audible',
        state === 'failed' && retryHint,
    ].filter(Boolean).join(' · '));
    return { state, info, assets: lines };
}

function appendLine(list, text) {
    const line = document.createElement('li');
    line.textContent = text;
    list.append(line);
}

function renderReports(root, details, receivers, revision, titles, confirmations) {
    const reports = root.querySelector('[data-playback-reports]').content.firstElementChild.cloneNode(true);
    const tracks = reports.querySelector('[data-confirmations]');
    for (const [id, title] of titles) appendLine(tracks, `${title} · ${confirmations.get(id)}`);
    const list = reports.querySelector('[data-reports]');
    const template = root.querySelector('[data-receiver-row]');
    for (const receiver of receivers) {
        const row = template.content.firstElementChild.cloneNode(true);
        const { state, info, assets } = receiverReport(receiver, revision, titles);
        row.querySelector('[data-report-name]').textContent = receiver.name;
        row.querySelector('[data-report-state]').textContent = state;
        row.querySelector('[data-report-info]').textContent = info;
        const lines = row.querySelector('[data-assets]');
        for (const asset of assets) appendLine(lines, asset);
        list.append(row);
    }
    // Avoid announcing an unchanged aria-live section on every heartbeat.
    if (!reports.isEqualNode(details.firstElementChild)) details.replaceChildren(reports);
}

function renderSummary(summary, speakers, stale) {
    const active = speakers.filter(speaker => speaker.in_use);
    const offline = active.filter(speaker => !speaker.online).map(speaker => speaker.name);
    let label;
    if (stale) label = 'Receiver data stale';
    else if (!active.length) label = speakers.length ? 'All speakers off' : 'No receivers linked';
    else if (offline.length) label = `Stale speaker${offline.length === 1 ? '' : 's'} · ${offline.join(', ')}`;
    else label = `${active.length} speaker${active.length === 1 ? '' : 's'} online`;
    if (summary.textContent !== label) summary.textContent = label;
    summary.classList.toggle('font-semibold', stale || offline.length > 0);
}

export function mountStatus(root, store) {
    const summary = root.querySelector('[data-receiver-status]');
    let snapshot, stale, receivedAt, timer, currentId;

    function render() {
        if (!snapshot) return;
        clearTimeout(timer);
        const { room, mix, playback_sync, server_time } = snapshot;
        renderSummary(summary, room.speakers, stale);

        // Expire between store polls without relying on the browser's wall clock.
        const now = server_time + (performance.now() - receivedAt) / 1000;
        let next = Infinity;
        const receivers = (room.receivers ?? []).map(receiver => {
            const expiry = receiver.status?.expires_at;
            if (expiry <= now) return { ...receiver, status: null, expired: true };
            if (expiry < next) next = expiry;
            return receiver;
        });
        if (!stale && next < Infinity) timer = setTimeout(render, Math.ceil((next - now) * 1000));

        const titles = new Map(mix.map(layer => [layer.sound_id, layer.title]));
        const confirmations = new Map();
        for (const id of titles.keys()) {
            confirmations.set(id, stale ? 'Scheduled · Status stale' : trackStatus(id, receivers, playback_sync.revision));
        }
        const current = root.querySelector('[data-current-track-status]');
        const text = confirmations.get(currentId) ?? '';
        if (current && current.textContent !== text) current.textContent = text;

        // LIBRARY still has one status slot per sound.
        for (const card of root.querySelectorAll('[data-sound-id]')) {
            const label = card.querySelector('[data-track-status]');
            if (!label) continue;
            const text = confirmations.get(Number(card.dataset.soundId)) ?? '';
            label.classList.remove('truncate');
            if (label.textContent !== text) label.textContent = text;
        }
        const details = root.querySelector('[data-receiver-details]');
        if (!details) return;
        if (stale) details.textContent = 'Receiver data stale';
        else renderReports(root, details, receivers, playback_sync.revision, titles, confirmations);
    }

    // The shell subscribes here before the tab mounts. Let PLAYING reconcile
    // its cards first, including when HTMX replaces a tab without a new snapshot.
    const schedule = () => queueMicrotask(render);
    function select(event) {
        currentId = event.detail;
        schedule();
    }
    root.addEventListener('current-track', select);
    root.addEventListener('htmx:load', schedule);
    const unsubscribe = store.subscribe((state, metadata) => {
        if (snapshot !== state) receivedAt = performance.now();
        snapshot = state;
        stale = metadata.stale;
        schedule();
    });
    return () => {
        snapshot = null;
        clearTimeout(timer);
        root.removeEventListener('current-track', select);
        root.removeEventListener('htmx:load', schedule);
        unsubscribe();
    };
}
