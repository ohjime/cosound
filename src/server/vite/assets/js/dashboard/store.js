const POLL_MS = 30_000;
const STALE_MS = 45_000;
const TIMEOUT_MS = 10_000;

/**
 * One store per player shell, shared across HTMX tab swaps. Pass the rendered
 * initialState and Django-reversed stateUrl and socketUrl paths.
 *
 * - subscribe((snapshot, { connected, stale }) => ...) delivers immediately,
 *   then on snapshot or status changes. Treat snapshots as read-only. Call the
 *   returned unsubscribe function when removing a tab.
 * - start() opens the socket. stop() cancels all work, keeping subscriptions
 *   for a subsequent start() (e.g. back/forward cache restoration).
 * - await refresh() to reconcile after a write. A failed request retains the
 *   last snapshot and sets stale. connected describes only the dashboard socket.
 */
export function createDashboardStore({ stateUrl, socketUrl, initialState }, win = window) {
    const url = new URL(socketUrl, win.location.href);
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    const listeners = new Set();
    let state = initialState;
    let running = false, connected = false, stale = false;
    let socket, retryTimer, connectTimer, pollTimer, staleTimer;
    let retryDelay = 1000;
    let active;

    function notify() {
        for (const listener of listeners) listener(state, { connected, stale });
    }

    function markStale() {
        stale = true;
        notify();
    }

    function watchFreshness() {
        clearTimeout(staleTimer);
        staleTimer = setTimeout(markStale, STALE_MS);
    }

    // Serialize requests. If an invalidation or reconnect races an existing
    // fetch, coalesce the burst into one more read after it finishes.
    function refresh(version = 0) {
        if (!running) return;
        if (active) {
            active.again = true;
            active.wanted = version;
            return active.done;
        }
        const request = { controller: new AbortController(), wanted: version };
        active = request;
        request.done = read(request);
        return request.done;
    }

    async function read(request) {
        request.timeout = setTimeout(() => request.controller.abort(), TIMEOUT_MS);
        let next;
        try {
            const response = await win.fetch(stateUrl, {
                cache: 'no-store', mode: 'same-origin', redirect: 'error',
                signal: request.controller.signal,
            });
            if (response.ok) next = await response.json();
        } catch {
            // Network errors, login redirects and malformed JSON all leave
            // the previous snapshot visible until the next reconciliation.
        } finally {
            clearTimeout(request.timeout);
        }
        if (active !== request) return;
        active = null;

        // Polls and reconnects are authoritative even after a version cache
        // reset. Equal versions can still have new presence ages or artwork.
        const current = next?.player?.id === state.player.id
            && Number.isSafeInteger(next.version) && next.version >= request.wanted;
        // An in-flight read may already include every newer version requested.
        // Explicit refreshes (wanted = 0) always require another read.
        if (request.again && (!current || !request.wanted)) return refresh(request.wanted);
        if (!current) return markStale();
        state = next;
        stale = false;
        watchFreshness();
        notify();
    }

    function invalidate(data) {
        let event;
        try {
            event = JSON.parse(data);
        } catch {
            return;
        }
        if (event?.type === 'dashboard.changed' && Number.isSafeInteger(event.version)
            && event.version > Math.max(state.version, active?.wanted ?? 0)) {
            refresh(event.version);
        }
    }

    function reconnect() {
        retryTimer = setTimeout(connect, retryDelay);
        retryDelay = Math.min(30_000, retryDelay * 2);
    }

    function connect() {
        let ws;
        try {
            ws = new win.WebSocket(url.href);
            socket = ws;
        } catch {
            reconnect();
            return;
        }
        connectTimer = setTimeout(() => ws.close(), TIMEOUT_MS);
        ws.onopen = () => {
            if (ws !== socket) return;
            clearTimeout(connectTimer);
            retryDelay = 1000;
            connected = true;
            notify();
            refresh();
        };
        ws.onmessage = ({ data }) => {
            if (ws === socket) invalidate(data);
        };
        ws.onclose = () => {
            if (ws !== socket) return;
            clearTimeout(connectTimer);
            socket = null;
            connected = false;
            reconnect();
            notify();
        };
    }

    return {
        subscribe(listener) {
            listeners.add(listener);
            listener(state, { connected, stale });
            return () => listeners.delete(listener);
        },
        refresh: () => refresh(),
        start() {
            if (running) return;
            running = true;
            watchFreshness();
            // Recover missed invalidations and update the 90 s presence
            // cutoff even when no receiver has sent anything recently.
            pollTimer = setInterval(refresh, POLL_MS);
            connect();
        },
        stop() {
            if (!running) return;
            running = false;
            clearTimeout(retryTimer);
            clearTimeout(connectTimer);
            clearTimeout(staleTimer);
            clearInterval(pollTimer);
            clearTimeout(active?.timeout);
            active?.controller.abort();
            active = null;
            const previous = socket;
            socket = null;
            previous?.close();
            retryDelay = 1000;
            connected = false;
            markStale();
        },
    };
}
