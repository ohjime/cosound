import test from 'node:test';
import assert from 'node:assert/strict';
import { installVoteNavigation } from './vote-navigation.js';

function fixture({ failing = false, reduceMotion = false } = {}) {
    const classes = new Set(), callbacks = {}, swaps = [], visits = [], history = [];
    const overlay = {}, stage = { setAttribute() {}, removeAttribute() {}, querySelector() { return null; } };
    const status = { hidden: true, classList: {add() {}, remove() {}} }, buttons = [{}, {}, {}];
    const header = { querySelector: (selector) => selector === "[data-core-logo-overlay]" ? overlay : null, querySelectorAll: () => buttons };
    const help = { remove() { help.removed = true; } };
    const link = { href: '/?tab=about', dataset: { voteNavigation: '/app/initial/?tab=about' } };
    const doc = {
        documentElement: { classList: { add: key => classes.add(key), remove: key => classes.delete(key) } },
        addEventListener: (name, handler) => { callbacks[name] = handler; },
        querySelector: (selector) => ({
            '#vote-header': header, '[data-vote-stage]': stage,
            '[data-vote-navigation-status]': status, '#vote-help': help,
        }[selector]),
    };
    const win = {
        htmx: { swap: (target, html, options) => swaps.push([target, html, options.swapStyle]) },
        addEventListener: doc.addEventListener,
        matchMedia: () => ({ matches: reduceMotion }),
        setTimeout: (handler, delay) => { if (delay !== 220) handler(); },
        clearTimeout() {},
        fetch: async (url, options) => {
            assert.equal(url, link.dataset.voteNavigation);
            assert.equal(options.headers['HX-Request'], 'true');
            return { ok: !failing, text: async () => 'fragment' };
        },
        AbortSignal,
        DOMParser: class { parseFromString() {
            return { querySelector: (selector) => ({
                '[data-home-intro]': { dataset: { homeIntro: 'motion-safe:motion-preset-expand' } },
                '[data-home-stage]': { outerHTML: '<main>About</main>' },
                '#core-header [data-core-logo-overlay]': { innerHTML: '<button>Avatar</button>', querySelector: () => null },
            }[selector]) };
        } },
        location: { href: '/vote/', reload: () => visits.push('reload'), assign: href => visits.push(href) },
        history: { pushState: (state, title, href) => { history.push(href); win.location.href = href; } },
        scrollTo() {},
    };
    installVoteNavigation(doc, win);
    return {
        classes, visits, swaps, history, header, stage, overlay, buttons, help,
        async click(overrides = {}) {
            let prevented = false;
            await callbacks.click({
                button: 0,
                target: { closest: () => link },
                preventDefault: () => { prevented = true; },
                ...overrides,
            });
            return prevented;
        },
        back: () => callbacks.popstate(),
    };
}

test('Home swaps only the controls, overlay and stage, then sets native history', async () => {
    const view = fixture();
    assert.equal(await view.click(), true);
    assert.deepEqual(view.history, ['/?tab=about']);
    assert.deepEqual(view.swaps, [
        ...view.buttons.map(button => [button, '', 'delete']),
        [view.overlay, '<button>Avatar</button>', 'innerHTML'],
        [view.stage, '<main>About</main>', 'innerHTML'],
    ]);
    assert.equal(view.header.id, 'core-header');
    assert.equal(view.help.removed, true);
    assert.equal(view.classes.has('vote-leaving'), false);
    view.back();
    assert.deepEqual(view.visits, ['reload']);
});

test('failed partial requests use the original link, and modified clicks stay native', async () => {
    const view = fixture({ failing: true });
    assert.equal(await view.click({ ctrlKey: true }), false);
    assert.equal(await view.click({ metaKey: true }), false);
    assert.equal(await view.click({ button: 1 }), false);
    assert.equal(await view.click(), true);
    assert.deepEqual(view.visits, ['/?tab=about']);
    assert.deepEqual(view.swaps, []);
    assert.equal(view.classes.size, 0);
});

test('reduced motion still keeps the logo mounted', async () => {
    const view = fixture({ reduceMotion: true });
    assert.equal(await view.click(), true);
    assert.deepEqual(view.history, ['/?tab=about']);
    assert.equal(view.header.id, 'core-header');
});
