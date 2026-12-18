import { postAuthors } from './post-authors.js';

// Match the letterhead, credits and voting header as the manager types.
// All text is inserted as text nodes. Font stacks come from core.fonts.
export function postFields(panel, changed, signal) {
    const find = selector => panel.querySelector(selector);
    const authors = postAuthors(panel, changed, signal);
    const controls = find('[data-post-form]').elements;
    const dateFormat = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeZone: 'UTC' });
    const fonts = new Map();
    let names;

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
        authors.load(post.authors);
        render(read());
    }
    function read() {
        const post = {};
        for (const key of names) {
            const control = controls[key];
            if (control.type === 'checkbox') post[key] = control.checked;
            else if (control.type === 'number') post[key] = control.value === '' ? null : Number(control.value);
            else post[key] = control.value;
        }
        post.authors = authors.read();
        return post;
    }
    function render(post) {
        const stack = id => fonts.get(id) || fonts.get('');
        const px = value => (value ?? 0) + 'px';
        const content = find('[data-post-content]');
        content.style.fontFamily = stack(post.font_family);
        content.style.textAlign = post.article_alignment;
        content.style.fontSize = px(post.article_font_size ?? 20);
        const greeting = find('[data-post-greeting]');
        greeting.textContent = post.greeting_style;
        greeting.style.textAlign = post.greeting_alignment;
        controls.greeting_style.style.textAlign = post.greeting_alignment;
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
        room.textContent = post.vote_room_label || panel.dataset.player;
        room.style.marginTop = px(post.vote_room_gap);
        const card = find('[data-preview-card]');
        card.style.marginTop = px(post.vote_card_gap);
        card.style.marginBottom = px(post.vote_tabs_gap);
    }
    function reveal(control) {
        for (let node = control; node && node !== panel; node = node.parentElement) {
            if (node.tagName === 'DETAILS') node.open = true;
        }
        control?.focus();
    }
    return { load, read, render, reveal, authors };
}
