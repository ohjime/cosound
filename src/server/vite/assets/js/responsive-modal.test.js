import test from 'node:test';
import assert from 'node:assert/strict';
import { showResponsiveModal } from './responsive-modal.js';

function fixture(height, contentHeight, innerHeight = height) {
    const classes = new Set(), styles = new Map(), listeners = {}, viewportListeners = {};
    const box = { scrollHeight: contentHeight, querySelector: () => null };
    const dialog = {
        open: false,
        classList: {
            remove: key => classes.delete(key),
            toggle: (key, on) => on ? classes.add(key) : classes.delete(key),
        },
        querySelector: () => box,
        style: { setProperty: (key, value) => styles.set(key, value) },
        showModal() { this.open = true; this.sheetAtOpen = classes.has('modal-bottom'); },
        addEventListener(name, callback) { this[name] = callback; },
    };
    const win = {
        innerHeight,
        visualViewport: {
            height, offsetTop: 0,
            addEventListener: (name, callback) => { viewportListeners[name] = callback; },
            removeEventListener: (name) => { delete viewportListeners[name]; },
        },
        addEventListener: (name, callback) => { listeners[name] = callback; },
        removeEventListener: (name) => { delete listeners[name]; },
    };
    return { dialog, win, styles, classes, listeners, viewportListeners };
}

test('fits ordinary centered dialogs and picks a bottom sheet before opening when content will not fit', () => {
    for (const [height, content, expected] of [[900, 420, false], [430, 250, false], [430, 400, true], [760, 750, true]]) {
        const { dialog, win } = fixture(height, content);
        showResponsiveModal(dialog, win);
        assert.equal(dialog.sheetAtOpen, expected);
    }
});

test('tracks the visual viewport while open and removes listeners when closed', () => {
    const { dialog, win, styles, classes, listeners, viewportListeners } = fixture(850, 420);
    showResponsiveModal(dialog, win);
    win.visualViewport.height = 380;
    win.visualViewport.offsetTop = 25;
    viewportListeners.resize();
    assert.equal(classes.has('modal-bottom'), true);
    assert.equal(styles.get('--dialog-viewport-height'), '380px');
    assert.equal(styles.get('--dialog-viewport-top'), '25px');
    dialog.close();
    assert.deepEqual(listeners, {});
    assert.deepEqual(viewportListeners, {});
});

test('classifies Help and Profile from their own heights at the same viewport', () => {
    const { dialog, win, classes } = fixture(500, 250);
    const box = dialog.querySelector();
    box.querySelector = () => ({ offsetHeight: 520 });
    showResponsiveModal(dialog, win);
    assert.equal(classes.has('profile-sheet'), true);
    assert.equal(classes.has('modal-bottom'), false);
});
