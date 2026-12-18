import { postFields } from './post-fields.js';

export function mountPost(root) {
    const form = root.querySelector('[data-post-editor]');
    const lifecycle = new AbortController();
    const { signal } = lifecycle;
    const find = selector => form.querySelector(selector);
    const fields = postFields(form, () => changed(true), signal);
    const content = find('[data-post-content]');
    const inputs = find('[data-post-fields]');
    const save = find('[data-post-save]');
    const retry = find('[data-post-retry]');
    const error = find('[data-post-error]');
    const status = find('[data-post-status]');
    const source = find('[data-post-source]');
    const textarea = find('[name=article]');
    const previewError = find('[data-preview-error]');
    let saved, baseline, editor, version, rich, dirty = false, saving = false;
    let pending, debounce, generation = 0;

    async function request(action, post, cancel = signal) {
        const response = await fetch(form.dataset.url, {
            mode: 'same-origin', redirect: 'error', cache: 'no-store',
            signal: AbortSignal.any([cancel, AbortSignal.timeout(15000)]),
            ...(action && {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': root.querySelector('[name=csrfmiddlewaretoken]').value,
                },
                body: JSON.stringify({ action, post, version }),
            }),
        });
        if (!response.headers.get('Content-Type')?.includes('application/json')) {
            throw Error('Check your connection and sign-in, then try again.');
        }
        const result = await response.json();
        if (!response.ok) throw Object.assign(Error(result.error || 'Please try again.'), { errors: result.errors });
        return result;
    }
    function syncStatus(message) {
        save.disabled = !dirty || saving;
        status.toggleAttribute('data-dirty', dirty);
        status.textContent = saving ? 'Saving…' : dirty ? 'Unsaved changes' : message || '';
    }
    function changed(credits = false) {
        if (!saved || saving) return;
        error.textContent = '';
        const post = fields.read();
        fields.render(post, credits);
        dirty = JSON.stringify(post) !== JSON.stringify(baseline);
        syncStatus();
    }

    function cancelPreview() {
        generation++;
        clearTimeout(debounce);
        pending?.abort();
        previewError.textContent = '';
    }
    async function preview(openEditor = false) {
        cancelPreview();
        const id = generation;
        const article = textarea.value;
        pending = new AbortController();
        try {
            const { html } = await request('preview', { article }, pending.signal);
            if (id !== generation) return;
            source.disabled = !editor || editor.needsSource(article, html);
            find('[data-source-note]').hidden = !editor || !source.disabled;
            if (openEditor) showArticle(html);
            else content.innerHTML = html;
        } catch (e) {
            if (id === generation) previewError.textContent = 'Preview could not refresh. ' + e.message;
        }
    }
    function showArticle(html, forceSource = false) {
        rich?.destroy();
        rich = null;
        const advanced = editor?.needsSource(textarea.value, html);
        const raw = saved.can_edit && (forceSource || advanced || !editor);
        find('[data-source-note]').hidden = !advanced;
        find('[data-rich-tools]').hidden = raw;
        source.disabled = advanced || !editor;
        source.setAttribute('aria-pressed', String(raw));
        textarea.hidden = !raw;
        if (raw || !saved.can_edit) {
            // The endpoint supplies exactly the sanitized HTML used by vote.
            content.innerHTML = html;
        } else {
            rich = editor.mountRich(form, html, textarea.value, article => {
                textarea.value = article;
                changed();
            });
        }
    }
    function populate(data) {
        saved = data;
        version = data.version;
        fields.load(data);
        baseline = fields.read();
        dirty = false;
        find('[data-post-tools]').hidden = find('[data-author-tools]').hidden = save.hidden = !data.can_edit;
        find('[data-post-notice]').textContent = data.reason || (data.shared_count > 1
            ? 'Shared post. Saving updates all ' + data.shared_count + ' players.' : '');
        showArticle(data.html);
        inputs.hidden = false;
    }
    async function load() {
        retry.hidden = true;
        status.textContent = 'Loading…';
        error.textContent = '';
        try {
            const [data, module] = await Promise.all([request(), import('./post-rich.js').catch(() => null)]);
            if (signal.aborted) return;
            editor = module;
            populate(data);
            syncStatus();
        } catch (e) {
            retry.hidden = false;
            status.textContent = '';
            error.textContent = 'Could not load the mix description. ' + e.message;
        }
    }

    retry.addEventListener('click', load, { signal });
    source.addEventListener('click', () => {
        if (rich) {
            showArticle('', true);
            preview();
            textarea.focus();
        } else preview(true);
    }, { signal });
    form.addEventListener('input', ({ target }) => {
        if (!target.name || content.contains(target)) return;
        target.removeAttribute('aria-invalid');
        changed(Boolean(target.closest('[data-post-author]')));
        if (target === textarea) {
            source.disabled = true;
            cancelPreview();
            debounce = setTimeout(preview, 250);
        }
    }, { signal });
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (!dirty || saving || !saved.can_edit) return;
        const invalid = form.querySelector(':invalid:not(fieldset)');
        if (invalid) {
            fields.reveal(invalid);
            invalid.reportValidity();
            return;
        }
        // A textarea normalizes line endings, and datetime-local drops
        // fractional seconds. Leave untouched model values alone.
        const post = Object.fromEntries(Object.entries(fields.read()).filter(
            ([name, value]) => JSON.stringify(value) !== JSON.stringify(baseline[name])
        ));
        cancelPreview();
        saving = inputs.inert = true;
        syncStatus();
        error.textContent = '';
        try {
            // Python-Markdown and CommonMark differ on some nested formatting.
            // Never silently save a different rendering from the one in view.
            if (rich && Object.hasOwn(post, 'article')) {
                const { html } = await request('preview', { article: post.article });
                if (!rich.matches(html)) {
                    showArticle(html, true);
                    error.textContent = 'Some formatting renders differently. Review the preview and save again to accept it.';
                    return;
                }
            }
            const result = await request('save', post);
            if (signal.aborted) return;
            populate(result);
            const name = root.querySelector('[data-player-name]');
            if (name) {
                name.style.fontFamily = find('[data-preview-title]').style.fontFamily;
                name.style.setProperty('--post-title-size', result.post.title_size + 'px');
            }
            const topic = root.querySelector('[data-discussion-title]');
            if (topic) topic.textContent = result.post.title;
        } catch (e) {
            inputs.inert = false;
            if (e.errors) {
                const [key, messages] = Object.entries(e.errors)[0];
                const control = key === 'authors' ? find('[data-post-author] input') : form.elements[key];
                control?.setAttribute('aria-invalid', 'true');
                fields.reveal(control);
                error.textContent = messages.join(' ');
            } else error.textContent = 'Could not save. ' + e.message;
        } finally {
            saving = inputs.inert = false;
            syncStatus('Saved');
        }
    }, { signal });

    // HTMX fires confirm for both click and change on the same radio. Stop
    // cancelled navigation before the shared marker or swap code runs.
    let accepted = false;
    document.addEventListener('htmx:confirm', event => {
        const tab = event.detail.elt;
        if (!dirty || accepted || !tab?.matches?.('[data-dashboard-tabs] [data-home-tab]') || tab.id === 'home-tab-playing') return;
        if (!saving && window.confirm('Discard unsaved changes to the mix description?')) {
            accepted = true;
            setTimeout(() => { accepted = false; }, 0);
            return;
        }
        event.preventDefault();
        event.stopImmediatePropagation();
        document.getElementById('home-tab-playing').checked = true;
    }, { capture: true, signal });
    window.addEventListener('beforeunload', event => {
        if (!dirty) return;
        event.preventDefault();
        event.returnValue = true;
    }, { signal });
    load();
    return () => {
        lifecycle.abort();
        cancelPreview();
        rich?.destroy();
    };
}
