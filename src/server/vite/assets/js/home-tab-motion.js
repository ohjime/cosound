// Track each request through the short exit so a rapid later click can cancel a
// response whose network request already finished.
export function installHomeTabMotion(doc = document, win = window, htmx = win.htmx) {
    const pending = new WeakMap();
    const requests = new WeakMap();
    const observers = new WeakMap();
    const fadeDuration = 150;
    const motion = () => !win.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const announce = (group, message, error = false) => {
        const status = group.parentElement.querySelector('[data-home-tab-status]');
        if (!status) return;
        status.textContent = message;
        status.classList.toggle('sr-only', !error);
    };
    const choose = (group, tab) => {
        if (!tab) return;
        const center = tab.offsetLeft + tab.offsetWidth / 2;
        group.style.setProperty('--home-tab-marker-x', `${center}px`);
        group.setAttribute('data-home-tab-marked', '');
    };
    const align = (group) => choose(group, group.querySelector('[data-home-tab]:checked'));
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
    doc.fonts?.ready.then(refresh);
    const current = (state) => pending.get(state.group) === state && state.target.isConnected;
    const setPhase = (state, phase) => {
        state.target.dataset.homeTabPhase = phase;
        state.group.dataset.homeTabPhase = phase;
    };
    const finish = (state) => {
        state.target.removeAttribute('aria-busy');
        state.target.inert = false;
        delete state.group.dataset.homeTabPhase;
        pending.delete(state.group);
    };
    doc.addEventListener('htmx:beforeRequest', ({ detail }) => {
        const tab = detail.elt;
        const group = tab?.closest?.('[data-home-tabs]');
        if (!group || !tab.matches('[data-home-tab]') || detail.target?.id !== 'tab_content') return;
        const prior = pending.get(group);
        if (prior) win.clearTimeout(prior.timer);
        const state = { tab, group, target: detail.target, ready: false, started: win.performance.now() };
        pending.set(group, state);
        requests.set(detail.xhr, state);
        tab.checked = true;
        group.setAttribute('data-home-tab-interacted', '');
        choose(group, tab);
        setPhase(state, 'loading');
        state.target.setAttribute('aria-busy', 'true');
        state.target.inert = true;
        announce(group, `Loading ${tab.getAttribute('aria-label')}`);
    });
    doc.addEventListener('htmx:beforeSwap', ({ detail }) => {
        const state = requests.get(detail.xhr);
        if (!state || !detail.shouldSwap || detail.isError || detail.target !== state.target) return;
        detail.shouldSwap = false;
        if (!current(state)) return;
        state.ready = true;
        setPhase(state, 'leaving');
        const commit = () => {
            if (!current(state)) return;
            htmx.swap(state.target, detail.serverResponse, { swapStyle: 'innerHTML' }, {
                contextElement: state.tab,
                eventInfo: detail,
            });
            state.group.dataset.homeTabLoaded = state.tab.id.replace('home-tab-', '');
            setPhase(state, 'entering');
            finish(state);
            announce(state.group, `${state.tab.getAttribute('aria-label')} loaded`);
        };
        const remaining = motion() ? Math.max(0, fadeDuration - (win.performance.now() - state.started)) : 0;
        if (remaining > 0) state.timer = win.setTimeout(commit, remaining);
        else commit();
    });
    doc.addEventListener('htmx:afterRequest', ({ detail }) => {
        const state = requests.get(detail.xhr);
        if (!state || !current(state) || state.ready) return;
        const loaded = state.group.querySelector(`#home-tab-${state.group.dataset.homeTabLoaded}`);
        if (loaded) loaded.checked = true;
        choose(state.group, loaded);
        delete state.target.dataset.homeTabPhase;
        finish(state);
        announce(state.group, 'Could not load that tab. Try again.', true);
    });
}
