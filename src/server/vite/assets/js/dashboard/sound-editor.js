import { createSoundLayersStore, makeDraftLayer } from '../soundscape-store.js';
import { licenseLabel, mountMediaPicker, mediaUrl } from './media-picker.js';

// Only the local file is the exact audio the operator trimmed. A catalog
// preview may be a different length or quality than the licensed original.
export function loopFields(layer) {
    const fields = {};
    for (const key of ['trim_start', 'trim_end', 'loop_crossfade', 'loudness_target', 'loudness']) {
        if (Number.isFinite(layer[key])) fields[key] = String(layer[key]);
    }
    return fields;
}

export function sourceFields(upload, selected, layer) {
    if (selected.sound) {
        upload.delete('file');
        upload.set('freesound_id', selected.sound.id);
    } else {
        for (const [key, value] of Object.entries(loopFields(layer))) upload.set(key, value);
    }
    if (selected.artwork) {
        upload.delete('art');
        upload.set('openverse_id', selected.artwork.id);
    }
    upload.set('tags', upload.get('tags').split(',').map(s => s.trim()).filter(Boolean).join('\n'));
}

// A separate one-layer instance of the Mixer engine keeps preview audio,
// draft files and trims out of the live room's Alpine store.
// The form is a keyed deck card. `place` draws it onto a page's own deck;
// without one it goes onto the editor's empty deck (LIBRARY).
export function mountSoundEditor(root, { submit, created, closed, place }) {
    const { Alpine } = window;
    const host = root.querySelector('[data-sound-editor]');
    const template = root.querySelector('[data-editor-template]');
    const picker = mountMediaPicker(root, {
        upload(kind) { form.elements[kind === 'sound' ? 'file' : 'art'].click(); },
        select: selectSource,
    });
    let form, draft, selected, audio, decoding, sending;
    let busy = false, stale = true, full = false;

    function report(message, error = false) {
        const label = form.querySelector('[data-upload-status]');
        label.classList.toggle('text-error', error);
        label.textContent = message;
    }

    function controls() {
        if (!form) return;
        form.querySelector('fieldset').disabled = busy || decoding || sending;
        const add = form.querySelector('[value=add]');
        add.disabled = stale || full;
        form.querySelector('[value=save]').disabled = stale;
        if (full) add.textContent = 'Mix full';
        else if (add.textContent === 'Mix full') add.textContent = 'Create & add to mix';
    }

    function pause() {
        if (draft?.started && !draft.paused) draft.pause();
        audio?.pause();
    }

    function showSources() {
        const layer = draft.currentLayer;
        form.querySelector('[data-has-file]').toggleAttribute('hidden', !selected.sound && !form.elements.file.files.length);
        form.querySelector('[data-has-art]').toggleAttribute('hidden', !layer.artwork_file_name);
        const credits = form.querySelector('[data-editor-credits]');
        credits.replaceChildren();
        for (const [kind, item] of Object.entries(selected)) {
            const link = document.createElement('a');
            link.textContent = (kind === 'sound' ? 'Sound' : 'Artwork') + ' · ' + licenseLabel(item.license);
            link.title = item.attribution;
            link.setAttribute('aria-label', link.textContent + ' · ' + item.attribution);
            const url = mediaUrl(item.source_url);
            if (url) {
                link.href = url;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                link.className = 'block underline';
            }
            credits.append(link);
        }
    }

    function selectSource(kind, item) {
        if (!form) return;
        const preview = mediaUrl(item.preview_url, true);
        const { file, art, artist } = form.elements;
        if (kind === 'artwork') {
            art.value = '';
            const previous = draft.currentLayer.artwork_url;
            if (previous.startsWith('blob:')) URL.revokeObjectURL(previous);
            draft.updateLayer(0, { artwork_url: preview, artwork_file_name: item.title || 'Openverse' });
        } else {
            file.value = '';
            const title = form.elements.namedItem('title');
            if (!title.value.trim() || title.value === selected.sound?.title) {
                title.value = item.title.slice(0, title.maxLength);
                draft.updateLayer(0, { sound_title: title.value });
            }
            if (!artist.value.trim() || artist.value === form.dataset.artist || artist.value === selected.sound?.creator) {
                artist.value = item.creator.slice(0, artist.maxLength);
            }
            draft.external = true;
            draft.externalPreview = Boolean(preview);
            draft.updateLayer(0, { settingsOpen: false });
            audio.removeAttribute('src');
            if (preview) audio.src = preview;
        }
        selected[kind] = item;
        showSources();
        report('');
    }

    async function chooseFile(event) {
        const input = event.target;
        const file = input.files[0];
        if (!file) return;
        const current = draft;
        const isAudio = input.name === 'file';
        const limit = isAudio ? 50 : 10;
        decoding = true;
        controls();
        pause();
        try {
            if (file.size > limit * 1024 ** 2) throw new Error();
            if (isAudio) {
                report('Preparing preview…');
                const next = await current.uploadSound(0, file);
                if (current !== draft) return;
                if (!next) throw new Error();
                if (selected.sound && form.elements.artist.value === selected.sound.creator) {
                    form.elements.artist.value = form.dataset.artist;
                }
                delete selected.sound;
                current.external = false;
                current.updateLayer(0, { settingsOpen: true });
            } else {
                const image = new Image();
                image.src = URL.createObjectURL(file);
                try { await image.decode(); } finally { URL.revokeObjectURL(image.src); }
                if (current !== draft) return;
                current.setArtwork(0, file);
                delete selected.artwork;
            }
            report('');
        } catch {
            input.value = '';
            if (current === draft) report(isAudio ? 'Choose a playable audio file up to 50 MiB.' : 'Choose an image up to 10 MiB.', true);
        } finally {
            if (current === draft) {
                decoding = false;
                showSources();
                controls();
            }
        }
    }

    async function save(event) {
        event.preventDefault();
        if (busy || sending || stale || decoding) return;
        const action = event.submitter?.value || 'add';
        if (full && action === 'add') return;
        if (!selected.sound && (draft.currentIsDraft || !form.elements.file.files.length)) {
            report('Choose Sound to upload a file or search Freesound.', true);
            form.querySelector('[data-choose-media="sound"]').focus();
            return;
        }
        pause();
        const upload = new FormData(form);
        upload.set('action', action);
        sourceFields(upload, selected, draft.currentLayer);
        sending = true;
        controls();
        const current = form;
        const url = selected.sound || selected.artwork ? form.dataset.importUrl : form.action;
        const result = await submit(url, { upload }, action === 'add' ? 'Private sound created. Addition scheduled.' : 'Private sound created.');
        if (current !== form) return;
        sending = false;
        controls();
        if (result?.sound_id) {
            close();
            await created(result);
        } else if (action === 'save') form.querySelector('[value=save]').textContent = 'Retry create only';
        else if (!full) form.querySelector('[value=add]').textContent = 'Retry create & add';
    }

    function open() {
        if (form) return;
        form = template.content.firstElementChild.cloneNode(true);
        selected = {};
        decoding = sending = false;
        Alpine.store('soundDraft', createSoundLayersStore([makeDraftLayer()], {
            allowCreate: true, artistName: form.dataset.artist, settleProgress: () => {},
        }));
        draft = Alpine.store('soundDraft');
        draft.createSound(0);
        const current = draft;
        draft.initialize().catch(() => {
            if (draft === current) report('Could not initialize audio preview.', true);
        });
        audio = new Audio();
        audio.preload = 'none';
        audio.onplay = () => { current.previewing = true; };
        audio.onpause = () => { current.previewing = false; };
        Alpine.mutateDom(() => {
            if (place) place(form);
            else host.firstElementChild.append(form);
            Alpine.initTree(form);
        });
        if (!place) host.hidden = false;
        for (const button of form.querySelectorAll('[data-choose-media]')) {
            button.addEventListener('click', () => {
                pause();
                picker.open(button.dataset.chooseMedia);
            });
        }
        form.querySelector('[data-preview]').addEventListener('click', async () => {
            try {
                if (draft.external) {
                    if (audio.paused) await audio.play();
                    else audio.pause();
                } else if (draft.started && !draft.paused) draft.pause();
                else await draft.playAll();
            } catch {
                if (draft === current) report('Preview unavailable. Choose another sound or try again.', true);
            }
        });
        form.querySelector('[data-editor-cancel]').addEventListener('click', close);
        form.elements.file.addEventListener('change', chooseFile);
        form.elements.art.addEventListener('change', chooseFile);
        form.addEventListener('submit', save);
        form.addEventListener('invalid', () => { current.updateLayer(0, { settingsOpen: false }); }, true);
        controls();
    }

    // A card leaving a shared deck slides out first, marked as exiting so the
    // deck neither counts it as a duplicate nor tells it to exit again.
    function depart(card) {
        const remove = () => Alpine.mutateDom(() => card.remove());
        card.dataset.cardExiting = 'true';
        card.inert = true;
        if (!place || !card.isConnected || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return remove();
        card.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(20px)' }], {
            duration: 150, easing: 'ease-in', fill: 'forwards',
        }).finished.then(remove, remove);
    }

    function close() {
        if (!form) return;
        picker.close();
        pause();
        audio.removeAttribute('src');
        audio.load();
        const card = form;
        Alpine.mutateDom(() => Alpine.destroyTree(card));
        draft.destroy();
        Alpine.store('soundDraft', {});
        draft = form = audio = selected = null;
        depart(card);
        if (!place) host.hidden = true;
        closed();
    }
    return {
        open, pause,
        get active() { return Boolean(form); },
        get element() { return form; },
        report(message, error) {
            if (form && sending) report(message, error);
            return Boolean(form && sending);
        },
        update(state) {
            ({ busy, stale, full } = state);
            controls();
        },
        destroy() { close(); picker.destroy(); },
    };
}
