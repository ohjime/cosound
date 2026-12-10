import test from 'node:test';
import assert from 'node:assert/strict';
import { installVoteNavigation } from './vote-navigation.js';

function fixture({ reduceMotion = false } = {}) {
    const classes = new Set(), callbacks = {}, visits = [];
    let timer;
    const doc = {
        documentElement: { classList: { add: key => classes.add(key), remove: key => classes.delete(key) } },
        addEventListener: (name, handler) => { callbacks[name] = handler; },
    };
    const win = {
        addEventListener: doc.addEventListener,
        matchMedia: () => ({ matches: reduceMotion }),
        setTimeout: (handler, delay) => { timer = handler; assert.equal(delay, 180); return 1; },
        clearTimeout: () => { timer = undefined; },
        location: { assign: href => visits.push(href) },
    };
    installVoteNavigation(doc, win);
    return {
        classes, visits,
        click(href, overrides = {}) {
            let prevented = false;
            callbacks.click({
                button: 0,
                target: { closest: () => href ? { href } : null },
                preventDefault: () => { prevented = true; },
                ...overrides,
            });
            return prevented;
        },
        advance: () => timer?.(),
        restore: () => callbacks.pageshow(),
    };
}

test('vote navigation shows the loader, follows the original href, and resets on Back', () => {
    const view = fixture();
    assert.equal(view.click('/?tab=library'), true);
    assert.equal(view.click('/'), true);
    assert.equal(view.classes.has('vote-leaving'), true);
    assert.deepEqual(view.visits, []);
    view.advance();
    assert.deepEqual(view.visits, ['/?tab=library']);
    view.restore();
    assert.equal(view.classes.has('vote-leaving'), false);
    assert.equal(view.click('/'), true);
    view.advance();
    assert.deepEqual(view.visits, ['/?tab=library', '/']);
});

test('modified clicks, unrelated links, and reduced motion retain native navigation', () => {
    const view = fixture();
    assert.equal(view.click('/', { ctrlKey: true }), false);
    assert.equal(view.click('/', { metaKey: true }), false);
    assert.equal(view.click('/', { button: 1 }), false);
    assert.equal(view.click(null), false);
    assert.equal(fixture({ reduceMotion: true }).click('/'), false);
    assert.equal(view.classes.size, 0);
});
