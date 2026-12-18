import test from 'node:test';
import assert from 'node:assert/strict';
import { installHomeTabMotion } from './home-tab-motion.js';

function fixture(dashboard = true) {
    const doc = new EventTarget(), win = new EventTarget();
    const swaps = [], timers = new Map();
    const target = { id: 'tab_content', dataset: {}, isConnected: true, setAttribute() {}, removeAttribute() {} };
    const status = { classList: { toggle() {} } };
    let selected, marker;
    const group = {
        dataset: { homeTabLoaded: 'playing' },
        parentElement: { querySelector: () => status },
        style: { setProperty: (_, value) => { marker = value; } },
        hasAttribute: name => name === 'data-dashboard-tabs' && dashboard,
        setAttribute() {},
        querySelector: selector => selector.endsWith(':checked') ? selected : tabs.find(tab => '#' + tab.id === selector),
    };
    const tabs = ['system', 'playing', 'library'].map((name, index) => ({
        id: 'home-tab-' + name, offsetLeft: index * 100, offsetWidth: 100,
        matches: selector => selector === '[data-home-tab]',
        closest: selector => selector === '[data-home-tabs]' || dashboard ? group : null,
        getAttribute: () => name.toUpperCase(),
        get checked() { return selected === this; },
        set checked(value) { if (value) selected = this; },
    }));
    doc.querySelectorAll = () => [group];
    Object.assign(win, {
        performance: { now: () => 0 },
        matchMedia: () => ({ matches: false }),
        setTimeout: (callback, ms) => { timers.set(callback, ms); return callback; },
        clearTimeout: callback => timers.delete(callback),
        htmx: { swap: (_, html) => swaps.push(html) },
    });
    installHomeTabMotion(doc, win);
    const fire = (name, detail) => doc.dispatchEvent(new CustomEvent('htmx:' + name, { detail, cancelable: true }));
    let active;
    return {
        tabs, group, status, target, swaps, timers,
        marker: () => marker,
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
            return (success = true) => {
                if (active === xhr) active = null;
                const response = { xhr, target, shouldSwap: success, serverResponse: tab.id };
                fire('beforeSwap', response);
                assert.equal(response.shouldSwap, false);
                fire('afterRequest', { xhr });
            };
        },
    };
}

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
    assert.deepEqual(view.swaps, ['home-tab-system']);
    assert.equal(view.marker(), '50px');
    assert.equal(view.target.inert, false);
    assert.equal(view.group.dataset.homeTabLoaded, 'system');
});

test('reselecting the loaded panel cancels navigation, and a failed switch permits retry', () => {
    const view = fixture();
    const [system, playing] = view.tabs;
    const old = view.press(system);
    assert.equal(view.press(playing), undefined);
    old();
    assert.deepEqual(view.swaps, []);
    assert.equal(view.target.inert, false);
    assert.equal(view.target.dataset.homeTabPhase, undefined);
    view.press(system)(false);
    assert.equal(playing.checked, true);
    assert.match(view.status.textContent, /Could not load/);
    view.press(system)();
    assert.deepEqual(view.swaps, ['home-tab-system']);
});

test('public Home keeps its timed exit and cancels a superseded swap', () => {
    const view = fixture(false);
    const [first, , last] = view.tabs;
    view.press(first)();
    view.press(last)();
    assert.deepEqual([...view.timers.values()], [150]);
    for (const callback of view.timers.keys()) callback();
    assert.deepEqual(view.swaps, [last.id]);
});
