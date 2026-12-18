import { playingCommands, postCommand } from './playing.js';
import { mountSoundEditor } from './sound-editor.js';

export function mountLibrary(panel, store) {
    const root = panel.querySelector('[data-library]');
    const maker = root.querySelector('[data-maker]');
    const search = root.querySelector('[data-search]');
    const scope = root.querySelector('[data-scope]');
    const list = root.querySelector('[data-sounds]');
    const saveCurrent = root.querySelector('[data-save-current]');
    const saveDialog = root.querySelector('[data-save-dialog]');
    const title = saveDialog.querySelector('[name=title]');
    const saveError = saveDialog.querySelector('[role=alert]');
    const mixes = root.querySelector('[data-mix-list]');
    let naming;
    const status = root.querySelector('[data-library-status]');
    let snapshot, stale, disposed = false;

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
        const busy = commands.busy;
        saveCurrent.disabled = busy || stale || !snapshot.mix.length;
        saveDialog.querySelector('[type=submit]').disabled = busy || stale;
        const ids = new Set(snapshot.mix.map(layer => layer.sound_id));
        const full = ids.size >= Number(root.dataset.maxLayers);
        editor.update({ busy, stale, full });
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
        if (saveDialog.open) saveError.textContent = error ? message : '';
        if (editor.report(message, error)) return;
        status.classList.toggle('text-error', error);
        status.textContent = message;
    }

    async function created({ card_url: cardUrl, added }) {
        // The write has committed. A failed card refresh must not prompt a
        // duplicate upload. Fetch only the new authorized card.
        report(added ? 'Private sound created. Addition scheduled.' : 'Private sound created.');
        try {
            const response = await fetch(cardUrl, {
                mode: 'same-origin', redirect: 'error', signal: AbortSignal.timeout(12000),
            });
            if (!response.ok) throw new Error();
            const html = await response.text();
            if (disposed) return;
            list.insertAdjacentHTML('afterbegin', html);
            search.value = scope.value = '';
            controls();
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
        conflict(state) {
            snapshot = state;
            saveDialog.close();
        },
        saved(mix) {
            let load = mixes.querySelector(`[data-load="${mix.id}"]`);
            if (!load) {
                const row = document.createElement('li');
                row.className = 'flex items-center justify-between gap-4 py-3';
                const name = document.createElement('span');
                name.className = 'wrap-anywhere';
                load = document.createElement('button');
                load.type = 'button';
                load.className = 'btn btn-sm btn-primary';
                load.dataset.load = mix.id;
                load.dataset.url = root.dataset.loadUrl;
                load.textContent = 'Load mix';
                load.disabled = true;
                row.append(name, load);
                mixes.querySelector('[data-empty-saved]')?.remove();
                mixes.prepend(row);
            }
            load.previousElementSibling.textContent = `${mix.title || 'Untitled'} · #${mix.id}`;
            saveDialog.close();
        },
        post: (url, data) => postCommand(root, url, data),
    });
    const editor = mountSoundEditor(root, {
        submit: (...args) => commands.run(snapshot, ...args),
        created,
        closed() { maker.open = false; },
    });
    maker.addEventListener('toggle', () => {
        if (maker.open) editor.open();
        else editor.pause();
    });
    root.querySelector('nav').addEventListener('click', () => {
        editor.pause();
        for (const audio of list.querySelectorAll('audio')) audio.pause();
    });
    const unsubscribe = store.subscribe((state, metadata) => {
        snapshot = state;
        stale = metadata.stale;
        controls();
    });

    // Save the complete room (private layers included) at the revision
    // the operator saw when they opened the naming dialog.
    saveCurrent.addEventListener('click', () => {
        naming = snapshot;
        title.value = naming.player.name;
        saveError.textContent = '';
        window.showCoSoundModal(saveDialog);
        title.select();
    });
    saveDialog.querySelector('form').addEventListener('submit', event => {
        event.preventDefault();
        if (!stale) commands.run(naming, root.dataset.saveUrl, { title: title.value }, 'Mix saved to your library.');
    });

    root.addEventListener('click', event => {
        const button = event.target.closest('[data-add], [data-load]');
        if (!button || button.disabled || stale) return;
        const { add, load, url } = button.dataset;
        const data = add ? { sound_id: Number(add) } : { mix_id: Number(load) };
        commands.run(snapshot, url, data, add ? 'Addition scheduled.' : 'Saved mix scheduled.');
    });

    return () => {
        disposed = true;
        editor.destroy();
        unsubscribe();
        commands.dispose();
        saveDialog.close();
        for (const audio of list.querySelectorAll('audio')) audio.pause();
    };
}
