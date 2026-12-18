import assert from 'node:assert/strict';
import test from 'node:test';
import { mountStatus, receiverReport, trackStatus } from './status.js';

const titles = new Map([[1, 'Rain'], [2, 'Wind']]);
const receiver = {
    name: 'North', online: true, in_use: true,
    status: {
        software_version: '1.2.3', verified: true, revision: 'first', expires_at: 1090,
        assets: [{ sound_id: 1, state: 'ready' }], audible: [1],
    },
};
const report = changes => ({ ...receiver, status: { ...receiver.status, ...changes } });

test('only an audible track on the requested revision counts, regardless of preparation', () => {
    assert.equal(trackStatus(1, [], 'first'), 'Scheduled');
    assert.equal(trackStatus(1, [receiver], 'next'), 'Scheduled · 1 pending');
    assert.equal(trackStatus(1, [report({ revision: null })], null), 'Scheduled · 1 pending');
    assert.equal(trackStatus(1, [report({ audible: [] })], 'first'), 'Scheduled · 1 pending');
    assert.equal(trackStatus(2, [receiver], 'first'), 'Scheduled · 1 pending');
    assert.equal(trackStatus(1, [receiver], 'first'), 'Confirmed on 1 of 1 receiver');
});

test('track counts include offline devices and label unverified reports, excluding switched-off outputs', () => {
    const receivers = [
        receiver, report({ verified: false }), report({ revision: 'previous' }),
        { ...receiver, online: false }, { ...receiver, status: null }, { ...receiver, in_use: false },
    ];
    assert.equal(trackStatus(1, receivers, 'first'),
        'Confirmed on 2 of 5 receivers · 1 unverified · 1 pending · 1 offline · 1 without status');
});

test('the receiver report shows software, applied revision, preparation, errors and outgoing layers', () => {
    const pending = report({
        verified: false, audible: [3],
        assets: [
            { sound_id: 1, state: 'failed', error: 'Download failed' },
            { sound_id: 2, state: 'conditioning' },
            { sound_id: 4, state: 'downloading' },
            { sound_id: 5, state: 'ready' },
        ],
    });
    assert.equal(trackStatus(1, [pending], 'next'), 'Scheduled · 1 failed · Automatic retry on the next receiver refresh');
    assert.deepEqual(receiverReport(pending, 'next', titles), {
        state: 'Online',
        info: 'Unverified · Software 1.2.3 · Applied revision first · Scheduled revision pending',
        assets: [
            'Rain · failed · Download failed · Automatic retry on the next receiver refresh',
            'Wind · conditioning', 'Sound 4 · downloading', 'Sound 5 · ready', 'Sound 3 · audible',
        ],
    });
});

test('older and offline receivers have no playback claims', () => {
    const missing = receiverReport({ ...receiver, status: null }, 'first', titles);
    assert.equal(missing.info, 'no status (older receiver)');
    const expired = receiverReport({ ...receiver, status: null, expired: true }, 'first', titles);
    assert.equal(expired.info, 'Status expired');
    const offline = receiverReport({ ...receiver, online: false }, 'first', titles);
    assert.equal(offline.state, 'Offline');
    assert.deepEqual(offline.assets, []);
});

test('cards reconcile after mount, HTMX swaps and new snapshots, with no stale confirmations', async t => {
    t.mock.timers.enable({ apis: ['setTimeout'] });
    let now = 0;
    t.mock.method(performance, 'now', () => now);
    const summary = { classList: { toggle() {} } };
    const root = new EventTarget();
    root.querySelector = selector => selector === '[data-receiver-status]' ? summary : null;
    let card, listener;
    root.querySelectorAll = () => card ? [card] : [];
    const addCard = () => {
        const label = { classList: { remove() {} } };
        card = { dataset: { soundId: '1' }, querySelector: () => label };
        return label;
    };
    const state = {
        server_time: 1000, playback_sync: { revision: 'first' }, mix: [{ sound_id: 1, title: 'Rain' }],
        room: { speakers: [{ in_use: true, online: true }], receivers: [receiver] },
    };
    const unmount = mountStatus(root, {
        subscribe(callback) {
            listener = callback;
            callback(state, { stale: false });
            return () => { listener = null; };
        },
    });
    const initial = addCard();
    await Promise.resolve();
    assert.equal(summary.textContent, '1 speaker online');
    assert.match(initial.textContent, /Confirmed/);

    now = 89_000;
    t.mock.timers.tick(now);
    const replacement = addCard();
    root.dispatchEvent(new Event('htmx:load'));
    await Promise.resolve();
    assert.match(replacement.textContent, /Confirmed/);
    now += 1000;
    t.mock.timers.tick(1000);
    assert.equal(replacement.textContent, 'Scheduled · 1 without status');

    const fresh = { ...state, server_time: 1090, room: { ...state.room, receivers: [report({ expires_at: 1180 })] } };
    listener(fresh, { stale: false });
    await Promise.resolve();
    assert.match(replacement.textContent, /Confirmed/);
    listener(fresh, { stale: true });
    await Promise.resolve();
    assert.equal(replacement.textContent, 'Scheduled · Status stale');
    unmount();
    assert.equal(listener, null);
});

test('the PLAYING slot follows carousel selections and invalidates a previous revision', async () => {
    const root = new EventTarget();
    const slot = {};
    const summary = { classList: { toggle() {} } };
    root.querySelector = selector => ({
        '[data-current-track-status]': slot, '[data-receiver-status]': summary,
    })[selector];
    root.querySelectorAll = () => [];
    const state = {
        server_time: 1000, playback_sync: { revision: 'first' },
        mix: [{ sound_id: 1, title: 'Rain' }, { sound_id: 2, title: 'Wind' }],
        room: { speakers: [], receivers: [receiver] },
    };
    let publish;
    const unmount = mountStatus(root, {
        subscribe(callback) {
            publish = callback;
            return () => {};
        },
    });
    const select = async id => root.dispatchEvent(new CustomEvent('current-track', { detail: id }));
    publish(state, { stale: false });
    await select(1);
    assert.equal(slot.textContent, 'Confirmed on 1 of 1 receiver');
    await select(2);
    assert.equal(slot.textContent, 'Scheduled · 1 pending');
    await select(1);
    publish({ ...state, playback_sync: { revision: 'second' } }, { stale: false });
    await Promise.resolve();
    assert.equal(slot.textContent, 'Scheduled · 1 pending');
    publish(state, { stale: true });
    await Promise.resolve();
    assert.equal(slot.textContent, 'Scheduled · Status stale');
    await select(null);
    assert.equal(slot.textContent, '');
    unmount();
});
