const {test} = require("node:test");
const assert = require("node:assert/strict");
const {estimate, RATE} = require("../../src/server/src/core/static/core/js/speaker_calibration.js");

function fixture(delays, missing = -1) {
    let cursor = 0;
    const samples = new Float32Array(8 * RATE);
    const plan = [];
    for (const [pair, gap] of [800, 1100, 800, 1100].entries()) {
        for (const [receiver, ms] of [[pair % 2, cursor], [1 - pair % 2, cursor + gap]]) {
            plan.push({receiver, when_ms: ms});
            if (plan.length - 1 === missing) continue;
            const from = Math.round((900 + ms + (receiver ? delays[pair] : 0)) * RATE / 1000);
            const n = Math.round(.065 * RATE);
            for (let i = 0; i < n; i++) {
                const t = i / RATE;
                samples[from + i] = .08 * Math.sin(2 * Math.PI * (800 * t + 800 / .065 * t * t))
                    * (.5 - .5 * Math.cos(2 * Math.PI * i / (n - 1)));
            }
        }
        cursor += gap + 500;
    }
    return [samples, plan];
}

test("recovers a signed delay from both playback orders", () => {
    assert.ok(Math.abs(estimate(...fixture([23, 23, 23, 23])).delta - 23) < 1);
    assert.ok(Math.abs(estimate(...fixture([-31, -31, -31, -31])).delta + 31) < 1);
});

test("rejects unstable delay and missing chirps", () => {
    assert.throws(() => estimate(...fixture([23, 45, 23, 45])), /consistent/);
    assert.throws(() => estimate(...fixture([23, 23, 23, 23], 4)), /heard/);
});

test("extracts five chirps in one stop of a longer phone recording", () => {
    const {walkArrivals} = require("../../src/server/src/core/static/core/js/speaker_calibration.js");
    const gaps = [0, 480, 1100, 1600, 2300];
    const samples = new Float32Array(24 * RATE);
    for (const gap of gaps) {
        const from = (12240 + gap) * RATE / 1000;
        const n = Math.round(.065 * RATE);
        for (let i = 0; i < n; i++) {
            const t = i / RATE;
            samples[from + i] = .5 * Math.sin(2 * Math.PI * (800 * t + 800 / .065 * t * t))
                * (.5 - .5 * Math.cos(2 * Math.PI * i / (n - 1)));
        }
    }
    const arrivals = walkArrivals(samples, 9500, gaps);
    for (const [i, gap] of gaps.entries()) assert.ok(Math.abs(arrivals[i] - (12240 + gap)) < 1);
    const last = 14540 * RATE / 1000;
    const tone = samples.slice(last, last + 520);
    // Replace the true last chirp with a chirp-like sound 168 ms late.
    samples.fill(0, last, last + 520);
    samples.set(tone, last + 168 * RATE / 1000);
    assert.equal(walkArrivals(samples, 9500, gaps).at(-1), null);
    samples.fill(0, 12240 * RATE / 1000, 12310 * RATE / 1000);
    assert.throws(() => walkArrivals(samples, 9500, gaps), /heard/);
});

test("uses real sample frame indices across stops and rejects capture gaps", () => {
    const {capturedArrivals} = require("../../src/server/src/core/static/core/js/speaker_calibration.js");
    const gaps = [0, 480, 1100, 1600, 2300];
    const nativeRate = 48000;
    const origin = 100352;
    const signature = Array.from({length: Math.round(.065 * nativeRate)}, (_, i) => {
        const t = i / nativeRate;
        return .4 * Math.sin(2 * Math.PI * (800 * t + 800 / .065 * t * t))
            * (.5 - .5 * Math.cos(2 * Math.PI * i / (Math.round(.065 * nativeRate) - 1)));
    });
    for (const [frame, lag] of [[origin + 70000, 12], [origin + 900000, 47]]) {
        const raw = new Float32Array(5 * nativeRate);
        for (const gap of gaps) raw.set(signature, (990 + lag + gap) * nativeRate / 1000);
        const chunks = [];
        for (let i = 0; i < raw.length; i += 4096) chunks.push({frame: frame + i, samples: raw.subarray(i, i + 4096)});
        const arrivals = capturedArrivals(chunks, nativeRate, origin, gaps);
        assert.ok(Math.abs(arrivals[0] - (frame - origin) * 1000 / nativeRate - 990 - lag) < .4);
        chunks[2].frame += 128;
        assert.throws(() => capturedArrivals(chunks, nativeRate, origin, gaps), /paused/);
    }
});
