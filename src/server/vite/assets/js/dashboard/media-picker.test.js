import test from 'node:test';
import assert from 'node:assert/strict';
import { licenseLabel, mediaSearch, mediaUrl } from './media-picker.js';

const endpoint = '/player/7/media/search/';
const result = { id: '23', title: 'River', creator: 'A', license: 'by' };
const success = data => ({ ok: true, json: async () => data });

test('sound search keeps zero, licence and duration limits, with no provider credentials', async () => {
    const data = { results: [result], import_available: false };
    const search = mediaSearch(endpoint, async (url, init) => {
        assert.equal(url, endpoint + '?provider=freesound&q=Rain+%26+wind&license=by&min_duration=0&max_duration=11.5');
        assert.equal(init.mode, 'same-origin');
        assert.equal(init.redirect, 'error');
        assert.equal(init.cache, 'no-store');
        return success(data);
    });
    assert.deepEqual(await search.run('freesound', {
        q: '  Rain & wind ', min_duration: '0', max_duration: '11.5', license: 'by', title: 'draft',
    }), data);
});

test('switching to artwork cancels a pending preview search and drops sound-only filters', async () => {
    let release, soundSignal;
    const search = mediaSearch(endpoint, async (url, init) => {
        if (url.includes('freesound')) {
            soundSignal = init.signal;
            return { ok: true, json: () => new Promise(resolve => { release = resolve; }) };
        }
        assert.equal(url, endpoint + '?provider=openverse&q=River');
        return success({ results: [] });
    });
    const sounds = search.run('freesound', { q: 'River' });
    await Promise.resolve();
    const artwork = search.run('openverse', { q: 'River', min_duration: '10', license: '' });
    assert.ok(soundSignal.aborted);
    release({ results: [result] });
    assert.equal(await sounds, null);
    assert.deepEqual(await artwork, { results: [] });
});

test('closing cancels the request without a late error appearing on the next opening', async () => {
    const search = mediaSearch(endpoint, (_, { signal }) => new Promise((_, reject) => {
        signal.addEventListener('abort', () => reject(signal.reason));
    }));
    const pending = search.run('openverse', { q: 'Sky' });
    search.cancel();
    assert.equal(await pending, null);
});

test('provider errors are visible, invalid responses and network failures point to uploads', async () => {
    const error = 'No search quota left today.';
    const failures = [
        { ok: false, json: async () => ({ error }) },
        success({}),
        { ok: false, json: async () => JSON.parse('offline') },
    ];
    const search = mediaSearch(endpoint, async () => {
        if (failures.length) return failures.shift();
        throw new Error('offline');
    });
    const run = () => search.run('freesound', { q: 'Rain' });
    assert.deepEqual(await run(), { error });
    for (let i = 0; i < 3; i++) assert.match((await run()).error, /upload a file/);
});

test('source links and secure previews accept only ordinary URLs, licences stay readable', () => {
    for (const value of ['javascript:alert(1)', 'data:text/html,invalid', '//example.org/x', 'https://user@example.org/']) {
        assert.equal(mediaUrl(value), null);
    }
    assert.equal(mediaUrl('http://example.org/x', true), null);
    assert.equal(mediaUrl('https://example.org/x', true), 'https://example.org/x');
    assert.equal(mediaUrl('http://example.org/x'), 'http://example.org/x');
    assert.deepEqual(['cc0', 'by', 'by-nc-sa', 'pdm'].map(licenseLabel), ['CC0', 'CC BY', 'CC BY-NC-SA', 'Public domain']);
});

test('previews relayed by the site are same-origin paths', () => {
    const origin = 'http://dashboard.test';
    const path = '/7/library/media-preview/openverse/3d32b0c5-58b3-4e38-b034-cd6c8d674d73/';
    assert.equal(mediaUrl(path, true, origin), origin + path);
    assert.equal(mediaUrl('http://other.test/x', true, origin), null);
    assert.equal(mediaUrl('javascript:alert(1)', true, origin), null);
    assert.equal(mediaUrl('https://user@dashboard.test/x', true, 'https://dashboard.test'), null);
    // Links that leave the site never resolve against it.
    assert.equal(mediaUrl(path, false, origin), null);
});
