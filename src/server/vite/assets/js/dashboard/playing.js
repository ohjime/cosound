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
            if (disposed || this.editingMix) return;
            // Don't resubmit the remainder of a rejected drag with the other
            // operator's freshly delivered revision.
            if (rejected) return changed();
            remember(state);
            gains.set(sound_id, { url, data: { sound_id, gain }, isGain: true, message: 'Scheduled gain change.' });
            clearTimeout(timer);
            timer = setTimeout(flush, 250);
            changed();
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

function updateCard(card, layer) {
    card.dataset.soundId = layer.sound_id;
    for (const key of ['title', 'artist']) {
        const field = card.querySelector(`[data-${key}]`);
        field.title = field.textContent = layer[key] || 'Unknown artist';
    }
    card.querySelector('[data-gain-slider]').setAttribute('aria-label', `Gain for ${layer.title}`);
    card.querySelector('[data-action="remove"]').setAttribute('aria-label', `Remove ${layer.title} from mix`);
    const image = card.querySelector('[data-artwork]');
    // A fresh signature every poll shouldn't reload identical artwork.
    const source = image.getAttribute('src');
    if (!layer.artwork_url) {
        image.hidden = true;
        image.removeAttribute('src');
    } else if (image.hidden || source?.split('?')[0] !== layer.artwork_url.split('?')[0]) {
        image.hidden = false;
        image.src = layer.artwork_url;
    }
    image.onerror = () => { image.hidden = true; };
}

const enter = 'motion-safe:motion-preset-expand';
const exit = 'motion-safe:motion-opacity-out-0';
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
    const list = root.querySelector('[data-mix]');
    const template = root.querySelector('[data-layer-template]');
    const empty = root.querySelector('[data-empty-mix]');
    const toolbar = root.querySelector('[data-toolbar]');
    const status = root.querySelector('[data-command-status]');
    const hint = toolbar.querySelector('[data-auto-hint]');
    const sound = toolbar.querySelector('[data-sound]');
    const saved = toolbar.querySelector('[data-saved]');
    const title = toolbar.querySelector('[data-mix-name]');
    const action = name => toolbar.querySelector(`[data-action="${name}"]`);
    const leaving = new Map();
    const events = new AbortController();
    const options = { signal: events.signal };
    const updateAlgorithm = algorithmSwitch(toolbar, options);
    let snapshot, stale, messageTimer;

    const commands = playingCommands({
        post: (url, data) => fetch(url, {
            method: 'POST', mode: 'same-origin', redirect: 'error',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': toolbar.querySelector('[name="csrfmiddlewaretoken"]').value,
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
            hint.hidden = true;
            if (!error) {
                messageTimer = setTimeout(() => {
                    status.textContent = '';
                    hint.hidden = !snapshot.player.algorithm_enabled;
                }, 4500);
            }
        },
        conflict(state) {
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
            title.value = '';
        },
    });

    function controls() {
        const { player, mix } = snapshot;
        toolbar.disabled = stale || commands.busy;
        updateAlgorithm(player, commands.busy);
        hint.hidden = !player.algorithm_enabled || Boolean(status.textContent);
        action('stop').disabled = action('save').disabled = !mix.length;
        action('resume').disabled = !player.can_resume;
        action('load').disabled = !saved.value;
        action('add').disabled = !sound.value || mix.length >= Number(root.dataset.maxLayers);

        for (const card of list.children) {
            const id = Number(card.dataset.soundId);
            const layer = mix.find(item => item.sound_id === id);
            if (!layer) continue;
            const slider = card.querySelector('[data-gain-slider]');
            const value = commands.draft(id) ?? layer.gain;
            const percent = Math.round(100 * value) + '%';
            slider.value = value;
            slider.setAttribute('aria-valuetext', percent);
            slider.disabled = stale || commands.editingMix;
            card.querySelector('[data-gain]').textContent = `Gain ${percent}`;
            card.querySelector('[data-action="remove"]').disabled = toolbar.disabled;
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
        if (mix === previous?.mix) return controls();
        for (const option of sound.options) {
            option.disabled = mix.some(layer => layer.sound_id === Number(option.value));
            if (option.disabled && option.selected) sound.value = '';
        }
        empty.hidden = !sleeping && mix.length > 0;
        empty.textContent = player.can_resume ? 'Stopped · Resume to restore the mix'
            : sleeping ? 'Sleeping · No mix scheduled' : 'No layers scheduled';

        const cards = new Map(Array.from(list.children, card => [Number(card.dataset.soundId), card]));
        const focus = document.activeElement;
        for (const [index, layer] of mix.entries()) {
            const card = cards.get(layer.sound_id) ?? template.content.firstElementChild.cloneNode(true);
            cards.delete(layer.sound_id);
            if (leaving.has(card)) {
                clearTimeout(leaving.get(card));
                leaving.delete(card);
                card.inert = false;
                card.classList.replace(exit, enter);
            }
            updateCard(card, layer);
            const before = list.children[index] ?? null;
            if (card !== before) {
                // moveBefore retains focus and transient control state on reorder.
                if (card.isConnected && list.moveBefore) list.moveBefore(card, before);
                else list.insertBefore(card, before);
            }
        }
        if (list.contains(focus) && document.activeElement !== focus) focus.focus({ preventScroll: true });

        for (const card of cards.values()) {
            if (leaving.has(card)) continue;
            if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
                card.remove();
                continue;
            }
            card.inert = true;
            card.classList.replace(enter, exit);
            leaving.set(card, setTimeout(() => {
                leaving.delete(card);
                card.remove();
            }, 200));
        }
        controls();
    }

    const unsubscribe = store.subscribe((state, status) => {
        stale = status.stale;
        render(state);
    });
    toolbar.addEventListener('change', controls, options);
    list.addEventListener('pointerdown', ({ target }) => {
        if (target.matches('[data-gain-slider]:enabled')) commands.beginDrag(snapshot);
    }, options);
    document.addEventListener('pointerup', commands.endDrag, options);
    document.addEventListener('pointercancel', commands.endDrag, options);
    list.addEventListener('input', ({ target }) => {
        if (!target.matches('[data-gain-slider]')) return;
        const id = Number(target.closest('[data-sound-id]').dataset.soundId);
        commands.gain(snapshot, list.dataset.gainUrl, id, target.valueAsNumber);
    }, options);
    list.addEventListener('change', commands.flush, options);
    root.addEventListener('click', async event => {
        const button = event.target.closest('[data-action]');
        if (!button || button.disabled || stale) return;
        const { action: command, url } = button.dataset;
        const data = {};
        let message = 'Scheduled mix change.';
        if (command === 'algorithm') {
            data.enabled = !snapshot.player.algorithm_enabled;
            message = data.enabled ? returned : 'The algorithm will stay off until you switch it back on.';
        }
        if (command === 'return') message = returned;
        if (command === 'extend') message = 'Hold extended.';
        if (command === 'add') data.sound_id = Number(sound.value);
        if (command === 'remove') data.sound_id = Number(button.closest('[data-sound-id]').dataset.soundId);
        if (command === 'load') data.mix_id = Number(saved.value);
        if (command === 'save') {
            data.title = title.value;
            message = 'Mix saved to your library.';
        }
        await commands.run(snapshot, url, data, message);
        // Disabling the fieldset temporarily drops keyboard focus.
        if (!event.detail && document.activeElement === document.body && root.isConnected) {
            (command === 'return' ? action('algorithm') : button).focus({ preventScroll: true });
        }
    }, options);

    return () => {
        events.abort();
        clearTimeout(messageTimer);
        unsubscribe();
        commands.dispose();
        leaving.forEach(timer => clearTimeout(timer));
    };
}
