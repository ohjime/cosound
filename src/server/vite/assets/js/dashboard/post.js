import { postFields } from './post-fields.js';

export function mountPost(root) {
    const panel = root.querySelector('[data-post-editor]');
    const lifecycle = new AbortController();
    const { signal } = lifecycle;
    const find = selector => panel.querySelector(selector);
    const form = find('[data-post-form]');
    const fields = postFields(panel, changed, signal);
    const edit = find('[data-post-edit]');
    const greeting = find('[data-post-greeting]');
    const tools = find('[data-post-tools]');
    const content = find('[data-post-content]');
    const save = find('[data-post-save]');
    const retry = find('[data-post-retry]');
    const error = find('[data-post-error]');
    const status = find('[data-post-status]');
    const feedback = find('[data-post-feedback]');
    const source = find('[data-post-source]');
    const textarea = find('[name=article]');
    const previewError = find('[data-preview-error]');
    let saved, baseline, editor, version, rich, dirty = false, saving = false;
    let pending, debounce, savedTimer, generation = 0;

    async function request(action, post, cancel = signal) {
        const response = await fetch(panel.dataset.url, {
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
    function syncStatus() {
        save.disabled = !dirty || saving;
        const label = saving ? 'Saving…' : dirty ? 'Unsaved Changes' : 'Editing Description';
        if (status.textContent !== label) status.textContent = label;
    }
    function changed() {
        if (tools.inert || saving) return;
        error.textContent = '';
        const post = fields.read();
        fields.render(post);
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
            if (openEditor) {
                showArticle(html);
                rich?.focus();
            } else content.innerHTML = html;
        } catch (e) {
            if (id === generation) previewError.textContent = 'Preview could not refresh. ' + e.message;
        }
    }
    function showArticle(html, forceSource = false) {
        rich?.destroy();
        rich = null;
        const advanced = editor?.needsSource(textarea.value, html);
        const raw = forceSource || advanced || !editor;
        find('[data-source-note]').hidden = !advanced;
        find('[data-rich-tools]').hidden = raw;
        source.disabled = advanced || !editor;
        source.setAttribute('aria-pressed', String(raw));
        textarea.hidden = !raw;
        if (raw) {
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
        cancelPreview();
        rich?.destroy();
        rich = null;
        saved = data;
        version = data.version;
        fields.load(data);
        baseline = fields.read();
        dirty = false;
        tools.inert = true;
        panel.removeAttribute('data-editing');
        panel.toggleAttribute('data-editable', data.can_edit);
        edit.hidden = !data.can_edit;
        greeting.disabled = !data.can_edit;
        edit.setAttribute('aria-expanded', 'false');
        find('[data-post-notice]').textContent = data.reason || '';
        content.innerHTML = data.html;
        form.hidden = false;
    }

    function startEditing(point, focusGreeting = false) {
        if (!saved?.can_edit || !tools.inert || saving) return;
        feedback.textContent = '';
        for (const details of tools.querySelectorAll('details')) details.open = false;
        for (const control of form.querySelectorAll('[aria-invalid]')) control.removeAttribute('aria-invalid');
        syncStatus();
        // Do not move the post until the rich editor has resolved the hit.
        showArticle(saved.html);
        if (!focusGreeting) rich?.focus(point);
        tools.inert = false;
        edit.setAttribute('aria-expanded', 'true');
        panel.setAttribute('data-editing', '');
        if (saved.shared_count > 1) {
            find('[data-post-notice]').textContent = 'Shared post. Saving updates all ' + saved.shared_count + ' players.';
        }
        if (focusGreeting) {
            const input = form.elements.greeting_style;
            input.focus({ preventScroll: true });
            input.select();
        } else if (!rich) textarea.focus();
    }

    edit.addEventListener('click', () => startEditing(), { signal });
    greeting.addEventListener('click', () => startEditing(null, true), { signal });
    form.elements.greeting_style.addEventListener('keydown', event => {
        if (event.key !== 'Enter' || event.isComposing) return;
        event.preventDefault();
        if (rich) rich.focus();
        else textarea.focus();
    }, { signal });
    content.addEventListener('click', event => {
        // Reading links and selecting text must still work without entering edit mode.
        if (!tools.inert || event.target.closest('a, button, input, video, audio') || !window.getSelection().isCollapsed) return;
        const box = content.getBoundingClientRect();
        startEditing({ x: event.clientX - box.left, y: event.clientY - box.top });
    }, { signal });

    const discard = () => window.confirm('Discard unsaved changes to the mix description?');
    find('[data-post-close]').addEventListener('click', () => {
        if (saving || (dirty && !discard())) return;
        error.textContent = '';
        populate(saved);
        syncStatus();
        edit.focus({ preventScroll: true });
    }, { signal });

    async function load() {
        retry.hidden = true;
        feedback.textContent = 'Loading…';
        error.textContent = '';
        try {
            const [data, module] = await Promise.all([request(), import('./post-rich.js').catch(() => null)]);
            if (signal.aborted) return;
            editor = module;
            feedback.textContent = '';
            populate(data);
            syncStatus();
        } catch (e) {
            retry.hidden = false;
            feedback.textContent = '';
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
        changed();
        if (target === textarea) {
            source.disabled = true;
            cancelPreview();
            debounce = setTimeout(preview, 250);
        }
    }, { signal });
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (tools.inert || !dirty || saving || !saved.can_edit) return;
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
        saving = form.inert = true;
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
            form.inert = false;
            if (e.errors) {
                const [key, messages] = Object.entries(e.errors)[0];
                if (key === 'authors') fields.authors.reveal();
                else {
                    const control = form.elements[key];
                    control?.setAttribute('aria-invalid', 'true');
                    fields.reveal(control);
                }
                error.textContent = messages.join(' ');
            } else error.textContent = 'Could not save. ' + e.message;
        } finally {
            saving = form.inert = false;
            syncStatus();
            if (!dirty) {
                feedback.textContent = 'Saved';
                clearTimeout(savedTimer);
                savedTimer = setTimeout(() => { feedback.textContent = ''; }, 1800);
                edit.focus({ preventScroll: true });
            }
        }
    }, { signal });

    // HTMX fires confirm for both click and change on the same radio. Stop
    // cancelled navigation before the shared marker or swap code runs.
    const hasDraft = () => dirty || fields.authors.pending();
    let accepted = false;
    document.addEventListener('htmx:confirm', event => {
        const tab = event.detail.elt;
        if (!hasDraft() || accepted || !tab?.matches?.('[data-dashboard-tabs] [data-home-tab]') || tab.id === 'home-tab-playing') return;
        if (!saving && discard()) {
            accepted = true;
            setTimeout(() => { accepted = false; }, 0);
            return;
        }
        event.preventDefault();
        event.stopImmediatePropagation();
        // A different request may still be pending. Re-selecting the
        // loaded panel cancels that request as well as restoring the marker.
        document.getElementById('home-tab-playing').click();
    }, { capture: true, signal });
    window.addEventListener('beforeunload', event => {
        if (!hasDraft()) return;
        event.preventDefault();
        event.returnValue = true;
    }, { signal });
    load();
    return () => {
        lifecycle.abort();
        clearTimeout(savedTimer);
        cancelPreview();
        rich?.destroy();
    };
}
