function updateCard(card, layer) {
    card.dataset.soundId = layer.sound_id;
    for (const key of ['title', 'artist']) {
        const field = card.querySelector(`[data-${key}]`);
        field.title = field.textContent = layer[key] || 'Unknown artist';
    }
    card.querySelector('[data-gain]').textContent = `Gain ${Math.round(100 * layer.gain)}%`;
    const image = card.querySelector('[data-artwork]');
    // A fresh signature every poll shouldn't reload identical artwork.
    const source = image.getAttribute('src');
    if (!layer.artwork_url) {
        image.hidden = true;
        image.removeAttribute('src');
    } else if (image.hidden || source?.split('?')[0] !== layer.artwork_url.split('?')[0]) {
        image.hidden = false;
        image.src = layer.artwork_url;
    }
    image.onerror = () => { image.hidden = true; };
}

const enter = 'motion-safe:motion-preset-expand';
const exit = 'motion-safe:motion-opacity-out-0';

export function mountPlaying(panel, store) {
    const list = panel.querySelector('[data-mix]');
    const template = panel.querySelector('[data-layer-template]');
    const empty = panel.querySelector('[data-empty-mix]');
    const leaving = new Map();
    let rendered;
    const unsubscribe = store.subscribe(({ mix, sleeping }) => {
        if (rendered === mix) return;
        rendered = mix;
        empty.hidden = !sleeping && mix.length > 0;
        empty.textContent = sleeping ? 'Sleeping · No mix scheduled' : 'No layers scheduled';

        const cards = new Map(Array.from(list.children, card => [Number(card.dataset.soundId), card]));
        const focus = document.activeElement;
        for (const [index, layer] of mix.entries()) {
            const card = cards.get(layer.sound_id) ?? template.content.firstElementChild.cloneNode(true);
            cards.delete(layer.sound_id);
            if (leaving.has(card)) {
                clearTimeout(leaving.get(card));
                leaving.delete(card);
                card.inert = false;
                card.classList.replace(exit, enter);
            }
            updateCard(card, layer);
            const before = list.children[index] ?? null;
            if (card !== before) {
                // moveBefore retains focus and transient control state on reorder.
                if (card.isConnected && list.moveBefore) list.moveBefore(card, before);
                else list.insertBefore(card, before);
            }
        }
        if (list.contains(focus) && document.activeElement !== focus) focus.focus({ preventScroll: true });

        for (const card of cards.values()) {
            if (leaving.has(card)) continue;
            if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
                card.remove();
                continue;
            }
            card.inert = true;
            card.classList.replace(enter, exit);
            leaving.set(card, setTimeout(() => {
                leaving.delete(card);
                card.remove();
            }, 200));
        }
    });
    return () => {
        unsubscribe();
        leaving.forEach(timer => clearTimeout(timer));
    };
}
