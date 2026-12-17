import test from 'node:test';
import assert from 'node:assert/strict';
import { loopFields } from './library.js';

test('private card posts only the checked crop, seam and level, including zero', () => {
    assert.deepEqual(loopFields({
        trim_start: 0, trim_end: 40.25, loop_crossfade: 1.2, loudness_target: -20,
        loudness: -24.5, sound_gain: 0.5, second_copy: true, published: true,
    }), {
        trim_start: '0', trim_end: '40.25', loop_crossfade: '1.2',
        loudness_target: '-20', loudness: '-24.5',
    });
    assert.deepEqual(loopFields({ trim_end: null, loudness: NaN, loop_crossfade: 0 }),
        { loop_crossfade: '0' });
});
