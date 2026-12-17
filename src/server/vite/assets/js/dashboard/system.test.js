import assert from 'node:assert/strict';
import test from 'node:test';
import { roomInventory } from './system.js';

test('a grouped speaker has one marker; off and stale are independent', () => {
    const { speakers, markers } = roomInventory({
        tracks: [],
        speakers: [
            { name: 'Front · Ch 1 + Ch 2', channels: [0, 1], online: false, in_use: true, x: 0, y: 0.75 },
            { name: 'Rear · Ch 1', channels: [0], online: true, in_use: false, x: 1, y: 0.25 },
        ],
    });
    assert.equal(speakers[0].presence, 'Stale');
    assert.match(speakers[0].detail, /Group/);
    assert.equal(speakers[1].presence, 'Online');
    assert.match(speakers[1].detail, /Off/);
    assert.equal(markers.length, 1);
    assert.deepEqual(markers[0].labels, ['S1 · Front · Ch 1 + Ch 2']);
    assert.equal(markers[0].x, 0);
    assert.equal(markers[0].y, 0.75);
});

test('layers share a marker at their saved coordinates; speaker drift stays off the map', () => {
    const { tracks, markers } = roomInventory({
        speakers: [],
        tracks: [
            { title: 'Water', x: 0.25, y: 0.5, motion: { end: { x: 1, y: 1 } } },
            { title: 'Wind', x: 0.25, y: 0.5 },
            { title: 'Birds', x: 0.5, y: 0.5, behavior: { mode: 'shuffle' } },
        ],
    });
    assert.equal(markers.length, 1);
    assert.deepEqual(markers[0].labels, ['♪1 · Water', '♪2 · Wind']);
    assert.equal(markers[0].x, 0.25);
    assert.equal(markers[0].y, 0.5);
    assert.equal(tracks[2].position, null);
    assert.equal(tracks[2].detail, 'Speaker drift');
});
