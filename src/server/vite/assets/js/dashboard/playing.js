import { createSoundLayersStore, makeDraftLayer } from '../soundscape-store.js';
import { mediaUrl, mountMediaPicker } from './media-picker.js';
import { mountPost } from './post.js';
import { createRoomLayersStore, displayRoom } from './room-layers.js';
import { showWakeOverlay } from '../wake-overlay.js';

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
            ...(player.editing_empty ? { editing_empty: true } : {}),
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
                if (body.saved_mix) saved?.(body.saved_mix);
                report(command.message);
                return body;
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
    const outgoing = root.querySelector('[data-mode-outgoing]');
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
        const manual = player.control_mode === 'operator';
        // Keep the accessible label current throughout. Animate only confirmed
        // changes, never the initial snapshot, a busy spinner or a heartbeat.
        if (previous !== undefined && outgoing && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
            for (const label of [mode, outgoing]) {
                for (const animation of label.getAnimations()) animation.cancel();
            }
            outgoing.textContent = mode.textContent;
            outgoing.style.color = getComputedStyle(mode).color;
            const offset = manual ? 12 : -12;
            outgoing.animate([
                { opacity: 1, transform: 'translateY(0)' },
                { opacity: 0, transform: `translateY(${-offset}px)` },
            ], { duration: 150, easing: 'ease-in' });
            mode.animate([
                { opacity: 0, transform: `translateY(${offset}px)` },
                { opacity: 1, transform: 'translateY(0)' },
            ], { delay: 110, duration: 240, easing: 'cubic-bezier(.22,.75,.25,1)', fill: 'backwards' });
        }
        previous = player.control_mode;
        button.setAttribute('aria-checked', String(manual));
        mode.textContent = manual ? 'Manual control on' : 'Algorithmic control on';
    };
}

export function postCommand(root, url, { upload, ...data }) {
    const headers = { 'X-CSRFToken': root.querySelector('[name=csrfmiddlewaretoken]').value };
    if (upload) upload.set('expected', JSON.stringify(data.expected));
    else headers['Content-Type'] = 'application/json';
    return fetch(url, {
        method: 'POST', mode: 'same-origin', redirect: 'error', headers,
        body: upload || JSON.stringify(data),
        signal: AbortSignal.timeout(upload ? 180000 : 12000),
    });
}

// Only animate the presentation. Leaving the final left value unspecified
// lets the handle settle on the slider's current gain, even if it changed
// while the room was waking. A blank manual layer stays at the midpoint.
function revealGain(card) {
    const handle = card.querySelector('[data-live-mix] [data-gain-handle]');
    if (!handle || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    return handle.animate([
        { left: '50%', transform: 'scale(.15)', opacity: 0, easing: 'ease-out' },
        { left: '50%', transform: 'scale(1.12)', opacity: 1, offset: .26, easing: 'ease-in-out' },
        { left: '50%', transform: 'scale(1)', offset: .4, easing: 'cubic-bezier(.25,.75,.25,1)' },
        { transform: 'scale(1)', opacity: 1 },
    ], { duration: 760, delay: 240, fill: 'backwards' });
}

export function mountPlaying(panel, store) {
    const root = panel.querySelector('[data-playing]');
    const card = root.querySelector('[data-room-card]');
    const overlay = card.querySelector('[data-wake-overlay]');
    const toolbar = root.querySelector('[data-toolbar]');
    const disposePost = mountPost(root);
    const status = root.querySelector('[data-command-status]');
    const picker = root.querySelector('[data-sound-picker]');
    const search = picker.querySelector('input');
    const choices = () => picker.querySelectorAll('[data-add-sound]');
    const action = name => root.querySelector(`[data-action="${name}"]`);
    const events = new AbortController();
    const options = { signal: events.signal };
    const updateAlgorithm = algorithmSwitch(root, options);
    let snapshot, stale, gainIntro, covering;
    const activate = action('activate');
    const sleepButton = action('sleep');
    const sleepTip = root.querySelector('[data-sleep-tip]');
    const algorithmTip = root.querySelector('[data-algorithm-tip]');
    const manualGuidance = root.querySelector('[data-manual-guidance]');
    const dismissGuidanceButton = manualGuidance.querySelector('[data-guidance-dismiss]');
    let guidanceTimer;
    function hideGuidance() {
        clearTimeout(guidanceTimer);
        manualGuidance.hidden = true;
    }
    function dismissGuidance() {
        const restoreFocus = manualGuidance.contains(document.activeElement);
        hideGuidance();
        controls();
        if (restoreFocus) action('algorithm').focus({ preventScroll: true });
    }
    function armGuidanceTimeout() {
        clearTimeout(guidanceTimer);
        if (!events.signal.aborted && !manualGuidance.hidden && !manualGuidance.matches(':hover, :focus-within')) {
            guidanceTimer = setTimeout(dismissGuidance, 6000);
        }
    }
    dismissGuidanceButton.addEventListener('click', dismissGuidance, options);
    for (const event of ['pointerenter', 'pointerleave', 'focusin', 'focusout']) {
        manualGuidance.addEventListener(event, () => queueMicrotask(armGuidanceTimeout), options);
    }
    root.addEventListener('keydown', event => {
        if (event.key === 'Escape' && !manualGuidance.hidden && !root.querySelector('dialog[open]')) {
            event.preventDefault();
            dismissGuidance();
        }
    }, options);
    function changeAllowed() {
        if (stale || snapshot.sleeping) return false;
        if (snapshot.player.control_mode === 'operator') return true;
        delete algorithmTip.dataset.tip;
        manualGuidance.hidden = false;
        armGuidanceTimeout();
        return false;
    }
    const saveDialog = root.querySelector('[data-playing-save-dialog]');
    const saveTitle = saveDialog.querySelector('[name=title]');
    const saveSubmit = saveDialog.querySelector('[type=submit]');
    const saveCancel = saveDialog.querySelector('[data-cancel-playing-save]');
    const saveError = saveDialog.querySelector('[role=alert]');
    let namingSnapshot, saving = false;
    const sleepDialog = root.querySelector('[data-sleep-dialog]');
    const confirmSleep = sleepDialog.querySelector('[data-confirm-sleep]');
    const cancelSleep = sleepDialog.querySelector('[data-cancel-sleep]');
    const sleepStatus = sleepDialog.querySelector('[data-sleep-status]');
    const sleepManualNote = sleepDialog.querySelector('[data-sleep-manual-note]');
    let sleepPending = false;

    const commands = playingCommands({
        post: (url, data) => postCommand(root, url, data),
        refresh: () => store.refresh(),
        changed: controls,
        report: say,
        conflict: render,
    });

    // Announce successful requests without adding a row beneath the card.
    // Receiver confirmations and timing live in SYSTEM.
    function say(message, error = false) {
        status.classList.toggle('sr-only', !error);
        status.textContent = message;
        if (saving && saveDialog.open && error) saveError.textContent = message;
        if (sleepPending && sleepDialog.open) {
            sleepStatus.textContent = message;
            sleepStatus.classList.toggle('text-error', error);
        }
    }

    function filter() {
        const term = search.value.trim().toLowerCase();
        let matches = 0;
        for (const choice of choices()) {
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
        if (stale) return;
        if (!['algorithm', 'wake', 'sleep'].includes(name) && !changeAllowed()) return;
        return commands.run(snapshot, urls[name + 'Url'], data, message);
    };
    const { Alpine } = window;
    // A direct visit has a primed store. A swap from another section
    // must retire any local LIBRARY preview before binding the remote card.
    if (!Alpine.store('soundLayers')?.isRoom) {
        Alpine.store('soundLayers')?.destroy?.();
        Alpine.store('soundLayers', createRoomLayersStore({}, { maxLayers: Number(urls.maxLayers) }));
    }
    const room = Alpine.store('soundLayers');
    // A new private sound joins the "Add a layer" list without a reload.
    function listSound(sound) {
        const row = document.createElement('button');
        row.type = 'button';
        row.dataset.addSound = sound.id;
        row.className = 'flex w-full items-center justify-between gap-3 rounded-xl p-2 text-left hover:bg-base-200 disabled:opacity-50';
        const words = document.createElement('span');
        words.dataset.words = '';
        words.className = 'wrap-anywhere';
        words.textContent = [sound.title, sound.artist, sound.tags].filter(Boolean).join(' · ');
        const badge = document.createElement('span');
        badge.dataset.membership = '';
        row.append(words, badge);
        picker.querySelector('[data-no-results]').parentElement.prepend(row);
    }

    async function saveSound(id, body) {
        if (!changeAllowed()) return null;
        say('Saving changes…');
        try {
            const response = await fetch(urls.editUrl.replace('/sounds/0/', `/sounds/${id}/`), {
                method: 'POST', mode: 'same-origin', redirect: 'error', body,
                headers: { 'X-CSRFToken': root.querySelector('[name=csrfmiddlewaretoken]').value },
                signal: AbortSignal.timeout(60000),
            });
            const answer = await response.json().catch(() => ({}));
            if (!response.ok || !answer.sound) {
                say(answer.error || 'Changes not saved. Try again.', true);
                return null;
            }
            say('Changes saved.');
            await store.refresh();
            return answer.sound;
        } catch {
            say('Could not save the changes. Try again.', true);
            return null;
        }
    }

    // The card's sound and artwork buttons open the same choice as LIBRARY:
    // a file from this device, or a Freesound or Openverse search.
    const media = mountMediaPicker(root, {
        upload(kind) { card.querySelector(`[data-room-input="${kind}"]`)?.click(); },
        select(kind, item) { room.useCatalog(kind, item, mediaUrl(item.preview_url, true)); },
    });
    root.addEventListener('room-media', event => {
        if (room.currentLayer?.isNew && !stale) media.open(event.detail.kind);
    }, options);

    room.connect({
        changeAllowed,
        gain(id, value) {
            // The shared fader writes its local display first. During a
            // rejected drag restore the authoritative level on every move.
            if (!changeAllowed() || !commands.gain(snapshot, urls.gainUrl, id, value)) syncCard();
        },
        gains: (gains, message) => run('gains', { gains }, message),
        remove: sound_id => run('remove', { sound_id }),
        stop: () => run('stop', {}, 'Pause scheduled · 3 s fade.'),
        resume: () => run('resume', {}, 'Resume scheduled.'),
        wake: startMix,
        add: openPicker,
        localStore: () => createSoundLayersStore([makeDraftLayer()], {
            allowCreate: true, artistName: urls.artist || '', settleProgress: () => {},
        }),
        async upload(body, imported) {
            if (!changeAllowed()) return null;
            const result = await commands.run(snapshot, imported ? urls.importUrl : urls.createUrl, { upload: body },
                'Sound created. Addition scheduled.');
            if (result?.sound) listSound(result.sound);
            return result?.sound_id ? result : null;
        },
        saveSound,
        cancelDraft() {
            delete store.blankRevision;
            render(snapshot);
        },
    });

    async function startMix() {
        if (!overlay.hidden || commands.busy || stale || snapshot.mix.length) return;
        const manual = snapshot.player.control_mode === 'operator';
        if (!snapshot.player.can_resume && !manual && !snapshot.sleeping) return openPicker();
        const wake = showWakeOverlay(overlay);
        covering = true;
        controls();
        try {
            if (snapshot.player.can_resume) {
                await commands.run(snapshot, urls.resumeUrl, {}, 'Wake scheduled.');
            } else if (manual) {
                // The blank layer is local. Adding a real sound starts the room.
                store.blankRevision = snapshot.playback_sync.revision;
                render(snapshot);
            } else {
                await run('wake', {}, 'New mix scheduled.');
            }
        } finally {
            await wake.covered;
            covering = false;
            if (!events.signal.aborted) {
                syncCard();
                controls();
                await wake.finish(() => { gainIntro = revealGain(card); });
                if (!events.signal.aborted) controls();
            }
        }
    }

    function controls() {
        const { player } = snapshot;
        const waking = !overlay.hidden;
        const locked = stale || commands.busy || waking;
        const sleeping = snapshot.sleeping;
        toolbar.dataset.sleeping = String(sleeping);
        toolbar.disabled = locked || sleeping;
        activate.disabled = locked;
        const sleepLabel = sleeping
            ? (player.algorithm_enabled ? 'Player sleeping' : 'Player off')
            : (player.can_resume ? 'Player paused. Put player to sleep' : 'Player awake. Put player to sleep');
        sleepButton.classList.toggle('swap-active', !sleeping);
        sleepButton.setAttribute('aria-label', sleepLabel);
        sleepButton.disabled = locked || sleeping;
        if (sleepButton.disabled) delete sleepTip.dataset.tip;
        else sleepTip.dataset.tip = 'Press to Sleep';
        if (sleeping || stale || player.control_mode === 'operator') hideGuidance();
        if (toolbar.disabled || !manualGuidance.hidden) delete algorithmTip.dataset.tip;
        else algorithmTip.dataset.tip = player.control_mode === 'operator'
            ? 'Return to algorithmic control' : 'Turn on manual control';
        saveSubmit.disabled = locked || saving;
        saveCancel.disabled = saving;
        confirmSleep.disabled = locked || sleeping || sleepPending;
        cancelSleep.disabled = sleepPending;
        sleepManualNote.hidden = player.control_mode !== 'operator';
        updateAlgorithm(player, commands.busy);
        // Keep the status accessible while the new deck mounts behind it.
        // Ordinary gain writes must retain pointer capture and keyboard focus.
        card.inert = !waking && Boolean(stale || commands.editingMix);
        const live = card.querySelector('[data-live-mix]');
        if (live) live.inert = waking;
        if (!picker.open) return;
        for (const choice of choices()) {
            const added = snapshot.mix.some(layer => layer.sound_id === Number(choice.dataset.addSound));
            choice.disabled = locked || added || room.isFull;
            choice.querySelector('[data-membership]').textContent = added ? 'In mix' : room.isFull ? 'Mix full' : '+';
        }
    }

    function render(state) {
        const { mix, player } = state;
        snapshot = state;
        if (player.control_mode !== 'operator' || player.can_resume || mix.length || player.editing_empty) delete store.blankRevision;
        syncCard();
        controls();
    }

    let firstCard = true, previousSleeping, sleepEntrance;
    function syncCard() {
        // Socket, POST refresh and local manual drafts can all beat the
        // veil. Commit the latest snapshot once when it covers the card.
        if (covering) return;
        const index = room.sync(snapshot.mix, {
            blank: Object.hasOwn(store, 'blankRevision') && store.blankRevision === snapshot.playback_sync.revision,
            editingEmpty: snapshot.player.editing_empty,
            paused: snapshot.player.can_resume, draft: id => commands.draft(id),
        });
        displayRoom(card, room, Alpine, !firstCard);
        // The confirmed false-to-true edge includes pausing first, but a
        // pause itself and the initial sleeping render never play this motion.
        if (previousSleeping !== snapshot.sleeping) {
            sleepEntrance?.cancel();
            if (previousSleeping === false && snapshot.sleeping &&
                !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
                sleepEntrance = card.querySelector('[data-empty-mix]').animate(
                    [{ transform: 'translateY(-7px) scale(.98)' }, { transform: 'translateY(0) scale(1)' }],
                    { duration: 400, easing: 'cubic-bezier(.2,.7,.3,1)' },
                );
            }
            previousSleeping = snapshot.sleeping;
        }
        firstCard = false;
        if (index !== null) window.dispatchEvent(new CustomEvent('carousel-goto', { detail: index }));
    }

    const unsubscribe = store.subscribe((state, metadata) => {
        stale = metadata.stale;
        render(state);
    });
    // The shared fader captures the pointer and stops propagation on its handle.
    card.addEventListener('keydown', () => gainIntro?.cancel(), { ...options, capture: true });
    card.addEventListener('pointerdown', event => {
        gainIntro?.cancel();
        // A sound being made previews here; its sliders never touch the room.
        if (room.currentLayer?.isNew) return;
        if (event.target.closest('[role=slider]') && !commands.editingMix && changeAllowed()) commands.beginDrag(snapshot);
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
    card.addEventListener('click', event => {
        const button = event.target.closest('[data-action="save"]');
        if (!button || button.disabled || !room.canSave || commands.busy || !changeAllowed()) return;
        namingSnapshot = snapshot;
        saveTitle.value = snapshot.player.name;
        saveError.textContent = '';
        window.showCoSoundModal(saveDialog);
        saveTitle.select();
    }, options);
    saveCancel.addEventListener('click', () => saveDialog.close(), options);
    saveDialog.addEventListener('cancel', event => {
        if (saving) event.preventDefault();
    }, options);
    saveDialog.querySelector('form').addEventListener('submit', async event => {
        event.preventDefault();
        if (!namingSnapshot || saveSubmit.disabled || commands.busy || !changeAllowed()) return;
        saveError.textContent = '';
        saving = true;
        try {
            const response = await commands.run(namingSnapshot, urls.saveUrl, { title: saveTitle.value },
                'Mix saved to your library.');
            if (response?.saved_mix && !events.signal.aborted) saveDialog.close();
        } finally {
            saving = false;
            if (!events.signal.aborted) controls();
        }
    }, options);
    activate.addEventListener('click', startMix, options);
    sleepButton.addEventListener('click', () => {
        if (sleepButton.disabled) return;
        sleepStatus.textContent = '';
        sleepStatus.classList.remove('text-error');
        window.showCoSoundModal(sleepDialog);
    }, options);
    sleepDialog.addEventListener('cancel', event => {
        if (sleepPending) event.preventDefault();
    }, options);
    confirmSleep.addEventListener('click', async () => {
        if (confirmSleep.disabled) return;
        sleepPending = true;
        try {
            const result = await run('sleep', {}, 'Sleep scheduled.');
            if (events.signal.aborted) return;
            if (result && !stale && snapshot.sleeping) sleepDialog.close();
            else if (result) say('Sleep was scheduled, but the current player state could not be confirmed.', true);
        } finally {
            sleepPending = false;
            if (!events.signal.aborted) controls();
        }
    }, options);
    const button = action('algorithm');
    button.addEventListener('click', async event => {
        if (button.matches(':disabled') || snapshot.sleeping || stale) return;
        const enabled = snapshot.player.control_mode === 'operator';
        await run('algorithm', { enabled }, enabled ? returned : 'Manual control will stay on.');
        if (!event.detail && document.activeElement === document.body && root.isConnected) {
            button.focus({ preventScroll: true });
        }
    }, options);

    return () => {
        events.abort();
        clearTimeout(guidanceTimer);
        sleepEntrance?.cancel();
        room.discardLocal();
        media.destroy();
        disposePost();
        unsubscribe();
        commands.dispose();
        picker.close();
        sleepDialog.close();
        saveDialog.close();
        const live = card.querySelector('[data-live-mix]');
        if (live) Alpine.destroyTree(live);
        if (Alpine.store('soundLayers') === room) Alpine.store('soundLayers', { isRoom: false, isEmpty: true });
    };
}
