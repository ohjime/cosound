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

export function algorithmSwitch(toolbar, options) {
    const button = toolbar.querySelector('[data-action="algorithm"]');
    const spinner = button.querySelector('[data-algorithm-spinner]');
    const mode = toolbar.querySelector('[data-control-mode]');
    const actions = toolbar.querySelector('[data-hold-actions]');
    // A native button already maps Space and Enter to click. Holding a key
    // through a fast response must not flip the switch a second time.
    button.addEventListener('keydown', event => {
        if (event.repeat && (event.key === ' ' || event.key === 'Enter')) event.preventDefault();
    }, options);

    let previous;
    return function update(player, busy) {
        button.setAttribute('aria-busy', String(busy));
        spinner.hidden = !busy;
        const { algorithm_enabled: enabled, control_hold_until: until } = player;
        if (previous?.algorithm_enabled === enabled && previous?.control_hold_until === until) return;
        previous = player;
        button.setAttribute('aria-checked', String(enabled));
        actions.hidden = !until;
        if (until) {
            const time = mode.ownerDocument.createElement('time');
            time.dateTime = until;
            time.textContent = new Date(until).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
            mode.replaceChildren("You're in control until ", time, ' · then the algorithm resumes');
        } else {
            mode.textContent = enabled ? 'Algorithm on · listeners steer the mix' : 'Algorithm off · you control the mix';
        }
    };
}

export function mountPlaying(panel, store) {
    const root = panel.querySelector('[data-playing]');
    const card = root.querySelector('[data-room-card]');
    const empty = root.querySelector('[data-empty-mix]');
    const toolbar = root.querySelector('[data-toolbar]');
    const transport = root.querySelector('[data-transport]');
    const status = root.querySelector('[data-command-status]');
    const hint = toolbar.querySelector('[data-auto-hint]');
    const saved = root.querySelector('[data-saved]');
    const picker = root.querySelector('[data-sound-picker]');
    const search = picker.querySelector('input');
    const choices = picker.querySelectorAll('[data-add-sound]');
    const saveDialog = root.querySelector('[data-save-dialog]');
    const title = saveDialog.querySelector('[name=title]');
    const saveError = saveDialog.querySelector('[role=alert]');
    const action = name => root.querySelector(`[data-action="${name}"]`);
    const events = new AbortController();
    const options = { signal: events.signal };
    const updateAlgorithm = algorithmSwitch(toolbar, options);
    let snapshot, stale, messageTimer, naming;

    const commands = playingCommands({
        post: (url, data) => fetch(url, {
            method: 'POST', mode: 'same-origin', redirect: 'error',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': root.querySelector('[name="csrfmiddlewaretoken"]').value,
            },
            body: JSON.stringify(data),
            signal: AbortSignal.timeout(12000),
        }),
        refresh: () => store.refresh(),
        changed: controls,
        report(message, error) {
            clearTimeout(messageTimer);
            status.textContent = message;
            status.classList.toggle('text-error', Boolean(error));
            if (saveDialog.open) saveError.textContent = error ? message : '';
            hint.hidden = true;
            if (!error) {
                messageTimer = setTimeout(() => {
                    status.textContent = '';
                    hint.hidden = !snapshot.player.algorithm_enabled;
                }, 4500);
            }
        },
        conflict(state) {
            saveDialog.close();
            render(state);
        },
        saved(mix) {
            let option = Array.from(saved.options).find(item => item.value === String(mix.id));
            if (!option) {
                option = new Option('', mix.id);
                saved.add(option, 1);
            }
            option.textContent = `${mix.title || 'Untitled'} · #${mix.id}`;
            saved.value = mix.id;
            saveDialog.close();
        },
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
        add: openPicker,
    }, { maxLayers: Number(urls.maxLayers) }));
    // All mutations must go through Alpine, including the very first snapshot.
    const room = Alpine.store('soundLayers');

    function controls() {
        const { player } = snapshot;
        const locked = stale || commands.busy;
        toolbar.disabled = locked;
        transport.disabled = locked;
        for (const name of ['pick', 'wake', 'resume']) action(name).disabled = locked;
        updateAlgorithm(player, commands.busy);
        hint.hidden = !player.algorithm_enabled || Boolean(status.textContent);
        action('load').disabled = locked || !saved.value;
        saveDialog.querySelector('[type=submit]').disabled = locked;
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
        const previous = snapshot;
        snapshot = state;
        // A second operator can change control while our confirmation is visible.
        if (previous && !commands.busy && !status.classList.contains('text-error')
            && (previous.player.control_mode !== player.control_mode
                || previous.player.control_hold_until !== player.control_hold_until)) {
            status.textContent = '';
        }
        root.querySelector('[data-transition]').textContent = player.mix_transition_seconds;
        const paused = player.can_resume;
        const off = sleeping && !paused && !player.algorithm_enabled;
        const standby = sleeping && !paused && player.control_mode === 'algorithm';
        action('resume').hidden = !paused;
        action('wake').hidden = !sleeping || paused;
        action('wake').textContent = off ? 'Turn on' : 'Wake player';
        action('pick').hidden = mix.length > 0;
        action('stop').hidden = sleeping;
        action('sleep').disabled = standby;
        action('off').disabled = off;
        const mute = action('mute');
        mute.setAttribute('aria-pressed', String(player.muted));
        mute.textContent = player.muted ? 'Unmute' : 'Mute';
        root.querySelector('[data-muted-message]').hidden = !player.muted;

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
            note = 'Listener wake-ups are blocked. Turn on to start a new mix with the algorithm.';
        } else if (sleeping) {
            title = 'Sleeping';
            note = standby ? 'Wake the player or let a listener start the room.'
                : 'Wake to return control to the algorithm, or add a layer yourself.';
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

    // The dock normally posts to the public library. Here the server saves the
    // whole room, including private sounds, at the revision the operator named.
    card.addEventListener('htmx:confirm', event => {
        if (!event.target.closest('#library-master')) return;
        event.preventDefault();
        if (stale || commands.busy) return;
        naming = snapshot;
        title.value = naming.player.name;
        saveError.textContent = '';
        window.showCoSoundModal(saveDialog);
        title.select();
    }, options);
    saveDialog.querySelector('form').addEventListener('submit', event => {
        event.preventDefault();
        if (!stale) commands.run(naming, urls.saveUrl, { title: title.value }, 'Mix saved to your library.');
    }, options);
    search.addEventListener('input', filter, options);
    picker.addEventListener('click', event => {
        const choice = event.target.closest('[data-add-sound]');
        if (!choice || choice.disabled || stale) return;
        picker.close();
        run('add', { sound_id: Number(choice.dataset.addSound) }, 'Addition scheduled.');
    }, options);
    saved.addEventListener('change', controls, options);
    root.addEventListener('click', async event => {
        const button = event.target.closest('[data-action]');
        if (!button || button.disabled || stale || commands.busy) return;
        const command = button.dataset.action;
        if (command === 'pick') return openPicker();
        const data = {};
        let message = 'Scheduled mix change.';
        if (command === 'algorithm') {
            data.enabled = !snapshot.player.algorithm_enabled;
            message = data.enabled ? returned : 'The algorithm will stay off until you switch it back on.';
        }
        if (command === 'mute') {
            data.muted = !snapshot.player.muted;
            message = data.muted ? 'Room mute scheduled.' : 'Room unmute scheduled.';
        }
        if (command === 'stop') message = 'Pause scheduled.';
        if (command === 'resume') message = 'Resume scheduled.';
        if (command === 'wake') message = 'New mix scheduled.';
        if (command === 'sleep') message = 'Sleep scheduled. Listeners can wake the room.';
        if (command === 'off') message = 'Playback off. Automatic wake-ups are blocked.';
        if (command === 'return') message = returned;
        if (command === 'extend') message = 'Hold extended.';
        if (command === 'load') data.mix_id = Number(saved.value);
        await run(command, data, message);
        if (!event.detail && document.activeElement === document.body && root.isConnected) {
            (command === 'return' ? action('algorithm') : button).focus({ preventScroll: true });
        }
    }, options);

    return () => {
        events.abort();
        clearTimeout(messageTimer);
        unsubscribe();
        commands.dispose();
        picker.close();
        saveDialog.close();
        if (Alpine.store('soundLayers') === room) Alpine.store('soundLayers', {});
    };
}
