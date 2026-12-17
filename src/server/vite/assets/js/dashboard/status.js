// Shared slot for S6's receiver confirmations. Presence alone is not playback.
export function mountStatus(root, store) {
    const summary = root.querySelector('[data-receiver-status]');
    return store.subscribe(({ room }) => {
        const speakers = room.speakers.filter(speaker => speaker.in_use);
        const stale = speakers.filter(speaker => !speaker.online).map(speaker => speaker.name);
        if (!speakers.length) {
            summary.textContent = room.speakers.length ? 'All speakers off' : 'No receivers linked';
        } else if (stale.length) {
            summary.textContent = `Stale speaker${stale.length === 1 ? '' : 's'} · ${stale.join(', ')}`;
        } else {
            summary.textContent = `${speakers.length} speaker${speakers.length === 1 ? '' : 's'} online`;
        }
        summary.classList.toggle('font-semibold', stale.length > 0);
    });
}
