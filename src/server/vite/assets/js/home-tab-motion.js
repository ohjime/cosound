// Track each request through the short exit so a rapid later click can cancel a
// response whose network request already finished.
export function installHomeTabMotion(doc = document, win = window, htmx = win.htmx) {
    const pending = new WeakMap();
    const requests = new WeakMap();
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
    const refresh = () => doc.querySelectorAll('[data-home-tabs]').forEach((group) =>
        choose(group, group.querySelector('[data-home-tab]:checked'))
    );
    doc.addEventListener('htmx:load', refresh);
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
        const state = { tab, group, target: detail.target, ready: false };
        pending.set(group, state);
        requests.set(detail.xhr, state);
        tab.checked = true;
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
        if (motion()) state.timer = win.setTimeout(commit, 125);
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
