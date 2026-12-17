import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { driftLevels, movePoint, pathDraft, positionAt, simplifyPath, unitPoint } from './system-geometry.js';

const golden = JSON.parse(readFileSync(new URL('./system-golden.json', import.meta.url), 'utf8'));
const a = { x: 0, y: 0 }, b = { x: 1, y: 0 }, c = { x: 1, y: 1 };
const close = (actual, expected) => assert.ok(Math.abs(actual - expected) <= 1e-6, `${actual} != ${expected}`);

for (const { motion, samples } of golden.positions) {
    test(`${motion.mode ?? 'sweep'} matches Python RoomSweep within 1e-6`, () => {
        const track = { x: 0.5, y: 0.5, [motion.mode ? 'behavior' : 'motion']: motion };
        for (const [at, x, y] of samples) {
            const point = positionAt(track, at);
            close(point.x, x);
            close(point.y, y);
        }
    });
}

test('computed drift levels match Python RoomGains, including split channels and wrap-around', async () => {
    const { motion, ids, samples } = golden.drift;
    assert.equal(positionAt({ ...b, behavior: motion }, 101), null);
    for (const [at, ...expected] of samples) {
        const levels = await driftLevels(motion, ids, at);
        assert.equal(levels.length, expected.length);
        levels.forEach((gain, i) => close(gain, expected[i]));
        close(Math.hypot(...levels), 1);
    }
    assert.deepEqual(await driftLevels(motion, [], 101), []);
    assert.deepEqual(await driftLevels(motion, [ids[0]], 101), [1]);
});

test('an authored coordinate is used for stationary and untimed tracks', () => {
    assert.deepEqual(positionAt({ ...a, sound_id: 55 }, 30), a);
    assert.deepEqual(positionAt({ ...b, motion: { start: a, end: c, seconds: 3 } }, 30), b);
});

test('pointer coordinates are normalized, rounded and clamped at map edges', () => {
    const rect = { left: 10, top: 20, width: 300, height: 100 };
    assert.deepEqual(unitPoint(110, 45, rect), { x: 0.333, y: 0.25 });
    assert.deepEqual(unitPoint(5, 130, rect), { x: 0, y: 1 });
    assert.deepEqual(unitPoint(400, 0, rect), b);
});

test('arrows move one percent, shift-arrows ten, and other keys fall through', () => {
    assert.deepEqual(movePoint(a, 'ArrowLeft'), a);
    assert.deepEqual(movePoint(a, 'ArrowRight'), { x: 0.01, y: 0 });
    assert.deepEqual(movePoint(c, 'ArrowUp', true), { x: 1, y: 0.9 });
    assert.deepEqual(movePoint({ x: 1, y: 0.97 }, 'ArrowDown', true), c);
    assert.equal(movePoint(a, 'Enter'), null);
    assert.equal(movePoint(a, 'Escape'), null);
});

test('drawing validates seconds, coordinates and distinct vertices before staging a draft', () => {
    for (const seconds of [0.99, 60.1, NaN, Infinity, '5']) assert.equal(pathDraft([a, b], seconds), null);
    for (const points of [[], [a], [b, b], [a, { x: 1.1, y: 0 }], [c, { x: NaN, y: 0 }]]) {
        assert.equal(pathDraft(points, 1), null);
    }
    assert.deepEqual(pathDraft([a, b, a, b], 1), { mode: 'sweep', path: { start: a, end: b, seconds: 1 } });
    assert.deepEqual(pathDraft([b, c], 60, 'pingpong'), {
        mode: 'pingpong', path: { start: b, end: c, seconds: 60 },
    });
    assert.deepEqual(pathDraft([a, a, b, c, a], 2.5), { mode: 'loop', path: { points: [a, b, c], seconds: 2.5 } });
});

test('preserves up to 24 taps, removes redundant closure and keeps dense freehand corners in order', () => {
    const taps = Array.from({ length: 24 }, (_, i) => ({ x: i / 24, y: 0.25 }));
    assert.deepEqual(simplifyPath(taps), taps);
    const stroke = [
        ...Array.from({ length: 500 }, (_, i) => ({ x: i / 500, y: 0 })),
        ...Array.from({ length: 500 }, (_, i) => ({ x: 1, y: i / 500 })),
        c, a,
    ];
    assert.deepEqual(simplifyPath(stroke), [a, b, c]);
    assert.equal(stroke.length, 1002);
});

test('a complex stroke is bounded, retaining both ends and at least three distinct vertices', () => {
    const stroke = Array.from({ length: 600 }, (_, i) => ({ x: i / 600, y: 0.5 + 0.5 * Math.sin(i / 10) }));
    const { mode, path } = pathDraft(stroke, 3);
    assert.equal(mode, 'loop');
    assert.equal(path.points.length, 24);
    assert.deepEqual(path.points[0], stroke[0]);
    assert.deepEqual(path.points.at(-1), stroke.at(-1));
    const repeated = Array.from({ length: 50 }, (_, i) => i % 2 ? a : b);
    repeated.splice(25, 0, { x: 0.2, y: 0 });
    const distinct = new Set(simplifyPath(repeated).map(({ x }) => x));
    assert.equal(distinct.size, 3);
});
