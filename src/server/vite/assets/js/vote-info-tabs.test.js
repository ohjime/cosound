import test from 'node:test';
import assert from 'node:assert/strict';
import { voteInfoTabs } from './vote-info-tabs.js';

function fixture(reduced = false) {
    const timers = new Map(), calls = [];
    let id = 0, time = 0;
    const win = {
        matchMedia: () => ({ matches: reduced }),
        performance: { now: () => time },
        location: { hash: '' },
        setTimeout: (callback, delay) => { timers.set(++id, { callback, delay }); return id; },
        clearTimeout: (id) => timers.delete(id),
        htmx: { trigger: (_, name) => calls.push(name) },
    };
    const tabs = Object.assign(voteInfoTabs('description', '', win), {
        $refs: { voterList: {}, comments: { focus: () => calls.push('focus') } },
        $nextTick: (callback) => callback(),
    });
    return { tabs, calls, advance(delay) {
        time += delay;
        for (const [key, timer] of [...timers]) if (timer.delay === delay) {
            timers.delete(key);
            timer.callback();
        }
    } };
}

test('a rapid tap swaps only to the latest panel and skips unvisited voter fetches', () => {
    const { tabs, calls, advance } = fixture();
    tabs.openTab('comments');
    assert.equal(tabs.active, 'description');
    assert.equal(tabs.panelPhase, 'leaving');
    tabs.openTab('about');
    advance(85);
    assert.equal(tabs.active, 'about');
    assert.equal(tabs.panelPhase, 'shown');
    assert.deepEqual(calls, []);
});

test('a quick first response respects minimum skeleton time; quick refreshes skip it', () => {
    const { tabs, calls, advance } = fixture(true);
    tabs.openTab('comments', true);
    assert.equal(tabs.active, 'comments');
    assert.deepEqual(calls, ['focus', 'refresh-voters']);
    tabs.startVoters();
    assert.equal(tabs.showLoader, true);
    tabs.finishVoters(true);
    assert.equal(tabs.showLoader, true);
    advance(260);
    assert.equal(tabs.showLoader, false);
    tabs.startVoters();
    tabs.finishVoters(true);
    advance(140);
    assert.equal(tabs.showLoader, false);
});

test('a queued refresh keeps the skeleton steady and then reveals any error', () => {
    const { tabs, advance } = fixture();
    tabs.startVoters();
    tabs.finishVoters(true);
    tabs.startVoters();
    advance(260); // stale reveal is cancelled by the queued request
    assert.equal(tabs.showLoader, true);
    tabs.finishVoters(false);
    assert.equal(tabs.showLoader, false);
    assert.equal(tabs.failed, true);

    tabs.startVoters();
    advance(140);
    assert.equal(tabs.showLoader, true);
    tabs.finishVoters(true);
    assert.equal(tabs.showLoader, true);
    advance(260);
    assert.equal(tabs.showLoader, false);
});
