import test from 'node:test';
import assert from 'node:assert/strict';
import { setImmediate as settle } from 'node:timers/promises';
import { algorithmSwitch, playingCommands } from './playing.js';

const initial = {
    player: { control_mode: 'algorithm', control_hold_until: null },
    playback_sync: { revision: 'first' },
};
const acknowledged = { revision: 'second', control_mode: 'operator', control_hold_until: null };

function switchFixture() {
    const spinner = {}, actions = {};
    const mode = {
        ownerDocument: { createElement: tag => ({ tag }) },
        replaceChildren(start, time, end) {
            this.time = time;
            this.textContent = start + time.textContent + end;
        },
    };
    const button = Object.assign(new EventTarget(), {
        querySelector: () => spinner,
        setAttribute(key, value) { this[key] = value; },
    });
    const elements = {
        '[data-action="algorithm"]': button, '[data-control-mode]': mode, '[data-hold-actions]': actions,
    };
    const update = algorithmSwitch({ querySelector: key => elements[key] });
    return { update, button, mode, actions, spinner };
}

test('the switch follows live control changes even if the mix revision never changes', () => {
    const { update, button, mode, actions, spinner } = switchFixture();
    const on = { ...initial.player, algorithm_enabled: true };
    const off = { control_mode: 'operator', control_hold_until: null, algorithm_enabled: false };
    update(on, false);
    assert.equal(button['aria-checked'], 'true');
    assert.equal(mode.textContent, 'Algorithm on · listeners steer the mix');
    assert.equal(actions.hidden, true);
    update(on, true);
    assert.equal(button['aria-busy'], 'true');
    assert.equal(spinner.hidden, false);
    assert.equal(button['aria-checked'], 'true');
    update(off, false);
    assert.equal(button['aria-checked'], 'false');
    assert.equal(button['aria-busy'], 'false');
    assert.equal(spinner.hidden, true);
    assert.equal(mode.textContent, 'Algorithm off · you control the mix');
    assert.equal(actions.hidden, true);
    for (const until of ['2026-12-17T23:59:00Z', '2026-12-18T01:59:00Z']) {
        update({ ...off, algorithm_enabled: true, control_hold_until: until }, false);
        assert.equal(button['aria-checked'], 'true');
        assert.equal(actions.hidden, false);
        assert.equal(mode.time.tag, 'time');
        assert.equal(mode.time.dateTime, until);
        const local = new Date(until).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
        assert.equal(mode.textContent, `You're in control until ${local} · then the algorithm resumes`);
    }
    update(on, false);
    assert.equal(mode.textContent, 'Algorithm on · listeners steer the mix');
    assert.equal(actions.hidden, true);
});

test('the native switch accepts Space and Enter once per press without intercepting Tab', () => {
    const { button } = switchFixture();
    function allowed(key, repeat) {
        const event = Object.assign(new Event('keydown', { cancelable: true }), { key, repeat });
        return button.dispatchEvent(event);
    }
    for (const key of [' ', 'Enter']) {
        assert.equal(allowed(key, false), true);
        assert.equal(allowed(key, true), false);
    }
    assert.equal(allowed('Tab', true), true);
});

function fixture(t) {
    t.mock.timers.enable({ apis: ['setTimeout'] });
    const requests = [], messages = [], conflicts = [];
    const refresh = t.mock.fn();
    const commands = playingCommands({
        post: (url, body) => new Promise(resolve => {
            requests.push({
                url, body,
                async answer(status = 200, result = { expected: acknowledged }) {
                    resolve({ status, ok: status === 200, json: async () => result });
                    await settle();
                },
            });
        }),
        refresh,
        report: (...message) => messages.push(message),
        conflict: snapshot => conflicts.push(snapshot),
        changed() {},
    });
    t.after(() => commands.dispose());
    return {
        requests, messages, conflicts, refresh, commands,
        tick: ms => t.mock.timers.tick(ms),
        drag: (gain, state = initial) => commands.gain(state, '/gain/', 42, gain),
    };
}

test('gain inputs debounce on the trailing edge and release flushes once', async t => {
    const { commands, requests, tick, drag } = fixture(t);
    drag(.1);
    tick(200);
    drag(.58);
    tick(249);
    assert.equal(requests.length, 0);
    assert.equal(commands.draft(42), .58);
    tick(1);
    assert.equal(requests.length, 1);
    assert.deepEqual(requests[0].body, {
        expected: { revision: 'first', ...initial.player },
        sound_id: 42, gain: .58,
    });
    commands.flush();
    await requests[0].answer();
    assert.equal(commands.busy, false);
    drag(0);
    commands.flush();
    assert.equal(requests.length, 2);
    assert.equal(requests[1].body.gain, 0);
    await requests[1].answer();
    tick(500);
    assert.equal(requests.length, 2);
});

test('the original precondition survives live updates and only our own success advances it', async t => {
    const { commands, requests, tick, drag } = fixture(t);
    const concurrent = {
        player: { control_mode: 'operator', control_hold_until: '2026-12-12T09:10:00Z' },
        playback_sync: { revision: 'concurrent' },
    };
    drag(.2);
    drag(.3, concurrent);
    tick(250);
    assert.deepEqual(requests[0].body.expected, { revision: 'first', ...initial.player });
    drag(.4, concurrent);
    drag(.5, concurrent);
    commands.flush();
    assert.equal(requests.length, 1);
    assert.equal(commands.draft(42), .5);
    await requests[0].answer();
    assert.deepEqual(requests[1].body, { expected: acknowledged, sound_id: 42, gain: .5 });
    await requests[1].answer();
    assert.equal(commands.draft(42), undefined);
});

test('409 reconciles the fresh snapshot and discards queued changes without retry', async t => {
    const { commands, requests, messages, conflicts, refresh, tick, drag } = fixture(t);
    drag(.3);
    commands.flush();
    drag(.4);
    commands.gain(initial, '/gain/', 7, 1);
    const state = { mix: [{ sound_id: 42, gain: .1 }] };
    await requests[0].answer(409, { state });
    tick(500);
    assert.deepEqual(conflicts, [state]);
    assert.match(messages.at(-1)[0], /changed/);
    assert.equal(messages.at(-1)[1], true);
    assert.equal(refresh.mock.callCount(), 1);
    assert.equal(requests.length, 1);
    assert.equal(commands.busy, false);
    assert.equal(commands.draft(42), undefined);
    assert.equal(commands.draft(7), undefined);
});

test('a discrete command excludes concurrent edits and includes the exact hold', async t => {
    const { commands, requests, tick, drag } = fixture(t);
    const player = { control_mode: 'operator', control_hold_until: '2026-12-17T11:00:00.039Z' };
    commands.run({ ...initial, player }, '/stop/', {}, 'Scheduled');
    commands.run(initial, '/add/', { sound_id: 3 }, 'Scheduled');
    drag(.3);
    tick(300);
    assert.equal(requests.length, 1);
    assert.deepEqual(requests[0].body, { expected: { revision: 'first', ...player } });
    await requests[0].answer(400, { error: 'Nothing scheduled.' });
    assert.equal(commands.busy, false);
});

test('tab cleanup cancels an unsent slider write', t => {
    const { commands, requests, drag, tick } = fixture(t);
    drag(.76);
    commands.dispose();
    tick(500);
    assert.equal(requests.length, 0);
});

test('a conflict midway through a pointer drag blocks remaining inputs until release', async t => {
    const { commands, requests, tick, drag } = fixture(t);
    commands.beginDrag(initial);
    drag(.25);
    tick(250);
    await requests[0].answer(409, { state: initial });
    drag(.4);
    tick(500);
    commands.endDrag();
    assert.equal(requests.length, 1);
    assert.equal(commands.busy, false);
    commands.beginDrag(initial);
    drag(.7);
    commands.endDrag();
    assert.equal(requests.length, 2);
    assert.equal(requests[1].body.gain, .7);
    await requests[1].answer();
});

test('a room volume step sends one gains command and excludes a second write until refresh', async t => {
    const { commands, requests, refresh, drag } = fixture(t);
    const gains = { 12: .35, 42: 0 };
    const { promise, resolve } = Promise.withResolvers();
    refresh.mock.mockImplementation(() => promise);
    const sending = commands.run(initial, '/gains/', { gains }, 'Scheduled volume decrease.');
    await requests[0].answer();
    assert.equal(commands.busy, true);
    drag(.7);
    commands.run(initial, '/gains/', { gains }, 'Scheduled mute.');
    assert.equal(requests.length, 1);
    assert.deepEqual(requests[0].body, { expected: { revision: 'first', ...initial.player }, gains });
    resolve();
    await sending;
    assert.equal(commands.busy, false);
});
