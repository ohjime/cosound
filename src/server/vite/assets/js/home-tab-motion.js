// Track each request through the short exit so a rapid later click can cancel a
// response whose network request already finished.
export function installHomeTabMotion(doc = document, win = window, htmx = win.htmx) {
    const pending = new WeakMap();
    const requests = new WeakMap();
    const observers = new WeakMap();
    const fadeDuration = 150; // Home exit, including time for a slow loader to fade
    const slowDelay = 2000;
    const motion = () => !win.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const announce = (group, message, error = false) => {
        const status = group.parentElement.querySelector('[data-home-tab-status]');
        if (!status) return;
        status.textContent = message;
        status.classList.toggle('sr-only', !error);
        const recovery = group.parentElement.querySelector('[data-tab-recovery]');
        if (recovery) recovery.hidden = !error;
    };
    const reportFailure = (group, tab, xhr, redirected) => {
        const recovery = group.parentElement.querySelector('[data-tab-recovery]');
        if (!recovery) return announce(group, 'Could not load that tab. Try again.', true);
        const name = tab.getAttribute('aria-label');
        const gated = redirected || [401, 403, 404].includes(xhr.status);
        let message = `${name} didn’t respond. Check your connection.`;
        if (gated) message = `Check your sign-in to open ${name}.`;
        else if (xhr.status === 429) message = 'Too many requests. Wait a moment before trying again.';
        else if (xhr.status >= 400) message = `${name} is unavailable (HTTP ${xhr.status}).`;
        else if (xhr.status) message = `The server didn’t return the ${name} panel.`;
        announce(group, message, true);
        const open = recovery.querySelector('[data-tab-open]');
        open.href = gated ? open.dataset.playerUrl : tab.getAttribute('hx-get');
        open.textContent = gated ? 'Open player sign-in' : `Open ${name} as a page`;
        recovery.querySelector('[data-tab-retry]').onclick = () => {
            tab.focus();
            tab.click();
        };
    };
    const choose = (group, tab) => {
        if (!tab) return;
        const center = tab.offsetLeft + tab.offsetWidth / 2;
        group.style.setProperty('--home-tab-marker-x', `${center}px`);
        group.setAttribute('data-home-tab-marked', '');
    };
    const loadedTab = group => group.querySelector(`#home-tab-${group.dataset.homeTabLoaded}`);
    const align = group => {
        if (!group.hasAttribute('data-dashboard-tabs')) return choose(group, group.querySelector('[data-home-tab]:checked'));
        // History restoration can check a different radio from the panel on
        // screen. Prefer the request in flight, then the panel we actually have.
        const tab = pending.get(group)?.tab ?? loadedTab(group);
        if (tab && !tab.checked) tab.checked = true;
        choose(group, tab);
    };
    const refresh = () => doc.querySelectorAll('[data-home-tabs]').forEach((group) => {
        align(group);
        if (!win.ResizeObserver || observers.has(group)) return;
        // Initial fonts and DaisyUI's checked styling can resize individual tabs
        // without changing the overall bar width.
        const observer = new win.ResizeObserver(() => align(group));
        observer.observe(group);
        group.querySelectorAll('[data-home-tab]').forEach((tab) => observer.observe(tab));
        observers.set(group, observer);
    });
    doc.addEventListener('DOMContentLoaded', refresh, { once: true });
    doc.addEventListener('htmx:load', refresh);
    doc.addEventListener('htmx:beforeCleanupElement', ({ detail }) => {
        observers.get(detail.elt)?.disconnect();
        observers.delete(detail.elt);
    });
    win.addEventListener('resize', refresh);
    win.addEventListener('pageshow', refresh);
    doc.fonts?.ready.then(refresh);
    const current = (state) => pending.get(state.group) === state && state.target.isConnected;
    const setPhase = (state, phase) => {
        state.target.dataset.homeTabPhase = phase;
        state.group.dataset.homeTabPhase = phase;
    };
    const finish = (state) => {
        setPhase(state, 'entering');
        state.target.removeAttribute('aria-busy');
        state.target.inert = false;
        delete state.group.dataset.homeTabPhase;
        pending.delete(state.group);
    };
    // Fetch and fade the current panel in parallel. Only slow requests
    // have a second exit, for the loader. A later press can cancel either.
    const afterExit = (state, callback) => {
        state.ready = true;
        win.clearTimeout(state.timer);
        const now = win.performance.now();
        if (state.target.dataset.homeTabPhase === 'waiting') state.exitAt = now + fadeDuration;
        setPhase(state, 'leaving');
        const commit = () => { if (current(state)) callback(); };
        if (motion() && state.exitAt > now) state.timer = win.setTimeout(commit, state.exitAt - now);
        else commit();
    };
    const restore = (state, failed = false) => {
        const { group, tab, xhr, redirected } = state;
        const loaded = loadedTab(group);
        if (loaded) {
            state.tab = loaded;
            loaded.checked = true;
            choose(group, loaded);
        }
        afterExit(state, () => {
            finish(state);
            if (failed) reportFailure(group, tab, xhr, redirected);
            else announce(group, `${loaded.getAttribute('aria-label')} loaded`);
        });
    };
    // htmx:confirm runs before hx-sync aborts the old request. Retire that
    // request first, so its synchronous afterRequest cannot restore the old
    // radio or announce a load failure in the middle of a new selection.
    doc.addEventListener('htmx:confirm', event => {
        const tab = event.detail.elt;
        const group = tab?.closest?.('[data-dashboard-tabs]');
        if (!group || !tab.matches('[data-home-tab]')) return;
        const prior = pending.get(group);
        if (prior?.tab === tab) {
            event.preventDefault(); // A radio press can emit both click and change.
            return;
        }
        if (tab !== loadedTab(group)) {
            if (prior) {
                win.clearTimeout(prior.timer);
                pending.delete(group);
            }
            return;
        }
        // Returning to the visible panel cancels the switch in place. Do not
        // replace the card, its fader draft or a library upload with a refetch.
        event.preventDefault();
        if (prior) {
            restore(prior);
            prior.xhr.abort();
        }
        align(group);
    });
    doc.addEventListener('htmx:beforeRequest', ({ detail }) => {
        const tab = detail.elt;
        const group = tab?.closest?.('[data-home-tabs]');
        if (!group || !tab.matches('[data-home-tab]') || detail.target?.id !== 'tab_content') return;
        const prior = pending.get(group);
        if (prior) win.clearTimeout(prior.timer);
        const state = {
            tab, group, xhr: detail.xhr, target: detail.target, ready: false,
            dashboard: group.hasAttribute('data-dashboard-tabs'), exitAt: win.performance.now() + fadeDuration,
        };
        pending.set(group, state);
        requests.set(detail.xhr, state);
        tab.checked = true;
        group.setAttribute('data-home-tab-interacted', '');
        choose(group, tab);
        setPhase(state, 'loading');
        state.target.setAttribute('aria-busy', 'true');
        state.target.inert = true;
        announce(group, `Loading ${tab.getAttribute('aria-label')}`);
        if (state.dashboard) {
            state.timer = win.setTimeout(() => {
                if (current(state) && !state.ready) setPhase(state, 'waiting');
            }, slowDelay);
        }
    });
    // Do not let an HTMX redirect discard a mounted editor or upload. The
    // manager can open the canonical player page to sign in again.
    doc.addEventListener('htmx:beforeOnLoad', event => {
        const { xhr } = event.detail;
        const state = requests.get(xhr);
        if (!state?.dashboard) return;
        // django-htmx's error-page handler replaces the entire document
        // in debug mode. Tab errors have their own recovery UI and must
        // never replace an editor, even after the session expires.
        if (xhr.status >= 400) {
            event.stopImmediatePropagation();
            event.preventDefault();
            return;
        }
        if (!current(state)) return event.preventDefault();
        if (['HX-Redirect', 'HX-Location', 'HX-Refresh'].some(name => xhr.getResponseHeader(name))) {
            state.redirected = true;
            event.preventDefault();
        }
    }, { capture: true });
    doc.addEventListener('htmx:beforeSwap', ({ detail }) => {
        const state = requests.get(detail.xhr);
        if (!state) return;
        const allowed = detail.shouldSwap && !detail.isError && detail.target === state.target;
        detail.shouldSwap = false;
        if (!allowed || !current(state) || state.ready) return;
        const name = state.tab.id.replace('home-tab-', '');
        // A login page or a full document can arrive as HTTP 200. Only
        // dashboard/panel.html for the requested tab may replace a draft.
        if (state.dashboard) {
            const panel = /^\s*<div\b[^>]*\sdata-dashboard-tab\s*=\s*["'](\w+)["']/i.exec(detail.serverResponse);
            if (panel?.[1] !== name) return;
        }
        afterExit(state, () => {
            htmx.swap(state.target, detail.serverResponse, { swapStyle: 'innerHTML' }, {
                contextElement: state.tab,
                eventInfo: detail,
            });
            state.group.dataset.homeTabLoaded = name;
            finish(state);
            announce(state.group, `${state.tab.getAttribute('aria-label')} loaded`);
        });
    });
    doc.addEventListener('htmx:afterRequest', ({ detail }) => {
        const state = requests.get(detail.xhr);
        if (state && current(state) && !state.ready) restore(state, true);
    });
}
