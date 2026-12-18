// Match the letterhead, credits and voting header as the manager types.
// All text is inserted as text nodes. Font stacks come from core.fonts.
export function postFields(form, changed, signal) {
    const find = selector => form.querySelector(selector);
    const authors = find('[data-post-authors]');
    const edit = find('[data-post-author-edit]');
    const credits = find('[data-post-credits]');
    const controls = form.elements;
    const dateFormat = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeZone: 'UTC' });
    const fonts = new Map();
    let names;

    function showRows(visible) {
        authors.hidden = !visible;
        edit.textContent = visible ? 'Done' : 'Edit credits';
    }
    function addRow(author = {}) {
        const row = find('[data-author-template]').content.firstElementChild.cloneNode(true);
        for (const input of row.querySelectorAll('input')) input.value = author[input.name] || '';
        authors.append(row);
        return row;
    }
    edit.addEventListener('click', () => showRows(authors.hidden), { signal });
    find('[data-post-author-add]').addEventListener('click', () => {
        showRows(true);
        addRow().querySelector('input').focus();
        changed();
    }, { signal });
    authors.addEventListener('click', event => {
        const button = event.target.closest('button');
        if (!button) return;
        const row = button.closest('[data-post-author]');
        if (button.hasAttribute('data-up')) row.previousElementSibling?.before(row);
        if (button.hasAttribute('data-down')) row.nextElementSibling?.after(row);
        if (button.hasAttribute('data-remove')) row.remove();
        changed();
    }, { signal });

    function load({ post, fonts: choices }) {
        names = Object.keys(post).filter(key => key !== 'authors');
        fonts.clear();
        for (const item of choices) fonts.set(item.value, item.stack);
        for (const field of ['font_family', 'title_font', 'vote_heading_font']) {
            const select = controls[field];
            select.replaceChildren();
            for (const item of choices) {
                const inherit = field === 'vote_heading_font' && !item.value;
                select.add(new Option(inherit ? 'Same as post font' : item.label, item.value));
            }
            if (post[field] && !fonts.has(post[field])) select.add(new Option('Unavailable font', post[field]));
        }
        for (const key of names) {
            const control = controls[key];
            if (control.type === 'checkbox') control.checked = post[key];
            else control.value = post[key] ?? '';
        }
        authors.replaceChildren();
        post.authors.forEach(addRow);
        showRows(false);
        render(read(), true);
    }
    function read() {
        const post = {};
        for (const key of names) {
            const control = controls[key];
            if (control.type === 'checkbox') post[key] = control.checked;
            else if (control.type === 'number') post[key] = control.value === '' ? null : Number(control.value);
            else post[key] = control.value;
        }
        post.authors = Array.from(authors.children, row => {
            const get = name => row.querySelector('[name=' + name + ']').value;
            const url = get('url');
            return { name: get('name'), role: get('role'), ...(url ? { url } : {}) };
        });
        return post;
    }
    function renderCredits(list) {
        edit.hidden = !list.length;
        credits.replaceChildren();
        list.forEach(({ name, role, url }, index) => {
            const row = authors.children[index];
            row.querySelector('[data-up]').disabled = index === 0;
            row.querySelector('[data-down]').disabled = index === list.length - 1;
            const line = document.createElement('p');
            const linked = /^https?:\/\//i.test(url || '');
            const by = document.createElement(linked ? 'a' : 'span');
            if (linked) Object.assign(by, { href: url, target: '_blank', rel: 'noopener', className: 'underline' });
            by.classList.add('font-semibold');
            by.textContent = name;
            const as = document.createElement('span');
            as.className = 'text-base-content/55';
            as.textContent = role ? ' · ' + role : '';
            line.className = 'wrap-anywhere';
            line.append(by, as);
            credits.append(line);
        });
    }
    function render(post, includeCredits) {
        const stack = id => fonts.get(id) || fonts.get('');
        const px = value => (value ?? 0) + 'px';
        const content = find('[data-post-content]');
        content.style.fontFamily = stack(post.font_family);
        content.style.textAlign = post.article_alignment;
        content.style.fontSize = px(post.article_font_size ?? 20);
        const greeting = find('[data-post-greeting]');
        greeting.textContent = post.greeting_style;
        greeting.style.textAlign = post.greeting_alignment;
        find('[data-post-letterhead]').classList.toggle('flex-row-reverse', post.greeting_alignment === 'right');
        const date = find('[data-post-date]');
        date.hidden = !post.publication_date;
        date.dateTime = post.publication_date.slice(0, 10);
        date.textContent = date.hidden ? '' : dateFormat.format(new Date(post.publication_date + 'Z'));
        find('[data-publish-hint]').textContent = date.hidden
            ? 'Draft. Set a date to show the post and discussion on the voting page.'
            : 'Any date makes the post visible on save, including a future date. Clear it to return to draft.';
        const announcer = find('[data-post-announcer]');
        announcer.hidden = post.announcers_call === 'Presenting';
        announcer.textContent = post.announcers_call;
        announcer.style.fontSize = px(post.announcers_call_font_size);
        announcer.style.fontFamily = stack(post.font_family);
        const title = find('[data-preview-title]');
        title.textContent = post.title;
        title.style.setProperty('--post-title-size', px(post.title_size));
        title.style.fontFamily = stack(post.title_font);
        title.parentElement.style.paddingTop = px(16 + post.vote_profile_gap);
        const heading = find('[data-preview-heading]');
        heading.hidden = post.vote_hide_playing;
        heading.textContent = post.vote_heading_text || 'Playing now';
        heading.style.fontFamily = stack(post.vote_heading_font || post.font_family);
        heading.style.fontSize = px(post.vote_heading_size ?? post.announcers_call_font_size);
        heading.style.fontStyle = post.vote_heading_style;
        heading.style.marginBottom = px(post.vote_presenter_gap);
        const room = find('[data-preview-room]');
        room.hidden = post.vote_hide_room_name;
        room.textContent = post.vote_room_label || form.dataset.player;
        room.style.marginTop = px(post.vote_room_gap);
        const card = find('[data-preview-card]');
        card.style.marginTop = px(post.vote_card_gap);
        card.style.marginBottom = px(post.vote_tabs_gap);
        if (includeCredits) renderCredits(post.authors);
    }
    function reveal(control) {
        for (let node = control; node && node !== form; node = node.parentElement) {
            if (node === authors) showRows(true);
            if (node.tagName === 'DETAILS') node.open = true;
        }
        control?.focus();
    }
    return { load, read, render, reveal };
}
