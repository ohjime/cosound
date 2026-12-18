import { mountPost } from './post.js';
import { createRoomLayersStore } from './room-layers.js';

// Serialize the room's writes. Freeze the precondition on first input, before
// debouncing. Only a successful response to our own command can advance it
// for edits queued during that request. Live snapshots may belong to someone else.
export function playingCommands({ post, refresh, changed, report, saved, conflict }) {
    const gains = new Map();
    let active, timer, expected, disposed = false;
    let dragging = false, rejected = false;

    function remember({ player, playback_sync }) {
        expected ??= {
            revision: playback_sync.revision,
            ...(player.can_resume ? { can_resume: true } : {}),
            control_mode: player.control_mode,
            control_hold_until: player.control_hold_until,
        };
    }

    async function send(command) {
        active = command;
        changed();
        report('Sending…');
        let latest;
        try {
            const response = await post(command.url, { ...command.data, expected });
            const body = await response.json();
            if (disposed) return;
            if (response.status === 409) {
                latest = body.state;
                report('The mix or control changed. Check the latest settings and try again.', true);
            } else if (!response.ok) {
                report(body.error || 'Change rejected. Refresh the page and try again.', true);
            } else {
                expected = body.expected;
                if (body.saved_mix) saved(body.saved_mix);
                report(command.message);
                return;
            }
            rejected = true;
        } catch {
            rejected = true;
            if (!disposed) report('Could not confirm the change. Check the latest settings.', true);
        } finally {
            if (rejected) {
                clearTimeout(timer);
                gains.clear();
                if (latest) conflict(latest);
            }
            // Reconcile invalidations that arrived during this write.
            await refresh();
            active = null;
            if (!dragging && !gains.size) {
                expected = null;
                rejected = false;
            }
            if (!disposed) {
                if (gains.size && !timer) flush();
                else changed();
            }
        }
    }

    function flush() {
        clearTimeout(timer);
        timer = null;
        if (active || !gains.size || disposed) return;
        const [id, command] = gains.entries().next().value;
        gains.delete(id);
        return send(command);
    }

    return {
        get busy() { return Boolean(active || gains.size || dragging); },
        get editingMix() { return active && !active.isGain; },
        draft(id) {
            if (rejected) return;
            return gains.get(id)?.data.gain ?? (active?.isGain && active.data.sound_id === id
                ? active.data.gain : undefined);
        },
        beginDrag(state) {
            dragging = true;
            remember(state);
        },
        endDrag() {
            if (!dragging) return;
            dragging = false;
            if (!active && !gains.size) {
                expected = null;
                rejected = false;
                changed();
            }
            flush();
        },
        gain(state, url, sound_id, gain) {
            if (disposed || this.editingMix) return false;
            // Don't resubmit the remainder of a rejected drag with the other
            // operator's freshly delivered revision.
            if (rejected) return false;
            remember(state);
            gains.set(sound_id, { url, data: { sound_id, gain }, isGain: true, message: 'Scheduled gain change.' });
            clearTimeout(timer);
            timer = setTimeout(flush, 250);
            changed();
            return true;
        },
        flush,
        run(state, url, data, message) {
            if (this.busy || disposed) return;
            remember(state);
            return send({ url, data, message });
        },
        dispose() {
            disposed = true;
            clearTimeout(timer);
            gains.clear();
        },
    };
}

const returned = 'The algorithm may change the mix on its next cycle.';

export function algorithmSwitch(root, options) {
    const button = root.querySelector('[data-action="algorithm"]');
    const spinner = button.querySelector('[data-algorithm-spinner]');
    const mode = root.querySelector('[data-control-mode]');
    // A native button already maps Space and Enter to click. Holding a key
    // through a fast response must not flip the switch a second time.
    button.addEventListener('keydown', event => {
        if (event.repeat && (event.key === ' ' || event.key === 'Enter')) event.preventDefault();
    }, options);

    let previous;
    return function update(player, busy) {
        button.setAttribute('aria-busy', String(busy));
        spinner.hidden = !busy;
        // The switch describes who controls the room now. A timed edit is
        // manual even though automatic return is still enabled.
        if (previous === player.control_mode) return;
        previous = player.control_mode;
        const manual = player.control_mode === 'operator';
        button.setAttribute('aria-checked', String(manual));
        mode.textContent = manual ? 'Manual control on' : 'Algorithmic control on';
    };
}

export function postCommand(root, url, data) {
    return fetch(url, {
        method: 'POST', mode: 'same-origin', redirect: 'error',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': root.querySelector('[name="csrfmiddlewaretoken"]').value,
        },
        body: JSON.stringify(data),
        signal: AbortSignal.timeout(12000),
    });
}

export function mountPlaying(panel, store) {
    const root = panel.querySelector('[data-playing]');
    const card = root.querySelector('[data-room-card]');
    const empty = root.querySelector('[data-empty-mix]');
    const toolbar = root.querySelector('[data-toolbar]');
    const disposePost = mountPost(root);
    const status = root.querySelector('[data-command-status]');
    const picker = root.querySelector('[data-sound-picker]');
    const search = picker.querySelector('input');
    const choices = picker.querySelectorAll('[data-add-sound]');
    const action = name => root.querySelector(`[data-action="${name}"]`);
    const events = new AbortController();
    const options = { signal: events.signal };
    const updateAlgorithm = algorithmSwitch(root, options);
    let snapshot, stale;

    const commands = playingCommands({
        post: (url, data) => postCommand(root, url, data),
        refresh: () => store.refresh(),
        changed: controls,
        report(message, error) {
            // Announce successful requests without adding a row beneath the
            // card. Receiver confirmations and timing live in SYSTEM.
            status.classList.toggle('sr-only', !error);
            status.textContent = message;
        },
        conflict: render,
    });

    function filter() {
        const term = search.value.trim().toLowerCase();
        let matches = 0;
        for (const choice of choices) {
            choice.hidden = !choice.querySelector('[data-words]').textContent.toLowerCase().includes(term);
            if (!choice.hidden) matches++;
        }
        picker.querySelector('[data-no-results]').hidden = matches > 0;
    }

    function openPicker() {
        search.value = '';
        filter();
        window.showCoSoundModal(picker);
        controls();
    }

    const urls = root.dataset;
    const run = (name, data, message = 'Scheduled mix change.') => {
        if (!stale) return commands.run(snapshot, urls[name + 'Url'], data, message);
    };
    const { Alpine } = window;
    Alpine.store('soundLayers')?.destroy?.();
    Alpine.store('soundLayers', createRoomLayersStore({
        gain(id, value) {
            // The shared fader writes its local display first. During a
            // rejected drag restore the authoritative level on every move.
            if (stale || !commands.gain(snapshot, urls.gainUrl, id, value)) syncCard();
        },
        gains: (gains, message) => run('gains', { gains }, message),
        remove: sound_id => run('remove', { sound_id }),
        stop: () => run('stop', {}, 'Pause scheduled.'),
        resume: () => run('resume', {}, 'Resume scheduled.'),
        wake: () => snapshot.sleeping ? run('wake', {}, 'New mix scheduled.') : openPicker(),
        add: openPicker,
    }, { maxLayers: Number(urls.maxLayers) }));
    // All mutations must go through Alpine, including the very first snapshot.
    const room = Alpine.store('soundLayers');

    function controls() {
        const { player } = snapshot;
        const locked = stale || commands.busy;
        toolbar.disabled = locked;
        action('pick').disabled = locked;
        updateAlgorithm(player, commands.busy);
        // Keep pointer capture and keyboard focus through debounced gain writes.
        card.inert = Boolean(stale || commands.editingMix);
        if (!picker.open) return;
        for (const choice of choices) {
            const added = snapshot.mix.some(layer => layer.sound_id === Number(choice.dataset.addSound));
            choice.disabled = locked || added || room.isFull;
            choice.querySelector('[data-membership]').textContent = added ? 'In mix' : room.isFull ? 'Mix full' : '+';
        }
    }

    function render(state) {
        const { mix, sleeping, player } = state;
        snapshot = state;
        const paused = player.can_resume;
        const off = sleeping && !paused && !player.algorithm_enabled;
        action('pick').hidden = mix.length > 0;
        let title = 'No layers available';
        let note = 'Add a sound or load a saved mix.';
        if (mix.length) {
            title = 'Loading mix…';
            note = mix[0].title;
        } else if (paused) {
            title = 'Paused';
            note = 'Resume to bring back the same mix.';
        } else if (off) {
            title = 'Player off';
            note = 'Press play to start a new mix with the algorithm.';
        } else if (sleeping) {
            title = 'Sleeping';
            note = 'Press play to start the algorithm or add a layer yourself.';
        }
        empty.querySelector('[data-room-title]').textContent = title;
        empty.querySelector('[data-room-note]').textContent = note;

        syncCard();
        controls();
    }

    function syncCard() {
        const index = room.sync(snapshot.mix, {
            paused: snapshot.player.can_resume, draft: id => commands.draft(id),
        });
        if (index !== null) window.dispatchEvent(new CustomEvent('carousel-goto', { detail: index }));
    }

    const unsubscribe = store.subscribe((state, metadata) => {
        stale = metadata.stale;
        render(state);
    });
    // The shared fader captures the pointer and stops propagation on its handle.
    card.addEventListener('pointerdown', event => {
        if (event.target.closest('[role=slider]') && !stale && !commands.editingMix) commands.beginDrag(snapshot);
    }, { ...options, capture: true });
    document.addEventListener('pointerup', commands.endDrag, options);
    document.addEventListener('pointercancel', commands.endDrag, options);
    card.addEventListener('click', event => {
        // Don't let an optimistic mute or volume step race a fader write.
        if (stale || commands.busy) {
            event.preventDefault();
            event.stopImmediatePropagation();
        }
    }, { ...options, capture: true });

    search.addEventListener('input', filter, options);
    picker.addEventListener('click', event => {
        const choice = event.target.closest('[data-add-sound]');
        if (!choice || choice.disabled || stale) return;
        picker.close();
        run('add', { sound_id: Number(choice.dataset.addSound) }, 'Addition scheduled.');
    }, options);
    action('pick').addEventListener('click', openPicker, options);
    const button = action('algorithm');
    button.addEventListener('click', async event => {
        const enabled = snapshot.player.control_mode === 'operator';
        await run('algorithm', { enabled }, enabled ? returned : 'Manual control will stay on.');
        if (!event.detail && document.activeElement === document.body && root.isConnected) {
            button.focus({ preventScroll: true });
        }
    }, options);

    return () => {
        events.abort();
        disposePost();
        unsubscribe();
        commands.dispose();
        picker.close();
        if (Alpine.store('soundLayers') === room) Alpine.store('soundLayers', {});
    };
}
