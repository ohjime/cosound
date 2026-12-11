// Leave native links usable without JS and for modified clicks. For the ordinary
// click, adopt only the home body and logo overlay, never the animated logo node.
export function installVoteNavigation(doc = document, win = window, htmx = win.htmx) {
    let navigating = false;
    let softHome = false;
    const root = doc.documentElement;

    win.addEventListener('popstate', () => {
        if (softHome) win.location.reload();
    });
    win.addEventListener('pageshow', (event) => {
        navigating = false;
        root.classList.remove('vote-leaving');
        if (event.persisted && softHome && win.location.href !== softHome) {
            win.location.reload();
        }
    });

    doc.addEventListener('click', async (event) => {
        const link = event.target.closest?.('a[data-vote-navigation]');
        if (!link || !htmx || event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;

        const header = doc.querySelector('#vote-header');
        const overlay = header?.querySelector('[data-core-logo-overlay]');
        const stage = doc.querySelector('[data-vote-stage]');
        const status = doc.querySelector('[data-vote-navigation-status]');
        if (!overlay || !stage || !status) return;

        event.preventDefault();
        if (navigating) return;
        navigating = true;
        root.classList.add('vote-leaving');
        const reduceMotion = win.matchMedia('(prefers-reduced-motion: reduce)').matches;
        const spinner = win.setTimeout(() => { status.hidden = false; }, 220);

        try {
            const [home] = await Promise.all([
                win.fetch(link.dataset.voteNavigation, {
                    headers: { 'HX-Request': 'true' },
                    signal: win.AbortSignal.timeout(8000),
                }).then(async (response) => {
                    if (!response.ok) throw new Error('Home was unavailable');
                    return new win.DOMParser().parseFromString(await response.text(), 'text/html');
                }),
                new Promise((resolve) => win.setTimeout(resolve, reduceMotion ? 0 : 180)),
            ]);
            const body = home.querySelector('[data-home-stage]');
            const homeOverlay = home.querySelector('#core-header [data-core-logo-overlay]');
            if (!body || !homeOverlay) throw new Error('Home content was missing');

            // Keep the middle grid track and the logo itself in place. Only the
            // auth overlay and the content below the header are replaced.
            win.history.pushState(null, '', link.href);
            softHome = win.location.href;
            header.id = 'core-header';
            const nav = header.querySelector('[role=navigation]');
            nav?.removeAttribute('role');
            nav?.removeAttribute('aria-label');
            header.querySelectorAll('[data-vote-header-action], [data-vote-welcome]')
                .forEach((el) => htmx.swap(el, '', { swapStyle: 'delete' }));
            doc.querySelector('#vote-help')?.remove();
            htmx.swap(overlay, homeOverlay.innerHTML, { swapStyle: 'innerHTML' });
            stage.removeAttribute('data-vote-stage');
            stage.setAttribute('data-vote-home-enter', '');
            htmx.swap(stage, body.innerHTML, { swapStyle: 'innerHTML' });
            doc.title = 'Home | Cosound';
            win.scrollTo(0, 0);
            const tab = stage.querySelector('#home-tab-about');
            tab?.focus({ preventScroll: true });
        } catch {
            // If partial navigation fails, the same link still works normally.
            win.location.assign(link.href);
        } finally {
            win.clearTimeout(spinner);
            status.hidden = true;
            root.classList.remove('vote-leaving');
            navigating = false;
        }
    });
}
