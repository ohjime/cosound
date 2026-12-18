import assert from 'node:assert/strict';
import test from 'node:test';
import { createRoomLayersStore } from './room-layers.js';

const rain = { sound_id: 1, title: 'Rain', gain: .6, artwork_url: '/rain.jpg?signature=first' };
const sea = { sound_id: 2, title: 'Sea', gain: .25, published: false };
const wind = { sound_id: 3, title: 'Wind', gain: .75 };

function fixture(mix = [rain, sea, wind]) {
    const calls = [];
    const actions = Object.fromEntries(['gain', 'gains', 'stop', 'resume', 'wake', 'add', 'remove']
        .map(action => [action, (...args) => calls.push([action, ...args])]));
    const store = createRoomLayersStore(actions, { maxLayers: 3 });
    store.sync(mix);
    return { store, calls };
}

test('room layers use the shared card defaults and keep private sounds out of favourites', () => {
    const { store } = fixture([{ ...rain, artist: 'K', tags: 'weather', flavor: 'April', saved: true }, sea]);
    const [first, second] = store.layers;
    assert.equal(store.isRoom, true);
    assert.equal(first.sound_title, 'Rain');
    assert.equal(first.sound_artist, 'K');
    assert.equal(first.tags, 'weather');
    assert.equal(first.flavor, 'April');
    assert.equal(first.saved, true);
    assert.equal(first.gain, 60);
    assert.equal(store.grayscaleFor(first), 40);
    assert.equal(first.isLocal, false);
    assert.equal(second.isLocal, true);
    assert.match(second.artwork_url, /^data:image\/svg\+xml/);
    assert.equal(store.canSave, true);
    assert.deepEqual(store.saveLayers, [{ sound_id: 1, sound_gain: .6 }, { sound_id: 2, sound_gain: .25 }]);
});

test('reordering keeps the same card and fader draft and moves the carousel only when needed', () => {
    const { store } = fixture();
    const current = store.currentLayer;
    const renamed = { ...rain, artwork_url: '/rain.jpg?signature=new', title: 'Drizzle', gain: .35, saved: true };
    assert.equal(store.sync([wind, sea, renamed], { draft: id => id === 1 ? 0 : undefined }), 2);
    assert.equal(store.currentLayer, current);
    assert.equal(store.isLast, true);
    assert.equal(current.gain, 0);
    assert.equal(current.sound_title, 'Drizzle');
    assert.equal(current.saved, true);
    assert.equal(current.artwork_url, rain.artwork_url);
    assert.equal(store.sync([wind, sea, { ...renamed, artwork_url: '/new.jpg' }]), null);
    assert.equal(current.gain, 35);
    assert.equal(current.artwork_url, '/new.jpg');
    assert.equal(store.sync([wind, sea]), 1);
    assert.equal(store.currentLayer.sound_id, 2);
    assert.equal(store.sync([wind, rain]), 1);
    assert.equal(store.currentLayer.sound_id, 1);
    assert.equal(store.sync([]), null);
    assert.equal(store.currentIndex, 0);
    assert.equal(store.sync([sea]), 0);
});

test('mute and unmute each schedule one change and retain the original fader across polls', () => {
    const { store, calls } = fixture();
    store.toggleMute(store.currentLayer);
    store.sync([{ ...rain, gain: 0 }, sea, wind]);
    assert.equal(store.currentLayer.gain, 60);
    assert.equal(store.isSilenced(store.currentLayer), true);
    assert.equal(store.grayscaleFor(store.currentLayer), 100);
    assert.equal(store.saveLayers[0].sound_gain, 0);
    store.toggleMute(store.currentLayer);
    assert.equal(store.isSilenced(store.currentLayer), false);
    assert.deepEqual(calls.map(call => call.slice(0, 2)), [['gains', { 1: 0 }], ['gains', { 1: .6 }]]);
    for (const [, , message] of calls) assert.match(message, /^Scheduled/);
});

test('a fader edit unmutes and sends only that layer to the debounced gain command', () => {
    const { store, calls } = fixture();
    store.toggleMute(store.currentLayer);
    store.setGain(store.currentLayer, 72.8);
    assert.equal(store.currentLayer.mute, false);
    assert.equal(store.currentLayer.gain, 73);
    store.setGain(store.currentLayer, -1);
    store.setGain(store.currentLayer, 101);
    assert.deepEqual(calls.slice(1), [['gain', 1, .73], ['gain', 1, 0], ['gain', 1, 1]]);
});

test('solo and release each use one gains command even after a live refresh', () => {
    const { store, calls } = fixture();
    store.toggleIsolate(store.currentLayer);
    store.sync([rain, { ...sea, gain: 0 }, { ...wind, gain: 0 }]);
    assert.equal(store.currentLayer.isolated, true);
    assert.equal(store.layers[1].mute, true);
    store.toggleIsolate(store.currentLayer);
    assert.equal(store.anyIsolated(), false);
    assert.deepEqual(calls.map(call => call.slice(0, 2)), [
        ['gains', { 1: .6, 2: 0, 3: 0 }], ['gains', { 2: .25, 3: .75 }],
    ]);
    for (const [, , message] of calls) assert.match(message, /^Scheduled/);
});

test('switching solo preserves manual mutes and never submits an empty batch', () => {
    const { store, calls } = fixture();
    store.toggleMute(store.layers[2]);
    store.toggleIsolate(store.layers[0]);
    store.toggleIsolate(store.layers[1]);
    store.toggleIsolate(store.layers[1]);
    assert.equal(store.layers[2].mute, true);
    assert.deepEqual(calls.map(call => call[1]), [{ 3: 0 }, { 1: .6, 2: 0 }, { 1: 0, 2: .25 }, { 1: .6 }]);
    store.sync([sea]);
    store.toggleIsolate(store.currentLayer);
    store.toggleIsolate(store.currentLayer);
    assert.equal(store.anyIsolated(), false);
    for (const [, gains] of calls) assert.ok(Object.keys(gains).length);
});

test('remote gain changes cancel conflicting isolation and removed layers lose their held levels', () => {
    const { store } = fixture();
    store.toggleIsolate(store.currentLayer);
    store.sync([rain, { ...sea, gain: .1 }, { ...wind, gain: 0 }]);
    assert.equal(store.anyIsolated(), false);
    assert.equal(store.layers[1].gain, 10);
    assert.equal(store.layers[1].mute, false);
    store.sync([rain]);
    store.sync([rain, { ...wind, gain: 0 }]);
    assert.equal(store.layers[1].gain, 0);
    assert.equal(store.layers[1].mute, false);
});

test('each master step clamps the batch to room bounds and skips muted layers', () => {
    const { store, calls } = fixture([{ ...rain, gain: .96 }, { ...sea, gain: .03 }, wind]);
    store.toggleMute(store.layers[2]);
    store.masterVolumeUp();
    store.sync([{ ...rain, gain: .96 }, { ...sea, gain: .03 }, { ...wind, gain: 0 }]);
    store.masterVolumeDown();
    assert.deepEqual(calls.slice(1).map(call => call.slice(0, 2)), [
        ['gains', { 1: 1, 2: .13 }], ['gains', { 1: .86, 2: 0 }],
    ]);
});

test('stop and resume follow the room snapshot and preserve the selected layer and mute', () => {
    const { store, calls } = fixture();
    store.currentIndex = 1;
    store.toggleMute(store.currentLayer);
    store.pause();
    assert.equal(store.paused, false);
    const mix = [rain, { ...sea, gain: 0 }, wind];
    const selected = store.currentLayer;
    for (let i = 0; i < 2; i++) store.sync(mix, { paused: true });
    assert.equal(store.isEmpty, false);
    assert.equal(store.currentLayer, selected);
    assert.equal(store.paused, true);
    store.pause();
    store.resume();
    assert.equal(store.sync(mix), null);
    assert.equal(store.paused, false);
    store.toggleMute(store.currentLayer);
    assert.deepEqual(calls.map(call => call.slice(0, 2)), [
        ['gains', { 2: 0 }], ['stop'], ['resume'], ['gains', { 2: .25 }],
    ]);
});

test('plus opens one local slot which survives sync and never contributes a synthetic gain', async () => {
    const { store, calls } = fixture();
    assert.equal(store.isFull, true);
    await store.addBlankLayer();
    store.removeLayer(1);
    assert.equal(store.layers.length, 3);
    store.sync([rain, wind]);
    assert.equal(store.canAddLayer, true);
    const draft = await store.addBlankLayer();
    assert.equal(store.currentLayer, draft);
    assert.equal(store.currentIsDraft, true);
    assert.equal(store.canAddLayer, false);
    assert.equal(store.isFull, false);
    assert.equal(await store.addBlankLayer(), undefined);
    assert.equal(store.sync([rain, wind]), null);
    assert.equal(store.currentLayer, draft);
    assert.deepEqual(calls, [['remove', 2]]);
    store.chooseSound();
    assert.deepEqual(calls.at(-1), ['add']);
    store.toggleIsolate(store.layers[0]);
    assert.deepEqual(calls.at(-1)[1], { 1: .6, 3: 0 });
    store.sync([rain, wind, sea]);
    assert.equal(store.currentLayer.sound_id, 2);
    assert.equal(store.layers.length, 3);
    assert.equal(store.isFull, true);
});

test('status refreshes preserve carousel identity while applying new gains', () => {
    const { store } = fixture();
    const layers = store.layers;
    store.currentIndex = 1;
    assert.equal(store.sync([{ ...rain, gain: .4 }, sea, wind]), null);
    assert.equal(store.layers, layers);
    assert.equal(store.layers[0].gain, 40);
    assert.equal(store.currentIndex, 1);
    assert.equal(store.sync([sea, rain, wind]), 0);
    assert.notEqual(store.layers, layers);
});

test('the card transport pauses an active room, resumes a paused mix, and wakes an empty room', () => {
    const { store, calls } = fixture();
    assert.equal(store.transportLabel, 'Pause this Cosound');
    store.togglePlayback();
    store.sync([rain, sea, wind], { paused: true });
    assert.equal(store.transportLabel, 'Resume this Cosound');
    store.togglePlayback();
    store.sync([]);
    assert.equal(store.transportLabel, 'Play this Cosound');
    store.togglePlayback();
    assert.deepEqual(calls, [['stop'], ['resume'], ['wake']]);
});

test('an empty manual card stays local until a committed layer replaces it', () => {
    const calls = [];
    const room = createRoomLayersStore({
        add: () => calls.push('pick'), cancelDraft: () => calls.push('cancel'),
    });
    room.sync([], { blank: true });
    const blank = room.currentLayer;
    assert.equal(room.currentIsDraft, true);
    assert.equal(room.canSave, false);
    assert.deepEqual(room.saveLayers, []);
    room.toggleMute(blank);
    room.setGain(blank, 20);
    room.toggleIsolate(blank);
    room.masterVolumeUp();
    room.sync([], { blank: true });
    assert.equal(room.currentLayer, blank);
    assert.equal(blank.gain, 50);
    room.togglePlayback();
    room.removeLayer(0);
    assert.deepEqual(calls, ['pick', 'cancel']);
    room.sync([rain], { blank: true });
    assert.equal(room.currentLayer.sound_id, 1);
    assert.equal(room.currentIsDraft, false);
    assert.equal(room.canSave, true);
});
