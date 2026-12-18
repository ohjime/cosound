import { MAX_LAYERS, makeDraftLayer, normalizeUiLayer } from '../soundscape-store.js';
import { loopFields } from './sound-editor.js';

// The PLAYING tab draws the room with the very card Explore uses: the shared
// `c-core-sound-*` components bound to `Alpine.store('soundLayers')`. Here that
// store is a remote control instead of the Web Audio engine. Every control the
// card offers maps to a room command, and nothing plays in the browser.

const STEP = 10;

// A layer the room plays: neither an empty slot nor a sound being made here.
const inRoom = layer => Boolean(layer) && !layer.isDraft && !layer.isNew;
const blankSlot = flavor => normalizeUiLayer({ ...makeDraftLayer(), flavor });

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
        credits: layer.credits || [],
        tags: layer.tags || '',
        published: layer.published ?? true,
        seamless: true,
        saved: layer.saved ?? false,
        // The manager's own sounds take words and artwork here (state.edit_info).
        editable: Boolean(layer.editable),
        artist_editable: Boolean(layer.artist_editable),
        tag_list: layer.tag_list || [],
        // Hide the shared favourite button for player-only sounds. The
        // operator can still save these in a room mix.
        isLocal: layer.published === false,
        mute: false,
    };
}

const clamp = value => Math.max(0, Math.min(100, Math.round(Number(value) || 0)));

/**
 * actions: gain(id, 0..1) debounced; gains({id: 0..1}, message) one revision;
 * add(); remove(id); stop(); resume(); wake(); localStore() a one-layer
 * soundscape store; upload(FormData, imported) resolves to the created
 * sound; saveSound(id, FormData) resolves to the saved sound.
 */
export function createRoomLayersStore(actions, { maxLayers = MAX_LAYERS } = {}) {
    // Out of the reactive store: FormData refuses a proxied File.
    const editFiles = new Map();
    // Catalog picks for the sound being made, imported by the server.
    let picked = {};
    let preview = null;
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
        editingEmpty: false,
        // A sound being made on this card. It plays only in this browser, on
        // its own one-layer engine, until Upload creates it and adds it.
        local: null,
        uploading: false,
        savingEdits: false,
        previewing: false,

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
            return this.savableLayers.length >= this.maxLayers;
        },
        get canAddLayer() {
            return this.allowAdd && !this.isFull && !this.layers.some(layer => layer.isDraft || layer.isNew);
        },
        // Only a sound being made has audio here to trim and loop-check.
        get canTune() {
            return Boolean(this.currentLayer?.isNew && !this.currentLayer.external);
        },
        get localIndex() {
            return this.layers.findIndex(layer => layer.isNew);
        },
        get loudnessDefault() {
            return this.local?.loudnessDefault;
        },
        get loudnessNudge() {
            return this.local?.loudnessNudge;
        },
        get uploadBlockedReason() {
            const layer = this.local?.layers[0];
            if (!layer) return '';
            if (layer.isDraft && !layer.external) return 'Choose a sound first.';
            if (!String(layer.sound_title || '').trim()) return 'Give the sound a title.';
            if (this.isFull) return 'The mix is full.';
            return '';
        },
        get currentIsDraft() {
            return Boolean(this.currentLayer?.isDraft);
        },
        get savableLayers() {
            return this.layers.filter(inRoom);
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
            return this.savableLayers.length > 0;
        },
        get saveBlockedReason() {
            return this.canSave ? '' : "Can't save empty Cosound.";
        },
        get saveLayers() {
            return this.layers.filter(inRoom).map(layer => ({
                sound_id: layer.sound_id,
                sound_gain: this.isSilenced(layer) ? 0 : layer.gain / 100,
            }));
        },

        anyIsolated() {
            return this.layers.some(layer => layer.isolated);
        },
        isSilenced(layer) {
            if (layer?.isNew) return Boolean(this.local?.isSilenced(this.local.layers[0]));
            if (!layer) return false;
            return layer.mute || (this.anyIsolated() && !layer.isolated);
        },
        grayscaleFor(layer) {
            if (layer?.isNew) return this.local?.grayscaleFor(this.local.layers[0]) ?? 0;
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

        allowChange() { return actions.changeAllowed?.() ?? true; },

        setGain(layer, value) {
            if (!this.allowChange()) return;
            if (layer?.isNew) return this.local?.setGain(this.local.layers[0], value);
            if (!inRoom(layer)) return;
            if (!layer.isolated && this.anyIsolated()) this.clearIsolation();
            layer.gain = clamp(value);
            layer.mute = false;
            actions.gain(layer.sound_id, layer.gain / 100);
        },
        toggleMute(layer) {
            if (!this.allowChange()) return;
            if (layer?.isNew) return this.local?.toggleMute(this.local.layers[0]);
            if (!inRoom(layer)) return;
            if (layer.mute && !layer.isolated && this.anyIsolated()) this.clearIsolation();
            layer.mute = !layer.mute;
            return actions.gains(
                { [layer.sound_id]: layer.mute ? 0 : layer.gain / 100 },
                layer.mute ? 'Scheduled mute.' : 'Scheduled unmute.',
            );
        },
        toggleIsolate(layer) {
            if (!this.allowChange()) return;
            if (!inRoom(layer)) return;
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
                if (!inRoom(other)) continue;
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
            if (!this.allowChange()) return;
            const gains = {};
            for (const layer of this.layers) {
                if (!inRoom(layer) || this.isSilenced(layer)) continue;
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
            if (this.currentLayer?.isNew) return this.previewing ? 'Pause preview' : 'Preview new sound';
            if (this.currentIsDraft) return 'Choose a sound to play';
            if (this.paused) return 'Resume this Cosound';
            return this.isEmpty ? 'Play this Cosound' : 'Pause this Cosound';
        },
        togglePlayback() {
            if (this.currentLayer?.isNew) return this.togglePreview();
            if (this.currentIsDraft) return actions.add();
            if (this.paused) return this.resume();
            if (this.isEmpty) return actions.wake();
            return this.pause();
        },
        pause() {
            if (!this.paused && !this.isEmpty && !this.currentIsDraft) return actions.stop();
        },
        resume() {
            if (this.paused) return actions.resume();
        },
        playAll() {},
        initialize() {},
        chooseSound() { if (this.allowChange()) actions.add(); },

        // Make the blank slot a new sound, exactly as the LIBRARY tab does,
        // backed by a one-layer engine that previews it in this browser.
        createSound() {
            if (!this.allowChange()) return;
            if (!this.currentIsDraft || this.local || !actions.localStore) return;
            const index = this.currentIndex;
            this.local = actions.localStore();
            const local = this.local;
            local.createSound(0);
            this.layers.splice(index, 1, local.layers[0]);
            this.swappingLayer = false;
            local.initialize().catch(() => {});
        },
        _local(index) {
            return this.layers[index]?.isNew && this.local ? this.local : null;
        },
        // The engine may hand back a fresh layer object. Show that one.
        _mirror() {
            const index = this.localIndex;
            const layer = this.local?.layers[0];
            if (index >= 0 && layer && this.layers[index] !== layer) this.layers.splice(index, 1, layer);
        },
        _stopPreview() {
            preview?.pause();
            preview = null;
            this.previewing = false;
        },
        async togglePreview() {
            const local = this.local;
            const layer = local?.layers[0];
            if (!layer) return;
            if (layer.external) {
                if (!preview) return;
                if (preview.paused) await preview.play().catch(() => {});
                else preview.pause();
                return;
            }
            if (layer.isDraft) return;
            if (!local.started) await local.playAll();
            else if (local.paused) await local.resume();
            else await local.pause();
            this.previewing = local.started && !local.paused;
        },
        // A Freesound sound is imported whole by the server, so it is only
        // previewed here. An Openverse picture is relayed through the site.
        useCatalog(kind, item, previewUrl) {
            const local = this.local;
            const layer = local?.layers[0];
            if (!layer || !item) return;
            picked[kind] = item;
            if (kind === 'artwork') {
                local.updateLayer(0, { artwork_url: previewUrl || layer.artwork_url, artwork_file_name: item.title || 'Openverse' });
                return;
            }
            this._stopPreview();
            if (local.started && !local.paused) local.pause();
            const title = layer.sound_title && layer.sound_title !== picked.title ? layer.sound_title : String(item.title || '').slice(0, 255);
            picked.title = title;
            local.updateLayer(0, {
                external: true, isDraft: false, settingsOpen: false,
                sound_file_name: item.title || 'Freesound', sound_title: title,
                sound_artist: String(item.creator || layer.sound_artist || '').slice(0, 255),
            });
            if (previewUrl) {
                preview = new Audio(previewUrl);
                preview.onplay = () => { this.previewing = true; };
                preview.onpause = () => { this.previewing = false; };
            }
        },
        discardLocal() {
            const index = this.localIndex;
            this._stopPreview();
            this.local?.destroy();
            this.local = null;
            picked = {};
            if (index < 0) return;
            if (this.layers.length > 1) {
                this.layers.splice(index, 1);
                this.currentIndex = Math.min(index, this.layers.length - 1);
            } else {
                this.layers.splice(index, 1, blankSlot('Choose your first sound to start the mix.'));
            }
        },
        async uploadNew() {
            const local = this.local;
            const layer = local?.layers[0];
            if (!layer || this.uploading || this.uploadBlockedReason) return;
            const files = local.filesFor(0);
            const body = new FormData();
            body.set('action', 'add');
            body.set('title', layer.sound_title.trim());
            body.set('artist', layer.sound_artist || '');
            body.set('flavor', layer.flavor || '');
            body.set('tags', (layer.tag_list || []).join('\n'));
            if (layer.external && picked.sound) body.set('freesound_id', picked.sound.id);
            else {
                if (!files.audio) return;
                body.set('file', files.audio, layer.sound_file_name || files.audio.name);
                for (const [key, value] of Object.entries(loopFields(layer))) body.set(key, value);
            }
            if (picked.artwork) body.set('openverse_id', picked.artwork.id);
            else if (files.art) body.set('art', files.art, layer.artwork_file_name || files.art.name);
            this.uploading = true;
            try {
                const created = await actions.upload(body, Boolean(body.has('freesound_id') || picked.artwork));
                if (created && this.local === local) this.discardLocal();
                return created;
            } finally {
                this.uploading = false;
            }
        },

        // The manager's own sounds: their words and artwork wait here until
        // Save, and survive the room's updates meanwhile.
        async saveEdits(index = this.currentIndex) {
            const layer = this.layers[index];
            if (!layer?.editable || !layer.edits || this.savingEdits) return;
            const body = new FormData();
            body.set('title', String(layer.sound_title || '').trim());
            body.set('artist', layer.sound_artist || '');
            body.set('flavor', layer.flavor || '');
            body.set('tags', (layer.tag_list || []).join('\n'));
            const art = editFiles.get(layer.sound_id);
            if (art) body.set('art', art, art.name);
            this.savingEdits = true;
            try {
                const sound = await actions.saveSound(layer.sound_id, body);
                if (!sound) return;
                const local = layer.edits.artwork_url;
                layer.edits = null;
                editFiles.delete(layer.sound_id);
                Object.assign(layer, {
                    sound_title: sound.title, sound_artist: sound.artist, flavor: sound.flavor,
                    tags: sound.tags, tag_list: sound.tag_list || [], artwork_url: sound.artwork_url || layer.artwork_url,
                });
                if (local?.startsWith('blob:')) URL.revokeObjectURL(local);
                return sound;
            } finally {
                this.savingEdits = false;
            }
        },
        // One local slot follows the real mix. Never schedule it or send
        // its id in a batch of fader changes.
        async addBlankLayer() {
            if (!this.allowChange()) return;
            if (this.isEmpty || !this.canAddLayer) return;
            this.layers.push(normalizeUiLayer({
                ...makeDraftLayer(), flavor: 'Choose a sound or create one for this layer.',
            }));
            this.currentIndex = this.layers.length - 1;
            return this.currentLayer;
        },
        removeLayer(index) {
            if (!this.allowChange()) return;
            const layer = this.layers[index];
            if (layer?.isNew) return this.discardLocal();
            if (layer?.isDraft && this.layers.length > 1) {
                this.layers.splice(index, 1);
                this.currentIndex = Math.min(index, this.layers.length - 1);
            } else if (layer?.isDraft) {
                if (!this.editingEmpty) actions.cancelDraft();
            } else if (layer) actions.remove(layer.sound_id);
        },
        updateLayer(index, patch) {
            const local = this._local(index);
            if (local) return local.updateLayer(0, patch);
            const layer = this.layers[index];
            if (!layer?.editable) return;
            layer.edits = { ...layer.edits, ...patch };
            Object.assign(layer, patch);
        },
        setTags(index, names) {
            const local = this._local(index);
            if (local) return local.setTags(0, names);
            const unique = [...new Set(names)];
            this.updateLayer(index, { tag_list: unique, tags: unique.join(' / ') });
        },
        setArtwork(index, file) {
            const local = this._local(index);
            if (local) {
                delete picked.artwork;
                local.setArtwork(0, file);
                return this._mirror();
            }
            const layer = this.layers[index];
            if (!layer?.editable || !file) return;
            const previous = layer.edits?.artwork_url;
            editFiles.set(layer.sound_id, file);
            this.updateLayer(index, { artwork_url: URL.createObjectURL(file), artwork_file_name: file.name });
            if (previous?.startsWith('blob:')) URL.revokeObjectURL(previous);
        },
        toggleSettings(index) {
            this._local(index)?.toggleSettings(0);
        },
        async uploadSound(index, file) {
            const local = this._local(index);
            if (!local || !file) return null;
            this._stopPreview();
            delete picked.sound;
            local.updateLayer(0, { external: false });
            const next = await local.uploadSound(0, file);
            this._mirror();
            return next;
        },
        setTiming(index, changes) {
            return this._local(index)?.setTiming(0, changes);
        },
        setLoudness(index, target) {
            return this._local(index)?.setLoudness(0, target);
        },
        seek(index, position) {
            return this._local(index)?.seek(0, position);
        },
        hearSeam(index, lead) {
            return this._local(index)?.hearSeam(0, lead);
        },
        destroy() {
            this.discardLocal();
        },

        /**
         * Show the room's committed mix. Keep the visible layer, a fader the
         * operator is still moving, and mutes/isolation this page made, as long
         * as the room still agrees with them.
         */
        sync(mix, { paused = false, draft = () => undefined, blank = false, editingEmpty = false } = {}) {
            this.editingEmpty = editingEmpty;
            // An empty manual mix belongs to this editor. Never send a
            // synthetic sound id or a placeholder gain to the receiver.
            const making = this.layers.find(layer => layer.isNew);
            if ((blank || editingEmpty) && !mix.length && !paused) {
                if (this.layers.length !== 1 || !(this.currentIsDraft || making)) {
                    this.currentIndex = 0;
                    this.layers = [making || blankSlot('Choose your first sound to start the mix.')];
                    this.loadedCount = this.loadingTotal = 1;
                }
                this.paused = false;
                return null;
            }
            const previous = this.currentIndex;
            const visible = this.currentLayer?.sound_id;
            const existing = this.layers;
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
                // Unsaved words and artwork outlive the room's updates.
                if (!fresh.editable) layer.edits = null;
                return Object.assign(layer, fresh, layer.edits || {});
            });
            // Preserve an unfilled slot across heartbeats and fader updates.
            // A real addition, a loaded mix or sleep supersedes the draft.
            // A sound being made stays until it is uploaded or discarded.
            const pending = existing.at(-1);
            if (making) next.push(making);
            else if (next.length && pending?.isDraft && existing.length === next.length + 1
                && next.every((item, index) => item === existing[index])) next.push(pending);
            // Presence and socket updates can deliver the same mix multiple
            // times. Keep the carousel and its selection stationary in that case.
            if (next.length !== this.layers.length || next.some((layer, i) => layer !== this.layers[i])) {
                this.layers = next;
            }
            // Isolation only survives while every other layer is still held at zero.
            if (!this.anyIsolated() || next.some(layer => !layer.isDraft && !layer.isolated && !layer.mute)) {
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
    room.sync(snapshot.mix, { paused: snapshot.player.can_resume, editingEmpty: snapshot.player.editing_empty });
    displayRoom(root.querySelector('[data-room-card]'), room);
}

// Keep the outgoing contents only; the new card shell and its ring never move
// or fade. Both directions use the former wake fade's duration and easing.
const roomFades = new WeakMap();
const contentFade = { duration: 600, easing: 'ease-in-out', fill: 'forwards' };

export function clearRoomFade(card, Alpine) {
    const previous = roomFades.get(card);
    if (!previous) return;
    roomFades.delete(card);
    previous.animation.cancel();
    Alpine.mutateDom(() => previous.overlay.remove());
}

export function displayRoom(card, room, Alpine, { animate = false, sleeping } = {}) {
    const empty = card.querySelector('[data-empty-mix]');
    const live = card.querySelector('[data-live-mix]');
    const enteringEmpty = room.isEmpty && Boolean(live);
    const enteringLive = !room.isEmpty && !live;
    const sleepingChanged = typeof sleeping === 'boolean' && card.dataset.sleeping !== String(sleeping);

    let overlay;
    if (animate && (enteringLive || sleepingChanged) &&
        !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        const from = (live || empty).querySelector('[data-room-mix-contents]');
        if (from) {
            overlay = from.cloneNode(true);
            overlay.querySelector('#library-master')?.setAttribute('data-room-transport-controls', '');
            for (const node of overlay.querySelectorAll('[id]')) node.removeAttribute('id');
            overlay.setAttribute('data-room-content-fade', '');
            overlay.setAttribute('aria-hidden', 'true');
            overlay.inert = true;
        }
    }
    if (Alpine && (enteringEmpty || enteringLive || sleepingChanged)) clearRoomFade(card, Alpine);
    if (typeof sleeping === 'boolean') card.dataset.sleeping = String(sleeping);

    let next = live;
    if (room.isEmpty) {
        if (live) {
            Alpine.mutateDom(() => {
                Alpine.destroyTree(live);
                live.remove();
            });
        }
        empty.hidden = false;
        next = empty;
    } else if (!live) {
        next = card.querySelector('[data-room-template]').content.firstElementChild.cloneNode(true);
        if (Alpine) {
            Alpine.mutateDom(() => {
                card.append(next);
                Alpine.initTree(next);
            });
            window.htmx.process(next);
        } else card.append(next);
        empty.hidden = true;
    }

    if (!overlay) return;
    const shell = next.querySelector('[data-core-card]');
    Alpine.mutateDom(() => shell.append(overlay));
    const animation = overlay.animate([{ opacity: 1 }, { opacity: 0 }], contentFade);
    roomFades.set(card, { overlay, animation });
    animation.onfinish = () => {
        if (roomFades.get(card)?.animation === animation) clearRoomFade(card, Alpine);
    };
}
