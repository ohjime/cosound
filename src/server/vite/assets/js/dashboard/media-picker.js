const PROVIDERS = { sound: 'Freesound', artwork: 'Openverse' };
const FAILED = 'Search is unavailable right now. Try again later or upload a file.';

export function licenseLabel(code) {
    if (code === 'pdm') return 'Public domain';
    if (code === 'cc0') return 'CC0';
    return 'CC ' + code.toUpperCase();
}

// Provider data stays text, including titles and creator names. Only ordinary
// web links may leave the site and remote previews must use HTTPS. A preview
// may also be a path on this site, which relays artwork some browsers block.
export function mediaUrl(value, preview = false, origin = globalThis.location?.origin) {
    try {
        const url = preview && origin ? new URL(value, origin) : new URL(value);
        if (url.username || url.password) return null;
        if (preview && origin && url.origin === origin) return url.href;
        if (url.protocol === 'https:' || (!preview && url.protocol === 'http:')) return url.href;
    } catch { /* Missing or malformed link. */ }
    return null;
}

// Source changes, new queries and closing the dialog all supersede the request,
// even if the response has arrived and its body is still being parsed.
export function mediaSearch(endpoint, request = fetch) {
    let pending;
    function cancel() {
        pending?.abort();
        pending = null;
    }
    async function run(provider, fields) {
        cancel();
        const current = new AbortController();
        pending = current;
        const params = new URLSearchParams({ provider, q: fields.q.trim() });
        if (fields.license) params.set('license', fields.license);
        if (provider === 'freesound') {
            for (const key of ['min_duration', 'max_duration']) {
                if (fields[key]) params.set(key, fields[key]);
            }
        }
        try {
            const response = await request(endpoint + '?' + params, {
                mode: 'same-origin', redirect: 'error', cache: 'no-store',
                signal: AbortSignal.any([current.signal, AbortSignal.timeout(16000)]),
            });
            const data = await response.json();
            if (current.signal.aborted) return null;
            if (!response.ok || !Array.isArray(data?.results)
                || data.results.some(item => !item?.id || typeof item.license !== 'string')) {
                return { error: typeof data?.error === 'string' && data.error ? data.error : FAILED };
            }
            return data;
        } catch {
            return current.signal.aborted ? null : { error: FAILED };
        } finally {
            if (pending === current) pending = null;
        }
    }
    return { run, cancel };
}

export function mountMediaPicker(root, { upload, select }) {
    const dialog = root.querySelector('[data-media-picker]');
    const find = selector => dialog.querySelector(selector);
    const title = find('#media-picker-title');
    const form = find('[data-media-form]');
    const { q, min_duration, max_duration } = form.elements;
    const choices = find('[data-media-sources]');
    const browse = find('[data-media-browse]');
    const back = find('[data-media-back]');
    const footer = find('[data-media-footer]');
    const searchButton = find('[data-media-search]');
    const status = find('[data-media-status]');
    const list = find('[data-media-results]');
    const template = find('[data-media-item]');
    const search = mediaSearch(dialog.dataset.searchUrl);
    const events = new AbortController();
    const { signal } = events;
    let kind, provider;

    function clear() {
        search.cancel();
        for (const audio of list.querySelectorAll('audio')) {
            audio.pause();
            audio.removeAttribute('src');
            audio.load();
        }
        list.replaceChildren();
        list.removeAttribute('aria-busy');
        status.textContent = '';
    }

    function close() {
        clear();
        dialog.close();
    }

    function sources() {
        clear();
        dialog.removeAttribute('data-browsing');
        browse.hidden = back.hidden = footer.hidden = true;
        choices.hidden = false;
        title.textContent = 'Choose ' + kind;
        if (dialog.open) searchButton.focus();
    }

    function open(next) {
        kind = next;
        dialog.dataset.kind = kind;
        provider = PROVIDERS[kind].toLowerCase();
        sources();
        const enabled = dialog.dataset[provider] === 'on';
        find('#media-limit').textContent = kind === 'sound' ? 'Audio up to 50 MiB' : 'Image up to 10 MiB';
        find('#media-provider').textContent = PROVIDERS[kind] + (enabled ? '' : ' is unavailable');
        form.reset();
        form.hidden = !enabled;
        find('details').open = false;
        q.placeholder = kind === 'sound' ? 'Rain on leaves' : 'Foggy forest';
        q.setCustomValidity('');
        max_duration.setCustomValidity('');
        for (const field of [min_duration, max_duration]) {
            field.disabled = field.parentElement.hidden = kind !== 'sound';
        }
        for (const option of form.querySelectorAll('option[data-provider]')) {
            option.disabled = option.hidden = option.dataset.provider !== provider;
            option.textContent = licenseLabel(option.value);
        }
        window.showCoSoundModal(dialog);
    }

    function result(item, available, index) {
        const row = template.content.firstElementChild.cloneNode(true);
        const get = selector => row.querySelector(selector);
        const name = item.title || 'Untitled';
        const link = get('[data-media-title]');
        link.id = 'media-result-' + index;
        link.textContent = name;
        const source = mediaUrl(item.source_url);
        if (source) link.href = source;
        get('[data-media-creator]').textContent = item.creator || 'Unknown creator';
        const license = get('[data-media-license]');
        license.textContent = licenseLabel(item.license);
        const deed = mediaUrl(item.license_url);
        if (deed) license.href = deed;
        if (item.attribution) get('[data-media-attribution]').textContent = item.attribution;
        else get('details').remove();
        const audio = get('audio');
        const image = get('[data-media-image]');
        const preview = kind === 'sound' ? audio : get('img');
        if (kind === 'sound') {
            image.remove();
            audio.setAttribute('aria-label', 'Preview ' + name);
            if (Number.isFinite(item.duration)) {
                get('[data-media-duration]').textContent = ' · ' + Math.ceil(item.duration) + ' s';
            }
        } else {
            audio.remove();
            image.hidden = false;
            preview.alt = name;
        }
        function unavailable() {
            (kind === 'sound' ? audio : image).hidden = true;
            get('[data-media-preview-error]').hidden = false;
        }
        const src = mediaUrl(item.preview_url, true);
        if (src) {
            preview.addEventListener('error', unavailable, { once: true });
            preview.src = src;
        } else unavailable();
        const button = get('[data-media-select]');
        button.setAttribute('aria-describedby', link.id);
        button.textContent = 'Use ' + kind;
        button.disabled = !available;
        button.addEventListener('click', () => {
            close();
            select(kind, item);
        });
        return row;
    }

    searchButton.addEventListener('click', () => {
        dialog.setAttribute('data-browsing', '');
        choices.hidden = true;
        browse.hidden = back.hidden = footer.hidden = false;
        title.textContent = 'Search ' + PROVIDERS[kind];
        if (form.hidden) {
            status.textContent = PROVIDERS[kind] + ' search is unavailable. You can still upload a file from your device.';
            footer.querySelector('[data-media-upload]').focus();
        } else q.focus();
    }, { signal });
    back.addEventListener('click', sources, { signal });
    for (const button of dialog.querySelectorAll('[data-media-close]')) {
        button.addEventListener('click', close, { signal });
    }
    for (const button of dialog.querySelectorAll('[data-media-upload]')) {
        button.addEventListener('click', () => {
            close();
            upload(kind);
        }, { signal });
    }
    list.addEventListener('play', event => {
        for (const audio of list.querySelectorAll('audio')) {
            if (audio !== event.target) audio.pause();
        }
    }, { capture: true, signal });
    form.addEventListener('input', () => {
        q.setCustomValidity('');
        max_duration.setCustomValidity('');
    }, { signal });
    form.addEventListener('invalid', event => {
        const filters = event.target.closest('details');
        if (filters) filters.open = true;
    }, { capture: true, signal });
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (!q.value.trim()) q.setCustomValidity('Enter a search term.');
        if (kind === 'sound' && Number(min_duration.value) >= Number(max_duration.value || max_duration.max)) {
            max_duration.setCustomValidity('Choose a maximum longer than the minimum.');
        }
        if (!form.reportValidity()) return;
        clear();
        status.textContent = 'Searching ' + PROVIDERS[kind] + '…';
        list.setAttribute('aria-busy', 'true');
        const data = await search.run(provider, Object.fromEntries(new FormData(form)));
        if (!data) return;
        list.removeAttribute('aria-busy');
        if (data.error) {
            status.textContent = data.error;
            return;
        }
        const available = data.import_available !== false;
        const count = data.results.length;
        status.textContent = !count ? 'No matches. Try another search or adjust the filters.'
            : available ? count + (count === 1 ? ' result' : ' results')
                : 'Preview only. Ask an administrator to connect the Freesound account to import sounds.';
        list.replaceChildren(...data.results.map((item, index) => result(item, available, index)));
    }, { signal });
    dialog.addEventListener('close', () => { if (!dialog.open) clear(); }, { signal });

    return { open, close, destroy() { events.abort(); close(); } };
}
