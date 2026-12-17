import { playingCommands } from './playing.js';

// The library can schedule a track from either tab. Give the shell's S6
// renderer one disclosure for both, including direct visits to PLAYING.
// SYSTEM already supplies its own receiver details. No second subscription.
function installProgress(shell) {
    function mount() {
        const panel = shell.querySelector('[data-dashboard-tab]');
        if (!panel || !['library', 'playing'].includes(panel.dataset.dashboardTab)
            || panel.querySelector('[data-receiver-details]')) return;
        panel.insertAdjacentHTML('afterbegin', `
            <details class="mx-auto mb-4 max-w-xl rounded-box bg-base-200 px-4 py-3">
                <summary class="cursor-pointer text-sm font-semibold">Receiver progress</summary>
                <section data-receiver-details class="mt-2 text-sm" aria-live="polite"></section>
            </details>
        `);
    }
    mount();
    shell.addEventListener('htmx:load', mount);
}

if (typeof document !== 'undefined') {
    const shell = document.querySelector('[data-dashboard]');
    if (shell) installProgress(shell);
}

// Post the exact loop check heard in the local soundscape engine. The saved
// player layer has no browser-only tempo or second copy.
export function loopFields(layer) {
    const fields = {};
    for (const key of ['trim_start', 'trim_end', 'loop_crossfade', 'loudness_target', 'loudness']) {
        if (Number.isFinite(layer[key])) fields[key] = String(layer[key]);
    }
    return fields;
}

export function mountLibrary(panel, store) {
    const root = panel.querySelector('[data-library]');
    const form = root.querySelector('[data-create]');
    const fieldset = form.querySelector('fieldset');
    const maker = root.querySelector('[data-maker]');
    const submit = form.querySelector('[value=add]');
    const save = form.querySelector('[value=save]');
    const search = root.querySelector('[data-search]');
    const scope = root.querySelector('[data-scope]');
    const list = root.querySelector('[data-sounds]');
    const status = root.querySelector('[data-library-status]');
    const uploadStatus = root.querySelector('[data-upload-status]');
    const layers = () => window.Alpine.store('soundLayers');
    let snapshot, stale, decoding = false, creating = false, disposed = false;

    function filter() {
        const term = search.value.trim().toLowerCase();
        let visible = 0;
        for (const card of list.children) {
            card.hidden = Boolean(scope.value && card.dataset.kind !== scope.value)
                || !card.querySelector('[data-words]').textContent.toLowerCase().includes(term);
            if (!card.hidden) visible++;
        }
        root.querySelector('[data-no-results]').hidden = visible > 0;
    }
    search.addEventListener('input', filter);
    scope.addEventListener('change', filter);
    filter();

    function controls() {
        const busy = commands.busy || decoding;
        fieldset.disabled = busy;
        const ids = new Set(snapshot.mix.map(layer => layer.sound_id));
        const full = ids.size >= Number(root.dataset.maxLayers);
        submit.disabled = busy || stale || full;
        save.disabled = busy || stale;
        if (full) submit.textContent = 'Mix full';
        else if (submit.textContent === 'Mix full') submit.textContent = 'Create & add to mix';
        for (const button of root.querySelectorAll('[data-load]')) {
            button.disabled = busy || stale;
        }
        for (const button of list.querySelectorAll('[data-add]')) {
            const added = ids.has(Number(button.dataset.add));
            button.disabled = busy || stale || added || full;
            button.textContent = added ? 'In mix' : full ? 'Mix full' : 'Add to mix';
        }
    }

    function report(message, error = false) {
        const label = creating ? uploadStatus : status;
        label.classList.toggle('text-error', error);
        label.textContent = message;
    }

    async function created(cardUrl) {
        // The write has committed. A failed card refresh must not prompt a
        // duplicate upload. Fetch only the new authorized card.
        form.reset();
        submit.textContent = 'Create & add to mix';
        save.textContent = 'Create only';
        const preview = window.CosoundSoundscape.mountStore(form.querySelector('#soundLayers'), {
            allowCreate: true, artistName: layers().artistName,
        });
        preview.createSound(0);
        maker.open = false;
        creating = false;
        uploadStatus.textContent = '';
        try {
            const response = await fetch(cardUrl, {
                mode: 'same-origin', redirect: 'error', signal: AbortSignal.timeout(12000),
            });
            if (!response.ok) throw new Error();
            const html = await response.text();
            if (disposed) return;
            list.insertAdjacentHTML('afterbegin', html);
            search.value = scope.value = '';
            filter();
        } catch {
            root.querySelector('[data-no-results]').hidden = false;
            root.querySelector('[data-no-results]').textContent = 'Saved. Reopen LIBRARY to see the new card.';
        }
    }

    // S5 serializes actions, freezes the precondition on first input and
    // refreshes on success, conflict or uncertain network result.
    const commands = playingCommands({
        changed: controls, report,
        refresh: () => store.refresh(),
        conflict(state) { snapshot = state; },
        async post(url, { upload, ...data }) {
            const headers = { 'X-CSRFToken': form.elements.csrfmiddlewaretoken.value };
            if (upload) upload.set('expected', JSON.stringify(data.expected));
            else headers['Content-Type'] = 'application/json';
            const response = await fetch(url, {
                method: 'POST', mode: 'same-origin', redirect: 'error', headers,
                body: upload || JSON.stringify(data),
                signal: AbortSignal.timeout(upload ? 180000 : 12000),
            });
            if (upload && response.ok && !disposed) {
                const { card_url } = await response.clone().json();
                if (!disposed) await created(card_url);
            }
            return response;
        },
    });
    const unsubscribe = store.subscribe((state, metadata) => {
        snapshot = state;
        stale = metadata.stale;
        controls();
    });

    root.addEventListener('click', event => {
        const button = event.target.closest('[data-add], [data-load]');
        if (!button || button.disabled || stale) return;
        creating = false;
        const { add, load, url } = button.dataset;
        const data = add ? { sound_id: Number(add) } : { mix_id: Number(load) };
        commands.run(snapshot, url, data, add ? 'Addition scheduled.' : 'Saved mix scheduled.');
    });

    form.elements.file.addEventListener('change', async event => {
        const input = event.target;
        const file = input.files[0];
        if (!file) return;
        decoding = true;
        controls();
        uploadStatus.textContent = 'Preparing preview…';
        try {
            if (file.size > 50 * 1024 ** 2) throw new Error();
            const next = await layers().uploadSound(0, file);
            if (!next || disposed) return;
            layers().updateLayer(0, { settingsOpen: true });
            uploadStatus.textContent = '';
        } catch {
            input.value = '';
            uploadStatus.textContent = 'Choose a playable audio file up to 50 MiB and retry.';
        } finally {
            decoding = false;
            if (!disposed) controls();
        }
    });
    form.elements.art.addEventListener('change', event => {
        const file = event.target.files[0];
        if (file) layers().setArtwork(0, file);
    });
    function pausePreview() {
        if (layers()?.started && !layers().paused) layers().pause();
    }
    maker.addEventListener('toggle', () => { if (!maker.open) pausePreview(); });
    root.querySelector('nav').addEventListener('click', () => {
        pausePreview();
        for (const audio of list.querySelectorAll('audio')) audio.pause();
    });
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (stale || commands.busy || decoding) return;
        const layer = layers().currentLayer;
        if (!layer || layer.isDraft || !form.elements.file.files.length) return;
        creating = true;
        status.textContent = '';
        const upload = new FormData(form);
        const action = event.submitter?.value || 'add';
        upload.set('action', action);
        for (const [name, value] of Object.entries(loopFields(layer))) upload.set(name, value);
        await commands.run(snapshot, form.action, { upload },
            action === 'add' ? 'Private sound created. Addition scheduled.' : 'Private sound created.');
        if (creating && !disposed) {
            if (action === 'save') save.textContent = 'Retry create only';
            else if (!submit.disabled) submit.textContent = 'Retry create & add';
            creating = false;
        }
    });

    return () => {
        disposed = true;
        unsubscribe();
        commands.dispose();
        for (const audio of list.querySelectorAll('audio')) audio.pause();
    };
}
