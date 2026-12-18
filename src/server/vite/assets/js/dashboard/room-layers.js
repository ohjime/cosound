import { MAX_LAYERS, normalizeUiLayer } from '../soundscape-store.js';

// The PLAYING tab draws the room with the very card Explore uses: the shared
// `c-core-sound-*` components bound to `Alpine.store('soundLayers')`. Here that
// store is a remote control instead of the Web Audio engine. Every control the
// card offers maps to a room command, and nothing plays in the browser.

const STEP = 10;

// A dashboard snapshot layer in the shape the card reads (Cosound.as_layers).
export function toCardLayer(layer) {
    return {
        sound_id: layer.sound_id,
        sound_title: layer.title,
        sound_artist: layer.artist || '',
        artist_url: '',
        artwork_url: layer.artwork_url || '',
        sound_gain: layer.gain,
        flavor: layer.flavor || '',
        tags: layer.tags || '',
        published: layer.published ?? true,
        seamless: true,
        saved: layer.saved ?? false,
        // Hide the shared favourite button for player-only sounds. The
        // operator can still save these in a room mix.
        isLocal: layer.published === false,
        mute: false,
    };
}

const clamp = value => Math.max(0, Math.min(100, Math.round(Number(value) || 0)));

/**
 * actions: gain(id, 0..1) debounced; gains({id: 0..1}, message) one revision;
 * add(); remove(id); stop(); resume(); wake().
 */
export function createRoomLayersStore(actions, { maxLayers = MAX_LAYERS } = {}) {
    // Stop empties the scheduled mix. Keep the selected sound and muted
    // fader levels only while that exact mix can still be resumed.
    let stopped;
    return {
        isRoom: true,
        connect(handlers) { actions = handlers; },
        layers: [],
        currentIndex: 0,
        maxLayers,
        tracksLoading: false,
        loadedCount: 0,
        loadingTotal: 0,
        swappingLayer: false,
        swapLoading: false,
        started: true,
        paused: false,
        loadError: '',
        loadedTitle: '',
        allowAdd: true,
        allowCreate: false,
        canTune: false,

        get currentLayer() {
            return this.layers[this.currentIndex];
        },
        get isFirst() {
            return this.currentIndex === 0;
        },
        get isLast() {
            return this.currentIndex === this.layers.length - 1;
        },
        get isEmpty() {
            return this.layers.length === 0;
        },
        get isFull() {
            return this.layers.length >= this.maxLayers;
        },
        get canAddLayer() {
            return this.allowAdd && !this.isFull;
        },
        get currentIsDraft() {
            return Boolean(this.currentLayer?.isDraft);
        },
        get savableLayers() {
            return this.layers;
        },
        get hasLocalLayers() {
            return false;
        },
        get newSoundBlockedReason() {
            return '';
        },
        get hasNewSounds() {
            return false;
        },
        get canSave() {
            return this.layers.length > 0 && !this.currentIsDraft;
        },
        get saveBlockedReason() {
            return this.layers.length ? '' : "Can't save empty Cosound.";
        },
        get saveLayers() {
            return this.layers.filter(layer => !layer.isDraft).map(layer => ({
                sound_id: layer.sound_id,
                sound_gain: this.isSilenced(layer) ? 0 : layer.gain / 100,
            }));
        },

        anyIsolated() {
            return this.layers.some(layer => layer.isolated);
        },
        isSilenced(layer) {
            if (!layer) return false;
            return layer.mute || (this.anyIsolated() && !layer.isolated);
        },
        grayscaleFor(layer) {
            if (!layer) return 0;
            if (this.isSilenced(layer)) return 100;
            return Math.max(0, Math.min(100, 100 - (layer.gain || 0)));
        },
        clearIsolation() {
            for (const layer of this.layers) {
                layer.isolated = false;
                layer.mutedBySolo = false;
            }
        },

        setGain(layer, value) {
            if (!layer || layer.isDraft) return;
            if (!layer.isolated && this.anyIsolated()) this.clearIsolation();
            layer.gain = clamp(value);
            layer.mute = false;
            actions.gain(layer.sound_id, layer.gain / 100);
        },
        toggleMute(layer) {
            if (!layer || layer.isDraft) return;
            if (layer.mute && !layer.isolated && this.anyIsolated()) this.clearIsolation();
            layer.mute = !layer.mute;
            return actions.gains(
                { [layer.sound_id]: layer.mute ? 0 : layer.gain / 100 },
                layer.mute ? 'Scheduled mute.' : 'Scheduled unmute.',
            );
        },
        toggleIsolate(layer) {
            if (!layer || layer.isDraft) return;
            const gains = {};
            if (layer.isolated) {
                // Restore only the layers this solo silenced. A manual mute
                // made before isolating must stay in place.
                for (const other of this.layers) {
                    if (!other.mutedBySolo) continue;
                    other.mute = false;
                    gains[other.sound_id] = other.gain / 100;
                }
                this.clearIsolation();
                if (Object.keys(gains).length) return actions.gains(gains, 'Scheduled end of solo.');
                return;
            }
            for (const other of this.layers) {
                other.isolated = other.sound_id === layer.sound_id;
                if (other.isolated) {
                    other.mutedBySolo = false;
                    other.mute = false;
                    gains[other.sound_id] = other.gain / 100;
                } else if (!other.mute) {
                    other.mutedBySolo = true;
                    other.mute = true;
                    gains[other.sound_id] = 0;
                }
            }
            return actions.gains(gains, 'Scheduled solo.');
        },
        _shift(delta, message) {
            const gains = {};
            for (const layer of this.layers) {
                if (layer.isDraft || this.isSilenced(layer)) continue;
                layer.gain = clamp(layer.gain + delta);
                gains[layer.sound_id] = layer.gain / 100;
            }
            if (Object.keys(gains).length) return actions.gains(gains, message);
        },
        masterVolumeUp() {
            return this._shift(STEP, 'Scheduled volume increase.');
        },
        masterVolumeDown() {
            return this._shift(-STEP, 'Scheduled volume decrease.');
        },

        get transportLabel() {
            if (this.currentIsDraft) return 'Choose a sound to play';
            if (this.paused) return 'Resume this Cosound';
            return this.isEmpty ? 'Play this Cosound' : 'Pause this Cosound';
        },
        togglePlayback() {
            if (this.currentIsDraft) return actions.add();
            if (this.paused) return this.resume();
            if (this.isEmpty) return actions.wake();
            return this.pause();
        },
        pause() {
            if (!this.isEmpty && !this.currentIsDraft) return actions.stop();
        },
        resume() {
            if (this.paused) return actions.resume();
        },
        playAll() {},
        initialize() {},
        // The indicator awaits a promise. The picker opens now and only a
        // later snapshot adds the sound, so there is no blank to select.
        async addBlankLayer() {
            // The shared carousel asks for a replacement after removing
            // the last draft. A room returns to Wake up in that case.
            if (!this.isEmpty && this.canAddLayer) await actions.add();
        },
        removeLayer(index) {
            const layer = this.layers[index];
            if (layer?.isDraft) actions.cancelDraft();
            else if (layer) actions.remove(layer.sound_id);
        },
        updateLayer() {},
        toggleSettings() {},
        uploadSound() {
            return Promise.resolve();
        },
        destroy() {},

        /**
         * Show the room's committed mix. Keep the visible layer, a fader the
         * operator is still moving, and mutes/isolation this page made, as long
         * as the room still agrees with them.
         */
        sync(mix, { paused = false, draft = () => undefined, blank = false } = {}) {
            // An empty manual mix belongs to this editor. Never send a
            // synthetic sound id or a placeholder gain to the receiver.
            if (blank && !mix.length && !paused) {
                if (!this.currentIsDraft) {
                    this.currentIndex = 0;
                    this.layers = [normalizeUiLayer({
                        sound_id: 'draft-1', sound_title: '', sound_artist: '', gain: 50,
                        is_draft: true, is_local: true, tags: 'Void',
                        flavor: 'Choose your first sound to start the mix.',
                    })];
                    this.loadedCount = this.loadingTotal = 1;
                }
                stopped = null;
                this.paused = false;
                return null;
            }
            const previous = this.currentIndex;
            const visible = stopped?.visible ?? this.currentLayer?.sound_id;
            const existing = stopped?.layers ?? this.layers;
            stopped = paused ? { visible, layers: existing } : null;
            const next = mix.map(item => {
                const fresh = normalizeUiLayer(toCardLayer(item));
                const layer = existing.find(candidate => candidate.sound_id === item.sound_id);
                const pending = draft(item.sound_id);
                if (pending !== undefined) fresh.gain = clamp(pending * 100);
                if (!layer) return fresh;
                // A server gain of zero represents our mute, but the fader
                // still needs its original value for unmute. A different
                // gain from the room or a new draft overrides it.
                if (layer.mute && item.gain === 0 && pending === undefined) {
                    fresh.mute = true;
                    fresh.gain = layer.gain;
                } else {
                    layer.mutedBySolo = false;
                }
                // Keep artwork mounted across presigned URL refreshes.
                if (layer.artwork_url.split('?')[0] === fresh.artwork_url.split('?')[0]) {
                    fresh.artwork_url = layer.artwork_url;
                }
                fresh.isolated = layer.isolated;
                return Object.assign(layer, fresh);
            });
            // Presence and socket updates can deliver the same mix multiple
            // times. Keep the carousel and its selection stationary in that case.
            if (next.length !== this.layers.length || next.some((layer, i) => layer !== this.layers[i])) {
                this.layers = next;
            }
            // Isolation only survives while every other layer is still held at zero.
            if (!this.anyIsolated() || next.some(layer => !layer.isolated && !layer.mute)) {
                this.clearIsolation();
            }
            const index = next.findIndex(layer => layer.sound_id === visible);
            this.currentIndex = index >= 0 ? index : Math.min(previous, Math.max(0, next.length - 1));
            this.loadedCount = this.loadingTotal = next.length;
            this.paused = paused;
            // Reordering moves the active artwork even when its id survives.
            if (!next.length || index === previous) return null;
            return this.currentIndex;
        },
    };
}

// The initial HTTP response already includes everything needed to draw the
// mix. Install it before Alpine walks the page, without waiting for a socket,
// a second snapshot, or the separately downloaded dashboard controls.
export function primeRoom(dashboard, Alpine) {
    const root = dashboard.querySelector('[data-playing]');
    if (!root) {
        Alpine.store('soundLayers', { isRoom: false });
        return;
    }
    const snapshot = JSON.parse(dashboard.querySelector('#dashboard-state').textContent);
    Alpine.store('soundLayers', createRoomLayersStore({}, { maxLayers: Number(root.dataset.maxLayers) }));
    const room = Alpine.store('soundLayers');
    room.sync(snapshot.mix, { paused: snapshot.player.can_resume });
    displayRoom(root.querySelector('[data-room-card]'), room);
}

// Own the outer deck explicitly. Only the contents of a mounted deck depend
// on Alpine. The first mount is walked by Alpine.start, subsequent mounts by
// initTree, including a wake after a tab swap. Heartbeats leave the DOM alone.
export function displayRoom(card, room, Alpine, animateWake = false) {
    const empty = card.querySelector('[data-empty-mix]');
    const live = card.querySelector('[data-live-mix]');
    if (room.isEmpty) {
        if (live) {
            // A second pause can interrupt a wake before the fade finishes.
            for (const animation of empty.getAnimations()) animation.cancel();
            empty.inert = false;
            Alpine.mutateDom(() => {
                Alpine.destroyTree(live);
                live.remove();
            });
        }
        empty.hidden = false;
        return;
    }
    if (live) return;
    const next = card.querySelector('[data-room-template]').content.firstElementChild.cloneNode(true);
    if (Alpine) {
        Alpine.mutateDom(() => {
            card.append(next);
            Alpine.initTree(next);
        });
        window.htmx.process(next);
    } else card.append(next);

    // Keep the sleeping frame above the live one for one crossfade. Incoming
    // controls are usable immediately. A fresh tab already has its own entry.
    if (!animateWake || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        empty.hidden = true;
        return;
    }
    empty.inert = true;
    const fade = empty.animate([{ opacity: 1 }, { opacity: 0 }], {
        duration: 600, easing: 'ease-in-out', fill: 'forwards',
    });
    fade.onfinish = () => {
        empty.hidden = true;
        empty.inert = false;
        fade.cancel();
    };
}
