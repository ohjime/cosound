// Keep normal links (including new tabs and Back). The transition only
// decorates an ordinary in-page click; Home renders the requested tab itself.
export function installVoteNavigation(doc = document, win = window) {
    let navigating = false;
    let timer;
    win.addEventListener('pageshow', () => {
        win.clearTimeout(timer);
        navigating = false;
        doc.documentElement.classList.remove('vote-leaving');
    });
    doc.addEventListener('click', (event) => {
        const link = event.target.closest?.('a[data-vote-navigation]');
        if (!link || event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey ||
            win.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

        event.preventDefault();
        if (navigating) return;
        navigating = true;
        doc.documentElement.classList.add('vote-leaving');
        timer = win.setTimeout(() => win.location.assign(link.href), 180);
    });
}
