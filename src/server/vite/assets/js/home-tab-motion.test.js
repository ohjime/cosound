import test from 'node:test';
import assert from 'node:assert/strict';
import { installHomeTabMotion } from './home-tab-motion.js';

function fixture({ dashboard = true, reduced = false } = {}) {
    const doc = new EventTarget(), win = new EventTarget();
    const swaps = [], timers = new Map();
    const target = { id: 'tab_content', dataset: {}, isConnected: true, setAttribute() {}, removeAttribute() {} };
    const status = { classList: { toggle() {} } };
    const retry = {}, open = { dataset: { playerUrl: '/player/1/' } };
    const recovery = { hidden: true, querySelector: key => key === '[data-tab-open]' ? open : retry };
    let selected, marker, now = 0;
    const group = {
        dataset: { homeTabLoaded: 'playing' },
        parentElement: { querySelector: key => key === '[data-home-tab-status]' ? status : dashboard && recovery },
        style: { setProperty: (_, value) => { marker = value; } },
        hasAttribute: name => name === 'data-dashboard-tabs' && dashboard,
        setAttribute() {},
        querySelector: selector => selector.endsWith(':checked') ? selected : tabs.find(tab => '#' + tab.id === selector),
    };
    const tabs = ['system', 'playing', 'library'].map((name, index) => ({
        id: 'home-tab-' + name, offsetLeft: index * 100, offsetWidth: 100,
        matches: selector => selector === '[data-home-tab]',
        closest: selector => selector === '[data-home-tabs]' || dashboard ? group : null,
        getAttribute: key => key === 'hx-get' ? '/player/1/' + name + '/' : name.toUpperCase(),
        get checked() { return selected === this; },
        set checked(value) { if (value) selected = this; },
    }));
    doc.querySelectorAll = () => [group];
    Object.assign(win, {
        performance: { now: () => now },
        matchMedia: () => ({ matches: reduced }),
        setTimeout: (callback, ms) => { timers.set(callback, now + ms); return callback; },
        clearTimeout: callback => timers.delete(callback),
        htmx: { swap: (_, html) => swaps.push(html) },
    });
    installHomeTabMotion(doc, win);
    const fire = (name, detail) => doc.dispatchEvent(new CustomEvent('htmx:' + name, { detail, cancelable: true }));
    let active;
    return {
        tabs, group, status, target, swaps, timers, recovery, open, retry,
        marker: () => marker,
        advance(ms) {
            const until = now + ms;
            for (const [callback, deadline] of timers) {
                if (deadline > until) continue;
                now = deadline;
                timers.delete(callback);
                callback();
            }
            now = until;
        },
        restore(tab) {
            tab.checked = true;
            win.dispatchEvent(new Event('pageshow'));
        },
        press(tab) {
            tab.checked = true;
            if (!fire('confirm', { elt: tab, target })) return;
            active?.abort(); // hx-sync="...:replace" aborts before beforeRequest
            const xhr = { abort: () => fire('afterRequest', { xhr }) };
            active = xhr;
            fire('beforeRequest', { elt: tab, target, xhr });
            return ({ status = 200, html = panel(tab), redirect } = {}) => {
                if (active === xhr) active = null;
                xhr.status = status;
                xhr.getResponseHeader = name => name === 'HX-Redirect' && redirect;
                if (status && fire('beforeOnLoad', { xhr })) {
                    const response = { xhr, target, shouldSwap: status === 200, serverResponse: html };
                    fire('beforeSwap', response);
                    assert.equal(response.shouldSwap, false);
                }
                fire('afterRequest', { xhr });
            };
        },
    };
}

const panel = tab => '<div class="w-full" data-dashboard-tab="' + tab.id.replace('home-tab-', '') + '"></div>';

test('dashboard restores the displayed tab, deduplicates activations and rejects late responses', () => {
    const view = fixture();
    const [system, playing, library] = view.tabs;
    view.restore(system);
    assert.equal(playing.checked, true);
    assert.equal(view.marker(), '150px');
    const first = view.press(library);
    assert.equal(view.press(library), undefined);
    const last = view.press(system);
    assert.equal(view.status.textContent, 'Loading SYSTEM');
    view.restore(playing);
    assert.equal(system.checked, true);
    last();
    first();
    view.advance(149);
    assert.deepEqual(view.swaps, []);
    assert.equal(view.target.dataset.homeTabPhase, 'leaving');
    view.advance(1);
    assert.deepEqual(view.swaps, [panel(system)]);
    assert.equal(view.marker(), '50px');
    assert.equal(view.target.inert, false);
    assert.equal(view.target.dataset.homeTabPhase, 'entering');
    assert.equal(view.group.dataset.homeTabLoaded, 'system');
    assert.equal(view.timers.size, 0);
});

test('returning to the loaded panel can cancel even a completed response without remounting', () => {
    const view = fixture();
    const [system, playing] = view.tabs;
    for (const completed of [true, false]) {
        const old = view.press(system);
        if (completed) old();
        assert.equal(view.press(playing), undefined);
        if (!completed) old();
        view.advance(2100);
        assert.deepEqual(view.swaps, []);
        assert.equal(view.target.inert, false);
        assert.equal(view.recovery.hidden, true);
        assert.equal(view.status.textContent, 'PLAYING loaded');
    }
});

test('only slow requests show a loader, then wait for its exit before swapping', () => {
    const view = fixture();
    const [system, playing] = view.tabs;
    const fast = view.press(system);
    view.advance(1999);
    assert.equal(view.target.dataset.homeTabPhase, 'loading');
    fast();
    assert.deepEqual(view.swaps, [panel(system)]);
    const slow = view.press(playing);
    view.advance(2000);
    assert.equal(view.target.dataset.homeTabPhase, 'waiting');
    slow();
    view.advance(149);
    assert.equal(view.target.dataset.homeTabPhase, 'leaving');
    assert.equal(view.target.inert, true);
    assert.deepEqual(view.swaps, [panel(system)]);
    view.advance(1);
    assert.deepEqual(view.swaps, [panel(system), panel(playing)]);
    assert.equal(view.target.inert, false);
});

test('a later tab supersedes the loader exit without revealing stale content', () => {
    const view = fixture();
    const [system, , library] = view.tabs;
    const slow = view.press(system);
    view.advance(2000);
    slow();
    view.advance(100);
    view.press(library)();
    view.advance(2000);
    assert.deepEqual(view.swaps, [panel(library)]);
    assert.equal(view.status.textContent, 'LIBRARY loaded');
});

test('failed slow requests restore the original content and offer a working fallback and retry', () => {
    const view = fixture();
    const [system, playing] = view.tabs;
    const first = view.press(system);
    view.advance(2100);
    first({ status: 502 });
    assert.equal(view.target.dataset.homeTabPhase, 'leaving');
    view.advance(150);
    assert.equal(playing.checked, true);
    assert.equal(view.target.inert, false);
    assert.deepEqual(view.swaps, []);
    assert.match(view.status.textContent, /SYSTEM.+502/);
    assert.equal(view.open.href, '/player/1/system/');
    assert.equal(view.recovery.hidden, false);
    system.focus = () => {};
    system.click = () => view.press(system)();
    view.retry.onclick();
    view.advance(150);
    assert.deepEqual(view.swaps, [panel(system)]);
    assert.equal(view.recovery.hidden, true);
});

test('network errors, unexpected documents and lost sign-in preserve the existing tab', () => {
    const view = fixture();
    const [system, playing, library] = view.tabs;
    for (const response of [{ status: 0 }, { html: '<html></html>' }, { html: panel(library) },
        { status: 404 }, { redirect: '/sign-in/' }]) {
        view.press(system)(response);
        view.advance(150);
        assert.deepEqual(view.swaps, []);
        assert.equal(playing.checked, true);
        assert.equal(view.target.inert, false);
        assert.equal(view.recovery.hidden, false);
        assert.equal(view.open.href, response.status === 404 || response.redirect ? '/player/1/' : '/player/1/system/');
    }
});

test('reduced motion removes both exits and still shows slow load feedback', () => {
    const view = fixture({ reduced: true });
    const [system, playing] = view.tabs;
    view.press(system)();
    assert.deepEqual(view.swaps, [panel(system)]);
    const slow = view.press(playing);
    view.advance(2000);
    assert.equal(view.target.dataset.homeTabPhase, 'waiting');
    slow();
    assert.deepEqual(view.swaps, [panel(system), panel(playing)]);
    assert.equal(view.timers.size, 0);
});

test('public Home keeps its timed exit and cancels a superseded swap', () => {
    const view = fixture({ dashboard: false });
    const [first, , last] = view.tabs;
    view.press(first)({ html: 'about' });
    view.press(last)({ html: 'library' });
    assert.deepEqual([...view.timers.values()], [150]);
    view.advance(150);
    assert.deepEqual(view.swaps, ['library']);
});
