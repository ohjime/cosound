import test from 'node:test';
import assert from 'node:assert/strict';
import { setImmediate as flush } from 'node:timers/promises';
import { createDashboardStore } from './store.js';

const snapshot = (version) => ({ player: { id: 3 }, version });

function fixture(t, protocol = 'https:') {
    t.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] });
    const sockets = [], requests = [], events = [];
    const win = {
        location: { href: protocol + '//localhost:8000/dashboard/' },
        WebSocket: class {
            constructor(url) {
                this.url = url;
                sockets.push(this);
            }
            open() { this.onopen(); }
            close() { this.closed = true; this.onclose(); }
            change(version) {
                this.onmessage({ data: JSON.stringify({ type: 'dashboard.changed', version }) });
            }
        },
        fetch(url, options) {
            return new Promise((resolve, reject) => {
                options.signal.addEventListener('abort', () => reject(options.signal.reason));
                requests.push({
                    url, options, reject,
                    async answer(body, ok = true) {
                        resolve({ ok, json: async () => ({ player: { id: 3 }, ...body }) });
                        await flush();
                    },
                });
            });
        },
    };
    const store = createDashboardStore({
        stateUrl: '/state/', socketUrl: '/ws/live/', initialState: snapshot(5),
    }, win);
    const unsubscribe = store.subscribe((state, status) => events.push({ state, ...status }));
    t.after(() => store.stop());
    store.start();
    return {
        store, sockets, requests, events, unsubscribe,
        latest: () => events.at(-1),
        tick: (ms) => t.mock.timers.tick(ms),
    };
}

test('subscribers see the initial snapshot immediately and can detach across tab swaps', async (t) => {
    const { store, sockets, requests, latest, unsubscribe } = fixture(t);
    assert.deepEqual(latest(), { state: snapshot(5), connected: false, stale: false });
    store.start();
    assert.equal(sockets.length, 1);
    assert.equal(sockets[0].url, 'wss://localhost:8000/ws/live/');
    sockets[0].open();
    assert.equal(latest().connected, true);
    assert.equal(requests[0].url, '/state/');
    assert.equal(requests[0].options.cache, 'no-store');
    assert.equal(requests[0].options.mode, 'same-origin');
    assert.equal(requests[0].options.redirect, 'error');
    unsubscribe();
    await requests[0].answer({ version: 6 });
    assert.equal(latest().state.version, 5);
    let mounted;
    store.subscribe((state) => { mounted = state; });
    assert.equal(mounted.version, 6);
});

test('missed versions trigger a full read, reordered or malformed messages are ignored', async (t) => {
    const { sockets: [socket], requests, latest } = fixture(t, 'http:');
    assert.equal(socket.url, 'ws://localhost:8000/ws/live/');
    socket.open();
    await requests[0].answer({ version: 6 });
    socket.onmessage({ data: '{' });
    socket.onmessage({ data: '{"type":"something.else","version":7}' });
    socket.change('7');
    socket.change(6);
    socket.change(4);
    assert.equal(requests.length, 1);
    socket.change(19);
    socket.change(18);
    socket.change(19);
    assert.equal(requests.length, 2);
    await requests[1].answer({ version: 20 });
    assert.equal(latest().state.version, 20);
    socket.change(20);
    assert.equal(requests.length, 2);
});

test('invalidations racing a slow read coalesce and suppress an outdated snapshot', async (t) => {
    const { sockets: [socket], requests, latest } = fixture(t);
    socket.open();
    socket.change(7);
    socket.change(9);
    socket.change(8);
    assert.equal(requests.length, 1);
    await requests[0].answer({ version: 6 });
    assert.equal(latest().state.version, 5);
    assert.equal(requests.length, 2);
    await requests[1].answer({ version: 9 });
    assert.equal(latest().state.version, 9);
    assert.equal(requests.length, 2);
});

test('reconnect backs off, resyncs even without an invalidation and ignores abandoned sockets', async (t) => {
    const { sockets, requests, latest, tick } = fixture(t);
    sockets[0].open();
    await requests[0].answer({ version: 6 });
    sockets[0].close();
    assert.equal(latest().connected, false);
    tick(999);
    assert.equal(sockets.length, 1);
    tick(1);
    sockets[1].close();
    tick(1999);
    assert.equal(sockets.length, 2);
    tick(1);
    sockets[2].open();
    assert.equal(latest().connected, true);
    sockets[0].change(40);
    sockets[1].close();
    await requests[1].answer({ version: 12 });
    assert.equal(latest().state.version, 12);
    assert.equal(requests.length, 2);
    sockets[2].close();
    tick(1000);
    assert.equal(sockets.length, 4);
});

test('a reconnect during an old read always schedules a fresh read', async (t) => {
    const { sockets, requests, latest, tick } = fixture(t);
    sockets[0].open();
    sockets[0].close();
    tick(1000);
    sockets[1].open();
    await requests[0].answer({ version: 6 });
    await requests[1].answer({ version: 7 });
    assert.equal(latest().state.version, 7);
});

test('periodic reads refresh presence, recover missed changes and tolerate a version reset', async (t) => {
    const { sockets: [socket], requests, latest, tick } = fixture(t);
    socket.open();
    await requests[0].answer({ version: 5, online: true });
    tick(30_000);
    await requests[1].answer({ version: 5, online: false });
    assert.equal(latest().state.online, false);
    tick(30_000);
    await requests[2].answer({ version: 12 });
    assert.equal(latest().state.version, 12);
    tick(30_000);
    await requests[3].answer({ version: 1 });
    socket.change(2);
    await requests[4].answer({ version: 2 });
    assert.equal(latest().state.version, 2);
    assert.equal(latest().stale, false);
});

test('timeouts and failed reads mark the last good snapshot stale until reconciliation', async (t) => {
    const { store, sockets: [socket], requests, latest, tick } = fixture(t);
    socket.open();
    tick(10_000);
    await flush();
    assert.equal(requests[0].options.signal.aborted, true);
    assert.equal(latest().stale, true);
    const sync = store.refresh();
    await requests[1].answer({ version: 6 });
    await sync;
    assert.equal(latest().stale, false);
    socket.change(7);
    await requests[2].answer({}, false);
    assert.deepEqual(latest(), { state: snapshot(6), connected: true, stale: true });
    socket.change(8);
    await requests[3].answer({ version: 8 });
    assert.equal(latest().stale, false);
    socket.change(9);
    await requests[4].answer({ version: 'oops' });
    assert.equal(latest().state.version, 8);
    assert.equal(latest().stale, true);
});

test('stop cancels requests, timers and reconnects and supports a clean restart', async (t) => {
    const { store, sockets, requests, latest, events, tick } = fixture(t);
    sockets[0].open();
    sockets[0].change(8);
    store.stop();
    assert.equal(requests[0].options.signal.aborted, true);
    assert.equal(sockets[0].closed, true);
    const count = events.length;
    await flush();
    tick(90_000);
    assert.equal(events.length, count);
    assert.equal(sockets.length, 1);
    assert.equal(requests.length, 1);
    store.start();
    sockets[1].open();
    await requests[1].answer({ version: 10 });
    assert.deepEqual(latest(), { state: snapshot(10), connected: true, stale: false });
});

test('wrong-player responses and older snapshots are rejected, the same event can retry', async (t) => {
    const { sockets: [socket], requests, latest } = fixture(t);
    socket.open();
    await requests[0].answer({ player: { id: 4 }, version: 10 });
    assert.deepEqual(latest(), { state: snapshot(5), connected: true, stale: true });
    socket.change(7);
    await requests[1].answer({ version: 6 });
    assert.deepEqual(latest(), { state: snapshot(5), connected: true, stale: true });
    socket.change(7);
    await requests[2].answer({ version: 7 });
    assert.deepEqual(latest(), { state: snapshot(7), connected: true, stale: false });
});

test('a continuous stream of invalidations cannot hide that updates have stalled', async (t) => {
    const { sockets: [socket], requests, latest, tick } = fixture(t);
    socket.open();
    for (let i = 0; i < 5; i++) {
        tick(9_000);
        socket.change(10 + i);
        await requests[i].answer({ version: 5 });
    }
    assert.deepEqual(latest(), { state: snapshot(5), connected: true, stale: true });
    await requests[5].answer({ version: 15 });
    assert.deepEqual(latest(), { state: snapshot(15), connected: true, stale: false });
});
