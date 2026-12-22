import { playingCommands, postCommand } from './playing.js';
import { createRoomMap } from './system-map.js';
import { createPathEditor, readPoint, setPoint } from './system-path.js';

export { roomInventory } from './system-map.js';

const field = (root, key) => root.querySelector(`[data-${key}]`);
const layout = room => ({ revision: room.revision, enabled: room.enabled, speakers: [], tracks: [] });
const device = speaker => speaker.id.split(':')[0];

function trackControls(root, reduced, write) {
    const dialog = field(root, 'track-dialog');
    const mode = field(dialog, 'mode'), draw = field(dialog, 'draw');
    const interval = field(dialog, 'interval'), enable = field(dialog, 'enable-with-track');
    let room, track, draft, savedPath;

    function render() {
        mode.querySelector('[value=drawn]').disabled = !draft;
        field(dialog, 'apply').disabled = mode.value === 'keep' && !enable.checked;
        field(dialog, 'stationary').hidden = mode.value !== 'stationary';
        field(dialog, 'drift').hidden = mode.value !== 'shuffle';
        const summary = field(dialog, 'draft');
        summary.hidden = mode.value !== 'drawn';
        if (mode.value === 'drawn') {
            const type = { sweep: 'Sweep', pingpong: 'Back and forth', loop: 'Loop' }[draft.mode];
            const count = draft.path.points?.length ?? 2;
            summary.textContent = `${type} · ${count} points · ${draft.path.seconds} s` +
                (draft.mode === 'pingpong' ? ' each way' : '') + '. Draft only until you apply.';
        }
    }

    const editor = createPathEditor(field(root, 'draw-dialog'), reduced, result => {
        if (result) {
            draft = result;
            mode.value = 'drawn';
            render();
        }
        dialog.showModal();
        draw.focus();
    });
    mode.onchange = enable.onchange = render;
    draw.onclick = () => {
        dialog.close();
        editor.open(room.speakers, draft ?? savedPath);
    };
    field(dialog, 'apply').onclick = () => {
        const patch = layout(room);
        const sound_id = track.sound_id;
        patch.enabled ||= enable.checked;
        const motion = { scope: 'room', sound_id, mode: mode.value };
        if (mode.value === 'drawn') {
            Object.assign(motion, draft);
        } else if (mode.value === 'stationary') {
            const point = readPoint(dialog);
            if (!point) return;
            patch.tracks.push({ sound_id, ...point });
        } else if (mode.value === 'shuffle') {
            if (!interval.reportValidity()) return;
            motion.path = { seconds: interval.valueAsNumber };
        }
        if (mode.value !== 'keep') patch.motion = motion;
        write('layout', patch, 'Track settings saved.', dialog);
    };

    return {
        open(node, snapshot, point) {
            // Keep the revision seen when editing began, even across store refreshes.
            room = snapshot;
            track = node.item;
            draft = null;
            const path = track.behavior ?? track.motion;
            // Changing the mix switch alone mustn't remove a path or reseed drift.
            savedPath = path?.points || path?.start ? { mode: path.mode ?? 'sweep', path } : null;
            dialog.querySelector('h3').textContent = node.label;
            field(dialog, 'current').textContent = [
                node.info.motion, path && `${path.seconds} s`,
                track.motion_override ? 'Room override' : 'Program default',
            ].filter(Boolean).join(' · ');
            field(dialog, 'message').textContent = '';
            setPoint(dialog, point ?? track);
            field(dialog, 'disabled-room').hidden = room.enabled;
            enable.checked = false;
            interval.value = path?.seconds ?? 6;
            mode.value = point ? 'stationary' : 'keep';
            render();
            dialog.showModal();
        },
        destroy: editor.destroy,
    };
}

function speakerControls(root, write, save) {
    const dialog = field(root, 'speaker-dialog'), confirm = field(root, 'revoke-dialog');
    const deleteConfirm = field(root, 'delete-dialog');
    const group = field(dialog, 'group'), choices = field(dialog, 'choices');
    const toggle = field(dialog, 'switch'), test = field(dialog, 'output-test');
    const list = field(dialog, 'credential-list');
    const offlineList = field(dialog, 'offline-list'), offlineSection = field(dialog, 'offline-section');
    let room, speaker, load;

    function edit(change) {
        write('speakers', { revision: room.revision, ...change }, 'Speaker settings saved.', dialog);
    }
    toggle.onclick = () => edit(speaker.in_use ? { turn_off: speaker.id } : { turn_on: speaker.id });
    test.onclick = () => write('test', { revision: room.revision, id: speaker.id },
        'Test requested. Listen for four short bursts.', dialog);
    field(dialog, 'place').onsubmit = event => {
        event.preventDefault();
        const point = readPoint(dialog);
        if (point) save(room, speaker, point, dialog);
    };
    choices.onchange = () => { group.disabled = !choices.querySelector(':checked'); };
    group.onclick = () => {
        const selected = Array.from(choices.querySelectorAll(':checked'), input => input.value);
        edit({ group: [speaker.id, ...selected] });
    };
    field(dialog, 'ungroup').onclick = () => edit({ ungroup: speaker.id });

    function showSpeaker() {
        field(dialog, 'speaker-status').textContent = `${speaker.online ? 'Online' : 'Stale'} · ${speaker.in_use ? 'On' : 'Off'}`;
        toggle.textContent = speaker.in_use ? 'Turn off' : 'Turn on';
        test.disabled = !speaker.online;
        setPoint(dialog, speaker);
        choices.replaceChildren();
        group.disabled = true;
        for (const other of room.speakers) {
            if (other.id === speaker.id || device(other) !== device(speaker)) continue;
            const label = document.createElement('label');
            label.className = 'flex items-center gap-2 wrap-anywhere';
            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox';
            checkbox.className = 'checkbox checkbox-sm';
            checkbox.value = other.id;
            label.append(checkbox, other.name + (other.in_use ? '' : ' · Off'));
            choices.append(label);
        }
        field(dialog, 'group-options').hidden = !choices.childElementCount;
        field(dialog, 'ungroup').hidden = speaker.channels.length === 1;
    }

    function credentialRow(receiver, revision) {
        const name = `${receiver.name} · ${receiver.token_prefix}…`;
        const row = document.createElement('div');
        row.className = 'flex items-center justify-between gap-2 wrap-anywhere';
        const revoke = document.createElement('button');
        revoke.className = 'btn btn-sm btn-outline btn-error';
        revoke.textContent = 'Revoke';
        revoke.onclick = () => {
            field(confirm, 'receiver').textContent = name;
            field(confirm, 'message').textContent = '';
            const assignments = receiver.assignments.length ? receiver.assignments : ['No assigned outputs'];
            field(confirm, 'assignments').replaceChildren(...assignments.map(text => {
                const item = document.createElement('li');
                item.textContent = text;
                return item;
            }));
            field(confirm, 'confirm').onclick = () => write('revoke', {
                receiver_id: receiver.id, confirmation: receiver.confirmation, revision,
            }, 'Receiver credential revoked.', confirm);
            confirm.showModal();
        };
        row.append(name, revoke);
        return row;
    }

    function offlineRow(installation, revision) {
        const row = document.createElement('div');
        row.className = 'flex flex-wrap items-center justify-between gap-2 wrap-anywhere';
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'btn btn-sm btn-outline btn-error';
        remove.textContent = 'Delete offline receiver';
        remove.onclick = () => {
            field(deleteConfirm, 'receiver').textContent = installation.name;
            field(deleteConfirm, 'message').textContent = '';
            field(deleteConfirm, 'delete-explanation').textContent = installation.credentials.length
                ? 'Its credentials will be permanently revoked. To reconnect, provision a new credential.'
                : 'There is no active bound credential to revoke. If this device still uses a shared legacy key, it can reappear when it reconnects.';
            const assignments = installation.assignments.length ? installation.assignments : ['No assigned outputs'];
            field(deleteConfirm, 'assignments').replaceChildren(...[
                ...assignments, ...installation.credentials.map(r => `Credential: ${r.name} · ${r.token_prefix}…`),
            ].map(text => {
                const item = document.createElement('li');
                item.textContent = text;
                return item;
            }));
            field(deleteConfirm, 'confirm').onclick = () => write('delete', {
                instance_id: installation.instance_id, confirmation: installation.confirmation, revision,
            }, 'Offline receiver deleted.', deleteConfirm);
            deleteConfirm.showModal();
        };
        row.append(installation.name, remove);
        return row;
    }

    return async (node, snapshot) => {
        room = snapshot;
        speaker = node?.item;
        dialog.querySelector('h3').textContent = node?.label ?? 'Receiver credentials';
        field(dialog, 'speaker-controls').hidden = !speaker;
        field(dialog, 'credential-title').hidden = !speaker;
        field(dialog, 'message').textContent = '';
        if (speaker) showSpeaker();
        list.textContent = 'Loading credentials…';
        offlineList.replaceChildren();
        offlineSection.hidden = true;
        dialog.showModal();
        const request = new AbortController();
        load = request;
        dialog.onclose = () => {
            if (!dialog.open) request.abort();
        };
        const timeout = setTimeout(() => request.abort(), 12000);
        try {
            const response = await fetch(root.dataset.layout, {
                mode: 'same-origin', cache: 'no-store', redirect: 'error', signal: request.signal,
            });
            if (!response.ok) throw new Error();
            const info = await response.json();
            if (request !== load || !dialog.open) return;
            if (speaker && info.revision === room.revision && info.groups.includes(speaker.id)) {
                field(dialog, 'ungroup').hidden = false;
            }
            const matching = info.receivers.filter(r => !speaker || device(speaker) === r.instance_id);
            list.replaceChildren(...matching.map(r => credentialRow(r, info.revision)));
            if (!matching.length) list.textContent = 'No active credentials linked.';
            const offline = (info.installations ?? []).filter(r => !r.online && (!speaker || device(speaker) === r.instance_id));
            offlineList.replaceChildren(...offline.map(r => offlineRow(r, info.revision)));
            offlineSection.hidden = !offline.length;
        } catch {
            if (request === load && dialog.open) list.textContent = 'Could not load credentials. Reopen to retry.';
        } finally {
            clearTimeout(timeout);
        }
    };
}

// Room-wide controls share PLAYING's revision and stale-state checks.
// Map edits use a different (layout) revision.
export function mountTransport(root, store) {
    const controls = field(root, 'transport');
    const actions = field(controls, 'room-actions');
    const hold = field(controls, 'hold-actions');
    const time = hold.querySelector('time');
    const status = field(controls, 'command-status');
    const action = name => controls.querySelector(`[data-action="${name}"]`);
    let snapshot, stale, timer;

    const commands = playingCommands({
        post: (url, data) => postCommand(root, url, data),
        refresh: () => store.refresh(),
        changed() { actions.disabled = hold.disabled = stale || commands.busy; },
        conflict: render,
        report(message, error) {
            clearTimeout(timer);
            status.textContent = message;
            status.classList.toggle('text-error', Boolean(error));
            if (!error) timer = setTimeout(() => { status.textContent = ''; }, 4500);
        },
    });

    function render(state) {
        snapshot = state;
        const { sleeping, player } = state;
        const standby = sleeping && !player.can_resume;
        action('sleep').disabled = standby && player.control_mode === 'algorithm';
        action('off').disabled = standby && !player.algorithm_enabled;
        action('mute').setAttribute('aria-pressed', String(player.muted));
        action('mute').textContent = player.muted ? 'Unmute' : 'Mute';
        field(controls, 'muted-message').hidden = !player.muted;
        field(controls, 'transition').textContent = player.mix_transition_seconds;
        field(controls, 'incoming-transition').textContent = player.incoming_track_seconds;
        const until = player.control_hold_until;
        hold.hidden = !until;
        if (until && time.dateTime !== until) {
            time.dateTime = until;
            time.textContent = new Date(until).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
        }
        actions.disabled = hold.disabled = stale || commands.busy;
    }

    const unsubscribe = store.subscribe((state, metadata) => {
        stale = metadata.stale;
        render(state);
    });
    controls.onclick = event => {
        const button = event.target.closest('[data-action]');
        if (!button || button.disabled || stale || commands.busy) return;
        const command = button.dataset.action;
        const data = {};
        if (command === 'mute') data.muted = !snapshot.player.muted;
        if (command === 'keep') data.enabled = false;
        const messages = {
            mute: data.muted ? 'Room mute scheduled.' : 'Room unmute scheduled.',
            sleep: 'Sleep scheduled. Listeners can wake the room.',
            off: 'Automatic wake-ups blocked. Playback will fade out.',
            return: 'The algorithm may change the mix on its next cycle.',
            keep: 'Manual control will stay on.',
            extend: 'Hold extended.',
        };
        commands.run(snapshot, controls.dataset[command + 'Url'], data, messages[command]);
    };

    return () => {
        controls.onclick = null;
        clearTimeout(timer);
        unsubscribe();
        commands.dispose();
    };
}

export function mountSystem(panel, store) {
    const root = field(panel, 'system'), status = field(root, 'room-status');
    const enabled = field(root, 'enabled');
    const disposeTransport = mountTransport(root, store);
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    let room, saving = false;

    for (const button of root.querySelectorAll('[data-close]')) {
        button.onclick = () => button.closest('dialog').close();
    }

    async function write(endpoint, patch, success, dialog) {
        if (saving) return;
        saving = enabled.disabled = true;
        function report(message) {
            const target = dialog?.open ? field(dialog, 'message') : status;
            target.textContent = message;
        }
        report(endpoint === 'test' ? 'Sending test…' : 'Saving…');
        const request = new AbortController();
        const timeout = setTimeout(() => request.abort(), 12000);
        // Suppress additional edits while a command is in flight, including
        // a second dialog that could otherwise obscure the result.
        const focused = document.activeElement;
        const controls = Array.from(root.querySelectorAll('dialog[open] :is(button,input,select):enabled, [data-credentials]'));
        for (const control of controls) control.disabled = true;
        try {
            const response = await fetch(root.dataset[endpoint], {
                method: 'POST', mode: 'same-origin', redirect: 'error', signal: request.signal,
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': root.querySelector('[name=csrfmiddlewaretoken]').value,
                },
                body: JSON.stringify(patch),
            });
            if (!response.ok) {
                const result = await response.json().catch(() => ({}));
                let message = result.error || 'Command failed. Reload the page and try again.';
                if (response.status === 409) {
                    await store.refresh();
                    if (dialog?.open) message += (endpoint === 'revoke' || endpoint === 'delete')
                        ? ' Close both dialogs and reopen the receiver to review.'
                        : ' Close and reopen to review.';
                }
                report(message);
                return;
            }
            if (endpoint === 'test') {
                report(success);
                return;
            }
            await store.refresh();
            dialog?.close();
            if (endpoint === 'revoke' || endpoint === 'delete') field(root, 'speaker-dialog').close();
            status.textContent = success;
        } catch {
            report('No response. Check the latest room settings before retrying.');
            await store.refresh();
        } finally {
            clearTimeout(timeout);
            for (const control of controls) control.disabled = false;
            if (dialog?.open && dialog.contains(focused)) focused.focus({ preventScroll: true });
            saving = enabled.disabled = false;
            enabled.checked = room.enabled;
        }
    }

    function save(snapshot, speaker, { x, y }, dialog) {
        const patch = layout(snapshot);
        patch.speakers.push({ id: speaker.id, x, y });
        return write('layout', patch, 'Speaker position saved.', dialog);
    }

    const track = trackControls(root, reduced, write);
    const speaker = speakerControls(root, write, save);
    const map = createRoomMap(root, reduced, {
        open: (node, ...args) => (node.kind === 'track' ? track.open : speaker)(node, ...args),
        save, status, busy: () => saving,
    });
    field(root, 'credentials').onclick = () => speaker(null, room);
    enabled.onchange = () => write('layout', { ...layout(room), enabled: enabled.checked }, 'Spatial mix setting saved.');
    const unsubscribe = store.subscribe(snapshot => {
        room = snapshot.room;
        enabled.checked = room.enabled;
        field(root, 'room-mode').textContent = room.enabled ? 'Spatial mix on' : 'Spatial mix off';
        map.update(snapshot);
    });
    // The initial snapshot may predate an HTMX tab switch.
    store.refresh();
    return () => {
        unsubscribe();
        disposeTransport();
        map.destroy();
        track.destroy();
    };
}
