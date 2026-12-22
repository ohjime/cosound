import test from "node:test";
import assert from "node:assert/strict";
import { followNextMix, voteDisplay } from "./vote-display.js";

const layers = [
    { sound_id: 11, sound_title: "Rain", sound_artist: "Artist", sound_gain: 0.35, saved: false },
    { sound_id: 22, sound_title: "Bells", sound_gain: 0, saved: false },
];

test("a sound-only carousel starts at layer one and preserves the venue's gains", () => {
    const display = voteDisplay(layers);
    const original = display.layers.map((layer) => layer.sound_gain);
    assert.equal(display.currentLayer.sound_id, 11);
    display.move(-1);
    assert.equal(display.currentIndex, 0);
    display.move(1);
    assert.equal(display.currentLayer.sound_id, 22);
    display.move(1);
    assert.equal(display.currentIndex, 1);
    assert.deepEqual(display.layers.map((layer) => layer.sound_gain), original);
});

test("layer indicator shade reflects each layer's gain", () => {
    const display = voteDisplay([
        { sound_id: 1, sound_gain: 0 },
        { sound_id: 2, sound_gain: 0.75 },
        { sound_id: 3, sound_gain: 1 },
    ]);
    assert.deepEqual(display.carouselSlides.map((slide) => display.layerIndicatorOpacity(slide)), [0.5, 0.875, 1]);
});

test("swiping the artwork changes the selected layer", () => {
    const display = voteDisplay(layers);
    const carousel = {
        scrollLeft: 295,
        querySelectorAll: () => [{ offsetLeft: 0 }, { offsetLeft: 300 }],
        scrollTo: ({ left }) => { carousel.scrollLeft = left; },
    };
    display.$refs = { carousel };
    display.updateActive();
    assert.equal(display.currentIndex, 1);
    display.move(-1);
    assert.equal(carousel.scrollLeft, 0);
});

test("a delayed like response updates its sound even after moving to another layer", () => {
    const display = voteDisplay(layers);
    display.move(1);
    display.onLayerSaved({ soundId: "11", saved: true });
    assert.equal(display.layers[0].saved, true);
    assert.equal(display.currentLayer.saved, false);
    assert.equal(layers[0].saved, false);
    display.onLayerSaved({ soundId: "99", saved: true });
    assert.equal(display.layers.length, 2);
});

test("saving sends the exact snapshot IDs and gains with the post title", () => {
    const display = voteDisplay(layers);
    display.title = 'Rain & "bells"';
    const payload = JSON.parse(display.savePayload());
    assert.equal(payload.title, display.title);
    assert.deepEqual(JSON.parse(payload.layers), [
        { sound_id: 11, sound_gain: 0.35 },
        { sound_id: 22, sound_gain: 0 },
    ]);
});

test("initialization reads only the card's metadata payload", () => {
    const display = voteDisplay();
    display.$el = {
        dataset: { postTitle: "Venue post", hasVoteAction: "false" },
        querySelector: () => ({ textContent: JSON.stringify(layers) }),
    };
    display.init();
    assert.equal(display.title, "Venue post");
    assert.equal(display.currentLayer.sound_title, "Rain");
});

test("empty and malformed predictions remain safe to render", () => {
    const display = voteDisplay();
    display.$el = { dataset: {}, querySelector: () => ({ textContent: "invalid" }) };
    display.init();
    display.move(1);
    display.updateActive();
    assert.equal(display.currentIndex, 0);
    assert.equal(display.currentLayer, null);
    assert.equal(display.currentSlide, null);
    assert.deepEqual(display.carouselSlides, []);
    assert.equal(display.isEmpty, true);
    assert.equal(display.playerSleeping, false);
    assert.equal(display.isFirst, true);
    assert.equal(display.isLast, true);
    assert.deepEqual(JSON.parse(JSON.parse(display.savePayload()).layers), []);
});

test("the playing card carousel contains only sound layers when voting is available", () => {
    const display = voteDisplay(layers);
    display.pleasant = 1;

    assert.deepEqual(
        display.carouselSlides.map((slide) => slide.kind),
        ["layer", "layer"],
    );
    assert.deepEqual(
        display.carouselSlides.map((slide) => slide.indicatorLabel),
        ["1", "2"],
    );
    assert.equal(display.currentLayer.sound_id, 11);

    display.move(1);
    assert.equal(display.currentLayer.sound_id, 22);
});

test("an awake empty venue has no sound layers in its playing card", () => {
    const display = voteDisplay();

    assert.deepEqual(display.carouselSlides, []);
    assert.equal(display.currentSlide, null);
    display.move(1);
    assert.equal(display.currentSlide, null);
    assert.equal(display.currentLayer, null);
    assert.equal(display.isLast, true);
});

test("sleeping metadata enables activation even when stale layers are present", () => {
    const display = voteDisplay(layers);
    display.$el = {
        dataset: { playerSleeping: "true", hasVoteAction: "true" },
        querySelector: () => ({ textContent: JSON.stringify(layers) }),
    };
    display.init();

    assert.equal(display.playerSleeping, true);
    assert.deepEqual(display.carouselSlides, []);
});

test("activation opens the first real layer immediately and honors an existing cooldown", () => {
    const display = voteDisplay([], true);
    display.handlePlayerActivated({ layers, seconds_left: 17 });
    display.destroy();

    assert.equal(display.playerSleeping, false);
    assert.equal(display.activationError, "");
    assert.deepEqual(display.layers, layers);
    assert.notEqual(display.layers[0], layers[0]);
    assert.equal(display.currentLayer.sound_title, "Rain");
    assert.deepEqual(display.carouselSlides.map(slide => slide.indicatorLabel), ["1", "2"]);
    assert.equal(display.secondsLeft, 17);
    assert.equal(display.requestVote(), false);
});

test("a room that sleeps after rendering an active card keeps its normal carousel when woken", () => {
    const display = voteDisplay(layers);
    const replacement = [{ ...layers[1], sound_id: 33, sound_title: "Wind" }];

    display.handlePlayerActivated({ layers: replacement });

    assert.equal(display.playerSleeping, false);
    assert.deepEqual(
        display.carouselSlides.map((slide) => slide.kind),
        ["layer"],
    );
    assert.equal(display.layers[0].sound_id, 33);
});

test("an unavailable wake on an already-rendered active card reloads into activation UI", () => {
    const display = voteDisplay(layers);
    let reloads = 0;
    display.reloadForActivation = () => { reloads += 1; };

    display.handleActivationUnavailable();

    assert.equal(reloads, 1);
    assert.equal(display.playerSleeping, false);
});

test("a stale vote or post-vote check replaces the live card on pause", () => {
    const display = voteDisplay(layers);
    let reloads = 0;
    display.reloadForActivation = () => { reloads++; return true; };
    display.handleActivationUnavailable({ disabled: true, message: "Voting is paused." });
    assert.equal(reloads, 1);
    assert.equal(display.applyMix({ sleeping: true, wake_disabled: true, layers: [] }), true);
    assert.equal(reloads, 2);
});

test("a paused room waits on the disabled sleep card and reloads once on resume", async t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    globalThis.document = new EventTarget();
    t.after(() => { delete globalThis.document; });
    const display = voteDisplay(layers);
    display.$el = {
        dataset: { layersUrl: "/layers", playerSleeping: "true" },
        querySelector: selector => selector === "[data-wake-disabled]" ? {} : null,
    };
    let reads = 0, reloads = 0;
    t.mock.method(globalThis, "fetch", async () => {
        reads++;
        return Response.json(reads === 1
            ? { sleeping: true, wake_disabled: true, layers: [] }
            : { sleeping: false, layers });
    });
    display.reloadForActivation = () => { reloads++; return true; };
    display.init();
    t.after(() => display.destroy());
    display.setVoteChoice(1);
    assert.equal(display.pleasant, null);
    assert.equal(display.requestVote(), false);
    assert.equal(display.currentLayer, null);
    assert.equal(reads, 0);
    t.mock.timers.tick(5000);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(display.currentLayer, null);
    assert.equal(reloads, 0);
    t.mock.timers.tick(5000);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(reloads, 1);
    t.mock.timers.tick(30000);
    assert.equal(reads, 2);
});

test("unavailable activation stays actionable and shows a calm message", () => {
    const display = voteDisplay([], true);
    display.handleActivationUnavailable({ message: "Add sounds to this room first." });

    assert.equal(display.playerSleeping, true);
    assert.equal(display.activationError, "Add sounds to this room first.");
    display.handleActivationUnavailable();
    assert.equal(display.activationError, "This room has no sounds available yet.");
});

test("anonymous vote authentication errors stay on the vote presentation", () => {
    const display = voteDisplay(layers);
    display.handleVoteAuthUnavailable({ message: "Try that vote again." });

    assert.equal(display.playerSleeping, false);
    assert.equal(display.voteError, "Try that vote again.");
    display.handleVoteSuccess();
    assert.equal(display.voteError, "");
});


test("mix changes preserve the selection on gain edits and select an added sound", () => {
    const display = voteDisplay(layers);
    display.secondsLeft = 25;
    display.select(1);
    assert.equal(display.applyMix({ layers }), false);
    const adjusted = [layers[0], { ...layers[1], sound_gain: 0.5 }];
    assert.equal(display.applyMix({ layers: adjusted }), true);
    assert.equal(display.currentLayer.sound_id, 22);
    assert.equal(display.currentLayer.sound_gain, 0.5);
    assert.equal(display.applyMix({ layers: [...adjusted, { sound_id: 33 }] }), true);
    assert.equal(display.currentLayer.sound_id, 33);
    assert.equal(display.secondsLeft, 25);
    let reloaded = false;
    display.reloadForActivation = () => { reloaded = true; return true; };
    assert.equal(display.applyMix({ sleeping: true, layers: [] }), true);
    assert.equal(reloaded, true);
});

test("voting follows the next mix while visible, retries a failed read, then stops", async t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const doc = Object.assign(new EventTarget(), { hidden: false });
    const display = voteDisplay(layers);
    const flush = () => new Promise(resolve => setImmediate(resolve));
    let calls = 0;
    t.mock.method(globalThis, "fetch", async () => {
        calls++;
        if (calls === 2) throw new Error("offline");
        return Response.json({ layers: calls === 1 ? layers : [{ sound_id: 33 }] });
    });
    const stop = followNextMix("/layers", data => display.applyMix(data), doc);
    t.after(stop);
    await flush();
    assert.equal(calls, 1);
    doc.hidden = true;
    doc.dispatchEvent(new Event("visibilitychange"));
    t.mock.timers.tick(30000);
    assert.equal(calls, 1);
    doc.hidden = false;
    doc.dispatchEvent(new Event("visibilitychange"));
    await flush();
    assert.equal(calls, 2);
    assert.equal(display.currentLayer.sound_id, 11);
    t.mock.timers.tick(10000);
    await flush();
    assert.equal(display.currentLayer.sound_id, 33);
    t.mock.timers.tick(60000);
    doc.dispatchEvent(new Event("visibilitychange"));
    assert.equal(calls, 3);
});

test("leaving the card discards an in-flight mix update", async t => {
    const doc = Object.assign(new EventTarget(), { hidden: false });
    const request = Promise.withResolvers();
    t.mock.method(globalThis, "fetch", () => request.promise);
    let updates = 0;
    const stop = followNextMix("/layers", () => { updates++; }, doc);
    stop();
    request.resolve(Response.json({ layers }));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(updates, 0);
});

test("tag links start neutral and an attempted submission shows a temporary hint", () => {
    for (const choice of ["0", "1"]) {
        const display = voteDisplay();
        display.$el = { dataset: { voteChoice: choice }, querySelector: () => null };
        display.init();
        assert.equal(display.voteTone, "neutral");
        assert.equal(display.hasVoteChoice, false);
        assert.equal(display.requestVote(), false);
        assert.equal(display.showVoteHint, true);
        assert.notEqual(display.voteHintTimer, null);

        display.setVoteChoice(0);
        assert.equal(display.showVoteHint, false);
        assert.equal(display.voteTone, "dislike");
        assert.equal(display.requestVote(), true);
        assert.deepEqual(JSON.parse(display.submissionPayload), { pleasant: 0 });
        display.setVoteChoice(1);
        assert.equal(display.voteTone, "like");
        assert.deepEqual(JSON.parse(display.submissionPayload), { pleasant: 1 });
        display.destroy();
    }
});

test("successful votes and throttled votes use the server cooldown and unlock at expiry", () => {
    const display = voteDisplay(layers);
    display.setVoteChoice(1);
    display.handleVoteSuccess({ seconds_left: 73 });
    assert.equal(display.minutes, 1);
    assert.equal(display.seconds, 13);
    display.setVoteChoice(0);
    assert.equal(display.pleasant, null);
    assert.equal(display.requestVote(), false);

    display.handleThrottle(8);
    assert.equal(display.secondsLeft, 8);
    display.deadline = Date.now() - 10;
    display.tickCooldown();
    assert.equal(display.timer, null);
    display.setVoteChoice(0);
    assert.equal(display.pleasant, 0);
});

test("pending votes lock the selection and unlock for retry if the request fails", () => {
    const display = voteDisplay();
    display.setVoteChoice(1);
    assert.equal(display.requestVote(), true);
    display.beginVoteSubmission();
    assert.equal(display.voteSubmitting, true);
    display.setVoteChoice(0);
    assert.equal(display.pleasant, 1);
    assert.equal(display.requestVote(), false);
    display.finishVoteSubmission(false);
    assert.equal(display.voteSubmitting, false);
    assert.match(display.voteError, /Couldn’t confirm/);
    assert.equal(display.requestVote(), true);
    display.beginVoteSubmission();
    display.finishVoteSubmission(true);
    assert.equal(display.voteError, "");
    assert.equal(display.voteSubmitting, false);
});

test("an open vote card continuously follows manual edits before and after voting", async t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const doc = Object.assign(new EventTarget(), { hidden: false });
    globalThis.document = doc;
    t.after(() => { delete globalThis.document; });
    const display = voteDisplay();
    display.$el = {
        dataset: { layersUrl: "/layers", playerSleeping: "false" },
        querySelector: selector => selector.includes("script") ? { textContent: JSON.stringify(layers) } : null,
    };
    const roomSound = { sound_id: 33, sound_title: "Room sound", sound_gain: 0.5 };
    let reads = 0, current = [...layers, roomSound];
    t.mock.method(globalThis, "fetch", async () => {
        reads++;
        return Response.json({ sleeping: false, layers: current });
    });
    const flush = () => new Promise(resolve => setImmediate(resolve));
    display.init();
    t.after(() => display.destroy());
    display.setVoteChoice(1);
    t.mock.timers.tick(5000);
    await flush();
    assert.equal(reads, 1);
    assert.equal(display.currentLayer.sound_id, 33);
    assert.equal(display.pleasant, 1);
    current = [{ ...layers[0], sound_gain: .8 }, roomSound];
    t.mock.timers.tick(5000);
    await flush();
    assert.equal(reads, 2);
    assert.equal(display.layers.length, 2);
    assert.equal(display.currentLayer.sound_id, 33);
    display.handleVoteSuccess({ seconds_left: 30 });
    await flush();
    current = [{ ...roomSound, sound_title: "Renamed room sound" }];
    t.mock.timers.tick(5000);
    await flush();
    assert.equal(display.currentLayer.sound_title, "Renamed room sound");
    assert.equal(display.secondsLeft, 30);
    doc.hidden = true;
    doc.dispatchEvent(new Event("visibilitychange"));
    const prior = reads;
    t.mock.timers.tick(30000);
    assert.equal(reads, prior);
    display.destroy();
    doc.hidden = false;
    doc.dispatchEvent(new Event("visibilitychange"));
    await flush();
    assert.equal(reads, prior);
});
