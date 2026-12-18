// One dialog edits a copy of one credit. Only Apply and Remove change the
// list in the post draft. Save in the main editor persists the whole post.
export function postAuthors(panel, changed, signal) {
    const list = panel.querySelector('[data-post-credits]');
    const add = panel.querySelector('[data-post-author-add]');
    const template = panel.querySelector('[data-author-template]');
    const dialog = panel.querySelector('[data-author-dialog]');
    const find = selector => dialog.querySelector(selector);
    const form = find('form');
    const { name, role, url } = form.elements;
    let authors, index, position, original;

    function render() {
        list.replaceChildren();
        authors.forEach(({ name, role, url }, i) => {
            const line = template.content.firstElementChild.cloneNode(true);
            const linked = /^https?:\/\//i.test(url || '');
            const by = document.createElement(linked ? 'a' : 'span');
            if (linked) Object.assign(by, { href: url, target: '_blank', rel: 'noopener', className: 'underline' });
            by.classList.add('font-semibold');
            by.textContent = name;
            const as = document.createElement('span');
            as.className = 'text-base-content/55';
            as.textContent = ' · ' + role;
            line.querySelector('p').append(by, as);
            const pencil = line.querySelector('button');
            pencil.setAttribute('aria-label', 'Edit contributor ' + name);
            pencil.dataset.index = i;
            list.append(line);
        });
    }

    function order(next) {
        position = next;
        const total = Math.max(authors.length, index + 1);
        find('[data-author-order]').hidden = total < 2;
        find('[data-position]').textContent = 'Position ' + (position + 1) + ' of ' + total;
        find('[data-up]').disabled = position === 0;
        find('[data-down]').disabled = position === total - 1;
    }

    function open(i) {
        index = i;
        const author = authors[i];
        find('#author-title').textContent = author ? 'Edit contributor' : 'Add contributor';
        find('[data-remove]').hidden = !author;
        for (const input of [name, role, url]) {
            input.setCustomValidity('');
            input.value = author?.[input.name] || '';
        }
        original = [name.value, role.value, url.value];
        order(i);
        window.showCoSoundModal(dialog);
    }

    function commit(author) {
        const next = authors.slice();
        next.splice(index, 1);
        if (author) next.splice(position, 0, author);
        authors = next;
        dialog.close();
        render();
        changed();
        const target = list.children[author ? position : index]?.querySelector('button');
        (target || add).focus();
    }

    list.addEventListener('click', event => {
        const pencil = event.target.closest('[data-post-author-edit]');
        if (pencil) open(Number(pencil.dataset.index));
    }, { signal });
    add.addEventListener('click', () => open(authors.length), { signal });
    find('[data-up]').addEventListener('click', () => order(position - 1), { signal });
    find('[data-down]').addEventListener('click', () => order(position + 1), { signal });
    find('[data-remove]').addEventListener('click', () => commit(null), { signal });
    find('[data-author-cancel]').addEventListener('click', () => dialog.close(), { signal });
    form.addEventListener('input', event => event.target.setCustomValidity(''), { signal });
    form.addEventListener('submit', event => {
        event.preventDefault();
        for (const input of [name, role, url]) input.value = input.value.trim();
        if (url.value && !/^https?:\/\//i.test(url.value)) url.setCustomValidity('Enter an HTTP or HTTPS address.');
        if (!form.reportValidity()) return;
        // Preserve an unchanged credit verbatim, including optional keys.
        const unchanged = original.every((value, i) => value === [name, role, url][i].value);
        commit(unchanged ? authors[index] : {
            name: name.value, role: role.value, ...(url.value ? { url: url.value } : {}),
        });
    }, { signal });
    signal.addEventListener('abort', () => dialog.close(), { once: true });
    return {
        load(list) {
            authors = list;
            render();
        },
        read: () => authors,
        pending: () => dialog.open && (index !== position
            || [name, role, url].some((field, i) => field.value !== original[i])),
        reveal: () => (list.querySelector('button') || add).focus(),
    };
}
