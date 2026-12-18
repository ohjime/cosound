// Keep the editor off the card's startup path. The source of truth is the
// Post's Markdown, and only the site's sanitized rendering becomes editor DOM.
import { DOMParser, Schema } from 'prosemirror-model';
import { EditorState, TextSelection } from 'prosemirror-state';
import { EditorView } from 'prosemirror-view';
import { history, redo, undo } from 'prosemirror-history';
import { keymap } from 'prosemirror-keymap';
import { baseKeymap, lift, setBlockType, toggleMark, wrapIn } from 'prosemirror-commands';
import { liftListItem, splitListItem, wrapInList } from 'prosemirror-schema-list';
import { defaultMarkdownSerializer, MarkdownSerializer, schema as markdown } from 'prosemirror-markdown';
import 'prosemirror-view/style/prosemirror.css';

const webLink = /^(https?:\/\/|mailto:)[^\s<>]+$/i;
const link = {
    ...markdown.marks.link.spec,
    parseDOM: [{ tag: 'a[href]', getAttrs(node) {
        const href = node.getAttribute('href');
        return webLink.test(href) && { href, title: node.getAttribute('title') };
    } }],
};
const schema = new Schema({
    nodes: markdown.spec.nodes.remove('image').update('heading', {
        ...markdown.nodes.heading.spec, content: '(text | hard_break)*',
    }),
    marks: markdown.spec.marks.update('link', link),
});
const { nodes, marks } = schema;
const serializer = new MarkdownSerializer({
    ...defaultMarkdownSerializer.nodes,
    // Vote uses nl2br. CommonMark's backslash line ending is literal here.
    hard_break(state) { state.write('\n'); },
    text(state, node) {
        const text = node.text.replaceAll('&', '&amp;').replaceAll('<', '&lt;');
        state.text(state.inAutolink ? node.text : text, !state.inAutolink);
    },
}, defaultMarkdownSerializer.marks);

function parse(html) {
    const holder = document.createElement('template');
    holder.innerHTML = html;
    // nl2br emits a newline after each <br>. Do not insert a leading space.
    for (const br of holder.content.querySelectorAll('br')) {
        const next = br.nextSibling;
        if (next?.nodeType === Node.TEXT_NODE) next.data = next.data.replace(/^\n/, '');
    }
    return DOMParser.fromSchema(schema).parse(holder.content);
}

// Markdown tables, embeds, HTML and layer targets do not have a reversible
// representation in this schema. Never flatten them on a round trip.
export function needsSource(article, html) {
    return /\[\[\w|<\/?[a-z][^>]*>|!\[|\]\(#layer-|^\s*\[[^\]]+\]:/im.test(article)
        || /<(?:table|figure|pre|del|iframe|video)\b|<a\b(?![^>]*href="(?:https?:\/\/|mailto:))/i.test(html);
}

function active(state, name) {
    const { from, to, empty, $from } = state.selection;
    if (marks[name]) return empty
        ? Boolean(marks[name].isInSet(state.storedMarks || $from.marks()))
        : state.doc.rangeHasMark(from, to, marks[name]);
    const type = { list: nodes.bullet_list, quote: nodes.blockquote, heading: nodes.heading }[name];
    for (let depth = $from.depth; depth > 0; depth--) {
        if ($from.node(depth).type === type) return true;
    }
    return false;
}

export function mountRich(form, html, original, changed) {
    const find = selector => form.querySelector(selector);
    const content = find('[data-post-content]');
    const toolbar = find('[data-rich-tools]');
    const links = find('[data-link-tools]');
    const address = find('[data-link-url]');
    const error = find('[data-link-error]');
    const initial = parse(html);
    const events = new AbortController();
    const on = (target, event, fn) => target.addEventListener(event, fn, { signal: events.signal });
    const actions = {
        strong: toggleMark(marks.strong), em: toggleMark(marks.em),
        heading: (state, send) => setBlockType(active(state, 'heading') ? nodes.paragraph : nodes.heading, { level: 2 })(state, send),
        list: (state, send) => (active(state, 'list') ? liftListItem(nodes.list_item) : wrapInList(nodes.bullet_list))(state, send),
        quote: (state, send) => (active(state, 'quote') ? lift : wrapIn(nodes.blockquote))(state, send),
        undo, redo,
    };
    const keys = {
        'Mod-b': actions.strong, 'Mod-i': actions.em, 'Mod-z': undo,
        'Shift-Mod-z': redo, 'Mod-y': redo,
        'Shift-Enter': (state, send) => {
            send(state.tr.replaceSelectionWith(nodes.hard_break.create()).scrollIntoView());
            return true;
        },
        Enter: splitListItem(nodes.list_item),
    };
    function buttons(state) {
        for (const button of toolbar.querySelectorAll('button')) {
            const name = button.dataset.format;
            if (name === 'undo' || name === 'redo') button.disabled = !actions[name](state);
            else button.setAttribute('aria-pressed', String(active(state, name)));
        }
    }
    content.replaceChildren();
    const view = new EditorView(content, {
        attributes: { role: 'textbox', 'aria-multiline': 'true', 'aria-label': 'Mix description text' },
        state: EditorState.create({ doc: initial, plugins: [history(), keymap(keys), keymap(baseKeymap)] }),
        dispatchTransaction(tr) {
            view.updateState(view.state.apply(tr));
            buttons(view.state);
            if (tr.docChanged) {
                const doc = view.state.doc;
                changed(doc.eq(initial) ? original : serializer.serialize(doc));
            }
        },
        handleClick(_view, _pos, event) { return Boolean(event.target.closest('a')); },
    });
    buttons(view.state);
    on(content, 'click', event => { if (event.target.closest('a')) event.preventDefault(); });
    on(toolbar, 'mousedown', event => event.preventDefault());
    on(toolbar, 'click', event => {
        const name = event.target.closest('button')?.dataset.format;
        if (!name) return;
        if (name === 'link') {
            links.hidden = false;
            error.textContent = '';
            const { $from } = view.state.selection;
            address.value = marks.link.isInSet($from.marks())?.attrs.href || '';
            address.focus();
            return;
        }
        actions[name](view.state, view.dispatch);
        view.focus();
    });
    function closeLink() {
        links.hidden = true;
        view.focus();
    }
    function applyLink(remove) {
        const href = address.value.trim();
        if (!remove && !webLink.test(href)) {
            error.textContent = 'Enter an http, https or mailto link.';
            return;
        }
        const { tr, selection: { from, to, empty } } = view.state;
        if (empty) {
            error.textContent = 'Select the text to link first.';
            return;
        }
        tr.removeMark(from, to, marks.link);
        if (!remove) tr.addMark(from, to, marks.link.create({ href }));
        view.dispatch(tr);
        closeLink();
    }
    on(find('[data-link-apply]'), 'click', () => applyLink(false));
    on(find('[data-link-remove]'), 'click', () => applyLink(true));
    on(find('[data-link-close]'), 'click', closeLink);
    on(address, 'keydown', event => {
        if (!['Enter', 'Escape'].includes(event.key)) return;
        event.preventDefault();
        if (event.key === 'Enter') applyLink(false);
        else closeLink();
    });
    return {
        focus(point) {
            // Locate the caret before expanding the toolbar above the article.
            // Keep the click relative to the text, even after a layout shift.
            if (point) {
                const box = content.getBoundingClientRect();
                const hit = view.posAtCoords({ left: box.left + point.x, top: box.top + point.y });
                if (hit) {
                    const cursor = TextSelection.near(view.state.doc.resolve(hit.pos));
                    view.dispatch(view.state.tr.setSelection(cursor));
                }
            }
            view.focus();
        },
        matches: next => parse(next).eq(view.state.doc),
        destroy() {
            events.abort();
            links.hidden = true;
            view.destroy();
        },
    };
}
